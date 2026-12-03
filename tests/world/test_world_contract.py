"""The World contract (DESIGN.md section 9): determinism, freshness, hidden verification, levels."""

from __future__ import annotations

import dataclasses
import importlib
import re
import unittest
from typing import Callable

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

try:
    from .breadth_cases import BREADTH
except ImportError:  # discovered as a top-level module
    from breadth_cases import BREADTH  # type: ignore[no-redef]

from core.world import codec, program_repair, scheduling  # noqa: E402
from core.world.engine import JsonValue, WorldTask, canonical, example_inputs  # noqa: E402

world = support.world
SEEDS = (1, 2, 3)
LEVELS = (1, 3, 8)
NONCES = (0, 4242)


def _replace(task: WorldTask, **changes: object) -> support.Solver:
    definition = world.family_def(task.family)
    spec = dataclasses.replace(support.spec_of(task), **changes)  # type: ignore[type-var]
    return lambda x: definition.reference(spec, x)


def _defaults_to_null(task: WorldTask) -> support.Solver:
    spec = support.spec_of(task)
    solve = support.reference_solver(task)
    defaults = {f.name: f.default for f in spec.fields}  # type: ignore[attr-defined]
    return lambda x: [{k: (None if v == defaults[k] else v) for k, v in r.items()} for r in solve(x)]  # type: ignore[union-attr]


def _greedy_schedule(task: WorldTask) -> support.Solver:
    spec = support.spec_of(task)

    def solve(x: JsonValue) -> JsonValue:
        inst = scheduling._instance(spec, x)  # noqa: SLF001 - test reaches the family's own parser
        durations = {job.name: job.p for job in inst.jobs}
        done: dict[str, int] = {}
        prev, prev_end = None, 0
        while len(done) < len(inst.jobs):
            job = min(j for j in inst.jobs if j.name not in done and inst.preds[j.name] <= set(done))
            start = scheduling.place(inst, job, prev, prev_end, {n: done[n] + durations[n] for n in done})
            done[job.name], prev, prev_end = start, job, start + job.p
        return done

    return solve


def _flip_first_order(task: WorldTask) -> support.Solver:
    spec = support.spec_of(task)
    order = list(spec.order)  # type: ignore[attr-defined]
    order[0] = (order[0][0], not order[0][1])
    return _replace(task, order=tuple(order))


def _long_spec_missing_rule(task: WorldTask) -> support.Solver:
    spec = support.spec_of(task)
    rules = spec.rules  # type: ignore[attr-defined]
    drop = next(r for r in ("shipping", "bulk", "bogo", "sale", "tax", "tier", "loyalty", "coupon",
                            "cheapest_free", "cap") if r in rules)
    return _replace(task, rules=rules - {drop})


def _codec_missing_step(task: WorldTask) -> support.Solver:
    spec = support.spec_of(task)
    steps = [s for s in spec.steps if s[0] != "checksum"]  # type: ignore[attr-defined]
    keep = tuple(s for s in spec.steps if s is not steps[-1])  # type: ignore[attr-defined]
    return _replace(task, steps=keep)


def _buggy_program(task: WorldTask) -> support.Solver:
    spec = support.spec_of(task)
    return support.load_solve(program_repair.render_code(spec, spec.faults))  # type: ignore[arg-type, attr-defined]


def _plain_grid(task: WorldTask) -> support.Solver:
    spec = support.spec_of(task)
    flat = {s: 1 for s in spec.terrain}  # type: ignore[attr-defined]
    return _replace(task, twists=frozenset(), terrain=flat, diagonal=not spec.diagonal)  # type: ignore[attr-defined]


def _last_rule_ignored(task: WorldTask) -> support.Solver:
    """A breadth-family solver that ignores (or misreads) the last stated rule."""
    rule_variants = importlib.import_module(f"core.world.{task.family}").rule_variants
    variant = rule_variants(support.spec_of(task))[-1][1]
    definition = world.family_def(task.family)
    return lambda x: definition.reference(variant, x)


