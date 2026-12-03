"""P-58 A1: the long_memory family (core/world/long_memory.py): dossiers from a secret, the fold, the question kinds,
the referenced set, the size cap's compact measure, the level table and the probe's place in the registry. Every
grading test draws its nonces with secrets.randbits(62), like the live grader."""

from __future__ import annotations

import random
import secrets
import unittest
from dataclasses import replace

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

from core import novelty  # noqa: E402
from core.exams import _climbed  # noqa: E402
from core.world import dialects  # noqa: E402
from core.world import long_memory as lm  # noqa: E402
from core.world.engine import canonical, paid_share  # noqa: E402

world = support.world
SECRETS = (11, 23, 37, 41, 53)


def chain(level: int, count: int, base: int = 1) -> list[lm.Dossier]:
    """count dossiers issued one after another at level, each after the ones before."""
    dossiers: list[lm.Dossier] = []
    for number in range(1, count + 1):
        dossiers.append(lm.issue_dossier(base * 1000 + number, level, f"D-{number}", dossiers))
    return dossiers


def question(level: int, kept: list[lm.Dossier]) -> lm.MemorySpec:
    """The question core.exam_memory sets at level over kept: the newest A(L) dossiers, or from level 7 the newest
    dossier's topic within reach."""
    if level < lm.TOPIC_SCOPE_FROM:
        scope = kept[-lm.asked(level):]
        return lm.MemorySpec(level, tuple(scope), lm.referenced(scope, kept))
    topic = kept[-1].topic
    scope = [dossier for dossier in kept[-lm.reach(level):] if dossier.topic == topic]
    return lm.MemorySpec(level, tuple(scope), lm.referenced(scope, kept), topic)


def fact_dossier(label: str, topic: str, *facts: tuple[str, str, int | str]) -> lm.Dossier:
    return lm.Dossier(label, 1, topic, tuple(lm.Fact(entity, attribute, value, label) for entity, attribute, value in facts))


def _answers(spec: lm.MemorySpec, x: object) -> object:
    """What a solver holding only spec's dossiers answers: its reference, or nothing for a fact it never saw."""
    try:
        return lm.reference(spec, x)  # type: ignore[arg-type]
    except KeyError:
        return None


def _leaked(spec: lm.MemorySpec, shown: list[object], text: str) -> list[str]:
    """Entities and word values of the referenced facts that text names, beyond what the shown examples name."""
    named = {str(x["entity"]) for x in shown} | {str(lm.reference(spec, x)) for x in shown}  # type: ignore[index, arg-type]
    words = {fact.entity for dossier in spec.referenced for fact in dossier.facts}
    words |= {fact.value for dossier in spec.referenced for fact in dossier.facts if isinstance(fact.value, str)}  # type: ignore[misc]
    return sorted(word for word in words - named if word in text)


def runner(answer: object) -> world.RunCases:  # type: ignore[name-defined]
    return support.run_cases_from(answer)  # type: ignore[arg-type]


class DossierTests(unittest.TestCase):
    def test_a_dossier_is_a_pure_function_of_secret_level_and_prior(self) -> None:
        prior = chain(6, 3)
        self.assertEqual(lm.issue_dossier(99, 6, "D-4", prior), lm.issue_dossier(99, 6, "D-4", list(prior)))
        self.assertNotEqual(lm.issue_dossier(99, 6, "D-4", prior), lm.issue_dossier(98, 6, "D-4", prior))
        self.assertEqual(len(lm.issue_dossier(99, 6, "D-4", prior).facts), lm.facts_per_dossier(6))

    def test_two_secrets_share_no_entity_names(self) -> None:
        for pair in range(200):
            first = {fact.entity for fact in lm.issue_dossier(2 * pair + 1, 3, "D-1", []).facts}
            second = {fact.entity for fact in lm.issue_dossier(2 * pair + 2, 3, "D-1", []).facts}
            with self.subTest(pair=pair):
                self.assertEqual(first & second, set())

    def test_features_unlock_at_their_levels(self) -> None:
        for feature, level in lm.FEATURE_LEVELS.items():
            below = [lm.issue_dossier(secret, level - 1, "D-9", chain(level - 1, 8, secret)).features for secret in range(1, 13)]
            at = [lm.issue_dossier(secret, level, "D-9", chain(level, 8, secret)).features for secret in range(1, 13)]
            with self.subTest(feature=feature):
                self.assertFalse(any(feature in features for features in below))
                self.assertTrue(any(feature in features for features in at))

    def test_the_dossier_text_states_every_fact_and_its_glossary(self) -> None:
        dossier = lm.issue_dossier(5, 9, "D-9", chain(9, 8))
        text = lm.render(dossier)
        self.assertIn("# Dossier D-9:", text)
        for fact in dossier.facts:
            self.assertIn(fact.entity, text)
            self.assertIn(str(fact.value), text)
        for alias, entity in dossier.aliases:
            self.assertIn(f"{entity} is also called {alias}", text)
        self.assertIsNone(__import__("re").search("[–—]", text))


class FoldTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dossiers = (fact_dossier("D-1", "Velm roll", ("Tarvel", "berth", 14), ("Osk", "warden", "Bray"), ("Bray", "berth", 7),
                                      ("Kel", "berth", 30)),
                         fact_dossier("D-2", "Velm roll", ("Tarvel", "berth", 15)),
                         fact_dossier("D-3", "Velm roll", ("Tarvel", "berth", 16), ("Kel", "berth", 2)))
        self.spec = lm.MemorySpec(11, self.dossiers, self.dossiers, "Velm roll")

    def test_latest_wins_after_a_correction_and_a_silent_update(self) -> None:
        self.assertEqual(lm.reference(self.spec, {"ask": "value", "entity": "Tarvel", "attribute": "berth"}), 16)

    def test_as_of_reads_the_fold_at_that_dossier(self) -> None:
        self.assertEqual(lm.reference(self.spec, {"ask": "as_of", "entity": "Tarvel", "attribute": "berth", "dossier": "D-2"}), 15)
        self.assertEqual(lm.reference(self.spec, {"ask": "as_of", "entity": "Tarvel", "attribute": "berth", "dossier": "D-1"}), 14)

    def test_join_follows_a_reference_value(self) -> None:
        self.assertEqual(lm.reference(self.spec, {"ask": "join", "entity": "Osk", "via": "warden", "attribute": "berth"}), 7)

    def test_count_uses_latest_values_on_the_topic(self) -> None:
        self.assertEqual(lm.reference(self.spec, {"ask": "count", "topic": "Velm roll", "attribute": "berth", "above": 10}), 1)
        self.assertEqual(lm.reference(self.spec, {"ask": "count", "topic": "Velm roll", "attribute": "berth", "above": 1}), 3)

    def test_aliases_and_synonyms_resolve(self) -> None:
        glossed = replace(self.dossiers[2], aliases=(("the Grey Office", "Tarvel"),), synonyms=(("keel mark", "berth"),))
        spec = lm.MemorySpec(4, (glossed,), (*self.dossiers[:2], glossed))
        self.assertEqual(lm.reference(spec, {"ask": "value", "entity": "the Grey Office", "attribute": "keel mark"}), 16)


class ReferencedSetTests(unittest.TestCase):
    def test_join_targets_join_the_referenced_set(self) -> None:
        target = fact_dossier("D-1", "Other roll", ("Bray", "berth", 7))
        scope = fact_dossier("D-2", "Velm roll", ("Osk", "warden", "Bray"))
        spec = lm.MemorySpec(7, (scope,), lm.referenced([scope], [target, scope]), "Velm roll")
        self.assertEqual([dossier.label for dossier in spec.referenced], ["D-1", "D-2"])
        self.assertIn({"ask": "join", "entity": "Osk", "via": "warden", "attribute": "berth"}, lm.question_pool(spec))

    def test_no_join_question_on_an_unseen_target(self) -> None:
        scope = fact_dossier("D-2", "Velm roll", ("Osk", "warden", "Bray"), ("Osk", "berth", 3))
        spec = lm.MemorySpec(7, (scope,), lm.referenced([scope], [scope]), "Velm roll")
        self.assertFalse([x for x in lm.question_pool(spec) if x["ask"] == "join"])  # type: ignore[index]

    def test_compact_counts_facts_aliases_synonyms_and_join_targets(self) -> None:
        target = fact_dossier("D-1", "Other roll", ("Bray", "berth", 7))
        scope = fact_dossier("D-2", "Velm roll", ("Osk", "warden", "Bray"))
        plain = lm.compact_bytes([target, scope])
        glossed = replace(scope, aliases=(("the Grey Office", "Osk"),), synonyms=(("keel mark", "berth"),))
        self.assertGreater(lm.compact_bytes([target, glossed]), plain + len("the Grey Office") + len("keel mark"))
        no_target = lm.compact_bytes([fact_dossier("D-1", "Other roll", ("Brax", "berth", 7)), scope])
        self.assertGreater(plain, no_target, "a join target's facts count twice: as facts and as targets")
        self.assertEqual(lm.solution_cap(100), 4096 + 600)


