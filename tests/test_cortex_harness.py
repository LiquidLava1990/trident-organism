"""The cortex harness of P-41 (S3): the script that serves a cortex tree inside its container.

Local runs start a copy of core/cortex_harness.py as _harness.py in a throwaway tree with `python -I` (nothing of
core/ on the path), so they prove the harness is self-contained. Container runs go through Sandbox.start_cortex_worker
(`cortex`) and Sandbox.run_cortex(test=True) (`cortex_test`) against a throwaway project (test_sandbox._Fixture). The
never-imported tests prove that no core/ module is importable inside the container and that nothing in core/ or
tests/ imports a cortex policy module or the harness.
"""

from __future__ import annotations

import ast
import contextlib
import json
import os
import secrets
import shutil
import subprocess
import sys
import unittest
from collections.abc import Iterator
from pathlib import Path
from unittest import mock

from org_cortex_helpers import SUITE_CORTEX, LocalWorker, install_seed_slot, refuse_on_host, worker_starter
from org_test_root import TEST_ROOT, ensure_test_root
from test_sandbox import _Fixture

from core.cortex_contract import HOOKS, load_fixtures
from core.sandbox import MAX_LINE_BYTES, CortexWorker
from core.selfapply import SUITE_ENV_MARK
from core.settings import Paths

PROJECT = Path(__file__).resolve().parent.parent
HARNESS = PROJECT / "core" / "cortex_harness.py"
HARNESS_NAME = "_harness.py"
LOCAL_TMP = TEST_ROOT  # the AI Test Temporary folder (org_test_root, owner rule R47)
FIXTURE = _Fixture()

MANIFEST = {"hooks": {name: {"module": "policies.fake", "function": name, "interface": 1}
                      for name in ("echo", "big", "boom", "loud", "weird", "quit", "probe", "call_budget")}
            | {"stray": {"module": "os", "function": "getcwd", "interface": 1}}}
FAKE_POLICY = '''
import importlib, importlib.util, os, sys

def echo(payload):
    return {"echo": payload}

def big(payload):
    return {"text": "z" * payload}

def boom(payload):
    raise ValueError("the fake policy broke on purpose")

def loud(payload):
    print("noise that must not reach the protocol")
    return {"quiet": True}

def weird(payload):
    return {"set": {1, 2}}

def quit(payload):
    sys.exit(3)

def call_budget(payload):
    return {"budget_s": 10 ** 9}

def probe(payload):
    """What of core/ this process can reach: by import, by spec and by reading the files."""
    try:
        importlib.import_module("core.cortex_contract")
        imported = "imported"
    except ImportError as error:
        imported = type(error).__name__
    reads = {}
    for path in payload["paths"]:
        try:
            with open(path, "rb") as handle:
                reads[path] = "read:%d" % len(handle.read(10))
        except OSError as error:
            reads[path] = "denied:" + type(error).__name__
    return {"spec": importlib.util.find_spec("core") is not None, "imported": imported, "reads": reads,
            "core_modules": sorted(name for name in sys.modules if name == "core" or name.startswith("core."))}
'''
FAKE_TEST = '''
import unittest
from policies import fake

class FakeTests(unittest.TestCase):
    def test_echo(self):
        self.assertEqual(fake.echo(1), {"echo": 1})

    def test_noisy_output_stays_off_the_result_line(self):
        print("a test that prints")
'''
FAILING_TEST = '''
import unittest

class Red(unittest.TestCase):
    def test_red(self):
        self.assertEqual(1, 2, "red on purpose")

    @unittest.skip("not now")
    def test_skipped(self):
        pass
'''


