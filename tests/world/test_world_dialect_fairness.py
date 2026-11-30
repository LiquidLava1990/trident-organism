"""Dialect fairness past admission's first proof (P-57 review): a constant answer earns nothing, and an item is proven
on the very nonces it will be graded with, so grading never meets a short or empty hidden set."""

from __future__ import annotations

import json
import unittest
from collections import Counter

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

from core.world import dialects  # noqa: E402
from core.world.engine import canonical, paid_share  # noqa: E402

world = support.world
K = 2
SEED = 11
NONCES = (5, 6, 7)


def _levels(family: str) -> list[int]:
    start = dialects.dialect_level(family, 1)
    assert start is not None
    return sorted({start, min(world.family_def(family).top_level, 30)})


class ConstantAnswerTests(unittest.TestCase):
    def test_the_most_common_answer_earns_nothing_on_any_admitted_dialect(self) -> None:
        admitted = 0
        for family in [name for name in world.families() if world.droppable_rules(name)]:
            for level in _levels(family):
                for dropped in dialects.signatures(family, level, K)[:2]:
                    with self.subTest(family=family, level=level, dropped=sorted(dropped)):
                        admitted += self._constant_earns_nothing(family, level, dropped)
        self.assertGreaterEqual(admitted, 10)

    def _constant_earns_nothing(self, family: str, level: int, dropped: frozenset[str]) -> int:
        if dialects.admission_problem(family, level, dropped, SEED, K, nonces=NONCES) is not None:
            return 0
        task = dialects.issue(family, level, dropped, SEED, K)
        for nonce in NONCES:
            cases = dialects.hidden_cases(task, dropped, K, nonce)
            common = json.loads(Counter(canonical(want) for _, want in cases).most_common(1)[0][0])
            verdict = dialects.verify(task, dropped, K, support.run_cases_from(lambda x: common), nonce)
            self.assertLessEqual(verdict.cases_passed / verdict.cases_total, dialects.MAX_CONSTANT_SHARE)
            self.assertLessEqual(paid_share(verdict.cases_passed, verdict.cases_total, verdict.baseline), 0.05)
        return 1

    def test_a_dialect_one_answer_mostly_fits_is_refused(self) -> None:
        problem = dialects.admission_problem("spec_from_examples_and_text", 3, frozenset({"bulk"}), SEED, K)
        self.assertIsNotNone(problem)
        self.assertIn("one constant answer", str(problem))

    def test_pay_is_rescaled_above_the_constant_baseline(self) -> None:
        self.assertEqual(paid_share(10, 10, 3), 1.0)
        self.assertEqual(paid_share(3, 10, 3), 0.0)
        self.assertEqual(paid_share(2, 10, 3), 0.0)
        self.assertAlmostEqual(paid_share(6, 10, 2), 0.5)
        self.assertEqual(paid_share(0, 0, 0), 0.0)


class GradedNonceTests(unittest.TestCase):
    FAMILY, LEVEL, DROPPED = "negotiation_and_allocation", 12, frozenset({"bonus"})

    def test_a_nonce_with_too_few_telling_cases_is_refused_before_issue(self) -> None:
        wanted = world.family_def(self.FAMILY).hidden_count(self.LEVEL)
        task = dialects.issue(self.FAMILY, self.LEVEL, self.DROPPED, SEED, K)
        short = next(nonce for nonce in range(60) if len(dialects.hidden_cases(task, self.DROPPED, K, nonce)) < wanted)
        problem = dialects.admission_problem(self.FAMILY, self.LEVEL, self.DROPPED, SEED, K, nonces=(short,))
        self.assertIn(f"nonce {short}", str(problem))

    def test_an_admitted_item_grades_every_checked_nonce_in_full(self) -> None:
        wanted = world.family_def(self.FAMILY).hidden_count(self.LEVEL)
        task = dialects.issue(self.FAMILY, self.LEVEL, self.DROPPED, SEED, K)
        full = [nonce for nonce in range(60) if len(dialects.hidden_cases(task, self.DROPPED, K, nonce)) >= wanted][:3]
        self.assertIsNone(dialects.admission_problem(self.FAMILY, self.LEVEL, self.DROPPED, SEED, K, nonces=tuple(full)))
        for nonce in full:
            verdict = dialects.verify(task, self.DROPPED, K, support.run_cases_from(lambda x: None), nonce)
            self.assertEqual(verdict.cases_total, wanted)


if __name__ == "__main__":
    unittest.main()
