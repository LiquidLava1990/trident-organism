"""P5 and P6 of a core change proposal (P-41 S15): apply, the watch, rollback, probation, rates and the boot guard.

A change that passed its suite goes live in the gap between wakes: written into the slot that is not live, asked every
fixture as the live `cortex` container, then live.json switched to it with a watch block and main moved. After every
wake the watcher measures only what the kernel wrote against the wakes before the apply, and any of the plan's
rollback rules puts the slot before it back at once. A change that survives its window is kept, its tests frozen, and
its probation judged on the exam sittings after. A crash at any write point of apply or rollback leaves one runnable
live slot, and the next start finishes what was begun. Here the containers are stood in for by the host Python running
the real harness (LocalCortex); test_sandbox_cortex proves the containers themselves.
"""

from __future__ import annotations

import dataclasses
import json
import math
import shutil
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

from org_helpers import fast_settings, temp_dir
from test_org_cortex_backstops import HostileHost
from test_selfapply_pipeline import GOOD_WORDS, MANIFEST_WITH_TEXT, PLAIN_TEST, WORDS_TEST, LocalCortex, _Pipeline

from core import selfapply
from core.errors import SandboxError
from core.selfapply import CortexRepo, LiveRecord, SelfApply, StartFacts, manifest_digest, reconcile_at_start, tree_manifest
from core.settings import Paths, read_options
from core.snapshot import resolve_git
from core.tuning import Tuning

APPLIED_AT = 10  # the wake after which the change is applied
POLL_S, POLL_LIMIT_S = 0.2, 60.0
HOOK_CHANGE = {"policies/words.py": GOOD_WORDS, "tests/test_words.py": WORDS_TEST, "MANIFEST.json": MANIFEST_WITH_TEXT,
               "tests/test_extra.py": PLAIN_TEST}


def row(wake: int, verdict: str = "KEPT", tokens: int = 100, faults: int = 0, **extra: object) -> dict[str, object]:
    return {"wake": wake, "verdict": verdict, "tokens_out": tokens, "cortex_faults": faults} | extra


def quick_suite(proposal_id: str) -> list[str]:
    return [sys.executable, "-I", "-c", "print('OK')"]


class PowerLoss(BaseException):
    """A crash at a write point: nothing after it runs, nothing catches it."""


class _BrokenCortex(LocalCortex):
    """A live cortex container whose workers cannot start."""

    def start_cortex_worker(self, tree: Path, script_rel: str, *, test: bool = False) -> object:
        raise SandboxError("the cortex container could not start its worker")