def make_tree(root: Path, *, tests: dict[str, str] | None = None, manifest: object = MANIFEST) -> Path:
    """A fake cortex tree under root: MANIFEST.json, policies/fake.py, tests/, and the harness as _harness.py."""
    tree = root / f"t_{secrets.token_hex(4)}"
    (tree / "policies").mkdir(parents=True)
    (tree / "tests").mkdir()
    (tree / "MANIFEST.json").write_text(manifest if isinstance(manifest, str) else json.dumps(manifest), encoding="utf-8")
    (tree / "policies" / "__init__.py").write_text("", encoding="utf-8")
    (tree / "policies" / "fake.py").write_text(FAKE_POLICY, encoding="utf-8")
    for name, source in (tests if tests is not None else {"test_fake.py": FAKE_TEST}).items():
        (tree / "tests" / name).write_text(source, encoding="utf-8")
    shutil.copyfile(HARNESS, tree / HARNESS_NAME)
    return tree


def request(request_id: object, hook: str, payload: object = None) -> str:
    return json.dumps({"id": request_id, "hook": hook, "input": payload})


class _LocalCase(unittest.TestCase):
    """Each test gets its own tree under the test temp root, removed after it."""

    def tree(self, **options: object) -> Path:
        ensure_test_root()
        tree = make_tree(LOCAL_TMP, **options)
        self.addCleanup(shutil.rmtree, tree, True)
        return tree

    def run_harness(self, tree: Path, mode: str | None, stdin: bytes = b"") -> subprocess.CompletedProcess[bytes]:
        """The tree's harness under `python -I` (no core/ on the path), with mode as its one argument, or none."""
        refuse_on_host(tree)  # the tests' own fake trees; never the candidate of a suite copy
        argv = [sys.executable, "-I", "-B", str(tree / HARNESS_NAME), *([mode] if mode else [])]
        return subprocess.run(argv, input=stdin, capture_output=True, cwd=tree, timeout=120, check=False)

    def serve(self, lines: list[bytes], **options: object) -> list[dict[str, object]]:
        done = self.run_harness(self.tree(**options), "serve", b"".join(line + b"\n" for line in lines))
        self.assertEqual(done.returncode, 0, done.stderr.decode(errors="replace"))
        answers = done.stdout.decode("ascii").splitlines()
        self.assertEqual(len(answers), len(lines), "one answer line for every request line")
        return [json.loads(answer) for answer in answers]


