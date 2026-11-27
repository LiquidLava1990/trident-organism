"""Third review through the real membrane: quiesce, the judge's tmp grant, lockouts, judge writes, the rescue.

Its own throwaway project (the _Fixture of test_sandbox), provisioned once for the module and released after.
Folders locked by sandboxed code can be deleted only by sandboxed code (or an administrator), so cleanup moves
them back into body/tmp and lets the sandbox delete them.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import subprocess
import threading
import time
import unittest
from pathlib import Path

from test_org_integrity_helpers import make_junction, remove_tree
from test_sandbox import _Fixture

from core import sandbox as sandbox_module
from core import snapshot, winproc
from core.errors import SandboxError
from core.sandbox import FENCED, JUDGE, SEALED, SandboxResult
from core.snapshot import BodyRepo, resolve_git

FIXTURE = _Fixture()
# Sandboxed code passes two access checks, one for its user and groups and one for its container, so an entry it can
# use must grant both: OW (OWNER RIGHTS, its owner, the core's user) and AC (every container).
OPEN_SDDL = "D:P(A;OICI;FA;;;AC)(A;OICI;FA;;;OW)"
# The lockout: an OWNER RIGHTS entry granting only SYNCHRONIZE takes away the owner's implicit right to change the DACL,
# so the core can neither list, nor repair, nor (while it holds anything) delete the folder.
LOCKOUT_SDDL = "D:P(A;;0x100000;;;OW)"
PERMISSIVE_SDDL = "D:(A;;FA;;;AC)(A;;FA;;;OW)"
LOCKED_CONTENT = "inside.txt"


def setUpModule() -> None:
    FIXTURE.create()
    FIXTURE.sandbox.provision()


def tearDownModule() -> None:
    release_everything(FIXTURE.base)
    FIXTURE.destroy()


def grant_core(folder: Path) -> None:
    """Give the core's user full control on folder and every folder it can still list, so it may delete what they hold
    (a file whose own DACL shuts its owner out can still go through its folder's delete-child right)."""
    if os.path.lexists(folder):
        subprocess.run(["icacls", str(folder), "/grant", f"*{winproc.current_user_sid()}:(OI)(CI)F", "/t", "/c", "/q"],
                       capture_output=True, text=True)


def release_everything(folder: Path) -> None:
    grant_core(folder)
    for locked in locked_paths(folder):
        release_locked(locked)


def locked_paths(folder: Path) -> list[Path]:
    """Every folder named 'locked' below folder (by raw listing, never entering one that cannot be listed)."""
    found, stack = [], [folder]
    while stack:
        current = stack.pop()
        try:
            children = list(os.scandir("\\\\?\\" + str(current)))
        except OSError:
            continue
        for child in children:
            path = Path(child.path.removeprefix("\\\\?\\"))
            if child.name == "locked":
                found.append(path)
            elif child.is_dir(follow_symlinks=False):
                stack.append(path)
    return found


def run_source(source: str, *args: str, judge: bool = False, mode: str = FENCED, timeout_s: float = 120) -> SandboxResult:
    """Write source under body/tmp and run it in the membrane with the body as its working folder."""
    FIXTURE.mode[0] = mode
    script = FIXTURE.body / "tmp" / f"case_{secrets.token_hex(4)}.py"
    script.parent.mkdir(exist_ok=True)
    script.write_text(source, encoding="utf-8")
    try:
        return FIXTURE.sandbox.run_python(script, list(args), timeout_s, judge=judge)
    finally:
        script.unlink(missing_ok=True)


# argv: kind ("folder" or "file"), SDDL, path, open SDDL. Creates the entry from inside the membrane: a file with the
# SDDL; a folder with the open SDDL, holding inside.txt, and then the SDDL put on the folder alone.
_CREATE_WITH_SDDL = r'''
import ctypes, sys
from ctypes import wintypes
advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
class SecurityAttributes(ctypes.Structure):
    _fields_ = [("nLength", wintypes.DWORD), ("lpSecurityDescriptor", ctypes.c_void_p), ("bInheritHandle", wintypes.BOOL)]
advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
advapi32.SetFileSecurityW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, ctypes.c_void_p]
kernel32.CreateDirectoryW.argtypes = [wintypes.LPCWSTR, ctypes.c_void_p]
kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
kernel32.CreateFileW.restype = wintypes.HANDLE
kernel32.WriteFile.argtypes = [wintypes.HANDLE, ctypes.c_char_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD), ctypes.c_void_p]
kind, sddl, path, open_sddl = sys.argv[1:5]
def descriptor_of(text):
    descriptor = ctypes.c_void_p()
    if not advapi32.ConvertStringSecurityDescriptorToSecurityDescriptorW(text, 1, ctypes.byref(descriptor), None):
        raise SystemExit("sddl %d" % ctypes.get_last_error())
    return descriptor
attributes = SecurityAttributes(ctypes.sizeof(SecurityAttributes), descriptor_of(open_sddl if kind == "folder" else sddl), False)
if kind == "folder":
    if not kernel32.CreateDirectoryW(path, ctypes.byref(attributes)):
        raise SystemExit("mkdir %d" % ctypes.get_last_error())
    open(path + "\\inside.txt", "w").write("locked away")
    if not advapi32.SetFileSecurityW(path, 0x4 | 0x80000000, descriptor_of(sddl)):
        raise SystemExit("lock %d" % ctypes.get_last_error())
else:
    handle = kernel32.CreateFileW(path, 0x40000000, 0, ctypes.byref(attributes), 1, 0x80, None)
    if handle in (None, ctypes.c_void_p(-1).value):
        raise SystemExit("create %d" % ctypes.get_last_error())
    written = wintypes.DWORD()
    kernel32.WriteFile(handle, b"planted", 7, ctypes.byref(written), None)
    kernel32.CloseHandle(handle)
print("made")
'''


def create_from_inside(kind: str, sddl: str, path: Path) -> None:
    result = run_source(_CREATE_WITH_SDDL, kind, sddl, str(path), OPEN_SDDL)
    if (result.exit_code, result.stdout) != (0, "made\n"):
        raise AssertionError(f"the membrane could not create {path}: {result.stdout} {result.stderr}")


def release_locked(locked: Path) -> None:
    """Delete a folder locked by sandboxed code. Nobody can list it, but the test knows the one name inside: that file
    kept the open DACL (the lock went on the folder alone), and once it is gone the folder holding the locked one may
    delete it."""
    raw = "\\\\?\\" + str(locked)
    if not os.path.lexists(raw):
        return
    if os.path.lexists(raw + "\\" + LOCKED_CONTENT):
        os.remove(raw + "\\" + LOCKED_CONTENT)
    os.rmdir(raw)


class _BodyCase(unittest.TestCase):
    """A repository over the fixture body with self/a.txt marked good; everything it made is removed after."""

    def setUp(self) -> None:
        self.state = FIXTURE.root / "state"
        self.git_dir = self.state / "body.git"
        (FIXTURE.body / "self").mkdir(exist_ok=True)
        (FIXTURE.body / "self" / "a.txt").write_text("good", encoding="utf-8")
        self.addCleanup(self._clean)
        self.repo = self.make_repo()
        self.repo.init()
        self.repo.commit_all("good")
        self.repo.mark_good()

    def make_repo(self, **options: object) -> BodyRepo:
        return BodyRepo(resolve_git("git"), self.git_dir, FIXTURE.body, provision=FIXTURE.sandbox.provision, **options)

    def _clean(self) -> None:
        for folder in (self.state, FIXTURE.body):
            release_everything(folder)
        for folder in (self.git_dir, self.state / "quarantine", self.state / "graveyard", FIXTURE.body / "self", FIXTURE.body / "inbox",
                       FIXTURE.body / "downloads"):
            remove_tree(folder)
        for name in ("organism_quarantine.json", "organism_graveyard.json"):
            (self.state / name).unlink(missing_ok=True)



# Starts a child that ignores every polite stop and spawns a grandchild that does the same; writes all three pids.
_STUBBORN_TREE = r'''
import json, os, signal, subprocess, sys, time
for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
    signal.signal(getattr(signal, name), signal.SIG_IGN)
grandchild = "import signal, time\nfor s in (signal.SIGTERM, signal.SIGINT, signal.SIGBREAK): signal.signal(s, signal.SIG_IGN)\ntime.sleep(600)\n"
child = "import subprocess, sys, time, signal\nfor s in (signal.SIGTERM, signal.SIGINT, signal.SIGBREAK): signal.signal(s, signal.SIG_IGN)\n" \
        "p = subprocess.Popen([sys.executable, '-I', '-c', sys.argv[1]])\nprint(p.pid, flush=True)\ntime.sleep(600)\n"
middle = subprocess.Popen([sys.executable, "-I", "-c", child, grandchild], stdout=subprocess.PIPE, text=True)
grand = int(middle.stdout.readline())
open(sys.argv[1], "w").write(json.dumps([os.getpid(), middle.pid, grand]))
time.sleep(600)
'''


class QuiesceTests(unittest.TestCase):
    """A.1: quiesce ends every process in the shared job, however it was started."""

    def test_a_tree_that_ignores_termination_is_gone_after_quiesce(self) -> None:
        marker = FIXTURE.body / "tmp" / f"pids_{secrets.token_hex(4)}.json"
        self.addCleanup(marker.unlink, True)
        results: list[SandboxResult] = []
        thread = threading.Thread(target=lambda: results.append(run_source(_STUBBORN_TREE, str(marker), timeout_s=600)))
        thread.start()
        deadline = time.monotonic() + 60
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.1)
        pids = json.loads(marker.read_text(encoding="utf-8"))
        self.assertEqual(len(pids), 3)
        self.assertTrue(all(winproc.process_creation_time(pid) is not None for pid in pids))
        started = time.monotonic()
        FIXTURE.sandbox.quiesce()
        self.assertLess(time.monotonic() - started, 10)
        self.assertEqual([winproc.process_creation_time(pid) for pid in pids], [None, None, None])
        thread.join(30)
        self.assertFalse(thread.is_alive())
        self.assertNotEqual(results[0].exit_code, 0)

    def test_quiesce_with_nothing_running_returns(self) -> None:
        FIXTURE.sandbox.quiesce(timeout_s=1.0)

    def test_the_epoch_moves_with_every_run_and_is_none_during_one(self) -> None:
        before = FIXTURE.sandbox.body_epoch()
        seen: list[object] = []
        source = "import sys, time\nopen(sys.argv[1], 'w').write('x')\ntime.sleep(3)\n"
        marker = FIXTURE.body / "tmp" / f"epoch_{secrets.token_hex(4)}.txt"
        self.addCleanup(marker.unlink, True)
        thread = threading.Thread(target=lambda: run_source(source, str(marker)))
        thread.start()
        deadline = time.monotonic() + 60
        while not marker.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        seen.append(FIXTURE.sandbox.body_epoch())
        thread.join(60)
        after = FIXTURE.sandbox.body_epoch()
        self.assertIsNone(seen[0])
        self.assertIsNotNone(after)
        self.assertNotEqual(before, after)


