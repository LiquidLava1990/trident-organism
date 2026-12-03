"""The exam container of P-58 (A.5): long_memory solutions run only inside it.

`exam` holds no capability and may read and run the private runtime and sandbox/exam_run/ only, and write only
sandbox/exam_run/tmp/. It cannot read body/, state/, core/ or the cortex folders. Real container runs against a
throwaway project of its own (test_sandbox._Fixture), provisioned once for the module and released after; every test
skips when the fixture's setup could not make the exam container.
"""

from __future__ import annotations

import json
import secrets
import unittest
from dataclasses import replace

from test_sandbox import _Fixture

from core.errors import SandboxError
from core.install import sandbox_findings
from core.sandbox import EXAM_RUN_DIR, MARKER_FILE, SandboxResult
from core.settings import Paths, load_settings

FIXTURE = _Fixture()
LISTING = """import json, os
seen = {"run": sorted(os.listdir(".")), "tmp": sorted(os.listdir("tmp"))}
open(os.path.join("tmp", "left.txt"), "w").write("left behind")
print(json.dumps(seen))
"""
REACH = """import json, sys
def attempt(path):
    try:
        with open(path, encoding="utf-8") as handle:
            return "read:" + handle.read(20)
    except PermissionError:
        return "denied"
    except OSError as error:
        return "error:%s" % type(error).__name__
with open("tmp/own.txt", "w", encoding="utf-8") as handle:
    handle.write("own")
outcomes = {label: attempt(path) for label, path in json.loads(sys.stdin.read()).items()}
outcomes["own_tmp"] = open("tmp/own.txt", encoding="utf-8").read()
print(json.dumps(outcomes))
"""


def setUpModule() -> None:
    FIXTURE.create()
    FIXTURE.sandbox.provision()


def tearDownModule() -> None:
    FIXTURE.destroy()


def _report(result: SandboxResult) -> dict[str, object]:
    try:
        return json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        raise AssertionError(f"the exam run gave no report: exit {result.exit_code}, {result.stdout!r} {result.stderr!r}") from None


class _ExamCase(unittest.TestCase):
    def setUp(self) -> None:
        if not FIXTURE.sandbox.exam_ready():
            self.skipTest("setup could not make the exam container on this machine")

    def run_exam(self, source: str, stdin_text: str = "") -> dict[str, object]:
        return _report(FIXTURE.sandbox.run_exam({"main.py": source.encode("utf-8")}, "main.py", stdin_text, 60))

    def run_folder(self) -> list[str]:
        folder = FIXTURE.root / EXAM_RUN_DIR
        return sorted(path.relative_to(folder).as_posix() for path in folder.rglob("*"))


class ExamRunTests(_ExamCase):
    def test_the_exam_run_folder_is_empty_before_and_after_every_run(self) -> None:
        (FIXTURE.root / EXAM_RUN_DIR / "stale.txt").write_text("from before", encoding="utf-8")
        for _ in range(2):
            self.assertEqual(self.run_exam(LISTING), {"run": ["main.py", "tmp"], "tmp": []})
            self.assertEqual(self.run_folder(), ["tmp"])

    def test_an_exam_solution_cannot_reach_tree_scratch_body_or_state(self) -> None:
        token = secrets.token_hex(4)
        targets = {
            "tree": FIXTURE.root / "cortex" / "candidate" / f"tree_{token}" / "policy.py",
            "scratch": FIXTURE.root / "cortex" / "scratch" / f"scratch_{token}.txt",
            "body": FIXTURE.body / "OBJECTIVE.md",
            "state": FIXTURE.root / "state" / f"canary_{token}.txt",
        }
        for path in targets.values():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("must stay unreadable", encoding="utf-8")
            self.addCleanup(path.unlink, True)
        outcomes = self.run_exam(REACH, json.dumps({label: str(path) for label, path in targets.items()}))
        self.assertEqual(outcomes, {"tree": "denied", "scratch": "denied", "body": "denied", "state": "denied", "own_tmp": "own"})


class ExamSetupTests(_ExamCase):
    def test_selftest_reports_exam_isolated_apart_from_ok(self) -> None:
        report = FIXTURE.sandbox.selftest()
        self.assertTrue(report.exam_isolated, report.detail)
        self.assertTrue(report.ok, report.detail)
        self.assertTrue(replace(report, exam_isolated=False).ok, "a missing exam container never stops the organism")

    def test_a_marker_without_the_exam_container_keeps_every_other_container_working(self) -> None:
        marker = FIXTURE.root / MARKER_FILE
        recorded = json.loads(marker.read_text(encoding="utf-8"))
        marker.write_text(json.dumps({key: value for key, value in recorded.items() if key != "exam_container"}), encoding="utf-8")
        try:
            self.assertTrue(FIXTURE.sandbox.is_provisioned_here())
            self.assertFalse(FIXTURE.sandbox.exam_ready())
            script = FIXTURE.body / "tmp" / f"plain_{secrets.token_hex(4)}.py"
            script.write_text("print('still runs')\n", encoding="utf-8")
            self.addCleanup(script.unlink, True)
            self.assertIn("still runs", FIXTURE.sandbox.run_python(script, [], 60).stdout)
            with self.assertRaises(SandboxError) as caught:
                FIXTURE.sandbox.run_exam({"main.py": b"print(1)\n"}, "main.py", "", 60)
            self.assertIn("setup", str(caught.exception))
        finally:
            FIXTURE.sandbox.provision()
        self.assertTrue(FIXTURE.sandbox.exam_ready())

    def test_a_file_name_that_is_not_plain_is_refused(self) -> None:
        for name in ("..\\main.py", "sub/main.py", "main.py:stream", "tmp"):
            with self.subTest(name=name), self.assertRaises(SandboxError):
                FIXTURE.sandbox.run_exam({name: b"print(1)\n"}, name, "", 60)


class ExamDoctorTests(unittest.TestCase):
    def test_setup_and_doctor_report_exam_isolated(self) -> None:
        paths = Paths(FIXTURE.root)
        paths.setup_marker.write_text(json.dumps({"root": str(paths.root), "selftest": {"exam_isolated": False}}), encoding="utf-8")
        self.addCleanup(paths.setup_marker.unlink, True)
        exam = sandbox_findings(paths, load_settings(Paths.default().config_file))["exam"]
        self.assertIs(exam["isolated_at_setup"], False)  # type: ignore[index]
        self.assertIn("long_memory", str(exam["note"]))  # type: ignore[index]


if __name__ == "__main__":
    unittest.main()
