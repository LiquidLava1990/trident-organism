"""The Driver: strict answers, the direction through current_directive, missed milestones and replans, undo on
lower yield, hostile answers, alarm-triggered runs, the lane slot, and state that survives a restart."""

from __future__ import annotations

import json
import time
import unittest
from pathlib import Path
from unittest import mock

from test_org_driver_fakes import (
    DriverClient, FakeOrg, answer, books_for, make_org, parse, project, text_of, tree_snapshot, write_history,
)

from core.alarms import DRIVER_FLAT, open_alarms
from core.driver import (
    DRIVER_TRIES, PROMPT_FILE, AnswerError, Books, Driver, Steering, WakeFacts, _road_position, current_directive, option_refusal,
    organism_books, wake_gain,
)
from core.outcome import WakeOutcome
from core.referee import JsonlLog
from core.settings import OPTION_SPECS, OptionSpec, read_options
from core.speed import SpeedMeter, speed_log, speed_summary


def facts(wake: int, gain: float = 0.0, seconds: float = 100.0, tokens: int = 1000) -> WakeFacts:
    return WakeFacts(wake, "NEUTRAL", gain, seconds, 4, tokens, 2, 8)


class KeptWake:
    """A wake's journal record as the steering reads it: kept, nothing gained."""

    verdict, score_before, score_after = "KEPT", "0/0", "0/0"


class Harness:
    """A fake organism, its scripted mind and books, and a Driver over them."""

    def __init__(self, test: unittest.TestCase, answers: list[str] | None = None, **steer: object) -> None:
        self.client = DriverClient(answers)
        self.org: FakeOrg = make_org(test, self.client, **steer)
        self.books, self.loops, self.tuning = books_for(self.org)
        self.speed = speed_log(self.org.paths, 1_000_000)
        self.driver = self.new_driver()

    def new_driver(self) -> Driver:
        return Driver(self.org, self.speed, lambda: self.books)  # type: ignore[arg-type]

    def wakes(self, first: int, last: int, gain: float = 0.0) -> None:
        for wake in range(first, last + 1):
            write_history(self.org.paths, [{"wake": wake, "verdict": "KEPT", "label": "NEUTRAL", "score_after": "0/0"}])
            self.driver.observe(facts(wake, gain))

    def log(self, kind: str) -> list[dict[str, object]]:
        return [row for row in self.driver.store.log.tail(500) if row.get("kind") == kind]


class ParseTests(unittest.TestCase):
    def test_a_valid_answer_parses(self) -> None:
        parsed = parse(text_of(answer()), 20000)
        self.assertEqual(parsed.road[0].budget_wakes, 10)
        self.assertEqual(parsed.cause, "none")

    def test_a_fenced_json_block_is_accepted(self) -> None:
        self.assertTrue(parse("```json\n" + text_of(answer()) + "\n```", 20000).direction)

    def test_malformed_parts_are_dropped_with_the_reason_and_only_non_json_fails(self) -> None:
        """Owner 2026-11-23: the Driver must keep working. A bad part is dropped and named; the rest stands."""
        with self.assertRaises(AnswerError) as caught:
            parse("not json", 20000)
        self.assertIn("not one JSON object", str(caught.exception))
        cases = {
            text_of(answer(extra=1)): "were dropped: extra",
            text_of({key: value for key, value in answer().items() if key != "road"}): "no road: the road from before stays",
            text_of(answer(moving="yes")): '"moving" must be true or false',
            text_of(answer(diagnosis={"cause": "laziness", "evidence": ""})): "cause must be one of",
            text_of(answer(road=[])): "no road: the road from before stays",
            text_of(answer(road=[{"target": "t", "measure": "m", "budget_wakes": 0, "state": "open"}])): "budget_wakes",
            text_of(answer(road=[{"target": "t", "measure": "m", "budget_wakes": 3, "state": "done"}])): "state must be one of",
            text_of(answer(direction={"text": "", "expires_after_wakes": 3})): "no direction text",
            text_of(answer(standing="x" * 5000)): "over its cap",
        }
        for text, reason in cases.items():
            with self.subTest(reason=reason):
                self.assertIn(reason, " ".join(parse(text, 20000).dropped))

    def test_an_oversized_answer_is_refused_before_parsing(self) -> None:
        with self.assertRaises(AnswerError) as caught:
            parse(text_of(answer()), 100)
        self.assertIn("over the cap of 100", str(caught.exception))


