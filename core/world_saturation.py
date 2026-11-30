"""A saturated World (P-56): nothing left in it can pay the organism.

Under steer.reward "world" an exam pays for a level risen, a better share of hidden cases passed at a level, and a
reserved family passed at its first meeting. A reserved family met once is released into practice (P-57 F2) and climbs
there. When every practice family, released ones included, sits at its proven top level with full marks there, every
reserved family has been met and the staged_build chain is at its top, no exam can pay again; under
world.novelty_supply "dialects" every dialect item must have been set too. A flat run
then means the measure has run out, not the organism: core.alarms keeps the flat alarm shut and opens world_saturated
instead, and core.driver starts no body from a stone.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path

from core import world
from core.exam_staged import STAGED
from core.novelty import practice_names, supply_left
from core.settings import NOVELTY_DIALECTS, REWARD_CHECKS, Settings
from core.vitals import read_state

WORLD_STATE = "world.json"  # the curriculum core.exams keeps in state/
SATURATED_TEXT = ("the World is saturated: every practice family is at its proven top level with full marks there, every "
                  "reserved family has been met and staged_build is at its top, so no exam can pay. The measure has run "
                  "out, not the organism: flat wakes are not held against it and no stone restart fires. To let the World "
                  "pay again, add families or prove higher top levels (core/world/FAMILIES.md)")


def saturated(data: Mapping[str, object]) -> bool:
    """Whether a state/world.json record leaves nothing an exam could pay for. A missing or malformed part never is."""
    return (_practice_spent(data.get("families"), practice_names(data)) and _reserved_met(data.get("reserved"))
            and _staged_spent(data.get("staged")))


def world_saturated(state: Path, settings: Settings) -> bool:
    """Whether the World is saturated while it is what pays (steer.reward is not "checks"), by state/world.json. Under
    world.novelty_supply "dialects" a World with dialect items left to set is not: a novelty sitting can still pay."""
    if settings.steer.reward == REWARD_CHECKS:
        return False
    data = read_state(state / WORLD_STATE)
    if settings.world.novelty_supply == NOVELTY_DIALECTS and supply_left(data) > 0:
        return False
    return saturated(data)


def _practice_spent(rows: object, names: list[str]) -> bool:
    if not isinstance(rows, dict):
        return False
    return all(_full_marks_at_top(rows.get(name), world.family_def(name).top_level) for name in names)


def _full_marks_at_top(row: object, top: int) -> bool:
    """A practice row at or past top whose best share at that very level is full marks."""
    if not isinstance(row, dict):
        return False
    level, best = row.get("level"), row.get("best_share")
    return _whole(level) and level >= top and row.get("share_level") == level and _fraction(best) >= 1.0  # type: ignore[operator]


def _reserved_met(met: object) -> bool:
    return isinstance(met, dict) and set(world.families("reserved")) <= set(met)


def _staged_spent(staged: object) -> bool:
    level = staged.get("level") if isinstance(staged, dict) else None
    return _whole(level) and level >= world.family_def(STAGED).top_level  # type: ignore[operator]


def _whole(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _fraction(value: object) -> float:
    """A share from the record; anything that is not a number counts as 0."""
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0
