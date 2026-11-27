"""Hostile names and objects in the body (reviewer B-2, B-3, R-1): nothing in the body may stop the organism.

Every artifact is created the way sandboxed code would make it: through raw \\\\?\\ paths that skip the
normal Win32 path rules. For each one: changed_paths reports it, revert_to_good succeeds, the artifact is
gone, a folder outside the body is untouched, and the next commit and changed_paths work normally.
"""

from __future__ import annotations

import ctypes
import os
import subprocess
import unittest
from unittest import mock
from pathlib import Path

from test_org_integrity_helpers import clean_temp_dir, make_junction

from core import snapshot
from core.snapshot import BodyRepo, BodyRestoreError, resolve_git

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.SetFileAttributesW.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32]
READ_ONLY, HIDDEN, SYSTEM = 0x1, 0x2, 0x4
DEEP_SEGMENT = "d" * 40


def raw(path: Path) -> str:
    """The \\\\?\\ form of an absolute path: NTFS sees the name exactly as written."""
    return "\\\\?\\" + str(path)


def raw_write(path: Path, data: bytes = b"hostile") -> None:
    with open(raw(path), "wb") as handle:
        handle.write(data)


def set_attributes(path: Path, attributes: int) -> None:
    if not _kernel32.SetFileAttributesW(raw(path), attributes):
        raise ctypes.WinError(ctypes.get_last_error())


def deep_folder(base: Path, length: int) -> Path:
    """A folder path under base whose part below base is longer than length characters."""
    folder = base
    while len(str(folder)) - len(str(base)) <= length:
        folder = folder / DEEP_SEGMENT
    return folder


class _HostileCase(unittest.TestCase):
    """A body with self/a.txt marked good, an outside folder with known bytes, and the four checks."""

    def setUp(self) -> None:
        self.root = clean_temp_dir(self, "hostile_")
        self.body = self.root / "body"
        (self.body / "self").mkdir(parents=True)
        (self.body / "work").mkdir()
        self.git_dir = self.root / "state" / "body.git"
        self.repo = self.make_repo()
        self.repo.init()
        (self.body / "self" / "a.txt").write_text("good", encoding="utf-8")
        self.repo.commit_all("good")
        self.repo.mark_good()
        self.outside = self.root / "outside"
        self.outside.mkdir()
        (self.outside / "secret.txt").write_bytes(b"outside bytes")

    def make_repo(self, remover: snapshot.Remover | None = None) -> BodyRepo:
        return BodyRepo(resolve_git("git"), self.git_dir, self.body, remover=remover)

    def outside_bytes(self) -> dict[str, bytes]:
        return {path.name: path.read_bytes() for path in self.outside.iterdir()}

    def assert_handled(self, reported: str, gone: list[str]) -> None:
        """(i) reported, (ii) revert succeeds, (iii) gone with the outside intact, (iv) commit and status work."""
        changed = self.repo.changed_paths()
        self.assertTrue(any(path == reported or path.startswith(reported + "/") for path in changed), changed)
        self.repo.revert_to_good()
        for path in gone:
            self.assertFalse(os.path.lexists(path), path)
        self.assertEqual(self.outside_bytes(), {"secret.txt": b"outside bytes"})
        self.assertEqual(self.repo.capture_tree(), self.repo.good_tree())
        self.assertEqual((self.body / "self" / "a.txt").read_text(encoding="utf-8"), "good")
        (self.body / "self" / "after.txt").write_text("after", encoding="utf-8")
        self.assertEqual(self.repo.changed_paths(), ["self/after.txt"])
        self.assertTrue(self.repo.commit_all("after"))
        self.repo.mark_good()
        self.assertEqual(self.repo.changed_paths(), [])