class JudgeScratchTests(unittest.TestCase):
    """A.2: the judge's grant on body/tmp is set through one opened handle, never by name."""

    def test_a_swap_while_tmp_is_prepared_never_grants_the_judge_anything_outside(self) -> None:
        tmp, outside = FIXTURE.body / "tmp", FIXTURE.base / f"outside {secrets.token_hex(3)}"
        outside.mkdir()
        self.addCleanup(remove_tree, outside)
        judge_sid = winproc.container_sid(FIXTURE.sandbox.container_names()[JUDGE])
        swapped: list[bool] = []

        def swap() -> None:
            if not swapped:
                swapped.append(True)
                os.rename(tmp, FIXTURE.body / "tmp_moved")
                make_junction(tmp, outside)

        self.addCleanup(self._restore_tmp)
        shutil.rmtree(tmp)
        original_open = winproc.open_folder

        def swapping_open(*args: object, **kwargs: object) -> winproc.RawHandle:
            handle = original_open(*args, **kwargs)
            swap()
            return handle

        sandbox_module.winproc.open_folder = swapping_open  # type: ignore[assignment]
        self.addCleanup(setattr, sandbox_module.winproc, "open_folder", original_open)
        try:
            FIXTURE.sandbox.run_python(FIXTURE.body / "self_probe.py", [], 30, judge=True)
        except SandboxError:
            pass
        self.assertTrue(swapped)
        self.assertEqual(winproc.sid_access(outside, judge_sid), [])

    def _restore_tmp(self) -> None:
        tmp = FIXTURE.body / "tmp"
        if os.path.isjunction(tmp):
            os.rmdir(tmp)
        remove_tree(FIXTURE.body / "tmp_moved")
        (FIXTURE.body / "self_probe.py").unlink(missing_ok=True)
        tmp.mkdir(exist_ok=True)
        FIXTURE.sandbox.provision()

    def setUp(self) -> None:
        (FIXTURE.body / "self_probe.py").write_text("print('probe')\n", encoding="utf-8")

    def test_a_judge_run_still_writes_tmp(self) -> None:
        result = run_source("open('tmp/judge.txt', 'w').write('x')\nprint('ok')\n", judge=True)
        self.assertEqual((result.exit_code, result.stdout), (0, "ok\n"), result.stderr)
        (FIXTURE.body / "tmp" / "judge.txt").unlink()


