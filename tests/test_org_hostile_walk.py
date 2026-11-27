"""Third review of the body walk: pinned deletes, caps and beats, permissions, streams, plain folders, the quarantine.

Everything here runs without the membrane; the same properties through the real sandbox are in test_sandbox_hostile.py.
"""

from __future__ import annotations

import ctypes
import json
import os
import subprocess
import unittest
from unittest import mock
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path

from test_org_hostile_names import _HostileCase, lock_out, raw, raw_write
from test_org_integrity_helpers import clean_temp_dir, make_junction

from core import snapshot, winproc
from core.snapshot import BodyRepo, BodyRestoreError, resolve_git

_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
_kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
# The owner keeps only SYNCHRONIZE: no implicit READ_CONTROL or WRITE_DAC, so the core cannot repair it.
OWNER_RIGHTS_LOCKOUT = "D:P(A;;0x100000;;;OW)"


class _SecurityAttributes(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]


def create_file_with_sddl(path: Path, sddl: str, data: bytes = b"locked") -> None:
    """A new file whose own security descriptor is sddl, written before the descriptor can bite."""
    descriptor = ctypes.c_void_p()
    if not _advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(sddl, 1, ctypes.byref(descriptor), None):
        raise ctypes.WinError(ctypes.get_last_error())
    attributes = _SecurityAttributes(ctypes.sizeof(_SecurityAttributes), descriptor, False)
    handle = _kernel32.CreateFileW(raw(path), 0x40000000, 0, ctypes.byref(attributes), 1, 0x80, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    written = wintypes.DWORD()
    _kernel32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_char_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
    _kernel32.WriteFile(handle, data, len(data), ctypes.byref(written), None)
    _kernel32.CloseHandle(handle)


def icacls(path: Path, *arguments: str) -> str:
    completed = subprocess.run(["icacls", str(path), *arguments], capture_output=True, text=True)
    if completed.returncode != 0:
        raise AssertionError(f"icacls {path} {arguments} failed: {completed.stdout} {completed.stderr}")
    return completed.stdout


class _Counter:
    """A beat that counts its calls."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(self) -> None:
        self.calls += 1


class RemoveRawTests(unittest.TestCase):
    """Item 6: DELETE alone is asked for, so the parent's delete-child right is enough."""

    def test_a_file_whose_own_permissions_shut_the_core_out_is_still_deleted(self) -> None:
        folder = clean_temp_dir(self, "remove_")
        target = folder / "locked.bin"
        create_file_with_sddl(target, OWNER_RIGHTS_LOCKOUT)
        with self.assertRaises(PermissionError):
            target.read_bytes()
        with self.assertRaises(OSError):
            winproc.reclaim(raw(target))
        winproc.remove_raw(raw(target))
        self.assertFalse(os.path.lexists(target))


class PinnedDeleteTests(unittest.TestCase):
    """Item 3: a folder swapped for a junction while its tree is deleted never sends a delete through the junction."""

    def test_a_swap_during_delete_tree_cannot_redirect_a_delete(self) -> None:
        root = clean_temp_dir(self, "pinned_")
        victim, moved, outside = root / "victim", root / "moved", root / "outside"
        victim.mkdir()
        outside.mkdir()
        for name in ("a.txt", "b.txt", "c.txt"):
            (victim / name).write_text("body", encoding="utf-8")
            (outside / name).write_text("outside", encoding="utf-8")
        swapped: list[bool] = []

        def swapping_remover(path: str, parent: winproc.RawHandle | None = None) -> None:
            if not swapped:
                swapped.append(True)
                os.rename(victim, moved)
                make_junction(victim, outside)
            winproc.remove_raw(path, parent)

        winproc.delete_tree(raw(victim), remover=swapping_remover)
        self.assertEqual(sorted(path.name for path in outside.iterdir()), ["a.txt", "b.txt", "c.txt"])
        self.assertEqual({path.read_text(encoding="utf-8") for path in outside.iterdir()}, {"outside"})
        self.assertFalse(os.path.lexists(victim))
        self.assertEqual(list(moved.iterdir()), [])


class EntryCapTests(_HostileCase):
    """Item 5: a top-level entry with more entries than the cap is not walked; it goes to quarantine whole."""

    def make_repo(self, remover: Callable[..., None] | None = None, **options: object) -> BodyRepo:
        return BodyRepo(resolve_git("git"), self.git_dir, self.body, remover=remover, entry_cap=50, **options)

    def test_a_new_unit_over_the_cap_is_quarantined_and_reported(self) -> None:
        for index in range(120):
            (self.body / "work" / f"empty_{index}").mkdir()
        changed = self.repo.changed_paths()
        self.assertIn("work", changed)
        details = [entry.detail for entry in snapshot.removed_entries(self.git_dir) if entry.path == "work"]
        self.assertTrue(details and "too many entries" in details[0], details)
        self.assertFalse(os.path.lexists(self.body / "work"))
        self.repo.revert_to_good()
        self.assertEqual(self.repo.capture_tree(), self.repo.good_tree())

    def test_a_tracked_unit_over_the_cap_is_restored_from_git(self) -> None:
        for index in range(120):
            (self.body / "self" / f"empty_{index}").mkdir()
        self.assertIn("self", self.repo.changed_paths())
        self.repo.revert_to_good()
        self.assertEqual(sorted(path.name for path in (self.body / "self").iterdir()), ["a.txt"])
        self.assertEqual((self.body / "self" / "a.txt").read_text(encoding="utf-8"), "good")
        self.repo.changed_paths()
        self.assertEqual(self.repo.quarantine_status()["entries"], 0)


class BeatTests(_HostileCase):
    """Item 5: the supervisor's beat comes at least every 1000 entries, in the walk, in deletes and around git."""

    def test_the_walk_beats_every_thousand_entries(self) -> None:
        for index in range(3500):
            (self.body / "work" / f"f{index}.txt").write_bytes(b"")
        beat = _Counter()
        repo = BodyRepo(resolve_git("git"), self.git_dir, self.body, beat=beat)
        git_only = _Counter()
        BodyRepo(resolve_git("git"), self.git_dir, self.body, beat=git_only).good_tree()
        repo.changed_paths()
        self.assertGreaterEqual(beat.calls, 3 + git_only.calls)

    def test_a_rejected_tree_is_deleted_with_beats(self) -> None:
        nest = self.body / "work" / ".GIT"
        os.mkdir(raw(nest))
        for index in range(2500):
            raw_write(nest / f"object_{index}", b"")
        beat = _Counter()
        BodyRepo(resolve_git("git"), self.git_dir, self.body, beat=beat).changed_paths()
        self.assertFalse(os.path.lexists(raw(nest)))
        self.assertGreaterEqual(beat.calls, 4)

    def test_git_calls_beat(self) -> None:
        beat = _Counter()
        BodyRepo(resolve_git("git"), self.git_dir, self.body, beat=beat).good_tree()
        self.assertGreaterEqual(beat.calls, 1)

    def test_a_raising_beat_never_stops_the_core(self) -> None:
        def broken() -> None:
            raise RuntimeError("the heartbeat file is gone")

        (self.body / "self" / "b.txt").write_text("b", encoding="utf-8")
        self.assertEqual(BodyRepo(resolve_git("git"), self.git_dir, self.body, beat=broken).changed_paths(), ["self/b.txt"])


class _Generation:
    """Stands in for Sandbox.body_epoch: the test bumps it where a sandboxed run would happen."""

    def __init__(self) -> None:
        self.value = 0

    def __call__(self) -> int:
        return self.value

    def bump(self) -> None:
        self.value += 1


class WalkCountTests(_HostileCase):
    """Item 5: with a validity token, one walk per phase of a wake instead of one per repository call."""

    def setUp(self) -> None:
        super().setUp()
        self.walks = 0
        original = snapshot._Walk.run

        def counted(walk: snapshot._Walk) -> snapshot._Walk:
            self.walks += 1
            return original(walk)

        snapshot._Walk.run = counted  # type: ignore[method-assign]
        self.addCleanup(setattr, snapshot._Walk, "run", original)

    def replay_wake(self, repo: BodyRepo, generation: _Generation) -> None:
        """The repository calls of core/wake.py for a kept wake, with sandboxed runs where the wake has them."""
        repo.changed_paths()                         # prepare: leftovers
        generation.bump()                            # health and score run in judge mode
        repo.changed_paths()                         # prepare: discard check writes
        (self.body / "self" / "work.txt").write_text("work", encoding="utf-8")
        generation.bump()                            # the model's own runs
        repo.changed_paths()                         # judge: what changed
        judged = repo.capture_tree()
        generation.bump()                            # health and checks on the changed body
        repo.changed_paths()                         # judging problems
        self.assertEqual(repo.tree_changes(judged, repo.capture_tree()), [])
        repo.capture_tree()                          # late verdict
        (self.body / "memory").mkdir(exist_ok=True)
        (self.body / "memory" / "journal.md").write_text("journal", encoding="utf-8")
        repo.capture_tree()                          # commit: re-check
        repo.commit_all("wake")
        repo.mark_good()

    def test_a_normal_wake_walks_at_most_four_times(self) -> None:
        generation = _Generation()
        repo = BodyRepo(resolve_git("git"), self.git_dir, self.body, generation=generation)
        self.replay_wake(repo, generation)
        self.assertLessEqual(self.walks, 4)
        self.assertEqual(repo.changed_paths(), [])

    def test_without_a_token_every_call_walks(self) -> None:
        self.replay_wake(self.repo, _Generation())
        self.assertGreaterEqual(self.walks, 9)

    def test_a_sandboxed_run_invalidates_the_walk(self) -> None:
        generation = _Generation()
        repo = BodyRepo(resolve_git("git"), self.git_dir, self.body, generation=generation)
        repo.changed_paths()
        outside = clean_temp_dir(self, "outside_")
        make_junction(self.body / "work" / "escape", outside)
        generation.bump()
        self.assertIn("work/escape", repo.changed_paths())
        self.assertFalse(os.path.lexists(self.body / "work" / "escape"))

    def test_invalidate_walk_forces_the_next_walk(self) -> None:
        generation = _Generation()
        repo = BodyRepo(resolve_git("git"), self.git_dir, self.body, generation=generation)
        repo.changed_paths()
        os.mkdir(raw(self.body / "work" / ".git"))
        repo.invalidate_walk()
        self.assertIn("work/.git", repo.changed_paths())

    def test_a_run_in_flight_never_validates(self) -> None:
        repo = BodyRepo(resolve_git("git"), self.git_dir, self.body, generation=lambda: None)
        repo.changed_paths()
        repo.changed_paths()
        self.assertEqual(self.walks, 2)


class StreamSweepTests(_HostileCase):
    """Item 8: named streams in the never-snapshot folders are removed and counted."""

    def test_streams_are_removed_and_counted(self) -> None:
        downloads = self.body / "downloads"
        (downloads / "sub").mkdir(parents=True)
        (downloads / "a.txt").write_text("content", encoding="utf-8")
        raw_write(Path(str(downloads / "a.txt") + ":hidden"), b"x" * 1000)
        raw_write(Path(str(downloads / "sub") + ":folder"), b"y" * 300)
        raw_write(Path(str(downloads) + ":root"), b"z" * 20)
        self.assertEqual(self.repo.sweep_streams("downloads"), 1320)
        self.assertEqual(winproc.stream_sizes_at(raw(downloads / "a.txt")), [("::$DATA", 7)])
        self.assertEqual((downloads / "a.txt").read_text(encoding="utf-8"), "content")
        self.assertEqual(self.repo.sweep_streams("downloads"), 0)

    def test_a_link_inside_is_never_followed(self) -> None:
        downloads = self.body / "downloads"
        downloads.mkdir()
        raw_write(Path(str(self.outside / "secret.txt") + ":keep"), b"outside stream")
        make_junction(downloads / "escape", self.outside)
        self.assertEqual(self.repo.sweep_streams("downloads"), 0)
        self.assertIn(":keep:$DATA", [name for name, _ in winproc.stream_sizes_at(raw(self.outside / "secret.txt"))])

    def test_only_never_snapshot_folders_are_swept(self) -> None:
        with self.assertRaises(ValueError) as caught:
            self.repo.sweep_streams("self")
        self.assertIn("never-snapshot", str(caught.exception))


class PlainFolderTests(_HostileCase):
    """Item 9: a never-snapshot name taken by something that is not a plain folder."""

    NAMES = ("tmp", "inbox", "outbox", "downloads", "world")

    def test_a_file_in_place_of_each_folder_is_reported_and_replaced(self) -> None:
        for name in self.NAMES:
            with self.subTest(name=name):
                raw_write(self.body / name, b"not a folder")
                self.assertIn(name, self.repo.changed_paths())
                self.repo.revert_to_good()
                raw_write(self.body / name, b"not a folder")
                self.assertEqual(self.repo.ensure_plain_folders([name]), [name])
                self.assertTrue((self.body / name).is_dir())
                self.assertEqual(self.repo.ensure_plain_folders([name]), [])

    def test_a_junction_and_a_locked_folder(self) -> None:
        make_junction(self.body / "inbox", self.outside)
        (self.body / "outbox").mkdir()
        (self.body / "outbox" / "kept.txt").write_text("kept", encoding="utf-8")
        lock_out(self.body / "outbox")
        self.assertEqual(self.repo.ensure_plain_folders(["inbox", "outbox", "world"]), ["inbox"])
        self.assertFalse(os.path.isjunction(self.body / "inbox"))
        self.assertEqual((self.body / "outbox" / "kept.txt").read_text(encoding="utf-8"), "kept")
        self.assertTrue((self.body / "world").is_dir())
        self.assertEqual(self.outside_bytes(), {"secret.txt": b"outside bytes"})

    def test_a_name_below_the_body_root_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            self.repo.ensure_plain_folders(["memory/store"])


class RemovedRecordTests(_HostileCase):
    """Item 10: removals are appended, and summarised as one reason."""

    def test_records_are_appended_and_summarised(self) -> None:
        for index in range(7):
            raw_write(self.body / "self" / f"bad{index}.")
        self.repo.changed_paths()
        raw_write(self.body / "self" / "later.")
        self.repo.invalidate_walk()
        self.repo.changed_paths()
        lines = (self.git_dir / snapshot.REMOVED_FILE).read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 8)
        self.assertTrue(all(json.loads(line)["path"].startswith("self/") for line in lines))
        summary = snapshot.removed_summary(self.git_dir)
        self.assertIsNotNone(summary)
        self.assertIn("8 entries", summary)
        self.assertIn("self/bad0.", summary)
        self.assertNotIn("self/later.", summary)
        self.repo.revert_to_good()
        self.assertIsNone(snapshot.removed_summary(self.git_dir))


