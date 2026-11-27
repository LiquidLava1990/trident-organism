"""Failure to policy (P-43): the kernel's facts tie a lost or hurt wake to the cortex policy that governs it.

Information only, from the core's own records of the last wake, never from the organism's files:
- its history row's end reason: the step limit or the time (self_tune), the repeat guard (session_watch);
- its main session in the flight recorder: the same calls going round and round (find_cycle) until it ended without
  finish (session_watch, and self_tune for the steps);
- the speed log: model calls cut by the call budget (call_budget);
- the Driver's log after it: an answer read only after repairs or never, parts dropped, adjustments refused (driver_read);
- the cortex fault log: a policy that failed and left the kernel's safe default (that hook).
A revert by the organism's own checks is no policy matter and says nothing. One short line per case, then one line on
how to change a policy, naming the files of the policies named.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from core.cortex_host import CRASHED, FAULTS_FILE, HARNESS_NAME, HOOK_ERROR, INVALID_OUTPUT, PROTOCOL, TIMED_OUT
from core.driver import CALL_FAILED, DRIVER_TRIES, LOG_SCAN, REPLY_UNFINISHED, DriverStore
from core.lanes import REPEAT_PREFIX, TIMEOUT_END
from core.referee import JsonlLog
from core.selfapply import CHECKOUT_PATH
from core.settings import Paths, Settings
from core.speed import CUT, DRIVER, WAKE, speed_log
from core.vitals import VOIDED

MIN_REPEATS = 4  # a cycle goes round at least this many times; so its length is at most a quarter of the steps
CYCLE_NAMES_SHOWN = 8  # calls of a cycle named in the fact
NAME_CHARS = 60  # the most characters of one call's path in the fact
SPEED_ROWS = 5000  # speed lines read to find the last wake's cuts (one line per model call sits between the wake lines)
FAULT_ROWS = 500
# The fault kinds that are the policy's own: a missing slot, a worker that would not start or the kernel's own bad
# input are not, and an off or closed host only repeats a fault already counted.
POLICY_FAULTS = frozenset({CRASHED, TIMED_OUT, PROTOCOL, HOOK_ERROR, INVALID_OUTPUT})
_PATH = re.compile(r'"path":\s*"([^"]*)"')
Call = tuple[str, str]  # a tool and its arguments as the flight recorder keeps them


@dataclass(frozen=True)
class Cycle:
    calls: tuple[Call, ...]
    repeats: int


@dataclass(frozen=True)
class PolicyFact:
    text: str
    hooks: tuple[str, ...]


# ---------------------------------------------------------------- a session going round in circles


def _longest_run(calls: list[Call], period: int) -> tuple[int, int]:
    """Where the longest stretch of calls repeating with this period begins, and how many whole rounds it holds."""
    best_start = best_length = run_start = run = 0
    for index in range(len(calls) - period):
        if calls[index] != calls[index + period]:
            run = 0
            continue
        run_start, run = (index, 1) if run == 0 else (run_start, run + 1)
        if run > best_length:
            best_start, best_length = run_start, run
    return best_start, (best_length + period) // period


def _primitive(block: tuple[Call, ...], repeats: int) -> Cycle:
    """The block cut to its shortest repeating part: one call over and over is one call, not a pair."""
    for size in range(1, len(block)):
        if len(block) % size == 0 and block == block[:size] * (len(block) // size):
            return Cycle(block[:size], repeats * (len(block) // size))
    return Cycle(block, repeats)


def find_cycle(calls: list[Call]) -> Cycle | None:
    """The same sequence of calls (tool and arguments, results ignored) repeated at least MIN_REPEATS times in a row
    and covering at least a quarter of the session; the one covering most, the shortest such sequence; None if none."""
    best: tuple[int, int, int] | None = None
    covered = max(1, len(calls) // MIN_REPEATS) - 1
    for period in range(2, len(calls) // MIN_REPEATS + 1):
        start, repeats = _longest_run(calls, period)
        if repeats >= MIN_REPEATS and repeats * period > covered:
            best, covered = (start, period, repeats), repeats * period
    if best is None:
        return None
    start, period, repeats = best
    return _primitive(tuple(calls[start:start + period]), repeats)


def _call_name(call: Call) -> str:
    tool, arguments = call
    found = _PATH.search(arguments)
    return f"{tool} {found.group(1)[:NAME_CHARS]}" if found else tool


def _cycle_words(cycle: Cycle) -> str:
    names = ", ".join(_call_name(call) for call in cycle.calls[:CYCLE_NAMES_SHOWN])
    more = ", ..." if len(cycle.calls) > CYCLE_NAMES_SHOWN else ""
    if len(cycle.calls) == 1:
        return f"the same call {cycle.repeats} times in a row ({names})"
    return f"the same {len(cycle.calls)} calls {cycle.repeats} times in a row ({names}{more})"


def _session_fact(wake: int, reason: str, calls: list[Call]) -> PolicyFact | None:
    """How the main session ended without finish, and the policy that governs it."""
    stopped = reason == "max_steps" or reason == TIMEOUT_END or reason.startswith(REPEAT_PREFIX)
    cycle = find_cycle(calls) if stopped else None
    if cycle is not None:
        return PolicyFact(f"In wake {wake} your main session ran {_cycle_words(cycle)} and ended without finish. Noticing "
                          "a stuck session is your session_watch policy, and steps per wake your self_tune policy.",
                          ("session_watch", "self_tune"))
    if reason.startswith(REPEAT_PREFIX):
        return PolicyFact(f"In wake {wake} the core's repeat guard stopped your main session before finish. Noticing a "
                          "stuck session sooner is your session_watch policy.", ("session_watch",))
    if reason == "max_steps":
        return PolicyFact(f"In wake {wake} your main session used all its steps without finish. Steps per wake are "
                          "set by your self_tune policy.", ("self_tune",))
    if reason == TIMEOUT_END:
        return PolicyFact(f"In wake {wake} your main session ran out of time without finish. Time per wake is set by "
                          "your self_tune policy.", ("self_tune",))
    return None


# ---------------------------------------------------------------- the other records


def _cut_calls(paths: Paths, settings: Settings, wake: int) -> list[dict[str, object]]:
    """The speed log's cut lines of wake: between its wake line and the wake or Driver line before that."""
    rows = speed_log(paths, settings.storage.jsonl_max_bytes).tail(SPEED_ROWS)
    end = next((index for index in range(len(rows) - 1, -1, -1) if rows[index].get("kind") == WAKE
                and rows[index].get("wake") == wake), None)
    if end is None:
        return []
    start = next((index for index in range(end - 1, -1, -1) if rows[index].get("kind") in (WAKE, DRIVER)), -1)
    return [row for row in rows[start + 1:end] if row.get("kind") == CUT]