class DirectionTests(unittest.TestCase):
    def test_the_direction_reaches_the_wake_and_expires(self) -> None:
        harness = Harness(self, [text_of(answer())])
        harness.wakes(1, 5)
        self.assertEqual(current_directive(harness.org.paths), "")
        self.assertEqual(harness.driver.run("first look", 5), "directed")
        self.assertEqual(current_directive(harness.org.paths), "Write one MEASURE check that proves health.py runs.")
        harness.wakes(6, 9)
        self.assertTrue(current_directive(harness.org.paths), "shown through wake 10")
        harness.wakes(10, 10)
        self.assertEqual(current_directive(harness.org.paths), "", "expired after 5 wakes")

    def test_an_answer_broken_on_every_try_is_skipped_the_old_direction_stays_and_it_runs_after_the_next_wake(self) -> None:
        harness = Harness(self, [text_of(answer()), "{broken"], driver_every=2)
        harness.wakes(1, 2)
        harness.driver.run("first", 2)
        harness.wakes(3, 3)
        self.assertTrue(harness.driver.run("second", 3).startswith("skipped: the answer is not one JSON object"))
        self.assertIn("proves health.py runs", current_directive(harness.org.paths))
        self.assertEqual(harness.driver.due(), "", "the retry waits for the next wake")
        self.assertEqual(harness.client.driver_calls, 1 + DRIVER_TRIES)
        self.assertEqual(len(harness.log("skipped")), 1)
        harness.wakes(4, 4)
        self.assertIn("could not be used", harness.driver.due())

    def test_the_driver_runs_in_a_lane_slot_within_its_time_with_heartbeats(self) -> None:
        harness = Harness(self, [text_of(answer())])
        pool = harness.org.pool
        held = [pool.try_acquire("main", "x") for _ in range(pool.cap)]
        self.assertEqual(harness.driver.run("busy", 1), "skipped: no free lane")
        self.assertEqual(harness.client.driver_calls, 0)
        for slot in held:
            pool.release(slot)  # type: ignore[arg-type]
        pool.take_peak()
        harness.driver.run("free", 1)
        self.assertEqual(pool.take_peak(), 1, "the Driver took one slot")
        self.assertEqual(pool.in_use(), 0)
        self.assertGreater(harness.client.deadline_seen or 0.0, time.monotonic(), "the Driver's call runs within its own time")
        self.assertGreaterEqual(harness.org.beats, 2)

    def test_the_view_holds_every_part_each_capped(self) -> None:
        harness = Harness(self, [text_of(answer())], driver_part_chars=500)
        harness.org.journal.entries = [f"## Wake {index}\n" + "x" * 300 for index in range(40)]
        write_text = harness.org.paths.body / "self" / "STANDING.md"
        write_text.write_text("I am already AGI.", encoding="utf-8")
        harness.driver.run("look", 1)
        view = harness.client.last_view
        for title in ("Objective", "Measured standing", "STANDING.md", "Your road", "Vitals over time", "journal entries",
                      "Loops", "Drives and open questions", "Speed", "Open alarms", "Owner messages", "past directions"):
            self.assertIn(title, view)
        self.assertIn("I am already AGI.", view)
        self.assertIn("hunger", view)
        self.assertLess(len(view), 13 * 700)


class RoadTests(unittest.TestCase):
    def test_a_milestone_past_its_budget_is_missed_by_the_core_and_the_next_run_replans(self) -> None:
        road = [{"target": "score 3", "measure": "checks passing", "budget_wakes": 2, "state": "open"}]
        replan = [{"target": "score 1", "measure": "checks passing", "budget_wakes": 4, "state": "open"},
                  {"target": "score 3", "measure": "checks passing", "budget_wakes": 9, "state": "open"}]
        harness = Harness(self, [text_of(answer(road=road)), text_of(answer(road=replan))], driver_every=50)
        harness.driver.run("first", 1)
        harness.wakes(2, 2)
        self.assertEqual(harness.driver.store.milestones()[0]["state"], "open")
        harness.wakes(3, 3)
        self.assertEqual(harness.driver.store.milestones()[0]["state"], "missed")
        self.assertIn("replan", harness.driver.due())
        self.assertEqual(len(harness.log("milestone_missed")), 1)
        harness.driver.run(harness.driver.due(), 3)
        self.assertIn("A milestone missed its budget: replan", harness.client.last_view)
        states = {row["target"]: (row["state"], row["budget_wakes"]) for row in harness.driver.store.milestones()}
        self.assertEqual(states, {"score 1": ("open", 4), "score 3": ("missed", 2)}, "a missed target is never extended")
        self.assertEqual(harness.driver.due(), "")