class MemoryStoreTests(_HostileCase):
    """Item 10: when memory itself has to go to quarantine, memory/store is kept."""

    def test_memory_store_survives_memory_being_quarantined(self) -> None:
        (self.body / "memory" / "store").mkdir(parents=True)
        (self.body / "memory" / "store" / "kept.txt").write_text("kept", encoding="utf-8")
        (self.body / "memory" / "journal.md").write_text("journal", encoding="utf-8")
        self.repo.commit_all("memory")
        self.repo.mark_good()
        raw_write(Path(str(self.body / "memory") + ":x"), b"hidden")

        def refuse_memory_stream(path: str, parent: winproc.RawHandle | None = None) -> None:
            if path.endswith("memory:x:$DATA"):
                raise PermissionError(13, "simulated: in use", path)
            snapshot.remove_raw(path, parent)

        repo = self.make_repo(refuse_memory_stream)
        self.assertIn("memory", repo.changed_paths())
        repo.revert_to_good()
        self.assertEqual((self.body / "memory" / "store" / "kept.txt").read_text(encoding="utf-8"), "kept")
        self.assertEqual((self.body / "memory" / "journal.md").read_text(encoding="utf-8"), "journal")
        self.assertEqual(winproc.stream_sizes_at(raw(self.body / "memory")), [])


