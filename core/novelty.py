"""Novelty supply (P-57 Part 3): what a novelty sitting sets under world.novelty_supply "dialects", from state/world.json.

Never-met reserved families still come first (core.exams draws them). The rest of a sitting is dialect items
(core.world.dialects) of practice families, released ones included: least recently novel family first, one item per
family per sitting. Each item carries the nonces its runs are graded at, and admission proves those very nonces. A
signature (family, ignored rules) is set once, then retired in NOVELTY_SEEN; a voided sitting gives it back. Each
family starts at K_START rules ignored at most, raised by one when its pool at that bound is spent, so the pool grows
with the rules a family's level unlocks. A signature admission refuses at SEED_TRIES seeds is kept in NOVELTY_UNUSABLE
for that level and logged, never set. A sitting tries at most ADMISSIONS_PER_SITTING admissions, so a family whose
checker accepts relaxed answers cannot stall a wake.

world.admissible_dialects (P-59, the default) sets revision P59 items instead: the signature is drawn uniformly (secrets)
among the unset ones, and only while at least dialects.MIN_UNSET of them are unset at the family level, so the order
of past items predicts nothing and an x-only solver guesses among at least MIN_UNSET. Refusals and k bounds are keyed
with "#r1", so every P-57 refusal gets one fresh chance while nothing set is set again. Each admission gets its own
slice of the sitting and none starts with less than a slice left; a timeout in a slice the sitting's end did not clip
is counted (NOVELTY_TIMEOUTS) and retires the signature at SEED_TRIES. A signature equivalent at every one of
SEED_TRIES seeds to a smaller one that is not retired counts as set (NOVELTY_COLLAPSED). Off: the P-57 supply exactly.
"""

from __future__ import annotations

import logging
import random
import secrets
import time
from collections import Counter
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

from core import world
from core.exam_staged import STAGED
from core.exam_tasks import RELIABILITY_RUNS
from core.world import dialects

K_START = 2  # a family's first dialects ignore 1 or 2 of its rules
DIALECTS_KEPT = 30  # dialect meetings the gauge reports over
ADMISSIONS_PER_SITTING = 36  # admissions one sitting may try: 12 signatures at SEED_TRIES seeds each
SEED_TRIES = 3  # seeds a signature is tried at before admission's refusal retires it at its level
# The most seconds one novelty sitting spends admitting dialect items (owner-visible; admission runs inside open_exam,
# under the exam lock the dashboard and the Driver read through). Past it the sitting sets what it has.
SITTING_SECONDS = 90.0
# A P59 admission may use at most SITTING_SECONDS / this, so one slow family cannot starve the others (P-59 R2).
ADMISSIONS_PER_SITTING_SLICES = 6
NOVELTY_SEEN = "novelty_seen"  # signature key -> the exam that set it
NOVELTY_UNUSABLE = "novelty_unusable"  # "<signature key>@<level>" admission refused ("...#r1" at P59)
NOVELTY_K = "novelty_k"  # family -> the most rules its dialects ignore now ("<family>#r1" at P59)
NOVELTY_DIALECTS = "novelty_dialects"  # the last DIALECTS_KEPT dialect meetings
NOVELTY_TIMEOUTS = "novelty_timeouts"  # "<signature key>@<level>#r1" -> P59 admissions that ran past their slice
# "<signature key>@<level>#r1" of P59 signatures equivalent at SEED_TRIES seeds to a smaller one: they count as set but
# never enter NOVELTY_SEEN, whose exams order the families by staleness
NOVELTY_COLLAPSED = "novelty_collapsed"
P59_KEY = f"#r{dialects.P59}"  # how a P59 refusal key and k bound key end; P-57 keys stay as they were
EMPTY_POOL_TEXT = ("No novelty is left to set: every family has been met and every dialect item has been set, so this "
                   "exam is a practice exam.")
_CHOOSER = secrets.SystemRandom()  # draws a P59 signature among the unset ones; never the exam's rng

log = logging.getLogger("organism.novelty")


