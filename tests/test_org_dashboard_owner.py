"""The dashboard's owner key (DESIGN.md section 11): every route, GET and POST, needs the owner cookie, and the
only way to get it is a single-use ticket made by `runner.py open`. The organism's own browser runs on the same
computer, so without the cookie it must see nothing and change nothing."""

from __future__ import annotations

import contextlib
import dataclasses
import io
import json
import logging
import time
import unittest
import urllib.parse
from unittest import mock

from org_helpers import ScriptedClient, make_runner
from test_org_wakefix_dashboard import raw_request

from core import owner_key, winproc
from core.dashboard import _ACTIONS, Dashboard
from core.dashboard_pages import PAGE_POLL_HEADER
from core.owner_key import OWNER_COOKIE, PageWait, issue_ticket, load_owner_key, read_page_record
from core.runner import dashboard_for_owner, main

GET_ROUTES = ("/", "/settings", "/journal", "/api/status", "/api/journal", "/api/journal?before=0:5", "/api/outbox?name=digest.md",
              "/nowhere")
PAGE_ROUTES = ("/", "/journal", "/settings")
REFUSAL = "This dashboard opens from the Trident Organism icon on the Desktop."
STATUS_FIELDS = ("objective", "permissions", "uptime_s", "journal", "lane_cap")


