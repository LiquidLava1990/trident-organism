"""The cortex history and its live slot (P-41 S4): seed import, slots, the live record, and reconcile at start.

A throwaway project with a copy of core/cortex_seed/ and a stand-in harness. Every write point of materialize, the
live record swap and the seed import is crashed in turn; reconcile_at_start must always end with one live slot whose
files match its manifest and that runs.
"""

from __future__ import annotations

import json
import os
import shutil
import unittest
from pathlib import Path
from unittest import mock

from org_cortex_helpers import run_tree_script
from org_helpers import FakeSandbox, ScriptedClient, fast_settings, make_project, make_runner, remove_tree, temp_dir

from core import alarms, selfapply
from core.install import setup
from core.selfapply import CortexRepo, LiveRecord, LiveSlot, import_seed, materialize, reconcile_at_start, tree_manifest
from core.settings import Paths
from core.snapshot import resolve_git

# Stands in for core/cortex_harness.py (written in step S3): proves a slot runs from its own folder.
_HARNESS = "import pathlib, sys\nprint('harness ok', (pathlib.Path(__file__).parent / 'MANIFEST.json').is_file())\n"


class _Crash(Exception):
    """A simulated power loss at one write point."""


class _Project(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_project(temp_dir(self) / "proj")
        self.paths.cortex_harness.write_text(_HARNESS, encoding="utf-8")
        self.paths.state.mkdir(parents=True, exist_ok=True)
        self.repo = CortexRepo(resolve_git("git"), self.paths.cortex_git)

    def assert_runnable_live_slot(self) -> LiveSlot:
        live = LiveRecord(self.paths.live_record).read()
        self.assertIsNotNone(live, "no live record")
        assert live is not None
        folder = self.paths.cortex_slots / live.slot
        self.assertEqual(selfapply.manifest_digest(tree_manifest(folder)), live.manifest, f"slot {live.slot} does not match its manifest")
        _, stdout, stderr = run_tree_script(folder, selfapply.HARNESS_NAME, 60)
        self.assertEqual(stdout.strip(), "harness ok True", stderr)
        leftovers = [entry.name for entry in self.paths.cortex_slots.iterdir() if entry.name not in selfapply.SLOT_NAMES]
        self.assertEqual(leftovers, [], "a partial or retired slot was left behind")
        return live

    def second_tree(self) -> str:
        """A commit of the seed with one changed file, on main (as an applied change would be)."""
        changed = temp_dir(self) / "changed"
        shutil.copytree(self.paths.cortex_seed, changed)
        (changed / "text" / "README.md").write_text("# changed\n", encoding="utf-8")
        return self.repo.commit_tree(changed, selfapply.MAIN, "a change")


def _crash_at(target: str) -> object:
    def reached(point: str) -> None:
        if point == target:
            raise _Crash(point)
    return mock.patch.object(selfapply, "_write_point", reached)


def _points_of(action: object) -> list[str]:
    seen: list[str] = []
    with mock.patch.object(selfapply, "_write_point", seen.append):
        action()  # type: ignore[operator]
    return seen


class SeedImportTests(_Project):
    def test_first_import_makes_history_seed_slot_and_live_slot(self) -> None:
        import_seed(self.paths, self.repo)
        upstream, main = self.repo.head(selfapply.UPSTREAM), self.repo.head(selfapply.MAIN)
        self.assertIsNotNone(upstream)
        self.assertEqual(main, upstream)
        live = self.assert_runnable_live_slot()
        self.assertEqual((live.slot, live.commit), ("A", main))
        for name in ("README.md", "MANIFEST.json", "policies/__init__.py", "tests/__init__.py", "text/README.md", selfapply.HARNESS_NAME):
            self.assertTrue((self.paths.cortex_slots / "seed" / name).is_file(), name)

    def test_setup_twice_changes_nothing(self) -> None:
        import_seed(self.paths, self.repo)
        before = self.snapshot()
        import_seed(self.paths, self.repo)
        self.assertEqual(self.snapshot(), before)

    def snapshot(self) -> dict[str, object]:
        slots = {name: (os.stat(self.paths.cortex_slots / name).st_ino, tree_manifest(self.paths.cortex_slots / name)) for name in ("A", "seed")}
        files = {path.name: path.read_bytes() for path in (self.paths.live_record, self.paths.seed_imported)}
        refs = {branch: self.repo.head(branch) for branch in (selfapply.MAIN, selfapply.UPSTREAM)}
        return {"slots": slots, "files": files, "refs": refs, "prev": self.paths.live_record.with_name("live.json.prev").exists()}

    def test_a_changed_seed_is_committed_on_upstream_and_refreshes_only_the_seed_slot(self) -> None:
        import_seed(self.paths, self.repo)
        live = LiveRecord(self.paths.live_record).read()
        (self.paths.cortex_seed / "README.md").write_text("# a newer seed\n", encoding="utf-8")
        import_seed(self.paths, self.repo)
        self.assertNotEqual(self.repo.head(selfapply.UPSTREAM), self.repo.head(selfapply.MAIN))
        self.assertEqual((self.paths.cortex_slots / "seed" / "README.md").read_text(encoding="utf-8"), "# a newer seed\n")
        self.assertEqual(LiveRecord(self.paths.live_record).read(), live, "a seed change went live without the pipeline")

    def test_a_crash_at_every_write_point_of_the_first_import_leaves_a_runnable_slot(self) -> None:
        points = _points_of(lambda: import_seed(self.paths, self.repo))
        self.assertGreaterEqual(len(points), 10, points)
        for point in points:
            with self.subTest(point=point):
                self.reset_project()
                with _crash_at(point), self.assertRaises(_Crash):
                    import_seed(self.paths, self.repo)
                reconcile_at_start(self.paths, self.repo)
                self.assert_runnable_live_slot()

    def reset_project(self) -> None:
        for folder in (self.paths.cortex, self.paths.cortex_git, self.paths.selfapply):
            remove_tree(folder)


class ManifestTests(_Project):
    def test_a_changed_added_or_removed_file_changes_the_manifest(self) -> None:
        tree = temp_dir(self) / "tree"
        shutil.copytree(self.paths.cortex_seed, tree)
        base = tree_manifest(tree)
        files = {path.relative_to(tree).as_posix() for path in tree.rglob("*") if path.is_file()}
        self.assertEqual(set(base), files)
        self.assertLessEqual({"MANIFEST.json", "README.md", "policies/__init__.py", "tests/__init__.py", "text/README.md"}, files)
        for change in (lambda: (tree / "README.md").write_text("x", encoding="utf-8"), lambda: (tree / "new.py").write_text("", encoding="utf-8"),
                       lambda: (tree / "text" / "README.md").unlink()):
            change()
            changed = tree_manifest(tree)
            self.assertNotEqual(changed, base)
            base = changed


class ReconcileTests(_Project):
    def setUp(self) -> None:
        super().setUp()
        import_seed(self.paths, self.repo)
        self.live = LiveRecord(self.paths.live_record)

    def test_a_slot_whose_files_were_altered_is_detected_and_replaced(self) -> None:
        slot = self.paths.cortex_slots / "A"
        for alter in (lambda: (slot / "README.md").write_text("tampered", encoding="utf-8"), lambda: (slot / "extra.py").write_text("", encoding="utf-8"),
                      lambda: (slot / selfapply.HARNESS_NAME).unlink(), lambda: shutil.rmtree(slot)):
            with self.subTest(alter=alter):
                alter()
                report = reconcile_at_start(self.paths, self.repo)
                self.assertTrue(report.repaired, report)
                self.assert_runnable_live_slot()
                self.assertFalse((slot / "extra.py").exists())
                self.assertFalse(reconcile_at_start(self.paths, self.repo).repaired, "a sound slot was repaired again")

    def test_a_broken_live_record_falls_back_to_the_previous_then_the_seed(self) -> None:
        self.paths.live_record.write_text("{not json", encoding="utf-8")
        report = reconcile_at_start(self.paths, self.repo)
        self.assertEqual(self.assert_runnable_live_slot().slot, "seed")
        self.assertTrue(report.repaired)

    def test_a_live_record_naming_a_lost_commit_falls_back_to_the_previous_slot(self) -> None:
        commit = self.second_tree()
        digest = materialize(self.repo, commit, self.paths.cortex_slots / "B", self.paths.cortex_harness)
        self.live.write(LiveSlot("B", commit, digest))
        self.live.write(LiveSlot("A", "0" * 40, "0" * 64))
        reconcile_at_start(self.paths, self.repo)
        self.assertEqual(self.assert_runnable_live_slot().slot, "B")

    def test_a_crash_at_every_write_point_of_an_apply_leaves_old_or_new_live(self) -> None:
        commit = self.second_tree()
        old = self.live.read()

        def apply() -> None:
            digest = materialize(self.repo, commit, self.paths.cortex_slots / "B", self.paths.cortex_harness)
            self.live.write(LiveSlot("B", commit, digest))

        apply()  # slot B exists from here on, so replacing it (old_retired) is among the points
        points = _points_of(apply)
        self.assertIn("materialize:old_retired", points)
        self.assertGreaterEqual(len(points), 9, points)
        for point in points:
            with self.subTest(point=point):
                self.live.write(old)  # type: ignore[arg-type]
                with _crash_at(point), self.assertRaises(_Crash):
                    apply()
                reconcile_at_start(self.paths, self.repo)
                self.assertIn(self.assert_runnable_live_slot().commit, (old.commit, commit))  # type: ignore[union-attr]

    def test_reconcile_on_a_project_never_set_up_imports_the_seed(self) -> None:
        paths = make_project(temp_dir(self) / "fresh")
        paths.state.mkdir()
        repo = CortexRepo(resolve_git("git"), paths.cortex_git)
        reconcile_at_start(paths, repo)
        self.assertEqual(LiveRecord(paths.live_record).read().slot, "A")  # type: ignore[union-attr]


class WiringTests(unittest.TestCase):
    def test_paths_name_the_selfapply_files(self) -> None:
        paths = Paths(Path("C:/x"))
        self.assertEqual(paths.selfapply, paths.state / "selfapply")
        self.assertEqual(paths.live_record, paths.selfapply / "live.json")
        self.assertEqual(paths.seed_imported, paths.selfapply / "seed_imported.json")
        self.assertEqual(paths.cortex_git, paths.state / "cortex.git")
        self.assertEqual((paths.cortex_seed, paths.cortex_harness), (paths.core / "cortex_seed", paths.core / "cortex_harness.py"))

    def test_the_runner_reconciles_the_cortex_before_the_first_wake(self) -> None:
        seen: list[bool] = []
        runner = make_runner(self, ScriptedClient())

        def wake(org: object, number: int) -> object:
            seen.append(LiveRecord(runner.paths.live_record).read() is not None)
            raise RuntimeError("stop after the check")

        with mock.patch("core.runner.wake_once", wake):
            runner.loop(max_wakes=1)
        self.assertEqual(seen, [True])

    def test_a_cortex_that_cannot_be_reconciled_never_stops_the_runner(self) -> None:
        runner = make_runner(self, ScriptedClient())
        shutil.rmtree(runner.paths.cortex_seed, ignore_errors=True)
        with mock.patch("core.runner.reconcile_at_start", side_effect=OSError("disk gone")):
            self.assertEqual(runner.loop(max_wakes=1), 0)
        self.assertEqual(len(runner.org.journal.history.tail(5)), 1)

    def test_cortex_damaged_is_a_known_alarm_a_repair_opens_and_a_clean_start_clears(self) -> None:
        self.assertEqual(alarms.CORTEX_DAMAGED, "cortex_damaged")
        self.assertIn(f"- {alarms.CORTEX_DAMAGED}:", alarms.__doc__ or "")
        repaired = selfapply.ReconcileReport("A", "c0ffee", ("slot A did not match its manifest",))
        runner = make_runner(self, ScriptedClient())
        with mock.patch("core.runner.reconcile_at_start", return_value=repaired):
            runner.loop(max_wakes=1)
        self.assertIn("ALARM cortex_damaged: slot A did not match its manifest", alarms.alarms_text(runner.paths))
        runner._cortex_reconciled = False
        with mock.patch("core.runner.reconcile_at_start", return_value=selfapply.ReconcileReport("A", "c0ffee", ())):
            runner.loop(max_wakes=1)
        self.assertNotIn(alarms.CORTEX_DAMAGED, [row["name"] for row in alarms.open_alarms(runner.paths)])

    def test_setup_imports_the_seed_and_twice_changes_nothing(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        settings = fast_settings(paths)
        setup(paths, settings, FakeSandbox(paths.root, paths.body), shortcut=lambda p: "fake.lnk")
        first = (paths.live_record.read_bytes(), json.loads(paths.seed_imported.read_text(encoding="utf-8")))
        setup(paths, settings, FakeSandbox(paths.root, paths.body), shortcut=lambda p: "fake.lnk")
        self.assertEqual((paths.live_record.read_bytes(), json.loads(paths.seed_imported.read_text(encoding="utf-8"))), first)


if __name__ == "__main__":
    unittest.main()
