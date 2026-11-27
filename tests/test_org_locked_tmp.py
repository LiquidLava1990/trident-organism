"""Folders whose own access list shuts the core out (what tempfile's owner-only mode left behind inside the container)
are cleared at the next wake: in the body root by the snapshot walk and the revert, in body/tmp by the start-of-wake
emptying. Nothing ends in quarantine."""

from __future__ import annotations

import os
import unittest

from org_helpers import ScriptedClient, finish, make_runner
from test_org_hostile_names import lock_out

from core.wake import wake_once


class LockedTempFolderTests(unittest.TestCase):
    def locked(self, folder: object) -> None:
        folder.mkdir()  # type: ignore[attr-defined]
        (folder / "inside.txt").write_text("left by mkdtemp", encoding="utf-8")  # type: ignore[operator]
        lock_out(folder)  # type: ignore[arg-type]
        with self.assertRaises(PermissionError):
            os.listdir(folder)  # type: ignore[arg-type]

    def test_locked_tmp_folders_in_the_body_root_and_in_tmp_are_gone_after_the_next_wake(self) -> None:
        runner = make_runner(self, ScriptedClient([finish("born")]))
        self.assertNotEqual(wake_once(runner.org, 1).verdict, "FAILED")
        body = runner.paths.body
        in_root, in_tmp = body / "tmpq1w2e3r4", body / "tmp" / "tmpa9s8d7f6"
        self.locked(in_root)
        self.locked(in_tmp)
        runner.org.client = ScriptedClient([finish("next")])
        record = wake_once(runner.org, 2)
        self.assertNotEqual(record.verdict, "FAILED", record.reason)
        self.assertFalse(in_root.exists())
        self.assertFalse(in_tmp.exists())
        self.assertEqual(runner.org.repo.quarantine_status()["entries"], 0)


if __name__ == "__main__":
    unittest.main()
