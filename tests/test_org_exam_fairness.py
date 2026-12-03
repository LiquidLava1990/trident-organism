"""P-57 review: exam pay counts only cases passed above what one constant answer passes, a dialect item is graded on
the nonces admission proved, a release into practice is never a World level rise, and a dialect signature is retired
only when several seeds are refused, tried in a seeded order."""

from __future__ import annotations

import random
import unittest
from unittest import mock

from org_dynamics_helpers import outcome
from test_org_exams import ExamBookCase

from core import exams as exams_module
from core import novelty, world
from core.alarms import flat_measure
from core.exam_dialects import record_dialect
from core.exams import RELIABILITY_RUNS, WORLD_STATE, ExamTask, Graded
from core.loops import gain
from core.vitals import write_state
from core.world import dialects

FAMILY = "planning"


def released() -> dict[str, object]:
    """A World record with every reserved family released into practice, so each one with rules has dialects."""
    return {"released": [name for name in world.families("reserved") if name != "staged_build"]}


class ConstantPayTests(ExamBookCase):
    def test_a_dialect_meeting_pays_only_above_the_constant_baseline(self) -> None:
        data: dict[str, object] = {"reliability": {"runs": 0, "passes": 0}}
        task = ExamTask(FAMILY, 6, 1, "t", ("negative",), 2)
        _, constant = record_dialect(data, 3, task, [Graded(False, 5, 15, 5)])
        _, half = record_dialect(data, 4, task, [Graded(False, 10, 15, 5)])
        self.assertEqual((constant.novel_share, half.novel_share), (0.0, 0.5))

    def test_a_constant_answer_earns_no_practice_rise_and_skill_above_it_does(self) -> None:
        data: dict[str, object] = {"families": {"stack_lang": {"level": 30, "streak": 0, "last_exam": -1, "attempts": 0,
                                                               "cases_passed": 0, "cases_total": 0}}}
        task = ExamTask("stack_lang", 30, 1, "t")
        paid = [self.book._record_practice(data, exam, task, [Graded(False, 4, 10, 4)])[1].share_change for exam in range(4)]
        self.assertEqual(paid, [0.0] * 4, "a constant error answer on 4 of 10 cases is paid nothing, ever")
        _, better = self.book._record_practice(data, 5, task, [Graded(False, 10, 10, 4)])
        self.assertGreater(better.share_change, 0.0)

    def test_a_verdicts_baseline_reaches_the_graded_run(self) -> None:
        solution = self.paths.body / "world" / "exam_1" / "t" / "solution.py"
        solution.parent.mkdir(parents=True)
        solution.write_text("def solve(x):\n    return 0\n", encoding="utf-8")
        verdict = world.WorldVerdict(False, 10, 4, "", 4)
        run = self.book._verify_once(world.generate("codec", 1, 1), solution, lambda run_cases, nonce: verdict, 9)
        self.assertEqual(run, Graded(False, 4, 10, 4))


class GradedNonceTests(ExamBookCase):
    def test_a_picked_item_is_admitted_on_the_nonces_it_carries(self) -> None:
        with mock.patch.object(dialects, "admission_problem", return_value=None) as admit:
            items = novelty.pick(released(), 2, random.Random(3), set(), 2, admissible=False)
        self.assertEqual(len(items), 2)
        for item, call in zip(items, admit.call_args_list, strict=True):
            self.assertEqual(len(item.nonces), RELIABILITY_RUNS)
            self.assertEqual(call.args, (item.family, item.level, item.dropped, item.seed, item.k))
            self.assertEqual(call.kwargs, {"nonces": item.nonces})

    def test_an_exam_task_keeps_its_nonces(self) -> None:
        task = ExamTask(FAMILY, 6, 1, "t", ("negative",), 2, (5, 6, 7))
        self.assertEqual(ExamTask.from_dict(task.as_dict()), task)
        self.assertEqual(ExamTask.from_dict({"family": FAMILY, "level": 6, "seed": 1, "task_id": "t"}).nonces, ())

    def test_grading_uses_the_stored_nonces_with_or_without_a_solution(self) -> None:
        task = ExamTask(FAMILY, 6, 1, "t", ("negative",), 2, (5, 6, 7))
        used: list[int] = []

        def grade(run_cases: object, nonce: int) -> world.WorldVerdict:
            used.append(nonce)
            return world.WorldVerdict(False, 10, 0, "", 0)

        pending = {"kind": "reserved", "folder": "world/exam_1"}
        with mock.patch.object(exams_module, "generated", return_value=world.generate("codec", 1, 1)), \
                mock.patch.object(exams_module, "grader", return_value=grade):
            self.book._verify_task(pending, task)
            solution = self.paths.body / "world" / "exam_1" / "t" / "solution.py"
            solution.parent.mkdir(parents=True)
            solution.write_text("def solve(x):\n    return 0\n", encoding="utf-8")
            with mock.patch.object(self.book, "_run_cases", return_value=[]):
                self.book._verify_task(pending, task)
        self.assertEqual(used, [5, 6, 7, 5, 6, 7])


