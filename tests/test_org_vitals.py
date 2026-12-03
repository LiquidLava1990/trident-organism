"""Reflex selection: the reflex rows of DESIGN.md sections 6 and 6b, in order; every other wake goes to a loop.
History summary. Loop trigger signals. RAM reading."""

from __future__ import annotations

import dataclasses
import itertools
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


def littered(loose: int = 60, since_tidy: int = 10, kept_since_exam: int = 0, **changes: object) -> Vitals:
    """Vitals where TIDY may fire under POLICY: loose files at tidy_at, tidy_gap wakes since the last TIDY, no exam due."""
    history = HistorySummary(last_verdict="KEPT", since_tidy=since_tidy, kept_since_exam=kept_since_exam)
    return vitals(**({"loose_files": loose, "history": history, "world_level": 1} | changes))


def reflex_name(found: Vitals, policy: UrgeSettings = POLICY) -> str | None:
    reflex = select_reflex(found, policy)
    return None if reflex is None else reflex.name


class TidyReflexTests(unittest.TestCase):
    """P-58 B3: the TIDY reflex, after OWNER and size PRUNE, at most once per tidy_gap wakes, never over a due exam."""

    def test_tidy_fires_at_tidy_at_after_owner_and_prune(self) -> None:
        self.assertEqual(reflex_name(littered()), "TIDY")
        self.assertIsNone(reflex_name(littered(loose=POLICY.tidy_at - 1)))

    def test_owner_and_size_prune_win_over_tidy(self) -> None:
        self.assertEqual(reflex_name(littered(unread_owner=1)), "OWNER")
        self.assertEqual(reflex_name(littered(size_percent=dict.fromkeys(AREAS, 1.0) | {"self": 90.0})), "PRUNE")
        self.assertEqual(reflex_name(littered(healed=True)), "HEAL-REPAIR")

    def test_tidy_waits_tidy_gap_wakes_after_the_last_tidy(self) -> None:
        self.assertIsNone(reflex_name(littered(since_tidy=POLICY.tidy_gap - 1)))
        rows = [{"wake": 1, "urge": "TIDY", "verdict": "KEPT"}, {"wake": 2, "urge": "IMPROVE", "verdict": "KEPT"},
                {"wake": 3, "urge": "IMPROVE", "verdict": "VOIDED"}, {"wake": 4, "urge": "IMPROVE", "verdict": "REVERTED"}]
        self.assertEqual(summarize_history(rows, 10, REWARD_WORLD).since_tidy, 2, "voided wakes do not count")

    def test_no_tidy_in_the_history_window_sets_no_limit(self) -> None:
        """Review NIT 6: since_tidy is counted over the history rows read, so with no TIDY among them any tidy_gap (up
        to its owner maximum 1000) must be met, or a large gap never fires."""
        rows = [{"wake": wake, "urge": "IMPROVE", "verdict": "KEPT"} for wake in range(1, 40)]
        for history in (summarize_history(rows, 10, REWARD_WORLD), summarize_history([], 10, REWARD_WORLD)):
            littered_vitals = littered(history=dataclasses.replace(history, last_verdict="KEPT", kept_since_exam=0))
            self.assertEqual(reflex_name(littered_vitals, dataclasses.replace(POLICY, tidy_gap=1000)), "TIDY")

    def test_tidy_yields_to_a_due_exam(self) -> None:
        self.assertIsNone(reflex_name(littered(kept_since_exam=POLICY.exam_every)))
        self.assertEqual(reflex_name(littered(kept_since_exam=POLICY.exam_every - 1)), "TIDY")

    def test_tidy_yields_to_a_pending_or_held_exam(self) -> None:
        """A held exam reopens in the next wake whatever the urge, and a TIDY row would not reset kept_since_exam."""
        self.assertIsNone(reflex_name(littered(exam_pending=True)))
        self.assertIsNone(reflex_name(littered(exam_pending=True, world_level=None)))

    def test_tidy_ignores_exam_cadence_when_the_world_is_off(self) -> None:
        self.assertEqual(reflex_name(littered(kept_since_exam=POLICY.exam_every, world_level=None)), "TIDY")

    def test_tidy_off_keeps_the_old_reflexes(self) -> None:
        off = dataclasses.replace(POLICY, tidy_reflex=False)
        histories = (HistorySummary(last_verdict="KEPT", since_tidy=99), HistorySummary(last_verdict="REVERTED", reverts_in_row=1, since_tidy=99),
                     HistorySummary(last_verdict="REVERTED", reverts_in_row=3, since_tidy=99))
        fixtures = [vitals(healed=healed, history=history, unread_owner=owner, size_percent=dict.fromkeys(AREAS, percent), world_level=1)
                    for healed, history, owner, percent in itertools.product((False, True), histories, (0, 2), (1.0, 60.0))]
        self.assertGreaterEqual(len(fixtures), 20)
        for fixture in fixtures:
            old = reflex_name(fixture)  # no loose files: TIDY cannot fire, so this is the reflex table of before P-58
            self.assertEqual(reflex_name(dataclasses.replace(fixture, loose_files=10**6), off), old, fixture)

    def test_tidy_why_text_asks_to_sort_delete_and_stay_tidy(self) -> None:
        reflex = select_reflex(littered(loose=75), POLICY)
        assert reflex is not None
        for needed in ("75 loose files", "tidy_at 60", "tmp/", "self/loops/", '"loose_files >= 60"', "delete"):
            self.assertIn(needed, reflex.why)

    def test_200_wakes_of_littering_never_starve_exams(self) -> None:
        rows: list[dict[str, object]] = []
        tidy_count = 0
        for wake in range(1, 201):
            history = summarize_history(rows, POLICY.pain_window, REWARD_WORLD)
            exam_due = history.kept_since_exam >= POLICY.exam_every
            reflex = select_reflex(vitals(history=history, loose_files=2031 + 22 * wake, world_level=1), POLICY)
            urge = reflex.name if reflex is not None else ("EXAM" if exam_due else "IMPROVE")
            self.assertFalse(exam_due and urge == "TIDY", f"wake {wake}: TIDY took a wake the exam trigger held")
            tidy_count += urge == "TIDY"
            rows.append({"wake": wake, "urge": urge, "verdict": "KEPT"})
        self.assertGreater(tidy_count, 0)
        self.assertLessEqual(tidy_count, 20)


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


