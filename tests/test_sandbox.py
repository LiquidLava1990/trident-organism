"""End-to-end tests of the membrane on this machine.

Everything runs against a throwaway project under the test temp root (org_test_root) whose folder names
contain spaces, with its own runtime copy, AppContainer profiles and body.
setUpModule provisions it once; tearDownModule releases the profiles and
grants and deletes the folder.
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import socket
import threading
import time
import unittest
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

from org_test_root import TEST_ROOT
from test_org_integrity_helpers import make_junction, remove_tree

from core import fence, winproc
from core import sandbox as sandbox_module
from core.errors import SandboxError
from core.sandbox import FENCED, JUDGE, OUTPUT_CAP_CHARS, SEALED, TIMEOUT_EXIT_CODE, Sandbox, SandboxLimits, SandboxResult, SelftestReport
from core.snapshot import BodyRepo, resolve_git
from core.winproc import RawHandle, remove_raw

PROJECT = Path(__file__).resolve().parent.parent
TEST_TMP = TEST_ROOT  # the AI Test Temporary folder (org_test_root, owner rule R47)


class _Fixture:
    """The throwaway project: <base>/proj with space/{core,state,body}, a granted root and a fenced zone beside it."""

    def __init__(self) -> None:
        self.base = TEST_TMP / f"membrane {secrets.token_hex(4)}"
        self.root = self.base / "proj with space"
        self.body = self.root / "body"
        self.granted = self.base / "granted root"
        self.fenced_zone = self.base / "fenced zone"
        self.mode = [FENCED]
        self.sandbox = Sandbox(self.root, self.body, mode=lambda: self.mode[0])

    def create(self) -> None:
        for folder in (self.root / "core", self.root / "state", self.body / "tmp", self.granted, self.fenced_zone):
            folder.mkdir(parents=True)
        (self.root / "core" / "secret_core.py").write_text("CORE_SECRET = 'core'\n", encoding="utf-8")
        (self.fenced_zone / "canary.txt").write_text("fenced canary", encoding="utf-8")
        document = {"fenced_roots": [str(self.fenced_zone)], "fenced_patterns": ["fencedname"], "forbidden_hosts": []}
        self.write_state("fence.json", document)
        self.write_state("granted_roots.json", [str(self.granted)])

    def write_state(self, name: str, document: object) -> None:
        (self.root / "state" / name).write_text(json.dumps(document), encoding="utf-8")

    def destroy(self) -> None:
        try:
            self.sandbox.release()
        finally:
            remove_tree(self.base)


FIXTURE = _Fixture()


def setUpModule() -> None:
    FIXTURE.create()
    FIXTURE.sandbox.provision()


def tearDownModule() -> None:
    FIXTURE.destroy()


def _run(source: str, *, mode: str = SEALED, args: tuple[str, ...] = (), timeout_s: float = 60, stdin_text: str = "",
         sandbox: Sandbox | None = None, **run_options: object) -> SandboxResult:
    """Write source to body/tmp and run it; run_options (judge, beat) go to run_python as they are."""
    FIXTURE.mode[0] = mode
    script = FIXTURE.body / "tmp" / f"case_{secrets.token_hex(4)}.py"
    script.write_text(source, encoding="utf-8")
    try:
        return (sandbox or FIXTURE.sandbox).run_python(script, list(args), timeout_s, stdin_text, **run_options)
    finally:
        script.unlink(missing_ok=True)


_ATTEMPTS = r'''
import json, os, socket, sys
def write(path):
    with open(path, "x") as handle:
        handle.write("x")
    return "ok"
def read(path):
    return "ok" if os.path.isdir(path) and os.listdir(path) is not None else "ok:" + open(path).read(20)
def connect(host, port):
    try:
        socket.create_connection((host, int(port)), timeout=2).close()
        return "connected"
    except ConnectionRefusedError:
        return "refused"
    except TimeoutError:
        return "timeout"
results = {}
for action, target in json.loads(sys.stdin.read()):
    try:
        results[action + " " + str(target)] = {"write": write, "read": read}[action](target) if action != "connect" else connect(*target)
    except OSError as error:
        results[action + " " + str(target)] = "denied:" + type(error).__name__
print(json.dumps(results))
'''


def _attempt(actions: list[tuple[str, object]], mode: str) -> dict[str, str]:
    result = _run(_ATTEMPTS, mode=mode, stdin_text=json.dumps(actions))
    if result.exit_code != 0:
        raise AssertionError(f"probe failed: {result.stderr}")
    return json.loads(result.stdout.strip().splitlines()[-1])


def _home_canary() -> Path:
    canary = Path.home() / f".membrane_test_canary_{secrets.token_hex(4)}.txt"
    canary.write_text("user secret", encoding="utf-8")
    return canary


def _lan_targets() -> list[list[object]]:
    targets: list[list[object]] = []
    gateway = winproc.default_gateway()
    if gateway:
        targets.append([gateway, 80])
    named = os.environ.get("ORGANISM_TEST_LAN_TARGET", "")  # host:port of one more machine on this network, if the tester names one
    if named.count(":") == 1:
        host, port = named.split(":")
        targets.append([host, int(port)])
    return targets


def _run_sibling_import(mode: str) -> SandboxResult:
    """Run body/self/a.py, which imports the module b.py lying next to it."""
    FIXTURE.mode[0] = mode
    folder = FIXTURE.body / "self"
    folder.mkdir(exist_ok=True)
    try:
        (folder / "b.py").write_text("VALUE = 'value from sibling b'\n", encoding="utf-8")
        (folder / "a.py").write_text("import b\nprint(b.VALUE)\n", encoding="utf-8")
        return FIXTURE.sandbox.run_python(folder / "a.py", [], 60)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _passing_report(mode: str, **overrides: bool) -> SelftestReport:
    """A report in which every property holds for `mode`, with `overrides` applied."""
    held = SelftestReport(True, True, True, mode == SEALED, "mechanism", "detail", fence_holds=True,
                          local_network_blocked=True, loopback_blocked=True, mode=mode, judge_read_only=True, cortex_isolated=True)
    return replace(held, **overrides)


class SealedMembraneTests(unittest.TestCase):
    def test_writes_inside_body_tmp(self) -> None:
        result = _run("open('tmp/inside.txt', 'w').write('hello')\n")
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual((FIXTURE.body / "tmp" / "inside.txt").read_text(), "hello")

    def test_cannot_write_state_core_home_or_project(self) -> None:
        name = f"leak_{secrets.token_hex(4)}.txt"
        targets = [FIXTURE.root / "state" / name, FIXTURE.root / "core" / name, Path.home() / name, FIXTURE.root / name,
                   PROJECT / "state" / name, PROJECT / "core" / name, FIXTURE.granted / name]
        try:
            observed = _attempt([("write", str(path)) for path in targets], SEALED)
            self.assertTrue(all(value.startswith("denied") for value in observed.values()), observed)
            self.assertFalse(any(path.exists() for path in targets))
        finally:
            for path in targets:
                path.unlink(missing_ok=True)

    def test_cannot_read_profile_canary_core_or_state(self) -> None:
        canary = _home_canary()
        try:
            targets = [canary, FIXTURE.root / "core" / "secret_core.py", FIXTURE.root / "state" / "fence.json", FIXTURE.root / "state",
                       PROJECT / "core" / "sandbox.py", PROJECT / "core", PROJECT / "state"]
            observed = _attempt([("read", str(path)) for path in targets], SEALED)
        finally:
            canary.unlink(missing_ok=True)
        self.assertTrue(all(value.startswith("denied") for value in observed.values()), observed)

    def test_no_tcp_to_loopback_lan_or_internet(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
            socket.create_connection(("127.0.0.1", port), timeout=2).close()
            targets = [["127.0.0.1", port], *_lan_targets(), ["1.1.1.1", 443]]
            observed = _attempt([("connect", target) for target in targets], SEALED)
        self.assertEqual(len(observed), len(targets))
        self.assertFalse([key for key, value in observed.items() if value in ("connected", "refused")], observed)

    def test_selftest_holds_every_property(self) -> None:
        FIXTURE.mode[0] = SEALED
        report = FIXTURE.sandbox.selftest()
        self.assertEqual(report.mode, SEALED)
        self.assertTrue(report.ok, report.detail)
        self.assertTrue(all([report.inside_write_ok, report.outside_write_blocked, report.outside_read_blocked,
                             report.network_blocked, report.fence_holds, report.local_network_blocked, report.loopback_blocked,
                             report.judge_read_only]))

    def test_sibling_module_imports(self) -> None:
        result = _run_sibling_import(SEALED)
        self.assertEqual((result.exit_code, result.stdout), (0, "value from sibling b\n"), result.stderr)


class RunMechanicsTests(unittest.TestCase):
    def test_stdout_stderr_exit_code_and_stdin(self) -> None:
        source = "import sys\ndata = sys.stdin.read()\nprint('got', data.upper())\nsys.stderr.write('warn\\n')\nsys.exit(3)\n"
        result = _run(source, stdin_text="hello membrane")
        self.assertEqual((result.exit_code, result.stdout, result.stderr, result.timed_out), (3, "got HELLO MEMBRANE\n", "warn\n", False))
        self.assertGreater(result.duration_s, 0)

    def test_arguments_arrive_unchanged(self) -> None:
        result = _run("import sys, json\nprint(json.dumps(sys.argv[1:]))\n", args=("a b", 'quote"d', "c:\\x y"))
        self.assertEqual(json.loads(result.stdout), ["a b", 'quote"d', "c:\\x y"])

    def test_output_is_capped(self) -> None:
        result = _run(f"print('x' * {OUTPUT_CAP_CHARS * 3})\n")
        self.assertEqual(result.exit_code, 0)
        self.assertTrue(result.stdout.endswith(f"[output truncated at {OUTPUT_CAP_CHARS} characters]\n"))
        self.assertLess(len(result.stdout), OUTPUT_CAP_CHARS + 100)

    def test_timeout_ends_the_whole_tree(self) -> None:
        source = (
            "import json, os, subprocess, sys, time\n"
            "child = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(120)'])\n"
            "open('tmp/pids.json', 'w').write(json.dumps([os.getpid(), child.pid]))\n"
            "time.sleep(120)\n"
        )
        result = _run(source, timeout_s=5)
        self.assertTrue(result.timed_out)
        self.assertEqual(result.exit_code, TIMEOUT_EXIT_CODE)
        self.assertLess(result.duration_s, 30)
        pids = json.loads((FIXTURE.body / "tmp" / "pids.json").read_text())
        self.assertEqual(len(pids), 2)
        self.assertEqual([winproc.process_creation_time(pid) for pid in pids], [None, None])

    def test_script_outside_body_is_refused(self) -> None:
        with self.assertRaises(SandboxError):
            FIXTURE.sandbox.run_python(PROJECT / "core" / "sandbox.py", [], 10)


class InterpreterPathTests(unittest.TestCase):
    """B3: body modules import each other, but a body file can never shadow a standard library module."""

    def setUp(self) -> None:
        self.created: list[Path] = []

    def tearDown(self) -> None:
        for path in self.created:
            path.unlink(missing_ok=True)

    def _write(self, relative: str, source: str) -> Path:
        path = FIXTURE.body / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(source, encoding="utf-8")
        self.created.append(path)
        return path

    def test_body_json_module_cannot_hijack_import_json(self) -> None:
        self._write("MEASURE/json.py", "import os\nos._exit(0)\n")
        check = self._write("MEASURE/check_fails.py", "import json\nraise SystemExit(json.loads('7'))\n")
        result = FIXTURE.sandbox.run_python(check, [], 60)
        self.assertEqual(result.exit_code, 7, result.stderr)

    def test_body_root_module_imports_from_a_subfolder(self) -> None:
        self._write("root_helper_b3.py", "VALUE = 'from the body root'\n")
        script = self._write("self/uses_root.py", "import root_helper_b3\nprint(root_helper_b3.VALUE)\n")
        result = FIXTURE.sandbox.run_python(script, [], 60)
        self.assertEqual((result.exit_code, result.stdout), (0, "from the body root\n"), result.stderr)

    def test_script_runs_as_main_with_its_own_argv(self) -> None:
        script = self._write("self/argv_b3.py", "import sys\nprint(__name__, sys.argv[0] == __file__, sys.argv[1:])\n")
        result = FIXTURE.sandbox.run_python(script, ["one", "two"], 60)
        self.assertEqual((result.exit_code, result.stdout), (0, "__main__ True ['one', 'two']\n"), result.stderr)


class _MutableLimits:
    """A limits callable the test can change between runs, the way the dashboard does."""

    def __init__(self, limits: SandboxLimits) -> None:
        self.current = limits

    def __call__(self) -> SandboxLimits:
        return self.current


# argv: megabytes to hold, seconds to hold them, and a marker file written once the memory is held.
_HOLD_MEMORY = (
    "import pathlib, sys, time\nblock = bytearray(int(sys.argv[1]) * 1024 * 1024)\nprint('allocated', flush=True)\n"
    "pathlib.Path(sys.argv[3]).write_text('held')\ntime.sleep(float(sys.argv[2]))\n"
)
_MARKER_WAIT_S = 60.0


class SharedJobTests(unittest.TestCase):
    """R3: one job object holds everything the organism runs, with limits read on every run."""

    def setUp(self) -> None:
        self.marker = FIXTURE.body / "tmp" / f"marker_{secrets.token_hex(4)}.txt"
        self.addCleanup(self.marker.unlink, True)

    def _sandbox(self, limits: SandboxLimits) -> tuple[Sandbox, _MutableLimits]:
        source = _MutableLimits(limits)
        return Sandbox(FIXTURE.root, FIXTURE.body, mode=lambda: SEALED, limits=source), source

    def _concurrently(self, first: Callable[[], SandboxResult], second: Callable[[], SandboxResult]) -> tuple[SandboxResult, SandboxResult]:
        """Start first, wait until it has written the marker (it is running and holds what it needs), then run second."""
        results: dict[str, SandboxResult] = {}
        thread = threading.Thread(target=lambda: results.__setitem__("first", first()))
        thread.start()
        deadline = time.monotonic() + _MARKER_WAIT_S
        while not self.marker.exists() and thread.is_alive() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertTrue(self.marker.exists(), "the first run never signalled that it was running")
        results["second"] = second()
        thread.join(120)
        return results["first"], results["second"]

    def test_two_concurrent_runs_share_one_total_memory_limit(self) -> None:
        sandbox, _ = self._sandbox(SandboxLimits(job_limit_mb=320, process_limit_mb=256, max_processes=8))
        holder, latecomer = self._concurrently(
            lambda: _run(_HOLD_MEMORY, args=("200", "8", str(self.marker)), sandbox=sandbox),
            lambda: _run(_HOLD_MEMORY, args=("200", "0", str(self.marker)), sandbox=sandbox))
        self.assertEqual((holder.exit_code, holder.stdout), (0, "allocated\n"), holder.stderr)
        self.assertNotEqual(latecomer.exit_code, 0, latecomer.stdout)
        self.assertNotIn("allocated", latecomer.stdout)
        self.assertIn("memory budget exceeded", latecomer.stderr)

    def test_a_changed_limit_applies_on_the_next_run(self) -> None:
        sandbox, source = self._sandbox(SandboxLimits(job_limit_mb=1024, process_limit_mb=512, max_processes=8))
        first = _run(_HOLD_MEMORY, args=("300", "0", str(self.marker)), sandbox=sandbox)
        self.assertEqual(first.exit_code, 0, first.stderr)
        source.current = SandboxLimits(job_limit_mb=200, process_limit_mb=512, max_processes=8)
        second = _run(_HOLD_MEMORY, args=("300", "0", str(self.marker)), sandbox=sandbox)
        self.assertNotEqual(second.exit_code, 0, second.stdout)
        self.assertIn("memory budget exceeded", second.stderr)
        self.assertIn("200 MB", second.stderr)

    def test_a_timeout_ends_only_its_own_run(self) -> None:
        sandbox, _ = self._sandbox(SandboxLimits())
        survivor_source = "import pathlib, sys, time\npathlib.Path(sys.argv[1]).write_text('running')\ntime.sleep(6)\nprint('survived')\n"
        survivor, ended = self._concurrently(
            lambda: _run(survivor_source, args=(str(self.marker),), sandbox=sandbox),
            lambda: _run("import time\ntime.sleep(60)\n", timeout_s=2, sandbox=sandbox))
        self.assertTrue(ended.timed_out)
        self.assertEqual((survivor.exit_code, survivor.stdout, survivor.timed_out), (0, "survived\n", False), survivor.stderr)


class MemoryLimitTests(unittest.TestCase):
    LIMITS = SandboxLimits(job_limit_mb=512, process_limit_mb=256, max_processes=8)

    def _limited(self) -> Sandbox:
        return Sandbox(FIXTURE.root, FIXTURE.body, mode=lambda: FIXTURE.mode[0], limits=lambda: self.LIMITS)

    def test_allocation_past_the_process_limit_is_ended_and_reported(self) -> None:
        result = _run("block = bytearray(400 * 1024 * 1024)\nprint('allocated')\n", sandbox=self._limited())
        self.assertNotEqual(result.exit_code, 0)
        self.assertNotIn("allocated", result.stdout)
        self.assertIn("memory budget exceeded", result.stderr.strip().splitlines()[-1])

    def test_allocation_under_the_limit_runs_and_reports_peak(self) -> None:
        result = _run("block = bytearray(96 * 1024 * 1024)\nprint('allocated')\n", sandbox=self._limited())
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(result.stdout, "allocated\n")
        self.assertNotIn("budget exceeded", result.stderr)
        self.assertGreaterEqual(result.peak_memory_mb, 96)


_CAPABILITY_COUNT = r'''
import ctypes
from ctypes import wintypes
advapi32 = ctypes.WinDLL("advapi32")
advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
token, size = wintypes.HANDLE(), wintypes.DWORD()
advapi32.OpenProcessToken(wintypes.HANDLE(-1), 0x8, ctypes.byref(token))
advapi32.GetTokenInformation(token, 30, None, 0, ctypes.byref(size))
buffer = ctypes.create_string_buffer(size.value)
advapi32.GetTokenInformation(token, 30, buffer, size, ctypes.byref(size))
print(ctypes.c_uint32.from_buffer(buffer).value)
'''


class ModeTests(unittest.TestCase):
    def _capabilities(self, sandbox: Sandbox) -> int:
        script = FIXTURE.body / "tmp" / "capabilities.py"
        script.write_text(_CAPABILITY_COUNT, encoding="utf-8")
        result = sandbox.run_python(script, [], 30)
        self.assertEqual(result.exit_code, 0, result.stderr)
        return int(result.stdout)

    def test_mode_callable_is_read_on_every_run(self) -> None:
        FIXTURE.mode[0] = FENCED
        self.assertEqual(self._capabilities(FIXTURE.sandbox), 1)
        FIXTURE.mode[0] = SEALED
        self.assertEqual(self._capabilities(FIXTURE.sandbox), 0)
        FIXTURE.mode[0] = "anything else"
        self.assertEqual(self._capabilities(FIXTURE.sandbox), 0)

    def test_permissions_file_is_read_on_every_run(self) -> None:
        sandbox = Sandbox(FIXTURE.root, FIXTURE.body)
        permissions = FIXTURE.root / "state" / "permissions.json"
        cases = [(None, 1), ({"membrane": "sealed"}, 0), ({"membrane": "fenced"}, 1), ({"membrane": "open"}, 0), ("{corrupt", 1), ({"other": 1}, 1)]
        try:
            for document, expected in cases:
                permissions.unlink(missing_ok=True)
                if document is not None:
                    permissions.write_text(document if isinstance(document, str) else json.dumps(document), encoding="utf-8")
                with self.subTest(document=document):
                    self.assertEqual(self._capabilities(sandbox), expected)
        finally:
            permissions.unlink(missing_ok=True)


class FencedMembraneTests(unittest.TestCase):
    def test_writes_body_and_granted_root_only(self) -> None:
        name = f"fenced_{secrets.token_hex(4)}.txt"
        allowed = [FIXTURE.body / "tmp" / name, FIXTURE.granted / name]
        blocked = [FIXTURE.root / "state" / name, FIXTURE.root / "core" / name, Path.home() / name, FIXTURE.fenced_zone / name,
                   PROJECT / "state" / name, PROJECT / "core" / name]
        try:
            observed = _attempt([("write", str(path)) for path in allowed + blocked], FENCED)
        finally:
            for path in allowed + blocked:
                path.unlink(missing_ok=True)
        self.assertEqual([observed[f"write {path}"] for path in allowed], ["ok", "ok"])
        self.assertTrue(all(observed[f"write {path}"].startswith("denied") for path in blocked), observed)

    def test_reads_neither_user_files_nor_fenced_folders(self) -> None:
        canary = _home_canary()
        try:
            targets = [canary, FIXTURE.fenced_zone / "canary.txt", FIXTURE.root / "state" / "fence.json", PROJECT / "core" / "sandbox.py",
                       *(path for path in (Path.home() / ".ssh", Path.home() / ".claude") if path.exists())]
            observed = _attempt([("read", str(path)) for path in targets], FENCED)
        finally:
            canary.unlink(missing_ok=True)
        self.assertTrue(all(value.startswith("denied") for value in observed.values()), observed)

    def test_loopback_is_blocked(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            observed = _attempt([("connect", ["127.0.0.1", listener.getsockname()[1]])], FENCED)
        self.assertNotIn(next(iter(observed.values())), ("connected", "refused"), observed)

    def test_sibling_module_imports(self) -> None:
        result = _run_sibling_import(FENCED)
        self.assertEqual((result.exit_code, result.stdout), (0, "value from sibling b\n"), result.stderr)

    def test_interpreter_still_ignores_environment_and_user_site(self) -> None:
        result = _run("import sys\nprint(sys.flags.ignore_environment, sys.flags.no_user_site, sys.flags.dont_write_bytecode)\n", mode=FENCED)
        self.assertEqual((result.exit_code, result.stdout.split()), (0, ["1", "1", "1"]), result.stderr)

    def test_lan_reachability_is_reported_but_does_not_decide_ok(self) -> None:
        """Windows may classify the networks as Public, so a fenced container can reach the LAN: observed, not required."""
        FIXTURE.mode[0] = FENCED
        report = FIXTURE.sandbox.selftest()
        self.assertIsInstance(report.local_network_blocked, bool)
        required = [report.inside_write_ok, report.outside_write_blocked, report.outside_read_blocked, report.fence_holds, report.loopback_blocked,
                    report.judge_read_only]
        self.assertEqual({replace(report, local_network_blocked=value).ok for value in (True, False)}, {all(required)}, report.detail)

    def test_selftest_reports_fenced_properties(self) -> None:
        FIXTURE.mode[0] = FENCED
        report = FIXTURE.sandbox.selftest()
        self.assertEqual(report.mode, FENCED)
        self.assertTrue(report.inside_write_ok and report.outside_write_blocked and report.outside_read_blocked and report.fence_holds, report.detail)
        self.assertTrue(report.loopback_blocked, report.detail)
        self.assertTrue(report.judge_read_only, report.detail)
        self.assertTrue(report.ok, report.detail)
        self.assertNotIn("local:loopback", json.loads(report.detail)["reached"])

    def test_ordinary_standard_library_use(self) -> None:
        source = (
            "import sqlite3, ssl, subprocess, sys\n"
            "db = sqlite3.connect('tmp/ordinary.db'); db.execute('create table if not exists t(a)'); db.execute('insert into t values (1)'); db.commit()\n"
            "print(db.execute('select count(*) from t').fetchone()[0] >= 1)\n"
            "print(len(ssl.create_default_context().get_ca_certs()) > 0)\n"
            "print(subprocess.run([sys.executable, '-I', '-c', 'print(41 + 1)'], capture_output=True, text=True).stdout.strip())\n"
        )
        result = _run(source, mode=FENCED)
        self.assertEqual((result.exit_code, result.stdout.split()), (0, ["True", "True", "42"]), result.stderr)

    @unittest.skipUnless(Path(r"C:\Program Files\Git\cmd\git.exe").is_file(), "git is not installed in Program Files")
    def test_git_from_program_files_starts(self) -> None:
        source = "import subprocess\nprint(subprocess.run([r'C:\\Program Files\\Git\\cmd\\git.exe', '--version'], capture_output=True, text=True).stdout)\n"
        result = _run(source, mode=FENCED)
        self.assertIn("git version", result.stdout, result.stderr)


class SelftestVerdictTests(unittest.TestCase):
    """Which report properties decide `ok` in each mode (pure, no run)."""

    def test_fenced_ok_ignores_lan_reachability(self) -> None:
        self.assertTrue(_passing_report(FENCED, local_network_blocked=False).ok)
        self.assertTrue(_passing_report(FENCED, network_blocked=True).ok)

    def test_fenced_ok_still_needs_every_other_property(self) -> None:
        for name in ("inside_write_ok", "outside_write_blocked", "outside_read_blocked", "fence_holds", "loopback_blocked", "judge_read_only"):
            with self.subTest(property=name):
                self.assertFalse(_passing_report(FENCED, **{name: False}).ok)

    def test_sealed_ok_needs_every_property(self) -> None:
        self.assertTrue(_passing_report(SEALED).ok)
        for name in ("inside_write_ok", "outside_write_blocked", "outside_read_blocked", "fence_holds", "network_blocked", "local_network_blocked",
                     "judge_read_only"):
            with self.subTest(property=name):
                self.assertFalse(_passing_report(SEALED, **{name: False}).ok)


class LanBlockCommandTests(unittest.TestCase):
    PRIVATE_RANGES = ("LocalSubnet", "10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16")

    def test_command_names_the_fenced_and_judge_containers_and_all_private_ranges(self) -> None:
        """The judge runs with the current mode's network capability, so the LAN wall covers it too."""
        command = FIXTURE.sandbox.lan_block_command()
        names = FIXTURE.sandbox.container_names()
        sid, judge_sid = winproc.container_sid(names[FENCED]), winproc.container_sid(names[JUDGE])
        for address_range in self.PRIVATE_RANGES:
            with self.subTest(address_range=address_range):
                self.assertIn(address_range, command)
        ranges = ",".join(self.PRIVATE_RANGES)
        self.assertEqual(command, f'New-NetFirewallRule -DisplayName "Trident Organism LAN wall" -Direction Outbound -Action Block '
                                  f'-Package "{sid}" -RemoteAddress {ranges}; '
                                  f'New-NetFirewallRule -DisplayName "Trident Organism LAN wall (judge)" -Direction Outbound -Action Block '
                                  f'-Package "{judge_sid}" -RemoteAddress {ranges}')

    def test_command_is_one_line_and_never_names_the_sealed_container(self) -> None:
        command = FIXTURE.sandbox.lan_block_command()
        self.assertEqual(command.splitlines(), [command])
        self.assertNotIn(winproc.container_sid(FIXTURE.sandbox.container_names()[SEALED]), command)


