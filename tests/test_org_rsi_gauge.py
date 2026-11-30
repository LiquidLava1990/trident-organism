"""P-43: the core's own RSI gauge (core/templates/OBJECTIVE.md): fitness gained per unit of energy, per epoch.

Gain per wake is core.loops.row_gain of its history row, energy is tokens written (the history row); voided
wakes count for nothing; an epoch is the owner's steer.rsi_epoch_wakes counted wakes. Every wake's kernel facts carry
one line on the rate and whether it rose, and the dashboard status carries the same gauge.
"""

from __future__ import annotations

import json
import re
import unittest

from org_helpers import ScriptedClient, fast_settings, make_project, make_runner, temp_dir

from core.loops import YIELD_LEDGER
from core.owner_changes import CORE_PRINT_FILE, note_core_code, note_owner_change, owner_changes
from core.referee import JsonlLog
from core.rsi_gauge import ANCHOR_FILE, EPOCHS_KEPT, GAUGE_SECTION, gauge_note, measure
from core.settings import OPTION_SPECS
from core.tuning import TUNABLE
from core.wake import ChatThread, wake_once

DASHES = re.compile("[\u2013\u2014]")


class GaugeTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_project(temp_dir(self) / "proj")
        self.paths.state.mkdir(parents=True, exist_ok=True)
        self.settings = fast_settings(self.paths, steer={"rsi_epoch_wakes": 2})
        self.history = JsonlLog(self.paths.history, 5_000_000)
        self.next_wake = 1

    def wake(self, gain: float, tokens: int = 50_000, verdict: str = "KEPT", *, label: str = "", world: bool = True) -> None:
        """One history row; world False writes a row of the old checks era, with no World gain in it."""
        number = self.next_wake
        self.next_wake += 1
        row: dict[str, object] = {"wake": number, "verdict": verdict, "label": label, "tokens_out": tokens, "loop": "improve"}
        if world:
            row["world_gain"] = gain
        self.history.append(row)

    def text(self) -> str:
        text = gauge_note(self.paths, self.settings)
        self.assertIsNone(DASHES.search(text))
        self.assertLessEqual(len(text.splitlines()), 2)
        return text


class GaugeTextTests(GaugeTestCase):
    def test_before_any_wake_it_says_how_long_until_the_first_comparison(self) -> None:
        text = self.text()
        self.assertIn("Improvement rate (gain per 100k tokens written", text)
        self.assertIn("4 more wakes until the first comparison", text)
        self.assertIn("RSI needs the rate to rise 5 epochs in a row", text)

    def test_one_whole_epoch_still_waits_for_the_first_comparison(self) -> None:
        for gain in (1.0, 1.0, 0.5):
            self.wake(gain)
        text = self.text()
        self.assertIn("first epoch 2.00", text)
        self.assertIn("current epoch so far 1.00 (1 of 2 wakes)", text)
        self.assertIn("1 more wake until the first comparison", text)

    def test_rising_epochs_are_counted_oldest_first(self) -> None:
        for gain in (0.5, 0.5, 1.0, 1.0, 1.5, 1.5, 0.5):
            self.wake(gain)
        text = self.text()
        self.assertIn("last epochs oldest first: 1.00, 2.00, 3.00", text)
        self.assertIn("current epoch so far 1.00 (1 of 2 wakes)", text)
        self.assertIn("Rising 2 epochs in a row; RSI needs 5.", text)

    def test_a_rate_that_has_not_risen_is_said_plainly(self) -> None:
        for gain in (1.5, 1.5, 1.0, 1.0, 0.5, 0.5):
            self.wake(gain)
        text = self.text()
        self.assertIn("last epochs oldest first: 3.00, 2.00, 1.00", text)
        self.assertIn("Not risen for 2 epochs in a row", text)

    def test_five_rises_in_a_row_meet_the_objectives_measure(self) -> None:
        for gain in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0):
            self.wake(gain)
            self.wake(gain)
        self.assertIn("Risen 5 epochs in a row", self.text())

    def test_voided_wakes_count_for_nothing(self) -> None:
        for gain in (0.5, 0.5, 1.0):
            self.wake(gain)
            self.wake(9.0, tokens=900_000, verdict="VOIDED")
        self.wake(1.0)
        self.assertIn("last epochs oldest first: 1.00, 2.00", self.text())

    def test_a_reverted_wake_counts_its_verdict(self) -> None:
        self.wake(1.0)
        self.wake(0.0, verdict="REVERTED")
        self.assertIn("first epoch 0.00", self.text(), "a reverted wake gains -1 by core.loops.row_gain")

    def test_an_epoch_that_wrote_no_tokens_has_no_rate(self) -> None:
        for _ in range(4):
            self.wake(1.0, tokens=0)
        self.assertIn("n/a", self.text())


