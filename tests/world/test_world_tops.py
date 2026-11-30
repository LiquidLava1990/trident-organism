"""Every family's top level is proven, not chosen (P-56): above the densely checked levels its structure still grows
in sampled windows and at the top itself, its reference solver passes every hidden case at the top well inside the time
limit, and the levels a live organism may already hold generate exactly the tasks they always did."""

from __future__ import annotations

import hashlib
import time
import unittest

try:
    from . import support
    from .alt_impls import alt_grid_cost, alt_simulation, alt_stack
    from .test_world_levels import DENSE_TOP, STRUCTURE, STRUCTURE_SEEDS
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]
    from alt_impls import alt_grid_cost, alt_simulation, alt_stack  # type: ignore[no-redef]
    from test_world_levels import DENSE_TOP, STRUCTURE, STRUCTURE_SEEDS  # type: ignore[no-redef]

from core.world import graph_search, stack_lang, step_simulation  # noqa: E402
from core.world.engine import build_spec, canonical, rng_for  # noqa: E402

world = support.world
WINDOW = 4  # levels L..L+3: never drops, and L+3 is above L (the 3-level growth rule)
SAMPLE_EVERY = 30  # above DENSE_TOP a window starts every this many levels, plus the window ending at the top
TIME_SHARE = 0.1  # the reference solver must grade a whole hidden set in this share of the task's time limit
SAMPLED_SEEDS = STRUCTURE_SEEDS[:2]  # fewer than the dense range: the slow generators cost seconds a spec up there
TOP_SEEDS = SAMPLED_SEEDS  # the same seeds, so the top's specs come from the spec cache
PROVEN = ("codec", "graph_search", "long_spec", "record_parsing", "stack_lang", "state_machine", "step_simulation",
          "table_queries", "text_transforms", "staged_build")
# sha256 of the statements and hidden cases (nonce 5) at levels 1, 12 and 30, seed 1, before P-56 raised any top
UNCHANGED_TO_DENSE_TOP = {
    "codec": "6d150f8cfbfc2e15",
    "graph_search": "668c1b0c72d7bac1",
    "long_spec": "d71f00839906048a",
    "record_parsing": "0212610731cdaaa4",
    "stack_lang": "58f9f0067015477c",
    "state_machine": "e41a04a6ba608d43",
    "step_simulation": "e3668194fbc6e8b5",
    "table_queries": "fa1d237c33d4589f",
    "text_transforms": "beb6bc740153c33f",
    "staged_build": "a5a1faeba9efd4ed",
}


def top_of(name: str) -> int:
    return world.family_def(name).top_level


def window_starts(top: int) -> list[int]:
    """The first level of every sampled window above the dense range, the last one ending at the top."""
    sampled = range(DENSE_TOP - WINDOW + 2, top - WINDOW + 1, SAMPLE_EVERY)
    return sorted({*sampled, top - WINDOW + 1})


def structure_window(name: str, start: int) -> list[int]:
    """The smallest structural size over SAMPLED_SEEDS, for levels start..start+WINDOW-1."""
    definition = world.family_def(name)
    return [min(STRUCTURE[name](build_spec(definition, level, seed)) for seed in SAMPLED_SEEDS)
            for level in range(start, start + WINDOW)]


def expanded(spec: stack_lang.StackSpec, program: str) -> str:
    """The program with every defined word written out as a block of the words it runs."""
    defined = dict(spec.macros)

    def words(token: str) -> list[str]:
        if token not in defined:
            return [token]
        return [spec.open_word, *(word for part in defined[token] for word in words(part)), spec.close_word]

    return " ".join(word for token in program.split() for word in words(token))