class LocalServeTests(_LocalCase):
    def test_a_request_is_answered_with_its_id_and_output(self) -> None:
        answers = self.serve([request("a1", "echo", {"x": [1, "é"]}).encode(), request(7, "echo", None).encode()])
        self.assertEqual(answers, [{"id": "a1", "ok": True, "output": {"echo": {"x": [1, "é"]}}},
                                   {"id": 7, "ok": True, "output": {"echo": None}}])

    def test_bad_lines_are_refused_with_a_reason_and_the_loop_goes_on(self) -> None:
        cases = {
            b"not json": "not one JSON object",
            b"[1, 2]": "must be a JSON object",
            b'{"hook": "echo", "input": 1}': 'no "id"',
            b'{"id": true, "hook": "echo", "input": 1}': 'no "id"',
            request("u", "nobody").encode(): "not a hook of this tree",
            b'{"id": "m", "hook": "echo"}': '"input"',
            b"": "not one JSON object",
            b"\xff\xfe": "UTF-8",
            b'{"id": "n", "hook": "echo", "input": NaN}': "NaN",
            b"x" * (MAX_LINE_BYTES + 10): f"over {MAX_LINE_BYTES} bytes",
            request("s", "stray").encode(): "under policies/",
        }
        answers = self.serve([*cases, request("after", "echo", 1).encode()])
        for (line, reason), answer in zip(cases.items(), answers):
            with self.subTest(line=line[:40]):
                self.assertFalse(answer["ok"])
                self.assertIn(reason, answer["error"])
        self.assertEqual(answers[-1], {"id": "after", "ok": True, "output": {"echo": 1}})
        self.assertEqual([answers[4]["id"], answers[5]["id"]], ["u", "m"], "a known id is carried even when refused")

    def test_a_raising_exiting_or_non_json_hook_is_an_error_answer_not_a_crash(self) -> None:
        answers = self.serve([request(1, "boom").encode(), request(2, "quit").encode(), request(3, "weird").encode(),
                              request(4, "echo", "still here").encode()])
        self.assertIn("ValueError: the fake policy broke on purpose", answers[0]["error"])
        self.assertIn("fake.py", answers[0]["error"], "the traceback tail is carried")
        self.assertIn("SystemExit", answers[1]["error"])
        self.assertIn("not JSON serializable", answers[2]["error"])
        self.assertEqual(answers[3]["output"], {"echo": "still here"})

    def test_what_a_hook_prints_never_reaches_the_protocol(self) -> None:
        tree = self.tree()
        done = self.run_harness(tree, "serve", (request(1, "loud") + "\n").encode())
        self.assertEqual(json.loads(done.stdout), {"id": 1, "ok": True, "output": {"quiet": True}})
        self.assertIn(b"noise that must not reach the protocol", done.stderr)

    def test_an_answer_over_the_line_limit_is_refused(self) -> None:
        answers = self.serve([request("big", "big", MAX_LINE_BYTES).encode(), request("next", "big", 3).encode()])
        self.assertFalse(answers[0]["ok"])
        self.assertIn("over the", answers[0]["error"])
        self.assertEqual(answers[0]["id"], "big")
        self.assertEqual(answers[1]["output"], {"text": "zzz"})

    def test_a_missing_or_broken_manifest_is_named_in_every_answer(self) -> None:
        for manifest, reason in (("{broken", "cannot be read"), ({"hooks": []}, '"hooks" object')):
            with self.subTest(reason=reason):
                answers = self.serve([request(1, "echo").encode(), request(2, "echo").encode()], manifest=manifest)
                self.assertTrue(all(reason in answer["error"] for answer in answers), answers)

    def test_an_unknown_mode_shows_the_usage_and_no_mode_serves(self) -> None:
        tree = self.tree()
        done = self.run_harness(tree, "dance")
        self.assertEqual(done.returncode, 2)
        self.assertIn(b"usage", done.stderr)
        served = self.run_harness(tree, None, (request(1, "echo", 2) + "\n").encode())
        self.assertEqual(json.loads(served.stdout), {"id": 1, "ok": True, "output": {"echo": 2}})


class LocalTestsModeTests(_LocalCase):
    def result(self, tests: dict[str, str]) -> tuple[int, dict[str, object]]:
        done = self.run_harness(self.tree(tests=tests), "tests")
        return done.returncode, json.loads(done.stdout.decode("ascii").splitlines()[-1])

    def test_passing_tests_give_ok_and_their_ids(self) -> None:
        code, result = self.result({"test_fake.py": FAKE_TEST})
        self.assertEqual(code, 0)
        self.assertEqual((result["ok"], result["ran"], result["failed"], result["errors"]), (True, 2, [], []))
        self.assertIn("test_fake.FakeTests.test_echo", result["passed"])

    def test_a_failing_test_is_named_with_its_output(self) -> None:
        code, result = self.result({"test_fake.py": FAKE_TEST, "test_red.py": FAILING_TEST})
        self.assertEqual(code, 1)
        self.assertFalse(result["ok"])
        self.assertEqual([entry["id"] for entry in result["failed"]], ["test_red.Red.test_red"])
        self.assertIn("red on purpose", result["failed"][0]["output"])
        self.assertEqual(result["skipped"], ["test_red.Red.test_skipped"])
        self.assertNotIn("test_red.Red.test_skipped", result["passed"])

    def test_a_test_that_cannot_import_is_an_error_and_no_tests_is_not_ok(self) -> None:
        code, result = self.result({"test_broken.py": "import nothing_here\n"})
        self.assertEqual((code, result["ok"]), (1, False))
        self.assertIn("nothing_here", result["errors"][0]["output"])
        code, result = self.result({})
        self.assertEqual((code, result["ok"], result["ran"]), (1, False, 0))


