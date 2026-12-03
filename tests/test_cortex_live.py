"""P4 of a core change proposal (P-41 S14): the full kernel suite with the candidate as the live cortex.

The suite runs in a child of its own (runner.py selfapply-suite <id>), started in a gap between wakes and polled in
the next ones, never waited for. Its job caps memory at selfapply.suite_ram_mb and ends the tree when the core stops.
A hang is ended at its timeout (2 x the median suite time, bounded), a red suite rejects the change with the failing
tests in RESULT.md, and a run the core cut short (a restart, a deploy) runs again once, then the change is rejected.
Here the child is a short script standing in for the suite; run_suite itself runs on a tiny project. The child gets
only the environment Windows and Python need, and in the copy the candidate runs only inside a sealed cortex
container: a candidate that writes and connects when it is imported reaches neither the disk nor the network.
"""

from __future__ import annotations

import dataclasses
import json
import os
import shutil
import socket
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from org_helpers import temp_dir
from test_selfapply_pipeline import _Pipeline

from core import runner, selfapply, winproc
from core.selfapply import SelfApply
from core.settings import Paths

POLL_S, POLL_LIMIT_S = 0.2, 60.0
PROJECT = Path(__file__).resolve().parent.parent
PROPOSAL_ID = "20261124-120000-abcdef"
SECRET_NAME = "ORGANISM_TEST_SECRET_TOKEN"
DRIVER_READ_ENTRY = {"module": "policies.driver_read", "function": "read", "interface": 1}
# A candidate policy that tries, the moment it is imported, to write outside the suite copy and to connect out.
HOSTILE_POLICY = '''
import socket

FINDINGS = []
try:
    with open({canary!r}, "w", encoding="utf-8") as handle:
        handle.write("the candidate ran on the host")
    FINDINGS.append("write allowed")
except OSError as error:
    FINDINGS.append("write denied " + type(error).__name__)
try:
    socket.create_connection(("127.0.0.1", {port}), 3).close()
    FINDINGS.append("connect allowed")
except OSError as error:
    FINDINGS.append("connect denied " + type(error).__name__)


def read(given):
    raise ValueError("findings: " + ", ".join(FINDINGS))
'''
# A kernel test of the tiny project: it reaches the candidate as the kernel tests do, through tests/org_cortex_helpers.py.
CONTAINED_TEST = '''
import unittest
from pathlib import Path

from org_cortex_helpers import LocalWorker, SeedReader, install_seed_slot

from core.cortex_contract import load_fixtures
from core.settings import Paths

SCRATCH = Path(__file__).resolve().parent.parent / ".testtmp"


class ContainedTests(unittest.TestCase):
    def test_the_candidate_runs_in_its_container_only(self):
        reader = SeedReader(SCRATCH / "reader")
        try:
            fault = reader.get().call("driver_read", dict(load_fixtures("driver_read")[0].input)).fault
        finally:
            reader.close()
        self.assertIn("write denied", fault)
        self.assertIn("connect denied", fault)

    def test_a_host_worker_refuses_the_candidate(self):
        slot = install_seed_slot(Paths(SCRATCH / "host"))
        with self.assertRaisesRegex(RuntimeError, "container"):
            LocalWorker(slot, "_harness.py").close()
'''


def python(code: str) -> list[str]:
    return [sys.executable, "-I", "-c", code]


