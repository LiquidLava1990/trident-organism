"""Exam wakes (DESIGN.md 9 and 9b): the World wired into the organism's wakes.

An exam wake opens a set of fresh tasks in body/world/exam_<n>/<task_id>/TASK.md (statement and visible
examples only). After the wake the core verifies every solution.py the organism wrote on hidden cases with a
fresh nonce, running the solution in the sandbox in judge mode through a small harness the core writes into
body/tmp. A solution that crashes, times out or prints garbage fails cleanly; it is never a core error, and an
exam result never causes a revert.

state/world.json is the curriculum: per practice family its level (full marks at first sight at a level raise it
by JUMP_LEVELS, else two passes in a row by one, never past the family's proven top_level; it never falls), the attempts and hidden cases passed at the current level (the mastery band), and when it
was last examined. Every world.reserved_every exam wakes the set comes from the RESERVED families instead: their
first-meeting pass rate is the novelty gauge, each reserved task is verified three times with different nonces
for the reliability gauge, and reserved results never move a practice level. A reserved family met once is released
into practice at level 1 (P-57 F2, data["released"]) and leaves the novelty draw; staged_build keeps its own chain. Results are appended to
state/world.jsonl, each with its share of hidden cases passed; old exam folders are pruned to the last EXAMS_KEPT,
plus up to EXAMS_PINNED_MAX holding KEEP_FILE. What each result moved (core.outcome.FamilyGain) waits in state/world.json until a wake takes it (take_gains).

An exam is graded once, after the wake that held it, and is then closed: there is no re-grade. Its folder then holds
CLOSED_MARKER saying so, and its record in state/world.jsonl keeps when it closed: a solution written into a kept closed
folder after that is named in the next wake's note (closed_work_text), with where the open exam is. It is graded only
when the organism had a real chance at it: a wake the mind was absent for (core.lanes.mind_absent: ended by time
or by the node after almost no steps) and that wrote no solution leaves it open for the next wake, at most EXAM_HOLDS_MAX wakes in a row.
An exam graded before that rule, in such a wake, is voided at start (void_unanswered): its results stop counting.
An exam of a voided wake (core.node_watch: the model node was disrupted) is held for the next wake too, never graded
from it and never counted as a hold (hold_voided); after VOID_HOLDS_MAX voided wakes it is graded as it stands, so
voids can never keep an exam open for ever.
"""

from __future__ import annotations

import json
import logging
import random
import secrets
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, replace
from pathlib import Path

from core import exam_memory, exam_pins, exam_release, exam_staged, novelty, winproc, world
from core.agi_gauges import agi_gauges
from core.exam_dialects import dialect_tasks, record_dialect
from core.exam_memory_desk import MEMO_LINE, MemoryDesk, memory_status
from core.exam_pins import EXAMS_KEPT, EXAMS_PINNED_MAX, KEEP_FILE
from core.exam_tasks import (
    PRACTICE, RELIABILITY_RUNS, RESERVED, ExamTask, Graded, Grader, count_reliability, first_share, full_marks, generated, grader,
    no_solution, share as _share,
)
from core.lanes import mind_absent
from core.outcome import ALMOST_BAND, NOVELTY_CREDIT, FamilyGain
from core.referee import JsonlLog
from core.settings import NOVELTY_DIALECTS, Paths, Settings
from core.snapshot import raw_path
from core.errors import SeedError
from core.exam_staged import PREVIOUS, STAGED
from core.tools import QUIESCE_S, ExamMembranePort, RunOutcome, body_modified, read_body_bytes, write_inside
from core.vitals import read_state, write_state
from core.novelty import practice_names
from core.world import long_memory
from core.world_saturation import WORLD_STATE

log = logging.getLogger("organism.exams")

__all__ = ["EXAMS_KEPT", "EXAMS_PINNED_MAX", "KEEP_FILE", "ExamBook", "ExamTask", "Graded", "WORLD_LOG", "world_status",
           "world_text"]

WORLD_LOG = "world.jsonl"
FAMILIES_PER_EXAM = 3
PASSES_TO_LEVEL_UP = 2
JUMP_LEVELS = 2  # a family passed with every case at its first exam at a level rises this many levels at once
UNPAID_KEPT = 200  # family results graded and not yet taken by a wake (take_gains); older ones are dropped
RUN_MARGIN_S = 10.0  # the least margin for interpreter start and import, beyond the task's own time limit
START_FACTOR = 3.0  # the margin is this many times a measured trivial sandboxed run, never under RUN_MARGIN_S
START_PROBE = "exam_start_probe_"  # the trivial script the start is measured with, in tmp/
PROBE_TIMEOUT_S = 120.0  # a start probe that takes this long gives the largest margin: START_FACTOR times this
SOLUTION = "solution.py"
EXAM_HARNESS = "exam_harness.py"  # the harness's name beside solution.py in the exam container (P-58)
EXAM_HOLDS_MAX = 3  # wakes in a row an exam stays open because the mind never answered; past that it is graded as it stands
VOID_HOLDS_MAX = 3  # voided wakes an exam stays open through, counted apart from EXAM_HOLDS_MAX; past that it is graded as it stands
CLOSED_TEXT = "The exam is now closed: there is no re-grade. Each family comes again in a later exam, at the level it has now."
CLOSED_MARKER = "CLOSED.md"  # written into an exam's folder when it is graded and closed
CLOSED_MARKER_TEXT = ("Exam {exam} was graded at wake {wake} and is closed. Nothing written in this folder is ever graded "
                      "again. Each family comes back in a later exam at its current level.\n")
LATE_WORK_TEXT = ("Closed exam folders written in after grading: {folders}. A closed exam is never graded again, so that "
                  "work is wasted.")
OPEN_EXAM_AT = "The open exam is in {folder}."
NO_EXAM_OPEN = "No exam is open now: each family comes back in a later exam at its current level."
HELD_TEXT = "the wake it was set in ended before the mind could answer it."
GRADING_FAILED_TEXT = ("it could not be graded after the last wake, because grading itself failed (the core logged why). "
                       "It is graded after this wake; your solutions may still change until then.")
HARNESS = r'''
import contextlib, io, json, runpy, sys


def load(path):
    with contextlib.redirect_stdout(io.StringIO()):
        namespace = runpy.run_path(path, run_name="solution")
    return namespace["solve"]


def one(solve, x):
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            y = solve(x)
        json.dumps(y, allow_nan=False)
        return y
    except BaseException:
        return {"__error__": "error"}


def main():
    request = json.loads(sys.stdin.read())
    try:
        solve = load(request["solution"])
        results = [one(solve, x) for x in request["inputs"]]
    except BaseException:
        results = [{"__error__": "error"} for _ in request["inputs"]]
    sys.__stdout__.write("\n" + request["marker"] + json.dumps(results) + "\n")


main()
'''


