"""The seed's self_tune policy under the World reward (P-57 F1): it judges by graded exams, never by wakes paid later."""

from __future__ import annotations

import unittest

from policies.self_tune import tune

INTERVAL = {"value": 60.0, "low": 0, "high": 600.0, "kind": "float"}
EXAM_EVERY = {"value": 5, "low": 1, "high": 10, "kind": "int"}


def given(recent: list, **options: dict) -> dict:
    return {"records": [], "recent": recent, "node_load": None, "slowed": False, "window": 10, "options": options}


def plateau(exam_gain: float, practice: bool = True) -> list:
    """Ten wakes under the World reward: nine paid later, one graded exam paying exam_gain."""
    later = {"loop": "improve", "verdict": "NEUTRAL", "gain": 0.0, "before": 3, "after": 3, "graded": False, "practice_gain": None}
    exam = {"loop": "exam", "verdict": "NEUTRAL", "gain": exam_gain, "before": 3, "after": 3, "graded": True,
            "full": False, "practice_gain": exam_gain if practice else None}
    return [later] * 9 + [exam]


class WorldRewardTests(unittest.TestCase):
    def test_a_paid_exam_shortens_the_interval_though_most_wakes_gained_nothing_yet(self) -> None:
        moves = tune(given(plateau(0.5), wake_interval_s=INTERVAL))["moves"]
        self.assertEqual(moves[0]["value"], 45.0)

    def test_wakes_paid_later_alone_never_move_the_interval(self) -> None:
        recent = plateau(0.0)[:9] + plateau(0.0)[:1]
        self.assertEqual(tune(given(recent, wake_interval_s=INTERVAL))["moves"], [])

    def test_a_paid_practice_exam_brings_exams_sooner_with_no_level_risen(self) -> None:
        moves = tune(given(plateau(0.3), exam_every=EXAM_EVERY))["moves"]
        self.assertEqual((moves[0]["value"], moves[0]["reason"]), (4, "levels are moving: exams come sooner"))

    def test_a_novelty_sitting_says_nothing_of_the_exam_cadence(self) -> None:
        self.assertEqual(tune(given(plateau(0.0, practice=False), exam_every=EXAM_EVERY))["moves"], [])

    def test_a_value_above_the_cap_comes_back_down(self) -> None:
        moves = tune(given([], wake_interval_s=INTERVAL | {"value": 86400.0}, exam_every=EXAM_EVERY | {"value": 40}))["moves"]
        self.assertEqual([(move["option"], move["value"]) for move in moves], [("wake_interval_s", 600.0), ("exam_every", 10)])


if __name__ == "__main__":
    unittest.main()
