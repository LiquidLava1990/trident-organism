"""Dialects (P-57 Part 3, "deviant manuals"): a family's manual with a hidden set of stated rules the office ignores.
Only induction from the examples pays: the practice solver scores 0, the deviant reference scores all, nothing names
the ignored rules, and an item whose rules the examples cannot tell apart is never issued."""

from __future__ import annotations

import types
import unittest
from dataclasses import dataclass
from unittest import mock

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

from core.world import dialects  # noqa: E402
from core.world.common import without  # noqa: E402
from core.world.engine import FamilyDef, JsonValue, WorldTask, build_spec, example_inputs  # noqa: E402

world = support.world
K = 2
SEED = 11
WORKED = "## Worked examples"


def _solver(task: WorldTask, dropped: frozenset[str]) -> support.Solver:
    """The family's reference on the base spec with `dropped` ignored (none: the practice solver)."""
    definition = world.family_def(task.family)
    spec = without(build_spec(definition, task.level, task.seed), dropped)  # type: ignore[type-var]
    return lambda x: definition.reference(spec, x)


LEVELS_TRIED = 4  # the dialect level and the next three steps of three levels
SIGNATURES_TRIED = 4  # the smallest signatures at each


def _first_admissible(family: str) -> tuple[int, frozenset[str]] | None:
    """The first fair item of family over a few levels and signatures; None when admission refuses every one."""
    start = dialects.dialect_level(family, 1)
    assert start is not None
    top = world.family_def(family).top_level
    for level in range(start, min(top, start + 3 * (LEVELS_TRIED - 1)) + 1, 3):
        for dropped in dialects.signatures(family, level, K)[:SIGNATURES_TRIED]:
            if dialects.admission_problem(family, level, dropped, SEED, K) is None:
                return level, dropped
    return None


def _one_answer_fits(family: str) -> bool:
    """Whether admission refuses family's first dialect because one constant answer passes too many hidden cases."""
    start = dialects.dialect_level(family, 1)
    assert start is not None
    dropped = dialects.signatures(family, start, K)[0]
    return "one constant answer" in str(dialects.admission_problem(family, start, dropped, SEED, K))