class ParkedRestoreTests(_HostileCase):
    """A parked memory/store goes back only through pinned plain folders: a link at memory never redirects it."""

    def setUp(self) -> None:
        super().setUp()
        self.parked = self.root / "state" / snapshot.PARKED_FOLDER / "memory__store"
        self.parked.mkdir(parents=True)
        (self.parked / "kept.txt").write_text("kept", encoding="utf-8")
        self.canary = self.root / "canary"
        self.canary.mkdir()
        make_junction(self.body / "memory", self.canary)

    def assert_canary_untouched(self) -> None:
        self.assertEqual(list(self.canary.iterdir()), [])
        inside = self.body / "memory" / "store" / "kept.txt"
        back = not os.path.isjunction(self.body / "memory") and inside.is_file()
        self.assertTrue(back or (self.parked / "kept.txt").is_file(), "the store is back inside the real body or still parked")

    def test_a_junction_at_memory_is_never_followed_by_the_restore_itself(self) -> None:
        left = snapshot._Parking(self.parked.parent).restore(self.body)
        self.assertEqual([item["name"] for item in left], ["memory/store"])
        self.assertIn("link", left[0]["reason"])
        self.assert_canary_untouched()
        self.assertTrue((self.parked / "kept.txt").is_file())

    def test_a_repository_operation_walks_first_then_restores_into_the_real_body(self) -> None:
        self.repo.changed_paths()
        self.assert_canary_untouched()
        self.assertFalse(os.path.isjunction(self.body / "memory"))
        self.assertEqual((self.body / "memory" / "store" / "kept.txt").read_text(encoding="utf-8"), "kept")

    def test_a_revert_reports_what_stayed_parked(self) -> None:
        with mock.patch.object(snapshot._Parking, "_move_back", return_value="simulated: still held"):
            left = self.repo.revert_to_good()
        self.assertEqual(left, [{"name": "memory/store", "reason": "simulated: still held"}])
        self.assert_canary_untouched()


