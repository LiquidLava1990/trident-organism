"""Exams (DESIGN.md 9 and 9b): fresh tasks in world/, hidden verification in judge mode, the level rule, reserved
families as the novelty gauge, three-run reliability, pruning, closed folders that say so, and the exam wired through
a real wake."""

from __future__ import annotations

import dataclasses
import json
import os
import random
import shutil
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from org_helpers import (
    FakeResult, FakeSandbox, ScriptedClient, fast_settings, finish, make_project, make_runner, remove_tree, temp_dir, tool,
)
from test_org_integrity_helpers import make_junction

from core import exams as exams_module
from core import world
from core.exams import (
    EXAMS_KEPT, FAMILIES_PER_EXAM, RELIABILITY_RUNS, RUN_MARGIN_S, START_PROBE, ExamBook, world_status,
)
from core.lanes import ABSENT_SHARE, ABSENT_STEPS, mind_absent
from core.llm import ModelNodeSilent
from core.loops import EXAM
from core.vitals import read_state, write_state
from core.wake import repair_world_record, wake_once

PROJECT = Path(__file__).resolve().parent.parent

CORRECT = """import sys
sys.path.insert(0, {root!r})
from core import world
from core.world.engine import build_spec
_TASK = world.generate({family!r}, {level}, {seed})
_DEFINITION = world.family_def(_TASK.family)
_SPEC = build_spec(_DEFINITION, _TASK.level, _TASK.seed)


def solve(x):
    return _DEFINITION.reference(_SPEC, x)
"""
CRASH = "def solve(x):\n    raise ValueError('no idea')\n"
GARBAGE = "import sys\nsys.__stdout__.write('@@exam-not-the-marker@@[1,2]\\n')\ndef solve(x):\n    return object()\n"


def correct(family: str, level: int, seed: int) -> str:
    """A right answer for tests only: it asks the World's own reference (a real organism cannot reach it)."""
    return CORRECT.format(root=str(PROJECT), family=family, level=level, seed=seed)


class TimingOutSandbox(FakeSandbox):
    def run_python(self, script: Path, args: object, timeout_s: float, stdin_text: str = "", **options: object) -> FakeResult:  # type: ignore[override]
        self.modes.append((Path(script).name, bool(options.get("judge"))))
        return FakeResult(-1, "", "", True, timeout_s)