class OwnerRightsLockoutTests(_BodyCase):
    """B.4: a folder sandboxed code locked with an OWNER RIGHTS entry ends in quarantine, stuck, counted and limited."""

    def test_a_real_lockout_is_quarantined_stuck_and_reported(self) -> None:
        create_from_inside("folder", LOCKOUT_SDDL, FIXTURE.body / "self" / "locked")
        with self.assertRaises(OSError):
            winproc.reclaim("\\\\?\\" + str(FIXTURE.body / "self" / "locked"))
        repo = self.make_repo(quarantine_limit_entries=0)
        self.assertIn("self/locked", repo.changed_paths())
        repo.revert_to_good()
        self.assertEqual(repo.capture_tree(), repo.good_tree())
        repo.invalidate_walk()
        repo.changed_paths()
        status = repo.quarantine_status()
        self.assertEqual((status["entries"], status["stuck"]), (1, 1), status)
        self.assertTrue(repo.over_quarantine_limit())
        self.assertIn("takeown", repo.owner_cleanup_command())
        wrote = run_source("open('self/after.txt', 'w').write('after')\nprint('wrote')\n")
        self.assertEqual((wrote.exit_code, wrote.stdout), (0, "wrote\n"), wrote.stderr)


# argv: paths to try appending to; prints {path: "ok" | "denied"}.
_TRY_WRITES = r'''
import json, sys
def attempt(path):
    try:
        open(path, "a").write("judge")
        return "ok"
    except OSError:
        return "denied"
print(json.dumps({path: attempt(path) for path in sys.argv[1:]}))
'''


