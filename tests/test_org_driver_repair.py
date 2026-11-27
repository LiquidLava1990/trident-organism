"""The Driver repairs its own answers and keeps working (owner 2026-11-23: "the whole system is supposed to be
autonomous"): lenient reading, a second try in the same run, a rerun after the next wake when a run fails, what the
core dropped shown on the next run, and runs that follow conditions, not only a count."""

from __future__ import annotations

import unittest

from org_cortex_helpers import seed_host
from test_org_driver import Harness, facts
from test_org_driver_fakes import answer, parse, text_of, write_history

from core.cortex_host import cortex_text
from core.driver import DRIVER_TRIES, PROMPT_CHARS, PROMPT_FILE, WakeFacts, current_directive, option_refusal
from core.llm import CallCancelled
from core.tuning import is_tunable

RUN_3 = {
    "standing": "Score 2 of 3. Exams never ran.",
    "moving": False,
    "diagnosis": {"cause": "no finish", "evidence": "wakes 6 to 10 started checks and proved none"},
    "road": [{"target": "score 3", "measure": "checks passing", "budget_wakes": 6, "state": "open"}],
    "direction": {"text": "Finish the third check before anything else."},
    "expires_after_wakes": 4,
    "interventions": [],
    "core_proposal": "",
    "owner": "",
}


def verdict_facts(wake: int, verdict: str) -> WakeFacts:
    return WakeFacts(wake, verdict, 0.0, 100.0, 4, 1000, 2, 8)


class LenientReadingTests(unittest.TestCase):
    def test_the_live_run_3_answer_lands(self) -> None:
        """Live run 3: an expiry the core did not know at the top level threw the whole answer away."""
        harness = Harness(self, [text_of(RUN_3 | {"mood": "hopeful"})])
        harness.wakes(1, 10)
        self.assertEqual(harness.driver.run("due", 10), "directed")
        directive = harness.driver.store.table("directive.json")
        self.assertEqual((directive["text"], directive["until_wake"]), ("Finish the third check before anything else.", 14))
        run = harness.log("run")[-1]
        self.assertIn("mood", " ".join(run["dropped"]))
        self.assertNotIn("expires_after_wakes", " ".join(run["dropped"]), "a natural spelling of the expiry is used, not dropped")

    def test_natural_spellings_of_the_expiry_are_read(self) -> None:
        for direction in ({"text": "go", "expires_after": 3}, {"text": "go", "expires_in_wakes": 3}, "go"):
            data = answer(direction=direction) | ({"expires_after_wakes": 3} if direction == "go" else {})
            with self.subTest(direction=direction):
                parsed = parse(text_of(data), 20000)
                self.assertEqual((parsed.direction, parsed.expires_after), ("go", 3))
                self.assertEqual(parsed.dropped, ())

    def test_a_bad_road_is_dropped_and_the_direction_stands(self) -> None:
        parsed = parse(text_of(answer(road="up")), 20000)
        self.assertIn('"road" must be a list', " ".join(parsed.dropped))
        self.assertIn("proves health.py runs", parsed.direction)

    def test_only_an_answer_with_nothing_usable_fails(self) -> None:
        from core.driver import AnswerError
        nothing = {"standing": "lost", "direction": {"text": ""}, "road": [], "interventions": []}
        for text, reason in (("not json", "not one JSON object"), ("[1, 2]", "must be a JSON object"),
                             (text_of(nothing), "nothing in the answer can be used")):
            with self.subTest(reason=reason), self.assertRaises(AnswerError) as caught:
                parse(text, 20000)
            self.assertIn(reason, str(caught.exception))

    def test_prose_around_the_json_is_tolerated(self) -> None:
        parsed = parse("Here is my answer:\n" + text_of(answer()) + "\nThanks.", 20000)
        self.assertIn("proves health.py runs", parsed.direction)

    def test_the_live_lane_hint_with_its_text_beside_do_lands(self) -> None:
        """Live: {"do": "lane_hint", "text": ..., "reason": ...} was refused whole for "unknown ['text']"."""
        hint = {"do": "lane_hint", "text": "Give each exam task its own lane.", "reason": "one lane of eight in use"}
        harness = Harness(self, [text_of(answer(interventions=[hint]))])
        self.assertEqual(harness.driver.run("due", 1), "directed")
        self.assertIn("Give each exam task its own lane.", current_directive(harness.org.paths))
        self.assertEqual(harness.log("refused"), [])
        self.assertEqual(harness.log("run")[-1]["dropped"], [], "nothing was dropped, so nothing is said")

    def test_an_explicit_args_entry_wins_over_a_stray_key_and_the_loser_is_named(self) -> None:
        hint = {"do": "lane_hint", "args": {"text": "inside wins"}, "text": "beside loses", "reason": "r"}
        parsed = parse(text_of(answer(interventions=[hint])), 20000)
        self.assertEqual(parsed.interventions[0].args, {"text": "inside wins"})
        self.assertEqual(parsed.interventions[0].problem, "")
        self.assertIn("text", " ".join(parsed.dropped))
        self.assertIn("beside loses", " ".join(parsed.dropped))

    def test_the_prompt_shows_the_exact_answer_shape(self) -> None:
        prompt = cortex_text(seed_host(), Harness(self).org.paths, PROMPT_FILE, PROMPT_CHARS)  # as the Driver sends it
        self.assertIn('"direction": {"text": "...", "expires_after_wakes": 5}', prompt)
        self.assertIn("every key exactly as written", prompt)