class _Apply(_Pipeline):
    def setUp(self) -> None:
        super().setUp()
        self.use(self.paths)
        self.history = [row(wake) for wake in range(1, APPLIED_AT + 1)]  # all kept before the apply: b = 0

    def use(self, paths: Paths) -> None:
        self.paths = paths
        self.settings = fast_settings(paths)
        self.repo = CortexRepo(resolve_git("git"), paths.cortex_git)
        self.desk = SelfApply(paths, self.settings, self.repo, suite_command=quick_suite)
        self.cortex = LocalCortex(paths.cortex)
        self.set_wake(APPLIED_AT)

    def set_wake(self, wake: int) -> None:
        self.paths.status_file.parent.mkdir(parents=True, exist_ok=True)
        self.paths.status_file.write_text(json.dumps({"wake": wake}), encoding="utf-8")

    def to_apply(self, changes: dict[str, str] | None = None) -> str:
        """A proposal through P1 to P4 (the suite polled as the gaps do), waiting at apply."""
        proposal_id = self.submit(changes or HOOK_CHANGE)
        deadline = time.monotonic() + POLL_LIMIT_S
        while self.record(proposal_id)["state"] in (selfapply.MERGE, selfapply.STATIC, selfapply.CONTAINED, selfapply.SUITE):
            self.assertLess(time.monotonic(), deadline, self.result(proposal_id))
            with mock.patch.object(SelfApply, "_apply", lambda desk, record, cortex: selfapply.StageOutcome(False, "held", waiting=True)):
                self.advance()
            time.sleep(POLL_S)
        self.assertEqual(self.record(proposal_id)["state"], selfapply.APPLY, self.result(proposal_id))
        return proposal_id

    def applied(self) -> str:
        proposal_id = self.to_apply()
        self.advance()
        self.assertEqual(self.record(proposal_id)["state"], selfapply.APPLIED, self.result(proposal_id))
        return proposal_id

    def live(self) -> selfapply.LiveSlot:
        live = LiveRecord(self.paths.live_record).read()
        assert live is not None
        return live

    def assert_runnable(self) -> None:
        live = self.live()
        folder = self.paths.cortex_slots / live.slot
        self.assertEqual(manifest_digest(tree_manifest(folder)), live.manifest, f"slot {live.slot} does not match live.json")
        self.assertTrue((folder / selfapply.HARNESS_NAME).is_file())

    def ledger(self) -> list[dict[str, object]]:
        return [json.loads(line) for line in (self.paths.selfapply / selfapply.LEDGER_FILE).read_text(encoding="utf-8").splitlines()]

    def rates(self) -> dict[str, object]:
        return json.loads((self.paths.selfapply / selfapply.RATES_FILE).read_text(encoding="utf-8"))

    def pipeline(self) -> dict[str, object]:
        return json.loads((self.paths.selfapply / selfapply.PIPELINE_FILE).read_text(encoding="utf-8"))

    def watch(self, *rows: dict[str, object], alarms: list[dict[str, object]] | None = None) -> str:
        self.history += list(rows)
        return self.desk.watch(self.history, alarms or [], self.history)  # the exam rows of these tests stand in for sittings

    def assert_rolled_back(self, proposal_id: str, *reason_parts: str) -> None:
        record = self.record(proposal_id)
        self.assertEqual((record["state"], record["verdict"]), (selfapply.ROLLED_BACK, "ROLLED BACK"), self.result(proposal_id))
        for part in reason_parts:
            self.assertIn(part, record["reason"])
        previous = record["previous"]
        self.assertEqual((self.live().slot, self.live().commit), (previous["slot"], previous["commit"]))
        self.assertIsNone(LiveRecord(self.paths.live_record).watch())
        self.assert_runnable()
        main = self.repo.head(selfapply.MAIN)
        self.assertEqual(self.repo.tree_id(main), self.repo.tree_id(previous["commit"]))
        self.assertEqual(self.repo.tag(f"rolledback/{proposal_id}"), main)
        self.assertEqual((self.ledger()[-1]["id"], self.ledger()[-1]["state"]), (proposal_id, selfapply.ROLLED_BACK))
        self.assertIsNone(self.pipeline()["active"])
        rates = self.rates()
        self.assertEqual((rates["allowance"], rates["lines_cap"]), (1, 150))
        self.assertGreater(rates["cooldown_until"], APPLIED_AT)


