"""What ExamBook does for long_memory (P-58), kept out of core/exams.py: issue each exam's dossier, set and state
questions through the ledger (core.exam_memory), close, void and sweep memos, and grade a question.

A question is graded only in the exam container, never in judge mode (which reads the body, where the answers are).
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from pathlib import Path

from core import exam_memory, world
from core.errors import SeedError
from core.exam_tasks import ExamTask, Graded, no_solution
from core.settings import Paths, Settings
from core.tools import read_body_bytes, write_inside
from core.world import long_memory as lm
from core.world.engine import task_id_for

log = logging.getLogger("organism.exam_memory")

MEMO_LINE = ("- {folder}/DOSSIER.md: a dossier to keep. It is deleted when this exam closes and later exams ask about it "
             "without showing it again. DOSSIER.md in an exam folder is the core's; keep your copies under another name. "
             "memory/store/ is never rolled back by a revert.")
NO_QUESTION_TEXT = ("long_memory was drawn but no question could be set from state/long_memory.json (no seen dossier, or "
                    "the ledger cannot be read). The draw skips it then, so this is a core bug: check the ledger and the log")
LOST_QUESTION_TEXT = ("the long_memory question {task_id} cannot be rebuilt from state/long_memory.json (the question or a "
                      "dossier it reads is gone). Restore state/long_memory.json from long_memory.json.1")
SETUP_FIX = "Run setup again (deploy_remote.sh setup) so the exam container exists, then check the selftest"
NOT_ISOLATED_TEXT = ("{task_id}: long_memory is graded only in the exam container, which is not ready, so it is graded as no "
                     "solution. " + SETUP_FIX)
NO_CONTAINER_TEXT = "the exam container is not ready, so no long_memory question is set. " + SETUP_FIX
OVER_CAP_TEXT = "{task_id}: solution.py is {size} bytes, over this task's cap {cap}, so it is graded as no solution"
type CaseRunner = Callable[[bytes, list[world.JsonValue], float], list[world.JsonValue]]


def memory_status(paths: Paths, level: int, deepest_passed: int) -> dict[str, object]:
    """long_memory for the readers (world_status, world_text, the dashboard, the Driver): counts only, never a fact.
    exam_container is what setup's selftest proved (exam_isolated in the setup marker)."""
    ledger = exam_memory.read_ledger(paths.long_memory)
    container = exam_memory.exam_isolated_at_setup(paths.setup_marker)
    paused = exam_memory.UNREADABLE_TEXT if ledger is None else ("" if container else NO_CONTAINER_TEXT)
    return {"dossiers_seen": exam_memory.seen_count(ledger) if ledger is not None else 0, "reach": lm.reach(level),
            "deepest_passed": deepest_passed, "paused": paused, "exam_container": container}


def _world_task(statement: str, task_id: str, level: int, seed: int) -> world.WorldTask:
    return world.WorldTask(task_id, lm.NAME, level, seed, statement, lm.FAMILY.time_limit(level))