class ExamBook:
    """The curriculum, the open exam and the gauges. Thread-safe: the dashboard and the Driver read while wakes run."""

    def __init__(self, paths: Paths, settings: Callable[[], Settings], sandbox: ExamMembranePort,
                 beat: Callable[[], None] = lambda: None, rng: random.Random | None = None) -> None:
        self._paths = paths
        self._settings = settings
        self._sandbox = sandbox
        self._beat = beat
        self._rng = rng or random.Random(secrets.randbits(64))
        self._lock = threading.RLock()
        self._file = paths.state / WORLD_STATE
        self._margin_s: float | None = None  # the start margin of the sitting being graded; measured on first use
        self._memory = MemoryDesk(paths, settings, self._graded_exams, lambda: self._sandbox.exam_ready())

    # ------------------------------------------------------------ state

    def _load(self) -> dict[str, object]:
        data = read_state(self._file)
        data.setdefault("exams", 0)
        data.setdefault("families", {})
        data.setdefault("reserved", {})
        data.setdefault("novelty", {"meetings": 0, "passed": 0})
        data.setdefault("reliability", {"runs": 0, "passes": 0})
        data.setdefault("pending", None)
        data.setdefault("unpaid", [])
        exam_staged.state(data)
        if exam_release.release(data):
            write_state(self._file, data)  # the migration is written once, so it is logged once
        joined = [long_memory.NAME] if self._settings().world.long_memory else []  # the only creator of its row (P-58)
        for family in [*practice_names(data), *joined]:
            data["families"].setdefault(family, {"level": 1, "streak": 0, "last_exam": -1, "attempts": 0,  # type: ignore[union-attr]
                                                  "cases_passed": 0, "cases_total": 0})
        return data

    def _graded_exams(self) -> set[int]:
        """The exams state/world.jsonl holds a graded record of, among the last EXAMS_KEPT."""
        return {int(entry["exam"]) for entry in _graded(self._world_log().tail(EXAMS_KEPT))}  # type: ignore[call-overload]

    def _families(self, data: dict[str, object]) -> dict[str, dict[str, object]]:
        return data["families"]  # type: ignore[return-value]

    # ------------------------------------------------------------ reading

    def enabled(self) -> bool:
        return self._settings().world.enabled

    def levels(self) -> dict[str, int]:
        with self._lock:
            return {name: int(row["level"]) for name, row in self._families(self._load()).items()}  # type: ignore[call-overload]

    def level_total(self) -> int | None:
        """The world_level vital: the levels practice families climbed, None while the World is switched off. A family
        released into practice (core.exam_release) counts from its level 1 up, so a release is never a level rise:
        checks pay (core.loops) and the flat alarm (core.alarms) read only climbing."""
        return _climbed(self.levels()) if self.enabled() else None

    def pass_rates(self) -> dict[str, float]:
        """Per practice family examined at its current level: the share of hidden cases passed there."""
        with self._lock:
            rows = self._families(self._load())
        return {name: round(int(row["cases_passed"]) / int(row["cases_total"]), 3)  # type: ignore[call-overload]
                for name, row in rows.items() if int(row["cases_total"])}  # type: ignore[call-overload]

    def pass_rate(self) -> float | None:
        rates = list(self.pass_rates().values())
        return round(sum(rates) / len(rates), 3) if rates and self.enabled() else None

    def pending(self) -> dict[str, object] | None:
        with self._lock:
            pending = self._load()["pending"]
        return pending if isinstance(pending, dict) else None

    def take_gains(self) -> tuple[FamilyGain, ...]:
        """What the exams graded since the last call moved, each handed out once to the wake paid for it."""
        with self._lock:
            data = self._load()
            unpaid = data["unpaid"]
            if not unpaid:
                return ()
            data["unpaid"] = []
            write_state(self._file, data)
        return tuple(_family_gain(row) for row in unpaid if isinstance(row, dict) and isinstance(row.get("family"), str))  # type: ignore[union-attr]

    def status(self) -> dict[str, object]:
        """For the dashboard, the Driver and runner status: per-family levels and rates, and the 9b gauges."""
        return world_status(self._paths, admissible=self._settings().world.admissible_dialects)

    def closed_work_text(self) -> str:
        """For the wake's note: the late work line (_late_work_text) and the pinned folders the last prune deleted past
        the cap, each named once (_take_pruned_pins_text); "" when there is neither."""
        return " ".join(text for text in (self._late_work_text(), self._take_pruned_pins_text()) if text)

    def _late_work_text(self) -> str:
        """One plain line naming the kept closed exam folders that hold a solution written after their exam closed,
        and where the open exam is ("" when there are none). Only the last EXAMS_KEPT graded exams are looked at, each
        solution through the confined reader; a record or file that cannot be read is skipped."""
        graded = _graded(self._world_log().tail(EXAMS_KEPT))
        folders = [_exam_folder(int(entry["exam"])) for entry in graded if self._written_after_close(entry)]  # type: ignore[call-overload]
        if not folders:
            return ""
        pending = self.pending()
        where = OPEN_EXAM_AT.format(folder=pending["folder"]) if pending is not None else NO_EXAM_OPEN
        return f"{LATE_WORK_TEXT.format(folders=', '.join(folders))} {where}"

    def _take_pruned_pins_text(self) -> str:
        """The pinned folders the last prune deleted past EXAMS_PINNED_MAX, handed out once ("" when none)."""
        with self._lock:
            data = self._load()
            pruned = data.pop("pruned_pins", None)
            if not pruned:
                return ""
            write_state(self._file, data)
        return exam_pins.pruned_pins_text(pruned)  # type: ignore[arg-type]

    def _written_after_close(self, entry: dict[str, object]) -> bool:
        """Whether a solution in a graded exam's folder was written after the exam closed: after the close time in its
        record or, for a record from before close times were kept, after its CLOSED_MARKER. With neither it is skipped."""
        body = self._paths.body
        folder = body / _exam_folder(int(entry["exam"]))  # type: ignore[call-overload]
        closed_at = _close_time(entry)
        if closed_at is None:
            closed_at = body_modified(body, folder / CLOSED_MARKER)
        if closed_at is None:
            return False
        written = (body_modified(body, folder / str(result.get("task_id")) / SOLUTION) for result in _results(entry))
        return any(modified is not None and modified > closed_at for modified in written)

    # ------------------------------------------------------------ opening an exam

    def open_exam(self, wake: int) -> str:
        """Write a fresh task set into body/world/exam_<n>/ and remember it. Returns the text for the wake context."""
        with self._lock:
            data = self._load()
            number = int(data["exams"]) + 1  # type: ignore[call-overload]
            kind, tasks, note = self._sitting(data, number)
            folder = _exam_folder(number)
            for task, stated in tasks:
                self._write_task(folder, task.task_id, stated.statement)
            memo = self._memory.issue(number, int(self._families(data).get(long_memory.NAME, {}).get("level", 1)))  # type: ignore[call-overload]
            data["exams"] = number
            data["pending"] = {"exam": number, "kind": kind, "wake": wake, "folder": folder,
                               "tasks": [task.as_dict() for task, _ in tasks]} | ({"note": note} if note else {}) | ({"memo": memo} if memo else {})
            self._begin_part(data, wake, folder, tasks)
            write_state(self._file, data)
            self._memory.reset_calls(number)
        self._memory.sweep(number)
        self._prune()
        return _exam_text(data["pending"])  # type: ignore[arg-type]

    def reopen(self, wake: int) -> str:
        """The open exam handed to this wake: the text for its context, saying why it is still open ("" when no exam
        is open). Held over from a wake the mind was absent for, or left open because grading could not run."""
        with self._lock:
            data = self._load()
            pending = data["pending"]
            if not isinstance(pending, dict):
                return ""
            held = pending.get("held_after") == pending.get("wake")
            pending["wake"] = wake
            write_state(self._file, data)
        why = (HELD_TEXT if held else GRADING_FAILED_TEXT)
        return f"This exam is still open: {why} {_exam_text(pending)}"

    def is_held(self) -> bool:
        """Whether the open exam was held open on purpose after its wake (grade_pending), waiting for the next one."""
        pending = self.pending()
        return pending is not None and pending.get("held_after") == pending.get("wake")

    def _sitting(self, data: dict[str, object], number: int) -> tuple[str, list[tuple[ExamTask, world.WorldTask]], str]:
        """Exam number's kind, tasks and note. Every reserved_every-th exam is a novelty sitting: under
        world.novelty_supply "dialects" never-met families first, then dialect items (core.novelty), and with nothing
        left a practice exam that says so (EMPTY_POOL_TEXT); under "reserved" reserved families only, while any wait."""
        options = self._settings().world
        novel = number % options.reserved_every == 0
        if novel and options.novelty_supply == NOVELTY_DIALECTS:
            tasks = self._tasks(data, RESERVED)
            tasks += dialect_tasks(data, FAMILIES_PER_EXAM - len(tasks), self._rng, {task.family for task, _ in tasks}, number,
                                   admissible=options.admissible_dialects)
            if tasks:
                return RESERVED, tasks, ""
            return PRACTICE, self._tasks(data, PRACTICE), novelty.EMPTY_POOL_TEXT
        kind = RESERVED if novel and exam_release.unreleased(data) else PRACTICE
        return kind, self._tasks(data, kind), ""

    def _tasks(self, data: dict[str, object], kind: str) -> list[tuple[ExamTask, world.WorldTask]]:
        return [self._task(data, family, kind) for family in self._draw(data, kind)]

    def _draw(self, data: dict[str, object], kind: str) -> list[str]:
        """Practice (released families too): least recently examined first. Reserved: those not released, never met
        first, then least recently met."""
        if kind == PRACTICE:
            rows = self._families(data)
            memory = self._memory.drawable()
            names = sorted((name for name in rows if not world.family_def(name).ledger_only or (name == long_memory.NAME and memory)),
                           key=lambda name: (int(rows[name]["last_exam"]), name))
        else:
            met: dict[str, dict[str, object]] = data["reserved"]  # type: ignore[assignment]
            names = sorted(exam_release.unreleased(data), key=lambda name: (name in met, int(met.get(name, {}).get("met_exam", 0)), name))  # type: ignore[call-overload]
        return exam_staged.chain_first(data, names[:FAMILIES_PER_EXAM], FAMILIES_PER_EXAM)

    def _begin_part(self, data: dict[str, object], wake: int, folder: str, tasks: list[tuple[ExamTask, world.WorldTask]]) -> None:
        """A staged_build part in this exam: note the chain's first wake and copy the last part's solution beside its TASK.md."""
        chain = exam_staged.state(data)["chain"]
        task = next((task for task, _ in tasks if task.family == STAGED), None)
        if chain is None or task is None:
            return
        chain.setdefault("first_wake", wake)  # type: ignore[attr-defined]
        previous = chain.get("prev")  # type: ignore[attr-defined]
        source = read_body_bytes(self._paths.body, self._paths.body / previous / SOLUTION) if previous else None
        if source is not None:
            write_inside(self._paths.body, None, self._paths.body / folder / task.task_id / PREVIOUS, source, append=False)

    def _task(self, data: dict[str, object], family: str, kind: str) -> tuple[ExamTask, world.WorldTask]:
        if family == STAGED:
            level, seed = exam_staged.issue(data, self._rng)
            generated = world.generate(family, level, seed)
            return ExamTask(family, level, seed, generated.task_id), generated
        level = int(self._families(data)[family]["level"]) if kind == PRACTICE else 1  # type: ignore[call-overload]
        if world.family_def(family).ledger_only:  # stated through the ledger only, never from a bare seed (P-58)
            if family != long_memory.NAME:
                raise SeedError(f"{family} is ledger_only but has no ledger in core.exams; it cannot be set. Leave it out of the draw")
            return self._memory.question(level, int(data["exams"]) + 1, self._rng.randrange(2 ** 31))  # type: ignore[call-overload]
        generated = world.generate(family, level, self._rng.randrange(2 ** 31))
        return ExamTask(family, level, generated.seed, generated.task_id), generated

    # ------------------------------------------------------------ grading

    def grade_pending(self, answered: bool = True) -> str:
        """Verify every task of the open exam, move levels and gauges, log, close it. Returns the journal line
        ("" when no exam was open). Never raises for what the organism wrote.

        answered False means the wake that held it never answered (mind_absent): with no solution written either,
        the exam stays open for the next wake instead, at most EXAM_HOLDS_MAX wakes in a row."""
        pending = self.pending()
        if pending is None:
            return ""
        if not answered and not self._any_solution(pending):
            held = self._hold(pending)
            if held:
                return held
        self._margin_s = None  # a new sitting measures the start again, when it first runs a solution
        tasks = [ExamTask.from_dict(task) for task in pending["tasks"]]  # type: ignore[union-attr]
        results = [(task, self._verify_task(pending, task)) for task in tasks]
        with self._lock:
            data = self._load()
            graded = [self._recorder(pending, task)(data, int(pending["exam"]), task, runs) for task, runs in results]  # type: ignore[call-overload]
            data["unpaid"] = [*data["unpaid"], *(asdict(moved) for _, moved in graded)][-UNPAID_KEPT:]  # type: ignore[misc]
            data["pending"] = None
            write_state(self._file, data)
        closed_at = time.time()
        self._mark_closed(pending)
        self._memory.close(int(pending["exam"]), answered)  # type: ignore[call-overload]
        noted = "".join(f" {note}." for note in self._memory.take_notes())
        line = f"exam {pending['exam']} ({pending['kind']}): " + "; ".join(text for text, _ in graded) + f".{noted} {CLOSED_TEXT}"
        self._world_log().append({
            "exam": pending["exam"], "kind": pending["kind"], "wake": pending.get("wake"), "holds": pending.get("holds", 0),
            "closed_at": closed_at, "results": [task.as_dict() | {"share": first_share(runs), "runs": [run.__dict__ for run in runs]}
                                                for task, runs in results]})
        return line

    def _recorder(self, pending: dict[str, object], task: ExamTask) -> Callable[[dict[str, object], int, ExamTask, list[Graded]], tuple[str, FamilyGain]]:
        """What counts one graded task: its staged chain, its dialect meeting, or its sitting's kind."""
        if task.family == STAGED:
            return self._record_staged
        if task.dialect:
            return record_dialect
        return self._record_reserved if pending["kind"] == RESERVED else self._record_practice

    def _mark_closed(self, pending: dict[str, object]) -> None:
        """Write CLOSED_MARKER into the closed exam's folder by the same confined write as TASK.md, so the folder itself
        says it is never graded again. A failure is logged and never raised: the grading stands either way."""
        folder = str(pending["folder"])
        try:
            self._write_body(f"{folder}/{CLOSED_MARKER}", CLOSED_MARKER_TEXT.format(exam=pending["exam"], wake=pending.get("wake")))
        except (OSError, SeedError) as error:
            log.warning("%s/%s could not be written (%s): exam %s is graded and closed all the same, but its folder does not "
                        "say so. Check that %s is a plain folder inside the body, not a link, and that the disk has room",
                        folder, CLOSED_MARKER, error, pending["exam"], folder)

    def _any_solution(self, pending: dict[str, object]) -> bool:
        folder = self._paths.body / str(pending["folder"])
        return any(read_body_bytes(self._paths.body, folder / str(task["task_id"]) / SOLUTION) is not None  # type: ignore[index]
                   for task in pending["tasks"])  # type: ignore[union-attr]

    def _hold(self, pending: dict[str, object]) -> str:
        """Keep the open exam open for the next wake: the journal line, or "" when it was held EXAM_HOLDS_MAX wakes
        in a row already and is graded as it stands."""
        holds = int(pending.get("holds", 0))  # type: ignore[call-overload]
        if holds >= EXAM_HOLDS_MAX:
            log.info("exam %s was held open %d wakes in a row without an answer: it is graded as it stands", pending["exam"], holds)
            return ""
        with self._lock:
            data = self._load()
            data["pending"] = pending | {"holds": holds + 1, "held_after": pending.get("wake")}
            write_state(self._file, data)
        return (f"exam {pending['exam']} ({pending['kind']}) was not graded: in the wake that held it the model node never "
                f"answered and no solution was written. It stays open and is shown again at the next wake "
                f"(held {holds + 1} of at most {EXAM_HOLDS_MAX} wakes; after that it is graded as it stands)")

    def hold_voided(self, wake: int) -> str:
        """The open exam of a voided wake (core.node_watch) stays open for the next wake, never graded from it and
        never counted as one of its EXAM_HOLDS_MAX holds: the node failed, not the organism. Its folder is set back to
        how the core issued it (_reissue), so nothing the voided wake wrote there carries on. Held through
        VOID_HOLDS_MAX voided wakes already, it is graded as it stands instead. Call it with every sandboxed process
        ended. The journal line, or "" when no exam of that wake is open."""
        with self._lock:
            data = self._load()
            pending = data["pending"]
            if not isinstance(pending, dict) or pending.get("wake") != wake:
                return ""
            void_holds = int(pending.get("void_holds", 0))  # type: ignore[call-overload]
            if void_holds < VOID_HOLDS_MAX:
                data["pending"] = pending | {"held_after": wake, "void_holds": void_holds + 1}
                write_state(self._file, data)
        if void_holds >= VOID_HOLDS_MAX:
            log.info("exam %s was held through %d voided wakes: it is graded as it stands", pending["exam"], void_holds)
            return self.grade_pending()
        self._reissue(pending)
        return (f"exam {pending['exam']} ({pending['kind']}) was not graded: the wake that held it was voided. It stays "
                f"open, set back to how it was issued, and is shown again at the next wake (voided {void_holds + 1} of "
                f"at most {VOID_HOLDS_MAX} times; after that it is graded as it stands)")

    def _reissue(self, pending: dict[str, object]) -> None:
        """Build every TASK.md again from the core's record (the same family, level and seed always give the same task;
        a long_memory question and the memo through the ledger), and only then delete the exam's folder by its pinned
        raw path and write them: a statement that cannot be built leaves the folder as it was, never half deleted. Only
        that folder: the rest of world/ stays. Any failure is logged and never raised: the exam stays held and the wake
        is voided either way."""
        folder = str(pending["folder"])
        try:
            statements = [(task.task_id, generated(task, self._memory).statement)
                          for task in map(ExamTask.from_dict, pending["tasks"])]  # type: ignore[arg-type]
            memo = self._memory.memo_text(int(pending["exam"])) if pending.get("memo") else ""  # type: ignore[call-overload]
        except Exception:
            log.exception("%s could not be set back to how it was issued (a statement could not be built): the folder "
                          "stays as the voided wake left it. Check state/long_memory.json; the exam stays held", folder)
            return
        try:
            _delete_if_there(self._paths.body / folder)
            for task_id, statement in statements:
                self._write_task(folder, task_id, statement)
            if memo:
                self._write_body(f"{folder}/{exam_memory.MEMO_FILE}", memo)
        except Exception:
            log.exception("%s could not be set back to how it was issued: what the voided wake wrote there may stay. "
                          "Check the folder; the exam stays held either way", folder)

    def _write_task(self, folder: str, task_id: str, statement: str) -> None:
        self._write_body(f"{folder}/{task_id}/TASK.md", statement)

    def _write_body(self, relative: str, text: str) -> None:
        """Write text to body/<relative> through the confined write: never through a link swapped in on the way."""
        write_inside(self._paths.body, None, self._paths.body / relative, text.encode("utf-8"), append=False)

    def _verify_task(self, pending: dict[str, object], task: ExamTask) -> list[Graded]:
        solution = self._paths.body / str(pending["folder"]) / task.task_id / SOLUTION
        if world.family_def(task.family).ledger_only:  # never in judge mode: its answers are the body's (P-58)
            return [self._memory.verify(task, int(pending["exam"]), solution, self._run_isolated)]  # type: ignore[call-overload]
        runs = RELIABILITY_RUNS if pending["kind"] == RESERVED and task.family != STAGED else 1
        stated = generated(task)
        grade = grader(task, stated)
        return [self._verify_once(stated, solution, grade, task.nonce(run)) for run in range(runs)]

    def _verify_once(self, task: world.WorldTask, solution: Path, grade: Grader, nonce: int) -> Graded:
        """One run on the hidden cases of nonce (with no solution written, its case count is graded without a run)."""
        self._beat()
        if read_body_bytes(self._paths.body, solution) is None:
            verdict = grade(no_solution, nonce)
            return Graded(False, 0, verdict.cases_total, verdict.baseline)
        verdict = grade(lambda inputs: self._run_cases(task, solution, inputs), nonce)
        return Graded(verdict.passed, verdict.cases_passed, verdict.cases_total, verdict.baseline)

    def _run_cases(self, task: world.WorldTask, solution: Path, inputs: list[object]) -> list[object]:
        """solve(x) for every input, in the sandbox as the judge. Any failure is a clean per-case error."""
        marker = f"@@exam-{secrets.token_hex(8)}@@"
        harness = self._paths.body / "tmp" / f"exam_harness_{secrets.token_hex(6)}.py"
        write_inside(self._paths.body, None, harness, HARNESS.encode("utf-8"), append=False)
        request = json.dumps({"solution": str(solution), "inputs": inputs, "marker": marker})
        try:
            result = self._sandbox.run_python(harness, [], task.time_limit_s + self._start_margin(), request, judge=True, beat=self._beat)
        except (OSError, SeedError) as error:
            log.warning("the sandbox could not run the exam solution %s (%s); it counts as failed", solution, error)
            return [{"__error__": "error"} for _ in inputs]
        finally:
            self._sandbox.quiesce(QUIESCE_S)
        return _answers(result, marker, len(inputs))

    def _run_isolated(self, source: bytes, inputs: list[world.JsonValue], time_limit_s: float) -> list[world.JsonValue]:
        """solve(x) for every input in the exam container, the solution's bytes alone there with the harness (P-58).
        Any failure is a clean per-case error."""
        marker = f"@@exam-{secrets.token_hex(8)}@@"
        request = json.dumps({"solution": SOLUTION, "inputs": inputs, "marker": marker})
        files = {EXAM_HARNESS: HARNESS.encode("utf-8"), SOLUTION: source}
        try:
            result = self._sandbox.run_exam(files, EXAM_HARNESS, request, time_limit_s + self._start_margin(), beat=self._beat)
        except (OSError, SeedError) as error:
            log.warning("the exam container could not run a long_memory solution (%s); it counts as failed", error)
            return [{"__error__": "error"} for _ in inputs]
        return _answers(result, marker, len(inputs))  # type: ignore[return-value]

    def _start_margin(self) -> float:
        """The time a solution run gets beyond its task's limit: START_FACTOR times a trivial sandboxed run, measured
        once per sitting, never under RUN_MARGIN_S. A probe that cannot run leaves RUN_MARGIN_S (logged)."""
        if self._margin_s is None:
            self._margin_s = max(RUN_MARGIN_S, START_FACTOR * self._probe_start())
        return self._margin_s

    def _probe_start(self) -> float:
        """Seconds a trivial script takes to start and end in the sandbox as the judge, on this machine now. Only the
        run is timed, not writing the probe or the cleanup after it; the probe is deleted from body/tmp afterwards."""
        probe = self._paths.body / "tmp" / f"{START_PROBE}{secrets.token_hex(6)}.py"
        try:
            write_inside(self._paths.body, None, probe, b"pass\n", append=False)
            started = time.monotonic()
            result = self._sandbox.run_python(probe, [], PROBE_TIMEOUT_S, "", judge=True, beat=self._beat)
            took = time.monotonic() - started
        except (OSError, SeedError) as error:
            log.warning("the sandbox start could not be measured (%s); exam runs get the least margin, %.0f s", error, RUN_MARGIN_S)
            return 0.0
        finally:
            self._sandbox.quiesce(QUIESCE_S)
            _remove_probe(probe)
        return PROBE_TIMEOUT_S if result.timed_out else max(float(result.duration_s), took)

    def _record_practice(self, data: dict[str, object], exam: int, task: ExamTask, runs: list[Graded]) -> tuple[str, FamilyGain]:
        """Count one practice result at its family's level and move the level (_new_level); the journal text and
        what it moved."""
        row = self._families(data)[task.family]
        run = runs[0]
        full = full_marks(run)
        _note_share(row, task.level, first_share(runs))
        _count_run(row, run)
        row["last_exam"] = exam
        change = _rate_change(row, task.level)
        level = _new_level(row, task.level, full, world.family_def(task.family).top_level)
        if level > task.level:
            row.update(level=level, streak=0, attempts=0, cases_passed=0, cases_total=0, rate_passed=0, rate_total=0)
            text = f"{task.family} passed ({run.cases_passed}/{run.cases_total}) and rose to level {level}"
            return text, FamilyGain(task.family, level - task.level, 0.0, full_marks=full)  # the rise pays; the old level's rate is left behind
        text = f"{task.family} level {task.level} {'passed' if run.passed else 'failed'} ({run.cases_passed}/{run.cases_total})"
        return text, FamilyGain(task.family, 0, change, full_marks=full)

    def _record_reserved(self, data: dict[str, object], exam: int, task: ExamTask, runs: list[Graded]) -> tuple[str, FamilyGain]:
        met: dict[str, dict[str, object]] = data["reserved"]  # type: ignore[assignment]
        first = task.family not in met
        if first:
            met[task.family] = {"met_exam": exam, "first_passed": runs[0].passed}
            new_kinds: dict[str, int] = data["novelty"]  # type: ignore[assignment]
            new_kinds["meetings"] += 1
            new_kinds["passed"] += int(runs[0].passed)
        else:
            met[task.family]["met_exam"] = exam
        passes = sum(run.passed for run in runs)
        if task.family != STAGED:  # a staged part is one sitting of a chain, never a repeated run
            count_reliability(data, runs)
        text = f"{task.family} (reserved, {'first meeting' if first else 'met before'}) passed {passes} of {len(runs)} runs"
        return text, FamilyGain(task.family, first_pass=first and runs[0].passed, full_marks=full_marks(runs[0]),
                                credit_key="" if task.family == STAGED else NOVELTY_CREDIT)

    def _record_staged(self, data: dict[str, object], exam: int, task: ExamTask, runs: list[Graded]) -> tuple[str, FamilyGain]:
        """One staged_build part: met as a reserved family (the first meeting is the novelty gauge), then the chain moves."""
        _, gain = self._record_reserved(data, exam, task, runs)
        pending: dict[str, object] = data["pending"]  # type: ignore[assignment]
        where = f"{pending['folder']}/{task.task_id}"
        text, risen = exam_staged.settle(data, task.seed, runs[0].passed, where, int(pending.get("wake", 0)))  # type: ignore[call-overload]
        return text, replace(gain, levels_risen=risen)

    def _world_log(self) -> JsonlLog:
        """state/world.jsonl: one row per graded exam."""
        return JsonlLog(self._paths.state / WORLD_LOG, self._settings().storage.jsonl_max_bytes)

    # ------------------------------------------------------------ voiding

    def void_unanswered(self, history: list[dict[str, object]]) -> list[int]:
        """Void every graded exam whose wake (by its history row) the mind never answered (mind_absent) and in which
        every run passed nothing (_voidable: never one graded at the bound): its results stop counting in pass rates,
        reliability and first meetings, and its reserved families wait to be met again. Idempotent (state/world.json lists the voided exams). Returns the
        exams voided now."""
        absent = {row.get("wake") for row in history if mind_absent(row)}
        with self._lock:
            data = self._load()
            done = data.setdefault("void", [])
            entries = self._entries(data)
            voided = [entry for entry in entries if entry.get("wake") in absent and entry.get("exam") not in done  # type: ignore[operator]
                      and _voidable(entry)]
            for entry in voided:
                done.append(entry["exam"])  # type: ignore[union-attr]
                live = [item for item in entries if item.get("exam") not in done]  # type: ignore[operator]
                (self._void_reserved if entry.get("kind") == RESERVED else self._void_practice)(data, entry, live)
            if voided:
                write_state(self._file, data)
            pending = data["pending"]
        open_exam = int(pending["exam"]) if isinstance(pending, dict) else None  # type: ignore[call-overload]
        for entry in voided:
            self._memory.void(int(entry["exam"]), open_exam)  # type: ignore[call-overload]
        return [int(entry["exam"]) for entry in voided]  # type: ignore[call-overload]

    def sweep_memos(self) -> None:
        """At every wake's prepare, before the mind starts: reconcile the long_memory ledger and delete every memo and
        budget record but the open exam's, so a rescue or unpark that brought world/ back is cleaned first."""
        pending = self.pending()
        self._memory.prepare(int(pending["exam"]) if pending is not None else None)  # type: ignore[call-overload]

    def note_call(self, exam: int) -> None:
        """One model call, main or lane at any depth, of a wake that opened or reopened exam: counted toward its
        long_memory question's call budget in state/exam_calls.json (never world.json), and at the budget solution.py
        is taken as it stands (P-58). A call after exam closed, or of an exam with no question, does nothing. Never
        raises: a failure is logged and the model call goes on."""
        try:
            with self._lock:
                self._count_call(exam)
        except Exception as error:  # noqa: BLE001 - runs inside every model call, which must go on whatever fails here
            log.error("the call budget of exam %s could not be counted (%s: %s): this call is not counted and the model "
                      "call goes on. Check state/exam_calls.json and state/long_memory.json", exam, type(error).__name__, error)

    def _count_call(self, exam: int) -> None:
        """note_call's work, under the ExamBook lock."""
        pending = self.pending()
        if pending is None or pending.get("exam") != exam:
            return
        raw = next((raw for raw in pending["tasks"] if world.family_def(str(raw["family"])).ledger_only), None)  # type: ignore[union-attr, index]
        if raw is None:
            return
        task = ExamTask.from_dict(raw)
        self._memory.count_call(exam, task, self._paths.body / str(pending["folder"]) / task.task_id / SOLUTION)

    def memory_paused(self) -> str:
        """Why no long_memory question can be set now (an unreadable ledger, no exam container); "" when one can."""
        return self._memory.paused()

    def _entries(self, data: dict[str, object]) -> list[dict[str, object]]:
        """Every graded exam in state/world.jsonl, oldest first."""
        return _graded(self._world_log().tail(int(data["exams"]) + 1))  # type: ignore[call-overload]

    def _void_practice(self, data: dict[str, object], entry: dict[str, object], live: list[dict[str, object]]) -> None:
        """Take a voided practice result out of its family's counts at its level; a family that rose since has
        counts of a later level only, which the voided result never touched."""
        for result, run in _first_runs(entry):
            row = self._families(data).get(str(result.get("family")))
            if row is None or row.get("level") != result.get("level"):
                continue
            row["attempts"] = max(0, int(row["attempts"]) - 1)  # type: ignore[call-overload]
            row["cases_total"] = max(0, int(row["cases_total"]) - int(run.get("cases_total", 0)))  # type: ignore[call-overload]
            if "rate_total" in row:
                above = int(_count(run.get("cases_total"))) - int(_count(run.get("baseline")))
                row["rate_total"] = max(0, int(_count(row["rate_total"])) - max(0, above))
            row["streak"] = _trailing_passes(live, str(result.get("family")), int(row["level"]))  # type: ignore[call-overload]
            shares = _shares(live, str(result.get("family")), int(row["level"]))  # type: ignore[call-overload]
            row.update(last_share=shares[-1] if shares else None, best_share=max(shares, default=None), share_level=row["level"])

    def _void_reserved(self, data: dict[str, object], entry: dict[str, object], live: list[dict[str, object]]) -> None:
        reliability: dict[str, int] = data["reliability"]  # type: ignore[assignment]
        for result in _results(entry):
            runs = [run for run in result.get("runs", []) if isinstance(run, dict) and result.get("family") != STAGED]  # type: ignore[union-attr]
            reliability["runs"] = max(0, reliability["runs"] - len(runs))
            reliability["passes"] = max(0, reliability["passes"] - sum(bool(run.get("passed")) for run in runs))
            dialect = result.get("dialect")
            if isinstance(dialect, list):
                novelty.give_back(data, int(entry["exam"]), str(result.get("family")), frozenset(map(str, dialect)))  # type: ignore[call-overload]
            else:
                self._unmeet(data, str(result.get("family")), int(entry["exam"]), live)  # type: ignore[call-overload]

    def _unmeet(self, data: dict[str, object], family: str, exam: int, live: list[dict[str, object]]) -> None:
        """A reserved family's meeting in a voided exam no longer counts: when it was the first, the next live
        meeting becomes the first, or the family waits to be met again."""
        met: dict[str, dict[str, object]] = data["reserved"]  # type: ignore[assignment]
        meetings = [(int(item["exam"]), run) for item in live if item.get("kind") == RESERVED  # type: ignore[call-overload]
                    for result, run in _first_runs(item) if result.get("family") == family and not result.get("dialect")]
        if family not in met:
            return
        if any(number < exam for number, _ in meetings):
            met[family]["met_exam"] = max(number for number, _ in meetings)
            return
        new_kinds: dict[str, int] = data["novelty"]  # type: ignore[assignment]
        new_kinds["meetings"] = max(0, new_kinds["meetings"] - 1)
        new_kinds["passed"] = max(0, new_kinds["passed"] - int(bool(met[family].get("first_passed"))))
        later = sorted(meetings, key=lambda meeting: meeting[0])
        if not later:
            del met[family]
            exam_release.unrelease(data, family)
            return
        first_passed = bool(later[0][1].get("passed"))
        met[family] = {"met_exam": later[-1][0], "first_passed": first_passed}
        new_kinds["meetings"] += 1
        new_kinds["passed"] += int(first_passed)

    # ------------------------------------------------------------ pruning

    def _prune(self) -> None:
        """Prune old exam folders (core.exam_pins.prune) and remember the pinned ones deleted past the cap, so the
        next wake's note names them (closed_work_text)."""
        over_cap = exam_pins.prune(self._paths.body)
        if not over_cap:
            return
        with self._lock:
            data = self._load()
            data["pruned_pins"] = exam_pins.merged_pins(data.get("pruned_pins", []), over_cap)  # type: ignore[arg-type]
            write_state(self._file, data)


