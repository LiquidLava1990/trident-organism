"""Reflex selection: the reflex rows of DESIGN.md sections 6 and 6b, in order; every other wake goes to a loop.
History summary. Loop trigger signals. RAM reading."""

from __future__ import annotations

import dataclasses
import unittest
from pathlib import Path

from core.settings import REWARD_CHECKS, REWARD_WORLD, UrgeSettings
from core.vitals import (
    AREAS, HistorySummary, Vitals, areas_of, core_working_set_mb, is_stagnant, loop_signals, select_reflex, summarize_history,
)

POLICY = UrgeSettings(exam_every=5, explore_after=6, prune_at_percent=50, reverts_before_prune=3, pain_window=10)


def vitals(**changes: object) -> Vitals:
    history = changes.pop("history", HistorySummary(last_verdict="KEPT"))
    base = Vitals(
        health_ok=True, health_detail="", failing_checks=[], score_passing=1, score_total=1,
        size_bytes=dict.fromkeys(AREAS, 0), size_percent=dict.fromkeys(AREAS, 1.0), unread_seeds=[],
        unread_owner=0, journal_empty=False, healed=False, history=history,  # type: ignore[arg-type]
    )
    return dataclasses.replace(base, **changes)


class ReflexTableTests(unittest.TestCase):
    def urge(self, **changes: object) -> str | None:
        reflex = select_reflex(vitals(**changes), POLICY)
        return None if reflex is None else reflex.name

    def test_row1_birth_when_journal_empty(self) -> None:
        self.assertEqual(self.urge(journal_empty=True, healed=True, unread_owner=3), "BIRTH")

    def test_row2_heal_repair_after_heal(self) -> None:
        self.assertEqual(self.urge(healed=True, unread_owner=1), "HEAL-REPAIR")

    def test_row2_heal_repair_after_revert(self) -> None:
        self.assertEqual(self.urge(history=HistorySummary(last_verdict="REVERTED", reverts_in_row=1)), "HEAL-REPAIR")

    def test_row2_three_reverts_in_a_row_give_prune(self) -> None:
        self.assertEqual(self.urge(history=HistorySummary(last_verdict="REVERTED", reverts_in_row=3)), "PRUNE")

    def test_row3_owner(self) -> None:
        self.assertEqual(self.urge(unread_owner=1, size_percent=dict.fromkeys(AREAS, 99.0)), "OWNER")

    def test_row4_prune_at_50_percent(self) -> None:
        self.assertEqual(self.urge(size_percent=dict.fromkeys(AREAS, 1.0) | {"memory": 50.0}), "PRUNE")
        self.assertIsNone(self.urge(size_percent=dict.fromkeys(AREAS, 49.9)))

    def test_no_reflex_leaves_the_wake_to_the_loops(self) -> None:
        self.assertIsNone(self.urge(history=HistorySummary(last_verdict="KEPT", kept_since_exam=5, stagnation=9)))
        self.assertIsNone(self.urge())

    def test_stagnation_threshold(self) -> None:
        self.assertTrue(is_stagnant(vitals(history=HistorySummary(last_verdict="KEPT", stagnation=6)), POLICY))
        self.assertFalse(is_stagnant(vitals(history=HistorySummary(last_verdict="KEPT", stagnation=5)), POLICY))

    def test_loop_signals_name_the_vitals_a_trigger_can_compare(self) -> None:
        signals = loop_signals(vitals(history=HistorySummary(last_verdict="KEPT", kept_since_exam=5)), POLICY, True)
        self.assertEqual((signals["kept_since_exam"], signals["exam_every"], signals["world_enabled"]), (5, 5, 1))
        self.assertEqual(signals["world_level"], -1)


