"""P-58 long_memory in the core: the ledger in state/ (core.exam_memory), the exam wiring, grading in the exam
container and the per-exam call budget."""

from __future__ import annotations

import dataclasses
import json
import os
import random
import shutil
import threading
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from org_helpers import FakeSandbox, ScriptedClient, fast_settings, finish, make_project, make_runner, record_setup, temp_dir, tool
from test_org_saturation import saturated_world
from test_org_wakefix_lanes import ByTaskClient

from core import exam_memory, exam_tasks, world
from core import exams as exams_module
from core.errors import SeedError
from core.exam_tasks import ExamTask
from core.driver import DriverStore, DriverView, organism_books
from core.exams import ExamBook, world_status, world_text
from core.lanes import MAIN_SESSION, REPEAT_END_AT
from core.referee import JsonlLog
from core.runner import Runner
from core.selfapply import CORE_SOURCE_HIDDEN, core_source_files
from core.settings import Paths, load_settings
from core.vitals import write_state
from core.wake import wake_once
from core.world import long_memory as lm
from core.world_saturation import world_saturated

PROJECT = Path(__file__).resolve().parent.parent


def memory_runner(test: unittest.TestCase, client: object) -> Runner:
    """make_runner with world.long_memory on, set up as a machine whose selftest proved the exam container."""
    runner = make_runner(test, client, settings_sections={"world": {"long_memory": True}})
    record_setup(runner.paths, exam_isolated=True)
    return runner


def ledger_with(count: int, status: str = "seen", level: int = 3) -> dict[str, object]:
    """A ledger holding count dossiers of exams 1..count, each closed with status."""
    ledger = exam_memory.empty_ledger()
    for exam in range(1, count + 1):
        exam_memory.issue_memo(ledger, exam, level)
        exam_memory.close_memo(ledger, exam, answered=status == "seen")
    return ledger


class LedgerFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_project(temp_dir(self) / "proj")
        self.paths.state.mkdir()
        self.main = self.paths.long_memory
        self.new = self.main.with_name(self.main.name + ".new")
        self.backup = self.main.with_name(self.main.name + ".1")

    def write_versions(self, count: int) -> None:
        for size in range(1, count + 1):
            exam_memory.write_ledger(self.main, ledger_with(size))

    def test_ledger_falls_back_to_new_then_backup(self) -> None:
        self.write_versions(2)
        self.main.write_text("{broken", encoding="utf-8")
        self.assertEqual(len(exam_memory.read_ledger(self.main)["dossiers"]), 1, "main corrupt: the backup")  # type: ignore[index]
        self.main.unlink()
        self.new.write_text(json.dumps(ledger_with(3)), encoding="utf-8")
        self.assertEqual(len(exam_memory.read_ledger(self.main)["dossiers"]), 3, "main missing: .new")  # type: ignore[index]
        self.main.write_text("{broken", encoding="utf-8")
        self.new.write_text("{broken", encoding="utf-8")
        self.assertEqual(len(exam_memory.read_ledger(self.main)["dossiers"]), 1, "main and .new bad: the backup")  # type: ignore[index]

    def test_a_crash_at_every_rotation_point_leaves_a_parsing_copy(self) -> None:
        real = os.replace
        for crash_at in (1, 2):
            self.write_versions(2)
            calls = {"n": 0}

            def failing(source: object, target: object) -> None:
                calls["n"] += 1
                if calls["n"] == crash_at:
                    raise OSError("power cut")
                real(source, target)  # type: ignore[arg-type]

            with mock.patch.object(exam_memory.os, "replace", failing), self.assertRaises(OSError):
                exam_memory.write_ledger(self.main, ledger_with(3))
            with self.subTest(crash_at=crash_at):
                self.assertIn(len(exam_memory.read_ledger(self.main)["dossiers"]), (2, 3))  # type: ignore[index]

    def test_a_corrupt_main_is_never_rotated_over_the_backup(self) -> None:
        self.write_versions(2)
        backup = self.backup.read_bytes()
        self.main.write_text("{broken", encoding="utf-8")
        exam_memory.write_ledger(self.main, ledger_with(4))
        self.assertEqual(self.backup.read_bytes(), backup)
        self.assertEqual(len(exam_memory.read_ledger(self.main)["dossiers"]), 4)  # type: ignore[index]

    def test_an_unreadable_ledger_pauses_the_family_and_is_never_overwritten(self) -> None:
        for path in (self.main, self.new, self.backup):
            path.write_text("{broken", encoding="utf-8")
        self.assertIsNone(exam_memory.read_ledger(self.main))
        with self.assertRaises(exam_memory.LedgerUnreadable) as caught:
            exam_memory.Ledger(self.main).update(lambda ledger: exam_memory.issue_memo(ledger, 1, 1))
        self.assertIn("long_memory.json.1", str(caught.exception))
        self.assertIn("long_memory.json.1", exam_memory.Ledger(self.main).paused())
        for path in (self.main, self.new, self.backup):
            self.assertEqual(path.read_text(encoding="utf-8"), "{broken")

    def test_no_ledger_yet_is_an_empty_one(self) -> None:
        self.assertEqual(exam_memory.read_ledger(self.main), exam_memory.empty_ledger())
        self.assertEqual(exam_memory.Ledger(self.main).paused(), "")


