"""The seed's wake_note policy, tested inside the tree (`_harness.py tests` runs this in the cortex_test container)."""

from __future__ import annotations

import unittest

from policies.wake_note import note

SIGNALS = {"wakes": 3, "lanes_peak": 1.0, "lanes_allowed": 8, "below_percent": 50, "node_slow": False, "last_verdict": "KEPT"}


class NoteTests(unittest.TestCase):
    def test_only_its_own_lane_line_the_kernel_prints_the_facts(self) -> None:
        text = note({"facts": ["Your last wake ended REVERTED: x"], "char_cap": 4000, "signals": SIGNALS})["text"]
        self.assertNotIn("REVERTED", text)
        self.assertIn("1 of 8 lanes at once over your last 3 wakes", text)

    def test_no_lane_line_when_lanes_were_used_off_or_the_node_is_slow(self) -> None:
        for change in ({"lanes_peak": 6.0}, {"below_percent": 0}, {"node_slow": True}, {"wakes": 0}):
            with self.subTest(change=change):
                self.assertEqual(note({"facts": [], "char_cap": 4000, "signals": SIGNALS | change})["text"], "")


if __name__ == "__main__":
    unittest.main()
