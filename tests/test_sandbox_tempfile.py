"""tempfile works inside the membrane.

Since Python 3.13, os.mkdir(path, 0o700) on Windows gives the new folder an owner-only access list, and inside an
AppContainer that shuts out the container itself: tempfile.mkdtemp and TemporaryDirectory made folders their own
process could not use. The bootstrap that runs before every body script keeps inherited permissions for that mode,
TMPDIR names body/tmp (Windows points TEMP and TMP of an AppContainer process at the container's own folder; tempfile
reads TMPDIR first), and body/tmp exists before any body process starts. Real container runs, against a throwaway
project of their own (test_sandbox._Fixture).
"""

from __future__ import annotations

import json
import os
import secrets
import shutil
import tempfile
import unittest
from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace

from test_sandbox import _Fixture

from core import sandbox as sandbox_module
from core import winproc
from core.sandbox import FENCED, SandboxResult

FIXTURE = _Fixture()

_TEMPFILE_WORKS = r'''
import json, os, pathlib, shutil, tempfile
report = {"gettempdir": tempfile.gettempdir(), "TMPDIR": os.environ.get("TMPDIR"), "mkdir_name": os.mkdir.__name__}
made = tempfile.mkdtemp()
pathlib.Path(made, "inside.txt").write_text("written in a mkdtemp folder")
report["listed"] = os.listdir(made)
shutil.rmtree(made)
report["removed"] = not os.path.exists(made)
with tempfile.TemporaryDirectory() as scratch:
    pathlib.Path(scratch, "inside.txt").write_text("written in a TemporaryDirectory")
    report["scratch_listed"] = os.listdir(scratch)
report["scratch_removed"] = not os.path.exists(scratch)
private = pathlib.Path(tempfile.gettempdir(), "private_" + str(os.getpid()))
private.mkdir(mode=0o700)
(private / "x.txt").write_text("x")
report["pathlib_listed"] = os.listdir(private)
shutil.rmtree(private)
nested = os.path.join(tempfile.gettempdir(), "nested_" + str(os.getpid()), "deeper")
os.makedirs(nested, mode=0o700)
pathlib.Path(nested, "x.txt").write_text("x")
shutil.rmtree(os.path.dirname(nested))
report["makedirs_removed"] = not os.path.exists(nested)
print(json.dumps(report))
'''

_TMP_PRESENT = "import json, os, tempfile\nprint(json.dumps({'temp': tempfile.gettempdir(), 'exists': os.path.isdir(tempfile.gettempdir())}))\n"

# What the organism hit before the fix: a folder made with the raw 0o700 mode (nt.mkdir, the bootstrap's os.mkdir
# bypassed) that its own process cannot list.
_LOCKED_FOLDER = r'''
import json, nt, os, sys
nt.mkdir(sys.argv[1], 0o700)
try:
    os.listdir(sys.argv[1])
    print(json.dumps("listed"))
except PermissionError:
    print(json.dumps("locked"))
'''


# Wake 29: the organism's preflight ran each check as a Python child process, and a check that used tempfile.mkdtemp
# there got PermissionError on every write. A child and a grandchild, plain and isolated (-I), now get the fix too.
_CHILD_TEMPFILE = r'''
import json, os, pathlib, sys, tempfile
made = tempfile.mkdtemp()
pathlib.Path(made, "inside.txt").write_text("written by a child")
report = {"listed": os.listdir(made), "mkdir_name": os.mkdir.__name__}
if len(sys.argv) > 1:
    import subprocess
    grandchild = subprocess.run([sys.executable, "-c", sys.argv[1]], capture_output=True, text=True)
    report["grandchild"] = json.loads(grandchild.stdout.strip().splitlines()[-1]) if grandchild.returncode == 0 else grandchild.stderr
print(json.dumps(report))
'''

_PARENT = r'''
import json, subprocess, sys
child = sys.argv[1]
reports = {}
for flags in ([], ["-I"], ["-E"]):
    done = subprocess.run([sys.executable, *flags, "-c", child, child], capture_output=True, text=True)
    reports[" ".join(flags) or "plain"] = json.loads(done.stdout.strip().splitlines()[-1]) if done.returncode == 0 else done.stderr
print(json.dumps(reports))
'''

