"""The cortex for tests that are not about the membrane: the real seed tree and the real harness in a test project's
seed slot, served by a plain local process instead of the `cortex` container (the container path is proven by
test_cortex_harness, test_cortex_host and test_cortex_seed_driver). No test case lives here.

In a P4 suite copy (selfapply.SUITE_ENV_MARK in the environment) core/cortex_seed is the candidate, which runs only in
a sealed cortex container: worker_starter() and run_tree_script() then go through SUITE_CORTEX, the real containers of
a throwaway project, and every host run of a tree that holds the seed's code refuses (refuse_on_host).
"""

from __future__ import annotations

import atexit
import functools
import os
import queue
import secrets
import shutil
import subprocess
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

from org_test_root import TEST_ROOT

from core.cortex_host import HARNESS_NAME, PolicyHost, StartWorker, WorkerPort
from core.sandbox import CortexWorker, CortexWorkerError, Sandbox, SandboxResult
from core.selfapply import SEED_SLOT, SUITE_ENV_MARK
from core.settings import Paths

PROJECT = Path(__file__).resolve().parent.parent
SEED = PROJECT / "core" / "cortex_seed"
HARNESS = PROJECT / "core" / "cortex_harness.py"


def in_suite_copy() -> bool:
    """True in the P4 child's copy of the project, where core/cortex_seed is the candidate under test."""
    return os.environ.get(SUITE_ENV_MARK) == "1"


@functools.cache
def _seed_code() -> frozenset[bytes]:
    return frozenset(data for path in SEED.rglob("*.py") if "__pycache__" not in path.parts and (data := path.read_bytes()).strip())


def refuse_on_host(tree: Path) -> None:
    """Raise RuntimeError in a suite copy when tree holds code of its cortex seed (a non-empty .py file the same as one
    there): that code is the candidate, and a host process would run it with the core's rights."""
    if not in_suite_copy():
        return
    held = [path for path in Path(tree).rglob("*.py") if "__pycache__" not in path.parts and path.read_bytes() in _seed_code()]
    if held:
        raise RuntimeError(f"{held[0]} is candidate code (this is a P4 suite copy, its core/cortex_seed is the candidate) and would run "
                           "as a host process. Candidate code runs only in a sealed cortex container: start workers with "
                           "worker_starter() and run scripts with run_tree_script() of tests/org_cortex_helpers.py.")


class _PlacedWorker:
    """A container worker over a copy of a tree in the container's code root; close() also deletes the copy."""

    def __init__(self, worker: CortexWorker, copy: Path) -> None:
        self._worker = worker
        self._copy = copy

    def ask(self, line: str, timeout_s: float) -> str:
        return self._worker.ask(line, timeout_s)

    def close(self) -> None:
        try:
            self._worker.close()
        finally:
            shutil.rmtree(self._copy, ignore_errors=True)


class SuiteCortex:
    """The real `cortex` and `cortex_test` containers of one throwaway project, set up at first use and released when
    the process ends. A tree is copied into the container's code root, served or run there, and its copy deleted."""

    def __init__(self, base: Path) -> None:
        self._base = base
        self._root = base / "proj"
        self._sandbox: Sandbox | None = None
        self._lock = threading.Lock()

    def _membrane(self) -> Sandbox:
        with self._lock:
            if self._sandbox is None:
                for folder in (self._root / "core", self._root / "state", self._root / "body" / "tmp"):
                    folder.mkdir(parents=True, exist_ok=True)
                sandbox = Sandbox(self._root, self._root / "body")
                atexit.register(self._release, sandbox)
                sandbox.provision()
                self._sandbox = sandbox
            return self._sandbox

    def _release(self, sandbox: Sandbox) -> None:
        try:
            sandbox.release()
        finally:
            shutil.rmtree(self._base, ignore_errors=True)

    def _placed(self, tree: Path, test: bool) -> Path:
        copy = self._root / "cortex" / ("candidate" if test else "slots") / f"t_{secrets.token_hex(4)}"
        shutil.copytree(tree, copy, ignore=shutil.ignore_patterns("__pycache__"))
        return copy

    def start_cortex_worker(self, tree: Path, script_rel: str, *, test: bool = False) -> WorkerPort:
        sandbox = self._membrane()
        copy = self._placed(tree, test)
        try:
            return _PlacedWorker(sandbox.start_cortex_worker(copy, script_rel, test=test), copy)
        except BaseException:
            shutil.rmtree(copy, ignore_errors=True)
            raise

    def run_cortex(self, tree: Path, script_rel: str, args: Sequence[str], timeout_s: float, stdin_text: str = "", *,
                   test: bool) -> SandboxResult:
        sandbox = self._membrane()
        copy = self._placed(tree, test)
        try:
            return sandbox.run_cortex(copy, script_rel, args, timeout_s, stdin_text, test=test)
        finally:
            shutil.rmtree(copy, ignore_errors=True)


