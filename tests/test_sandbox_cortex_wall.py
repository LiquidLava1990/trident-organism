"""The cortex tree is outside every tool's reach (P-41 S2), the same way core/ and state/ are.

The organism's own tools stay inside its body; the lent tools refuse the project's cortex/ (core.fence.wall_problem,
core.lent_wall); no granted root may lie in it (Fence.grant_problem); git ignores the runtime tree; and
`deploy_remote.sh push` refuses to ship a commit that holds a cortex/ folder, before it reaches any host.
"""

from __future__ import annotations

import dataclasses
import os
import secrets
import shutil
import subprocess
import unittest
from pathlib import Path

from org_test_root import TEST_ROOT
from test_org_integrity_helpers import make_junction, remove_tree
from test_sandbox_fence import _fence

from core import fence, sandbox
from core.errors import ToolRefused
from core.lent_wall import Wall, fence_path_rule
from core.settings import Paths
from core.snapshot import resolve_git
from core.tools import confine

PROJECT = Path(__file__).resolve().parent.parent
TEST_TMP = TEST_ROOT  # the AI Test Temporary folder (org_test_root, owner rule R47)


class CortexPathsTests(unittest.TestCase):
    def test_paths_name_the_cortex_folders_under_the_root(self) -> None:
        paths = Paths(TEST_TMP / "any root")
        self.assertEqual(paths.cortex, paths.root / "cortex")
        self.assertEqual((paths.cortex_slots, paths.cortex_candidate, paths.cortex_scratch),
                         (paths.cortex / "slots", paths.cortex / "candidate", paths.cortex / "scratch"))

    def test_the_sandbox_grants_exactly_the_folders_paths_names(self) -> None:
        paths = Paths(TEST_TMP / "any root")
        self.assertEqual((paths.cortex_slots, paths.cortex_candidate, paths.cortex_scratch),
                         tuple(paths.root / relative for relative in (sandbox.CORTEX_SLOTS_DIR, sandbox.CORTEX_CANDIDATE_DIR, sandbox.CORTEX_SCRATCH_DIR)))

    def test_cortex_is_a_referee_folder(self) -> None:
        self.assertIn(fence.CORTEX_FOLDER, fence.REFEREE_FOLDERS)


class CortexWallTests(unittest.TestCase):
    """The lent tools' wall: every spelling of a path in cortex/ is refused; a neighbour with a longer name is not."""

    def setUp(self) -> None:
        self.base = TEST_TMP / f"cortex wall {secrets.token_hex(4)}"
        self.project = self.base / "Organism"
        self.cortex = self.project / "cortex"
        (self.cortex / "slots" / "A" / "policies").mkdir(parents=True)
        (self.project / "body").mkdir()
        self.addCleanup(shutil.rmtree, self.base, True)
        self.fence = _fence(self.project, patterns=("zzfenced",))  # this checkout's own path holds the default pattern
        self.wall = Wall(fence_path_rule(self.fence), lambda host, port, lan: [host], lambda: False, drives=lambda: [self.base])

    def test_every_cortex_folder_is_refused_as_the_referee(self) -> None:
        for path in (self.cortex, self.cortex / "slots" / "A" / "policies" / "driver_read.py", self.cortex / "candidate" / "MANIFEST.json",
                     self.cortex / "scratch" / "x.txt", self.project / "CORTEX" / "slots", str(self.cortex).replace("\\", "/") + "/suite/1"):
            with self.subTest(path=str(path)):
                self.assertIn("referee", str(self.fence.wall_problem(path)))

    def test_a_neighbour_with_a_longer_name_stays_open(self) -> None:
        self.assertIsNone(self.fence.wall_problem(self.project / "cortex_notes" / "x.txt"))
        self.assertIsNone(self.fence.wall_problem(self.project / "body" / "cortex" / "x.txt"))

    def test_a_link_into_cortex_is_refused(self) -> None:
        link = self.base / "innocent"
        make_junction(link, self.cortex / "slots")
        self.addCleanup(os.rmdir, link)
        self.assertIn("referee", str(self.fence.wall_problem(link / "A" / "policies" / "driver_read.py")))

    def test_the_lent_wall_refuses_a_path_and_a_command_naming_cortex(self) -> None:
        target = self.cortex / "slots" / "A" / "policies" / "driver_read.py"
        with self.assertRaises(ToolRefused):
            self.wall.path(str(target))
        with self.assertRaises(ToolRefused):
            self.wall.text(f'notepad "{target}"')
        with self.assertRaises(ToolRefused):
            self.wall.navigation(target.as_uri())
        self.wall.path(str(self.project / "body" / "x.txt"))

    def test_no_granted_root_may_lie_in_cortex_core_or_state(self) -> None:
        for folder in (self.cortex, self.cortex / "scratch", self.project / "core" / "seeds", self.project / "state"):
            with self.subTest(folder=str(folder)):
                self.assertIn("referee", str(self.fence.grant_problem(folder)))
        self.assertIsNone(self.fence.grant_problem(self.project / "body"))

    def test_the_organisms_own_tools_stay_in_the_body(self) -> None:
        body = self.project / "body"
        for relative in ("../cortex/slots/A/policies/driver_read.py", "..\\cortex\\scratch\\x.txt", str(self.cortex / "x")):
            with self.subTest(relative=relative), self.assertRaises(ToolRefused):
                confine(body, self.fence, relative)

    def test_a_body_link_into_cortex_is_refused_by_the_organisms_tools(self) -> None:
        body = self.project / "body"
        make_junction(body / "door", self.cortex)
        self.addCleanup(os.rmdir, body / "door")
        with self.assertRaises(ToolRefused):
            confine(body, self.fence, "door/slots/A/policies/driver_read.py")