class LedgerRuleTests(unittest.TestCase):
    def test_issue_is_idempotent_per_exam_number(self) -> None:
        ledger = exam_memory.empty_ledger()
        first = exam_memory.issue_memo(ledger, 7, 3)
        again = exam_memory.issue_memo(ledger, 7, 3)
        self.assertEqual(first, again)
        self.assertEqual(len(ledger["dossiers"]), 1)  # type: ignore[arg-type]
        self.assertEqual(first.label, "D-1")
        self.assertEqual(exam_memory.issue_memo(ledger, 8, 3).label, "D-2")
        self.assertIn("# Dossier D-1", first.text)

    def test_issue_after_a_reconcile_restores_the_memo_with_its_facts(self) -> None:
        """Review REQUIRED 4: a reconcile between two issues for one exam closes the entry (unseen, prose dropped); the
        second issue must bring it back as issued, stated again from its stored facts, never an empty DOSSIER.md."""
        ledger = exam_memory.empty_ledger()
        first = exam_memory.issue_memo(ledger, 7, 3)
        exam_memory.reconcile(ledger, pending_exam=None, graded_exams=set())
        self.assertEqual(ledger["dossiers"][0]["status"], exam_memory.UNSEEN)  # type: ignore[index]
        again = exam_memory.issue_memo(ledger, 7, 3)
        entry = ledger["dossiers"][0]  # type: ignore[index]
        self.assertEqual(again.label, first.label)
        self.assertEqual(len(ledger["dossiers"]), 1)  # type: ignore[arg-type]
        self.assertEqual(entry["status"], exam_memory.ISSUED)
        self.assertIn("# Dossier D-1", again.text)
        self.assertEqual(exam_memory.memo_text(ledger, 7), again.text)
        for entity, attribute, value, _label in entry["facts"]:
            with self.subTest(fact=(entity, attribute)):
                self.assertIn(entity, again.text)
                self.assertIn(str(value), again.text)

    def test_issue_after_the_facts_were_dropped_issues_a_fresh_dossier(self) -> None:
        ledger = exam_memory.empty_ledger()
        exam_memory.issue_memo(ledger, 7, 3)
        exam_memory.reconcile(ledger, pending_exam=None, graded_exams=set())
        for key in ("facts", "aliases", "synonyms"):
            ledger["dossiers"][0].pop(key)  # type: ignore[index]
        again = exam_memory.issue_memo(ledger, 7, 3)
        self.assertTrue(again.text.strip())
        self.assertIn(f"# Dossier {again.label}", again.text)
        self.assertEqual([entry["status"] for entry in ledger["dossiers"] if entry["exam"] == 7], [exam_memory.ISSUED])  # type: ignore[index, union-attr]

    def test_reconcile_closes_an_issued_entry_whose_exam_is_not_pending(self) -> None:
        ledger = exam_memory.empty_ledger()
        for exam in (1, 2, 3):
            exam_memory.issue_memo(ledger, exam, 2)
        changed = exam_memory.reconcile(ledger, pending_exam=3, graded_exams={1})
        statuses = {entry["exam"]: entry["status"] for entry in ledger["dossiers"]}  # type: ignore[union-attr, index]
        self.assertTrue(changed)
        self.assertEqual(statuses, {1: "seen", 2: "unseen", 3: "issued"})
        self.assertFalse(any("text" in entry for entry in ledger["dossiers"] if entry["status"] != "issued"))  # type: ignore[union-attr, index, operator]
        self.assertFalse(exam_memory.reconcile(ledger, pending_exam=3, graded_exams={1}))

    def test_retention_keeps_64_and_every_dossier_an_open_question_names(self) -> None:
        ledger = ledger_with(70, level=1)
        question = exam_memory.new_question(ledger, 1, 71, "long_memory-L1-S5-x")
        ledger["questions"]["long_memory-L1-S5-x"]["referenced"] = ["D-2"]  # type: ignore[index]
        exam_memory.retain(ledger, {"long_memory-L1-S5-x"})
        with_facts = [entry["label"] for entry in ledger["dossiers"] if entry.get("facts")]  # type: ignore[union-attr, index]
        self.assertEqual(len(with_facts), 65)
        self.assertIn("D-2", with_facts)
        self.assertNotIn("D-3", with_facts)
        self.assertIsNotNone(question)
        for number in range(30):
            ledger["questions"][f"q{number}"] = {"exam": number}  # type: ignore[index]
        exam_memory.retain(ledger, set())
        self.assertEqual(len(ledger["questions"]), exam_memory.QUESTIONS_KEPT)  # type: ignore[arg-type]

    def test_secrets_are_not_the_public_seed(self) -> None:
        ledger = ledger_with(4)
        first = exam_memory.new_question(ledger, 3, 5, "long_memory-L3-S11-a")
        second = exam_memory.new_question(ledger, 3, 5, "long_memory-L3-S99-b")
        assert first is not None and second is not None
        self.assertEqual(first.spec, second.spec, "the facts come from the ledger, never the public seed")
        entry = ledger["questions"]["long_memory-L3-S11-a"]  # type: ignore[index]
        self.assertNotEqual(entry["secret"], 11)
        self.assertEqual(exam_memory.question_spec(ledger, "long_memory-L3-S11-a"), first.spec)

    def test_questions_ask_only_seen_dossiers_within_reach(self) -> None:
        ledger = ledger_with(3)
        self.assertTrue(exam_memory.eligible(ledger))
        exam_memory.issue_memo(ledger, 4, 3)
        question = exam_memory.new_question(ledger, 3, 5, "q")
        assert question is not None
        self.assertNotIn("D-4", [dossier.label for dossier in question.spec.referenced])
        self.assertFalse(exam_memory.eligible(ledger_with(2, status="unseen")))
        self.assertIsNone(exam_memory.new_question(ledger_with(2, status="unseen"), 3, 5, "q"))

    def test_redact_withholds_lines_naming_a_kept_entity_alias_or_topic(self) -> None:
        ledger = ledger_with(2, level=5)
        entry = ledger["dossiers"][0]  # type: ignore[index]
        entity, topic = entry["facts"][0][0], entry["topic"]  # type: ignore[index]
        alias = next(iter(entry["aliases"]))  # type: ignore[index]
        lines = ["plain line", f"I saw {entity} today", f"about {topic}", f"called {alias}"]
        self.assertEqual(exam_memory.redact(lines, ledger), ["plain line", *[exam_memory.WITHHELD] * 3])


