"""The staged_build chain in state/world.json (DESIGN.md 9): one task in parts, one part per exam sitting.

`data["staged"]` is {"level", "chain", "best_parts", "best_wakes"}. A chain is {"base", "part", "level", "stages",
"first_wake", "prev"}: the seed base every part shares, the part to issue next, the level it was started at, its parts
(core.world.stages_for: more as the level rises; a chain opened before parts grew has no "stages" and keeps STAGES),
the wake of its first sitting and the body folder of the last part passed. A part that fails ends the chain; passing
the last part finishes it, raises the level by one (never past the family's proven top_level) and records the parts
it held (the horizon gauge, P-57 F9) and, as context only, the wakes it took, first sitting to last, inclusive.
"""

from __future__ import annotations

import random

from core.world import STAGES, family_def, stage_of, staged_seed, stages_for, stages_of

STAGED = "staged_build"
PREVIOUS = "previous_solution.py"  # the last part's solution, copied beside the next part's TASK.md


def state(data: dict[str, object]) -> dict[str, object]:
    """The chain record of a world.json dict, with its defaults."""
    staged = data.setdefault("staged", {})
    staged.setdefault("level", 1)  # type: ignore[union-attr]
    staged.setdefault("chain", None)  # type: ignore[union-attr]
    staged.setdefault("best_wakes", 0)  # type: ignore[union-attr]
    finished_before = bool(staged["best_wakes"])  # type: ignore[index]  # a chain finished before P-57 held STAGES parts
    staged.setdefault("best_parts", STAGES if finished_before else 0)  # type: ignore[union-attr]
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
        level = int(staged["level"])  # type: ignore[call-overload]
        chain = staged["chain"] = {"base": rng.randrange(2 ** 31 // STAGES), "part": 1, "level": level,
                                   "stages": stages_for(level), "prev": None}
    stages = chain.get("stages")  # type: ignore[attr-defined]
    seed = staged_seed(int(chain["base"]), int(chain["part"]), None if stages is None else int(stages))  # type: ignore[index, call-overload]
    return int(chain["level"]), seed  # type: ignore[index, call-overload]


def settle(data: dict[str, object], seed: int, passed: bool, where: str, wake: int) -> tuple[str, int]:
    """Count one graded part: (journal text, levels risen). `where` is the body folder of the part's task."""
    staged = state(data)
    chain, part, stages = staged["chain"], stage_of(seed), stages_of(seed)
    if not passed or chain is None:
        staged["chain"] = None
        return f"{STAGED} part {part} of {stages} failed, so the chain starts again at part 1", 0
    if part < stages:
        chain.update(part=part + 1, prev=where)  # type: ignore[attr-defined]
        return f"{STAGED} part {part} of {stages} passed", 0
    wakes = wake - int(chain.get("first_wake", wake)) + 1  # type: ignore[attr-defined, call-overload]
    before = int(chain["level"])  # type: ignore[call-overload, index]
    level = min(family_def(STAGED).top_level, before + 1)
    staged.update(chain=None, best_wakes=max(int(staged["best_wakes"]), wakes), level=level,  # type: ignore[call-overload]
                  best_parts=max(int(staged["best_parts"]), stages))  # type: ignore[call-overload]
    return f"{STAGED} finished all {stages} parts in {wakes} wakes", int(staged["level"]) - before  # type: ignore[call-overload]


def status(data: dict[str, object]) -> dict[str, object]:
    """For the dashboard: the level, the part due next and the open chain's parts (None when no chain is open), and the
    most parts of a finished chain with the most wakes one took."""
    staged = state(data)
    chain = staged["chain"]
    open_chain = isinstance(chain, dict)
    return {"level": staged["level"], "part": chain["part"] if open_chain else None,  # type: ignore[index]
            "parts": int(chain.get("stages", STAGES)) if open_chain else None,  # type: ignore[union-attr]
            "best_parts": staged["best_parts"], "best_wakes": staged["best_wakes"]}