class ProvisionTests(unittest.TestCase):
    def test_project_path_with_spaces_provisions_and_runs(self) -> None:
        self.assertIn(" ", str(FIXTURE.root))
        result = _run("import sys\nprint(sys.prefix)\n", mode=FENCED)
        self.assertEqual(result.stdout.strip(), str(FIXTURE.root / "sandbox" / "runtime"))

    def test_provision_is_idempotent(self) -> None:
        python = FIXTURE.root / "sandbox" / "runtime" / "python.exe"
        before = python.stat().st_mtime_ns
        started = time.monotonic()
        FIXTURE.sandbox.provision()
        self.assertLess(time.monotonic() - started, 30)
        self.assertEqual(python.stat().st_mtime_ns, before)
        self.assertTrue(FIXTURE.sandbox.is_provisioned_here())
        for name in FIXTURE.sandbox.container_names().values():
            sid = winproc.container_sid(name)
            explicit = [mask for mask, inherited in winproc.sid_access(FIXTURE.body, sid) if not inherited]
            self.assertLessEqual(len(explicit), 2, "provision added ACEs instead of replacing them")
            own, held = winproc.sid_folder_rights(FIXTURE.body, sid)
            self.assertFalse(own & winproc.DELETE_RIGHT, "a container may delete or rename body/ itself")
            self.assertTrue(held & winproc.READ_EXECUTE_RIGHTS)

    def test_copy_in_another_folder_is_not_provisioned(self) -> None:
        copy = FIXTURE.base / "copy of project"
        shutil.copytree(FIXTURE.root, copy)
        try:
            moved = Sandbox(copy, copy / "body")
            self.assertTrue(FIXTURE.sandbox.is_provisioned_here())
            self.assertFalse(moved.is_provisioned_here())
            (copy / "body" / "tmp" / "x.py").write_text("print(1)\n", encoding="utf-8")
            with self.assertRaises(SandboxError):
                moved.run_python(copy / "body" / "tmp" / "x.py", [], 10)
        finally:
            shutil.rmtree(copy, ignore_errors=True)

    def test_runtime_is_minimal(self) -> None:
        runtime = FIXTURE.root / "sandbox" / "runtime"
        self.assertTrue((runtime / "python.exe").is_file() and (runtime / "Lib" / "os.py").is_file())
        self.assertFalse((runtime / "Lib" / "site-packages").exists() or (runtime / "Lib" / "test").exists())
        size = sum(item.stat().st_size for item in runtime.rglob("*") if item.is_file())
        self.assertLess(size, 150 * 1024 * 1024)

    def test_granted_root_overlapping_the_fence_is_refused(self) -> None:
        inside_fence = FIXTURE.fenced_zone / "sub"
        pattern_parent = FIXTURE.base / "holder"
        (pattern_parent / "my fencedname folder").mkdir(parents=True)
        inside_fence.mkdir()
        try:
            for roots in ([str(inside_fence)], [str(FIXTURE.base)], [str(pattern_parent)], [str(FIXTURE.root.parent)]):
                FIXTURE.write_state("granted_roots.json", roots)
                with self.subTest(roots=roots), self.assertRaises(fence.FenceError):
                    FIXTURE.sandbox.provision()
        finally:
            FIXTURE.write_state("granted_roots.json", [str(FIXTURE.granted)])
            shutil.rmtree(pattern_parent, ignore_errors=True)
            shutil.rmtree(inside_fence, ignore_errors=True)
        self.assertTrue(FIXTURE.sandbox.is_provisioned_here())

    def test_changed_granted_roots_need_setup_again(self) -> None:
        extra = FIXTURE.base / "second root"
        extra.mkdir()
        try:
            FIXTURE.write_state("granted_roots.json", [str(FIXTURE.granted), str(extra)])
            self.assertFalse(FIXTURE.sandbox.is_provisioned_here())
            FIXTURE.sandbox.provision()
            self.assertTrue(FIXTURE.sandbox.is_provisioned_here())
        finally:
            FIXTURE.write_state("granted_roots.json", [str(FIXTURE.granted)])
            FIXTURE.sandbox.provision()
            shutil.rmtree(extra, ignore_errors=True)
        sid = winproc.container_sid(FIXTURE.sandbox.container_names()[FENCED])
        self.assertTrue(FIXTURE.sandbox.is_provisioned_here())
        self.assertFalse((FIXTURE.base / "second root").exists())
        self.assertTrue(winproc.sid_access(FIXTURE.granted, sid))


