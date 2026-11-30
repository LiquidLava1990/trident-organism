"""The Driver, alarms and speed wired into the real runner, wake and dashboard: a simulated run with scripted
Driver answers through the organism's own loop book and tuning, a restart, and the Home and Settings panels."""

from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from org_cortex_helpers import seed_cortex
from org_helpers import FakeFence, FakeSandbox, fast_settings, make_runner
from test_org_driver_fakes import DriverClient, answer, text_of
from test_org_wakefix_dashboard import owner_cookie_line, raw_request

from core.alarms import open_alarms
from core.dashboard import Dashboard, build_status, render_settings
from core.driver import current_directive
from core.referee import JsonlLog
from core.runner import Runner
from core.settings import read_options
from core.wake import ChatThread

STEER = {"steer": {"driver_every": 2}}
CHECKS_STEER = {"steer": {"driver_every": 2, "reward": "checks"}}  # every wake is graded, so windows close by wake count
SHARE = [{"do": "loop_share", "args": {"name": "explore", "factor": 2}, "reason": "explore more"}]


def steered_runner(test: unittest.TestCase, client: DriverClient, sections: dict[str, dict[str, object]]) -> Runner:
    """make_runner with the seed's cortex serving the Driver (its prompt is the seed's text/driver.md)."""
    runner = make_runner(test, client, settings_sections=sections)
    seed_cortex(runner.org)
    return runner


def speed_rows(runner: Runner, kind: str) -> list[dict[str, object]]:
    return [row for row in JsonlLog(runner.paths.state / "speed.jsonl", 10_000_000).tail(500) if row.get("kind") == kind]


def share_factor(runner: Runner, name: str) -> float:
    """The factor core.loops keeps for a loop (status shows the observed share, not the factor)."""
    data = json.loads((runner.paths.state / "loops.json").read_text(encoding="utf-8"))
    return float(data["loops"][name].get("share_factor", 1.0))


