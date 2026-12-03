"""A saturated World (P-56): when no exam can pay any more, the flat alarm stays shut, no stone restart fires, and the
alarm text says plainly that the measure ran out, not the organism."""

from __future__ import annotations

import unittest
from unittest import mock

from test_org_driver_fakes import DriverClient, books_for, fake_settings, make_org, project, write_history

from core import world
from core.alarms import DRIVER_FLAT, FLAT, SATURATED, alarms_text, evaluate, open_alarms
from core.driver import Steering
from core.exam_staged import STAGED
from core.novelty import every_signature, signature_key
from core.settings import REWARD_CHECKS
from core.speed import SpeedMeter, speed_log
from core.vitals import write_state
from core.world_saturation import WORLD_STATE, saturated

SATURATED_WORDS = "the World is saturated"


def top(name: str) -> int:
    return world.family_def(name).top_level


def saturated_world() -> dict[str, object]:
    """Every practice family, the reserved ones released into practice once met included (P-57 F2), at its top with
    full marks there, every reserved family met, staged_build at its top, and every dialect item set (P-57 Part 3)."""
    released = [name for name in world.families("reserved") if name != STAGED]
    families = {name: {"level": top(name), "streak": 3, "last_exam": 40, "attempts": 3, "cases_passed": 90, "cases_total": 90,
                       "last_share": 1.0, "best_share": 1.0, "share_level": top(name)} for name in [*world.families("practice"), *released]}
    met = {name: {"met_exam": 5, "first_passed": False} for name in world.families("reserved")}
    data = {"exams": 60, "families": families, "reserved": met, "released": released,
            "staged": {"level": top(STAGED), "chain": None, "best_wakes": 4}}
    return data | {"novelty_seen": {signature_key(family, dropped): 60 for admissible in (False, True)
                                   for family, _, dropped in every_signature(data, admissible=admissible)}}


def first_practice_row(data: dict[str, object]) -> dict[str, object]:
    return next(iter(data["families"].values()))  # type: ignore[union-attr]


def one_below_top(data: dict[str, object]) -> None:
    row = first_practice_row(data)
    row.update(level=int(row["level"]) - 1, share_level=int(row["level"]) - 1)  # type: ignore[call-overload]


def short_of_full_marks(data: dict[str, object]) -> None:
    first_practice_row(data)["best_share"] = 0.9


def full_marks_at_an_older_level(data: dict[str, object]) -> None:
    row = first_practice_row(data)
    row["share_level"] = int(row["level"]) - 1  # type: ignore[call-overload]


def a_reserved_family_unmet(data: dict[str, object]) -> None:
    data["reserved"].pop(world.families("reserved")[0])  # type: ignore[union-attr]


def staged_below_top(data: dict[str, object]) -> None:
    data["staged"]["level"] = top(STAGED) - 1  # type: ignore[index]


def a_family_never_examined(data: dict[str, object]) -> None:
    data["families"].pop(world.families("practice")[0])  # type: ignore[union-attr]


class PredicateTests(unittest.TestCase):
    def test_nothing_left_to_pay_is_saturated(self) -> None:
        self.assertTrue(saturated(saturated_world()))

    def test_anything_left_to_pay_is_not_saturated(self) -> None:
        for change in (one_below_top, short_of_full_marks, full_marks_at_an_older_level, a_reserved_family_unmet,
                       staged_below_top, a_family_never_examined):
            data = saturated_world()
            change(data)
            with self.subTest(change=change.__name__):
                self.assertFalse(saturated(data))

    def test_an_empty_or_broken_record_is_not_saturated(self) -> None:
        for data in ({}, {"families": [], "reserved": None, "staged": "x"}):
            with self.subTest(data=data):
                self.assertFalse(saturated(data))


class AlarmTests(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = project(self)
        self.paths.state.mkdir(parents=True)
        self.settings = fake_settings(self.paths, alarm_flat_wakes=10)
        write_history(self.paths, [{"wake": wake, "verdict": "KEPT", "label": "", "score_after": "1/2"} for wake in range(1, 11)])

    def names(self) -> list[str]:
        return [str(entry["name"]) for entry in open_alarms(self.paths)]

    def test_a_saturated_world_opens_no_flat_alarm_and_says_why(self) -> None:
        write_state(self.paths.state / WORLD_STATE, saturated_world())
        opened = evaluate(self.paths, self.settings, 10)
        self.assertNotIn(FLAT, opened)
        self.assertIn(SATURATED, opened)
        self.assertIn(SATURATED_WORDS, alarms_text(self.paths))
        self.assertIn("not the organism", alarms_text(self.paths))

    def test_the_flat_alarm_returns_when_the_world_can_pay_again(self) -> None:
        write_state(self.paths.state / WORLD_STATE, saturated_world())
        evaluate(self.paths, self.settings, 10)
        data = saturated_world()
        a_reserved_family_unmet(data)
        write_state(self.paths.state / WORLD_STATE, data)
        self.assertEqual(evaluate(self.paths, self.settings, 11), [FLAT])
        self.assertNotIn(SATURATED, self.names())

    def test_under_the_checks_reward_the_world_never_excuses_a_flat_run(self) -> None:
        write_state(self.paths.state / WORLD_STATE, saturated_world())
        opened = evaluate(self.paths, fake_settings(self.paths, alarm_flat_wakes=10, reward=REWARD_CHECKS), 10)
        self.assertIn(FLAT, opened)
        self.assertNotIn(SATURATED, opened)


class FakeStones:
    def __init__(self) -> None:
        self.restarts: list[str] = []

    def record(self, wake: int, kept: bool, gain: float, energy: float) -> None:
        return None

    def restart(self, wake: int, reason: str) -> str:
        self.restarts.append(reason)
        return "restarted"


class StoneRestartTests(unittest.TestCase):
    def steering(self) -> Steering:
        client = DriverClient([])
        org = make_org(self, client)
        books, _, _ = books_for(org)
        meter = SpeedMeter(client, speed_log(org.paths, 1_000_000))
        org.client = meter
        self.org = org
        return Steering(org, meter, lambda: books)  # type: ignore[arg-type]

    def restarts_after(self, opened: list[str], world_record: dict[str, object]) -> list[str]:
        steering = self.steering()
        write_state(self.org.paths.state / WORLD_STATE, world_record)
        stones = FakeStones()
        with mock.patch("core.driver.stones_of", return_value=stones):
            steering._stones(7, None, opened)
        return stones.restarts

    def test_a_flat_alarm_in_a_saturated_world_restarts_nothing(self) -> None:
        for alarm in (FLAT, DRIVER_FLAT):
            with self.subTest(alarm=alarm):
                self.assertEqual(self.restarts_after([alarm], saturated_world()), [])

    def test_a_flat_alarm_in_a_world_that_can_still_pay_restarts_from_a_stone(self) -> None:
        data = saturated_world()
        staged_below_top(data)
        self.assertEqual(len(self.restarts_after([FLAT], data)), 1)

    def test_the_driver_flat_alarm_alone_restarts_nothing(self) -> None:
        """P-57 F5: three flat Driver directions are about 15 wakes at any plateau, far shorter than the flat stretch the
        stones were made for; DESIGN 6c sends that alarm to the owner, never to a rollback of kept work."""
        data = saturated_world()
        staged_below_top(data)
        self.assertEqual(self.restarts_after([DRIVER_FLAT], data), [])
        self.assertEqual(len(self.restarts_after([DRIVER_FLAT, FLAT], data)), 1)


if __name__ == "__main__":
    unittest.main()