@dataclass(frozen=True)
class Item:
    """One dialect item to set: the family, its level, the rules ignored, the bound the statement names, the seed."""

    family: str
    level: int
    dropped: frozenset[str]
    k: int
    seed: int
    nonces: tuple[int, ...] = ()  # the nonces its runs are graded at, each proven at admission
    revision: int = dialects.P57  # the dialect revision it is stated and graded by (P-59)


@dataclass
class _Sitting:
    """One sitting's draw: its random source, the admissions it may still try, when it must stop trying
    (time.monotonic seconds), and its exam."""

    rng: random.Random
    budget: int
    deadline: float
    exam: int = 0

    def spent(self) -> bool:
        """Whether the sitting may try no more admissions: its budget is used or its SITTING_SECONDS are up."""
        return self.budget <= 0 or time.monotonic() >= self.deadline

    def full_slice_left(self) -> bool:
        """Whether a whole P59 admission slice still fits before the sitting's end; else no admission starts."""
        return self.deadline - time.monotonic() >= _slice_seconds()

    def slice_end(self) -> tuple[float, bool]:
        """When one P59 admission must stop (its own slice, never past the sitting's end) and whether the sitting's end
        clipped it: a timeout in a clipped slice says nothing about the signature, so it is not counted."""
        end = time.monotonic() + _slice_seconds()
        return min(self.deadline, end), self.deadline < end


def practice_names(data: Mapping[str, object]) -> list[str]:
    """The practice families of a state/world.json record: the never-reserved ones, and every registered reserved family
    released into practice (its "released" list) or met at a novelty sitting, which core.exams releases at its next
    load. staged_build keeps its own chain and is never released. A ledger_only family (long_memory) is one exactly when
    its row exists: ExamBook's flag branch is the row's only creator (P-58)."""
    released, met, rows = data.get("released"), data.get("reserved"), data.get("families")
    names = {*(released if isinstance(released, list) else ()), *(met if isinstance(met, dict) else ())}
    reserved = [name for name in world.families("reserved") if name in names and name != STAGED]
    ledger = [name for name in world.families() if world.family_def(name).ledger_only and isinstance(rows, dict) and name in rows]
    return sorted({*world.families("practice"), *reserved, *ledger})


def signature_key(family: str, dropped: frozenset[str]) -> str:
    return f"{family}:{','.join(sorted(dropped))}"


def every_signature(data: Mapping[str, object], *, admissible: bool) -> list[tuple[str, int, frozenset[str]]]:
    """(family, level, ignored rules) of every dialect item at each practice family's current dialect level, of the
    revision world.admissible_dialects chooses: every set of its active dialect rules."""
    revision = _revision(admissible)
    return [(family, level, dropped) for family, level in _levels(data, revision).items()
            for dropped in dialects.signatures(family, level, len(dialects.active_rules(family, level, revision=revision)),
                                               revision=revision)]


def supply_left(data: Mapping[str, object], *, admissible: bool) -> int:
    """Dialect items still to set (every_signature), less those set already and those admission refused there; under
    world.admissible_dialects a family level keeps its last MIN_UNSET - 1 unset, so they never count."""
    revision, seen, unusable = _revision(admissible), _seen(data), _retired(data)
    unset = [family for family, level, dropped in every_signature(data, admissible=admissible)
             if _is_unset(seen, unusable, family, dropped, level, revision=revision)]
    if not admissible:
        return len(unset)
    return sum(max(0, count - dialects.MIN_UNSET + 1) for count in Counter(unset).values())


def pick(data: dict[str, object], count: int, rng: random.Random, taken: set[str], exam: int, *,
         admissible: bool) -> list[Item]:
    """Up to count dialect items for exam, from families not in taken, each retired in data as it is chosen: P59 items
    under world.admissible_dialects, else P57 ones."""
    chosen: list[Item] = []
    sitting = _Sitting(rng, ADMISSIONS_PER_SITTING, time.monotonic() + SITTING_SECONDS, exam)
    next_item: Callable[[dict[str, object], str, _Sitting], Item | None] = _next_p59_item if admissible else _next_item
    for family in _by_staleness(data, _revision(admissible)):
        if len(chosen) == count or sitting.spent():
            break
        item = None if family in taken else next_item(data, family, sitting)
        if item is not None:
            data.setdefault(NOVELTY_SEEN, {})[signature_key(family, item.dropped)] = exam  # type: ignore[index]
            chosen.append(item)
    if len(chosen) < count and sitting.budget > 0 and sitting.spent():
        log.info("exam %d: the novelty sitting stopped admitting after %.0f s with %d of %d dialect items; it sets what "
                 "it has", exam, SITTING_SECONDS, len(chosen), count)
    return chosen


