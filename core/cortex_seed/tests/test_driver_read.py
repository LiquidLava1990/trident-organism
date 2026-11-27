"""The seed's driver_read policy, tested inside the tree (`_harness.py tests` runs this in the cortex_test container).

Only the standard library and the tree's own policies: nothing of the kernel is reachable from here.
"""

from __future__ import annotations

import json
import unittest

from policies.driver_read import read

CAUSES = ["circles", "easy checks", "misread", "starved", "bloat", "one idea", "no intake", "no finish", "none"]
INTERVENTIONS = ["loop_share", "loop_state", "force_next", "set_option", "lane_hint", "birth", "archive", "tell_owner"]
CAPS = {"text": 4000, "short": 600, "milestones": 7, "budget_wakes": 1000, "expires_wakes": 200, "interventions": 20}


def given(text: str, **changes: object) -> dict[str, object]:
    return {"text": text, "max_chars": 20000, "caps": CAPS, "causes": CAUSES, "milestone_states": ["open", "met", "missed"],
            "interventions": INTERVENTIONS} | changes


def answer(**overrides: object) -> str:
    base = {
        "standing": "Score 0 of 0.", "moving": False, "diagnosis": {"cause": "none", "evidence": "wakes 1 to 5"},
        "road": [{"target": "first passing check", "measure": "score at least 1", "budget_wakes": 10, "state": "open"}],
        "direction": {"text": "Write one check.", "expires_after_wakes": 5}, "interventions": [], "core_proposal": "", "owner": "",
    }
    return json.dumps(base | overrides)


class ReadTests(unittest.TestCase):
    def test_a_valid_answer_is_read_whole(self) -> None:
        output = read(given(answer()))
        self.assertEqual(output["error"], "")
        self.assertEqual(output["dropped"], [])
        self.assertEqual((output["answer"]["direction"], output["answer"]["expires_after"]), ("Write one check.", 5))
        self.assertEqual(output["answer"]["road"][0]["budget_wakes"], 10)

    def test_a_fenced_block_and_prose_around_the_json_are_read(self) -> None:
        for text in ("```json\n" + answer() + "\n```", "Here it is:\n" + answer() + "\nThanks."):
            with self.subTest(text=text[:12]):
                self.assertEqual(read(given(text))["answer"]["direction"], "Write one check.")

    def test_unknown_keys_are_dropped_and_named(self) -> None:
        output = read(given(answer(mood="hopeful")))
        self.assertIn("mood", " ".join(output["dropped"]))
        self.assertIsNotNone(output["answer"])

    def test_a_key_beside_do_is_folded_into_args(self) -> None:
        hint = {"do": "lane_hint", "text": "Split the exam tasks.", "reason": "one lane in use"}
        item = read(given(answer(interventions=[hint])))["answer"]["interventions"][0]
        self.assertEqual((item["do"], item["args"], item["problem"]), ("lane_hint", {"text": "Split the exam tasks."}, ""))

    def test_text_that_is_not_json_or_holds_nothing_usable_is_an_error(self) -> None:
        self.assertIn("not one JSON object", read(given("not json"))["error"])
        self.assertIn("must be a JSON object", read(given("[1, 2]"))["error"])
        empty = json.dumps({"standing": "lost", "direction": {"text": ""}, "road": [], "interventions": []})
        output = read(given(empty))
        self.assertIsNone(output["answer"])
        self.assertIn("nothing in the answer can be used", output["error"])

    def test_the_caps_come_from_the_input(self) -> None:
        road = [{"target": "t", "measure": "m", "budget_wakes": 5000, "state": "open"}] * 3
        output = read(given(answer(road=road, standing="s" * 50), caps=CAPS | {"text": 10, "milestones": 2, "budget_wakes": 9}))
        self.assertEqual(len(output["answer"]["standing"]), 10)
        self.assertEqual([milestone["budget_wakes"] for milestone in output["answer"]["road"]], [9, 9])
        self.assertIn("over its cap of 10", " ".join(output["dropped"]))
        self.assertIn("over the cap of 50", read(given(answer(), max_chars=50))["error"])


if __name__ == "__main__":
    unittest.main()