class ApplyTests(_Apply):
    def test_a_change_goes_live_in_the_other_slot_with_its_watch_block(self) -> None:
        before = self.live()
        proposal_id = self.applied()
        record = self.record(proposal_id)
        live = self.live()
        self.assertEqual((before.slot, live.slot, live.commit), ("A", "B", record["candidate"]))
        self.assertEqual(self.repo.head(selfapply.MAIN), record["candidate"])
        self.assertEqual(self.repo.tag(f"applied/{proposal_id}"), record["candidate"])
        watch = LiveRecord(self.paths.live_record).watch()
        self.assertEqual({key: watch[key] for key in ("proposal", "applied_wake", "window")},
                         {"proposal": proposal_id, "applied_wake": APPLIED_AT, "window": self.settings.selfapply.watch_wakes})
        self.assertEqual(watch["previous"], {"slot": before.slot, "commit": before.commit, "manifest": before.manifest})
        self.assertIn(("slots/B", False), self.cortex.calls, "the slot was smoked as the live cortex container")
        self.assertEqual(self.pipeline()["active"], {"id": proposal_id, "stage": selfapply.WATCH})
        self.assertEqual((self.ledger()[-1]["state"], self.ledger()[-1]["verdict"]), (selfapply.APPLIED, "APPLIED"))
        self.assertEqual(list(self.rates()["applied"]), [proposal_id])
        self.assert_runnable()

    def test_a_slot_that_fails_its_smoke_never_goes_live(self) -> None:
        proposal_id = self.to_apply()
        self.cortex = _BrokenCortex(self.paths.cortex)
        self.advance()
        record = self.record(proposal_id)
        self.assertEqual(record["state"], selfapply.REJECTED, self.result(proposal_id))
        self.assertIn("could not start", record["reason"])
        self.assertEqual(self.live().slot, "A")
        self.assertIsNone(LiveRecord(self.paths.live_record).watch())

    def test_the_rates_hold_an_apply(self) -> None:
        (self.paths.selfapply / selfapply.RATES_FILE).write_text(json.dumps({"applied": {"x": time.time(), "y": time.time()}}), encoding="utf-8")
        proposal_id = self.to_apply()
        self.assertIn("waiting (it waits to be applied: 2 changes were applied in the last 24 hours", self.advance()[0])
        self.assertEqual(self.record(proposal_id)["state"], selfapply.APPLY)
        self.assertEqual(self.live().slot, "A")

    def test_a_rollback_cooldown_holds_an_apply(self) -> None:
        (self.paths.selfapply / selfapply.RATES_FILE).write_text(json.dumps({"cooldown_until": APPLIED_AT + 2}), encoding="utf-8")
        self.to_apply()
        self.assertIn(f"nothing is applied before wake {APPLIED_AT + 2}", self.advance()[0])

    def test_one_change_in_flight_the_queue_waits_while_it_is_watched(self) -> None:
        self.applied()
        waiting = self.submit({"text/later.md": "later\n"})
        self.assertFalse(self.desk.has_work())
        self.assertEqual(self.advance(), [])
        self.assertEqual(self.record(waiting)["state"], selfapply.MERGE)

    def test_the_window_doubles_for_loop_choice_and_self_tune(self) -> None:
        base = self.repo.head(selfapply.MAIN)
        folder = temp_dir(self) / "tree"
        shutil.copytree(self.paths.cortex_slots / "A", folder)
        (folder / "MANIFEST.json").write_text(json.dumps({"hooks": {"loop_choice": {"module": "policies.loop", "function": "pick", "interface": 1}}}), encoding="utf-8")
        changed = self.repo.commit_tree(folder, "window-test", "touches loop_choice")
        window = self.desk._window({"main": base, "candidate": changed})
        self.assertEqual(window, min(selfapply.WATCH_CAP_WAKES, 2 * self.settings.selfapply.watch_wakes))


