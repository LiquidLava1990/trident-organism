"""F28: the Journal view pages by position in the history file, never by wake number. A wake that dies before it gets
its number is recorded as wake 0, and a number can repeat, so a wake-number cursor stuck the view and hid rows.
Covers core.referee.lines_before and JsonlLog.page, the dashboard's /api/journal over them, and (where node is
installed) the page scripts' paging and outbox toggle run against a stubbed page."""

from __future__ import annotations

import io
import json
import os
import re
import shutil
import subprocess
import unittest
import urllib.parse
from pathlib import Path
from unittest import mock

from org_helpers import ScriptedClient, make_runner, temp_dir
from test_org_dashboard import DashboardCase

from core import dashboard, referee
from core.dashboard_pages import JOURNAL_PAGE, PAGE, SETTINGS_PAGE
from core.referee import JsonlLog, tail_lines


def old_tail_lines(path: Path, count: int, block: int = 65536) -> list[str]:
    """tail_lines as it was before F28, the oracle its rewrite must match on ordinary files."""
    if count <= 0:
        return []
    try:
        with path.open("rb") as handle:
            handle.seek(0, 2)
            position, data = handle.tell(), b""
            while position > 0 and data.count(b"\n") <= count:
                step = min(block, position)
                position -= step
                handle.seek(position)
                data = handle.read(step) + data
    except OSError:
        return []
    return [line for line in data.decode("utf-8", errors="replace").splitlines() if line.strip()][-count:]


def starts(data: bytes) -> list[int]:
    """The byte offset where each line of data starts."""
    return [0] + [index + 1 for index, byte in enumerate(data) if byte == 10 and index + 1 < len(data)]


class LinesBeforeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = temp_dir(self) / "log.jsonl"

    def write(self, data: bytes) -> list[int]:
        self.path.write_bytes(data)
        return starts(data)

    def test_missing_and_empty_files_hold_no_lines(self) -> None:
        self.assertEqual(referee.lines_before(self.path, None, 5), [])
        self.write(b"")
        self.assertEqual(referee.lines_before(self.path, None, 5), [])
        self.assertEqual(referee.lines_before(self.path, 0, 5), [])

    def test_lines_come_oldest_first_with_their_offsets_and_stop_at_the_end_given(self) -> None:
        at = self.write(b"a\nbb\nccc\n")
        self.assertEqual(referee.lines_before(self.path, None, 5), [(at[0], "a"), (at[1], "bb"), (at[2], "ccc")])
        self.assertEqual(referee.lines_before(self.path, None, 2), [(at[1], "bb"), (at[2], "ccc")])
        self.assertEqual(referee.lines_before(self.path, at[2], 5), [(at[0], "a"), (at[1], "bb")])
        self.assertEqual(referee.lines_before(self.path, at[1], 5), [(at[0], "a")])
        self.assertEqual(referee.lines_before(self.path, 0, 5), [])

    def test_an_end_inside_a_line_never_returns_its_fragment(self) -> None:
        at = self.write(b"a\nbb\nccc\n")
        for end in (at[2] + 1, at[2] + 2, at[2] + 3):
            self.assertEqual(referee.lines_before(self.path, end, 5), [(at[0], "a"), (at[1], "bb")], end)
        self.assertEqual(referee.lines_before(self.path, 1, 5), [], "the end sits just before the first newline")

    def test_an_end_past_the_file_is_refused(self) -> None:
        self.write(b"a\n")
        for end in (3, 100, -1):
            with self.assertRaises(ValueError):
                referee.lines_before(self.path, end, 5)

    def test_a_line_longer_than_a_block_comes_back_whole(self) -> None:
        long_line = "x" * 50
        at = self.write(f"a\n{long_line}\nb\n".encode())
        self.assertEqual(referee.lines_before(self.path, None, 2, block=8), [(at[1], long_line), (at[2], "b")])
        self.assertEqual(referee.lines_before(self.path, at[2], 1, block=8), [(at[1], long_line)])

    def test_blank_lines_are_skipped_and_never_count(self) -> None:
        data = b"a\n\n   \nnot json\nb\n"
        at = self.write(data)
        self.assertEqual(referee.lines_before(self.path, None, 3, block=4), [(at[0], "a"), (at[3], "not json"), (at[4], "b")])

    def test_tail_lines_matches_its_old_self_on_ordinary_files(self) -> None:
        files = [b"", b"a\n", b"a\nb\nc\n", b"a\nb\nc", b"a\r\nb\r\n", "été\n\U0001F600\n".encode(),
                 b"".join(json.dumps({"wake": n, "did": "d" * (n * 7)}).encode() + b"\n" for n in range(60))]
        for data in files:
            self.path.write_bytes(data)
            for count in (0, 1, 2, 5, 100):
                for block in (3, 64, 65536):
                    self.assertEqual(tail_lines(self.path, count, block), old_tail_lines(self.path, count, block), (data[:20], count, block))


class JsonlPageTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = temp_dir(self) / "history.jsonl"
        self.log = JsonlLog(self.path, 10_000_000)

    def fill(self, path: Path, wakes: range, extra: str = "") -> None:
        path.write_text("".join(json.dumps({"wake": wake}) + "\n" for wake in wakes) + extra, encoding="utf-8")

    def walk(self, count: int) -> tuple[list[object], list[str]]:
        """Every row from the newest on, each page asked for with the last cursor the one before gave."""
        wakes, cursors, before = [], [], None
        for _ in range(100):
            page = self.log.page(before, count)
            wakes += [row["wake"] for _, row in page.rows]
            cursors += [at for at, _ in page.rows]
            if not page.more:
                return wakes, cursors
            before = page.rows[-1][0]
        raise AssertionError("paging never ended")

    def test_pages_of_few_exact_and_many_rows(self) -> None:
        self.assertEqual((self.log.page(None, 3).rows, self.log.page(None, 3).more), ((), False))
        self.fill(self.path, range(1, 3))
        self.assertEqual(([row["wake"] for _, row in self.log.page(None, 3).rows], self.log.page(None, 3).more), ([2, 1], False))
        self.fill(self.path, range(1, 4))
        self.assertEqual(([row["wake"] for _, row in self.log.page(None, 3).rows], self.log.page(None, 3).more), ([3, 2, 1], False))
        self.fill(self.path, range(1, 8))
        self.assertEqual(self.walk(3)[0], [7, 6, 5, 4, 3, 2, 1])

    def test_lines_that_are_not_json_objects_are_skipped(self) -> None:
        self.path.write_text('{"wake": 1}\nnot json\n[1, 2]\n"text"\n\n{"wake": 2}\n', encoding="utf-8")
        self.assertEqual(self.walk(1)[0], [2, 1])

    def test_a_cursor_inside_a_line_gives_only_the_rows_before_that_line(self) -> None:
        self.fill(self.path, range(1, 4))
        third = self.log.page(None, 1).rows[0][0]
        file_number, offset = third.split(":")
        page = self.log.page(f"{file_number}:{int(offset) + 3}", 5)
        self.assertEqual([row["wake"] for _, row in page.rows], [2, 1])

    def test_a_bad_cursor_says_to_reload_the_journal(self) -> None:
        self.fill(self.path, range(1, 4))
        live = file_id(self.path)
        for cursor in ("", "x", "0", "0:", "2:0", "-1:0", "0:-1", "0:1.5", "0:²", "1:5", f"{live}:99999", f"{live}:-1", f"{live}x:0"):
            with self.assertRaises(ValueError) as caught:
                self.log.page(cursor, 3)
            self.assertIn("reload the journal", str(caught.exception), cursor)

    def test_paging_goes_on_into_the_rotated_backup_and_stops_at_its_start(self) -> None:
        self.fill(self.path.with_suffix(".1.jsonl"), range(1, 5))
        self.fill(self.path, range(5, 7))
        wakes, cursors = self.walk(3)
        self.assertEqual(wakes, [6, 5, 4, 3, 2, 1])
        live, backup = file_id(self.path), file_id(self.path.with_suffix(".1.jsonl"))
        self.assertEqual([cursor.split(":")[0] for cursor in cursors], [live, live, backup, backup, backup, backup])
        self.assertEqual((self.log.page(cursors[-1], 3).rows, self.log.page(cursors[-1], 3).more), ((), False))
        self.assertEqual(self.log.page(f"{live}:0", 2).rows[0][1]["wake"], 4, "the start of the live file leads into the backup")
        self.assertEqual([row["wake"] for _, row in self.log.page(f"{backup}:{cursors[3].split(':')[1]}", 5).rows], [2, 1],
                         "a cursor in the backup reads the backup only")

    def test_an_empty_backup_ends_the_paging(self) -> None:
        self.path.with_suffix(".1.jsonl").write_text("", encoding="utf-8")
        self.fill(self.path, range(1, 3))
        second_line = self.path.read_bytes().index(b"\n") + 1  # text mode on Windows writes CRLF, as append does
        live = file_id(self.path)
        self.assertEqual(self.walk(5), ([2, 1], [f"{live}:{second_line}", f"{live}:0"]))

    def test_appends_between_two_pages_do_not_shift_or_repeat_rows(self) -> None:
        self.fill(self.path, range(1, 7))
        first = self.log.page(None, 3)
        for wake in (7, 8):
            self.log.append({"wake": wake})
        second = self.log.page(first.rows[-1][0], 3)
        self.assertEqual([row["wake"] for _, row in second.rows], [3, 2, 1])
        newest = self.log.page(None, 3)
        self.assertEqual([row["wake"] for _, row in newest.rows], [8, 7, 6])
        self.assertEqual(newest.rows[2][0], first.rows[0][0], "a row keeps its cursor while rows are appended")