def high_specs[S](family: object, name: str) -> list[tuple[S, object]]:
    """(spec, input rng) at a few levels above DENSE_TOP, up to the family's top: where P-56 changed its generator."""
    levels = (DENSE_TOP + 3, (DENSE_TOP + top_of(name)) // 2, top_of(name))
    return [(family.build_spec(rng_for("x", level), level), rng_for("in", level))  # type: ignore[attr-defined]
            for level in levels]


def digest_to_dense_top(name: str) -> str:
    digest = hashlib.sha256()
    for level in (1, 12, DENSE_TOP):
        task = world.generate(name, level, 1)
        digest.update(task.statement.encode("utf-8"))
        digest.update(canonical([[x, y] for x, y in world.hidden_cases(task, 5)]).encode("utf-8"))
    return digest.hexdigest()[:16]


class TopLevels(unittest.TestCase):
    def test_every_family_has_a_top_no_lower_than_the_old_cap(self) -> None:
        for name in world.families():
            with self.subTest(family=name):
                self.assertIsInstance(top_of(name), int)
                self.assertGreaterEqual(top_of(name), DENSE_TOP, "a saved level up to the old cap must stay valid")

    def test_the_proven_families_rise_past_the_old_cap(self) -> None:
        for name in PROVEN:
            with self.subTest(family=name):
                self.assertGreater(top_of(name), DENSE_TOP)

    def test_structure_keeps_growing_up_to_each_top(self) -> None:
        for name in PROVEN:
            for start in window_starts(top_of(name)):
                with self.subTest(family=name, levels=f"{start}..{start + WINDOW - 1}"):
                    sizes = structure_window(name, start)
                    self.assertEqual(sizes, sorted(sizes), f"drops: {sizes}")
                    self.assertLess(sizes[0], sizes[-1], f"flat: {sizes}")

    def test_the_reference_passes_at_the_top_with_clear_margin(self) -> None:
        for name in PROVEN:
            for seed in TOP_SEEDS:
                task = world.generate(name, top_of(name), seed)
                started = time.perf_counter()
                verdict = world.verify(task, support.run_cases_from(support.reference_solver(task)), 3)
                took = time.perf_counter() - started
                with self.subTest(family=name, seed=seed):
                    self.assertTrue(verdict.passed, verdict.feedback)
                    self.assertLess(took, task.time_limit_s * TIME_SHARE, f"{took:.2f} s of {task.time_limit_s:g} s")

    def test_levels_up_to_the_old_cap_generate_the_same_tasks(self) -> None:
        for name, expected in UNCHANGED_TO_DENSE_TOP.items():
            with self.subTest(family=name):
                self.assertEqual(digest_to_dense_top(name), expected)


class ChangedGeneratorsCrossCheck(unittest.TestCase):
    """Above DENSE_TOP the grown generators still agree with the independent implementations in alt_impls."""

    def test_defined_words_run_as_their_blocks(self) -> None:
        for spec, rng in high_specs(stack_lang.FAMILY, "stack_lang"):
            self.assertTrue(spec.macros)
            for _ in range(4):
                program = str(stack_lang.make_input(spec, rng))  # type: ignore[arg-type]
                self.assertEqual(stack_lang.reference(spec, program), alt_stack(spec, expanded(spec, program)), program)

    def test_extra_terrain_costs_what_it_says(self) -> None:
        for spec, rng in high_specs(graph_search.FAMILY, "graph_search"):
            self.assertGreater(len(spec.terrain), len(graph_search.TERRAIN_SYMBOLS))
            x = graph_search.make_input(spec, rng)  # type: ignore[arg-type]
            self.assertEqual(graph_search.reference(spec, x), alt_grid_cost(spec, x["grid"]), x)  # type: ignore[index]

    def test_bigger_grids_simulate_alike(self) -> None:
        self.assertGreater(step_simulation.grid_size(top_of("step_simulation")), step_simulation.MAX_SIZE)
        for spec, rng in high_specs(step_simulation.FAMILY, "step_simulation"):
            x = step_simulation.make_input(spec, rng)  # type: ignore[arg-type]
            self.assertEqual(step_simulation.reference(spec, x), alt_simulation(spec, x))


if __name__ == "__main__":
    unittest.main()
