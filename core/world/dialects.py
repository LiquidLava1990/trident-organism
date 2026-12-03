"""Dialects (P-57 Part 3, "deviant manuals"): novelty that never runs out, judged by program, out of the body's reach.

A dialect item is family F's manual for a base spec (its describe(), unchanged), a line saying the office departs from
at least 1 and at most k of the rules above, and worked examples whose outputs come from the office spec: the base
with a hidden set D of dialect rules ignored (common.without) or, at revision P59 for a family with readings, read the
office's own way (DialectHooks.deviate). solve(x) must match the office's reference, so only induction from the
examples pays. The kind signature (F, D) lives in core state only: the task id and the text before the worked
examples never depend on D.

Revision P57 keeps a hidden input drawn from (seed, nonce) where the manual is wrong for D, so x alone tells which
rules bind (an x-only solver passes most cases). Revision P59 (P-59) keeps an input by rule U, which never looks at
D: every candidate signature of 1 to k rules answers it soundly, the manual's answer fails every candidate's check,
and no one candidate answer passes more than half the candidates' checks. So the hidden inputs are the same for every
signature of an item, and a solver of x alone can only guess among them.

Before an item is issued, admission_problem proves it fair by program: the references never raise, every nonce the
core grades with yields hidden_count(level) kept inputs within the resample bound, no one constant answer passes more
than MAX_CONSTANT_SHARE of them (the core pays only cases passed above that baseline), and every other signature of at
most k rules that the hidden inputs tell from D is told from D by some worked example too. A P59 admission may carry a
deadline; past it the refusal starts with ADMISSION_TIMEOUT.
"""

from __future__ import annotations

import hashlib
import itertools
import random
import threading
import time
from collections import Counter, OrderedDict
from collections.abc import Callable
from dataclasses import dataclass, replace

from core import world
from core.world.common import is_wrong, without
from core.world.engine import (
    DialectHooks, FamilyDef, GenerationError, JsonValue, RunCases, TaskMismatchError, WorldError, WorldTask, WorldVerdict,
    build_spec, canonical, check_level, check_seed, constant_baseline, example_inputs, graded, rng_for, statement_text,
)

P57 = 0  # the first revision (P-57): hidden inputs kept where the manual is wrong for D, so x tells which rules bind
P59 = 1  # P-59: one hidden distribution for every signature of an item (rule U), office readings, admission deadline
REVISIONS = (P57, P59)
MIN_RULES = 2  # a dialect level has at least this many droppable rules active, so the ignored set is a real choice
# The fewest unset signatures a family level keeps at P59 (P-59 review 2): an item is set only while at least this many
# are unset (not admissible: admission is only known once tried), so an x-only solver that cannot run admission guesses
# 1 in MIN_UNSET at worst (core/world/FAMILIES.md); a P59 dialect level has at least this many signatures.
MIN_UNSET = 4
WITNESS_TRIES = 60  # draws tried per other signature to find a worked example that tells it from the dialect
DRAWS_PER_CASE = 50  # the resample bound: draws per hidden case wanted before a nonce counts as short
CHECKED_NONCES = (0, 1, 2)  # the default hidden draws admission proves; the core passes the nonces it will grade with
EXAMPLES_CACHED = 64  # items whose worked examples stay cached, so a run's grading never recomputes the witnesses
# The most of one nonce's hidden cases a constant answer may pass. Measured on admitted items (P-57 review): honest
# dialects sit at 0.25 to 0.33, one-answer dialects at 0.5 to 1.0.
MAX_CONSTANT_SHARE = 0.34
# How a refusal begins when no hidden input at all tells the dialect from the manual: the ignored rules never bind
# on the inputs drawn at this level (measured: negotiation_and_allocation L30 apart, budget and cap refuse so at every
# seed), so the novelty supply retires it without trying other seeds.
NO_TELLING_INPUT = "no hidden input tells"
ADMISSION_TIMEOUT = "admission ran past its deadline"  # how a P59 refusal begins when its deadline passed first
# How a P59 refusal begins when a smaller signature answers alike on every hidden input: the novelty supply counts the
# larger as set, since issuing it would repeat the smaller one.
EQUIVALENT_SIGNATURE = "one signature with"
DIALECT_NOTE = ("## This office's dialect\n\nThis office ignores at least 1 and at most {k} of the rules above. The worked "
                "examples show what it really does: solve(x) must return what this office returns, not what the manual says.")