class SimulatedRunTests(unittest.TestCase):
    def test_a_run_steers_through_the_real_books_and_survives_a_restart(self) -> None:
        client = DriverClient([text_of(answer(interventions=SHARE)), text_of(answer())])
        runner = steered_runner(self, client, CHECKS_STEER)
        self.assertEqual(runner.loop(max_wakes=2), 0)
        self.assertEqual(client.driver_calls, 1)
        self.assertIn("proves health.py runs", current_directive(runner.paths))
        self.assertEqual(share_factor(runner, "explore"), 2.0)
        self.assertEqual(len(speed_rows(runner, "wake")), 2)
        self.assertEqual(len(speed_rows(runner, "driver")), 1)
        self.assertEqual(speed_rows(runner, "wake")[0]["tokens_out"], client.tokens * client.other_calls // 2)

        restarted = Runner(runner.paths, fast_settings(runner.paths, **CHECKS_STEER), FakeSandbox(runner.paths.root, runner.paths.body),
                           FakeFence(), client_factory=lambda model, stop: client)  # type: ignore[arg-type]
        restarted.org.sandbox_ok = True
        seed_cortex(restarted.org)
        self.assertEqual(restarted.loop(max_wakes=2), 0)
        self.assertEqual(client.driver_calls, 2, "the schedule carried over the restart")
        log = [json.loads(line) for line in (runner.paths.state / "driver" / "log.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertTrue(any(row.get("kind") == "intervention" and row.get("closed_wake") == 4 for row in log),
                        "the window opened before the restart closed after it")

    def test_an_alarm_runs_the_driver_at_once(self) -> None:
        client = DriverClient([text_of(answer())])
        runner = steered_runner(self, client, {"steer": {"driver_every": 50}})
        now = time.strftime("%Y-%m-%d %H:%M:%S")
        runner.paths.logs.mkdir(parents=True, exist_ok=True)
        (runner.paths.logs / "start.log").write_text(f"{now} runner ended with exit code 1; restarting in 5 s\n" * 4, encoding="utf-8")
        runner.loop(max_wakes=1)
        self.assertEqual(client.driver_calls, 1)
        self.assertIn("alarm opened: restarts", client.last_view)
        self.assertEqual([row["name"] for row in open_alarms(runner.paths)], ["restarts"])

    def test_set_option_goes_through_the_organisms_tuning_as_the_driver(self) -> None:
        moves = [{"do": "set_option", "args": {"option": "exam_every", "value": 7}, "reason": "exams too often"},
                 {"do": "set_option", "args": {"option": "busy_floor_lanes", "value": 8}, "reason": "faster"}]
        runner = steered_runner(self, DriverClient([text_of(answer(interventions=moves))]), {"steer": {"driver_every": 1}})
        runner.loop(max_wakes=1)
        options = read_options(runner.paths.options)
        self.assertEqual(options.get("exam_every"), 7)
        self.assertNotIn("busy_floor_lanes", options, "an owner limit is never set by the Driver")
        moved = {row["option"]: row["who"] for row in runner.org.dynamics().tuning.status()}
        self.assertEqual(moved["exam_every"], "driver")

    def test_a_raising_driver_never_stops_the_wake_loop(self) -> None:
        runner = steered_runner(self, DriverClient(), {"steer": {"driver_every": 1}})
        with mock.patch("core.driver.Driver.run", side_effect=RuntimeError("driver exploded")):
            self.assertEqual(runner.loop(max_wakes=3), 0)
        self.assertEqual(len(runner.org.journal.history.tail(10)), 3)


class DashboardPanelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.client = DriverClient([text_of(answer(direction={"text": "<script>alert(1)</script> go", "expires_after_wakes": 9}))])
        self.runner = steered_runner(self, self.client, STEER)
        self.org = self.runner.org
        self.board = Dashboard(self.org, port=0)
        self.board.start()
        self.addCleanup(self.board.stop)
        self.host = f"127.0.0.1:{self.board.port}"

    def post(self, path: str, body: object, origin: str | None = None, token: str | None = None) -> int:
        data = json.dumps(body).encode()
        head = (f"POST {path} HTTP/1.1\r\nHost: {self.host}\r\nOrigin: {origin or 'http://' + self.host}\r\n{owner_cookie_line(self.board)}"
                f"X-Organism-Token: {self.board.token if token is None else token}\r\nContent-Type: application/json\r\n"
                f"Content-Length: {len(data)}\r\nConnection: close\r\n\r\n")
        return raw_request(self.board.port, head.encode() + data)[0]

    def test_home_status_carries_every_panel_before_and_after_a_run(self) -> None:
        status = build_status(self.org, ChatThread(self.org.paths.chat, 10))
        self.assertEqual(status["driver"]["position"], "no road yet")  # type: ignore[index]
        self.assertIsNone(status["speed"]["tokens_per_second"])  # type: ignore[index]
        self.runner.loop(max_wakes=2)
        status = build_status(self.org, ChatThread(self.org.paths.chat, 10))
        driver = status["driver"]
        self.assertIn("<script>alert(1)</script> go", driver["directive"])  # type: ignore[index]
        self.assertIn("working on: first passing check", driver["position"])  # type: ignore[index]
        self.assertTrue(status["loops"] and status["drives"]["drives"])  # type: ignore[index]
        self.assertEqual(status["speed"]["wakes_measured"], 2)  # type: ignore[index]
        self.assertEqual(status["alarms"], [])

    def test_home_page_has_the_panels_and_renders_them_as_text(self) -> None:
        page = raw_request(self.board.port, f"GET / HTTP/1.1\r\nHost: {self.host}\r\n{owner_cookie_line(self.board)}Connection: close\r\n\r\n".encode())[1].decode()
        for panel in ("<h2>Driver</h2>", "<h2>Drives</h2>", "<h2>Loops</h2>", "<h2>Speed</h2>", 'id="alarms"'):
            self.assertIn(panel, page)
        self.assertNotIn("innerHTML", page)
        self.assertNotIn("\u2014", page)
        self.assertNotIn("\u2013", page)

    def test_settings_lists_self_tuned_options_with_a_lock_that_needs_the_token(self) -> None:
        page = render_settings(self.org, self.board.token)
        self.assertIn('data-lock="exam_every"', page)
        self.assertIn("busy_floor_lanes", page)
        self.assertEqual(self.post("/api/tuning/lock", {"option": "exam_every", "locked": True}, origin="http://evil.example"), 403)
        self.assertEqual(self.post("/api/tuning/lock", {"option": "exam_every", "locked": True}, token="wrong"), 403)
        self.assertEqual(self.post("/api/tuning/lock", {"option": "nonsense", "locked": True}), 400)
        self.assertEqual(self.post("/api/tuning/lock", {"option": "exam_every", "locked": True}), 200)
        locked = {row["option"]: row["locked"] for row in self.org.dynamics().tuning.status()}
        self.assertTrue(locked["exam_every"])
        self.assertIn("Unlock", render_settings(self.org, self.board.token))

    def test_tuning_reasons_are_escaped_on_the_settings_page(self) -> None:
        tuning = self.org.dynamics().tuning
        with mock.patch.object(type(tuning), "status", return_value=[
                {"option": "<b>x</b>", "value": "<i>v</i>", "last_change": 3, "who": "core", "reason": "<script>bad()</script>", "locked": False}]):
            page = render_settings(self.org, "")
        self.assertNotIn("<script>bad()", page)
        self.assertIn("&lt;script&gt;bad()&lt;/script&gt;", page)
        self.assertNotIn("<b>x</b>", page)


if __name__ == "__main__":
    unittest.main()