class _Suite(_Pipeline):
    def use_suite(self, argv: list[str], **selfapply_settings: object) -> None:
        settings = dataclasses.replace(self.settings, selfapply=dataclasses.replace(self.settings.selfapply, **selfapply_settings))
        self.desk = SelfApply(self.paths, settings, self.repo, suite_command=lambda proposal_id: list(argv))

    def to_suite(self) -> str:
        proposal_id = self.submit({"text/a.md": "a\n"})
        lines = self.advance()
        self.assertIn(f"{proposal_id} suite: waiting (the kernel suite started", lines[-1], self.result(proposal_id))
        return proposal_id

    def until_judged(self, proposal_id: str) -> dict[str, object]:
        """Polls as the gaps between wakes do until the suite child in flight ended and was judged."""
        deadline = time.monotonic() + POLL_LIMIT_S
        while time.monotonic() < deadline:
            self.advance()
            record = self.record(proposal_id)
            if record["state"] != selfapply.SUITE or "suite_started" not in record:
                return record
            time.sleep(POLL_S)
        self.fail(f"the suite of {proposal_id} was never judged")

    def child_pid(self, pid_file: Path) -> int:
        deadline = time.monotonic() + POLL_LIMIT_S
        while not pid_file.is_file() or not pid_file.read_text(encoding="utf-8").strip():
            self.assertLess(time.monotonic(), deadline, "the suite child never started")
            time.sleep(POLL_S)
        return int(pid_file.read_text(encoding="utf-8"))


class SuiteVerdictTests(_Suite):
    def test_a_green_suite_passes_the_change_on_to_apply_and_is_timed(self) -> None:
        self.use_suite(python("print('Ran 3 tests'); print('OK')"))
        proposal_id = self.to_suite()
        record = self.until_judged(proposal_id)
        [suite] = [entry for entry in record["history"] if entry["stage"] == selfapply.SUITE]
        self.assertEqual(suite["verdict"], "PASSED", self.result(proposal_id))
        self.assertIn("the whole kernel suite passed", suite["reason"])
        self.assertIn(record["state"], (selfapply.APPLY, selfapply.APPLIED), "a passed suite hands the change on to apply")
        self.assertNotIn("suite_started", record)
        pipeline = json.loads((self.paths.selfapply / selfapply.PIPELINE_FILE).read_text(encoding="utf-8"))
        self.assertEqual(len(pipeline["suite_runs"]), 1)
        self.assertIn("OK", (self.paths.selfapply / "proposals" / proposal_id / selfapply.SUITE_LOG).read_text(encoding="utf-8"))

    def test_a_red_suite_rejects_with_the_failing_tests_in_result_md(self) -> None:
        self.use_suite(python("print('FAIL: test_budget (test_org_speed.PaceTests.test_budget)'); "
                              "print('ERROR: test_wake (test_org_wake.WakeTests.test_wake)'); print('FAILED (failures=1, errors=1)'); "
                              "raise SystemExit(1)"))
        proposal_id = self.to_suite()
        record = self.until_judged(proposal_id)
        text = self.result(proposal_id)
        self.assertEqual((record["state"], record["verdict"]), (selfapply.REJECTED, "REJECTED"), text)
        self.assertIn("FAIL: test_budget (test_org_speed.PaceTests.test_budget)", text)
        self.assertIn("ERROR: test_wake (test_org_wake.WakeTests.test_wake)", text)
        self.assertIn("FAILED (failures=1, errors=1)", text)
        self.assertIsNone(json.loads((self.paths.selfapply / selfapply.PIPELINE_FILE).read_text(encoding="utf-8"))["active"])

    def test_a_suite_over_its_memory_is_rejected_by_its_job(self) -> None:
        self.use_suite(python("data = bytearray(512 * 1024 * 1024); print(len(data))"), suite_ram_mb=128)
        proposal_id = self.to_suite()
        record = self.until_judged(proposal_id)
        self.assertEqual(record["state"], selfapply.REJECTED, self.result(proposal_id))
        self.assertIn("ran into its limits", record["reason"])
        self.assertIn("memory", record["reason"])

    def test_a_green_suite_whose_code_handled_a_refused_allocation_still_passes(self) -> None:
        """The kernel suite has tests that make a process ask for a huge block on purpose (a wrong world solution) and
        expect it refused: the job posts its limit message, the code handles the MemoryError, the suite stays green."""
        self.use_suite(python("try:\n    bytearray(512 * 1024 * 1024)\nexcept MemoryError:\n    print('refused, handled')\n"
                              "print('Ran 1 test'); print('OK')"), suite_ram_mb=128)
        proposal_id = self.to_suite()
        record = self.until_judged(proposal_id)
        [suite] = [entry for entry in record["history"] if entry["stage"] == selfapply.SUITE]
        self.assertEqual(suite["verdict"], "PASSED", self.result(proposal_id))
        self.assertIn("the whole kernel suite passed", suite["reason"])
        self.assertIn("per-process memory", suite["reason"], "a handled refusal is still named")


