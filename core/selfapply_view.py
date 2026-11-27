"""What self-apply (P-41) shows: the wake's notices, the Driver's Core changes section and the dashboard's block.

Read only, and never raising for a damaged or missing file: a view that cannot read the state shows less, it never
costs a wake or a page. It reads the kernel's own records in state/selfapply/, in the shapes of P-41 section 3:
- ledger.jsonl    one row per transition: {"wake", "id", "state", "reason", "title"}; the wake is the one after
                  which it happened, so the next wake is told. States told: rejected, applied, kept, rolled_back, and
                  the filing of a builders' seed update ("author": "builders").
- pipeline.json   {"active": {"id", "stage"} or null, "queue": [{"id", "title"}, ...]}
- live.json       core.selfapply.LiveRecord, plus "watch": {"proposal", "applied_wake", "window"} while one is watched
- faults.jsonl    core.cortex_host.record_faults: cortex answers the kernel did not use
- requests.jsonl  the Driver's request_core_change: {"wake", "hook", "problem", "evidence"}
"""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from pathlib import Path

from core.cortex_host import FAULTS_FILE
from core.referee import JsonlLog
from core.selfapply import APPLIED, KEPT, LEDGER_FILE, MERGE, OUTBOX_PATH, PIPELINE_FILE, REJECTED, ROLLED_BACK, SEED_AUTHOR, LiveRecord
from core.settings import Paths

log = logging.getLogger("organism.selfapply_view")

REQUESTS_FILE = "requests.jsonl"
TAIL_ROWS = 500  # ledger, fault and request rows read for one view
SHOWN_ROWS = 10  # recent changes and rollbacks the Driver is shown
REASON_CHARS = 300


@dataclass(frozen=True)
class CoreRequest:
    hook: str
    problem: str
    evidence: str


def _rows(paths: Paths, name: str, max_bytes: int) -> list[dict[str, object]]:
    try:
        return [row for row in JsonlLog(paths.selfapply / name, max_bytes).tail(TAIL_ROWS) if isinstance(row, dict)]
    except (OSError, ValueError) as error:
        log.warning("state/selfapply/%s could not be read: %s", name, error)
        return []


def _document(path: Path) -> dict[str, object]:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _short(value: object) -> str:
    return str(value or "").strip()[:REASON_CHARS]


def _result_path(row: dict[str, object]) -> str:
    return f"{OUTBOX_PATH}/{row.get('id')}/RESULT.md"


def _ledger_line(row: dict[str, object]) -> str:
    """The notice for one transition, or "" for a state the organism is not told of. The builders' seed update is told
    from its filing, which names the files both changed."""
    seed, reason, state = row.get("author") == SEED_AUTHOR, _short(row.get("reason")), row.get("state")
    name = f"The builders' seed update {row.get('id')}" if seed else f"Your core change {row.get('id')}"
    if seed and state == MERGE:
        return f"- {name} was filed by the core to bring the builders' new seed into your cortex: {reason}. Read {_result_path(row)}."
    if state == REJECTED:
        return f"- {name} was rejected: {reason}. Read {_result_path(row)}."
    if state == APPLIED:
        return f"- {name} was applied: it is live now, and the core puts it back by itself if the next wakes go worse."
    if state == KEPT:
        return f"- {name} was kept after its watch: its tests are frozen now."
    if state == ROLLED_BACK:
        return f"- {name} was rolled back: {reason}. The policy before it is live again. Read {_result_path(row)}."
    return ""


def _fault_line(faults: list[dict[str, object]]) -> str:
    if not faults:
        return ""
    hooks = ", ".join(sorted({str(row.get("hook")) for row in faults}))
    first = faults[0]
    return (f"- Your core policies failed {len(faults)} times ({hooks}); the core used its safe defaults instead. "
            f"First: {first.get('kind')}: {_short(first.get('reason'))}")


