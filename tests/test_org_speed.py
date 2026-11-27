"""Speed: every model call timed with its tokens out, per-wake numbers, the summary, and the node floor."""

from __future__ import annotations

import dataclasses
import json
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from org_cortex_helpers import seed_host
from test_org_driver_fakes import project

from core.lanes import LanePool
from core.llm import ModelReply, NodeFloor, OpenAIChatClient, _parse_reply
from core.referee import JsonlLog
from core.settings import load_settings
from core.speed import (
    CallTally, LaneUse, Pace, SpeedMeter, lane_signals, record_driver, record_wake, speed_log, speed_summary, speed_text,
)
from core.wake import wake_note_text


def lane_reminder(log: JsonlLog, below_percent: int, *, pace: Pace | None = None, node_load: object = None) -> str:
    """The lane line as a wake reads it now: the seed's wake_note on the kernel's lane signals, with no facts."""
    return wake_note_text(seed_host(), [], lane_signals(log, below_percent, pace=pace, node_load=node_load))  # type: ignore[arg-type]


class Scripted:
    def __init__(self, replies: list[ModelReply]) -> None:
        self.replies = replies

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        return self.replies.pop(0)


class LaneReminderTests(unittest.TestCase):
    def setUp(self) -> None:
        self.log = JsonlLog(project(self).state / "speed.jsonl", 1_000_000)

    def test_low_lane_use_is_said_in_plain_words(self) -> None:
        for number in (1, 2, 3):
            record_wake(self.log, number, CallTally(4, 40.0, 400), 120.0, LaneUse(1, 8))
        line = lane_reminder(self.log, 50)
        self.assertIn("1 of 8 lanes", line)
        self.assertIn("last 3 wakes", line)

    def test_only_the_last_wakes_count(self) -> None:
        for number in (1, 2, 3):
            record_wake(self.log, number, CallTally(4, 40.0, 400), 120.0, LaneUse(1, 8))
        for number in (4, 5, 6):
            record_wake(self.log, number, CallTally(4, 40.0, 400), 120.0, LaneUse(6, 8))
        self.assertEqual(lane_reminder(self.log, 50), "")

    def test_no_reminder_when_switched_off_or_nothing_is_measured(self) -> None:
        self.assertEqual(lane_reminder(self.log, 50), "")
        record_wake(self.log, 1, CallTally(4, 40.0, 400), 120.0, LaneUse(1, 8))
        self.assertEqual(lane_reminder(self.log, 0), "")

    def test_the_reminder_reaches_the_wake_context(self) -> None:
        """Through the wake's own cortex (the seed's wake_note), in the note the next wake opens with."""
        from org_helpers import ScriptedClient, finish, make_runner
        client = ScriptedClient([finish(), finish()])
        runner = make_runner(self, client)
        self.assertEqual(runner.loop(max_wakes=1), 0)
        record_wake(speed_log(runner.paths, 1_000_000), 1, CallTally(4, 40.0, 400), 120.0, LaneUse(1, runner.org.settings.lanes.max_lanes))
        self.assertEqual(runner.loop(max_wakes=1), 0)
        context = " ".join(str(message.get("content")) for message in client.last_messages)
        self.assertIn(f"1 of {runner.org.settings.lanes.max_lanes} lanes at once", context)

    def test_the_owner_sets_the_threshold_and_the_organism_cannot_tune_it(self) -> None:
        from core.tuning import is_tunable
        settings = load_settings(project(self).config_file)
        self.assertEqual(settings.lanes.lane_reminder_below_percent, 50)
        self.assertFalse(is_tunable("lane_reminder_below_percent"))


class MeterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.log = JsonlLog(project(self).state / "speed.jsonl", 1_000_000)

    def test_scripted_calls_give_exact_numbers(self) -> None:
        meter = SpeedMeter(Scripted([ModelReply("a", [], 10, 50, 2.0), ModelReply("b", [], 10, 200, 4.0)]), self.log)
        meter.complete([], None)
        meter.complete([], None)
        self.assertEqual(meter.take(), CallTally(2, 6.0, 250))
        self.assertEqual(meter.take(), CallTally())
        summary = speed_summary(self.log, 100)
        self.assertEqual(summary["tokens_per_second"], 37.5)  # mean of 25 and 50 tokens per second per call
        self.assertEqual(summary["calls_measured"], 2)

    def test_a_reply_without_seconds_is_timed_by_the_meter(self) -> None:
        clock = iter([10.0, 13.0])
        meter = SpeedMeter(Scripted([ModelReply("a", [], None, 30)]), self.log, clock=lambda: next(clock))
        meter.complete([], None)
        self.assertEqual(meter.take(), CallTally(1, 3.0, 30))

    def test_per_wake_numbers_and_wakes_per_day(self) -> None:
        record_wake(self.log, 1, CallTally(4, 40.0, 400), 120.0, LaneUse(2, 8))
        record_wake(self.log, 2, CallTally(6, 60.0, 600), 180.0, LaneUse(8, 8))
        record_driver(self.log, 2, CallTally(1, 5.0, 90))
        rows = self.log.tail(10)
        first, second = rows[0]["time"], rows[1]["time"]
        summary = speed_summary(self.log, 10)
        self.assertEqual(summary["seconds_per_wake"], 150.0)
        self.assertEqual(summary["calls_per_wake"], 5.0)  # the Driver's call never counts toward a wake
        self.assertEqual(summary["tokens_per_wake"], 500.0)
        self.assertEqual(summary["lanes_peak"], 5.0)
        self.assertEqual(summary["lanes_allowed"], 8)
        self.assertEqual(summary["lane_use_percent"], 62.5)
        expected = round(86400 / (second - first), 1) if second > first else None  # type: ignore[operator]
        self.assertEqual(summary["wakes_per_day"], expected)
        self.assertIn("seconds per wake: 150.0 s", speed_text(summary))

    def test_nothing_measured_reads_as_not_measured(self) -> None:
        summary = speed_summary(self.log, 10)
        self.assertIsNone(summary["tokens_per_second"])
        self.assertIn("not measured yet", speed_text(summary))

    def test_the_speed_file_is_size_capped(self) -> None:
        path = project(self).state / "speed.jsonl"
        meter = SpeedMeter(Scripted([ModelReply("a", [], 1, 1, 1.0) for _ in range(40)]), JsonlLog(path, 500))
        for _ in range(40):
            meter.complete([], None)
        self.assertTrue(path.with_suffix(".1.jsonl").is_file())
        self.assertLess(path.stat().st_size, 1000)

    def test_reply_usage_carries_tokens_out_and_seconds(self) -> None:
        raw = {"choices": [{"message": {"content": "hi"}}], "usage": {"prompt_tokens": 7, "completion_tokens": 12}}
        reply = _parse_reply(raw, 1.5)
        self.assertEqual((reply.prompt_tokens, reply.completion_tokens, reply.seconds), (7, 12, 1.5))

    def test_lane_pool_reports_its_peak_since_the_last_take(self) -> None:
        pool = LanePool(8)
        slots = [pool.try_acquire("main", "x") for _ in range(3)]
        for slot in slots[1:]:
            pool.release(slot)  # type: ignore[arg-type]
        self.assertEqual(pool.take_peak(), 3)
        self.assertEqual(pool.take_peak(), 1)


