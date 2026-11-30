"""The breadth, horizon and autonomy gauges (DESIGN.md 9b), from data the core writes in state/world.json only."""

from __future__ import annotations

BREADTH_LEVEL = 6  # a family at this level or above counts as broad ground held
AUTONOMY_NOT_MEASURED = ("not measured: the chat store is one flat thread of messages with no thread boundary and no "
                         "finished mark, so a thread finished with no owner message after the first cannot be counted")


def agi_gauges(families: dict[str, dict[str, object]], staged: dict[str, object]) -> dict[str, object]:
    """breadth: practice level per family and how many are at BREADTH_LEVEL or more; horizon: the most parts (sittings)
    a finished staged_build chain held (P-57 F9; parts grow with the staged level), with the most wakes one took as
    context only, since wakes follow the exam spacing (None before one finishes; no Driver milestone finish is recorded
    with its wake, so none is counted); autonomy: said plainly to be not measured."""
    levels = {name: int(row["level"]) for name, row in families.items()}  # type: ignore[call-overload]
    parts, wakes = staged.get("best_parts"), staged.get("best_wakes")
    return {
        "breadth": {"levels": levels, "at_level_six": sum(level >= BREADTH_LEVEL for level in levels.values())},
        "horizon": {"staged_parts": parts if isinstance(parts, int) and parts > 0 else None,
                    "staged_wakes": wakes if isinstance(wakes, int) and wakes > 0 else None},
        "autonomy": {"measured": False, "note": AUTONOMY_NOT_MEASURED},
    }
