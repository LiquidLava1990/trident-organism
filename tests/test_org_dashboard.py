"""Dashboard: Origin guard, escaping, status bounded by caps, the full journal and whole outbox files; chat responder
reply and queue_work."""

from __future__ import annotations

import ctypes
import http.client
import json
import os
import re
import time
import tracemalloc
import unittest
import urllib.parse
from collections.abc import Iterable
from unittest import mock

from org_helpers import ScriptedClient, make_runner, tool

from core import dashboard, dashboard_pages, world
from core.dashboard import PAGE, Dashboard, build_status, render_settings
from core.dashboard_pages import SETTINGS_PAGE
from core.install import sandbox_findings
from core.owner_key import OWNER_COOKIE
from core.vitals import unread_inbox
from core.wake import ChatResponder, ChatThread


class DashboardCase(unittest.TestCase):
    """A started dashboard on a free port and requests to it carrying the owner cookie; holds no tests itself."""

    def setUp(self) -> None:
        self.runner = make_runner(self, ScriptedClient())
        self.org = self.runner.org
        self.board = Dashboard(self.org, port=0)
        self.board.start()
        self.addCleanup(self.board.stop)

    def request(self, method: str, path: str, body: object = None, origin: str | None = "own", host: str | None = None) -> tuple[int, str]:
        status, data, _ = self.exchange(method, path, body, origin, host)
        return status, data

    def exchange(self, method: str, path: str, body: object = None, origin: str | None = "own",
                 host: str | None = None) -> tuple[int, str, str]:
        """(status, body, Content-Type) of one request carrying the owner cookie."""
        connection = http.client.HTTPConnection("127.0.0.1", self.board.port, timeout=10)
        headers = {"Content-Type": "application/json", "Host": host or f"127.0.0.1:{self.board.port}",
                   "Cookie": f"{OWNER_COOKIE}={self.board.owner_key}"}
        if origin is not None:
            headers["Origin"] = f"http://127.0.0.1:{self.board.port}" if origin == "own" else origin
        if method == "POST":
            headers["X-Organism-Token"] = self.board.token
        connection.request(method, path, body=json.dumps(body or {}) if method == "POST" else None, headers=headers)
        response = connection.getresponse()
        data = response.read().decode("utf-8")
        connection.close()
        return response.status, data, response.getheader("Content-Type", "")