READINGS_NOTE = ("## This office's dialect\n\nThis office reads at least 1 and at most {k} of the rules above its own way. "
                 "Where it does, it reads them so:\n{readings}\nThe worked examples show which: solve(x) must return what "
                 "this office accepts, not what the manual says.")


class _Timeout(Exception):
    """A P59 admission's deadline passed: admission_problem turns it into an ADMISSION_TIMEOUT refusal."""


@dataclass(frozen=True)
class _Item:
    """One dialect item: the family, the base spec as stated, the office spec that answers, its signature, and the
    revision it is built under."""

    definition: FamilyDef[object]
    level: int
    seed: int
    dropped: frozenset[str]
    k: int
    base: object
    deviant: object
    revision: int = P57


def active_rules(family: str, level: int, seed: int = 0, *, revision: int = P57) -> frozenset[str]:
    """The dialect rules active in family's spec at (level, seed): its DROPPABLE at P57; at P59 its DialectHooks.rules
    (DROPPABLE when unset), none for an excluded family."""
    definition = world.family_def(family)
    spec = build_spec(definition, check_level(level), check_seed(seed))
    return _rules(definition, revision) & frozenset(getattr(spec, "mechanisms", frozenset()))


def dialect_level(family: str, practice_level: int, *, revision: int = P57) -> int | None:
    """The level a dialect of family is set at: its practice level, raised to the least level with MIN_RULES droppable
    rules active; None when no level up to the family's top has that many, or the family is ledger_only (P-58). At P59
    the least level has at least MIN_UNSET signatures, the level is capped at DialectHooks.top, and an excluded family
    has none."""
    if revision == P59:
        return _p59_level(family, practice_level)
    if world.family_def(family).ledger_only or not world.droppable_rules(family):
        return None
    top = world.family_def(family).top_level
    least = next((level for level in range(1, top + 1) if len(active_rules(family, level)) >= MIN_RULES), None)
    return None if least is None else max(practice_level, least)


def _p59_level(family: str, practice_level: int) -> int | None:
    definition = world.family_def(family)
    if definition.ledger_only or not _rules(definition, P59):
        return None
    top = _hooks(definition).top or definition.top_level
    least = next((level for level in range(1, top + 1)
                  if 2 ** len(active_rules(family, level, revision=P59)) - 1 >= MIN_UNSET), None)
    return None if least is None else min(max(practice_level, least), top)


def signatures(family: str, level: int, k: int, *, revision: int = P57) -> list[frozenset[str]]:
    """Every set of 1 to k active dialect rules at level, smallest first, then by name: the dialect supply."""
    rules = sorted(active_rules(family, level, revision=revision))
    return [frozenset(combo) for size in range(1, min(k, len(rules)) + 1) for combo in itertools.combinations(rules, size)]


def dialect_task_id(family: str, level: int, seed: int, revision: int = P57) -> str:
    """A dialect's task id: family, level, seed and revision only, never the ignored rules (P57 ids are unchanged)."""
    suffix = "" if revision == P57 else f"|r{revision}"
    digest = hashlib.sha256(f"dialect|{family}|{level}|{seed}{suffix}".encode("utf-8")).hexdigest()[:10]
    return f"{family}-dialect-L{level}-S{seed}-{digest}"


def office_spec(family: str, level: int, seed: int, dropped: frozenset[str], revision: int = P59) -> object:
    """The spec the office of signature `dropped` answers with: the base with those rules ignored, or at P59 read the
    family's own way when it has readings. Core and tests only."""
    definition = world.family_def(family)
    return _office(definition, build_spec(definition, check_level(level), check_seed(seed)), frozenset(dropped), revision)