class RollbackTriggerTests(_Apply):
    def test_a_failed_wake_rolls_back(self) -> None:
        proposal_id = self.applied()
        self.assertIn("rolled back", self.watch(row(11, "FAILED", tokens=0)))
        self.assert_rolled_back(proposal_id, "wake 11 FAILED")

    def test_a_rollback_puts_back_the_options_the_rolled_back_slot_moved(self) -> None:
        proposal_id = self.applied()
        settings = dataclasses.replace(self.settings, wake=dataclasses.replace(self.settings.wake, wake_interval_s=60.0, max_steps=40))
        self.paths.options.write_text(json.dumps({"max_steps": 40}), encoding="utf-8")  # the owner's, before the change
        hostile = HostileHost({"self_tune": {"moves": [{"option": "wake_interval_s", "value": 80.0, "reason": "slower"},
                                                      {"option": "max_steps", "value": 30, "reason": "fewer"}]}})
        Tuning(self.paths, lambda: settings).self_tune([], host=hostile)  # type: ignore[arg-type]
        self.assertEqual(read_options(self.paths.options), {"max_steps": 30, "wake_interval_s": 80.0})
        self.watch(row(11, "FAILED", tokens=0))
        self.assert_rolled_back(proposal_id, "wake 11 FAILED")
        self.assertEqual(read_options(self.paths.options), {"max_steps": 40}, "the slot's moves are undone, the owner's value is back")

    def test_three_fallbacks_roll_back(self) -> None:
        proposal_id = self.applied()
        self.watch(row(11, faults=3))
        self.assert_rolled_back(proposal_id, "fell back to the kernel's safe defaults 3 times")

    def test_fallbacks_in_two_wakes_roll_back(self) -> None:
        proposal_id = self.applied()
        self.assertEqual(self.watch(row(11, faults=1)), "")
        self.watch(row(12, faults=1))
        self.assert_rolled_back(proposal_id, "in 2 wakes")

    def test_a_new_alarm_since_the_apply_rolls_back_but_not_mind_unreachable_or_an_old_one(self) -> None:
        proposal_id = self.applied()
        old = {"name": "store_full", "since": "2000-01-01 00:00:00"}
        unreachable = {"name": "mind_unreachable", "since": "2999-01-01 00:00:00"}
        self.assertEqual(self.watch(row(11), alarms=[old, unreachable]), "")
        self.watch(row(12), alarms=[old, unreachable, {"name": "restarts", "since": "2999-01-01 00:00:00"}])
        self.assert_rolled_back(proposal_id, "the alarm restarts opened")

    def test_not_kept_wakes_over_the_baseline_roll_back_and_idle_counts_as_not_kept(self) -> None:
        proposal_id = self.applied()
        self.assertEqual(self.watch(row(11, "IDLE"), row(12, "IDLE", tokens=0)), "", "one not kept is within ceil(N x 0) + 1")
        self.watch(row(13, "REVERTED"))
        self.assert_rolled_back(proposal_id, "2 of its 2 watched wakes were not kept", "limit of 1")

    def test_voided_wakes_are_no_evidence_either_way(self) -> None:
        proposal_id = self.applied()
        self.assertEqual(self.watch(*(row(wake, "VOIDED", faults=3) for wake in range(11, 16))), "")
        self.assertEqual(self.record(proposal_id)["state"], selfapply.APPLIED, "a wake the node voided judged the change")
        measured = json.loads((self.paths.selfapply / "proposals" / proposal_id / selfapply.WATCH_FILE).read_text(encoding="utf-8"))
        self.assertEqual(measured["samples"], 0)

    def test_the_baseline_comes_from_the_wakes_before_the_apply(self) -> None:
        self.history = [row(wake, "IDLE" if wake % 2 else "KEPT") for wake in range(1, APPLIED_AT + 1)]  # b = 0.5
        proposal_id = self.applied()
        window = self.settings.selfapply.watch_wakes
        limit = math.ceil(window * 0.5) + 1
        self.watch(*(row(wake, "IDLE") for wake in range(11, 11 + min(limit, window - 1))))
        self.assertEqual(self.record(proposal_id)["state"], selfapply.APPLIED, f"not kept within ceil({window} x 0.5) + 1 = {limit}")
        measured = json.loads((self.paths.selfapply / "proposals" / proposal_id / selfapply.WATCH_FILE).read_text(encoding="utf-8"))
        self.assertEqual((measured["baseline"], measured["limit"]), (0.5, limit))

    def test_two_starts_without_a_finished_wake_roll_back(self) -> None:
        proposal_id = self.applied()
        self.assertEqual(self.desk.guard_start(self.cortex, StartFacts(starts_without_wake=1)), "")
        self.desk.guard_start(self.cortex, StartFacts(starts_without_wake=2))
        self.assert_rolled_back(proposal_id, "2 starts in a row")

    def test_a_failed_selftest_at_a_start_rolls_back(self) -> None:
        proposal_id = self.applied()
        self.desk.guard_start(None, StartFacts(selftest_ok=False))
        self.assert_rolled_back(proposal_id, "selftest failed")


