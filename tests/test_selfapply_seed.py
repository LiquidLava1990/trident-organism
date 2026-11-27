"""A builder's seed update reaches the live cortex through the pipeline (P-41).

The builders ship core/cortex_seed/; setup commits each changed seed on `upstream`. Between wakes the kernel files its
own proposal that three-way merges the new seed onto main (from the seed main last took in), and it goes through P1 to
P6 like any change. The organism's edits are kept, a file both changed keeps the organism's version and is named, and
the proposal never costs the organism its queue or its allowance. It is filed once per upstream commit.
"""

from __future__ import annotations

import json
import time
import unittest
from unittest import mock

from org_helpers import FakeFence, FakeSandbox, ScriptedClient, fast_settings, make_project, temp_dir
from test_selfapply_apply import POLL_LIMIT_S, POLL_S, _Apply, row
from test_selfapply_intake import small_seed

from core import selfapply
from core.install import birth
from core.runner import Runner
from core.selfapply import CortexRepo, SelfApply, import_seed
from core.selfapply_view import wake_notices
from core.snapshot import resolve_git

GUIDE = "# guide\n"
BUILDERS_README = "# texts, as the builders ship them now\n"
ORGANISM_README = "# texts, as the organism wrote them\n"
RUNNING = (selfapply.MERGE, selfapply.STATIC, selfapply.CONTAINED, selfapply.SUITE, selfapply.APPLY)


class _Seed(_Apply):
    def builder_update(self, changes: dict[str, str]) -> str:
        """The builders ship a new seed and setup imports it; returns the new upstream commit."""
        for relative, text in changes.items():
            (self.paths.cortex_seed / relative).parent.mkdir(parents=True, exist_ok=True)
            (self.paths.cortex_seed / relative).write_text(text, encoding="utf-8")
        return str(import_seed(self.paths, self.repo)["upstream"])

    def through_watch(self, proposal_id: str, *, kept: bool = True) -> None:
        """The proposal run through P1 to P5 as the gaps do, then watched until kept (or rolled back by a failed wake)."""
        deadline = time.monotonic() + POLL_LIMIT_S
        while self.record(proposal_id)["state"] in RUNNING:
            self.assertLess(time.monotonic(), deadline, self.result(proposal_id))
            self.advance()
            time.sleep(POLL_S)
        self.assertEqual(self.record(proposal_id)["state"], selfapply.APPLIED, self.result(proposal_id))
        wake = self.history[-1]["wake"]
        if not kept:
            self.watch(row(wake + 1, "FAILED", tokens=0))
            self.assertEqual(self.record(proposal_id)["state"], selfapply.ROLLED_BACK, self.result(proposal_id))
            self.set_wake(wake + 1)
            return
        for number in range(wake + 1, wake + 1 + self.settings.selfapply.watch_wakes):
            self.watch(row(number))
        self.assertEqual(self.record(proposal_id)["state"], selfapply.KEPT, self.result(proposal_id))
        self.set_wake(wake + self.settings.selfapply.watch_wakes)

    def organism_keeps(self, changes: dict[str, str]) -> str:
        proposal_id = self.submit(changes)
        self.through_watch(proposal_id)
        return proposal_id

    def live_text(self, relative: str) -> str | None:
        path = self.paths.cortex_slots / self.live().slot / relative
        return path.read_text(encoding="utf-8") if path.is_file() else None

    def file_seed(self) -> str:
        line = self.desk.file_seed_update()
        self.assertTrue(line, "no seed proposal was filed")
        return self.pipeline()["queue"][0]["id"] if self.pipeline()["queue"] else self.pipeline()["active"]["id"]


class SeedGoesLiveTests(_Seed):
    def test_a_seed_change_goes_live_after_the_pipeline_and_its_watch(self) -> None:
        upstream = self.builder_update({"text/guide.md": GUIDE, "text/README.md": BUILDERS_README})
        self.assertIsNone(self.live_text("text/guide.md"), "the live cortex took the seed by itself")
        proposal_id = self.file_seed()
        record = self.record(proposal_id)
        self.assertEqual((record["author"], record["seed_upstream"]), (selfapply.SEED_AUTHOR, upstream))
        self.assertIn("builders", record["title"])
        self.assertIn("builders", self.result(proposal_id))
        self.assertIn("builders", self.desk.changes_text())
        self.through_watch(proposal_id)
        self.assertEqual((self.live_text("text/guide.md"), self.live_text("text/README.md")), (GUIDE, BUILDERS_README))
        self.assertEqual(self.repo.file_text(self.repo.head(selfapply.MAIN), "text/guide.md"), GUIDE)
        self.assertEqual(self.desk.file_seed_update(), "", "a seed main took in is filed again")
        self.assertIsNone(self.pipeline()["active"])

    def test_the_organism_edit_to_another_file_survives(self) -> None:
        self.organism_keeps({"text/mine.md": "mine\n"})
        self.builder_update({"text/guide.md": GUIDE})
        self.through_watch(self.file_seed())
        self.assertEqual((self.live_text("text/mine.md"), self.live_text("text/guide.md")), ("mine\n", GUIDE))

    def test_a_file_both_changed_keeps_the_organism_version_and_names_the_conflict(self) -> None:
        self.organism_keeps({"text/README.md": ORGANISM_README})
        self.builder_update({"text/README.md": BUILDERS_README, "text/guide.md": GUIDE})
        proposal_id = self.file_seed()
        self.assertEqual(self.record(proposal_id)["conflicts"], ["text/README.md"])
        self.assertIn("text/README.md", self.result(proposal_id))
        notices = wake_notices(self.paths, self.settings.storage.jsonl_max_bytes, self.history[-1]["wake"])
        self.assertIn("text/README.md", notices)
        self.assertIn("builders", notices)
        self.through_watch(proposal_id)
        self.assertEqual((self.live_text("text/README.md"), self.live_text("text/guide.md")), (ORGANISM_README, GUIDE))