def _git() -> str:
    return resolve_git("git")


def _git_bash() -> Path | None:
    """Git for Windows' own bash (never WSL's bash.exe in System32), found beside git itself."""
    git = Path(_git()).resolve()
    for folder in list(git.parents)[:3]:
        candidate = folder / "bin" / "bash.exe"
        if candidate.is_file():
            return candidate
    return None


@unittest.skipUnless((PROJECT / ".git").exists(), "this copy is not a git checkout (a deployed archive has no .gitignore to test)")
class CortexIgnoredTests(unittest.TestCase):
    def test_the_runtime_tree_is_ignored_and_the_shipped_seed_is_not(self) -> None:
        def ignored(relative: str) -> bool:
            completed = subprocess.run([_git(), "check-ignore", "--no-index", "-q", relative], cwd=PROJECT, capture_output=True)
            return completed.returncode == 0

        self.assertTrue(ignored("cortex/slots/A/policies/driver_read.py"))
        self.assertTrue(ignored("cortex/scratch/x.txt"))
        self.assertFalse(ignored("core/cortex_seed/policies/driver_read.py"))
        self.assertFalse(ignored("tests/cortex/x.py"))


# Stands in for ssh and scp: records that it was called, and fails, so the script reaches no machine at all.
_FAKE_REMOTE = "#!/bin/sh\necho \"$0 $*\" >> \"$FAKE_CALLS\"\nexit 1\n"


