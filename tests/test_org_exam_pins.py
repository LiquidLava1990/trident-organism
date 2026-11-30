"""P-51 (proposal exam4_reserved_prune_exempt): an exam folder with KEEP.md survives pruning, at most 10."""

from __future__ import annotations

import unittest

from org_helpers import temp_dir
from test_org_exams import ExamBookCase

from core.exams import EXAMS_KEPT, EXAMS_PINNED_MAX, KEEP_FILE
from core.tools import write_refusal

TOTAL = 40


class PinTests(ExamBookCase):
    def make_exams(self, pinned: range) -> None:
        for number in range(1, TOTAL + 1):
            folder = self.paths.body / "world" / f"exam_{number}"
            folder.mkdir(parents=True)
            (folder / "task").mkdir()
            if number in pinned:
                (folder / KEEP_FILE).write_text("pinned by MEASURE/check_exam.py", encoding="utf-8")

    def kept(self) -> list[int]:
        return sorted(int(path.name.split("_")[1]) for path in (self.paths.body / "world").iterdir())

    def test_a_pinned_folder_survives_pruning(self) -> None:
        self.make_exams(range(4, 5))
        self.book._prune()
        self.assertEqual(self.kept(), [4, *range(TOTAL - EXAMS_KEPT + 1, TOTAL + 1)])
        self.assertTrue((self.paths.body / "world" / "exam_4" / KEEP_FILE).is_file())

    def test_at_most_ten_pins_hold_and_the_oldest_win(self) -> None:
        self.assertEqual(EXAMS_PINNED_MAX, 10)
        self.make_exams(range(1, 13))
        self.book._prune()
        self.assertEqual(self.kept(), [*range(1, EXAMS_PINNED_MAX + 1), *range(TOTAL - EXAMS_KEPT + 1, TOTAL + 1)])

    def test_pins_pruned_past_the_cap_are_named_in_the_next_wake_note_once(self) -> None:
        """P-57 N4: a pin past the cap is deleted; the organism is told which, not only the core's log."""
        self.make_exams(range(1, 13))
        self.book._prune()
        text = self.book.closed_work_text()
        self.assertIn("world/exam_11", text)
        self.assertIn("world/exam_12", text)
        self.assertIn(KEEP_FILE, text)
        self.assertEqual(self.book.closed_work_text(), "", "named once")

    def test_the_name_is_matched_as_windows_does_and_a_folder_named_so_does_not_pin(self) -> None:
        self.make_exams(range(0))
        (self.paths.body / "world" / "exam_2" / "keep.md").write_text("lower case", encoding="utf-8")
        (self.paths.body / "world" / "exam_3" / KEEP_FILE).mkdir()
        (self.paths.body / "world" / "exam_5" / "task" / KEEP_FILE).write_text("too deep", encoding="utf-8")
        self.book._prune()
        self.assertEqual(self.kept(), [2, *range(TOTAL - EXAMS_KEPT + 1, TOTAL + 1)])


class PinWriteTests(unittest.TestCase):
    def test_the_tools_write_keep_md_directly_in_an_exam_folder_only(self) -> None:
        body = temp_dir(self) / "body"
        (body / "world" / "exam_4" / "t1").mkdir(parents=True)
        self.assertIsNone(write_refusal(body, body / "world" / "exam_4" / KEEP_FILE, None))
        self.assertIsNone(write_refusal(body, body / "world" / "exam_4" / "t1" / "solution.py", None))
        self.assertIsNotNone(write_refusal(body, body / "world" / "exam_4" / "t1" / KEEP_FILE, None))
        self.assertIsNotNone(write_refusal(body, body / "world" / "notes" / KEEP_FILE, None))
        self.assertIsNotNone(write_refusal(body, body / "world" / "exam_4" / "notes.md", None))


if __name__ == "__main__":
    unittest.main()