def worked_examples(family: str, level: int, dropped: frozenset[str], seed: int, k: int, *,
                    revision: int = P57) -> list[JsonValue]:
    """The item's worked example inputs, for the core to store with an issued P59 item, so a later process states
    and grades it (issue, verify: examples=) without recomputing them. Core-only."""
    return _examples(_item(family, level, dropped, seed, k, revision=revision))


def issue(family: str, level: int, dropped: frozenset[str], seed: int, k: int, *, revision: int = P57,
          examples: list[JsonValue] | None = None) -> WorldTask:
    """The dialect task whose office departs from `dropped`, stated as departing from 1 to k rules, with the stored
    worked examples when given (worked_examples). Same arguments, same task."""
    item = _item(family, level, dropped, seed, k, revision=revision)
    task_id = dialect_task_id(family, item.level, item.seed, revision)
    text = statement_text(item.definition, item.base, answered=item.deviant, level=item.level, task_id=task_id,
                          examples=_stored_or_worked(item, examples), note=_note(item))
    return WorldTask(task_id, family, item.level, item.seed, text, item.definition.time_limit(item.level))


def verify(task: WorldTask, dropped: frozenset[str], k: int, run_cases: RunCases, nonce: int, *,
           revision: int = P57, examples: list[JsonValue] | None = None) -> WorldVerdict:
    """Grade a solution of a dialect task on fresh hidden cases from (seed, nonce), each one the base manual gets wrong;
    the verdict's baseline is what one constant answer passes there. examples: the stored worked examples, if any."""
    item = _issued_item(task, dropped, k, revision)
    cases = _cases(item, _hidden(item, _stored_or_worked(item, examples), nonce))
    if not cases:
        raise GenerationError(f"dialect of {task.family} level {item.level} seed {item.seed}: no hidden input tells it from "
                              "the manual. It should never have passed admission_problem; check the family's DROPPABLE.")
    return graded(item.definition, item.deviant, cases, run_cases)


def hidden_cases(task: WorldTask, dropped: frozenset[str], k: int, nonce: int, *,
                 revision: int = P57) -> list[tuple[JsonValue, JsonValue]]:
    """The (input, expected) pairs verify grades at nonce. Core-only: never show these to the organism."""
    item = _issued_item(task, dropped, k, revision)
    return _cases(item, _hidden(item, _examples(item), nonce))


def x_only_passes(task: WorldTask, dropped: frozenset[str], k: int, nonce: int, *, revision: int = P57) -> int:
    """How many hidden cases at nonce a solver of x alone passes (no worked example read): for each x it answers what
    most candidate signatures consistent with x answer, ties to the first in signatures order. Core and tests only."""
    return x_only_scores(task, dropped, k, nonce, revision=revision)[frozenset(dropped)]


def x_only_scores(task: WorldTask, dropped: frozenset[str], k: int, nonce: int, *,
                  revision: int = P57) -> dict[frozenset[str], int]:
    """For every candidate signature of the item, how many of its hidden inputs at nonce the x-only solver's answer
    (x_only_passes) passes under that signature's office. At P59 each input counts for at most half the candidates
    (rule U), so the solver can only guess which one the office is. Core and tests only."""
    item = _issued_item(task, dropped, k, revision)
    judge = _Judge(item)
    answers = [(x, judge.plurality(x)) for x in _hidden(item, _examples(item), nonce)]
    return {signature: sum(judge.passes(signature, x, got) for x, got in answers) for signature in judge.candidates}


def admission_problem(family: str, level: int, dropped: frozenset[str], seed: int, k: int, *,
                      nonces: tuple[int, ...] = CHECKED_NONCES, revision: int = P57,
                      deadline: float | None = None) -> str | None:
    """None when the item may be issued and graded at every one of nonces, else why not (for the core's log): the
    rules are not active, a nonce yields fewer than hidden_count(level) kept inputs, one constant answer passes
    more than MAX_CONSTANT_SHARE of a nonce's cases, the worked examples cannot tell it from another signature, or a
    reference raised. deadline (time.monotonic seconds) bounds a P59 admission: past it the refusal starts with
    ADMISSION_TIMEOUT."""
    _check_revision(revision)
    if not dropped or len(dropped) > k:
        return f"a dialect ignores 1 to {k} rules, not {len(dropped)}"
    try:
        return _problem(_item(family, level, dropped, seed, k, revision=revision), nonces, deadline if revision == P59 else None)
    except _Timeout as late:
        return f"{ADMISSION_TIMEOUT} {late}"
    except Exception as error:  # noqa: BLE001 - family code is the World's own, but a raising reference must refuse, not crash
        return f"a reference raised {type(error).__name__}: {error}"


