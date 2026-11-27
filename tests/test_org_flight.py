"""The flight recorder and the repeat guard (fault A, wakes 23, 28 and 29).

Live: three of ten wakes ran to max_steps on one repeated call (wake 28: 243 calls of 16 tokens each, 65 minutes),
changed nothing, and left no record of which call it was. The core now records one short line per step of every
session, warns a session that repeats the same call with the same result, ends it early when it goes on, and tells
the history row, the journal, the next wake and the Driver how the wake ended.
"""

from __future__ import annotations

import dataclasses
import json
import threading
import unittest
from unittest import mock

from org_cortex_helpers import seed_host
from org_helpers import ScriptedClient, finish, make_runner, temp_dir, tool

from core.driver import DriverStore, DriverView, organism_books
from core.lanes import (
    FLIGHT_ARGS_CHARS, FLIGHT_FILE, FLIGHT_RESULT_CHARS, FLIGHT_WAKES, REPEAT_END_AT, FlightRecorder, LanePool,
    LaneRunner, Session, SessionLimits,
)
from core.llm import ModelNodeSilent, ModelReply
from core.referee import JsonlLog
from core.tools import FinishReport
from core.vitals import EnergyMeter
from core.wake import wake_once

REPEAT_LINE = "will not change"
REPEAT_WARN_AT = 3  # the seed's session_watch warns at the third same call (core/cortex_seed/policies)


class ScriptedTools:
    """Answers each call with answer(name, arguments, count of calls so far)."""

    def __init__(self, answer: object = lambda name, arguments, count: "the same text") -> None:
        self.finished: FinishReport | None = None
        self.count = 0
        self._answer = answer

    def schemas(self) -> list[dict[str, object]]:
        return [{"type": "function", "function": {"name": "read_file"}}]

    def call(self, name: str, arguments: str) -> str:
        self.count += 1
        if name == "finish":
            self.finished = FinishReport("done", "", "")
            return "finished"
        return self._answer(name, arguments, self.count)  # type: ignore[operator]


def run_session(replies: list[object], tools: ScriptedTools, max_steps: int = 60,
                recorder: object = None) -> tuple[object, list[dict[str, object]]]:
    messages: list[dict[str, object]] = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]
    session = Session(ScriptedClient(replies), tools, messages, SessionLimits(max_steps, 600, 10**9, 1000),  # type: ignore[arg-type]
                      energy=EnergyMeter(), recorder=recorder, host=seed_host())  # type: ignore[arg-type]
    return session.run(), session.messages


def tool_texts(messages: list[dict[str, object]]) -> list[str]:
    return [str(message["content"]) for message in messages if message.get("role") == "tool"]


