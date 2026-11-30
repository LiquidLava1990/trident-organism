"""Novelty supply (P-57 Part 3): what a novelty sitting sets under world.novelty_supply "dialects", from state/world.json.

Never-met reserved families still come first (core.exams draws them). The rest of a sitting is dialect items
(core.world.dialects) of practice families, released ones included: least recently novel family first, smallest
ignored set first (each size in a seeded order), one item per family per sitting. Each item carries the nonces its runs
are graded at, and admission proves those very nonces. A signature (family, ignored rules) is set once, then retired in
NOVELTY_SEEN; a voided sitting gives it back. Each family starts at K_START rules ignored at most, raised by one when
its pool at that bound is spent, so the pool grows with the rules a family's level unlocks. A signature admission
refuses at SEED_TRIES seeds is kept in NOVELTY_UNUSABLE for that level and logged, never set. A sitting tries at most
ADMISSIONS_PER_SITTING admissions, so a family whose checker accepts relaxed answers cannot stall a wake.
"""

from __future__ import annotations

import logging
import random
import secrets
import time
from collections.abc import Mapping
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
NOVELTY_SEEN = "novelty_seen"  # signature key -> the exam that set it
NOVELTY_UNUSABLE = "novelty_unusable"  # "<signature key>@<level>" admission refused
NOVELTY_K = "novelty_k"  # family -> the most rules its dialects ignore now
NOVELTY_DIALECTS = "novelty_dialects"  # the last DIALECTS_KEPT dialect meetings
EMPTY_POOL_TEXT = ("No novelty is left to set: every family has been met and every dialect item has been set, so this "
                   "exam is a practice exam.")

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


@dataclass
class _Sitting:
    """One sitting's draw: its random source, the admissions it may still try, and when it must stop trying
    (time.monotonic seconds)."""

    rng: random.Random
    budget: int
    deadline: float

    def spent(self) -> bool:
        """Whether the sitting may try no more admissions: its budget is used or its SITTING_SECONDS are up."""
        return self.budget <= 0 or time.monotonic() >= self.deadline


def practice_names(data: Mapping[str, object]) -> list[str]:
    """The practice families of a state/world.json record: the never-reserved ones, and every registered reserved family
    released into practice (its "released" list) or met at a novelty sitting, which core.exams releases at its next
    load. staged_build keeps its own chain and is never released."""
    released, met = data.get("released"), data.get("reserved")
    names = {*(released if isinstance(released, list) else ()), *(met if isinstance(met, dict) else ())}
    reserved = [name for name in world.families("reserved") if name in names and name != STAGED]
    return sorted({*world.families("practice"), *reserved})


def signature_key(family: str, dropped: frozenset[str]) -> str:
    return f"{family}:{','.join(sorted(dropped))}"


def every_signature(data: Mapping[str, object]) -> list[tuple[str, int, frozenset[str]]]:
    """(family, level, ignored rules) of every dialect item at each practice family's current level: every set of its
    active droppable rules."""
    return [(family, level, dropped) for family, level in _levels(data).items()
            for dropped in dialects.signatures(family, level, len(dialects.active_rules(family, level)))]


def supply_left(data: Mapping[str, object]) -> int:
    """Dialect items still to set (every_signature), less those set already and those admission refused there."""
    seen, unusable = _seen(data), set(_unusable(data))
    return sum(signature_key(family, dropped) not in seen and _refusal_key(family, dropped, level) not in unusable
               for family, level, dropped in every_signature(data))


def pick(data: dict[str, object], count: int, rng: random.Random, taken: set[str], exam: int) -> list[Item]:
    """Up to count dialect items for exam, from families not in taken, each retired in data as it is chosen."""
    chosen: list[Item] = []
    sitting = _Sitting(rng, ADMISSIONS_PER_SITTING, time.monotonic() + SITTING_SECONDS)
    for family in _by_staleness(data):
        if len(chosen) == count or sitting.spent():
            break
        item = None if family in taken else _next_item(data, family, sitting)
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


def gauge(data: Mapping[str, object]) -> dict[str, object]:
    """The dialects line of the novelty gauge: meetings over the last DIALECTS_KEPT, their first-meeting pass rate, and
    the items still to set."""
    meetings = _meetings(data)
    passed = sum(bool(row.get("passed")) for row in meetings)
    rate = round(passed / len(meetings), 3) if meetings else None
    return {"meetings": len(meetings), "first_meeting_pass_rate": rate, "supply_left": supply_left(data)}


def _next_item(data: dict[str, object], family: str, sitting: _Sitting) -> Item | None:
    """The family's first unset signature, smallest first in a seeded order, that admission accepts at some seed,
    raising its bound when the pool at it is spent."""
    level = _levels(data).get(family)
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
        sitting.budget, tries = sitting.budget - 1, tries + 1
        item = replace(signature, seed=sitting.rng.randrange(2 ** 31),
                       nonces=tuple(secrets.randbits(62) for _ in range(RELIABILITY_RUNS)))
        problem = dialects.admission_problem(item.family, item.level, item.dropped, item.seed, item.k, nonces=item.nonces) or ""
        if not problem:
            return item
    data.setdefault(NOVELTY_UNUSABLE, []).append(_refusal_key(signature.family, signature.dropped, signature.level))  # type: ignore[attr-defined]
    log.info("dialect %s at level %d is never set: refused at %d seeds, last because %s",
             signature_key(signature.family, signature.dropped), signature.level, tries, problem)
    return None


def _unset(data: Mapping[str, object], family: str, level: int, k: int, rng: random.Random) -> list[frozenset[str]]:
    """The family's signatures not set yet and not retired at level: smallest ignored set first, each size in an order
    rng shuffles, so no rule's dialects always come first."""
    seen, unusable = _seen(data), set(_unusable(data))
    unset = [dropped for dropped in dialects.signatures(family, level, k)
             if signature_key(family, dropped) not in seen and _refusal_key(family, dropped, level) not in unusable]
    rng.shuffle(unset)
    return sorted(unset, key=len)


def _by_staleness(data: Mapping[str, object]) -> list[str]:
    """Practice families with dialects, least recently set one first."""
    last: dict[str, int] = {}
    for key, exam in _seen(data).items():
        family = key.split(":", 1)[0]
        last[family] = max(last.get(family, -1), int(exam))
    return sorted(_levels(data), key=lambda family: (last.get(family, -1), family))


def _levels(data: Mapping[str, object]) -> dict[str, int]:
    """Each practice family with dialects and the level its dialects are set at (core.world.dialects.dialect_level)."""
    rows = data.get("families")
    rows = rows if isinstance(rows, dict) else {}
    levels: dict[str, int] = {}
    for family in practice_names(data):
        row = rows.get(family)
        practice = row.get("level") if isinstance(row, dict) else 1
        level = dialects.dialect_level(family, practice if isinstance(practice, int) and practice >= 1 else 1)
        if level is not None:
            levels[family] = level
    return levels


def _refusal_key(family: str, dropped: frozenset[str], level: int) -> str:
    return f"{signature_key(family, dropped)}@{level}"


def _seen(data: Mapping[str, object]) -> dict[str, int]:
    seen = data.get(NOVELTY_SEEN)
    return seen if isinstance(seen, dict) else {}


def _unusable(data: Mapping[str, object]) -> list[str]:
    refused = data.get(NOVELTY_UNUSABLE)
    return refused if isinstance(refused, list) else []


def _meetings(data: Mapping[str, object]) -> list[dict[str, object]]:
    meetings = data.get(NOVELTY_DIALECTS)
    return [row for row in meetings if isinstance(row, dict)] if isinstance(meetings, list) else []