def clear_caches() -> None:
    """Forget every cached worked example list (tests that count the work of computing them)."""
    with _EXAMPLES_LOCK:
        _EXAMPLES.clear()


def _problem(item: _Item, nonces: tuple[int, ...], deadline: float | None = None) -> str | None:
    family = item.definition.name
    if not item.dropped <= active_rules(family, item.level, item.seed, revision=item.revision):
        return f"{_named(item.dropped)} is not among the active droppable rules at level {item.level}"
    examples = _examples(item, deadline)
    if not examples:
        return "no worked example has a sound answer in this dialect"
    judge = _Judge(item, deadline) if item.revision == P59 else None  # one answer memo for every P59 check below
    sample: list[JsonValue] = []
    for nonce in nonces:
        found = _hidden(item, examples, nonce, deadline, judge)
        problem = _nonce_problem(item, found)
        if problem:
            return f"{problem} (nonce {nonce})"
        sample.extend(found)
    return _equivalent_problem(item, sample, judge, nonces) or _untold_problem(item, examples, sample, judge)


def _untold_problem(item: _Item, examples: list[JsonValue], sample: list[JsonValue], judge: _Judge | None) -> str | None:
    """Why the worked examples cannot tell the dialect from some other signature the hidden inputs tell, or None. A
    P59 judge answers from its memo and stops at its deadline."""
    for other in _others(item):
        if judge is not None:
            judge.check_deadline("telling the worked examples apart")
        tells = _teller(item, other) if judge is None else judge.teller(item.dropped, other)
        if any(tells(x) for x in sample) and not any(tells(x) for x in examples):
            return f"the worked examples cannot tell ignoring {_named(item.dropped)} from ignoring {_named(other)}"
    return None


def _equivalent_problem(item: _Item, sample: list[JsonValue], judge: _Judge | None, nonces: tuple[int, ...]) -> str | None:
    """At P59 (a judge given), a smaller signature (fewer rules, then by name) whose office and this one accept each
    other's answers on every kept input of every admission nonce is the same signature: only the smaller is admitted
    (P-59 review 2, R3), so the larger is refused only when the smaller itself is admitted at this seed and nonces."""
    if judge is None:
        return None
    own = item.dropped
    smaller = [other for other in judge.candidates if _order(other) < _order(own)]
    for other in smaller:
        judge.check_deadline("telling equivalent signatures")
        alike = all(judge.passes(own, x, judge.answer(other, x)) and judge.passes(other, x, judge.answer(own, x))
                    for x in sample)
        if alike and _problem(replace(item, dropped=other, deviant=judge.offices[other]), nonces, judge.deadline) is None:
            return f"{EQUIVALENT_SIGNATURE} {_named(other)}: their offices accept each other's answers on every hidden input"
    return None


def equivalent_to(problem: str) -> frozenset[str] | None:
    """The smaller signature an EQUIVALENT_SIGNATURE refusal names, else None (core.novelty collapses by it)."""
    if not problem.startswith(EQUIVALENT_SIGNATURE):
        return None
    named = problem[len(EQUIVALENT_SIGNATURE):].split(":", 1)[0]
    return frozenset(rule.strip() for rule in named.split(",") if rule.strip())


def _order(signature: frozenset[str]) -> tuple[int, list[str]]:
    return len(signature), sorted(signature)