def record_meeting(data: dict[str, object], exam: int, family: str, share: float, passed: bool) -> None:
    """Count one dialect item's meeting for the gauge (the last DIALECTS_KEPT)."""
    meetings = [*_meetings(data), {"exam": exam, "family": family, "share": share, "passed": passed}]
    data[NOVELTY_DIALECTS] = meetings[-DIALECTS_KEPT:]


def give_back(data: dict[str, object], exam: int, family: str, dropped: frozenset[str]) -> None:
    """A voided sitting's dialect item waits to be set again and its meeting no longer counts."""
    data[NOVELTY_SEEN] = {key: number for key, number in _seen(data).items() if key != signature_key(family, dropped)}
    data[NOVELTY_DIALECTS] = [row for row in _meetings(data) if not (row.get("exam") == exam and row.get("family") == family)]


def gauge(data: Mapping[str, object], *, admissible: bool) -> dict[str, object]:
    """The dialects line of the novelty gauge: meetings over the last DIALECTS_KEPT, their first-meeting pass rate, and
    the items still to set."""
    meetings = _meetings(data)
    passed = sum(bool(row.get("passed")) for row in meetings)
    rate = round(passed / len(meetings), 3) if meetings else None
    return {"meetings": len(meetings), "first_meeting_pass_rate": rate, "supply_left": supply_left(data, admissible=admissible)}


def _revision(admissible: bool) -> int:
    return dialects.P59 if admissible else dialects.P57


def _slice_seconds() -> float:
    return SITTING_SECONDS / ADMISSIONS_PER_SITTING_SLICES


def _next_item(data: dict[str, object], family: str, sitting: _Sitting) -> Item | None:
    """The family's first unset signature, smallest first in a seeded order, that admission accepts at some seed,
    raising its bound when the pool at it is spent."""
    level = _levels(data, dialects.P57).get(family)
    if level is None:
        return None
    bounds: dict[str, int] = data.setdefault(NOVELTY_K, {})  # type: ignore[assignment]
    while True:
        k = int(bounds.get(family, K_START))
        for dropped in _unset(data, family, level, k, sitting.rng):
            item = _admitted(data, sitting, Item(family, level, dropped, k, 0))
            if item is not None or sitting.spent():
                return item
        if k >= len(dialects.active_rules(family, level)):
            return None
        bounds[family] = k + 1


def _next_p59_item(data: dict[str, object], family: str, sitting: _Sitting) -> Item | None:
    """A P59 item of family: a signature drawn uniformly among its unset ones at its bound, while at least MIN_UNSET
    are unset there (else the bound rises, and at all its rules the family level sets nothing more), tried until
    admission settles it (admitted, timed out) or the sitting is spent."""
    level = _levels(data, dialects.P59).get(family)
    if level is None:
        return None
    bounds: dict[str, int] = data.setdefault(NOVELTY_K, {})  # type: ignore[assignment]
    key, rules = family + P59_KEY, len(dialects.active_rules(family, level, revision=dialects.P59))
    while not sitting.spent():
        k = int(bounds.get(key, K_START))
        pool = _unset_p59(data, family, level, k)
        if len(pool) < dialects.MIN_UNSET:
            if k >= rules:
                return None
            bounds[key] = k + 1
            continue
        signature = Item(family, level, _CHOOSER.choice(pool), k, 0, revision=dialects.P59)
        item, settled = _admitted_p59(data, sitting, signature)
        if settled:
            return item
    return None


