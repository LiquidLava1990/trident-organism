"""staged_build across exam sittings (state/world.json holds the chain) and the breadth, horizon and autonomy gauges."""

from __future__ import annotations

import dataclasses
import unittest

from test_org_exams import ExamBookCase, correct

from core import world
from core import dashboard_pages
from core.agi_gauges import agi_gauges
from core.exams import STAGED, world_status
from core.vitals import read_state, write_state
from core.world import STAGES, stage_of

WRONG = "def solve(x):\n    return []\n"


class ChainCase(ExamBookCase):
    def setUp(self) -> None:
        super().setUp()
        self.settings = dataclasses.replace(self.settings, world=dataclasses.replace(self.settings.world, reserved_every=2))
        met = {name: {"met_exam": 1, "first_passed": True} for name in world.families("reserved") if name != STAGED}
        write_state(self.paths.state / "world.json", {"reserved": met, "exams": 1})

    def staged_task(self) -> dict[str, object]:
        return next(task for task in self.book.pending()["tasks"] if task["family"] == STAGED)  # type: ignore[index, union-attr]

    def sit(self, wake: int, writer: object = correct) -> dict[str, object]:
        self.book.open_exam(wake)
        task = self.staged_task()
        self.answer(writer)
        self.book.grade_pending()
        return task


class ChainTests(ChainCase):
    def test_three_sittings_finish_a_chain_and_raise_the_level(self) -> None:
        tasks = [self.sit(wake) for wake in (10, 12, 15)]
        self.assertEqual([stage_of(int(task["seed"])) for task in tasks], [1, 2, 3])  # type: ignore[call-overload]
        self.assertEqual(len({int(task["seed"]) // STAGES for task in tasks}), 1)  # type: ignore[call-overload]
        staged = world_status(self.paths)["staged"]
        self.assertEqual((staged["level"], staged["part"], staged["best_wakes"]), (2, None, 6))  # type: ignore[index]

    def test_a_later_part_starts_from_the_previous_solution(self) -> None:
        first = self.sit(10)
        self.book.open_exam(11)
        second = self.staged_task()
        folder = self.paths.body / str(self.book.pending()["folder"]) / str(second["task_id"])  # type: ignore[index]
        previous = self.paths.body / "world" / "exam_2" / str(first["task_id"]) / "solution.py"
        self.assertEqual((folder / "previous_solution.py").read_text(encoding="utf-8"), previous.read_text(encoding="utf-8"))

    def test_a_failed_part_breaks_the_chain(self) -> None:
        self.sit(10)
        self.sit(11, WRONG)
        staged = read_state(self.paths.state / "world.json")["staged"]
        self.assertIsNone(staged["chain"])
        self.assertEqual((staged["level"], staged["best_wakes"]), (1, 0))


class GaugeTests(unittest.TestCase):
    def test_breadth_counts_families_at_level_six_or_more(self) -> None:
        gauges = agi_gauges({"codec": {"level": 6}, "stack_lang": {"level": 5}, "graph_search": {"level": 9}}, {"best_wakes": 4})
        self.assertEqual(gauges["breadth"], {"levels": {"codec": 6, "stack_lang": 5, "graph_search": 9}, "at_level_six": 2})
        self.assertEqual(gauges["horizon"]["staged_wakes"], 4)

    def test_horizon_and_autonomy_say_when_they_are_not_measured(self) -> None:
        gauges = agi_gauges({}, {})
        self.assertIsNone(gauges["horizon"]["staged_wakes"])
        self.assertFalse(gauges["autonomy"]["measured"])
        self.assertIn("thread", gauges["autonomy"]["note"])

    def test_the_world_panel_carries_the_three_gauges_in_its_status_and_page(self) -> None:
        for key in ("breadth", "horizon", "autonomy"):
            self.assertIn(key, agi_gauges({}, {}))
        page = "".join(str(value) for value in vars(dashboard_pages).values() if isinstance(value, str))
        for name in ("breadthSentence", "horizonSentence", "Autonomy: "):
            self.assertIn(name, page)


if __name__ == "__main__":
    unittest.main()