def _nonce_problem(item: _Item, found: list[JsonValue]) -> str | None:
    """Why one nonce's hidden inputs cannot grade the item, or None: too few of them, or one constant answer passes
    more than MAX_CONSTANT_SHARE of them, so a share of them would pay a solver that ignores x."""
    wanted = item.definition.hidden_count(item.level)
    if not found:
        return f"{NO_TELLING_INPUT} ignoring {_named(item.dropped)} from the manual"
    if len(found) < wanted:
        return f"only {len(found)} of {wanted} hidden inputs tell ignoring {_named(item.dropped)} from the manual"
    baseline = constant_baseline(item.definition, item.deviant, _cases(item, found))
    if baseline > MAX_CONSTANT_SHARE * len(found):
        return f"one constant answer passes {baseline} of {len(found)} hidden cases ignoring {_named(item.dropped)}"
    return None


def _issued_item(task: WorldTask, dropped: frozenset[str], k: int, revision: int) -> _Item:
    """The item behind an issued task; a task whose fields or revision were edited is refused."""
    item = _item(task.family, task.level, dropped, task.seed, k, revision=revision)
    if task.task_id != dialect_task_id(task.family, item.level, item.seed, revision):
        raise TaskMismatchError(f"dialect task {task.task_id!r} does not match {task.family!r} level {item.level} seed "
                                f"{item.seed} revision {revision}. Issue it again with dialects.issue instead of editing "
                                "its fields, and grade it at the revision it was issued with.")
    return item


def _cases(item: _Item, inputs: list[JsonValue]) -> list[tuple[JsonValue, JsonValue]]:
    return [(x, item.definition.reference(item.deviant, x)) for x in inputs]


def _item(family: str, level: int, dropped: frozenset[str], seed: int, k: int, *, revision: int = P57) -> _Item:
    _check_revision(revision)
    definition = world.family_def(family)
    level, seed = check_level(level), check_seed(seed)
    base = build_spec(definition, level, seed)
    office = _office(definition, base, frozenset(dropped), revision)
    return _Item(definition, level, seed, frozenset(dropped), k, base, office, revision)


def _check_revision(revision: int) -> None:
    if revision not in REVISIONS:
        raise WorldError(f"dialect revision {revision!r} is not known. Pass dialects.P57 ({P57}) or dialects.P59 ({P59}).")


def _hooks(definition: FamilyDef[object]) -> DialectHooks[object]:
    return definition.dialect or DialectHooks()


def _rules(definition: FamilyDef[object], revision: int) -> frozenset[str]:
    """The family's dialect rules at revision: its DROPPABLE, or at P59 its hooks' rules, none when excluded."""
    hooks = _hooks(definition)
    if revision == P59 and hooks.excluded:
        return frozenset()
    if revision == P59 and hooks.rules is not None:
        return hooks.rules
    return world.droppable_rules(definition.name)


def _office(definition: FamilyDef[object], base: object, dropped: frozenset[str], revision: int) -> object:
    """The office spec of signature `dropped`: the base with those rules ignored, or read its way (P59 deviate)."""
    deviate = _hooks(definition).deviate
    if revision == P57 or deviate is None:
        return without(base, dropped)  # type: ignore[type-var]
    return deviate(base, dropped)


def _draw(item: _Item, rng: random.Random) -> JsonValue:
    """One input: the family's signature-free dialect draw at P59 when it has one, else make_input."""
    special = _hooks(item.definition).dialect_input
    if item.revision == P57 or special is None:
        return item.definition.make_input(item.base, rng)
    return special(item.base, rng)


def _note(item: _Item) -> str:
    """The dialect line: DIALECT_NOTE, or at P59 for a family with readings, every active rule's reading by name."""
    readings = _hooks(item.definition).readings
    if item.revision == P57 or _hooks(item.definition).deviate is None:
        return DIALECT_NOTE.format(k=item.k)
    rules = sorted(active_rules(item.definition.name, item.level, item.seed, revision=P59))
    missing = [rule for rule in rules if rule not in readings]
    if missing:
        raise WorldError(f"family {item.definition.name} reads {_named(frozenset(missing))} its own way but gives no "
                         "reading for them. Add one sentence per dialect rule to its DialectHooks.readings.")
    return READINGS_NOTE.format(k=item.k, readings="\n".join(f"- {readings[rule]}" for rule in rules))