class GradingTests(unittest.TestCase):
    def test_a_full_table_solver_passes_and_one_missing_a_dossier_loses_its_share(self) -> None:
        kept = chain(6, 6)
        spec = question(6, kept)
        partial = replace(spec, referenced=spec.referenced[1:])
        pool = lm.question_pool(spec)
        known = sum(_answers(partial, x) == lm.reference(spec, x) for x in pool) / len(pool)
        shares = []
        for _ in range(10):
            nonce = secrets.randbits(62)
            self.assertTrue(lm.verify(spec, runner(lambda x: lm.reference(spec, x)), 5, nonce).passed)
            verdict = lm.verify(spec, runner(lambda x: lm.reference(partial, x)), 5, nonce)
            shares.append(paid_share(verdict.cases_passed, verdict.cases_total, verdict.baseline))
        self.assertLess(known, 1.0)
        self.assertAlmostEqual(sum(shares) / len(shares), known, delta=0.15)

    def test_constant_answer_is_at_most_max_constant_share(self) -> None:
        for level in range(1, 31):
            for secret in SECRETS:
                spec = question(level, chain(level, min(lm.reach(level), 8), secret))
                for _ in range(5):
                    verdict = lm.verify(spec, runner(lambda x: 0), secret, secrets.randbits(62))
                    with self.subTest(level=level, secret=secret):
                        self.assertGreater(verdict.cases_total, 0)
                        self.assertLessEqual(verdict.baseline, dialects.MAX_CONSTANT_SHARE * verdict.cases_total)

    def test_hidden_cases_exclude_the_facts_of_shown_examples(self) -> None:
        for level in (1, 4, 9, 12):
            spec = question(level, chain(level, 6, level))
            shown = lm.shown_examples(spec, 77)
            used = set().union(*(lm.keys_of(spec, x) for x in shown))
            for _ in range(5):
                hidden = lm.hidden_inputs(spec, 77, secrets.randbits(62), shown)
                with self.subTest(level=level):
                    self.assertTrue(hidden)
                    self.assertFalse(any(lm.keys_of(spec, x) & used for x in hidden))
                    self.assertFalse(any(canonical(x) in {canonical(y) for y in shown} for x in hidden))

    def test_question_statement_carries_no_fact_beyond_its_examples(self) -> None:
        for level in (2, 8, 12):
            spec = question(level, chain(level, 6, level))
            shown = lm.shown_examples(spec, 5)
            text = lm.question_statement(spec, "long_memory-L2-S1-x", shown, 9000, lm.calls_budget(level))
            with self.subTest(level=level):
                self.assertEqual(_leaked(spec, shown, text), [])
            for needle in ("solution.py", "solve(x)", "9000 bytes", f"{lm.calls_budget(level)}th model call", "Example 3"):
                self.assertIn(needle, text)


class RegistryTests(unittest.TestCase):
    def test_level_table(self) -> None:
        table = {1: (9, 1, 1, 29), 5: (21, 8, 3, 25), 10: (36, 22, None, 20), 20: (66, 64, None, 10), 30: (96, 64, None, 6)}
        for level, (facts, back, named, calls) in table.items():
            with self.subTest(level=level):
                self.assertEqual((lm.facts_per_dossier(level), lm.reach(level), lm.calls_budget(level)), (facts, back, calls))
                if named is not None:
                    self.assertEqual(lm.asked(level), named)
        self.assertEqual(lm.hidden_total(30), 30)

    def test_long_memory_has_no_droppable_rules_and_no_dialect_level(self) -> None:
        definition = world.family_def("long_memory")
        self.assertTrue(definition.ledger_only and definition.joined_late)
        self.assertEqual(world.droppable_rules("long_memory"), frozenset())
        data = {"families": {"long_memory": {"level": 9}}}
        for revision in dialects.REVISIONS:
            with self.subTest(revision=revision):
                levels = range(1, 31)
                self.assertTrue(all(dialects.dialect_level("long_memory", level, revision=revision) is None for level in levels))
                self.assertNotIn("long_memory", novelty._levels(data, revision))  # noqa: SLF001
        self.assertNotIn("long_memory", world.families("practice"), "joins practice through the ledger only")
        self.assertIn("long_memory", world.families())

    def test_level_total_counts_long_memory_from_level_one_up(self) -> None:
        self.assertEqual(_climbed({"codec": 3, "long_memory": 1}), _climbed({"codec": 3}))
        self.assertEqual(_climbed({"codec": 3, "long_memory": 4}), _climbed({"codec": 3}) + 3)

    def test_the_probe_answers_its_own_questions(self) -> None:
        spec = lm.build_spec(random.Random(3), 9)
        x = lm.make_input(spec, random.Random(4))
        self.assertEqual(lm.reference(spec, x), lm.reference(spec, x))
        self.assertIn("# Dossier D-1", lm.describe(spec))


if __name__ == "__main__":
    unittest.main()
