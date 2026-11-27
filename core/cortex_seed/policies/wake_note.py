"""wake_note (P-41 S10): the cortex's own words in the note a wake opens with.

Moved out of core/speed.py (lane_reminder). The kernel passes its facts (how the last wake ended, its verdict, what its
rejected work left, what happened to the core), which it prints itself word for word, the cap on this policy's words
and its signals: over the latest wakes their number, the average most lanes at once, the lanes allowed, the owner's
threshold below_percent (0: never), whether the node is slow now, the last verdict. This answers only its own words;
the kernel shows them under its own label after the facts (core/cortex_contract.py, core/wake.py). Standard library only.
"""

from __future__ import annotations


def _lane_line(signals: dict) -> str:
    """One plain line when the latest wakes used a small share of the lanes; "" when they did not, when nothing is
    measured, when the owner set the threshold to 0, or while the node is slow (more lanes would not help then)."""
    wakes, allowed, below = signals.get("wakes", 0), signals.get("lanes_allowed", 0), signals.get("below_percent", 0)
    if not wakes or not allowed or below <= 0 or signals.get("node_slow"):
        return ""
    peak = signals.get("lanes_peak", 0.0)
    if peak / allowed * 100 >= below:
        return ""
    span = "your last wake" if wakes == 1 else f"your last {wakes} wakes"
    return (f"You used {round(peak, 1):g} of {allowed} lanes at once over {span}. Work that splits into independent "
            "parts should be split across lanes: it is the main way you get faster.")


def note(given: dict) -> dict:
    return {"text": _lane_line(given["signals"])}