SUITE_CORTEX = SuiteCortex(TEST_ROOT / f"suite_cortex_{os.getpid()}")


def worker_starter() -> StartWorker:
    """What starts a cortex worker for a test: LocalWorker, but the real container (SUITE_CORTEX) in a suite copy."""
    return SUITE_CORTEX.start_cortex_worker if in_suite_copy() else LocalWorker


def run_tree_script(tree: Path, script_rel: str, timeout_s: float) -> tuple[int, str, str]:
    """(exit code, stdout, stderr) of one script of a cortex tree, run once: a host `python -I -B`, but the `cortex`
    container (SUITE_CORTEX) in a suite copy."""
    if in_suite_copy():
        result = SUITE_CORTEX.run_cortex(tree, script_rel, [], timeout_s, test=False)
        return result.exit_code, result.stdout, result.stderr
    refuse_on_host(tree)
    done = subprocess.run([sys.executable, "-I", "-B", str(tree / script_rel)], cwd=tree, capture_output=True, text=True, timeout=timeout_s)
    return done.returncode, done.stdout, done.stderr


class LocalWorker:
    """The harness of one tree in a local `python -I` process: the CortexWorker protocol, one line in, one line out.
    It refuses the candidate in a suite copy (refuse_on_host)."""

    def __init__(self, tree: Path, script_rel: str) -> None:
        refuse_on_host(tree)
        self._process = subprocess.Popen([sys.executable, "-I", "-B", str(tree / script_rel)], stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=tree)
        self._lines: queue.Queue[bytes] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        for line in iter(self._process.stdout.readline, b""):  # type: ignore[union-attr]
            self._lines.put(line)
        self._lines.put(b"")

    def ask(self, line: str, timeout_s: float) -> str:
        try:
            self._process.stdin.write(line.encode("utf-8") + b"\n")  # type: ignore[union-attr]
            self._process.stdin.flush()  # type: ignore[union-attr]
            answer = self._lines.get(timeout=timeout_s)
        except (OSError, queue.Empty) as error:
            self.close()
            raise CortexWorkerError(f"the local cortex worker did not answer ({type(error).__name__})") from error
        if not answer:
            self.close()
            raise CortexWorkerError("the local cortex worker ended before it answered")
        return answer.decode("utf-8").rstrip("\r\n")

    def close(self) -> None:
        if self._process.poll() is None:
            self._process.kill()
        self._process.wait(10)
        for stream in (self._process.stdin, self._process.stdout):
            if stream is not None:
                stream.close()


def install_seed_slot(paths: Paths) -> Path:
    """The seed tree plus the harness in the project's seed slot, as setup materializes it."""
    slot = paths.cortex_slots / SEED_SLOT
    shutil.rmtree(slot, ignore_errors=True)
    shutil.copytree(SEED, slot, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(HARNESS, slot / HARNESS_NAME)
    return slot


def seed_cortex(org: object) -> object:
    """org with the seed in its seed slot and workers (worker_starter) to serve it; returns org.

    The harness also goes to the project's core/cortex_harness.py (the shared project copy does not carry it), so a
    reconcile at the runner's first wake materializes every slot with it, as setup does in a deployed body."""
    paths: Paths = org.paths  # type: ignore[attr-defined]
    shutil.copyfile(HARNESS, paths.cortex_harness)
    for slot in paths.cortex_slots.iterdir() if paths.cortex_slots.is_dir() else ():
        if slot.is_dir() and not (slot / HARNESS_NAME).exists():
            shutil.copyfile(HARNESS, slot / HARNESS_NAME)  # its manifest no longer matches: reconcile rebuilds it
    install_seed_slot(paths)
    org.cortex_worker = worker_starter()  # type: ignore[attr-defined]
    return org


class SeedReader:
    """One host over a seed slot for a test module: reading many answers costs one worker."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.host: PolicyHost | None = None

    def get(self) -> PolicyHost:
        if self.host is None:
            self.host = PolicyHost(install_seed_slot(Paths(self.root)), worker_starter())
        return self.host

    def close(self) -> None:
        if self.host is not None:
            self.host.close()
        shutil.rmtree(self.root, ignore_errors=True)


_SHARED = SeedReader(TEST_ROOT / f"seed_host_{os.getpid()}")
atexit.register(_SHARED.close)


def seed_host() -> PolicyHost:
    """One host over the seed for the whole test process (one worker, closed when the process ends)."""
    return _SHARED.get()