def file_id(path: Path) -> str:
    """The file identity a cursor names: the file index Windows keeps when the file is renamed."""
    return str(os.stat(path).st_ino)


def rotate(path: Path, record: dict[str, object]) -> None:
    """One append that rotates: past max_bytes 0 the live file becomes the backup, as JsonlLog.append does."""
    JsonlLog(path, 0).append(record)


class RotationTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = temp_dir(self) / "history.jsonl"
        self.log = JsonlLog(self.path, 10_000_000)
        for wake in range(1, 11):
            self.log.append({"wake": wake})

    def test_the_file_identity_is_real_and_survives_the_rename(self) -> None:
        before = file_id(self.path)
        self.assertNotEqual(before, "0")
        rotate(self.path, {"wake": 11})
        self.assertEqual(file_id(self.path.with_suffix(".1.jsonl")), before)
        self.assertNotEqual(file_id(self.path), before)

    def test_a_walk_continues_exactly_through_a_rotation(self) -> None:
        first = self.log.page(None, 3)
        second = self.log.page(first.rows[-1][0], 3)
        rotate(self.path, {"wake": 11, "did": "x" * 3000})
        rest, before = [], second.rows[-1][0]
        for _ in range(10):
            page = self.log.page(before, 3)
            rest += [row["wake"] for _, row in page.rows]
            if not page.more:
                break
            before = page.rows[-1][0]
        shown = [row["wake"] for _, row in first.rows + second.rows]
        self.assertEqual(shown + rest, list(range(10, 0, -1)), "no repeat, no gap, straight through what is now the backup")
        newest = self.log.page(None, 4)
        self.assertEqual([row["wake"] for _, row in newest.rows], [11, 10, 9, 8])
        self.assertEqual([at for at, _ in newest.rows[1:]], [at for at, _ in first.rows], "a row keeps its cursor across the rotation")

    def test_tail_reads_on_into_the_backup_after_a_rotation(self) -> None:
        """P-57 F4: a tail right after a rotation still holds the rows asked for, oldest first, so the history does
        not seem to start again (RSI anchor, flat alarm, stagnation and tune samples all read the tail)."""
        rotate(self.path, {"wake": 11})
        self.assertEqual([row["wake"] for row in self.log.tail(4)], [8, 9, 10, 11])
        self.assertEqual([row["wake"] for row in self.log.tail(1)], [11])
        self.assertEqual(len(self.log.tail(50)), 11, "no more than both files hold")

    def test_a_cursor_whose_file_was_rotated_away_says_to_reload(self) -> None:
        cursor = self.log.page(None, 3).rows[-1][0]
        rotate(self.path, {"wake": 11})
        rotate(self.path, {"wake": 12})
        with self.assertRaises(ValueError) as caught:
            self.log.page(cursor, 3)
        self.assertIn("reload the journal", str(caught.exception))

    def test_a_record_is_never_lost_to_a_reader_holding_a_file_open_at_rotation(self) -> None:
        """F29: Windows refuses to move a file a reader has open. The append then lands in the full live file and the
        rotation waits for a later append."""
        full = JsonlLog(self.path, 0)
        for held in (self.path, self.path.with_suffix(".1.jsonl")):
            held.touch()
            with held.open("rb"), self.assertLogs("organism.referee", "WARNING") if os.name == "nt" else mock.patch.object(referee, "log"):
                full.append({"wake": 11, "held": held.name})
            self.assertEqual(self.log.tail(1), [{"wake": 11, "held": held.name}])
        full.append({"wake": 12})
        self.assertEqual([row["wake"] for _, row in self.log.page(None, 3).rows], [12, 11, 11])
        self.assertEqual(self.log.tail(1), [{"wake": 12}], "with no reader left the full file is moved to the backup")
        self.assertEqual(len(tail_lines(self.path, 5)), 1)