# A body file named like a module must not replace the core's fix or the standard library in a child: sitecustomize
# is imported before the script's folder or the current folder is put on sys.path, and -I keeps them off it.
_SHADOW = r'''
import json, os, pathlib, subprocess, sys
here = pathlib.Path(__file__).parent
(here / "sitecustomize.py").write_text("raise SystemExit('the body sitecustomize ran')\n")
(here / "json.py").write_text("raise SystemExit('the body json ran')\n")
fix = "import os, sitecustomize, tempfile; made = tempfile.mkdtemp(); open(os.path.join(made, 'x.txt'), 'w').write('x'); "
probes = {"plain": ([], fix + "print(sitecustomize.__file__)"),
          "-I": (["-I"], fix + "import json; print(sitecustomize.__file__ + '|' + json.__file__)")}
reports = {}
for name, (flags, probe) in probes.items():
    done = subprocess.run([sys.executable, *flags, "-c", probe], cwd=here, capture_output=True, text=True)
    reports[name] = done.stdout.strip() or done.stderr
(here / "sitecustomize.py").unlink()
(here / "json.py").unlink()
print(json.dumps(reports))
'''


def setUpModule() -> None:
    FIXTURE.create()
    FIXTURE.sandbox.provision()


def tearDownModule() -> None:
    FIXTURE.destroy()


def _run_script(source: str, *, judge: bool, args: tuple[str, ...] = ()) -> SandboxResult:
    """Run source from body/scripts (outside body/tmp, so a missing tmp is never the script's own folder)."""
    FIXTURE.mode[0] = FENCED
    script = FIXTURE.body / "scripts" / f"case_{secrets.token_hex(4)}.py"
    script.parent.mkdir(exist_ok=True)
    script.write_text(source, encoding="utf-8")
    try:
        return FIXTURE.sandbox.run_python(script, list(args), 60, judge=judge)
    finally:
        script.unlink(missing_ok=True)


def _report(result: SandboxResult) -> object:
    if result.exit_code != 0:
        raise AssertionError(f"the script failed: exit code {result.exit_code}\n{result.stderr}")
    return json.loads(result.stdout.strip().splitlines()[-1])


class FolderModeFixTests(unittest.TestCase):
    """The bootstrap's os.mkdir wrapper on its own, against a recording stand-in for the real one."""

    def wrapped(self) -> tuple[Callable[..., None], list[tuple[object, int, object]]]:
        calls: list[tuple[object, int, object]] = []

        def mkdir(path: object, mode: int = 0o777, *, dir_fd: object = None) -> None:
            """the real one"""
            calls.append((path, mode, dir_fd))

        namespace: dict[str, object] = {"os": SimpleNamespace(mkdir=mkdir)}
        exec(sandbox_module._FOLDER_MODE_FIX, namespace)
        return namespace["os"].mkdir, calls  # type: ignore[attr-defined]

    def test_only_the_owner_only_mode_is_replaced(self) -> None:
        wrapper, calls = self.wrapped()
        for mode in (0o700, 0o777, 0o755, 0o711, 0o40700):
            wrapper("folder", mode)
        wrapper("folder")
        wrapper("folder", 0o711, dir_fd=7)
        self.assertEqual([mode for _, mode, _ in calls], [0o777, 0o777, 0o755, 0o711, 0o40700, 0o777, 0o711])
        self.assertEqual(calls[-1], ("folder", 0o711, 7))

    def test_the_wrapper_keeps_the_real_names(self) -> None:
        wrapper, _ = self.wrapped()
        self.assertEqual((wrapper.__name__, wrapper.__doc__), ("mkdir", "the real one"))

    def test_the_fix_applied_twice_wraps_once(self) -> None:
        """The runtime's sitecustomize and the bootstrap both apply it to the sandbox's own process."""
        namespace: dict[str, object] = {"os": SimpleNamespace(mkdir=os.mkdir)}
        exec(sandbox_module._FOLDER_MODE_FIX, namespace)
        once = namespace["os"].mkdir  # type: ignore[attr-defined]
        exec(sandbox_module._FOLDER_MODE_FIX, namespace)
        self.assertIs(namespace["os"].mkdir, once)  # type: ignore[attr-defined]

    def test_a_runtime_without_the_fix_gets_it_and_a_current_one_is_left_alone(self) -> None:
        runtime = Path(tempfile.mkdtemp(prefix="runtime_", dir=FIXTURE.root.parent))
        self.addCleanup(shutil.rmtree, runtime, True)
        (runtime / "Lib").mkdir()
        site = runtime / "Lib" / "sitecustomize.py"
        sandbox_module.write_site_fix(runtime)
        self.assertIn(sandbox_module._FOLDER_MODE_FIX, site.read_text(encoding="utf-8"))
        stamp = site.stat().st_mtime_ns
        sandbox_module.write_site_fix(runtime)
        self.assertEqual(site.stat().st_mtime_ns, stamp)
        site.write_text("stale\n", encoding="utf-8")
        sandbox_module.write_site_fix(runtime)
        self.assertIn(sandbox_module._FOLDER_MODE_FIX, site.read_text(encoding="utf-8"))


