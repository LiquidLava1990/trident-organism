"""Breadth families (DESIGN.md section 12, exam breadth): every rule bites, answers are checked
independently, checkers accept every valid answer and refuse near misses, statements are complete
and compact, and one task generates and verifies well under a second at level 30."""

from __future__ import annotations

import importlib
import re
import time
import unittest
from types import ModuleType

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

try:
    from . import breadth_cases
except ImportError:  # discovered as a top-level module
    import breadth_cases  # type: ignore[no-redef]

from core.world.engine import JsonValue, WorldTask, classify  # noqa: E402

world = support.world
BREADTH = breadth_cases.BREADTH
OLD_PRACTICE = {"codec", "graph_search", "long_spec", "record_parsing", "stack_lang", "state_machine",
                "step_simulation", "table_queries", "text_transforms"}
OLD_RESERVED = {"program_repair", "rule_induction", "scheduling", "staged_build"}
BITE_LEVELS = (1, 5, 9, 13, 17, 30)
CHECK_LEVELS = (1, 7, 15, 30)
SPEED_SEEDS = (0, 1, 2)
SPEED_LIMIT_S = 1.0
SPEC_CHARS = 2600  # the longest a specification section may be (long_reading's document is its spec)


def module(name: str) -> ModuleType:
    return importlib.import_module(f"core.world.{name}")


def wrong_on(task: WorldTask, cases: list[tuple[JsonValue, JsonValue]], answer: object) -> bool:
    """True when the answers from `answer(x)` fail at least one of the cases."""
    definition = world.family_def(task.family)
    spec = support.spec_of(task)
    return any(classify(definition, spec, x, want, answer(x)) is not None for x, want in cases)  # type: ignore[operator]


def specification(statement: str) -> str:
    return statement[statement.index("## Specification"):statement.index("## Worked examples")]


class Registry(unittest.TestCase):
    def test_twenty_five_families_twelve_new_reserved_practice_unchanged(self) -> None:
        self.assertEqual(len(world.families(kind="all")), 26, "25 stated from a seed, plus long_memory (P-58, ledger only)")
        self.assertEqual(set(world.families(kind="practice")), OLD_PRACTICE)
        self.assertEqual(set(world.families(kind="reserved")), OLD_RESERVED | set(BREADTH))
        for name in BREADTH:
            with self.subTest(family=name):
                self.assertTrue(world.family_def(name).reserved)
                self.assertIs(world.family_def(name), module(name).FAMILY)


class RulesBite(unittest.TestCase):
    def test_every_stated_rule_changes_some_hidden_answer(self) -> None:
        for name in BREADTH:
            mod = module(name)
            definition = world.family_def(name)
            for level in BITE_LEVELS:
                for seed in (0, 1):
                    task = world.generate(name, level, seed)
                    cases = world.hidden_cases(task, 3)
                    for label, variant in mod.rule_variants(support.spec_of(task)):
                        with self.subTest(family=name, level=level, seed=seed, ignored=label):
                            self.assertTrue(wrong_on(task, cases, lambda x, v=variant: definition.reference(v, x)))

    def test_every_family_has_rules_at_level_one(self) -> None:
        for name in BREADTH:
            with self.subTest(family=name):
                self.assertTrue(module(name).rule_variants(support.spec_of(world.generate(name, 1, 0))))


class IndependentCheck(unittest.TestCase):
    def test_reference_answers_pass_an_independent_implementation(self) -> None:
        for name in BREADTH:
            confirm = breadth_cases.CONFIRM[name]
            for level in CHECK_LEVELS:
                for seed in (0, 1):
                    task = world.generate(name, level, seed)
                    spec = support.spec_of(task)
                    for x, want in world.hidden_cases(task, 9):
                        with self.subTest(family=name, level=level, seed=seed):
                            self.assertTrue(confirm(spec, x, want), f"{x!r} -> {want!r}")


class ManyValidAnswers(unittest.TestCase):
    """Where many answers are valid the checker accepts other valid ones and refuses near misses."""

    def test_other_valid_answers_are_accepted(self) -> None:
        for name, others in breadth_cases.OTHER_VALID.items():
            definition = world.family_def(name)
            accepted = 0
            for level in CHECK_LEVELS:
                task = world.generate(name, level, 4)
                spec = support.spec_of(task)
                for x, want in world.hidden_cases(task, 2):
                    for got in others(spec, x, want):
                        accepted += 1
                        with self.subTest(family=name, level=level):
                            self.assertIsNone(classify(definition, spec, x, want, got), got)
            self.assertGreater(accepted, 0, f"{name}: no alternative answer was tried")

    def test_near_misses_are_refused(self) -> None:
        for name, misses in breadth_cases.NEAR_MISSES.items():
            definition = world.family_def(name)
            tried = 0
            for level in CHECK_LEVELS:
                task = world.generate(name, level, 5)
                spec = support.spec_of(task)
                for x, want in world.hidden_cases(task, 2):
                    for label, got in misses(spec, x, want):
                        tried += 1
                        with self.subTest(family=name, level=level, miss=label):
                            self.assertIsNotNone(classify(definition, spec, x, want, got), got)
            self.assertGreater(tried, 0, f"{name}: no near miss was tried")


class Statements(unittest.TestCase):
    def test_every_active_mechanism_is_stated_and_no_other(self) -> None:
        for name in BREADTH:
            marks = module(name).RULE_MARKS
            for level in (1, 4, 8, 12, 16, 30):
                for seed in (0, 1):
                    task = world.generate(name, level, seed)
                    text = specification(task.statement)
                    active = module(name).mechanisms(support.spec_of(task))
                    for mechanism, mark in marks.items():
                        with self.subTest(family=name, level=level, seed=seed, mechanism=mechanism):
                            self.assertEqual(mark in text, mechanism in active, mark)

    def test_specifications_are_compact_and_plain(self) -> None:
        for name in BREADTH:
            limit = breadth_cases.SPEC_LIMIT.get(name, SPEC_CHARS)
            for seed in (0, 1):
                task = world.generate(name, 30, seed)
                with self.subTest(family=name, seed=seed):
                    self.assertLessEqual(len(specification(task.statement)), limit)
                    self.assertIsNone(re.search("[\u2013\u2014]", task.statement))


class Speed(unittest.TestCase):
    def test_level_thirty_generates_and_verifies_well_under_a_second(self) -> None:
        worst: dict[str, float] = {}
        for name in BREADTH:
            for seed in SPEED_SEEDS:
                started = time.perf_counter()
                task = world.generate(name, 30, seed + 1000)
                verdict = world.verify(task, support.run_cases_from(support.reference_solver(task)), 1)
                elapsed = time.perf_counter() - started
                worst[name] = max(worst.get(name, 0.0), elapsed)
                with self.subTest(family=name, seed=seed):
                    self.assertTrue(verdict.passed, verdict.feedback)
                    self.assertLess(elapsed, SPEED_LIMIT_S)
        print("\nworst level-30 generate+verify seconds: " + ", ".join(f"{k} {v:.3f}" for k, v in worst.items()))


if __name__ == "__main__":
    unittest.main()