class DashboardHttpTests(DashboardCase):
    def test_the_status_says_how_long_the_current_wake_has_run_apart_from_uptime(self) -> None:
        self.org.live.update(state="sleeping")
        self.assertIsNone(json.loads(self.request("GET", "/api/status")[1])["wake_s"])
        self.org.live.update(state="waking", wake=3, wake_started=time.time() - 120)
        status = json.loads(self.request("GET", "/api/status")[1])
        self.assertTrue(118 <= status["wake_s"] <= 130, status["wake_s"])
        self.assertIn("status.wake_s", self.request("GET", "/")[1])

    def test_the_journal_route_pages_back_and_refuses_a_bad_cursor(self) -> None:
        write_history(self.org, range(1, 21))
        status, data = self.request("GET", "/api/journal")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), dashboard.journal_page(self.org, None))
        for before in ("abc", "0", "2:0", "0:", "0:-3", "0:1.5", "0:%C2%B2", "", "0:999999999"):
            status, data = self.request("GET", f"/api/journal?before={before}")
            self.assertEqual(status, 400, before)
            self.assertIn("reload the journal", json.loads(data)["error"], before)

    def test_the_journal_page_is_served_with_its_tab_current_and_every_placeholder_filled(self) -> None:
        status, page, content_type = self.exchange("GET", "/journal")
        self.assertEqual(status, 200)
        self.assertTrue(content_type.startswith("text/html"), content_type)
        self.assertIn('<a href="/journal" aria-current="page">Journal</a>', page)
        self.assertNotIn("@@", page)
        self.assertIn(f'<meta name="board-start" content="{self.board.start_id}">', page)
        self.assertIn('id="journal-full"', page)

    def test_a_whole_outbox_file_is_read_by_its_listed_name_only(self) -> None:
        outbox = self.org.paths.body / "outbox"
        (outbox / "digest.md").write_text("a" * 5000, encoding="utf-8")
        (outbox / "short.md").write_text("hi", encoding="utf-8")
        (outbox / "folder").mkdir()
        (outbox / "folder" / "inner.md").write_text("inside", encoding="utf-8")
        listed = {entry["name"]: entry for entry in json.loads(self.request("GET", "/api/status")[1])["outbox"]}
        self.assertEqual((len(listed["digest.md"]["text"]), listed["digest.md"]["cut"]), (dashboard.OUTBOX_PREVIEW_CHARS, True))
        self.assertEqual((listed["short.md"]["text"], listed["short.md"]["cut"]), ("hi", False))
        status, data = self.request("GET", "/api/outbox?name=digest.md")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(data), {"name": "digest.md", "text": "a" * 5000, "cut": False})
        for name in ("nothing.md", "folder", "folder/inner.md", "folder\\inner.md", "../outbox/digest.md", "..\\outbox\\digest.md", ".."):
            status, data = self.request("GET", "/api/outbox?name=" + urllib.parse.quote(name, safe=""))
            self.assertEqual(status, 404, name)
            self.assertIn("error", json.loads(data))
        for query in ("", "?name=", "?other=digest.md"):
            self.assertEqual(self.request("GET", "/api/outbox" + query)[0], 400, query)
        with mock.patch.object(dashboard, "OUTBOX_FULL_BYTES", 100):
            answer = json.loads(self.request("GET", "/api/outbox?name=digest.md")[1])
        self.assertEqual((answer["text"], answer["cut"]), ("a" * 100, True))

    def test_the_cut_flag_counts_characters_whatever_their_bytes(self) -> None:
        """One read of 4 bytes per character plus one tells a longer file apart, for any text, even broken UTF-8."""
        limit = dashboard.OUTBOX_PREVIEW_CHARS
        wide = chr(0x1F600)  # four bytes in UTF-8
        cases = {
            "ascii_exact.md": ("a" * limit).encode(), "ascii_over.md": ("a" * (limit + 1)).encode(),
            "wide_exact.md": (wide * limit).encode(), "wide_over.md": (wide * (limit + 1)).encode(),
            "mixed_over.md": ("é" * 700 + wide * 700 + "a" * 601).encode(),
            "broken_exact.md": b"\xff" * limit, "broken_over.md": b"\xff" * (limit + 1),
        }
        for name, data in cases.items():
            (self.org.paths.body / "outbox" / name).write_bytes(data)
        listed = {entry["name"]: entry for entry in dashboard._outbox(self.org)}
        for name, data in cases.items():
            whole = data.decode("utf-8", errors="replace")
            self.assertEqual((listed[name]["text"], listed[name]["cut"]), (whole[:limit], len(whole) > limit), name)
            self.assertEqual(listed[name]["cut"], name.endswith("_over.md"), name)

    def test_hostile_outbox_names_are_never_found(self) -> None:
        outbox = self.org.paths.body / "outbox"
        (outbox / "digest.md").write_text("the report", encoding="utf-8")
        for name in ("Digest.md", "DIGEST.MD", "digest.md.", "digest.md ", "digest.md::$DATA", "digest.md:$DATA", "CON", "nul",
                     "NUL.md", "digest.md/", "/digest.md", "\\digest.md", "digest.md\x00"):
            status, data = self.request("GET", "/api/outbox?name=" + urllib.parse.quote(name, safe=""))
            self.assertEqual(status, 404, repr(name))
            self.assertNotIn("the report", data, repr(name))
        self.assertEqual(self.request("GET", "/api/outbox?name=digest.md")[0], 200)

    def test_a_short_name_of_an_outbox_file_is_never_found(self) -> None:
        long_file = self.org.paths.body / "outbox" / "a_very_long_report_name.md"
        long_file.write_text("the report", encoding="utf-8")
        short = short_name(long_file)
        if short is None or short == long_file.name:
            self.skipTest("this volume makes no 8.3 short names, so there is no short form to try")
        self.assertEqual(self.request("GET", "/api/outbox?name=" + urllib.parse.quote(short, safe=""))[0], 404)

    def test_a_junction_in_the_outbox_is_never_listed_or_read(self) -> None:
        if os.name != "nt":
            self.skipTest("directory junctions exist only on Windows")
        from test_org_integrity_helpers import make_junction
        target = self.org.paths.root / "outside"
        target.mkdir()
        (target / "secret.md").write_text("outside the body", encoding="utf-8")
        make_junction(self.org.paths.body / "outbox" / "linked", target)
        self.assertNotIn("linked", [entry["name"] for entry in dashboard._outbox(self.org)])
        for name in ("linked", "linked/secret.md", "linked\\secret.md"):
            status, data = self.request("GET", "/api/outbox?name=" + urllib.parse.quote(name, safe=""))
            self.assertEqual(status, 404, name)
            self.assertNotIn("outside the body", data, name)

    def test_home_settings_and_status_answer_as_before(self) -> None:
        for path in ("/", "/settings", "/api/status"):
            status, _, content_type = self.exchange("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue(content_type.startswith("application/json" if path.startswith("/api") else "text/html"), path)
        self.assertEqual(self.request("GET", "/nowhere")[0], 404)

    def test_status_and_page_answer(self) -> None:
        status, data = self.request("GET", "/api/status")
        self.assertEqual(status, 200)
        self.assertIn("permissions", json.loads(data))
        self.assertEqual(self.request("GET", "/")[0], 200)

    def test_post_rejects_a_foreign_origin_or_host(self) -> None:
        self.assertEqual(self.request("POST", "/api/pause", origin="http://evil.example")[0], 403)
        self.assertEqual(self.request("POST", "/api/pause", origin=None)[0], 403)
        self.assertEqual(self.request("POST", "/api/pause", host="evil.example")[0], 403)
        self.assertFalse(self.org.paths.stop_flag.exists())
        self.assertEqual(self.request("POST", "/api/pause")[0], 200)
        self.assertTrue(self.org.paths.stop_flag.exists())
        self.assertEqual(self.request("POST", "/api/resume")[0], 200)
        self.assertFalse(self.org.paths.stop_flag.exists())

    def test_page_escapes_body_text(self) -> None:
        self.org.paths.objective_canonical.write_text("<script>alert('x')</script> & more", encoding="utf-8")
        (self.org.paths.body / "outbox" / "note.md").write_text("<img src=x onerror=alert(1)>", encoding="utf-8")
        page = self.request("GET", "/")[1]
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;script&gt;alert(&#x27;x&#x27;)&lt;/script&gt; &amp; more", page)
        self.assertNotIn("onerror=alert", page)
        self.assertNotIn("innerHTML", page)

    def test_options_are_validated(self) -> None:
        status, data = self.request("POST", "/api/options", {"max_lanes": 99})
        self.assertEqual(status, 400)
        self.assertIn("1 to 64", data)
        self.assertEqual(self.request("POST", "/api/options", {"max_lanes": 4})[0], 200)

    def test_an_owner_option_write_or_reset_is_logged_for_the_rsi_gauge(self) -> None:
        """P-57 F11: the RSI gauge flags the epoch an owner change falls in; a refused write changes nothing."""
        from core.owner_changes import owner_changes
        self.request("POST", "/api/options", {"max_lanes": 99})
        self.assertEqual(owner_changes(self.org.paths, 5_000_000), [])
        self.request("POST", "/api/options", {"max_lanes": 4})
        self.request("POST", "/api/options", {"max_lanes": 4})
        self.request("POST", "/api/options/reset", {"name": "max_lanes"})
        self.assertEqual([what for _, what in owner_changes(self.org.paths, 5_000_000)],
                         ["options set: max_lanes", "option reset: max_lanes"])

    def test_shutdown_needs_confirmation(self) -> None:
        self.assertEqual(self.request("POST", "/api/shutdown", {})[0], 400)
        self.assertFalse(self.org.paths.shutdown_flag.exists())
        self.assertEqual(self.request("POST", "/api/shutdown", {"confirm": True})[0], 200)
        self.assertTrue(self.org.paths.shutdown_flag.exists())

    def test_chat_post_gets_a_reply_in_the_thread(self) -> None:
        self.org.client = ScriptedClient([tool("reply", text="hello owner")])
        self.assertEqual(self.request("POST", "/api/chat", {"text": "hi"})[0], 202)
        deadline = time.monotonic() + 10
        while time.monotonic() < deadline and len(self.board.thread.recent(10)) < 2:
            time.sleep(0.05)
        self.assertEqual([entry["text"] for entry in self.board.thread.recent(10)], ["hi", "hello owner"])


    def test_thumbs_on_a_chat_answer_and_an_outbox_item_are_stored_and_guarded(self) -> None:
        self.board.thread.append("owner", "hi")
        self.board.thread.append("organism", "hello owner")
        answer = self.board.thread.recent(2)[-1]["id"]
        (self.org.paths.body / "outbox" / "note.md").write_text("a report", encoding="utf-8")
        self.assertEqual(self.request("POST", "/api/rate", {"kind": "chat", "id": answer, "rating": 1}, origin="http://evil.example")[0], 403)
        self.assertEqual(self.request("POST", "/api/rate", {"kind": "chat", "id": answer, "rating": 5})[0], 400)
        self.assertEqual(self.request("POST", "/api/rate", {"kind": "chat", "id": "c-none", "rating": 1})[0], 404)
        self.assertEqual(self.request("POST", "/api/rate", {"kind": "chat", "id": answer, "rating": 1})[0], 200)
        self.assertEqual(self.request("POST", "/api/rate", {"kind": "outbox", "id": "note.md", "rating": -1})[0], 200)
        rows = [json.loads(line) for line in (self.org.paths.state / "ratings.jsonl").read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(row["kind"], row["rating"], row["preview"]) for row in rows], [("chat", 1, "hello owner"), ("outbox", -1, "a report")])
        status = json.loads(self.request("GET", "/api/status")[1])
        self.assertEqual(status["ratings"], {f"chat:{answer}": 1, "outbox:note.md": -1})

    def test_home_shows_quarantine_and_the_world_per_family(self) -> None:
        status = json.loads(self.request("GET", "/api/status")[1])
        self.assertEqual((status["quarantine"]["entries"], status["quarantine"]["over_limit"]), (0, False))
        self.assertIn("graveyard", status["quarantine"])
        self.assertTrue(status["world"]["enabled"])
        self.assertEqual(set(status["world"]["families"]), set(world.families("practice")))
        self.assertIn("novelty", status["world"])


class ChatResponderTests(unittest.TestCase):
    def test_reply_and_queue_work(self) -> None:
        client = ScriptedClient([tool("queue_work", request="build a word counter in work/"), tool("reply", text="queued it")])
        org = make_runner(self, client).org
        thread = ChatThread(org.paths.chat, 50)
        ChatResponder(org, thread).respond("please build a word counter")
        self.assertEqual([(entry["role"], entry["text"]) for entry in thread.recent(10)],
                         [("owner", "please build a word counter"), ("organism", "queued it")])
        inbox = unread_inbox(org.paths.body, org.paths.inbox_seen)
        self.assertEqual(len(inbox), 1)
        self.assertIn("word counter", inbox[0].read_text(encoding="utf-8"))

    def test_chat_thread_is_bounded(self) -> None:
        org = make_runner(self, ScriptedClient()).org
        thread = ChatThread(org.paths.chat, 5)
        for number in range(20):
            thread.append("owner", f"message {number}")
        self.assertEqual([entry["text"] for entry in thread.recent(100)], [f"message {n}" for n in range(15, 20)])

    def test_responder_survives_a_raising_client(self) -> None:
        from org_helpers import RaisingClient
        org = make_runner(self, RaisingClient()).org
        thread = ChatThread(org.paths.chat, 50)
        ChatResponder(org, thread).respond("hello?")
        self.assertIn("failed", thread.recent(5)[-1]["text"])


class WarningTests(unittest.TestCase):
    def test_open_lan_is_the_owners_choice_and_not_a_warning(self) -> None:
        org = make_runner(self, ScriptedClient()).org
        thread = ChatThread(org.paths.chat, 5)
        org.live.update(selftest={"ok": True, "local_network_blocked": False})
        self.assertNotIn("warnings", build_status(org, thread))
        self.assertNotIn('id="warnings"', PAGE)

    def test_doctor_reports_the_lan_wall_command_only_when_needed(self) -> None:
        runner = make_runner(self, ScriptedClient())
        paths, settings = runner.paths, runner.org.settings
        paths.setup_marker.write_text(json.dumps({"root": str(paths.root), "selftest": {"inside_write_ok": True, "local_network_blocked": True}}), encoding="utf-8")
        findings = sandbox_findings(paths, settings)
        self.assertNotIn("lan_wall_command", findings)
        self.assertTrue(findings["starts_in_sandbox"]["python"])
        paths.setup_marker.write_text(json.dumps({"root": str(paths.root), "selftest": {"inside_write_ok": True, "local_network_blocked": False}}), encoding="utf-8")
        self.assertIsInstance(sandbox_findings(paths, settings)["lan_wall_command"], str)


SVG_NAMESPACE = "http://www.w3.org/2000/svg"
DASHES = (chr(0x2014), chr(0x2013))  # em dash and en dash, never on a page
TOP_LEVEL_NAME = re.compile(r"^(?:async\s+)?function\s+(\w+)\s*\(|^(?:const|let)\s+(\w+)\b", re.MULTILINE)


def all_pages() -> tuple[str, ...]:
    """Every owner page template: Home, Journal and Settings."""
    return PAGE, dashboard_pages.JOURNAL_PAGE, SETTINGS_PAGE


def write_history(org: object, wakes: Iterable[int], bad_after: int | None = None) -> None:
    """History rows for the given wakes, each with its own did, expect and next; after wake bad_after a row whose
    wake is not a number."""
    lines = []
    for wake in wakes:
        lines.append(json.dumps({"wake": wake, "time": "2026-11-26T10:00:00", "urge": "IMPROVE", "verdict": "KEPT",
                                 "reason": "r", "did": f"did {wake}", "expect": f"expect {wake}", "next": f"next {wake}"}) + "\n")
        if wake == bad_after:
            lines.append(json.dumps({"wake": "seven", "did": "a row without a wake number"}) + "\n")
    org.paths.history.write_text("".join(lines), encoding="utf-8")  # type: ignore[attr-defined]


def short_name(path: object) -> str | None:
    """The 8.3 short form of a file's name as Windows reports it, or None where there is none to ask for."""
    if os.name != "nt":
        return None
    buffer = ctypes.create_unicode_buffer(1024)
    if not ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer)):  # type: ignore[attr-defined]
        return None
    return buffer.value.replace("/", "\\").rsplit("\\", 1)[-1]