class RepairTests(unittest.TestCase):
    def test_a_broken_answer_is_repaired_on_the_second_try_in_the_same_run(self) -> None:
        harness = Harness(self, ["{broken", text_of(answer())])
        self.assertEqual(harness.driver.run("due", 1), "directed")
        self.assertEqual(harness.client.driver_calls, 2)
        messages = harness.client.last_messages
        self.assertEqual([message["role"] for message in messages], ["system", "user", "assistant", "user"])
        self.assertEqual(messages[2]["content"], "{broken")
        self.assertIn("not one JSON object", str(messages[3]["content"]))
        self.assertIn(f"try 2 of {DRIVER_TRIES}", str(messages[3]["content"]))
        self.assertEqual(harness.log("run")[-1]["tries"], 2)
        self.assertEqual(harness.driver.due(), "", "a repaired run counts as a run")

    def test_a_run_that_fails_every_try_runs_again_after_the_next_wake_and_sees_why(self) -> None:
        harness = Harness(self, [text_of(answer())] + ["{broken"] * DRIVER_TRIES + [text_of(answer())], driver_every=5)
        harness.wakes(1, 5)
        harness.driver.run("first", 5)
        harness.wakes(6, 10)
        result = harness.driver.run("second", 10)
        self.assertTrue(result.startswith("skipped"), result)
        self.assertEqual(harness.client.driver_calls, 1 + DRIVER_TRIES)
        self.assertEqual(harness.log("skipped")[-1]["tries"], DRIVER_TRIES)
        self.assertIn("proves health.py runs", harness.driver.store.table("directive.json")["text"], "the old direction stays")
        harness.wakes(11, 11)
        reason = harness.driver.due()
        self.assertIn("could not be used", reason)
        harness.driver.run(reason, 11)
        self.assertIn("not one JSON object", harness.client.last_view)
        self.assertEqual(harness.driver.due(), "")

    def test_a_run_its_timer_cut_off_runs_again_after_the_next_wake(self) -> None:
        harness = Harness(self, [text_of(answer())])
        harness.client.complete = lambda messages, tools: (_ for _ in ()).throw(CallCancelled("the call was cancelled"))  # type: ignore[method-assign]
        self.assertTrue(harness.driver.run("due", 1).startswith("skipped"))
        harness.wakes(2, 2)
        self.assertIn("did not finish", harness.driver.due())

    def test_a_driver_that_always_fails_backs_off_and_a_good_run_resets_it(self) -> None:
        """Failed runs in a row wait 1, 2, 4, then driver_every wakes, never longer; a good run starts over at 1."""
        harness = Harness(self, ["{broken"] * (DRIVER_TRIES * 5) + [text_of(answer())] * 2, driver_every=8)
        wake = 0
        waits = []
        for _ in range(5):
            harness.driver.run("due", wake)
            waited = 0
            while not harness.driver.due():
                wake += 1
                waited += 1
                harness.wakes(wake, wake)
            waits.append(waited)
        self.assertEqual(waits, [1, 2, 4, 8, 8])
        self.assertEqual(harness.driver.store.table("status.json")["failures"], 5)
        self.assertEqual(harness.driver.run("due", wake), "directed")
        self.assertEqual(harness.driver.store.table("status.json")["failures"], 0, "a good run resets the count")

    def test_a_road_with_one_malformed_milestone_keeps_the_old_road(self) -> None:
        good = {"target": "score 3", "measure": "checks passing", "budget_wakes": 6, "state": "open"}
        old_road = [good | {"target": f"step {number}"} for number in range(1, 6)]
        harness = Harness(self, [text_of(answer(road=old_road)), text_of(answer(road=[good, {"target": 7}]))], driver_every=50)
        harness.driver.run("first", 1)
        harness.wakes(2, 2)
        self.assertEqual(harness.driver.run("second", 2), "directed")
        self.assertEqual([row["target"] for row in harness.driver.store.milestones()], [f"step {n}" for n in range(1, 6)])
        self.assertIn("the road from before stays", " ".join(harness.log("run")[-1]["dropped"]))

    def test_driver_every_has_a_modest_range(self) -> None:
        from core.settings import OPTION_SPECS
        spec = OPTION_SPECS["driver_every"]
        self.assertEqual((spec.low, spec.high), (1, 20))
        self.assertIn("wakes", spec.meaning)

    def test_the_next_run_sees_what_the_core_dropped_and_refused(self) -> None:
        moves = [{"do": "fly", "args": {}, "reason": "why not"}]
        harness = Harness(self, [text_of(answer(interventions=moves, mood="hopeful")), text_of(answer())], driver_every=1)
        harness.wakes(1, 1)
        harness.driver.run("first", 1)
        harness.wakes(2, 2)
        harness.driver.run(harness.driver.due(), 2)
        view = harness.client.last_view
        section = view.split("## What the core did with your last answer", 1)[1].split("\n## ", 1)[0]
        self.assertIn("mood", section)
        self.assertIn("'fly' is not one of", section)