class ReleaseIsNoRiseTests(ExamBookCase):
    def test_a_release_moves_neither_reader_of_the_world_level(self) -> None:
        before = self.level_total_with({})
        newcomer = next(name for name in world.families("reserved") if name != "staged_build")
        after = self.level_total_with({newcomer: {"met_exam": 1, "first_passed": True}})
        self.assertEqual(self.book.levels()[newcomer], 1)
        self.assertEqual(after, before, "a family released at level 1 adds nothing to the world_level vital")
        self.assertEqual(gain(outcome(2, "exam", world_level_before=before, world_level_after=after)), 0.0)
        history = [{"wake": wake, "verdict": "NEUTRAL"} for wake in (1, 2)]
        self.assertIsNotNone(flat_measure(history, [{"world_level": before}, {"world_level": after}], 2))

    def test_a_released_family_rising_is_a_level_rise(self) -> None:
        newcomer = next(name for name in world.families("reserved") if name != "staged_build")
        met = {newcomer: {"met_exam": 1, "first_passed": True}}
        before = self.level_total_with(met)
        after = self.level_total_with(met, {newcomer: 2})
        self.assertEqual(after, before + 1)

    def level_total_with(self, met: dict[str, object], raised: dict[str, int] | None = None) -> int:
        rows = {name: {"level": 3, "streak": 0, "last_exam": 1, "attempts": 1, "cases_passed": 0, "cases_total": 0}
                for name in world.families("practice")}
        for name, level in (raised or {}).items():
            rows[name] = rows.get(name, {"streak": 0, "last_exam": 1, "attempts": 1, "cases_passed": 0, "cases_total": 0}) | {"level": level}
        write_state(self.paths.state / WORLD_STATE, {"exams": 1, "families": rows, "reserved": met})
        total = self.book.level_total()
        assert total is not None
        return total


class SeedRetryTests(unittest.TestCase):
    def test_a_seed_dependent_refusal_tries_other_seeds_before_retiring(self) -> None:
        refusals = iter(["only 3 of 16 hidden inputs tell it (nonce 1)", "one constant answer passes 9 of 16", None])
        data = released()
        with mock.patch.object(dialects, "admission_problem", side_effect=lambda *args, **options: next(refusals)) as admit:
            items = novelty.pick(data, 1, random.Random(5), set(), 2, admissible=False)
        self.assertEqual(len(items), 1)
        self.assertEqual(data.get(novelty.NOVELTY_UNUSABLE, []), [], "a signature one seed fails is not retired")
        tried = [call.args for call in admit.call_args_list]
        self.assertEqual(len({args[:3] for args in tried}), 1, "one signature")
        self.assertEqual(len({args[3] for args in tried}), 3, "three seeds")

    def test_a_signature_every_seed_refuses_is_retired(self) -> None:
        data = released()
        with mock.patch.object(dialects, "admission_problem", return_value="refused") as admit:
            novelty.pick(data, 1, random.Random(5), set(), 2, admissible=False)
        retired = data[novelty.NOVELTY_UNUSABLE]
        self.assertEqual(admit.call_count, novelty.ADMISSIONS_PER_SITTING)
        self.assertEqual(len(retired), novelty.ADMISSIONS_PER_SITTING // novelty.SEED_TRIES)  # type: ignore[arg-type]

    def test_signatures_of_one_size_are_tried_in_a_seeded_order(self) -> None:
        firsts = set()
        for seed in range(12):
            with mock.patch.object(dialects, "admission_problem", return_value=None):
                (item,) = novelty.pick(released(), 1, random.Random(seed), set(), 2, admissible=False)
            self.assertEqual(len(item.dropped), 1, "smallest ignored set first")
            firsts.add((item.family, item.dropped))
        self.assertGreater(len(firsts), 1)


if __name__ == "__main__":
    unittest.main()