def _rotated_memory(task: WorldTask) -> support.Solver:
    """A long_memory solver that confuses entities: every value moved to the next fact of its dossier."""
    spec = support.spec_of(task)

    def shift(dossier: object) -> object:
        facts = dossier.facts  # type: ignore[attr-defined]
        moved = [fact.value for fact in facts[1:] + facts[:1]]
        return dataclasses.replace(dossier, facts=tuple(dataclasses.replace(fact, value=value) for fact, value in zip(facts, moved)))  # type: ignore[type-var]

    return _replace(task, referenced=tuple(shift(dossier) for dossier in spec.referenced))  # type: ignore[attr-defined]


SUBTLY_WRONG: dict[str, Callable[[WorldTask], support.Solver]] = {
    **{name: _last_rule_ignored for name in BREADTH},
    "codec": _codec_missing_step,
    "graph_search": _plain_grid,
    "long_spec": _long_spec_missing_rule,
    "long_memory": _rotated_memory,
    "program_repair": _buggy_program,
    "record_parsing": _defaults_to_null,
    "rule_induction": lambda t: _replace(t, steps=support.spec_of(t).steps[:-1]),  # type: ignore[attr-defined]
    "scheduling": _greedy_schedule,
    "staged_build": lambda t: _replace(t, rules=support.spec_of(t).rules[1:]),  # type: ignore[attr-defined]
    "stack_lang": lambda t: _replace(t, sub_top_first=not support.spec_of(t).sub_top_first),  # type: ignore[attr-defined]
    "state_machine": lambda t: _replace(t, rules=tuple(
        dataclasses.replace(r, guard=None) for r in support.spec_of(t).rules)),  # type: ignore[attr-defined]
    "step_simulation": lambda t: _replace(
        t, boundary="dead" if support.spec_of(t).boundary != "dead" else "wrap"),  # type: ignore[attr-defined]
    "table_queries": _flip_first_order,
    "text_transforms": lambda t: _replace(t, steps=support.spec_of(t).steps[:-1]),  # type: ignore[attr-defined]
}


def _first_example_output(task: WorldTask) -> JsonValue:
    definition = world.family_def(task.family)
    spec = support.spec_of(task)
    return definition.reference(spec, example_inputs(definition, spec, task.level, task.seed)[0])


class ApiTests(unittest.TestCase):
    def test_families_stable_sorted_and_at_least_ten(self) -> None:
        names = world.families()
        self.assertEqual(names, sorted(names))
        self.assertEqual(names, world.families())
        self.assertGreaterEqual(len(names), 10)
        self.assertEqual(set(names), set(SUBTLY_WRONG))

    def test_unknown_family_is_typed_error(self) -> None:
        with self.assertRaises(world.UnknownFamilyError) as ctx:
            world.generate("no_such_family", 1, 1)
        self.assertIn("Use one of", str(ctx.exception))

    def test_bad_levels_and_seeds_are_typed_errors(self) -> None:
        for level in (0, -1, True, 1.5, "2"):
            with self.subTest(level=level), self.assertRaises(world.InvalidLevelError):
                world.generate("codec", level, 1)  # type: ignore[arg-type]
        with self.assertRaises(world.InvalidSeedError):
            world.generate("codec", 1, "7")  # type: ignore[arg-type]
        self.assertTrue(issubclass(world.WorldError, support.world.engine.SeedError))

    def test_edited_task_is_refused(self) -> None:
        task = world.generate("codec", 2, 5)
        forged = dataclasses.replace(task, seed=6)
        with self.assertRaises(world.TaskMismatchError):
            world.verify(forged, support.run_cases_from(lambda x: x), 0)

    def test_broken_runner_fails_without_crashing(self) -> None:
        task = world.generate("text_transforms", 1, 1)

        def explode(inputs: list[JsonValue]) -> list[JsonValue]:
            raise RuntimeError("runner down")

        for runner in (explode, lambda inputs: [], lambda inputs: "nope"):
            verdict = world.verify(task, runner, 1)  # type: ignore[arg-type]
            self.assertFalse(verdict.passed)
            self.assertEqual(verdict.cases_passed, 0)

    def test_timeout_and_error_markers_are_named(self) -> None:
        task = world.generate("stack_lang", 2, 3)
        verdict = world.verify(task, lambda xs: [{"__error__": "timeout"} for _ in xs], 0)
        self.assertIn("timeout", verdict.feedback)
        self.assertFalse(verdict.passed)


