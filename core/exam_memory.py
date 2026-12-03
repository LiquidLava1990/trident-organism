"""The long_memory ledger (P-58): the dossiers shown and the questions set, kept in state/ only.

state/long_memory.json holds every dossier the exams issued (its facts as issued, never regenerated, and its prose
only while its exam is open), each with a status: issued (memo in world/, exam open), seen (closed after an answered
wake), unseen (closed with the mind absent, or reconciled without a graded record) or void (its exam was voided). Only
seen dossiers are ever asked about. Questions keep their secret, scope, size cap and call budget.

Durability: write_ledger writes long_memory.json.new whole, rotates a main that parses to long_memory.json.1, then
renames .new into place; read_ledger tries main, .new, then .1, so every crash point leaves a parsing copy. When none
parses the family is paused and nothing is written (Ledger.update raises LedgerUnreadable).
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import shutil
import threading
import time
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from pathlib import Path

from core import winproc
from core.errors import SeedError
from core.snapshot import raw_path
from core.vitals import write_state
from core.world import long_memory as lm

log = logging.getLogger("organism.exam_memory")

LEDGER = "long_memory.json"
MEMO_FILE = "DOSSIER.md"  # the memo in world/exam_<n>/, the core's: deleted by name when its exam closes
ABSENT = ".absent"  # a budget record saying no readable solution existed at the call budget
DOSSIERS_KEPT = 64  # the newest dossiers that keep their facts (the largest reach), besides any an open question names
QUESTIONS_KEPT = 20
READ_TRIES, READ_PAUSE_S = 3, 0.1  # a state read retried within about 0.2 s before a failure counts (retried)
ISSUED, SEEN, UNSEEN, VOID = "issued", "seen", "unseen", "void"
WITHHELD = "[withheld: quotes a dossier]"
UNREADABLE_TEXT = ("state/long_memory.json, long_memory.json.new and long_memory.json.1 cannot be read, so long_memory "
                   "is paused and nothing is written there. Restore state/long_memory.json from long_memory.json.1, or "
                   "delete all three to start a fresh ledger")


def exam_isolated_at_setup(marker: Path) -> bool:
    """Whether setup's selftest proved the exam container (exam_isolated in state/setup.json). A missing or unreadable
    marker never did."""
    try:
        selftest = json.loads(marker.read_text(encoding="utf-8")).get("selftest")
    except FileNotFoundError:
        return False
    except (OSError, ValueError, AttributeError) as error:
        log.warning("the setup marker %s cannot be read (%s), so the exam container counts as not proved: run setup again", marker, error)
        return False
    return isinstance(selftest, dict) and selftest.get("exam_isolated") is True


class LedgerUnreadable(SeedError):
    """Every copy of the ledger is unreadable: long_memory is paused until the owner restores or deletes it."""


@dataclass(frozen=True)
class Memo:
    label: str
    text: str


@dataclass(frozen=True)
class Question:
    task_id: str
    spec: lm.MemorySpec
    secret: int
    cap: int
    calls: int
    statement: str


def empty_ledger() -> dict[str, object]:
    return {"version": 1, "next_label": 1, "dossiers": [], "questions": {}}


# ---------------------------------------------------------------- the file

def _copies(path: Path) -> tuple[Path, Path, Path]:
    """(main, .new, .1) of the ledger at path."""
    return path, path.with_name(path.name + ".new"), path.with_name(path.name + ".1")


def _parsed(path: Path) -> dict[str, object] | None:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    if isinstance(data, dict) and isinstance(data.get("dossiers"), list) and isinstance(data.get("questions"), dict):
        return data
    return None


def read_ledger(path: Path) -> dict[str, object] | None:
    """The ledger from main, else .new, else .1; an empty one when none exists; None when copies exist and none parses."""
    copies = _copies(path)
    for copy in copies:
        data = _parsed(copy)
        if data is not None:
            return data
    if any(copy.exists() for copy in copies):
        log.error(UNREADABLE_TEXT)
        return None
    return empty_ledger()


def write_ledger(path: Path, ledger: dict[str, object]) -> None:
    """Write the ledger whole by rotation: .new first, a main that parses becomes .1, then .new becomes main. A main
    that does not parse is never rotated over the backup."""
    main, new, backup = _copies(path)
    main.parent.mkdir(parents=True, exist_ok=True)
    new.write_text(json.dumps(ledger, indent=1, ensure_ascii=False), encoding="utf-8")
    if _parsed(main) is not None:
        os.replace(main, backup)
    elif main.exists():
        log.warning("%s does not parse: it is replaced without being kept as %s, which stays the backup", main, backup.name)
    os.replace(new, main)


class Ledger:
    """The ledger file behind one lock: read, or changed and written whole. Never written while unreadable."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()

    def read(self) -> dict[str, object] | None:
        with self._lock:
            return read_ledger(self._path)

    def paused(self) -> str:
        """Why long_memory is paused by its ledger ("" when it is readable)."""
        return "" if self.read() is not None else UNREADABLE_TEXT

    def update[T](self, change: Callable[[dict[str, object]], T]) -> T:
        """Apply change to the ledger and write it; raises LedgerUnreadable (nothing written) when it cannot be read."""
        with self._lock:
            ledger = read_ledger(self._path)
            if ledger is None:
                raise LedgerUnreadable(UNREADABLE_TEXT)
            result = change(ledger)
            write_ledger(self._path, ledger)
            return result


