"""P-57 F12: a long body file shown from its end says what was cut and how to read it, never a bare "[earlier part cut]"."""

from __future__ import annotations

import json
import unittest

from org_helpers import ScriptedClient, make_runner, temp_dir

from core.body_view import tail_view
from core.wake import wake_once

LESSON = "- a lesson the organism wrote, one line of about sixty characters\n"


class TailViewTests(unittest.TestCase):
    def setUp(self) -> None:
        self.body = temp_dir(self) / "body"
        (self.body / "memory").mkdir(parents=True)
        self.path = self.body / "memory" / "lessons.md"

    def test_a_164_kb_file_says_how_much_is_cut_and_how_to_read_it(self) -> None:
        text = LESSON * (164_000 // len(LESSON))
        self.path.write_text(text, encoding="utf-8", newline="")
        shown = tail_view(self.body, self.path, 4000, 4)
        marker, rest = shown.split("\n", 1)
        cut = len(text) - 4000
        self.assertEqual(rest, text[-4000:])
        self.assertIn(f"{cut} characters", marker)
        self.assertIn(f"{text[:cut].count(chr(10))} lines", marker)
        self.assertIn("read_file path=memory/lessons.md offset=0", marker)
        self.assertIn(f"offset={cut}", marker)
        self.assertNotIn("[earlier part cut]", shown)

    def test_a_short_file_is_shown_whole_with_no_marker(self) -> None:
        self.path.write_text(LESSON * 3, encoding="utf-8", newline="")
        self.assertEqual(tail_view(self.body, self.path, 4000, 4), LESSON * 3)

    def test_a_missing_file_shows_nothing(self) -> None:
        self.assertEqual(tail_view(self.body, self.path, 4000, 4), "")


class WiringTests(unittest.TestCase):
    def test_the_wake_prompt_shows_lessons_with_the_marker(self) -> None:
        client = ScriptedClient()
        runner = make_runner(self, client)
        lessons = runner.paths.body / "memory" / "lessons.md"
        lessons.write_text(LESSON * 2000, encoding="utf-8", newline="")
        runner.org.repo.commit_all("lessons of earlier wakes")
        runner.org.repo.mark_good()
        wake_once(runner.org, 1)
        self.assertIn("read_file path=memory/lessons.md offset=0", json.dumps(client.last_messages))


if __name__ == "__main__":
    unittest.main()