class HistoryTests(unittest.TestCase):
    def test_summary(self) -> None:
        records = [
            {"wake": 1, "urge": "BIRTH", "verdict": "KEPT", "label": "BETTER", "model_calls": 10, "lane_seconds": 5.0, "kinds": ["MEASURE"]},
            {"wake": 2, "urge": "EXAM", "verdict": "KEPT", "label": "NEUTRAL", "model_calls": 4, "lane_seconds": 1.0, "kinds": ["world"]},
            {"wake": 3, "urge": "IMPROVE", "verdict": "KEPT", "label": "NEUTRAL", "model_calls": 2, "lane_seconds": 1.0, "kinds": ["self"]},
            {"wake": 4, "urge": "IMPROVE", "verdict": "REVERTED", "label": "", "model_calls": 4, "lane_seconds": 1.0, "kinds": ["self"]},
            {"wake": 5, "urge": "HEAL-REPAIR", "verdict": "REVERTED", "label": "", "model_calls": 4, "lane_seconds": 2.0, "kinds": []},
        ]
        summary = summarize_history(records, 10, REWARD_CHECKS)
        self.assertEqual(summary.last_verdict, "REVERTED")
        self.assertEqual(summary.reverts_in_row, 2)
        self.assertEqual(summary.reverts_recent, 2)
        self.assertEqual(summary.stagnation, 4)
        self.assertEqual(summary.kept_since_exam, 1)
        self.assertEqual(summary.last_energy.model_calls, 4)
        self.assertEqual(summary.energy_per_better.model_calls, 24)
        self.assertEqual(summary.recent_kinds, ["MEASURE", "world", "self"])
        self.assertEqual(summary.wakes, 5)

    def test_tokens_written_are_part_of_the_energy(self) -> None:
        records = [
            {"wake": 1, "verdict": "KEPT", "label": "BETTER", "model_calls": 10, "lane_seconds": 5.0, "tokens_out": 3000},
            {"wake": 2, "verdict": "KEPT", "label": "NEUTRAL", "model_calls": 4, "lane_seconds": 1.0, "tokens_out": 1000},
        ]
        summary = summarize_history(records, 10, REWARD_CHECKS)
        self.assertEqual(summary.last_energy.tokens_out, 1000)
        self.assertEqual(summary.energy_per_better.tokens_out, 4000)

    def test_a_wake_record_carries_the_tokens_written(self) -> None:
        from core.referee import WakeRecord
        self.assertEqual(WakeRecord(time="t", wake=1, urge="IMPROVE", tokens_out=7).tokens_out, 7)

    def test_under_world_stagnation_counts_the_wakes_since_the_world_paid(self) -> None:
        records = [
            {"wake": 1, "verdict": "KEPT", "label": "BETTER"},
            {"wake": 2, "verdict": "KEPT", "label": "NEUTRAL", "world_gain": 0.4},
            {"wake": 3, "verdict": "KEPT", "label": "BETTER"},
            {"wake": 4, "verdict": "KEPT", "label": "NEUTRAL", "world_gain": -0.2},
        ]
        self.assertEqual(summarize_history(records, 10, REWARD_WORLD).stagnation, 2)
        self.assertEqual(summarize_history(records, 10, REWARD_CHECKS).stagnation, 1)
        self.assertIn("since an exam last paid you", vitals(history=HistorySummary(stagnation=3)).text())
        checks = HistorySummary(stagnation=3, reward=REWARD_CHECKS)
        self.assertIn("since the last BETTER verdict", vitals(history=checks).text())

    def test_empty_history(self) -> None:
        self.assertEqual(summarize_history([], 10, REWARD_WORLD), HistorySummary())


class AreaTests(unittest.TestCase):
    def test_budget_areas(self) -> None:
        self.assertEqual(areas_of("self/a.py"), ("body", "self"))
        self.assertEqual(areas_of("memory/lessons.md"), ("body", "memory"))
        self.assertEqual(areas_of("memory/store/index.db"), ("memory",))
        self.assertEqual(areas_of("downloads/repo/x"), ("downloads",))
        self.assertEqual(areas_of("work/out.txt"), ("body",))
        self.assertEqual(areas_of("outbox/note.md"), ())


class StepClock:
    """A clock that moves step seconds every time it is read."""

    def __init__(self, step: float) -> None:
        self.step = step
        self.now = 0.0
        self.calls = 0

    def __call__(self) -> float:
        self.calls += 1
        self.now += self.step
        return self.now


