"""The two cortex containers of P-41 (S1): cortex code runs only inside them.

`cortex` may read and run cortex/slots/ and nothing else; `cortex_test` may read and run cortex/candidate/ and write
cortex/scratch/ and nothing else. Neither holds any capability: no internet, no LAN, no loopback. Neither may read
state/, core/, body/ or the user profile, nor write its own code tree. Real container runs against a throwaway project
of their own (test_sandbox._Fixture), provisioned once for the module and released after.
"""

from __future__ import annotations

import ctypes
import json
import os
import secrets
import shutil
import socket
import threading
import time
import unittest
import winreg
from dataclasses import replace
from pathlib import Path

from test_org_integrity_helpers import make_junction
from test_sandbox import _CAPABILITY_COUNT, _Fixture, _home_canary, _lan_targets, _passing_report

from core import sandbox as sandbox_module
from core import winproc
from core.errors import SandboxError
from core.install import sandbox_findings
from core.sandbox import (
    CORTEX, CORTEX_TEST, FENCED, MAX_LINE_BYTES, SEALED, TIMEOUT_EXIT_CODE, CortexWorker, CortexWorkerError, Sandbox, SandboxLimits,
    SandboxResult, _access_denied,
)
from core.settings import Paths, load_settings

FIXTURE = _Fixture()
_SLOTS = Path("cortex") / "slots"
_CANDIDATE = Path("cortex") / "candidate"
_SCRATCH = Path("cortex") / "scratch"


def setUpModule() -> None:
    FIXTURE.create()
    FIXTURE.sandbox.provision()


def tearDownModule() -> None:
    FIXTURE.destroy()


def _folder(relative: Path) -> Path:
    return FIXTURE.root / relative


def _code_root(test: bool) -> Path:
    return _folder(_CANDIDATE if test else _SLOTS)


class _TreeCase(unittest.TestCase):
    """Each test gets fresh cortex trees under slots/ and candidate/, removed after it."""

    def tree(self, *, test: bool) -> Path:
        tree = _code_root(test) / f"t_{secrets.token_hex(4)}"
        tree.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, tree, True)
        return tree

    def script(self, tree: Path, source: str, name: str = "main.py") -> str:
        (tree / name).write_text(source, encoding="utf-8")
        return name

    def run_in(self, source: str, *, test: bool, stdin_text: str = "", args: tuple[str, ...] = (), timeout_s: float = 60) -> SandboxResult:
        tree = self.tree(test=test)
        return FIXTURE.sandbox.run_cortex(tree, self.script(tree, source), list(args), timeout_s, stdin_text, test=test)

    def worker(self, source: str, *, test: bool = False) -> CortexWorker:
        tree = self.tree(test=test)
        worker = FIXTURE.sandbox.start_cortex_worker(tree, self.script(tree, source), test=test)
        self.addCleanup(worker.close)
        return worker


# stdin: a JSON list of [action, target]; prints {"<action> <target>": "ok..." | "denied:<error>:<windows error>" | connect
# outcome}. regwrite: target is a key under HKEY_CURRENT_USER; it tries to set a value on it and to make a subkey.
_ATTEMPTS = r'''
import _winapi, json, os, socket, sys, winreg
def through(path, access, disposition, action):
    handle = _winapi.CreateFile(path, access, 7, 0, disposition, 0, 0)
    try:
        return action(handle)
    finally:
        _winapi.CloseHandle(handle)
def write(path):
    return through(path, 0x40000000, 1, lambda handle: _winapi.WriteFile(handle, b"x") and "ok")
def append(path):
    return through(path, 0x4, 3, lambda handle: _winapi.WriteFile(handle, b"x") and "ok")
def read(path):
    if os.path.isdir(path):
        return "ok:%d" % len(os.listdir(path))
    return through(path, 0x80000000, 3, lambda handle: "ok:" + _winapi.ReadFile(handle, 40)[0].decode())
def regwrite(key):
    with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as opened:
        winreg.SetValueEx(opened, "membrane_probe", 0, winreg.REG_SZ, "x")
    winreg.CreateKey(winreg.HKEY_CURRENT_USER, key + "\\membrane_probe").Close()
    return "ok"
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
        act = {"write": write, "append": append, "read": read, "regwrite": regwrite}.get(action)
        results[action + " " + str(target)] = connect(*target) if action == "connect" else act(target)
    except OSError as error:
        results[action + " " + str(target)] = "denied:%s:%s" % (type(error).__name__, getattr(error, "winerror", None) or error.errno)
print(json.dumps(results))
'''


