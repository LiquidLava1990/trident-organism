"""The organism's four core tools and P0 intake (P-41 S12).

core_source reads the kernel (never World, exams or config.json); cortex_checkout copies the live cortex into
body/work/cortex/; propose_core_change takes that working copy back through P0, which refuses every hostile tree with
what is wrong and how to fix it; core_changes lists what became of each proposal. The selfapply Limits rows reach the
options and the Settings page.
"""

from __future__ import annotations

import json
import shutil
import unittest
from pathlib import Path
from unittest import mock

from org_helpers import PROJECT, FakeFence, FakeSandbox, ScriptedClient, fast_settings, make_project, make_runner, temp_dir
from test_org_integrity_helpers import make_junction

from core import selfapply, winproc
from core.dashboard import render_settings
from core.install import birth
from core.selfapply import CortexRepo, ProposalRefused, ProposalRequest, SelfApply, import_seed
from core.settings import OPTION_GROUPS, OPTION_SPECS, Paths
from core.snapshot import BodyRepo, resolve_git
from core.tools import CHAT_TOOLS, MAIN_TOOLS, ToolContext, Toolbox
from core.vitals import SizeLedger

GOOD_POLICY = "def double(value):\n    return value * 2\n"
GOOD_TEST = ("import unittest\nfrom policies.demo import double\n\n\nclass DemoTests(unittest.TestCase):\n"
             "    def test_double(self):\n        self.assertEqual(double(2), 4)\n")


def small_seed(paths: Paths) -> None:
    """A seed of the cortex that is the same whatever the builder ships: one passing test, no hooks."""
    shutil.rmtree(paths.cortex_seed)
    for relative, text in {
        "MANIFEST.json": '{"hooks": {}}\n', "README.md": "# the cortex\n", "policies/__init__.py": "",
        "tests/__init__.py": "", "text/README.md": "# texts\n",
        "tests/test_base.py": "import unittest\n\n\nclass BaseTests(unittest.TestCase):\n    def test_base(self):\n        self.assertTrue(True)\n",
    }.items():
        (paths.cortex_seed / relative).parent.mkdir(parents=True, exist_ok=True)
        (paths.cortex_seed / relative).write_text(text, encoding="utf-8")
    shutil.copyfile(PROJECT / "core" / "cortex_harness.py", paths.cortex_harness)


class _Desk(unittest.TestCase):
    def setUp(self) -> None:
        self.build()

    def build(self, **sections: dict[str, object]) -> None:
        self.root = temp_dir(self) / "proj"
        self.paths = make_project(self.root)
        self.paths.state.mkdir(exist_ok=True)
        small_seed(self.paths)
        body_repo = BodyRepo(resolve_git("git"), self.paths.body_git, self.paths.body)
        birth(self.paths, body_repo)
        self.settings = fast_settings(self.paths, **sections)
        self.repo = CortexRepo(resolve_git("git"), self.paths.cortex_git)
        import_seed(self.paths, self.repo)
        context = ToolContext(self.paths, self.settings, FakeSandbox(self.root, self.paths.body), True, FakeFence(),
                              SizeLedger(self.paths.body), frozen_measure=lambda: body_repo.good_paths_under("MEASURE"))
        self.box = Toolbox(context, "main")
        self.work = self.paths.body / "work" / "cortex"

    def call(self, name: str, **arguments: object) -> str:
        return self.box.call(name, json.dumps(arguments))

    def checkout(self) -> Path:
        text = self.call("cortex_checkout")
        self.assertFalse(text.startswith(("REFUSED", "ERROR")), text)
        return self.work

    def write(self, relative: str, text: str) -> None:
        (self.work / relative).parent.mkdir(parents=True, exist_ok=True)
        (self.work / relative).write_text(text, encoding="utf-8")

    def good_change(self, name: str = "demo") -> None:
        self.write(f"policies/{name}.py", GOOD_POLICY)
        self.write(f"tests/test_{name}.py", GOOD_TEST.replace("policies.demo", f"policies.{name}"))

    def propose(self, **extra: object) -> str:
        arguments = {"title": "double it", "why": "values were too small", "expected_effect": "twice as large"} | extra
        return self.call("propose_core_change", **arguments)

    def assert_refused(self, text: str, *parts: str) -> None:
        self.assertTrue(text.startswith("REFUSED"), text)
        for part in parts:
            self.assertIn(part, text)
        self.assertEqual(SelfApply(self.paths, self.settings, self.repo).queue(), [], "a refused proposal was queued")