class JournalPageTests(unittest.TestCase):
    def test_each_row_is_shown_whole_with_its_cursor(self) -> None:
        org = make_runner(self, ScriptedClient()).org
        write_history(org, range(1, 4), bad_after=2)
        rows = dashboard.journal_page(org, None)["rows"]
        self.assertEqual([row["wake"] for row in rows], [3, "seven", 2, 1], "a row without a wake number is still a wake")
        self.assertEqual(set(rows[0]), set(dashboard.JOURNAL_FULL_FIELDS) | {"at"})
        self.assertEqual((rows[0]["expect"], rows[0]["next"]), ("expect 3", "next 3"))

    def test_an_empty_journal_is_one_page_with_nothing_more(self) -> None:
        org = make_runner(self, ScriptedClient()).org
        self.assertEqual(dashboard.journal_page(org, None), {"rows": [], "more": False})


class PageDesignTests(unittest.TestCase):
    """The owner's wording and layout rules, checked on the templates themselves."""

    def test_children_of_a_scrolling_card_never_shrink(self) -> None:
        """F27: flex-shrink squeezed 20 outbox files (overflow hidden, so no automatic minimum height) into the 520px
        scrolling box, 9 to 17 pixels each, and the box had nothing left to scroll."""
        self.assertIn(".scroll>*{flex-shrink:0}", dashboard_pages.STYLE)

    def test_home_links_to_the_full_journal_and_every_page_has_the_three_tabs(self) -> None:
        self.assertIn('<a class="linkish" href="/journal">Open Full Journal</a>', PAGE)
        for page in all_pages():
            nav = re.search(r'<nav class="tabs"[^>]*>(.*?)</nav>', page).group(1)  # type: ignore[union-attr]
            self.assertEqual(re.findall(r'href="([^"]+)"[^>]*>(\w+)</a>', nav), [("/", "Home"), ("/journal", "Journal"), ("/settings", "Settings")])

    def test_no_script_name_is_declared_twice_in_one_page(self) -> None:
        for page in (PAGE, dashboard_pages.JOURNAL_PAGE, SETTINGS_PAGE):
            names = [function or variable for function, variable in TOP_LEVEL_NAME.findall(page)]
            self.assertGreater(len(names), 20)
            self.assertEqual(sorted({name for name in names if names.count(name) > 1}), [])

    def test_the_journal_page_loads_older_wakes_and_shows_each_whole(self) -> None:
        page = dashboard_pages.JOURNAL_PAGE
        for text in ("/api/journal", "?before=", "IntersectionObserver", "Load Older Wakes", "This is the first wake the journal holds.",
                     "Expect", "Next", "startPolling(refresh, 5000)"):
            self.assertIn(text, page)
        self.assertIn(".entry.voided", page)  # the journal styles reach this page

    def test_home_offers_the_whole_of_a_cut_outbox_file(self) -> None:
        for text in ("Show Whole File", "Show Preview", "/api/outbox?name=", "encodeURIComponent(", "file.cut"):
            self.assertIn(text, PAGE)

    def test_buttons_and_headings_are_title_case(self) -> None:
        for words in ("Save Objective", "Shut Down", "Send", "Pause", "Resume"):
            self.assertIn(f">{words}<", PAGE)
        self.assertNotIn("Save objective", PAGE)
        self.assertNotIn("Shut down<", PAGE)

    def test_chat_comes_before_every_other_card(self) -> None:
        sections = re.findall(r"<section\b[^>]*>", PAGE)
        self.assertGreater(len(sections), 10)
        self.assertIn('id="chat-card"', sections[0])
        headings = [match.start() for match in re.finditer(r"<h2\b", PAGE)]
        self.assertEqual(headings[0], PAGE.index("<h2>Chat</h2>"))

    def test_placeholders_and_post_token_are_in_the_right_pages(self) -> None:
        meta = '<meta name="post-token" content="@@TOKEN@@">'
        for placeholder in (meta, "@@TOKEN@@", "@@OBJECTIVE@@"):
            self.assertIn(placeholder, PAGE)
        for placeholder in (meta, "@@TOKEN@@", "@@GROUPS@@"):
            self.assertIn(placeholder, SETTINGS_PAGE)
        self.assertNotIn("@@GROUPS@@", PAGE)
        self.assertNotIn("@@OBJECTIVE@@", SETTINGS_PAGE)

    def test_pages_load_nothing_from_the_network_and_never_build_markup(self) -> None:
        for page in all_pages():
            local = page.replace(SVG_NAMESPACE, "")
            self.assertNotIn("http://", local)
            self.assertNotIn("https://", local)
            self.assertNotIn("innerHTML", page)
            self.assertNotIn("outerHTML", page)
            self.assertNotIn("insertAdjacentHTML", page)
            for dash in DASHES:
                self.assertNotIn(dash, page)

    def test_pages_survive_a_restart_and_stop_without_the_owner_key(self) -> None:
        for page in all_pages():
            self.assertIn('<meta name="board-start" content="@@START@@">', page)
            self.assertIn('id="page-notice"', page)
            self.assertIn("Waiting for the organism to start", page)
            self.assertIn("This dashboard opens from the Trident Organism icon on the Desktop.", page)
            self.assertIn("response.status === 403", page)
            self.assertIn("status.board_start !== boardStart", page)
            self.assertIn("location.reload()", page)
            self.assertIn("clearInterval(", page)
            self.assertIn("startPolling(refresh,", page)
            self.assertNotIn("setInterval(refresh", page)

    def test_page_scripts_never_print_raw_json(self) -> None:
        for page in all_pages():
            self.assertEqual(page.count("JSON.stringify("), 1, "only the POST body builder may serialise")
            self.assertIn("body: JSON.stringify(", page)

    def test_driver_panel_says_when_the_next_run_comes(self) -> None:
        org = make_runner(self, ScriptedClient()).org
        driver = build_status(org, ChatThread(org.paths.chat, 5))["driver"]
        every = org.settings.steer.driver_every
        self.assertEqual((driver["driver_every"], driver["next_run_wake"]), (every, every))

    def test_one_dark_theme(self) -> None:
        self.assertNotIn("prefers-color-scheme", PAGE)
        for page in all_pages():
            self.assertIn("--page:#0a0d14", page)

    def test_rendered_settings_use_title_case_and_switches(self) -> None:
        org = make_runner(self, ScriptedClient()).org
        page = render_settings(org, "t")
        self.assertIn(">Reset<", page)
        self.assertNotIn("Reset to default", page)
        self.assertIn("Max Tokens per Reply", page)
        self.assertIn('role="switch"', page)
        self.assertIn('class="card group readonly"', page)
        for dash in DASHES:
            self.assertNotIn(dash, page)


