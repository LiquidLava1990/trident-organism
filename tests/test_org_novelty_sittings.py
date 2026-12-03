"""P-57 step 16: novelty sittings behind world.novelty_supply. "reserved" (V1) draws reserved families only; "dialects"
(V2) sets never-met families first, then dialect items (core.world.dialects) of practice families, each signature
issued once, paid by its share at the one meeting, given back by a voided sitting."""

from __future__ import annotations

import dataclasses
from pathlib import Path
from unittest import mock

from test_org_exams import LIVE_WAKE_17, ExamBookCase
from test_org_saturation import saturated_world

from core import novelty, world
from core.exam_staged import STAGED
from core.exams import WORLD_STATE, world_status
from core.outcome import NOVELTY_CREDIT
from core.settings import NOVELTY_DIALECTS, NOVELTY_RESERVED
from core.vitals import read_state, write_state
from core.world_saturation import world_saturated

PROJECT = Path(__file__).resolve().parent.parent
DIALECT_SOLVER = """import sys
sys.path.insert(0, {root!r})
from core import world
from core.world import dialects
_DEFINITION = world.family_def({family!r})
_SPEC = dialects.office_spec({family!r}, {level}, {seed}, frozenset({dropped!r}), {revision})


def solve(x):
    return _DEFINITION.reference(_SPEC, x)
"""


class NoveltyCase(ExamBookCase):
    def setUp(self) -> None:
        super().setUp()
        self.supply(NOVELTY_DIALECTS)

    def supply(self, mode: str) -> None:
        world_options = dataclasses.replace(self.settings.world, reserved_every=2, novelty_supply=mode)
        self.settings = dataclasses.replace(self.settings, world=world_options)

    def all_met(self) -> None:
        """Every reserved family met and released, one exam sat: the next exam is a novelty sitting."""
        reserved = world.families("reserved")
        met = {name: {"met_exam": 1, "first_passed": True} for name in reserved}
        write_state(self.paths.state / WORLD_STATE, {"exams": 1, "reserved": met, "released": [n for n in reserved if n != STAGED]})

    def tasks(self) -> list[dict[str, object]]:
        return list(self.book.pending()["tasks"])  # type: ignore[index, arg-type]

    def answer_dialects(self) -> None:
        pending = self.book.pending()
        assert pending is not None
        for task in self.tasks():
            if task.get("dialect"):
                folder = self.paths.body / str(pending["folder"]) / str(task["task_id"])
                source = DIALECT_SOLVER.format(root=str(PROJECT), family=task["family"], level=task["level"], seed=task["seed"],
                                               dropped=sorted(task["dialect"]), revision=task.get("revision", 0))  # type: ignore[arg-type]
                (folder / "solution.py").write_text(source, encoding="utf-8")


