"""Drives and curiosity (DESIGN.md 6d): each drive's rise and core-verified fall, digestion, predictions and
the why question, the question ledger, genes, and what the wake context and dashboard read."""

from __future__ import annotations

import json
import os
import time
import unittest
from pathlib import Path

from org_dynamics_helpers import Project, outcome

from core.drives import STARTER_QUESTIONS, DriveBook, parse_genes
from core.errors import ToolRefused
from core.outcome import FamilyGain
from core.ratings import DOWN, UP, record_rating

LESSON = ("memory/lessons.md",)
QUESTIONS_KIND = "self/questions.jsonl"


class DriveTestBase(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project(self, drives={"digest_window": 3})
        self.book = DriveBook(self.project.paths, self.project.current)
        self.rates = self.project.settings.drives

    def level(self, name: str) -> float:
        return self.book.levels()[name]


class HungerTests(DriveTestBase):
    def test_hunger_rises_every_wake_without_intake(self) -> None:
        start = self.level("hunger")
        for wake in range(1, 4):
            self.book.observe(outcome(wake))
        self.assertAlmostEqual(self.level("hunger"), start + 3 * self.rates.hunger_rate, places=3)

    def test_intake_with_a_lesson_feeds_it_and_says_what_fed_it(self) -> None:
        self.book.observe(outcome(1, "study", intake=("seeds/02.md",), kinds=LESSON))
        self.assertAlmostEqual(self.level("hunger"), max(0.0, 0.6 - self.rates.fall), places=3)
        hunger = next(row for row in self.book.status() if row["name"] == "hunger")
        self.assertEqual(hunger["last_fed_wake"], 1)
        self.assertIn("seeds/02.md", str(hunger["last_fed_by"]))

    def test_intake_without_a_lesson_does_not_feed_it(self) -> None:
        self.book.observe(outcome(1, "study", intake=("seeds/02.md",), kinds=("self/x.md",)))
        self.assertAlmostEqual(self.level("hunger"), 0.6, places=3)

    def test_unused_intake_comes_back_as_hunger(self) -> None:
        self.book.observe(outcome(1, "study", intake=("seeds/02.md",), kinds=LESSON))
        fed = self.level("hunger")
        for wake in range(2, 5):
            self.book.observe(outcome(wake))
        expected = fed + 3 * self.rates.hunger_rate + self.rates.fall / 2
        self.assertAlmostEqual(self.level("hunger"), expected, places=3)

    def test_intake_used_by_a_later_gain_is_digested(self) -> None:
        self.book.observe(outcome(1, "study", intake=("seeds/02.md",), kinds=LESSON))
        self.book.observe(outcome(2, "improve", "BETTER", score_after=2))
        fed = self.level("hunger")
        for wake in range(3, 7):
            self.book.observe(outcome(wake))
        self.assertAlmostEqual(self.level("hunger"), fed + 4 * self.rates.hunger_rate, places=3)


class CuriosityTests(DriveTestBase):
    def test_a_missed_prediction_opens_a_why_question_and_raises_curiosity(self) -> None:
        self.book.seed_questions()
        start = self.level("curiosity")
        self.book.observe(outcome(1, prediction="score up", score_before=2, score_after=2))
        why = [record for record in self.book.ledger.records() if record["by"] == "core" and record["kind"] == "why" and record["asked_wake"] == 1]
        self.assertEqual(len(why), 1)
        self.assertIn("You expected 'score up'", str(why[0]["question"]))
        self.assertEqual(why[0]["area"], "score")
        self.assertAlmostEqual(self.level("curiosity"), start + 3 * self.rates.curiosity_rate, places=3)
        logged = json.loads((self.project.paths.state / "predictions.jsonl").read_text(encoding="utf-8").splitlines()[0])
        self.assertEqual((logged["area"], logged["error"], logged["hit"]), ("score", 1.0, False))

    def test_a_hit_opens_nothing(self) -> None:
        self.book.observe(outcome(1, prediction="score same"))
        self.assertEqual(self.book.ledger.records(), [])

    def test_closing_a_question_with_evidence_lowers_curiosity(self) -> None:
        self.book.seed_questions()
        (self.project.paths.body / "self" / "ME.md").write_text("I am a seed.", encoding="utf-8")
        with self.assertRaisesRegex(ToolRefused, "evidence must name"):
            self.book.ledger.answer("q1", "a seed", "trust me", 4)
        with self.assertRaisesRegex(ToolRefused, "evidence must name"):
            self.book.ledger.answer("q1", "a seed", "C:\\Windows\\win.ini ../outside.txt", 4)
        self.assertIn("closed q1", self.book.ledger.answer("q1", "a seed", "see self/ME.md", 4))
        start = self.level("curiosity")
        self.book.observe(outcome(4, kinds=(QUESTIONS_KIND,)))
        self.assertLess(self.level("curiosity"), start)
        self.assertEqual(self.book.questions_status()["closed"], 1)

    def test_evidence_must_name_a_file_changed_after_the_question_was_asked(self) -> None:
        """P-57 N1: citing any file that already stood when the question was asked closes nothing."""
        old = self.project.paths.body / "self" / "ME.md"
        old.write_text("written before the question", encoding="utf-8")
        an_hour_ago = time.time() - 3600
        os.utime(old, (an_hour_ago, an_hour_ago))
        self.book.ledger.ask("how", "How does git store a tree?", "git", "organism", 2)
        with self.assertRaisesRegex(ToolRefused, "changed after"):
            self.book.ledger.answer("q1", "with objects", "see self/ME.md", 3)
        (self.project.paths.body / "self" / "GIT.md").write_text("trees are objects", encoding="utf-8")
        self.assertIn("closed q1", self.book.ledger.answer("q1", "with objects", "see self/ME.md and self/GIT.md", 3))

    def test_ask_validates_kind_text_and_area(self) -> None:
        self.assertEqual(self.book.ledger.ask("how", "How does git store a tree?", "git", "organism", 2), "q1")
        for kind, text, area in (("when", "x", ""), ("how", "", ""), ("how", "x" * 600, ""), ("how", "ok", "Bad Area!")):
            with self.assertRaises(ToolRefused):
                self.book.ledger.ask(kind, text, area, "organism", 2)

    def test_learning_progress_orders_the_open_questions(self) -> None:
        self.book.ledger.ask("why", "Why is the score flat?", "score", "core", 1)
        self.book.ledger.ask("how", "How long does a wake take?", "time", "organism", 1)
        for wake, error in enumerate((1.0, 1.0, 0.0, 0.0), start=1):
            self.book.observe(outcome(wake, prediction="score same" if error == 0 else "score up"))
        trend = self.book.questions_status()["error_trend"]
        self.assertGreater(trend["score"]["progress"], 0)  # type: ignore[index]
        self.assertTrue(self.book.questions_text(5).startswith("- q1 [why, score]"))



class LedgerTests(DriveTestBase):
    def test_a_newborn_gets_the_starter_set_once(self) -> None:
        self.assertTrue(self.book.seed_questions())
        self.assertFalse(self.book.seed_questions())
        status = self.book.questions_status()
        self.assertEqual(status["open"], {kind: len(texts) for kind, texts in STARTER_QUESTIONS.items()})


class AuthoritativeLedgerTests(DriveTestBase):
    """state/questions.jsonl is the ledger; the body copy is rewritten from it each wake."""

    def copy(self) -> Path:
        return self.project.paths.body / QUESTIONS_KIND

    def test_the_record_lives_in_state_and_an_edit_around_the_tools_is_overwritten_and_reported_once(self) -> None:
        self.book.seed_questions()
        record = self.project.paths.state / "questions.jsonl"
        self.assertEqual(record.read_bytes(), self.copy().read_bytes())
        self.copy().write_text('{"id": "q999", "kind": "why", "question": "forged", "state": "closed"}\n', encoding="utf-8")
        self.assertTrue(self.book.sync_questions())
        self.assertEqual(self.copy().read_bytes(), record.read_bytes(), "overwritten from the record")
        self.assertNotIn("q999", [row["id"] for row in self.book.ledger.records()])
        self.assertIn("edited without the ask and answer tools", " ".join(self.book.problems()))
        self.assertFalse(self.book.sync_questions())
        self.assertEqual(self.book.problems(), [], "reported once")

    def test_a_revert_to_an_older_copy_the_core_wrote_is_not_an_edit(self) -> None:
        self.book.seed_questions()
        older = self.copy().read_bytes()
        self.book.ledger.ask("why", "Why is the sky blue?", "general", "organism", 3)
        self.copy().write_bytes(older)  # what a revert of the wake does to the snapshotted copy
        self.assertTrue(self.book.sync_questions())
        self.assertEqual(self.book.problems(), [])
        self.assertIn("Why is the sky blue?", self.copy().read_text(encoding="utf-8"))


class RatingTests(DriveTestBase):
    def test_a_thumbs_up_feeds_purpose_once_and_a_thumbs_down_raises_it_faster(self) -> None:
        paths = self.project.paths
        start = self.level("purpose")
        record_rating(paths, 1_000_000, kind="chat", item="c1", rating=UP, preview="a helpful answer")
        self.book.observe(outcome(1))
        fed = self.level("purpose")
        self.assertLess(fed, start)
        self.assertIn("rated 1", next(row for row in self.book.status() if row["name"] == "purpose")["last_fed_by"])
        self.book.observe(outcome(2))
        self.assertAlmostEqual(self.level("purpose"), fed + self.rates.purpose_rate, places=3, msg="a rating counts once")
        before = self.level("purpose")
        record_rating(paths, 1_000_000, kind="outbox", item="note.md", rating=DOWN, preview="noise")
        self.book.observe(outcome(3))
        self.assertAlmostEqual(self.level("purpose"), before + 2 * self.rates.purpose_rate, places=3)


class FoodInReachTests(DriveTestBase):
    def test_purpose_has_no_food_in_reach_once_the_owner_is_quiet_for_the_digest_window(self) -> None:
        """P-57 N2: purpose is fed only by the owner; with no owner word for digest_window wakes it cannot be fed."""
        self.assertEqual(self.book.unfed(owner_waiting=False), frozenset())
        for wake in range(1, 5):
            self.book.observe(outcome(wake))
        self.assertEqual(self.book.unfed(owner_waiting=False), frozenset({"purpose"}))
        self.assertEqual(self.book.unfed(owner_waiting=True), frozenset(), "a waiting owner message is food in reach")
        record_rating(self.project.paths, 1_000_000, kind="chat", item="c1", rating=UP, preview="a helpful answer")
        self.book.observe(outcome(5))
        self.assertEqual(self.book.unfed(owner_waiting=False), frozenset(), "a rating puts the owner back in reach")
        for wake in range(6, 10):
            self.book.observe(outcome(wake))
        self.book.observe(outcome(10, loop="", urge="OWNER"))
        self.assertEqual(self.book.unfed(owner_waiting=False), frozenset(), "an owner wake puts the owner back in reach")


class OtherDriveTests(DriveTestBase):
    def test_mastery_rises_in_the_almost_band_and_falls_on_a_level_up(self) -> None:
        start = self.level("mastery")
        self.book.observe(outcome(1), pass_shares=(0.5,))
        self.assertAlmostEqual(self.level("mastery"), start + self.rates.mastery_rate, places=3)
        self.book.observe(outcome(2), pass_shares=(0.95,))
        self.assertAlmostEqual(self.level("mastery"), start + self.rates.mastery_rate, places=3)
        self.book.observe(outcome(3, "improve", "BETTER", score_after=2), pass_shares=(0.5,))
        self.assertEqual(self.level("mastery"), 0.0)

    def test_under_world_mastery_falls_on_a_world_gain_and_never_on_checks(self) -> None:
        start = self.level("mastery")
        self.book.observe(outcome(1, "improve", "BETTER", score_after=2, reward="world"), pass_shares=(0.5,))
        self.assertAlmostEqual(self.level("mastery"), start + self.rates.mastery_rate, places=3)
        nearer = FamilyGain("codec", share_change=0.3)
        self.book.observe(outcome(2, "exam", "IDLE", reward="world", world=(nearer,)), pass_shares=(0.5,))
        self.assertEqual(self.level("mastery"), 0.0)
        mastery = next(row for row in self.book.status() if row["name"] == "mastery")
        self.assertIn("the World paid", str(mastery["last_fed_by"]))

    def test_mastery_reads_each_family_band_not_the_average(self) -> None:
        """Families at 1.0 and 0.0 average to 0.5, inside the band, yet none is almost mastered: no rise. One family
        at 0.6 among them is: half the families in the band give half a rise."""
        start = self.level("mastery")
        self.book.observe(outcome(1), pass_shares=(1.0, 0.0))
        self.assertAlmostEqual(self.level("mastery"), start, places=3)
        self.book.observe(outcome(2), pass_shares=(1.0, 0.6))
        self.assertAlmostEqual(self.level("mastery"), start + self.rates.mastery_rate / 2, places=3)

    def test_boredom_rises_with_sameness_and_falls_on_a_different_kept_wake(self) -> None:
        for wake in range(1, 5):
            self.book.observe(outcome(wake))
        bored = self.level("boredom")
        self.assertGreater(bored, 0.2)
        self.book.observe(outcome(5, "explore", kinds=("work/new.md",)))
        self.assertLess(self.level("boredom"), bored)

    def test_purpose_rises_until_owner_work_is_delivered(self) -> None:
        start = self.level("purpose")
        self.book.observe(outcome(1))
        self.assertAlmostEqual(self.level("purpose"), start + self.rates.purpose_rate, places=3)
        self.book.observe(outcome(2, "", urge="OWNER", kinds=("work/poem.md",)))
        self.assertEqual(self.level("purpose"), 0.0)

    def test_status_and_words_strongest_first(self) -> None:
        text = self.book.drives_text(3)
        self.assertTrue(text.startswith("- hunger: rising (0.60), 3 wakes since you took anything in"), text)
        self.assertEqual([row["name"] for row in self.book.status()], ["hunger", "curiosity", "mastery", "boredom", "purpose"])


class GeneTests(DriveTestBase):
    def test_genes_override_rates_inside_their_range_and_none_can_be_zero(self) -> None:
        genes, problems = parse_genes(json.dumps({"hunger_rate": 0.3, "curiosity_rate": 0, "speed_rate": 1}))
        self.assertEqual(genes, {"hunger": 0.3})
        self.assertEqual(len(problems), 2)
        self.assertTrue(any("curiosity_rate" in problem for problem in problems))

    def test_the_body_genes_file_is_read_each_time(self) -> None:
        (self.project.paths.body / "self" / "genes.json").write_text(json.dumps({"hunger_rate": 0.3}), encoding="utf-8")
        self.book.observe(outcome(1))
        self.assertAlmostEqual(self.level("hunger"), 0.9, places=3)
        (self.project.paths.body / "self" / "genes.json").write_text("{broken", encoding="utf-8")
        self.assertEqual(self.book.rates()["hunger"], self.rates.hunger_rate)
        self.assertIn("not valid JSON", self.book.problems()[0])


if __name__ == "__main__":
    unittest.main()
