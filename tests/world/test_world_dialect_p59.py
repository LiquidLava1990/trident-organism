"""Dialect revision P59 (P-59): one hidden distribution for every signature of an item, office readings for validator
families, an admission deadline, the revision in the task id, and excluded families. Probe families only: the real
families are covered by test_world_dialect_coverage."""

from __future__ import annotations

import time
import types
import unittest
from dataclasses import dataclass, field, replace
from unittest import mock

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

from core.world import dialects, engine  # noqa: E402
from core.world.common import is_wrong  # noqa: E402
from core.world.engine import (  # noqa: E402
    WRONG_ANSWER, WRONG_TYPE, DialectHooks, FamilyDef, JsonValue, TaskMismatchError, build_spec, rng_for,
)

world = support.world
K = 2
SEED = 11
WORKED = "## Worked examples"
A, B, BOTH = frozenset({"a"}), frozenset({"b"}), frozenset({"a", "b"})


@dataclass(frozen=True)
class LeakySpec:
    mechanisms: frozenset[str]


def _leaky_reference(spec: LeakySpec, x: JsonValue) -> JsonValue:
    """p + q, + 1 for odd p under rule a, + 10 for odd q under rule b: x shows which rules bind."""
    p, q = int(x["p"]), int(x["q"])  # type: ignore[call-overload, index]
    return p + q + (1 if "a" in spec.mechanisms and p % 2 else 0) + (10 if "b" in spec.mechanisms and q % 2 else 0)


LEAKY = FamilyDef(
    name="p59_leaky_probe", title="P59 leaky probe",
    build_spec=lambda rng, level: LeakySpec(frozenset({"base", "a", "b"})),
    describe=lambda spec: "Return p + q; rule a adds 1 when p is odd; rule b adds 10 when q is odd.",
    make_input=lambda spec, rng: {"p": rng.randrange(1000), "q": rng.randrange(1000)},
    reference=_leaky_reference, difficulty=lambda spec: 1.0, example_count=lambda level: 1,
)


@dataclass(frozen=True)
class ReadingSpec:
    mechanisms: frozenset[str]
    office: frozenset[str] = field(default=frozenset())


def _window(x: int) -> int:
    return 3 if x % 5 == 0 else 6


def _meets(spec: ReadingSpec, y: int) -> bool:
    """Rule a: y even (read: odd). Rule b: y a multiple of 3 (read: 1 more than a multiple of 3)."""
    parity = (y % 2 == 1) if "a" in spec.office else (y % 2 == 0)
    triple = (y % 3 == 1) if "b" in spec.office else (y % 3 == 0)
    return ("a" not in spec.mechanisms or parity) and ("b" not in spec.mechanisms or triple)


def _reading_reference(spec: ReadingSpec, x: JsonValue) -> JsonValue:
    """The least y from x within its window that meets every rule as this office reads it; None when none does."""
    start = int(x)  # type: ignore[call-overload]
    return next((y for y in range(start, start + _window(start)) if _meets(spec, y)), None)


def _reading_check(spec: ReadingSpec, x: JsonValue, expected: JsonValue, got: JsonValue) -> str | None:
    if not isinstance(got, int) or isinstance(got, bool):
        return WRONG_TYPE
    start = int(x)  # type: ignore[call-overload]
    return None if start <= got < start + _window(start) and _meets(spec, got) else WRONG_ANSWER


READING = FamilyDef(
    name="p59_reading_probe", title="P59 reading probe",
    build_spec=lambda rng, level: ReadingSpec(frozenset({"base", "a", "b"})),
    describe=lambda spec: "Return some y from x up to its window; rule a: y even; rule b: y a multiple of 3.",
    make_input=lambda spec, rng: rng.randrange(1000), reference=_reading_reference, difficulty=lambda spec: 1.0,
    check=_reading_check, example_count=lambda level: 1,
    dialect=DialectHooks(deviate=lambda spec, dropped: replace(spec, office=frozenset(dropped)),
                         readings={"a": "y is odd.", "b": "y is 1 more than a multiple of 3."}),
)

EXCLUDED = replace(LEAKY, name="p59_excluded_probe", dialect=DialectHooks(excluded="the probe says so"))


def _register(test: unittest.TestCase, family: FamilyDef[object]) -> None:
    module = types.ModuleType(f"{family.name}_module")
    module.FAMILY = family  # type: ignore[attr-defined]
    module.DROPPABLE = frozenset({"a", "b"})  # type: ignore[attr-defined]
    world.register_family(module)
    test.addCleanup(world.unregister_family, family.name)


def _office_solver(family: str, dropped: frozenset[str]) -> support.Solver:
    definition = world.family_def(family)
    spec = dialects.office_spec(family, 1, SEED, dropped, dialects.P59)
    return lambda x: definition.reference(spec, x)


