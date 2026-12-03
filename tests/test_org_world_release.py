"""P-57 step 14 (F2): a reserved family met at a novelty sitting is released into practice at level 1, where it
climbs and pays like any practice family; staged_build keeps its own chain. A voided meeting takes back a release
the family never practised."""

from __future__ import annotations

import dataclasses

from test_org_exams import LIVE_WAKE_17, ExamBookCase, correct

from core import world
from core.exam_staged import STAGED
from core.exams import WORLD_STATE, world_status
from core.vitals import read_state, write_state
from core.world_saturation import practice_names, saturated


class ReleaseTests(ExamBookCase):
    def setUp(self) -> None:
        super().setUp()
        self.settings = dataclasses.replace(self.settings, world=dataclasses.replace(self.settings.world, reserved_every=2))

    def meet(self, wake: int, answered: bool = True) -> list[str]:
        """One practice exam then one novelty sitting; the families met there (staged_build aside)."""
        self.book.open_exam(wake)
        self.answer()
        self.book.grade_pending()
        self.book.open_exam(wake + 1)
        met = [str(task["family"]) for task in self.book.pending()["tasks"] if task["family"] != STAGED]  # type: ignore[index, union-attr]
        if answered:
            self.answer(correct)
        self.book.grade_pending()
        return met

    def test_a_met_reserved_family_joins_practice_at_level_one_and_is_drawn_there(self) -> None:
        met = self.meet(1)
        self.assertTrue(met)
        levels = self.book.levels()
        self.assertEqual({name: levels.get(name) for name in met}, dict.fromkeys(met, 1))
        self.assertNotIn(STAGED, levels, "staged_build keeps its own chain")
        status = world_status(self.paths, admissible=True)
        self.assertTrue(set(met) <= set(status["families"]))  # type: ignore[arg-type]
        self.assertTrue(set(met) <= set(status["breadth"]["levels"]))  # type: ignore[index]
        self.book.open_exam(3)
        pending = self.book.pending()
        self.assertEqual(pending["kind"], "practice")  # type: ignore[index]
        self.assertTrue(set(task["family"] for task in pending["tasks"]) & set(met), pending)  # type: ignore[index, union-attr]

    def test_a_released_family_leaves_the_novelty_draw(self) -> None:
        met = self.meet(1)
        self.book.open_exam(3)
        self.answer()
        self.book.grade_pending()
        self.book.open_exam(4)
        drawn = {str(task["family"]) for task in self.book.pending()["tasks"]}  # type: ignore[index, union-attr]
        self.assertFalse(drawn & set(met), drawn)

    def test_a_voided_meeting_takes_back_a_release_never_practised(self) -> None:
        met = self.meet(16, answered=False)
        voided = self.book.void_unanswered([{"wake": 16, "end_reason": "finish", "steps": 40, "tokens_out": 900, "did": "x"},
                                            dict(LIVE_WAKE_17)])
        self.assertEqual(len(voided), 1)
        self.assertFalse(set(met) & set(self.book.levels()), "the family waits to be met again")

    def test_a_state_from_before_release_is_migrated_once_with_a_log_line(self) -> None:
        family = world.families("reserved")[0] if world.families("reserved")[0] != STAGED else world.families("reserved")[1]
        write_state(self.paths.state / WORLD_STATE, {"exams": 4, "reserved": {family: {"met_exam": 4, "first_passed": True}}})
        with self.assertLogs("organism.exams", level="INFO") as logged:
            self.assertEqual(self.book.levels()[family], 1)
        self.assertTrue(any(family in line and "released" in line for line in logged.output), logged.output)
        self.assertIn(family, read_state(self.paths.state / WORLD_STATE)["released"])  # type: ignore[operator]


class SaturationTests(ExamBookCase):
    def test_a_released_family_below_its_top_keeps_the_world_unsaturated(self) -> None:
        reserved = [name for name in world.families("reserved") if name != STAGED]
        tops = {name: world.family_def(name).top_level for name in world.families("practice")}
        full = {name: {"level": top, "share_level": top, "best_share": 1.0} for name, top in tops.items()}
        met = {name: {"met_exam": 1, "first_passed": True} for name in world.families("reserved")}
        staged = {"level": world.family_def(STAGED).top_level}
        data = {"families": full, "reserved": met, "staged": staged, "released": reserved}
        self.assertFalse(saturated(data), "met families now climb in practice and can still pay")
        released = {name: {"level": world.family_def(name).top_level, "share_level": world.family_def(name).top_level,
                           "best_share": 1.0} for name in reserved}
        self.assertTrue(saturated(data | {"families": full | released}))
        self.assertEqual(set(practice_names(data)), set(tops) | set(reserved))