class SweepTests(unittest.TestCase):
    def test_sweep_deletes_every_memo_but_the_pending_exams(self) -> None:
        body = temp_dir(self) / "body"
        ledger = exam_memory.empty_ledger()
        for exam in (1, 2, 3):
            exam_memory.issue_memo(ledger, exam, 1)
            folder = body / "world" / f"exam_{exam}"
            folder.mkdir(parents=True)
            (folder / exam_memory.MEMO_FILE).write_text("memo", encoding="utf-8")
        exam_memory.sweep(body, pending_exam=3)
        self.assertEqual(sorted(path.parent.name for path in body.rglob(exam_memory.MEMO_FILE)), ["exam_3"])
        exam_memory.sweep(body, pending_exam=None)
        self.assertEqual(list(body.rglob(exam_memory.MEMO_FILE)), [])

    def test_sweep_copies_keeps_only_the_pending_exams(self) -> None:
        copies = temp_dir(self) / "exam_copies"
        for exam in (1, 2):
            (copies / f"exam_{exam}").mkdir(parents=True)
            (copies / f"exam_{exam}" / "t.py").write_text("x", encoding="utf-8")
        exam_memory.sweep_copies(copies, pending_exam=2)
        self.assertEqual([path.name for path in copies.iterdir()], ["exam_2"])

    def test_a_sweep_that_cannot_read_or_delete_logs_why(self) -> None:
        """Review: no failure is swallowed silently; each is logged and retried at the next sweep."""
        body = temp_dir(self) / "body"
        body.mkdir()
        (body / "world").write_text("a file where world/ should be", encoding="utf-8")
        with self.assertLogs("organism.exam_memory", level="WARNING") as logged:
            exam_memory.sweep(body, pending_exam=None)
        self.assertIn("next sweep", "\n".join(logged.output))
        copies = temp_dir(self) / "exam_copies"
        (copies / "exam_1").mkdir(parents=True)
        with mock.patch.object(shutil, "rmtree", side_effect=PermissionError("held open")), \
                self.assertLogs("organism.exam_memory", level="WARNING") as logged:
            exam_memory.sweep_copies(copies, pending_exam=None)
        self.assertIn("held open", "\n".join(logged.output))


class SpecTests(unittest.TestCase):
    def test_a_question_reads_the_dossiers_it_names_and_their_join_targets(self) -> None:
        ledger = ledger_with(10, level=8)
        question = exam_memory.new_question(ledger, 8, 11, "q")
        assert question is not None
        self.assertEqual(question.spec.topic, ledger["dossiers"][-1]["topic"])  # type: ignore[index]
        self.assertEqual(question.cap, lm.solution_cap(lm.compact_bytes(question.spec.referenced)))
        self.assertEqual(question.calls, lm.calls_budget(8))
        self.assertIn(f"{question.cap} bytes", question.statement)


# ---------------------------------------------------------------- A3: the exam wiring

MEMORY_SOLUTION = """import sys
sys.path.insert(0, {root!r})
from core import exam_memory
from core.world import long_memory as lm
_SPEC = exam_memory.question_spec(exam_memory.read_ledger(__import__("pathlib").Path({ledger!r})), {task!r})


def solve(x):
    return lm.reference(_SPEC, x)
"""


class MemoryBookCase(unittest.TestCase):
    """An ExamBook with world.long_memory on (fast_settings keeps it off for the legacy suites)."""

    long_memory = True

    def setUp(self) -> None:
        self.paths = make_project(temp_dir(self) / "proj")
        for folder in ("tmp", "world"):
            (self.paths.body / folder).mkdir(parents=True, exist_ok=True)
        self.paths.state.mkdir(parents=True, exist_ok=True)
        self.settings = fast_settings(self.paths, world={"long_memory": self.long_memory})
        self.sandbox = FakeSandbox(self.paths.root, self.paths.body)
        record_setup(self.paths, exam_isolated=True)
        self.book = self.new_book()

    def new_book(self) -> ExamBook:
        return ExamBook(self.paths, lambda: self.settings, self.sandbox, rng=random.Random(7))

    def set_flag(self, on: bool) -> None:
        self.settings = dataclasses.replace(self.settings, world=dataclasses.replace(self.settings.world, long_memory=on))

    def folder(self) -> Path:
        return self.paths.body / str(self.book.pending()["folder"])  # type: ignore[index]

    def ledger(self) -> dict[str, object]:
        ledger = exam_memory.read_ledger(self.paths.long_memory)
        assert ledger is not None
        return ledger

    def statuses(self) -> dict[int, str]:
        return {int(entry["exam"]): str(entry["status"]) for entry in self.ledger()["dossiers"]}  # type: ignore[union-attr, index]

    def sit(self, answered: bool = True) -> list[dict[str, object]]:
        """Open an exam, write a right solution for its long_memory task, grade it; the tasks it held."""
        self.book.open_exam(1)
        tasks = list(self.book.pending()["tasks"])  # type: ignore[index, arg-type]
        self.answer_memory()
        self.book.grade_pending(answered=answered)
        return tasks

    def answer_memory(self) -> None:
        pending = self.book.pending()
        for task in pending["tasks"]:  # type: ignore[index, union-attr]
            if task["family"] == lm.NAME:
                source = MEMORY_SOLUTION.format(root=str(PROJECT), ledger=str(self.paths.long_memory), task=task["task_id"])
                (self.folder() / str(task["task_id"]) / "solution.py").write_text(source, encoding="utf-8")

    def drawn(self) -> list[str]:
        return [str(task["family"]) for task in self.book.pending()["tasks"]]  # type: ignore[index, union-attr]

    def open_question(self) -> dict[str, object]:
        """Sit exam 1 (its dossier seen), open exam 2, which asks about it; its long_memory task."""
        self.sit()
        self.book.open_exam(2)
        return next(task for task in self.book.pending()["tasks"] if task["family"] == lm.NAME)  # type: ignore[index, union-attr]

    def memory_share(self) -> float:
        """The long_memory share of the last graded exam."""
        results = _world_rows(self.paths)[-1]["results"]
        return float(next(result["share"] for result in results if result["family"] == lm.NAME))  # type: ignore[union-attr, index]


