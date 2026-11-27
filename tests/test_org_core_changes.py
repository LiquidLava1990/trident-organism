"""S16 of P-41: the organism, the Driver and the owner see core changes.

The genome says, plainly, what is policy and what is the judge; the next wake is told a proposal's result, an
applied change, a rollback with its reason and a policy fault; the Driver's view lists pending proposals, the change
under watch and recent rollbacks, and it may ask for a core change; the dashboard status carries a selfapply block.
Pipeline state files are written here in the shapes core/selfapply_view.py reads (P-41 section 3).
"""

from __future__ import annotations

import json
import re
import unittest
from pathlib import Path

from test_org_driver_fakes import DriverClient, answer, books_for, make_org, text_of

from core.cortex_contract import HOOKS
from core.driver import Driver, DriverView, Intervention, Interventions
from core.referee import JsonlLog
from core.selfapply import LEDGER_FILE, PIPELINE_FILE
from core.selfapply_view import REQUESTS_FILE, driver_text, selfapply_status, wake_notices
from core.speed import speed_log

PROJECT = Path(__file__).resolve().parent.parent
COMMIT, DIGEST = "a" * 40, "b" * 64
DASHES = re.compile("[\u2013\u2014]")


def write_state(paths: object, *, ledger: list[dict[str, object]] = (), pipeline: object = None, live: object = None,
                faults: list[dict[str, object]] = ()) -> None:
    folder = paths.selfapply  # type: ignore[attr-defined]
    folder.mkdir(parents=True, exist_ok=True)
    for name, rows in ((LEDGER_FILE, ledger), ("faults.jsonl", faults)):
        for row in rows:
            JsonlLog(folder / name, 1_000_000).append(row)
    if pipeline is not None:
        (folder / PIPELINE_FILE).write_text(json.dumps(pipeline), encoding="utf-8")
    if live is not None:
        (folder / "live.json").write_text(json.dumps(live), encoding="utf-8")


LEDGER = [
    {"wake": 6, "id": "p1", "state": "rejected", "reason": "test_x failed on the candidate", "title": "faster reading"},
    {"wake": 7, "id": "p2", "state": "applied", "reason": "", "title": "kinder wake note"},
    {"wake": 7, "id": "p3", "state": "rolled_back", "reason": "2 wakes FAILED in its watch", "title": "budget"},
    {"wake": 7, "id": "p4", "state": "kept", "reason": "", "title": "loop pick"},
]
LIVE = {"slot": "B", "commit": COMMIT, "manifest": DIGEST, "watch": {"proposal": "p2", "applied_wake": 7, "window": 5}}
PIPELINE = {"active": {"id": "p5", "stage": "suite"}, "queue": [{"id": "p6", "title": "t"}, {"id": "p7", "title": "u"}]}


class GenomeTests(unittest.TestCase):
    text = (PROJECT / "core" / "genome.md").read_text(encoding="utf-8")

    def section(self) -> str:
        start = self.text.index("\nYOUR CORE\n")  # the heading, not the HOW TO GROW line that points to it
        return self.text[start:self.text.index("\n\n", start)]

    def test_your_core_names_the_tools_the_watch_and_the_line(self) -> None:
        section = self.section()
        for words in ("core_source", "cortex_checkout", "propose_core_change", "core_changes", "{watch_wakes}", "puts it back",
                      "referee", "exams", "sandbox", "walls", "owner's limits", "the judged does not rewrite the judge"):
            self.assertIn(words, section)
        for hook in ("Driver", "self-tuning", "call time", "stuck", "which loop", "tool descriptions"):
            self.assertIn(hook, section)

    def test_no_dash_and_the_old_builder_only_route_is_gone(self) -> None:
        self.assertIsNone(DASHES.search(self.text))
        self.assertNotIn("your builders will read it and apply\n  what is good", self.text)

    def test_the_genome_shows_the_owners_watch_length(self) -> None:
        from org_helpers import ScriptedClient, make_runner
        org = make_runner(self, ScriptedClient()).org
        self.assertIn(f"{org.settings.selfapply.watch_wakes} wakes and puts it back", org.genome())
        self.assertNotIn("{watch_wakes}", org.genome())

    def test_the_seed_on_what_was_left_names_the_route(self) -> None:
        seed = (PROJECT / "core" / "seeds" / "14_what_was_left_for_you.md").read_text(encoding="utf-8")
        self.assertIn("propose_core_change", seed)
        self.assertIsNone(DASHES.search(seed))


class NoticeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_org(self, DriverClient()).paths

    def test_a_result_an_apply_a_rollback_and_kept_are_told_for_the_wake_they_happened_after(self) -> None:
        write_state(self.paths, ledger=LEDGER)
        note = wake_notices(self.paths, 1_000_000, 7)
        self.assertIn("p2", note)
        self.assertIn("applied", note)
        self.assertIn("rolled back: 2 wakes FAILED in its watch", note)
        self.assertIn("outbox/core_proposals/p3/RESULT.md", note)
        self.assertIn("p4 was kept", note)
        self.assertNotIn("p1", note, "wake 6 was told already")
        self.assertIn("rejected: test_x failed", wake_notices(self.paths, 1_000_000, 6))

    def test_policy_faults_are_told_with_the_hooks_and_a_reason(self) -> None:
        write_state(self.paths, faults=[{"wake": 3, "where": "wake", "hook": "driver_read", "kind": "crashed", "reason": "exit 3"},
                                        {"wake": 3, "where": "driver", "hook": "driver_read", "kind": "off", "reason": "off"}])
        note = wake_notices(self.paths, 1_000_000, 3)
        self.assertIn("2 times", note)
        self.assertIn("driver_read", note)
        self.assertIn("crashed: exit 3", note)

    def test_the_next_wake_is_told_in_its_context(self) -> None:
        from org_helpers import ScriptedClient, make_runner

        from core.wake import wake_once
        client = ScriptedClient()
        runner = make_runner(self, client)
        wake_once(runner.org, 1)
        write_state(runner.paths, ledger=[{"wake": 1, "id": "p3", "state": "rolled_back", "reason": "a FAILED wake", "title": "t"}])
        wake_once(runner.org, 2)
        self.assertIn("p3 was rolled back: a FAILED wake", json.dumps(client.last_messages))

    def test_nothing_happened_means_no_notice(self) -> None:
        self.assertEqual(wake_notices(self.paths, 1_000_000, 9), "")

    def test_a_damaged_state_file_never_breaks_the_note(self) -> None:
        self.paths.selfapply.mkdir(parents=True, exist_ok=True)
        (self.paths.selfapply / LEDGER_FILE).write_text("{not json\n[1]\n", encoding="utf-8")
        self.assertEqual(wake_notices(self.paths, 1_000_000, 1), "")