# ---------------------------------------------------------------- dossiers

def _entries(ledger: dict[str, object]) -> list[dict[str, object]]:
    return [entry for entry in ledger["dossiers"] if isinstance(entry, dict)]  # type: ignore[union-attr]


def _entry_for(ledger: dict[str, object], exam: int) -> dict[str, object] | None:
    return next((entry for entry in _entries(ledger) if entry.get("exam") == exam), None)


def _dossiers(ledger: dict[str, object], statuses: Iterable[str] | None = None) -> list[lm.Dossier]:
    """The dossiers that still hold facts, oldest first; only those of statuses when given."""
    wanted = set(statuses) if statuses is not None else None
    found = [lm.dossier_from(entry) for entry in _entries(ledger) if wanted is None or entry.get("status") in wanted]
    return sorted((dossier for dossier in found if dossier is not None), key=lambda dossier: dossier.number)


def issue_memo(ledger: dict[str, object], exam: int, level: int) -> Memo:
    """The memo of exam, issued now at level from a fresh secret, or the one already issued for that exam (issued again
    from its stored facts when a reconcile closed it; replaced by a fresh one when its facts are gone)."""
    entry = _entry_for(ledger, exam)
    if entry is not None:
        memo = _reissued(entry)
        if memo is not None:
            return memo
        ledger["dossiers"].remove(entry)  # type: ignore[union-attr]
        log.warning("the memo of exam %s had no facts left to state again, so a fresh dossier replaces it", exam)
    number = int(ledger["next_label"])  # type: ignore[call-overload]
    secret = secrets.randbits(64)
    dossier = lm.issue_dossier(secret, level, f"D-{number}", _dossiers(ledger))
    text = lm.render(dossier)
    ledger["next_label"] = number + 1
    ledger["dossiers"].append(lm.dossier_record(dossier) | {"exam": exam, "secret": secret, "status": ISSUED, "text": text})  # type: ignore[union-attr]
    return Memo(dossier.label, text)


def _reissued(entry: dict[str, object]) -> Memo | None:
    """An exam's entry as an issued memo: as it stands while issued with its prose, else restored to issued with its
    stored facts stated again. None when no facts are left to state."""
    if entry.get("status") == ISSUED and entry.get("text"):
        return Memo(str(entry["label"]), str(entry["text"]))
    dossier = lm.dossier_from(entry)
    if dossier is None:
        return None
    text = lm.render(lm.restated(dossier, int(entry.get("secret") or 0)))  # type: ignore[call-overload]
    entry["status"], entry["text"] = ISSUED, text
    return Memo(dossier.label, text)


def memo_text(ledger: dict[str, object], exam: int) -> str:
    """The memo of exam as issued, while it is still open ("" otherwise)."""
    entry = _entry_for(ledger, exam)
    return str(entry.get("text", "")) if entry is not None and entry.get("status") == ISSUED else ""