class FailingRead(io.BytesIO):
    """A file that opens but cannot be read: a sharing violation or a scan holding it."""

    def read(self, size: int | None = -1) -> bytes:
        raise PermissionError(13, "The process cannot access the file because it is being used by another process")


class UnreadableHistoryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = temp_dir(self) / "history.jsonl"
        self.path.write_text('{"wake": 1}\n{"wake": 2}\n', encoding="utf-8")

    def test_lines_before_lets_an_open_or_read_failure_out_and_tail_lines_does_not(self) -> None:
        locked = PermissionError(13, "locked")
        with mock.patch.object(Path, "open", side_effect=locked):
            with self.assertRaises(PermissionError):
                referee.lines_before(self.path, None, 5)
            with self.assertRaises(PermissionError):
                referee.lines_before(self.path, 4, 5)
            self.assertEqual(tail_lines(self.path, 5), [])
            self.assertEqual(JsonlLog(self.path, 10_000_000).tail(5), [])
        with mock.patch.object(Path, "open", side_effect=lambda *args, **kwargs: FailingRead(b"x" * 100)):
            with self.assertRaises(PermissionError):
                referee.lines_before(self.path, None, 5)
            self.assertEqual(tail_lines(self.path, 5), [])

    def test_a_missing_file_still_holds_no_lines(self) -> None:
        self.assertEqual(referee.lines_before(self.path.with_name("gone.jsonl"), None, 5), [])

    def test_a_page_of_an_unreadable_history_is_an_error_not_the_first_wake(self) -> None:
        log = JsonlLog(self.path, 10_000_000)
        with mock.patch.object(Path, "open", side_effect=PermissionError(13, "locked")):
            with self.assertRaises(PermissionError):
                log.page(None, 3)


class ParseOnceTests(unittest.TestCase):
    def setUp(self) -> None:
        self.path = temp_dir(self) / "log.jsonl"

    def parses(self, count: int, block: int) -> tuple[int, list[str]]:
        with mock.patch.object(referee, "_whole_lines", wraps=referee._whole_lines) as parse:
            lines = tail_lines(self.path, count, block)
        return parse.call_count, lines

    def test_a_file_with_fewer_lines_than_asked_is_parsed_once(self) -> None:
        data = b"".join(b"%d " % n + b"y" * 120 + b"\n" for n in range(20))  # about 40 blocks of 64 bytes
        self.path.write_bytes(data)
        calls, lines = self.parses(100, 64)
        self.assertLessEqual(calls, 2)
        self.assertEqual(lines, old_tail_lines(self.path, 100, 64))

    def test_a_file_with_many_lines_is_parsed_a_few_times_only(self) -> None:
        self.path.write_bytes(b"".join(b"line %d\n" % n for n in range(2000)))
        calls, lines = self.parses(500, 64)
        self.assertLessEqual(calls, 3)
        self.assertEqual(lines, old_tail_lines(self.path, 500, 64))

    def test_blank_lines_do_not_bring_a_parse_per_block(self) -> None:
        self.path.write_bytes(b"first\n" + b"\n" * 5000 + b"a\nb\n")
        calls, lines = self.parses(3, 64)
        self.assertLessEqual(calls, 16)
        self.assertEqual(lines, ["first", "a", "b"])