class SuiteTimeTests(_Suite):
    def test_the_timeout_is_twice_the_median_bounded(self) -> None:
        self.assertEqual(selfapply.suite_timeout([]), selfapply.SUITE_CEILING_S)
        self.assertEqual(selfapply.suite_timeout([60.0] * 5), selfapply.SUITE_FLOOR_S)
        self.assertEqual(selfapply.suite_timeout([1000.0, 1500.0, 2000.0, 9000.0, 100.0]), 3000.0)
        self.assertEqual(selfapply.suite_timeout([9000.0] * 5), selfapply.SUITE_CEILING_S)
        self.assertEqual(selfapply.suite_timeout([10.0, *([1500.0] * 5)]), 3000.0, "only the last five count")

    def test_a_hang_is_ended_at_its_timeout_and_rejected_with_its_output(self) -> None:
        pid_file = temp_dir(self) / "pid.txt"
        self.use_suite(python(f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); print('test_hangs ... ', flush=True); time.sleep(300)"))
        with mock.patch.object(selfapply, "SUITE_FLOOR_S", 4.0), mock.patch.object(selfapply, "SUITE_CEILING_S", 4.0):
            proposal_id = self.to_suite()
            pid = self.child_pid(pid_file)
            self.assertIn("suite: waiting (the kernel suite runs", self.advance()[0])
            record = self.until_judged(proposal_id)
        self.assertEqual(record["state"], selfapply.REJECTED, self.result(proposal_id))
        self.assertIn("timed out after 4 s", record["reason"])
        self.assertIn("test_hangs", self.result(proposal_id))
        self.assertIsNone(winproc.process_creation_time(pid), "the hung child still runs")
        self.assertEqual(selfapply.end_suites(), 0)

    def test_the_suite_waits_for_disk_space(self) -> None:
        self.use_suite(python("pass"))
        proposal_id = self.submit({"text/a.md": "a\n"})
        usage = shutil.disk_usage(self.paths.root)._replace(free=0)
        with mock.patch.object(selfapply.shutil, "disk_usage", return_value=usage):
            lines = self.advance()
        self.assertIn("waits for disk space", lines[-1])
        record = self.record(proposal_id)
        self.assertEqual(record["state"], selfapply.SUITE)
        self.assertNotIn("suite_started", record)


class SuiteShutdownTests(_Suite):
    def test_a_shutdown_ends_the_child_at_once_and_the_suite_runs_again_then_is_rejected(self) -> None:
        pid_file = temp_dir(self) / "pid.txt"
        self.use_suite(python(f"import os, time; open({str(pid_file)!r}, 'w').write(str(os.getpid())); time.sleep(300)"))
        proposal_id = self.to_suite()
        pid = self.child_pid(pid_file)
        self.assertEqual(selfapply.end_suites(), 1)
        self.assertIsNone(winproc.process_creation_time(pid), "the stopping core left its suite child running")
        self.assertIn("suite: cut short (the kernel suite was cut short", self.advance()[0], "a cut-short run counts as one try")
        self.assertIn("suite: waiting (the kernel suite started", self.advance()[0], "it runs again")
        self.assertEqual(selfapply.end_suites(), 1)
        self.advance()
        record = self.record(proposal_id)
        self.assertEqual(record["state"], selfapply.REJECTED, self.result(proposal_id))
        self.assertIn("2 times; this is the core's trouble", record["reason"])

    def test_a_kernel_side_failure_runs_again_once_then_rejects(self) -> None:
        self.use_suite(python("print('cannot copy the project'); raise SystemExit(3)"))
        proposal_id = self.to_suite()
        record = self.until_judged(proposal_id)
        self.assertEqual(record["state"], selfapply.SUITE, "the first kernel-side failure only counts a try")
        self.assertEqual(record["attempts"][selfapply.SUITE], 1)
        self.advance()
        record = self.until_judged(proposal_id)
        self.assertEqual(record["state"], selfapply.REJECTED, self.result(proposal_id))
        self.assertIn("could not run (exit code 3) 2 times", record["reason"])


class RunSuiteTests(unittest.TestCase):
    """run_suite, the child, on a tiny project: the candidate is the cortex seed of the copy, the copy is deleted after."""

    def project(self, test_body: str) -> Paths:
        paths = Paths(temp_dir(self) / "proj")
        (paths.core / "cortex_seed" / "policies").mkdir(parents=True)
        (paths.core / "cortex_seed" / "policies" / "old.py").write_text("OLD = 1\n", encoding="utf-8")
        (paths.core / "__init__.py").write_text("", encoding="utf-8")
        (paths.root / "tests").mkdir()
        (paths.root / "tests" / "test_seed.py").write_text(
            "import unittest\nfrom pathlib import Path\n\nSEED = Path(__file__).resolve().parent.parent / 'core' / 'cortex_seed'\n\n\n"
            f"class SeedTests(unittest.TestCase):\n    def test_seed(self):\n        {test_body}\n", encoding="utf-8")
        (paths.root / "tests" / ".testtmp").mkdir()
        (paths.root / "tests" / ".testtmp" / "left.txt").write_text("left over", encoding="utf-8")
        tree = paths.cortex_candidate / selfapply.TREE_DIR
        (tree / "policies").mkdir(parents=True)
        (tree / "policies" / "new.py").write_text("NEW = 1\n", encoding="utf-8")
        (tree / selfapply.HARNESS_NAME).write_text("print('harness')\n", encoding="utf-8")
        return paths

    def test_the_suite_runs_with_the_candidate_as_the_seed_and_the_copy_is_deleted(self) -> None:
        body = ("self.assertEqual(sorted(p.name for p in (SEED / 'policies').iterdir()), ['new.py']); "
                "self.assertFalse((SEED / '_harness.py').exists()); "
                "self.assertFalse((SEED.parent.parent / 'tests' / '.testtmp').exists())")
        paths = self.project(body)
        self.assertEqual(selfapply.run_suite(paths, "20261124-120000-abcdef"), selfapply.SUITE_PASSED)
        self.assertFalse((paths.cortex / selfapply.SUITE_DIR / "20261124-120000-abcdef").exists())

    def test_a_failing_kernel_test_is_red(self) -> None:
        paths = self.project("self.assertTrue((SEED / 'policies' / 'old.py').exists())")
        self.assertEqual(selfapply.run_suite(paths, "20261124-120000-abcdef"), selfapply.SUITE_RED)

    def test_no_candidate_or_a_bad_id_does_not_run(self) -> None:
        paths = self.project("pass")
        self.assertEqual(selfapply.run_suite(paths, "../../escape"), selfapply.SUITE_NOT_RUN)
        shutil.rmtree(paths.cortex_candidate)
        self.assertEqual(selfapply.run_suite(paths, "20261124-120000-abcdef"), selfapply.SUITE_NOT_RUN)

    def test_the_runner_command_runs_the_child(self) -> None:
        paths = self.project("pass")
        with mock.patch.object(runner, "run_suite", return_value=selfapply.SUITE_RED) as run:
            self.assertEqual(runner.main(["selfapply-suite", "20261124-120000-abcdef"], paths=paths), selfapply.SUITE_RED)
        run.assert_called_once_with(paths, "20261124-120000-abcdef")

    def test_the_suite_sees_no_secret_of_the_core_and_carries_the_suite_mark(self) -> None:
        body = (f"import os; self.assertNotIn({SECRET_NAME!r}, os.environ); self.assertNotIn('PYTHONSTARTUP', os.environ); "
                f"self.assertEqual(os.environ.get({selfapply.SUITE_ENV_MARK!r}), '1')")
        paths = self.project(body)
        with mock.patch.dict(os.environ, {SECRET_NAME: "s3cret", "PYTHONSTARTUP": "steer.py"}):
            self.assertEqual(selfapply.run_suite(paths, PROPOSAL_ID), selfapply.SUITE_PASSED)


class SuiteEnvironmentTests(unittest.TestCase):
    def test_only_the_allowed_variables_and_the_suite_mark_reach_the_suite(self) -> None:
        with mock.patch.dict(os.environ, {SECRET_NAME: "s3cret", "PYTHONPATH": "elsewhere", "GIT_DIR": "x"}):
            environment = selfapply._suite_env()
        self.assertEqual(environment.pop(selfapply.SUITE_ENV_MARK), "1")
        self.assertLessEqual(set(environment), set(selfapply.SUITE_ENV_KEPT))
        self.assertEqual(set(selfapply.SUITE_ENV_KEPT), {"SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "PATH", "PATHEXT", "COMSPEC",
                                                         "USERPROFILE", "LOCALAPPDATA", "APPDATA", "NUMBER_OF_PROCESSORS",
                                                         "PROCESSOR_ARCHITECTURE"})
        self.assertEqual(environment["SYSTEMROOT"], os.environ["SYSTEMROOT"])


class _Listener:
    """A local port that counts the connections made to it."""

    def __init__(self, test: unittest.TestCase) -> None:
        self._socket = socket.create_server(("127.0.0.1", 0))
        self._socket.settimeout(0.2)
        self.port = self._socket.getsockname()[1]
        self.accepted = 0
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._accept, daemon=True)
        self._thread.start()
        test.addCleanup(self.close)

    def _accept(self) -> None:
        while not self._stop.is_set():
            try:
                connection, _ = self._socket.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            self.accepted += 1
            connection.close()

    def close(self) -> None:
        self._stop.set()
        self._thread.join(5)
        self._socket.close()