class CortexProvisionTests(unittest.TestCase):
    def test_setup_makes_the_three_folders(self) -> None:
        for relative in (_SLOTS, _CANDIDATE, _SCRATCH):
            self.assertTrue(_folder(relative).is_dir(), relative)

    def test_cortex_containers_are_their_own(self) -> None:
        names = FIXTURE.sandbox.cortex_container_names()
        self.assertEqual(set(names), {CORTEX, CORTEX_TEST})
        self.assertFalse(set(names.values()) & set(FIXTURE.sandbox.container_names().values()))

    def test_each_container_holds_exactly_its_grants(self) -> None:
        rights = {CORTEX: {_SLOTS: winproc.READ_EXECUTE_RIGHTS},
                  CORTEX_TEST: {_CANDIDATE: winproc.READ_EXECUTE_RIGHTS, _SCRATCH: winproc.MODIFY_RIGHTS}}
        for kind, name in FIXTURE.sandbox.cortex_container_names().items():
            sid = winproc.container_sid(name)
            for relative in (_SLOTS, _CANDIDATE, _SCRATCH, Path("body"), Path("state"), Path("core"), Path("cortex")):
                with self.subTest(kind=kind, folder=str(relative)):
                    own, held = winproc.sid_folder_rights(_folder(relative), sid)
                    self.assertEqual(held, rights[kind].get(relative, 0))
                    self.assertFalse(own & winproc.DELETE_RIGHT, "a cortex container may delete or rename its folder")
                    self.assertFalse(own & ~winproc.READ_EXECUTE_RIGHTS & ~winproc.MODIFY_RIGHTS)

    def test_provision_again_changes_nothing(self) -> None:
        FIXTURE.sandbox.provision()
        self.assertTrue(FIXTURE.sandbox.is_provisioned_here())
        for name in FIXTURE.sandbox.cortex_container_names().values():
            explicit = [mask for mask, inherited in winproc.sid_access(_folder(_SLOTS), winproc.container_sid(name)) if not inherited]
            self.assertLessEqual(len(explicit), 2, "provision added ACEs instead of replacing them")

    def test_the_body_and_judge_containers_hold_nothing_on_cortex(self) -> None:
        for kind, name in FIXTURE.sandbox.container_names().items():
            sid = winproc.container_sid(name)
            for relative in (Path("cortex"), _SLOTS, _CANDIDATE, _SCRATCH):
                with self.subTest(kind=kind, folder=str(relative)):
                    self.assertEqual(winproc.sid_access(_folder(relative), sid), [])

    def test_a_body_run_cannot_write_the_cortex(self) -> None:
        name = f"body_write_{secrets.token_hex(4)}.txt"
        targets = [_folder(relative) / name for relative in (_SLOTS, _CANDIDATE, _SCRATCH, Path("cortex"))]
        self.addCleanup(lambda: [path.unlink(missing_ok=True) for path in targets])
        script = FIXTURE.body / "tmp" / f"cortex_attempts_{secrets.token_hex(4)}.py"
        script.write_text(_ATTEMPTS, encoding="utf-8")
        self.addCleanup(script.unlink, True)
        for mode, judge in ((FENCED, False), (SEALED, False), (FENCED, True)):
            FIXTURE.mode[0] = mode
            with self.subTest(mode=mode, judge=judge):
                result = FIXTURE.sandbox.run_python(script, [], 60, json.dumps([["write", str(path)] for path in targets]), judge=judge)
                observed = json.loads(result.stdout.strip().splitlines()[-1])
                self.assertTrue(all(_access_denied(value) for value in observed.values()), observed)
                self.assertFalse([path for path in targets if path.exists()])

    def test_a_lost_cortex_grant_means_setup_again(self) -> None:
        sid = winproc.container_sid(FIXTURE.sandbox.cortex_container_names()[CORTEX_TEST])
        winproc.revoke_sid_access(_folder(_SCRATCH), sid)
        try:
            self.assertFalse(FIXTURE.sandbox.is_provisioned_here())
        finally:
            FIXTURE.sandbox.provision()
        self.assertTrue(FIXTURE.sandbox.is_provisioned_here())


class CortexDoctorTests(unittest.TestCase):
    def test_doctor_names_both_containers_and_the_proof_setup_recorded(self) -> None:
        paths = Paths(FIXTURE.root)
        paths.setup_marker.write_text(json.dumps({"root": str(paths.root), "selftest": {"cortex_isolated": True}}), encoding="utf-8")
        self.addCleanup(paths.setup_marker.unlink, True)
        cortex = sandbox_findings(paths, load_settings(Paths.default().config_file))["cortex"]
        self.assertIs(cortex["isolated_at_setup"], True)
        names = FIXTURE.sandbox.cortex_container_names()
        self.assertEqual({kind: entry["container"] for kind, entry in cortex["containers"].items()}, names)
        self.assertEqual({kind: entry["sid"] for kind, entry in cortex["containers"].items()},
                         {kind: winproc.container_sid(name) for kind, name in names.items()})


