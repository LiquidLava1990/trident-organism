"""staged_build: one task in 3 parts on 3 sittings; part N is graded on parts 1 to N."""

from __future__ import annotations

import re
import unittest

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

from core.world import STAGES, WorldTask, stage_of, staged_seed  # noqa: E402
from core.world.engine import build_spec  # noqa: E402

world = support.world
NAME = "staged_build"


def _task(base: int, part: int, level: int = 4) -> WorldTask:
    return world.generate(NAME, level, staged_seed(base, part))


def _solver_for_part(task: WorldTask, part: int) -> support.Solver:
    """A solver that implements only the rules stated up to `part`."""
    definition = world.family_def(NAME)
    spec = build_spec(definition, task.level, staged_seed(task.seed // STAGES, part))
    return lambda x: definition.reference(spec, x)


class Staging(unittest.TestCase):
    def test_family_is_reserved_and_seed_encodes_the_part(self) -> None:
        self.assertIn(NAME, world.families("reserved"))
        self.assertEqual([stage_of(staged_seed(9, part)) for part in (1, 2, 3)], [1, 2, 3])
        self.assertEqual(len({staged_seed(9, part) // STAGES for part in (1, 2, 3)}), 1)

    def test_parts_share_the_rules_and_each_adds_some(self) -> None:
        specs = [support.spec_of(_task(5, part)) for part in (1, 2, 3)]
        self.assertEqual(len({spec.rules for spec in specs}), 1)  # type: ignore[attr-defined]
        self.assertEqual([spec.part for spec in specs], [1, 2, 3])  # type: ignore[attr-defined]
        shown = [len(re.findall(r"^\d+\. ", _task(5, part).statement, re.M)) for part in (1, 2, 3)]
        self.assertTrue(shown[0] < shown[1] < shown[2], shown)

    def test_part_statement_keeps_the_earlier_rules(self) -> None:
        rule_one = re.search(r"^1\. (.*)$", _task(5, 1).statement, re.M).group(1)  # type: ignore[union-attr]
        third = _task(5, 3).statement
        self.assertIn(rule_one, third)
        self.assertIn("previous_solution.py", third)


class HiddenCases(unittest.TestCase):
    def test_part_n_is_graded_on_parts_one_to_n(self) -> None:
        for level in (1, 4, 10):
            for part in (2, 3):
                task = _task(11, part, level)
                done = world.verify(task, support.run_cases_from(_solver_for_part(task, part)), 3)
                behind = world.verify(task, support.run_cases_from(_solver_for_part(task, part - 1)), 3)
                with self.subTest(level=level, part=part):
                    self.assertTrue(done.passed, done.feedback)
                    self.assertFalse(behind.passed, behind.feedback)

    def test_no_dash_characters_in_the_statement(self) -> None:
        self.assertIsNone(re.search("[–—]", _task(3, 3, 30).statement))


if __name__ == "__main__":
    unittest.main()
