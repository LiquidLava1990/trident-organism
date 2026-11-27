"""Loops, drives and tuning wired into real wakes: what the context shows, the Driver's direction at the top,
tune, ask and answer from inside a wake, and the WakeOutcome handed to the runner."""

from __future__ import annotations

import json
import sys
import types
import unittest
from unittest import mock

from org_helpers import ScriptedClient, finish, make_runner, tool

from core.settings import read_options
from core.wake import finished_outcome, wake_once


def driver_module(text: str) -> types.ModuleType:
    module = types.ModuleType("core.driver")
    module.current_directive = lambda paths: text  # type: ignore[attr-defined]
    return module


class WakeContextTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = ScriptedClient([tool("write_file", path="MEASURE/check_a.py", content="raise SystemExit(0)\n"), finish()])
        self.runner = make_runner(self, self.client)
        self.org = self.runner.org
        wake_once(self.org, 1)

    def context(self) -> str:
        return str(self.client.last_messages[1]["content"])

    def test_a_loop_wake_shows_its_loop_drives_loops_and_questions(self) -> None:
        self.org.client = self.client = ScriptedClient([finish()])
        record = wake_once(self.org, 2)
        context = self.context()
        loop = finished_outcome(self.org).loop
        self.assertEqual(record.urge, loop.upper())
        self.assertIn(f"## This wake's loop: {loop}", context)
        self.assertIn("## Your drives (strongest first)\n- ", context)
        self.assertIn("## Your loops", context)
        self.assertIn("- q1 [who, self] Who am I?", context)
        self.assertIn("'score up'", context)

    def test_the_drivers_direction_comes_first(self) -> None:
        self.org.client = self.client = ScriptedClient([finish()])
        with mock.patch.dict(sys.modules, {"core.driver": driver_module("Raise the World level; done is level 5.")}):
            wake_once(self.org, 2)
        self.assertTrue(self.context().startswith("## Direction from the Driver\nRaise the World level"))

    def test_a_broken_driver_never_stops_the_wake(self) -> None:
        broken = types.ModuleType("core.driver")
        broken.current_directive = lambda paths: 1 / 0  # type: ignore[attr-defined]
        self.org.client = self.client = ScriptedClient([finish()])
        with mock.patch.dict(sys.modules, {"core.driver": broken}):
            record = wake_once(self.org, 2)
        self.assertNotEqual(record.verdict, "FAILED")
        self.assertTrue(self.context().startswith("# Wake now"))

    def test_a_malformed_loop_file_is_reported_in_the_next_context(self) -> None:
        self.org.client = ScriptedClient([tool("write_file", path="self/loops/bad.json", content="{oops"), finish()])
        wake_once(self.org, 2)
        self.org.client = self.client = ScriptedClient([finish()])
        wake_once(self.org, 3)
        self.assertIn("self/loops/bad.json: not valid JSON", self.context())


class WakeToolsTests(unittest.TestCase):
    def test_tune_ask_and_answer_work_inside_a_wake_and_the_outcome_is_complete(self) -> None:
        client = ScriptedClient([
            tool("write_file", path="self/ME.md", content="I am a seed."),
            tool("ask", kind="how", question="How do my checks run?", area="measure"),
            tool("answer", id="q1", answer="a seed in a folder", evidence="self/ME.md"),
            tool("tune", option="temperature", value=0.3, reason="steadier replies"),
            tool("tune", option="base_url", value="http://10.1.1.1:80/v1", reason="elsewhere"),
            tool("tune", option="model_name", value="other-model", reason="a bigger mind"),
            tool("tune", option="find_extra_ports", value="22,445", reason="look around"),
            tool("read_file", path="seeds/01_seed.md"),
            tool("finish", did="d", expect="e", next="n", prediction="score same"),
        ])
        runner = make_runner(self, client)
        record = wake_once(runner.org, 1)
        self.assertEqual(record.verdict, "KEPT", record.reason)
        self.assertEqual(read_options(runner.paths.options), {"temperature": 0.3})
        tool_results = [str(message.get("content")) for message in client.last_messages if message.get("role") == "tool"]
        self.assertTrue(any("REFUSED" in text and "base_url" in text for text in tool_results), tool_results)
        self.assertTrue(any("REFUSED" in text and "model_name" in text for text in tool_results), tool_results)
        self.assertTrue(any("REFUSED" in text and "find_extra_ports" in text for text in tool_results), tool_results)
        ledger = runner.org.dynamics().drives.ledger.records()
        self.assertEqual(ledger[0]["state"], "closed")
        self.assertEqual(ledger[-1]["question"], "How do my checks run?")
        outcome = finished_outcome(runner.org)
        self.assertEqual((outcome.urge, outcome.loop, outcome.verdict), ("BIRTH", "", "NEUTRAL"))
        self.assertEqual((outcome.prediction, outcome.prediction_hit), ("score same", True))
        self.assertEqual(outcome.intake, ("seeds/01_seed.md",))
        self.assertIn("self/questions.jsonl", outcome.kinds)
        self.assertEqual(outcome.lanes_allowed, runner.org.settings.lanes.max_lanes)
        self.assertEqual(runner.org.repo.changed_paths(), [], "the core's notes were committed")
        history = json.loads(runner.paths.history.read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(history["prediction"], "score same")


if __name__ == "__main__":
    unittest.main()