class FakeNode:
    """An OpenAI-compatible node that holds every chat request until released, counting how many run at once."""

    def __init__(self) -> None:
        self.release = threading.Event()
        self.lock = threading.Lock()
        self.running = 0
        self.most = 0
        node = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: object) -> None:
                return

            def do_GET(self) -> None:
                self._send({"data": [{"id": "fake-model"}]})

            def do_POST(self) -> None:
                self.rfile.read(int(self.headers.get("Content-Length", "0")))
                with node.lock:
                    node.running += 1
                    node.most = max(node.most, node.running)
                node.release.wait(20)
                with node.lock:
                    node.running -= 1
                self._send({"choices": [{"message": {"content": "ok"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 9}})

            def _send(self, payload: dict[str, object]) -> None:
                data = json.dumps(payload).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self) -> None:
        self.release.set()
        self.server.shutdown()
        self.server.server_close()


class NodeLoadTests(unittest.TestCase):
    def test_node_load_is_a_share_of_the_busy_ceiling_and_reaches_the_meter(self) -> None:
        settings = load_settings(project(self).config_file)
        model = dataclasses.replace(settings.model, node_busy_ceiling=16)
        client = OpenAIChatClient(model, lambda: False, gauge=lambda: 8)
        meter = SpeedMeter(client, JsonlLog(project(self).state / "speed.jsonl", 1_000_000))
        self.assertEqual(meter.node_load(), 0.5)
        silent = OpenAIChatClient(model, lambda: False, gauge=lambda: None)
        self.assertIsNone(SpeedMeter(silent, JsonlLog(project(self).state / "s.jsonl", 1_000_000)).node_load())


class NodeFloorTests(unittest.TestCase):
    def client(self, node: FakeNode, floor: int, gauge: object, reached: list[bool]) -> OpenAIChatClient:
        settings = load_settings(project(self).config_file)
        model = dataclasses.replace(settings.model, base_url=node.base_url, node_busy_ceiling=4, busy_floor_lanes=floor, busy_poll_s=0.05)
        return OpenAIChatClient(model, lambda: False, sleep=lambda seconds: time.sleep(min(seconds, 0.05)),
                                gauge=gauge, on_reach=reached.append)  # type: ignore[arg-type]

    def start_calls(self, client: OpenAIChatClient, count: int) -> list[threading.Thread]:
        threads = [threading.Thread(target=client.complete, args=([{"role": "user", "content": "x"}], None), daemon=True) for _ in range(count)]
        for thread in threads:
            thread.start()
        return threads

    def test_a_busy_node_still_runs_the_floor_and_no_more(self) -> None:
        node = FakeNode()
        self.addCleanup(node.close)
        reached: list[bool] = []
        client = self.client(node, 2, lambda: 99, reached)
        threads = self.start_calls(client, 3)
        time.sleep(1.0)
        self.assertEqual(node.running, 2, "the floor lets exactly 2 calls run on a busy node")
        node.release.set()
        for thread in threads:
            thread.join(20)
        self.assertEqual(node.most, 2)
        self.assertEqual(client.floor.in_flight, 0)
        self.assertTrue(reached and all(reached))

    def test_floor_zero_waits_until_the_node_is_free(self) -> None:
        node = FakeNode()
        self.addCleanup(node.close)
        load = {"now": 99}
        client = self.client(node, 0, lambda: load["now"], [])
        threads = self.start_calls(client, 1)
        time.sleep(0.5)
        self.assertEqual(node.running, 0, "floor 0 waits like everyone")
        load["now"] = 0
        node.release.set()
        threads[0].join(20)
        self.assertFalse(threads[0].is_alive())

    def test_an_idle_node_admits_every_call(self) -> None:
        floor = NodeFloor()
        self.assertTrue(all(floor.try_enter(False, 0) for _ in range(5)))
        self.assertFalse(floor.try_enter(True, 5))
        floor.leave()
        self.assertTrue(floor.try_enter(True, 5))


if __name__ == "__main__":
    unittest.main()
