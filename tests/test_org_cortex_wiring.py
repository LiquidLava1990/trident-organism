"""The policy host wired into the wake and the Driver (P-41 S5 wiring, S6).

A wake opens one PolicyHost and closes it in a finally; its faults go to state/selfapply/faults.jsonl and are
counted in the wake's history row. The Driver reads its answer only through host.call("driver_read"): its parser is
gone from core/driver.py, and when the host falls back the run is treated as an unusable answer (repaired in the same
run, then the backoff).
"""

from __future__ import annotations

import ast
import json
import unittest
from pathlib import Path
from unittest import mock

from org_cortex_helpers import install_seed_slot, worker_starter
from org_helpers import ScriptedClient, make_runner
from test_org_driver_fakes import DriverClient, answer, books_for, make_org, text_of

from core import driver as driver_module
from core.cortex_host import FAULTS_FILE, PolicyHost, open_policy_host
from core.driver import DRIVER_TRIES, AnswerError, Driver, read_answer
from core.referee import JsonlLog
from core.speed import speed_log
from core.wake import wake_once

PROJECT = Path(__file__).resolve().parent.parent


def fault_rows(paths: object) -> list[dict[str, object]]:
    return JsonlLog(paths.selfapply / FAULTS_FILE, 1_000_000).tail(100)  # type: ignore[attr-defined]


class ParserGoneTests(unittest.TestCase):
    def test_driver_py_holds_no_answer_parser(self) -> None:
        tree = ast.parse((PROJECT / "core" / "driver.py").read_text(encoding="utf-8"))
        names = {node.name for node in ast.walk(tree) if isinstance(node, (ast.FunctionDef, ast.ClassDef))}
        self.assertFalse(names & {"parse_answer", "_Reader", "_json_in", "_answer_object", "_well_formed", "_intervention", "_whole_number"})
        self.assertFalse(hasattr(driver_module, "parse_answer"))


class DriverThroughHostTests(unittest.TestCase):
    def driver(self, client: DriverClient, *, seeded: bool = True) -> tuple[Driver, object]:
        org = make_org(self, client)
        if not seeded:
            org.cortex_worker = None
        books = books_for(org)[0]
        return Driver(org, speed_log(org.paths, 1_000_000), lambda: books), org  # type: ignore[arg-type]

    def test_a_good_answer_through_the_seed_directs_and_leaves_no_fault(self) -> None:
        driver, org = self.driver(DriverClient([text_of(answer())]))
        self.assertEqual(driver.run("look", 3), "directed")
        self.assertEqual(fault_rows(org.paths), [])

    def test_a_host_that_falls_back_is_an_unusable_answer_repaired_then_backed_off(self) -> None:
        client = DriverClient([text_of(answer())] * DRIVER_TRIES)
        driver, org = self.driver(client, seeded=False)
        result = driver.run("look", 4)
        self.assertTrue(result.startswith("skipped"), result)
        self.assertEqual(client.driver_calls, DRIVER_TRIES, "every try was made in the same run")
        self.assertTrue(driver.store.table("status.json").get("retry"), "the run is retried after the backoff")
        rows = fault_rows(org.paths)
        self.assertTrue(rows)
        self.assertEqual({(row["wake"], row["where"], row["hook"]) for row in rows}, {(4, "driver", "driver_read"), (4, "driver", "text")})
        self.assertIn(rows[0]["kind"], ("start_failed", "off"))

    def test_the_host_is_closed_after_every_run(self) -> None:
        driver, org = self.driver(DriverClient([text_of(answer())]))
        opened: list[PolicyHost] = []

        def policy_host() -> PolicyHost:
            opened.append(open_policy_host(org.paths, worker_starter()))
            return opened[-1]

        org.policy_host = policy_host  # type: ignore[method-assign]
        driver.run("look", 1)
        self.assertEqual(len(opened), 1)
        self.assertTrue(opened[0].call("driver_read", {}).fault.startswith("bad_input"))
        self.assertIn("closed", opened[0].call("call_budget", {"calls": [], "call_deadline_s": 1.0, "max_tokens": 1,
                                                              "slow_rate": None, "max_call_s": 9.0}).fault)

    def test_read_answer_raises_the_hooks_error(self) -> None:
        org = make_org(self, DriverClient())
        host = org.policy_host()
        self.addCleanup(host.close)
        with self.assertRaises(AnswerError) as caught:
            read_answer(host, "not json", 20000)
        self.assertIn("not one JSON object", str(caught.exception))


class WakeHostTests(unittest.TestCase):
    def test_a_wake_closes_its_host_records_its_faults_and_counts_them_in_the_history_row(self) -> None:
        runner = make_runner(self, ScriptedClient())
        org = runner.org
        install_seed_slot(org.paths)
        host = open_policy_host(org.paths, worker_starter())
        host.call("call_budget", {"calls": []})  # a bad input: one fault, before the wake
        with mock.patch.object(type(org), "policy_host", lambda self: host):
            wake_once(org, 1)
        self.assertEqual(org.journal.history.tail(1)[0]["cortex_faults"], 1)
        rows = fault_rows(org.paths)
        self.assertEqual([(row["wake"], row["where"], row["hook"], row["kind"]) for row in rows], [(1, "wake", "call_budget", "bad_input")])
        self.assertIn("closed", host.call("text", {"name": "driver.md", "cap_chars": 9}).fault)

    def test_a_plain_wake_has_no_cortex_faults(self) -> None:
        runner = make_runner(self, ScriptedClient())
        wake_once(runner.org, 1)
        self.assertEqual(runner.org.journal.history.tail(1)[0]["cortex_faults"], 0)
        self.assertEqual(json.dumps(fault_rows(runner.org.paths)), "[]")


if __name__ == "__main__":
    unittest.main()
