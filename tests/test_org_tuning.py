"""Tuning (DESIGN.md 6b): a tune is journalled, judged by the yield after it, undone with a lesson when yield
fell; the owner's locks; the core's self-tuning from measured wakes."""

from __future__ import annotations

import dataclasses
import json
import unittest

from org_cortex_helpers import seed_host
from org_dynamics_helpers import Project, outcome

from core.errors import OptionError
from core.outcome import NOVELTY_CREDIT, FamilyGain
from core.settings import WorldSettings, apply_options, read_options
from core.tuning import TUNABLE, Tuning


def self_tune(tuning: Tuning, records: list[dict[str, object]], node_load: float | None = None, pace: object = None) -> list[str]:
    """Self-tuning as the wake runs it: its moves from the seed's self_tune through a policy host."""
    return tuning.self_tune(records, node_load, pace, host=seed_host())  # type: ignore[arg-type]


class FakePace:
    """A pace (core.speed): self-tuning reads whether the model slowed. Its call budget is a run-time floor that
    self-tuning must never store, so the tests give a large one to prove it is not."""

    def __init__(self, call_budget: float = 100.0, slowed: bool = False) -> None:
        self._call_budget = call_budget
        self._slowed = slowed

    def slowed(self) -> bool:
        return self._slowed

    def call_budget_s(self) -> float:
        return self._call_budget


class ExamCadenceTests(unittest.TestCase):
    def test_an_exam_where_every_family_had_full_marks_is_marked_for_self_tuning(self) -> None:
        project = Project(self)
        tuning = Tuning(project.paths, project.current)
        full, near = FamilyGain("codec", 2, full_marks=True), FamilyGain("graph_search", share_change=0.3)
        tuning.judge(outcome(1, "exam", "IDLE", world=(full,)))
        tuning.judge(outcome(2, "exam", "IDLE", world=(full, near)))
        recent = json.loads((project.paths.state / "tuning.json").read_text(encoding="utf-8"))["recent"]
        self.assertEqual([row["full"] for row in recent], [True, False])


class TuneJudgeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project(self, loops={"tune_window": 3}, steer={"reward": "checks"})  # outcome() wakes are paid by checks
        self.tuning = Tuning(self.project.paths, self.project.current)
        self.lessons = self.project.paths.body / "memory" / "lessons.md"

    def feed(self, first: int, verdicts: list[str]) -> None:
        for offset, verdict in enumerate(verdicts):
            self.tuning.judge(outcome(first + offset, verdict=verdict))

    def test_a_tune_followed_by_lower_yield_is_undone_with_a_lesson(self) -> None:
        self.feed(1, ["BETTER", "BETTER", "BETTER"])
        message = self.tuning.apply("max_steps", 40, "fewer steps should be enough", "organism")
        self.assertIn("judged over the next 3 wakes", message)
        self.assertEqual(read_options(self.project.paths.options)["max_steps"], 40)
        self.feed(4, ["NEUTRAL", "REVERTED", "NEUTRAL"])
        self.assertNotIn("max_steps", read_options(self.project.paths.options))
        lesson = self.lessons.read_text(encoding="utf-8")
        self.assertIn("max_steps from 20 to 40 by the organism (fewer steps should be enough)", lesson)
        self.assertIn("put it back", lesson)
        row = next(row for row in self.tuning.status() if row["option"] == "max_steps")
        self.assertEqual(row["who"], "core")
        self.assertIn("undone", str(row["reason"]))

    def test_a_tune_followed_by_equal_or_better_yield_stays(self) -> None:
        self.feed(1, ["NEUTRAL"] * 3)
        self.tuning.apply("temperature", 0.3, "steadier", "driver")
        self.feed(4, ["BETTER", "NEUTRAL", "NEUTRAL"])
        self.assertEqual(read_options(self.project.paths.options)["temperature"], 0.3)
        self.assertFalse(self.lessons.exists())

    def test_undo_restores_an_earlier_owner_value(self) -> None:
        self.project.paths.options.write_text(json.dumps({"max_steps": 70}), encoding="utf-8")
        self.feed(1, ["BETTER"] * 3)
        self.tuning.apply("max_steps", 30, "try fewer", "organism")
        self.feed(4, ["REVERTED"] * 3)
        self.assertEqual(read_options(self.project.paths.options)["max_steps"], 70)

    def test_under_the_world_reward_a_tune_is_never_undone_by_exam_phase(self) -> None:
        """P-57 F7: gain lands on exam wakes only. With an unchanged World every exam pays the same, so the tune must
        stay, whichever wakes of its window happened to hold an exam."""
        self.project.settings = dataclasses.replace(
            self.project.settings, steer=dataclasses.replace(self.project.settings.steer, reward="world"))
        paid = (FamilyGain("codec", share_change=0.5),)

        def wake(number: int) -> None:
            exam = number % 4 == 0
            self.tuning.judge(outcome(number, "exam" if exam else "improve", reward="world", world=paid if exam else ()))

        for number in range(1, 13):
            wake(number)
        message = self.tuning.apply("max_steps", 40, "fewer steps should be enough", "organism")
        self.assertIn("judged over the next 3 graded exams", message)
        for number in range(13, 27):
            wake(number)
        self.assertEqual(read_options(self.project.paths.options)["max_steps"], 40)
        self.assertFalse(self.lessons.exists(), "no false lesson that the tune lowered yield")
        journal = (self.project.paths.state / "tuning.jsonl").read_text(encoding="utf-8")
        self.assertIn('"judged": "kept"', journal)

    def test_a_value_changed_since_is_left_alone(self) -> None:
        self.feed(1, ["BETTER"] * 3)
        self.tuning.apply("max_steps", 30, "try fewer", "organism")
        self.project.paths.options.write_text(json.dumps({"max_steps": 99}), encoding="utf-8")
        self.feed(4, ["REVERTED"] * 3)
        self.assertEqual(read_options(self.project.paths.options)["max_steps"], 99)
        self.assertFalse(self.lessons.exists())