def _request_line(row: dict[str, object]) -> str:
    return (f"- The Driver asks you to repair the core policy {row.get('hook')}: {_short(row.get('problem'))} "
            f"Evidence: {_short(row.get('evidence'))}")


def wake_notices(paths: Paths, max_bytes: int, last_wake: int) -> str:
    """What happened to the core after wake last_wake, for the next wake's note; "" when nothing did."""
    def of_wake(name: str) -> list[dict[str, object]]:
        return [row for row in _rows(paths, name, max_bytes) if row.get("wake") == last_wake]

    lines = [_ledger_line(row) for row in of_wake(LEDGER_FILE)]
    lines += [_fault_line(of_wake(FAULTS_FILE)), *(_request_line(row) for row in of_wake(REQUESTS_FILE))]
    told = [line for line in lines if line]
    return "CORE CHANGES since your last wake (see core_changes):\n" + "\n".join(told) if told else ""


def _pending(pipeline: dict[str, object]) -> list[str]:
    active, queue = pipeline.get("active"), pipeline.get("queue")
    rows = [f"{active.get('id')} (in progress: {active.get('stage')})"] if isinstance(active, dict) else []
    return rows + [f"{item.get('id')} (queued: {item.get('title', '')})" for item in queue if isinstance(item, dict)] if isinstance(queue, list) else rows


def _watch(paths: Paths) -> dict[str, object] | None:
    watch = _document(paths.live_record).get("watch")
    return {key: watch.get(key) for key in ("proposal", "applied_wake", "window")} if isinstance(watch, dict) else None


def _rollbacks(paths: Paths, max_bytes: int) -> list[dict[str, object]]:
    return [row for row in _rows(paths, LEDGER_FILE, max_bytes) if row.get("state") == ROLLED_BACK]


def selfapply_status(paths: Paths, max_bytes: int) -> dict[str, object]:
    """The dashboard's selfapply block: the live slot and commit, the change under watch, how many proposals wait or
    run, and the last rollback."""
    live = LiveRecord(paths.live_record).read()
    rollbacks = _rollbacks(paths, max_bytes)
    last = rollbacks[-1] if rollbacks else None
    return {
        "live_slot": live.slot if live else None, "live_commit": live.commit if live else None, "under_watch": _watch(paths),
        "pending": len(_pending(_document(paths.selfapply / PIPELINE_FILE))),
        "last_rollback": {"id": last.get("id"), "wake": last.get("wake"), "reason": _short(last.get("reason"))} if last else None,
    }


def driver_text(paths: Paths, max_bytes: int) -> str:
    """The Driver's Core changes section: proposals pending, the change under watch, recent results and rollbacks."""
    pending = _pending(_document(paths.selfapply / PIPELINE_FILE))
    watch = _watch(paths)
    ended = [row for row in _rows(paths, LEDGER_FILE, max_bytes) if row.get("state") in (REJECTED, APPLIED, KEPT, ROLLED_BACK)]
    lines = [f"pending: {', '.join(pending) if pending else 'none'}",
             f"under watch: {watch['proposal']}, applied after wake {watch['applied_wake']}, watched for {watch['window']} wakes"
             if watch else "under watch: none"]
    lines += [f"- wake {row.get('wake')}: {row.get('id')} ({_short(row.get('title'))}) {row.get('state')}"
              + (f": {_short(row.get('reason'))}" if row.get("reason") else "") for row in ended[-SHOWN_ROWS:]]
    return "\n".join(lines)


def record_request(paths: Paths, max_bytes: int, wake: int, request: CoreRequest) -> None:
    """The Driver's request_core_change, told to the next wake (wake_notices)."""
    paths.selfapply.mkdir(parents=True, exist_ok=True)
    JsonlLog(paths.selfapply / REQUESTS_FILE, max_bytes).append(
        {"wake": wake, "hook": request.hook, "problem": request.problem, "evidence": request.evidence})
