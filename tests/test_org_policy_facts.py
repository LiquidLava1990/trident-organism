"""P-43: a lost or hurt wake is tied to the cortex policy that governs it, in the kernel's facts of the next wake.

Every signal is the core's own record: the history row, the flight recorder's main session, the speed log's cuts,
the Driver's log and the cortex fault log. A revert by the organism's own checks is no policy matter.
"""

from __future__ import annotations

import json
import re
import unittest

from org_helpers import ScriptedClient, fast_settings, make_project, make_runner, temp_dir, tool

from core.cortex_host import FAULTS_FILE
from core.driver import DriverStore
from core.lanes import FlightRecorder
from core.policy_facts import find_cycle, policy_note
from core.referee import JsonlLog
from core.speed import CALL, CUT, DRIVER, WAKE, speed_log
from core.wake import wake_once

DASHES = re.compile("[\u2013\u2014]")
SCRIPTS = [f"work/bookkeeping_{index}.py" for index in range(6)]
HOW = ("cortex_checkout", "add a test that fails before your change", "run_python work/cortex/_harness.py tests",
       "propose_core_change")


def wake_68_calls(paths: object) -> list[tuple[str, str]]:
    """The wake 68 shape in the flight recorder: read NEXT.md, then six bookkeeping scripts, 32 times until the steps
    ran out; one script's output grows every time round."""
    recorder = FlightRecorder(paths.state / "flight.jsonl", 5_000_000)  # type: ignore[attr-defined]
    recorder.begin_wake(68)
    write = recorder.session("main")
    step = 0
    for turn in range(32):
        step += 1
        write(step, "read_file", json.dumps({"path": "self/NEXT.md"}), "the plan")
        for index, script in enumerate(SCRIPTS):
            step += 1
            output = "ok " * (turn + 1) if index == 2 else "ok"
            write(step, "run_python", json.dumps({"path": script}), output)
    return recorder.calls_of(68, "main")


class PolicyFactTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_project(temp_dir(self) / "proj")
        self.paths.state.mkdir(parents=True, exist_ok=True)
        self.settings = fast_settings(self.paths)

    def note(self, last: dict[str, object], calls: list[tuple[str, str]] = ()) -> str:  # type: ignore[assignment]
        text = policy_note(self.paths, self.settings, last, list(calls))
        self.assertIsNone(DASHES.search(text))
        return text


class CycleTests(PolicyFactTestCase):
    def test_wake_68_names_the_cycle_the_missing_finish_and_session_watch(self) -> None:
        calls = wake_68_calls(self.paths)
        self.assertEqual(len(calls), 224)
        text = self.note({"wake": 68, "verdict": "KEPT", "end_reason": "max_steps", "steps": 224}, calls)
        self.assertIn("the same 7 calls 32 times in a row", text)
        self.assertIn("read_file self/NEXT.md", text)
        self.assertIn("run_python work/bookkeeping_0.py", text)
        self.assertIn("without finish", text)
        self.assertIn("session_watch", text)
        self.assertIn("self_tune", text)
        self.assertIn("work/cortex/policies/session_watch.py", text)
        for words in HOW:
            self.assertIn(words, text)

    def test_the_cycle_is_found_whatever_the_results_say(self) -> None:
        cycle = find_cycle(wake_68_calls(self.paths))
        assert cycle is not None
        self.assertEqual((len(cycle.calls), cycle.repeats), (7, 32))

    def test_one_call_repeated_is_one_call_not_a_pair(self) -> None:
        cycle = find_cycle([("list_dir", '{"path": "."}')] * 20)
        assert cycle is not None
        self.assertEqual((len(cycle.calls), cycle.repeats), (1, 20))

    def test_varied_work_has_no_cycle(self) -> None:
        self.assertIsNone(find_cycle([("read_file", json.dumps({"path": f"f{index}.md"})) for index in range(40)]))

    def test_a_short_repeat_inside_long_varied_work_is_no_cycle(self) -> None:
        varied = [("read_file", json.dumps({"path": f"f{index}.md"})) for index in range(60)]
        pair = [("wait_lanes", "{}"), ("list_dir", '{"path": "."}')] * 4
        self.assertIsNone(find_cycle(varied + pair + varied), "8 of 128 steps is not a stuck session")

    def test_a_session_that_finished_says_nothing_about_its_repeats(self) -> None:
        calls = wake_68_calls(self.paths)
        self.assertEqual(self.note({"wake": 68, "verdict": "KEPT", "end_reason": "finish", "steps": 224}, calls), "")


class EndingTests(PolicyFactTestCase):
    def test_the_step_limit_without_a_cycle_points_at_self_tune(self) -> None:
        calls = [("read_file", json.dumps({"path": f"f{index}.md"})) for index in range(30)]
        text = self.note({"wake": 9, "verdict": "IDLE", "end_reason": "max_steps", "steps": 30}, calls)
        self.assertIn("self_tune", text)
        self.assertIn("work/cortex/policies/self_tune.py", text)
        self.assertNotIn("same", text)
        self.assertNotIn("session_watch", text)

    def test_time_running_out_points_at_self_tune(self) -> None:
        text = self.note({"wake": 9, "verdict": "IDLE", "end_reason": "timeout", "steps": 12})
        self.assertIn("ran out of time", text)
        self.assertIn("self_tune", text)

    def test_the_repeat_guard_points_at_session_watch(self) -> None:
        reason = 'repeated call: list_dir {"path": "."} gave the same result 8 times in a row'
        text = self.note({"wake": 9, "verdict": "IDLE", "end_reason": reason, "steps": 8})
        self.assertIn("repeat guard", text)
        self.assertIn("session_watch", text)

    def test_a_revert_by_the_organisms_own_checks_is_no_policy_matter(self) -> None:
        last = {"wake": 9, "verdict": "REVERTED", "end_reason": "finish", "steps": 14,
                "reason": "MEASURE regressions: test_speed failed"}
        self.assertEqual(self.note(last), "")

    def test_a_voided_wake_is_no_policy_matter(self) -> None:
        self.assertEqual(self.note({"wake": 9, "verdict": "VOIDED", "end_reason": "timeout", "steps": 1}), "")