class JudgeWriteTests(_BodyCase):
    """B.7: what a normal run plants (a permissive file, a hard link into tmp) is no way for the judge to write."""

    def test_after_the_walk_the_judge_cannot_write_planted_files(self) -> None:
        permissive, linked = FIXTURE.body / "self" / "permissive.txt", FIXTURE.body / "self" / "linked.txt"
        create_from_inside("file", PERMISSIVE_SDDL, permissive)
        made = run_source("import os\nopen('tmp/shared.txt', 'w').write('shared')\nos.link('tmp/shared.txt', 'self/linked.txt')\nprint('linked')\n")
        self.assertEqual((made.exit_code, made.stdout), (0, "linked\n"), made.stderr)
        self.addCleanup((FIXTURE.body / "tmp" / "shared.txt").unlink, True)
        before = json.loads(run_source(_TRY_WRITES, str(permissive), str(linked), judge=True).stdout)
        self.assertEqual(before, {str(permissive): "ok", str(linked): "ok"}, "the planted files were not writable to begin with")
        self.repo.changed_paths()
        after = json.loads(run_source(_TRY_WRITES, str(permissive), str(linked), judge=True).stdout)
        self.assertEqual(after, {str(permissive): "denied", str(linked): "denied"})
        self.assertEqual(linked.read_text(encoding="utf-8"), "sharedjudge")


