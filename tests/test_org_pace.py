"""The node's measured pace (core.speed.Pace) and everything that follows it: the chat call's time and its retry
with twice the time, the heartbeat during a call, the context window, the Driver, lane and chat timers, the lane
reminder, the time a run_python call may ask for, a silent node, and the end of a wake.

Every server here is a local 127.0.0.1 test server started by the test itself.
"""

from __future__ import annotations

import dataclasses
import json
import socket
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from org_cortex_helpers import seed_host
from org_helpers import (
    FakeFence, FakeResult, FakeSandbox, ScriptedClient, fast_settings, finish, make_project, make_runner, temp_dir, tool,
)
from test_org_driver_fakes import DriverClient, books_for, make_org
from test_org_wakefix_session import RecordingTools, http_response, start_server

from core import llm
from core import wake as wake_module
from core.driver import Driver, WakeFacts
from core.errors import ShutdownRequested
from core.lanes import Session, SessionLimits
from core.llm import (
    CallCancelled, CallTimes, ContextOverflow, ModelNodeSilent, ModelReply, ModelRequestError, OpenAIChatClient, ToolCall,
)
from core.referee import JsonlLog
from core.runner import Runner
from core.settings import ModelSettings, load_settings, read_options, watchdog_problem
from core.speed import (
    CALLS_PER_SESSION, CALLS_PER_WAKE, LONGEST_CALL_FACTOR, CallTally, LaneUse, Pace, SpeedMeter, lane_signals, record_wake,
    speed_log, speed_summary, speed_text,
)
from core.tools import Toolbox, WakeGate
from core.vitals import EnergyMeter
from core.wake import chat_limits, lane_limits, main_limits, wake_note_text

TOKENS = 1000


def lane_reminder(log: JsonlLog, below_percent: int, *, pace: Pace | None = None, node_load: object = None) -> str:
    """The lane line as a wake reads it now: the seed's wake_note on the kernel's lane signals, with no facts."""
    return wake_note_text(seed_host(), [], lane_signals(log, below_percent, pace=pace, node_load=node_load))  # type: ignore[arg-type]


class ModelHolder:
    """Model settings a test can change between calls, like the owner or the tuning does."""

    def __init__(self, test: unittest.TestCase, **values: object) -> None:
        paths = make_project(temp_dir(test) / "proj")
        self.model = dataclasses.replace(load_settings(paths.config_file).model, **values)

    def __call__(self) -> ModelSettings:
        return self.model


def pace_with(test: unittest.TestCase, rates: list[float], **model: object) -> Pace:
    """A pace fed with one call per rate, each writing TOKENS tokens."""
    pace = Pace(ModelHolder(test, **model), host=seed_host)
    for rate in rates:
        pace.record(TOKENS / rate, TOKENS)
    return pace


def record_slow_calls(pace: Pace) -> Pace:
    """Twenty 2000 s calls at 8 tokens a second: with the default 16384 max_tokens the budget is the worst case
    1.5 * 16384 / 8, over every timer's configured value."""
    for _ in range(20):
        pace.record(2000.0, 16000)
    return pace