class CaseSensitiveTests(_HostileCase):
    """Item 10: a folder flagged case-sensitive has the flag cleared, or is removed when two names collide.

    Setting the flag needs a privilege the core and the sandbox lack on this PC, so the flag is simulated."""

    def flag(self, name: str, clearable: bool) -> list[str]:
        cleared: list[str] = []

        def sensitive(folder: winproc.RawHandle) -> bool:
            return folder.raw.endswith("\\" + name) and name not in cleared

        def clear(path: str, parent: winproc.RawHandle) -> None:
            if not clearable:
                raise OSError(0, "simulated: names differ only in case", path, 87)
            cleared.append(name)

        for attribute, replacement in (("is_case_sensitive", sensitive), ("clear_case_sensitive", clear)):
            original = getattr(snapshot.winproc, attribute)
            setattr(snapshot.winproc, attribute, replacement)
            self.addCleanup(setattr, snapshot.winproc, attribute, original)
        return cleared

    def test_the_flag_is_cleared_when_it_can_be(self) -> None:
        (self.body / "work" / "cased").mkdir()
        cleared = self.flag("cased", clearable=True)
        self.assertEqual(self.repo.changed_paths(), [])
        self.assertEqual(cleared, ["cased"])
        self.assertTrue((self.body / "work" / "cased").is_dir())

    def test_a_folder_whose_flag_cannot_be_cleared_is_removed(self) -> None:
        (self.body / "work" / "cased").mkdir()
        (self.body / "work" / "cased" / "A.txt").write_text("a", encoding="utf-8")
        self.flag("cased", clearable=False)
        self.assertIn("work/cased", self.repo.changed_paths())
        self.assertFalse((self.body / "work" / "cased").exists())