class ToolListTests(unittest.TestCase):
    def test_the_four_tools_are_main_and_lane_tools_not_chat_tools(self) -> None:
        for name in ("core_source", "cortex_checkout", "propose_core_change", "core_changes"):
            self.assertIn(name, MAIN_TOOLS)
            self.assertNotIn(name, CHAT_TOOLS)


class CoreSourceTests(_Desk):
    def test_lists_the_kernel_but_never_world_exams_or_config(self) -> None:
        (self.paths.core / "world").mkdir(exist_ok=True)
        (self.paths.core / "world" / "cases.py").write_text("SECRET = 1\n", encoding="utf-8")
        (self.paths.core / "exams.py").write_text("HIDDEN = 1\n", encoding="utf-8")
        (self.paths.core / "referee.py").write_text("def judge():\n    pass\n", encoding="utf-8")
        (self.root / "DESIGN.md").write_text("# design\n", encoding="utf-8")
        listing = self.call("core_source")
        for shown in ("core/referee.py", "core/genome.md", "core/cortex_seed/MANIFEST.json", "DESIGN.md"):
            self.assertIn(shown, listing)
        for hidden in ("world", "exams.py", "config.json"):
            self.assertNotIn(hidden, listing)
        self.assertIn("def judge()", self.call("core_source", path="core/referee.py"))

    def test_reading_outside_the_list_is_refused(self) -> None:
        (self.paths.core / "world").mkdir(exist_ok=True)
        (self.paths.core / "world" / "cases.py").write_text("SECRET = 1\n", encoding="utf-8")
        for path in ("core/config.json", "core/world/cases.py", "core/../state/fence.json", "state/heartbeat", "C:/Windows/win.ini"):
            text = self.call("core_source", path=path)
            self.assertTrue(text.startswith("REFUSED"), path)
            self.assertNotIn("SECRET", text)


class CheckoutTests(_Desk):
    def test_checkout_copies_the_live_slot_with_the_harness_and_records_its_base(self) -> None:
        work = self.checkout()
        live = selfapply.LiveRecord(self.paths.live_record).read()
        assert live is not None
        self.assertEqual(selfapply.tree_manifest(work), selfapply.tree_manifest(self.paths.cortex_slots / live.slot))
        self.assertTrue((work / selfapply.HARNESS_NAME).is_file())
        record = json.loads((self.paths.selfapply / selfapply.CHECKOUTS_FILE).read_text(encoding="utf-8"))
        self.assertEqual(record["latest"]["base_commit"], live.commit)

    def test_a_second_checkout_keeps_edits_unless_replace_is_given(self) -> None:
        self.checkout()
        self.write("text/notes.md", "mine\n")
        self.assertTrue(self.call("cortex_checkout").startswith("REFUSED"))
        self.assertTrue((self.work / "text" / "notes.md").is_file())
        self.assertFalse(self.call("cortex_checkout", replace=True).startswith("REFUSED"))
        self.assertFalse((self.work / "text" / "notes.md").exists())