class CutClock:
    """A clock standing still until cut_after(reads) is set: from then on, past that many reads, it jumps far ahead,
    so a walk's deadline passes at a chosen point."""

    def __init__(self) -> None:
        self.now = 0.0
        self.left: int | None = None

    def cut_after(self, reads: int | None) -> None:
        self.left = reads

    def __call__(self) -> float:
        if self.left is not None:
            self.left -= 1
            if self.left < 0:
                self.now += 1000.0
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


class LooseFileTests(unittest.TestCase):
    """P-58 B2: loose_files, counted inside the one whole-body parts walk."""

    LOOSE = ("a.py", "TMP_X.PY", "work/tmp_y.py", "memory/store/tmp_q.txt")
    TIDY = ("OBJECTIVE.md", "self/tool.py", "tmp/tmp_z.py", "work/keep.py", "work/deep/keep.py")

    def setUp(self) -> None:
        from org_helpers import temp_dir
        self.body = temp_dir(self) / "body"
        (self.body / "tools").mkdir(parents=True)  # a folder at the root is structure, never a loose file
        self.write(*self.LOOSE, *self.TIDY)

    def write(self, *relatives: str) -> None:
        for relative in relatives:
            path = self.body / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"x" * 10)

    def test_files_shoved_into_a_new_root_folder_still_count(self) -> None:
        """Moving loose root files into one new root folder does not clear the vital: files directly inside a root
        folder outside the layout count, one level deep."""
        from core.vitals import LOOSE_FILES, WalkBook
        self.write("junk/a.py", "JUNK/b.txt", "junk/deep/c.py")
        self.assertEqual(WalkBook(StepClock(0.001)).parts(self.body, 1.0)[LOOSE_FILES], len(self.LOOSE) + 2)

    def test_a_cut_walk_after_tidying_counts_what_it_saw_at_the_root(self) -> None:
        """A cut walk never keeps a stale larger loose count: once it covered the root it reports its own count,
        before that the last complete one."""
        from core.vitals import LOOSE_FILES, WalkBook
        self.write(*(f"litter_{number}.py" for number in range(2031)))
        clock = CutClock()
        book = WalkBook(clock)
        self.assertEqual(book.parts(self.body, 1.0)[LOOSE_FILES], 2031 + len(self.LOOSE))
        for number in range(2031):
            (self.body / f"litter_{number}.py").unlink()
        clock.cut_after(3)  # the root is scanned, then the deadline passes
        with self.assertLogs("organism.vitals", "WARNING"):
            self.assertEqual(book.parts(self.body, 1.0)[LOOSE_FILES], 2)  # a.py and TMP_X.PY at the root
        clock.cut_after(None)
        self.assertEqual(book.parts(self.body, 1.0)[LOOSE_FILES], len(self.LOOSE))
        clock.cut_after(2)  # cut before the root is scanned
        with self.assertLogs("organism.vitals", "WARNING"):
            self.assertEqual(book.parts(self.body, 1.0)[LOOSE_FILES], len(self.LOOSE), "the last complete count")

    def test_loose_files_counts_root_files_and_tmp_names_outside_tmp(self) -> None:
        from core.vitals import LOOSE_FILES, WalkBook
        self.assertEqual(WalkBook(StepClock(0.001)).parts(self.body, 1.0)[LOOSE_FILES], len(self.LOOSE))

    def test_loose_files_rides_the_one_parts_walk(self) -> None:
        from unittest import mock

        from core import vitals as vitals_module
        from core.vitals import SizeLedger, WalkBook
        scanned: list[str] = []
        real_scan = vitals_module._scan

        def counting_scan(folder: Path, skip: frozenset[str]) -> tuple[list[tuple[Path, int]], list[Path]]:
            scanned.append(str(folder))
            return real_scan(folder, skip)

        with mock.patch.object(vitals_module, "WALKS", WalkBook(StepClock(0.001))), \
                mock.patch.object(vitals_module, "_scan", counting_scan):
            ledger = SizeLedger(self.body)
            ledger.remeasure(1.0)
        self.assertEqual(ledger.loose_files(), len(self.LOOSE))
        self.assertEqual(len(scanned), len(set(scanned)), "every folder is scanned once")
        self.assertEqual(len(scanned), 1 + sum(1 for path in self.body.rglob("*") if path.is_dir()))

    def test_a_walk_cut_before_the_root_keeps_the_last_complete_loose_count(self) -> None:
        from core.vitals import LOOSE_FILES, WalkBook
        clock = StepClock(0.001)
        book = WalkBook(clock)
        self.assertEqual(book.parts(self.body, 1.0)[LOOSE_FILES], len(self.LOOSE))
        clock.step = 100.0
        with self.assertLogs("organism.vitals", "WARNING"):
            self.assertEqual(book.parts(self.body, 1.0)[LOOSE_FILES], len(self.LOOSE))

    def test_vitals_text_names_clutter_and_the_signal(self) -> None:
        line = next(line for line in vitals(loose_files=7).text().splitlines() if "clutter" in line)
        self.assertIn("7 loose files", line)
        self.assertIn("loose_files", line.split("loop signal", 1)[1])

    def test_loop_signals_carry_loose_files_and_tidy_at(self) -> None:
        from core.loops import parse_trigger, trigger_holds, unknown_signals
        signals = loop_signals(vitals(loose_files=75), POLICY, True)
        self.assertEqual((signals["loose_files"], signals["tidy_at"]), (75, POLICY.tidy_at))
        for text in ("loose_files >= 50", "loose_files >= tidy_at"):
            trigger = parse_trigger(text)
            self.assertEqual(unknown_signals(trigger, signals), [], text)
            self.assertTrue(trigger_holds(trigger, signals), text)


class RamTests(unittest.TestCase):
    def test_working_set_is_measured(self) -> None:
        self.assertGreater(core_working_set_mb(), 1.0)


if __name__ == "__main__":
    unittest.main()