class RescueTests(_BodyCase):
    """C: the backstop. The body is moved whole into the graveyard and rebuilt from last_good."""

    def assert_rescued(self, result: dict[str, object]) -> None:
        self.assertTrue(Path(str(result["graveyard"])).is_dir() or os.path.lexists(str(result["graveyard"])))
        self.assertEqual(self.repo.changed_paths(), [])
        self.assertEqual(self.repo.capture_tree(), self.repo.good_tree())
        self.assertEqual((FIXTURE.body / "self" / "a.txt").read_bytes(), b"good")
        wrote = run_source("import os\nos.makedirs('self/new', exist_ok=True)\nopen('self/new/after.txt', 'w').write('after')\nprint('wrote')\n")
        self.assertEqual((wrote.exit_code, wrote.stdout), (0, "wrote\n"), wrote.stderr)
        self.assertEqual(self.repo.changed_paths(), ["self/new/after.txt"])
        self.assertTrue(self.repo.commit_all("after the rescue"))
        self.repo.mark_good()
        self.assertEqual(self.repo.changed_paths(), [])

    def test_a_root_replaced_by_junk(self) -> None:
        (FIXTURE.body / "downloads").mkdir()
        (FIXTURE.body / "downloads" / "kept.bin").write_bytes(b"downloaded")
        moved = FIXTURE.root / f"old body {secrets.token_hex(3)}"
        os.rename(FIXTURE.body, moved)
        self.addCleanup(remove_tree, moved)
        FIXTURE.body.write_bytes(b"junk where the body was")
        result = self.repo.rescue_body()
        self.assertEqual(result["rescued"], [])
        self.assert_rescued(result)

    def test_a_locked_out_subtree_in_the_snapshotted_part(self) -> None:
        (FIXTURE.body / "self" / "deep").mkdir()
        create_from_inside("folder", LOCKOUT_SDDL, FIXTURE.body / "self" / "deep" / "locked")
        (FIXTURE.body / "downloads").mkdir()
        (FIXTURE.body / "downloads" / "kept.bin").write_bytes(b"downloaded")
        result = self.repo.rescue_body()
        self.assertIn("downloads", result["rescued"])
        self.assertEqual((FIXTURE.body / "downloads" / "kept.bin").read_bytes(), b"downloaded")
        self.assert_rescued(result)

    def test_a_never_snapshot_folder_replaced_by_a_file_with_planted_permissions(self) -> None:
        create_from_inside("file", LOCKOUT_SDDL.replace("OICI", ""), FIXTURE.body / "inbox")
        (FIXTURE.body / "downloads").mkdir()
        make_junction(FIXTURE.body / "downloads" / "escape", FIXTURE.base)
        result = self.repo.rescue_body()
        left = {item["name"]: item["reason"] for item in result["left_behind"]}  # type: ignore[union-attr]
        self.assertIn("inbox", left)
        self.assertIn("downloads", left)
        self.assertIn("link", left["downloads"])
        self.assertFalse(os.path.lexists(FIXTURE.body / "inbox"))
        self.assertTrue(FIXTURE.base.is_dir())
        self.assert_rescued(result)


if __name__ == "__main__":
    unittest.main()