class RepeatGuardTests(unittest.TestCase):
    def test_the_same_call_with_the_same_result_is_warned_then_ended_naming_the_call(self) -> None:
        replies = [tool("read_file", path="self/big.md") for _ in range(40)]
        outcome, messages = run_session(replies, ScriptedTools())
        results = tool_texts(messages)
        warned = [index for index, text in enumerate(results) if REPEAT_LINE in text]
        self.assertEqual(warned, [REPEAT_WARN_AT - 1], "one warning, on the result that made the count")
        self.assertIn("offset", results[REPEAT_WARN_AT - 1])
        self.assertIn(f"{REPEAT_WARN_AT} times", results[REPEAT_WARN_AT - 1])
        self.assertEqual(outcome.steps, REPEAT_END_AT, "ended early, not at max_steps")  # type: ignore[attr-defined]
        self.assertGreaterEqual(REPEAT_END_AT - REPEAT_WARN_AT, 3, "several chances after the warning")
        reason = outcome.end_reason  # type: ignore[attr-defined]
        self.assertTrue(reason.startswith("repeated call"), reason)
        self.assertIn("read_file", reason)
        self.assertIn("self/big.md", reason)
        self.assertIn(f"{REPEAT_END_AT} times", reason)
        self.assertIn("read_file", outcome.ending())  # type: ignore[attr-defined]

    def test_rerunning_the_same_failing_script_counts_though_its_duration_moves(self) -> None:
        """run_python results start with the run's duration (core.tools.format_run): 0.4, 0.5, 0.4 s with the same
        output is still the same result."""
        durations = [0.4, 0.5, 0.4] * 20
        answer = (lambda name, arguments, count:
                  f"exit code 1 in {durations[count - 1]:.1f} s\n--- stdout ---\n\n--- stderr ---\nAssertionError: 2 != 3\n")
        replies = [tool("run_python", path="self/check.py") for _ in range(40)]
        outcome, messages = run_session(replies, ScriptedTools(answer))
        warned = [index for index, text in enumerate(tool_texts(messages)) if REPEAT_LINE in text]
        self.assertEqual(warned, [REPEAT_WARN_AT - 1])
        self.assertEqual(outcome.steps, REPEAT_END_AT)  # type: ignore[attr-defined]
        self.assertIn("run_python", outcome.end_reason)  # type: ignore[attr-defined]

    def test_the_cores_own_file_stamps_are_no_difference_either(self) -> None:
        stamps = iter(f"20261124-1530{second:02d}-{second:04x}" for second in range(60))
        answer = lambda name, arguments, count: f"message written to outbox/{next(stamps)}-hello.md"
        outcome, _ = run_session([tool("tell_owner", text="hello") for _ in range(40)], ScriptedTools(answer))
        self.assertEqual(outcome.steps, REPEAT_END_AT)  # type: ignore[attr-defined]

    def test_a_different_exit_code_or_output_is_a_different_result(self) -> None:
        codes = iter(range(100))
        answer = lambda name, arguments, count: f"exit code {next(codes)} in 0.4 s\n--- stdout ---\n\n--- stderr ---\n"
        outcome, _ = run_session([tool("run_python", path="a.py") for _ in range(30)], ScriptedTools(answer), max_steps=30)
        self.assertEqual(outcome.end_reason, "max_steps")  # type: ignore[attr-defined]

    def test_reading_on_with_an_advancing_offset_is_never_warned(self) -> None:
        replies = [tool("read_file", path="self/big.md", offset=index * 100) for index in range(30)]
        outcome, messages = run_session(replies, ScriptedTools(lambda name, arguments, count: "same slice text"), max_steps=30)
        self.assertFalse(any(REPEAT_LINE in text for text in tool_texts(messages)))
        self.assertEqual(outcome.end_reason, "max_steps")  # type: ignore[attr-defined]

    def test_polling_with_a_changing_result_is_never_warned(self) -> None:
        replies = [tool("wait_lanes", timeout_s=1) for _ in range(30)]
        tools = ScriptedTools(lambda name, arguments, count: f"no lane reports yet\nstill running: L2 (running {count} s, step {count})")
        outcome, messages = run_session(replies, tools, max_steps=30)
        self.assertFalse(any(REPEAT_LINE in text for text in tool_texts(messages)))
        self.assertEqual(outcome.end_reason, "max_steps")  # type: ignore[attr-defined]

    def test_a_strict_alternation_of_two_unchanging_calls_counts_the_same_way(self) -> None:
        replies = [tool("read_file", path="a.md") if index % 2 == 0 else tool("list_dir", path=".") for index in range(60)]
        outcome, messages = run_session(replies, ScriptedTools(lambda name, arguments, count: f"answer of {name}"))
        self.assertEqual(sum(REPEAT_LINE in text for text in tool_texts(messages)), 1)
        reason = outcome.end_reason  # type: ignore[attr-defined]
        self.assertTrue(reason.startswith("repeated call"), reason)
        self.assertIn("read_file", reason)
        self.assertIn("list_dir", reason)
        self.assertEqual(outcome.steps, 2 * REPEAT_END_AT)  # type: ignore[attr-defined]

    def test_a_different_result_starts_the_count_again(self) -> None:
        answers = ["a"] * (REPEAT_END_AT - 1) + ["b"] + ["b"] * (REPEAT_END_AT - 2) + ["c"] * 3
        replies = [tool("read_file", path="x.md") for _ in answers]
        outcome, _ = run_session(replies, ScriptedTools(lambda name, arguments, count: answers[count - 1]), max_steps=len(answers))
        self.assertEqual(outcome.end_reason, "max_steps")  # type: ignore[attr-defined]


class UnansweredTimeTests(unittest.TestCase):
    """The core's own measure of a dead node: model time no answer came back for, summed over every session of a
    wake (one EnergyMeter), beside the time its tool calls ran."""

    def test_failed_attempts_and_backoff_from_the_main_session_and_a_lane_add_up(self) -> None:
        clock = [0.0]

        class SlowNode:
            """Each call takes 10 s on the clock; the answering attempt was 2 s of it (failed tries and backoff before)."""

            def __init__(self, replies: list[ModelReply], dead_after: int) -> None:
                self.replies, self.dead_after = replies, dead_after

            def complete(self, messages: list[dict[str, object]], tools: object) -> ModelReply:
                clock[0] += 10.0
                if not self.replies or self.dead_after == 0:
                    raise ModelNodeSilent("no answer (test)")
                self.dead_after -= 1
                return dataclasses.replace(self.replies.pop(0), seconds=2.0)

        class TimedTools(ScriptedTools):
            def call(self, name: str, arguments: str) -> str:
                clock[0] += 5.0
                return super().call(name, arguments)

        energy = EnergyMeter()
        for node in (SlowNode([tool("read_file", path="a.md"), finish()], 5), SlowNode([tool("read_file", path="b.md")], 1)):
            Session(node, TimedTools(), [], SessionLimits(50, 10**6, 10**9, 1000), energy=energy,  # type: ignore[arg-type]
                    clock=lambda: clock[0]).run()
        reading = energy.reading()
        self.assertEqual(reading.unanswered_s, 8.0 + 8.0 + 8.0 + 10.0, "8 s of each answered call, all 10 s of the silent one")
        self.assertEqual(reading.tool_s, 5.0 * 3)


class FlightRecorderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = temp_dir(self) / FLIGHT_FILE

    def test_one_bounded_line_per_step_with_tool_arguments_and_result(self) -> None:
        recorder = FlightRecorder(self.path, 5_000_000)
        recorder.begin_wake(3)
        writer = recorder.session("main")
        replies = [tool("read_file", path="self/" + "long" * 500 + ".md"), tool("write_file", path="b.md", content="x" * 9000), finish()]
        answers = iter(["R" * 20000, "REFUSED: no", "finished"])
        run_session(replies, ScriptedTools(lambda name, arguments, count: next(answers)), recorder=writer)
        rows = [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()]
        self.assertEqual([row["step"] for row in rows], [1, 2, 3])
        self.assertEqual([row["tool"] for row in rows], ["read_file", "write_file", "finish"])
        self.assertEqual([row["outcome"] for row in rows], ["ok", "refused", "ok"])
        for row in rows:
            self.assertLessEqual(len(row["args"]), FLIGHT_ARGS_CHARS)
            self.assertLessEqual(len(row["result"]), FLIGHT_RESULT_CHARS)
            self.assertEqual((row["wake"], row["session"]), (3, "main"))
        self.assertIn("self/long", rows[0]["args"], "the path is readable")
        self.assertLess(self.path.stat().st_size, 3 * (FLIGHT_ARGS_CHARS + FLIGHT_RESULT_CHARS + 200))
        shown = recorder.lines(3, "main", 2)
        self.assertEqual(len(shown), 2)
        self.assertIn("write_file", shown[0])
        self.assertIn("refused", shown[0])

    def test_two_long_calls_that_differ_only_at_the_end_stay_apart(self) -> None:
        recorder = FlightRecorder(self.path, 5_000_000)
        recorder.begin_wake(1)
        writer = recorder.session("main")
        writer(1, "write_file", json.dumps({"path": "a.md", "content": "x" * 5000 + "1"}), "ok")
        writer(2, "write_file", json.dumps({"path": "a.md", "content": "x" * 5000 + "2"}), "ok")
        first, second = (json.loads(line)["args"] for line in self.path.read_text(encoding="utf-8").splitlines())
        self.assertNotEqual(first, second)

    def test_only_the_last_wakes_are_kept(self) -> None:
        recorder = FlightRecorder(self.path, 5_000_000)
        for wake in range(1, 12):
            recorder.begin_wake(wake)
            recorder.session("main")(1, "list_dir", "{}", "ok")
        wakes = sorted({json.loads(line)["wake"] for line in self.path.read_text(encoding="utf-8").splitlines()})
        self.assertEqual(wakes, list(range(12 - FLIGHT_WAKES, 12)))

    def test_bounded_in_bytes(self) -> None:
        limit = 20_000
        recorder = FlightRecorder(self.path, limit)
        recorder.begin_wake(1)
        writer = recorder.session("L4")
        for step in range(1, 400):
            writer(step, "read_file", json.dumps({"path": f"file_{step}.md"}), "text " * 80)
        total = sum(path.stat().st_size for path in self.path.parent.glob(self.path.stem + "*"))
        self.assertLessEqual(total, limit + 1000)
        self.assertEqual(recorder.lines(1, "L4", 1)[0].split()[1], "399")

    def test_a_corrupt_file_is_survived(self) -> None:
        self.path.write_bytes(b"\xff\xfe not json at all\n{\"wake\": 2, \"broken\n" + bytes(range(256)))
        recorder = FlightRecorder(self.path, 5_000_000)
        self.assertEqual(recorder.lines(2, "main", 5), [])
        recorder.begin_wake(3)
        recorder.session("main")(1, "list_dir", "{}", "ok")
        self.assertEqual(len(recorder.lines(3, "main", 5)), 1)

    def test_text_without_a_tool_call_is_recorded_too(self) -> None:
        recorder = FlightRecorder(self.path, 5_000_000)
        recorder.begin_wake(1)
        run_session([ModelReply("I am thinking about it", []), finish()], ScriptedTools(), recorder=recorder.session("main"))
        self.assertIn("I am thinking", recorder.lines(1, "main", 5)[0])