def _delete_if_there(folder: Path) -> None:
    """Delete folder inside its parent opened as a plain folder (never through a link swapped in for it); a folder
    already gone is fine."""
    try:
        with winproc.open_folder(raw_path(folder.parent)) as handle:
            winproc.delete_tree(folder.name, parent=handle)
    except FileNotFoundError:
        return


def _voidable(entry: dict[str, object]) -> bool:
    """A graded exam the start repair may void: every run passed nothing, and it was not graded at the bound (its holds
    used up, EXAM_HOLDS_MAX): such a result stands, so an exam can never be dodged by never answering."""
    holds = entry.get("holds", 0)
    at_bound = isinstance(holds, int) and holds >= EXAM_HOLDS_MAX
    return not at_bound and not any(run.get("cases_passed") for _, run in _runs(entry))


def _exam_folder(number: int) -> str:
    """The body-relative folder exam number is issued in."""
    return f"world/exam_{number}"


def _graded(rows: Sequence[object]) -> list[dict[str, object]]:
    """The rows of state/world.jsonl that are graded exams (an exam number and a results list), oldest first."""
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get("exam"), int) and isinstance(row.get("results"), list)]


def _close_time(entry: dict[str, object]) -> float | None:
    """When a graded exam closed (seconds since the epoch), from its record; None for a record without one."""
    closed_at = entry.get("closed_at")
    return float(closed_at) if isinstance(closed_at, (int, float)) and not isinstance(closed_at, bool) else None