class OwnerCase(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = make_runner(self, ScriptedClient())
        self.org = self.runner.org
        self.paths = self.org.paths
        self.board = Dashboard(self.org, port=0)
        self.board.start()
        self.addCleanup(self.board.stop)
        self.host = f"127.0.0.1:{self.board.port}"

    def send(self, method: str, path: str, cookie: str | None = None, body: object = None, *, page_poll: bool = False) -> tuple[int, str, str]:
        """(status, head, body) of one request from the dashboard's own page, with cookie as the owner cookie's value.
        page_poll marks the request as the current page script's status poll (PAGE_POLL_HEADER)."""
        data = json.dumps(body or {}).encode() if method == "POST" else b""
        lines = [f"{method} {path} HTTP/1.1", f"Host: {self.host}", f"Origin: http://{self.host}", f"X-Organism-Token: {self.board.token}",
                 "Content-Type: application/json", f"Content-Length: {len(data)}", "Connection: close"]
        if cookie is not None:
            lines.append(f"Cookie: {OWNER_COOKIE}={cookie}")
        if page_poll:
            lines.append(f"{PAGE_POLL_HEADER}: 1")
        status, raw = raw_request(self.board.port, ("\r\n".join(lines) + "\r\n\r\n").encode() + data)
        head, _, text = raw.decode("utf-8").partition("\r\n\r\n")
        return status, head, text

    def assert_refused(self, answer: tuple[int, str, str]) -> None:
        status, _, text = answer
        self.assertEqual(status, 403)
        self.assertIn(REFUSAL, text)
        self.assertNotIn(self.board.token, text)
        self.assertNotIn(self.board.owner_key, text)
        for field in STATUS_FIELDS:
            self.assertNotIn(field, text)

    def ticket_path(self, ticket: str) -> str:
        return f"/owner?ticket={urllib.parse.quote(ticket)}"


class CookieTests(OwnerCase):
    def test_without_the_cookie_every_route_is_refused_and_shows_nothing(self) -> None:
        (self.paths.body / "outbox" / "digest.md").write_text("the owner's report", encoding="utf-8")
        for path in GET_ROUTES:
            self.assert_refused(self.send("GET", path))
        for path in sorted(_ACTIONS):
            self.assert_refused(self.send("POST", path, body={"confirm": True, "text": "hello", "membrane": "sealed"}))
        self.assertFalse(self.paths.stop_flag.exists())
        self.assertFalse(self.paths.shutdown_flag.exists())
        self.assertEqual(self.board.thread.recent(10), [])

    def test_a_wrong_or_malformed_cookie_is_refused(self) -> None:
        for cookie in ("wrong", self.board.owner_key[:-1], self.board.owner_key + "0", '"; x=', ""):
            self.assert_refused(self.send("GET", "/api/status", cookie=cookie))
            self.assert_refused(self.send("POST", "/api/pause", cookie=cookie))
        self.assertFalse(self.paths.stop_flag.exists())

    def test_with_the_cookie_the_routes_answer_and_never_show_the_key_or_a_ticket(self) -> None:
        ticket = issue_ticket(self.paths.owner_ticket)
        key = self.board.owner_key
        (self.paths.body / "outbox" / "digest.md").write_text("the owner's report", encoding="utf-8")
        for path in ("/", "/settings", "/journal", "/api/status", "/api/journal", "/api/outbox?name=digest.md"):
            status, _, text = self.send("GET", path, cookie=key)
            self.assertEqual(status, 200, path)
            self.assertNotIn(key, text)
            self.assertNotIn(ticket, text)
        self.assertEqual(self.send("POST", "/api/pause", cookie=key)[0], 200)
        self.assertTrue(self.paths.stop_flag.exists())


class TicketTests(OwnerCase):
    def test_a_valid_ticket_sets_the_cookie_once(self) -> None:
        ticket = issue_ticket(self.paths.owner_ticket)
        status, head, _ = self.send("GET", self.ticket_path(ticket))
        self.assertEqual(status, 303)
        headers = dict(line.split(": ", 1) for line in head.split("\r\n")[1:])
        self.assertEqual(headers["Location"], "/")
        cookie = headers["Set-Cookie"]
        self.assertTrue(cookie.startswith(f"{OWNER_COOKIE}={self.board.owner_key};"), cookie)
        for attribute in ("HttpOnly", "SameSite=Strict", "Path=/", "Max-Age=31536000"):
            self.assertIn(attribute, cookie)
        self.assert_refused(self.send("GET", self.ticket_path(ticket)))
        self.assertEqual(self.send("GET", "/", cookie=self.board.owner_key)[0], 200)

    def test_wrong_expired_and_missing_tickets_get_the_same_refusal(self) -> None:
        missing = self.send("GET", self.ticket_path("anything"))
        self.assert_refused(missing)
        self.assert_refused(self.send("GET", "/owner"))
        ticket = issue_ticket(self.paths.owner_ticket)
        wrong = self.send("GET", self.ticket_path(ticket + "x"))
        self.assertEqual(wrong[2], missing[2])
        self.assertFalse(self.paths.owner_ticket.exists(), "a wrong ticket still uses up the ticket file")
        self.assert_refused(self.send("GET", self.ticket_path(ticket)))
        stale = issue_ticket(self.paths.owner_ticket, clock=lambda: time.time() - 61)
        expired = self.send("GET", self.ticket_path(stale))
        self.assertEqual(expired[2], missing[2])
        self.assertFalse(self.paths.owner_ticket.exists())

    def test_the_ticket_file_does_not_hold_the_ticket(self) -> None:
        ticket = issue_ticket(self.paths.owner_ticket)
        stored = self.paths.owner_ticket.read_bytes()
        self.assertNotIn(ticket.encode(), stored)
        self.assertNotIn(ticket.encode("utf-16-le"), stored)


class OpenCommandTests(OwnerCase):
    def open_command(self, *arguments: str) -> tuple[int, str]:
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            code = main(["open", *arguments], paths=self.paths)
        return code, output.getvalue().strip()

    def test_open_print_gives_a_url_the_dashboard_accepts_once(self) -> None:
        (self.paths.state / "options.json").write_text(json.dumps({"dashboard_port": 18999}), encoding="utf-8")
        with mock.patch("webbrowser.open") as browse:
            code, url = self.open_command("--print")
        browse.assert_not_called()
        self.assertEqual(code, 0)
        parts = urllib.parse.urlsplit(url)
        self.assertEqual((parts.scheme, parts.hostname, parts.port, parts.path), ("http", "127.0.0.1", 18999, "/owner"))
        self.assertEqual(self.send("GET", f"{parts.path}?{parts.query}")[0], 303)
        self.assert_refused(self.send("GET", f"{parts.path}?{parts.query}"))

    def test_open_hands_the_url_to_the_default_browser(self) -> None:
        with mock.patch("webbrowser.open", return_value=True) as browse:
            code, printed = self.open_command()
        self.assertEqual((code, printed), (0, ""))
        url = browse.call_args.args[0]
        self.assertIn("/owner?ticket=", url)
        self.assertEqual(self.send("GET", url[url.index("/owner"):])[0], 303)


class PagePresenceTests(OwnerCase):
    """An owner page that polls is noted, so start.ps1's `open --if-none` opens no second window after a restart."""

    def fake_wait(self, listen_s: float = 5.0, poll_s: float = 10.0) -> PageWait:
        """A wait on a clock that moves only when it sleeps: no real sleeping in tests."""
        now = [1000.0]
        return PageWait(listen_s=listen_s, poll_s=poll_s, clock=lambda: now[0], sleep=lambda seconds: now.__setitem__(0, now[0] + seconds))

    def open_on(self, port: int, *, if_none: bool, browse: bool = False, wait: PageWait | None = None) -> tuple[int, str, mock.Mock]:
        settings = dataclasses.replace(self.org.settings, dashboard=dataclasses.replace(self.org.settings.dashboard, port=port))
        output = io.StringIO()
        with mock.patch("webbrowser.open", return_value=True) as opened, contextlib.redirect_stdout(output):
            code = dashboard_for_owner(self.paths, settings, not browse, if_none=if_none, wait=wait or self.fake_wait())
        return code, output.getvalue().strip(), opened

    def isolate_logging(self) -> None:
        """Lets configure_logging install its handlers for this test only, then closes them (the log sits in a temp
        folder), and lifts the organism logger's test silence (org_helpers) for the same span."""
        root, organism = logging.getLogger(), logging.getLogger("organism")
        saved_handlers, saved_root_level, saved_organism_level = root.handlers[:], root.level, organism.level
        root.handlers = []
        organism.setLevel(logging.NOTSET)

        def restore() -> None:
            for handler in root.handlers:
                handler.close()
            root.handlers, root.level = saved_handlers, saved_root_level
            organism.setLevel(saved_organism_level)

        self.addCleanup(restore)

    def test_a_marked_poll_with_the_cookie_records_the_page_and_one_without_the_cookie_does_not(self) -> None:
        record = read_page_record(self.paths.dashboard_page)
        self.assertIsNotNone(record["started"])
        self.assertIsNone(record["polled"])
        self.assert_refused(self.send("GET", "/api/status", page_poll=True))
        self.assertIsNone(read_page_record(self.paths.dashboard_page)["polled"])
        status, _, text = self.send("GET", "/api/status", cookie=self.board.owner_key, page_poll=True)
        self.assertEqual(json.loads(text)["board_start"], self.board.start_id)
        polled = read_page_record(self.paths.dashboard_page)["polled"]
        self.assertGreaterEqual(polled, record["started"])

    def test_an_unmarked_poll_is_answered_but_is_not_an_open_page(self) -> None:
        status, _, text = self.send("GET", "/api/status", cookie=self.board.owner_key)  # an older build's page script
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(text)["board_start"], self.board.start_id)
        self.assertIsNone(read_page_record(self.paths.dashboard_page)["polled"])
        code, url, _ = self.open_on(self.board.port, if_none=True)
        self.assertEqual(code, 0)
        self.assertIn("/owner?ticket=", url)

    def test_the_served_page_scripts_mark_their_status_polls(self) -> None:
        for path in PAGE_ROUTES:
            page = self.send("GET", path, cookie=self.board.owner_key)[2]
            self.assertIn(f"fetch('/api/status', {{cache: 'no-store', headers: {{'{PAGE_POLL_HEADER}': '1'}}}})", page)

    def test_if_none_opens_nothing_while_a_page_of_this_start_polls(self) -> None:
        self.send("GET", "/api/status", cookie=self.board.owner_key, page_poll=True)
        code, printed, opened = self.open_on(self.board.port, if_none=True, browse=True)
        self.assertEqual(code, 0)
        self.assertIn("already open", printed)
        opened.assert_not_called()
        self.assertFalse(self.paths.owner_ticket.exists())

    def test_if_none_opens_when_no_page_polled_since_this_start(self) -> None:
        self.send("GET", "/api/status", cookie=self.board.owner_key, page_poll=True)
        newer = Dashboard(self.org, port=0)  # a later start of the dashboard: the earlier page poll does not count
        newer.start()
        self.addCleanup(newer.stop)
        code, url, _ = self.open_on(newer.port, if_none=True)
        self.assertEqual(code, 0)
        self.assertIn("/owner?ticket=", url)
        self.assertTrue(self.paths.owner_ticket.exists())

    def test_if_none_opens_the_window_anyway_and_logs_why_when_the_dashboard_never_listens(self) -> None:
        self.isolate_logging()
        never = dataclasses.replace(self.fake_wait(listen_s=1.0), listening=lambda port: False)
        code, printed, opened = self.open_on(self.board.port, if_none=True, browse=True, wait=never)
        self.assertEqual(code, 0)
        opened.assert_called_once()
        self.assertIn("/owner?ticket=", opened.call_args.args[0])
        self.assertIn("did not answer", printed)
        logged = (self.paths.logs / "organism.log").read_text(encoding="utf-8")
        self.assertIn("did not answer", logged)
        self.assertIn("Desktop", logged)

    def test_plain_open_always_issues_a_ticket(self) -> None:
        self.send("GET", "/api/status", cookie=self.board.owner_key, page_poll=True)
        code, url, _ = self.open_on(self.board.port, if_none=False)
        self.assertEqual(code, 0)
        self.assertIn("/owner?ticket=", url)

    def test_the_pages_carry_this_start(self) -> None:
        for path in PAGE_ROUTES:
            self.assertIn(f'<meta name="board-start" content="{self.board.start_id}">', self.send("GET", path, cookie=self.board.owner_key)[2])