class BootGuardTests(_Apply):
    def test_a_live_slot_whose_first_calls_fail_at_a_start_falls_back(self) -> None:
        proposal_id = self.applied()
        self.desk.guard_start(_BrokenCortex(self.paths.cortex), StartFacts())
        self.assert_rolled_back(proposal_id, "failed its first calls at a start", "could not start")

    def test_a_start_that_reconciled_to_another_slot_marks_the_change_rolled_back(self) -> None:
        proposal_id = self.applied()
        self.paths.live_record.write_text("{", encoding="utf-8")
        report = reconcile_at_start(self.paths, self.repo)
        self.assertEqual(report.slot, "A", "reconcile fell back to the record before the apply")
        self.desk.guard_start(self.cortex, StartFacts())
        self.assert_rolled_back(proposal_id, "fell back")

    def test_a_failed_reconcile_rolls_back(self) -> None:
        proposal_id = self.applied()
        self.desk.guard_start(self.cortex, StartFacts(reconcile_error="CortexError: no slot"))
        self.assert_rolled_back(proposal_id, "could not reconcile", "no slot")

    def test_a_sound_start_keeps_the_watch(self) -> None:
        proposal_id = self.applied()
        self.assertEqual(self.desk.guard_start(self.cortex, StartFacts()), "")
        self.assertEqual(self.record(proposal_id)["state"], selfapply.APPLIED)


class KeepAndProbationTests(_Apply):
    def keep(self) -> str:
        proposal_id = self.applied()
        window = self.settings.selfapply.watch_wakes
        for wake in range(APPLIED_AT + 1, APPLIED_AT + window):
            self.assertEqual(self.watch(row(wake)), "")
        self.assertEqual(self.watch(row(APPLIED_AT + window)), f"{proposal_id} kept")
        return proposal_id

    def test_a_good_change_is_kept_and_its_tests_frozen(self) -> None:
        proposal_id = self.keep()
        record = self.record(proposal_id)
        self.assertEqual((record["state"], record["verdict"]), (selfapply.KEPT, "KEPT"), self.result(proposal_id))
        registry = json.loads((self.paths.selfapply / selfapply.REGISTRY_FILE).read_text(encoding="utf-8"))
        slot = self.paths.cortex_slots / self.live().slot
        for path in ("tests/test_words.py", "tests/test_extra.py"):
            self.assertEqual(registry[path], selfapply._file_sha256(slot / path))
        self.assertIsNone(LiveRecord(self.paths.live_record).watch())
        self.assertEqual(self.live().commit, record["candidate"], "the kept change stays live as the new base")
        self.assertEqual(self.repo.head(selfapply.MAIN), record["candidate"])
        self.assertIsNone(self.pipeline()["active"])
        self.assertEqual(self.ledger()[-1]["state"], selfapply.KEPT)
        self.assertEqual(self.rates()["probation"]["proposal"], proposal_id)

    def test_a_frozen_test_blocks_a_later_change_that_drops_it(self) -> None:
        self.keep()
        problems = selfapply._test_problems([("D", "tests/test_extra.py")], [], self.desk._frozen())
        self.assertTrue(any("frozen test" in problem for problem in problems), problems)

    def sittings(self, before_passed: int, after_passed: int, after_levels: dict[str, int] | None = None) -> list[dict[str, object]]:
        """The 2 sittings before the apply put into the history (wakes 9 and 10), and the 2 after it was kept to watch."""
        levels = {"python": 2}
        self.history[APPLIED_AT - 2:APPLIED_AT] = [row(wake, exam_cases=10, exam_cases_passed=before_passed, exam_levels=levels)
                                                   for wake in (APPLIED_AT - 1, APPLIED_AT)]
        return [row(30 + offset, exam_cases=10, exam_cases_passed=after_passed, exam_levels=after_levels or levels) for offset in (1, 2)]

    def test_a_probation_that_passes_raises_the_rates(self) -> None:
        proposal_id = self.keep()
        first, second = self.sittings(8, 8)
        self.assertEqual(self.watch(first), "", "one sitting is not enough")
        self.assertIn(f"{proposal_id} probation passed", self.watch(second))
        rates = self.rates()
        self.assertEqual((rates["allowance"], rates["lines_cap"], rates["probation"]), (3, 450, None))

    def test_a_probation_that_fails_queues_the_revert_first(self) -> None:
        proposal_id = self.keep()
        later = self.submit({"text/later.md": "later\n"})
        self.assertIn(f"{proposal_id} probation failed", self.watch(*self.sittings(9, 5)))
        record = self.record(proposal_id)
        revert_id = record["reverted_by"]
        self.assertEqual(self.desk.queue(), [revert_id, later])
        revert = self.record(revert_id)
        self.assertEqual((revert["revert_of"], revert["state"]), (proposal_id, selfapply.MERGE))
        self.assertEqual(self.repo.tree_id(revert["commit"]), self.repo.tree_id(record["previous"]["commit"]))
        registry = json.loads((self.paths.selfapply / selfapply.REGISTRY_FILE).read_text(encoding="utf-8"))
        self.assertNotIn("tests/test_words.py", registry, "the reverted change's tests are no longer frozen")
        self.assertIsNone(self.rates()["probation"])

    def test_a_risen_family_level_excuses_a_lower_pass_rate(self) -> None:
        proposal_id = self.keep()
        self.assertIn(f"{proposal_id} probation passed", self.watch(*self.sittings(9, 5, {"python": 3})))