def _results(entry: dict[str, object]) -> list[dict[str, object]]:
    """The per-task results of one graded exam in state/world.jsonl."""
    return [result for result in entry.get("results", []) if isinstance(result, dict)]  # type: ignore[union-attr]


def _runs(entry: dict[str, object]) -> list[tuple[dict[str, object], dict[str, object]]]:
    """Every run of every task of one graded exam, with its task's result."""
    return [(result, run) for result in _results(entry) for run in result.get("runs", []) if isinstance(run, dict)]  # type: ignore[union-attr]


def _first_runs(entry: dict[str, object]) -> list[tuple[dict[str, object], dict[str, object]]]:
    """The first run of each task (the one levels and first meetings count), with its task's result."""
    firsts: dict[int, tuple[dict[str, object], dict[str, object]]] = {}
    for result, run in _runs(entry):
        firsts.setdefault(id(result), (result, run))
    return list(firsts.values())


def _practice_runs(entries: list[dict[str, object]], family: str, level: int) -> list[dict[str, object]]:
    """The first run of every practice result of family at level in entries, oldest first."""
    return [run for entry in entries if entry.get("kind") == PRACTICE for result, run in _first_runs(entry)
            if result.get("family") == family and result.get("level") == level]


def _trailing_passes(entries: list[dict[str, object]], family: str, level: int) -> int:
    """A practice family's streak as the live record gives it: its passes in a row at level, newest last."""
    streak = 0
    for run in _practice_runs(entries, family, level):
        streak = streak + 1 if run.get("passed") else 0
    return streak