class MemoTests(MemoryBookCase):
    def test_every_exam_carries_one_dossier_and_lists_it(self) -> None:
        self.settings = dataclasses.replace(self.settings, world=dataclasses.replace(self.settings.world, reserved_every=2))
        for number in (1, 2):
            text = self.book.open_exam(number)
            with self.subTest(exam=number, kind=self.book.pending()["kind"]):  # type: ignore[index]
                self.assertTrue((self.folder() / exam_memory.MEMO_FILE).is_file())
                self.assertIn(f"world/exam_{number}/DOSSIER.md: a dossier to keep", text)
                self.assertEqual(self.book.pending()["memo"], f"D-{number}")  # type: ignore[index]
                self.assertIn(f"# Dossier D-{number}", (self.folder() / exam_memory.MEMO_FILE).read_text(encoding="utf-8"))
            self.book.grade_pending()
        self.assertEqual(self.statuses(), {1: "seen", 2: "seen"})

    def test_the_dossier_is_gone_when_its_exam_closes_even_with_keep_md(self) -> None:
        self.book.open_exam(1)
        folder = self.folder()
        (folder / "KEEP.md").write_text("pin", encoding="utf-8")
        self.book.grade_pending()
        self.assertTrue(folder.is_dir())
        self.assertFalse((folder / exam_memory.MEMO_FILE).exists())

    def test_no_closed_dossier_ever_returns(self) -> None:
        world = self.paths.body / "world"
        rescued = temp_dir(self, "rescue") / "world"
        for number in range(1, 31):
            self.book.open_exam(number)
            if number == 10:
                shutil.copytree(world, rescued)  # a copy of world/ that a rescue later moves back
            self.answer_memory()
            self.book.grade_pending()
        (world / "exam_29" / exam_memory.MEMO_FILE).write_text("planted", encoding="utf-8")
        self.book.open_exam(31)
        shutil.copytree(rescued, world, dirs_exist_ok=True)
        self.book.sweep_memos()  # what every wake's prepare does
        self.assertEqual([path.parent.name for path in world.rglob(exam_memory.MEMO_FILE)], ["exam_31"])

    def test_a_voided_wake_rewrites_the_dossier_while_its_exam_is_held(self) -> None:
        self.book.open_exam(5)
        memo = self.folder() / exam_memory.MEMO_FILE
        issued = memo.read_text(encoding="utf-8")
        memo.unlink()
        self.assertIn("voided", self.book.hold_voided(5))
        self.assertEqual(memo.read_text(encoding="utf-8"), issued)

    def test_reissue_never_deletes_the_folder_when_a_statement_cannot_be_built(self) -> None:
        self.sit()
        self.book.open_exam(6)
        self.assertIn(lm.NAME, self.drawn())
        mine = self.folder() / "mine.txt"
        mine.write_text("the voided wake's work", encoding="utf-8")
        before = sorted(path.relative_to(self.folder()).as_posix() for path in self.folder().rglob("*"))
        with mock.patch.object(exam_memory, "recorded_question", return_value=None):
            self.book.hold_voided(6)
        self.assertEqual(sorted(path.relative_to(self.folder()).as_posix() for path in self.folder().rglob("*")), before)


class QuestionTests(MemoryBookCase):
    def test_no_question_before_a_seen_dossier_exists(self) -> None:
        self.book.open_exam(1)
        self.assertNotIn(lm.NAME, self.drawn())
        self.book.grade_pending(answered=False)  # held: the mind never answered
        self.book.grade_pending(answered=False)
        self.book.reopen(2)
        self.assertNotIn(lm.NAME, self.drawn())

    def test_questions_ask_only_dossiers_of_earlier_exams(self) -> None:
        for _ in range(8):
            self.sit()
        questions = self.ledger()["questions"]
        self.assertTrue(questions)
        for entry in questions.values():  # type: ignore[union-attr]
            exams = {int(dossier["exam"]) for dossier in self.ledger()["dossiers"] if dossier["label"] in entry["referenced"]}  # type: ignore[index, union-attr]
            self.assertTrue(exams)
            self.assertLess(max(exams), int(entry["exam"]))

    def test_an_absent_mind_marks_its_dossier_unseen(self) -> None:
        self.book.open_exam(1)
        for _ in range(exams_module.EXAM_HOLDS_MAX):
            self.book.grade_pending(answered=False)
        self.book.grade_pending(answered=False)
        self.assertEqual(self.statuses(), {1: "unseen"})

    def test_a_voided_exam_marks_its_dossier_void(self) -> None:
        self.book.open_exam(17)
        self.book.grade_pending()
        self.book.void_unanswered([{"wake": 17, "end_reason": "timeout", "steps": 0, "tokens_out": 0}])
        self.assertEqual(self.statuses(), {1: "void"})


class FlagTests(MemoryBookCase):
    long_memory = False

    def test_flag_off_issues_no_dossier_draws_no_question_and_adds_no_row(self) -> None:
        for _ in range(5):
            self.sit()
        self.assertFalse(list((self.paths.body / "world").rglob(exam_memory.MEMO_FILE)))
        self.assertFalse(self.paths.long_memory.exists())
        self.assertNotIn(lm.NAME, self.book.levels())
        self.assertNotIn(lm.NAME, world_status(self.paths, admissible=True)["families"])  # type: ignore[operator]

    def test_flag_off_never_draws_long_memory_though_its_row_persists(self) -> None:
        self.set_flag(True)
        for _ in range(3):
            self.sit()
        self.set_flag(False)
        drawn = set()
        for _ in range(12):
            drawn.update(task["family"] for task in self.sit())
        self.assertNotIn(lm.NAME, drawn)
        self.assertIn(lm.NAME, self.book.levels())

    def test_an_open_question_still_grades_after_the_flag_goes_off(self) -> None:
        self.set_flag(True)
        self.sit()
        self.book.open_exam(2)
        self.assertIn(lm.NAME, self.drawn())
        self.set_flag(False)
        line = self.book.grade_pending()
        self.assertIn(lm.NAME, line)
        self.assertIsNone(self.book.pending())

    def test_a_ledger_only_family_never_reaches_world_generate_in_an_exam(self) -> None:
        self.set_flag(True)
        real = exams_module.world.generate
        asked: list[str] = []

        def watched(family: str, level: int, seed: int) -> object:
            asked.append(family)
            return real(family, level, seed)

        with mock.patch.object(exams_module.world, "generate", watched):
            for _ in range(6):
                self.sit()
        self.assertNotIn(lm.NAME, asked)
        self.assertIn(lm.NAME, {result["family"] for row in _world_rows(self.paths) for result in row["results"]})  # type: ignore[index, union-attr]
        with self.assertRaises(SeedError) as caught:
            exam_tasks.generated(ExamTask(lm.NAME, 1, 5, "long_memory-L1-S5-x"))
        self.assertIn("ledger", str(caught.exception))