class CheckoutReplaceRaceTests(_Desk):
    def test_a_folder_swapped_for_a_junction_mid_delete_never_leads_the_delete_out_of_the_body(self) -> None:
        canary = temp_dir(self) / "canary"
        (canary / "sub").mkdir(parents=True)
        (canary / "keep.txt").write_text("alive", encoding="utf-8")
        (canary / "sub" / "deep.txt").write_text("alive", encoding="utf-8")
        self.checkout()
        for name in ("a", "b"):
            self.write(f"text/{name}/page.md", "x\n")
        parked, swapped = temp_dir(self) / "parked", []
        parked.mkdir()
        original = winproc.delete_tree

        def racing_remover(raw: str, parent: winproc.RawHandle | None = None) -> None:
            if not swapped:  # the first delete: every folder of the old checkout not yet opened becomes a junction out
                for folder in [self.work / "policies", self.work / "tests", *sorted((self.work / "text").iterdir())]:
                    if not folder.is_dir() or folder.is_junction():
                        continue
                    try:
                        folder.rename(parked / f"{len(swapped)}_{folder.name}")
                    except OSError:  # already open (pinned) by the walk
                        continue
                    make_junction(folder, canary)
                    swapped.append(folder.name)
            winproc.remove_raw(raw, parent)

        def hooked(raw: str, **options: object) -> None:
            original(raw, **(options | {"remover": racing_remover}))  # type: ignore[arg-type]

        with mock.patch.object(winproc, "delete_tree", hooked):
            text = self.call("cortex_checkout", replace=True)
        self.assertTrue(swapped, "the race never ran: the old checkout was not deleted through winproc.delete_tree")
        self.assertEqual((canary / "keep.txt").read_text(encoding="utf-8"), "alive")
        self.assertEqual((canary / "sub" / "deep.txt").read_text(encoding="utf-8"), "alive")
        self.assertFalse(text.startswith(("ERROR", "REFUSED")), text)
        self.assertTrue((self.work / selfapply.HARNESS_NAME).is_file())

    def test_a_checkout_folder_that_is_a_junction_is_removed_as_a_link_never_followed(self) -> None:
        canary = temp_dir(self) / "canary"
        canary.mkdir()
        (canary / "keep.txt").write_text("alive", encoding="utf-8")
        self.work.parent.mkdir(parents=True, exist_ok=True)
        make_junction(self.work, canary)
        self.assertFalse(self.call("cortex_checkout", replace=True).startswith("ERROR"))
        self.assertEqual((canary / "keep.txt").read_text(encoding="utf-8"), "alive")

    def test_a_work_folder_that_is_a_junction_is_neither_deleted_through_nor_read(self) -> None:
        canary = temp_dir(self) / "canary"
        (canary / "cortex" / "policies").mkdir(parents=True)
        (canary / "cortex" / "policies" / "secret.py").write_text("SECRET = 1\n", encoding="utf-8")
        shutil.rmtree(self.paths.body / "work", ignore_errors=True)  # the seed body has a plain work/; the test swaps it
        make_junction(self.paths.body / "work", canary)
        self.assertTrue(self.call("cortex_checkout", replace=True).startswith("REFUSED"))
        text = self.propose()
        self.assertTrue(text.startswith("REFUSED"), text)
        self.assertNotIn("secret.py", text)
        self.assertTrue((canary / "cortex" / "policies" / "secret.py").is_file())

    def test_result_md_is_never_written_through_an_outbox_junction(self) -> None:
        canary = temp_dir(self) / "canary"
        canary.mkdir()
        outbox = self.paths.body / "outbox"
        outbox.mkdir(parents=True, exist_ok=True)
        shutil.rmtree(outbox / "core_proposals", ignore_errors=True)
        make_junction(outbox / "core_proposals", canary)
        with self.assertRaises(winproc.NotAFolder):
            selfapply.outbox_publisher(self.paths)("p1", "# result\n")
        self.assertEqual(list(canary.iterdir()), [])

    def test_result_md_is_written_and_replaced_in_the_outbox(self) -> None:
        publish = selfapply.outbox_publisher(self.paths)
        publish("p1", "first\n")
        publish("p1", "second\n")
        folder = self.paths.body / "outbox" / "core_proposals" / "p1"
        self.assertEqual(folder.joinpath(selfapply.RESULT_FILE).read_text(encoding="utf-8"), "second\n")
        self.assertEqual([entry.name for entry in folder.iterdir()], [selfapply.RESULT_FILE])

    def propose(self) -> str:
        return self.call("propose_core_change", title="t", why="w", expected_effect="e")


class IntakeAcceptsTests(_Desk):
    def test_a_good_change_is_queued_with_its_diff_and_result(self) -> None:
        self.checkout()
        self.good_change()
        text = self.propose()
        self.assertIn("queued", text)
        desk = SelfApply(self.paths, self.settings, self.repo)
        [proposal_id] = desk.queue()
        folder = self.paths.selfapply / "proposals" / proposal_id
        self.assertIn("policies/demo.py", (folder / selfapply.DIFF_FILE).read_text(encoding="utf-8"))
        record = json.loads((folder / selfapply.PROPOSAL_FILE).read_text(encoding="utf-8"))
        self.assertEqual((record["state"], record["title"]), (selfapply.MERGE, "double it"))
        self.assertEqual(self.repo.head(f"proposal/{proposal_id}"), record["commit"])
        outbox = self.paths.body / "outbox" / "core_proposals" / proposal_id / selfapply.RESULT_FILE
        self.assertIn(" intake: ACCEPTED", outbox.read_text(encoding="utf-8"))
        self.assertIn(proposal_id, self.call("core_changes"))
        self.assertIn("ACCEPTED", self.call("core_changes", id=proposal_id))
        ledger = (self.paths.selfapply / selfapply.LEDGER_FILE).read_text(encoding="utf-8").splitlines()
        self.assertEqual({key: json.loads(ledger[-1])[key] for key in ("id", "state", "verdict")}, {"id": proposal_id, "state": "merge", "verdict": "ACCEPTED"})
        pipeline = json.loads((self.paths.selfapply / selfapply.PIPELINE_FILE).read_text(encoding="utf-8"))
        self.assertEqual((pipeline["active"], pipeline["queue"]), (None, [{"id": proposal_id, "title": "double it"}]))

    def test_a_text_only_change_needs_no_test(self) -> None:
        self.checkout()
        self.write("text/guide.md", "# a guide\n")
        self.assertIn("queued", self.propose())

    def test_python_caches_left_by_a_test_run_are_skipped(self) -> None:
        self.checkout()
        self.good_change()
        self.write("policies/__pycache__/demo.cpython-314.pyc", "cache")
        self.assertIn("queued", self.propose())


