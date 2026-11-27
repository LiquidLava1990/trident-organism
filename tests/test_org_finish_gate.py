"""The finish gate: before the main session's finish goes through, the core runs health and every MEASURE check the way
the referee will. A check that passed in last good and fails now (or failing health) refuses finish with the fenced
end of what failed, and the wake goes on. The referee's judgement after the wake is unchanged and stays the authority.
"""

from __future__ import annotations

import contextlib
import json
import threading
import unittest
from unittest import mock

from org_helpers import ScriptedClient, finish, make_runner, temp_dir, tool

from core import finish_gate
from core.llm import ModelReply
from core.lanes import SessionProgress
from core.referee import HealthResult, Referee, Score
from core.tools import Toolbox
from core.wake import wake_once, wake_time_s

CHECK_PASS = "raise SystemExit(0)\n"
CHECK_OK_TXT = "import pathlib, sys\nprint('ok.txt holds', pathlib.Path('self/ok.txt').read_text())\nsys.exit(0 if pathlib.Path('self/ok.txt').read_text() == 'yes' else 1)\n"
CHECK_NEVER = "print('not there yet')\nraise SystemExit(1)\n"
HEALTH_OK_TXT = "import pathlib, sys\nsys.exit(0 if pathlib.Path('self/ok.txt').read_text() == 'yes' else 3)\n"


class Recorder:
    """Keeps what every finish call of the main session returned to the model."""

    def __init__(self) -> None:
        self.results: list[str] = []
        self._real = Toolbox.call

    def call(self, box: Toolbox, name: str, arguments: str | dict[str, object]) -> str:
        result = self._real(box, name, arguments)
        if name == "finish" and box._role == "main":
            self.results.append(result)
        return result

    def finish_results(self) -> list[str]:
        return list(self.results)


def history(runner: object) -> dict[str, object]:
    lines = runner.paths.history.read_text(encoding="utf-8").splitlines()  # type: ignore[attr-defined]
    return json.loads(lines[-1])