@unittest.skipUnless(_git_bash() is not None, "Git for Windows' bash is not installed")
class PushGuardTests(unittest.TestCase):
    """push refuses a commit holding a cortex/ folder before it contacts any host (ssh and scp are fakes here)."""

    def setUp(self) -> None:
        self.base = TEST_TMP / f"push guard {secrets.token_hex(4)}"
        self.repo, self.fakes = self.base / "repo", self.base / "fakes"
        (self.repo / "deploy").mkdir(parents=True)
        self.fakes.mkdir()
        self.addCleanup(remove_tree, self.base)  # git leaves its objects read-only
        shutil.copy2(PROJECT / "deploy" / "deploy_remote.sh", self.repo / "deploy" / "deploy_remote.sh")
        (self.repo / "core").mkdir()
        (self.repo / "core" / "x.py").write_text("X = 1\n", encoding="utf-8")
        for name in ("ssh", "scp"):
            (self.fakes / name).write_text(_FAKE_REMOTE, encoding="utf-8", newline="\n")
        self.calls = self.base / "calls.txt"
        self.git("init", "-q")

    def git(self, *args: str, data: bytes | None = None) -> str:
        """git in the throwaway repo; core.protectNTFS off so the index may hold names Windows cannot create."""
        settings = ("user.name=test", "user.email=test@example.invalid", "core.autocrlf=false", "core.protectNTFS=false")
        command = [_git(), *(part for setting in settings for part in ("-c", setting)), *args]
        return subprocess.run(command, cwd=self.repo, check=True, capture_output=True, input=data).stdout.decode().strip()

    def commit_index_only(self, path: str) -> None:
        """Commit a file at path straight into the index (skip-worktree), the way a tree from elsewhere would carry it.

        git on Windows cannot mark a path holding a backslash skip-worktree, but Windows reads that path as folders: the
        file is written there instead (same bytes, so git sees it unchanged) and git's exclude hides the folders."""
        blob = self.git("hash-object", "-w", "--stdin", data=b"x = 1\n")
        self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{path}")
        if "\\" in path:
            (self.repo / path).parent.mkdir(parents=True, exist_ok=True)
            (self.repo / path).write_bytes(b"x = 1\n")
            with (self.repo / ".git" / "info" / "exclude").open("a", encoding="utf-8") as exclude:
                exclude.write("*\n")
        else:
            self.git("update-index", "--skip-worktree", path)
        self.git("commit", "-q", "-m", f"add {path}")

    def drop_last_commit(self, path: str) -> None:
        """Undo commit_index_only(path): the commit, its index entry and any folders written for it."""
        self.git("reset", "-q", "HEAD~1")
        if "\\" in path:
            shutil.rmtree(self.repo / path.split("\\")[0])

    def commit_all(self) -> None:
        self.git("add", "-A", "-f")
        self.git("commit", "-q", "-m", "state")

    def push(self) -> subprocess.CompletedProcess[str]:
        environment = os.environ | {"FAKE_BIN": str(self.fakes), "FAKE_CALLS": str(self.calls), "ORGANISM_HOST": "no-such-host.invalid"}
        script = 'PATH="$(cygpath -u "$FAKE_BIN"):$PATH"; exec bash deploy/deploy_remote.sh push'
        return subprocess.run([str(_git_bash()), "--noprofile", "--norc", "-c", script], cwd=self.repo, env=environment,
                              capture_output=True, text=True, timeout=120)

    def test_a_commit_holding_cortex_is_refused_before_any_host_is_reached(self) -> None:
        for name in ("cortex", "Cortex"):
            with self.subTest(name=name):
                (self.repo / name / "slots" / "A").mkdir(parents=True)
                (self.repo / name / "slots" / "A" / "policy.py").write_text("x = 1\n", encoding="utf-8")
                self.commit_all()
                completed = self.push()
                shutil.rmtree(self.repo / name)
                self.commit_all()
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn("cortex", completed.stderr)
                self.assertFalse(self.calls.exists(), "push reached for ssh or scp")

    def test_spellings_windows_strips_on_unpack_are_refused(self) -> None:
        self.commit_all()
        for name in ("cortex.", "cortex ", "CORTEX. .", "cortex.."):
            with self.subTest(name=repr(name)):
                self.commit_index_only(f"{name}/slots/A/policy.py")
                completed = self.push()
                self.git("update-index", "--force-remove", f"{name}/slots/A/policy.py")
                self.git("commit", "-q", "-m", "remove")
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn("cortex", completed.stderr)
                self.assertFalse(self.calls.exists(), "push reached for ssh or scp")

    def test_a_backslash_path_into_a_live_folder_is_refused(self) -> None:
        self.commit_all()
        for path in ("cortex\\slots\\A\\x.py", "Cortex\\x.py", "body\\x.py", "state\\permissions.json", "sandbox\\x",
                     "logs\\x.log", "Body/x.py", "state./x.json", "logs"):
            with self.subTest(path=path):
                self.commit_index_only(path)
                completed = self.push()
                self.drop_last_commit(path)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn("never overwrite", completed.stderr)
                self.assertFalse(self.calls.exists(), "push reached for ssh or scp")

    def test_a_neighbour_name_passes_the_guard(self) -> None:
        self.commit_all()
        self.commit_index_only("cortexx/a.py")
        self.commit_index_only("core/body/x.py")
        self.commit_index_only("bodyx\\a.py")
        completed = self.push()
        self.assertNotIn("never overwrite", completed.stderr)
        self.assertTrue(self.calls.is_file(), completed.stderr)

    def test_a_commit_without_cortex_passes_the_guard(self) -> None:
        self.commit_all()
        completed = self.push()
        self.assertNotIn("cortex", completed.stderr)
        self.assertTrue(self.calls.is_file(), completed.stderr)


if __name__ == "__main__":
    unittest.main()
