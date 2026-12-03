"""P-57 re-review: a family row from before baselines starts a fresh above-baseline pay mark, a dialect record from
before stored nonces never grades on known nonces, graded nonces never come from the exam's shared rng,
a sitting's admissions are bounded in time and never retry a refusal no seed can change, and every reader of the
level total agrees."""

from __future__ import annotations

import random
import unittest
from types import SimpleNamespace
from unittest import mock

from test_org_exam_fairness import released
from test_org_exams import ExamBookCase

from core import novelty, world
from core.exams import WORLD_STATE, ExamTask, Graded, world_status, world_text
from core.vitals import write_state
from core.world import dialects

OLD_ROW = {"level": 4, "streak": 0, "last_exam": 3, "attempts": 2, "cases_passed": 12, "cases_total": 20,
           "best_rate": 0.6, "rate_level": 4}


class OldRecordTests(ExamBookCase):
    def test_an_old_family_row_starts_a_fresh_mark_above_the_baseline(self) -> None:
        data: dict[str, object] = {"families": {"codec": dict(OLD_ROW)}}
        task = ExamTask("codec", 4, 1, "t")
        _, first = self.book._record_practice(data, 4, task, [Graded(False, 7, 10, 3)])
        row = data["families"]["codec"]  # type: ignore[index]
        self.assertEqual((row["rate_passed"], row["rate_total"]), (4, 7), "the plain counts are not mixed in")
        self.assertEqual(first.share_change, 0.0, "the first exam after the change sets the mark")
        _, better = self.book._record_practice(data, 5, task, [Graded(False, 10, 10, 3)])
        self.assertAlmostEqual(better.share_change, 11 / 14 - 4 / 7, places=2)

    def test_a_dialect_record_without_nonces_never_grades_on_known_nonces(self) -> None:
        """Fixed public nonces would let a solver precompute the hidden cases; a record without stored ones (none was
        ever deployed) is graded on fresh secret nonces like any task."""
        raw = {"family": "planning", "level": 6, "seed": 1, "task_id": "t", "dialect": ["negative"], "k": 2}
        task = ExamTask.from_dict(raw)
        drawn = [task.nonce(run) for run in range(3)]
        self.assertFalse(set(drawn) & set(dialects.CHECKED_NONCES), drawn)
        self.assertNotEqual(drawn, [task.nonce(run) for run in range(3)], "each grading draws fresh")

    def test_a_logged_run_without_a_baseline_voids_cleanly(self) -> None:
        data: dict[str, object] = {"families": {"codec": dict(OLD_ROW) | {"rate_passed": 3, "rate_total": 9}}}
        entry = {"exam": 7, "kind": "practice", "results": [{"family": "codec", "level": 4, "runs": [
            {"passed": False, "cases_passed": 0, "cases_total": 9}]}]}
        self.book._void_practice(data, entry, [])
        self.assertEqual(data["families"]["codec"]["rate_total"], 0)  # type: ignore[index]


class NonceSourceTests(unittest.TestCase):
    def test_graded_nonces_do_not_come_from_the_exam_rng(self) -> None:
        with mock.patch.object(dialects, "admission_problem", return_value=None):
            first = novelty.pick(released(), 1, random.Random(9), set(), 2, admissible=False)[0]
            second = novelty.pick(released(), 1, random.Random(9), set(), 2, admissible=False)[0]
        self.assertEqual((first.family, first.dropped, first.seed), (second.family, second.dropped, second.seed))
        self.assertNotEqual(first.nonces, second.nonces)


class SittingBoundTests(unittest.TestCase):
    def test_a_refusal_with_no_telling_input_is_retired_without_other_seeds(self) -> None:
        data = released()
        refusal = f"{dialects.NO_TELLING_INPUT} ignoring cap from the manual (nonce 4)"
        with mock.patch.object(dialects, "admission_problem", side_effect=[refusal, None]) as admit:
            items = novelty.pick(data, 1, random.Random(5), set(), 2, admissible=False)
        self.assertEqual(admit.call_count, 2, "one call retires it, the next signature is admitted")
        self.assertEqual(len(data[novelty.NOVELTY_UNUSABLE]), 1)  # type: ignore[arg-type]
        self.assertEqual(len(items), 1)

    def test_a_sitting_stops_admitting_at_its_time_cap(self) -> None:
        clock = iter([0.0, 10.0, novelty.SITTING_SECONDS + 1.0] + [novelty.SITTING_SECONDS + 2.0] * 50)
        with mock.patch.object(dialects, "admission_problem", return_value="refused") as admit, \
                mock.patch.object(novelty, "time", SimpleNamespace(monotonic=lambda: next(clock))):
            items = novelty.pick(released(), 2, random.Random(5), set(), 2, admissible=False)
        self.assertEqual(items, [])
        self.assertLess(admit.call_count, 3)


class LevelTotalTests(ExamBookCase):
    def test_every_reader_of_the_level_total_agrees_with_a_released_family(self) -> None:
        newcomer = next(name for name in world.families("reserved") if name != "staged_build")
        rows = {name: {"level": 3, "streak": 0, "last_exam": 1, "attempts": 1, "cases_passed": 0, "cases_total": 0}
                for name in world.families("practice")}
        write_state(self.paths.state / WORLD_STATE, {"exams": 1, "families": rows,
                                                     "reserved": {newcomer: {"met_exam": 1, "first_passed": True}}})
        total = self.book.level_total()
        self.assertEqual(world_status(self.paths, admissible=True)["level_total"], total)
        self.assertIn(f"level total {total}", world_text(self.paths, admissible=True))

    def test_only_reserved_families_never_met_are_held_back(self) -> None:
        """The dashboard says how many reserved families still wait for a first meeting: a met one waits no more."""
        reserved = world.families("reserved")
        write_state(self.paths.state / WORLD_STATE, {"exams": 1, "families": {},
                                                     "reserved": {reserved[0]: {"met_exam": 1, "first_passed": True}}})
        self.assertEqual(world_status(self.paths, admissible=True)["reserved_waiting"], len(reserved) - 1)


if __name__ == "__main__":
    unittest.main()