def _budget_fact(paths: Paths, settings: Settings, wake: int) -> PolicyFact | None:
    cuts = _cut_calls(paths, settings, wake)
    if not cuts:
        return None
    longest = max(float(row.get("budget_s") or 0.0) for row in cuts)  # type: ignore[arg-type]
    calls = "1 model call was" if len(cuts) == 1 else f"{len(cuts)} model calls were"
    return PolicyFact(f"In wake {wake} {calls} cut by the call budget (the longest after {longest:g} s) and retried with "
                      "twice the time. The time one model call may take is your call_budget policy.", ("call_budget",))


def _driver_troubles(paths: Paths, settings: Settings, wake: int) -> list[str]:
    """What went wrong reading the Driver's answer after wake, in words: unusable, repaired, cut down, refused."""
    troubles: list[str] = []
    for row in DriverStore(paths, settings.storage.jsonl_max_bytes).log.tail(LOG_SCAN):
        kind, problem = row.get("kind"), str(row.get("problem") or "")
        if kind == "skipped" and row.get("wake") == wake and not problem.startswith((REPLY_UNFINISHED, CALL_FAILED)):
            troubles.append(f"it could not be used after {DRIVER_TRIES} tries")
        elif kind == "run" and row.get("wake") == wake:
            tries, dropped = row.get("tries"), row.get("dropped") or []
            troubles += [f"it took {tries} tries"] if isinstance(tries, int) and tries > 1 else []
            troubles += [f"{len(dropped)} part(s) were dropped"] if isinstance(dropped, list) and dropped else []
        elif kind == "refused" and row.get("issued_wake") == wake:
            troubles.append("an adjustment was refused")
    return list(dict.fromkeys(troubles))


