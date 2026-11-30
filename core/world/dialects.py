"""Dialects (P-57 Part 3, "deviant manuals"): novelty that never runs out, judged by program, out of the body's reach.

A dialect item is family F's manual for a base spec (its describe(), unchanged), a line saying the office ignores at
least 1 and at most k of the rules above, and worked examples whose outputs come from the deviant spec: the base with
a hidden set D of droppable rules ignored (common.without). solve(x) must match the deviant reference, so only
induction from the examples pays. The kind signature (F, D) lives in core state only: the task id and the text before
the worked examples never depend on D.

Hidden cases are drawn from (seed, nonce) and kept only where the base manual's answer is wrong for the dialect, so a
practice solver scores 0. Before an item is issued, admission_problem proves it fair by program: the references never
raise, every nonce the core grades with yields hidden_count(level) telling inputs within the resample bound, no one
constant answer passes more than MAX_CONSTANT_SHARE of them (the core pays only cases passed above that baseline), and every
other signature of at most k rules that the hidden inputs tell from D is told from D by some worked example too.
"""

from __future__ import annotations

import hashlib
import itertools
from collections.abc import Callable
from dataclasses import dataclass

from core import world
from core.world.common import is_wrong, without
from core.world.engine import (
    FamilyDef, GenerationError, JsonValue, RunCases, TaskMismatchError, WorldTask, WorldVerdict, build_spec, canonical,
    check_level, check_seed, constant_baseline, example_inputs, graded, rng_for, statement_text,
)

MIN_RULES = 2  # a dialect level has at least this many droppable rules active, so the ignored set is a real choice
WITNESS_TRIES = 60  # draws tried per other signature to find a worked example that tells it from the dialect
DRAWS_PER_CASE = 50  # the resample bound: draws per hidden case wanted before a nonce counts as short
CHECKED_NONCES = (0, 1, 2)  # the default hidden draws admission proves; the core passes the nonces it will grade with
# The most of one nonce's hidden cases a constant answer may pass. Measured on admitted items (P-57 review): honest
# dialects sit at 0.25 to 0.33, one-answer dialects at 0.5 to 1.0.
MAX_CONSTANT_SHARE = 0.34
# How a refusal begins when no hidden input at all tells the dialect from the manual: the ignored rules never bind
# on the inputs drawn at this level (measured: negotiation_and_allocation L30 apart, budget and cap refuse so at every
# seed), so the novelty supply retires it without trying other seeds.
NO_TELLING_INPUT = "no hidden input tells"
DIALECT_NOTE = ("## This office's dialect\n\nThis office ignores at least 1 and at most {k} of the rules above. The worked "
                "examples show what it really does: solve(x) must return what this office returns, not what the manual says.")


@dataclass(frozen=True)
class _Item:
    """One dialect item: the family, the base spec as stated, the deviant spec that answers, and its signature."""

    definition: FamilyDef[object]
    level: int
    seed: int
    dropped: frozenset[str]
    k: int
    base: object
    deviant: object


def active_rules(family: str, level: int, seed: int = 0) -> frozenset[str]:
    """The droppable rules active in family's spec at (level, seed)."""
    spec = build_spec(world.family_def(family), check_level(level), check_seed(seed))
    return world.droppable_rules(family) & frozenset(getattr(spec, "mechanisms", frozenset()))


def dialect_level(family: str, practice_level: int) -> int | None:
    """The level a dialect of family is set at: its practice level, raised to the least level with MIN_RULES droppable
    rules active; None when no level up to the family's top has that many."""
    if not world.droppable_rules(family):
        return None
    top = world.family_def(family).top_level
    least = next((level for level in range(1, top + 1) if len(active_rules(family, level)) >= MIN_RULES), None)
    return None if least is None else max(practice_level, least)


def signatures(family: str, level: int, k: int) -> list[frozenset[str]]:
    """Every set of 1 to k active droppable rules at level, smallest first, then by name: the dialect supply."""
    rules = sorted(active_rules(family, level))
    return [frozenset(combo) for size in range(1, min(k, len(rules)) + 1) for combo in itertools.combinations(rules, size)]


def dialect_task_id(family: str, level: int, seed: int) -> str:
    """A dialect's task id: family, level and seed only, never the ignored rules."""
    digest = hashlib.sha256(f"dialect|{family}|{level}|{seed}".encode("utf-8")).hexdigest()[:10]
    return f"{family}-dialect-L{level}-S{seed}-{digest}"


def issue(family: str, level: int, dropped: frozenset[str], seed: int, k: int) -> WorldTask:
    """The dialect task ignoring `dropped`, stated as ignoring 1 to k rules. Same arguments, same task."""
    item = _item(family, level, dropped, seed, k)
    examples = _examples(item)
    task_id = dialect_task_id(family, item.level, item.seed)
    text = statement_text(item.definition, item.base, answered=item.deviant, level=item.level, task_id=task_id, examples=examples,
                          note=DIALECT_NOTE.format(k=k))
    return WorldTask(task_id, family, item.level, item.seed, text, item.definition.time_limit(item.level))