class MemoryDesk:
    """ExamBook's long_memory hooks. Thread-safe through the ledger's own lock."""

    def __init__(self, paths: Paths, settings: Callable[[], Settings], graded_exams: Callable[[], set[int]],
                 exam_ready: Callable[[], bool]) -> None:
        """exam_ready: whether the exam container can run a solution now (core.tools.IsolatedRunner)."""
        self._paths = paths
        self._settings = settings
        self._graded = graded_exams
        self._exam_ready = exam_ready
        self._ledger = exam_memory.Ledger(paths.long_memory)
        self._notes: list[str] = []
        self._taken_exam: int | None = None  # the exam whose solution count_call took: its later calls return at once

    # ------------------------------------------------------------ the ledger

    def enabled(self) -> bool:
        return self._settings().world.long_memory

    def container_ready(self) -> bool:
        """Whether the exam container can grade now: registered here (exam_ready) and proved by setup's selftest
        (exam_isolated in the setup marker)."""
        return self._exam_ready() and exam_memory.exam_isolated_at_setup(self._paths.setup_marker)

    def paused(self) -> str:
        """Why long_memory cannot be set now ("" when it can): an unreadable ledger, or no proved exam container."""
        return self._ledger.paused() or ("" if self.container_ready() else NO_CONTAINER_TEXT)

    def drawable(self) -> bool:
        """Whether an exam may draw long_memory: the flag on, the exam container ready and proved, the ledger readable
        and a seen dossier to ask about."""
        if not self.enabled() or not self.container_ready():
            return False
        ledger = self._ledger.read()
        return ledger is not None and exam_memory.eligible(ledger)

    def _change[T](self, keep: int | None, change: Callable[[dict[str, object]], T], create: bool = False) -> T | None:
        """Reconcile the ledger (every issued memo but exam keep's is closed), apply change and write it. None, with
        nothing written, when the ledger is unreadable, or when it does not exist yet and create is False."""
        if not create and not self._paths.long_memory.exists():
            return None

        def apply(ledger: dict[str, object]) -> T:
            exam_memory.reconcile(ledger, keep, self._graded())
            return change(ledger)

        try:
            return self._ledger.update(apply)
        except exam_memory.LedgerUnreadable as error:
            log.error("%s", error)
            return None

    # ------------------------------------------------------------ opening and closing

    def issue(self, exam: int, level: int) -> str:
        """Issue exam's dossier (ledger first, then world/exam_<n>/DOSSIER.md); its label, or "" when none was issued."""
        if not self.enabled():
            return ""
        memo = self._change(exam, lambda ledger: exam_memory.issue_memo(ledger, exam, level), create=True)
        if memo is None:
            return ""
        self.write_memo(exam, memo.text)
        return memo.label

    def write_memo(self, exam: int, text: str) -> None:
        body = self._paths.body
        write_inside(body, None, body / "world" / f"exam_{exam}" / exam_memory.MEMO_FILE, text.encode("utf-8"), append=False)

    def memo_text(self, exam: int) -> str:
        """exam's dossier as issued, while it is open ("" otherwise)."""
        ledger = self._ledger.read()
        return exam_memory.memo_text(ledger, exam) if ledger is not None else ""

    def question(self, level: int, exam: int, seed: int) -> tuple[ExamTask, world.WorldTask]:
        """Set a question at level in exam; seed is the public seed of its task id and determines nothing."""
        task_id = task_id_for(lm.NAME, level, seed)
        found = self._change(exam, lambda ledger: exam_memory.new_question(ledger, level, exam, task_id))
        if found is None:
            raise SeedError(NO_QUESTION_TEXT)
        return ExamTask(lm.NAME, level, seed, task_id), _world_task(found.statement, task_id, level, seed)

    def close(self, exam: int, answered: bool) -> None:
        """Close exam's memo (seen when its grading wake answered), keep the ledger bounded, delete the memo file and
        the exam's budget records."""
        def closing(ledger: dict[str, object]) -> None:
            exam_memory.close_memo(ledger, exam, answered)
            exam_memory.retain(ledger, set())

        self._change(exam, closing)
        self.sweep(None)

    def void(self, exam: int, pending_exam: int | None) -> None:
        self._change(pending_exam, lambda ledger: exam_memory.void_exam(ledger, exam))

    def sweep(self, pending_exam: int | None) -> None:
        """Delete every memo and budget record but the pending exam's."""
        exam_memory.sweep(self._paths.body, pending_exam)
        exam_memory.sweep_copies(self._paths.exam_copies, pending_exam)

    def prepare(self, pending_exam: int | None) -> None:
        """At every wake's prepare: reconcile the ledger and sweep, before the mind starts. Never raises."""
        try:
            self._change(pending_exam, lambda ledger: None)
            self.sweep(pending_exam)
        except OSError as error:
            log.warning("the long_memory sweep could not finish (%s): it runs again at the next wake", error)

    # ------------------------------------------------------------ stating and grading (core.exam_tasks.MemoryView)

    def _recorded(self, task: ExamTask) -> exam_memory.Question:
        ledger = self._ledger.read()
        question = exam_memory.recorded_question(ledger, task.task_id) if ledger is not None else None
        if question is None:
            raise SeedError(LOST_QUESTION_TEXT.format(task_id=task.task_id))
        return question

    def statement(self, task: ExamTask) -> world.WorldTask:
        return _world_task(self._recorded(task).statement, task.task_id, task.level, task.seed)

    def grade(self, task: ExamTask, run_cases: world.RunCases, nonce: int) -> world.WorldVerdict:
        question = self._recorded(task)
        return lm.verify(question.spec, run_cases, question.secret, nonce)

    # ------------------------------------------------------------ the call budget

    def reset_calls(self, exam: int) -> None:
        """A new exam opened: its model calls count from 0 (state/exam_calls.json)."""
        self._taken_exam = None
        if self.enabled():
            exam_memory.reset_calls(self._paths.exam_calls, exam)

    def count_call(self, exam: int, task: ExamTask, solution: Path) -> None:
        """One model call of the open exam (the caller holds the ExamBook lock): counted, and once the count passes the
        question's budget S, solution.py taken as it stands after S calls (once per exam). S is read as stored, never
        rebuilding the question. An unknown count or an unreadable S fails closed: the solution is taken now. Once taken
        here, the exam's later calls return at once (no read, no retry delay, no log) until a new exam opens."""
        if exam == self._taken_exam:
            return
        record = exam_memory.counted_call(self._paths.exam_calls, exam)
        if record["taken"]:
            return
        budget = exam_memory.question_calls(exam_memory.retried(self._ledger.read), task.task_id)
        if budget is None:
            log.error("the call budget of %s cannot be read from state/long_memory.json, so its solution.py is taken as "
                      "it stands now. Restore state/long_memory.json from long_memory.json.1 if this repeats", task.task_id)
        elif record["calls"] is not None and int(record["calls"]) <= budget:  # type: ignore[call-overload]
            return
        exam_memory.take_record(self._paths.exam_copies, exam, task.task_id, read_body_bytes(self._paths.body, solution))
        exam_memory.mark_taken(self._paths.exam_calls, record)
        self._taken_exam = exam

    def _source(self, exam: int, task: ExamTask, solution: Path) -> bytes | None:
        """What is graded: the budget record when one was taken (.absent: nothing), else solution.py as it stands."""
        taken, source = exam_memory.taken_record(self._paths.exam_copies, exam, task.task_id)
        return source if taken else read_body_bytes(self._paths.body, solution)

    def verify(self, task: ExamTask, exam: int, solution: Path, run: CaseRunner) -> Graded:
        """Grade a question's solution once (its budget record when one was taken), by run (the exam container), never
        in judge mode. Without the exam container, or over the task's cap, it is graded as no solution and a note says
        why (take_notes); a question that cannot be rebuilt passes nothing."""
        try:
            question = self._recorded(task)
        except SeedError as error:
            log.error("%s", error)
            return Graded(False, 0, 0, 0)
        source = self._gradable(task, question, self._source(exam, task, solution))
        if source is None:
            verdict = lm.verify(question.spec, no_solution, question.secret, task.nonce(0))
            return Graded(False, 0, verdict.cases_total, verdict.baseline)
        time_limit = lm.FAMILY.time_limit(task.level)
        verdict = lm.verify(question.spec, lambda inputs: run(source, inputs, time_limit), question.secret, task.nonce(0))
        return Graded(verdict.passed, verdict.cases_passed, verdict.cases_total, verdict.baseline)

    def _gradable(self, task: ExamTask, question: exam_memory.Question, source: bytes | None) -> bytes | None:
        """source if it may be graded, else None (none written, no proved exam container, or over the cap: both
        noted)."""
        if not self.container_ready():
            self._note(NOT_ISOLATED_TEXT.format(task_id=task.task_id))
            return None
        if source is not None and len(source) > question.cap:
            self._note(OVER_CAP_TEXT.format(task_id=task.task_id, size=len(source), cap=question.cap))
            return None
        return source

    def _note(self, text: str) -> None:
        log.warning("%s", text)
        self._notes.append(text)

    def take_notes(self) -> list[str]:
        """What grading noted since the last call (for the exam's journal line), then forgotten."""
        notes, self._notes = self._notes, []
        return notes
