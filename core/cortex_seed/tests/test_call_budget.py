"""The seed's call_budget policy, tested inside the tree (`_harness.py tests` runs this in the cortex_test container)."""

from __future__ import annotations

import unittest

from policies.call_budget import budget


def given(calls: list, slow_rate: float | None = 20.0) -> dict:
    return {"calls": calls, "call_deadline_s": 900.0, "max_tokens": 16384, "slow_rate": slow_rate, "max_call_s": 86400.0}


class BudgetTests(unittest.TestCase):
    def test_no_calls_give_the_floor(self) -> None:
        self.assertEqual(budget(given([], None)), {"budget_s": 900.0})

    def test_a_steady_node_stays_on_the_floor(self) -> None:
        self.assertEqual(budget(given([{"seconds": 20.0, "tokens": 400}] * 40)), {"budget_s": 900.0})

    def test_a_long_call_is_learnt_up_to_the_slow_end_reply(self) -> None:
        calls = [{"seconds": 20.0, "tokens": 400}] * 39 + [{"seconds": 2000.0, "tokens": 400}]
        self.assertEqual(budget(given(calls)), {"budget_s": 1.5 * 16384 / 20.0})

    def test_before_the_rate_is_measured_the_longest_call_counts(self) -> None:
        self.assertEqual(budget(given([{"seconds": 1000.0, "tokens": 10}], None)), {"budget_s": 2500.0})


if __name__ == "__main__":
    unittest.main()