class ScheduleTests(unittest.TestCase):
    def test_two_wakes_not_kept_in_a_row_run_the_driver_early(self) -> None:
        harness = Harness(self, [text_of(answer()), text_of(answer())], driver_every=50)
        harness.driver.run("first", 1)
        for wake, verdict in ((2, "REVERTED"),):
            write_history(harness.org.paths, [{"wake": wake, "verdict": verdict}])
            harness.driver.observe(verdict_facts(wake, verdict))
        self.assertEqual(harness.driver.due(), "")
        write_history(harness.org.paths, [{"wake": 3, "verdict": "FAILED"}])
        harness.driver.observe(verdict_facts(3, "FAILED"))
        self.assertIn("2 wakes in a row were not kept", harness.driver.due())
        harness.driver.run(harness.driver.due(), 3)
        harness.driver.observe(verdict_facts(4, "REVERTED"))
        self.assertEqual(harness.driver.due(), "", "one early run per stall")

    def test_an_expired_direction_with_none_to_replace_it_runs_the_driver(self) -> None:
        harness = Harness(self, [text_of(answer(direction={"text": "go", "expires_after_wakes": 2}))], driver_every=50)
        harness.driver.run("first", 1)
        harness.wakes(2, 2)
        self.assertEqual(harness.driver.due(), "", "the direction is still shown to wake 3")
        harness.wakes(3, 3)
        self.assertIn("expired after wake 3", harness.driver.due())

    def test_driver_every_is_tunable_by_the_driver_and_the_organism(self) -> None:
        self.assertTrue(is_tunable("driver_every"))
        self.assertIsNone(option_refusal("driver_every", 3))
        self.assertEqual(facts(1).verdict, "NEUTRAL")


if __name__ == "__main__":
    unittest.main()