class SupplyModeTests(NoveltyCase):
    def test_v1_keeps_the_reserved_draw(self) -> None:
        self.supply(NOVELTY_RESERVED)
        self.all_met()
        self.book.open_exam(2)
        self.assertEqual(self.book.pending()["kind"], "reserved")  # type: ignore[index]
        self.assertEqual([task["family"] for task in self.tasks()], [STAGED])
        self.assertFalse(any("dialect" in task for task in self.tasks()))

    def test_never_met_families_come_before_dialects(self) -> None:
        write_state(self.paths.state / WORLD_STATE, {"exams": 1})
        self.book.open_exam(2)
        self.assertFalse(any(task.get("dialect") for task in self.tasks()), self.tasks())

    def test_v2_issues_unmet_dialect_items_of_practice_families_once(self) -> None:
        self.all_met()
        text = self.book.open_exam(2)
        pending = self.book.pending()
        dialect = [task for task in self.tasks() if task.get("dialect")]
        self.assertEqual(len(dialect), 2, self.tasks())
        self.assertEqual(len({task["family"] for task in dialect}), 2, "one item per family per sitting")
        folder = self.paths.body / str(pending["folder"]) / str(dialect[0]["task_id"])  # type: ignore[index]
        self.assertIn("## This office's dialect", (folder / "TASK.md").read_text(encoding="utf-8"))
        seen = read_state(self.paths.state / WORLD_STATE)["novelty_seen"]
        self.assertEqual(len(seen), 2)  # type: ignore[arg-type]
        self.assertIn(f"{dialect[0]['family']} dialect", text)

    def test_v2_pays_a_first_meeting_once_and_never_sets_it_again(self) -> None:
        self.all_met()
        self.book.open_exam(2)
        issued = {(task["family"], tuple(task["dialect"])) for task in self.tasks() if task.get("dialect")}  # type: ignore[arg-type]
        levels = self.book.levels()
        self.answer_dialects()
        self.book.grade_pending()
        gains = [gain for gain in self.book.take_gains() if gain.credit_key == NOVELTY_CREDIT and gain.family != STAGED]
        self.assertEqual(sorted(gain.novel_share for gain in gains), [1.0, 1.0])
        self.assertTrue(all(gain.share_change == 0.0 and gain.levels_risen == 0 for gain in gains))
        self.assertEqual(self.book.levels(), levels, "a dialect moves no practice level")
        status = world_status(self.paths, admissible=True)
        self.assertEqual(status["dialects"]["meetings"], 2)  # type: ignore[index]
        self.assertEqual(status["dialects"]["first_meeting_pass_rate"], 1.0)  # type: ignore[index]
        for wake in (3, 4):
            self.book.open_exam(wake)
            again = {(task["family"], tuple(task["dialect"])) for task in self.tasks() if task.get("dialect")}  # type: ignore[arg-type]
            self.assertFalse(again & issued)
            self.book.grade_pending()

    def test_an_empty_pool_gives_a_practice_exam_with_one_plain_line(self) -> None:
        self.all_met()
        with mock.patch.object(novelty, "pick", return_value=[]), mock.patch("core.exam_release.unreleased", return_value=[]):
            text = self.book.open_exam(2)
        self.assertEqual(self.book.pending()["kind"], "practice")  # type: ignore[index]
        self.assertIn(novelty.EMPTY_POOL_TEXT, text)

    def test_a_voided_sitting_gives_its_signatures_back(self) -> None:
        self.all_met()
        self.book.open_exam(17)
        self.book.grade_pending()
        self.assertEqual(len(read_state(self.paths.state / WORLD_STATE)["novelty_seen"]), 2)  # type: ignore[arg-type]
        self.assertEqual(world_status(self.paths, admissible=True)["dialects"]["meetings"], 2)  # type: ignore[index]
        history = [{"wake": 16, "end_reason": "finish", "steps": 40, "tokens_out": 900, "did": "x"}, dict(LIVE_WAKE_17)]
        self.assertEqual(len(self.book.void_unanswered(history)), 1)
        self.assertEqual(read_state(self.paths.state / WORLD_STATE)["novelty_seen"], {}, "the voided sitting's items wait again")
        self.assertEqual(world_status(self.paths, admissible=True)["dialects"]["meetings"], 0)  # type: ignore[index]


class AdmissibleFlagTests(NoveltyCase):
    def test_world_admissible_dialects_sets_p59_items_and_off_sets_p57_ones(self) -> None:
        """P-59: the owner flag reaches the sitting; on (the default) every dialect item set carries revision 1."""
        self.assertTrue(self.settings.world.admissible_dialects)
        for wake, flag, revision in ((2, True, 1), (4, False, None)):
            world_options = dataclasses.replace(self.settings.world, admissible_dialects=flag)
            self.settings = dataclasses.replace(self.settings, world=world_options)
            self.all_met()  # a fresh record each time: its next exam is a novelty sitting
            self.book.open_exam(wake)
            dialect = [task for task in self.tasks() if task.get("dialect")]
            self.assertTrue(dialect, self.tasks())
            self.assertEqual({task.get("revision") for task in dialect}, {revision})
            self.book.grade_pending()


class SupplyTests(NoveltyCase):
    def test_supply_left_falls_by_one_per_item_set_or_refused(self) -> None:
        self.all_met()
        data = self.book_state()
        left = novelty.supply_left(data, admissible=True)
        self.assertGreater(left, 20)
        self.book.open_exam(2)
        after = self.book_state()
        gone = len(after[novelty.NOVELTY_SEEN]) + len(after.get(novelty.NOVELTY_UNUSABLE, []))  # type: ignore[arg-type]
        self.assertEqual(novelty.supply_left(after, admissible=True), left - gone)
        self.assertEqual(world_status(self.paths, admissible=True)["dialects"]["supply_left"], left - gone)  # type: ignore[index]

    def book_state(self) -> dict[str, object]:
        self.book.levels()  # the load releases met families and writes it
        return read_state(self.paths.state / WORLD_STATE)

    def test_a_world_with_dialects_left_is_not_saturated_under_v2(self) -> None:
        spent_but_dialects = {key: value for key, value in saturated_world().items() if key != novelty.NOVELTY_SEEN}
        write_state(self.paths.state / WORLD_STATE, spent_but_dialects)
        self.assertFalse(world_saturated(self.paths.state, self.settings))
        self.supply(NOVELTY_RESERVED)
        self.assertTrue(world_saturated(self.paths.state, self.settings))