def _shares(entries: list[dict[str, object]], family: str, level: int) -> list[float]:
    """A practice family's share at level in each live exam there, oldest first."""
    return [_share(int(_count(run.get("cases_passed"))), int(_count(run.get("cases_total")))) or 0.0
            for run in _practice_runs(entries, family, level)]


def _new_level(row: dict[str, object], level: int, full: bool, top: int) -> int:
    """The level after a result counted in row: JUMP_LEVELS up for full marks at the first exam at this level, one up
    after PASSES_TO_LEVEL_UP passes in a row, never past top (the family's proven top_level); level itself otherwise
    (a fail holds)."""
    if int(row["level"]) != level:  # type: ignore[call-overload]
        return level
    if full and int(row["attempts"]) == 1:  # type: ignore[call-overload]
        return max(level, min(top, level + JUMP_LEVELS))
    return max(level, min(top, level + 1)) if int(row["streak"]) >= PASSES_TO_LEVEL_UP else level  # type: ignore[call-overload]


def _note_share(row: dict[str, object], level: int, share: float) -> None:
    """Keep the last share and the best share at this level (new per level): saturation reads full marks at the top."""
    best = row.get("best_share") if row.get("share_level") == level else None
    known = isinstance(best, (int, float)) and not isinstance(best, bool)
    row.update(last_share=share, best_share=max(share, float(best)) if known else share, share_level=level)  # type: ignore[arg-type]