class PermissionResetTests(_HostileCase):
    """Item 7 without the membrane: explicit entries are reset and hard links become private copies."""

    def test_an_explicit_entry_is_reset_to_inherited_only(self) -> None:
        target = self.body / "self" / "a.txt"
        icacls(target, "/grant", "*S-1-15-2-1:F")
        self.assertIn("APPLICATION PACKAGE AUTHORITY", icacls(target))
        self.assertEqual(self.repo.changed_paths(), [])
        listing = icacls(target)
        self.assertNotIn("ALL APPLICATION PACKAGES:(F)", listing)
        self.assertTrue(all("(I)" in line for line in listing.splitlines()[:-2] if line.strip()), listing)

    def test_a_protected_folder_is_reset(self) -> None:
        folder = self.body / "work" / "guarded"
        folder.mkdir()
        icacls(folder, "/inheritance:d")
        self.repo.changed_paths()
        self.assertTrue(all("(I)" in line for line in icacls(folder).splitlines()[:-2] if line.strip()))

    def test_a_hard_link_becomes_a_private_copy(self) -> None:
        (self.body / "tmp").mkdir()
        shared = self.body / "tmp" / "shared.txt"
        shared.write_text("shared", encoding="utf-8")
        os.link(shared, self.body / "self" / "linked.txt")
        self.assertEqual(self.repo.changed_paths(), ["self/linked.txt"])
        self.assertEqual(os.stat(self.body / "self" / "linked.txt").st_nlink, 1)
        self.assertEqual(os.stat(shared).st_nlink, 1)
        self.assertEqual((self.body / "self" / "linked.txt").read_text(encoding="utf-8"), "shared")
        (self.body / "self" / "linked.txt").write_text("changed", encoding="utf-8")
        self.assertEqual(shared.read_text(encoding="utf-8"), "shared")

    def test_an_ordinary_body_is_never_rewritten(self) -> None:
        for index in range(20):
            (self.body / "work" / f"plain{index}.txt").write_text("plain", encoding="utf-8")
        calls: list[str] = []
        original = snapshot.winproc.reclaim

        def recording(raw_path: str, parent: winproc.RawHandle | None = None) -> None:
            calls.append(raw_path)
            original(raw_path, parent)

        self.enterContext(mock.patch.object(snapshot.winproc, "reclaim", recording))
        self.repo.changed_paths()
        self.repo.invalidate_walk()
        self.repo.changed_paths()
        self.assertEqual(calls, [])


