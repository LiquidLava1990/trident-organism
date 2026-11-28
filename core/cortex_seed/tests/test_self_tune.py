"""The seed's self_tune policy, tested inside the tree (`_harness.py tests` runs this in the cortex_test container)."""

from __future__ import annotations

import unittest

from policies.self_tune import tune

OPTIONS = {
    "max_steps": {"value": 200, "low": 1, "high": 2000, "kind": "int"},
    "wake_timeout_s": {"value": 3600.0, "low": 60, "high": 86400, "kind": "float"},
    "lane_max_steps": {"value": 80, "low": 1, "high": 1000, "kind": "int"},
    "lane_timeout_s": {"value": 1200.0, "low": 30, "high": 86400, "kind": "float"},
    "wake_interval_s": {"value": 60.0, "low": 0, "high": 86400, "kind": "float"},
    "exam_every": {"value": 5, "low": 1, "high": 100, "kind": "int"},
}


def given(records: list | None = None, recent: list | None = None, **changes: object) -> dict:
    return {"records": records or [], "recent": recent or [], "node_load": None, "slowed": False, "window": 10,
            "options": OPTIONS} | changes


def wakes(verdict: str, gain: float, count: int = 12) -> list:
    return [{"loop": "improve", "verdict": verdict, "gain": gain, "before": None, "after": None}] * count


class TuneTests(unittest.TestCase):
    def test_quick_wakes_bring_the_budgets_down(self) -> None:
        records = [{"steps": 10 + index % 5, "end_reason": "finish", "wall_s": 100.0} for index in range(12)]
        moves = {move["option"]: move["value"] for move in tune(given(records))["moves"]}
        self.assertLess(moves["max_steps"], 200)
        self.assertLess(moves["wake_timeout_s"], 3600)

    def test_wakes_that_hit_the_limit_raise_it(self) -> None:
        records = [{"steps": 20, "end_reason": "max_steps", "wall_s": 100.0}] * 12
        moves = tune(given(records, options={"max_steps": OPTIONS["max_steps"] | {"value": 20}}))["moves"]
        self.assertEqual([(move["option"], move["value"]) for move in moves], [("max_steps", 25)])

    def test_the_interval_follows_yield_and_a_busy_node(self) -> None:
        self.assertEqual(tune(given(recent=wakes("BETTER", 1.0)))["moves"][0]["value"], 45.0)
        self.assertEqual(tune(given(recent=wakes("FAILED", 0.0)))["moves"][0]["value"], 90.0)
        busy = tune(given(node_load=1.5))["moves"][0]
        self.assertEqual((busy["option"], busy["value"]), ("wake_interval_s", 75.0))

    def test_only_offered_options_move(self) -> None:
        records = [{"steps": 20, "end_reason": "max_steps", "wall_s": 100.0}] * 12
        self.assertEqual(tune(given(records, recent=wakes("FAILED", 0.0), options={}))["moves"], [])

    def test_exams_come_much_sooner_while_every_family_passes_at_full_marks(self) -> None:
        recent = [{"loop": "exam", "verdict": "IDLE", "gain": 6.0, "before": 1, "after": 3, "full": True}]
        options = {"exam_every": OPTIONS["exam_every"] | {"value": 10}}
        self.assertEqual(tune(given(recent=recent, options=options))["moves"][0]["value"], 7)

    def test_exams_come_sooner_while_levels_move(self) -> None:
        recent = [{"loop": "exam", "verdict": "BETTER", "gain": 1.0, "before": 1, "after": 2}]
        self.assertEqual(tune(given(recent=recent))["moves"], [
            {"option": "exam_every", "value": 4, "reason": "levels are moving: exams come sooner"}])


if __name__ == "__main__":
    unittest.main()