class PaceNumberTests(unittest.TestCase):
    def test_numbers_from_a_known_set_of_calls(self) -> None:
        pace = pace_with(self, [10.0 + index for index in range(20)])
        self.assertAlmostEqual(pace.rate(), 12.0)  # the slow tenth of 10..29 tokens a second
        self.assertAlmostEqual(pace.usual_rate(), 19.5)
        self.assertAlmostEqual(pace.recent_rate(), 19.5)
        self.assertAlmostEqual(pace.typical_call_s(), TOKENS / 12.0)  # nine calls in ten end within it
        self.assertFalse(pace.slowed())

    def test_nothing_is_measured_until_there_are_enough_calls(self) -> None:
        pace = pace_with(self, [20.0] * 7)
        pace.record(5.0, 3)  # too few tokens to measure speed
        self.assertIsNone(pace.rate())
        self.assertIsNone(pace.recent_rate())
        self.assertIsNone(pace.usual_rate())
        self.assertFalse(pace.slowed())

    def test_a_node_that_slowed_is_seen_and_old_calls_are_forgotten(self) -> None:
        pace = pace_with(self, [30.0] * 200)
        self.assertFalse(pace.slowed())
        for _ in range(40):
            pace.record(TOKENS / 10.0, TOKENS)
        self.assertTrue(pace.slowed())
        self.assertAlmostEqual(pace.recent_rate(), 10.0)
        for _ in range(1000):
            pace.record(TOKENS / 50.0, TOKENS)
        self.assertAlmostEqual(pace.rate(), 50.0, msg="the window is bounded: only the latest calls count")

    def test_the_pace_is_seeded_from_the_speed_log_at_start(self) -> None:
        log = JsonlLog(temp_dir(self) / "speed.jsonl", 1_000_000)
        meter = SpeedMeter(ScriptedClient([ModelReply("a", [], 10, TOKENS, TOKENS / 25.0) for _ in range(12)]), log)
        for _ in range(12):
            meter.complete([], [])
        record_wake(log, 1, CallTally(12, 480.0, 12000), 600.0, LaneUse(1, 8))
        self.assertAlmostEqual(Pace.from_log(log, ModelHolder(self), host=seed_host).rate(), 25.0)

    def test_junk_rows_in_the_speed_log_are_skipped(self) -> None:
        path = temp_dir(self) / "speed.jsonl"
        junk = ['{"kind": "call", "seconds": 1e999, "tokens_out": 100}', '{"kind": "call", "seconds": 4, "tokens_out": 1e999}',
                '{"kind": "call", "seconds": Infinity, "tokens_out": 100}', '{"kind": "call", "seconds": NaN, "tokens_out": 100}',
                '{"kind": "call", "seconds": -5, "tokens_out": 100}', '{"kind": "call", "seconds": 4, "tokens_out": -100}']
        good = [json.dumps({"kind": "call", "seconds": TOKENS / 25.0, "tokens_out": TOKENS})] * 10
        path.write_text("\n".join(junk + good) + "\n", encoding="utf-8")
        pace = Pace.from_log(JsonlLog(path, 1_000_000), ModelHolder(self), host=seed_host)
        self.assertAlmostEqual(pace.rate(), 25.0)
        self.assertAlmostEqual(pace.usual_rate(), 25.0)

    def test_calls_from_many_threads_are_all_counted(self) -> None:
        pace = Pace(ModelHolder(self), host=seed_host)
        threads = [threading.Thread(target=lambda: [pace.record(TOKENS / 20.0, TOKENS) for _ in range(30)]) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(10)
        self.assertAlmostEqual(pace.usual_rate(), 20.0)


class CallBudgetTests(unittest.TestCase):
    def test_unmeasured_the_budget_is_the_floor(self) -> None:
        pace = Pace(ModelHolder(self, call_deadline_s=900.0), host=seed_host)
        self.assertEqual(pace.call_budget_s(), 900.0)

    def test_the_budget_follows_the_longest_call_inside_the_floor_and_the_worst_case(self) -> None:
        holder = ModelHolder(self, call_deadline_s=900.0, max_tokens=16384)
        fast, slow = Pace(holder, host=seed_host), Pace(holder, host=seed_host)
        for _ in range(20):
            fast.record(TOKENS / 1000.0, TOKENS)
            slow.record(500.0, 4000)  # 8 tokens a second
        self.assertEqual(fast.call_budget_s(), 900.0)
        self.assertAlmostEqual(slow.call_budget_s(), LONGEST_CALL_FACTOR * 500.0)
        holder.model = dataclasses.replace(holder.model, max_tokens=4096)  # max_tokens is read live
        self.assertEqual(slow.call_budget_s(), 900.0, "the worst case 1.5 * 4096 / 8 is under the floor")

    @staticmethod
    def live_history(holder: ModelHolder) -> Pace:
        """Like the live node overnight: thousands of calls, every one under 330 s, a slow end near 6.8 tokens a second."""
        pace = Pace(holder, host=seed_host)
        for index in range(3000):
            seconds = 30.0 + index * 7 % 300
            pace.record(seconds, round(seconds * (6.8 if index % 5 == 0 else 20.0)))
        return pace

    def test_a_live_like_history_gets_the_floor_not_the_worst_case(self) -> None:
        pace = self.live_history(ModelHolder(self, call_deadline_s=900.0, max_tokens=16384))
        self.assertAlmostEqual(pace.rate(), 6.8, places=1)
        self.assertGreater(1.5 * 16384 / pace.rate(), 3600.0, "the old worst-case budget")
        self.assertEqual(pace.call_budget_s(), 900.0)

    def test_a_long_successful_call_raises_the_budget_up_to_the_worst_case(self) -> None:
        holder = ModelHolder(self, call_deadline_s=900.0, max_tokens=16384)
        pace = self.live_history(holder)
        pace.record(2000.0, round(2000.0 * 6.8))  # a retry with twice the time that got its answer
        self.assertAlmostEqual(pace.call_budget_s(), 1.5 * 16384 / pace.rate(), msg="capped by the worst case")
        holder.model = dataclasses.replace(holder.model, max_tokens=32768)
        self.assertAlmostEqual(pace.call_budget_s(), LONGEST_CALL_FACTOR * 2000.0)

    def test_a_tiny_rate_gives_a_finite_budget(self) -> None:
        pace = Pace(ModelHolder(self, call_deadline_s=900.0, max_tokens=16384), host=seed_host)
        for _ in range(10):
            pace.record(1e12, 64)
        self.assertEqual(pace.call_budget_s(), llm.MAX_CALL_S)

    def test_a_cut_call_doubles_its_time_at_most_four_times(self) -> None:
        times = CallTimes(10.0, 20.0)
        for _ in range(6):
            times = times.longer()
        self.assertEqual((times.silence_s, times.total_s, times.doublings), (160.0, 320.0, 4))


class SlowNode:
    """A raw node that answers every chat request after delay_s, the model list at once."""

    def __init__(self, test: unittest.TestCase, delay_s: float, window: object = None) -> None:
        self.delay_s = delay_s
        self.posts = 0
        entry: dict[str, object] = {"id": "slow-model"} | ({} if window is None else {"max_model_len": window})
        self.models = json.dumps({"data": [entry]}).encode()
        self.server = start_server(test, self.respond)

    def respond(self, sock: socket.socket, request: bytes) -> None:
        if request.startswith(b"GET"):
            sock.sendall(http_response(200, self.models))
            return
        self.posts += 1
        time.sleep(self.delay_s)
        reply = {"choices": [{"message": {"content": "slow but sure"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 9}}
        sock.sendall(http_response(200, json.dumps(reply).encode()))


def node_client(test: unittest.TestCase, url: str, **model: object) -> OpenAIChatClient:
    fast = {"base_url": url + "/v1", "backoff_initial_s": 0.05, "backoff_cap_s": 0.1, "connect_timeout_s": 2.0}
    settings = ModelHolder(test, **(fast | model)).model
    return OpenAIChatClient(settings, lambda: False, gauge=lambda: None)


class CutAndRetryTests(unittest.TestCase):
    def test_a_cut_call_is_retried_with_twice_the_time_recorded_and_shown(self) -> None:
        node = SlowNode(self, 0.6)
        client = node_client(self, node.server.url, call_timeout_s=0.4, call_deadline_s=0.4)
        log = JsonlLog(temp_dir(self) / "speed.jsonl", 1_000_000)
        meter = SpeedMeter(client, log, pace=Pace(lambda: client._settings, host=seed_host))
        with self.assertLogs("organism.llm", "WARNING") as logged:
            reply = meter.complete([{"role": "user", "content": "hi"}], None)
        self.assertEqual(reply.content, "slow but sure")
        self.assertEqual(node.posts, 2)
        self.assertTrue(any("twice the time" in line for line in logged.output), logged.output)
        cuts = [row for row in log.tail(20) if row.get("kind") == "cut"]
        self.assertEqual(len(cuts), 1)
        self.assertEqual(cuts[0]["budget_s"], 0.4)
        summary = speed_summary(log, 100)
        self.assertEqual(summary["calls_cut"], 1)
        self.assertIn("cut for time: 1", speed_text(summary))

    def test_no_cut_line_when_nothing_was_cut(self) -> None:
        log = JsonlLog(temp_dir(self) / "speed.jsonl", 1_000_000)
        summary = speed_summary(log, 100)
        self.assertNotIn("calls_cut", summary)
        self.assertNotIn("cut for time", speed_text(summary))

    def test_the_chat_call_gets_the_pace_budget(self) -> None:
        seen: list[object] = []

        class Peek:
            def complete(self, messages: list[dict[str, object]], tools: object) -> ModelReply:
                seen.append(getattr(llm._scope, "pace", None))
                return ModelReply("x", [], 1, TOKENS, TOKENS / 8.0)

        pace = record_slow_calls(Pace(ModelHolder(self, call_deadline_s=900.0, max_tokens=16384), host=seed_host))
        SpeedMeter(Peek(), JsonlLog(temp_dir(self) / "s.jsonl", 1_000_000), pace=pace).complete([], None)
        self.assertAlmostEqual(seen[0].budget_s, 1.5 * 16384 / 8.0)  # type: ignore[union-attr]


class SilentNode:
    """A raw node that lists its model at once and never answers a chat request, until the test ends."""

    def __init__(self, test: unittest.TestCase) -> None:
        self.server = start_server(test, self.respond)

    def respond(self, sock: socket.socket, request: bytes) -> None:
        if request.startswith(b"GET"):
            sock.sendall(http_response(200, b'{"data": [{"id": "silent-model"}]}'))
            return
        self.server.stopping.wait(30)


class Beats:
    """A should_stop that records which thread asked and when, and answers True once stop is set."""

    def __init__(self) -> None:
        self.stop = threading.Event()
        self.calls: list[tuple[str, float]] = []

    def __call__(self) -> bool:
        self.calls.append((threading.current_thread().name, time.monotonic()))
        return self.stop.is_set()

    def from_watchdog(self, start: float, end: float) -> int:
        return sum(name == "model-call-watchdog" and start <= at <= end for name, at in self.calls)


def silent_client(test: unittest.TestCase, should_stop: Callable[[], bool], **model: object) -> OpenAIChatClient:
    fast = {"base_url": SilentNode(test).server.url + "/v1", "backoff_initial_s": 0.05, "backoff_cap_s": 0.1,
            "connect_timeout_s": 2.0, "call_timeout_s": 30.0, "call_deadline_s": 30.0}
    return OpenAIChatClient(ModelHolder(test, **(fast | model)).model, should_stop, gauge=lambda: None)


def chat(client: OpenAIChatClient) -> ModelReply:
    return client.complete([{"role": "user", "content": "hi"}], None)


class SilentNodeTests(unittest.TestCase):
    def test_a_call_ends_when_its_session_time_is_over(self) -> None:
        client = silent_client(self, Beats())
        started = time.monotonic()
        with llm.deadline_scope(started + 0.6), self.assertRaises(CallCancelled) as caught:
            chat(client)
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertIn("time is over", str(caught.exception))

    def test_a_call_ends_soon_after_a_shutdown_and_beats_while_it_waits(self) -> None:
        beats = Beats()
        client = silent_client(self, beats)
        threading.Timer(0.8, beats.stop.set).start()
        started = time.monotonic()
        with self.assertRaises(ShutdownRequested):
            chat(client)
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertGreaterEqual(beats.from_watchdog(started, started + 0.8), 2, "the attempt's own tick keeps the heartbeat")

    def test_a_dead_node_fails_the_call_once_the_doublings_are_used(self) -> None:
        client = silent_client(self, Beats(), call_timeout_s=0.05, call_deadline_s=0.05)
        started = time.monotonic()
        with self.assertRaises(ModelNodeSilent) as caught:
            chat(client)
        self.assertLess(time.monotonic() - started, 6.0)
        self.assertIn("no answer", str(caught.exception))

    def test_a_stuck_read_lets_the_heartbeat_go_stale(self) -> None:
        beats = Beats()
        client = silent_client(self, beats, call_timeout_s=3.0, call_deadline_s=0.5)
        ended: list[BaseException] = []

        def call() -> None:
            try:
                chat(client)
            except ShutdownRequested as error:
                ended.append(error)

        worker = threading.Thread(target=call, daemon=True)
        started = time.monotonic()
        with mock.patch.object(llm._Watchdog, "_shut", lambda watchdog: None):  # the read the watchdog cannot wake
            worker.start()
            time.sleep(2.5)
            beats.stop.set()
            worker.join(10)
        self.assertEqual(len(ended), 1, "the call ended on the shutdown once the stuck read gave up")
        self.assertGreaterEqual(beats.from_watchdog(started, started + 0.5), 1)
        self.assertEqual(beats.from_watchdog(started + 1.0, started + 2.5), 0, "no beat while the read is stuck")

    def test_a_huge_pace_budget_never_overflows_the_socket(self) -> None:
        client = node_client(self, SlowNode(self, 0.0).server.url)
        with llm.pace_scope(llm.CallPace(1e300)):
            self.assertEqual(chat(client).content, "slow but sure")


class HeartbeatWiringTests(unittest.TestCase):
    def test_the_runner_wires_its_heartbeat_and_pace_into_every_model_call(self) -> None:
        seen: list[object] = []
        stops: list[Callable[[], bool]] = []

        class Peek(ScriptedClient):
            def complete(self, messages: list[dict[str, object]], tools: object) -> ModelReply:
                seen.append(getattr(llm._scope, "pace", None))
                return super().complete(messages, tools)  # type: ignore[arg-type]

        paths = make_project(temp_dir(self) / "proj")
        paths.state.mkdir(parents=True, exist_ok=True)
        client = Peek()
        runner = Runner(paths, fast_settings(paths), FakeSandbox(paths.root, paths.body), FakeFence(),
                        client_factory=lambda model, stop: stops.append(stop) or client)  # type: ignore[arg-type,func-returns-value]
        runner.speed.complete([{"role": "user", "content": "hi"}], None)
        self.assertIsNotNone(seen[0])
        self.assertEqual(stops, [runner.shutdown_requested], "the client's watchdog ticks reach the heartbeat")
        runner.paths.heartbeat.unlink(missing_ok=True)
        stops[0]()
        self.assertTrue(runner.paths.heartbeat.is_file())
        self.assertIs(runner.org.pace(), runner.speed.pace)
        self.assertIs(runner.steering.driver.pace, runner.speed.pace)

    def test_the_watchdog_no_longer_counts_the_call_time(self) -> None:
        settings = load_settings(make_project(temp_dir(self) / "proj").config_file)
        long_calls = dataclasses.replace(settings, model=dataclasses.replace(settings.model, call_deadline_s=7200.0))
        self.assertIsNone(watchdog_problem(long_calls))


class WindowClient:
    """Scripted replies with a context window, like SpeedMeter over a node that reports max_model_len."""

    def __init__(self, replies: list[ModelReply], window: int | None) -> None:
        self.inner = ScriptedClient(replies)
        self.context_window = window

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        return self.inner.complete(messages, tools)


def noop(prompt_tokens: int | None, call_id: str = "n") -> ModelReply:
    return ModelReply(None, [ToolCall(f"{call_id}{time.monotonic_ns()}", "noop", "{}")], prompt_tokens)


def run_session(client: object, limits: SessionLimits, tools: object | None = None) -> object:
    messages: list[dict[str, object]] = [{"role": "system", "content": "g"}, {"role": "user", "content": "c"}]
    return Session(client, tools or RecordingTools(), messages, limits, energy=EnergyMeter()).run()  # type: ignore[arg-type]


class ContextWindowTests(unittest.TestCase):
    def test_the_window_is_discovered_from_the_model_list(self) -> None:
        for window, expected in ((50000, 50000), (None, None), ("lots", None), (True, None), (-5, None)):
            with self.subTest(window=window):
                client = node_client(self, SlowNode(self, 0.0, window).server.url)
                self.assertEqual(client.model_id(), "slow-model")
                self.assertEqual(client.context_window, expected)
                self.assertEqual(SpeedMeter(client, JsonlLog(temp_dir(self) / "s.jsonl", 1000)).context_window, expected)

    def test_the_window_clamps_the_threshold(self) -> None:
        limits = SessionLimits(20, 60, 100000, 3, reply_tokens=4000, min_headroom=1000)
        roomy = run_session(WindowClient([noop(16000), finish()], None), limits)
        self.assertEqual(roomy.compactions, 0)  # type: ignore[attr-defined]
        tight = run_session(WindowClient([noop(16000), finish()], 20000), limits)
        self.assertEqual(tight.compactions, 1, "20000 - 4000 - 1000 leaves 15000 tokens")  # type: ignore[attr-defined]

    def test_a_window_too_small_for_one_reply_keeps_the_configured_threshold_and_says_so_once(self) -> None:
        limits = SessionLimits(20, 60, 100000, 3, reply_tokens=4000, min_headroom=2000)
        with self.assertLogs("organism.lanes", "WARNING") as logged:
            first = run_session(WindowClient([noop(16000), finish()], 5003), limits)
            second = run_session(WindowClient([noop(16000), finish()], 5003), limits)
        self.assertEqual((first.compactions, second.compactions), (0, 0))  # type: ignore[attr-defined]
        warnings = [line for line in logged.output if "5003 tokens" in line]
        self.assertEqual(len(warnings), 1, logged.output)
        self.assertIn("max_tokens", warnings[0])

    def test_the_headroom_follows_the_largest_growth_between_replies(self) -> None:
        limits = SessionLimits(20, 60, 100000, 3, reply_tokens=4000, min_headroom=1000)
        outcome = run_session(WindowClient([noop(1000), noop(6000), noop(11500), finish()], 20000), limits)
        self.assertEqual(outcome.compactions, 1, "a growth of 5000 leaves 11000 tokens")  # type: ignore[attr-defined]

    def test_missing_usage_still_compacts_from_characters(self) -> None:
        class Wordy(RecordingTools):
            def call(self, name: str, arguments: object) -> str:
                super().call(name, arguments)
                return "x" * 8000

        outcome = run_session(ScriptedClient([noop(None), noop(None), finish()]), SessionLimits(20, 60, 1000, 3), Wordy())
        self.assertGreaterEqual(outcome.compactions, 1)  # type: ignore[attr-defined]

    def test_a_context_overflow_compacts_and_retries_once(self) -> None:
        class Overflowing(ScriptedClient):
            def __init__(self, overflows: int) -> None:
                super().__init__([noop(100), finish()])
                self.overflows = overflows

            def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
                if tools is not None and self.overflows > 0:
                    self.overflows -= 1
                    raise ContextOverflow("This model's maximum context length is 1000 tokens")
                return super().complete(messages, tools)

        outcome = run_session(Overflowing(1), SessionLimits(20, 60, 100000, 3))
        self.assertEqual(outcome.end_reason, "finish")  # type: ignore[attr-defined]
        self.assertEqual(outcome.compactions, 1)  # type: ignore[attr-defined]
        with self.assertRaises(ContextOverflow):
            run_session(Overflowing(2), SessionLimits(20, 60, 100000, 3))

    def test_only_an_overflow_400_is_an_overflow(self) -> None:
        overflow = b'{"message": "This model\'s maximum context length is 8192 tokens. However, you requested 9000"}'
        for body, overflowing in ((overflow, True), (b'{"message": "unknown field temperaturee"}', False)):
            with self.subTest(overflowing=overflowing):
                server = start_server(self, lambda sock, request, body=body: sock.sendall(
                    http_response(200, b'{"data": [{"id": "m"}]}') if request.startswith(b"GET") else http_response(400, body)))
                with self.assertRaises(ModelRequestError) as caught:
                    node_client(self, server.url).complete([{"role": "user", "content": "x"}], None)
                self.assertEqual(isinstance(caught.exception, ContextOverflow), overflowing)


class TimersFollowThePaceTests(unittest.TestCase):
    def slow_pace(self, org: object) -> Pace:
        return record_slow_calls(org.pace())  # type: ignore[attr-defined]

    def test_lane_time_is_at_least_two_call_budgets_and_never_below_the_setting(self) -> None:
        org = make_runner(self, ScriptedClient()).org
        self.assertEqual(lane_limits(org).timeout_s, max(org.settings.lanes.lane_timeout_s, 2 * org.settings.model.call_deadline_s))
        budget = self.slow_pace(org).call_budget_s()
        self.assertAlmostEqual(lane_limits(org).timeout_s, 2 * budget)

    def test_chat_time_follows_the_typical_call(self) -> None:
        org = make_runner(self, ScriptedClient()).org
        self.assertEqual(chat_limits(org).timeout_s, org.settings.chat.timeout_s)
        typical = self.slow_pace(org).typical_call_s()
        self.assertAlmostEqual(chat_limits(org).timeout_s, max(org.settings.chat.timeout_s, org.settings.chat.max_steps * typical))

    def test_the_driver_time_is_at_least_two_call_budgets(self) -> None:
        client = DriverClient()
        org = make_org(self, client)
        books = books_for(org)[0]
        pace = record_slow_calls(Pace(ModelHolder(self, call_deadline_s=900.0, max_tokens=16384), host=seed_host))
        driver = Driver(org, speed_log(org.paths, 1_000_000), lambda: books, pace)  # type: ignore[arg-type]
        started = time.monotonic()
        driver.run("look", 1)
        self.assertAlmostEqual(client.deadline_seen - started, 2 * 1.5 * 16384 / 8.0, delta=5.0)  # type: ignore[operator]


    def test_a_driver_repair_try_cannot_outlive_the_runs_deadline(self) -> None:
        class SlowUnusable(DriverClient):
            """Every Driver answer is unusable and takes 0.3 s, so the tries run out of the run's one deadline."""

            def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
                llm._raise_if_cancelled()  # what the real client does before every attempt
                time.sleep(0.3)
                return super().complete(messages, tools)

        client = SlowUnusable()
        org = make_org(self, client)
        books = books_for(org)[0]
        driver = Driver(org, speed_log(org.paths, 1_000_000), lambda: books, pace_with(self, []))  # type: ignore[arg-type]
        seen: list[float | None] = []
        real_ask = Driver._ask

        def ask(this: Driver, messages: list[dict[str, object]]) -> str:
            seen.append(getattr(llm._scope, "deadline", None))
            return real_ask(this, messages)

        with mock.patch.object(Driver, "_ask", ask), mock.patch.object(Pace, "session_time_s", lambda pace, configured: 0.5):
            result = driver.run("look", 1)
        self.assertGreaterEqual(len(seen), 2)
        self.assertEqual(len(set(seen)), 1, "every try shares the run's one deadline")
        self.assertIn("SessionTimeUp", result)
        driver.observe(WakeFacts(2, "KEPT", 0.0, 100.0, 4, 1000, 2, 8))
        self.assertIn("SessionTimeUp", driver.due(), "a run cut by its deadline runs again after the next wake and is told why")

    def test_a_stored_wake_time_under_the_floor_still_gives_a_session_its_floor(self) -> None:
        org = make_runner(self, ScriptedClient()).org
        org.settings = dataclasses.replace(org.settings, wake=dataclasses.replace(org.settings.wake, wake_timeout_s=60.0))
        self.assertEqual(main_limits(org).timeout_s, CALLS_PER_WAKE * org.settings.model.call_deadline_s)
        budget = self.slow_pace(org).call_budget_s()
        self.assertAlmostEqual(main_limits(org).timeout_s, CALLS_PER_WAKE * budget)
        org.settings = dataclasses.replace(org.settings, lanes=dataclasses.replace(org.settings.lanes, lane_timeout_s=1.0))
        self.assertAlmostEqual(lane_limits(org).timeout_s, CALLS_PER_SESSION * budget)

    def test_a_slow_pace_never_lifts_the_stored_wake_time(self) -> None:
        """Seen live: self-tuning stored the run-time floor (call budgets) as if wakes had needed it. The floor is
        applied when a wake runs; the stored value moves from what the wakes took."""
        org = make_runner(self, ScriptedClient()).org
        org.settings = dataclasses.replace(org.settings, wake=dataclasses.replace(org.settings.wake, wake_timeout_s=600.0))
        self.slow_pace(org)
        records = [{"wake": n, "end_reason": "finish", "wall_s": 100.0, "steps": 30, "tokens_out": 5000, "verdict": "KEPT", "gain": 0.0}
                   for n in range(1, 21)]
        wake_module.self_tune(org, records, seed_host())
        self.assertEqual(read_options(org.paths.options)["wake_timeout_s"], 400.0, "halfway from 600 to twice the wakes' 100 s")
        self.assertAlmostEqual(main_limits(org).timeout_s, CALLS_PER_WAKE * org.pace().call_budget_s(), msg="the floor at run time")


class ReminderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.log = JsonlLog(temp_dir(self) / "speed.jsonl", 1_000_000)
        for number in (1, 2, 3):
            record_wake(self.log, number, CallTally(4, 40.0, 400), 120.0, LaneUse(1, 8))

    def test_the_reminder_is_silent_while_the_node_is_slow(self) -> None:
        steady = pace_with(self, [30.0] * 200)
        self.assertIn("1 of 8 lanes", lane_reminder(self.log, 50, pace=steady, node_load=lambda: 0.5))
        slowed = pace_with(self, [30.0] * 200 + [10.0] * 40)
        self.assertEqual(lane_reminder(self.log, 50, pace=slowed), "")
        self.assertEqual(lane_reminder(self.log, 50, pace=steady, node_load=lambda: 1.0), "", "the node is at its busy ceiling")


class RunTimeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = make_runner(self, ScriptedClient())
        patcher = mock.patch.object(FakeSandbox, "run_python", autospec=True, side_effect=FakeSandbox.run_python)
        self.recorded = patcher.start()
        self.addCleanup(patcher.stop)
        (self.runner.paths.body / "self" / "quick.py").write_text("print('hi')\n", encoding="utf-8")

    @property
    def timeouts(self) -> list[float]:
        """The time each run of the organism's own quick.py was given (the core's judge runs are left out)."""
        return [call.args[3] for call in self.recorded.call_args_list if Path(call.args[1]).name == "quick.py"]

    def run_python(self, seconds_left: float | None, asked: float | None) -> float:
        org = self.runner.org
        left = None if seconds_left is None else (lambda: seconds_left)
        toolbox = Toolbox(org.tool_context(), "main", seconds_left=left)
        args: dict[str, object] = {"path": "self/quick.py"} | ({} if asked is None else {"timeout_s": asked})
        toolbox.call("run_python", args)
        return self.timeouts[-1]

    def test_a_command_may_ask_for_what_its_session_still_has(self) -> None:
        tools = self.runner.org.settings.tools
        self.assertEqual(self.run_python(5000.0, 4000.0), 4000.0)
        self.assertEqual(self.run_python(5000.0, 9000.0), 5000.0)
        self.assertEqual(self.run_python(100.0, 9000.0), tools.run_timeout_max_s, "the setting stays the least ceiling")
        self.assertEqual(self.run_python(None, 9000.0), tools.run_timeout_max_s)
        self.assertEqual(self.run_python(5000.0, None), tools.run_timeout_default_s)

    def test_the_wake_gives_its_sessions_their_time_left(self) -> None:
        runner = make_runner(self, ScriptedClient([
            tool("write_file", path="self/quick.py", content="print('hi')\n"),
            tool("run_python", path="self/quick.py", timeout_s=86400), finish(),
        ]))
        from core.wake import wake_once
        wake_once(runner.org, 1)
        self.assertEqual(len(self.timeouts), 1, "the organism's command ran once")
        self.assertGreater(self.timeouts[0], runner.org.settings.tools.run_timeout_max_s)
        self.assertLessEqual(self.timeouts[0], runner.org.settings.wake.wake_timeout_s)

    def test_a_command_ended_by_the_wake_end_says_so(self) -> None:
        gate = WakeGate()

        def ended_by_the_wake(sandbox: FakeSandbox, script: Path, *rest: object, **named: object) -> FakeResult:
            gate.cancel.set()
            return FakeResult(125, "", "", False, 0.1)

        with mock.patch.object(FakeSandbox, "run_python", ended_by_the_wake):
            text = Toolbox(self.runner.org.tool_context(), "main", gate=gate).call("run_python", {"path": "self/quick.py"})
        self.assertIn("The wake ended while this command ran", text)


class RoutedClient:
    """The main session's script on the main thread, the lanes' script on lane threads."""

    def __init__(self, main: ScriptedClient, lane: ScriptedClient) -> None:
        self.main, self.lane = main, lane

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        side = self.lane if threading.current_thread().name.startswith("lane-") else self.main
        return side.complete(messages, tools)


class WakeEndTests(unittest.TestCase):
    def test_the_wake_end_does_not_wait_for_a_long_lane_command(self) -> None:
        running, released = threading.Event(), threading.Event()
        real_run = FakeSandbox.run_python

        def run(sandbox: FakeSandbox, script: Path, *rest: object, **named: object) -> object:
            if Path(script).name != "long.py":
                return real_run(sandbox, script, *rest, **named)  # type: ignore[arg-type]
            running.set()
            released.wait(30)
            return FakeResult(125, "", "ended", False, 0.0)

        def quiesce(sandbox: FakeSandbox, timeout_s: float = 10.0) -> None:
            sandbox.quiesced += 1
            if running.is_set():
                released.set()

        lane = ScriptedClient([tool("write_file", path="self/long.py", content="print('long')\n"),
                               tool("run_python", path="self/long.py", timeout_s=86400), finish("lane done")])
        main = ScriptedClient([tool("spawn_lane", role="helper", task="run the long command"),
                               lambda messages, tools: (running.wait(10), finish("main done"))[1]])
        runner = make_runner(self, RoutedClient(main, lane), settings_sections={"tools": {"run_timeout_max_s": 0.5}})
        started = time.monotonic()
        with mock.patch.object(FakeSandbox, "run_python", run), mock.patch.object(FakeSandbox, "quiesce", quiesce), \
                mock.patch.object(wake_module, "GATE_MARGIN_S", 0.2):
            record = wake_module.wake_once(runner.org, 1)
        self.assertLess(time.monotonic() - started, 20.0, "the wake end waited for the lane's command")
        self.assertTrue(running.is_set() and released.is_set(), "the command was running and the core ended it")
        self.assertNotEqual(record.verdict, "FAILED", record.reason)


if __name__ == "__main__":
    unittest.main()
