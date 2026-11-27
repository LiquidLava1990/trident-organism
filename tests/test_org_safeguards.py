"""The wake's safeguards (DESIGN.md 5): quiet points, plain body folders, the rescue backstop, tree-less settle markers."""

from __future__ import annotations

import json
import unittest
from unittest import mock

from org_helpers import ScriptedClient, finish, make_runner, tool

from core import wake as wake_module
from core.alarms import RESCUED, open_alarms
from core.snapshot import BodyRestoreError
from core.wake import PREPARE_RESCUE_AFTER, wake_once


class _SafeguardCase(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = make_runner(self, ScriptedClient([tool("write_file", path="self/a.md", content="a"), finish("wrote a")]))
        self.org = self.runner.org
        self.body = self.org.paths.body
        first = wake_once(self.org, 1)
        self.assertEqual(first.verdict, "KEPT", first.reason)

    def next_wake(self, number: int, *steps: object) -> object:
        self.org.client = ScriptedClient([*steps, finish(f"wake {number}")])  # type: ignore[list-item]
        return wake_once(self.org, number)


class PlainFolderTests(_SafeguardCase):
    """A FILE where a never-snapshot folder belongs must not stop a wake: one regression test per name."""

    def _file_in_place_of(self, name: str) -> None:
        target = self.body / name
        self.org.sandbox.quiesce()
        for child in sorted(target.rglob("*"), reverse=True):
            child.unlink() if child.is_file() else child.rmdir()
        target.rmdir()
        target.write_text("a file, not a folder", encoding="utf-8")
        record = self.next_wake(2, tool("write_file", path="self/b.md", content="b"))
        self.assertNotEqual(record.verdict, "FAILED", record.reason)
        self.assertTrue(target.is_dir(), f"{name} is a plain folder again")

    def test_a_file_named_tmp(self) -> None:
        self._file_in_place_of("tmp")

    def test_a_file_named_inbox(self) -> None:
        self._file_in_place_of("inbox")

    def test_a_file_named_outbox(self) -> None:
        self._file_in_place_of("outbox")

    def test_a_file_named_downloads(self) -> None:
        self._file_in_place_of("downloads")

    def test_a_file_named_world(self) -> None:
        self._file_in_place_of("world")


class QuietTests(_SafeguardCase):
    def test_the_core_quiesces_before_judging_and_committing(self) -> None:
        before = self.org.sandbox._inner.quiesced  # type: ignore[attr-defined]
        self.next_wake(2, tool("write_file", path="self/b.md", content="b"))
        self.assertGreaterEqual(self.org.sandbox._inner.quiesced - before, 4)  # type: ignore[attr-defined]

    def test_tmp_is_emptied_every_wake(self) -> None:
        (self.body / "tmp" / "left.txt").write_text("x", encoding="utf-8")
        self.next_wake(2)
        self.assertFalse((self.body / "tmp" / "left.txt").exists())


class RescueTests(_SafeguardCase):
    def test_a_body_that_cannot_be_restored_is_rescued_and_the_next_wake_runs(self) -> None:
        real = self.org.repo.revert_to_good
        failing = mock.patch.object(self.org.repo, "revert_to_good", side_effect=[BodyRestoreError("stuck in place"), real, real, real])
        with failing:
            record = self.next_wake(2, tool("write_file", path="self/health.py", content="raise SystemExit(1)\n"),
                                    tool("write_file", path="self/a.md", content="changed"))
        self.assertEqual(record.verdict, "REVERTED", record.reason)
        self.assertEqual((self.body / "self" / "a.md").read_text(encoding="utf-8"), "a", "back on last good")
        self.assertFalse((self.body / "self" / "health.py").exists())
        self.assertIn(RESCUED, [row["name"] for row in open_alarms(self.org.paths)])
        rescued = json.loads((self.org.paths.state / "rescue.json").read_text(encoding="utf-8"))
        self.assertIn("graveyard", rescued["graveyard"], "the old body went to the graveyard (emptied by later walks)")
        self.assertIn("left behind", rescued["measured"])
        self.assertIn("core note", (self.body / "memory" / "journal.md").read_text(encoding="utf-8"))
        after = self.next_wake(3, tool("write_file", path="self/c.md", content="c"))
        self.assertEqual(after.verdict, "KEPT", after.reason)

    def test_three_prepare_failures_in_a_row_rescue_and_the_next_wake_runs(self) -> None:
        with mock.patch.object(wake_module, "prepare", side_effect=OSError("the disk hiccuped")):
            for attempt in range(1, PREPARE_RESCUE_AFTER + 1):
                with self.assertRaises(OSError):
                    wake_once(self.org, 1 + attempt)
                rescued = (self.org.paths.state / "rescue.json").exists()
                self.assertEqual(rescued, attempt == PREPARE_RESCUE_AFTER, f"attempt {attempt}")
        self.assertIn(RESCUED, [row["name"] for row in open_alarms(self.org.paths)])
        self.assertIn("3 times in a row", json.loads((self.org.paths.state / "rescue.json").read_text(encoding="utf-8"))["measured"])
        record = self.next_wake(5, tool("write_file", path="self/d.md", content="d"))
        self.assertEqual(record.verdict, "KEPT", record.reason)
        self.assertFalse((self.org.paths.state / wake_module.PREPARE_FAILURES_FILE).exists(), "a good prepare resets the count")


class SettleMarkerTests(_SafeguardCase):
    def test_a_pending_marker_without_a_tree_reverts_to_last_good(self) -> None:
        (self.body / "self" / "half.md").write_text("written by a settle that died", encoding="utf-8")
        self.org.paths.settle_pending.write_text(json.dumps({"commit": "wake 2"}), encoding="utf-8")
        wake_module.finish_interrupted_settle(self.org)
        self.assertFalse((self.body / "self" / "half.md").exists(), "treated as a mismatch: back to last good")
        self.assertFalse(self.org.paths.settle_pending.exists())


if __name__ == "__main__":
    unittest.main()