def _others(item: _Item) -> list[frozenset[str]]:
    """The other signatures of at most k rules the examples must tell the dialect from."""
    return [other for other in signatures(item.definition.name, item.level, item.k, revision=item.revision)
            if other != item.dropped]


def _teller(item: _Item, other: frozenset[str]) -> Callable[[JsonValue], bool]:
    """Whether an input tells the dialect from the office of `other`: the other's answer fails grading there."""
    rival = _office(item.definition, item.base, other, item.revision)
    reference, check = item.definition.reference, item.definition.check
    return lambda x: is_wrong(check, item.deviant, x, reference(item.deviant, x), reference(rival, x))


_EXAMPLES: OrderedDict[tuple[object, ...], tuple[JsonValue, ...]] = OrderedDict()
_EXAMPLES_LOCK = threading.Lock()


def _examples(item: _Item, deadline: float | None = None) -> list[JsonValue]:
    """The item's worked example inputs (_worked), cached for the last EXAMPLES_CACHED items: they are a pure
    function of the item, so every run of an exam grades with the witnesses computed once."""
    key = (item.definition, item.level, item.seed, item.dropped, item.k, item.revision)
    with _EXAMPLES_LOCK:
        if key in _EXAMPLES:
            _EXAMPLES.move_to_end(key)
            return list(_EXAMPLES[key])
    found = tuple(_worked(item, deadline))
    with _EXAMPLES_LOCK:
        _EXAMPLES[key] = found
        while len(_EXAMPLES) > EXAMPLES_CACHED:
            _EXAMPLES.popitem(last=False)
    return list(found)


def _stored_or_worked(item: _Item, examples: list[JsonValue] | None) -> list[JsonValue]:
    """The stored worked examples when the core kept them with the item, else the item's own (_examples)."""
    return list(examples) if examples is not None else _examples(item)


def _worked(item: _Item, deadline: float | None) -> list[JsonValue]:
    """The family's own worked example inputs the dialect answers soundly, plus one witness per other signature they
    do not yet tell apart."""
    examples = [x for x in example_inputs(item.definition, item.base, item.level, item.seed) if _sound(item, x)]
    seen = {canonical(x) for x in examples}
    rng = rng_for(item.definition.name, item.level, item.seed, "dialect-witness")
    for other in _others(item):
        tells = _teller(item, other)
        if any(tells(x) for x in examples):
            continue
        for _ in range(WITNESS_TRIES):
            _check_deadline(deadline, "finding worked examples")
            x = _draw(item, rng)
            if canonical(x) not in seen and _sound(item, x) and tells(x):
                examples.append(x)
                seen.add(canonical(x))
                break
    return examples


def _sound(item: _Item, x: JsonValue) -> bool:
    """Whether the dialect's own answer for x passes its own grading: a base input can leave the deviant spec with no
    valid answer (a plan that no longer exists), which is never shown or graded."""
    answer = item.definition.reference(item.deviant, x)
    return not is_wrong(item.definition.check, item.deviant, x, answer, answer)


def _hidden(item: _Item, examples: list[JsonValue], nonce: int, deadline: float | None = None,
            judge: _Judge | None = None) -> list[JsonValue]:
    """Up to hidden_count(level) fresh inputs from (seed, nonce), none a worked example, each one the keep rule holds
    for (_keeper, or the given P59 judge's); fewer when the resample bound runs out first."""
    keeps = _keeper(item) if judge is None else judge.keeps
    wanted = item.definition.hidden_count(item.level)
    rng = rng_for(item.definition.name, item.level, item.seed, "dialect-hidden", nonce)
    seen, found = {canonical(x) for x in examples}, []
    for _ in range(wanted * DRAWS_PER_CASE):
        _check_deadline(deadline, f"drawing hidden inputs at nonce {nonce}")
        x = _draw(item, rng)
        key = canonical(x)
        if key not in seen and keeps(x):
            found.append(x)
            if len(found) == wanted:
                break
        seen.add(key)
    return found