class LiveUseTests(unittest.TestCase):
    def test_live_use_shows_loose_files_beside_tidy_at(self) -> None:
        """P-58 B4: the tidy point on the Settings page shows how many loose files the last vitals counted."""
        org = make_runner(self, ScriptedClient()).org
        org.vitals_log.append({"loose_files": 75})
        self.assertEqual(dashboard.live_use(org)["tidy_at"], "75 loose files now")
        self.assertIn("in use: 75 loose files now", render_settings(org))


class BoundedStatusTests(unittest.TestCase):
    def fill(self, org: object, count: int) -> None:
        record = {"wake": 0, "urge": "IMPROVE", "verdict": "KEPT", "label": "NEUTRAL", "reason": "r" * 200,
                  "did": "d" * 300, "score_after": "3/4", "model_calls": 9, "lane_seconds": 12.5}
        vitals = {"time": "t", "size_bytes": {"body": 1}, "ram": {"core_mb": 50.0}, "history": {}}
        lines = "".join(json.dumps(record | {"wake": n}) + "\n" for n in range(count))
        org.paths.history.write_text(lines, encoding="utf-8")  # type: ignore[attr-defined]
        org.paths.vitals_log.write_text("".join(json.dumps(vitals) + "\n" for _ in range(count)), encoding="utf-8")  # type: ignore[attr-defined]

    def measure(self, count: int) -> tuple[int, int]:
        org = make_runner(self, ScriptedClient()).org
        self.fill(org, count)
        thread = ChatThread(org.paths.chat, 50)
        tracemalloc.start()
        status = build_status(org, thread)
        peak = tracemalloc.get_traced_memory()[1]
        tracemalloc.stop()
        caps = org.settings.caps
        self.assertLessEqual(len(status["score_series"]), caps.chart_points)
        self.assertLessEqual(len(status["size_series"]), caps.vitals_rows)
        self.assertLessEqual(len(status["journal"]), caps.journal_rows)
        return len(json.dumps(status)), peak

    def test_status_stays_bounded_with_10000_wakes(self) -> None:
        small_size, small_peak = self.measure(1000)
        big_size, big_peak = self.measure(10000)
        self.assertLess(abs(big_size - small_size), small_size * 0.05)
        self.assertLess(big_peak, small_peak * 1.5 + 2_000_000)


if __name__ == "__main__":
    unittest.main()
