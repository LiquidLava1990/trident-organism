"""Body snapshots: history cap keeps the newest trees, revert keeps the exchange folders."""

from __future__ import annotations

import unittest

from test_org_integrity_helpers import clean_temp_dir

from core import snapshot
from core.snapshot import BodyRepo, resolve_git


class SnapshotTests(unittest.TestCase):
    def setUp(self) -> None:
        root = clean_temp_dir(self)
        self.body = root / "body"
        self.body.mkdir()
        self.repo = BodyRepo(resolve_git("git"), root / "state" / "body.git", self.body)
        self.repo.init()

    def test_history_is_capped_and_the_tree_kept(self) -> None:
        original = snapshot.PRUNE_SLACK
        snapshot.PRUNE_SLACK = 0
        self.addCleanup(setattr, snapshot, "PRUNE_SLACK", original)
        for number in range(6):
            (self.body / "file.txt").write_text(f"version {number}", encoding="utf-8")
            self.repo.commit_all(f"commit {number}")
            self.repo.mark_good()
        self.assertTrue(self.repo.prune_history(3))
        self.assertEqual(self.repo.commit_count(), 3)
        self.repo.revert_to_good()
        self.assertEqual((self.body / "file.txt").read_text(encoding="utf-8"), "version 5")

    def test_revert_keeps_excluded_folders(self) -> None:
        (self.body / "self").mkdir()
        (self.body / "self" / "a.txt").write_text("good", encoding="utf-8")
        self.repo.commit_all("good")
        self.repo.mark_good()
        for folder in ("inbox", "outbox", "downloads", "world", "memory/store"):
            (self.body / folder).mkdir(parents=True)
            (self.body / folder / "keep.txt").write_text(folder, encoding="utf-8")
        (self.body / "self" / "a.txt").write_text("bad", encoding="utf-8")
        (self.body / "self" / "junk.txt").write_text("junk", encoding="utf-8")
        self.repo.revert_to_good()
        self.assertEqual((self.body / "self" / "a.txt").read_text(encoding="utf-8"), "good")
        self.assertFalse((self.body / "self" / "junk.txt").exists())
        for folder in ("inbox", "outbox", "downloads", "world", "memory/store"):
            self.assertTrue((self.body / folder / "keep.txt").is_file(), folder)


if __name__ == "__main__":
    unittest.main()
