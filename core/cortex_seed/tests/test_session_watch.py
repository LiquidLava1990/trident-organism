"""The seed's session_watch policy, tested inside the tree (`_harness.py tests` runs this in the cortex_test container)."""

from __future__ import annotations

import unittest

from policies.session_watch import watch

READ = {"tool": "read_file", "args": '{"path": "notes.md"}', "result": "sha256:aa"}
LIST = {"tool": "list_dir", "args": '{"path": "."}', "result": "sha256:bb"}


def given(calls: list, warned: bool = False) -> dict:
    return {"calls": calls, "step": len(calls), "warned": warned, "step_floor": 8, "note_cap": 1000}


class WatchTests(unittest.TestCase):
    def test_the_third_same_call_warns_once(self) -> None:
        self.assertEqual(watch(given([READ] * 2))["action"], "go")
        warned = watch(given([READ] * 3))
        self.assertEqual(warned["action"], "warn")
        self.assertIn("3 times", warned["note"])
        self.assertIn("5 more times", warned["note"])
        self.assertEqual(watch(given([READ] * 4, warned=True))["action"], "go")

    def test_the_eighth_ends_naming_the_call(self) -> None:
        ended = watch(given([READ] * 8, warned=True))
        self.assertEqual(ended["action"], "end")
        self.assertEqual(ended["reason"], 'repeated call: read_file {"path": "notes.md"} gave the same result 8 times in a row')

    def test_a_strict_alternation_counts_pairs(self) -> None:
        self.assertEqual(watch(given([READ, LIST] * 7, warned=True))["action"], "go")
        self.assertEqual(watch(given([READ, LIST] * 8, warned=True))["action"], "end")

    def test_a_changed_result_starts_again(self) -> None:
        changed = [READ] * 7 + [READ | {"result": "sha256:new"}]
        self.assertEqual(watch(given(changed, warned=True))["action"], "go")


if __name__ == "__main__":
    unittest.main()
