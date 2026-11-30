"""Alarms: alive is not the same as useful (DESIGN.md 10b, Alarms).

The core raises an alarm when one of these holds, records what it measured, and clears it by itself when the
condition ends:

- flat: no BETTER wake and no World level rise in the last alarm_flat_wakes wakes (epochs come in phase 5)
- reverts: more than half of the last 20 wakes reverted or failed
- mind_unreachable: the model node has not answered for an hour
- quarantine: an entry in state/quarantine or state/graveyard could not be deleted (measured by the caller from
  BodyRepo.quarantine_status and passed in extra)
- rescued: the core rescued the body in the last day; it names what was left behind
- store_full: a size budget is past 90 percent
- restarts: start.ps1 restarted the runner more than 3 times in the last hour
- driver_flat: three Driver directions in a row were followed by no gain (measured by core.driver)
- cortex_damaged: the cortex had to be repaired at start (a bad live record or a slot not matching its manifest);
  it names what was repaired (measured by core.selfapply.reconcile_at_start, raised by the runner)
- voided_wakes: the last VOIDS_IN_A_ROW wakes or more were all voided (core.node_watch): the model node keeps
  failing, so the organism is not living at all; the next judged wake closes it
- world_saturated: under steer.reward "world" nothing in the World can pay any more (core.world_saturation, P-56);
  while it is open the flat alarm stays shut, because the measure ran out, not the organism

Open alarms live in state/alarms.json. Home shows them as a banner and alarms_text gives the digest its line.
"""

from __future__ import annotations

import json
import logging
import os
import threading
import time
from collections.abc import Callable
from pathlib import Path

from core.referee import JsonlLog, tail_lines
from core.settings import Paths, Settings
from core.vitals import VOIDED, counted_rows
from core.world_saturation import SATURATED_TEXT, world_saturated

log = logging.getLogger("organism.alarms")

ALARMS_FILE = "alarms.json"
REACH_FILE = "mind_reach.json"
START_LOG = "start.log"
RESCUE_FILE = "rescue.json"
FLAT, REVERTS, UNREACHABLE, QUARANTINE, STORE_FULL, RESTARTS, DRIVER_FLAT, RESCUED, CORTEX_DAMAGED = (
    "flat", "reverts", "mind_unreachable", "quarantine", "store_full", "restarts", "driver_flat", "rescued", "cortex_damaged",
)
VOIDS = "voided_wakes"
SATURATED = "world_saturated"
VOIDS_IN_A_ROW = 3  # voided wakes in a row that open the voided_wakes alarm
RESCUE_OPEN_S = 24 * 3600.0
REVERT_WINDOW = 20
UNREACHABLE_S = 3600.0
STORE_PERCENT = 90.0
RESTARTS_PER_HOUR = 3
RESTART_MARK = "restarting in"
START_LOG_LINES = 400
CLOSED_KEPT = 30
_lock = threading.Lock()


# ---------------------------------------------------------------- the alarm file

def _alarm_path(paths: Paths) -> Path:
    return paths.state / ALARMS_FILE