class LockTests(unittest.TestCase):
    def test_locked_options_refuse_clearly_and_unlock(self) -> None:
        project = Project(self)
        tuning = Tuning(project.paths, project.current)
        tuning.lock("temperature", True)
        message = tuning.apply("temperature", 0.2, "colder", "organism")
        self.assertTrue(message.startswith("REFUSED") and "locked" in message, message)
        self.assertTrue(next(row for row in tuning.status() if row["option"] == "temperature")["locked"])
        tuning.lock("temperature", False)
        self.assertIn("set from", tuning.apply("temperature", 0.2, "colder", "organism"))
        with self.assertRaisesRegex(OptionError, "unknown option"):
            tuning.lock("nonsense", True)

    def test_reason_and_who_are_required(self) -> None:
        tuning = Tuning(Project(self).paths, Project(self).current)
        self.assertIn("give a reason", tuning.apply("temperature", 0.2, " ", "organism"))
        self.assertIn("who must be", tuning.apply("temperature", 0.2, "r", "someone"))


class SelfTuneTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project(self)
        self.tuning = Tuning(self.project.paths, self.project.current)
        self.next_wake = 100

    def settle(self) -> None:
        """Judge every pending cortex move over its window with an even yield (kept), so self-tuning may move it again."""
        for _ in range(self.project.settings.loops.tune_window):
            self.tuning.judge(outcome(self.next_wake))
            self.next_wake += 1

    def test_steps_and_time_follow_the_90th_percentile(self) -> None:
        self.project.settings = dataclasses.replace(
            self.project.settings, wake=dataclasses.replace(self.project.settings.wake, max_steps=200, wake_timeout_s=3600.0))
        records = [{"steps": 10 + index % 5, "end_reason": "finish", "wall_s": 100.0} for index in range(12)]
        moves = self_tune(self.tuning, records)
        options = read_options(self.project.paths.options)
        self.assertLess(options["max_steps"], 200)
        self.assertLess(options["wake_timeout_s"], 3600)
        self.assertEqual(len(moves), 2, moves)
        self.assertNotIn("max_lanes", options)

    def test_steps_rise_when_wakes_hit_the_limit(self) -> None:
        records = [{"steps": 20, "end_reason": "max_steps", "wall_s": 100.0} for _ in range(12)]
        self_tune(self.tuning, records)
        self.assertGreater(read_options(self.project.paths.options)["max_steps"], 20)

    def test_a_locked_option_is_never_self_tuned(self) -> None:
        self.tuning.lock("max_steps", True)
        self_tune(self.tuning, [{"steps": 20, "end_reason": "max_steps", "wall_s": 100.0} for _ in range(12)])
        self.assertNotIn("max_steps", read_options(self.project.paths.options))

    def test_wake_interval_follows_productivity(self) -> None:
        self.project.settings = dataclasses.replace(
            self.project.settings, wake=dataclasses.replace(self.project.settings.wake, wake_interval_s=60.0))
        for wake in range(1, 13):
            self.tuning.judge(outcome(wake, verdict="BETTER"))
        self_tune(self.tuning, [])
        self.assertEqual(read_options(self.project.paths.options)["wake_interval_s"], 45.0)
        for wake in range(13, 30):
            self.tuning.judge(outcome(wake, verdict="FAILED"))
        self_tune(self.tuning, [])
        self.assertEqual(read_options(self.project.paths.options)["wake_interval_s"], 90.0)

    def test_a_busy_node_lengthens_the_wake_interval_whatever_the_yield(self) -> None:
        """Node load is read too: productive wakes would shorten the interval, but a node at its busy ceiling wins."""
        self.project.settings = dataclasses.replace(
            self.project.settings, wake=dataclasses.replace(self.project.settings.wake, wake_interval_s=60.0))
        for wake in range(1, 13):
            self.tuning.judge(outcome(wake, verdict="BETTER"))
        moves = self_tune(self.tuning, [], 1.5)
        self.assertEqual(read_options(self.project.paths.options)["wake_interval_s"], 75.0)
        self.assertIn("node", " ".join(moves))
        self_tune(self.tuning, [], 0.2)
        self.assertEqual(read_options(self.project.paths.options)["wake_interval_s"], 75.0, "the move waits for its verdict")
        for wake in range(13, 13 + self.project.settings.loops.tune_window):
            self.tuning.judge(outcome(wake, verdict="BETTER"))
        self_tune(self.tuning, [], 0.2)
        self.assertEqual(read_options(self.project.paths.options)["wake_interval_s"], 45.0, "a quiet node lets yield decide again")

    def with_settings(self, section: str, **values: object) -> None:
        settings = self.project.settings
        self.project.settings = dataclasses.replace(settings, **{section: dataclasses.replace(getattr(settings, section), **values)})

    def test_exam_every_set_by_the_organism_survives_self_tuning(self) -> None:
        """Seen live at wake 10: the organism set exam_every to 1 and self-tuning moved it to 3."""
        self.with_settings("world", enabled=True)
        self.tuning.judge(outcome(1))
        self.assertIn("set from", self.tuning.apply("exam_every", 1, "an exam every wake", "organism"))
        self.with_settings("urges", exam_every=1)  # the options file is read back at the next wake
        self.tuning.judge(outcome(2, "exam", world_level_before=3, world_level_after=3))
        self_tune(self.tuning, [])
        self.assertEqual(read_options(self.project.paths.options)["exam_every"], 1, "inside its evidence window it is left alone")
        for wake in range(3, 3 + self.tuning.window()):
            self.tuning.judge(outcome(wake, "exam", world_level_before=3, world_level_after=3))
        self_tune(self.tuning, [])
        self.assertEqual(read_options(self.project.paths.options)["exam_every"], 2, "the option's own range: 1 is allowed, so 2 follows")

    def test_a_call_budget_never_becomes_a_stored_wake_time(self) -> None:
        """The floor of call budgets is applied at run time (core.speed.Pace.wake_time_s); a stored value moves only
        from what the wakes took."""
        records = [{"steps": 10, "end_reason": "finish", "wall_s": 100.0} for _ in range(12)]
        self_tune(self.tuning, records, None, FakePace(call_budget=1000.0))
        self.assertEqual(read_options(self.project.paths.options)["wake_timeout_s"], 2400.0, "halfway to 200 s, cut to one step")
        self.settle()
        self.with_settings("wake", wake_timeout_s=400.0)
        self_tune(self.tuning, records, None, FakePace(call_budget=1000.0))
        self.assertEqual(read_options(self.project.paths.options)["wake_timeout_s"], 300.0, "no lift to 3 call budgets")

    def test_a_wake_where_the_node_never_answered_is_no_sample(self) -> None:
        """A wake the node never answered measured a dead node, not how long wakes or lanes need."""
        live = [{"steps": 10, "end_reason": "finish", "wall_s": 1000.0, "tokens_out": 5000} for _ in range(10)]
        dead = [{"steps": 0, "end_reason": "timeout", "wall_s": 3600.0, "tokens_out": 0, "lanes": 2, "lanes_timed_out": 2,
                 "lanes_step_limit": 0, "lane_steps_max": 0, "lane_seconds_max": 1800.0} for _ in range(5)]
        self_tune(self.tuning, live + dead, None, FakePace())
        options = read_options(self.project.paths.options)
        self.assertEqual(options["wake_timeout_s"], 2800.0, "halfway from 3600 to twice the live wakes' 1000 s")
        self.assertNotIn("lane_timeout_s", options, "lanes cut by a dead node are no cut lanes")

    def test_the_live_wake_17_row_is_no_sample(self) -> None:
        """Live: wake 17 answered one step (143 tokens), then the node was down for three hours; its 183 minute wall
        time pushed the wake time limit up. It is no sample: the mind was absent (core.lanes.mind_absent)."""
        live = [{"steps": 10, "end_reason": "finish", "wall_s": 1000.0, "tokens_out": 5000} for _ in range(10)]
        wake_17 = {"wake": 17, "verdict": "IDLE", "end_reason": "timeout", "steps": 1, "model_calls": 2, "tokens_out": 143,
                   "wall_s": 10962.0}
        self_tune(self.tuning, live + [dict(wake_17, wake=17 + n) for n in range(3)], None, FakePace())
        self.assertEqual(read_options(self.project.paths.options)["wake_timeout_s"], 2800.0,
                         "only the live wakes count: three such rows in the window would read as wakes cut by time")

    def test_a_wake_that_ran_out_its_time_in_one_tool_call_is_a_sample(self) -> None:
        """The organism can end a wake by timeout after 1 step with one long command. The core's own measure says the
        node answered (little unanswered time, the time went into the tool call), so it is a sample like any other."""
        live = [{"steps": 10, "end_reason": "finish", "wall_s": 1000.0, "tokens_out": 5000} for _ in range(10)]
        tool_bound = [{"wake": 17 + n, "end_reason": "timeout", "steps": 1, "wall_s": 3600.0, "unanswered_s": 4.0,
                       "tool_s": 3590.0, "tokens_out": 143} for n in range(3)]
        self_tune(self.tuning, live + tool_bound, None, FakePace())
        self.assertGreater(read_options(self.project.paths.options)["wake_timeout_s"], 3600.0, "wakes cut by time raise it")

    def test_self_tuning_reacts_within_its_own_window(self) -> None:
        """history_rows (500, a dashboard cap) needed about 100 bad wakes to show a slowdown."""
        calm = [{"steps": 10, "end_reason": "finish", "wall_s": 100.0} for _ in range(490)]
        slow = [{"steps": 10, "end_reason": "timeout", "wall_s": 3600.0} for _ in range(3)]
        self.assertLessEqual(self.tuning.window(), 20)
        self_tune(self.tuning, calm + slow, None, FakePace(call_budget=100.0))
        self.assertGreater(read_options(self.project.paths.options)["wake_timeout_s"], 3600.0)

    def test_a_slowed_model_counts_as_a_busy_node(self) -> None:
        self.with_settings("wake", wake_interval_s=60.0)
        for wake in range(1, 13):
            self.tuning.judge(outcome(wake, verdict="BETTER"))
        moves = self_tune(self.tuning, [], 0.2, FakePace(slowed=True))
        self.assertEqual(read_options(self.project.paths.options)["wake_interval_s"], 75.0)
        self.assertIn("slowed", " ".join(moves))

    def test_lane_time_and_steps_follow_the_lanes_alone(self) -> None:
        cut = [{"steps": 10, "end_reason": "finish", "wall_s": 100.0, "lanes": 2, "lanes_timed_out": 1, "lanes_step_limit": 1,
                "lane_steps_max": 80, "lane_seconds_max": 1200.0} for _ in range(12)]
        self_tune(self.tuning, cut, None, FakePace(call_budget=100.0))
        options = read_options(self.project.paths.options)
        self.assertEqual((options["lane_timeout_s"], options["lane_max_steps"]), (1500.0, 100))
        self.settle()
        self.with_settings("lanes", lane_timeout_s=1500.0, lane_max_steps=100)
        quick = [{"steps": 10, "end_reason": "finish", "wall_s": 100.0, "lanes": 2, "lanes_timed_out": 0, "lanes_step_limit": 0,
                  "lane_steps_max": 5, "lane_seconds_max": 60.0, "lane_steps_finished_max": 5, "lane_seconds_finished_max": 60.0}
                 for _ in range(12)]
        self_tune(self.tuning, quick, None, FakePace(call_budget=1000.0))
        self.assertEqual(read_options(self.project.paths.options)["lane_timeout_s"], 1000.0,
                         "halfway to 120 s cut to one step; the call budget floor is the run's")
        self.assertLess(read_options(self.project.paths.options)["lane_max_steps"], 80)

    def test_lane_time_is_not_raised_without_cut_lanes(self) -> None:
        """Seen live: no lane cut, lanes took 905 s at the 90th percentile, yet lane time rose to two call budgets."""
        self.with_settings("lanes", lane_timeout_s=1800.0)
        finished = [{"steps": 10, "end_reason": "finish", "wall_s": 2000.0, "lanes": 2, "lanes_timed_out": 0, "lanes_step_limit": 0,
                     "lane_steps_max": 30, "lane_seconds_max": 905.0, "lane_steps_finished_max": 30, "lane_seconds_finished_max": 905.0}
                    for _ in range(12)]
        self_tune(self.tuning, finished, None, FakePace(call_budget=3633.0))
        self.assertNotIn("lane_timeout_s", read_options(self.project.paths.options))

    def test_inflated_live_times_come_down_within_four_self_tunes(self) -> None:
        """The live stored values: lanes take 905 s and wakes 2300 s at the 90th percentile, nothing is cut."""
        self.with_settings("lanes", lane_timeout_s=7244.34)
        self.with_settings("wake", wake_timeout_s=10866.51)
        wakes = [{"steps": 10, "end_reason": "finish", "wall_s": 2300.0, "tokens_out": 9000, "lanes": 2, "lanes_timed_out": 0,
                  "lanes_step_limit": 0, "lane_steps_max": 30, "lane_seconds_max": 905.0, "lane_steps_finished_max": 30,
                  "lane_seconds_finished_max": 905.0} for _ in range(10)]
        for _ in range(4):
            self_tune(self.tuning, wakes, None, FakePace(call_budget=3633.0))
            options = read_options(self.project.paths.options)
            self.with_settings("lanes", lane_timeout_s=options["lane_timeout_s"])
            self.with_settings("wake", wake_timeout_s=options["wake_timeout_s"])
            self.settle()
        self.assertAlmostEqual(options["lane_timeout_s"], 2187.45, places=1, msg="the first move cut to one step, then halfway")
        self.assertAlmostEqual(options["wake_timeout_s"], 5383.31, places=1, msg="three moves; the fourth was under 10 percent")
        self_tune(self.tuning, wakes, None, FakePace(call_budget=3633.0))
        settled = read_options(self.project.paths.options)
        self.assertEqual((settled["lane_timeout_s"], settled["wake_timeout_s"]), (options["lane_timeout_s"], options["wake_timeout_s"]),
                         "the next step is under 10 percent")

    def test_one_cut_lane_in_16_leaves_lane_time_alone(self) -> None:
        """A lane cut by the limit ran exactly as long as the limit: it is no sample of how long lanes need."""
        self.with_settings("lanes", lane_timeout_s=1200.0, lane_max_steps=60)
        one_cut = [{"steps": 10, "end_reason": "finish", "wall_s": 100.0, "lanes": 16, "lanes_timed_out": int(index == 11),
                    "lanes_step_limit": 0, "lane_steps_max": 30, "lane_seconds_max": 1200.0 if index == 11 else 600.0,
                    "lane_steps_finished_max": 30, "lane_seconds_finished_max": 600.0} for index in range(12)]
        self_tune(self.tuning, one_cut, None, FakePace(call_budget=100.0))
        options = read_options(self.project.paths.options)
        self.assertNotIn("lane_timeout_s", options, "finished lanes took half the limit: twice their p90 is the limit")
        self.assertNotIn("lane_max_steps", options)

    def test_resetting_the_same_value_does_not_start_a_hold(self) -> None:
        hit = [{"steps": 20, "end_reason": "max_steps", "wall_s": 100.0} for _ in range(12)]
        self.tuning.judge(outcome(1))
        self.assertIn("already 20", self.tuning.apply("max_steps", 20, "keep it where it is", "organism"))
        self_tune(self.tuning, hit)
        self.assertGreater(read_options(self.project.paths.options)["max_steps"], 20, "no change was made, so nothing is held")
        self.assertIn("set from", self.tuning.apply("max_steps", 30, "thirty", "organism"))
        self.with_settings("wake", max_steps=30)  # the options file is read back at the next wake
        for wake in range(2, 2 + self.tuning.window()):
            self.tuning.judge(outcome(wake))
        self.assertIn("already 30", self.tuning.apply("max_steps", 30, "thirty again", "driver"))
        self_tune(self.tuning, [{"steps": 30, "end_reason": "max_steps", "wall_s": 100.0} for _ in range(12)])
        self.assertGreater(read_options(self.project.paths.options)["max_steps"], 30, "setting it again does not renew the hold")

    def test_exam_cadence_quickens_while_levels_move(self) -> None:
        self.project.settings = dataclasses.replace(self.project.settings, world=WorldSettings(enabled=True, reserved_every=4))
        self.tuning.judge(outcome(1, "exam", world_level_before=2, world_level_after=3))
        self_tune(self.tuning, [])
        self.assertEqual(read_options(self.project.paths.options)["exam_every"], 4)
        for wake in range(2, 2 + self.project.settings.loops.tune_window):  # the move is judged before exams move again
            self.tuning.judge(outcome(wake, "exam", world_level_before=3, world_level_after=3))
        self.project.settings = dataclasses.replace(self.project.settings, urges=dataclasses.replace(self.project.settings.urges, exam_every=8))
        self_tune(self.tuning, [])
        self.assertEqual(read_options(self.project.paths.options)["exam_every"], 9, "flat levels: one later, under the cap of 10")