class IsolationTests(MemoryBookCase):
    """A question's solution runs only in the exam container (FakeSandbox.run_exam records mode "exam")."""

    def exam_runs(self) -> int:
        return sum(mode == "exam" for _, mode in self.sandbox.modes)

    def test_memory_solutions_run_in_the_exam_container_never_in_judge_mode(self) -> None:
        self.open_question()
        self.answer_memory()
        self.sandbox.modes.clear()
        with mock.patch.object(ExamBook, "_run_cases", side_effect=AssertionError("a question ran in judge mode")):
            self.book.grade_pending()
        self.assertEqual(self.exam_runs(), 1)
        self.assertEqual(self.memory_share(), 1.0)

    def test_over_the_cap_is_graded_as_no_solution_and_says_so(self) -> None:
        task = self.open_question()
        self.answer_memory()
        cap = int(self.ledger()["questions"][task["task_id"]]["cap"])  # type: ignore[index, call-overload]
        solution = self.folder() / str(task["task_id"]) / "solution.py"
        solution.write_text(solution.read_text(encoding="utf-8") + "#" * cap, encoding="utf-8")
        self.sandbox.modes.clear()
        line = self.book.grade_pending()
        self.assertIn(f"solution.py is {solution.stat().st_size} bytes, over this task's cap {cap}", line)
        self.assertEqual(self.exam_runs(), 0)
        self.assertEqual(self.memory_share(), 0.0)

    def test_a_project_without_the_exam_container_keeps_every_other_container_and_pauses_long_memory(self) -> None:
        self.open_question()
        self.answer_memory()
        self.sandbox.exam_container = False
        line = self.book.grade_pending()
        self.assertIn("exam container", line)
        self.assertEqual(self.memory_share(), 0.0)
        self.assertIn("exam container", self.book.memory_paused())
        drawn: set[str] = set()
        for _ in range(6):
            drawn.update(str(task["family"]) for task in self.sit())
        self.assertNotIn(lm.NAME, drawn)
        self.assertTrue(drawn, "every other family is still drawn and graded")

    def test_a_setup_selftest_that_did_not_prove_the_exam_container_pauses_long_memory(self) -> None:
        """Review REQUIRED 2: exam_ready() alone (the container registered) is not enough; setup's selftest must have
        proved exam_isolated."""
        self.open_question()
        self.answer_memory()
        record_setup(self.paths, exam_isolated=False)
        line = self.book.grade_pending()
        self.assertIn("exam container", line)
        self.assertEqual(self.memory_share(), 0.0)
        self.assertIn("exam container", self.book.memory_paused())
        drawn: set[str] = set()
        for _ in range(6):
            drawn.update(str(task["family"]) for task in self.sit())
        self.assertNotIn(lm.NAME, drawn)


class SaturationIsolationTests(unittest.TestCase):
    def test_long_memory_is_left_out_of_saturation_unless_setup_proved_the_exam_container(self) -> None:
        """Review REQUIRED 3: with a seen dossier long_memory counts toward saturation only where its questions can be
        graded, so a machine whose selftest did not prove the exam container can still saturate."""
        paths = make_project(temp_dir(self) / "proj")
        paths.state.mkdir()
        settings = fast_settings(paths, world={"long_memory": True, "novelty_supply": "reserved"})
        data = saturated_world()
        data["families"][lm.NAME] = {"level": 1, "streak": 0, "last_exam": 40, "attempts": 1, "cases_passed": 0, "cases_total": 11,  # type: ignore[index]
                                     "last_share": 0.0, "best_share": 0.0, "share_level": 1}
        write_state(paths.state / "world.json", data)
        exam_memory.write_ledger(paths.long_memory, ledger_with(1))
        record_setup(paths, exam_isolated=True)
        self.assertFalse(world_saturated(paths.state, settings), "long_memory can still pay where it is graded")
        record_setup(paths, exam_isolated=False)
        self.assertTrue(world_saturated(paths.state, settings))
        paths.setup_marker.unlink()
        self.assertTrue(world_saturated(paths.state, settings))


