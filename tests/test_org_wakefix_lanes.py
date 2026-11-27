"""Nested lanes (owner 2026-11-23, DESIGN.md section 4): every lane has every tool, a lane may spawn lanes,
the only rule is the total count across the wake, and the wake's cancel event ends every lane at any depth."""

from __future__ import annotations

import threading
import time
import unittest

from org_helpers import ScriptedClient, finish, make_runner, tool

from core.lanes import LaneFamily, LanePool, LaneRunner
from core.llm import ModelReply
from core.tools import LANE_TOOLS, MAIN_TOOLS, FinishReport
from core.wake import wake_once


def task_of(messages: list[dict[str, object]]) -> str:
    text = str(messages[1].get("content", "")) if len(messages) > 1 else ""
    return text.split("Task:\n", 1)[1].strip() if "Task:\n" in text else "main"


class ByTaskClient:
    """Each session follows the script named by its task ("main" for the main wake). gate holds one task back."""

    def __init__(self, scripts: dict[str, list[ModelReply]], hold: str = "") -> None:
        self.scripts = {name: ScriptedClient(steps) for name, steps in scripts.items()}
        self.hold = hold
        self.release = threading.Event()

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        name = task_of(messages)
        if name == self.hold:
            self.release.wait(30)
        return self.scripts[name].complete(messages, tools)


def lane_threads() -> set[threading.Thread]:
    return {thread for thread in threading.enumerate() if thread.name.startswith("lane-")}


class NestedLaneTests(unittest.TestCase):
    def test_every_lane_has_every_tool(self) -> None:
        self.assertEqual(set(LANE_TOOLS), set(MAIN_TOOLS))

    def test_a_lane_spawns_a_lane_and_its_report_comes_back(self) -> None:
        client = ByTaskClient({
            "main": [tool("spawn_lane", role="planner", task="child"), tool("wait_lanes", timeout_s=30), finish("main")],
            "child": [tool("spawn_lane", role="worker", task="grandchild"), tool("wait_lanes", timeout_s=30), finish("child relayed")],
            "grandchild": [tool("write_file", path="self/deep.txt", content="from depth two"), finish("grandchild wrote")],
        })
        runner = make_runner(self, client)
        record = wake_once(runner.org, 1)
        self.assertEqual(record.verdict, "KEPT", record.reason)
        self.assertEqual(record.lanes, 2)
        self.assertEqual((runner.paths.body / "self" / "deep.txt").read_text(encoding="utf-8"), "from depth two")
        child_wait = next(message for message in client.scripts["child"].last_messages if message.get("role") == "tool"
                          and "grandchild wrote" in str(message.get("content")))
        self.assertIn("grandchild wrote", str(child_wait["content"]))
        self.assertEqual(runner.org.pool.in_use(), 0)

    def test_cancel_ends_a_three_deep_chain_and_frees_every_slot(self) -> None:
        client = ByTaskClient({
            "main": [tool("spawn_lane", role="a", task="one"), finish("main leaves at once")],
            "one": [tool("spawn_lane", role="b", task="two"), tool("wait_lanes", timeout_s=600), finish()],
            "two": [tool("spawn_lane", role="c", task="three"), tool("wait_lanes", timeout_s=600), finish()],
            "three": [tool("write_file", path="self/late.txt", content="too late"), finish()],
        }, hold="three")
        runner = make_runner(self, client)
        before = lane_threads()
        started = time.monotonic()
        record = wake_once(runner.org, 1)
        self.assertLess(time.monotonic() - started, 60, "the wake waited for the held lane")
        self.assertNotEqual(record.verdict, "FAILED", record.reason)
        self.assertEqual(runner.org.pool.in_use(), 0, "a slot leaked past the wake")
        client.release.set()
        for thread in lane_threads() - before:
            thread.join(15)
            self.assertFalse(thread.is_alive(), f"{thread.name} outlived its wake")
        self.assertFalse((runner.paths.body / "self" / "late.txt").exists())
        self.assertEqual(runner.org.pool.in_use(), 0)


    def test_lane_outcomes_are_counted_in_the_wakes_history_row(self) -> None:
        """Self-tuning moves lane_timeout_s and lane_max_steps from these counts (core.tuning)."""
        looping = [tool("list_dir", path="self") for _ in range(5)]
        client = ByTaskClient({
            "main": [tool("spawn_lane", role="a", task="loops"), tool("spawn_lane", role="b", task="done"),
                     tool("wait_lanes", timeout_s=30), finish("main")],
            "loops": looping,
            "done": [finish("done at once")],
        })
        runner = make_runner(self, client, settings_sections={"lanes": {"lane_max_steps": 3}})
        record = wake_once(runner.org, 1)
        self.assertNotIn(record.verdict, ("REVERTED", "FAILED"), record.reason)
        row = runner.org.journal.history.tail(1)[0]
        self.assertEqual((row["lanes"], row["lanes_step_limit"], row["lanes_timed_out"], row["lane_steps_max"]), (2, 1, 0, 3))
        self.assertGreaterEqual(row["lane_seconds_max"], 0.0)
        self.assertEqual(row["lane_steps_finished_max"], 1, "the lane cut at its step limit is no sample of the need")
        self.assertLessEqual(row["lane_seconds_finished_max"], row["lane_seconds_max"])