def _count_run(row: dict[str, object], run: Graded) -> None:
    """Count a first run in row at its level: attempts, streak, all its cases (the pass rate the dashboard and the
    mastery band read) and its cases above the constant baseline (rate_passed of rate_total, what pay reads). A row
    from before baselines starts its paid counts at 0 and drops its plain high-water mark, so this exam sets a fresh
    mark above the baseline instead of being compared with plain counts."""
    if "rate_total" not in row:
        row.update(rate_passed=0, rate_total=0)
        row.pop("best_rate", None)
        row.pop("rate_level", None)
    above_total = max(0, run.cases_total - run.baseline)
    row.update(attempts=int(_count(row["attempts"])) + 1, streak=int(_count(row["streak"])) + 1 if run.passed else 0,
               cases_passed=int(_count(row["cases_passed"])) + run.cases_passed, cases_total=int(_count(row["cases_total"])) + run.cases_total,
               rate_passed=int(_count(row["rate_passed"])) + min(above_total, max(0, run.cases_passed - run.baseline)),
               rate_total=int(_count(row["rate_total"])) + above_total)


def _rate_change(row: dict[str, object], level: int) -> float:
    """How far the pay rate over every exam at this level (cases passed above each exam's constant baseline, of the
    cases above it: row's rate counts, this exam in) beats its best so far at the level (a high-water mark, new per
    level), else 0. The best of single draws climbs on sampling noise alone; the rate over all of them moves only as
    the skill does, tanking one exam to ace the next is never paid again, and a constant answer is never paid."""
    passed, total = row.get("rate_passed", row.get("cases_passed")), row.get("rate_total", row.get("cases_total"))
    rate = _share(int(_count(passed)), int(_count(total)))
    if rate is None:
        return 0.0
    best = row.get("best_rate") if row.get("rate_level") == level else None
    known = isinstance(best, (int, float)) and not isinstance(best, bool)
    gained = round(rate - float(best), 3) if known and rate > float(best) else 0.0  # type: ignore[arg-type]
    row.update(best_rate=max(rate, float(best)) if known else rate, rate_level=level)  # type: ignore[arg-type]
    return gained