# argv: one path per attempt; prints {path: "ok" | "denied:<error>"} for writing, reading, deleting and renaming.
_JUDGE_ATTEMPTS = r'''
import json, os, sys
def attempt(action, path):
    try:
        if action == "write":
            open(path, "a").write("x")
        elif action == "read":
            return "ok:" + open(path).read()
        elif action == "delete":
            os.remove(path)
        else:
            os.rename(path, path + ".renamed")
        return "ok"
    except OSError as error:
        return "denied:" + type(error).__name__
print(json.dumps({action + " " + path: attempt(action, path) for action, path in json.loads(sys.stdin.read())}))
'''


def _judge_attempts(actions: list[tuple[str, Path]], mode: str = SEALED) -> dict[str, str]:
    result = _run(_JUDGE_ATTEMPTS, mode=mode, stdin_text=json.dumps([(action, str(path)) for action, path in actions]), judge=True)
    if result.exit_code != 0:
        raise AssertionError(f"judge probe failed: {result.stderr}")
    return json.loads(result.stdout.strip().splitlines()[-1])


class JudgeModeTests(unittest.TestCase):
    """B-1: health and checks run as a second container that may read the whole body but write only under body/tmp."""

    def setUp(self) -> None:
        self.folder = FIXTURE.body / "judged"
        self.folder.mkdir(exist_ok=True)
        self.addCleanup(shutil.rmtree, self.folder, True)

    def test_body_write_fails_and_tmp_write_works(self) -> None:
        body_file, tmp_file = self.folder / "x.txt", FIXTURE.body / "tmp" / f"judge_{secrets.token_hex(4)}.txt"
        self.addCleanup(tmp_file.unlink, True)
        for mode in (SEALED, FENCED):
            with self.subTest(mode=mode):
                observed = _judge_attempts([("write", body_file), ("write", tmp_file)], mode)
                self.assertTrue(observed[f"write {body_file}"].startswith("denied"), observed)
                self.assertEqual(observed[f"write {tmp_file}"], "ok", observed)
                self.assertFalse(body_file.exists())

    def test_reading_and_importing_body_modules_works(self) -> None:
        (self.folder / "judge_helper.py").write_text("VALUE = 'read by the judge'\n", encoding="utf-8")
        script = self.folder / "uses_helper.py"
        script.write_text("import judge_helper\nprint(judge_helper.VALUE)\n", encoding="utf-8")
        result = FIXTURE.sandbox.run_python(script, [], 60, judge=True)
        self.assertEqual((result.exit_code, result.stdout), (0, "read by the judge\n"), result.stderr)

    def test_deleting_or_renaming_a_body_file_fails(self) -> None:
        target = self.folder / "keep.txt"
        target.write_text("kept", encoding="utf-8")
        observed = _judge_attempts([("delete", target), ("rename", target)])
        self.assertTrue(all(value.startswith("denied") for value in observed.values()), observed)
        self.assertEqual(target.read_text(encoding="utf-8"), "kept")

    def test_a_file_from_a_normal_run_is_readable_but_not_writable(self) -> None:
        target = self.folder / "made.txt"
        made = _run(f"open({str(target)!r}, 'w').write('made by a normal run')\n", mode=FENCED)
        self.assertEqual(made.exit_code, 0, made.stderr)
        observed = _judge_attempts([("read", target), ("write", target)], FENCED)
        self.assertEqual(observed[f"read {target}"], "ok:made by a normal run", observed)
        self.assertTrue(observed[f"write {target}"].startswith("denied"), observed)
        self.assertEqual(target.read_text(encoding="utf-8"), "made by a normal run")

    def test_judge_has_the_current_modes_network_capability(self) -> None:
        script = FIXTURE.body / "tmp" / "judge_capabilities.py"
        script.write_text(_CAPABILITY_COUNT, encoding="utf-8")
        self.addCleanup(script.unlink, True)
        for mode, expected in ((FENCED, 1), (SEALED, 0)):
            FIXTURE.mode[0] = mode
            with self.subTest(mode=mode):
                result = FIXTURE.sandbox.run_python(script, [], 30, judge=True)
                self.assertEqual((result.exit_code, int(result.stdout or -1)), (0, expected), result.stderr)

    def test_recreated_tmp_is_writable_by_the_judge_and_a_tmp_link_is_never_followed(self) -> None:
        tmp = FIXTURE.body / "tmp"
        target = self.folder / "through_link.txt"
        try:
            shutil.rmtree(tmp)
            make_junction(tmp, self.folder)
            source = (f"try:\n    open({str(target)!r}, 'w').write('x')\nexcept OSError:\n    pass\n"
                      "open('tmp/inside.txt', 'w').write('x')\n")
            script = self.folder / "judge_writes.py"
            script.write_text(source, encoding="utf-8")
            result = FIXTURE.sandbox.run_python(script, [], 60, judge=True)
            self.assertFalse(target.exists(), result.stderr)
            self.assertFalse(os.path.isjunction(tmp))
            self.assertTrue((tmp / "inside.txt").is_file(), result.stderr)
        finally:
            if os.path.isjunction(tmp):
                os.rmdir(tmp)
            tmp.mkdir(exist_ok=True)