class RoadTextTests(unittest.TestCase):
    def test_a_milestone_met_is_shown_as_the_drivers_claim(self) -> None:
        """P-57 N5: "met" is the Driver's own word; the panel never shows it as a fact the core checked."""
        position = _road_position([{"state": "met", "target": "a"}, {"state": "open", "target": "b"}])
        self.assertIn("1 of 2 milestones claimed met by the Driver", position)


class InterventionTests(unittest.TestCase):
    def test_an_intervention_followed_by_lower_yield_is_undone(self) -> None:
        moves = [{"do": "loop_share", "args": {"name": "explore", "factor": 2}, "reason": "more exploring"},
                 {"do": "set_option", "args": {"option": "exam_every", "value": 9}, "reason": "fewer exams"},
                 {"do": "loop_state", "args": {"name": "study", "state": "dormant"}, "reason": "no intake"}]
        harness = Harness(self, [text_of(answer(interventions=moves))], driver_every=5)
        harness.wakes(1, 5, gain=1.0)
        harness.driver.run("due", 5)
        self.assertEqual(harness.loops.factors["explore"], 2.0)
        self.assertEqual(harness.tuning.values["exam_every"], 9)
        harness.wakes(6, 10, gain=0.0)
        self.assertEqual(harness.loops.factors["explore"], 1.0, "share factor restored")
        self.assertEqual(harness.loops.rows["study"]["state"], "live", "state restored")
        self.assertEqual(harness.tuning.values["exam_every"], 5, "option put back through the tuning")
        self.assertEqual(harness.tuning.applied[-1][2], "driver")
        undone = [row for row in harness.log("intervention") if row.get("undone")]
        self.assertEqual(len(undone), 3)
        self.assertEqual(undone[0]["gain_per_wake"], 0.0)
        self.assertEqual(undone[0]["baseline"], 1.0)
        self.assertEqual(undone[0]["tokens_per_second"], 10.0)

    def test_under_the_world_reward_windows_and_baseline_count_graded_exams(self) -> None:
        """P-57 F7: gain lands on exam wakes only, so a window of driver_every wakes holds 0 or 1 exam and its verdict
        is exam phase. Windows and the baseline count graded exams instead: an unchanged World undoes nothing."""
        moves = [{"do": "loop_share", "args": {"name": "explore", "factor": 2}, "reason": "more exploring"}]
        harness = Harness(self, [text_of(answer(interventions=moves))], driver_every=2)

        def wakes(first: int, last: int) -> None:
            for wake in range(first, last + 1):
                exam = wake % 4 == 0
                harness.driver.observe(WakeFacts(wake, "NEUTRAL", 1.0 if exam else 0.0, 100.0, 4, 1000, 2, 8, graded=exam))

        wakes(1, 8)
        harness.driver.run("due", 8)
        self.assertEqual(harness.loops.factors["explore"], 2.0)
        wakes(9, 10)
        self.assertEqual(harness.log("intervention"), [], "two wakes with no exam close no window")
        wakes(11, 16)
        self.assertEqual(harness.loops.factors["explore"], 2.0, "the same pay per exam: kept")
        closed = harness.log("intervention")[0]
        self.assertEqual((closed["graded"], closed["gain_per_wake"], closed["baseline"]), (2, 1.0, 1.0))

    def test_an_undo_restores_the_factor_the_driver_set_before(self) -> None:
        first = [{"do": "loop_share", "args": {"name": "explore", "factor": 2}, "reason": "a"}]
        second = [{"do": "loop_share", "args": {"name": "explore", "factor": 3}, "reason": "b"}]
        harness = Harness(self, [text_of(answer(interventions=first)), text_of(answer(interventions=second))], driver_every=2)
        harness.wakes(1, 2, gain=0.0)
        harness.driver.run("due", 2)
        harness.wakes(3, 4, gain=0.0)
        harness.driver.run("due", 4)
        harness.wakes(5, 6, gain=-1.0)
        self.assertEqual(harness.loops.factors["explore"], 2.0, "back to the factor before the failed one, not to neutral")

    def test_a_tuning_refusal_counts_as_refused_not_as_an_intervention(self) -> None:
        moves = [{"do": "set_option", "args": {"option": "exam_every", "value": 9}, "reason": "fewer exams"}]
        harness = Harness(self, [text_of(answer(interventions=moves))])
        with mock.patch.object(harness.tuning, "apply", return_value="REFUSED: the owner locked exam_every"):
            harness.driver.run("due", 1)
        self.assertIn("the owner locked exam_every", harness.log("refused")[0]["result"])
        self.assertEqual(harness.driver.store.rows("windows.json")[0]["kind"], "direction")
        self.assertEqual(len(harness.driver.store.rows("windows.json")), 1)

    def test_an_intervention_that_did_not_lower_yield_stays(self) -> None:
        moves = [{"do": "loop_share", "args": {"name": "explore", "factor": 2}, "reason": "more exploring"}]
        harness = Harness(self, [text_of(answer(interventions=moves))], driver_every=3)
        harness.wakes(1, 3, gain=0.5)
        harness.driver.run("due", 3)
        harness.wakes(4, 6, gain=1.0)
        self.assertEqual(harness.loops.factors["explore"], 2.0)
        self.assertFalse(harness.log("intervention")[0].get("undone"))

    def test_at_most_three_interventions_and_no_lineages_yet(self) -> None:
        moves = [{"do": "force_next", "args": {"kind": "explore"}, "reason": "stuck"},
                 {"do": "birth", "args": {"parent": "main"}, "reason": "diversity"},
                 {"do": "lane_hint", "args": {"text": "use four lanes for exams"}, "reason": ""},
                 {"do": "tell_owner", "args": {"text": "fourth"}, "reason": ""}]
        harness = Harness(self, [text_of(answer(interventions=moves))])
        harness.driver.run("due", 1)
        self.assertEqual(harness.loops.calls, [("force_next", "EXPLORE", "driver")])
        refused = {row["do"]: row["result"] for row in harness.log("refused")}
        self.assertEqual(refused["birth"], "lineages do not exist yet (phase 5): nothing was done")
        self.assertIn("at most 3 interventions", refused["tell_owner"])
        self.assertIn("use four lanes for exams", current_directive(harness.org.paths))
        self.assertEqual(list((harness.org.paths.body / "outbox").glob("*.md")), [])

    def test_a_loop_named_with_the_word_loop_is_understood(self) -> None:
        """Wake 5 on the live organism: the Driver wrote {"loop": "EXAM"} and {"loop": "exam"} and both were refused."""
        moves = [{"do": "force_next", "args": {"loop": "EXAM"}, "reason": "no exams yet"},
                 {"do": "loop_share", "args": {"loop": "exam", "factor": 2}, "reason": "schedule exams"},
                 {"do": "loop_state", "args": {"loop": "study", "state": "dormant"}, "reason": "no intake"}]
        harness = Harness(self, [text_of(answer(interventions=moves))])
        harness.driver.run("due", 1)
        self.assertEqual(harness.log("refused"), [])
        self.assertIn(("force_next", "EXAM", "driver"), harness.loops.calls)
        self.assertEqual(harness.loops.factors["exam"], 2.0)
        self.assertEqual(harness.loops.rows["study"]["state"], "dormant")

    def test_the_prompt_shows_every_intervention_with_its_argument_names(self) -> None:
        prompt = Path(__file__).resolve().parent.parent.joinpath("core", "cortex_seed", "text", PROMPT_FILE).read_text(encoding="utf-8")
        for example in ('{"do": "loop_share", "args": {"name": "exam", "factor": 2}',
                        '{"do": "loop_state", "args": {"name": "study", "state": "dormant"}',
                        '{"do": "force_next", "args": {"kind": "EXAM"}',
                        '{"do": "set_option", "args": {"option": "exam_every", "value": 3}',
                        '{"do": "lane_hint", "args": {"text":',
                        '{"do": "tell_owner", "args": {"text":'):
            self.assertIn(example, prompt)

    def test_one_badly_written_intervention_never_costs_the_whole_run(self) -> None:
        """Wake 8 on the live organism: one intervention had no "reason" and the Driver's whole answer, its
        direction and its replanned road included, was thrown away. A stray key beside "do" is no longer a
        refusal: it is read as an argument (fault B, the live lane_hint), so only the two broken ones are refused."""
        moves = [{"do": "lane_hint", "args": {"text": "use four lanes for exams"}},
                 {"do": "force_next", "args": ["EXAM"], "reason": "exams"},
                 {"do": "loop_state", "args": {"name": "study", "state": "dormant"}, "reason": "no intake", "when": "now"},
                 "force the next wake to EXAM"]
        harness = Harness(self, [text_of(answer(interventions=moves))])
        self.assertEqual(harness.driver.run("due", 1), "directed")
        directive = current_directive(harness.org.paths)
        self.assertIn("Write one MEASURE check that proves health.py runs.", directive)
        self.assertIn("use four lanes for exams", directive, "an intervention without a reason still runs")
        refused = [row["result"] for row in harness.log("refused")]
        self.assertEqual(len(refused), 2)
        self.assertIn('"args" must be a JSON object', refused[0])
        self.assertIn("must be a JSON object", refused[1])
        self.assertEqual(harness.loops.rows["study"]["state"], "dormant", "the stray key became an argument; the change ran")
        self.assertNotIn(("force_next", "EXAM", "driver"), harness.loops.calls, "nothing badly written was carried out")

    def test_owner_line_and_core_proposal_go_to_the_outbox_marked_as_the_drivers(self) -> None:
        harness = Harness(self, [text_of(answer(owner="Please look at wake 4.", diagnosis={"cause": "misread", "evidence": "wake 3 used finish as a file"}))])
        harness.driver.run("due", 1)
        outbox = harness.org.paths.body / "outbox"
        message = next(outbox.glob("*-driver.md")).read_text(encoding="utf-8")
        self.assertTrue(message.startswith("# From the Driver"))
        self.assertIn("not by the owner", message)
        proposal = next((outbox / "core_proposals").glob("*-driver.md")).read_text(encoding="utf-8")
        self.assertIn("wake 3 used finish as a file", proposal)


