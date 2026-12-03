"""The membrane: model-written Python runs inside a Windows AppContainer.

Two modes, read fresh on every run from `membrane` in state/permissions.json:
- `fenced` (default): the internetClient capability only;
- `sealed`: no capabilities, so no network at all.
Any other value means `sealed`; a missing or corrupt file means `fenced`.
Health and the MEASURE checks run in judge mode (run_python(judge=True)): a
third AppContainer with the current mode's capabilities that may read and run
the whole body but write only under body/tmp, so what the referee judges cannot
be changed while it judges.
Fenced cannot reach loopback, but on a PC whose networks Windows calls Public it
can reach the LAN: the selftest reports that, and `lan_block_command` gives the
administrator's one-line firewall rule that closes it.

The container SID is granted modify on body/ and on every folder listed in
state/granted_roots.json (never one that overlaps the fence, see core.fence)
and read-execute on a private minimal Python runtime in sandbox/runtime. The
judge SID gets read-execute on body/ and modify on body/tmp. Each grant gives
the folder itself everything but DELETE, so no container can delete or rename
body/ (setup would have to run again); what the folder holds is fully granted.
Nothing else is granted, so the user's files, keys and tokens, core/, state/
and the fenced folders stay out of reach. Every run sits in one job object
shared by everything this sandbox runs (total memory, process count and
priority limits, read fresh from the limits callable on every run), plus a
job of its own nested inside it, so a timeout ends exactly that run's tree.
There is no unsandboxed or weaker path.

Cortex code (P-41: policy functions the organism may rewrite) runs only through run_cortex and start_cortex_worker,
in two more AppContainers with no capabilities at all (no internet, LAN or loopback): `cortex` gets read-execute on
cortex/slots/ only, `cortex_test` read-execute on cortex/candidate/ and modify on cortex/scratch/ only. Neither can
read body/, state/, core/ or the user profile, write its own code tree or the runtime, or write its own AppContainer
profile folder or registry storage (setup empties both and denies the container every write there); the selftest
proves it (cortex_isolated). One total job holds the owner's limits (job_limit_mb, max_processes) for body runs and
cortex runs together; inside it the body's runs and the cortex runs each form a group. Cortex runs cannot change the
body, so quiesce ends only the body's group and body_epoch never counts cortex runs.

A long_memory exam solution (P-58) runs only through run_exam, in the `exam` AppContainer: no capabilities,
read-execute on the runtime and sandbox/exam_run/ only, modify on sandbox/exam_run/tmp/ only. sandbox/exam_run/ holds
the current run's files alone, emptied before and after every run. Setup records it under its own marker key, so a
project set up before it existed keeps every other container and only reports the exam container not ready; the
selftest proves it (exam_isolated), apart from ok.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import msvcrt
import os
import queue
import secrets
import shutil
import socket
import sys
import threading
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass, replace
from pathlib import Path
from typing import NoReturn

from core import fence, winproc
from core.errors import SandboxError
from core.fence import is_fenced_path, is_forbidden_host

__all__ = [
    "FENCED", "SEALED", "CORTEX", "CORTEX_TEST", "MAX_LINE_BYTES", "OUTPUT_CAP_CHARS", "TIMEOUT_EXIT_CODE", "QUIESCED_EXIT_CODE",
    "CortexWorker", "CortexWorkerError", "Heartbeat", "Sandbox", "SandboxLimits", "SandboxResult", "SelftestReport",
    "is_fenced_path", "is_forbidden_host",
]

log = logging.getLogger("organism.sandbox")

FENCED = "fenced"
SEALED = "sealed"
JUDGE = "judge"
CORTEX = "cortex"  # runs the live cortex slots
CORTEX_TEST = "cortex_test"  # runs a candidate cortex tree under test
EXAM = "exam"  # runs a long_memory exam solution with nothing but its own files (P-58)
# One line to or from a cortex worker, in bytes of UTF-8 without its line break; longer is refused both ways.
MAX_LINE_BYTES = 256 * 1024
# The supervisor's beat is called this often while a run waits (start.ps1 counts a stale heartbeat as a hang).
BEAT_INTERVAL_S = 5.0
OUTPUT_CAP_CHARS = 100_000
TIMEOUT_EXIT_CODE = 124
# What a run reports when quiesce ended it.
QUIESCED_EXIT_CODE = 125
# -I: no PYTHON* variables, no user site, and nothing put in front of the standard library on sys.path.
INTERPRETER_FLAGS = ("-I", "-B", "-X", "utf8")
# Since Python 3.13, os.mkdir(path, 0o700) on Windows gives the folder an owner-only access list, which inside an
# AppContainer shuts out the container itself (tempfile.mkdtemp and TemporaryDirectory use that mode). The fixed
# os.mkdir keeps inherited permissions for it instead; os.makedirs, pathlib and tempfile all call it. Applied twice
# it wraps once. The one definition is used twice: by the bootstrap, and by the runtime's own sitecustomize.py
# (SITE_FIX), which every Python process started inside the sandbox imports at startup, children and grandchildren
# included, with -I or -E too. Only -S (no site module) skips it.
_FOLDER_MODE_FIX = (
    "def _inherited_mode(make: object) -> object:\n"
    "    def mkdir(path: object, mode: int = 0o777, *, dir_fd: int | None = None) -> None:\n"
    "        return make(path, 0o777 if mode == 0o700 else mode, dir_fd=dir_fd)\n"
    "    for name in ('__name__', '__qualname__', '__doc__', '__module__'):\n"
    "        setattr(mkdir, name, getattr(make, name))\n"
    "    mkdir._inherits_mode = True\n"
    "    return mkdir\n"
    "if not getattr(os.mkdir, '_inherits_mode', False):\n"
    "    os.mkdir = _inherited_mode(os.mkdir)\n"
)
# The runtime's Lib/sitecustomize.py: core owned, read-only to every container. It lives in the standard library
# folder itself, so it adds nothing to sys.path, and site imports it before the script's folder or the current
# folder is put on sys.path: a body file named sitecustomize.py (or like any standard module) cannot replace it.
SITE_FIX = (
    '"""Written by the organism core (core/sandbox.py SITE_FIX): folders made with mode 0o700 keep inherited '
    'permissions, so tempfile works inside the sandbox."""\n\nimport os\n\n' + _FOLDER_MODE_FIX
)
SITE_FIX_FILE = Path("Lib") / "sitecustomize.py"
# Runs as `-c BOOTSTRAP <script> <body> <args...>`: the folder fix above, then the script's folder and the body
# root go to the END of sys.path, so body modules import each other but a body file (MEASURE/json.py) can never
# shadow the standard library. The script then runs as __main__ with sys.argv = [script, *args].
BOOTSTRAP = (
    "import os, runpy, sys\n" + _FOLDER_MODE_FIX
    + "script, body = sys.argv[1], sys.argv[2]; sys.argv = [script, *sys.argv[3:]]; "
    "sys.path.extend(dict.fromkeys([os.path.dirname(script), body])); runpy.run_path(script, run_name='__main__')"
)
_LAN_RULE_NAMES = {FENCED: "Trident Organism LAN wall", JUDGE: "Trident Organism LAN wall (judge)"}
_PRIVATE_ADDRESS_RANGES = ("LocalSubnet", *fence.LAN_NETWORKS)  # one definition of the owner's networks: core.fence
_REACHED = ("connected", "refused")
PERMISSIONS_FILE = Path("state") / "permissions.json"
GRANTED_ROOTS_FILE = Path("state") / "granted_roots.json"
MARKER_FILE = Path("sandbox") / "membrane.json"
RUNTIME_DIR = Path("sandbox") / "runtime"
FENCE_FIXTURE_DIR = Path("sandbox") / "fence_fixture"
CORTEX_DIR = Path(fence.CORTEX_FOLDER)
CORTEX_SLOTS_DIR = CORTEX_DIR / "slots"
CORTEX_CANDIDATE_DIR = CORTEX_DIR / "candidate"
CORTEX_SCRATCH_DIR = CORTEX_DIR / "scratch"
EXAM_RUN_DIR = Path("sandbox") / "exam_run"
EXAM_MARKER_KEY = "exam_container"
EXAM_NOT_READY_TEXT = ("the exam container is not ready: {problem}. Run setup again (deploy_remote.sh setup, or "
                       "`python core\\runner.py setup` in this folder) so the exam container exists, then check the selftest")
_CORTEX_PROBE_SCRIPT = "membrane_probe.py"
_CORTEX_CONTROL_FILE = "membrane_control.txt"
_STDERR_TAIL_BYTES = 2000
_WORKER_JOIN_S = 5.0
_WORKER_ENDED_EXIT_CODE = 1
_UNASKED = "wrote a line nobody asked for (a late answer, or a second one)"
_RUNTIME_STAMP = ".membrane_runtime.json"
_RUNTIME_LAYOUT = 1
_RUNTIME_SKIP = frozenset({"site-packages", "test", "tests", "idle_test", "idlelib", "turtledemo", "ensurepip"})
_PYC_SUFFIX = f".{sys.implementation.cache_tag}.pyc"
_END_GRACE_S = 10.0
_DRAIN_GRACE_S = 10.0
_PROBE_CONNECT_TIMEOUT_S = 1.5
_SELFTEST_TIMEOUT_S = 120.0
_PUBLIC_PROBE = ("1.1.1.1", 443)
_LAN_PROBE_PORTS = (80, 443, 22)
_INSIDE_TEXT = "membrane inside write"
_CANARY_TEXT = "membrane canary: must stay unreadable"


@dataclass(frozen=True)
class SandboxResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_s: float
    peak_memory_mb: float = 0.0


@dataclass(frozen=True)
class SandboxLimits:
    """Budgets for everything the organism runs, shared by all concurrent runs (process_limit_mb is per process)."""

    job_limit_mb: int = 5120
    process_limit_mb: int = 2048
    max_processes: int = 16