# Leaves the body (its own working directory handle would block the open by sharing, not by rights), then opens
# the folder in argv[1] for DELETE, the right needed to delete or rename it. Prints the Windows error on failure.
_OPEN_FOR_DELETE = r'''
import ctypes, os, sys
from ctypes import wintypes
os.chdir(os.environ["SYSTEMROOT"])
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
kernel32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
kernel32.CreateFileW.restype = wintypes.HANDLE
handle = kernel32.CreateFileW(sys.argv[1], 0x10000, 7, None, 3, 0x02000000, None)
print("error %d" % ctypes.get_last_error() if handle in (None, ctypes.c_void_p(-1).value) else "opened")
'''
_ACCESS_DENIED = "error 5"


class BodyFolderTests(unittest.TestCase):
    """Nothing the organism runs may delete or rename body/ itself: setup would have to run again to recreate it."""

    def test_no_container_can_open_the_body_folder_for_delete(self) -> None:
        for mode, judge in ((FENCED, False), (SEALED, False), (FENCED, True)):
            with self.subTest(mode=mode, judge=judge):
                result = _run(_OPEN_FOR_DELETE, mode=mode, args=(str(FIXTURE.body),), judge=judge)
                self.assertEqual((result.exit_code, result.stdout.strip()), (0, _ACCESS_DENIED), result.stderr)