class ExamBookCase(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_project(temp_dir(self) / "proj")
        for folder in ("tmp", "world"):
            (self.paths.body / folder).mkdir(parents=True, exist_ok=True)
        self.paths.state.mkdir(parents=True, exist_ok=True)
        self.settings = fast_settings(self.paths)
        self.sandbox = FakeSandbox(self.paths.root, self.paths.body)
        self.book = ExamBook(self.paths, lambda: self.settings, self.sandbox, rng=random.Random(7))

    def answer(self, writer: object = correct) -> None:
        """Write a solution.py for every task of the open exam."""
        pending = self.book.pending()
        assert pending is not None
        for task in pending["tasks"]:  # type: ignore[union-attr]
            folder = self.paths.body / str(pending["folder"]) / str(task["task_id"])
            text = writer(task["family"], task["level"], task["seed"]) if callable(writer) else str(writer)  # type: ignore[index]
            (folder / "solution.py").write_text(text, encoding="utf-8")


class OpeningTests(ExamBookCase):
    def test_an_exam_writes_statements_only_and_remembers_the_tasks(self) -> None:
        text = self.book.open_exam(4)
        pending = self.book.pending()
        self.assertEqual((pending["exam"], pending["kind"], len(pending["tasks"])), (1, "practice", FAMILIES_PER_EXAM))  # type: ignore[index, arg-type]
        for task in pending["tasks"]:  # type: ignore[index, union-attr]
            folder = self.paths.body / "world" / "exam_1" / task["task_id"]
            self.assertEqual([path.name for path in folder.iterdir()], ["TASK.md"], "statement and examples only")
            self.assertEqual((folder / "TASK.md").read_text(encoding="utf-8"),
                             world.generate(task["family"], task["level"], task["seed"]).statement)
            self.assertIn(task["task_id"], text)

    def test_the_least_recently_examined_families_come_next(self) -> None:
        first = {task["family"] for task in self._open_and_close()}
        second = {task["family"] for task in self._open_and_close()}
        self.assertFalse(first & second)

    def _open_and_close(self) -> list[dict[str, object]]:
        self.book.open_exam(1)
        tasks = list(self.book.pending()["tasks"])  # type: ignore[index]
        self.book.grade_pending()
        return tasks


class GradingTests(ExamBookCase):
    def sit_round(self, writer: object) -> None:
        self.settings = dataclasses.replace(self.settings, world=dataclasses.replace(self.settings.world, reserved_every=100))
        for _ in range(len(world.families("practice")) // FAMILIES_PER_EXAM):
            self.book.open_exam(1)
            self.answer(writer)
            self.book.grade_pending()

    def test_full_marks_at_first_sight_rise_two_levels_and_a_fail_holds(self) -> None:
        families = world.families("practice")
        self.sit_round(correct)
        self.assertEqual(set(self.book.levels().values()), {3})
        self.assertTrue(all(judge for _, judge in self.sandbox.modes), "every solution ran in judge mode")
        self.sit_round(CRASH)
        self.assertEqual(self.book.level_total(), 3 * len(families), "a failure never lowers a level")

    def test_a_pass_after_a_fail_at_a_level_keeps_two_in_a_row(self) -> None:
        self.sit_round(CRASH)
        self.sit_round(correct)
        self.assertEqual(set(self.book.levels().values()), {1})
        self.sit_round(correct)
        self.assertEqual(set(self.book.levels().values()), {2})

    def test_the_jump_stops_at_each_familys_own_top_level(self) -> None:
        self.sit_round(CRASH)
        data = read_state(self.paths.state / exams_module.WORLD_STATE)
        tops = {name: world.family_def(name).top_level for name in world.families("practice")}
        for name, row in data["families"].items():  # type: ignore[union-attr]
            row.update(level=tops[name] - 1, attempts=0)  # type: ignore[union-attr]
        write_state(self.paths.state / exams_module.WORLD_STATE, data)
        self.sit_round(correct)
        self.assertEqual(self.book.levels(), tops)
        last = self.book.take_gains()[-len(world.families("practice")):]
        self.assertTrue(all(result.levels_risen == 1 and result.full_marks for result in last))

    def test_status_shows_each_family_against_the_almost_band(self) -> None:
        self.sit_round(CRASH)
        self.sit_round(correct)
        row = next(iter(world_status(self.paths, admissible=True)["families"].values()))  # type: ignore[union-attr]
        self.assertEqual((row["pass_rate"], row["last_share"], row["in_band"]), (0.5, 1.0, True))

    def test_a_crash_garbage_or_no_solution_is_a_clean_fail(self) -> None:
        for writer in (CRASH, GARBAGE, None):
            self.book.open_exam(1)
            if writer is not None:
                self.answer(writer)
            line = self.book.grade_pending()
            self.assertIn("failed", line)
            self.assertIsNone(self.book.pending())
        self.assertEqual(set(self.book.levels().values()), {1})

    def test_a_timeout_is_a_clean_fail(self) -> None:
        self.book = ExamBook(self.paths, lambda: self.settings, TimingOutSandbox(self.paths.root, self.paths.body), rng=random.Random(3))
        self.book.open_exam(1)
        self.answer()
        self.assertIn("failed", self.book.grade_pending())

    def test_pass_rates_per_family_feed_the_mastery_band(self) -> None:
        self.book.open_exam(1)
        self.answer(CRASH)
        self.book.grade_pending()
        rates = self.book.pass_rates()
        self.assertEqual(len(rates), FAMILIES_PER_EXAM)
        self.assertEqual(set(rates.values()), {0.0})


class WorldGainTests(ExamBookCase):
    """P-49: each graded result leaves what it moved for its family, taken once by the wake that pays it."""

    def setUp(self) -> None:
        super().setUp()
        self.settings = dataclasses.replace(self.settings, world=dataclasses.replace(self.settings.world, reserved_every=100))
        self.families = world.families("practice")

    def sit_round(self, writer: object) -> None:
        """One exam per FAMILIES_PER_EXAM practice families: every family once."""
        for _ in range(len(self.families) // FAMILIES_PER_EXAM):
            self.book.open_exam(1)
            self.answer(writer)
            self.book.grade_pending()

    def test_a_better_share_at_the_same_level_is_paid_once(self) -> None:
        self.sit_round(CRASH)
        first = self.book.take_gains()
        self.assertEqual({result.family for result in first}, set(self.families))
        self.assertTrue(all(result.share_change == 0.0 and result.levels_risen == 0 for result in first),
                        "a first exam at a level has nothing to compare with")
        self.sit_round(correct)
        nearer = self.book.take_gains()
        # pay reads cases above each exam's constant baseline (graded nonces are secret, so baselines differ by draw):
        # a fail then full marks is paid exactly the rate over both exams, above-baseline cases passed of those above it
        rows = self.book._families(self.book._load())
        self.assertEqual({result.family: result.share_change for result in nearer},
                         {name: round(int(row["rate_passed"]) / int(row["rate_total"]), 3) for name, row in rows.items()})  # type: ignore[call-overload]
        self.assertTrue(all(0.0 < result.share_change < 1.0 and result.levels_risen == 0 for result in nearer), nearer)
        self.assertEqual(self.book.take_gains(), (), "taken once")

    def test_a_share_gain_is_paid_only_above_the_best_at_that_level(self) -> None:
        row: dict[str, object] = {"cases_passed": 0, "cases_total": 0}
        paid = [self.counted(row, 4, passed) for passed in (5, 10, 5, 10)]
        self.assertEqual(round(sum(paid), 3), 0.25, "the pass rate at the level, all exams there counted: tanking one is never paid back")
        self.assertEqual(self.counted({"cases_passed": 0, "cases_total": 0} | {"best_rate": 0.9, "rate_level": 4}, 5, 4), 0.0,
                         "a new level starts its own best")

    def test_a_stored_result_keeps_its_novel_share_and_credit_key(self) -> None:
        stored = exams_module._family_gain({"family": "codec", "novel_share": 0.5, "credit_key": "novelty"})
        self.assertEqual((stored.novel_share, stored.credit_key), (0.5, "novelty"))

    @staticmethod
    def counted(row: dict[str, object], level: int, passed: int, total: int = 10) -> float:
        row.update(cases_passed=int(row["cases_passed"]) + passed, cases_total=int(row["cases_total"]) + total)  # type: ignore[call-overload]
        return exams_module._rate_change(row, level)

    def test_sampling_noise_at_one_skill_is_barely_paid(self) -> None:
        """P-57 N6: the most of repeated draws climbs with no skill change; the pass rate over every draw does not."""
        row: dict[str, object] = {"cases_passed": 0, "cases_total": 0}
        paid = sum(self.counted(row, 3, passed) for passed in (5, 6, 4, 7, 5))
        self.assertAlmostEqual(paid, 0.05, places=3)

    def test_a_level_rise_is_paid_and_each_exam_records_its_share(self) -> None:
        self.sit_round(CRASH)
        self.sit_round(correct)
        self.sit_round(correct)
        rose = self.book.take_gains()[-len(self.families):]
        self.assertTrue(all(result.levels_risen == 1 and result.share_change == 0.0 for result in rose), rose)
        self.assertTrue(all(result.full_marks for result in rose))
        rows = [json.loads(line) for line in (self.paths.state / exams_module.WORLD_LOG).read_text(encoding="utf-8").splitlines()]
        shares = [result["share"] for row in rows for result in row["results"]]
        self.assertEqual(sorted(set(shares)), [0.0, 1.0])

    def test_a_reserved_family_passed_at_its_first_meeting_is_paid(self) -> None:
        self.settings = fast_settings(self.paths)
        for _ in range(self.settings.world.reserved_every - 1):
            self.book.open_exam(1)
            self.book.grade_pending()
        self.book.take_gains()
        self.book.open_exam(2)
        self.answer()
        self.book.grade_pending()
        met = self.book.take_gains()
        self.assertEqual(len(met), FAMILIES_PER_EXAM)
        self.assertTrue(all(result.first_pass and result.levels_risen == 0 for result in met), met)


class StartProbeSandbox(FakeSandbox):
    """The start probe takes probe_s; every harness run times out at once. Records the time each run is given."""

    def __init__(self, project_root: Path, body: Path, probe_s: float) -> None:
        super().__init__(project_root, body)
        self.probe_s = probe_s
        self.given: list[tuple[str, float]] = []

    def run_python(self, script: Path, args: object, timeout_s: float, stdin_text: str = "", **options: object) -> FakeResult:  # type: ignore[override]
        name = Path(script).name
        self.given.append((name, timeout_s))
        if name.startswith(START_PROBE):
            return FakeResult(0, "", "", False, self.probe_s)
        return FakeResult(-1, "", "", True, timeout_s)


class StartMarginTests(ExamBookCase):
    """RUN_MARGIN_S is a floor: the margin for interpreter start follows a measured trivial run, once per sitting."""

    def sitting(self, probe_s: float) -> tuple[set[float], set[float], int]:
        """One graded exam: the times the harness runs were given, the tasks' own limits, and the probes run."""
        sandbox = StartProbeSandbox(self.paths.root, self.paths.body, probe_s)
        self.book = ExamBook(self.paths, lambda: self.settings, sandbox, rng=random.Random(5))
        self.book.open_exam(1)
        self.answer()
        limits = {world.generate(task["family"], task["level"], task["seed"]).time_limit_s  # type: ignore[index]
                  for task in self.book.pending()["tasks"]}  # type: ignore[index, union-attr]
        self.book.grade_pending()
        given = {seconds for name, seconds in sandbox.given if not name.startswith(START_PROBE)}
        return given, limits, sum(name.startswith(START_PROBE) for name, _ in sandbox.given)

    def test_the_margin_follows_the_measured_start(self) -> None:
        given, limits, probes = self.sitting(8.0)
        self.assertTrue(given and given <= {limit + 24.0 for limit in limits}, (given, limits))
        self.assertEqual(probes, 1, "measured once per exam sitting")

    def test_a_fast_start_keeps_the_floor(self) -> None:
        given, limits, _ = self.sitting(0.1)
        self.assertTrue(given and given <= {limit + RUN_MARGIN_S for limit in limits}, (given, limits))

    def test_only_the_run_is_timed_and_the_probe_is_deleted(self) -> None:
        """A slow cleanup after the probe is not interpreter start: it must not widen the margin."""
        clock = SimpleNamespace(now=0.0)
        real_quiesce = FakeSandbox.quiesce

        def slow_quiesce(sandbox: FakeSandbox, seconds: float) -> object:
            clock.now += 100.0
            return real_quiesce(sandbox, seconds)

        with mock.patch.object(exams_module, "time", SimpleNamespace(monotonic=lambda: clock.now, time=time.time)), \
                mock.patch.object(FakeSandbox, "quiesce", slow_quiesce):
            given, limits, _ = self.sitting(0.1)
        self.assertTrue(given and given <= {limit + RUN_MARGIN_S for limit in limits}, (given, limits))
        self.assertEqual([path.name for path in (self.paths.body / "tmp").glob(f"{START_PROBE}*")], [])


class ReservedTests(ExamBookCase):
    def test_every_nth_exam_meets_reserved_families_three_times_each_and_moves_no_level(self) -> None:
        every = self.settings.world.reserved_every
        for _ in range(every - 1):
            self.book.open_exam(1)
            self.book.grade_pending()
        levels = self.book.levels()
        runs_before = len(self.sandbox.modes)
        self.book.open_exam(every)
        pending = self.book.pending()
        self.assertEqual(pending["kind"], "reserved")  # type: ignore[index]
        self.assertTrue(set(task["family"] for task in pending["tasks"]) <= set(world.families("reserved")))  # type: ignore[index, union-attr]
        self.answer()
        line = self.book.grade_pending()
        self.assertIn("first meeting", line)
        self.assertEqual(len(self.sandbox.modes) - runs_before, FAMILIES_PER_EXAM * RELIABILITY_RUNS + 1,
                         "three nonces per reserved task, and one start probe for the sitting")
        status = world_status(self.paths, admissible=True)
        self.assertEqual(status["novelty"], {"meetings": FAMILIES_PER_EXAM, "first_meeting_pass_rate": 1.0})
        self.assertEqual(status["reliability"]["runs"], FAMILIES_PER_EXAM * RELIABILITY_RUNS)  # type: ignore[index]
        self.assertEqual({name: self.book.levels()[name] for name in levels}, levels, "reserved tasks never move a practice level")


class NoChanceTests(ExamBookCase):
    """Fault D: exam 4 was opened in wake 17, when the model node was down (2 model calls, no token written), and was
    graded 0 of 8 anyway, using up three reserved families' first meeting."""

    def test_an_exam_the_mind_never_answered_stays_open_and_ungraded(self) -> None:
        self.book.open_exam(17)
        line = self.book.grade_pending(answered=False)
        self.assertIn("not graded", line)
        self.assertIn("shown again", line)
        self.assertIsNotNone(self.book.pending())
        self.assertEqual(self.sandbox.modes, [], "nothing was verified")
        self.assertEqual(world_status(self.paths, admissible=True)["novelty"]["meetings"], 0)  # type: ignore[index]

    def test_held_open_at_most_the_named_number_of_wakes_then_graded_as_it_stands(self) -> None:
        self.book.open_exam(1)
        for wake in range(2, 2 + exams_module.EXAM_HOLDS_MAX):
            self.assertIn("not graded", self.book.grade_pending(answered=False))
            self.assertIn("exam 1 ", self.book.reopen(wake).lower())
        line = self.book.grade_pending(answered=False)
        self.assertIn("failed", line)
        self.assertIsNone(self.book.pending())

    def test_the_reopened_text_says_what_really_kept_the_exam_open(self) -> None:
        self.book.open_exam(1)
        self.book.grade_pending(answered=False)
        self.assertIn("before the mind could answer", self.book.reopen(2))
        self.book.open_exam(3)  # a fresh exam whose grading then raised: it is still open, never held
        text = self.book.reopen(4)
        self.assertIn("could not be graded", text)
        self.assertIn("graded after this wake", text)
        self.assertNotIn("before the mind could answer", text)

    def test_an_exam_graded_at_the_bound_stands_after_a_restart(self) -> None:
        """Graded as it stands after its holds were used up, in a wake the mind was absent for: the start repair
        must not void it, or the result would depend on whether the process restarted."""
        self.book.open_exam(1)
        for wake in range(2, 2 + exams_module.EXAM_HOLDS_MAX):
            self.book.grade_pending(answered=False)
            self.book.reopen(wake)
        families = [task["family"] for task in self.book.pending()["tasks"]]  # type: ignore[index]
        self.book.grade_pending(answered=False)
        before = world_status(self.paths, admissible=True)["families"]
        absent = [{"wake": wake, "end_reason": "timeout", "steps": 0, "tokens_out": 0} for wake in range(1, 2 + exams_module.EXAM_HOLDS_MAX)]
        restarted = ExamBook(self.paths, lambda: self.settings, self.sandbox, rng=random.Random(8))
        self.assertEqual(restarted.void_unanswered(absent), [])
        self.assertEqual(world_status(self.paths, admissible=True)["families"], before)
        self.assertTrue(all(before[family]["pass_rate"] == 0.0 for family in families), before)  # type: ignore[index]

    def test_an_exam_with_a_solution_written_is_graded_even_when_the_mind_said_nothing(self) -> None:
        self.book.open_exam(1)
        self.answer()
        self.assertIn("passed", self.book.grade_pending(answered=False))
        self.assertIsNone(self.book.pending())

    def test_a_closed_exam_says_there_is_no_regrade(self) -> None:
        opened = self.book.open_exam(1)
        self.assertIn("once", opened)
        line = self.book.grade_pending()
        self.assertIn("closed", line)
        self.assertIn("no re-grade", line)
        self.assertIn("later exam", line)


# The live history row of wake 17: the node answered one small step, then went down for three hours.
LIVE_WAKE_17 = {"wake": 17, "verdict": "IDLE", "end_reason": "timeout", "steps": 1, "model_calls": 2, "tokens_out": 143,
                "wall_s": 10962.0, "did": ""}


class MindAbsentTests(unittest.TestCase):
    """One rule for "the mind was absent for this wake", on how the main session ended and how far it got."""

    def test_the_live_wake_17_row_is_absent(self) -> None:
        self.assertTrue(mind_absent(LIVE_WAKE_17))

    def test_a_dead_node_or_a_cancelled_wake_with_almost_nothing_done_is_absent(self) -> None:
        for row in ({"end_reason": "the model node did not answer: silent", "steps": 0},
                    {"end_reason": "cancelled: the wake ended", "steps": ABSENT_STEPS - 1},
                    {"end_reason": "timeout", "steps": 0, "tokens_out": 0}):
            with self.subTest(row=row):
                self.assertTrue(mind_absent(row))

    def test_ordinary_wakes_are_never_absent(self) -> None:
        for row in ({"end_reason": "timeout", "steps": 150, "tokens_out": 90000},
                    {"end_reason": "timeout", "steps": ABSENT_STEPS},
                    {"end_reason": "finish", "steps": 2, "tokens_out": 0},
                    {"end_reason": "max_steps", "steps": 1},
                    {"end_reason": "repeated call: list_dir {} gave the same result 8 times in a row", "steps": 1},
                    {"end_reason": "text without a tool call after a reminder", "steps": 2},
                    {"end_reason": "error", "steps": 0}):
            with self.subTest(row=row):
                self.assertFalse(mind_absent(row))

    def test_a_row_with_the_core_measure_is_judged_by_it(self) -> None:
        """Only the core produces unanswered_s (model time the node never answered); the organism cannot."""
        tool_bound = {"end_reason": "timeout", "steps": 1, "wall_s": 3600.0, "unanswered_s": 12.0, "tool_s": 3570.0}
        node_down = {"end_reason": "timeout", "steps": 1, "wall_s": 3600.0, "unanswered_s": 3400.0, "tool_s": 0.0}
        self.assertFalse(mind_absent(tool_bound), "a wake whose time went into a tool call is never absent")
        self.assertTrue(mind_absent(node_down))
        self.assertFalse(mind_absent(node_down | {"unanswered_s": ABSENT_SHARE * 3600.0}), "the larger part, not half")
        self.assertFalse(mind_absent(node_down | {"steps": ABSENT_STEPS}), "it still needs to have got almost nothing done")
        self.assertFalse(mind_absent(node_down | {"end_reason": "finish"}))

    def test_rows_from_older_builds_parse(self) -> None:
        for row in ({}, {"wake": 3, "tokens_out": 0}, {"end_reason": "timeout"}, {"end_reason": None, "steps": "x"},
                    {"end_reason": "timeout", "steps": True}):
            with self.subTest(row=row):
                self.assertFalse(mind_absent(row))


class VoidTests(ExamBookCase):
    """The record the fault already spoiled is repaired by rule at start."""

    def live_record(self) -> int:
        """A world record like the live one: a reserved exam graded with nothing written, in wake 17 whose history
        row is the live one (LIVE_WAKE_17)."""
        every = self.settings.world.reserved_every
        for _ in range(every - 1):
            self.book.open_exam(1)
            self.answer()
            self.book.grade_pending()
        self.book.open_exam(17)
        reserved = [task["family"] for task in self.book.pending()["tasks"]]  # type: ignore[index]
        self.book.grade_pending()
        self.history = [{"wake": 16, "end_reason": "finish", "steps": 40, "tokens_out": 900, "did": "x"}, dict(LIVE_WAKE_17)]
        self.assertEqual(world_status(self.paths, admissible=True)["novelty"], {"meetings": FAMILIES_PER_EXAM, "first_meeting_pass_rate": 0.0})
        self.reserved = reserved
        return every

    def test_a_graded_exam_the_mind_never_answered_is_voided_and_its_families_wait_again(self) -> None:
        exam = self.live_record()
        voided = self.book.void_unanswered(self.history)
        self.assertEqual(voided, [exam])
        status = world_status(self.paths, admissible=True)
        self.assertEqual(status["reserved_met"], [])
        self.assertEqual(status["novelty"], {"meetings": 0, "first_meeting_pass_rate": None})
        self.assertEqual(status["reliability"], {"runs": 0, "pass_rate": None})
        self.assertEqual(self.book.void_unanswered(self.history), [], "idempotent")
        for _ in range(exam - 1):
            self.book.open_exam(18)
            self.answer()
            self.book.grade_pending()
        self.book.open_exam(18)
        self.assertEqual(self.book.pending()["kind"], "reserved")  # type: ignore[index]
        drawn = sorted(task["family"] for task in self.book.pending()["tasks"])  # type: ignore[index]
        self.assertEqual(drawn, sorted(self.reserved), "the families are set again as first meetings")

    def test_an_answered_exam_is_never_voided(self) -> None:
        self.live_record()
        self.history[-1] = self.history[-1] | {"steps": 150}
        self.assertEqual(self.book.void_unanswered(self.history), [])
        self.assertEqual(world_status(self.paths, admissible=True)["novelty"]["meetings"], FAMILIES_PER_EXAM)  # type: ignore[index]

    def test_the_start_repair_writes_one_core_line_to_the_journal(self) -> None:
        runner = make_runner(self, ScriptedClient(), settings_sections={"world": {"reserved_every": 1}})
        org = runner.org
        book = org.exams()
        book.open_exam(17)
        book.grade_pending()
        org.repo.commit_all("wake 17")  # what settle does at the end of every wake
        org.repo.mark_good()
        org.journal.history.append(dict(LIVE_WAKE_17))
        repair_world_record(org)
        repair_world_record(org)
        journal = (org.paths.body / "memory" / "journal.md").read_text(encoding="utf-8").lower()
        self.assertEqual(journal.count("exam 1 "), 1, journal)
        self.assertIn("never counted", journal)
        self.assertEqual(org.repo.changed_paths(), [], "the core's line is committed as last good")


class NoChanceWakeTests(unittest.TestCase):
    def test_a_dead_node_wake_leaves_the_exam_open_and_the_next_wake_sees_it_again(self) -> None:
        runner = make_runner(self, ScriptedClient([tool("write_file", path="self/a.md", content="a"), finish("born")]),
                             settings_sections={"world": {"reserved_every": 100}})
        org = runner.org
        wake_once(org, 1)
        org.dynamics().loops.force_next("EXAM", "test", "owner")
        org.client = SilentClient()
        record = wake_once(org, 2)
        self.assertIn("not graded", record.exam)
        pending = org.exams().pending()
        self.assertIsNotNone(pending)
        org.client = ScriptedClient([finish("looked")])
        wake_once(org, 3)
        context = str(org.client.last_messages[1]["content"])
        self.assertIn(f"Exam {pending['exam']}", context)  # type: ignore[index]
        self.assertIsNone(org.exams().pending(), "graded after a wake the mind answered")


    def test_a_wake_whose_time_went_into_one_long_tool_call_is_graded_and_is_a_tuning_sample(self) -> None:
        """The organism can end a wake by timeout after 1 step itself, with one command that runs out the wake's
        time. That is not a dead node: the exam is graded, and the wake is a sample for self-tuning."""
        runner = make_runner(self, ScriptedClient([tool("write_file", path="self/a.md", content="a"), finish("born")]),
                             settings_sections={"world": {"reserved_every": 100}})
        org = runner.org
        wake_once(org, 1)
        (org.paths.body / "self" / "slow.py").write_text("import time\ntime.sleep(4)\n", encoding="utf-8")
        org.repo.commit_all("a slow script")
        org.repo.mark_good()
        org.settings = fast_settings(org.paths, wake={"wake_interval_s": 0.0, "pause_poll_s": 0.01, "max_steps": 20, "wake_timeout_s": 2.0},
                                     model={"call_deadline_s": 0.5}, world={"reserved_every": 100})
        org.dynamics().loops.force_next("EXAM", "test", "owner")
        org.client = ScriptedClient([tool("run_python", path="self/slow.py", timeout_s=30), finish("late")])
        record = wake_once(org, 2)
        self.assertEqual((record.end_reason, record.steps), ("timeout", 1))
        self.assertGreater(record.tool_s, 3.0)
        self.assertLess(record.unanswered_s, 1.0)
        row = org.journal.history.tail(1)[0]
        self.assertFalse(mind_absent(row))
        self.assertNotIn("not graded", record.exam)
        self.assertIsNone(org.exams().pending(), "graded")


SILENT_WAIT_S = 5.0


class SilentClient:
    """A model node that never answers: each call waits a while, then ends the session as a dead node does (the
    wake's time goes into model calls nobody answered)."""

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> object:
        time.sleep(SILENT_WAIT_S)
        raise ModelNodeSilent("the node did not answer (test)")


class PruneTests(ExamBookCase):
    def test_only_the_last_twenty_exam_folders_are_kept(self) -> None:
        for _ in range(EXAMS_KEPT + 3):
            self.book.open_exam(1)
            self.book.grade_pending()
        kept = sorted(int(path.name.split("_")[1]) for path in (self.paths.body / "world").iterdir())
        self.assertEqual(kept, list(range(4, EXAMS_KEPT + 4)))


LATE_S = 60.0  # a late solution's time is pushed this far past its write, so no clock granularity can put it before the close
OLD_LOG_KEYS = ("exam", "kind", "wake", "holds", "results")  # what state/world.jsonl held per graded exam before F20
BAD_LOG_ROWS = ('[1]', '{"exam": "9"}', '{"exam": 3, "results": "x", "closed_at": 1}',
                '{"exam": 4, "results": [7, {"task_id": "../../x"}], "closed_at": "soon"}',
                '{"exam": 5, "results": [{"task_id": 5}], "closed_at": true}')
LATE_NOTICE = "Closed exam folders written in after grading: "
LATE_SOLUTION = "def solve(x):\n    return x\n"


def write_late(path: Path) -> None:
    """A solution written after its exam closed: its time pushed LATE_S past the write."""
    path.write_text(LATE_SOLUTION, encoding="utf-8")
    later = path.stat().st_mtime + LATE_S
    os.utime(path, (later, later))


class ClosedFolderTests(ExamBookCase):
    """Fault F20: the organism wrote solutions into world/exam_9 after exam 9 was graded and closed, then waited wakes
    30 to 37 for a re-grade that never comes. A closed folder says so, and late work in one is named at wake start."""

    def close_exam(self, wake: int) -> tuple[str, list[Path]]:
        """Open an exam, answer it and grade it: its folder and the path of each task's solution."""
        self.book.open_exam(wake)
        pending = self.book.pending()
        assert pending is not None
        self.answer()
        self.book.grade_pending()
        folder = str(pending["folder"])
        return folder, [self.paths.body / folder / str(task["task_id"]) / "solution.py" for task in pending["tasks"]]  # type: ignore[index, union-attr]

    def as_old_builds_wrote_it(self) -> None:
        """state/world.jsonl as builds before F20 wrote it: each graded exam without its close time."""
        log_file = self.paths.state / exams_module.WORLD_LOG
        rows = [json.loads(line) for line in log_file.read_text(encoding="utf-8").splitlines()]
        log_file.write_text("".join(json.dumps({key: row[key] for key in OLD_LOG_KEYS}) + "\n" for row in rows), encoding="utf-8")

    def test_a_graded_exam_leaves_a_plain_closed_marker_in_its_folder(self) -> None:
        folder, _ = self.close_exam(9)
        marker = (self.paths.body / folder / "CLOSED.md").read_text(encoding="utf-8")
        self.assertIn("Exam 1 was graded at wake 9 and is closed.", marker)
        self.assertIn("Nothing written in this folder is ever graded again.", marker)
        self.assertIn("Each family comes back in a later exam at its current level.", marker)

    def test_a_marker_that_cannot_be_written_is_logged_and_grading_stands(self) -> None:
        real = exams_module.write_inside

        def refuse_marker(body: Path, fence: object, target: Path, data: bytes, append: bool) -> None:
            if target.name == "CLOSED.md":
                raise OSError("the disk is full (test)")
            real(body, fence, target, data, append)  # type: ignore[arg-type]

        self.book.open_exam(1)
        self.answer()
        with mock.patch.object(exams_module, "write_inside", refuse_marker), self.assertLogs("organism.exams", "WARNING") as logged:
            line = self.book.grade_pending()
        self.assertIn("passed", line)
        self.assertIsNone(self.book.pending(), "graded and closed all the same")
        self.assertIn("CLOSED.md", "\n".join(logged.output))

    def test_work_written_in_a_closed_folder_after_it_closed_is_named(self) -> None:
        folder, solutions = self.close_exam(9)
        self.assertEqual(self.book.closed_work_text(), "", "solutions written before the close are never named")
        write_late(solutions[0])
        text = self.book.closed_work_text()
        for words in (f"{LATE_NOTICE}{folder}.", "never graded again", "wasted", "No exam is open now"):
            self.assertIn(words, text)
        self.book.open_exam(10)
        self.assertIn(f"The open exam is in {self.book.pending()['folder']}.", self.book.closed_work_text())  # type: ignore[index]

    def test_a_record_from_before_the_fix_falls_back_to_the_marker_or_is_skipped(self) -> None:
        folder, solutions = self.close_exam(9)
        self.as_old_builds_wrote_it()
        marker = self.paths.body / folder / "CLOSED.md"
        marker.unlink()
        write_late(solutions[0])
        self.assertEqual(self.book.closed_work_text(), "", "no baseline: skipped, never guessed")
        marker.write_text("closed\n", encoding="utf-8")
        self.assertIn(f"{LATE_NOTICE}{folder}.", self.book.closed_work_text(), "the marker's time is the baseline")

    def test_a_bad_record_or_folder_never_raises(self) -> None:
        folder, solutions = self.close_exam(9)
        solutions[0].unlink()
        solutions[0].mkdir()  # a folder where the solution was
        with (self.paths.state / exams_module.WORLD_LOG).open("a", encoding="utf-8") as handle:
            handle.write("\n".join(BAD_LOG_ROWS) + "\n")
        self.assertEqual(self.book.closed_work_text(), "")
        write_late(solutions[1])
        self.assertIn(f"{LATE_NOTICE}{folder}.", self.book.closed_work_text())

    def test_a_folder_swapped_for_a_link_gets_no_marker_and_is_never_read(self) -> None:
        self.book.open_exam(1)
        folder = self.paths.body / str(self.book.pending()["folder"])  # type: ignore[index]
        canary = temp_dir(self) / "canary"
        shutil.copytree(folder, canary)
        remove_tree(folder)
        make_junction(folder, canary)
        with self.assertLogs("organism.exams", "WARNING"):
            self.assertIn("closed", self.book.grade_pending())
        self.assertFalse((canary / "CLOSED.md").exists(), "nothing written through the link")
        write_late(next(path for path in canary.iterdir() if path.is_dir()) / "solution.py")
        self.assertEqual(self.book.closed_work_text(), "", "nothing read through the link")


class ClosedFolderWakeTests(unittest.TestCase):
    def test_the_wake_after_late_work_is_told_plainly_the_folder_is_never_graded(self) -> None:
        runner = make_runner(self, ScriptedClient([tool("write_file", path="self/a.md", content="a"), finish("born")]),
                             settings_sections={"world": {"reserved_every": 100}})
        org = runner.org
        wake_once(org, 1)
        org.dynamics().loops.force_next("EXAM", "test", "owner")
        org.client = ScriptedClient([finish("no answer")])
        wake_once(org, 2)
        closed = org.paths.body / "world" / "exam_1"
        self.assertIn("Exam 1 was graded at wake 2 and is closed.", (closed / "CLOSED.md").read_text(encoding="utf-8"))
        task = next(path.name for path in closed.iterdir() if path.is_dir())
        org.client = ScriptedClient([tool("write_file", path=f"world/exam_1/{task}/solution.py", content=LATE_SOLUTION),
                                     finish("answered exam 1 again")])
        wake_once(org, 3)
        self.assertNotIn(LATE_NOTICE, str(org.client.last_messages[1]["content"]))
        org.dynamics().loops.force_next("EXAM", "test", "owner")
        org.client = ScriptedClient([finish("looked")])
        wake_once(org, 4)
        context = str(org.client.last_messages[1]["content"])
        opened = f"world/exam_{world_status(org.paths, admissible=True)['exams']}"
        for words in (f"{LATE_NOTICE}world/exam_1.", "wasted", f"The open exam is in {opened}."):
            self.assertIn(words, context)


class ExamWakeTests(unittest.TestCase):
    def test_an_exam_wake_opens_grades_and_raises_the_level_without_a_revert(self) -> None:
        runner = make_runner(self, ScriptedClient([tool("write_file", path="self/a.md", content="a"), finish("born")]),
                             settings_sections={"world": {"reserved_every": 100}})
        org = runner.org
        self.assertEqual(wake_once(org, 1).verdict, "KEPT")
        levels = []
        rounds = len(world.families("practice")) // FAMILIES_PER_EXAM + 1  # each family's second exam comes a round later
        for number in range(2, 2 + rounds):
            org.dynamics().loops.force_next("EXAM", "test", "owner")
            org.client = ScriptedClient([lambda messages, tools: self._solve_all(org), finish("solved the exam")])
            record = wake_once(org, number)
            self.assertEqual(record.loop, EXAM, record.reason)
            self.assertNotIn(record.verdict, ("REVERTED", "FAILED"), record.reason)
            self.assertIn("passed", record.exam)
            levels.append((org.finished.world_level_before, org.finished.world_level_after))  # type: ignore[union-attr]
        self.assertTrue(all(after == before + 2 * FAMILIES_PER_EXAM for before, after in levels), "full marks at first sight: +2 each")
        self.assertIn("## Your exam", org.client.last_messages[1]["content"])  # type: ignore[attr-defined]
        vitals = json.loads((org.paths.vitals_log).read_text(encoding="utf-8").splitlines()[-1])
        self.assertIsNotNone(vitals["world_level"])

    @staticmethod
    def _solve_all(org: object) -> object:
        pending = org.exams().pending()  # type: ignore[attr-defined]
        for task in pending["tasks"]:
            (org.paths.body / pending["folder"] / task["task_id"] / "solution.py").write_text(  # type: ignore[attr-defined]
                correct(task["family"], task["level"], task["seed"]), encoding="utf-8")
        return tool("list_dir", path="world")


if __name__ == "__main__":
    unittest.main()