def _admitted(data: dict[str, object], sitting: _Sitting, signature: Item) -> Item | None:
    """signature at the first of SEED_TRIES fresh seeds admission accepts, each tried on the nonces it would be graded
    with; retired at its level (NOVELTY_UNUSABLE, logged) when every seed is refused, as a refusal can hang on the
    seed, or at once when no hidden input told it from the manual (dialects.NO_TELLING_INPUT), which no seed changes.
    None when refused or when the sitting is spent first (then it is tried again at a later sitting). The seed comes
    from the sitting's rng; the graded nonces from secrets, so nothing the organism can observe predicts them."""
    problem, tries = "", 0
    while tries < SEED_TRIES and not problem.startswith(dialects.NO_TELLING_INPUT):
        if sitting.spent():
            return None
        tries += 1
        item, problem = _attempt(sitting, signature)
        if not problem:
            return item
    _retire(data, signature, tries, problem)
    return None


def _admitted_p59(data: dict[str, object], sitting: _Sitting, signature: Item) -> tuple[Item | None, bool]:
    """As _admitted for a P59 signature, each seed within its own slice of the sitting, and whether that settles the
    family for this sitting: admitted, timed out (counted unless the sitting's end clipped its slice, retired at
    SEED_TRIES timeouts) or the sitting spent, or less than a full slice left in it. Else it was refused at every seed
    tried and is collapsed or retired (_settle_refused); then the family tries another."""
    problems: list[str] = []
    while len(problems) < SEED_TRIES and not (problems and problems[-1].startswith(dialects.NO_TELLING_INPUT)):
        if sitting.spent() or not sitting.full_slice_left():
            return None, True
        end, clipped = sitting.slice_end()
        item, problem = _attempt(sitting, signature, end)
        if not problem:
            return item, True
        if problem.startswith(dialects.ADMISSION_TIMEOUT):
            if not clipped:
                _timed_out(data, signature, problem)
            return None, True
        problems.append(problem)
    _settle_refused(data, signature, problems)
    return None, False


def _settle_refused(data: dict[str, object], signature: Item, problems: list[str]) -> None:
    """A P59 signature refused at every seed tried: collapsed (NOVELTY_COLLAPSED, never NOVELTY_SEEN, so staleness
    is untouched) when every one of SEED_TRIES seeds found it equivalent to a smaller signature that is not retired
    at its level, else retired like any refusal."""
    smaller = [dialects.equivalent_to(problem) for problem in problems]
    retired = _retired(data)
    admissible = [other is not None and _refusal_key(signature.family, other, signature.level, signature.revision) not in retired
                  for other in smaller]
    if len(problems) < SEED_TRIES or not all(admissible):
        _retire(data, signature, len(problems), problems[-1])
        return
    data.setdefault(NOVELTY_COLLAPSED, []).append(  # type: ignore[attr-defined]
        _refusal_key(signature.family, signature.dropped, signature.level, signature.revision))
    log.info("dialect %s at level %d counts as set: at %d seeds %s", signature_key(signature.family, signature.dropped),
             signature.level, len(problems), problems[-1])


def _attempt(sitting: _Sitting, signature: Item, deadline: float | None = None) -> tuple[Item, str]:
    """signature at a fresh seed and fresh secret nonces, and admission's refusal there ("" when admitted). A P59
    admission carries its revision and deadline; a P57 one is asked exactly as before P-59."""
    sitting.budget -= 1
    item = replace(signature, seed=sitting.rng.randrange(2 ** 31),
                   nonces=tuple(secrets.randbits(62) for _ in range(RELIABILITY_RUNS)))
    p59 = {"revision": item.revision, "deadline": deadline} if item.revision == dialects.P59 else {}
    problem = dialects.admission_problem(item.family, item.level, item.dropped, item.seed, item.k, nonces=item.nonces,
                                         **p59)  # type: ignore[arg-type]
    return item, problem or ""


def _retire(data: dict[str, object], signature: Item, tries: int, problem: str) -> None:
    data.setdefault(NOVELTY_UNUSABLE, []).append(  # type: ignore[attr-defined]
        _refusal_key(signature.family, signature.dropped, signature.level, signature.revision))
    log.info("dialect %s at level %d is never set: refused at %d seeds, last because %s",
             signature_key(signature.family, signature.dropped), signature.level, tries, problem)


