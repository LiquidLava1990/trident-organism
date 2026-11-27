"""session_watch (P-40, moved here by P-41 S9): is a session stuck repeating itself, and what is it told.

Moved out of core/lanes.py (the repeat guard's warning and its count). The kernel passes the session's last calls (each
its tool, its arguments in a canonical short form and a digest of its result with the core's own times taken out),
the step, whether this run was warned already, the step floor and the note cap. It ends a session only after a warning
and at or past the floor, and its own repeat guard ends a session that goes on whatever this says
(core/cortex_contract.py, core/lanes.py). Standard library only.
"""

from __future__ import annotations

WARN_AT = 3  # the same call with the same result this many times in a row: the session is told
END_AT = 8  # ... and this many times: the session ends (five more chances after the warning)
PERIODS = (1, 2)  # one call repeated, or two calls in strict alternation
PREFIX = "repeated call"
WARNING = (
    "You made this same call {times} times in a row and got the same result each time. The result will "
    "not change. Do something different: to see more of a long file, read on with offset; if you are waiting for "
    "something, there is nothing to wait for; otherwise act on what you already have, or call finish. If the same "
    "calls go on {left} more times, the core ends this session."
)


def _key(call: dict) -> tuple:
    return call["tool"], call["args"], call["result"]


def _run(calls: list) -> tuple:
    """(period, calls in the repeating run): the first period the last call repeats at, and how far back it holds."""
    keys = [_key(call) for call in calls]
    last = len(keys) - 1
    period = next((step for step in PERIODS if last - step >= 0 and keys[last] == keys[last - step]), 0)
    if not period:
        return 0, 1
    run = period
    while last - run >= 0 and keys[last - run + period] == keys[last - run]:
        run += 1
    return period, run


def _name(call: dict) -> str:
    return f"{call['tool']} {call['args']}"


def _described(calls: list, period: int, times: int) -> str:
    if period == 2:
        return f"{PREFIX}s: {_name(calls[-2])} and {_name(calls[-1])} alternated with the same results {times} times in a row"
    return f"{PREFIX}: {_name(calls[-1])} gave the same result {times} times in a row"


def watch(given: dict) -> dict:
    """go, warn (once a run, at WARN_AT) or end (at END_AT) for the session's latest call."""
    calls = given["calls"]
    if not calls:
        return {"action": "go", "note": "", "reason": ""}
    period, run = _run(calls)
    times = run // period if period else 1
    if times >= END_AT:
        return {"action": "end", "note": "", "reason": _described(calls, period, times)}
    if times >= WARN_AT and not given["warned"]:
        note = WARNING.replace("{times}", str(times)).replace("{left}", str(END_AT - times))
        return {"action": "warn", "note": note, "reason": _described(calls, period, times)}
    return {"action": "go", "note": "", "reason": ""}