class SignalTests(PolicyFactTestCase):
    def speed(self, *rows: dict[str, object]) -> None:
        log = speed_log(self.paths, 1_000_000)
        for row in rows:
            log.append(row)

    def test_calls_cut_by_the_call_budget_point_at_call_budget(self) -> None:
        self.speed({"kind": WAKE, "wake": 4}, {"kind": DRIVER, "wake": 4}, {"kind": CUT, "seconds": 90.0, "budget_s": 90.0},
                   {"kind": CALL, "seconds": 150.0}, {"kind": CUT, "seconds": 120.0, "budget_s": 120.0}, {"kind": WAKE, "wake": 5})
        text = self.note({"wake": 5, "verdict": "KEPT", "end_reason": "finish", "steps": 10})
        self.assertIn("2 model calls were cut by the call budget", text)
        self.assertIn("call_budget", text)
        self.assertIn("work/cortex/policies/call_budget.py", text)
        self.assertEqual(self.note({"wake": 4, "verdict": "KEPT", "end_reason": "finish", "steps": 10}), "")

    def test_a_driver_answer_misread_or_cut_down_points_at_driver_read(self) -> None:
        log = DriverStore(self.paths, 1_000_000).log
        log.append({"kind": "run", "wake": 5, "tries": 2, "dropped": ["road: not a list"]})
        log.append({"kind": "refused", "issued_wake": 5, "do": "set_option", "result": "refused: max_lanes is the owner's"})
        text = self.note({"wake": 5, "verdict": "KEPT", "end_reason": "finish", "steps": 10})
        self.assertIn("Driver", text)
        self.assertIn("driver_read", text)
        self.assertIn("work/cortex/policies/driver_read.py", text)

    def test_a_driver_answer_never_read_points_at_driver_read(self) -> None:
        DriverStore(self.paths, 1_000_000).log.append({"kind": "skipped", "wake": 5, "tries": 3, "problem": "answer is not JSON"})
        self.assertIn("driver_read", self.note({"wake": 5, "verdict": "KEPT", "end_reason": "finish", "steps": 10}))

    def test_a_driver_call_that_failed_is_no_misreading(self) -> None:
        DriverStore(self.paths, 1_000_000).log.append(
            {"kind": "skipped", "wake": 5, "tries": 1, "problem": "your reply did not finish (CallCancelled: cut)"})
        self.assertEqual(self.note({"wake": 5, "verdict": "KEPT", "end_reason": "finish", "steps": 10}), "")

    def test_a_policy_fault_points_at_its_hook(self) -> None:
        self.paths.selfapply.mkdir(parents=True, exist_ok=True)
        faults = JsonlLog(self.paths.selfapply / FAULTS_FILE, 1_000_000)
        faults.append({"wake": 5, "where": "wake", "hook": "loop_choice", "kind": "crashed", "reason": "exit 1"})
        faults.append({"wake": 5, "where": "wake", "hook": "wake_note", "kind": "no_live_slot", "reason": "no slot"})
        text = self.note({"wake": 5, "verdict": "KEPT", "end_reason": "finish", "steps": 10})
        self.assertIn("loop_choice", text)
        self.assertIn("work/cortex/policies/loop_choice.py", text)
        self.assertNotIn("wake_note", text, "a missing slot is the kernel's setup, not the policy")

    def test_several_cases_share_one_line_on_how_to_change_a_policy(self) -> None:
        self.speed({"kind": WAKE, "wake": 4}, {"kind": CUT, "seconds": 90.0, "budget_s": 90.0}, {"kind": WAKE, "wake": 5})
        text = self.note({"wake": 5, "verdict": "IDLE", "end_reason": "timeout", "steps": 12})
        self.assertEqual(text.count("cortex_checkout"), 1)
        self.assertIn("call_budget", text)
        self.assertIn("self_tune", text)
        self.assertLessEqual(len(text.splitlines()), 5)


class WakeWiringTests(unittest.TestCase):
    def test_the_next_wake_is_told_which_policy_governs_its_stuck_session(self) -> None:
        cycle = [tool("read_file", path="a.md"), tool("read_file", path="b.md"), tool("list_dir", path=".")]
        client = ScriptedClient(cycle * 4)
        runner = make_runner(self, client, settings_sections={"wake": {"wake_interval_s": 0.0, "pause_poll_s": 0.01, "max_steps": 12}})
        record = wake_once(runner.org, 1)
        self.assertEqual(record.end_reason, "max_steps")
        wake_once(runner.org, 2)
        context = json.dumps(client.last_messages)
        self.assertIn("the same 3 calls 4 times in a row", context)
        self.assertIn("session_watch", context)


if __name__ == "__main__":
    unittest.main()