def _timed_out(data: dict[str, object], signature: Item, problem: str) -> None:
    """Count one admission past its slice; at SEED_TRIES of them the signature is retired like a refusal."""
    key = _refusal_key(signature.family, signature.dropped, signature.level, signature.revision)
    counts: dict[str, int] = data.setdefault(NOVELTY_TIMEOUTS, {})  # type: ignore[assignment]
    counts[key] = int(counts.get(key, 0)) + 1
    if counts[key] >= SEED_TRIES:
        _retire(data, signature, counts[key], problem)
        return
    log.info("dialect %s at level %d ran past its admission slice (%d of %d); it is tried again at a later sitting",
             signature_key(signature.family, signature.dropped), signature.level, counts[key], SEED_TRIES)


def _unset(data: Mapping[str, object], family: str, level: int, k: int, rng: random.Random) -> list[frozenset[str]]:
    """The family's signatures not set yet and not retired at level: smallest ignored set first, each size in an order
    rng shuffles, so no rule's dialects always come first."""
    seen, unusable = _seen(data), _retired(data)
    unset = [dropped for dropped in dialects.signatures(family, level, k)
             if _is_unset(seen, unusable, family, dropped, level, revision=dialects.P57)]
    rng.shuffle(unset)
    return sorted(unset, key=len)


def _unset_p59(data: Mapping[str, object], family: str, level: int, k: int) -> list[frozenset[str]]:
    """The family's P59 signatures of at most k rules not set yet and not retired at level, in signatures order."""
    seen, unusable = _seen(data), _retired(data)
    return [dropped for dropped in dialects.signatures(family, level, k, revision=dialects.P59)
            if _is_unset(seen, unusable, family, dropped, level, revision=dialects.P59)]


def _is_unset(seen: Mapping[str, int], unusable: set[str], family: str, dropped: frozenset[str], level: int, *,
              revision: int) -> bool:
    return signature_key(family, dropped) not in seen and _refusal_key(family, dropped, level, revision) not in unusable


def _by_staleness(data: Mapping[str, object], revision: int) -> list[str]:
    """Practice families with dialects, least recently set one first."""
    last: dict[str, int] = {}
    for key, exam in _seen(data).items():
        family = key.split(":", 1)[0]
        last[family] = max(last.get(family, -1), int(exam))
    return sorted(_levels(data, revision), key=lambda family: (last.get(family, -1), family))


def _levels(data: Mapping[str, object], revision: int) -> dict[str, int]:
    """Each practice family with dialects and the level its dialects are set at (core.world.dialects.dialect_level)."""
    rows = data.get("families")
    rows = rows if isinstance(rows, dict) else {}
    levels: dict[str, int] = {}
    for family in practice_names(data):
        row = rows.get(family)
        practice = row.get("level") if isinstance(row, dict) else 1
        level = dialects.dialect_level(family, practice if isinstance(practice, int) and practice >= 1 else 1, revision=revision)
        if level is not None:
            levels[family] = level
    return levels


def _refusal_key(family: str, dropped: frozenset[str], level: int, revision: int = dialects.P57) -> str:
    return f"{signature_key(family, dropped)}@{level}" + (P59_KEY if revision == dialects.P59 else "")


def _seen(data: Mapping[str, object]) -> dict[str, int]:
    seen = data.get(NOVELTY_SEEN)
    return seen if isinstance(seen, dict) else {}


def _unusable(data: Mapping[str, object]) -> list[str]:
    refused = data.get(NOVELTY_UNUSABLE)
    return refused if isinstance(refused, list) else []


def _collapsed(data: Mapping[str, object]) -> list[str]:
    collapsed = data.get(NOVELTY_COLLAPSED)
    return collapsed if isinstance(collapsed, list) else []


def _retired(data: Mapping[str, object]) -> set[str]:
    """Every refusal key no item is set at: refused (NOVELTY_UNUSABLE) or collapsed into a smaller signature."""
    return {*_unusable(data), *_collapsed(data)}


def _meetings(data: Mapping[str, object]) -> list[dict[str, object]]:
    meetings = data.get(NOVELTY_DIALECTS)
    return [row for row in meetings if isinstance(row, dict)] if isinstance(meetings, list) else []