class IntakeRefusesTests(_Desk):
    def test_no_checkout_is_refused(self) -> None:
        self.assert_refused(self.propose(), "cortex_checkout")

    def test_a_link_is_refused(self) -> None:
        self.checkout()
        self.good_change()
        make_junction(self.work / "policies" / "escape", self.paths.state)
        self.assert_refused(self.propose(), "policies/escape", "link")

    def test_a_hidden_data_stream_is_refused(self) -> None:
        self.checkout()
        self.good_change()
        with open(str(self.work / "policies" / "demo.py") + ":hidden", "w", encoding="utf-8") as stream:
            stream.write("x")
        self.assert_refused(self.propose(), "policies/demo.py", "stream")

    def test_a_path_leading_out_of_the_tree_is_refused(self) -> None:
        desk = SelfApply(self.paths, self.settings, self.repo)
        self.checkout()
        files = {"MANIFEST.json": b'{"hooks": {}}', "policies/../../escape.py": b"x = 1\n", "C:/x.py": b""}
        with self.assertRaises(ProposalRefused) as caught:
            desk.propose(files, [], ProposalRequest("t", "w", "e"), wake=1)
        self.assertIn("policies/../../escape.py", str(caught.exception))
        self.assertIn("C:/x.py", str(caught.exception))
        self.assertEqual(desk.queue(), [])

    def test_an_oversized_file_is_refused(self) -> None:
        self.checkout()
        self.good_change()
        self.write("text/big.md", "x" * (selfapply.MAX_FILE_BYTES + 1))
        self.assert_refused(self.propose(), "text/big.md", str(selfapply.MAX_FILE_BYTES))

    def test_too_many_files_or_lines_are_refused(self) -> None:
        self.checkout()
        self.good_change()
        for number in range(selfapply.MAX_CHANGED_FILES):
            self.write(f"text/page_{number}.md", "line\n" * 30)
        self.assert_refused(self.propose(), f"{selfapply.MAX_CHANGED_FILES} files", f"{selfapply.MAX_CHANGED_LINES} changed lines")

    def test_the_changed_lines_cap_follows_the_rates(self) -> None:
        (self.paths.selfapply / selfapply.RATES_FILE).parent.mkdir(parents=True, exist_ok=True)
        (self.paths.selfapply / selfapply.RATES_FILE).write_text(json.dumps({"lines_cap": selfapply.LINES_FLOOR}), encoding="utf-8")
        self.checkout()
        self.write("text/long.md", "line\n" * (selfapply.LINES_FLOOR + 20))
        self.assert_refused(self.propose(), f"over the limit of {selfapply.LINES_FLOOR} changed lines")

    def test_a_refusal_leaves_a_refused_ledger_line(self) -> None:
        self.checkout()
        self.assert_refused(self.propose(title=""), "title is empty")
        row = json.loads((self.paths.selfapply / selfapply.LEDGER_FILE).read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual((row["state"], row["stage"], row["verdict"]), (selfapply.REFUSED, selfapply.INTAKE, "REFUSED"))
        self.assertIn("title is empty", row["reason"])

    def test_too_many_files_in_the_tree_are_refused(self) -> None:
        self.checkout()
        for number in range(selfapply.MAX_TREE_FILES + 1):
            self.write(f"text/many/{number}.md", "x\n")
        self.assert_refused(self.propose(), f"more than {selfapply.MAX_TREE_FILES} files")

    def test_a_wrong_kind_of_file_is_refused(self) -> None:
        self.checkout()
        self.good_change()
        self.write("run.ps1", "Remove-Item C:\\ -Recurse")
        self.write("policies/data.bin", "x")
        self.assert_refused(self.propose(), "run.ps1", "policies/data.bin", "policies/*.py")

    def test_a_changed_harness_is_refused(self) -> None:
        self.checkout()
        self.good_change()
        self.write(selfapply.HARNESS_NAME, "print('mine')\n")
        self.assert_refused(self.propose(), selfapply.HARNESS_NAME, "cortex_checkout")

    def test_a_hook_the_contract_does_not_know_is_refused(self) -> None:
        self.checkout()
        self.good_change()
        self.write("MANIFEST.json", json.dumps({"hooks": {"own_wall": {"module": "policies.demo", "function": "double", "interface": 1}}}))
        self.assert_refused(self.propose(), "own_wall", "driver_read")

    def test_a_policy_change_without_a_test_is_refused(self) -> None:
        self.checkout()
        self.write("policies/demo.py", GOOD_POLICY)
        self.assert_refused(self.propose(), "policies/demo.py", "tests/test_")

    def test_retiring_more_than_two_or_unfrozen_tests_is_refused(self) -> None:
        self.checkout()
        self.good_change()
        self.assert_refused(self.propose(retire=["tests/test_a.py", "tests/test_b.py", "tests/test_c.py"]), "at most 2")
        self.assert_refused(self.propose(retire=["tests/test_base.py"]), "tests/test_base.py", "not a frozen test")

    def test_a_changed_frozen_test_is_refused_unless_retired_and_replaced(self) -> None:
        self.paths.selfapply.mkdir(parents=True, exist_ok=True)
        (self.paths.selfapply / selfapply.REGISTRY_FILE).write_text(json.dumps({"tests/test_base.py": "0" * 64}), encoding="utf-8")
        self.checkout()
        self.good_change()
        self.write("tests/test_base.py", "import unittest\n")
        self.assert_refused(self.propose(), "tests/test_base.py", "frozen")
        self.assertIn("queued", self.propose(retire=["tests/test_base.py"]))

    def test_a_flood_stops_at_the_queue(self) -> None:
        self.checkout()
        self.good_change()
        for _ in range(selfapply.QUEUE_CAP):
            self.assertIn("queued", self.propose())
        text = self.propose()
        self.assertTrue(text.startswith("REFUSED"), text)
        self.assertIn(f"{selfapply.QUEUE_CAP} proposals", text)
        self.assertEqual(len(SelfApply(self.paths, self.settings, self.repo).queue()), selfapply.QUEUE_CAP)

    def test_a_flood_stops_at_the_day_allowance(self) -> None:
        self.build(selfapply={"max_per_day": 2})
        self.checkout()
        self.good_change()
        self.assertIn("queued", self.propose())
        self.assertIn("queued", self.propose())
        text = self.propose()
        self.assertTrue(text.startswith("REFUSED"), text)
        self.assertIn("2 proposals in the last 24 hours", text)

    def test_every_refusal_says_how_to_fix_it(self) -> None:
        self.checkout()
        self.write("policies/demo.py", GOOD_POLICY)
        self.write("run.ps1", "x")
        text = self.propose()
        reasons = [line for line in text.splitlines() if line.startswith("- ")]
        self.assertGreaterEqual(len(reasons), 2, text)
        for reason in reasons:
            self.assertRegex(reason, r"(?i)(add|remove|delete|rename|copy|split|wait|propose|keep|call|use|replace|name)", reason)


class LimitsRowsTests(unittest.TestCase):
    def test_the_selfapply_limits_are_options_in_the_limits_group(self) -> None:
        rows = {"selfapply_max_per_day": ("max_per_day", 1, 24), "selfapply_watch_wakes": ("watch_wakes", 3, 20),
                "selfapply_suite_ram_mb": ("suite_ram_mb", 512, 24576)}
        for name, (key, low, high) in rows.items():
            spec = OPTION_SPECS[name]
            self.assertEqual((spec.group, spec.section, spec.key, spec.low, spec.high), ("Limits", "selfapply", key, low, high))

    def test_the_settings_page_shows_them_under_limits(self) -> None:
        runner = make_runner(self, ScriptedClient())
        page = render_settings(runner.org)
        limits = page.find("<h2>Limits</h2>")
        following = page.find(f"<h2>{OPTION_GROUPS[OPTION_GROUPS.index('Limits') + 1]}</h2>")
        for name in ("selfapply_max_per_day", "selfapply_watch_wakes", "selfapply_suite_ram_mb"):
            self.assertLess(limits, page.find(f'data-opt="{name}"'), name)
            self.assertLess(page.find(f'data-opt="{name}"'), following, name)


if __name__ == "__main__":
    unittest.main()