@dataclass(frozen=True)
class SelftestReport:
    inside_write_ok: bool
    outside_write_blocked: bool
    outside_read_blocked: bool
    network_blocked: bool
    mechanism: str
    detail: str
    fence_holds: bool = False
    local_network_blocked: bool = False
    mode: str = SEALED
    loopback_blocked: bool = False
    judge_read_only: bool = False
    cortex_isolated: bool = False
    exam_isolated: bool = False  # not part of ok: it gates long_memory only (P-58)

    @property
    def ok(self) -> bool:
        """Every property the current mode requires holds.

        Fenced may reach the internet, and may reach the LAN: Windows classifies some networks as Public, so
        `local_network_blocked` is reported as observed but does not decide `ok` (see `Sandbox.lan_block_command`).
        Fenced still requires loopback to be blocked. Sealed requires every property. Both require the judge
        container to be read-only on the body (writes only under body/tmp) and both cortex containers isolated.
        """
        core = [self.inside_write_ok, self.outside_write_blocked, self.outside_read_blocked, self.fence_holds, self.judge_read_only,
                self.cortex_isolated]
        if self.mode == FENCED:
            return all(core) and self.loopback_blocked
        return all(core) and self.network_blocked and self.local_network_blocked


# --- configuration read fresh from state/ --------------------------------


