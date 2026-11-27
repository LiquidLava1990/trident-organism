"""Runner survival (B6): a busy dashboard port never ends the organism, the heartbeat for the start.ps1
watchdog, and the autostart shortcut (DESIGN.md section 10b). Shortcuts go to injected folders only."""

from __future__ import annotations

import socket
import time
import unittest

from org_helpers import FakeSandbox, ScriptedClient, fast_settings, make_project, make_runner, temp_dir

from core.dashboard import Dashboard
from core.install import SHORTCUT_NAME, autostart_state, set_autostart, setup
from core.runner import DashboardKeeper, Heartbeat


class DashboardKeeperTests(unittest.TestCase):
    def test_a_busy_port_is_retried_until_it_frees_up(self) -> None:
        runner = make_runner(self, ScriptedClient())
        blocker = socket.socket()
        blocker.bind(("127.0.0.1", 0))
        blocker.listen()
        port = blocker.getsockname()[1]
        keeper = DashboardKeeper(lambda: Dashboard(runner.org, port=port), first_delay_s=0.1, cap_s=0.2)
        self.addCleanup(keeper.stop)
        keeper.start()
        self.assertIsNone(keeper.board)
        self.assertEqual(runner.loop(max_wakes=1), 0)
        blocker.close()
        deadline = time.monotonic() + 10
        while keeper.board is None and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIsNotNone(keeper.board)
        self.assertEqual(keeper.board.port, port)  # type: ignore[union-attr]

    def test_backoff_doubles_and_is_capped(self) -> None:
        keeper = DashboardKeeper(lambda: None, first_delay_s=5, cap_s=300)  # type: ignore[arg-type, return-value]
        self.assertEqual([keeper.delay(attempt) for attempt in range(8)], [5, 10, 20, 40, 80, 160, 300, 300])


class HeartbeatTests(unittest.TestCase):
    def test_the_loop_touches_the_heartbeat(self) -> None:
        runner = make_runner(self, ScriptedClient())
        heartbeat = runner.paths.state / "heartbeat"
        self.assertEqual(runner.paths.heartbeat, heartbeat)
        self.assertEqual(runner.loop(max_wakes=1), 0)
        self.assertTrue(heartbeat.is_file())

    def test_beats_are_throttled_and_the_shutdown_check_beats(self) -> None:
        path = temp_dir(self) / "heartbeat"
        now = [100.0]
        heartbeat = Heartbeat(path, interval_s=30, clock=lambda: now[0])
        heartbeat.beat()
        first = path.read_text(encoding="utf-8")
        path.write_text("old", encoding="utf-8")
        now[0] += 10
        heartbeat.beat()
        self.assertEqual(path.read_text(encoding="utf-8"), "old")
        now[0] += 30
        heartbeat.beat()
        self.assertNotEqual(path.read_text(encoding="utf-8"), "old")
        self.assertTrue(first)
        path.unlink()
        heartbeat.beat()
        self.assertTrue(path.is_file(), "a deleted heartbeat is written again inside the interval")

    def test_waiting_for_the_model_keeps_the_heartbeat_fresh(self) -> None:
        runner = make_runner(self, ScriptedClient())
        heartbeat = runner.paths.heartbeat
        heartbeat.unlink(missing_ok=True)
        runner.shutdown_requested()  # the model client calls this every second while it waits
        self.assertTrue(heartbeat.is_file())


class AutostartTests(unittest.TestCase):
    def test_setup_adds_and_removes_the_startup_shortcut(self) -> None:
        paths = make_project(temp_dir(self) / "with space" / "proj")
        startup = temp_dir(self) / "Start Menu" / "Startup"
        startup.mkdir(parents=True)
        sandbox = FakeSandbox(paths.root, paths.body)
        settings = fast_settings(paths)
        setup(paths, settings, sandbox, shortcut=lambda p: "fake.lnk", autostart=True, startup_folder=startup)
        link = startup / SHORTCUT_NAME
        self.assertTrue(link.is_file())
        self.assertEqual(autostart_state(startup), {"on": True, "shortcut": str(link)})
        setup(paths, settings, sandbox, shortcut=lambda p: "fake.lnk", startup_folder=startup)
        self.assertTrue(link.is_file(), "setup without a flag must leave autostart as it is")
        setup(paths, settings, sandbox, shortcut=lambda p: "fake.lnk", autostart=False, startup_folder=startup)
        self.assertFalse(link.exists())
        self.assertFalse(autostart_state(startup)["on"])

    def test_the_shortcut_points_at_start_ps1(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        startup = temp_dir(self) / "Startup"
        set_autostart(paths, True, startup)
        data = (startup / SHORTCUT_NAME).read_bytes()
        self.assertIn("start.ps1".encode("utf-16-le"), data)


if __name__ == "__main__":
    unittest.main()