class SplitOnNewlineOnlyTests(unittest.TestCase):
    """JsonlLog.append writes with ensure_ascii=False, so these characters reach the file raw; splitlines() cut such a
    record in two and tail lost it. Lines now split on a newline only."""

    BREAKERS = (" ", " ", "\u0085", "\x0c", "\x0b", "\x1c", "\r")

    def test_a_record_holding_a_line_breaking_character_comes_back_whole(self) -> None:
        path = temp_dir(self) / "history.jsonl"
        log = JsonlLog(path, 10_000_000)
        records = [{"wake": index, "did": f"before{character}after"} for index, character in enumerate(self.BREAKERS)]
        for record in records:
            log.append(record)
        self.assertEqual(log.tail(len(records)), records)
        self.assertEqual([row for _, row in log.page(None, len(records)).rows], records[::-1])

    def test_a_run_of_blank_lines_yields_no_fragment(self) -> None:
        path = temp_dir(self) / "log.jsonl"
        path.write_bytes(b'{"wake": 1}\n' + b"\n \n\t\n" * 30 + b'{"wake": 2}\n')
        for block in (3, 7, 64):
            self.assertEqual(tail_lines(path, 2, block), ['{"wake": 1}', '{"wake": 2}'], block)
            self.assertEqual(tail_lines(path, 1, block), ['{"wake": 2}'], block)


def write_f28_history(org: object) -> list[dict[str, object]]:
    """Wakes 1 to 30, a wake that died before its number (wake 0, FAILED), wakes 31 to 35 and wake 33 a second time."""
    wakes = [*range(1, 31), 0, *range(31, 36), 33]
    rows = [{"wake": wake, "verdict": "FAILED" if wake == 0 else "KEPT", "did": f"row {index}"} for index, wake in enumerate(wakes)]
    org.paths.history.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")  # type: ignore[attr-defined]
    return rows


class F28JournalTests(unittest.TestCase):
    def test_paging_from_the_top_returns_every_row_once_in_file_order_reversed(self) -> None:
        org = make_runner(self, ScriptedClient()).org
        rows = write_f28_history(org)
        seen, before = [], None
        for _ in range(20):
            page = dashboard.journal_page(org, before)
            seen += page["rows"]
            if not page["more"]:
                break
            before = page["rows"][-1]["at"]
        self.assertFalse(page["more"])
        self.assertEqual([row["did"] for row in seen], [row["did"] for row in reversed(rows)])
        self.assertEqual(len({row["at"] for row in seen}), len(rows))


class F28JournalHttpTests(DashboardCase):
    def test_the_cursor_a_page_gives_is_accepted_by_the_next_request(self) -> None:
        rows = write_f28_history(self.org)
        seen, query = [], ""
        for _ in range(20):
            status, data = self.request("GET", "/api/journal" + query)
            self.assertEqual(status, 200, query)
            page = json.loads(data)
            seen += [row["did"] for row in page["rows"]]
            if not page["more"]:
                break
            query = "?before=" + urllib.parse.quote(page["rows"][-1]["at"], safe="")
        self.assertEqual(seen, [row["did"] for row in reversed(rows)])

    def test_a_cursor_whose_file_was_rotated_away_gets_400(self) -> None:
        write_f28_history(self.org)
        cursor = json.loads(self.request("GET", "/api/journal")[1])["rows"][-1]["at"]
        rotate(self.org.paths.history, {"wake": 40})
        rotate(self.org.paths.history, {"wake": 41})
        status, data = self.request("GET", "/api/journal?before=" + urllib.parse.quote(cursor, safe=""))
        self.assertEqual(status, 400)
        self.assertIn("reload the journal", json.loads(data)["error"])

    def test_an_unreadable_history_gets_503_and_says_to_try_again(self) -> None:
        write_f28_history(self.org)
        with mock.patch.object(referee, "_open_if_there", side_effect=PermissionError(13, "locked")):
            status, data = self.request("GET", "/api/journal")
        self.assertEqual(status, 503)
        error = json.loads(data)["error"]
        self.assertIn("could not be read just now", error)
        self.assertIn("try again", error)


