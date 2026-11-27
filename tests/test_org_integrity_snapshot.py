"""Snapshot integrity against a hostile body: timestamps, ignore files, nested repos and junctions."""

from __future__ import annotations

import os
import unittest
from pathlib import Path

from test_org_integrity_helpers import clean_temp_dir, make_junction, write_same_size_keep_mtime

from core import snapshot
from core.snapshot import BodyRepo, resolve_git

OLD_TIME_S = 1_600_000_000


class _RepoCase(unittest.TestCase):
    def setUp(self) -> None:
        self.root = clean_temp_dir(self)
        self.body = self.root / "body"
        self.body.mkdir()
        self.git_dir = self.root / "state" / "body.git"
        self.repo = BodyRepo(resolve_git("git"), self.git_dir, self.body)
        self.repo.init()

    def write(self, relative: str, text: str) -> Path:
        path = self.body / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="")
        return path

    def good(self) -> None:
        self.repo.commit_all("good")
        self.repo.mark_good()

    def tracked(self) -> list[str]:
        return self.repo._git("ls-files", "-z").strip("\0").split("\0")


class TimestampTests(_RepoCase):
    """B1: git must compare content, not size and modification time."""

    def setUp(self) -> None:
        super().setUp()
        self.check = self.write("MEASURE/check.py", "raise SystemExit(0)\n")
        os.utime(self.check, (OLD_TIME_S, OLD_TIME_S))
        self.good()

    def test_same_size_edit_with_old_mtime_is_a_change(self) -> None:
        write_same_size_keep_mtime(self.check, "raise SystemExit(9)\n")
        self.assertEqual(self.repo.changed_paths(), ["MEASURE/check.py"])

    def test_revert_restores_a_same_size_edit_with_old_mtime(self) -> None:
        self.repo.changed_paths()
        write_same_size_keep_mtime(self.check, "raise SystemExit(9)\n")
        self.repo.revert_to_good()
        self.assertEqual(self.check.read_text(encoding="utf-8"), "raise SystemExit(0)\n")
        self.assertEqual(self.repo.changed_paths(), [])


class IgnoreFileTests(_RepoCase):
    """B2: the body's own ignore files and nested repositories change nothing about what the core sees."""

    def setUp(self) -> None:
        super().setUp()
        self.write("self/a.txt", "good")
        self.good()

    def test_gitignore_in_the_body_hides_nothing(self) -> None:
        self.write("self/.gitignore", "*\n")
        self.write("self/hidden.py", "print('hidden')\n")
        self.assertEqual(sorted(self.repo.changed_paths()), ["self/.gitignore", "self/hidden.py"])

    def test_ignored_files_are_snapshotted_and_reverted(self) -> None:
        self.write("self/.gitignore", "*\n")
        self.write("self/hidden.py", "print('hidden')\n")
        self.repo.commit_all("kept")
        self.assertIn("self/hidden.py", self.tracked())
        self.write("self/later.py", "print('later')\n")
        self.repo.revert_to_good()
        self.assertFalse((self.body / "self" / "later.py").exists())

    def test_ignored_file_does_not_survive_a_revert(self) -> None:
        self.write("self/.gitignore", "*\n")
        self.write("self/hidden.py", "print('hidden')\n")
        self.repo.revert_to_good()
        self.assertFalse((self.body / "self" / ".gitignore").exists())
        self.assertFalse((self.body / "self" / "hidden.py").exists())

    def test_nested_repository_is_a_plain_change_and_is_reverted(self) -> None:
        nest = self.body / "self" / "nest"
        self.write("self/nest/.git/HEAD", "ref: refs/heads/main\n")
        self.write("self/nest/.git/config", "[core]\n")
        self.write("self/nest/payload.py", "print('nested')\n")
        changed = self.repo.changed_paths()
        self.assertIn("self/nest/payload.py", changed)
        self.assertFalse((nest / ".git").exists())
        self.repo.revert_to_good()
        self.assertFalse(nest.exists())

    def test_never_snapshot_folders_stay_out_and_survive(self) -> None:
        for folder in snapshot.UNSNAPSHOTTED:
            self.write(f"{folder}/keep.txt", folder)
        self.assertEqual(self.repo.changed_paths(), [])
        self.repo.commit_all("nothing")
        self.repo.revert_to_good()
        for folder in snapshot.UNSNAPSHOTTED:
            self.assertTrue((self.body / folder / "keep.txt").is_file(), folder)
        self.assertFalse(any(path.startswith(tuple(f"{folder}/" for folder in snapshot.UNSNAPSHOTTED)) for path in self.tracked()))


class JunctionTests(_RepoCase):
    """R1: git never follows a junction out of the body, and the core removes every link."""

    def setUp(self) -> None:
        super().setUp()
        self.outside = self.root / "outside"
        self.outside.mkdir()
        (self.outside / "secret.txt").write_bytes(b"outside bytes")

    def outside_bytes(self) -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in self.outside.iterdir()}

    def test_snapshot_never_commits_through_a_junction(self) -> None:
        self.write("self/a.txt", "good")
        (self.body / "self" / "link").parent.mkdir(exist_ok=True)
        make_junction(self.body / "self" / "link", self.outside)
        self.repo.commit_all("with a link")
        self.repo.mark_good()
        self.assertNotIn("self/link/secret.txt", self.tracked())
        self.assertFalse(os.path.lexists(self.body / "self" / "link"))
        self.assertEqual(self.outside_bytes(), {"secret.txt": b"outside bytes"})

    def test_revert_never_writes_through_a_junction(self) -> None:
        self.write("self/link/secret.txt", "body bytes")
        self.good()
        (self.body / "self" / "link" / "secret.txt").unlink()
        (self.body / "self" / "link").rmdir()
        make_junction(self.body / "self" / "link", self.outside)
        changed = self.repo.changed_paths()
        self.assertIn("self/link", changed)
        self.repo.revert_to_good()
        self.assertEqual(self.outside_bytes(), {"secret.txt": b"outside bytes"})
        self.assertFalse(os.path.isjunction(self.body / "self" / "link"))
        self.assertEqual((self.body / "self" / "link" / "secret.txt").read_text(encoding="utf-8"), "body bytes")

    def test_removed_links_are_recorded_for_the_referee(self) -> None:
        self.write("self/a.txt", "good")
        self.good()
        (self.body / "work").mkdir()
        make_junction(self.body / "work" / "escape", self.outside)
        self.repo.changed_paths()
        removed = snapshot.removed_entries(self.git_dir)
        self.assertEqual([entry.path for entry in removed], ["work/escape"])
        self.assertIn("outside", removed[0].detail)
        self.repo.revert_to_good()
        self.assertEqual(snapshot.removed_entries(self.git_dir), [])


class BaselineTests(_RepoCase):
    """The protected-file hashes and snapshotted sizes kept in state/ at every mark_good."""

    def test_mark_good_records_protected_hashes_and_sizes(self) -> None:
        self.write("OBJECTIVE.md", "objective")
        self.write("seeds/01.md", "seed")
        self.write("memory/journal.md", "# Journal\n")
        self.write("self/x.txt", "12345")
        self.good()
        baseline = snapshot.read_baseline(self.git_dir)
        self.assertIsNotNone(baseline)
        self.assertEqual(sorted(baseline.files), ["OBJECTIVE.md", "memory/journal.md", "seeds/01.md"])
        self.assertEqual(baseline.files, snapshot.protected_digests(self.body))
        self.assertEqual(baseline.sizes["self"], 5)
        self.assertEqual(baseline.sizes["memory"], len("# Journal\n"))


if __name__ == "__main__":
    unittest.main()
