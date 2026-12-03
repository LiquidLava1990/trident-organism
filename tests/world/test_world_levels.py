"""Levels keep their meaning: structure grows, answers cannot be memorised, runs repeat, reserved families stay out of practice."""

from __future__ import annotations

import types
import unittest
from collections import Counter
from typing import Callable

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

try:
    from .breadth_cases import BREADTH
except ImportError:  # discovered as a top-level module
    from breadth_cases import BREADTH  # type: ignore[no-redef]

from core.world.engine import FamilyDef, JsonValue, build_spec, canonical, example_inputs  # noqa: E402

world = support.world
DENSE_TOP = 30  # every level is checked up to here; tests/world/test_world_tops.py samples above it to each top
STRUCTURE_SEEDS = range(4)
RESERVED = {"program_repair", "rule_induction", "scheduling", "staged_build", *BREADTH}
LEDGER_ONLY = {"long_memory"}  # practice families stated only through the core's ledger (P-58), never from a bare seed


def _count(items: object) -> int:
    return len(items)  # type: ignore[arg-type]


def _grid_rules(spec: object) -> int:
    """Twists, terrain kinds, and the size of each present twist (key colours, pad pairs, breaks)."""
    twists = spec.twists  # type: ignore[attr-defined]
    sizes = {"keys": spec.key_kinds, "teleport": spec.pad_pairs, "breaks": spec.break_limit,  # type: ignore[attr-defined]
             "oneway": 1, "turns": 1}
    return len(twists) + len(spec.terrain) + sum(sizes[t] for t in twists)  # type: ignore[attr-defined]


# What "structure" means per family: rules, states, constraints, faults. Never input length.
STRUCTURE: dict[str, Callable[[object], int]] = {
    "codec": lambda s: sum(1 for kind, _ in s.steps if kind != "checksum"),  # type: ignore[attr-defined]
    "graph_search": _grid_rules,
    "long_spec": lambda s: (_count(s.rules) + _count(s.sales) + _count(s.coupons)),  # type: ignore[attr-defined]
    "program_repair": lambda s: (_count(s.faults) + _count({f.kind for f in s.faults})  # type: ignore[attr-defined]
                                 + (1 if s.interaction else 0)),  # type: ignore[attr-defined]
    "record_parsing": lambda s: _count(s.features) + _count(s.fields),  # type: ignore[attr-defined]
    "rule_induction": lambda s: _count(s.steps),  # type: ignore[attr-defined]
    "scheduling": lambda s: _count(s.features) + s.edges,  # type: ignore[attr-defined]
    "staged_build": lambda s: _count(s.rules),  # type: ignore[attr-defined]
    "stack_lang": lambda s: _count(s.names) + s.nesting + _count(s.macros),  # type: ignore[attr-defined]
    "state_machine": lambda s: (_count(s.states) + _count(s.events) + _count(s.variables)  # type: ignore[attr-defined]
                                + sum(1 for r in s.rules if r.state == "") + (1 if s.timeout else 0)),  # type: ignore[attr-defined]
    "step_simulation": lambda s: s.structure(),  # type: ignore[attr-defined]
    "table_queries": lambda s: sum(len(g) for g in s.where) + _count(s.where),  # type: ignore[attr-defined]
    "text_transforms": lambda s: s.structure(),  # type: ignore[attr-defined]
    "long_memory": lambda s: s.structure(),  # type: ignore[attr-defined]
    # breadth families: mechanisms plus their counted parts (steps, clues, operators, components, rules)
    **{name: (lambda s: s.structure()) for name in BREADTH},  # type: ignore[attr-defined]
}


def structure_by_level(name: str) -> list[int]:
    """The smallest structural size over several seeds, for levels 1..DENSE_TOP."""
    definition = world.family_def(name)
    return [min(STRUCTURE[name](build_spec(definition, level, seed)) for seed in STRUCTURE_SEEDS)
            for level in range(1, DENSE_TOP + 1)]


class StructureGrows(unittest.TestCase):
    def test_every_family_has_a_structure_measure(self) -> None:
        self.assertEqual(set(STRUCTURE), set(world.families()))

    def test_structure_never_drops_and_rises_every_three_levels(self) -> None:
        for name in world.families():
            with self.subTest(family=name):
                sizes = structure_by_level(name)
                for level in range(1, DENSE_TOP):
                    self.assertLessEqual(sizes[level - 1], sizes[level], f"drops at level {level + 1}: {sizes}")
                for level in range(1, DENSE_TOP - 2):
                    self.assertLess(sizes[level - 1], sizes[level + 2], f"flat from level {level} to {level + 3}: {sizes}")


def _memorising_solver(task: object) -> support.Solver:
    """Hard-codes the worked examples; anything else gets the most common shown answer."""
    definition = world.family_def(task.family)  # type: ignore[attr-defined]
    spec = support.spec_of(task)  # type: ignore[arg-type]
    shown = {canonical(x): definition.reference(spec, x)
             for x in example_inputs(definition, spec, task.level, task.seed)}  # type: ignore[attr-defined]
    common = Counter(canonical(y) for y in shown.values()).most_common(1)[0][0]
    fallback = next(y for y in shown.values() if canonical(y) == common)
    return lambda x: shown.get(canonical(x), fallback)