def _driver_fact(paths: Paths, settings: Settings, wake: int) -> PolicyFact | None:
    troubles = _driver_troubles(paths, settings, wake)
    if not troubles:
        return None
    return PolicyFact(f"After wake {wake} the Driver's answer was not read whole ({'; '.join(troubles)}). Reading the "
                      "Driver's answer into adjustments is your driver_read policy.", ("driver_read",))


def _fault_fact(paths: Paths, settings: Settings, wake: int) -> PolicyFact | None:
    rows = JsonlLog(paths.selfapply / FAULTS_FILE, settings.storage.jsonl_max_bytes).tail(FAULT_ROWS)
    hooks = tuple(dict.fromkeys(str(row.get("hook")) for row in rows if row.get("wake") == wake and row.get("kind") in POLICY_FAULTS))
    if not hooks:
        return None
    named = ", ".join(hooks)
    return PolicyFact(f"In wake {wake} your {named} {'policy' if len(hooks) == 1 else 'policies'} failed and the core "
                      "used its safe default instead.", hooks)


# ---------------------------------------------------------------- the note


def _policy_file(paths: Paths, hook: str) -> str:
    """The file of hook in a checkout (from the seed's MANIFEST.json), e.g. policies/session_watch.py; text/ for texts."""
    if hook == "text":
        return "text/"
    try:
        module = json.loads((paths.cortex_seed / "MANIFEST.json").read_text(encoding="utf-8"))["hooks"][hook]["module"]
    except (OSError, ValueError, KeyError, TypeError):
        return f"policies/{hook}.py"
    return str(module).replace(".", "/") + ".py"


def _how_line(paths: Paths, hooks: tuple[str, ...]) -> str:
    files = " or ".join(f"{CHECKOUT_PATH}/{_policy_file(paths, hook)}" for hook in hooks)
    return (f"To change a policy: call cortex_checkout, edit {files}, add a test that fails before your change, run "
            f"`run_python {CHECKOUT_PATH}/{HARNESS_NAME} tests`, then call propose_core_change.")


def _facts(paths: Paths, settings: Settings, last: dict[str, object], calls: list[Call]) -> list[PolicyFact]:
    wake = last.get("wake")
    if not isinstance(wake, int) or isinstance(wake, bool) or last.get("verdict") == VOIDED:
        return []
    found = [_session_fact(wake, str(last.get("end_reason") or ""), calls), _budget_fact(paths, settings, wake),
             _driver_fact(paths, settings, wake), _fault_fact(paths, settings, wake)]
    return [fact for fact in found if fact is not None]


def policy_note(paths: Paths, settings: Settings, last: dict[str, object], calls: list[Call]) -> str:
    """The kernel's lines tying the last wake's losses to their policies (last: its history row; calls: its main
    session's steps from the flight recorder), then how to change one; "" when nothing a policy governs went wrong."""
    facts = _facts(paths, settings, last, calls)
    if not facts:
        return ""
    hooks = tuple(dict.fromkeys(hook for fact in facts for hook in fact.hooks))
    return "\n".join([*(fact.text for fact in facts), _how_line(paths, hooks)])
