"""The referee's time for each check follows what the check measured in kept wakes (DESIGN.md 5): the configured
times are floors, a check never timed gets at least what a command of the organism may run for, a timeout is named
as one with its seconds, and the finish gate gives every check exactly the referee's time."""

from __future__ import annotations

import json
import threading
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path

from org_helpers import FakeResult, fast_settings, make_project, make_runner, temp_dir

from core.finish_gate import FinishGate
from core.lanes import SessionProgress
from core.referee import (
    CHECK_SHARE_OF_WAKE, CHECK_TIMES_FILE, HEALTH_SCRIPT, NOT_RUN_TEXT, TIMES_KEPT, HealthResult, Referee, RefereeTimes, Score, judge,
)
from core.settings import RefereeSettings
from core.wake import wake_time_s

FLOORS = RefereeSettings(health_timeout_s=60.0, check_timeout_s=60.0)


class TimedSandbox:
    """Records the time the core gives each run; a run lasts the seconds set for its script, or hangs. Its clock
    moves on by the seconds each run used, so the referee's budget for a scoring pass can be checked."""

    def __init__(self) -> None:
        self.seconds: dict[str, float] = {}
        self.hangs: set[str] = set()
        self.given: list[tuple[str, float]] = []
        self.now = 1000.0

    def clock(self) -> float:
        return self.now

    def run_python(self, script: Path, args: Sequence[str], timeout_s: float, stdin_text: str = "", *,
                   judge: bool = False, beat: Callable[[], None] | None = None) -> FakeResult:
        name = HEALTH_SCRIPT if Path(script).name == Path(HEALTH_SCRIPT).name else Path(script).name
        self.given.append((name, timeout_s))
        took = self.seconds.get(name, 0.1)
        if name in self.hangs or took >= timeout_s:
            self.now += timeout_s
            return FakeResult(-1, "", "", True, timeout_s)
        self.now += took
        return FakeResult(0, "", "", False, took)

    def time_given(self, name: str) -> float:
        return [seconds for script, seconds in self.given if script == name][-1]


class RefereeTimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_project(temp_dir(self) / "proj")
        self.paths.state.mkdir()
        (self.paths.body / "MEASURE").mkdir(parents=True)
        (self.paths.body / "self").mkdir()
        (self.paths.body / "MEASURE" / "check_a.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        (self.paths.body / HEALTH_SCRIPT).write_text("raise SystemExit(0)\n", encoding="utf-8")
        self.settings = fast_settings(self.paths)
        self.sandbox = TimedSandbox()
        self.command_s = 300.0
        self.wake_s = 1200.0  # a quarter of it, 300 s, is the most one check is given
        self.referee = self.new_referee()

    def new_referee(self) -> Referee:
        times = RefereeTimes(command_s=lambda: self.command_s, wake_s=lambda: self.wake_s, clock=self.sandbox.clock)
        return Referee(self.sandbox, self.paths, FLOORS, lambda: self.settings.budgets, times=times)  # type: ignore[arg-type]

    def add_checks(self, *names: str) -> None:
        for name in names:
            (self.paths.body / "MEASURE" / name).write_text("raise SystemExit(0)\n", encoding="utf-8")

    def kept_wake(self) -> Score:
        """health and the checks run, then the wake is kept: its timings are stored with the score."""
        self.referee.health()
        score = self.referee.score()
        self.referee.store_score(score)
        return score

    def test_a_check_never_timed_gets_what_a_command_may_run_for(self) -> None:
        self.referee.score()
        self.assertEqual(self.sandbox.time_given("check_a.py"), 300.0)
        self.command_s = 10.0
        self.referee.health()
        self.assertEqual(self.sandbox.time_given(HEALTH_SCRIPT), 60.0, "never under the configured floor")

    def test_a_check_that_took_50_s_in_kept_wakes_gets_more_than_60_s(self) -> None:
        self.sandbox.seconds = {"check_a.py": 50.0, HEALTH_SCRIPT: 70.0}
        self.kept_wake()
        self.referee = self.new_referee()  # read back from state/, as after a restart
        self.referee.health()
        self.referee.score()
        self.assertEqual(self.sandbox.time_given("check_a.py"), 150.0)
        self.assertEqual(self.sandbox.time_given(HEALTH_SCRIPT), 210.0)
        self.assertEqual(self.referee.time_for("check_a.py"), 150.0)

    def test_timings_of_a_wake_not_kept_are_forgotten(self) -> None:
        self.sandbox.seconds = {"check_a.py": 200.0}
        self.referee.score()
        self.referee.forget_timings()
        self.referee.store_score(Score({"check_a.py": True}))
        self.assertEqual(self.referee.time_for("check_a.py"), 300.0)

    def test_a_hanging_check_is_reported_as_timed_out_with_its_seconds(self) -> None:
        self.sandbox.seconds = {"check_a.py": 50.0}
        before = self.kept_wake()
        self.sandbox.hangs = {"check_a.py", HEALTH_SCRIPT}
        after = self.referee.score()
        self.assertIn("timed out after 150 s", after.outputs["check_a.py"])
        verdict = judge(before, after, [], HealthResult(True, ""), True)
        self.assertIn("check_a.py (timed out after 150 s)", verdict.reason)
        health = self.referee.health()
        self.assertIn("timed out after 60 s", health.tail, "timed at 0.1 s in the kept wake: the floor")
        self.assertIn("timed out after 60 s", judge(before, after, [], health, True).reason)

    def test_the_finish_gate_gives_every_check_the_referees_time(self) -> None:
        self.sandbox.seconds = {"check_a.py": 50.0}
        before = self.kept_wake()
        gate = FinishGate(self.referee, before, 3, SessionProgress(10), self.paths.state, running_lanes=lambda: 0,
                          cancel=threading.Event())
        self.sandbox.given.clear()
        self.assertEqual(gate.before_finish().refusal, "")
        by_gate = list(self.sandbox.given)
        self.sandbox.given.clear()
        self.referee.health()
        self.referee.score()
        self.assertEqual(by_gate, self.sandbox.given)
        self.sandbox.hangs = {"check_a.py"}
        self.assertIn("check_a.py (timed out after 150 s)", gate.before_finish().refusal)

    def test_the_stored_timings_are_bounded(self) -> None:
        (self.paths.body / "MEASURE" / "check_b.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        for _ in range(TIMES_KEPT + 4):
            self.kept_wake()
        (self.paths.body / "MEASURE" / "check_b.py").unlink()
        self.kept_wake()
        stored = json.loads((self.paths.state / CHECK_TIMES_FILE).read_text(encoding="utf-8"))
        self.assertEqual(set(stored), {"check_a.py", HEALTH_SCRIPT}, "a check that is gone is forgotten")
        self.assertEqual(len(stored["check_a.py"]), TIMES_KEPT)

    def test_the_runner_gives_the_referee_the_organisms_command_time(self) -> None:
        runner = make_runner(self, object())
        org = runner.org
        quarter = CHECK_SHARE_OF_WAKE * wake_time_s(org)  # type: ignore[arg-type]
        expected = max(org.settings.referee.check_timeout_s, min(quarter, org.settings.tools.run_timeout_max_s))
        self.assertEqual(org.referee.time_for("never_seen.py"), expected)

    def test_a_slow_check_never_ratchets_past_a_quarter_of_the_wake(self) -> None:
        """Each kept run feeds the next limit (three times the slowest run): without a ceiling a check that sleeps
        as long as it is allowed would double its time every wake."""
        self.wake_s = 400.0
        self.sandbox.seconds = {"check_a.py": 50.0}
        self.kept_wake()
        self.assertEqual(self.referee.time_for("check_a.py"), 100.0, "3 x 50 s capped at a quarter of 400 s")
        self.sandbox.seconds = {"check_a.py": 99.0}
        for _ in range(3):
            self.kept_wake()
        self.assertEqual(self.referee.time_for("check_a.py"), 100.0)
        self.assertEqual(max(seconds for _, seconds in self.sandbox.given), 100.0)
        self.wake_s = 160.0
        self.assertEqual(self.referee.time_for("check_a.py"), 60.0, "a quarter of 160 s is under the 60 s floor: the floor stands")

    def test_one_scoring_pass_gets_one_wake_time_and_checks_left_over_are_not_run(self) -> None:
        self.wake_s = 400.0
        self.add_checks("check_b.py", "check_c.py", "check_d.py", "check_e.py", "check_f.py")
        self.sandbox.seconds = {f"check_{letter}.py": 40.0 for letter in "abcdef"}
        before = self.kept_wake()  # each check took 40 s: 120 s, capped at 100 s, is its time from now on
        self.sandbox.seconds = {f"check_{letter}.py": 90.0 for letter in "abcdef"}
        with self.referee.scoring_pass():
            health = self.referee.health()
            after = self.referee.score()
        self.assertTrue(health.ok)
        given = [seconds for name, seconds in self.sandbox.given[-5:]]
        self.assertEqual(given[:4], [100.0] * 4)
        self.assertAlmostEqual(given[4], 400.0 - 0.1 - 360.0, places=6, msg="the fifth check gets what is left of the pass")
        self.assertAlmostEqual(after.timeouts["check_e.py"], 39.9, places=6)
        self.assertEqual(after.not_run, frozenset({"check_f.py"}))
        self.assertFalse(after.results["check_f.py"], "a check the pass had no time for counts as failing")
        self.assertEqual(len(self.sandbox.given), 7 + 6, "check_f.py never ran")
        self.assertIn(NOT_RUN_TEXT, after.outputs["check_f.py"])
        verdict = judge(before, after, [], health, True)
        self.assertIn(f"check_f.py ({NOT_RUN_TEXT})", verdict.reason)
        gate = FinishGate(self.referee, before, 3, SessionProgress(10), self.paths.state, running_lanes=lambda: 0,
                          cancel=threading.Event())
        self.assertIn(f"check_f.py ({NOT_RUN_TEXT})", gate.before_finish().refusal, "the finish gate keeps the same budget")


if __name__ == "__main__":
    unittest.main()