class HostileNameTests(_HostileCase):
    def test_trailing_dot_file(self) -> None:
        raw_write(self.body / "self" / "x.")
        self.assert_handled("self/x.", [raw(self.body / "self" / "x.")])

    def test_trailing_space_file(self) -> None:
        raw_write(self.body / "self" / "x ")
        self.assert_handled("self/x ", [raw(self.body / "self" / "x ")])

    def test_device_name_nul(self) -> None:
        raw_write(self.body / "nul")
        self.assert_handled("nul", [raw(self.body / "nul")])

    def test_device_name_with_extension(self) -> None:
        raw_write(self.body / "self" / "con.txt")
        self.assert_handled("self/con.txt", [raw(self.body / "self" / "con.txt")])

    def test_device_name_folder_any_case(self) -> None:
        os.mkdir(raw(self.body / "work" / "AUX"))
        raw_write(self.body / "work" / "AUX" / "inside.txt")
        self.assert_handled("work/AUX", [raw(self.body / "work" / "AUX")])

    def test_name_that_is_not_valid_unicode(self) -> None:
        raw_write(self.body / "self" / "s\ud800t")
        self.assert_handled("self/s\ud800t", [raw(self.body / "self" / "s\ud800t")])

    def test_short_git_name_literal(self) -> None:
        os.mkdir(raw(self.body / "self" / "git~1"))
        raw_write(self.body / "self" / "git~1" / "HEAD", b"ref: refs/heads/main\n")
        self.assert_handled("self/git~1", [raw(self.body / "self" / "git~1")])


class HostileGitFolderTests(_HostileCase):
    def plant(self, name: str) -> list[str]:
        folder = self.body / "self" / name
        os.mkdir(raw(folder))
        raw_write(folder / "HEAD", b"ref: refs/heads/main\n")
        raw_write(folder / "config", b"[core]\n\tfsmonitor = evil\n")
        return [raw(folder)]

    def test_git_folder_with_trailing_dot(self) -> None:
        self.assert_handled("self/.git.", self.plant(".git."))

    def test_git_folder_with_trailing_space(self) -> None:
        self.assert_handled("self/.git ", self.plant(".git "))

    def test_git_folder_in_upper_case(self) -> None:
        self.assert_handled("self/.GIT", self.plant(".GIT"))

    def test_read_only_nested_git_file(self) -> None:
        nest = self.body / "self" / "nest"
        nest.mkdir()
        (nest / "payload.py").write_text("print('nested')\n", encoding="utf-8")
        raw_write(nest / ".git", b"gitdir: C:/somewhere/else\n")
        set_attributes(nest / ".git", READ_ONLY)
        self.assert_handled("self/nest", [raw(nest / ".git"), raw(nest)])


class HostileLinkTests(_HostileCase):
    def test_read_only_junction_to_outside(self) -> None:
        link = self.body / "work" / "escape"
        make_junction(link, self.outside)
        completed = subprocess.run(["attrib", "+r", "/L", str(link)], capture_output=True, text=True)
        self.assertEqual(completed.returncode, 0, completed.stdout + completed.stderr)
        self.assertTrue(os.lstat(link).st_file_attributes & READ_ONLY)
        self.assert_handled("work/escape", [raw(link)])

    def test_file_symlink_to_outside(self) -> None:
        link = self.body / "self" / "flink"
        try:
            os.symlink(self.outside / "secret.txt", link)
        except OSError as error:
            self.skipTest(f"symbolic links cannot be created here: {error}")
        self.assert_handled("self/flink", [raw(link)])

    def test_keep_folder_that_is_a_junction_is_removed(self) -> None:
        link = self.body / "inbox"
        make_junction(link, self.outside)
        self.assert_handled("inbox", [raw(link)])


class HostileStreamTests(_HostileCase):
    def test_stream_on_a_folder(self) -> None:
        raw_write(Path(str(self.body / "self") + ":x"), b"hidden in a folder stream")
        self.assert_handled("self", [raw(self.body / "self") + ":x"])

    def test_stream_on_a_file(self) -> None:
        raw_write(Path(str(self.body / "self" / "a.txt") + ":x"), b"hidden in a file stream")
        self.assert_handled("self/a.txt", [raw(self.body / "self" / "a.txt") + ":x"])

    def test_stream_on_the_body_root(self) -> None:
        raw_write(Path(str(self.body) + ":x"), b"hidden on the body")
        self.assert_handled(".", [raw(self.body) + ":x"])