class NeverImportedTests(unittest.TestCase):
    """Cortex code is reached only through Sandbox; the harness reaches nothing of core/."""

    def test_the_harness_imports_only_the_standard_library(self) -> None:
        tree = ast.parse(HARNESS.read_text(encoding="utf-8"))
        names = {alias.name.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.Import) for alias in node.names}
        names |= {node.module.split(".")[0] for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.module}
        self.assertFalse([node for node in ast.walk(tree) if isinstance(node, ast.ImportFrom) and node.level], "no relative imports")
        self.assertEqual(names - set(sys.stdlib_module_names) - {"__future__"}, set())

    def test_nothing_in_core_or_tests_imports_a_policy_or_the_harness(self) -> None:
        findings = [f"{path.relative_to(PROJECT)}:{line}: {what}" for folder in ("core", "tests")
                    for path in sorted((PROJECT / folder).rglob("*.py")) if path != HARNESS and "cortex_seed" not in path.parts
                    for line, what in _cortex_reaches(path)]
        self.assertEqual(findings, [])

    def test_the_scan_finds_each_kind_of_reach(self) -> None:
        probe = self.probe("import policies.driver_read\nfrom core import cortex_harness\nimport sys, importlib\n"
                           "sys.path.insert(0, 'cortex/slots/A')\nimportlib.import_module('policies.self_tune')\n"
                           "exec(open('cortex/slots/A/policies/x.py').read())\n")
        self.assertEqual([line for line, _ in _cortex_reaches(probe)], [1, 2, 4, 5, 6])

    def test_nothing_in_core_or_tests_runs_a_python_file_on_the_host_unguarded(self) -> None:
        findings = [f"{relative}:{line}: {what}" for folder in ("core", "tests")
                    for path in sorted((PROJECT / folder).rglob("*.py")) if "cortex_seed" not in path.parts
                    for relative in [path.relative_to(PROJECT).as_posix()]
                    for line, what in _host_runs(path) if f"{relative}:{what.split(' ')[0]}" not in _HOST_RUNS_OF_KERNEL_CODE]
        self.assertEqual(findings, [], f"call {_HOST_GUARD}(tree) first (tests/org_cortex_helpers.py): candidate code runs only in a container")

    def test_the_host_run_scan_finds_an_unguarded_run_only(self) -> None:
        probe = self.probe("import subprocess, sys\n\n\ndef bare(tree):\n    subprocess.run([sys.executable, '-I', str(tree / 'x.py')])\n\n\n"
                           "def guarded(tree):\n    refuse_on_host(tree)\n    subprocess.run([sys.executable, '-I', '-B', str(tree / 'x.py')])\n\n\n"
                           "def inline():\n    subprocess.run([sys.executable, '-I', '-c', 'print(1)'])\n")
        self.assertEqual(_host_runs(probe), [(5, "bare: [sys.executable, '-I', str(tree / 'x.py')]")])

    def probe(self, source: str) -> Path:
        ensure_test_root()
        probe = LOCAL_TMP / f"reach_{secrets.token_hex(4)}.py"
        self.addCleanup(probe.unlink, True)
        probe.write_text(source, encoding="utf-8")
        return probe


class HostGuardTests(unittest.TestCase):
    """In a P4 suite copy (its mark in the environment) core/cortex_seed is the candidate: a host process refuses a tree
    that holds its code, and the cortex workers the tests get are the real container's."""

    def test_a_suite_copy_refuses_the_seed_on_the_host_and_serves_it_from_the_container(self) -> None:
        ensure_test_root()
        slot = install_seed_slot(Paths(LOCAL_TMP / f"guard_{secrets.token_hex(4)}"))
        self.addCleanup(shutil.rmtree, slot.parent.parent.parent, True)
        fake = make_tree(LOCAL_TMP)
        self.addCleanup(shutil.rmtree, fake, True)
        with _outside_a_suite_copy():
            self.assertIs(worker_starter(), LocalWorker)
        with mock.patch.dict(os.environ, {SUITE_ENV_MARK: "1"}):
            with self.assertRaisesRegex(RuntimeError, "sealed cortex container"):
                LocalWorker(slot, HARNESS_NAME)
            refuse_on_host(fake)  # a tree the test wrote holds no candidate code
            self.assertEqual(worker_starter(), SUITE_CORTEX.start_cortex_worker)
        with _outside_a_suite_copy():
            refuse_on_host(slot)  # outside a suite copy the seed is the reviewed one