class StatusTests(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_org(self, DriverClient()).paths

    def test_the_selfapply_block(self) -> None:
        write_state(self.paths, ledger=LEDGER, pipeline=PIPELINE, live=LIVE)
        status = selfapply_status(self.paths, 1_000_000)
        self.assertEqual((status["live_slot"], status["live_commit"], status["pending"]), ("B", COMMIT, 3))
        self.assertEqual(status["under_watch"], {"proposal": "p2", "applied_wake": 7, "window": 5})
        self.assertEqual(status["last_rollback"], {"id": "p3", "wake": 7, "reason": "2 wakes FAILED in its watch"})

    def test_an_empty_state_gives_an_empty_block(self) -> None:
        self.assertEqual(selfapply_status(self.paths, 1_000_000),
                         {"live_slot": None, "live_commit": None, "under_watch": None, "pending": 0, "last_rollback": None})

    def test_the_dashboard_status_carries_the_block(self) -> None:
        from org_helpers import ScriptedClient, make_runner

        from core.dashboard import build_status
        from core.wake import ChatThread
        runner = make_runner(self, ScriptedClient())
        write_state(runner.paths, pipeline=PIPELINE)
        status = build_status(runner.org, ChatThread(runner.paths.state / "chat.jsonl", 10))
        self.assertEqual(status["selfapply"]["pending"], 3)


class DriverTests(unittest.TestCase):
    def test_the_view_lists_pending_watched_and_rolled_back_changes(self) -> None:
        org = make_org(self, DriverClient())
        write_state(org.paths, ledger=LEDGER, pipeline=PIPELINE, live=LIVE)
        text = driver_text(org.paths, 1_000_000)
        for words in ("p5", "suite", "p6", "p2", "wake 7", "p3", "2 wakes FAILED"):
            self.assertIn(words, text)
        books = books_for(org)[0]
        driver = Driver(org, speed_log(org.paths, 1_000_000), lambda: books)  # type: ignore[arg-type]
        view = DriverView(org, books, driver.store, speed_log(org.paths, 1_000_000)).text("look", 20000)  # type: ignore[arg-type]
        self.assertIn("## Core changes", view)
        self.assertIn("p3", view)

    def test_request_core_change_writes_the_request_and_an_outbox_copy(self) -> None:
        org = make_org(self, DriverClient())
        runner = Interventions(books_for(org)[0], org.paths, org.settings, {}, wake=8)
        done = runner.run(Intervention("request_core_change", {"hook": "call_budget", "problem": "calls cut too often",
                                                               "evidence": "wakes 4 to 8: 9 cuts"}, "speed"))
        self.assertTrue(done.executed, done.result)
        rows = JsonlLog(org.paths.selfapply / REQUESTS_FILE, 1_000_000).tail(5)
        self.assertEqual([(row["wake"], row["hook"]) for row in rows], [(8, "call_budget")])
        self.assertTrue(list((org.paths.body / "outbox" / "core_proposals").glob("*-driver.md")))
        self.assertIn("call_budget", wake_notices(org.paths, 1_000_000, 8))

    def test_request_core_change_refuses_an_unknown_hook_or_empty_problem(self) -> None:
        org = make_org(self, DriverClient())
        runner = Interventions(books_for(org)[0], org.paths, org.settings, {}, wake=1)
        for args in ({"hook": "referee", "problem": "p", "evidence": "e"}, {"hook": "call_budget", "problem": "", "evidence": "e"}):
            with self.subTest(args=args):
                done = runner.run(Intervention("request_core_change", args, "r"))
                self.assertFalse(done.executed)
        self.assertIn(", ".join(HOOKS), runner.run(Intervention("request_core_change", {"hook": "x"}, "r")).result)

    def test_the_driver_prompt_names_the_intervention_and_a_run_can_use_it(self) -> None:
        prompt = (PROJECT / "core" / "cortex_seed" / "text" / "driver.md").read_text(encoding="utf-8")
        self.assertIn('"do": "request_core_change"', prompt)
        self.assertIsNone(DASHES.search(prompt))
        request = {"do": "request_core_change", "args": {"hook": "wake_note", "problem": "too long", "evidence": "wake 3"}, "reason": "r"}
        org = make_org(self, DriverClient([text_of(answer(interventions=[request]))]))
        books = books_for(org)[0]
        driver = Driver(org, speed_log(org.paths, 1_000_000), lambda: books)  # type: ignore[arg-type]
        self.assertEqual(driver.run("look", 5), "directed")
        self.assertIn("wake_note", wake_notices(org.paths, 1_000_000, 5))


if __name__ == "__main__":
    unittest.main()
