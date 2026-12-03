"""constrained_writing office readings (P-59 D2): each dialect rule read the office's own way conflicts with the
manual's reading, so the manual's text fails the office and the office's own text passes it; and two signatures that
answer alike on every hidden input are one signature (review 2, R3)."""

from __future__ import annotations

import unittest
from unittest import mock

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

from core.world import constrained_writing as cw  # noqa: E402
from core.world import dialects  # noqa: E402
from core.world.engine import build_spec, rng_for  # noqa: E402

world = support.world
LEVEL = 15
DRAWS = 40
AT_LEAST = 30
K = 2


class ReadingConflictTests(unittest.TestCase):
    def test_every_reading_conflicts_with_the_manual_and_the_office_meets_it(self) -> None:
        base = build_spec(world.family_def(cw.FAMILY.name), LEVEL, 0)
        rules = sorted(cw.FAMILY.dialect.rules)  # type: ignore[union-attr]
        self.assertEqual(rules, sorted(cw.DROPPABLE - {"sentences"}))
        for rule in rules:
            with self.subTest(rule=rule):
                office = cw.FAMILY.dialect.deviate(base, frozenset({rule}))  # type: ignore[union-attr, misc]
                rng = rng_for("p59 readings", rule)
                inputs = [cw.make_input(base, rng) for _ in range(DRAWS)]
                manual_fails = sum(bool(cw.broken(office, x, cw.compose(base, x))) for x in inputs)  # type: ignore[arg-type]
                office_meets = sum(not cw.broken(office, x, cw.compose(office, x)) for x in inputs)  # type: ignore[arg-type]
                self.assertGreaterEqual(manual_fails, AT_LEAST)
                self.assertGreaterEqual(office_meets, AT_LEAST)

    def test_a_reading_is_described_for_every_dialect_rule(self) -> None:
        hooks = cw.FAMILY.dialect
        assert hooks is not None and hooks.rules is not None
        self.assertEqual(set(hooks.readings), set(hooks.rules))


class EquivalentSignatureTests(unittest.TestCase):
    LEVEL = 9
    SMALL, LARGE = frozenset({"required"}), frozenset({"required", "order"})

    def test_required_and_required_with_order_are_one_signature(self) -> None:
        """With no required word used, their order never matters: only the smaller is admitted."""
        seed = next(seed for seed in range(1, 6)
                    if dialects.admission_problem(cw.FAMILY.name, self.LEVEL, self.SMALL, seed, K, revision=dialects.P59) is None)
        problem = dialects.admission_problem(cw.FAMILY.name, self.LEVEL, self.LARGE, seed, K, revision=dialects.P59)
        self.assertTrue(str(problem).startswith(dialects.EQUIVALENT_SIGNATURE), problem)
        self.assertEqual(dialects.equivalent_to(str(problem)), self.SMALL)
        self.assertIsNone(dialects.equivalent_to("only 1 of 9 hidden inputs tell"))

    def test_the_larger_is_judged_on_its_own_when_the_smaller_is_refused_at_the_seed(self) -> None:
        seed = next(seed for seed in range(1, 6)
                    if dialects.admission_problem(cw.FAMILY.name, self.LEVEL, self.SMALL, seed, K, revision=dialects.P59) is None)
        own = dialects._nonce_problem  # noqa: SLF001

        def refuse_small(item: object, found: list[object]) -> str | None:
            return "refused for the test" if item.dropped == self.SMALL else own(item, found)  # type: ignore[attr-defined, arg-type]

        with mock.patch.object(dialects, "_nonce_problem", side_effect=refuse_small):
            problem = dialects.admission_problem(cw.FAMILY.name, self.LEVEL, self.LARGE, seed, K, revision=dialects.P59)
        self.assertFalse(str(problem).startswith(dialects.EQUIVALENT_SIGNATURE), problem)


if __name__ == "__main__":
    unittest.main()
