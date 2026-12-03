"""Throwaway test data goes only under the harness Temporary folder (owner rule R47, P-58 C1): never the repo, never
the user's Temp. The folder sits under the drive root, where any local user may pre-create folders, so every level is
checked before use: no link, owned by this user, and writable by no one else (P-58 C1 hardening). The organism's own
suite copy (selfapply.SUITE_ENV_MARK) uses an owner-only root inside the copy instead, checked from there down.

The hardened tests check only from their own folder down (top=base), so they hold in a suite copy too."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

import org_helpers
import org_test_root
import test_org_driver_fakes
import test_org_integrity_helpers
from org_test_root import (AI_TEST_TEMP, OWNER_SIDS, SUITE_TMP, TEST_ROOT, UnsafeTestRoot, ensure_test_root, granted, in_suite_copy,
                           prepared_root, secure_root, test_root)
from test_org_integrity_helpers import clean_temp_dir, make_junction

from core import selfapply, winproc
from core.selfapply import SUITE_ENV_MARK
from core.settings import Paths

PROJECT = Path(__file__).resolve().parent.parent
USERS = "S-1-5-32-545"
STRANGER = "S-1-5-21-1-2-3-1001"
ADD_SUBDIRECTORY = 0x4
PRINT_ROOT = "import org_test_root; print(org_test_root.TEST_ROOT)"


def security_of(folder: Path) -> winproc.Security:
    with winproc.open_folder("\\\\?\\" + str(folder)) as entry:
        return winproc.Security.of(entry)


def suggested_command(message: str) -> str:
    """The icacls command a refusal tells the owner to run (after "run: ")."""
    found = re.search(r"run: (icacls .*)$", message)
    if found is None:
        raise AssertionError(f"no icacls command in: {message}")
    return found.group(1)


class TestRootTests(unittest.TestCase):
    def test_test_root_is_under_the_ai_test_temporary_folder(self) -> None:
        environment = {key: value for key, value in os.environ.items() if key != AI_TEST_TEMP}
        with mock.patch.dict(os.environ, environment, clear=True):
            root = test_root()
        self.assertEqual(root, Path(os.environ["SYSTEMDRIVE"] + "\\") / "AI Test" / "Claude Test" / "Temporary" / "seed_tests")
        if in_suite_copy():
            self.assertEqual(TEST_ROOT, PROJECT / SUITE_TMP)
        else:
            self.assertFalse(TEST_ROOT.resolve().is_relative_to(PROJECT))
        for helper_root in (org_helpers.TEST_ROOT, test_org_driver_fakes.TEST_ROOT, test_org_integrity_helpers.TEST_ROOT):
            self.assertEqual(helper_root, TEST_ROOT)

    def test_ai_test_temp_overrides_the_root(self) -> None:
        chosen = str(Path(os.environ["SYSTEMDRIVE"] + "\\") / "AI Test" / "Codex Test" / "Temporary")
        with mock.patch.dict(os.environ, {AI_TEST_TEMP: chosen}):
            self.assertEqual(test_root(), Path(chosen))

    def test_a_temp_dir_lands_under_the_root(self) -> None:
        self.assertTrue(org_helpers.temp_dir(self).is_relative_to(TEST_ROOT))


class HardenedRootTests(unittest.TestCase):
    def test_the_real_root_passes_the_checks(self) -> None:
        self.assertEqual(ensure_test_root(), TEST_ROOT)

    def test_a_junction_in_the_chain_refuses(self) -> None:
        base = clean_temp_dir(self, "root_link_")
        target = base / "elsewhere"
        target.mkdir()
        make_junction(base / "link", target)
        with self.assertRaises(UnsafeTestRoot) as caught:
            secure_root(base / "link" / "seed_tests", top=base)
        self.assertIn(str(base / "link"), str(caught.exception))
        self.assertIn("AI_TEST_TEMP", str(caught.exception))
        self.assertFalse((target / "seed_tests").exists())

    def test_ai_test_temp_gets_the_same_checks(self) -> None:
        base = clean_temp_dir(self, "root_env_")
        (base / "elsewhere").mkdir()
        make_junction(base / "link", base / "elsewhere")
        builder = {key: value for key, value in os.environ.items() if key != SUITE_ENV_MARK} | {AI_TEST_TEMP: str(base / "link" / "seed_tests")}
        with mock.patch.dict(os.environ, builder, clear=True), self.assertRaises(UnsafeTestRoot):
            prepared_root()

    def test_a_folder_owned_by_another_sid_refuses(self) -> None:
        base = clean_temp_dir(self, "root_owner_")
        planted = base / "planted"
        planted.mkdir()
        real_owner = org_test_root._owner
        with mock.patch.object(org_test_root, "_owner", lambda level, security: STRANGER if level == planted else real_owner(level, security)):
            with self.assertRaises(UnsafeTestRoot) as caught:
                secure_root(planted / "seed_tests", top=base)
        self.assertIn(str(planted), str(caught.exception))
        self.assertIn(STRANGER, str(caught.exception))
        self.assertFalse((planted / "seed_tests").exists())

    def test_a_fresh_tree_is_created_owner_only(self) -> None:
        base = clean_temp_dir(self, "root_fresh_")
        root = base / "made" / "seed_tests"
        self.assertEqual(secure_root(root, top=base), root)
        user = winproc.current_user_sid()
        for level in (base / "made", root):
            security = security_of(level)
            self.assertTrue(security.protected, f"{level} inherits from its parent")
            self.assertEqual(security.owner, user)
            self.assertLessEqual({sid for sid, _mask in granted(security)}, OWNER_SIDS | {user})

    def test_an_intermediate_level_others_may_add_to_refuses(self) -> None:
        base = clean_temp_dir(self, "root_middle_")
        middle = base / "middle"
        middle.mkdir()
        winproc.set_sid_access(middle, USERS, ADD_SUBDIRECTORY)
        with self.assertRaises(UnsafeTestRoot) as caught:
            secure_root(middle / "seed_tests", top=base)
        self.assertIn(str(middle), str(caught.exception))
        self.assertIn(USERS, str(caught.exception))
        self.assertFalse((middle / "seed_tests").exists())

    def test_a_root_others_may_write_refuses_and_the_suggested_icacls_command_fixes_it(self) -> None:
        base = clean_temp_dir(self, "root_open_")
        root = base / "seed_tests"
        secure_root(root, top=base)
        winproc.set_sid_access(root, USERS, winproc.MODIFY_RIGHTS)
        with self.assertRaises(UnsafeTestRoot) as caught:
            secure_root(root, top=base)
        self.assertIn(str(root), str(caught.exception))
        self.assertIn(USERS, str(caught.exception))
        fixed = subprocess.run(suggested_command(str(caught.exception)), capture_output=True, text=True)
        self.assertEqual(fixed.returncode, 0, fixed.stdout + fixed.stderr)
        self.assertEqual(secure_root(root, top=base), root)


class SuiteCopyRootTests(unittest.TestCase):
    """BLOCKER 1 of the review: the suite child keeps SYSTEMDRIVE but not AI_TEST_TEMP, and on a machine whose AI Test
    chain inherits write access from the drive root the builder checks refuse, so the suite copy must not use them."""

    def copy_under_an_open_chain(self) -> tuple[Path, Path]:
        """(an open folder others may write, which also stands in for the drive; a suite copy with its tests below)."""
        open_folder = clean_temp_dir(self, "root_suite_") / "open"
        open_folder.mkdir()
        winproc.set_sid_access(open_folder, USERS, winproc.MODIFY_RIGHTS)
        copy = open_folder / "copy"
        (copy / "tests").mkdir(parents=True)
        shutil.copyfile(PROJECT / "tests" / "org_test_root.py", copy / "tests" / "org_test_root.py")
        (copy / selfapply.SUITE_COPY_FILE).write_text("written by core.selfapply\n", encoding="utf-8")
        return open_folder, copy

    def run_import(self, copy: Path, environment: dict[str, str]) -> subprocess.CompletedProcess[str]:
        base = {name: os.environ[name] for name in ("SYSTEMROOT", "PATH") if name in os.environ}
        environment = base | environment | {"PYTHONPATH": f"{copy / 'tests'};{PROJECT}"}
        return subprocess.run([sys.executable, "-c", PRINT_ROOT], cwd=copy / "tests", env=environment, capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=120)

    def test_a_builder_run_under_an_open_chain_refuses_with_the_icacls_fix(self) -> None:
        open_folder, copy = self.copy_under_an_open_chain()
        builder = self.run_import(copy, {"SYSTEMDRIVE": str(open_folder)})
        self.assertNotEqual(builder.returncode, 0, builder.stdout)
        self.assertIn("UnsafeTestRoot", builder.stderr)
        self.assertIn(str(open_folder), builder.stderr)
        self.assertIn("icacls", builder.stderr)

    def test_the_suite_copy_imports_under_an_open_chain_with_an_owner_only_root_inside_the_copy(self) -> None:
        open_folder, copy = self.copy_under_an_open_chain()
        suite = self.run_import(copy, {"SYSTEMDRIVE": str(open_folder), SUITE_ENV_MARK: "1"})
        self.assertEqual(suite.returncode, 0, suite.stderr)
        self.assertEqual(Path(suite.stdout.strip()), copy / SUITE_TMP)
        security = security_of(copy / SUITE_TMP)
        self.assertTrue(security.protected)
        self.assertLessEqual({sid for sid, _mask in granted(security)}, OWNER_SIDS | {winproc.current_user_sid()})

    def test_the_suite_mark_alone_without_the_cores_copy_file_is_a_builder_run(self) -> None:
        """Re-review NIT: a builder shell that carries the mark must not write into the repo's own suite_tmp."""
        open_folder, copy = self.copy_under_an_open_chain()
        (copy / selfapply.SUITE_COPY_FILE).unlink()
        marked = self.run_import(copy, {"SYSTEMDRIVE": str(open_folder), SUITE_ENV_MARK: "1"})
        self.assertNotEqual(marked.returncode, 0, marked.stdout)
        self.assertIn("UnsafeTestRoot", marked.stderr)
        self.assertFalse((copy / SUITE_TMP).exists())

    def test_the_core_marks_its_suite_copy_and_never_copies_a_suite_tmp(self) -> None:
        root = clean_temp_dir(self, "root_copy_")
        paths = Paths(root / "proj")
        for folder in (paths.cortex_seed, paths.root / "tests" / SUITE_TMP, paths.cortex_candidate / selfapply.TREE_DIR):
            folder.mkdir(parents=True)
        (paths.root / "tests" / SUITE_TMP / "left.txt").write_text("stale", encoding="utf-8")
        target = root / "copy"
        selfapply._copy_project(paths, target)
        self.assertTrue((target / selfapply.SUITE_COPY_FILE).is_file())
        self.assertFalse((target / "tests" / SUITE_TMP).exists())
        self.assertIn(SUITE_TMP, selfapply.SUITE_SKIPPED)
        ignored = (PROJECT / ".gitignore").read_text(encoding="utf-8").splitlines()
        self.assertIn(f"{SUITE_TMP}/", ignored)
        self.assertIn(selfapply.SUITE_COPY_FILE, ignored)


if __name__ == "__main__":
    unittest.main()