class TempfileTests(unittest.TestCase):
    def test_mkdtemp_and_temporary_directory_work_in_fenced_and_judge_mode(self) -> None:
        tmp = str(FIXTURE.body / "tmp")
        for judge in (False, True):
            with self.subTest(judge=judge):
                report = _report(_run_script(_TEMPFILE_WORKS, judge=judge))
                self.assertEqual(Path(report["gettempdir"]), Path(tmp))  # type: ignore[index]
                self.assertEqual(report["TMPDIR"], tmp)  # type: ignore[index]
                self.assertEqual(report["mkdir_name"], "mkdir")  # type: ignore[index]
                self.assertEqual(report["listed"], ["inside.txt"])  # type: ignore[index]
                self.assertEqual(report["scratch_listed"], ["inside.txt"])  # type: ignore[index]
                self.assertEqual(report["pathlib_listed"], ["x.txt"])  # type: ignore[index]
                self.assertTrue(report["removed"] and report["scratch_removed"] and report["makedirs_removed"], report)  # type: ignore[index]

    def test_body_tmp_exists_before_a_fenced_or_judge_process_starts(self) -> None:
        for judge in (False, True):
            with self.subTest(judge=judge):
                shutil.rmtree(FIXTURE.body / "tmp", ignore_errors=True)
                self.assertFalse((FIXTURE.body / "tmp").exists())
                report = _report(_run_script(_TMP_PRESENT, judge=judge))
                self.assertEqual(report, {"temp": str(FIXTURE.body / "tmp"), "exists": True})

    def test_python_children_and_grandchildren_get_the_fix_in_fenced_and_judge_mode(self) -> None:
        for judge in (False, True):
            with self.subTest(judge=judge):
                reports = _report(_run_script(_PARENT, judge=judge, args=(_CHILD_TEMPFILE,)))
                for flags, report in reports.items():  # type: ignore[union-attr]
                    self.assertIsInstance(report, dict, f"the {flags} child failed: {report}")
                    self.assertEqual(report["listed"], ["inside.txt"], flags)
                    self.assertEqual(report["mkdir_name"], "mkdir", flags)
                    self.assertEqual(report["grandchild"]["listed"], ["inside.txt"], f"the grandchild of the {flags} child")

    def test_a_body_file_cannot_replace_the_fix_or_shadow_the_standard_library_in_a_child(self) -> None:
        reports = _report(_run_script(_SHADOW, judge=False))
        runtime_lib = FIXTURE.root / "sandbox" / "runtime" / "Lib"
        self.assertEqual(Path(reports["plain"]), runtime_lib / "sitecustomize.py", reports)  # type: ignore[index]
        site, json_module = reports["-I"].split("|")  # type: ignore[index, union-attr]
        self.assertEqual(Path(site), runtime_lib / "sitecustomize.py")
        self.assertEqual(Path(json_module).parent, runtime_lib / "json")

    def test_the_fix_is_one_definition_in_the_bootstrap_and_the_runtime(self) -> None:
        site = (FIXTURE.root / "sandbox" / "runtime" / "Lib" / "sitecustomize.py").read_text(encoding="utf-8")
        self.assertIn(sandbox_module._FOLDER_MODE_FIX, site)
        self.assertIn(sandbox_module._FOLDER_MODE_FIX, sandbox_module.BOOTSTRAP)

    def test_a_folder_locked_by_the_raw_owner_only_mode_is_emptied_by_the_core(self) -> None:
        locked = FIXTURE.body / "tmp" / f"tmp{secrets.token_hex(4)}"
        self.assertEqual(_report(_run_script(_LOCKED_FOLDER, judge=False, args=(str(locked),))), "locked")
        with winproc.open_folder("\\\\?\\" + str(FIXTURE.body / "tmp")) as tmp:
            winproc.empty_folder(tmp)
        self.assertFalse(locked.exists())


if __name__ == "__main__":
    unittest.main()