class RefileTests(_Seed):
    def test_a_seed_is_filed_once_and_again_only_after_a_new_upstream(self) -> None:
        self.builder_update({"text/guide.md": GUIDE})
        first = self.file_seed()
        self.assertEqual(self.desk.file_seed_update(), "", "filed twice while the first is pending")
        self.through_watch(first, kept=False)
        self.assertEqual(self.desk.file_seed_update(), "", "a rolled back seed was filed again for the same upstream")
        upstream = self.builder_update({"text/tools/finish.md": "# finish\n"})
        second = self.file_seed()
        self.assertNotEqual(first, second)
        self.assertEqual(self.record(second)["seed_upstream"], upstream)
        changed = {path for _, path in self.record(second)["changes"]}
        self.assertEqual(changed, {"text/guide.md", "text/tools/finish.md"}, "the rolled back seed's change is lost")
        self.through_watch(second)
        self.assertEqual(self.live_text("text/guide.md"), GUIDE)

    def test_a_seed_that_ended_unkept_is_filed_again_once_the_kernel_that_judged_it_changed(self) -> None:
        """A kernel fault can sink the builders' seed (a P4 that could never pass): once the builders fix the kernel, the
        same seed is filed again, once per kernel. Bytecode the kernel writes as it runs is no change."""
        upstream = self.builder_update({"text/guide.md": GUIDE})
        first = self.file_seed()
        self.through_watch(first, kept=False)
        kernel = self.paths.cortex_seed.parent
        (kernel / "__pycache__").mkdir(exist_ok=True)
        (kernel / "__pycache__" / "fresh.cpython-314.pyc").write_bytes(b"\0")
        self.assertEqual(self.desk.file_seed_update(), "", "bytecode counted as a kernel change")
        (kernel / "kernel_fix.py").write_text("FIXED = True\n", encoding="utf-8")
        second = self.file_seed()
        self.assertNotEqual(first, second)
        self.assertEqual(self.record(second)["seed_upstream"], upstream)
        self.assertIn("the kernel changed", self.result(second))
        self.through_watch(second, kept=False)
        self.assertEqual(self.desk.file_seed_update(), "", "filed again under the same kernel")


class AllowanceTests(_Seed):
    def test_the_organism_allowance_is_untouched(self) -> None:
        rates_file = self.paths.selfapply / selfapply.RATES_FILE
        before = selfapply.Rates.load(rates_file)
        self.builder_update({"text/guide.md": GUIDE})
        proposal_id = self.file_seed()
        self.assertEqual(self.pipeline()["accepted"], [], "the seed counted against the organism's daily proposals")
        self.assertEqual(self.desk._rate_problems(), [], "the seed counted against the organism's queue or allowance")
        self.through_watch(proposal_id)
        self.assertEqual(selfapply.Rates.load(rates_file), before, "the seed moved the organism's apply rates or probation")
        self.assertEqual(self.desk._frozen(), {}, "the builders' tests were frozen against later seeds")

    def test_a_rolled_back_seed_slows_none_of_the_organism_rates(self) -> None:
        rates_file = self.paths.selfapply / selfapply.RATES_FILE
        before = selfapply.Rates.load(rates_file)
        self.builder_update({"text/guide.md": GUIDE})
        self.through_watch(self.file_seed(), kept=False)
        self.assertEqual(selfapply.Rates.load(rates_file), before)


class RunnerFilesBetweenWakesTests(unittest.TestCase):
    def test_the_runner_files_the_seed_between_wakes(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        paths.state.mkdir(parents=True, exist_ok=True)
        small_seed(paths)
        runner = Runner(paths, fast_settings(paths), FakeSandbox(paths.root, paths.body), FakeFence(),  # type: ignore[arg-type]
                        client_factory=lambda model, stop: ScriptedClient())
        birth(paths, runner.org.repo)
        import_seed(paths, CortexRepo(resolve_git("git"), paths.cortex_git))
        (paths.cortex_seed / "text" / "guide.md").write_text(GUIDE, encoding="utf-8")
        with mock.patch.object(SelfApply, "advance", return_value=[]):
            runner.loop(max_wakes=1)
        pipeline = json.loads((paths.selfapply / selfapply.PIPELINE_FILE).read_text(encoding="utf-8"))
        [filed] = [entry["id"] for entry in pipeline["queue"]]
        record = json.loads((paths.selfapply / "proposals" / filed / selfapply.PROPOSAL_FILE).read_text(encoding="utf-8"))
        self.assertEqual((record["author"], record["state"]), (selfapply.SEED_AUTHOR, selfapply.MERGE))


if __name__ == "__main__":
    unittest.main()