def _count(value: object) -> float:
    """A number from a state record; anything else (missing, text, true or false) counts as 0."""
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _climbed(levels: dict[str, int]) -> int:
    """The level total every reader shows (the world_level vital, world_status, world_text): practice levels summed,
    a reserved family released into practice, or one that joined late (long_memory), counted from its level 1 up, so
    neither a release nor a late arrival is a level rise."""
    from_one = {*world.families(RESERVED), *(name for name in world.families() if world.family_def(name).joined_late)}
    return sum(level - (name in from_one) for name, level in levels.items())


def _family_gain(row: dict[str, object]) -> FamilyGain:
    """A FamilyGain from its state/world.json form; a malformed field counts as nothing moved."""
    return FamilyGain(str(row["family"]), int(_count(row.get("levels_risen"))), _count(row.get("share_change")),
                      row.get("first_pass") is True, row.get("full_marks") is True, novel_share=_count(row.get("novel_share")),
                      credit_key=str(row.get("credit_key") or ""))


def _exam_text(pending: dict[str, object]) -> str:
    """The open exam as a wake's context shows it."""
    listing = "\n".join(f"- {pending['folder']}/{task['task_id']}/TASK.md ({task['family']}{' dialect' if task.get('dialect') else ''}, "  # type: ignore[index, union-attr]
                        f"level {task['level']})" for task in pending["tasks"])  # type: ignore[index, union-attr]
    note = f"\n{pending['note']}" if pending.get("note") else ""
    memo = f"\n{MEMO_LINE.format(folder=pending['folder'])}" if pending.get("memo") else ""
    return (f"Exam {pending['exam']} ({pending['kind']}): write {SOLUTION} beside each TASK.md, defining solve(x). The core "
            f"grades each on hidden cases once, after this wake; then the exam is closed and never graded again.\n{listing}{memo}{note}")


