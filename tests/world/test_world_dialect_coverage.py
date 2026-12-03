"""P59 dialect coverage (P-59): every family with dialect rules either admits a fair signature at every level its rules
change, from its P59 dialect level to its P59 top, or is excluded with its reason. On each first admitted item the
practice solver scores 0, the office's reference passes every case, the x-only solver can only guess, a second
signature gives the same task id and text, and for a family with readings the all-readings solver earns nothing."""

from __future__ import annotations

import unittest

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

from core.world import dialects  # noqa: E402
from core.world.engine import build_spec  # noqa: E402

world = support.world
P59 = dialects.P59
K = 2
SEEDS = (1, 2, 3)
NONCE = 1
WORKED = "## Worked examples"
EXPECTED_EXCLUDED = frozenset({"negotiation_and_allocation", "planning", "spec_from_examples_and_text", "diagnosis",
                               "long_reading"})
SEED_WIDE = (dialects.NO_TELLING_INPUT, "only ")  # refusals rule U gives every signature at a seed alike


def _dialect_families() -> list[str]:
    return [name for name in world.families() if world.droppable_rules(name) and not world.family_def(name).ledger_only]


def _excluded() -> dict[str, str]:
    hooks = {name: world.family_def(name).dialect for name in _dialect_families()}
    return {name: hook.excluded for name, hook in hooks.items() if hook is not None and hook.excluded}


def _rules(family: str, level: int) -> frozenset[str]:
    return dialects.active_rules(family, level, revision=P59)


def coverage_levels(family: str) -> list[int]:
    """Every level from the family's P59 dialect level to its P59 top where its dialect rules change, and that top."""
    start = dialects.dialect_level(family, 1, revision=P59)
    top = dialects.dialect_level(family, 10 ** 6, revision=P59)
    assert start is not None and top is not None, f"{family} has no P59 dialect level"
    return sorted({start, top, *(level for level in range(start + 1, top + 1) if _rules(family, level) != _rules(family, level - 1))})


def first_admitted(family: str, level: int) -> tuple[int, frozenset[str]] | str:
    """(seed, signature) of the first admitted item, smallest signatures first; the last refusal when none is."""
    problem = "no signature"
    for seed in SEEDS:
        for dropped in dialects.signatures(family, level, K, revision=P59):
            problem = dialects.admission_problem(family, level, dropped, seed, K, revision=P59) or ""
            if not problem:
                return seed, dropped
            if problem.startswith(SEED_WIDE):
                break
    return problem


def _solver(family: str, spec: object) -> support.Solver:
    definition = world.family_def(family)
    return lambda x: definition.reference(spec, x)


def item_problems(family: str, level: int, seed: int, dropped: frozenset[str]) -> list[str]:
    """What is unfair about an admitted item, or nothing."""
    definition = world.family_def(family)
    task = dialects.issue(family, level, dropped, seed, K, revision=P59)

    def passed(spec: object) -> tuple[int, int, int]:
        verdict = dialects.verify(task, dropped, K, support.run_cases_from(_solver(family, spec)), NONCE, revision=P59)
        return verdict.cases_passed, verdict.cases_total, verdict.baseline

    found = []
    if passed(build_spec(definition, level, seed))[0]:
        found.append("the practice solver passes a case")
    office, total, baseline = passed(dialects.office_spec(family, level, seed, dropped, P59))
    if office != total:
        found.append(f"the office's reference passes {office} of {total}")
    scores = dialects.x_only_scores(task, dropped, K, NONCE, revision=P59)
    if sum(scores.values()) > total * max(1, len(scores) // 2):
        found.append(f"the x-only solver passes {sum(scores.values())} over {len(scores)} signatures of {total} cases")
    other = next(d for d in dialects.signatures(family, level, K, revision=P59) if d != dropped)
    twin = dialects.issue(family, level, other, seed, K, revision=P59)
    if (twin.task_id, twin.statement.split(WORKED)[0]) != (task.task_id, task.statement.split(WORKED)[0]):
        found.append("a second signature changes the task id or text")
    if definition.dialect is not None and definition.dialect.deviate is not None:
        everything = dialects.office_spec(family, level, seed, _rules(family, level), P59)
        read_all = passed(everything)[0]
        if read_all > baseline:
            found.append(f"the all-readings solver passes {read_all} above the baseline {baseline}")
    return found


class P59ExclusionTests(unittest.TestCase):
    def test_excluded_families_are_exactly_the_expected_ones_each_with_its_reason(self) -> None:
        excluded = _excluded()
        self.assertEqual(frozenset(excluded), EXPECTED_EXCLUDED)
        self.assertTrue(all(reason.strip() for reason in excluded.values()))
        for name in EXPECTED_EXCLUDED:
            self.assertIsNone(dialects.dialect_level(name, 1, revision=P59))
            self.assertIsNotNone(dialects.dialect_level(name, 1), "P57 unchanged")


class P59CoverageTests(unittest.TestCase):
    def test_every_dialect_family_level_admits_a_signature(self) -> None:
        failures: list[str] = []
        for family in [name for name in _dialect_families() if name not in EXPECTED_EXCLUDED]:
            for level in coverage_levels(family):
                found = first_admitted(family, level)
                if isinstance(found, str):
                    failures.append(f"{family} L{level}: nothing admitted, last because {found}")
                    continue
                failures.extend(f"{family} L{level} {sorted(found[1])}: {problem}" for problem in item_problems(family, level, *found))
        self.assertEqual([], failures, "\n".join(failures))


if __name__ == "__main__":
    unittest.main()
