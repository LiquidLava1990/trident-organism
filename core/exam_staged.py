"""The staged_build chain in state/world.json (DESIGN.md 9): one task in STAGES parts on STAGES exam sittings.

`data["staged"]` is {"level", "chain", "best_wakes"}. A chain is {"base", "part", "level", "first_wake", "prev"}: the
seed base every part shares, the part to issue next, the level it was started at, the wake of its first sitting and
the body folder of the last part passed. A part that fails ends the chain; passing the last part finishes it, raises
the level by one and records how many wakes it took, first sitting to last, inclusive.
"""

from __future__ import annotations

import random

from core.world import STAGES, stage_of, staged_seed

STAGED = "staged_build"
TOP_LEVEL = 30  # the highest level core/world/FAMILIES.md proves every family for
PREVIOUS = "previous_solution.py"  # the last part's solution, copied beside the next part's TASK.md


def state(data: dict[str, object]) -> dict[str, object]:
    """The chain record of a world.json dict, with its defaults."""
    staged = data.setdefault("staged", {})
    staged.setdefault("level", 1)  # type: ignore[union-attr]
    staged.setdefault("chain", None)  # type: ignore[union-attr]
    staged.setdefault("best_wakes", 0)  # type: ignore[union-attr]
    return staged  # type: ignore[return-value]


def chain_first(data: dict[str, object], names: list[str], limit: int) -> list[str]:
    """names with the family first while a chain is open (its next part is due), at most `limit` of them."""
    if state(data)["chain"] is None:
        return names
    return [STAGED, *(name for name in names if name != STAGED)][:limit]


def issue(data: dict[str, object], rng: random.Random) -> tuple[int, int]:
    """(level, seed) of the part due now; a new chain starts at part 1 when none is open."""
    staged = state(data)
    chain = staged["chain"]
    if chain is None:
        chain = staged["chain"] = {"base": rng.randrange(2 ** 31 // STAGES), "part": 1, "level": staged["level"], "prev": None}
    return int(chain["level"]), staged_seed(int(chain["base"]), int(chain["part"]))  # type: ignore[index, call-overload]


def settle(data: dict[str, object], seed: int, passed: bool, where: str, wake: int) -> tuple[str, int]:
    """Count one graded part: (journal text, levels risen). `where` is the body folder of the part's task."""
    staged = state(data)
    chain, part = staged["chain"], stage_of(seed)
    if not passed or chain is None:
        staged["chain"] = None
        return f"{STAGED} part {part} of {STAGES} failed, so the chain starts again at part 1", 0
    if part < STAGES:
        chain.update(part=part + 1, prev=where)  # type: ignore[attr-defined]
        return f"{STAGED} part {part} of {STAGES} passed", 0
    wakes = wake - int(chain.get("first_wake", wake)) + 1  # type: ignore[attr-defined, call-overload]
    before = int(chain["level"])  # type: ignore[call-overload, index]
    staged.update(chain=None, best_wakes=max(int(staged["best_wakes"]), wakes), level=min(TOP_LEVEL, before + 1))  # type: ignore[call-overload]
    return f"{STAGED} finished all {STAGES} parts in {wakes} wakes", int(staged["level"]) - before  # type: ignore[call-overload]


def status(data: dict[str, object]) -> dict[str, object]:
    """For the dashboard: the level, the part due next (None when no chain is open) and the longest chain finished."""
    staged = state(data)
    chain = staged["chain"]
    return {"level": staged["level"], "part": chain["part"] if isinstance(chain, dict) else None, "best_wakes": staged["best_wakes"]}
