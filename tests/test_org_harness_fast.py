"""Fast tier, seeded part: forty random scenarios (org_harness.FAST_SEEDS), the same forty on every run.

Each test is org_harness.random_plan(seed): one to four catalogue mutations at random moments, sometimes a crash
point and a flipping child, then the four guarantees. A failure prints the seed and how to replay it.
"""

from __future__ import annotations

import unittest

from org_harness import FAST_SEEDS, HarnessCase, plan_test, random_plan


class SeededScenarioTests(HarnessCase):
    """One test per fixed seed."""


for _seed in FAST_SEEDS:
    setattr(SeededScenarioTests, f"test_seed_{_seed:03d}", plan_test(random_plan(_seed)))


if __name__ == "__main__":
    unittest.main()