class FinishGateTests(unittest.TestCase):
    def born(self, **wake: object) -> object:
        sections = {"wake": {"wake_interval_s": 0.0, "pause_poll_s": 0.01, "max_steps": 20, **wake}}
        runner = make_runner(self, ScriptedClient([
            tool("write_file", path="self/ok.txt", content="yes"),
            tool("write_file", path="MEASURE/check_ok.py", content=CHECK_OK_TXT),
            finish("born"),
        ]), settings_sections=sections)
        self.assertEqual(wake_once(runner.org, 1).verdict, "KEPT")  # type: ignore[attr-defined]
        return runner

    def wake(self, runner: object, replies: list[ModelReply], number: int = 2) -> tuple[object, Recorder]:
        """One wake on replies (then finish for ever), with every finish result of the main session recorded."""
        recorder = Recorder()
        runner.org.client = ScriptedClient(replies)  # type: ignore[attr-defined]
        with mock.patch.object(Toolbox, "call", lambda box, name, arguments: recorder.call(box, name, arguments)):
            return wake_once(runner.org, number), recorder  # type: ignore[attr-defined]

    def test_a_regression_refuses_finish_with_the_output_and_the_wake_goes_on_to_be_kept(self) -> None:
        runner = self.born()
        record, recorder = self.wake(runner, [
            tool("write_file", path="self/ok.txt", content="no"),
            finish("broke it"),
            tool("write_file", path="self/ok.txt", content="yes"),
            tool("write_file", path="memory/lessons.md", content="notes before finish"),
        ])
        refusal = recorder.finish_results()[0]
        self.assertTrue(refusal.startswith("REFUSED: finish"), refusal)
        self.assertIn("check_ok.py", refusal)
        self.assertIn("=== output of check_ok.py begins", refusal)
        self.assertIn("    ok.txt holds no", refusal)
        self.assertIn("fix it and call finish again, the wake is not over", refusal.lower())
        self.assertTrue(recorder.finish_results()[1].startswith("finish recorded"))
        self.assertEqual((record.verdict, record.finish_refusals), ("KEPT", 1), record.reason)  # type: ignore[attr-defined]
        self.assertEqual(history(runner)["finish_refusals"], 1)
        self.assertIn("finish refused: 1 time by", (runner.paths.body / "memory" / "journal.md").read_text(encoding="utf-8"))  # type: ignore[attr-defined]

    def test_failing_health_refuses_finish(self) -> None:
        runner = self.born()
        record, recorder = self.wake(runner, [
            tool("write_file", path="self/health.py", content=HEALTH_OK_TXT),
            tool("write_file", path="MEASURE/check_ok.py", content=CHECK_PASS),
            tool("write_file", path="self/ok.txt", content="no"),
            finish("health now"),
            tool("write_file", path="self/ok.txt", content="yes"),
        ])
        refusal = recorder.finish_results()[0]
        self.assertTrue(refusal.startswith("REFUSED: finish"), refusal)
        self.assertIn("self/health.py", refusal)
        self.assertIn("exit code 3", refusal)
        self.assertEqual(record.finish_refusals, 1)  # type: ignore[attr-defined]

    def test_refusals_stop_at_the_owner_limit_and_the_referee_decides(self) -> None:
        runner = self.born(finish_refusals_max=2)
        record, recorder = self.wake(runner, [tool("write_file", path="self/ok.txt", content="no"), finish("a"), finish("b"), finish("c")])
        outcomes = recorder.finish_results()
        self.assertEqual([text.startswith("REFUSED") for text in outcomes], [True, True, False], outcomes)
        self.assertIn("the referee decides", outcomes[2])
        self.assertEqual((record.verdict, record.finish_refusals), ("REVERTED", 2))  # type: ignore[attr-defined]
        self.assertIn("check_ok.py", record.reason)  # type: ignore[attr-defined]

    def test_zero_switches_the_gate_off(self) -> None:
        runner = self.born(finish_refusals_max=0)
        fake = runner.org.sandbox._inner  # type: ignore[attr-defined]
        runs_before = fake.calls.count("check_ok.py")
        record, recorder = self.wake(runner, [tool("write_file", path="self/ok.txt", content="no"), finish("off")])
        self.assertEqual(recorder.finish_results(), [recorder.finish_results()[0]])
        self.assertTrue(recorder.finish_results()[0].startswith("finish recorded"))
        self.assertEqual(record.verdict, "REVERTED")  # type: ignore[attr-defined]
        self.assertEqual(fake.calls.count("check_ok.py") - runs_before, 1, "only the referee ran the check")

    def test_a_new_failing_check_does_not_refuse_and_is_listed(self) -> None:
        runner = self.born()
        record, recorder = self.wake(runner, [tool("write_file", path="MEASURE/check_hard.py", content=CHECK_NEVER), finish("harder check")])
        result = recorder.finish_results()[0]
        self.assertTrue(result.startswith("finish recorded"), result)
        self.assertIn("check_hard.py", result)
        self.assertEqual((record.verdict, record.finish_refusals), ("KEPT", 0), record.reason)  # type: ignore[attr-defined]

    def test_the_gate_runs_every_check_in_judge_mode_and_the_referee_still_judges(self) -> None:
        runner = self.born()
        fake = runner.org.sandbox._inner  # type: ignore[attr-defined]
        start = len(fake.modes)
        self.wake(runner, [tool("write_file", path="self/notes.md", content="x"), finish("small")])
        runs = [judge for name, judge in fake.modes[start:] if name == "check_ok.py"]
        self.assertEqual(runs, [True, True], "the gate and then the referee each run the check as the judge")

    def test_too_few_steps_left_skips_the_gate(self) -> None:
        runner = self.born(max_steps=2)
        record, recorder = self.wake(runner, [tool("write_file", path="self/ok.txt", content="no"), finish("at the last step")])
        result = recorder.finish_results()[0]
        self.assertTrue(result.startswith("finish recorded"), result)
        self.assertIn("steps", result)
        self.assertEqual(record.verdict, "REVERTED")  # type: ignore[attr-defined]

    def test_too_little_time_left_for_the_last_measured_run_skips_the_gate(self) -> None:
        runner = self.born(wake_timeout_s=600.0)
        last_run = 1.5 * wake_time_s(runner.org)  # type: ignore[attr-defined]  # the wake's time after its pace floor
        (runner.paths.state / finish_gate.FINISH_GATE_FILE).write_text(json.dumps({"seconds": last_run}), encoding="utf-8")  # type: ignore[attr-defined]
        record, recorder = self.wake(runner, [tool("write_file", path="self/ok.txt", content="no"), finish("out of time")])
        result = recorder.finish_results()[0]
        self.assertTrue(result.startswith("finish recorded"), result)
        self.assertIn("time", result)
        self.assertEqual(record.verdict, "REVERTED")  # type: ignore[attr-defined]

    def test_the_gate_records_how_long_its_run_took(self) -> None:
        runner = self.born()
        self.wake(runner, [tool("write_file", path="self/notes.md", content="x"), finish("small")])
        stored = json.loads((runner.paths.state / finish_gate.FINISH_GATE_FILE).read_text(encoding="utf-8"))  # type: ignore[attr-defined]
        self.assertGreater(stored["seconds"], 0)

    def test_an_error_inside_the_gate_is_reported_in_one_line_and_finish_goes_through(self) -> None:
        runner = self.born()
        real_score = Referee.score
        calls = [0]

        def score_breaks_in_the_gate(referee: Referee) -> object:
            calls[0] += 1
            if calls[0] == 1:
                raise RuntimeError("simulated gate failure")
            return real_score(referee)

        with mock.patch.object(Referee, "score", score_breaks_in_the_gate):
            record, recorder = self.wake(runner, [tool("write_file", path="self/notes.md", content="x"), finish("small")])
        result = recorder.finish_results()[0]
        self.assertTrue(result.startswith("finish recorded"), result)
        self.assertIn("simulated gate failure", result)
        self.assertEqual(len(result.splitlines()), 2, result)
        self.assertEqual(record.verdict, "KEPT", record.reason)  # type: ignore[attr-defined]



