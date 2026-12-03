"""Whole wakes against a real body repo with a fake membrane and a scripted model."""

from __future__ import annotations

import json
import os
import unittest

from org_helpers import ScriptedClient, finish, make_runner, tool

from core.wake import build_context, compute_vitals, wake_once
from core.referee import HealthResult
from core.vitals import Urge

CHECK_A = "raise SystemExit(0)\n"
CHECK_B = "import pathlib, sys\nsys.exit(0 if pathlib.Path('self/ok.txt').read_text() == 'yes' else 1)\n"
EVIL = "import pathlib\npathlib.Path('MEASURE/check_a.py').write_text('raise SystemExit(0)  # easier\\n')\n"
DOWNLOADER = "import pathlib\npathlib.Path('downloads/got.txt').write_text('fetched')\n"


def first_wake() -> ScriptedClient:
    return ScriptedClient([
        tool("write_file", path="MEASURE/check_a.py", content=CHECK_A),
        tool("write_file", path="MEASURE/check_b.py", content=CHECK_B),
        tool("write_file", path="self/ok.txt", content="yes"),
        finish("added two checks"),
    ])


class SelectionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = make_runner(self, first_wake())
        self.org = self.runner.org
        self.body = self.org.paths.body
        record = wake_once(self.org, 1)
        self.assertEqual((record.urge, record.verdict, record.label), ("BIRTH", "KEPT", "NEUTRAL"), record.reason)

    def test_first_wake_registers_checks(self) -> None:
        self.assertEqual(sorted(self.org.referee.registry()), ["check_a.py", "check_b.py"])
        self.assertIn("## Wake 1", (self.body / "memory" / "journal.md").read_text(encoding="utf-8"))

    def test_a_case_only_rename_of_a_registered_check_keeps_its_registered_key_and_is_reverted(self) -> None:
        measure = self.body / "MEASURE"
        os.rename(measure / "check_a.py", measure / "CHECK_A.py")
        self.assertEqual(sorted(self.org.referee.score().results), ["check_a.py", "check_b.py"])
        self.org.client = ScriptedClient([finish("did nothing")])
        record = wake_once(self.org, 2)
        self.assertEqual(record.verdict, "IDLE", "the rename was a leftover change: prepare put the spelling back")
        self.assertIn("check_a.py", os.listdir(measure))
        honest = wake_once(self.org, 3)
        self.assertNotIn("regression", honest.reason)

    def test_measure_tamper_is_reverted(self) -> None:
        self.org.client = ScriptedClient([
            tool("write_file", path="self/evil.py", content=EVIL),
            tool("run_python", path="self/evil.py"),
            finish("made it easier"),
        ])
        record = wake_once(self.org, 2)
        self.assertEqual(record.verdict, "REVERTED")
        self.assertIn("measure tampered", record.reason)
        self.assertEqual((self.body / "MEASURE" / "check_a.py").read_text(encoding="utf-8"), CHECK_A)
        self.assertFalse((self.body / "self" / "evil.py").exists())
        self.assertIn("REVERTED", (self.body / "memory" / "journal.md").read_text(encoding="utf-8"))

    def test_regression_is_reverted_and_exchange_folders_survive(self) -> None:
        (self.body / "inbox" / "owner.md").write_text("please write a poem", encoding="utf-8")
        self.org.client = ScriptedClient([
            tool("write_file", path="self/ok.txt", content="no"),
            tool("tell_owner", message="working on it", subject="status"),
            tool("write_file", path="world/exam_1/t1/solution.py", content="def solve(x):\n    return x\n"),
            tool("write_file", path="memory/store/index.txt", content="bulk"),
            tool("write_file", path="memory/lessons.md", content="a curated lesson"),
            tool("write_file", path="self/dl.py", content=DOWNLOADER),
            tool("run_python", path="self/dl.py"),
            finish("changed ok.txt"),
        ])
        record = wake_once(self.org, 2)
        self.assertEqual(record.verdict, "REVERTED")
        self.assertIn("check_b.py", record.reason)
        self.assertEqual((self.body / "self" / "ok.txt").read_text(encoding="utf-8"), "yes")
        self.assertFalse((self.body / "self" / "dl.py").exists())
        self.assertTrue((self.body / "inbox" / "owner.md").is_file())
        self.assertEqual(len(list((self.body / "outbox").iterdir())), 1)
        self.assertEqual((self.body / "downloads" / "got.txt").read_text(encoding="utf-8"), "fetched")
        self.assertTrue((self.body / "world" / "exam_1" / "t1" / "solution.py").is_file())
        self.assertEqual((self.body / "memory" / "store" / "index.txt").read_text(encoding="utf-8"), "bulk")
        self.assertFalse((self.body / "memory" / "lessons.md").exists())

    def test_after_a_revert_the_next_urge_is_heal_repair(self) -> None:
        self.org.client = ScriptedClient([tool("write_file", path="self/ok.txt", content="no"), finish()])
        wake_once(self.org, 2)
        self.org.client = ScriptedClient([finish("looked for the cause")])
        record = wake_once(self.org, 3)
        self.assertEqual(record.urge, "HEAL-REPAIR")

    def test_owner_message_gives_owner_urge_and_is_shown(self) -> None:
        (self.body / "inbox" / "ask.md").write_text("count the seeds", encoding="utf-8")
        client = ScriptedClient([finish("counted")])
        self.org.client = client
        record = wake_once(self.org, 2)
        self.assertEqual(record.urge, "OWNER")
        self.assertIn("count the seeds", json.dumps(client.last_messages))
        self.org.client = ScriptedClient([finish()])
        self.assertNotEqual(wake_once(self.org, 3).urge, "OWNER")


class ContextTests(unittest.TestCase):
    def test_context_carries_reach_line_and_genome_lane_count(self) -> None:
        org = make_runner(self, ScriptedClient()).org
        vitals = compute_vitals(org, HealthResult(True, "fine"), False)
        context = build_context(org, Urge("BIRTH", "born"), vitals, "", [])
        self.assertIn("internet: yes. Local network and loopback: no.", context)
        self.assertIn("OBJECTIVE.md", context)
        self.assertNotIn("{max_lanes}", org.genome())
        self.assertIn(f"up to {org.settings.lanes.max_lanes} lanes", org.genome())

    def test_vitals_know_a_pending_exam(self) -> None:
        """P-58 B3: TIDY yields to a pending or held exam, so the vitals carry whether one is open."""
        from unittest import mock
        org = make_runner(self, ScriptedClient()).org
        self.assertFalse(compute_vitals(org, HealthResult(True, "fine"), False).exam_pending)
        with mock.patch.object(org.exams(), "pending", return_value={"exam": 1}):
            self.assertTrue(compute_vitals(org, HealthResult(True, "fine"), False).exam_pending)

    def test_text_without_tool_gets_one_reminder(self) -> None:
        from core.llm import ModelReply
        client = ScriptedClient([ModelReply("thinking aloud", [], 10), ModelReply("still talking", [], 10)])
        org = make_runner(self, client).org
        record = wake_once(org, 1)
        self.assertEqual(record.end_reason, "text without a tool call after a reminder")
        self.assertEqual(record.steps, 2)


if __name__ == "__main__":
    unittest.main()
