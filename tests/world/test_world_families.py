"""Family-specific guarantees: repair is real repair, levels add structure, references agree with a second implementation."""

from __future__ import annotations

import dataclasses
import importlib
import re
import unittest

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

try:
    from .breadth_cases import BREADTH
except ImportError:  # discovered as a top-level module
    from breadth_cases import BREADTH  # type: ignore[no-redef]

from core.world.engine import build_spec as build  # noqa: E402

try:
    from .alt_impls import alt_long_spec
except ImportError:  # discovered as a top-level module
    from alt_impls import alt_long_spec  # type: ignore[no-redef]
from core.world import long_spec, program_repair, stack_lang, step_simulation, text_transforms  # noqa: E402

world = support.world
SEEDS = range(4)


def _program(task: object, faults: tuple[object, ...]) -> support.Solver:
    """The program text with these faults, imported the way the grader imports solution.py."""
    spec = support.spec_of(task)  # type: ignore[arg-type]
    return support.load_solve(program_repair.render_code(spec, faults))  # type: ignore[arg-type]


class ProgramRepair(unittest.TestCase):
    def test_unrepaired_program_fails_hidden_cases_at_every_level(self) -> None:
        for level in range(1, 31):
            for seed in (1, 2):
                task = world.generate("program_repair", level, seed)
                faults = support.spec_of(task).faults  # type: ignore[attr-defined]
                for nonce in (0, 9):
                    with self.subTest(level=level, seed=seed, nonce=nonce):
                        verdict = world.verify(task, support.run_cases_from(_program(task, faults)), nonce)
                        self.assertFalse(verdict.passed, verdict.feedback)

    def test_repaired_program_passes_at_every_level(self) -> None:
        for level in range(1, 31):
            task = world.generate("program_repair", level, 3)
            with self.subTest(level=level):
                verdict = world.verify(task, support.run_cases_from(_program(task, ())), 4)
                self.assertTrue(verdict.passed, verdict.feedback)

    def test_leaving_any_single_fault_in_fails(self) -> None:
        for level in (4, 10, 13, 22, 30):
            task = world.generate("program_repair", level, 5)
            for fault in support.spec_of(task).faults:  # type: ignore[attr-defined]
                with self.subTest(level=level, fault=fault):
                    verdict = world.verify(task, support.run_cases_from(_program(task, (fault,))), 2)
                    self.assertFalse(verdict.passed, verdict.feedback)

    def test_fault_count_and_subtlety_rise_with_level(self) -> None:
        for level in range(1, 31):
            for seed in range(3):
                spec = support.spec_of(world.generate("program_repair", level, seed))
                kinds = [f.kind for f in spec.faults]  # type: ignore[attr-defined]
                with self.subTest(level=level, seed=seed, kinds=kinds):
                    self.assertEqual(len(kinds), 1 + (level - 1) // 3)
                    self.assertEqual(sorted(kinds), sorted(program_repair.planned_kinds(level)))
                    self.assertEqual(spec.interaction is not None, level >= 13)  # type: ignore[attr-defined]
        self.assertEqual(set(program_repair.planned_kinds(13)), {"operator", "swap", "off_by_one", "edge", "state"})

    def test_every_hidden_set_shows_the_interacting_pair(self) -> None:
        for level in (13, 19, 28):
            for seed in range(3):
                task = world.generate("program_repair", level, seed)
                spec = support.spec_of(task)
                for nonce in (1, 2):
                    hidden = [x for x, _ in world.hidden_cases(task, nonce)]
                    with self.subTest(level=level, seed=seed, nonce=nonce):
                        self.assertTrue(any(program_repair.interacts_on(spec, x) for x in hidden))  # type: ignore[arg-type]

    def test_statement_states_intent_and_leaves_constants_to_the_code(self) -> None:
        for level in (1, 6, 12, 24):
            for seed in range(4):
                task = world.generate("program_repair", level, seed)
                for stage in support.spec_of(task).stages:  # type: ignore[attr-defined]
                    self.assertIn(stage.intent, task.statement)
                    for value in stage.params:
                        with self.subTest(level=level, seed=seed, stage=stage.kind, value=value):
                            found = re.search(rf"(?<![\w\[-]){value}(?![\w\]])", stage.intent)
                            self.assertIsNone(found, stage.intent)


class LongSpec(unittest.TestCase):
    def test_every_stated_rule_changes_some_hidden_answer(self) -> None:
        """A solver that ignores any one rule, the rounding mode or (when it matters) the combining mode fails."""
        for level in (1, 3, 6, 10, 16, 24, 30):
            for seed in range(8):
                task = world.generate("long_spec", level, seed)
                for name, variant in long_spec.rule_variants(support.spec_of(task)):  # type: ignore[arg-type]
                    solver = support.run_cases_from(lambda x, v=variant: long_spec.reference(v, x))
                    with self.subTest(level=level, seed=seed, ignored=name):
                        self.assertFalse(world.verify(task, solver, 1).passed)

    def test_reference_matches_statement_reimplementation(self) -> None:
        for level in range(1, 31):
            for seed in range(12):
                task = world.generate("long_spec", level, seed)
                spec = support.spec_of(task)
                for x, want in world.hidden_cases(task, 5):
                    with self.subTest(level=level, seed=seed):
                        self.assertEqual(want, alt_long_spec(spec, x))  # type: ignore[arg-type]


class StackLang(unittest.TestCase):
    def test_every_stated_convention_changes_some_hidden_answer(self) -> None:
        """Misreading subtraction order, underflow, division rounding, remainder sign or division by zero fails."""
        for level in (1, 2, 5, 9, 15, 24, 30):
            for seed in range(8):
                task = world.generate("stack_lang", level, seed)
                for name, variant in stack_lang.rule_variants(support.spec_of(task)):  # type: ignore[arg-type]
                    solver = support.run_cases_from(lambda x, v=variant: stack_lang.reference(v, x))
                    with self.subTest(level=level, seed=seed, misread=name):
                        self.assertFalse(world.verify(task, solver, 3).passed)


def _text_blind_to(spec: text_transforms.TextSpec, unknown: frozenset[str]) -> text_transforms.TextSpec:
    """What a solver that only knows the other mechanisms would run: unknown steps skipped, unknown parts ignored."""
    kinds = {"chain": text_transforms.Chain, "words": text_transforms.Words, "toggle": text_transforms.Toggle,
             "each": text_transforms.EachWord}
    steps = [s for s in spec.steps if not any(isinstance(s, kinds[k]) for k in unknown & set(kinds))]
    if "exception" in unknown:
        steps = [dataclasses.replace(s, exception=None) if isinstance(s, text_transforms.Words) else s for s in steps]
    if "long_chain" in unknown:
        steps = [dataclasses.replace(s, branches=s.branches[:1]) if isinstance(s, text_transforms.Chain) else s
                 for s in steps]
    return dataclasses.replace(spec, steps=tuple(steps))


def _sim_blind_to(spec: step_simulation.CellSpec, unknown: frozenset[str]) -> step_simulation.CellSpec | None:
    """The same idea for the automaton; None when an unknown mechanism (more states) cannot be ignored."""
    if "multistate" in unknown:
        return None
    rules, alternate = spec.rules, spec.alternate
    if "exceptions" in unknown:
        rules = tuple(dataclasses.replace(r, unless=None) for r in rules)
        alternate = tuple(dataclasses.replace(r, unless=None) for r in alternate)
    if "alternate" in unknown:
        rules, alternate = rules + alternate, ()
    return dataclasses.replace(spec, rules=rules, alternate=alternate, checkerboard=spec.checkerboard and
                               "checkerboard" not in unknown, refractory=spec.refractory and "refractory" not in unknown)


class LevelsAddStructure(unittest.TestCase):
    """A solver that handles every mechanism seen at level N still fails level N + 3."""

    def _check(self, name: str, mechanisms: object, blind: object) -> None:
        definition = world.family_def(name)
        for level in range(1, 13):
            known = frozenset().union(*(mechanisms(build(definition, level, s)) for s in SEEDS))  # type: ignore[operator]
            for seed in SEEDS:
                task = world.generate(name, level + 3, seed)
                spec = support.spec_of(task)
                unknown = mechanisms(spec) - known  # type: ignore[operator]
                with self.subTest(level=level, seed=seed):
                    self.assertTrue(unknown, f"level {level + 3} adds no mechanism over level {level}")
                    limited = blind(spec, unknown)  # type: ignore[operator]
                    if limited is None:
                        continue
                    solver = support.run_cases_from(lambda x, s=limited: definition.reference(s, x))
                    self.assertFalse(world.verify(task, solver, 1).passed)

    def test_text_transforms(self) -> None:
        self._check("text_transforms", text_transforms.mechanisms, _text_blind_to)

    def test_step_simulation(self) -> None:
        self._check("step_simulation", step_simulation.mechanisms, _sim_blind_to)

    def test_breadth_families(self) -> None:
        for name in BREADTH:
            family = importlib.import_module(f"core.world.{name}")
            with self.subTest(family=name):
                self._check(name, family.mechanisms, family.blind)


if __name__ == "__main__":
    unittest.main()