class AntiMemorisation(unittest.TestCase):
    def test_hard_coded_examples_fail_the_hidden_cases(self) -> None:
        for name in world.families():
            for level in (1, 4, 9, 16, 25):
                for seed in (1, 2):
                    task = world.generate(name, level, seed)
                    with self.subTest(family=name, level=level, seed=seed):
                        verdict = world.verify(task, support.run_cases_from(_memorising_solver(task)), 11)
                        self.assertFalse(verdict.passed, verdict.feedback)

    def test_two_seeds_at_one_level_give_different_tasks(self) -> None:
        for name in world.families():
            for level in (1, 2, 7, 14, 22, 30):
                first, second = world.generate(name, level, 101), world.generate(name, level, 202)
                with self.subTest(family=name, level=level):
                    self.assertNotEqual(first.statement, second.statement)
                    self.assertNotEqual(support.spec_of(first), support.spec_of(second))


def _recording_runner(seen: list[list[str]]) -> world.RunCases:  # type: ignore[name-defined]
    def run(inputs: list[JsonValue]) -> list[JsonValue]:
        seen.append([canonical(x) for x in inputs])
        return [None for _ in inputs]

    return run


class RepeatedRuns(unittest.TestCase):
    def test_same_nonce_same_cases_and_other_nonce_other_cases(self) -> None:
        for name in world.families():
            for level in (1, 2, 10, 25):
                task = world.generate(name, level, 3)
                seen: list[list[str]] = []
                for nonce in (7, 7, 8):
                    world.verify(task, _recording_runner(seen), nonce)
                with self.subTest(family=name, level=level):
                    self.assertEqual(seen[0], seen[1])
                    self.assertNotEqual(set(seen[0]), set(seen[2]))
                    self.assertEqual(world.hidden_cases(task, 7), world.hidden_cases(task, 7))

    def test_verdict_repeats_for_the_same_nonce(self) -> None:
        for name in world.families():
            task = world.generate(name, 6, 4)
            solve = support.reference_solver(task)
            flaky = {"calls": 0}

            def half_right(x: JsonValue) -> object:
                flaky["calls"] += 1
                return solve(x) if canonical(x) < "m" else None

            with self.subTest(family=name):
                verdicts = [world.verify(task, support.run_cases_from(half_right), 5) for _ in range(3)]
                self.assertEqual(len({(v.passed, v.cases_passed, v.feedback) for v in verdicts}), 1)


def _tiny_module(name: str = "tiny_echo") -> types.ModuleType:
    module = types.ModuleType(f"fake_{name}")
    module.FAMILY = FamilyDef(  # type: ignore[attr-defined]
        name=name, title="Echo a number plus a seeded offset",
        build_spec=lambda rng, level: rng.randint(1, 9) + 10 * level,
        describe=lambda k: f"`x` is an integer. Return x + {k}.",
        make_input=lambda k, rng: rng.randint(-1000, 1000),
        reference=lambda k, x: int(x) + k,  # type: ignore[arg-type]
        difficulty=lambda k: float(k),
    )
    return module


class ReservedFamilies(unittest.TestCase):
    def test_kinds_split_the_families(self) -> None:
        everything = world.families()
        self.assertEqual(world.families(kind="all"), everything)
        self.assertEqual(set(world.families(kind="reserved")), RESERVED)
        self.assertEqual(set(world.families(kind="practice")), set(everything) - RESERVED - LEDGER_ONLY)
        for name in RESERVED:
            self.assertTrue(world.family_def(name).reserved)

    def test_unknown_kind_is_a_typed_error(self) -> None:
        with self.assertRaises(world.WorldError) as ctx:
            world.families(kind="exam")
        self.assertIn("practice", str(ctx.exception))

    def test_registered_family_enters_reserved_and_works(self) -> None:
        name = world.register_family(_tiny_module())
        self.addCleanup(world.unregister_family, name)
        self.assertIn(name, world.families(kind="reserved"))
        self.assertNotIn(name, world.families(kind="practice"))
        task = world.generate(name, 2, 5)
        verdict = world.verify(task, support.run_cases_from(support.reference_solver(task)), 1)
        self.assertTrue(verdict.passed, verdict.feedback)

    def test_registered_family_may_be_practice_when_asked(self) -> None:
        name = world.register_family(_tiny_module("tiny_practice"), reserved=False)
        self.addCleanup(world.unregister_family, name)
        self.assertIn(name, world.families(kind="practice"))

    def test_bad_modules_are_refused_with_a_clear_error(self) -> None:
        no_family = types.ModuleType("fake_empty")
        wrong_type = types.ModuleType("fake_wrong")
        wrong_type.FAMILY = {"name": "x"}  # type: ignore[attr-defined]
        broken = _tiny_module("tiny_broken")
        broken.FAMILY = FamilyDef(**{**broken.FAMILY.__dict__, "reference": lambda k, x: object()})  # type: ignore[attr-defined]
        taken = _tiny_module("codec")
        for module, needle in ((no_family, "FAMILY"), (wrong_type, "FamilyDef"), (broken, "JSON"),
                               (taken, "already")):
            with self.subTest(module=module.__name__), self.assertRaises(world.FamilyRegistrationError) as ctx:
                world.register_family(module)
            self.assertIn(needle, str(ctx.exception))
        self.assertNotIn("tiny_broken", world.families())


if __name__ == "__main__":
    unittest.main()
