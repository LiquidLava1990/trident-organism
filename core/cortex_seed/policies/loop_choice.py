"""loop_choice (P-41 S11): the loop a wake goes to when nothing mandatory decides it.

Moved out of core/loops.py (LoopBook._spread and _sample). The kernel decides first and alone: a forced kind, a loop
whose trigger holds, a play wake when every drive is low, every live loop at least once in its window, exams when due;
then it asks this policy only among the loops that may run now, and takes the answer only when it names one of them
(core/cortex_contract.py). draw_seed seeds this answer's draws, so a run can be replayed. Standard library only.
"""

from __future__ import annotations

import random

DRIVE_FLOOR = 0.05  # a loop whose drive is quiet keeps a small chance


def _neglected(candidates: list) -> dict:
    return max(candidates, key=lambda candidate: candidate["since_seen"])


def choose(given: dict) -> dict:
    """While nothing improves, sometimes the live loop neglected longest; else a draw from each loop's yield, times
    the strongest drive it feeds and its share factor."""
    candidates, drives = given["candidates"], given["drives"]
    if not candidates:
        return dict(given["fallback"])
    draws = random.Random(given["draw_seed"])
    live = [candidate for candidate in candidates if candidate["state"] == "live"]
    if given["stagnant"] and live and draws.random() < given["spread_chance"]:
        return {"loop": _neglected(live)["name"], "reason": "nothing has improved for a while: trying the loop neglected longest"}
    scored = []
    for candidate in candidates:
        appetite = max([DRIVE_FLOOR, *(drives.get(drive, 0.0) for drive in candidate["feeds"])])
        draw = draws.betavariate(candidate["alpha"], candidate["beta"])
        scored.append((draw * appetite * candidate["share_factor"], candidate["name"], appetite, draw))
    _, name, appetite, draw = max(scored)
    return {"loop": name, "reason": f"chosen by yield and appetite (drive {appetite:.2f} x yield draw {draw:.2f})"}
