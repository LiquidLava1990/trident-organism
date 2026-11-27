"""Runner: survives a raising model, STOP and resume, single instance, setup per location, RAM restart, options."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from org_helpers import PROJECT, FakeSandbox, RaisingClient, ScriptedClient, fast_settings, make_project, make_runner, temp_dir

from core.errors import InstanceError, OptionError
from core.install import PidFile, doctor, process_creation_time, setup, setup_problem
from core.runner import RESTART_EXIT_CODE, Runner
from core.settings import (
    PERMISSION_DEFAULTS, apply_options, ensure_permissions, load_settings, read_options, read_permissions, validate_options,
    write_options,
)

HELD_AT_WAIT_S = 30.0  # a ceiling for a loaded machine; a held runner says held_at within one pause poll


class LoopTests(unittest.TestCase):
    def test_survives_a_model_client_that_raises(self) -> None:
        client = RaisingClient()
        runner = make_runner(self, client)
        self.assertEqual(runner.loop(max_wakes=2), 0)
        history = runner.org.journal.history.tail(10)
        self.assertEqual([record["verdict"] for record in history], ["FAILED", "FAILED"])
        self.assertIn("model endpoint exploded", history[-1]["reason"])
        self.assertEqual(client.calls, 3, "two wakes, then the Driver's early run after two wakes in a row not kept")
        self.assertEqual(runner.org.pool.in_use(), 0)

    def test_stop_pauses_and_resume_continues(self) -> None:
        runner = make_runner(self, ScriptedClient())
        runner.paths.stop_flag.write_text("pause", encoding="utf-8")
        worker = threading.Thread(target=runner.loop, args=(1,))
        worker.start()
        time.sleep(0.4)
        self.assertEqual(runner.org.journal.history.tail(5), [])
        self.assertEqual(runner.org.live.snapshot()["state"], "paused")
        runner.paths.stop_flag.unlink()
        worker.join(30)
        self.assertFalse(worker.is_alive())
        self.assertEqual(len(runner.org.journal.history.tail(5)), 1)

    def test_a_held_runner_says_when_it_last_stood_at_the_pause(self) -> None:
        """A deploy stops the runner only on a "paused" written after its own hold (F30): the word alone may be old."""
        runner = make_runner(self, ScriptedClient())
        runner.paths.stop_flag.write_text("pause", encoding="utf-8")
        before = time.time()
        worker = threading.Thread(target=runner.loop, args=(1,))
        worker.start()
        try:
            first = self.held_at_after(runner, 0.0)
            self.assertGreaterEqual(first, before)
            self.assertGreater(self.held_at_after(runner, first), first, "each look at the pause is a new time")
        finally:
            runner.paths.stop_flag.unlink()
            worker.join(30)
        self.assertFalse(worker.is_alive())

    def held_at_after(self, runner: Runner, earlier: float) -> float:
        """The first held_at later than earlier, waited for against a deadline: a loaded machine may be slow to it."""
        deadline = time.monotonic() + HELD_AT_WAIT_S
        while time.monotonic() < deadline:
            held_at = runner.org.live.snapshot().get("held_at")
            if isinstance(held_at, float) and held_at > earlier:
                return held_at
            time.sleep(0.01)
        self.fail(f"no held_at later than {earlier} within {HELD_AT_WAIT_S} seconds")

    def test_shutdown_flag_exits_cleanly(self) -> None:
        runner = make_runner(self, ScriptedClient())
        runner.paths.shutdown_flag.write_text("bye", encoding="utf-8")
        self.assertEqual(runner.loop(max_wakes=None), 0)
        self.assertFalse(runner.paths.shutdown_flag.exists())

    def test_ram_over_limit_asks_for_a_restart(self) -> None:
        runner = make_runner(self, ScriptedClient(), working_set_mb=lambda: 5000.0)
        self.assertEqual(runner.loop(max_wakes=3), RESTART_EXIT_CODE)
        self.assertEqual(len(runner.org.journal.history.tail(5)), 1)

    def test_peak_job_memory_is_recorded(self) -> None:
        runner = make_runner(self, ScriptedClient())
        runner.org.sandbox._inner.peak_mb = 321.0  # type: ignore[attr-defined]
        (runner.paths.body / "MEASURE" / "check.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        runner.org.repo.commit_all("a check")
        runner.org.repo.mark_good()
        runner.loop(max_wakes=1)
        self.assertEqual(runner.org.journal.history.tail(1)[0]["peak_job_mb"], 321.0)


class SetupTests(unittest.TestCase):
    def test_run_refuses_until_setup_was_done_here(self) -> None:
        paths = make_project(temp_dir(self) / "with space" / "Some Owner proj")
        sandbox = FakeSandbox(paths.root, paths.body)
        self.assertIn("Setup has not been done here", setup_problem(paths, sandbox) or "")
        result = setup(paths, fast_settings(paths), sandbox, shortcut=lambda p: "fake.lnk")
        self.assertTrue(result["selftest"]["ok"])
        self.assertIsNone(setup_problem(paths, sandbox))
        self.assertTrue((paths.body / "OBJECTIVE.md").is_file())
        self.assertEqual(read_permissions(paths.permissions)["membrane"], "fenced")
        marker = json.loads(paths.setup_marker.read_text(encoding="utf-8"))
        marker["root"] = "C:\\elsewhere"
        paths.setup_marker.write_text(json.dumps(marker), encoding="utf-8")
        self.assertIn("folder moved", setup_problem(paths, sandbox) or "")

    def test_setup_is_idempotent(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        sandbox = FakeSandbox(paths.root, paths.body)
        settings = fast_settings(paths)
        setup(paths, settings, sandbox, shortcut=lambda p: "fake.lnk")
        (paths.body / "self" / "kept.md").write_text("mine", encoding="utf-8")
        setup(paths, settings, sandbox, shortcut=lambda p: "fake.lnk")
        self.assertTrue((paths.body / "self" / "kept.md").is_file())


class PidFileTests(unittest.TestCase):
    def test_second_instance_is_refused(self) -> None:
        pid_path = temp_dir(self) / "runner.pid"
        other = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"])
        self.addCleanup(other.wait)
        self.addCleanup(other.kill)  # only the process this test launched
        pid_path.write_text(json.dumps({"pid": other.pid, "created": process_creation_time(other.pid)}), encoding="utf-8")
        with self.assertRaises(InstanceError):
            PidFile(pid_path).acquire()

    def test_stale_pid_file_is_taken_over(self) -> None:
        pid_path = temp_dir(self) / "runner.pid"
        pid_path.write_text(json.dumps({"pid": 4, "created": 1}), encoding="utf-8")
        guard = PidFile(pid_path)
        guard.acquire()
        self.assertEqual(guard.holder()["pid"], __import__("os").getpid())  # type: ignore[index]
        guard.release()
        self.assertFalse(pid_path.exists())


class OptionTests(unittest.TestCase):
    def test_ranges_are_enforced(self) -> None:
        for bad in ({"max_lanes": 0}, {"max_lanes": 65}, {"busy_floor_lanes": 65}, {"max_lanes": 2.5}, {"max_lanes": True},
                    {"reasoning_effort": "extreme"}, {"base_url": "file:///c:/x"}, {"wake_interval_s": -1},
                    {"main_compact_tokens": 10}, {"nonsense": 1}):
            with self.assertRaises(OptionError, msg=str(bad)):
                validate_options(bad)
        good = validate_options({"max_lanes": 64, "busy_floor_lanes": 64, "reasoning_effort": "max",
                                 "base_url": "http://10.0.0.5:8000/v1", "exam_every": 3})
        self.assertEqual(good["max_lanes"], 64)

    def test_nothing_shipped_chokes_the_shipped_lane_count(self) -> None:
        """Owner 2026-11-23: 16 lanes, and a node serves 64. The busy ceiling and the process budget leave room for all."""
        shipped = load_settings(PROJECT / "core" / "config.json")
        self.assertEqual(shipped.lanes.max_lanes, 16)
        self.assertGreaterEqual(shipped.model.node_busy_ceiling, shipped.lanes.max_lanes,
                                "the organism's own lanes must not read as a busy node")
        self.assertGreaterEqual(shipped.ram.max_processes, 2 * shipped.lanes.max_lanes,
                                "every lane may run a command that starts one child")

    def test_options_apply_and_bad_entries_on_disk_are_skipped(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        paths.state.mkdir()
        write_options(paths.options, {"max_lanes": 2})
        stored = json.loads(paths.options.read_text(encoding="utf-8")) | {"explore_after": 1000}
        paths.options.write_text(json.dumps(stored), encoding="utf-8")
        options = read_options(paths.options)
        self.assertEqual(options, {"max_lanes": 2})
        self.assertEqual(apply_options(fast_settings(paths), options).lanes.max_lanes, 2)

    def test_permissions_defaults_and_corruption(self) -> None:
        state = temp_dir(self)
        ensure_permissions(state / "permissions.json")
        self.assertEqual(read_permissions(state / "permissions.json"), PERMISSION_DEFAULTS)
        (state / "permissions.json").write_text("{broken", encoding="utf-8")
        self.assertEqual(read_permissions(state / "permissions.json")["membrane"], "fenced")
        (state / "permissions.json").write_text(json.dumps({"membrane": "open"}), encoding="utf-8")
        self.assertEqual(read_permissions(state / "permissions.json")["membrane"], "fenced")


class WallFolderReportTests(unittest.TestCase):
    """Setup and doctor list the owner's application data folders the lent tools may not touch (core.fence)."""

    def report(self, root: Path, app_data: Path, command: str) -> dict[str, object]:
        paths = make_project(root)
        settings = fast_settings(paths)
        environ = {"APPDATA": str(app_data / "Roaming"), "LOCALAPPDATA": str(app_data / "Local")}
        with mock.patch.dict(os.environ, environ):
            if command == "setup":
                return setup(paths, settings, FakeSandbox(paths.root, paths.body), shortcut=lambda p: "fake.lnk")
            return doctor(paths, settings)

    def test_setup_and_doctor_list_the_folders(self) -> None:
        app_data = temp_dir(self) / "AppData"
        expected = [str(app_data / name) for name in ("Roaming", "Local", "LocalLow")]
        for command in ("setup", "doctor"):
            report = self.report(temp_dir(self) / "proj", app_data, command)
            self.assertEqual(report["user_data_folders"], expected, command)
        self.assertFalse([line for line in doctor_warnings(report) if "application data" in line])

    def test_doctor_warns_once_when_the_project_lies_inside_them(self) -> None:
        app_data = temp_dir(self) / "AppData"
        report = self.report(app_data / "Local" / "proj", app_data, "doctor")
        lines = [line for line in doctor_warnings(report) if "application data" in line]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(str(app_data / "Local"), lines[0])


def doctor_warnings(report: dict[str, object]) -> list[str]:
    warnings = report.get("warnings")
    return [str(line) for line in warnings] if isinstance(warnings, list) else []


if __name__ == "__main__":
    unittest.main()