def _keeper(item: _Item) -> Callable[[JsonValue], bool]:
    """Which drawn inputs are hidden: at P57 the ones the manual gets wrong for the dialect and the dialect answers
    soundly; at P59 the ones rule U keeps, whatever the dialect (_Judge.keeps)."""
    if item.revision == P59:
        return _Judge(item).keeps
    tells_manual = _teller(item, frozenset())
    return lambda x: tells_manual(x) and _sound(item, x)


def _check_deadline(deadline: float | None, doing: str) -> None:
    if deadline is not None and time.monotonic() >= deadline:
        raise _Timeout(f"while {doing}")


class _Judge:
    """The candidate signatures of an item (every set of 1 to k of its active rules) with their office specs, their
    answers memoised per (signature, input), and the admission deadline its slow checks stop at (None: no bound)."""

    def __init__(self, item: _Item, deadline: float | None = None) -> None:
        self.definition = item.definition
        self.base = item.base
        self.deadline = deadline
        self.candidates = signatures(item.definition.name, item.level, item.k, revision=item.revision)
        self.offices = {other: _office(item.definition, item.base, other, item.revision) for other in self.candidates}
        self.separation = max(1, len(self.candidates) // 2)
        self._answers: dict[tuple[frozenset[str], str], JsonValue] = {}

    def check_deadline(self, doing: str) -> None:
        _check_deadline(self.deadline, doing)

    def teller(self, own: frozenset[str], other: frozenset[str]) -> Callable[[JsonValue], bool]:
        """Whether an input tells the office of own from the office of other: other's answer fails own's grading there
        (as _teller, from the memo)."""
        return lambda x: not self.passes(own, x, self.answer(other, x))

    def answer(self, signature: frozenset[str], x: JsonValue) -> JsonValue:
        key = (signature, canonical(x))
        if key not in self._answers:
            self._answers[key] = self.definition.reference(self.offices[signature], x)
        return self._answers[key]

    def passes(self, signature: frozenset[str], x: JsonValue, got: JsonValue) -> bool:
        """Whether got passes the office of signature's grading for x."""
        return not is_wrong(self.definition.check, self.offices[signature], x, self.answer(signature, x), got)

    def consistent(self, signature: frozenset[str], x: JsonValue, manual: JsonValue) -> bool:
        """Whether x could be hidden for signature: its office answers soundly and the manual's answer fails there."""
        return self.passes(signature, x, self.answer(signature, x)) and not self.passes(signature, x, manual)

    def keeps(self, x: JsonValue) -> bool:
        """Rule U: every candidate is consistent with x (smallest first, stopping at the first that is not) and no one
        candidate answer passes more than `separation` candidates' checks."""
        manual = self.definition.reference(self.base, x)
        if not all(self.consistent(signature, x, manual) for signature in self.candidates):
            return False
        if self.definition.check is None:  # exact answers: an answer passes exactly the candidates that give it
            given = Counter(canonical(self.answer(signature, x)) for signature in self.candidates)
            return max(given.values()) <= self.separation
        answers = {canonical(self.answer(signature, x)): self.answer(signature, x) for signature in self.candidates}
        return all(self._separates(x, got) for got in answers.values())

    def _separates(self, x: JsonValue, got: JsonValue) -> bool:
        """Whether got passes at most `separation` candidates' checks; the deadline is checked per answer, as one
        input's votes at every rule take seconds."""
        self.check_deadline("separating candidate answers")
        return self.votes(x, got) <= self.separation

    def votes(self, x: JsonValue, got: JsonValue, among: list[frozenset[str]] | None = None) -> int:
        """How many candidates (or of `among`) got passes the checks of."""
        return sum(self.passes(signature, x, got) for signature in (self.candidates if among is None else among))

    def plurality(self, x: JsonValue) -> JsonValue:
        """The answer of a solver of x alone: of the candidates consistent with x, the answer most of them accept, ties
        to the first in signatures order."""
        manual = self.definition.reference(self.base, x)
        consistent = [signature for signature in self.candidates if self.consistent(signature, x, manual)]
        answers = [self.answer(signature, x) for signature in consistent]
        return max(answers, key=lambda got: self.votes(x, got, consistent), default=None)


def _named(rules: frozenset[str]) -> str:
    return ", ".join(sorted(rules))
