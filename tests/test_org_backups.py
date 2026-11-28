"""P-51: a daily git bundle of state/body.git plus state files in backups/<date>/, newest 7; the live install had none."""

from __future__ import annotations

import json
import subprocess
import time
import unittest
from pathlib import Path
from unittest import mock

from org_helpers import PROJECT, ScriptedClient, finish, make_runner

from core import fence
from core.fence import BACKUPS_FOLDER
from core.runner import BACKUPS_KEPT, BUNDLE_NAME, RESTORE_FILES, daily_backup
from core.snapshot import BodyRepo, SnapshotError


class DailyBackupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = make_runner(self, ScriptedClient([finish()]))
        self.paths = self.runner.paths
        self.backups = self.paths.root / BACKUPS_FOLDER

    def test_a_bundle_of_every_ref_and_the_state_files_are_written(self) -> None:
        (self.paths.state / "world.json").write_text(json.dumps({"exams": 3}), encoding="utf-8")
        (self.paths.state / "drives.json").write_text(json.dumps({"hunger": 1}), encoding="utf-8")
        written = daily_backup(self.paths, self.runner.org.repo, "2026-11-20")
        self.assertEqual(written, self.backups / "2026-11-20")
        bundle = written / BUNDLE_NAME
        heads = subprocess.run(["git", "bundle", "list-heads", str(bundle)], capture_output=True, text=True, check=True).stdout
        self.assertIn("refs/heads/", heads)
        self.assertEqual(json.loads((written / "world.json").read_text(encoding="utf-8")), {"exams": 3})
        self.assertTrue((written / "drives.json").is_file())
        self.assertIn("world.json", RESTORE_FILES)
        self.assertFalse((written / "owner_key.bin").exists(), "no secret leaves state/")

    def test_once_a_day(self) -> None:
        self.assertIsNotNone(daily_backup(self.paths, self.runner.org.repo, "2026-11-20"))
        with mock.patch.object(BodyRepo, "bundle") as bundle:
            self.assertIsNone(daily_backup(self.paths, self.runner.org.repo, "2026-11-20"))
        bundle.assert_not_called()

    def test_only_the_newest_seven_are_kept(self) -> None:
        days = [f"2026-11-{day:02d}" for day in range(1, BACKUPS_KEPT + 3)]
        for day in days:
            daily_backup(self.paths, self.runner.org.repo, day)
        kept = sorted(path.name for path in self.backups.iterdir())
        self.assertEqual(kept, days[-BACKUPS_KEPT:])
        self.assertEqual(BACKUPS_KEPT, 7)


class RunnerWiringTests(unittest.TestCase):
    def test_the_runner_backs_up_between_wakes(self) -> None:
        runner = make_runner(self, ScriptedClient([finish()]))
        self.assertEqual(runner.loop(1), 0)
        self.assertTrue((runner.paths.root / BACKUPS_FOLDER / time.strftime("%Y-%m-%d") / BUNDLE_NAME).is_file())

    def test_a_failed_backup_is_logged_and_the_runner_goes_on(self) -> None:
        runner = make_runner(self, ScriptedClient([finish(), finish()]))
        with mock.patch.object(BodyRepo, "bundle", side_effect=SnapshotError("git bundle failed")):
            with self.assertLogs("organism.runner", level="ERROR") as logged:
                self.assertEqual(runner.loop(2), 0)
        self.assertIn("backup", "\n".join(logged.output))
        self.assertEqual(runner.next_wake_number(), 3, "both wakes ran")


class HostOnlyTests(unittest.TestCase):
    def test_backups_are_in_no_checkout(self) -> None:
        lines = (PROJECT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn("backups/", lines)

    def test_the_lent_tools_may_not_touch_backups(self) -> None:
        project = Path(r"C:\Users\Some Owner\Organism")  # no fenced pattern in it, so only the wall can refuse
        wall = fence.Fence(project, (), (), frozenset())
        self.assertIsNone(wall.wall_problem(project / "work" / "a.txt"))
        self.assertIsNotNone(wall.wall_problem(project / BACKUPS_FOLDER / "2026-11-20" / BUNDLE_NAME))
        self.assertIsNotNone(wall.grant_problem(project / BACKUPS_FOLDER))


if __name__ == "__main__":
    unittest.main()