class WalkTests(unittest.TestCase):
    """The size walk (budgets.walk_seconds is a floor): its time follows the last complete walk; a cut walk says so
    and never counts less than the last complete one."""

    def setUp(self) -> None:
        from org_helpers import temp_dir
        self.body = temp_dir(self) / "body"
        for relative, size in (("self/a.py", 100), ("memory/notes/b.md", 50), ("work/deep/er/c.txt", 10)):
            path = self.body / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x" * size)

    def test_a_cut_walk_says_so_and_never_shrinks_the_figure(self) -> None:
        from core.vitals import WalkBook
        clock = StepClock(0.001)
        book = WalkBook(clock)
        whole = book.parts(self.body, 1.0)
        self.assertEqual((whole["body"], whole["self"]), (160, 100))
        self.assertEqual(book.cut_note(self.body), "")
        clock.step = 100.0
        with self.assertLogs("organism.vitals", "WARNING") as logged:
            cut = book.parts(self.body, 1.0)
        self.assertEqual(cut, whole, "a cut walk never counts less than the last complete one")
        self.assertIn("cut short", book.cut_note(self.body))
        self.assertIn("cut short", logged.output[0])

    def test_a_cut_walk_is_one_plain_line_in_the_vitals(self) -> None:
        self.assertNotIn("size walk", vitals().text())
        line = next(line for line in vitals(size_walk_cut=True).text().splitlines() if "size walk" in line)
        self.assertIn("cut short", line)
        self.assertNotIn(str(self.body), line, "no machine path reaches the organism")

    def test_the_size_ledger_tells_whether_its_last_walk_was_cut(self) -> None:
        from unittest import mock

        from core import vitals as vitals_module
        from core.vitals import SizeLedger, WalkBook
        clock = StepClock(0.001)
        with mock.patch.object(vitals_module, "WALKS", WalkBook(clock)):
            ledger = SizeLedger(self.body)
            ledger.remeasure(1.0)
            self.assertFalse(ledger.walk_cut())
            clock.step = 100.0
            with self.assertLogs("organism.vitals", "WARNING"):
                ledger.remeasure(1.0)
            self.assertTrue(ledger.walk_cut())

    def test_the_walk_time_follows_the_last_complete_walk(self) -> None:
        from core.vitals import WalkBook
        clock = StepClock(1.0)
        book = WalkBook(clock)
        self.assertEqual(book.time_for(self.body, 10.0), 10.0, "never walked: the configured floor")
        book.parts(self.body, 1000.0)
        took = (clock.calls - 1) * 1.0
        self.assertEqual(book.time_for(self.body, 1.0), 2 * took)
        self.assertEqual(book.time_for(self.body, 1000.0), 1000.0, "never under the floor")

    def test_walks_cut_again_and_again_never_get_more_than_the_cap(self) -> None:
        """A cut walk gives the next walk the time it used, and the next gets twice that: without a cap a body too
        big to walk would double its walk time every wake."""
        from core.vitals import WALK_CAP_S, WalkBook
        self.assertEqual(WALK_CAP_S, 600.0, "the top of the walk_seconds option range")
        clock = StepClock(100.0)
        book = WalkBook(clock)
        for _ in range(6):
            with self.assertLogs("organism.vitals", "WARNING"):
                book.parts(self.body, 1.0)
            self.assertLessEqual(book.time_for(self.body, 1.0), WALK_CAP_S)
        self.assertEqual(book.time_for(self.body, 1.0), WALK_CAP_S)

    def test_a_walk_touches_the_heartbeat(self) -> None:
        from core.vitals import WalkBook
        beats: list[int] = []
        book = WalkBook(StepClock(0.6))
        book.attach(self.body.parent / "state" / "size_walks.json", lambda: beats.append(1))
        book.parts(self.body, 1000.0)
        self.assertGreaterEqual(len(beats), 2, "a long walk beats while it runs, not only once")

    def test_the_last_complete_walk_survives_a_restart(self) -> None:
        from core.vitals import WalkBook
        state = self.body.parent / "state"
        state.mkdir()
        clock = StepClock(1.0)
        first = WalkBook(clock)
        first.attach(state / "size_walks.json", lambda: None)
        whole = first.parts(self.body, 1000.0)
        restarted = WalkBook(clock)
        restarted.attach(state / "size_walks.json", lambda: None)
        self.assertEqual(restarted.time_for(self.body, 1.0), first.time_for(self.body, 1.0))
        clock.step = 100.0
        with self.assertLogs("organism.vitals", "WARNING"):
            self.assertEqual(restarted.parts(self.body, 1.0), whole, "a cut walk after a restart still counts the last whole one")

    def test_the_kept_walks_are_bounded_and_a_corrupt_file_starts_empty(self) -> None:
        import json

        from core.vitals import WALKS_KEPT, WalkBook
        state = self.body.parent / "state"
        state.mkdir()
        (state / "size_walks.json").write_text("{not json", encoding="utf-8")
        book = WalkBook(StepClock(0.001))
        with self.assertLogs("organism.vitals", "WARNING"):
            book.attach(state / "size_walks.json", lambda: None)
        self.assertEqual(book.time_for(self.body, 7.0), 7.0)
        for number in range(WALKS_KEPT + 5):
            folder = self.body.parent / "many" / str(number)
            folder.mkdir(parents=True)
            book.parts(folder, 1.0)
        kept = json.loads((state / "size_walks.json").read_text(encoding="utf-8"))
        self.assertEqual(len(kept), WALKS_KEPT)
        (state / "size_walks.json").write_text(json.dumps({"x|parts": "junk", "y|parts": {"seconds": True, "sizes": {}}}), encoding="utf-8")
        book.attach(state / "size_walks.json", lambda: None)
        self.assertEqual(book.time_for(Path("x"), 3.0), 3.0, "malformed entries are skipped")

    def test_the_runner_keeps_size_walks_in_state(self) -> None:
        from org_helpers import make_runner

        from core.vitals import SIZE_WALKS_FILE, measure_parts
        runner = make_runner(self, object())
        measure_parts(runner.paths.body, 5.0)
        self.assertTrue((runner.paths.state / SIZE_WALKS_FILE).is_file())


class RamTests(unittest.TestCase):
    def test_working_set_is_measured(self) -> None:
        self.assertGreater(core_working_set_mb(), 1.0)


if __name__ == "__main__":
    unittest.main()