# The stubbed page every page script behaviour test runs in: openPage(scripts, route) gives the page, its fetch log
# (paths), what each fetch sent (path and options), the timers it started ({handler, ms, cleared}), the document's
# listeners and the elements by id; openPage(scripts, route, {reducedMotion: true}) is a visitor who asked for less
# motion; settle() lets its promises run. A node's attributes are kept in attrs, and writing innerHTML throws.
NODE_PAGE_STUB = r"""'use strict';
const assert = require('assert');
const vm = require('vm');
const payload = JSON.parse(require('fs').readFileSync(process.argv[2], 'utf8'));
let registry = new Map();
class FakeNode {
  constructor(tag) { Object.assign(this, {tag, children: [], textContent: '', dataset: {}, style: {setProperty() {}}, listeners: {}, hidden: false, disabled: false, names: new Set(), attrs: {}}); }
  set id(value) { registry.set(value, this); }
  set innerHTML(value) { throw new Error('the page wrote innerHTML: ' + value); }
  set className(value) { this.names = new Set(String(value).split(/\s+/).filter(Boolean)); }
  get className() { return [...this.names].join(' '); }
  get classList() { const names = this.names; return {toggle: (name, on) => (on ?? !names.has(name)) ? names.add(name) : names.delete(name), add: name => names.add(name), remove: name => names.delete(name), contains: name => names.has(name)}; }
  append(...nodes) { this.children.push(...nodes); }
  prepend(...nodes) { this.children.unshift(...nodes); }
  replaceChildren(...nodes) { this.children = nodes; }
  addEventListener(type, handler) { this.listeners[type] = handler; }
  setAttribute(name, value) { this.attrs[name] = String(value); }
  getAttribute(name) { return name in this.attrs ? this.attrs[name] : null; }
  getBoundingClientRect() { return {top: 100000}; }
}
function openPage(scripts, route, options = {}) {
  registry = new Map();
  const log = [];
  const sent = [];
  const timers = [];
  const listeners = {};
  const document = {getElementById: id => registry.get(id) || (new FakeNode('div').id = id, registry.get(id)), createElement: tag => new FakeNode(tag),
    createElementNS: (ns, tag) => new FakeNode(tag), createTextNode: text => ({textContent: String(text)}), querySelector: () => ({content: ''}), body: new FakeNode('body'),
    hidden: false, addEventListener: (type, handler) => { listeners[type] = handler; }};
  const fetch = async (path, options) => { log.push(path); sent.push({path, options}); const [status, body] = route(path); return {ok: status < 400, status, json: async () => body}; };
  const context = vm.createContext({document, fetch, console, Node: FakeNode, innerHeight: 800, IntersectionObserver: class { observe() {} },
    setInterval: (handler, ms) => { timers.push({handler, ms, cleared: false}); return timers.length; }, clearInterval: id => { if (timers[id - 1]) timers[id - 1].cleared = true; },
    setTimeout: () => 1, clearTimeout() {}, matchMedia: () => ({matches: Boolean(options.reducedMotion), addEventListener() {}}),
    location: {reload() { log.push('reload'); }}, confirm: () => false});
  context.window = context;
  for (const script of scripts) vm.runInContext(script, context);
  return {context, log, sent, timers, document, listeners, run: code => vm.runInContext(code, context), byId: id => document.getElementById(id)};
}
const settle = async () => { for (let turn = 0; turn < 30; turn++) await new Promise(resolve => setImmediate(resolve)); };
"""