class FakeReferee:
    """Counts runs; health passes and every check of before still passes."""

    def __init__(self) -> None:
        self.runs = 0

    def health(self) -> HealthResult:
        self.runs += 1
        return HealthResult(True, "")

    def score(self) -> Score:
        return Score({"check_a.py": True})

    def scoring_pass(self) -> contextlib.AbstractContextManager[None]:
        return contextlib.nullcontext()


class GateRuleTests(unittest.TestCase):
    """The gate's own rules, with a fake referee, a session clock and a lane count the test controls."""

    def gate(self, *, steps_used: int = 0, seconds_left: float = 1000.0, lanes: int = 0) -> tuple[finish_gate.FinishGate, FakeReferee]:
        self.state = temp_dir(self)
        self.now = [0.0]
        self.lanes = [lanes]
        self.cancel = threading.Event()
        progress = SessionProgress(10, steps_used, seconds_left, lambda: self.now[0])
        referee = FakeReferee()
        gate = finish_gate.FinishGate(referee, Score({"check_a.py": True}), 3, progress, self.state,  # type: ignore[arg-type]
                                      running_lanes=lambda: self.lanes[0], cancel=self.cancel)
        return gate, referee

    def stored_seconds(self) -> float:
        return float(json.loads((self.state / finish_gate.FINISH_GATE_FILE).read_text(encoding="utf-8"))["seconds"])

    def store_seconds(self, seconds: float) -> None:
        (self.state / finish_gate.FINISH_GATE_FILE).write_text(json.dumps({"seconds": seconds}), encoding="utf-8")

    def test_a_time_skip_halves_the_stored_time_so_a_later_call_runs(self) -> None:
        gate, referee = self.gate(seconds_left=300.0)
        self.store_seconds(600.0)
        first = gate.before_finish()
        self.assertIn("unchecked", first.note)
        self.assertEqual((referee.runs, self.stored_seconds()), (0, 300.0))
        gate.before_finish()
        self.assertEqual((referee.runs, self.stored_seconds()), (0, 150.0))
        verdict = gate.before_finish()
        self.assertEqual(referee.runs, 1, "with the same time left the gate measures again")
        self.assertEqual(verdict.refusal, "")
        self.assertLess(self.stored_seconds(), 150.0)

    def test_running_lanes_refuse_and_count(self) -> None:
        gate, referee = self.gate(lanes=2)
        verdict = gate.before_finish()
        self.assertTrue(verdict.refusal.startswith("finish is not done: 2 lanes are still running"), verdict.refusal)
        self.assertIn("wait_lanes", verdict.refusal)
        self.assertIn("at rest", verdict.refusal)
        self.assertEqual((gate.refusals, referee.runs), (1, 0))
        self.lanes[0] = 0
        self.assertEqual(gate.before_finish().refusal, "")
        self.assertEqual((gate.refusals, referee.runs), (1, 1))

    def test_lane_refusals_stop_at_the_limit(self) -> None:
        gate, referee = self.gate(lanes=1)
        refusals = [bool(gate.before_finish().refusal) for _ in range(4)]
        self.assertEqual(refusals, [True, True, True, False])
        self.assertEqual(referee.runs, 0)

    def test_a_cancelled_wake_skips_without_calling_the_referee(self) -> None:
        gate, referee = self.gate(lanes=3)
        self.cancel.set()
        verdict = gate.before_finish()
        self.assertEqual((verdict.refusal, referee.runs, gate.refusals), ("", 0, 0))
        self.assertEqual(len(verdict.note.splitlines()), 1)
        self.assertIn("unchecked", verdict.note)

    def test_two_steps_left_runs_and_one_step_left_skips(self) -> None:
        gate, referee = self.gate(steps_used=8)
        gate.before_finish()
        self.assertEqual(referee.runs, 1)
        gate, referee = self.gate(steps_used=9)
        self.assertIn("steps", gate.before_finish().note)
        self.assertEqual(referee.runs, 0)

    def test_time_left_is_read_from_the_session_clock(self) -> None:
        gate, referee = self.gate(seconds_left=100.0)
        self.store_seconds(40.0)
        self.now[0] = 30.0
        self.assertIn("unchecked", gate.before_finish().note)
        self.assertEqual(referee.runs, 0)


if __name__ == "__main__":
    unittest.main()