class WorldPlateauTests(unittest.TestCase):
    """P-57 F1: under the World reward only exam wakes can pay, so self-tuning must judge by exams and never ratchet
    one way on a plateau: the interval and the exam cadence stay under the owner's caps."""

    def setUp(self) -> None:
        self.project = Project(self, steer={"reward": "world"}, wake={"wake_interval_s": 60.0, "pause_poll_s": 0.01, "max_steps": 20})
        self.tuning = Tuning(self.project.paths, self.project.current)
        self.base = self.project.settings

    def run_wakes(self, wakes: range, exam_gain: FamilyGain) -> None:
        """Wakes as the runner judges them: an exam every 6th wake paying exam_gain, self-tuning every 10th."""
        for wake in wakes:
            exam = wake % 6 == 0
            self.tuning.judge(outcome(wake, "exam" if exam else "improve", "NEUTRAL", reward="world",
                                      world=(exam_gain,) if exam else ()))
            if wake % 10 == 0:
                self.project.settings = apply_options(self.base, read_options(self.project.paths.options))
                self_tune(self.tuning, [])
        self.project.settings = apply_options(self.base, read_options(self.project.paths.options))

    def test_fifty_plateau_wakes_stay_under_the_caps(self) -> None:
        self.run_wakes(range(1, 51), FamilyGain("codec"))
        self.run_wakes(range(51, 401), FamilyGain("codec"))
        self.assertLessEqual(self.project.settings.wake.wake_interval_s, 600.0)
        self.assertLessEqual(self.project.settings.urges.exam_every, 10)

    def test_a_reserved_sitting_with_no_level_is_not_read_as_flat(self) -> None:
        self.run_wakes(range(1, 51), FamilyGain("diagnosis", credit_key=NOVELTY_CREDIT))
        self.assertEqual(self.project.settings.urges.exam_every, 5, "a novelty sitting never moves a practice level")

    def test_a_run_of_paid_exams_shortens_the_interval(self) -> None:
        self.run_wakes(range(1, 31), FamilyGain("codec", share_change=0.2))
        self.assertLess(self.project.settings.wake.wake_interval_s, 60.0)

    def test_the_caps_are_owner_options(self) -> None:
        self.assertEqual(self.base.loops.selftune_interval_max_s, 600.0)
        self.assertEqual(self.base.loops.selftune_exam_every_max, 10)
        self.assertNotIn("selftune_interval_max_s", TUNABLE)
        self.assertNotIn("selftune_exam_every_max", TUNABLE)


if __name__ == "__main__":
    unittest.main()