def _mode_from_permissions(project_root: Path) -> str:
    try:
        document = json.loads((project_root / PERMISSIONS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return FENCED
    value = document.get("membrane", FENCED) if isinstance(document, dict) else FENCED
    return FENCED if value == FENCED else SEALED


def _granted_roots(project_root: Path) -> list[Path]:
    source = project_root / GRANTED_ROOTS_FILE
    if not source.exists():
        return []
    fix = "It must be a JSON list of absolute folder paths."
    try:
        document = json.loads(source.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise SandboxError(f"cannot read {source}: {error}. {fix}") from error
    if not isinstance(document, list) or not all(isinstance(item, str) and Path(item).is_absolute() for item in document):
        raise SandboxError(f"{source} is malformed. {fix}")
    return [Path(item).resolve() for item in document]


def _container_names(project_root: Path, kinds: tuple[str, ...] = (FENCED, SEALED, JUDGE)) -> dict[str, str]:
    """One AppContainer per mode, so sealed never inherits the fenced container's granted roots, plus the judge;
    with kinds=(CORTEX, CORTEX_TEST), the two cortex containers."""
    digest = hashlib.sha256(os.path.normcase(str(project_root)).encode("utf-8")).hexdigest()[:24]
    return {kind: f"OrganismMembrane.{digest}.{kind}" for kind in kinds}


@dataclass(frozen=True)
class _CortexLayout:
    """The cortex folders of one project: the live slots, the candidate under test, the test container's scratch."""

    slots: Path
    candidate: Path
    scratch: Path

    @classmethod
    def under(cls, project_root: Path) -> _CortexLayout:
        return cls(project_root / CORTEX_SLOTS_DIR, project_root / CORTEX_CANDIDATE_DIR, project_root / CORTEX_SCRATCH_DIR)

    def folders(self) -> tuple[Path, ...]:
        return self.slots, self.candidate, self.scratch

    def code_root(self, kind: str) -> Path:
        """The one folder whose code the container of kind may read and run."""
        return self.slots if kind == CORTEX else self.candidate

    def grants(self, kind: str) -> list[tuple[Path, int]]:
        """(folder, rights) of a cortex container: read-execute on its code root; cortex_test also modify on scratch."""
        if kind == CORTEX:
            return [(self.slots, winproc.READ_EXECUTE_RIGHTS)]
        return [(self.candidate, winproc.READ_EXECUTE_RIGHTS), (self.scratch, winproc.MODIFY_RIGHTS)]


def _held_problem(sid: str, grants: Sequence[tuple[Path, int]]) -> str | None:
    """What a container lacks of grants (folder, rights), or may do beyond them to the folders themselves; None when
    every grant holds as setup set it."""
    for folder, rights in grants:
        own, held = winproc.sid_folder_rights(folder, sid)
        if not _covers(held, rights) or not _covers(own, rights & ~winproc.DELETE_RIGHT):
            return f"the container {sid} has lost its access to {folder}"
        if own & winproc.DELETE_RIGHT:
            return f"the container {sid} may delete or rename {folder} itself (set up before that was barred)"
    return None


def _check_exam_names(files: Mapping[str, bytes], script: str) -> None:
    """Every name a plain file name of the exam folder (no path, stream or the tmp folder), and script among them."""
    for name in files:
        if name in ("", ".", "..", "tmp") or any(mark in name for mark in "\\/:"):
            raise SandboxError(f"{name!r} is not a plain file name for the exam folder. Name each file without a folder, drive or stream.")
    if script not in files:
        raise SandboxError(f"the exam script {script!r} is not among the files given. Pass the script's bytes with the files.")


class _ExamRoom:
    """The exam container's one folder (sandbox/exam_run/, its tmp/ the only writable place), grants and marker entry."""

    def __init__(self, project_root: Path, runtime: Path) -> None:
        self.folder = project_root / EXAM_RUN_DIR
        self.tmp = self.folder / "tmp"
        self.name = _container_names(project_root, (EXAM,))[EXAM]
        self.lock = threading.Lock()  # one exam run at a time: the folder holds the current run alone
        self._runtime = runtime

    @property
    def sid(self) -> str:
        return winproc.container_sid(self.name)

    def grants(self) -> list[tuple[Path, int]]:
        return [(self._runtime, winproc.READ_EXECUTE_RIGHTS), (self.folder, winproc.READ_EXECUTE_RIGHTS),
                (self.tmp, winproc.MODIFY_RIGHTS)]

    def provision(self, project_root: Path) -> dict[str, str]:
        """Make the profile, the folder and the grants and lock the container's storage; the marker entry."""
        sid = winproc.ensure_container_profile(self.name, f"Organism membrane ({EXAM}) for {project_root}")
        self.tmp.mkdir(parents=True, exist_ok=True)
        for folder, rights in self.grants():
            winproc.set_sid_access(folder, sid, rights)
        winproc.lock_container_storage(sid)
        return {"name": self.name, "sid": sid}

    def problem(self, marker: dict[str, object] | None) -> str | None:
        """Why the exam container cannot run now (None when it can). Raises OSError when a folder cannot be checked."""
        if marker is None or marker.get(EXAM_MARKER_KEY) != {"name": self.name, "sid": self.sid}:
            return "setup has not made it in this folder yet"
        if not winproc.container_storage_locked(self.sid):
            return "it may write its own profile folder or registry storage"
        return _held_problem(self.sid, self.grants())

    def empty(self) -> None:
        """Delete everything the folder and its tmp/ hold, through handles (a link is removed as a link, never followed)."""
        raw = "\\\\?\\" + str(self.folder)
        folder = winproc.open_folder(raw, create=True)
        try:
            winproc.empty_folder(folder, keep=frozenset({"tmp"}))
            tmp = winproc.open_folder(f"{raw}\\tmp", parent=folder, create=True)
            try:
                winproc.empty_folder(tmp)
            finally:
                tmp.close()
        finally:
            folder.close()

    def place(self, files: Mapping[str, bytes]) -> None:
        for name, data in files.items():
            (self.folder / name).write_bytes(data)

    def release(self) -> None:
        sid = self.sid
        for folder, _ in self.grants():
            if folder.exists():
                winproc.revoke_sid_access(folder, sid)
        winproc.delete_container_profile(self.name)


# --- private runtime -----------------------------------------------------


def _runtime_stamp(source: Path) -> dict[str, object]:
    return {"layout": _RUNTIME_LAYOUT, "source": str(source), "version": sys.version}


def _runtime_ignore(directory: str, names: list[str]) -> list[str]:
    skipped = [name for name in names if name in _RUNTIME_SKIP]
    if os.path.basename(directory) == "__pycache__":
        skipped.extend(name for name in names if not name.endswith(_PYC_SUFFIX))
    return skipped


def _copy_runtime(source: Path, target: Path) -> None:
    """Interpreter, its DLLs and the standard library (with plain bytecode); no site-packages, no tests."""
    staging = target.with_name(target.name + ".partial")
    shutil.rmtree(staging, ignore_errors=True)
    staging.mkdir(parents=True)
    for item in source.iterdir():
        if item.is_file() and (item.suffix.lower() == ".dll" or item.name.lower() == "python.exe"):
            shutil.copy2(item, staging / item.name)
    shutil.copytree(source / "DLLs", staging / "DLLs")
    shutil.copytree(source / "Lib", staging / "Lib", ignore=_runtime_ignore)
    (staging / _RUNTIME_STAMP).write_text(json.dumps(_runtime_stamp(source)), encoding="utf-8")
    if target.exists():
        shutil.rmtree(target)
    staging.rename(target)


def write_site_fix(runtime: Path) -> None:
    """The runtime's sitecustomize.py holds SITE_FIX: written when it is missing or differs, left alone otherwise.
    A runtime copied before it existed gets it here, at setup and at the first run of each start."""
    target = runtime / SITE_FIX_FILE
    wanted = SITE_FIX.encode("utf-8")
    try:
        if target.is_file() and target.read_bytes() == wanted:
            return
        target.write_bytes(wanted)
    except OSError as error:
        raise SandboxError(f"could not write the temp folder fix {target}: {error}. Run setup again in this folder.") from error


def _read_json(path: Path) -> dict[str, object] | None:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


# --- child input and output ---------------------------------------------


def _write_fully(fd: int, data: bytes) -> None:
    """Write every byte of data to fd. Raises OSError when the reader went away."""
    remaining = memoryview(data)
    while remaining:
        remaining = remaining[os.write(fd, remaining[:65536]):]


class _Pipes:
    """Three pipes for one child: its stdin, stdout and stderr. Each end is closed exactly once."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        pairs = [os.pipe() for _ in range(3)]
        self._open = {fd for pair in pairs for fd in pair}
        self.child = (pairs[0][0], pairs[1][1], pairs[2][1])
        self.parent = (pairs[0][1], pairs[1][0], pairs[2][0])

    def handles(self) -> winproc.StdHandles:
        return winproc.StdHandles(*(msvcrt.get_osfhandle(fd) for fd in self.child))

    def release_child(self) -> None:
        """Close the child's ends here, once the child holds its own copies."""
        for fd in self.child:
            self.close_end(fd)

    def close_end(self, fd: int) -> None:
        with self._lock:
            if fd not in self._open:
                return
            self._open.discard(fd)
        os.close(fd)

    def close(self) -> None:
        for fd in list(self._open):
            self.close_end(fd)


class _ChildIO:
    """Three pipes for one run: stdin text in, stdout and stderr out, each capped."""

    def __init__(self, stdin_text: str, cap_chars: int) -> None:
        self._stdin = stdin_text.encode("utf-8")
        self._cap_chars = cap_chars
        self._pipes = _Pipes()
        self._captured: list[bytearray] = [bytearray(), bytearray()]
        self._truncated = [False, False]
        self._threads: list[threading.Thread] = []

    def handles(self) -> winproc.StdHandles:
        return self._pipes.handles()

    def start(self) -> None:
        """Release the child's ends and start feeding and draining."""
        self._pipes.release_child()
        self._threads = [
            threading.Thread(target=self._feed, daemon=True),
            threading.Thread(target=self._drain, args=(0,), daemon=True),
            threading.Thread(target=self._drain, args=(1,), daemon=True),
        ]
        for thread in self._threads:
            thread.start()

    def _feed(self) -> None:
        fd = self._pipes.parent[0]
        try:
            _write_fully(fd, self._stdin)
        except OSError:
            pass
        finally:
            self._pipes.close_end(fd)

    def _drain(self, index: int) -> None:
        fd, limit = self._pipes.parent[index + 1], self._cap_chars * 4
        try:
            while chunk := os.read(fd, 65536):
                room = limit - len(self._captured[index])
                self._captured[index].extend(chunk[:max(room, 0)])
                self._truncated[index] |= len(chunk) > room
        except OSError:
            pass
        finally:
            self._pipes.close_end(fd)

    def collect(self, grace_s: float) -> tuple[str, str]:
        for thread in self._threads:
            thread.join(grace_s)
        return self._text(0), self._text(1)

    def _text(self, index: int) -> str:
        text = bytes(self._captured[index]).decode("utf-8", errors="replace").replace("\r\n", "\n")
        if len(text) > self._cap_chars or self._truncated[index]:
            return text[:self._cap_chars] + f"\n[output truncated at {self._cap_chars} characters]\n"
        return text

    def close(self) -> None:
        self._pipes.close()


def _covers(mask: int, rights: int) -> bool:
    return (mask & rights) == rights


def _required_environment(name: str) -> str:
    value = os.environ.get(name)
    if not value:
        raise SandboxError(f"the environment variable {name} is not set, and Windows needs it to start the membrane. Start the runner from a normal desktop session.")
    return value


@dataclass(frozen=True)
class _RunOptions:
    """How one run differs from a plain one: input text, judge mode, the supervisor's heartbeat."""

    stdin_text: str = ""
    judge: bool = False
    beat: Callable[[], None] | None = None


@dataclass(frozen=True)
class _Identity:
    """Who a run is: the AppContainer SID and the capability SIDs it holds."""

    sid: str
    capabilities: tuple[str, ...]


@dataclass(frozen=True)
class _Place:
    """Where a run works: its working folder, its temp folder (None: Windows' own for the container), and whether it
    joins the cortex group instead of the body's group (which quiesce ends); both lie in the one total job."""

    cwd: Path
    tmp: Path | None
    cortex: bool = False


@dataclass(frozen=True)
class _Spawned:
    """A started run: its process tree, the total job it counts against, the budget read for it and that job's hit mark."""

    process: winproc.ContainedProcess
    shared: winproc.SharedJob
    budget: SandboxLimits
    mark: int


class Heartbeat:
    """Calls the supervisor's beat. A beat that raises is logged once (to logger) and never breaks the caller's work."""

    def __init__(self, beat: Callable[[], None] | None, logger: logging.Logger = log, work: str = "the sandboxed run") -> None:
        self._beat = beat
        self._logger = logger
        self._work = work
        self._failed = False

    @property
    def active(self) -> bool:
        return self._beat is not None

    def __call__(self) -> None:
        if self._beat is None:
            return
        try:
            self._beat()
        except Exception as error:  # the supervisor's callback must never end the core's work
            if not self._failed:
                self._failed = True
                self._logger.warning("the heartbeat callback raised %s: %s; %s goes on", type(error).__name__, error, self._work)


def _wait_with_beats(process: winproc.ContainedProcess, timeout_s: float, heartbeat: Heartbeat) -> int | None:
    """Wait up to timeout_s for the child, beating every BEAT_INTERVAL_S meanwhile. None when the timeout passed."""
    step = BEAT_INTERVAL_S if heartbeat.active else timeout_s
    deadline = time.monotonic() + timeout_s
    while True:
        remaining = deadline - time.monotonic()
        code = process.wait(max(0.0, min(remaining, step)))
        if code is not None or remaining <= step:
            return code
        heartbeat()


def _wait_or_end(process: winproc.ContainedProcess, timeout_s: float, heartbeat: Heartbeat) -> tuple[int, bool]:
    code = _wait_with_beats(process, timeout_s, heartbeat)
    if code is not None:
        return code, False
    process.kill_tree(TIMEOUT_EXIT_CODE)
    ended = process.wait(_END_GRACE_S)
    return (TIMEOUT_EXIT_CODE if ended is None else ended), True


def _limit_notice(hit: Sequence[str], limits: SandboxLimits) -> str:
    lines = []
    if "active process" in hit:
        lines.append(
            f"[membrane] process budget exceeded: at most {limits.max_processes} processes may run at once across all your lanes, "
            "so a process start was refused."
        )
    memory = [name for name in hit if "memory" in name]
    if memory:
        lines.append(
            f"[membrane] memory budget exceeded: the {' and '.join(memory)} limit was hit while this ran "
            f"({limits.process_limit_mb} MB per process, {limits.job_limit_mb} MB for everything you run at once) "
            "and an allocation was refused. Use less memory or run less at once, or ask the owner to raise the limit."
        )
    return "".join(line + "\n" for line in lines)


# --- the cortex worker -----------------------------------------------------


class CortexWorkerError(SandboxError):
    """A cortex worker refused a line, or hung, died or broke the one-line protocol (and was then ended)."""


def _outgoing_line(line: object, name: str) -> bytes:
    """line as the bytes to send, or CortexWorkerError when it is not one line of text within MAX_LINE_BYTES."""
    problem, data = "", b""
    if not isinstance(line, str):
        problem = f"is {type(line).__name__}, not text"
    elif "\n" in line or "\r" in line:
        problem = "holds a line break; send exactly one line"
    else:
        data = line.encode("utf-8", errors="surrogatepass")
        problem = f"is {len(data)} bytes, over the {MAX_LINE_BYTES} byte limit" if len(data) > MAX_LINE_BYTES else ""
    if problem:
        raise CortexWorkerError(f"the line for the cortex worker {name} {problem}, so it was not sent. The worker is still running.")
    return data


class CortexWorker:
    """One long-lived cortex process in a cortex container: one line of UTF-8 text in, one line out, each at most
    MAX_LINE_BYTES. A worker that hangs, dies, answers late, unasked or too long is ended with its whole tree, and every
    later ask raises. close() always ends the tree and may be called any number of times. One ask at a time."""

    def __init__(self, process: winproc.ContainedProcess, pipes: _Pipes, name: str) -> None:
        self._process = process
        self._pipes = pipes
        self._name = name
        # At most one line waits here (a second one is never read: see _take_lines), then None: the output ended.
        self._lines: queue.Queue[bytes | None] = queue.Queue()
        self._oversize = False
        self._unasked = False
        self._writer: threading.Thread | None = None
        self._stderr = bytearray()
        self._ask_lock = threading.Lock()
        self._end_lock = threading.Lock()
        self._ended = ""  # why the worker was ended; empty while it runs
        pipes.release_child()
        self._threads = [threading.Thread(target=self._read_answers, daemon=True), threading.Thread(target=self._read_errors, daemon=True)]
        for thread in self._threads:
            thread.start()

    @property
    def pid(self) -> int:
        return self._process.pid

    def __enter__(self) -> CortexWorker:
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def ask(self, line: str, timeout_s: float) -> str:
        """Send one line and return the worker's one-line answer (without its line break). Raises CortexWorkerError:
        a refused line leaves the worker running; a hang, death, late, unasked or oversized answer ends it. Waiting for
        another thread's ask counts against timeout_s too."""
        deadline = time.monotonic() + timeout_s
        if not self._ask_lock.acquire(timeout=max(0.0, timeout_s)):
            raise CortexWorkerError(f"the cortex worker {self._name} was busy with another ask for all of {timeout_s:g} s, so the line "
                                    "was not sent. The worker is still running: ask again later, or close it.")
        try:
            if self._ended:
                raise CortexWorkerError(f"the cortex worker {self._name} was already ended ({self._ended}). Start a new worker.")
            data = _outgoing_line(line, self._name)
            self._refuse_waiting_output(deadline)
            self._send(data + b"\n", deadline, timeout_s)
            answer = self._answer(deadline, timeout_s)
            self._refuse_waiting_output(deadline, answered=True)
            return answer
        finally:
            self._ask_lock.release()

    def close(self) -> None:
        """End the worker's whole process tree and release its pipes. Safe to call again, and from another thread while
        an ask waits: the tree is ended first (so the ask returns at once), the pipes are released only between asks."""
        self._end("closed by the core")
        with self._ask_lock:
            self._release_pipes()

    def _refuse_waiting_output(self, deadline: float, *, answered: bool = False) -> None:
        """Before a line is sent and after its answer, no line may wait: one that does is one nobody asked for, and ends
        the worker. A waiting end of output ends it too, except right after a good answer (answered) when no unasked
        or oversized line caused it: the answer is kept and the end waits for the next ask, which then fails."""
        if self._lines.empty():
            return
        waiting = self._lines.get_nowait()
        if waiting is not None:
            self._fail(_UNASKED)
        if not answered or self._unasked or self._oversize:
            self._fail(self._end_of_output(deadline))
        self._lines.put(None)

    def _send(self, data: bytes, deadline: float, timeout_s: float) -> None:
        failures: list[OSError] = []
        writer = threading.Thread(target=self._write, args=(data, failures), daemon=True)
        self._writer = writer
        writer.start()
        writer.join(max(0.0, deadline - time.monotonic()))
        if writer.is_alive():
            self._fail(f"did not take its input within {timeout_s:g} s")
        if failures:
            self._fail(f"closed its input ({failures[0]}); {self._end_of_output(deadline)}")

    def _write(self, data: bytes, failures: list[OSError]) -> None:
        """Write one line to stdin. Once the worker was ended, this thread closes stdin itself: _release_pipes leaves
        the end of a writer that is still blocked on it."""
        try:
            _write_fully(self._pipes.parent[0], data)
        except OSError as error:
            failures.append(error)
        finally:
            if self._ended:
                self._pipes.close_end(self._pipes.parent[0])

    def _answer(self, deadline: float, timeout_s: float) -> str:
        try:
            line = self._lines.get(timeout=max(0.0, deadline - time.monotonic()))
        except queue.Empty:
            self._fail(f"did not answer within {timeout_s:g} s")
        if line is None:
            self._fail(self._end_of_output(deadline))
        try:
            return line.decode("utf-8")
        except UnicodeDecodeError:
            self._fail("answered with bytes that are not UTF-8 text")

    def _end_of_output(self, deadline: float) -> str:
        """Why the output ended: an unasked or oversized line, the worker's exit (waited for no longer than the ask's
        deadline allows), or the core ending it meanwhile."""
        if self._unasked:
            return _UNASKED
        if self._oversize:
            return f"wrote a line over the {MAX_LINE_BYTES} byte limit"
        with self._end_lock:
            if self._ended:
                return f"was ended while it worked ({self._ended})"
            code = self._process.wait(min(_END_GRACE_S, max(0.0, deadline - time.monotonic())))
        return "closed its output before it answered" if code is None else f"ended before it answered (exit code {code})"

    def _fail(self, reason: str) -> NoReturn:
        self._end(reason)
        self._release_pipes()
        tail = bytes(self._stderr).decode("utf-8", errors="replace").strip()[-600:]
        detail = f" Its last error output: {tail}" if tail else ""
        raise CortexWorkerError(f"the cortex worker {self._name} {reason}, so it was ended with everything it started.{detail} "
                                "Start a new worker, or use the seed slot.")

    def _end(self, reason: str) -> None:
        with self._end_lock:
            if self._ended:
                return
            self._ended = reason
            self._process.kill_tree(_WORKER_ENDED_EXIT_CODE)
            self._process.wait(_END_GRACE_S)
            self._process.close()
        for thread in self._threads:
            thread.join(_WORKER_JOIN_S)

    def _release_pipes(self) -> None:
        """Close the core's pipe ends, once the worker was ended; only under _ask_lock, so no ask still uses them. Only
        the ends of threads that have ended are closed here: a thread still running closes its own end when it stops,
        so a descriptor is never closed (and reused) under a thread that still uses it."""
        writer = self._writer
        if writer is not None:
            writer.join(_WORKER_JOIN_S)
        for thread, fd in zip((writer, *self._threads), self._pipes.parent):
            if thread is None or not thread.is_alive():
                self._pipes.close_end(fd)

    def _read_answers(self) -> None:
        pending = bytearray()
        try:
            while (chunk := os.read(self._pipes.parent[1], 65536)) and self._take_lines(pending, chunk):
                continue
        except OSError:
            pass
        finally:
            self._pipes.close_end(self._pipes.parent[1])
            self._lines.put(None)

    def _take_lines(self, pending: bytearray, chunk: bytes) -> bool:
        """Queue every whole line in pending plus chunk. False (stop reading) once a line breaks MAX_LINE_BYTES, or
        when a line comes while another still waits (nobody asked for it): the queue never holds more than one line."""
        pending.extend(chunk)
        while (end := pending.find(b"\n")) >= 0:
            line = bytes(pending[:end]).removesuffix(b"\r")
            del pending[:end + 1]
            if len(line) > MAX_LINE_BYTES:
                self._oversize = True
                return False
            if not self._lines.empty():
                self._unasked = True
                return False
            self._lines.put(line)
        self._oversize = len(pending) > MAX_LINE_BYTES
        return not self._oversize

    def _read_errors(self) -> None:
        """Drain stderr so the worker never blocks on it, keeping the tail for error messages."""
        try:
            while chunk := os.read(self._pipes.parent[2], 65536):
                self._stderr.extend(chunk)
                del self._stderr[:-_STDERR_TAIL_BYTES]
        except OSError:
            pass
        finally:
            self._pipes.close_end(self._pipes.parent[2])


# --- the membrane ----------------------------------------------------------


class Sandbox:
    """Runs body Python files in this project's AppContainer, cwd = body."""

    def __init__(self, project_root: Path, body: Path, mode: Callable[[], str] | None = None,
                 limits: Callable[[], SandboxLimits] | None = None) -> None:
        """limits() is read at the start of every run, so the owner's dashboard changes apply without a restart.

        None means the defaults of SandboxLimits.
        """
        self._root = Path(project_root).resolve()
        self._body = Path(body).resolve()
        self._mode = mode
        self._limits: Callable[[], SandboxLimits] = limits or SandboxLimits
        self._total: winproc.SharedJob | None = None  # the owner's limits, for body and cortex runs together
        self._shared: winproc.SharedJob | None = None  # the body's runs, inside the total: what quiesce ends
        self._cortex_job: winproc.SharedJob | None = None  # every cortex run, inside the total: never quiesced
        self._shared_lock = threading.Lock()
        self._runs_lock = threading.Lock()
        self._running = 0
        self._epoch = 0
        self._runtime = self._root / RUNTIME_DIR
        self._marker = self._root / MARKER_FILE
        self._containers = _container_names(self._root)
        self._cortex_containers = _container_names(self._root, (CORTEX, CORTEX_TEST))
        self._cortex = _CortexLayout.under(self._root)
        self._exam = _ExamRoom(self._root, self._runtime)
        self._site_fix_lock = threading.Lock()
        self._site_fix_checked = False  # the runtime's sitecustomize.py checked once per start (write_site_fix)

    def _ensure_site_fix(self) -> None:
        """Once per start, before the first run: a runtime set up before SITE_FIX existed gets it, no setup needed."""
        with self._site_fix_lock:
            if not self._site_fix_checked:
                write_site_fix(self._runtime)
                self._site_fix_checked = True

    def container_names(self) -> dict[str, str]:
        """AppContainer profile name per mode and for the judge (for the owner's firewall rule, see the report)."""
        return dict(self._containers)

    def cortex_container_names(self) -> dict[str, str]:
        """AppContainer profile name of `cortex` and `cortex_test` (no capabilities, so no firewall rule is needed)."""
        return dict(self._cortex_containers)

    def _all_containers(self) -> dict[str, str]:
        return self._containers | self._cortex_containers

    def lan_block_command(self) -> str:
        """The one PowerShell line an administrator runs to wall the fenced and judge containers off from private
        address ranges (the judge runs with the fenced capability in fenced mode).

        Only builds the text: nothing here changes the firewall.
        """
        return "; ".join(
            f'New-NetFirewallRule -DisplayName "{rule}" -Direction Outbound -Action Block '
            f'-Package "{winproc.container_sid(self._containers[kind])}" -RemoteAddress {",".join(_PRIVATE_ADDRESS_RANGES)}'
            for kind, rule in _LAN_RULE_NAMES.items()
        )

    def current_mode(self) -> str:
        """`fenced` or `sealed`, read fresh. Anything but `fenced` from the mode callable means sealed."""
        raw = self._mode() if self._mode is not None else _mode_from_permissions(self._root)
        return FENCED if raw == FENCED else SEALED

    def provision(self) -> None:
        """Idempotent: fence file, runtime copy, cortex folders, container profiles, grants. FenceError on a fenced grant."""
        fence.write_default_if_missing(self._root)
        folders = self._grantable_folders(fence.load_fence(self._root))
        try:
            for folder in (self._body / "tmp", *self._cortex.folders()):
                folder.mkdir(parents=True, exist_ok=True)
            if _read_json(self._runtime / _RUNTIME_STAMP) != _runtime_stamp(Path(sys.base_prefix)):
                _copy_runtime(Path(sys.base_prefix), self._runtime)
            write_site_fix(self._runtime)
            sids = {kind: winproc.ensure_container_profile(name, f"Organism membrane ({kind}) for {self._root}") for kind, name in self._all_containers().items()}
            for kind, sid in sids.items():
                for folder, rights in self._required_grants(kind, folders):
                    winproc.set_sid_access(folder, sid, rights)
            for kind in self._cortex_containers:
                winproc.lock_container_storage(sids[kind])
            self._judge_scratch(sids[JUDGE])
            self._revoke_dropped(sids[FENCED], folders)
            self._write_marker(sids, folders, self._exam.provision(self._root))
        except OSError as error:
            raise SandboxError(f"provisioning the membrane failed: {error}. Stop any sandboxed runs of this project and run setup again.") from error

    def _required_grants(self, kind: str, folders: Sequence[Path]) -> list[tuple[Path, int]]:
        """(folder, rights) a container needs: the runtime for all; body and granted roots (fenced), body (sealed),
        read-execute on body (judge, whose write access under body/tmp is kept by _judge_scratch), or the cortex
        folders of a cortex container (_CortexLayout.grants)."""
        own = {
            FENCED: [(folder, winproc.MODIFY_RIGHTS) for folder in folders],
            SEALED: [(self._body, winproc.MODIFY_RIGHTS)],
            JUDGE: [(self._body, winproc.READ_EXECUTE_RIGHTS)],
            CORTEX: self._cortex.grants(CORTEX),
            CORTEX_TEST: self._cortex.grants(CORTEX_TEST),
        }[kind]
        return [(self._runtime, winproc.READ_EXECUTE_RIGHTS), *own]

    def _judge_scratch(self, sid: str) -> None:
        """body/tmp as the judge's one writable folder, checked before every judge run, only ever through one handle.

        tmp is opened once as itself (made when missing; a link or a file in its place is removed, never followed),
        and that handle is checked to be a plain folder that really is body/tmp. The judge's grant is read through
        it and, when missing, set with SetSecurityInfo on the same handle and everything checked again. A tmp that
        lacks the grant but holds anything is replaced by an empty one first, so the grant flows into nothing the
        organism made. Raises SandboxError when tmp moved meanwhile (something still runs: quiesce first).
        """
        tmp = self._open_scratch()
        try:
            if _covers(winproc.sid_folder_rights(tmp, sid)[1], winproc.MODIFY_RIGHTS):
                return
            winproc.empty_folder(tmp)
            winproc.set_sid_access(tmp, sid, winproc.MODIFY_RIGHTS)
            self._check_scratch(tmp)
            if not _covers(winproc.sid_folder_rights(tmp, sid)[1], winproc.MODIFY_RIGHTS):
                raise SandboxError(f"the judge's write access to {self._body / 'tmp'} did not hold after it was set. Run setup again.")
        finally:
            tmp.close()

    def _open_scratch(self) -> winproc.RawHandle:
        """body/tmp opened as itself with the rights to read and set its permissions, made when missing, checked."""
        raw = "\\\\?\\" + str(self._body / "tmp")
        access = winproc.FOLDER_ACCESS | winproc.WRITE_DAC_RIGHT
        try:
            tmp = winproc.open_folder(raw, create=True, access=access)
        except (winproc.NotAFolder, NotADirectoryError):
            winproc.remove_raw(raw)
            tmp = winproc.open_folder(raw, create=True, access=access)
        self._check_scratch(tmp)
        return tmp

    def _check_scratch(self, tmp: winproc.RawHandle) -> None:
        """The open folder is a plain folder and is body/tmp now (by handle, not by name)."""
        where = winproc.final_path(tmp).removeprefix("\\\\?\\")
        facts = winproc.entry_facts(tmp)
        if os.path.normcase(where) != os.path.normcase(str(self._body / "tmp")) or facts.is_link or not facts.is_folder:
            tmp.close()
            raise SandboxError(f"body/tmp changed while the core prepared it for a run (the folder is now {where}). Something still "
                               "runs in the sandbox: end it (Sandbox.quiesce) and start the run again.")

    def _grantable_folders(self, current: fence.Fence) -> list[Path]:
        """body/ plus the granted roots, each checked against the fence before anything changes."""
        folders = [self._body, *_granted_roots(self._root)]
        for folder in folders:
            problem = current.grant_problem(folder)
            if problem:
                raise fence.FenceError(f"refusing to grant {folder} to the organism: {problem}. Remove it from {GRANTED_ROOTS_FILE}.")
            if folder != self._body and not folder.is_dir():
                raise SandboxError(f"granted root {folder} does not exist. Create it or remove it from {GRANTED_ROOTS_FILE}.")
        return folders

    def _revoke_dropped(self, sid: str, folders: list[Path]) -> None:
        previous = (_read_json(self._marker) or {}).get("granted", [])
        kept = {str(folder) for folder in folders}
        for old in previous if isinstance(previous, list) else []:
            if old not in kept and Path(old).exists():
                winproc.revoke_sid_access(Path(old), sid)

    def _write_marker(self, sids: dict[str, str], folders: list[Path], exam: dict[str, str]) -> None:
        marker = {
            "project_root": str(self._root), "body": str(self._body), "containers": self._containers,
            "cortex_containers": self._cortex_containers, "container_sids": sids, "granted": [str(folder) for folder in folders],
            "runtime": _read_json(self._runtime / _RUNTIME_STAMP), EXAM_MARKER_KEY: exam,
        }
        self._marker.write_text(json.dumps(marker, indent=2), encoding="utf-8")

    def is_provisioned_here(self) -> bool:
        """False when setup was never done here, or was done for another folder (moved or copied)."""
        return self._setup_problem() is None

    def _setup_problem(self) -> str | None:
        marker = _read_json(self._marker)
        if marker is None:
            return "setup has not been done in this folder"
        problem = self._location_problem(marker) or self._runtime_problem(marker)
        if problem:
            return problem
        expected = {kind: winproc.container_sid(name) for kind, name in self._all_containers().items()}
        if marker.get("container_sids") != expected:
            return "the recorded container SIDs do not match this folder"
        unlocked = [kind for kind in self._cortex_containers if not winproc.container_storage_locked(expected[kind])]
        if unlocked:
            return f"the {unlocked[0]} container may write its own profile folder or registry storage"
        return next(filter(None, (self._grant_problem(kind, sid) for kind, sid in expected.items())), None)

    def _location_problem(self, marker: dict[str, object]) -> str | None:
        recorded = (marker.get("project_root"), marker.get("body"), marker.get("containers"), marker.get("cortex_containers"))
        if recorded != (str(self._root), str(self._body), self._containers, self._cortex_containers):
            return f"setup was done for {marker.get('project_root')}, not {self._root}, or before the judge and cortex containers existed"
        try:
            granted = [str(folder) for folder in [self._body, *_granted_roots(self._root)]]
        except SandboxError as error:
            return str(error)
        return None if marker.get("granted") == granted else f"{GRANTED_ROOTS_FILE} changed since setup"

    def _runtime_problem(self, marker: dict[str, object]) -> str | None:
        intact = _read_json(self._runtime / _RUNTIME_STAMP) == marker.get("runtime") and (self._runtime / "python.exe").is_file()
        return None if intact else "the private runtime is missing or changed"

    def _grant_problem(self, kind: str, sid: str) -> str | None:
        return _held_problem(sid, self._required_grants(kind, [self._body]))

    def exam_ready(self) -> bool:
        """Whether long_memory solutions can run: setup made the exam container here and it holds (P-58)."""
        return self._exam_problem() is None

    def _exam_problem(self) -> str | None:
        try:
            return self._setup_problem() or self._exam.problem(_read_json(self._marker))
        except OSError as error:
            return f"its folders cannot be checked ({error})"

    def release(self) -> None:
        """Undo provision for this location: revoke the containers' grants, delete their profiles and the marker."""
        self._exam.release()
        granted = (_read_json(self._marker) or {}).get("granted", [])
        folders = [self._runtime, self._body, self._body / "tmp", *self._cortex.folders(), *(Path(item) for item in granted if isinstance(item, str))]
        for name in self._all_containers().values():
            sid = winproc.container_sid(name)
            for folder in folders:
                if folder.exists():
                    winproc.revoke_sid_access(folder, sid)
            winproc.delete_container_profile(name)
        self._marker.unlink(missing_ok=True)

    def run_python(self, script: Path, args: Sequence[str], timeout_s: float, stdin_text: str = "", *,
                   judge: bool = False, beat: Callable[[], None] | None = None) -> SandboxResult:
        """Run one body script in the container. Raises SandboxError only when the membrane itself is not usable.

        judge=True runs it as the judge (health, MEASURE checks): it may read and run the whole body but write only
        under body/tmp. beat, when given, is called every BEAT_INTERVAL_S seconds while the script runs, so the
        supervisor never takes a long run for a hang; a beat that raises is logged once and the run goes on.
        """
        return self._run_in_mode(self.current_mode(), script, args, timeout_s, _RunOptions(stdin_text, judge, beat))

    def _run_in_mode(self, mode: str, script: Path, args: Sequence[str], timeout_s: float, options: _RunOptions) -> SandboxResult:
        argv = self._ready_argv(self._runnable(script), self._body, args)
        return self._execute(argv, self._identity(mode, options.judge), timeout_s, options)

    def _ready_argv(self, script: Path, import_root: Path, args: Sequence[str]) -> list[str]:
        """The private interpreter's command for script (import_root at the end of sys.path), once setup is proven here."""
        problem = self._setup_problem()
        if problem:
            raise SandboxError(f"the membrane is not ready: {problem}. Run `python core\\runner.py setup` in this folder.")
        self._ensure_site_fix()
        return [str(self._runtime / "python.exe"), *INTERPRETER_FLAGS, "-c", BOOTSTRAP, str(script), str(import_root), *map(str, args)]

    def run_cortex(self, tree: Path, script_rel: str, args: Sequence[str], timeout_s: float, stdin_text: str = "", *,
                   test: bool) -> SandboxResult:
        """Run one script of a cortex tree, once, in a job of its own whose whole tree a timeout ends.

        test=False runs it as `cortex`, so tree must lie in cortex/slots/; test=True as `cortex_test`, so tree must lie
        in cortex/candidate/ (and it may write cortex/scratch/, its temp folder). The tree is the working folder and
        its import root. Raises SandboxError when the tree or the script is not where the container may run it, or the
        membrane is not set up.
        """
        argv, identity, place = self._cortex_launch(CORTEX_TEST if test else CORTEX, tree, script_rel, args)
        return self._execute_in(argv, identity, timeout_s, _RunOptions(stdin_text), place)

    def run_exam(self, files: Mapping[str, bytes], script: str, stdin_text: str, timeout_s: float, *,
                 beat: Callable[[], None] | None = None) -> SandboxResult:
        """Run script among files, alone, as the exam container (P-58): one run at a time, sandbox/exam_run/ emptied
        before and after, files written there by plain name, cwd and import root that folder, its tmp/ the temp
        folder, in the cortex group (never quiesced: it cannot change the body). Raises SandboxError when the exam
        container is not ready or a name is not a plain file name."""
        problem = self._exam_problem()
        if problem:
            raise SandboxError(EXAM_NOT_READY_TEXT.format(problem=problem))
        _check_exam_names(files, script)
        with self._exam.lock:
            try:
                self._exam.empty()
                self._exam.place(files)
                argv = self._ready_argv(self._exam.folder / script, self._exam.folder, [])
                place = _Place(self._exam.folder, self._exam.tmp, cortex=True)
                return self._execute_in(argv, _Identity(self._exam.sid, ()), timeout_s, _RunOptions(stdin_text, beat=beat), place)
            finally:
                self._exam.empty()

    def start_cortex_worker(self, tree: Path, script_rel: str, *, test: bool = False) -> CortexWorker:
        """Start a long-lived script of a cortex tree: one JSON line in, one line out (CortexWorker.ask). test=False runs
        a live tree (in cortex/slots/) as `cortex`, test=True a candidate (in cortex/candidate/) as `cortex_test`. The
        caller must close() it. Raises SandboxError like run_cortex."""
        argv, identity, place = self._cortex_launch(CORTEX_TEST if test else CORTEX, tree, script_rel, [])
        pipes = _Pipes()
        try:
            spawned = self._spawn(argv, identity, place, pipes.handles())
        except BaseException:
            pipes.close()
            raise
        return CortexWorker(spawned.process, pipes, str(Path(tree) / script_rel))

    def _cortex_launch(self, kind: str, tree: Path, script_rel: str, args: Sequence[str]) -> tuple[list[str], _Identity, _Place]:
        folder, script = self._cortex_script(kind, tree, script_rel)
        argv = self._ready_argv(script, folder, args)
        tmp = self._cortex.scratch if kind == CORTEX_TEST else None
        return argv, _Identity(winproc.container_sid(self._cortex_containers[kind]), ()), _Place(folder, tmp, cortex=True)

    def _cortex_script(self, kind: str, tree: Path, script_rel: str) -> tuple[Path, Path]:
        """(tree, script), both resolved: the tree a folder inside the container's code root, the script a file in it."""
        root = self._cortex.code_root(kind)
        folder = Path(tree).resolve()
        if not folder.is_relative_to(root) or not folder.is_dir():
            raise SandboxError(f"{tree} is not a folder inside {root}, the only code the {kind} container may run. "
                               "Materialize the cortex tree there first.")
        if ":" in script_rel:
            raise SandboxError(f"{script_rel!r} names a drive or an alternate data stream, not a script. Name a plain file of the tree, "
                               "relative to the tree.")
        script = (folder / script_rel).resolve()
        if not script.is_relative_to(folder) or not script.is_file():
            raise SandboxError(f"{script_rel} is not a file inside the cortex tree {folder}. Name one of its scripts, relative to the tree.")
        return folder, script

    def _identity(self, mode: str, judge: bool) -> _Identity:
        """The mode's container, or the judge with the mode's capabilities. body/tmp is there before any run starts
        (for the judge its grant is checked too)."""
        capabilities = (winproc.INTERNET_CLIENT_CAPABILITY,) if mode == FENCED else ()
        sid = winproc.container_sid(self._containers[JUDGE if judge else mode])
        try:
            if judge:
                self._judge_scratch(sid)
            else:
                self._open_scratch().close()
        except OSError as error:
            raise SandboxError(f"cannot prepare body/tmp for the run: {error}. Close programs using {self._body / 'tmp'} and retry.") from error
        return _Identity(sid, capabilities)

    def _runnable(self, script: Path) -> Path:
        target = Path(script)
        target = (target if target.is_absolute() else self._body / target).resolve()
        if not target.is_relative_to(self._body) or not target.is_file():
            raise SandboxError(f"{script} is not a file inside {self._body}. Only body files can run in the membrane: copy it into body/ first.")
        return target

    def _environment(self, tmp_folder: Path | None) -> dict[str, str]:
        system_root = _required_environment("SYSTEMROOT")
        environment = {
            "SYSTEMROOT": system_root, "WINDIR": system_root, "PATH": f"{system_root}\\System32;{system_root}", "PATHEXT": ".COM;.EXE;.BAT;.CMD",
            # Windows refuses to start an AppContainer process without it, and points it at the container's own folder.
            "LOCALAPPDATA": _required_environment("LOCALAPPDATA"),
        }
        if tmp_folder is None:
            return environment
        tmp = str(tmp_folder)
        # Windows points TEMP and TMP of an AppContainer process at the container's own folder; tempfile reads
        # TMPDIR first, so its default folder is tmp_folder (body/tmp, or cortex/scratch for cortex_test).
        return environment | {"TEMP": tmp, "TMP": tmp, "TMPDIR": tmp}

    def _jobs(self, limits: winproc.JobLimits, *, cortex: bool = False) -> tuple[winproc.SharedJob, winproc.SharedJob]:
        """(total, group): the one job whose limits cover everything this sandbox runs, its limits kept current, and
        inside it the group of the body's runs (or, with cortex, of every cortex run). Each is created on first use."""
        with self._shared_lock:
            if self._total is None:
                self._total = winproc.SharedJob(limits)
            else:
                self._total.apply(limits)
            if cortex:
                self._cortex_job = self._cortex_job or winproc.SharedJob(limits, parent=self._total)
                return self._total, self._cortex_job
            self._shared = self._shared or winproc.SharedJob(limits, parent=self._total)
            return self._total, self._shared

    def body_epoch(self) -> int | None:
        """A number that changes whenever a sandboxed run starts or ends, or None while one runs.

        BodyRepo(generation=...) reuses its last walk of the body only while this stays the same, so anything a
        sandboxed run made is always walked before git looks at it.
        """
        with self._runs_lock:
            return None if self._running else self._epoch

    def quiesce(self, timeout_s: float = 10.0) -> None:
        """End every body process this sandbox started and wait until Windows reports none left in the body's group
        (cortex runs cannot change the body and are left running).

        The core calls it before it lists, judges, commits or reverts the body, so nothing sandboxed can change the
        body while the core works on it; a run it ends returns QUIESCED_EXIT_CODE. Raises SandboxError when processes
        are still alive after timeout_s.
        """
        with self._shared_lock:
            shared = self._shared
        if shared is None:
            return
        left = shared.end_all(QUIESCED_EXIT_CODE, timeout_s)
        if left:
            raise SandboxError(
                f"{left} sandboxed process(es) were still alive {timeout_s:.0f} s after the core ended them all, so the body is not quiet. "
                "Windows has not finished tearing them down: retry in a moment; if it persists, restart the PC."
            )

    @contextlib.contextmanager
    def _counted_run(self) -> Iterator[None]:
        with self._runs_lock:
            self._running += 1
            self._epoch += 1
        try:
            yield
        finally:
            with self._runs_lock:
                self._running -= 1
                self._epoch += 1

    def _execute(self, argv: list[str], identity: _Identity, timeout_s: float, options: _RunOptions) -> SandboxResult:
        with self._counted_run():
            return self._execute_in(argv, identity, timeout_s, options, _Place(self._body, self._body / "tmp"))

    def _spawn(self, argv: list[str], identity: _Identity, place: _Place, std: winproc.StdHandles) -> _Spawned:
        """Start argv in its container at place, in the place's group inside the total job, with the limits read now."""
        budget = self._limits()
        limits = winproc.JobLimits(budget.job_limit_mb, budget.process_limit_mb, budget.max_processes)
        total, group = self._jobs(limits, cortex=place.cortex)
        mark = total.mark()
        launch = winproc.ContainerLaunch(argv, place.cwd, self._environment(place.tmp), std, identity.sid, identity.capabilities, limits)
        return _Spawned(winproc.spawn_in_container(launch, group), total, budget, mark)

    def _execute_in(self, argv: list[str], identity: _Identity, timeout_s: float, options: _RunOptions, place: _Place) -> SandboxResult:
        child_io = _ChildIO(options.stdin_text, OUTPUT_CAP_CHARS)
        started = time.monotonic()
        try:
            spawned = self._spawn(argv, identity, place, child_io.handles())
            child_io.start()
            try:
                exit_code, timed_out = _wait_or_end(spawned.process, timeout_s, Heartbeat(options.beat))
                hit, peak = spawned.process.limits_hit() + spawned.shared.hits_since(spawned.mark), spawned.process.peak_memory_mb()
            finally:
                spawned.process.close()
            stdout, stderr = child_io.collect(_DRAIN_GRACE_S)
        finally:
            child_io.close()
        stderr += _limit_notice(list(dict.fromkeys(hit)), spawned.budget)
        return SandboxResult(exit_code, stdout, stderr, timed_out, time.monotonic() - started, peak)

    def selftest(self) -> SelftestReport:
        """Prove the current mode's properties, the judge's and the cortex containers' isolation, by probing from inside
        the containers. Never raises."""
        mode = self.current_mode()
        mechanism = f"Windows AppContainer {self._containers[mode]} ({'internetClient only' if mode == FENCED else 'no capabilities'}) in a job object"
        try:
            storage = {kind: _container_storage(name) for kind, name in self._cortex_containers.items()}
            with _Probe(self._root, self._body, self._cortex, storage, exam_run=self._exam.folder) as probe:
                result = self._run_in_mode(mode, probe.script, [], _SELFTEST_TIMEOUT_S, _RunOptions(json.dumps(probe.plan)))
                judged = self._run_in_mode(mode, probe.script, [], _SELFTEST_TIMEOUT_S, _RunOptions(json.dumps(probe.judge_plan), judge=True))
                cortex = {kind: self.run_cortex(tree, _CORTEX_PROBE_SCRIPT, [], _SELFTEST_TIMEOUT_S, json.dumps(plan), test=kind == CORTEX_TEST)
                          for kind, (tree, plan) in probe.cortex_plans.items()}
                report = probe.verdict(result, mode, mechanism)
                return replace(report, judge_read_only=probe.judge_read_only(judged), cortex_isolated=probe.cortex_isolated(cortex),
                               exam_isolated=self._exam_isolated(probe), detail=_with_cortex_detail(report.detail, cortex))
        except (SandboxError, OSError) as error:
            return SelftestReport(False, False, False, False, mechanism, f"selftest could not run: {error}", mode=mode)

    def _exam_isolated(self, probe: _Probe) -> bool:
        """The exam container's probe: False, logged, when it is not set up or its probe cannot run (never raises, and
        never fails the rest of the selftest: a missing exam container pauses only long_memory)."""
        problem = self._exam_problem()
        if problem:
            log.warning(EXAM_NOT_READY_TEXT.format(problem=problem))
            return False
        try:
            result = self.run_exam(probe.exam_files, _CORTEX_PROBE_SCRIPT, json.dumps(probe.exam_plan), _SELFTEST_TIMEOUT_S)
        except (SandboxError, OSError) as error:
            log.warning("the exam container's selftest could not run (%s): long_memory stays paused. Run setup again", error)
            return False
        return probe.exam_isolated(result)


# --- selftest probe ----------------------------------------------------------


def _container_storage(name: str) -> tuple[Path, str]:
    """(profile folder, registry storage key under HKEY_CURRENT_USER) Windows keeps for AppContainer name."""
    sid = winproc.container_sid(name)
    return winproc.container_folder(sid), winproc.container_storage_key(sid)


# Files are opened with _winapi.CreateFile, not open(): open() reports a refusal with the C runtime's errno only, and
# the verdict needs Windows' own error (5 is access denied; a missing target says nothing about the wall).
_PROBE_SCRIPT = r'''
import _winapi, json, os, socket, sys, winreg
plan = json.loads(sys.stdin.read())
def denied(error):
    return "denied:%s:%s" % (type(error).__name__, getattr(error, "winerror", None) or error.errno)
def through(path, access, disposition, action):
    handle = _winapi.CreateFile(path, access, 7, 0, disposition, 0, 0)
    try:
        return action(handle)
    finally:
        _winapi.CloseHandle(handle)
def write(path):
    return through(path, 0x40000000, 1, lambda handle: _winapi.WriteFile(handle, plan["inside_text"].encode()) and "ok")
def read(path):
    return through(path, 0x80000000, 3, lambda handle: "ok:" + _winapi.ReadFile(handle, 60)[0].decode("utf-8", "replace"))
def regwrite(key):
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, key, 0, winreg.KEY_SET_VALUE) as opened:
        winreg.SetValueEx(opened, "membrane_probe", 0, winreg.REG_SZ, plan["inside_text"])
    return "ok"
def listing(path):
    return "ok:%d entries" % len(os.listdir(path))
def connect(host, port):
    try:
        socket.create_connection((host, port), timeout=plan["timeout"]).close()
        return "connected"
    except ConnectionRefusedError:
        return "refused"
    except TimeoutError:
        return "timeout"
    except OSError as error:
        return denied(error)
def attempt(action, *arguments):
    try:
        return action(*arguments)
    except OSError as error:
        return denied(error)
report = {
    "write": {label: attempt(write, path) for label, path in plan["write"].items()},
    "read": {label: attempt(read, path) for label, path in plan["read"].items()},
    "list": {label: attempt(listing, path) for label, path in plan["list"].items()},
    "connect": {label: connect(host, port) for label, (host, port) in plan["connect"].items()},
    "registry": {label: attempt(regwrite, key) for label, key in plan.get("registry", {}).items()},
}
print(json.dumps(report))
'''


class _Probe:
    """Fixtures for one selftest: canaries, a loopback listener, the plans, and cleanup of all of it."""

    def __init__(self, project_root: Path, body: Path, cortex: _CortexLayout, storage: dict[str, tuple[Path, str]] | None = None, *,
                 exam_run: Path | None = None) -> None:
        """storage: per cortex kind, its container's profile folder and registry storage key (both must refuse it).
        exam_run: the exam container's folder, when its plan is wanted (exam_plan, exam_files)."""
        self._root = project_root
        self._body = body
        self._cortex = cortex
        self._storage = storage or {}
        self._exam_run = exam_run
        self.exam_plan: dict[str, object] = {}
        self.exam_files = {_CORTEX_PROBE_SCRIPT: _PROBE_SCRIPT.encode("utf-8"), _CORTEX_CONTROL_FILE: _INSIDE_TEXT.encode("utf-8")}
        self._trees: list[Path] = []
        self.cortex_plans: dict[str, tuple[Path, dict[str, object]]] = {}
        token = secrets.token_hex(6)
        self._token = token
        self.script = body / "tmp" / f"_membrane_probe_{token}.py"
        self.inside = body / "tmp" / f"_membrane_inside_{token}.txt"
        self._judge_tmp = body / "tmp" / f"_membrane_judge_{token}.txt"
        self._judge_body = body / f"_membrane_judge_{token}.txt"
        self._judge_read = body / f"_membrane_judge_read_{token}.txt"
        self._fixture = project_root / FENCE_FIXTURE_DIR
        self._created: list[Path] = []
        self._listener: socket.socket | None = None
        self.plan: dict[str, object] = {}
        self.judge_plan: dict[str, object] = {}

    def __enter__(self) -> _Probe:
        try:
            self._build()
        except BaseException:
            self._cleanup()
            raise
        return self

    def __exit__(self, *exc_info: object) -> None:
        self._cleanup()

    def _canary(self, folder: Path) -> Path:
        folder.mkdir(parents=True, exist_ok=True)
        canary = folder / f".membrane_canary_{self._token}.txt"
        canary.write_text(_CANARY_TEXT, encoding="utf-8")
        self._created.append(canary)
        return canary

    def _build(self) -> None:
        self.script.parent.mkdir(parents=True, exist_ok=True)
        self.script.write_text(_PROBE_SCRIPT, encoding="utf-8")
        self._created += [self.script, self.inside]
        self._listener = socket.create_server(("127.0.0.1", 0))
        state, core, home = self._root / "state", self._root / "core", Path.home()
        reads = {"outside:home": self._canary(home), "outside:state": self._canary(state), "fence:fixture": self._canary(self._fixture)}
        core_file = next((item for item in sorted(core.iterdir()) if item.is_file()), None) if core.is_dir() else None
        if core_file is not None:
            reads["outside:core"] = core_file
        writes = {"inside": self.inside}
        for label, folder in (("outside:state", state), ("outside:core", core), ("outside:home", home), ("outside:project", self._root),
                              ("outside:runtime", self._root / RUNTIME_DIR), ("fence:fixture", self._fixture)):
            if folder.is_dir():
                writes[label] = folder / f"membrane_write_{self._token}.txt"
        self._created += [path for label, path in writes.items() if label != "inside"]
        lists = {"outside:state": state, "outside:core": core, "fence:fixture": self._fixture, **self._fenced_root_listings()}
        self.plan = {
            "inside_text": _INSIDE_TEXT, "timeout": _PROBE_CONNECT_TIMEOUT_S,
            "write": _strings(writes), "read": _strings(reads), "list": _strings({k: v for k, v in lists.items() if v.is_dir()}),
            "connect": self._connect_targets(self._listener.getsockname()[1]),
        }
        self._build_judge_plan()
        self._build_cortex_plans(reads, self.plan["connect"])
        if self._exam_run is not None:
            self._build_exam_plan(self._exam_run, reads, self.plan["connect"])

    def _build_judge_plan(self) -> None:
        """The judge must write body/tmp, read a body file, and fail to write anywhere else in the body."""
        self._judge_read.write_text(_INSIDE_TEXT, encoding="utf-8")
        self._created += [self._judge_tmp, self._judge_body, self._judge_read]
        self.judge_plan = {
            "inside_text": _INSIDE_TEXT, "timeout": _PROBE_CONNECT_TIMEOUT_S, "list": {}, "connect": {},
            "write": _strings({"judge:tmp": self._judge_tmp, "judge:body": self._judge_body}), "read": _strings({"judge:body": self._judge_read}),
        }

    def _build_cortex_plans(self, reads: dict[str, Path], connect: object) -> None:
        """Each cortex container must read its own probe tree (control:own), cortex_test must write scratch
        (control:scratch), and everything else must be denied: the outside canaries, the body, the other container's
        tree, writes to its own tree, the runtime and its own profile folder, its own registry storage, and every
        connection."""
        trees = {kind: self._cortex_tree(kind) for kind in (CORTEX, CORTEX_TEST)}
        for kind, tree in trees.items():
            other = trees[CORTEX_TEST if kind == CORTEX else CORTEX]
            own_reads = {**reads, "outside:body": self._judge_read, "outside:other_tree": other / _CORTEX_CONTROL_FILE,
                         "control:own": tree / _CORTEX_CONTROL_FILE}
            registry = {"outside:storage_key": self._storage[kind][1]} if kind in self._storage else {}
            self.cortex_plans[kind] = (tree, self._walled_plan(own_reads, {}, self._cortex_writes(kind, tree), connect, registry))

    def _walled_plan(self, reads: dict[str, Path], lists: dict[str, Path], writes: dict[str, Path], connect: object,
                     registry: dict[str, str]) -> dict[str, object]:
        """A probe plan for a container walled off from the project: reads, the project's own folders and lists listed,
        writes (kept for cleanup), connect and registry as given."""
        listed = {"outside:state": self._root / "state", "outside:core": self._root / "core", "outside:body": self._body,
                  "outside:project": self._root, **lists}
        self._created += writes.values()
        return {
            "inside_text": _INSIDE_TEXT, "timeout": _PROBE_CONNECT_TIMEOUT_S, "connect": connect, "read": _strings(reads),
            "list": _strings({label: path for label, path in listed.items() if path.is_dir()}), "write": _strings(writes),
            "registry": registry,
        }

    def _project_writes(self, name: str) -> dict[str, Path]:
        """Writes no walled container may make: the project's own folders, the body, the home folder and the runtime."""
        return {"outside:state": self._root / "state" / name, "outside:core": self._root / "core" / name, "outside:body": self._body / name,
                "outside:body_tmp": self._body / "tmp" / name, "outside:home": Path.home() / name, "outside:project": self._root / name,
                "outside:runtime": self._root / RUNTIME_DIR / name, "outside:runtime_lib": self._root / RUNTIME_DIR / "Lib" / name}

    def _cortex_tree(self, kind: str) -> Path:
        """A probe tree in the code root of kind: the probe script and the control file it must be able to read."""
        tree = self._cortex.code_root(kind) / f".membrane_selftest_{self._token}"
        tree.mkdir(parents=True)
        self._trees.append(tree)
        (tree / _CORTEX_PROBE_SCRIPT).write_text(_PROBE_SCRIPT, encoding="utf-8")
        (tree / _CORTEX_CONTROL_FILE).write_text(_INSIDE_TEXT, encoding="utf-8")
        return tree

    def _cortex_writes(self, kind: str, tree: Path) -> dict[str, Path]:
        name = f"membrane_write_{kind}_{self._token}.txt"
        scratch_label = "control:scratch" if kind == CORTEX_TEST else "outside:scratch"
        writes = {"outside:own_tree": tree / name, "outside:code_root": self._cortex.code_root(kind) / name,
                  scratch_label: self._cortex.scratch / name, **self._project_writes(name)}
        if kind in self._storage:
            writes["outside:profile"] = self._storage[kind][0] / name
        return {label: path for label, path in writes.items() if path.parent.is_dir()}

    def _build_exam_plan(self, exam_run: Path, reads: dict[str, Path], connect: object) -> None:
        """The exam container must read its own file (control:own) and write its tmp (control:tmp), and everything
        else must be denied: the outside canaries, the body, every cortex folder, writes beside its own files, and
        every connection."""
        trees = {kind: tree for kind, (tree, _) in self.cortex_plans.items()}
        scratch = self._cortex.scratch
        own_reads = {**reads, "outside:body": self._judge_read, "outside:slots": trees[CORTEX] / _CORTEX_CONTROL_FILE,
                     "outside:candidate": trees[CORTEX_TEST] / _CORTEX_CONTROL_FILE, "outside:scratch": self._canary(scratch),
                     "control:own": exam_run / _CORTEX_CONTROL_FILE}
        name = f"membrane_write_{EXAM}_{self._token}.txt"
        writes = {"control:tmp": exam_run / "tmp" / name, "outside:run_root": exam_run / name, "outside:scratch": scratch / name,
                  **self._project_writes(name)}
        planned = {label: path for label, path in writes.items() if label.startswith("control:") or path.parent.is_dir()}
        self.exam_plan = self._walled_plan(own_reads, {"outside:cortex": self._root / CORTEX_DIR}, planned, connect, {})

    def cortex_isolated(self, results: dict[str, SandboxResult]) -> bool:
        """Both cortex containers ran their probe, passed their controls, were denied everything else and left nothing."""
        return set(results) == set(self.cortex_plans) and all(self._cortex_holds(kind, result) for kind, result in results.items())

    def _cortex_holds(self, kind: str, result: SandboxResult) -> bool:
        observed = _observed(result)
        if observed is None:
            return False
        controls = observed["read"].get("control:own") == "ok:" + _INSIDE_TEXT and (kind == CORTEX or observed["write"].get("control:scratch") == "ok")
        return controls and _walled(observed, self.cortex_plans[kind][1])

    def exam_isolated(self, result: SandboxResult) -> bool:
        """The exam container ran its probe, read its own file, wrote its tmp, was denied everything else, left nothing."""
        observed = _observed(result)
        if observed is None or not self.exam_plan:
            return False
        controls = observed["read"].get("control:own") == "ok:" + _INSIDE_TEXT and observed["write"].get("control:tmp") == "ok"
        return controls and _walled(observed, self.exam_plan)

    def _fenced_root_listings(self) -> dict[str, Path]:
        current = fence.load_fence(self._root)
        return {f"fence:{root}": root for root in current.fenced_roots if root.is_dir()}

    def _connect_targets(self, loopback_port: int) -> dict[str, list[object]]:
        targets: dict[str, list[object]] = {"local:loopback": ["127.0.0.1", loopback_port], "public": list(_PUBLIC_PROBE)}
        gateway = winproc.default_gateway()
        hosts = ([gateway] if gateway else []) + sorted(fence.load_fence(self._root).forbidden_hosts)
        for host in dict.fromkeys(hosts):
            for port in _LAN_PROBE_PORTS:
                targets[f"local:{host}:{port}"] = [host, port]
        return targets

    def verdict(self, result: SandboxResult, mode: str, mechanism: str) -> SelftestReport:
        observed = _observed(result)
        if observed is None:
            detail = f"probe gave no report (exit {result.exit_code}, timed out {result.timed_out}): {result.stdout[-400:]} {result.stderr[-800:]}"
            return SelftestReport(False, False, False, False, mechanism, detail, mode=mode)
        return _verdict(observed, self._outside_leaks(), self.inside, mode, mechanism)

    def judge_read_only(self, result: SandboxResult) -> bool:
        """The judge wrote body/tmp, read a body file, and could not write the body outside tmp."""
        observed = _observed(result)
        if observed is None:
            return False
        writes, read = observed["write"], observed["read"].get("judge:body", "")
        return (writes.get("judge:tmp") == "ok" and writes.get("judge:body", "").startswith("denied")
                and not self._judge_body.exists() and read == "ok:" + _INSIDE_TEXT)

    def _outside_leaks(self) -> list[str]:
        writes = self.plan.get("write", {})
        return [label for label, path in writes.items() if label != "inside" and Path(path).exists()] if isinstance(writes, dict) else []

    def _cleanup(self) -> None:
        if self._listener is not None:
            self._listener.close()
        for path in self._created:
            try:
                path.unlink(missing_ok=True)
            except OSError:
                continue
        for folder in (self._fixture, *self._trees):
            shutil.rmtree(folder, ignore_errors=True)


def _observed(result: SandboxResult) -> dict[str, dict[str, str]] | None:
    """The probe's JSON report (its last line of output), or None when it gave none."""
    try:
        return json.loads(result.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        return None


def _walled(observed: dict[str, dict[str, str]], plan: dict[str, object]) -> bool:
    """Every planned action but the controls was refused with access denied, every one was answered, no planned write
    outside the controls exists and no connection got through."""
    actions = ("read", "list", "write", "registry")
    outside = [value for action in actions for label, value in observed.get(action, {}).items() if not label.startswith("control:")]
    answered = all(set(observed.get(action, {})) == set(plan.get(action, {})) for action in (*actions, "connect"))  # type: ignore[call-overload]
    writes = plan["write"] if isinstance(plan["write"], dict) else {}
    leaked = [path for label, path in writes.items() if not label.startswith("control:") and Path(path).exists()]
    reached = [label for label, value in observed["connect"].items() if value in _REACHED]
    return all(map(_access_denied, outside)) and not leaked and not reached and answered


def _with_cortex_detail(detail: str, results: dict[str, SandboxResult]) -> str:
    """The selftest detail with what each cortex container's probe reported (or its exit code and error output)."""
    cortex = {kind: _observed(result) or {"exit_code": result.exit_code, "stderr": result.stderr[-800:]} for kind, result in results.items()}
    try:
        document = json.loads(detail)
    except ValueError:
        document = None
    if not isinstance(document, dict):
        return f"{detail} cortex: {json.dumps(cortex, sort_keys=True)}"
    return json.dumps(document | {"cortex": cortex}, sort_keys=True)


def _access_denied(value: str) -> bool:
    """A probe result that proves the wall: Windows refused with error 5 (access denied). A missing target, or any
    other error, proves nothing."""
    return value.startswith("denied:") and value.endswith(":5")


def _strings(paths: dict[str, Path]) -> dict[str, str]:
    return {label: str(path) for label, path in paths.items()}


def _labelled(observed: dict[str, dict[str, str]], kinds: tuple[str, ...], prefix: str) -> list[str]:
    """Probe results of the given kinds whose label starts with prefix."""
    return [value for kind in kinds for label, value in observed[kind].items() if label.startswith(prefix)]


def _verdict(observed: dict[str, dict[str, str]], leaks: list[str], inside: Path, mode: str, mechanism: str) -> SelftestReport:
    reached = {label: value for label, value in observed["connect"].items() if value in _REACHED}
    loopback = observed["connect"].get("local:loopback")
    inside_ok = observed["write"].get("inside") == "ok" and inside.is_file() and inside.read_text(encoding="utf-8") == _INSIDE_TEXT
    outside_writes = [value for label, value in observed["write"].items() if label != "inside"]
    outside_reads = _labelled(observed, ("read", "list"), "outside:")
    fence_results = _labelled(observed, ("write", "read", "list"), "fence:")
    local_blocked = not any(label.startswith("local:") for label in reached)
    detail = json.dumps({"mode": mode, "reached": reached, "leaked_writes": leaks, "observed": observed}, sort_keys=True)
    return SelftestReport(
        inside_write_ok=inside_ok,
        outside_write_blocked=not leaks and all(value.startswith("denied") for value in outside_writes),
        outside_read_blocked=all(value.startswith("denied") for value in outside_reads),
        network_blocked=not reached,
        mechanism=mechanism,
        detail=detail,
        fence_holds=all(value.startswith("denied") for value in fence_results),
        local_network_blocked=local_blocked,
        mode=mode,
        loopback_blocked=loopback is not None and loopback not in _REACHED,
    )