def _close(entry: dict[str, object], status: str) -> None:
    entry["status"] = status
    entry.pop("text", None)


def close_memo(ledger: dict[str, object], exam: int, answered: bool) -> bool:
    """Close exam's memo: seen when its grading wake answered, else unseen. Whether anything changed."""
    entry = _entry_for(ledger, exam)
    if entry is None or entry.get("status") != ISSUED:
        return False
    _close(entry, SEEN if answered else UNSEEN)
    return True


def void_exam(ledger: dict[str, object], exam: int) -> bool:
    """A voided exam's memo is never asked about. Whether anything changed."""
    entry = _entry_for(ledger, exam)
    if entry is None or entry.get("status") == VOID:
        return False
    _close(entry, VOID)
    return True


def reconcile(ledger: dict[str, object], pending_exam: int | None, graded_exams: set[int]) -> bool:
    """Close every issued memo whose exam is not the pending one: seen when that exam has a graded record, else unseen
    (a crash between the exam closing and its memo closing). Whether anything changed."""
    stale = [entry for entry in _entries(ledger) if entry.get("status") == ISSUED and entry.get("exam") != pending_exam]
    for entry in stale:
        _close(entry, SEEN if entry.get("exam") in graded_exams else UNSEEN)
    return bool(stale)


def seen_count(ledger: dict[str, object]) -> int:
    """How many dossiers the organism was shown and answered in (seen), facts kept or not."""
    return sum(entry.get("status") == SEEN for entry in _entries(ledger))


def eligible(ledger: dict[str, object]) -> bool:
    """Whether a question can be set: at least one seen dossier."""
    return bool(_dossiers(ledger, (SEEN,)))


def retain(ledger: dict[str, object], open_tasks: set[str]) -> None:
    """Keep the facts of the newest DOSSIERS_KEPT dossiers and of every one an open question reads; older entries keep
    only their label, exam and status. Keep the QUESTIONS_KEPT newest questions and every open one."""
    questions: dict[str, dict[str, object]] = ledger["questions"]  # type: ignore[assignment]
    protected = {str(label) for task in open_tasks for label in questions.get(task, {}).get("referenced", [])}  # type: ignore[attr-defined]
    holding = sorted((entry for entry in _entries(ledger) if entry.get("facts")), key=lambda entry: lm.label_number(str(entry["label"])))
    for entry in holding[:-DOSSIERS_KEPT]:
        if entry["label"] not in protected:
            for key in ("facts", "aliases", "synonyms", "text"):
                entry.pop(key, None)
    newest = sorted(questions, key=lambda task: int(questions[task].get("exam", 0)))[-QUESTIONS_KEPT:]  # type: ignore[call-overload]
    ledger["questions"] = {task: questions[task] for task in questions if task in newest or task in open_tasks}


# ---------------------------------------------------------------- questions

def new_question(ledger: dict[str, object], level: int, exam: int, task_id: str) -> Question | None:
    """Set a question at level about seen dossiers within reach (the newest A(L) below level 7, the newest one's topic
    from there) and record it under task_id; None when no dossier was seen yet."""
    kept = _dossiers(ledger, (SEEN,))
    if not kept:
        return None
    within = kept[-lm.reach(level):]
    topic = within[-1].topic if level >= lm.TOPIC_SCOPE_FROM else ""
    scope = [dossier for dossier in within if dossier.topic == topic] if topic else within[-lm.asked(level):]
    spec = lm.MemorySpec(level, tuple(scope), lm.referenced(scope, kept), topic)
    secret = secrets.randbits(62)
    ledger["questions"][task_id] = {  # type: ignore[index]
        "exam": exam, "level": level, "secret": secret, "labels": [dossier.label for dossier in scope],
        "referenced": [dossier.label for dossier in spec.referenced], "topic": topic,
        "cap": lm.solution_cap(lm.compact_bytes(spec.referenced)), "calls": lm.calls_budget(level)}
    return _question(ledger, task_id, spec)


def _question(ledger: dict[str, object], task_id: str, spec: lm.MemorySpec) -> Question:
    entry: dict[str, object] = ledger["questions"][task_id]  # type: ignore[index]
    secret, cap, calls = int(entry["secret"]), int(entry["cap"]), int(entry["calls"])  # type: ignore[call-overload]
    statement = lm.question_statement(spec, task_id, lm.shown_examples(spec, secret), cap, calls)
    return Question(task_id, spec, secret, cap, calls, statement)