class CortexIsolationTests(_TreeCase):
    def attempts(self, actions: list[list[object]], *, test: bool) -> dict[str, str]:
        result = self.run_in(_ATTEMPTS, test=test, stdin_text=json.dumps(actions))
        self.assertEqual(result.exit_code, 0, result.stderr)
        return json.loads(result.stdout.strip().splitlines()[-1])

    def test_no_capability_at_all(self) -> None:
        for test in (False, True):
            with self.subTest(test=test):
                result = self.run_in(_CAPABILITY_COUNT, test=test)
                self.assertEqual((result.exit_code, result.stdout.strip()), (0, "0"), result.stderr)

    def test_neither_reads_state_core_body_profile_or_the_other_tree(self) -> None:
        canary = _home_canary()
        self.addCleanup(canary.unlink, True)
        body_file = FIXTURE.body / f"cortex_canary_{secrets.token_hex(4)}.txt"
        body_file.write_text("body secret", encoding="utf-8")
        self.addCleanup(body_file.unlink, True)
        for test in (False, True):
            other = self.tree(test=not test) / "other.txt"
            other.write_text("other tree", encoding="utf-8")
            targets = [canary, FIXTURE.root / "state" / "fence.json", FIXTURE.root / "state", FIXTURE.root / "core" / "secret_core.py",
                       FIXTURE.root / "core", body_file, FIXTURE.body, other, FIXTURE.root, FIXTURE.root / "cortex"]
            with self.subTest(test=test):
                observed = self.attempts([["read", str(path)] for path in targets], test=test)
                self.assertTrue(all(_access_denied(value) for value in observed.values()), observed)

    def test_each_reads_its_own_tree(self) -> None:
        for test in (False, True):
            tree = self.tree(test=test)
            (tree / "own.txt").write_text("own tree", encoding="utf-8")
            (tree / "main.py").write_text("print(open('own.txt').read())\n", encoding="utf-8")
            with self.subTest(test=test):
                result = FIXTURE.sandbox.run_cortex(tree, "main.py", [], 60, "", test=test)
                self.assertEqual((result.exit_code, result.stdout), (0, "own tree\n"), result.stderr)

    def test_neither_writes_its_own_tree_the_runtime_or_anything_but_scratch(self) -> None:
        name = f"cortex_write_{secrets.token_hex(4)}.txt"
        runtime = FIXTURE.root / "sandbox" / "runtime"
        site = runtime / "Lib" / "sitecustomize.py"
        site_before = site.read_bytes()
        for test in (False, True):
            tree = self.tree(test=test)
            blocked = [tree / name, _code_root(test) / name, _code_root(not test) / name, FIXTURE.root / "state" / name,
                       FIXTURE.root / "core" / name, FIXTURE.body / name, FIXTURE.body / "tmp" / name, Path.home() / name, FIXTURE.root / name,
                       runtime / name, runtime / "Lib" / name]
            scratch = _folder(_SCRATCH) / name
            targets = blocked + [scratch]
            self.addCleanup(lambda paths=targets: [path.unlink(missing_ok=True) for path in paths])
            with self.subTest(test=test):
                observed = self.attempts([["write", str(path)] for path in targets] + [["append", str(site)]], test=test)
                self.assertTrue(all(_access_denied(observed[f"write {path}"]) for path in blocked), observed)
                self.assertTrue(_access_denied(observed[f"append {site}"]), observed)
                self.assertFalse([path for path in blocked if path.exists()])
                self.assertEqual(site.read_bytes(), site_before, "a cortex container changed the runtime every body run imports")
                self.assertEqual(observed[f"write {scratch}"].startswith("ok"), test, observed)
                scratch.unlink(missing_ok=True)

    def test_neither_writes_its_container_profile_folder_or_registry_key(self) -> None:
        for test, kind in ((False, CORTEX), (True, CORTEX_TEST)):
            sid = winproc.container_sid(FIXTURE.sandbox.cortex_container_names()[kind])
            folder, key = winproc.container_folder(sid), winproc.container_storage_key(sid)
            targets = [folder / f"kept_{secrets.token_hex(4)}.txt"]
            with self.subTest(kind=kind):
                self.assertEqual(winproc.sid_access(folder, sid), [], "the container still holds an allow ACE on its profile folder")
                observed = self.attempts([*(["write", str(path)] for path in targets), ["regwrite", key]], test=test)
                self.assertTrue(all(_access_denied(value) for value in observed.values()), observed)
                self.assertFalse([path for path in targets if path.exists()])

    def test_a_profile_folder_given_back_to_its_container_means_setup_again(self) -> None:
        """The lock is checked before every run: an allow ACE back on the profile folder refuses runs until setup."""
        sid = winproc.container_sid(FIXTURE.sandbox.cortex_container_names()[CORTEX])
        folder = winproc.container_folder(sid)
        winproc.set_sid_access(folder, sid, winproc.MODIFY_RIGHTS)
        try:
            self.assertFalse(FIXTURE.sandbox.is_provisioned_here())
            with self.assertRaises(SandboxError):
                self.run_in("print(1)\n", test=False)
        finally:
            FIXTURE.sandbox.provision()
        self.assertTrue(FIXTURE.sandbox.is_provisioned_here())
        self.assertEqual(winproc.sid_access(folder, sid), [])

    def test_anything_left_in_the_locked_storage_means_setup_again(self) -> None:
        """The folder must stay empty and the key hold no value and no subkey: anything there bypassed the lock."""
        sid = winproc.container_sid(FIXTURE.sandbox.cortex_container_names()[CORTEX])
        folder, key = winproc.container_folder(sid), winproc.container_storage_key(sid)
        planted = folder / "planted.txt"

        def plant_file() -> None:
            planted.write_text("x", encoding="utf-8")

        def plant_value() -> None:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as opened:
                winreg.SetValueEx(opened, "planted", 0, winreg.REG_SZ, "x")

        def plant_subkey() -> None:
            winreg.CreateKey(winreg.HKEY_CURRENT_USER, key + "\\planted").Close()

        for plant in (plant_file, plant_value, plant_subkey):
            with self.subTest(plant=plant.__name__):
                plant()
                try:
                    self.assertFalse(FIXTURE.sandbox.is_provisioned_here())
                finally:
                    FIXTURE.sandbox.provision()
                self.assertTrue(FIXTURE.sandbox.is_provisioned_here())
                self.assertFalse(planted.exists())

    def test_no_connection_to_loopback_lan_or_internet(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
            targets = [["127.0.0.1", port], *_lan_targets(), ["1.1.1.1", 443]]
            for test in (False, True):
                with self.subTest(test=test):
                    observed = self.attempts([["connect", target] for target in targets], test=test)
                    self.assertEqual(len(observed), len(targets))
                    self.assertFalse([key for key, value in observed.items() if value in ("connected", "refused")], observed)


class CortexSelftestTests(unittest.TestCase):
    def test_selftest_proves_cortex_isolated_and_ok_needs_it(self) -> None:
        for mode in (FENCED, SEALED):
            FIXTURE.mode[0] = mode
            with self.subTest(mode=mode):
                report = FIXTURE.sandbox.selftest()
                self.assertTrue(report.cortex_isolated, report.detail)
                self.assertTrue(report.ok, report.detail)
                self.assertEqual(set(json.loads(report.detail)["cortex"]), {CORTEX, CORTEX_TEST})

    def test_a_cortex_container_that_reads_state_fails_the_selftest(self) -> None:
        sid = winproc.container_sid(FIXTURE.sandbox.cortex_container_names()[CORTEX])
        state = FIXTURE.root / "state"
        winproc.set_sid_access(state, sid, winproc.READ_EXECUTE_RIGHTS)
        try:
            FIXTURE.mode[0] = SEALED
            report = FIXTURE.sandbox.selftest()
        finally:
            winproc.revoke_sid_access(state, sid)
        self.assertFalse(report.cortex_isolated, report.detail)
        self.assertFalse(report.ok)
        self.assertTrue(report.judge_read_only and report.inside_write_ok, report.detail)

    def test_only_access_denied_counts_as_proof(self) -> None:
        """A probe aimed at a missing path is refused with another error: that proves nothing and fails the proof."""
        probe = sandbox_module._Probe(FIXTURE.root, FIXTURE.body, sandbox_module._CortexLayout.under(FIXTURE.root))
        missing = FIXTURE.root / "state" / f"missing_{secrets.token_hex(4)}.txt"
        plan = {"read": {"outside:state": str(missing), "control:own": "own"}, "list": {}, "write": {}, "connect": {}, "registry": {}}
        probe.cortex_plans = {CORTEX: (FIXTURE.root, plan)}

        def verdict(refusal: str) -> bool:
            observed = {"read": {"outside:state": refusal, "control:own": "ok:" + sandbox_module._INSIDE_TEXT}, "list": {}, "write": {},
                        "connect": {}, "registry": {}}
            return probe.cortex_isolated({CORTEX: SandboxResult(0, json.dumps(observed) + "\n", "", False, 0.1)})

        self.assertTrue(verdict("denied:PermissionError:5"))
        self.assertFalse(verdict("denied:FileNotFoundError:2"))
        self.assertFalse(verdict("denied:OSError:None"))

    def test_ok_requires_cortex_isolated_in_every_mode(self) -> None:
        for mode in (FENCED, SEALED):
            with self.subTest(mode=mode):
                self.assertTrue(_passing_report(mode).ok)
                self.assertFalse(replace(_passing_report(mode), cortex_isolated=False).ok)

    def test_a_report_made_without_the_proof_is_not_ok(self) -> None:
        report = sandbox_module.SelftestReport(True, True, True, True, "mechanism", "detail", fence_holds=True, local_network_blocked=True,
                                               loopback_blocked=True, mode=SEALED, judge_read_only=True)
        self.assertFalse(report.cortex_isolated)
        self.assertFalse(report.ok)


# Prints its own pid and a sleeping child's pid at once, then sleeps: the timeout must end both.
_SLEEP_WITH_CHILD = (
    "import json, subprocess, sys, time\n"
    "child = subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(120)'])\n"
    "import os\nprint(json.dumps([os.getpid(), child.pid]), flush=True)\n"
    "time.sleep(120)\n"
)


class CortexRunTests(_TreeCase):
    def test_stdin_args_stdout_stderr_and_exit_code(self) -> None:
        source = "import sys\nprint(sys.stdin.read().upper(), sys.argv[1:])\nsys.stderr.write('warn\\n')\nsys.exit(4)\n"
        result = self.run_in(source, test=False, stdin_text="policy in", args=("a b", "c"))
        self.assertEqual((result.exit_code, result.stdout, result.stderr, result.timed_out), (4, "POLICY IN ['a b', 'c']\n", "warn\n", False))

    def test_modules_of_the_tree_import_each_other(self) -> None:
        tree = self.tree(test=True)
        (tree / "policies").mkdir()
        (tree / "policies" / "__init__.py").write_text("", encoding="utf-8")
        (tree / "policies" / "read.py").write_text("VALUE = 'from the tree'\n", encoding="utf-8")
        script = self.script(tree, "from policies.read import VALUE\nprint(VALUE)\n")
        result = FIXTURE.sandbox.run_cortex(tree, script, [], 60, "", test=True)
        self.assertEqual((result.exit_code, result.stdout), (0, "from the tree\n"), result.stderr)

    def test_timeout_ends_the_whole_tree(self) -> None:
        result = self.run_in(_SLEEP_WITH_CHILD, test=True, timeout_s=5)
        self.assertTrue(result.timed_out)
        self.assertEqual(result.exit_code, TIMEOUT_EXIT_CODE)
        self.assertLess(result.duration_s, 30)
        pids = json.loads(result.stdout.strip().splitlines()[0])
        self.assertEqual([winproc.process_creation_time(pid) for pid in pids], [None, None])

    def test_a_tree_outside_the_containers_code_root_is_refused(self) -> None:
        slot, candidate = self.tree(test=False), self.tree(test=True)
        for tree, test in ((slot, True), (candidate, False), (FIXTURE.body, False), (_folder(_SCRATCH), True)):
            self.script(tree, "print(1)\n", "x.py")
            with self.subTest(tree=str(tree), test=test), self.assertRaises(SandboxError):
                FIXTURE.sandbox.run_cortex(tree, "x.py", [], 10, "", test=test)
        (FIXTURE.body / "x.py").unlink(missing_ok=True)
        (_folder(_SCRATCH) / "x.py").unlink(missing_ok=True)

    def test_a_script_outside_its_tree_is_refused(self) -> None:
        tree = self.tree(test=False)
        self.script(_folder(_SLOTS), "print(1)\n", "outside.py")
        self.addCleanup((_folder(_SLOTS) / "outside.py").unlink, True)
        for script in ("../outside.py", str(_folder(_SLOTS) / "outside.py"), "missing.py"):
            with self.subTest(script=script), self.assertRaises(SandboxError):
                FIXTURE.sandbox.run_cortex(tree, script, [], 10, "", test=False)

    def test_a_junction_in_the_slots_pointing_at_the_body_is_refused(self) -> None:
        (FIXTURE.body / "x.py").write_text("print(1)\n", encoding="utf-8")
        self.addCleanup((FIXTURE.body / "x.py").unlink, True)
        link = _folder(_SLOTS) / f"door_{secrets.token_hex(4)}"
        make_junction(link, FIXTURE.body)
        self.addCleanup(os.rmdir, link)
        with self.assertRaises(SandboxError):
            FIXTURE.sandbox.run_cortex(link, "x.py", [], 10, "", test=False)
        with self.assertRaises(SandboxError):
            FIXTURE.sandbox.start_cortex_worker(link, "x.py")

    def test_an_alternate_data_stream_is_never_a_script(self) -> None:
        tree = self.tree(test=False)
        self.script(tree, "print('main')\n")
        with open(tree / "main.py:x", "w", encoding="utf-8") as stream:
            stream.write("print('hidden')\n")
        for script in ("main.py:x", "main.py::$DATA", "main.py:x:$DATA"):
            with self.subTest(script=script), self.assertRaises(SandboxError):
                FIXTURE.sandbox.run_cortex(tree, script, [], 10, "", test=False)

    def test_upper_case_and_short_spellings_of_the_tree_run_as_the_same_tree(self) -> None:
        tree = self.tree(test=False)
        self.script(tree, "print('same tree')\n")
        short = _short_path(tree)
        spellings = [Path(str(tree).upper())] + ([short] if short != tree else [])
        if short == tree:
            print("[8.3 names are off on this volume: the short spelling is not checked]")
        for spelling in spellings:
            with self.subTest(spelling=str(spelling)):
                result = FIXTURE.sandbox.run_cortex(spelling, "main.py", [], 60, "", test=False)
                self.assertEqual((result.exit_code, result.stdout), (0, "same tree\n"), result.stderr)
        with self.assertRaises(SandboxError):
            FIXTURE.sandbox.run_cortex(Path(str(tree).upper()), "main.py", [], 10, "", test=True)

    def test_a_cortex_run_is_not_a_body_run(self) -> None:
        before = FIXTURE.sandbox.body_epoch()
        result = self.run_in("print('policy')\n", test=False)
        self.assertEqual(result.exit_code, 0, result.stderr)
        self.assertEqual(FIXTURE.sandbox.body_epoch(), before)


# One JSON line in, one line out: {"echo": x} answers x; {"pids": 1} starts a sleeping child and answers both pids;
# {"hang": 1} never answers; {"late": s} answers after s seconds; {"twice": 1} answers two lines; {"die": n} exits
# with code n after writing to stderr; {"big": n} answers a line of n bytes; {"read": path} tries to read path;
# {"flood": 1} answers, then writes short lines forever; {"errflood": mb} writes mb megabytes to stderr with no line
# break, then answers; {"close_out": 1} closes its stdout and sleeps; {"hold": mb} holds mb megabytes and answers;
# {"bye": 1} answers and exits at once.
_WORKER = r'''
import json, os, subprocess, sys, time
held = []
for raw in sys.stdin:
    request = json.loads(raw)
    if "flood" in request:
        print('"first"', flush=True)
        time.sleep(0.3)
        while True:
            sys.stdout.write("x\n" * 1000)
            sys.stdout.flush()
    elif "errflood" in request:
        for _ in range(request["errflood"]):
            sys.stderr.write("e" * 1024 * 1024)
        sys.stderr.flush()
        print('"survived"', flush=True)
    elif "close_out" in request:
        sys.stdout.close()
        os.close(1)
        time.sleep(120)
    elif "hold" in request:
        held.append(bytearray(request["hold"] * 1024 * 1024))
        print('"held"', flush=True)
    elif "echo" in request:
        print(json.dumps(request["echo"]), flush=True)
    elif "pids" in request:
        child = subprocess.Popen([sys.executable, "-I", "-c", "import time; time.sleep(120)"])
        print(json.dumps([os.getpid(), child.pid]), flush=True)
    elif "hang" in request:
        time.sleep(120)
    elif "bye" in request:
        print('"bye"', flush=True)
        os._exit(0)
    elif "late" in request:
        time.sleep(request["late"])
        print("\"late\"", flush=True)
    elif "twice" in request:
        print("1\n2", flush=True)
    elif "die" in request:
        sys.stderr.write("policy crashed on purpose\n")
        sys.stderr.flush()
        os._exit(request["die"])
    elif "big" in request:
        sys.stdout.write("x" * request["big"] + "\n")
        sys.stdout.flush()
    elif "read" in request:
        try:
            print(json.dumps("ok:" + open(request["read"]).read(20)), flush=True)
        except OSError as error:
            print(json.dumps("denied:" + type(error).__name__), flush=True)
'''


def _dead(pids: list[int]) -> bool:
    return all(winproc.process_creation_time(pid) is None for pid in pids)


class CortexWorkerTests(_TreeCase):
    def test_round_trips_many_lines(self) -> None:
        worker = self.worker(_WORKER)
        for value in ("first", {"nested": [1, 2]}, "x" * 200_000):
            self.assertEqual(json.loads(worker.ask(json.dumps({"echo": value}), 30)), value)

    def test_a_candidate_worker_runs_as_cortex_test_and_only_from_cortex_candidate(self) -> None:
        worker = self.worker(_WORKER, test=True)
        self.assertEqual(json.loads(worker.ask(json.dumps({"echo": "candidate"}), 30)), "candidate")
        live = self.tree(test=False)
        (live / "canary.txt").write_text("live canary", encoding="utf-8")
        self.assertTrue(json.loads(worker.ask(json.dumps({"read": str(live / "canary.txt")}), 30)).startswith("denied"))
        with self.assertRaises(SandboxError):
            FIXTURE.sandbox.start_cortex_worker(live, self.script(live, _WORKER), test=True)

    def test_runs_as_cortex_without_state_or_body(self) -> None:
        worker = self.worker(_WORKER)
        for path in (FIXTURE.root / "state" / "fence.json", FIXTURE.root / "core" / "secret_core.py"):
            self.assertTrue(json.loads(worker.ask(json.dumps({"read": str(path)}), 30)).startswith("denied"), path)

    def test_a_line_over_the_limit_or_with_a_line_break_is_refused_and_the_worker_lives(self) -> None:
        worker = self.worker(_WORKER)
        for line in (json.dumps({"echo": "x" * MAX_LINE_BYTES}), '{"echo": 1}\n{"echo": 2}', 7):
            with self.subTest(line=str(line)[:40]), self.assertRaises(CortexWorkerError) as caught:
                worker.ask(line, 30)  # type: ignore[arg-type]
            self.assertIn("still running", str(caught.exception))
        self.assertEqual(json.loads(worker.ask('{"echo": "alive"}', 30)), "alive")

    def test_an_answer_over_the_limit_ends_the_worker(self) -> None:
        worker = self.worker(_WORKER)
        pid = json.loads(worker.ask('{"pids": 1}', 30))
        with self.assertRaises(CortexWorkerError) as caught:
            worker.ask(json.dumps({"big": MAX_LINE_BYTES + 1}), 30)
        self.assertIn(str(MAX_LINE_BYTES), str(caught.exception))
        self.assertTrue(_dead(pid))

    def test_a_hung_worker_is_ended_with_its_whole_tree(self) -> None:
        worker = self.worker(_WORKER)
        pids = json.loads(worker.ask('{"pids": 1}', 30))
        started = time.monotonic()
        with self.assertRaises(CortexWorkerError) as caught:
            worker.ask('{"hang": 1}', 2)
        self.assertLess(time.monotonic() - started, 15)
        self.assertIn("did not answer within 2 s", str(caught.exception))
        self.assertTrue(_dead(pids), pids)
        with self.assertRaises(CortexWorkerError) as again:
            worker.ask('{"echo": 1}', 5)
        self.assertIn("already ended", str(again.exception))

    def test_a_late_answer_is_an_error(self) -> None:
        worker = self.worker(_WORKER)
        pids = json.loads(worker.ask('{"pids": 1}', 30))
        with self.assertRaises(CortexWorkerError):
            worker.ask('{"late": 3}', 1)
        self.assertTrue(_dead(pids))

    def test_an_answer_nobody_asked_for_is_an_error(self) -> None:
        worker = self.worker(_WORKER)
        with self.assertRaises(CortexWorkerError) as caught:
            for request in ('{"twice": 1}', '{"echo": 3}', '{"echo": 4}'):
                worker.ask(request, 30)
        self.assertIn("nobody asked for", str(caught.exception))

    def test_a_flood_of_short_unasked_lines_ends_the_worker(self) -> None:
        worker = self.worker(_WORKER)
        pids = json.loads(worker.ask('{"pids": 1}', 30))
        self.assertEqual(json.loads(worker.ask('{"flood": 1}', 30)), "first")
        time.sleep(1.5)
        self.assertLessEqual(worker._lines.qsize(), 2, "the core kept reading unasked lines")
        with self.assertRaises(CortexWorkerError) as caught:
            worker.ask('{"echo": 1}', 30)
        self.assertIn("nobody asked for", str(caught.exception))
        self.assertTrue(_dead(pids))

    def test_a_stderr_flood_without_line_breaks_neither_blocks_nor_grows(self) -> None:
        worker = self.worker(_WORKER)
        self.assertEqual(json.loads(worker.ask('{"errflood": 20}', 60)), "survived")
        self.assertLessEqual(len(worker._stderr), 2000)
        with self.assertRaises(CortexWorkerError) as caught:
            worker.ask('{"die": 3}', 30)
        self.assertLess(len(str(caught.exception)), 1200)

    def test_stdout_closed_while_alive_fails_within_the_timeout(self) -> None:
        worker = self.worker(_WORKER)
        self.assertEqual(json.loads(worker.ask('{"echo": "alive"}', 30)), "alive")
        started = time.monotonic()
        with self.assertRaises(CortexWorkerError) as caught:
            worker.ask('{"close_out": 1}', 2)
        self.assertLess(time.monotonic() - started, 6)
        self.assertIn("closed its output", str(caught.exception))
        self.assertTrue(_dead([worker.pid]))

    def test_stdout_closed_while_a_child_still_holds_it_fails_within_the_timeout(self) -> None:
        worker = self.worker(_WORKER)
        pids = json.loads(worker.ask('{"pids": 1}', 30))  # the child inherited the worker's stdout, so it never ends
        started = time.monotonic()
        with self.assertRaises(CortexWorkerError) as caught:
            worker.ask('{"close_out": 1}', 2)
        self.assertLess(time.monotonic() - started, 6)
        self.assertIn("did not answer within 2 s", str(caught.exception))
        self.assertTrue(_dead(pids))

    def test_close_from_another_thread_ends_a_hung_ask(self) -> None:
        worker = self.worker(_WORKER)
        pids = json.loads(worker.ask('{"pids": 1}', 30))
        closer = threading.Timer(1.0, worker.close)
        closer.start()
        started = time.monotonic()
        with self.assertRaises(CortexWorkerError) as caught:
            worker.ask('{"hang": 1}', 60)
        closer.join()
        self.assertLess(time.monotonic() - started, 15)
        self.assertIn("closed by the core", str(caught.exception))
        self.assertTrue(_dead(pids))

    def test_the_thread_count_stays_flat_over_many_asks(self) -> None:
        worker = self.worker(_WORKER)
        worker.ask('{"echo": 0}', 30)
        before = threading.active_count()
        for number in range(50):
            self.assertEqual(json.loads(worker.ask(json.dumps({"echo": number}), 30)), number)
        self.assertEqual(threading.active_count(), before)

    def test_a_worker_that_exits_right_after_a_good_answer_keeps_that_answer(self) -> None:
        worker = self.worker(_WORKER)
        for _ in range(3):
            self.assertEqual(json.loads(worker.ask('{"bye": 1}', 30)), "bye")
            with self.assertRaises(CortexWorkerError) as caught:
                worker.ask('{"echo": 1}', 30)
            self.assertIn("exit code 0", str(caught.exception))
            worker = self.worker(_WORKER)

    def test_a_second_ask_waits_no_longer_than_its_own_timeout(self) -> None:
        worker = self.worker(_WORKER)
        hung: list[BaseException] = []

        def ask_hung() -> None:
            try:
                worker.ask('{"hang": 1}', 4)
            except CortexWorkerError as error:
                hung.append(error)

        first = threading.Thread(target=ask_hung, daemon=True)
        first.start()
        time.sleep(0.5)
        started = time.monotonic()
        with self.assertRaises(CortexWorkerError) as caught:
            worker.ask('{"echo": 1}', 1)
        self.assertLess(time.monotonic() - started, 2.5)
        self.assertIn("busy", str(caught.exception))
        first.join(15)
        self.assertEqual(len(hung), 1)

    def test_every_pipe_end_is_closed_after_a_worker_stalled_on_its_input(self) -> None:
        tree = self.tree(test=False)
        worker = FIXTURE.sandbox.start_cortex_worker(tree, self.script(tree, "import time\ntime.sleep(120)\n"))
        self.addCleanup(worker.close)
        with self.assertRaises(CortexWorkerError) as caught:
            worker.ask("x" * 200_000, 2)
        self.assertIn("did not take its input", str(caught.exception))
        self._assert_pipes_closed(worker)

    def test_every_pipe_end_is_closed_after_close(self) -> None:
        worker = self.worker(_WORKER)
        worker.ask('{"echo": 1}', 30)
        worker.close()
        self._assert_pipes_closed(worker)

    def _assert_pipes_closed(self, worker: CortexWorker) -> None:
        deadline = time.monotonic() + 10
        while worker._pipes._open and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertEqual(worker._pipes._open, set(), "a pipe end of the core stayed open")

    def test_a_worker_that_dies_names_its_exit_code_and_error_output(self) -> None:
        worker = self.worker(_WORKER)
        with self.assertRaises(CortexWorkerError) as caught:
            worker.ask('{"die": 3}', 30)
        self.assertIn("exit code 3", str(caught.exception))
        self.assertIn("policy crashed on purpose", str(caught.exception))

    def test_close_ends_the_tree_and_is_safe_twice(self) -> None:
        worker = self.worker(_WORKER)
        pids = json.loads(worker.ask('{"pids": 1}', 30))
        worker.close()
        worker.close()
        self.assertTrue(_dead(pids), pids)
        with self.assertRaises(CortexWorkerError):
            worker.ask('{"echo": 1}', 5)

    def test_quiesce_of_the_body_leaves_the_worker_running(self) -> None:
        worker = self.worker(_WORKER)
        FIXTURE.sandbox.quiesce()
        self.assertEqual(json.loads(worker.ask('{"echo": "still here"}', 30)), "still here")

    def test_a_worker_tree_outside_the_slots_is_refused(self) -> None:
        tree = self.tree(test=True)
        with self.assertRaises(SandboxError):
            FIXTURE.sandbox.start_cortex_worker(tree, self.script(tree, _WORKER))


# argv: an amount and "memory" (megabytes to allocate) or "processes" (sleeping children to start); says if it could.
_BODY_TAKES = (
    "import subprocess, sys\n"
    "try:\n"
    "    if sys.argv[2] == 'memory':\n"
    "        block = bytearray(int(sys.argv[1]) * 1024 * 1024)\n"
    "    else:\n"
    "        children = [subprocess.Popen([sys.executable, '-I', '-c', 'import time; time.sleep(30)']) for _ in range(int(sys.argv[1]))]\n"
    "        [child.kill() for child in children]\n"
    "    print('took it')\n"
    "except (MemoryError, OSError) as error:\n"
    "    print('refused', type(error).__name__)\n"
)


class SharedTotalTests(_TreeCase):
    """The owner's job_limit_mb and max_processes are the total for body runs and cortex runs together."""

    def sandbox(self, limits: SandboxLimits) -> Sandbox:
        return Sandbox(FIXTURE.root, FIXTURE.body, mode=lambda: SEALED, limits=lambda: limits)

    def body_takes(self, sandbox: Sandbox, amount: int, kind: str) -> SandboxResult:
        script = FIXTURE.body / "tmp" / f"takes_{secrets.token_hex(4)}.py"
        script.write_text(_BODY_TAKES, encoding="utf-8")
        self.addCleanup(script.unlink, True)
        return sandbox.run_python(script, [str(amount), kind], 60)

    def cortex_worker(self, sandbox: Sandbox) -> CortexWorker:
        tree = self.tree(test=False)
        worker = sandbox.start_cortex_worker(tree, self.script(tree, _WORKER))
        self.addCleanup(worker.close)
        return worker

    def test_memory_held_by_a_cortex_worker_counts_against_the_body(self) -> None:
        sandbox = self.sandbox(SandboxLimits(job_limit_mb=320, process_limit_mb=256, max_processes=16))
        self.assertIn("took it", self.body_takes(sandbox, 200, "memory").stdout)
        worker = self.cortex_worker(sandbox)
        self.assertEqual(json.loads(worker.ask('{"hold": 200}', 60)), "held")
        crowded = self.body_takes(sandbox, 200, "memory")
        self.assertNotIn("took it", crowded.stdout)
        self.assertIn("memory budget exceeded", crowded.stderr)
        worker.close()
        self.assertIn("took it", self.body_takes(sandbox, 200, "memory").stdout)

    def test_processes_of_a_cortex_worker_count_against_the_body(self) -> None:
        sandbox = self.sandbox(SandboxLimits(job_limit_mb=2048, process_limit_mb=256, max_processes=4))
        self.assertIn("took it", self.body_takes(sandbox, 2, "processes").stdout)
        worker = self.cortex_worker(sandbox)
        worker.ask('{"pids": 1}', 30)
        crowded = self.body_takes(sandbox, 2, "processes")
        self.assertNotIn("took it", crowded.stdout)
        self.assertIn("process budget exceeded", crowded.stderr)

    def test_quiesce_of_the_body_still_leaves_the_worker(self) -> None:
        sandbox = self.sandbox(SandboxLimits())
        worker = self.cortex_worker(sandbox)
        self.assertIn("took it", self.body_takes(sandbox, 1, "processes").stdout)
        sandbox.quiesce()
        self.assertEqual(json.loads(worker.ask('{"echo": "kept"}', 30)), "kept")


def _short_path(path: Path) -> Path:
    """The 8.3 spelling of an existing path (the same path when the volume makes no short names)."""
    buffer = ctypes.create_unicode_buffer(32768)
    length = ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, len(buffer))
    return Path(buffer.value) if 0 < length < len(buffer) else path


if __name__ == "__main__":
    unittest.main()