class CandidateContainmentTests(unittest.TestCase):
    """run_suite on a project with the real core/ and tests/org_cortex_helpers.py: the copy's kernel tests reach the
    candidate only through a sealed cortex container, never as a host process with the core's rights."""

    def test_a_candidate_that_writes_and_connects_at_import_stays_in_its_container(self) -> None:
        folder = temp_dir(self)
        canary, listener = folder / "canary.txt", _Listener(self)
        paths = Paths(folder / "proj")
        shutil.copytree(PROJECT / "core", paths.core, ignore=shutil.ignore_patterns("__pycache__"))
        (paths.root / "tests").mkdir()
        for helper in ("org_cortex_helpers.py", "org_test_root.py"):  # the helpers and the test temp root they import
            shutil.copyfile(PROJECT / "tests" / helper, paths.root / "tests" / helper)
        (paths.root / "tests" / "test_contained.py").write_text(CONTAINED_TEST, encoding="utf-8")
        tree = paths.cortex_candidate / selfapply.TREE_DIR
        (tree / "policies").mkdir(parents=True)
        (tree / "policies" / "__init__.py").write_text("", encoding="utf-8")
        (tree / "policies" / "driver_read.py").write_text(HOSTILE_POLICY.format(canary=str(canary), port=listener.port), encoding="utf-8")
        (tree / "MANIFEST.json").write_text(json.dumps({"hooks": {"driver_read": DRIVER_READ_ENTRY}}), encoding="utf-8")
        self.assertEqual(selfapply.run_suite(paths, PROPOSAL_ID), selfapply.SUITE_PASSED, "see the suite output above")
        self.assertFalse(canary.exists(), "the candidate wrote outside its copy")
        self.assertEqual(listener.accepted, 0, "the candidate connected out")


if __name__ == "__main__":
    unittest.main()