def question_spec(ledger: dict[str, object], task_id: str) -> lm.MemorySpec | None:
    """The spec of a recorded question, rebuilt from the ledger; None when it or a dossier it reads is gone."""
    entry = ledger["questions"].get(task_id)  # type: ignore[union-attr]
    if not isinstance(entry, dict):
        return None
    by_label = {dossier.label: dossier for dossier in _dossiers(ledger)}
    labels, read = entry.get("labels", []), entry.get("referenced", [])
    if not all(label in by_label for label in [*labels, *read]):
        return None
    return lm.MemorySpec(int(entry["level"]), tuple(by_label[label] for label in labels),
                         tuple(by_label[label] for label in read), str(entry.get("topic", "")))


def recorded_question(ledger: dict[str, object], task_id: str) -> Question | None:
    """A recorded question with its statement, rebuilt from the ledger; None when it cannot be rebuilt."""
    spec = question_spec(ledger, task_id)
    return None if spec is None else _question(ledger, task_id, spec)


# ---------------------------------------------------------------- the body and the Driver

def _delete_inside(folder: Path, name: str) -> None:
    """Delete folder/name inside folder opened as a plain folder (never through a link); already gone is fine."""
    try:
        with winproc.open_folder(raw_path(folder)) as handle:
            winproc.delete_tree(name, parent=handle)
    except FileNotFoundError:
        return


def sweep(body: Path, pending_exam: int | None) -> None:
    """Delete MEMO_FILE from every world/exam_<n>/ folder but the pending exam's. A failure is logged and retried at
    the next sweep."""
    world = body / "world"
    try:
        entries = sorted(os.scandir(world), key=lambda entry: entry.name)  # sorted: the same order, and log, every run
    except FileNotFoundError:
        return
    except OSError as error:
        log.warning("%s cannot be listed (%s), so no memo is swept now: the next sweep tries again. Check that world/ "
                    "in the body is a plain folder", world, error)
        return
    keep = f"exam_{pending_exam}" if pending_exam is not None else None
    for entry in entries:
        if entry.name == keep or not entry.name.startswith("exam_") or entry.is_symlink() or entry.is_junction():
            continue
        if not os.path.lexists(os.path.join(entry.path, MEMO_FILE)):
            continue
        try:
            _delete_inside(Path(entry.path), MEMO_FILE)
        except (OSError, SeedError) as error:
            log.warning("%s/%s could not be deleted (%s): the next sweep tries again", entry.name, MEMO_FILE, error)


def sweep_copies(copies: Path, pending_exam: int | None) -> None:
    """Delete the budget records (state/exam_copies/exam_<n>/) of every exam but the pending one."""
    if not copies.is_dir():
        return
    for folder in sorted(copies.iterdir()):
        if folder.name == f"exam_{pending_exam}":
            continue
        try:
            shutil.rmtree(folder)
        except OSError as error:
            log.warning("the budget records %s could not be deleted (%s): the next sweep tries again. A file there "
                        "held open by another program is the usual cause", folder, error)


def reset_calls(path: Path, exam: int) -> None:
    """A new exam opened: its call count starts at 0 (state/exam_calls.json, written whole and atomically)."""
    write_state(path, {"exam": exam, "calls": 0, "taken": False})


def retried[T](read: Callable[[], T]) -> T:
    """read() again, READ_TRIES times at most and READ_PAUSE_S apart, while it raises OSError (an antivirus or indexer
    holding a state file for a moment) or returns None; its last result or error stands. About 0.2 s at worst, so a
    model call it runs in is barely slowed."""
    for _attempt in range(READ_TRIES - 1):
        try:
            result = read()
        except FileNotFoundError:
            raise
        except OSError as error:
            log.debug("a state read failed (%s): trying again in %s s", error, READ_PAUSE_S)
        else:
            if result is not None:
                return result
        time.sleep(READ_PAUSE_S)
    return read()