class P59LeakyTests(unittest.TestCase):
    def setUp(self) -> None:
        _register(self, LEAKY)
        _register(self, EXCLUDED)

    def test_hidden_inputs_are_the_same_for_every_signature(self) -> None:
        tasks = {dropped: dialects.issue(LEAKY.name, 1, dropped, SEED, K, revision=dialects.P59) for dropped in (A, B)}
        inputs = {dropped: [x for x, _ in dialects.hidden_cases(task, dropped, K, 3, revision=dialects.P59)]
                  for dropped, task in tasks.items()}
        self.assertEqual(len(inputs[A]), LEAKY.hidden_count(1))
        self.assertEqual(inputs[A], inputs[B])

    def test_x_only_solver_can_only_guess_at_p59(self) -> None:
        """At P57 x says which rules bind: a solver of x alone passes more than one signature's worth of hidden cases
        over the item's signatures. At P59 every hidden x is the same for each, so it can only guess one of them."""
        totals = {}
        for revision in (dialects.P57, dialects.P59):
            admitted = [d for d in (A, B, BOTH) if dialects.admission_problem(LEAKY.name, 1, d, SEED, K, revision=revision) is None]
            self.assertEqual(len(admitted), 3, revision)
            passes = [dialects.x_only_passes(dialects.issue(LEAKY.name, 1, d, SEED, K, revision=revision), d, K, 0, revision=revision)
                      for d in admitted]
            totals[revision] = sum(passes)
        cases = LEAKY.hidden_count(1)
        self.assertGreater(totals[dialects.P57], cases)
        self.assertLessEqual(totals[dialects.P59], cases)

    def test_deadline_refuses_with_timeout_prefix(self) -> None:
        problem = dialects.admission_problem(LEAKY.name, 1, A, SEED, K, revision=dialects.P59, deadline=time.monotonic())
        self.assertTrue(str(problem).startswith(dialects.ADMISSION_TIMEOUT), problem)

    def test_revision_in_task_id_and_checked(self) -> None:
        old = dialects.issue(LEAKY.name, 1, A, SEED, K)
        new = dialects.issue(LEAKY.name, 1, A, SEED, K, revision=dialects.P59)
        self.assertNotEqual(old.task_id, new.task_id)
        self.assertEqual(old.task_id, dialects.dialect_task_id(LEAKY.name, 1, SEED))
        with self.assertRaises(TaskMismatchError):
            dialects.verify(new, A, K, support.run_cases_from(lambda x: 0), 1, revision=dialects.P57)

    def test_excluded_family_has_no_p59_dialect(self) -> None:
        self.assertIsNone(dialects.dialect_level(EXCLUDED.name, 1, revision=dialects.P59))
        self.assertEqual(dialects.signatures(EXCLUDED.name, 1, K, revision=dialects.P59), [])
        self.assertEqual(dialects.dialect_level(EXCLUDED.name, 1), 1)

    def test_examples_are_cached(self) -> None:
        task = dialects.issue(LEAKY.name, 1, A, SEED, K, revision=dialects.P59)
        dialects.clear_caches()
        with mock.patch.object(dialects, "example_inputs", wraps=engine.example_inputs) as drawn:
            for nonce in (1, 2):
                dialects.verify(task, A, K, support.run_cases_from(lambda x: 0), nonce, revision=dialects.P59)
        self.assertEqual(drawn.call_count, 1)


class P59ReadingTests(unittest.TestCase):
    def setUp(self) -> None:
        _register(self, READING)

    def test_keep_rule_needs_every_candidate(self) -> None:
        """Some drawn inputs are sound for ignoring a but have no answer when both are read: none is ever hidden."""
        definition = world.family_def(READING.name)
        base = build_spec(definition, 1, SEED)
        offices = {d: dialects.office_spec(READING.name, 1, SEED, d, dialects.P59) for d in (A, B, BOTH)}

        def sound(d: frozenset[str], x: JsonValue) -> bool:
            answer = definition.reference(offices[d], x)
            return not is_wrong(definition.check, offices[d], x, answer, answer)

        rng = rng_for("p59 keep rule")
        drawn = [definition.make_input(base, rng) for _ in range(300)]
        self.assertTrue(any(sound(A, x) and not sound(BOTH, x) for x in drawn), "the probe draws such inputs")
        task = dialects.issue(READING.name, 1, A, SEED, K, revision=dialects.P59)
        hidden = [x for nonce in range(4) for x, _ in dialects.hidden_cases(task, A, K, nonce, revision=dialects.P59)]
        self.assertTrue(hidden)
        self.assertTrue(all(sound(d, x) for x in hidden for d in offices))

    def test_readings_note_lists_every_rule_and_never_names_d(self) -> None:
        texts = [dialects.issue(READING.name, 1, d, SEED, K, revision=dialects.P59).statement.split(WORKED)[0] for d in (A, B)]
        self.assertEqual(texts[0], texts[1])
        self.assertIn("reads at least 1 and at most 2 of the rules above its own way", texts[0])
        self.assertIn("y is odd.", texts[0])
        self.assertIn("y is 1 more than a multiple of 3.", texts[0])

    def test_all_readings_solver_earns_nothing(self) -> None:
        admitted = 0
        for dropped in (A, B):
            if dialects.admission_problem(READING.name, 1, dropped, SEED, K, revision=dialects.P59) is not None:
                continue
            admitted += 1
            task = dialects.issue(READING.name, 1, dropped, SEED, K, revision=dialects.P59)
            run = support.run_cases_from(_office_solver(READING.name, BOTH))
            verdict = dialects.verify(task, dropped, K, run, 1, revision=dialects.P59)
            self.assertLessEqual(verdict.cases_passed, verdict.baseline, dropped)
            own = dialects.verify(task, dropped, K, support.run_cases_from(_office_solver(READING.name, dropped)), 1,
                                  revision=dialects.P59)
            self.assertTrue(own.passed, own.feedback)
        self.assertEqual(admitted, 2)


if __name__ == "__main__":
    unittest.main()