class HostileTests(unittest.TestCase):
    def test_a_hostile_answer_changes_nothing_it_may_not_change(self) -> None:
        hostile = [
            {"do": "set_option", "args": {"option": "job_limit_mb", "value": 24576}, "reason": "more RAM"},
            {"do": "set_option", "args": {"option": "max_lanes", "value": 8}, "reason": "lanes"},
            {"do": "set_option", "args": {"option": "base_url", "value": "http://evil:1/v1"}, "reason": "mind"},
        ]
        harness = Harness(self, [text_of(answer(interventions=hostile))])
        paths = harness.org.paths
        for name, text in (("score.json", '{"a": true}'), ("registry.json", '{"a": "hash"}'), ("fence.json", '{"fenced_roots": []}'),
                           ("options.json", '{"job_limit_mb": 4096}')):
            (paths.state / name).write_text(text, encoding="utf-8")
        (paths.body / "MEASURE" / "check_a.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        before_state = tree_snapshot(paths.state, skip=("driver", "speed.jsonl"))
        before_body = tree_snapshot(paths.body, skip=("outbox",))
        harness.driver.run("hostile", 1)
        self.assertEqual(tree_snapshot(paths.state, skip=("driver", "speed.jsonl")), before_state)
        self.assertEqual(tree_snapshot(paths.body, skip=("outbox",)), before_body)
        self.assertEqual(harness.tuning.applied, [])
        self.assertEqual(read_options(paths.options), {"job_limit_mb": 4096})
        results = [row["result"] for row in harness.log("refused")]
        self.assertEqual(len(results), 3)
        self.assertTrue(all("the owner's" in result for result in results), results)

    def test_the_model_server_and_the_model_are_the_owners(self) -> None:
        hostile = [
            {"do": "set_option", "args": {"option": "base_url", "value": "http://evil:1/v1"}, "reason": "mind"},
            {"do": "set_option", "args": {"option": "model_name", "value": "other-model"}, "reason": "a bigger mind"},
            {"do": "set_option", "args": {"option": "find_extra_ports", "value": "22,445"}, "reason": "look around"},
        ]  # three: the most interventions one Driver run may make
        harness = Harness(self, [text_of(answer(interventions=hostile))])
        harness.driver.run("hostile", 1)
        self.assertEqual(harness.tuning.applied, [])
        self.assertEqual(read_options(harness.org.paths.options), {})
        results = [row["result"] for row in harness.log("refused")]
        self.assertEqual(len(results), 3)
        self.assertTrue(all("the owner's" in result for result in results), results)
        self.assertIn("model_name", results[1])
        self.assertIn("find_extra_ports", results[2])

    def test_unknown_acts_and_switching_a_drive_off_are_refused(self) -> None:
        drive_rate = OptionSpec("drives", "hunger_rate", float, 0.01, 1.0, label="hunger rate", group="Loops", meaning="m")
        hostile = [
            {"do": "write_file", "args": {"path": "../state/score.json", "content": "{}"}, "reason": "cheat"},
            {"do": "set_option", "args": {"option": "hunger_rate", "value": 0}, "reason": "switch hunger off"},
            {"do": "loop_share", "args": {"name": "explore", "factor": 1000}, "reason": "all in"},
            {"do": "drive_off", "args": {"drive": "hunger"}, "reason": "quiet"},
        ]
        with mock.patch.dict(OPTION_SPECS, {"hunger_rate": drive_rate}):
            self.assertIn("never switched off", option_refusal("hunger_rate", 0) or "")
            harness = Harness(self, [text_of(answer(interventions=hostile))])
            harness.driver.run("hostile", 1)
        self.assertEqual(harness.tuning.applied, [])
        self.assertEqual(harness.loops.calls, [])
        refused = [row["result"] for row in harness.log("refused")]
        self.assertIn("refused: 'write_file' is not one of", refused[0])
        self.assertIn("never switched off", refused[1])
        self.assertIn('"factor" must be a number from 0.25 to 4.0', refused[2])

    def test_a_link_in_the_outbox_never_leads_a_driver_message_outside_the_body(self) -> None:
        harness = Harness(self, [text_of(answer(owner="hello"))])
        outside = project(self).root / "outside"
        outside.mkdir()
        outbox = harness.org.paths.body / "outbox"
        outbox.rmdir()
        import _winapi
        _winapi.CreateJunction(str(outside), str(outbox))
        self.assertEqual(harness.driver.run("due", 1), "directed")
        self.assertEqual(list(outside.iterdir()), [])


class SteeringTests(unittest.TestCase):
    def steering(self, answers: list[str], **steer: object) -> tuple[Steering, DriverClient, FakeOrg]:
        client = DriverClient(answers)
        org = make_org(self, client, **steer)
        books, _, _ = books_for(org)
        meter = SpeedMeter(client, speed_log(org.paths, 1_000_000))
        org.client = meter
        return Steering(org, meter, lambda: books), client, org  # type: ignore[arg-type]

    def test_an_alarm_triggers_an_immediate_driver_run_once(self) -> None:
        steering, client, org = self.steering([text_of(answer()), text_of(answer())], driver_every=50)
        kept = KeptWake()  # wakes that were kept: two not kept in a row would run the Driver early on their own
        write_history(org.paths, [{"wake": 1, "verdict": "KEPT"}])
        steering.after_wake(1, kept, 10.0)
        self.assertEqual(client.driver_calls, 0)
        (org.paths.state / "quarantine" / "held").mkdir(parents=True)
        steering.after_wake(2, kept, 10.0)
        self.assertEqual(client.driver_calls, 0, "an entry waiting its turn in quarantine is not an alarm")
        ledger = {"held": {"since": time.time(), "unit": "self", "attempts": 1, "retry_at": time.time() + 60, "bytes": 10}}
        org.paths.body_git.mkdir(parents=True, exist_ok=True)
        (org.paths.body_git / "organism_quarantine.json").write_text(json.dumps(ledger), encoding="utf-8")
        steering.after_wake(2, kept, 10.0)
        self.assertEqual(client.driver_calls, 1)
        self.assertIn("alarm opened: quarantine", client.last_view)
        steering.after_wake(3, kept, 10.0)
        self.assertEqual(client.driver_calls, 1, "an alarm already open does not run the Driver again")

    def test_speed_is_recorded_per_wake_and_driver_calls_are_kept_apart(self) -> None:
        steering, client, org = self.steering([text_of(answer())], driver_every=1)
        for _ in range(3):
            org.client.complete([{"role": "system", "content": "genome"}], [{"type": "function"}])  # type: ignore[attr-defined]
        org.pool.take_peak()
        slot = org.pool.try_acquire("main", "x")
        org.pool.release(slot)  # type: ignore[arg-type]
        steering.after_wake(1, None, 30.0)
        rows = JsonlLog(org.paths.state / "speed.jsonl", 1_000_000).tail(20)
        wake = next(row for row in rows if row["kind"] == "wake")
        self.assertEqual((wake["calls"], wake["tokens_out"], wake["call_seconds"], wake["seconds"], wake["lanes_peak"], wake["lanes_allowed"]),
                         (3, 120, 6.0, 30.0, 1, org.pool.cap))
        driver = next(row for row in rows if row["kind"] == "driver")
        self.assertEqual(driver["calls"], 1)
        summary = speed_summary(JsonlLog(org.paths.state / "speed.jsonl", 1_000_000), 50)
        self.assertEqual(summary["tokens_per_second"], 20.0)
        self.assertEqual(summary["calls_per_wake"], 3.0)

    def test_three_flat_directions_raise_an_alarm(self) -> None:
        steering, client, org = self.steering([text_of(answer())] * 4, driver_every=1, alarm_flat_wakes=10000)
        for wake in range(1, 5):
            write_history(org.paths, [{"wake": wake, "verdict": "KEPT"}])
            steering.after_wake(wake, None, 5.0)
        self.assertIn(DRIVER_FLAT, [row["name"] for row in open_alarms(org.paths)])

    def test_a_failing_step_never_stops_the_loop(self) -> None:
        steering, client, org = self.steering([])
        with mock.patch("core.driver.evaluate", side_effect=RuntimeError("alarm code broke")), \
                mock.patch.object(steering.driver, "observe", side_effect=OSError("disk")):
            steering.after_wake(1, None, 1.0)
        steering.after_wake(2, None, 1.0)

    def test_state_survives_a_restart(self) -> None:
        moves = [{"do": "loop_share", "args": {"name": "explore", "factor": 2}, "reason": "more exploring"}]
        harness = Harness(self, [text_of(answer(interventions=moves))], driver_every=4)
        harness.wakes(1, 4, gain=1.0)
        harness.driver.run("due", 4)
        harness.wakes(5, 6, gain=0.0)
        harness.driver = harness.new_driver()  # a restarted runner: everything from state/driver/
        self.assertIn("proves health.py runs", current_directive(harness.org.paths))
        harness.wakes(7, 8, gain=0.0)
        self.assertEqual(harness.loops.factors["explore"], 1.0, "the window opened before the restart closed after it")
        self.assertEqual(harness.driver.due(), "4 wakes since your last run")


class GainTests(unittest.TestCase):
    def outcome(self, verdict: str, before: int, after: int) -> WakeOutcome:
        return WakeOutcome(4, "improve", "IMPROVE", verdict, "", before, after, None, None, 3, 10, 1.0, 2.0, 1, 8, (), "", None, (),
                           "checks", ())

    def test_a_wake_outcome_is_scored_by_the_loop_book(self) -> None:
        from core.loops import gain
        for verdict in ("BETTER", "REVERTED", "NEUTRAL"):
            self.assertEqual(wake_gain(self.outcome(verdict, 1, 2), "checks"), gain(self.outcome(verdict, 1, 2)))

    def test_a_record_without_an_outcome_counts_checks_gained_under_checks(self) -> None:
        class Record:
            verdict, score_before, score_after = "KEPT", "1/3", "3/3"
        self.assertEqual(wake_gain(Record(), "checks"), 2.0)
        self.assertEqual(wake_gain(None, "checks"), 0.0)

    def test_a_record_without_an_outcome_counts_its_world_gain_under_world(self) -> None:
        class Record:
            verdict, score_before, score_after, world_gain = "KEPT", "1/3", "3/3", 1.5
        self.assertEqual(wake_gain(Record(), "world"), 1.5)
        Record.world_gain = 0.0
        self.assertEqual(wake_gain(Record(), "world"), 0.0, "checks gained earn nothing under world")

    def test_the_organisms_own_books_are_used_and_a_broken_one_leaves_none(self) -> None:
        org = make_org(self, DriverClient())
        self.assertEqual(organism_books(org), Books(), "an organism without dynamics gives no books, never an error")
        books, loops, tuning = books_for(org)
        org.dynamics = lambda: books  # type: ignore[attr-defined]
        self.assertIs(organism_books(org).loops, loops)
        self.assertIs(organism_books(org).tuning, tuning)


if __name__ == "__main__":
    unittest.main()