class FamilyTests(unittest.TestCase):
    def test_same_arguments_same_task(self) -> None:
        for name in world.families():
            with self.subTest(family=name):
                self.assertEqual(world.generate(name, 3, 17), world.generate(name, 3, 17))
                task = world.generate(name, 3, 17)
                self.assertEqual(world.hidden_cases(task, 5), world.hidden_cases(task, 5))
                self.assertNotEqual(world.hidden_cases(task, 5), world.hidden_cases(task, 6))

    def test_different_seeds_different_specifications(self) -> None:
        for name in world.families():
            with self.subTest(family=name):
                statements = [world.generate(name, 3, seed).statement for seed in range(1, 7)]
                self.assertEqual(len(set(statements)), len(statements))
                if name == "rule_induction":
                    continue  # the rule lives only in the examples by design
                specs = {s[s.index("## Specification"):s.index("## Worked examples")] for s in statements}
                self.assertEqual(len(specs), len(statements))

    def test_memorised_answer_fails_another_seed(self) -> None:
        for name in world.families():
            for seed in range(1, 7):
                with self.subTest(family=name, seed=seed):
                    other = world.generate(name, 3, seed + 1)
                    memorised = support.reference_solver(world.generate(name, 3, seed))
                    self.assertFalse(world.verify(other, support.run_cases_from(memorised), 1).passed)

    def test_reference_passes(self) -> None:
        for name in world.families():
            for level in LEVELS:
                for seed in SEEDS:
                    task = world.generate(name, level, seed)
                    for nonce in NONCES:
                        with self.subTest(family=name, level=level, seed=seed, nonce=nonce):
                            verdict = world.verify(task, support.run_cases_from(support.reference_solver(task)), nonce)
                            self.assertTrue(verdict.passed, verdict.feedback)
                            self.assertEqual(verdict.cases_passed, verdict.cases_total)

    def test_wrong_solutions_fail(self) -> None:
        for name in world.families():
            for level in (2, 3, 8):
                for seed in range(1, 7):
                    task = world.generate(name, level, seed)
                    constant = _first_example_output(task)
                    with self.subTest(family=name, level=level, seed=seed, kind="constant"):
                        verdict = world.verify(task, support.run_cases_from(lambda x: constant), 3)
                        self.assertFalse(verdict.passed)
                    with self.subTest(family=name, level=level, seed=seed, kind="subtle"):
                        solver = SUBTLY_WRONG[name](task)
                        verdict = world.verify(task, support.run_cases_from(solver), 3)
                        self.assertFalse(verdict.passed)

    def test_crashing_and_wrong_type_solutions_fail_cleanly(self) -> None:
        def crash(x: JsonValue) -> JsonValue:
            raise ValueError("boom")

        for name in world.families():
            task = world.generate(name, 2, 9)
            with self.subTest(family=name, kind="raises"):
                verdict = world.verify(task, support.run_cases_from(crash), 1)
                self.assertEqual((verdict.passed, verdict.cases_passed), (False, 0))
                self.assertIn("error", verdict.feedback)
            with self.subTest(family=name, kind="wrong type"):
                verdict = world.verify(task, support.run_cases_from(lambda x: 3.5), 1)
                self.assertEqual((verdict.passed, verdict.cases_passed), (False, 0))
            with self.subTest(family=name, kind="not json"):
                verdict = world.verify(task, lambda xs: [object() for _ in xs], 1)  # type: ignore[misc]
                self.assertEqual((verdict.passed, verdict.cases_passed), (False, 0))
                self.assertIn("wrong type", verdict.feedback)

    def test_nothing_hidden_in_statement_or_feedback(self) -> None:
        for name in world.families():
            for level in (3, 8):
                task = world.generate(name, level, 21)
                cases = world.hidden_cases(task, 77)
                shown = support.shown_outputs(task)
                verdict = world.verify(task, support.run_cases_from(lambda x: None), 77)
                self.assertRegex(verdict.feedback, r"^Passed \d+ of \d+ hidden cases\.")
                for x, want in cases:
                    with self.subTest(family=name, level=level):
                        self._assert_absent(task.statement, x, 8)
                        if canonical(want) not in shown:
                            self._assert_absent(task.statement, want, 8)
                        self._assert_absent(verdict.feedback, x, 3)
                        self._assert_absent(verdict.feedback, want, 3)

    def _assert_absent(self, text: str, value: JsonValue, min_len: int) -> None:
        for form in support.visible_forms(value):
            if len(form) >= min_len:
                self.assertNotIn(form, text)

    def test_difficulty_rises_with_level(self) -> None:
        for name in world.families():
            definition = world.family_def(name)
            means = []
            for level in (1, 3, 8, 15):
                scores = [definition.difficulty(support.world.engine.build_spec(definition, level, s)) for s in range(8)]
                means.append(sum(scores) / len(scores))
            with self.subTest(family=name, means=means):
                self.assertEqual(means, sorted(means))
                self.assertLess(means[0], means[1])
                self.assertLess(means[1], means[2])

    def test_high_levels_stay_valid(self) -> None:
        for name in world.families():
            task = world.generate(name, 25, 8)
            with self.subTest(family=name):
                verdict = world.verify(task, support.run_cases_from(support.reference_solver(task)), 2)
                self.assertTrue(verdict.passed, verdict.feedback)

    def test_statement_is_actionable(self) -> None:
        for name in world.families():
            task = world.generate(name, 4, 2)
            with self.subTest(family=name):
                for needle in ("solution.py", "solve(x)", "## Specification", "Example 1", "seconds"):
                    self.assertIn(needle, task.statement)
                self.assertGreater(task.time_limit_s, 0)
                self.assertIsNone(re.search("[\u2013\u2014]", task.statement))