class DialectFamilyTests(unittest.TestCase):
    def test_families_with_droppable_rules_give_fair_dialects(self) -> None:
        """A family graded by a checker that accepts any answer meeting its rules can have none: ignoring a rule only
        relaxes them, so the manual's answer still passes and admission refuses the item (constrained_writing). Nor
        can a family whose early dialects one constant answer mostly fits (spec_from_examples_and_text)."""
        names = [name for name in world.families() if world.droppable_rules(name)]
        fair = []
        for name in names:
            with self.subTest(family=name):
                found = _first_admissible(name)
                if found is None:
                    self.assertTrue(world.family_def(name).check is not None or _one_answer_fits(name),
                                    "only a relaxing checker or one-answer dialects leave a family no dialect")
                    continue
                fair.append(name)
                self._check_item(name, *found)
        self.assertGreaterEqual(len(fair), 10, fair)

    def _check_item(self, name: str, level: int, dropped: frozenset[str]) -> None:
        self.assertGreaterEqual(len(world.droppable_rules(name) & build_spec(world.family_def(name), level, SEED).mechanisms), 2)  # type: ignore[attr-defined]
        task = dialects.issue(name, level, dropped, SEED, K)
        self.assertEqual(task, dialects.issue(name, level, dropped, SEED, K), "deterministic")
        practice = dialects.verify(task, dropped, K, support.run_cases_from(_solver(task, frozenset())), 1)
        self.assertEqual(practice.cases_passed, 0, "every hidden case tells the dialect from the manual")
        deviant = dialects.verify(task, dropped, K, support.run_cases_from(_solver(task, dropped)), 1)
        self.assertTrue(deviant.passed, deviant.feedback)
        other = next(item for item in dialects.signatures(name, level, K) if item != dropped)
        twin = dialects.issue(name, level, other, SEED, K)
        self.assertEqual(twin.task_id, task.task_id, "the task id carries no trace of the ignored rules")
        self.assertEqual(twin.statement.split(WORKED)[0], task.statement.split(WORKED)[0], "nor does the text")

    def test_signatures_are_every_subset_up_to_k_smallest_first(self) -> None:
        name = next(name for name in world.families() if len(world.droppable_rules(name)) >= 3)
        level = dialects.dialect_level(name, 30)
        assert level is not None
        active = world.droppable_rules(name) & build_spec(world.family_def(name), level, SEED).mechanisms  # type: ignore[attr-defined]
        found = dialects.signatures(name, level, 2)
        self.assertEqual(len(found), len(active) + len(active) * (len(active) - 1) // 2)
        self.assertEqual([len(item) for item in found], sorted(len(item) for item in found))

    def test_a_family_with_no_droppable_rules_has_no_dialect(self) -> None:
        self.assertIsNone(dialects.dialect_level("codec", 1))
        self.assertEqual(dialects.signatures("codec", 5, 3), [])


@dataclass(frozen=True)
class ProbeSpec:
    mechanisms: frozenset[str]


def _probe_reference(spec: ProbeSpec, x: JsonValue) -> JsonValue:
    """x + 100, + 1 under rule a, + 10 for odd x under rule b: rule b shows on odd inputs only."""
    value = int(x) + 100  # type: ignore[call-overload]
    value += 1 if "a" in spec.mechanisms else 0
    return value + (10 if "b" in spec.mechanisms and int(x) % 2 else 0)  # type: ignore[call-overload]


PROBE = FamilyDef(
    name="dialect_probe", title="Dialect probe", build_spec=lambda rng, level: ProbeSpec(frozenset({"base", "a", "b"})),
    describe=lambda spec: "Return x + 100; rule a adds 1; rule b adds 10 when x is odd.",
    make_input=lambda spec, rng: rng.randrange(1000), reference=_probe_reference, difficulty=lambda spec: 1.0,
    example_count=lambda level: 1,
)


class AdmissionTests(unittest.TestCase):
    def setUp(self) -> None:
        module = types.ModuleType("dialect_probe_module")
        module.FAMILY = PROBE  # type: ignore[attr-defined]
        module.DROPPABLE = frozenset({"a", "b"})  # type: ignore[attr-defined]
        world.register_family(module)
        self.addCleanup(world.unregister_family, PROBE.name)
        self.addCleanup(dialects.clear_caches)  # a test patches WITNESS_TRIES: its examples must not be cached for the next

    def even_example_seed(self) -> int:
        """A seed whose one worked example is even, so it cannot show rule b."""
        definition = world.family_def(PROBE.name)
        spec = build_spec(definition, 1, 0)
        return next(seed for seed in range(200) if int(example_inputs(definition, spec, 1, seed)[0]) % 2 == 0)  # type: ignore[call-overload]

    def test_a_registered_family_brings_its_droppable_rules(self) -> None:
        self.assertEqual(world.droppable_rules(PROBE.name), frozenset({"a", "b"}))
        self.assertEqual(dialects.dialect_level(PROBE.name, 1), 1)

    def test_an_item_the_examples_cannot_tell_apart_is_refused(self) -> None:
        seed = self.even_example_seed()
        with mock.patch.object(dialects, "WITNESS_TRIES", 0):
            problem = dialects.admission_problem(PROBE.name, 1, frozenset({"a"}), seed, 2)
        self.assertIsNotNone(problem)
        self.assertIn("a, b", str(problem))

    def test_witness_examples_make_the_same_item_fair(self) -> None:
        seed = self.even_example_seed()
        self.assertIsNone(dialects.admission_problem(PROBE.name, 1, frozenset({"a"}), seed, 2))
        task = dialects.issue(PROBE.name, 1, frozenset({"a"}), seed, 2)
        self.assertIn("at least 1 and at most 2", task.statement)


if __name__ == "__main__":
    unittest.main()