class ExamSittingsTests(unittest.TestCase):
    def test_a_world_log_entry_becomes_one_sitting_of_first_runs(self) -> None:
        entry = {"exam": 4, "kind": "practice", "wake": 12, "results": [
            {"family": "python", "level": 2, "runs": [{"passed": True, "cases_passed": 7, "cases_total": 8}]},
            {"family": "sql", "level": 1, "runs": [{"passed": False, "cases_passed": 1, "cases_total": 4}, {"passed": True, "cases_passed": 4, "cases_total": 4}]},
        ]}
        self.assertEqual(selfapply.exam_sittings([entry, "junk"]),
                         [{"wake": 12, "exam_cases": 12, "exam_cases_passed": 8, "exam_levels": {"python": 2, "sql": 1}}])

class CrashTests(_Apply):
    """A power loss at each write point of apply and of rollback, then a start: one runnable live slot, and the next
    gap or wake finishes the step."""

    def copy(self) -> None:
        root = temp_dir(self) / f"copy_{time.monotonic_ns()}"
        shutil.copytree(self.base, root)
        self.use(Paths(root))

    def crash_at(self, point: int, step: object) -> bool:
        """Run step with a power loss at its point-th write point; False when it has fewer write points."""
        seen: list[str] = []

        def write_point(name: str) -> None:
            seen.append(name)
            if len(seen) == point:
                raise PowerLoss(name)

        with mock.patch.object(selfapply, "_write_point", write_point):
            try:
                step()  # type: ignore[operator]
            except PowerLoss:
                return True
        return False

    def restart(self) -> None:
        reconcile_at_start(self.paths, self.repo)
        self.assert_runnable()
        self.desk.guard_start(self.cortex, StartFacts())
        self.assert_runnable()

    def test_a_crash_at_every_write_point_of_apply_leaves_one_runnable_slot(self) -> None:
        self.to_apply()
        self.base = self.paths.root
        point = 0
        while True:
            point += 1
            self.copy()
            proposal_id = self.pipeline()["active"]["id"]
            with self.subTest(point=point):
                if not self.crash_at(point, self.advance):
                    break
                self.restart()
                self.advance()
                record = self.record(proposal_id)
                self.assertEqual(record["state"], selfapply.APPLIED, self.result(proposal_id))
                self.assertEqual(self.live().commit, record["candidate"])
                self.assertEqual(self.repo.head(selfapply.MAIN), record["candidate"])
                self.assert_runnable()
        self.assertGreater(point, 8, "apply has fewer write points than expected: the crash loop proved little")

    def test_a_crash_at_every_write_point_of_rollback_leaves_one_runnable_slot(self) -> None:
        self.applied()
        self.base = self.paths.root
        failed = row(11, "FAILED")
        point = 0
        while True:
            point += 1
            self.copy()
            proposal_id = self.pipeline()["active"]["id"]
            with self.subTest(point=point):
                if not self.crash_at(point, lambda: self.desk.watch([*self.history, failed], [])):
                    break
                self.restart()
                if self.record(proposal_id)["state"] != selfapply.ROLLED_BACK:
                    self.desk.watch([*self.history, failed], [])
                self.assert_rolled_back(proposal_id)
        self.assertGreater(point, 6, "rollback has fewer write points than expected: the crash loop proved little")


if __name__ == "__main__":
    unittest.main()