class SpotChecks(unittest.TestCase):
    """Family-specific guarantees the generic tests do not reach."""

    def test_scheduling_checker_accepts_any_optimal_and_rejects_invalid(self) -> None:
        task = world.generate("scheduling", 3, 4)
        spec = support.spec_of(task)
        for x, want in world.hidden_cases(task, 2):
            zeros = {k: 0 for k in want}  # type: ignore[union-attr]
            self.assertIsNone(scheduling.check(spec, x, want, want))  # type: ignore[arg-type]
            if len(zeros) > 1:
                self.assertEqual(scheduling.check(spec, x, want, zeros), "invalid output")  # type: ignore[arg-type]

    def test_codec_rejects_corruption(self) -> None:
        for seed in range(30):
            task = world.generate("codec", 6, seed)
            spec = support.spec_of(task)
            if not any(k == "checksum" for k, _ in spec.steps):  # type: ignore[attr-defined]
                continue
            encoded = codec.encode(spec, "hello  world")  # type: ignore[arg-type]
            body, sep, check = encoded.rpartition(spec.checksum_sep)  # type: ignore[attr-defined]
            broken = ("z" if body[0] != "z" else "y") + body[1:] + sep + check
            self.assertIsNone(codec.decode(spec, broken))  # type: ignore[arg-type]
            return
        self.fail("no codec spec with a checksum in 30 seeds")


if __name__ == "__main__":
    unittest.main()