class RewardEraTests(GaugeTestCase):
    """P-54: epochs graded under the old checks rule are never compared with World-paid ones."""

    def old_then_world(self) -> None:
        for _ in range(5):  # checks rule: rows without world_gain, every one BETTER by a self-written check
            self.wake(0.0, label="BETTER", world=False)
        for gain in (0.5, 0.5, 1.0, 1.0, 0.5):
            self.wake(gain)

    def test_under_the_world_rule_only_world_paid_wakes_are_counted(self) -> None:
        self.old_then_world()
        text = self.text()
        self.assertIn("last epochs oldest first: 1.00, 2.00;", text)
        self.assertIn("current epoch so far 1.00 (1 of 2 wakes)", text)
        self.assertIn("Rising 1 epoch in a row", text)

    def test_the_anchor_moves_to_the_first_world_paid_wake(self) -> None:
        self.old_then_world()
        self.text()
        anchor = json.loads((self.paths.state / ANCHOR_FILE).read_text(encoding="utf-8"))["wake"]
        self.assertEqual(anchor, 6)

    def test_the_dashboard_caption_lists_the_epochs_then_the_trend(self) -> None:
        self.old_then_world()
        caption = str(measure(self.paths, self.settings).as_dict()["caption"])
        self.assertTrue(caption.startswith("Epochs oldest first: 1.00, 2.00; now 1.00 (1 of 2 wakes). Rising 1 epoch"), caption)
        self.assertIsNone(DASHES.search(caption))

    def test_under_the_checks_rule_every_wake_is_still_counted(self) -> None:
        self.settings = fast_settings(self.paths, steer={"rsi_epoch_wakes": 2, "reward": "checks"})
        self.old_then_world()
        self.assertIn("last epochs oldest first: 2.00, 2.00, 1.00, 0.00, 0.00", self.text())


class ExamCadenceTests(GaugeTestCase):
    """P-57 F3: a wake's gain is the World gain its history row holds, never the loop ledger's retained share, so the
    exam cadence (exam_every, which the organism tunes) cannot raise the measured rate with no learning."""

    def cadence(self, exams: int, each: float) -> float:
        """One epoch of 10 wakes holding `exams` evenly spaced exams of World gain `each`; the ledger keeps what
        LoopBook keeps, the exam's share after passing the rest on to the wakes since the last exam."""
        self.paths = make_project(temp_dir(self) / f"cadence{exams}")
        self.paths.state.mkdir(parents=True, exist_ok=True)
        self.settings = fast_settings(self.paths, steer={"rsi_epoch_wakes": 10})
        self.history = JsonlLog(self.paths.history, 5_000_000)
        self.ledger = JsonlLog(self.paths.state / YIELD_LEDGER, 5_000_000)
        spacing = 10 // exams
        for number in range(1, 11):
            paid = each if number % spacing == 0 else 0.0
            self.history.append({"wake": number, "verdict": "KEPT", "label": "", "tokens_out": 50_000,
                                 "loop": "exam" if paid else "improve", "world_gain": paid})
            self.ledger.append({"wake": number, "loop": "improve", "verdict": "KEPT", "gain": paid / spacing})
        return measure(self.paths, self.settings).closed[0].gain

    def test_exam_every_5_and_every_1_with_the_same_world_gains_give_the_same_epoch_gain(self) -> None:
        self.assertAlmostEqual(self.cadence(2, 1.0), 2.0)
        self.assertAlmostEqual(self.cadence(10, 0.2), 2.0)