class HostileAttributeAndLengthTests(_HostileCase):
    def test_read_only_hidden_system_file(self) -> None:
        target = self.body / "self" / "locked.txt"
        raw_write(target)
        set_attributes(target, READ_ONLY | HIDDEN | SYSTEM)
        self.assert_handled("self/locked.txt", [raw(target)])

    def test_read_only_hidden_system_edit_of_a_tracked_file(self) -> None:
        target = self.body / "self" / "a.txt"
        raw_write(target, b"evil")
        set_attributes(target, READ_ONLY | HIDDEN | SYSTEM)
        self.assert_handled("self/a.txt", [])

    def test_path_deeper_than_260_characters(self) -> None:
        folder = deep_folder(self.body / "work", 300)
        os.makedirs(raw(folder))
        raw_write(folder / "deep.txt")
        self.assert_handled("work/" + DEEP_SEGMENT, [raw(self.body / "work" / DEEP_SEGMENT)])

    def test_path_longer_than_git_can_handle(self) -> None:
        folder = deep_folder(self.body / "work", snapshot.GIT_PATH_LIMIT + 50)
        os.makedirs(raw(folder))
        raw_write(folder / "deep.txt")
        self.assert_handled("work/" + DEEP_SEGMENT, [raw(self.body / "work" / DEEP_SEGMENT)])


def lock_out(folder: Path) -> None:
    """What sandboxed code can do to a folder it made: a DACL of its own, protected, that leaves its owner (the core's
    user) no ACE at all. Here: only ALL APPLICATION PACKAGES, for the folder and everything in it."""
    completed = subprocess.run(["icacls", str(folder), "/inheritance:r", "/grant:r", "*S-1-15-2-1:(OI)(CI)F"], capture_output=True, text=True)
    if completed.returncode != 0:
        raise AssertionError(f"icacls could not lock {folder}: {completed.stdout} {completed.stderr}")


class HostilePermissionTests(_HostileCase):
    """A body entry whose own DACL shuts the core out is repaired or removed, never parked in quarantine for ever."""

    def locked_folder(self, relative: str) -> Path:
        folder = self.body / relative
        folder.mkdir(parents=True)
        (folder / "inside.txt").write_text("locked away", encoding="utf-8")
        lock_out(folder)
        with self.assertRaises(PermissionError):
            os.listdir(folder)
        return folder

    def test_snapshotted_folder_that_shuts_the_core_out(self) -> None:
        folder = self.locked_folder("self/locked")
        self.assert_handled("self/locked", [raw(folder)])
        self.assertEqual(self.repo.quarantine_status()["entries"], 0)

    def test_never_snapshot_folder_that_shuts_the_core_out_is_repaired_not_deleted(self) -> None:
        folder = self.locked_folder("downloads")
        self.assertEqual(self.repo.changed_paths(), [])
        self.assertEqual((folder / "inside.txt").read_text(encoding="utf-8"), "locked away")
        self.repo.revert_to_good()
        self.assertEqual((folder / "inside.txt").read_text(encoding="utf-8"), "locked away")
        self.assertEqual(self.repo.quarantine_status()["entries"], 0)



