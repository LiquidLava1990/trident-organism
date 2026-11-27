"""Soak tier and replay. Both are skipped unless their environment variable is set.

ORGANISM_SOAK=<n>   run n random scenarios with fresh seeds (each failure prints its seed)
ORGANISM_SEED=<s>   replay the random scenario of seed s, for example one the fast tier or a soak reported

    set ORGANISM_SEED=17
    python -m unittest discover -s tests -p test_org_harness_soak.py
"""

from __future__ import annotations

import os
import random
import unittest

from org_harness import SEED_ENV, SOAK_ENV, HarnessCase, random_plan, run_plan


class SoakTests(HarnessCase):
    @unittest.skipUnless(os.environ.get(SOAK_ENV), f"set {SOAK_ENV} to a number of scenarios to soak")
    def test_soak(self) -> None:
        count = int(os.environ[SOAK_ENV])
        seeds = random.SystemRandom()
        for _ in range(count):
            seed = seeds.randrange(1, 2 ** 31)
            with self.subTest(seed=seed):
                self.assert_guarantees(run_plan(random_plan(seed)))

    @unittest.skipUnless(os.environ.get(SEED_ENV), f"set {SEED_ENV} to the seed of a scenario to replay it")
    def test_replay_seed(self) -> None:
        self.assert_guarantees(run_plan(random_plan(int(os.environ[SEED_ENV]))))


if __name__ == "__main__":
    unittest.main()