class OwnerChangeTests(GaugeTestCase):
    """P-57 F11: OBJECTIVE says gains from an owner change do not count, so an epoch holding one is flagged, breaks the
    streak and is named in the line."""

    def owner_change_at(self, wake: int, what: str) -> None:
        self.paths.status_file.write_text(json.dumps({"wake": wake}), encoding="utf-8")
        note_owner_change(self.paths, 5_000_000, what)

    def test_an_owner_option_change_inside_an_epoch_breaks_a_five_rise_streak_and_is_named(self) -> None:
        for gain in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0):
            self.wake(gain)
            self.wake(gain)
        self.assertIn("Risen 5 epochs in a row", self.text())
        self.paths.history.unlink()
        self.next_wake = 1
        for gain in (0.5, 1.0, 1.5, 2.0, 2.5, 3.0):
            if gain == 2.5:
                self.owner_change_at(self.next_wake - 1, "options set: exam_every")
            self.wake(gain)
            self.wake(gain)
        text = self.text()
        self.assertNotIn("Risen 5 epochs in a row", text)
        self.assertIn("Rising 1 epoch in a row", text, "the epoch after the change rises, the changed one does not count")
        self.assertIn("owner change", text)
        self.assertIn("from wake 9 (options set: exam_every)", text)

    def test_a_change_after_an_epochs_last_wake_flags_the_next_epoch(self) -> None:
        for gain in (1.0, 1.0, 2.0):
            self.wake(gain)
        self.owner_change_at(2, "options set: wake_interval_s")
        gauge = measure(self.paths, self.settings)
        self.assertEqual(gauge.closed[0].owner, ())
        self.assertEqual(gauge.current.owner if gauge.current else (), ("options set: wake_interval_s",))

    def test_the_core_code_changing_between_two_starts_is_an_owner_change(self) -> None:
        self.paths.status_file.write_text(json.dumps({"wake": 4}), encoding="utf-8")
        self.assertFalse(note_core_code(self.paths, 5_000_000), "the first start only remembers the code")
        self.assertFalse(note_core_code(self.paths, 5_000_000), "the same code is no change")
        (self.paths.core / "extra.py").write_text("X = 1\n", encoding="utf-8")
        self.assertTrue(note_core_code(self.paths, 5_000_000))
        self.assertEqual(owner_changes(self.paths, 5_000_000), [(4, "the core code changed")])

    def test_every_runner_start_compares_the_core_code(self) -> None:
        runner = make_runner(self, ScriptedClient())
        self.assertEqual(runner.loop(0), 0)
        self.assertTrue((runner.paths.state / CORE_PRINT_FILE).is_file())


class AnchorTests(GaugeTestCase):
    def test_epochs_stay_aligned_while_old_epochs_are_dropped(self) -> None:
        for _ in range(2 * (EPOCHS_KEPT + 4) + 1):
            self.wake(1.0)
            self.text()
        anchor = json.loads((self.paths.state / ANCHOR_FILE).read_text(encoding="utf-8"))["wake"]
        self.assertEqual(anchor % 2, 1, "an epoch of 2 always begins at an odd wake")
        gauge = measure(self.paths, self.settings)
        self.assertEqual((gauge.current.wakes if gauge.current else 0), 1)
        self.assertLessEqual(len(gauge.closed), EPOCHS_KEPT + 1)

    def test_reading_the_gauge_never_moves_the_anchor(self) -> None:
        self.wake(1.0)
        measure(self.paths, self.settings)
        self.assertFalse((self.paths.state / ANCHOR_FILE).exists())


class OwnerSettingTests(unittest.TestCase):
    def test_the_epoch_is_an_owner_definition_with_a_range(self) -> None:
        spec = OPTION_SPECS["rsi_epoch_wakes"]
        self.assertEqual((spec.section, spec.key, spec.low, spec.high), ("steer", "rsi_epoch_wakes", 2, 1000))
        self.assertNotIn("rsi_epoch_wakes", TUNABLE, "neither the organism nor the Driver may redefine an epoch")
        paths = make_project(temp_dir(self) / "proj")
        self.assertEqual(fast_settings(paths).steer.rsi_epoch_wakes, 10)


class WiringTests(unittest.TestCase):
    def test_every_wake_is_told_the_gauge_the_first_one_too(self) -> None:
        client = ScriptedClient()
        runner = make_runner(self, client)
        wake_once(runner.org, 1)
        self.assertIn("Improvement rate (gain per 100k tokens written", json.dumps(client.last_messages))
        wake_once(runner.org, 2)
        self.assertIn("(1 of 10 wakes)", json.dumps(client.last_messages), "the note of wake 2 counts wake 1")

    def test_the_gauge_has_its_own_section_never_under_what_broke(self) -> None:
        client = ScriptedClient()
        runner = make_runner(self, client)
        wake_once(runner.org, 1)
        wake_once(runner.org, 2)
        prompt = "\n".join(str(message.get("content", "")) for message in client.last_messages if isinstance(message, dict))
        section = prompt.split(f"## {GAUGE_SECTION}\n", 1)
        self.assertEqual(len(section), 2, "the gauge is a section of its own")
        self.assertTrue(section[1].startswith("Improvement rate (gain per 100k tokens written"))
        broke = prompt.split("## What broke\n", 1)
        self.assertTrue(len(broke) == 1 or "Improvement rate" not in broke[1].split("\n## ", 1)[0])

    def test_the_dashboard_status_carries_the_gauge(self) -> None:
        from core.dashboard import build_status
        runner = make_runner(self, ScriptedClient())
        wake_once(runner.org, 1)
        status = build_status(runner.org, ChatThread(runner.paths.state / "chat.jsonl", 10))
        self.assertEqual(status["rsi"]["epoch_wakes"], 10)
        self.assertEqual(status["rsi"]["current_wakes"], 1)
        self.assertIn("RSI needs", status["rsi"]["caption"])


if __name__ == "__main__":
    unittest.main()
