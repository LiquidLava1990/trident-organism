"""call_budget (P-41 S8): the time one model call may take, from the calls the node answered.

Moved out of core/speed.py (Pace._measured_budget_s). The kernel passes the last few dozen calls, its floor
call_deadline_s, max_tokens, the slow-end rate (null until measured) and its last resort max_call_s; it clamps the
answer between the floor and its ceiling, and adds on top the doubling a cut call earned (core/cortex_contract.py).
Standard library only.
"""

from __future__ import annotations

BUDGET_MARGIN = 1.5  # room over the slow-end time of a full reply, for the spread between calls
LONGEST_CALL_FACTOR = 2.5  # room over the longest recent call; a longer call is cut, retried with twice the time and learnt


def budget(given: dict) -> dict:
    """LONGEST_CALL_FACTOR times the longest recent call, never under the floor and never over the worst case, a full
    max_tokens reply at the slow-end rate with BUDGET_MARGIN (itself never over max_call_s; max_call_s before the rate
    is measured). With no calls yet the floor is the budget."""
    floor, rate, calls = given["call_deadline_s"], given["slow_rate"], given["calls"]
    if not calls:
        return {"budget_s": floor}
    worst = given["max_call_s"] if rate is None else min(given["max_call_s"], BUDGET_MARGIN * given["max_tokens"] / rate)
    longest = max(call["seconds"] for call in calls)
    return {"budget_s": max(floor, min(worst, LONGEST_CALL_FACTOR * longest))}