class QuarantineLedgerTests(_HostileCase):
    """Item 4 without the membrane: a stuck entry is retried with backoff, counted, and limited."""

    def make_repo(self, remover: Callable[..., None] | None = None, **options: object) -> BodyRepo:
        return BodyRepo(resolve_git("git"), self.git_dir, self.body, remover=remover, **options)

    def stuck_repo(self, **options: object) -> tuple[BodyRepo, list[str]]:
        attempts: list[str] = []

        def refuse(path: str, parent: winproc.RawHandle | None = None) -> None:
            if path.endswith("\\nul"):
                attempts.append(path)
                raise PermissionError(13, "simulated: in use", path)
            snapshot.remove_raw(path, parent)

        (self.body / "self" / "nest").mkdir()
        raw_write(self.body / "self" / "nest" / "nul", b"12345")
        return self.make_repo(refuse, **options), attempts

    def test_a_stuck_entry_is_counted_and_not_retried_every_time(self) -> None:
        repo, attempts = self.stuck_repo()
        repo.changed_paths()
        repo.revert_to_good()
        repo.invalidate_walk()
        repo.changed_paths()
        tried = len(attempts)
        for _ in range(3):
            repo.invalidate_walk()
            repo.changed_paths()
        self.assertEqual(len(attempts), tried)
        status = repo.quarantine_status()
        self.assertEqual((status["entries"], status["stuck"]), (1, 1))
        self.assertGreaterEqual(status["bytes"], 5)
        self.assertIsInstance(status["oldest"], str)
        self.assertFalse(repo.over_quarantine_limit())

    def test_the_limit_and_the_owner_command(self) -> None:
        repo, _ = self.stuck_repo(quarantine_limit_entries=0)
        repo.changed_paths()
        repo.revert_to_good()
        repo.invalidate_walk()
        repo.changed_paths()
        self.assertTrue(repo.over_quarantine_limit())
        command = repo.owner_cleanup_command()
        folder = str(self.git_dir.parent / snapshot.QUARANTINE_FOLDER)
        self.assertIn(f'takeown /f "{folder}" /r /d y', command)
        self.assertIn(f'icacls "{folder}" /reset /t', command)
        self.assertIn(f'rmdir /s /q "{folder}"', command)
        self.assertLess(command.index("takeown"), command.index("icacls"))
        self.assertLess(command.index("icacls"), command.index("rmdir"))
        self.assertFalse(hasattr(repo, "quarantine_count"))

    def test_the_byte_limit(self) -> None:
        repo, _ = self.stuck_repo(quarantine_limit_bytes=4)
        repo.changed_paths()
        repo.revert_to_good()
        repo.invalidate_walk()
        repo.changed_paths()
        self.assertTrue(repo.over_quarantine_limit())


class RescueHolderTests(_HostileCase):
    """C: a body that cannot even be renamed aside raises one clear error naming the process that holds it."""

    def test_an_open_file_in_the_body_names_its_holder(self) -> None:
        handle = open(self.body / "self" / "a.txt", "rb")
        self.addCleanup(handle.close)
        with self.assertRaises(BodyRestoreError) as caught:
            self.repo.rescue_body()
        message = str(caught.exception)
        self.assertIn(str(os.getpid()), message)
        self.assertIn("python", message.lower())
        self.assertTrue((self.body / "self" / "a.txt").is_file())


if __name__ == "__main__":
    unittest.main()