NODE_HARNESS = NODE_PAGE_STUB + r"""const rowsFrom = (low, high, mark) => { const rows = []; for (let wake = high; wake >= low; wake--) rows.push({wake, at: mark + wake * 10, verdict: 'KEPT', did: 'did ' + wake}); return rows; };
function journalRoute(server) {
  return path => {
    if (path === '/api/status') return [200, {journal: []}];
    const match = /^\/api\/journal(?:\?before=(.*))?$/.exec(path);
    if (!match) return [404, {error: 'no such page'}];
    if (server.down) return [503, {error: 'the history could not be read just now: try again in a moment'}];
    const index = match[1] === undefined ? -1 : server.rows.findIndex(row => row.at === decodeURIComponent(match[1]));
    if (match[1] !== undefined && index < 0) return [400, {error: 'that cursor is stale: reload the journal'}];
    return [200, {rows: server.rows.slice(index + 1, index + 4), more: index + 4 < server.rows.length}];
  };
}
async function journalCase() {
  const server = {rows: rowsFrom(1, 10, '0:')};
  const page = openPage(payload.journal, journalRoute(server));
  await settle();
  const shown = () => page.byId('journal-list').children.map(node => node.dataset.at);
  const asked = () => page.log.filter(path => path.startsWith('/api/journal'));
  const after = (count, action) => { page.run(action); return settle().then(() => asked().slice(count)); };
  assert.deepStrictEqual(shown(), ['0:100', '0:90', '0:80'], 'the first load renders one page');
  assert.deepStrictEqual(await after(asked().length, 'loadOlder(); loadOlder();'), ['/api/journal?before=' + encodeURIComponent('0:80')], 'two overlapping loads fetch once');
  assert.deepStrictEqual(shown(), ['0:100', '0:90', '0:80', '0:70', '0:60', '0:50']);
  server.rows = rowsFrom(1, 12, '0:');
  await after(asked().length, 'loadNewer()');
  assert.deepStrictEqual(shown().slice(0, 4), ['0:120', '0:110', '0:100', '0:90'], 'only the rows above the newest shown are prepended');
  assert.strictEqual(new Set(shown()).size, 8);
  assert.deepStrictEqual(await after(asked().length, 'loadNewer(); loadOlder();'), ['/api/journal', '/api/journal?before=' + encodeURIComponent('0:50')], 'a press during a newer-load runs after it');
  server.down = true;
  const unreadable = '/api/journal?before=' + encodeURIComponent('0:20');
  assert.deepStrictEqual(await after(asked().length, 'loadOlder()'), [unreadable], 'a history that cannot be read now does not reload');
  assert.ok(page.byId('journal-note').textContent.includes('could not be read just now'));
  assert.strictEqual(page.byId('journal-more').hidden, false, 'the button stays to try again');
  server.down = false;
  server.rows = rowsFrom(1, 12, 'r:');
  await after(asked().length, 'loadNewer()');
  assert.deepStrictEqual(shown(), ['r:120', 'r:110', 'r:100'], 'no matching cursor reloads from the top');
  server.rows = rowsFrom(1, 12, '0:');
  assert.deepStrictEqual(await after(asked().length, 'loadOlder()'), ['/api/journal?before=' + encodeURIComponent('r:100'), '/api/journal'], 'a stale cursor reloads once');
  assert.deepStrictEqual(shown(), ['0:120', '0:110', '0:100']);
  server.rows = rowsFrom(1, 12, 's:');
  const stale = '/api/journal?before=' + encodeURIComponent('0:100');
  assert.deepStrictEqual(await after(asked().length, 'loadOlder()'), [stale], 'after the one reload a second stale cursor does not reload again');
  assert.ok(page.byId('journal-note').textContent.includes('reload the journal'));
  assert.deepStrictEqual([page.run('journalWakeName(0)'), page.run('journalWakeName(undefined)'), page.run('journalWakeName(7)')],
    ['Wake Without A Number', 'Wake Without A Number', 'Wake 7'], 'a journal row without a number');
  assert.deepStrictEqual([page.run('wakeName(undefined)'), page.run('wakeName(7)')], ['Not measured yet', 'Wake 7'], 'other panels keep their wording');
}
async function outboxCase() {
  const file = {whole: 'whole one'};
  const page = openPage(payload.home, path => (path.startsWith('/api/outbox?name=') ? [200, {name: 'a b.md', text: file.whole, cut: false}] : [200, {}]));
  await settle();
  const fetched = () => page.log.filter(path => path.startsWith('/api/outbox'));
  const draw = entries => { page.context.drawn = {outbox: entries, ratings: {}}; page.run('renderOutbox(drawn)'); return settle(); };
  const parts = () => { const article = page.byId('outbox-body').children[0]; return {button: article.children[0].children[1].children[0], text: article.children[1]}; };
  const entry = {name: 'a b.md', text: 'preview', cut: true};
  await draw([entry]);
  parts().button.listeners.click();
  await settle();
  assert.deepStrictEqual(fetched(), ['/api/outbox?name=a%20b.md']);
  await draw([{...entry}]);
  assert.deepStrictEqual([fetched().length, parts().text.textContent, parts().button.textContent], [1, 'whole one', 'Show Preview'], 'an unchanged entry stays open without a fetch');
  assert.ok(parts().text.classList.contains('whole'));
  file.whole = 'whole two';
  await draw([{...entry, text: 'preview two'}]);
  assert.deepStrictEqual([fetched().length, parts().text.textContent], [2, 'whole two'], 'a changed entry is fetched again');
  await draw([]);
  assert.strictEqual(page.run('openFiles.has("a b.md")'), false, 'a name no longer listed is forgotten');
}
(async () => { await journalCase(); await outboxCase(); console.log('ok'); })().catch(error => { console.error(error && error.stack || error); process.exit(1); });
"""