class CountTests(unittest.TestCase):
    def test_the_ninth_session_is_refused(self) -> None:
        pool = LanePool(8)
        main = pool.try_acquire("main", "wake")
        gate = threading.Event()

        class Blocked:
            def run(self) -> object:
                gate.wait(10)
                return type("O", (), {"finish": FinishReport("ok", "", ""), "end_reason": "finish", "last_text": ""})()

        family = LaneFamily(pool, threading.Event(), time.monotonic() + 60)
        runner = LaneRunner(pool, lambda slot: Blocked(), 5, 10, family=family)  # type: ignore[arg-type, return-value]
        answers = [runner.spawn("r", f"t{n}") for n in range(8)]
        self.assertTrue(all("started" in answer for answer in answers[:7]), answers)
        self.assertTrue(answers[7].startswith("REFUSED"), answers[7])
        self.assertEqual(pool.in_use(), 8)
        gate.set()
        self.assertEqual(runner.join_all(), 7)
        pool.release(main)  # type: ignore[arg-type]
        self.assertEqual(pool.in_use(), 0)

    def test_wait_returns_when_the_wake_is_cancelled(self) -> None:
        pool = LanePool(4)
        cancel = threading.Event()
        hold = threading.Event()

        class Blocked:
            def run(self) -> object:
                hold.wait(20)
                return type("O", (), {"finish": None, "end_reason": "cancelled", "last_text": ""})()

        runner = LaneRunner(pool, lambda slot: Blocked(), 5, 10, family=LaneFamily(pool, cancel, time.monotonic() + 600))  # type: ignore[arg-type, return-value]
        runner.spawn("r", "t")
        threading.Timer(0.3, cancel.set).start()
        started = time.monotonic()
        answer = runner.wait(600)
        self.assertLess(time.monotonic() - started, 5)
        self.assertIn("still running", answer)
        hold.set()
        runner.join_all()

    def test_wait_returns_at_the_wake_deadline(self) -> None:
        pool = LanePool(4)
        hold = threading.Event()

        class Blocked:
            def run(self) -> object:
                hold.wait(20)
                return type("O", (), {"finish": None, "end_reason": "timeout", "last_text": ""})()

        runner = LaneRunner(pool, lambda slot: Blocked(), 5, 10, family=LaneFamily(pool, threading.Event(), time.monotonic() + 0.3))  # type: ignore[arg-type, return-value]
        runner.spawn("r", "t")
        started = time.monotonic()
        runner.wait(600)
        self.assertLess(time.monotonic() - started, 5)
        hold.set()
        runner.join_all()


if __name__ == "__main__":
    unittest.main()