class WaitLanesTests(unittest.TestCase):
    def test_polling_a_running_lane_gives_a_changing_result(self) -> None:
        """wait_lanes on a lane that still works must not read as a repeat: it says how long each has run."""
        pool, gate = LanePool(3), threading.Event()

        class SlowSession:
            def run(self) -> object:
                gate.wait(10)
                return type("O", (), {"finish": FinishReport("did", "", ""), "end_reason": "finish", "last_text": ""})()

        runner = LaneRunner(pool, lambda slot: SlowSession(), 5, 10)  # type: ignore[arg-type, return-value]
        runner.spawn("helper", "task")
        first = runner.wait(1.1)
        second = runner.wait(1.1)
        gate.set()
        runner.join_all()
        self.assertIn("still running: L1", first)
        self.assertNotEqual(first, second)


class WakeEndingTests(unittest.TestCase):
    def stuck_wake(self) -> object:
        replies = [tool("list_dir", path="self") for _ in range(REPEAT_END_AT + 5)]
        runner = make_runner(self, ScriptedClient(replies))
        self.record = wake_once(runner.org, 1)
        return runner

    def test_the_history_row_and_the_journal_say_how_the_wake_ended(self) -> None:
        org = self.stuck_wake().org  # type: ignore[attr-defined]
        self.assertTrue(self.record.end_reason.startswith("repeated call"), self.record.end_reason)
        row = org.journal.history.tail(1)[0]
        self.assertIn("list_dir", row["ended"])
        self.assertIn("- ended:", org.journal.last_entries(1)[0])
        self.assertIn("list_dir", org.journal.last_entries(1)[0])

    def test_the_recorder_is_wired_to_the_real_main_session(self) -> None:
        org = self.stuck_wake().org  # type: ignore[attr-defined]
        lines = org.flight.lines(1, "main", 50)
        self.assertEqual(len(lines), REPEAT_END_AT)
        self.assertTrue(all("list_dir" in line for line in lines))
        self.assertTrue((org.paths.state / FLIGHT_FILE).is_file())

    def test_the_next_wake_is_told(self) -> None:
        org = self.stuck_wake().org  # type: ignore[attr-defined]
        org.client = ScriptedClient([finish()])
        wake_once(org, 2)
        context = str(org.client.last_messages[1]["content"])
        self.assertIn("did not end with finish", context)
        self.assertIn("list_dir", context)

    def test_the_drivers_view_shows_the_last_steps_of_a_wake_that_ended_without_finish(self) -> None:
        org = self.stuck_wake().org  # type: ignore[attr-defined]
        view = DriverView(org, organism_books(org), DriverStore(org.paths, 10**6), JsonlLog(org.paths.state / "speed.jsonl", 10**6))
        text = view.text("test", 20000)
        section = text.split("## How recent wakes ended", 1)[1].split("\n## ", 1)[0]
        self.assertIn("wake 1", section)
        self.assertIn("list_dir", section)
        self.assertIn("step", section)
        self.assertLessEqual(len(section), 20000 + 200)

    def test_the_drivers_view_reads_the_recorder_once_whatever_the_number_of_wakes_listed(self) -> None:
        """The recorder's files are read under its lock; lanes appending meanwhile wait, so one read per view."""
        org = self.stuck_wake().org  # type: ignore[attr-defined]
        org.client = ScriptedClient([tool("list_dir", path="self") for _ in range(REPEAT_END_AT + 2)])
        wake_once(org, 2)
        view = DriverView(org, organism_books(org), DriverStore(org.paths, 10**6), JsonlLog(org.paths.state / "speed.jsonl", 10**6))
        with mock.patch.object(org.flight, "_rows", wraps=org.flight._rows) as rows:
            text = view.endings()
        self.assertEqual(rows.call_count, 1)
        self.assertIn("wake 1", text)
        self.assertIn("wake 2", text)

    def test_a_wake_that_finished_has_no_ending_line(self) -> None:
        runner = make_runner(self, ScriptedClient([tool("write_file", path="self/a.md", content="a"), finish()]))
        record = wake_once(runner.org, 1)
        self.assertEqual(record.ended, "")
        self.assertNotIn("- ended:", runner.org.journal.last_entries(1)[0])


if __name__ == "__main__":
    unittest.main()