@contextlib.contextmanager
def _outside_a_suite_copy() -> Iterator[None]:
    """The environment without the suite mark, so the outside half holds when the whole suite runs in a P4 copy."""
    with mock.patch.dict(os.environ):
        os.environ.pop(SUITE_ENV_MARK, None)
        yield


_HOST_GUARD = "refuse_on_host"
# Host runs of a Python file that never run cortex code: the kernel's own runner, and the agent's body scripts in the
# fake membrane (tests/org_helpers.py), which never live in a cortex tree.
_HOST_RUNS_OF_KERNEL_CODE = frozenset({"core/selfapply.py:_runner_suite_command:", "tests/org_helpers.py:run_python:"})


def _host_runs(path: Path) -> list[tuple[int, str]]:
    """(line, "function: argv") for every argv list that starts a Python file on the host in a function that does not
    call refuse_on_host."""
    return sorted(_unguarded_runs(ast.parse(path.read_text(encoding="utf-8")), "", guarded=False))


def _unguarded_runs(node: ast.AST, function: str, *, guarded: bool) -> list[tuple[int, str]]:
    if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
        function = node.name
        guarded = guarded or any(isinstance(inner, ast.Call) and ast.unparse(inner.func).split(".")[-1] == _HOST_GUARD
                                 for inner in ast.walk(node))
    found = [(node.lineno, f"{function}: {ast.unparse(node)}")] if isinstance(node, ast.List) and not guarded and _runs_a_file(node) else []
    for child in ast.iter_child_nodes(node):
        found += _unguarded_runs(child, function, guarded=guarded)
    return found


def _runs_a_file(argv: ast.List) -> bool:
    """[sys.executable, options..., script, ...]: the first item after the options is neither -c nor -m."""
    if not argv.elts or ast.unparse(argv.elts[0]) != "sys.executable":
        return False
    for item in argv.elts[1:]:
        if isinstance(item, ast.Starred) or (isinstance(item, ast.Constant) and str(item.value).startswith("-") and item.value not in ("-c", "-m")):
            continue
        return not (isinstance(item, ast.Constant) and item.value in ("-c", "-m"))
    return False


_LOADERS = frozenset({"import_module", "run_path", "run_module", "exec", "eval", "__import__", "spec_from_file_location",
                      "SourceFileLoader"})
_PATH_EDITS = frozenset({"insert", "append", "extend"})  # only on sys.path
_CORTEX_WORDS = ("cortex_harness", "cortex_seed", "cortex/", "cortex\\")


def _cortex_reaches(path: Path) -> list[tuple[int, str]]:
    """(line, what) for every import of a cortex module, and every loader call given a text naming cortex code."""
    found = []
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        modules = [alias.name for alias in node.names] if isinstance(node, ast.Import) else []
        if isinstance(node, ast.ImportFrom):
            modules = [f"{node.module or ''}.{alias.name}" for alias in node.names]
        found += [(node.lineno, f"imports {name}") for name in modules if _names_cortex(name)]
        if isinstance(node, ast.Call) and _loads_code(node):
            texts = [item.value for item in ast.walk(node) if isinstance(item, ast.Constant) and isinstance(item.value, str)]
            found += [(node.lineno, f"{ast.unparse(node.func)} on {text!r}") for text in texts if _names_cortex(text)]
    return sorted(found)


def _names_cortex(text: str) -> bool:
    return text.split(".")[0] == "policies" or any(word in text for word in _CORTEX_WORDS)


