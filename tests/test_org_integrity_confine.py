"""is_inside_body: a core read of a body path never follows a link out of the body."""

from __future__ import annotations

import os
import unittest

from test_org_integrity_helpers import clean_temp_dir, make_junction

from core.confine import is_inside_body
from core.referee import Journal, JsonlLog, WakeRecord
from core.vitals import unread_inbox


class ConfineTests(unittest.TestCase):
    def setUp(self) -> None:
        root = clean_temp_dir(self)
        self.body = root / "body"
        (self.body / "self").mkdir(parents=True)
        (self.body / "self" / "a.txt").write_text("a", encoding="utf-8")
        self.outside = root / "outside"
        self.outside.mkdir()
        (self.outside / "secret.txt").write_text("secret", encoding="utf-8")

    def test_plain_paths_inside_the_body(self) -> None:
        self.assertTrue(is_inside_body(self.body / "self" / "a.txt", self.body))
        self.assertTrue(is_inside_body(self.body, self.body))
        self.assertTrue(is_inside_body(self.body / "self" / "not yet" / "new.txt", self.body))

    def test_relative_paths_are_taken_from_the_body(self) -> None:
        self.assertTrue(is_inside_body(type(self.body)("self/a.txt"), self.body))
        self.assertFalse(is_inside_body(type(self.body)("../outside/secret.txt"), self.body))

    def test_paths_outside_the_body(self) -> None:
        self.assertFalse(is_inside_body(self.outside / "secret.txt", self.body))
        self.assertFalse(is_inside_body(self.body / ".." / "outside" / "secret.txt", self.body))
        self.assertFalse(is_inside_body(self.body.parent / (self.body.name + "x") / "a.txt", self.body))

    def test_a_junction_component_is_refused_even_when_it_points_inside(self) -> None:
        make_junction(self.body / "self" / "out", self.outside)
        make_junction(self.body / "self" / "in", self.body / "self")
        self.assertFalse(is_inside_body(self.body / "self" / "out" / "secret.txt", self.body))
        self.assertFalse(is_inside_body(self.body / "self" / "out", self.body))
        self.assertFalse(is_inside_body(self.body / "self" / "in" / "a.txt", self.body))
        os.rmdir(self.body / "self" / "out")
        os.rmdir(self.body / "self" / "in")

    def test_missing_body_is_never_inside(self) -> None:
        missing = self.body.parent / "no body"
        self.assertFalse(is_inside_body(missing / "x.txt", missing))

    def test_an_inbox_junction_is_never_read_as_owner_messages(self) -> None:
        (self.outside / "owner.md").write_text("not from the owner", encoding="utf-8")
        make_junction(self.body / "inbox", self.outside)
        self.assertEqual(unread_inbox(self.body, self.body.parent / "seen.json"), [])
        os.rmdir(self.body / "inbox")

    def test_the_journal_is_never_written_or_read_through_a_link(self) -> None:
        (self.outside / "journal.md").write_text("# Journal\n\n## Wake 9 - outside\n", encoding="utf-8")
        make_junction(self.body / "memory", self.outside)
        history = JsonlLog(self.body.parent / "history.jsonl", 100_000)
        journal = Journal(self.body / "memory" / "journal.md", history, 100_000)
        journal.write(WakeRecord(time="now", wake=1, urge="IMPROVE"))
        self.assertEqual((self.outside / "journal.md").read_text(encoding="utf-8"), "# Journal\n\n## Wake 9 - outside\n")
        self.assertEqual(journal.last_entries(5), [])
        self.assertEqual([record["wake"] for record in history.tail(5)], [1])
        os.rmdir(self.body / "memory")


if __name__ == "__main__":
    unittest.main()
