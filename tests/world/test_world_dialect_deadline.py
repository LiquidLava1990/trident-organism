"""A P59 admission's deadline on a real family (P-59 review): every stage checks it, the equivalence and untold
signature checks too, and estimation_and_units at its top level and every rule, which takes minutes unbounded,
returns within a second of a 5 s deadline."""

from __future__ import annotations

import time
import unittest
from unittest import mock

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

from core.world import dialects  # noqa: E402
from core.world.engine import rng_for  # noqa: E402

world = support.world
P59 = dialects.P59
FAMILY = "estimation_and_units"
LEVEL = 30
SEED = 1
K = 2
DEADLINE_SECONDS = 5.0
GRACE_SECONDS = 1.0


class DeadlineTests(unittest.TestCase):
    def setUp(self) -> None:
        dialects.clear_caches()
        self.addCleanup(dialects.clear_caches)

    def test_the_signature_checks_after_the_hidden_draws_stop_at_the_deadline(self) -> None:
        rules = sorted(dialects.active_rules(FAMILY, LEVEL, revision=P59))
        item = dialects._item(FAMILY, LEVEL, frozenset(rules[:1]), SEED, K, revision=P59)  # noqa: SLF001
        rng = rng_for(FAMILY, LEVEL, SEED, "deadline-sample")
        sample = [dialects._draw(item, rng) for _ in range(9)]  # noqa: SLF001
        with mock.patch.object(dialects, "_examples", return_value=sample[:1]), \
                mock.patch.object(dialects, "_hidden", return_value=sample[1:]), \
                mock.patch.object(dialects, "_nonce_problem", return_value=None):
            problem = dialects.admission_problem(FAMILY, LEVEL, item.dropped, SEED, K, revision=P59,
                                                 deadline=time.monotonic() - 1)
        self.assertTrue(str(problem).startswith(dialects.ADMISSION_TIMEOUT), problem)

    def test_a_five_second_deadline_returns_within_six_seconds_at_the_worst_case(self) -> None:
        rules = sorted(dialects.active_rules(FAMILY, LEVEL, revision=P59))
        for dropped in (frozenset(rules[:1]), frozenset(rules)):
            start = time.monotonic()
            dialects.admission_problem(FAMILY, LEVEL, dropped, SEED, len(rules), revision=P59,
                                       deadline=start + DEADLINE_SECONDS)
            self.assertLess(time.monotonic() - start, DEADLINE_SECONDS + GRACE_SECONDS, sorted(dropped))


if __name__ == "__main__":
    unittest.main()