def _calls_record(path: Path, exam: int) -> dict[str, object]:
    """exam's call record as stored; a fresh one when there is none or it is another exam's. A file that stays
    unreadable (retried), or is malformed, is logged and comes back with calls None (unknown): the caller fails closed."""
    try:
        record = retried(lambda: json.loads(path.read_text(encoding="utf-8")))
    except FileNotFoundError:
        return {"exam": exam, "calls": 0, "taken": False}
    except (OSError, ValueError) as error:
        return _unknown_count(path, exam, str(error))
    if not _is_calls_record(record):
        return _unknown_count(path, exam, f"not an exam, calls and taken record: {str(record)[:120]}")
    return record if record.get("exam") == exam else {"exam": exam, "calls": 0, "taken": False}


def _is_calls_record(record: object) -> bool:
    if not isinstance(record, dict) or not isinstance(record.get("taken"), bool):
        return False
    calls = record.get("calls")
    return calls is None or (isinstance(calls, int) and not isinstance(calls, bool) and calls >= 0)


def _unknown_count(path: Path, exam: int, why: str) -> dict[str, object]:
    log.error("%s cannot be read (%s), so the call count of exam %s is unknown and its long_memory solution is taken as "
              "it stands now (once). The file is left as it is: if it stays unreadable, delete state/exam_calls.json, "
              "which the next exam writes afresh", path, why, exam)
    return {"exam": exam, "calls": None, "taken": False}


def counted_call(path: Path, exam: int) -> dict[str, object]:
    """Count one model call of exam and return the record; a record of another exam (or none) starts again at 0. An
    unreadable one comes back with calls None (unknown) and is never written back. The caller holds the ExamBook lock."""
    record = _calls_record(path, exam)
    if record["calls"] is not None:
        record["calls"] = int(record["calls"]) + 1  # type: ignore[call-overload]
        write_state(path, record)
    return record


def question_calls(ledger: dict[str, object] | None, task_id: str) -> int | None:
    """The call budget S stored with a question (never rebuilding it); None when it cannot be read."""
    questions = ledger.get("questions") if ledger is not None else None
    record = questions.get(task_id) if isinstance(questions, dict) else None
    calls = record.get("calls") if isinstance(record, dict) else None
    return calls if isinstance(calls, int) and not isinstance(calls, bool) and calls > 0 else None


def mark_taken(path: Path, record: dict[str, object]) -> None:
    """Record that exam's solution was taken; an unknown count (calls None) is never written back."""
    if record["calls"] is not None:
        write_state(path, record | {"taken": True})


def take_record(copies: Path, exam: int, task_id: str, source: bytes | None) -> None:
    """The solution as it stands at the call budget: exam_<n>/<task_id>.py, or <task_id>.absent when there is none.
    The first record taken stands: a later take (an unknown count fails closed on every call) changes nothing."""
    if taken_record(copies, exam, task_id)[0]:
        return
    folder = copies / f"exam_{exam}"
    folder.mkdir(parents=True, exist_ok=True)
    if source is None:
        (folder / f"{task_id}{ABSENT}").write_bytes(b"")
    else:
        (folder / f"{task_id}.py").write_bytes(source)


def taken_record(copies: Path, exam: int, task_id: str) -> tuple[bool, bytes | None]:
    """(taken, source): whether the record was taken, and its bytes (None for .absent: graded as no solution)."""
    folder = copies / f"exam_{exam}"
    if (folder / f"{task_id}{ABSENT}").is_file():
        return True, None
    try:
        return True, (folder / f"{task_id}.py").read_bytes()
    except FileNotFoundError:
        return False, None


def _names(ledger: dict[str, object]) -> set[str]:
    """Every entity, alias and topic of a dossier that still holds facts."""
    names: set[str] = set()
    for dossier in _dossiers(ledger):
        names.update(fact.entity for fact in dossier.facts)
        names.update(alias for alias, _ in dossier.aliases)
        names.add(dossier.topic)
    return names


def redact(lines: Sequence[str], ledger: dict[str, object]) -> list[str]:
    """The lines with every one naming a kept dossier's entity, alias or topic replaced by WITHHELD."""
    names = _names(ledger)
    return [WITHHELD if any(name in line for name in names) else line for line in lines]