class BudgetTests(MemoryBookCase):
    """The per-exam call budget S: solution.py is taken as it stands once S model calls of the exam are done."""

    def setUp(self) -> None:
        super().setUp()
        self.task = self.open_question()
        self.budget = int(self.ledger()["questions"][self.task["task_id"]]["calls"])  # type: ignore[index, call-overload]
        self.solution = self.folder() / str(self.task["task_id"]) / "solution.py"

    def calls(self, count: int, exam: int = 2) -> None:
        for _ in range(count):
            self.book.note_call(exam)

    def copies(self) -> Path:
        return self.paths.exam_copies / "exam_2"

    def test_solution_written_after_call_s_is_not_graded(self) -> None:
        self.solution.write_text("def solve(x):\n    return None\n", encoding="utf-8")
        self.calls(self.budget + 1)
        self.answer_memory()  # right, but only once call S+1 has begun
        self.book.grade_pending()
        self.assertEqual(self.memory_share(), 0.0)

    def test_solution_written_by_call_s_is_graded_from_the_record(self) -> None:
        self.answer_memory()
        self.calls(self.budget + 1)
        self.solution.write_text("def solve(x):\n    return None\n", encoding="utf-8")
        self.book.grade_pending()
        self.assertEqual(self.memory_share(), 1.0)

    def test_nothing_written_before_s_grades_as_absent_even_if_written_later(self) -> None:
        self.calls(self.budget + 1)
        self.assertTrue((self.copies() / f"{self.task['task_id']}.absent").is_file())
        self.answer_memory()
        self.book.grade_pending()
        self.assertEqual(self.memory_share(), 0.0)

    def test_a_solution_deleted_after_the_record_is_still_graded_from_it(self) -> None:
        self.answer_memory()
        self.calls(self.budget + 1)
        self.solution.unlink()
        self.book.grade_pending()
        self.assertEqual(self.memory_share(), 1.0)

    def test_a_failure_while_counting_never_reaches_the_model_call(self) -> None:
        """Review REQUIRED 5: note_call runs inside every model call; any error is logged, never raised."""
        with mock.patch.object(self.book._memory, "count_call", side_effect=RuntimeError("boom")), \
                self.assertLogs("organism.exams", level="ERROR") as logged:
            self.calls(1)
        self.assertIn("boom", "\n".join(logged.output))

    def test_an_unreadable_count_is_logged_and_takes_the_solution_now(self) -> None:
        """Review NIT 8 and REQUIRED 5: an unreadable state/exam_calls.json never restarts the count at 0 (more calls
        than S); it is logged and the solution is taken as it stands (fail closed), once, and the unknown count is never
        written back over the file."""
        for broken in ("{not json", json.dumps({"exam": 2, "calls": "many", "taken": False}), json.dumps([1, 2])):
            with self.subTest(broken=broken):
                shutil.rmtree(self.paths.exam_copies, ignore_errors=True)
                self.solution.unlink(missing_ok=True)
                self.paths.exam_calls.write_text(broken, encoding="utf-8")
                self.book = self.new_book()  # a fresh book per case: each one fails once (the core restarted)
                with self.assertLogs("organism.exam_memory", level="ERROR"):
                    self.calls(1)
                self.assertTrue((self.copies() / f"{self.task['task_id']}.absent").is_file())
                self.answer_memory()
                self.book = self.new_book()  # a restarted core reads the file again and fails closed again
                with self.assertLogs("organism.exam_memory", level="ERROR"):
                    self.calls(1)
                self.assertFalse((self.copies() / f"{self.task['task_id']}.py").exists(), "the first record stands")
                self.assertEqual(self.paths.exam_calls.read_text(encoding="utf-8"), broken)

    def test_after_a_persistent_failure_later_calls_neither_read_nor_log(self) -> None:
        """Final review NIT: once the solution was taken for an unreadable count, the rest of the exam's model calls
        return at once (no retry delay, no log line each) until a new exam opens."""
        self.paths.exam_calls.write_text("{not json", encoding="utf-8")
        real, reads = Path.read_text, []

        def counted(path: Path, *arguments: object, **keywords: object) -> str:
            if path in (self.paths.exam_calls, self.paths.long_memory):
                reads.append(path)
            return real(path, *arguments, **keywords)  # type: ignore[arg-type]

        with self.assertLogs("organism.exam_memory", level="ERROR") as logged:
            self.calls(1)
            with mock.patch.object(Path, "read_text", counted):
                self.calls(50)
        self.assertEqual(reads, [])
        self.assertEqual(len(logged.records), 1)
        self.book.grade_pending()
        self.book.open_exam(3)
        self.assertEqual(json.loads(self.paths.exam_calls.read_text(encoding="utf-8"))["calls"], 0)

    def transient(self, fails_once: Callable[[], None]) -> None:
        """One read error at the exam's first call, then a right solution before call S: it is graded, and the count
        goes on from where it was."""
        fails_once()
        self.assertFalse(self.copies().exists(), "a single read error takes nothing")
        self.assertEqual(json.loads(self.paths.exam_calls.read_text(encoding="utf-8"))["calls"], 1)
        self.answer_memory()
        self.calls(self.budget)
        self.assertEqual(json.loads(self.paths.exam_calls.read_text(encoding="utf-8"))["calls"], self.budget + 1)
        self.solution.write_text("def solve(x):\n    return None\n", encoding="utf-8")
        self.book.grade_pending()
        self.assertEqual(self.memory_share(), 1.0)

    def test_a_single_sharing_violation_on_the_count_is_retried(self) -> None:
        """Re-review REQUIRED: a scanner holding state/exam_calls.json for a moment is not a persistent failure."""
        real, failed = Path.read_text, []

        def flaky(path: Path, *arguments: object, **keywords: object) -> str:
            if path == self.paths.exam_calls and not failed:
                failed.append(path)
                raise PermissionError(13, "The process cannot access the file because it is being used by another process")
            return real(path, *arguments, **keywords)  # type: ignore[arg-type]

        def once() -> None:
            with mock.patch.object(Path, "read_text", flaky):
                self.calls(1)
            self.assertEqual(failed, [self.paths.exam_calls])

        self.transient(once)

    def test_a_single_unreadable_ledger_read_is_retried(self) -> None:
        real, failed = exam_memory.Ledger.read, []

        def flaky(ledger: exam_memory.Ledger) -> dict[str, object] | None:
            if not failed:
                failed.append(True)
                return None
            return real(ledger)

        def once() -> None:
            with mock.patch.object(exam_memory.Ledger, "read", flaky):
                self.calls(1)
            self.assertEqual(failed, [True])

        self.transient(once)

    def test_a_malformed_question_budget_is_logged_and_takes_the_solution_now(self) -> None:
        ledger = self.ledger()
        ledger["questions"][self.task["task_id"]]["calls"] = "many"  # type: ignore[index]
        exam_memory.write_ledger(self.paths.long_memory, ledger)
        with self.assertLogs("organism.exam_memory", level="ERROR"):
            self.calls(1)
        self.assertTrue((self.copies() / f"{self.task['task_id']}.absent").is_file())

    def test_counting_a_call_reads_the_stored_budget_without_rebuilding_the_question(self) -> None:
        """Review NIT 7: no question statement is built per model call."""
        with mock.patch.object(exam_memory, "recorded_question", side_effect=AssertionError("rebuilt per call")):
            self.calls(self.budget + 1)
        self.assertTrue((self.copies() / f"{self.task['task_id']}.absent").is_file())

    def test_calls_accumulate_across_held_and_voided_wakes(self) -> None:
        half = self.budget // 2 + 1
        self.calls(half)
        self.book.hold_voided(2)
        self.book.reopen(3)
        self.calls(half)
        self.assertTrue((self.copies() / f"{self.task['task_id']}.absent").is_file(), "taken in the second wake")
        self.book.hold_voided(3)
        self.book.reopen(4)
        self.answer_memory()
        self.calls(3)
        self.book.grade_pending()
        self.assertEqual(self.memory_share(), 0.0)

    def test_a_late_lane_call_after_close_writes_nothing(self) -> None:
        self.book.grade_pending()
        before = {path: path.read_bytes() for path in (self.paths.state / "world.json", self.paths.exam_calls) if path.exists()}
        self.calls(self.budget + 2)
        self.assertEqual({path: path.read_bytes() for path in before}, before)
        self.assertFalse(self.copies().exists())

    def test_open_sweeps_copies_of_exams_not_pending_and_resets_the_count(self) -> None:
        self.calls(4)
        self.book.grade_pending()
        stale = self.paths.exam_copies / "exam_99" / "old.py"
        stale.parent.mkdir(parents=True)
        stale.write_text("old", encoding="utf-8")
        self.book.open_exam(3)
        self.assertFalse(stale.parent.exists())
        self.assertEqual(json.loads(self.paths.exam_calls.read_text(encoding="utf-8")), {"exam": 3, "calls": 0, "taken": False})

    def test_copies_are_deleted_at_close(self) -> None:
        self.answer_memory()
        self.calls(self.budget + 1)
        self.assertTrue(self.copies().is_dir())
        self.book.grade_pending()
        self.assertFalse(self.copies().exists())

    def test_a_wake_shorter_than_s_grades_the_live_file_at_close(self) -> None:
        self.calls(self.budget)
        self.answer_memory()
        self.book.grade_pending()
        self.assertEqual(self.memory_share(), 1.0)

    def test_the_record_is_taken_once_under_concurrent_lane_calls(self) -> None:
        self.answer_memory()
        taken: list[str] = []
        real = exam_memory.take_record

        def counted(*arguments: object) -> None:
            taken.append("taken")
            real(*arguments)  # type: ignore[arg-type]

        with mock.patch.object(exam_memory, "take_record", counted):
            threads = [threading.Thread(target=self.calls, args=(self.budget,)) for _ in range(6)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(60)
        self.assertEqual(taken, ["taken"])
        # counting stops at the take: later calls of the exam return at once (final review NIT)
        self.assertEqual(json.loads(self.paths.exam_calls.read_text(encoding="utf-8"))["calls"], self.budget + 1)

    def test_a_model_call_never_rewrites_world_json(self) -> None:
        world_json = self.paths.state / "world.json"
        before = (world_json.read_bytes(), world_json.stat().st_mtime_ns)
        self.calls(self.budget + 3)
        self.assertEqual((world_json.read_bytes(), world_json.stat().st_mtime_ns), before)


class BudgetWakeTests(unittest.TestCase):
    def test_lane_calls_count_toward_the_budget(self) -> None:
        """Main spawns a lane at its first call; the lane makes S calls, then writes the right solution: too late."""
        holder: dict[str, str] = {}

        def write_answer(messages: object, tools: object) -> object:
            return tool("write_file", path=holder["path"], content=holder["source"])

        steps = [tool("read_file", path=f"self/note_{call}.md") for call in range(lm.calls_budget(1))]  # each its own call: no repeat guard
        client = ByTaskClient({"main": [tool("spawn_lane", role="worker", task="answer"), tool("wait_lanes", timeout_s=120), finish("main")],
                         "answer": [*steps, write_answer, finish("lane wrote")]})
        runner = memory_runner(self, client)
        book = runner.org.exams()
        book.open_exam(1)
        book.grade_pending()
        book.open_exam(2)
        book.grade_pending(answered=False)  # held for the next wake, as a wake whose mind never answered leaves it
        task = next(task for task in book.pending()["tasks"] if task["family"] == lm.NAME)  # type: ignore[index, union-attr]
        holder["path"] = f"world/exam_2/{task['task_id']}/solution.py"
        holder["source"] = MEMORY_SOLUTION.format(root=str(PROJECT), ledger=str(runner.paths.long_memory), task=task["task_id"])
        record = wake_once(runner.org, 3)
        self.assertTrue((runner.paths.body / holder["path"]).is_file(), f"the lane wrote its answer: {record}")
        results = _world_rows(runner.paths)[-1]["results"]
        self.assertEqual(next(result["share"] for result in results if result["family"] == lm.NAME), 0.0)  # type: ignore[union-attr, index]

class ReaderTests(MemoryBookCase):
    """world_status, world_text and the dashboard World panel (world_status as it is) show long_memory by counts only."""

    def setUp(self) -> None:
        super().setUp()
        for _ in range(4):
            self.sit()

    def test_world_status_lists_long_memory_once_with_its_level(self) -> None:
        status = world_status(self.paths, admissible=True)
        self.assertEqual(list(status["families"]).count(lm.NAME), 1)  # type: ignore[arg-type]
        level = self.book.levels()[lm.NAME]
        self.assertEqual(status["families"][lm.NAME]["level"], level)  # type: ignore[index]
        memory = status["long_memory"]
        self.assertEqual(set(memory), {"dossiers_seen", "reach", "deepest_passed", "paused", "exam_container"})  # type: ignore[arg-type]
        self.assertEqual((memory["dossiers_seen"], memory["reach"]), (4, lm.reach(level)))  # type: ignore[index]
        self.assertGreaterEqual(memory["deepest_passed"], 1, "a right answer was passed")  # type: ignore[index, operator]
        self.assertIn("long_memory", world_text(self.paths, admissible=True))

    def test_level_total_matches_in_vital_status_and_text(self) -> None:
        total = world_status(self.paths, admissible=True)["level_total"]
        self.assertEqual(self.book.level_total(), total)
        self.assertIn(f"level total {total}", world_text(self.paths, admissible=True))

    def test_status_never_shows_a_fact(self) -> None:
        names: set[str] = set()
        for entry in self.ledger()["dossiers"]:  # type: ignore[union-attr]
            dossier = lm.dossier_from(entry)  # type: ignore[arg-type]
            if dossier is None:
                continue
            names.update(fact.entity for fact in dossier.facts)
            names.update(str(fact.value) for fact in dossier.facts if isinstance(fact.value, str))
            names.update(alias for alias, _ in dossier.aliases)
        self.assertTrue(names)
        shown = json.dumps(world_status(self.paths, admissible=True)) + world_text(self.paths, admissible=True)
        self.assertEqual([name for name in names if name in shown], [])


class DriverRedactTests(unittest.TestCase):
    def test_driver_endings_withhold_a_flight_line_that_quotes_a_dossier(self) -> None:
        ledger = ledger_with(1)
        dossier = lm.dossier_from(ledger["dossiers"][0])  # type: ignore[index, arg-type]
        assert dossier is not None
        entity = dossier.facts[0].entity
        steps = [tool("list_dir", path=f"memory/{entity}") for _ in range(REPEAT_END_AT + 2)]
        runner = memory_runner(self, ScriptedClient(steps))
        exam_memory.write_ledger(runner.paths.long_memory, ledger)
        wake_once(runner.org, 1)
        org = runner.org
        self.assertIn(entity, "\n".join(org.flight.lines_of([1], MAIN_SESSION, 50)[1]), "the flight recorder kept the quote")
        view = DriverView(org, organism_books(org), DriverStore(org.paths, 10**6), JsonlLog(org.paths.state / "speed.jsonl", 10**6))
        text = view.endings()
        self.assertIn("wake 1", text)
        self.assertNotIn(entity, text)
        self.assertIn(exam_memory.WITHHELD, text)


class DeployTests(unittest.TestCase):
    def test_deploy_is_neutral(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        for folder in ("tmp", "world"):
            (paths.body / folder).mkdir(parents=True, exist_ok=True)
        paths.state.mkdir()
        settings = fast_settings(paths, world={"long_memory": True})
        rows = {name: {"level": world.family_def(name).top_level, "streak": 0, "last_exam": 3, "attempts": 1, "cases_passed": 1,
                       "cases_total": 1, "last_share": 1.0, "best_share": 1.0, "share_level": world.family_def(name).top_level}
                for name in world.families("practice")}
        task = {"family": "codec", "level": rows["codec"]["level"], "seed": 4, "task_id": world.generate("codec", 30, 4).task_id}
        data = {"exams": 4, "families": rows, "released": [], "reserved": {name: {"met_exam": 2, "first_passed": True}
                for name in world.families("reserved")}, "staged": {"level": world.family_def("staged_build").top_level},
                "pending": {"exam": 4, "kind": "practice", "wake": 9, "folder": "world/exam_4", "tasks": [task]}}
        write_state(paths.state / "world.json", data)
        before = world_status(paths, admissible=True)
        saturated_before = world_saturated(paths.state, settings)
        book = ExamBook(paths, lambda: settings, FakeSandbox(paths.root, paths.body), rng=random.Random(2))
        for step in ("load", "grade", "first memo"):
            if step == "load":
                book.levels()
            if step == "grade":
                book.grade_pending()
            if step == "first memo":
                book.open_exam(10)
            status = world_status(paths, admissible=True)
            with self.subTest(step=step):
                self.assertEqual(status["level_total"], before["level_total"])
                self.assertEqual(status["breadth"]["at_level_six"], before["breadth"]["at_level_six"])  # type: ignore[index]
                self.assertEqual(world_saturated(paths.state, settings), saturated_before)
        self.assertEqual(book.levels()[lm.NAME], 1)


class WiringTests(unittest.TestCase):
    def test_core_source_hides_exam_memory_and_the_generator(self) -> None:
        listed = core_source_files(Paths.default())
        self.assertNotIn("core/exam_memory.py", listed)
        self.assertNotIn("core/world/long_memory.py", listed)
        self.assertTrue({"core/exam_memory.py", "core/world/long_memory.py"} <= CORE_SOURCE_HIDDEN)

    def test_every_wake_sweeps_closed_memos_before_the_mind_starts(self) -> None:
        runner = memory_runner(self, ScriptedClient([finish()]))
        stale = runner.paths.body / "world" / "exam_7" / exam_memory.MEMO_FILE
        stale.parent.mkdir(parents=True)
        stale.write_text("a rescued memo", encoding="utf-8")
        wake_once(runner.org, 1)
        self.assertFalse(stale.exists())

    def test_fast_settings_keep_the_legacy_suites_on_the_old_behaviour(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        self.assertFalse(fast_settings(paths).world.long_memory)
        self.assertFalse(fast_settings(paths, world={"reserved_every": 2}).world.long_memory)
        self.assertTrue(load_settings(paths.config_file).world.long_memory)


def _world_rows(paths: Paths) -> list[dict[str, object]]:
    lines = (paths.state / "world.jsonl").read_text(encoding="utf-8").splitlines()
    return [json.loads(line) for line in lines if line.strip()]


if __name__ == "__main__":
    unittest.main()