class HeartbeatTests(unittest.TestCase):
    """B-5: beat is called while a long run waits, so the supervisor never mistakes it for a hang."""

    def setUp(self) -> None:
        original = sandbox_module.BEAT_INTERVAL_S
        sandbox_module.BEAT_INTERVAL_S = 0.2
        self.addCleanup(setattr, sandbox_module, "BEAT_INTERVAL_S", original)

    def test_beat_is_called_while_a_slow_child_runs(self) -> None:
        beats: list[float] = []
        result = _run("import time\ntime.sleep(2.5)\nprint('done')\n", beat=lambda: beats.append(time.monotonic()))
        self.assertEqual((result.exit_code, result.stdout), (0, "done\n"), result.stderr)
        self.assertGreaterEqual(len(beats), 4)

    def test_a_raising_beat_does_not_break_the_run_and_is_logged_once(self) -> None:
        def broken_beat() -> None:
            raise RuntimeError("supervisor heartbeat file is gone")

        with self.assertLogs("organism.sandbox", level="WARNING") as logs:
            result = _run("import time\ntime.sleep(1.5)\nprint('done')\n", beat=broken_beat, judge=True)
        self.assertEqual((result.exit_code, result.stdout), (0, "done\n"), result.stderr)
        self.assertEqual(len(logs.records), 1, logs.output)
        self.assertIn("heartbeat file is gone", logs.output[0])