def page_scripts(page: str) -> list[str]:
    """The page's scripts in the order the page includes them."""
    return re.findall(r"<script>(.*?)</script>", page, re.DOTALL)


def run_page_scripts(test: unittest.TestCase, harness: str, payload: dict[str, object]) -> None:
    """Run harness under node with payload (read as process.argv[2]) and check it printed ok; skips where node is
    not installed."""
    node = shutil.which("node")
    if node is None:
        test.skipTest("node is not installed here, so the page scripts cannot be run outside a browser")
    folder = temp_dir(test)
    payload_file = folder / "scripts.json"
    payload_file.write_text(json.dumps(payload), encoding="utf-8")
    harness_file = folder / "harness.js"
    harness_file.write_text(harness, encoding="utf-8")
    completed = subprocess.run([node, str(harness_file), str(payload_file)], capture_output=True, text=True, timeout=120)
    test.assertEqual(completed.returncode, 0, completed.stderr[-4000:])
    test.assertIn("ok", completed.stdout)


class PageScriptBehaviourTests(unittest.TestCase):
    """The scripts run against a stubbed page in node. node is not on the organism's computer: there this skips, and
    everything Python can check is checked above."""

    def test_only_a_journal_row_reads_as_a_wake_without_a_number(self) -> None:
        for page in (PAGE, JOURNAL_PAGE):
            self.assertEqual(page.count("'Wake Without A Number'"), 1, "said in journalWakeName only")
            self.assertIn("el('span', journalWakeName(entry.wake), 'wake')", page)
        self.assertIn("document.createTextNode(journalWakeName(entry.wake))", PAGE)  # the Now card's last verdict is a journal row
        self.assertIn("live.wake ? wakeName(live.wake) : 'No wake yet'", PAGE)
        self.assertIn("[wakeName(scores[0].wake), wakeName(scores[scores.length - 1].wake)]", PAGE)
        self.assertIn("return isNumber(number) ? 'Wake ' + number : NOT_MEASURED;", PAGE)
        self.assertEqual(SETTINGS_PAGE.count("wakeName("), 1, "Settings holds the shared definition and calls it nowhere")

    def test_the_journal_paging_and_the_outbox_toggle_behave(self) -> None:
        run_page_scripts(self, NODE_HARNESS, {"journal": page_scripts(JOURNAL_PAGE), "home": page_scripts(PAGE)})


if __name__ == "__main__":
    unittest.main()