def _load(path: Path) -> dict[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def save_json(path: Path, data: object) -> None:
    """Write a core state file whole or not at all (a crash never leaves half a file)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(temporary, path)


def _open_table(data: dict[str, object]) -> dict[str, dict[str, object]]:
    table = data.get("open")
    return {name: entry for name, entry in table.items() if isinstance(entry, dict)} if isinstance(table, dict) else {}


def update_alarm(paths: Paths, name: str, measured: str | None, wake: int | None = None) -> bool:
    """Open, refresh or clear one alarm. measured is what was measured while the condition holds, None when it
    does not. Returns True only when the alarm opened now."""
    with _lock:
        data = _load(_alarm_path(paths))
        table = _open_table(data)
        closed = [entry for entry in data.get("closed", []) if isinstance(entry, dict)] if isinstance(data.get("closed"), list) else []
        was_open = name in table
        if measured is None and not was_open:
            return False
        if measured is None:
            closed = [*closed, table.pop(name) | {"cleared": time.strftime("%Y-%m-%d %H:%M:%S")}][-CLOSED_KEPT:]
            log.info("alarm %s cleared: its condition ended", name)
        else:
            since = table[name].get("since") if was_open else time.strftime("%Y-%m-%d %H:%M:%S")
            table[name] = {"name": name, "measured": measured, "since": since, "wake": wake}
            if not was_open:
                log.warning("ALARM %s: %s", name, measured)
        save_json(_alarm_path(paths), {"open": table, "closed": closed})
        return measured is not None and not was_open


def open_alarms(paths: Paths) -> list[dict[str, object]]:
    """Every open alarm: name, what was measured, since when, and the wake that raised it."""
    return sorted(_open_table(_load(_alarm_path(paths))).values(), key=lambda entry: str(entry.get("since", "")))


def alarms_text(paths: Paths) -> str:
    """One line per open alarm for the digest; empty when nothing is wrong."""
    return "\n".join(f"ALARM {entry.get('name')}: {entry.get('measured')} (since {entry.get('since')})" for entry in open_alarms(paths))


# ---------------------------------------------------------------- what each condition measures

def _number(value: object) -> float | None:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None


def flat_measure(history: list[dict[str, object]], vitals: list[dict[str, object]], flat_wakes: int) -> str | None:
    """No BETTER wake, no World gain and no World level rise over the last flat_wakes wakes."""
    window = history[-flat_wakes:]
    if len(window) < flat_wakes or any(row.get("label") == "BETTER" or row.get("verdict") == "BETTER"
                                       or (_number(row.get("world_gain")) or 0.0) > 0 for row in window):
        return None
    levels = [level for level in (_number(row.get("world_level")) for row in vitals[-flat_wakes:]) if level is not None]
    if levels and max(levels) > levels[0]:
        return None
    return (f"no BETTER wake and no World level rise in the last {flat_wakes} wakes "
            f"(wakes {window[0].get('wake')} to {window[-1].get('wake')}, score {window[-1].get('score_after')})")


def reverts_measure(history: list[dict[str, object]]) -> str | None:
    window = history[-REVERT_WINDOW:]
    bad = sum(row.get("verdict") in ("REVERTED", "FAILED") for row in window)
    if len(window) < REVERT_WINDOW or bad * 2 <= len(window):
        return None
    return f"{bad} of the last {len(window)} wakes were reverted or failed"


def mind_failing_since(paths: Paths) -> float | None:
    """When the model node last stopped answering (MindReach), or None while its last attempt was answered."""
    return _number(_load(paths.state / REACH_FILE).get("failing_since"))


def unreachable_measure(paths: Paths, now: float) -> str | None:
    since = mind_failing_since(paths)
    if since is None or now - since < UNREACHABLE_S:
        return None
    return f"the model node has not answered for {(now - since) / 60:.0f} minutes"


def quarantine_measure(status: dict[str, object]) -> str | None:
    """Entries the core could not delete from state/quarantine or state/graveyard (BodyRepo.quarantine_status).
    Entries merely waiting for their turn are normal; a stuck one is an alarm."""
    graveyard = status.get("graveyard") if isinstance(status.get("graveyard"), dict) else {}
    stuck = int(_number(status.get("stuck")) or 0) + int(_number(graveyard.get("stuck")) or 0)  # type: ignore[union-attr]
    if not stuck:
        return None
    size = int(_number(status.get("bytes")) or 0) + int(_number(graveyard.get("bytes")) or 0)  # type: ignore[union-attr]
    over = "; over its limit, so sandboxed code is stopped until the owner clears it" if status.get("over_limit") else ""
    return f"{stuck} entries in quarantine or graveyard could not be deleted ({size} bytes){over}"


def rescue_measure(paths: Paths, now: float) -> str | None:
    """Open for RESCUE_OPEN_S after the core rescued the body (state/rescue.json), naming what it left behind."""
    record = _load(paths.state / RESCUE_FILE)
    moment = _number(record.get("time"))
    if moment is None or now - moment > RESCUE_OPEN_S:
        return None
    return str(record.get("measured") or "the core rescued the body")


def store_measure(vitals: list[dict[str, object]]) -> str | None:
    percents = vitals[-1].get("size_percent") if vitals else None
    if not isinstance(percents, dict):
        return None
    full = {area: value for area, value in percents.items() if (_number(value) or 0.0) >= STORE_PERCENT}
    return ", ".join(f"{area} at {value}% of its budget" for area, value in sorted(full.items())) or None


def _restart_time(line: str) -> float | None:
    try:
        return time.mktime(time.strptime(line[:19], "%Y-%m-%d %H:%M:%S"))
    except ValueError:
        return None


def restarts_measure(start_log: Path, now: float) -> str | None:
    """start.ps1 writes one line per restart into logs/start.log."""
    times = [_restart_time(line) for line in tail_lines(start_log, START_LOG_LINES) if RESTART_MARK in line]
    recent = [moment for moment in times if moment is not None and now - moment <= 3600]
    if len(recent) <= RESTARTS_PER_HOUR:
        return None
    return f"start.ps1 restarted the runner {len(recent)} times in the last hour (see logs/start.log)"


def voids_measure(history: list[dict[str, object]]) -> str | None:
    """The trailing run of voided wakes in history (every row, voided ones included), when VOIDS_IN_A_ROW or longer."""
    trailing = 0
    for row in reversed(history):
        if row.get("verdict") != VOIDED:
            break
        trailing += 1
    if trailing < VOIDS_IN_A_ROW:
        return None
    return (f"the last {trailing} wakes were all voided because the model node restarted or stopped answering "
            "(see the journal): check the node; the next wake it lets finish closes this alarm")


def evaluate_voids(paths: Paths, settings: Settings, wake: int) -> bool:
    """Open, refresh or clear the voided_wakes alarm after a wake; True when it opened now."""
    rows = JsonlLog(paths.history, settings.storage.jsonl_max_bytes).tail(max(VOIDS_IN_A_ROW, REVERT_WINDOW))
    return update_alarm(paths, VOIDS, voids_measure(rows), wake)


def evaluate(paths: Paths, settings: Settings, wake: int, extra: dict[str, str | None] | None = None) -> list[str]:
    """Measure every condition, open or clear each alarm, and return the names that opened now.
    extra carries conditions measured elsewhere (the Driver's own record), by alarm name."""
    rows = max(settings.steer.alarm_flat_wakes, REVERT_WINDOW)
    raw_history = JsonlLog(paths.history, settings.storage.jsonl_max_bytes).tail(rows)
    history = counted_rows(raw_history)  # a voided wake is no evidence
    vitals = JsonlLog(paths.vitals_log, settings.storage.jsonl_max_bytes).tail(rows)
    now = time.time()
    saturated = world_saturated(paths.state, settings)
    measures: dict[str, Callable[[], str | None]] = {
        FLAT: lambda: None if saturated else flat_measure(history, vitals, settings.steer.alarm_flat_wakes),
        SATURATED: lambda: SATURATED_TEXT if saturated else None,
        REVERTS: lambda: reverts_measure(history),
        UNREACHABLE: lambda: unreachable_measure(paths, now),
        RESCUED: lambda: rescue_measure(paths, now),
        STORE_FULL: lambda: store_measure(vitals),
        RESTARTS: lambda: restarts_measure(paths.logs / START_LOG, now),
        VOIDS: lambda: voids_measure(raw_history),
    }
    measured = {name: measure() for name, measure in measures.items()} | (extra or {})
    return [name for name, value in measured.items() if update_alarm(paths, name, value, wake)]


class MindReach:
    """Told after every model call attempt whether the node answered. Keeps state/mind_reach.json (written only
    when reachability changes) and opens or clears the mind_unreachable alarm while a wake is still waiting."""

    def __init__(self, paths: Paths, clock: Callable[[], float] = time.time) -> None:
        self._paths = paths
        self._clock = clock
        self._lock = threading.Lock()

    def record(self, reached: bool) -> None:
        path = self._paths.state / REACH_FILE
        with self._lock:
            failing_since = _number(_load(path).get("failing_since"))
            if reached and failing_since is not None:
                save_json(path, {"failing_since": None})
            elif not reached and failing_since is None:
                save_json(path, {"failing_since": self._clock()})
            if reached and failing_since is None:
                return
        try:
            update_alarm(self._paths, UNREACHABLE, unreachable_measure(self._paths, self._clock()))
        except OSError as error:
            log.warning("could not update the mind_unreachable alarm: %s", error)
