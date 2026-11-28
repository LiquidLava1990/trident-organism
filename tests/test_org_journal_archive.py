"""P-51 (proposals journal_rotation, journal_trim_recovery): trimmed journal entries go to an archive, not lost."""

from __future__ import annotations

import os
import re
import unittest

from test_org_integrity_helpers import clean_temp_dir, make_junction

from core.referee import JOURNAL_ARCHIVE, Journal, JsonlLog, WakeRecord

MAX_BYTES = 4000


class JournalArchiveTests(unittest.TestCase):
    def setUp(self) -> None:
        root = clean_temp_dir(self)
        self.body = root / "body"
        (self.body / "memory").mkdir(parents=True)
        self.outside = root / "outside"
        self.outside.mkdir()
        self.journal = Journal(self.body / "memory" / "journal.md", JsonlLog(root / "history.jsonl", 10**6), MAX_BYTES)
        self.archive = self.body / JOURNAL_ARCHIVE

    def write_wakes(self, first: int, last: int) -> None:
        for wake in range(first, last + 1):
            self.journal.write(WakeRecord(time="now", wake=wake, urge="IMPROVE", did=f"work of wake {wake}"))

    def text(self) -> str:
        return (self.body / "memory" / "journal.md").read_text(encoding="utf-8")

    def wakes_in(self, text: str) -> list[int]:
        return [int(number) for number in re.findall(r"^## Wake (\d+) ", text, re.MULTILINE)]

    def test_the_cut_part_lands_in_the_archive_and_the_journal_names_it(self) -> None:
        self.write_wakes(1, 16)
        files = sorted(self.archive.iterdir())
        self.assertEqual(len(files), 1, files)
        archived = files[0].read_text(encoding="utf-8")
        first, last = self.wakes_in(archived)[0], self.wakes_in(archived)[-1]
        self.assertEqual(files[0].name, f"{first}-{last}.md")
        self.assertEqual(first, 1)
        journal = self.text()
        self.assertLessEqual(len(journal.encode("utf-8")), MAX_BYTES)
        self.assertIn(f"{JOURNAL_ARCHIVE}/{first}-{last}.md", "\n".join(journal.splitlines()[:3]))
        self.assertEqual(sorted(self.wakes_in(archived) + self.wakes_in(journal)), list(range(1, 17)), "no wake lost, none twice")

    def test_every_trim_adds_an_archive_and_keeps_the_ones_before(self) -> None:
        self.write_wakes(1, 40)
        files = sorted(self.archive.iterdir(), key=lambda path: int(path.name.split("-")[0]))
        self.assertGreater(len(files), 1)
        archived = [wake for path in files for wake in self.wakes_in(path.read_text(encoding="utf-8"))]
        self.assertEqual(sorted(archived + self.wakes_in(self.text())), list(range(1, 41)))
        self.assertIn(f"{JOURNAL_ARCHIVE}/{files[-1].name}", "\n".join(self.text().splitlines()[:3]))

    def test_an_archive_that_cannot_be_written_is_said_so_and_the_journal_still_keeps_its_size(self) -> None:
        make_junction(self.body / "memory" / "store", self.outside)
        try:
            with self.assertLogs("organism.referee", level="ERROR"):
                self.write_wakes(1, 16)
            self.assertEqual(list(self.outside.iterdir()), [], "nothing written through the link")
            self.assertLessEqual(len(self.text().encode("utf-8")), MAX_BYTES)
            self.assertIn("could not be archived", "\n".join(self.text().splitlines()[:3]))
        finally:
            os.rmdir(self.body / "memory" / "store")


if __name__ == "__main__":
    unittest.main()