class KeyAtRestTests(OwnerCase):
    def test_the_key_file_holds_no_plain_key_and_survives_a_restart(self) -> None:
        key = self.board.owner_key
        self.assertRegex(key, r"^[0-9a-f]{64}$")
        stored = self.paths.owner_key.read_bytes()
        for plain in (key.encode(), key.upper().encode(), key.encode("utf-16-le"), bytes.fromhex(key)):
            self.assertNotIn(plain, stored)
        self.assertEqual(load_owner_key(self.paths.owner_key), key)
        other = Dashboard(self.org, port=0)
        self.addCleanup(other.stop)
        self.assertEqual(other.owner_key, key)

    def test_dpapi_round_trip_is_real(self) -> None:
        secret = b"owner key round trip"
        blob = winproc.protect_for_user(secret)
        self.assertNotIn(secret, blob)
        self.assertEqual(winproc.unprotect_for_user(blob), secret)
        with self.assertRaises(OSError):
            winproc.unprotect_for_user(b"not a protected blob")

    def test_a_dpapi_failure_keeps_a_key_in_memory_only(self) -> None:
        path = self.paths.state / "other_key.bin"
        with mock.patch.object(owner_key.winproc, "protect_for_user", side_effect=OSError("DPAPI unavailable")), \
                self.assertLogs("organism.owner_key", "WARNING") as logged:
            key = load_owner_key(path)
        self.assertRegex(key, r"^[0-9a-f]{64}$")
        self.assertFalse(path.exists())
        self.assertEqual(len(logged.output), 1)
        self.assertIn("memory", logged.output[0])

    def test_an_unreadable_key_file_is_replaced(self) -> None:
        path = self.paths.state / "broken_key.bin"
        path.write_bytes(b"not a protected blob")
        with self.assertLogs("organism.owner_key", "WARNING"):
            key = load_owner_key(path)
        self.assertEqual(load_owner_key(path), key)


if __name__ == "__main__":
    unittest.main()
