"""Owner changes (P-57 F11): what the owner changed that can move the organism's gain with no learning of its own.

OBJECTIVE says gains made by an owner change (a setting, the mind, the lanes, the core) do not count, so the RSI gauge
(core.rsi_gauge) flags every epoch holding one. Each change is one row of state/owner_changes.jsonl: {"time", "wake",
"what"}, where wake is the wake the runner was in or last ran when it happened; the change counts from the next wake.
Rows come from the dashboard's option writes and resets (the mind and the lanes are options too) and, once per start,
from the core code differing from the last start's (a deploy).
"""

from __future__ import annotations

import hashlib
import time
from pathlib import Path

from core.referee import JsonlLog
from core.selfapply import current_wake
from core.settings import Paths
from core.vitals import read_state, write_state

OWNER_CHANGES_FILE = "owner_changes.jsonl"  # in state/
CORE_PRINT_FILE = "core_print.json"  # in state/: {"print": the core code's digest at the last start}
CHANGES_READ = 1000  # rows read back: far more than the epochs the gauge keeps hold in practice
CORE_CHANGED = "the core code changed"


def note_owner_change(paths: Paths, max_bytes: int, what: str) -> None:
    """One owner change, in plain words, at the wake the runner is in or last ran."""
    JsonlLog(paths.state / OWNER_CHANGES_FILE, max_bytes).append(
        {"time": time.strftime("%Y-%m-%d %H:%M:%S"), "wake": current_wake(paths), "what": what})


def owner_changes(paths: Paths, max_bytes: int) -> list[tuple[int, str]]:
    """(wake, what) of each owner change kept, oldest first; a row that is not one is skipped."""
    rows = JsonlLog(paths.state / OWNER_CHANGES_FILE, max_bytes).tail(CHANGES_READ)
    return [(wake, str(row.get("what") or "")) for row in rows
            if isinstance(wake := row.get("wake"), int) and not isinstance(wake, bool)]


def core_print(core: Path) -> str:
    """A digest of every Python file under the core folder: its path inside core/ and its bytes."""
    digest = hashlib.sha256()
    for path in sorted(core.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        digest.update(path.relative_to(core).as_posix().encode("utf-8") + b"\0" + path.read_bytes() + b"\0")
    return digest.hexdigest()


def note_core_code(paths: Paths, max_bytes: int) -> bool:
    """At a start: remember the core code's digest, and log an owner change when it differs from the last start's.
    The first start only remembers it. Returns whether a change was logged."""
    now = core_print(paths.core)
    before = read_state(paths.state / CORE_PRINT_FILE).get("print")
    if before == now:
        return False
    write_state(paths.state / CORE_PRINT_FILE, {"print": now})
    if before is None:
        return False
    note_owner_change(paths, max_bytes, CORE_CHANGED)
    return True