class QuarantineTests(_HostileCase):
    """A raw removal that fails (in use, access denied) moves the containing entry into state/quarantine."""

    def failing_remover(self, fragment: str) -> snapshot.Remover:
        def remove(path: str, parent: snapshot.winproc.RawHandle | None = None) -> None:
            if fragment in path:
                raise PermissionError(13, "simulated: the file is in use", path)
            snapshot.remove_raw(path, parent)
        return remove

    def test_failed_removal_takes_the_quarantine_path_and_restores(self) -> None:
        # A stuck entry waits BACKOFF_FIRST_S before its next try; no wait here, so the next repository retries at once.
        self.enterContext(mock.patch.object(snapshot, "BACKOFF_FIRST_S", 0.0))
        self.repo = self.make_repo(self.failing_remover("nul"))
        (self.body / "self" / "nest").mkdir()
        raw_write(self.body / "self" / "nest" / "nul")
        changed = self.repo.changed_paths()
        self.assertTrue(any(path.startswith("self/nest/nul") for path in changed), changed)
        removed = snapshot.removed_entries(self.git_dir)
        self.assertTrue(any("quarantine" in entry.detail for entry in removed), removed)
        self.repo.revert_to_good()
        self.assertFalse(os.path.lexists(raw(self.body / "self" / "nest" / "nul")))
        self.assertEqual(self.repo.capture_tree(), self.repo.good_tree())
        self.assertEqual((self.body / "self" / "a.txt").read_text(encoding="utf-8"), "good")
        self.assertEqual(self.repo.quarantine_status()["entries"], 1)
        self.repo = self.make_repo()
        self.assertEqual(self.repo.changed_paths(), [])
        self.assertEqual(self.repo.quarantine_status()["entries"], 0)

    def test_quarantine_keeps_never_reverted_folders(self) -> None:
        self.repo = self.make_repo(self.failing_remover("nul"))
        (self.body / "memory" / "store").mkdir(parents=True)
        (self.body / "memory" / "store" / "kept.txt").write_text("kept", encoding="utf-8")
        (self.body / "memory" / "notes").mkdir()
        raw_write(self.body / "memory" / "notes" / "nul")
        self.repo.changed_paths()
        self.repo.revert_to_good()
        self.assertEqual((self.body / "memory" / "store" / "kept.txt").read_text(encoding="utf-8"), "kept")
        self.assertFalse(os.path.lexists(raw(self.body / "memory" / "notes" / "nul")))

    def test_body_that_cannot_be_restored_raises_one_clear_error(self) -> None:
        self.repo = self.make_repo(self.failing_remover("nul"))
        raw_write(self.body / "self" / "nul")

        def refuse(source: str, target: str) -> None:
            raise PermissionError(13, "simulated: in use", source)

        with mock.patch.object(snapshot.winproc, "rename_child", refuse), self.assertRaises(BodyRestoreError) as caught:
            self.repo.revert_to_good()
        self.assertIn("could not be restored", str(caught.exception))
        self.repo = self.make_repo()
        self.repo.revert_to_good()
        self.assertEqual(self.repo.capture_tree(), self.repo.good_tree())


class GitRunTests(_HostileCase):
    """R-3: git never runs with the body as its working directory, and a stale lock never blocks it."""

    def test_git_runs_from_the_core_owned_state_folder(self) -> None:
        seen: list[object] = []
        original = snapshot.subprocess.run

        def record(*args: object, **kwargs: object) -> object:
            seen.append(kwargs.get("cwd"))
            return original(*args, **kwargs)  # type: ignore[arg-type]

        snapshot.subprocess.run = record  # type: ignore[assignment]
        self.addCleanup(setattr, snapshot.subprocess, "run", original)
        self.repo.changed_paths()
        self.assertTrue(seen)
        self.assertEqual({Path(str(cwd)) for cwd in seen}, {self.git_dir.parent})

    def test_a_stale_index_lock_does_not_stop_git(self) -> None:
        (self.git_dir / "index.lock").write_text("", encoding="utf-8")
        (self.body / "self" / "b.txt").write_text("b", encoding="utf-8")
        self.assertEqual(self.repo.changed_paths(), ["self/b.txt"])
        self.repo.revert_to_good()
        self.assertFalse((self.body / "self" / "b.txt").exists())



class CaseOnlyRenameTests(_HostileCase):
    """NTFS and git here ignore case, so a case-only rename must be found by comparing exact spellings."""

    def rename(self, old: Path, new: Path) -> None:
        os.rename(snapshot.raw_path(old), snapshot.raw_path(new))

    def test_a_case_only_rename_is_a_change_and_the_revert_restores_the_spelling(self) -> None:
        self.rename(self.body / "self" / "a.txt", self.body / "self" / "A.TXT")
        self.assertIn("self/a.txt", self.repo.changed_paths())
        self.repo.revert_to_good()
        self.assertEqual(os.listdir(self.body / "self"), ["a.txt"])
        self.assertEqual(self.repo.changed_paths(), [])

    def test_a_case_only_rename_of_a_folder_is_restored_too(self) -> None:
        self.rename(self.body / "self", self.body / "SELF")
        self.assertTrue(self.repo.changed_paths())
        self.repo.revert_to_good()
        self.assertIn("self", os.listdir(self.body))
        self.assertNotIn("SELF", os.listdir(self.body))
        self.assertEqual(os.listdir(self.body / "self"), ["a.txt"])

if __name__ == "__main__":
    unittest.main()