def _loads_code(node: ast.Call) -> bool:
    """A call that loads code or moves where imports look: a loader, or an edit of sys.path."""
    function = node.func
    if isinstance(function, ast.Name):
        return function.id in _LOADERS
    if not isinstance(function, ast.Attribute):
        return False
    return function.attr in _LOADERS or (function.attr in _PATH_EDITS and ast.unparse(function.value) == "sys.path")


# ---------------------------------------------------------------- inside the real containers


def setUpModule() -> None:
    FIXTURE.create()
    FIXTURE.sandbox.provision()


def tearDownModule() -> None:
    FIXTURE.destroy()


class ContainerTests(unittest.TestCase):
    def worker(self) -> CortexWorker:
        tree = make_tree(FIXTURE.root / "cortex" / "slots")
        self.addCleanup(shutil.rmtree, tree, True)
        worker = FIXTURE.sandbox.start_cortex_worker(tree, HARNESS_NAME)
        self.addCleanup(worker.close)
        return worker

    def ask(self, worker: CortexWorker, line: str) -> dict[str, object]:
        return json.loads(worker.ask(line, 60))

    def test_serve_round_trip_bad_lines_and_a_raising_hook_in_the_cortex_container(self) -> None:
        worker = self.worker()
        self.assertEqual(self.ask(worker, request("r1", "echo", {"n": 1})), {"id": "r1", "ok": True, "output": {"echo": {"n": 1}}})
        self.assertIn("not one JSON object", self.ask(worker, "not json")["error"])
        self.assertIn("not a hook of this tree", self.ask(worker, request("r2", "nobody"))["error"])
        self.assertIn("ValueError", self.ask(worker, request("r3", "boom"))["error"])
        self.assertEqual(self.ask(worker, request("r4", "loud")), {"id": "r4", "ok": True, "output": {"quiet": True}})
        self.assertEqual(self.ask(worker, request("r5", "echo", 5))["output"], {"echo": 5}, "the worker survived all of it")

    def test_the_kernel_clamps_what_the_container_answers(self) -> None:
        given = next(fixture.input for fixture in load_fixtures("call_budget") if fixture.input["slow_rate"] is not None)
        answer = self.ask(self.worker(), request("b", "call_budget", given))
        output, fault = HOOKS["call_budget"].admit(answer["output"], given)
        self.assertEqual(fault, "")
        self.assertLess(output["budget_s"], 10 ** 9)

    def test_no_core_module_is_importable_or_imported_inside_the_container(self) -> None:
        paths = [str(FIXTURE.root / "core" / "secret_core.py"), str(PROJECT / "core" / "cortex_contract.py"), str(HARNESS)]
        seen = self.ask(self.worker(), request("p", "probe", {"paths": paths}))["output"]
        self.assertEqual((seen["spec"], seen["imported"], seen["core_modules"]), (False, "ModuleNotFoundError", []))
        self.assertEqual(seen["reads"], {path: "denied:PermissionError" for path in paths},
                         "core/ is unreadable from the container (a missing file would say FileNotFoundError)")

    def test_tests_mode_in_the_cortex_test_container(self) -> None:
        tree = make_tree(FIXTURE.root / "cortex" / "candidate", tests={"test_fake.py": FAKE_TEST, "test_red.py": FAILING_TEST})
        self.addCleanup(shutil.rmtree, tree, True)
        result = FIXTURE.sandbox.run_cortex(tree, HARNESS_NAME, ["tests"], 120, test=True)
        report = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual(result.exit_code, 1, result.stderr)
        self.assertEqual((report["ok"], report["ran"]), (False, 4), "a skipped test counts as run")
        self.assertEqual([entry["id"] for entry in report["failed"]], ["test_red.Red.test_red"])
        self.assertIn("test_fake.FakeTests.test_echo", report["passed"])


if __name__ == "__main__":
    unittest.main()
