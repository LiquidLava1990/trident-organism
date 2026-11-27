"""Lane pool cap, spawn refusal, and compaction that never splits a tool call from its results."""

from __future__ import annotations

import dataclasses
import itertools
import threading
import time
import unittest

from org_helpers import ScriptedClient, finish, tool

from core.lanes import LanePool, LaneRunner, LaneSlot, Session, SessionLimits, compact_messages
from core.llm import ModelReply, ToolCall
from core.tools import FinishReport
from core.vitals import EnergyMeter


class FakeTools:
    def __init__(self) -> None:
        self.finished: FinishReport | None = None
        self.calls: list[str] = []

    def schemas(self) -> list[dict[str, object]]:
        return [{"type": "function", "function": {"name": "noop"}}]

    def call(self, name: str, arguments: str) -> str:
        self.calls.append(name)
        if name == "finish":
            self.finished = FinishReport("done", "", "")
        return "ok"


def assert_tool_pairs_intact(test: unittest.TestCase, messages: list[dict[str, object]]) -> None:
    """Every tool message answers a call made by an earlier assistant message in the list."""
    issued: set[str] = set()
    for message in messages:
        for call in message.get("tool_calls", []) or []:
            issued.add(call["id"])
        if message.get("role") == "tool":
            test.assertIn(message["tool_call_id"], issued, "a tool result lost its call")


class PoolTests(unittest.TestCase):
    def test_cap_is_never_exceeded_and_refuses_when_full(self) -> None:
        pool = LanePool(3)
        slots = [pool.try_acquire("r", "t") for _ in range(3)]
        self.assertTrue(all(slots))
        self.assertIsNone(pool.try_acquire("r", "t"))
        pool.release(slots[0])
        self.assertIsNotNone(pool.try_acquire("r", "t"))

    def test_cap_holds_under_concurrency(self) -> None:
        pool, peak, lock = LanePool(4), [0], threading.Lock()

        def worker() -> None:
            for _ in range(200):
                slot = pool.try_acquire("r", "t")
                if slot is None:
                    continue
                with lock:
                    peak[0] = max(peak[0], pool.in_use())
                pool.release(slot)

        threads = [threading.Thread(target=worker) for _ in range(12)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertLessEqual(peak[0], 4)
        self.assertEqual(pool.in_use(), 0)

    def test_spawn_refuses_when_full(self) -> None:
        pool = LanePool(2)
        main = pool.try_acquire("main", "wake")
        gate = threading.Event()

        class SlowSession:
            def run(self) -> object:
                gate.wait(5)
                return type("O", (), {"finish": FinishReport("lane did it", "", ""), "end_reason": "finish", "last_text": ""})()

        runner = LaneRunner(pool, lambda slot: SlowSession(), 5, 10)  # type: ignore[arg-type, return-value]
        self.assertIn("started", runner.spawn("helper", "task one"))
        refusal = runner.spawn("helper", "task two")
        self.assertTrue(refusal.startswith("REFUSED"))
        self.assertLessEqual(pool.in_use(), 2)
        gate.set()
        self.assertIn("lane did it", runner.wait(5))
        self.assertEqual(runner.join_all(), 1)
        pool.release(main)  # type: ignore[arg-type]
        self.assertEqual(pool.in_use(), 0)


class CompactionTests(unittest.TestCase):
    def test_compact_messages_moves_back_over_tool_results(self) -> None:
        messages = [
            {"role": "system", "content": "genome"}, {"role": "user", "content": "context"},
            {"role": "assistant", "content": "", "tool_calls": [{"id": "a"}, {"id": "b"}]},
            {"role": "tool", "tool_call_id": "a", "content": "1"}, {"role": "tool", "tool_call_id": "b", "content": "2"},
        ]
        rebuilt = compact_messages(messages, "summary", head=2, keep=1)
        self.assertEqual(rebuilt[2]["content"].split("\n\n")[-1], "summary")
        self.assertEqual(rebuilt[3]["role"], "assistant")
        assert_tool_pairs_intact(self, rebuilt)

    def test_fires_once_at_the_threshold_and_keeps_pairs(self) -> None:
        """Each call differs (its "n"), so the repeat guard (test_org_flight) never ends this session early."""
        def big(call_id: str) -> ModelReply:
            return ModelReply(None, [ToolCall(call_id, "noop", '{"n": 5}'), ToolCall(call_id + "x", "noop", '{"n": 6}')], 1000)

        replies = [ModelReply(None, [ToolCall(f"s{n}", "noop", f'{{"n": {n}}}')], 100) for n in range(5)]
        replies += [big("t1"), ModelReply(None, [ToolCall("s9", "noop", '{"n": 9}')], 200), finish()]
        client = ScriptedClient(replies)
        messages = [{"role": "system", "content": "genome"}, {"role": "user", "content": "context"}]
        session = Session(client, FakeTools(), messages, SessionLimits(50, 60, 1000, 3), energy=EnergyMeter())
        outcome = session.run()
        summary_calls = [request for request in client.requests if not request[1]]
        self.assertEqual(len(summary_calls), 1)
        self.assertEqual(outcome.compactions, 1)
        self.assertEqual(outcome.end_reason, "finish")
        self.assertEqual(session.messages[0]["content"], "genome")
        self.assertEqual(session.messages[1]["content"], "context")
        self.assertIn("Summary of this session", session.messages[2]["content"])
        assert_tool_pairs_intact(self, session.messages)

    def test_timeout_ends_the_session(self) -> None:
        ticks = itertools.chain([0.0, 0.0], itertools.repeat(100.0))  # the session also times each call on its clock
        session = Session(ScriptedClient([tool("noop")] * 5), FakeTools(), [], SessionLimits(50, 10, 10**6, 3), energy=EnergyMeter(), clock=lambda: next(ticks))
        self.assertEqual(session.run().end_reason, "timeout")

    def test_energy_counts_calls_and_seconds(self) -> None:
        energy = EnergyMeter()
        Session(ScriptedClient([tool("noop"), finish()]), FakeTools(), [], SessionLimits(50, 60, 10**6, 3), energy=energy, slot=LaneSlot("L1", "r", "t", time.time())).run()
        self.assertEqual(energy.reading().model_calls, 2)

    def test_tokens_out_reach_the_energy_account(self) -> None:
        """Every reply's completion_tokens are added, the compaction summary's too."""
        energy = EnergyMeter()
        replies = [ModelReply(None, [ToolCall("c1", "noop", "{}")], 100, completion_tokens=40), dataclasses.replace(finish(), completion_tokens=2)]
        Session(ScriptedClient(replies), FakeTools(), [], SessionLimits(50, 60, 10**6, 3), energy=energy).run()
        self.assertEqual(energy.reading().tokens_out, 42)


if __name__ == "__main__":
    unittest.main()