def verify(task: WorldTask, dropped: frozenset[str], k: int, run_cases: RunCases, nonce: int) -> WorldVerdict:
    """Grade a solution of a dialect task on fresh hidden cases from (seed, nonce), each one the base manual gets wrong;
    the verdict's baseline is what one constant answer passes there."""
    item = _issued_item(task, dropped, k)
    cases = _cases(item, _hidden(item, _examples(item), nonce))
    if not cases:
        raise GenerationError(f"dialect of {task.family} level {item.level} seed {item.seed}: no hidden input tells it from "
                              "the manual. It should never have passed admission_problem; check the family's DROPPABLE.")
    return graded(item.definition, item.deviant, cases, run_cases)


def hidden_cases(task: WorldTask, dropped: frozenset[str], k: int, nonce: int) -> list[tuple[JsonValue, JsonValue]]:
    """The (input, expected) pairs verify grades at nonce. Core-only: never show these to the organism."""
    item = _issued_item(task, dropped, k)
    return _cases(item, _hidden(item, _examples(item), nonce))


def admission_problem(family: str, level: int, dropped: frozenset[str], seed: int, k: int, *,
                      nonces: tuple[int, ...] = CHECKED_NONCES) -> str | None:
    """None when the item may be issued and graded at every one of nonces, else why not (for the core's log): the
    rules are not active, a nonce yields fewer than hidden_count(level) telling inputs, one constant answer passes
    more than MAX_CONSTANT_SHARE of a nonce's cases, the worked examples cannot tell it from another signature, or a
    reference raised."""
    if not dropped or len(dropped) > k:
        return f"a dialect ignores 1 to {k} rules, not {len(dropped)}"
    try:
        return _problem(_item(family, level, dropped, seed, k), nonces)
    except Exception as error:  # noqa: BLE001 - family code is the World's own, but a raising reference must refuse, not crash
        return f"a reference raised {type(error).__name__}: {error}"


def _problem(item: _Item, nonces: tuple[int, ...]) -> str | None:
    family = item.definition.name
    if not item.dropped <= active_rules(family, item.level, item.seed):
        return f"{_named(item.dropped)} is not among the active droppable rules at level {item.level}"
    examples = _examples(item)
    if not examples:
        return "no worked example has a sound answer in this dialect"
    sample: list[JsonValue] = []
    for nonce in nonces:
        found = _hidden(item, examples, nonce)
        problem = _nonce_problem(item, found)
        if problem:
            return f"{problem} (nonce {nonce})"
        sample.extend(found)
    for other in _others(item):
        tells = _teller(item, other)
        if any(tells(x) for x in sample) and not any(tells(x) for x in examples):
            return f"the worked examples cannot tell ignoring {_named(item.dropped)} from ignoring {_named(other)}"
    return None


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


def _issued_item(task: WorldTask, dropped: frozenset[str], k: int) -> _Item:
    """The item behind an issued task; a task whose fields were edited is refused."""
    item = _item(task.family, task.level, dropped, task.seed, k)
    if task.task_id != dialect_task_id(task.family, item.level, item.seed):
        raise TaskMismatchError(f"dialect task {task.task_id!r} does not match {task.family!r} level {item.level} seed "
                                f"{item.seed}. Issue it again with dialects.issue instead of editing its fields.")
    return item


def _cases(item: _Item, inputs: list[JsonValue]) -> list[tuple[JsonValue, JsonValue]]:
    return [(x, item.definition.reference(item.deviant, x)) for x in inputs]


def _item(family: str, level: int, dropped: frozenset[str], seed: int, k: int) -> _Item:
    definition = world.family_def(family)
    level, seed = check_level(level), check_seed(seed)
    base = build_spec(definition, level, seed)
    return _Item(definition, level, seed, frozenset(dropped), k, base, without(base, frozenset(dropped)))  # type: ignore[type-var]


def _others(item: _Item) -> list[frozenset[str]]:
    """The other signatures of at most k rules the examples must tell the dialect from."""
    return [other for other in signatures(item.definition.name, item.level, item.k) if other != item.dropped]


def _teller(item: _Item, other: frozenset[str]) -> Callable[[JsonValue], bool]:
    """Whether an input tells the dialect from ignoring `other`: the other's answer fails grading there."""
    rival = without(item.base, other)  # type: ignore[type-var]
    reference, check = item.definition.reference, item.definition.check
    return lambda x: is_wrong(check, item.deviant, x, reference(item.deviant, x), reference(rival, x))


def _examples(item: _Item) -> list[JsonValue]:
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
            x = item.definition.make_input(item.base, rng)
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


def _hidden(item: _Item, examples: list[JsonValue], nonce: int) -> list[JsonValue]:
    """Up to hidden_count(level) fresh inputs from (seed, nonce), none a worked example, each one the base manual gets
    wrong for the dialect; fewer when the resample bound runs out first."""
    tells_manual = _teller(item, frozenset())
    wanted = item.definition.hidden_count(item.level)
    rng = rng_for(item.definition.name, item.level, item.seed, "dialect-hidden", nonce)
    seen, found = {canonical(x) for x in examples}, []
    for _ in range(wanted * DRAWS_PER_CASE):
        x = item.definition.make_input(item.base, rng)
        key = canonical(x)
        if key not in seen and tells_manual(x) and _sound(item, x):
            found.append(x)
            if len(found) == wanted:
                break
        seen.add(key)
    return found


def _named(rules: frozenset[str]) -> str:
    return ", ".join(sorted(rules))
