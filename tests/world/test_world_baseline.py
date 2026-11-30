"""The constant baseline (P-57 re-review): under a lenient checker a generic constant that is no expected answer can
pass many cases, so the baseline measures a few generic constants too; and a dialect with no telling input at all is
refused in words the novelty supply reads as no seed being able to help."""

from __future__ import annotations

import unittest
from types import SimpleNamespace

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

from core.world import dialects  # noqa: E402
from core.world.engine import WRONG_ANSWER, constant_baseline  # noqa: E402

world = support.world


def _lenient(spec: object, x: object, expected: object, got: object) -> str | None:
    """Accepts the expected answer, or an empty list for any input: a relaxed rule a constant can exploit."""
    return None if got == expected or got == [] else WRONG_ANSWER


class GenericConstantTests(unittest.TestCase):
    def test_a_generic_constant_a_lenient_check_accepts_sets_the_baseline(self) -> None:
        family = SimpleNamespace(check=_lenient)
        cases = [(index, [index]) for index in range(10)]
        self.assertEqual(constant_baseline(family, None, cases), 10)  # type: ignore[arg-type]

    def test_a_strict_family_keeps_its_commonest_answer_baseline(self) -> None:
        family = SimpleNamespace(check=None)
        cases = [(0, 1), (1, 1), (2, 2), (3, 0)]
        self.assertEqual(constant_baseline(family, None, cases), 2)  # type: ignore[arg-type]


class NoTellingInputTests(unittest.TestCase):
    def test_a_dialect_no_input_tells_from_the_manual_is_refused_as_such(self) -> None:
        refused = [dialects.admission_problem("negotiation_and_allocation", 30, frozenset({rule}), 11, 2)
                   for rule in ("apart", "budget", "cap")]
        self.assertTrue(any(str(problem).startswith(dialects.NO_TELLING_INPUT) for problem in refused), refused)


if __name__ == "__main__":
    unittest.main()