def _answers(result: RunOutcome, marker: str, count: int) -> list[object]:
    """A harness run's answers: one timeout per case when it ran out of time, else what it printed (_parsed)."""
    if result.timed_out:
        return [{"__error__": "timeout"} for _ in range(count)]
    return _parsed(result.stdout, marker, count)


def _parsed(stdout: str, marker: str, count: int) -> list[object]:
    """The harness's results after its marker, or one error per case when the output is garbage."""
    for line in reversed(stdout.splitlines()):
        if not line.startswith(marker):
            continue
        try:
            results = json.loads(line[len(marker):])
        except ValueError:
            break
        if isinstance(results, list) and len(results) == count:
            return results
        break
    return [{"__error__": "error"} for _ in range(count)]


def _remove_probe(probe: Path) -> None:
    """Delete the start probe once it ran; one that cannot be deleted goes when body/tmp is emptied at the next wake."""
    try:
        probe.unlink(missing_ok=True)
    except OSError as error:
        log.warning("the exam start probe %s could not be deleted (%s); body/tmp is emptied at the next wake", probe.name, error)


def world_status(paths: Paths, *, admissible: bool) -> dict[str, object]:
    """Read only, from state/world.json: level and pass rate per practice family, the reserved families met, the
    novelty gauge (first-meeting pass rate) and the reliability gauge (pass rate over repeated runs)."""
    data = read_state(paths.state / WORLD_STATE)
    rows: dict[str, dict[str, object]] = data.get("families") if isinstance(data.get("families"), dict) else {}  # type: ignore[assignment]
    new_kinds = data.get("novelty") if isinstance(data.get("novelty"), dict) else {}
    reliability = data.get("reliability") if isinstance(data.get("reliability"), dict) else {}
    families = {name: _family_status(rows.get(name, {})) for name in practice_names(data)}
    staged = exam_staged.status(data)
    met = set(data["reserved"]) if isinstance(data.get("reserved"), dict) else set()  # type: ignore[call-overload]
    return {
        "families": families, "level_total": _climbed({name: int(row["level"]) for name, row in families.items()}),  # type: ignore[call-overload]
        "exams": int(data.get("exams", 0)),  # type: ignore[call-overload]
        "reserved_met": sorted(met),
        "reserved_waiting": sum(name not in met for name in world.families(RESERVED)),
        "novelty": {"meetings": new_kinds.get("meetings", 0), "first_meeting_pass_rate": _share(int(new_kinds.get("passed", 0)), int(new_kinds.get("meetings", 0)))},  # type: ignore[union-attr, call-overload]
        "reliability": {"runs": reliability.get("runs", 0), "pass_rate": _share(int(reliability.get("passes", 0)), int(reliability.get("runs", 0)))},  # type: ignore[union-attr, call-overload]
        "dialects": novelty.gauge(data, admissible=admissible),
        "pending": data.get("pending") is not None,
        "staged": staged,
    } | agi_gauges(families, staged) | _memory_block(paths, families)  # type: ignore[arg-type]


def _memory_block(paths: Paths, families: dict[str, dict[str, object]]) -> dict[str, object]:
    """{"long_memory": counts} once its row exists (P-58), else nothing: the deepest level a question was passed at,
    from the graded exams of state/world.jsonl (read from its end only)."""
    if long_memory.NAME not in families:
        return {}
    entries = _graded(JsonlLog(paths.state / WORLD_LOG, 0).tail(EXAMS_KEPT))
    passed = (int(result["level"]) for entry in entries for result in _results(entry)  # type: ignore[call-overload]
              if result.get("family") == long_memory.NAME and _any_passed(result.get("runs")))
    return {"long_memory": memory_status(paths, int(families[long_memory.NAME]["level"]), max(passed, default=0))}  # type: ignore[call-overload]


def _any_passed(runs: object) -> bool:
    return isinstance(runs, list) and any(isinstance(run, dict) and run.get("passed") is True for run in runs)


def _family_status(row: dict[str, object]) -> dict[str, object]:
    """One practice family for the dashboard and the Driver: level, pass rate there, last exam's share, and whether
    the pass rate sits in the mastery drive's ALMOST_BAND."""
    rate = _share(int(_count(row.get("cases_passed"))), int(_count(row.get("cases_total"))))
    last = row.get("last_share")
    return {"level": int(_count(row.get("level", 1))), "pass_rate": rate, "last_share": last if isinstance(last, float) else None,
            "in_band": rate is not None and ALMOST_BAND[0] <= rate <= ALMOST_BAND[1]}


def world_text(paths: Paths, *, admissible: bool) -> str:
    """The World in words, for the Driver's view: level and pass rate per family, then the 9b gauges."""
    status = world_status(paths, admissible=admissible)
    families: dict[str, dict[str, object]] = status["families"]  # type: ignore[assignment]
    lines = [f"- {name}: level {row['level']}, pass rate at that level {row['pass_rate'] if row['pass_rate'] is not None else 'not examined yet'}"
             f", last exam {row['last_share']}{', in the 30 to 80 percent band' if row['in_band'] else ''}"
             for name, row in families.items()]
    new_kinds, dialect, reliability = status["novelty"], status["dialects"], status["reliability"]
    lines.append(f"- novelty, new kinds (first-meeting pass rate on reserved families): {new_kinds} over {len(status['reserved_met'])} met")  # type: ignore[arg-type]
    lines.append(f"- novelty, dialects (last 30): first-meeting pass rate {dialect['first_meeting_pass_rate']} over "  # type: ignore[index]
                 f"{dialect['meetings']} met; {dialect['supply_left']} dialect items left to set")  # type: ignore[index]
    lines.append(f"- reliability (pass rate over repeated runs of novelty tasks): {reliability}")
    memory = status.get("long_memory")
    if isinstance(memory, dict):
        paused = f"; paused: {memory['paused']}" if memory["paused"] else ""
        lines.append(f"- long_memory (dossiers kept across exams): {memory['dossiers_seen']} seen, reach {memory['reach']} back, "
                     f"deepest level passed {memory['deepest_passed']}{paused}")
    return f"{status['exams']} exams so far, level total {status['level_total']}\n" + "\n".join(lines)