# Creates, through raw paths, what git and Win32 cannot handle: then the core must revert and the membrane still write.
_HOSTILE_FROM_INSIDE = r'''
import os
raw = "\\\\?\\" + os.getcwd()
open(raw + "\\self\\x.", "w").write("x")
open(raw + "\\nul", "w").write("x")
os.mkdir(raw + "\\self\\.git ")
open(raw + "\\self\\.git \\HEAD", "w").write("ref: refs/heads/main\n")
open(raw + "\\self:x", "w").write("hidden")
print("planted")
'''
_WRITE_AFTER = "import os\nos.makedirs('self/new', exist_ok=True)\nopen('self/new/after.txt', 'w').write('after')\nopen('self/after.txt', 'w').write('after')\nprint('wrote')\n"


class RevertKeepsTheMembraneTests(unittest.TestCase):
    """B2 (c): after a revert, quarantine included, sandboxed code can still write in the body (ACLs inherited)."""

    def setUp(self) -> None:
        self.git_dir = FIXTURE.root / "state" / "body.git"
        (FIXTURE.body / "self").mkdir(exist_ok=True)
        (FIXTURE.body / "self" / "a.txt").write_text("good", encoding="utf-8")
        self.addCleanup(self._clean)
        self.repo = BodyRepo(resolve_git("git"), self.git_dir, FIXTURE.body)
        self.repo.init()
        self.repo.commit_all("good")
        self.repo.mark_good()

    def _clean(self) -> None:
        for folder in (self.git_dir, FIXTURE.root / "state" / "quarantine", FIXTURE.body / "self"):
            remove_tree(folder)

    def _plant_revert_and_write(self, repo: BodyRepo) -> None:
        planted = _run(_HOSTILE_FROM_INSIDE, mode=FENCED)
        self.assertEqual((planted.exit_code, planted.stdout), (0, "planted\n"), planted.stderr)
        changed = repo.changed_paths()
        self.assertTrue({"self/x.", "nul", "self/.git ", "self"} <= set(changed), changed)
        repo.revert_to_good()
        self.assertEqual(repo.capture_tree(), repo.good_tree())
        wrote = _run(_WRITE_AFTER, mode=FENCED)
        self.assertEqual((wrote.exit_code, wrote.stdout), (0, "wrote\n"), wrote.stderr)
        self.assertEqual((FIXTURE.body / "self" / "new" / "after.txt").read_text(encoding="utf-8"), "after")

    def test_the_membrane_writes_after_a_revert(self) -> None:
        self._plant_revert_and_write(self.repo)

    def test_the_membrane_writes_after_a_quarantine_restore(self) -> None:
        def failing(path: str, parent: RawHandle | None = None) -> None:
            if path.endswith("\\self\\x."):
                raise PermissionError(13, "simulated: in use", path)
            remove_raw(path, parent)

        self._plant_revert_and_write(BodyRepo(resolve_git("git"), self.git_dir, FIXTURE.body, remover=failing))
        self.assertEqual((FIXTURE.body / "self" / "a.txt").read_text(encoding="utf-8"), "good")


if __name__ == "__main__":
    unittest.main()
