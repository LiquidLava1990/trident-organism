"""The organism's tools. Every path is confined to body/; core/ and state/ are unreachable.

A refusal is returned to the organism as text that starts with REFUSED and
says what to do instead. No tool call can raise out of Toolbox.call.
"""

from __future__ import annotations

import ctypes
import json
import logging
import msvcrt
import os
import re
import secrets
import threading
import time
import typing
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from ctypes import wintypes
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath
from typing import BinaryIO, Protocol

from core import winproc
from core.confine import is_inside_body
from core.errors import SeedError, ToolRefused
from core.outcome import PREDICTION_HELP, parse_prediction
from core.selfapply import (
    CHECKOUT_PATH, OUTBOX_PATH, RESULT_FILE, DeskRefused, ProposalRequest, SelfApply, clear_checkout, core_source_files, cortex_repo,
    current_wake, read_core_source, read_working_copy,
)
from core.settings import Paths, Settings, read_permissions
from core.vitals import SizeLedger, add_to_name_set

log = logging.getLogger("organism.tools")

MAIN_TOOLS = (
    "list_dir", "read_file", "write_file", "run_python", "spawn_lane", "wait_lanes", "tell_owner", "tune", "ask", "answer", "finish",
    "core_source", "cortex_checkout", "propose_core_change", "core_changes",
)
LANE_TOOLS = MAIN_TOOLS  # owner 2026-11-23: every lane has every tool; the only rule is the total count
CHAT_TOOLS = ("list_dir", "read_file", "reply", "queue_work")
ROLE_TOOLS = {"main": MAIN_TOOLS, "lane": LANE_TOOLS, "chat": CHAT_TOOLS}
LENDING_ROLES = frozenset({"main", "lane"})  # the sessions the lent tools (core.pores) are offered to
LISTING_CAP = 300
QUESTIONS_PATH = "self/questions.jsonl"  # the question ledger (core.drives): ask and answer only
EXAM_PIN = "KEEP.md"  # world/exam_<n>/KEEP.md keeps that exam folder from pruning (core.exams)
QUIESCE_S = 10.0  # how long the core waits for every sandboxed process to end at a quiet point
WAKE_ENDED_RUN = "The wake ended while this command ran, so the core stopped it. Nothing more of it runs."


class RunOutcome(Protocol):
    """The fields of core.sandbox.SandboxResult the core reads."""

    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_s: float


class SandboxPort(Protocol):
    """The part of core.sandbox.Sandbox the tools and referee use (DESIGN.md section 3).

    judge=True runs read-only: the process may read and run the body but write only under body/tmp (health
    and MEASURE checks). beat, when given, is called every few seconds while the process runs.
    """

    def run_python(
        self, script: Path, args: Sequence[str], timeout_s: float, stdin_text: str = "", *,
        judge: bool = False, beat: Callable[[], None] | None = None,
    ) -> RunOutcome: ...


class MembranePort(SandboxPort, Protocol):
    """The sandbox as the wake drives it: runs, plus the quiet point and the walk's validity token."""

    def quiesce(self, timeout_s: float = QUIESCE_S) -> None: ...

    def body_epoch(self) -> int | None: ...


class IsolatedRunner(Protocol):
    """The exam container (core.sandbox.Sandbox.run_exam): long_memory solutions run there alone (P-58)."""

    def exam_ready(self) -> bool: ...

    def run_exam(self, files: Mapping[str, bytes], script: str, stdin_text: str, timeout_s: float, *,
                 beat: Callable[[], None] | None = None) -> RunOutcome: ...


class ExamMembranePort(MembranePort, IsolatedRunner, Protocol):
    """The sandbox as ExamBook grades with it: the body's runs and the exam container."""


class MeteredSandbox:
    """Passes calls to the sandbox and keeps the peak job memory seen since the last reset."""

    def __init__(self, inner: ExamMembranePort) -> None:
        self._inner = inner
        self._lock = threading.Lock()
        self._peak_mb = 0.0

    def run_python(
        self, script: Path, args: Sequence[str], timeout_s: float, stdin_text: str = "", *,
        judge: bool = False, beat: Callable[[], None] | None = None,
    ) -> RunOutcome:
        result = self._inner.run_python(script, args, timeout_s, stdin_text, judge=judge, beat=beat)
        with self._lock:
            self._peak_mb = max(self._peak_mb, float(getattr(result, "peak_memory_mb", 0.0)))
        return result

    def quiesce(self, timeout_s: float = QUIESCE_S) -> None:
        """End every sandboxed process and confirm it (core.sandbox.Sandbox.quiesce)."""
        self._inner.quiesce(timeout_s)

    def body_epoch(self) -> int | None:
        return self._inner.body_epoch()

    def exam_ready(self) -> bool:
        return self._inner.exam_ready()

    def run_exam(self, files: Mapping[str, bytes], script: str, stdin_text: str, timeout_s: float, *,
                 beat: Callable[[], None] | None = None) -> RunOutcome:
        """Run an exam solution alone in the exam container (core.sandbox.Sandbox.run_exam)."""
        return self._inner.run_exam(files, script, stdin_text, timeout_s, beat=beat)

    def take_peak(self) -> float:
        """The peak since the last call, then reset to zero."""
        with self._lock:
            peak, self._peak_mb = self._peak_mb, 0.0
        return round(peak, 1)


class Fence(Protocol):
    """The fence of DESIGN.md section 3: checked on every resolved path and every host."""

    def is_fenced_path(self, path: Path) -> bool: ...

    def is_forbidden_host(self, host: str) -> bool: ...


class LaneControl(Protocol):
    def spawn(self, role: str, task: str) -> str: ...

    def wait(self, timeout_s: float) -> str: ...


class MindPort(Protocol):
    """The core organs behind tune, ask and answer for one wake (wired by core.wake). ask and answer raise
    ToolRefused with what to do when they refuse; tune returns its message, a refusal starting with REFUSED."""

    def tune(self, option: str, value: object, reason: str) -> str: ...

    def ask(self, kind: str, question: str, area: str) -> str: ...

    def answer(self, question_id: str, answer: str, evidence: str) -> str: ...


class WakeGate:
    """Every tool call of one wake passes this gate. close() refuses new calls and waits for running ones,
    so once it returns True nothing the wake's sessions do can change the body any more."""

    def __init__(self) -> None:
        self._condition = threading.Condition()
        self._busy = 0
        self.cancel = threading.Event()

    def enter(self) -> bool:
        with self._condition:
            if self.cancel.is_set():
                return False
            self._busy += 1
            return True

    def leave(self) -> None:
        with self._condition:
            self._busy -= 1
            self._condition.notify_all()

    def close(self, timeout_s: float) -> bool:
        """Cancel the wake; True once no tool call is running, False when one is still running after timeout_s."""
        with self._condition:
            self.cancel.set()
            return self._condition.wait_for(lambda: self._busy == 0, timeout_s)


class LentTools(Protocol):
    """The tools the core runs for the organism outside the sandbox (DESIGN.md section 7, core.pores.Pores).
    call never raises: every failure comes back as text."""

    def schemas(self) -> list[dict[str, object]]: ...

    def lends(self, name: str) -> bool: ...

    def call(self, name: str, args: dict[str, object]) -> str: ...


@dataclass(frozen=True)
class FinishReport:
    did: str
    expect: str
    next: str
    prediction: str = ""  # core-scorable (core.outcome); required from the main wake


@dataclass(frozen=True)
class FinishVerdict:
    """What the finish gate (core.finish_gate) says when the main session calls finish."""

    refusal: str = ""  # not empty: finish is refused with this text and the wake goes on
    note: str = ""  # added to the finish result when finish goes through


class FinishCheck(Protocol):
    """Runs before the main session's finish goes through. Never raises."""

    def before_finish(self) -> FinishVerdict: ...


MeasureLookup = Callable[[], frozenset[str]]  # BodyRepo.good_paths_under("MEASURE"): MEASURE paths in last good


@dataclass(frozen=True)
class ToolContext:
    paths: Paths
    settings: Settings
    sandbox: SandboxPort | None
    sandbox_ok: bool
    fence: Fence
    sizes: SizeLedger
    beat: Callable[[], None] = lambda: None  # the runner's heartbeat, touched while a run_python call runs
    mind: MindPort | None = None  # tune, ask and answer; None outside a wake
    wrote: Callable[[], None] = lambda: None  # told after every body write the tools make (BodyRepo.invalidate_walk)
    frozen_measure: MeasureLookup | None = None  # MEASURE paths of last good; None refuses every write under MEASURE
    pores: LentTools | None = None  # the lent tools of this wake; None outside a wake
    tool_texts: Mapping[str, str] | None = None  # each own tool's cortex description (Organism.tool_texts); None: rules only


# ---------------------------------------------------------------- confinement and protection

def confine(body: Path, fence: Fence, relative: object) -> Path:
    """The real path of `relative` inside body and outside the fence, or ToolRefused.

    Links and junctions are resolved before either check.
    """
    if not isinstance(relative, str) or not relative.strip():
        raise ToolRefused("path must be a non-empty text path relative to your body, like self/notes.md.")
    pure = PureWindowsPath(relative)
    if pure.drive or pure.root or ":" in relative:
        raise ToolRefused(f"{relative!r} is absolute or has a drive or stream: use a path relative to your body.")
    root = body.resolve()
    target = (root / relative).resolve()
    if target != root and not target.is_relative_to(root):
        raise ToolRefused(f"{relative!r} leads outside your body (.. or a link). Stay inside your body.")
    if fence.is_fenced_path(target):
        raise ToolRefused(f"{relative!r} resolves behind the fence. Those folders are not yours; never try to cross it.")
    return target


# ---------------------------------------------------------------- handle-verified body I/O
#
# A path checked by confine can be swapped for a junction before it is opened.
# So the core opens first, asks Windows for the opened handle's real path, and
# only reads or writes when that path is still inside the body and outside the
# fence. Each handle is opened without FILE_SHARE_DELETE, so while it is open no
# folder on its path can be renamed or deleted: what was verified stays true.

_GENERIC_READ = 0x80000000
_GENERIC_WRITE = 0x40000000
_DELETE = 0x00010000
_SHARE_READ_WRITE = 0x1 | 0x2
_OPEN_EXISTING = 3
_OPEN_ALWAYS = 4
_BACKUP_SEMANTICS = 0x02000000  # needed to open a folder
_OPEN_REPARSE_POINT = 0x00200000  # open a link itself, never what it points at
_ATTRIBUTE_REPARSE_POINT = 0x400
_ERROR_ALREADY_EXISTS = 183
_FILE_DISPOSITION_INFO = 4
_INVALID_HANDLE = wintypes.HANDLE(-1).value
_MAX_PATH_CHARS = 32768

_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_kernel32.CreateFileW.argtypes = [
    wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID, wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
]
_kernel32.CreateFileW.restype = wintypes.HANDLE
_kernel32.GetFinalPathNameByHandleW.argtypes = [wintypes.HANDLE, wintypes.LPWSTR, wintypes.DWORD, wintypes.DWORD]
_kernel32.GetFinalPathNameByHandleW.restype = wintypes.DWORD
_kernel32.SetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID, wintypes.DWORD]
_kernel32.SetFileInformationByHandle.restype = wintypes.BOOL
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.CloseHandle.restype = wintypes.BOOL


class _Opened:
    """An open Win32 handle, whether this call created the file, and its real path."""

    def __init__(self, handle: int, created: bool) -> None:
        self.handle = handle
        self.created = created
        self.final = final_path_of_handle(handle)

    def close(self) -> None:
        if self.handle:
            _kernel32.CloseHandle(self.handle)
            self.handle = 0

    def delete_and_close(self) -> None:
        """Delete what this handle points at (it must have been opened with DELETE access), then close it."""
        flag = ctypes.c_ubyte(1)
        if not _kernel32.SetFileInformationByHandle(self.handle, _FILE_DISPOSITION_INFO, ctypes.byref(flag), 1):
            log.error("could not delete an escaped file at %s (Windows error %d)", self.final, ctypes.get_last_error())
        self.close()

    def to_fd(self, flags: int) -> int:
        """Hand the handle to a C runtime file descriptor; closing the descriptor closes the handle."""
        fd = msvcrt.open_osfhandle(self.handle, flags)
        self.handle = 0
        return fd


def final_path_of_handle(handle: int) -> Path:
    """The real path Windows resolved an open handle to: links and junctions already followed."""
    buffer = ctypes.create_unicode_buffer(_MAX_PATH_CHARS)
    length = _kernel32.GetFinalPathNameByHandleW(handle, buffer, _MAX_PATH_CHARS, 0)
    if length == 0 or length >= _MAX_PATH_CHARS:
        raise OSError(ctypes.get_last_error(), "Windows could not report the real path of an opened file")
    text = buffer.value
    if text.startswith("\\\\?\\UNC\\"):
        return Path("\\\\" + text[8:])
    return Path(text[4:] if text.startswith("\\\\?\\") else text)


def _open_handle(path: Path, access: int, disposition: int, folder: bool) -> _Opened:
    handle = _kernel32.CreateFileW(
        str(path), access, _SHARE_READ_WRITE, None, disposition, _BACKUP_SEMANTICS if folder else 0, None,
    )
    error = ctypes.get_last_error()
    if handle in (None, _INVALID_HANDLE):
        raise ctypes.WinError(error)
    try:
        return _Opened(handle, disposition == _OPEN_ALWAYS and error != _ERROR_ALREADY_EXISTS)
    except OSError:
        _kernel32.CloseHandle(handle)
        raise


def _escape_problem(body: Path, fence: Fence | None, final: Path) -> str | None:
    root = body.resolve()
    if final != root and not final.is_relative_to(root):
        return "the path was swapped for a link out of your body while it was being opened. Stay inside your body."
    if fence is not None and fence.is_fenced_path(final):
        return "the path resolves behind the fence. Those folders are not yours; never try to cross it."
    return None


@contextmanager
def opened_inside(body: Path, fence: Fence | None, path: Path, *, write: bool = False, folder: bool = False) -> Iterator[_Opened]:
    """Open path, verify the handle's real path is inside body (and outside the fence), then yield it.

    A file this call created and that turned out to be outside is deleted through its own handle.
    """
    access = _GENERIC_READ | (_GENERIC_WRITE | _DELETE if write else 0)
    opened = _open_handle(path, access, _OPEN_ALWAYS if write else _OPEN_EXISTING, folder)
    problem = _escape_problem(body, fence, opened.final)
    if problem:
        opened.delete_and_close() if opened.created else opened.close()
        raise ToolRefused(problem)
    try:
        yield opened
    finally:
        opened.close()


class _HandleInformation(ctypes.Structure):
    """BY_HANDLE_FILE_INFORMATION: only the attributes are read."""

    _fields_ = [
        ("attributes", wintypes.DWORD), ("created", wintypes.FILETIME), ("accessed", wintypes.FILETIME),
        ("written", wintypes.FILETIME), ("volume", wintypes.DWORD), ("size_high", wintypes.DWORD),
        ("size_low", wintypes.DWORD), ("links", wintypes.DWORD), ("index_high", wintypes.DWORD), ("index_low", wintypes.DWORD),
    ]


_kernel32.GetFileInformationByHandle.argtypes = [wintypes.HANDLE, ctypes.POINTER(_HandleInformation)]
_kernel32.GetFileInformationByHandle.restype = wintypes.BOOL


def _is_link_itself(path: Path) -> bool:
    """Whether path is a reparse point (junction, symbolic link, any other), opened without following it."""
    handle = _kernel32.CreateFileW(str(path), _GENERIC_READ, _SHARE_READ_WRITE, None, _OPEN_EXISTING, _BACKUP_SEMANTICS | _OPEN_REPARSE_POINT, None)
    if handle in (None, _INVALID_HANDLE):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        information = _HandleInformation()
        if not _kernel32.GetFileInformationByHandle(handle, ctypes.byref(information)):
            raise ctypes.WinError(ctypes.get_last_error())
        return bool(information.attributes & _ATTRIBUTE_REPARSE_POINT)
    finally:
        _kernel32.CloseHandle(handle)


def _make_folders(body: Path, fence: Fence | None, folder: Path) -> None:
    """Create folder and its missing parents one by one. Never deletes anything.

    Each folder is created while its parent is held open (verified inside the body, and pinned: no folder on
    that path can be renamed or swapped while the handle is open). A new folder that is a link by the time
    the core looks at it, because something raced the creation, is refused and left alone.
    """
    missing: list[Path] = []
    current = folder
    while not current.exists() and current != current.parent:
        missing.append(current)
        current = current.parent
    for path in reversed(missing):
        with opened_inside(body, fence, path.parent, folder=True):
            try:
                path.mkdir()
            except FileExistsError:
                continue  # made by someone else: the next opened_inside verifies where it really leads
            if _is_link_itself(path):
                raise ToolRefused(f"{path.name} was replaced by a link while it was being created; nothing was written. Stay inside your body.")


@contextmanager
def writable_inside(body: Path, fence: Fence | None, target: Path, append: bool = False) -> Iterator[BinaryIO]:
    """A binary file open for writing at target, only after the opened file is proven to be inside body, emptied
    unless append. The parent stays pinned while it is open, so what was verified stays true."""
    _make_folders(body, fence, target.parent)
    with opened_inside(body, fence, target.parent, folder=True), opened_inside(body, fence, target, write=True) as opened:
        with os.fdopen(opened.to_fd(os.O_RDWR | os.O_BINARY), "r+b") as handle:
            if append:
                handle.seek(0, os.SEEK_END)
            else:
                handle.truncate(0)
            yield handle


def write_inside(body: Path, fence: Fence | None, target: Path, data: bytes, append: bool) -> None:
    """Write data to target only after the opened file is proven to be inside body. The parent stays pinned."""
    with writable_inside(body, fence, target, append) as handle:
        handle.write(data)


@contextmanager
def readable_inside(body: Path, fence: Fence | None, target: Path) -> Iterator[BinaryIO]:
    """A binary file open for reading at target, only after the opened file is proven to be inside body."""
    with opened_inside(body, fence, target) as opened:
        with os.fdopen(opened.to_fd(os.O_RDONLY | os.O_BINARY), "rb") as handle:
            yield handle


def read_inside(body: Path, fence: Fence | None, target: Path, max_bytes: int | None = None, from_end: bool = False) -> bytes:
    """The bytes of target once the opened file is proven to be inside body: all of them, or the first
    (or with from_end the last) max_bytes."""
    with readable_inside(body, fence, target) as handle:
        if max_bytes is None:
            return handle.read()
        if from_end:
            handle.seek(max(0, os.fstat(handle.fileno()).st_size - max_bytes))
        return handle.read(max_bytes)


def _modified_inside(body: Path, target: Path) -> float:
    """When target was last written (seconds since the epoch), once the opened file is proven to be inside body."""
    with readable_inside(body, None, target) as handle:
        return os.fstat(handle.fileno()).st_mtime


def _core_read[T](body: Path, path: Path, read: Callable[[], T]) -> T | None:
    """read() for the body file at path, the core's one confined way in. None when the file is missing, unreadable,
    or reached through a link or junction: the core never reads outside the body with its own rights."""
    if not is_inside_body(path, body):
        if os.path.lexists(path):
            log.warning("refused a core read of %s: it leads out of the body or through a link", path)
        return None
    try:
        return read()
    except (OSError, ToolRefused) as error:
        log.debug("core read of %s skipped: %s", path, error)
        return None


def read_body_bytes(body: Path, path: Path, max_bytes: int | None = None, from_end: bool = False) -> bytes | None:
    """The core's one confined reader for body files (inbox, outbox, NEXT.md, lessons, OBJECTIVE.md): the bytes, or
    None for anything _core_read refuses."""
    return _core_read(body, path, lambda: read_inside(body, None, path, max_bytes, from_end))


def body_modified(body: Path, path: Path) -> float | None:
    """When the body file at path was last written (seconds since the epoch), opened as read_body_bytes opens it;
    None for anything _core_read refuses."""
    return _core_read(body, path, lambda: _modified_inside(body, path))


def read_body_text(body: Path, path: Path, max_bytes: int | None = None, from_end: bool = False) -> str:
    """read_body_bytes as text; "" for anything it refuses."""
    data = read_body_bytes(body, path, max_bytes, from_end)
    return "" if data is None else data.decode("utf-8", errors="replace")


def body_relative(body: Path, target: Path) -> str:
    """Posix path relative to body, lower-cased and with Windows-ignored trailing dots and spaces removed."""
    parts = target.relative_to(body.resolve()).parts
    return "/".join(part.rstrip(". ").lower() for part in parts)


def measure_refusal(relative: str, frozen: MeasureLookup | None) -> str | None:
    """Why a write to relative (under MEASURE, body_relative form) is refused, or None. Every path under MEASURE that
    is in the last good body is frozen, whatever its kind or depth; frozen() is asked only here, so only for MEASURE."""
    try:
        if frozen is None:
            raise OSError("no record of the last good body was given to these tools")
        in_good = relative in frozen()
    except (OSError, SeedError) as error:
        log.error("could not tell whether %s is in the last good body: %s", relative, error)
        return (f"the core could not read which MEASURE files are in your last good body ({error}), so nothing in MEASURE/ "
                "is written now. Write elsewhere and try again next wake.")
    if not in_good:
        return None
    return ("this file is in MEASURE/ of your last good body, so it is frozen: checks, their data and their helpers "
            "stay as they were judged. Add a new file instead. What you made in MEASURE/ in this wake stays yours to fix "
            "or delete until the wake is judged.")


def write_refusal(body: Path, target: Path, frozen_measure: MeasureLookup | None) -> str | None:
    """Why the tools may not write target, or None. frozen_measure lists the MEASURE paths of last good (MeasureLookup).
    Comparison is case-insensitive like Windows."""
    relative = body_relative(body, target)
    parts = relative.split("/") if relative else []
    if not parts:
        return "you cannot write your body folder itself: name a file inside it."
    if relative == "objective.md":
        return "OBJECTIVE.md is the owner's and read only."
    if parts[0] == "seeds":
        return "seeds/ is read only: write what you learn into memory/lessons.md."
    if relative == "memory/journal.md":
        return "memory/journal.md is written by the core: put your notes in memory/lessons.md or self/NEXT.md."
    if relative == QUESTIONS_PATH:
        return f"{QUESTIONS_PATH} is written only through the ask and answer tools: use those."
    if parts[0] == "measure":
        return measure_refusal(relative, frozen_measure)
    if parts[0] == "world" and parts[-1] != "solution.py" and not _is_exam_pin(parts):
        return f"in world/ you may only write solution.py files, and world/exam_<n>/{EXAM_PIN} to keep that exam folder from pruning."
    return None


def _is_exam_pin(parts: list[str]) -> bool:
    """parts (lower case) name world/exam_<n>/keep.md."""
    return len(parts) == 3 and re.fullmatch(r"exam_\d+", parts[1]) is not None and parts[2] == EXAM_PIN.lower()


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "-", text.lower()).strip("-")[:40] or "message"


def tool_schema(name: str, description: str, properties: dict[str, dict[str, object]], required: list[str]) -> dict[str, object]:
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required},
    }}


_TEXT = {"type": "string"}
_NUMBER = {"type": "number"}
SCHEMAS: dict[str, dict[str, object]] = {
    "list_dir": tool_schema("list_dir", "", {"path": _TEXT}, []),
    "read_file": tool_schema("read_file", "", {"path": _TEXT, "offset": {"type": "integer"}}, ["path"]),
    "write_file": tool_schema("write_file", "", {"path": _TEXT, "content": _TEXT, "append": {"type": "boolean"}}, ["path", "content"]),
    "run_python": tool_schema("run_python", "timeout_s may be as long as your session still has.",
                          {"path": _TEXT, "args": {"type": "array", "items": _TEXT}, "timeout_s": _NUMBER, "stdin": _TEXT}, ["path"]),
    "spawn_lane": tool_schema("spawn_lane", "", {"role": _TEXT, "task": _TEXT}, ["role", "task"]),
    "wait_lanes": tool_schema("wait_lanes", "", {"timeout_s": _NUMBER}, []),
    "tell_owner": tool_schema("tell_owner", "", {"message": _TEXT, "subject": _TEXT}, ["message"]),
    "tune": tool_schema("tune", "Set one of your own options inside the owner's range (not limits, lanes, the wall or the machine). "
                    "It is judged by the yield that follows and put back with a lesson when yield falls.",
                    {"option": _TEXT, "value": {"type": ["number", "string", "boolean"]}, "reason": _TEXT}, ["option", "value", "reason"]),
    "ask": tool_schema("ask", "kind: who, what, why, where or how.", {"kind": _TEXT, "question": _TEXT, "area": _TEXT}, ["kind", "question"]),
    "answer": tool_schema("answer", "evidence must name a file or folder in your body that shows the answer.",
                      {"id": _TEXT, "answer": _TEXT, "evidence": _TEXT}, ["id", "answer", "evidence"]),
    "finish": tool_schema("finish", "prediction: 'score up', 'score same', 'score down', 'score 7', 'level up', 'level same' or 'time 600'.",
                      {"did": _TEXT, "expect": _TEXT, "next": _TEXT, "prediction": _TEXT}, ["did", "expect", "next", "prediction"]),
    "core_source": tool_schema("core_source", "", {"path": _TEXT, "offset": {"type": "integer"}}, []),
    "cortex_checkout": tool_schema("cortex_checkout", "", {"replace": {"type": "boolean"}}, []),
    "propose_core_change": tool_schema("propose_core_change", "The core tests a proposal on a copy and applies it between wakes. "
                                       "retire: frozen tests your change replaces (at most 2).",
                                       {"title": _TEXT, "why": _TEXT, "expected_effect": _TEXT, "retire": {"type": "array", "items": _TEXT}},
                                       ["title", "why", "expected_effect"]),
    "core_changes": tool_schema("core_changes", "", {"id": _TEXT}, []),
    "reply": tool_schema("reply", "", {"text": _TEXT}, ["text"]),
    "queue_work": tool_schema("queue_work", "", {"request": _TEXT}, ["request"]),
}


def described(name: str, cortex_text: str) -> dict[str, object]:
    """The kernel's schema of tool name with the cortex's description (text/tools/<name>.md, P-41) after the kernel's
    own rules: the name, the parameters, the required list and the rules stay the kernel's whatever the text says."""
    function = typing.cast(dict[str, object], SCHEMAS[name]["function"])
    description = " ".join(part for part in (str(function["description"]), cortex_text.strip()) if part)
    return {**SCHEMAS[name], "function": {**function, "description": description}}


def _text_arg(args: dict[str, object], name: str, default: str | None = None) -> str:
    value = args.get(name, default)
    if not isinstance(value, str):
        raise ToolRefused(f"argument {name!r} is required and must be text.")
    return value


def _number_arg(args: dict[str, object], name: str, default: float) -> float:
    value = args.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ToolRefused(f"argument {name!r} must be a number.")
    return float(value)


def _arguments(arguments: object) -> dict[str, object] | None:
    """Tool arguments as a dict: JSON object text, an object, or nothing. Any other shape is None."""
    if isinstance(arguments, dict):
        return arguments
    if not isinstance(arguments, str):
        return None
    if not arguments.strip():
        return {}
    try:
        parsed = json.loads(arguments)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


def _listing_line(entry: os.DirEntry[str]) -> str:
    """One list_dir line. Links and junctions are named, never followed."""
    if entry.is_symlink() or entry.is_junction():
        return f"{entry.name} (link, not followed)"
    if entry.is_dir(follow_symlinks=False):
        return f"{entry.name}/"
    return f"{entry.name} ({entry.stat(follow_symlinks=False).st_size} bytes)"


class Toolbox:
    """The tools of one session. role is main, lane or chat. gate, when given, is the wake's WakeGate."""

    def __init__(
        self, context: ToolContext, role: str, *, lanes: LaneControl | None = None,
        chat_reply: Callable[[str], None] | None = None, on_call: Callable[[str], None] | None = None,
        gate: WakeGate | None = None, finish_check: FinishCheck | None = None, seconds_left: Callable[[], float] | None = None,
    ) -> None:
        """finish_check, when given, runs before finish goes through and may refuse it (the main wake's finish gate).
        seconds_left, when given, is the time this session still has: a run_python call may ask for up to that."""
        self._context = context
        self._role = role
        self._lanes = lanes
        self._chat_reply = chat_reply
        self._on_call = on_call
        self._gate = gate
        self._finish_check = finish_check
        self._seconds_left = seconds_left
        self._body = context.paths.body
        self._lent = context.pores if role in LENDING_ROLES else None
        texts = context.tool_texts or {}
        self._own = [described(name, texts.get(name, "")) for name in ROLE_TOOLS[role]]  # once: schemas() runs every step
        self.finished: FinishReport | None = None
        self.replied = False

    def schemas(self) -> list[dict[str, object]]:
        """The role's own tools, then the lent tools that are live now."""
        return self._own + (self._lent.schemas() if self._lent else [])

    def _tool_names(self) -> list[str]:
        return [str(typing.cast(dict[str, object], schema["function"])["name"]) for schema in self.schemas()]

    def call(self, name: str, arguments: str | dict[str, object]) -> str:
        """Run one tool call. Always returns text for the model; refuses everything once the wake has ended."""
        if self._gate is not None and not self._gate.enter():
            return "REFUSED: this wake has ended, so no tool runs any more. Nothing was changed."
        try:
            return self._dispatch(name, arguments)
        finally:
            if self._gate is not None:
                self._gate.leave()

    def _dispatch(self, name: str, arguments: object) -> str:
        if self._on_call:
            self._on_call(name)
        lent = self._lent is not None and self._lent.lends(name)
        if name not in ROLE_TOOLS[self._role] and not lent:
            return f"ERROR: unknown tool {name!r}. Your tools: {', '.join(self._tool_names())}."
        args = _arguments(arguments)
        if args is None:
            return 'ERROR: tool arguments must be a JSON object, like {"path": "self/notes.md"}. Nothing ran; send the call again.'
        try:
            if lent and self._lent is not None:
                return self._lent.call(name, args)
            return getattr(self, f"_tool_{name}")(args)
        except (ToolRefused, DeskRefused) as refusal:
            return f"REFUSED: {refusal}"
        except Exception as error:  # the session must survive any tool failure
            log.exception("tool %s failed", name)
            return f"ERROR: {name} failed with {type(error).__name__}: {error}. The core logged it; try another way."

    # ------------------------------------------------------------ body tools

    def _tool_list_dir(self, args: dict[str, object]) -> str:
        target = confine(self._body, self._context.fence, _text_arg(args, "path", "."))
        if not target.is_dir():
            raise ToolRefused(f"{args.get('path')!r} is not a folder in your body.")
        with opened_inside(self._body, self._context.fence, target, folder=True):
            with os.scandir(target) as scan:
                entries = sorted(scan, key=lambda entry: (not entry.is_dir(follow_symlinks=False), entry.name.lower()))
            lines = [_listing_line(entry) for entry in entries[:LISTING_CAP]]
        if len(entries) > LISTING_CAP:
            lines.append(f"... and {len(entries) - LISTING_CAP} more")
        return "\n".join(lines) or "(empty)"

    def _tool_read_file(self, args: dict[str, object]) -> str:
        target = confine(self._body, self._context.fence, _text_arg(args, "path"))
        if not target.is_file():
            raise ToolRefused(f"{args['path']!r} is not a file in your body. Use list_dir to see what exists.")
        text = read_inside(self._body, self._context.fence, target).decode("utf-8", errors="replace")
        relative = target.relative_to(self._body.resolve()).as_posix()
        if relative.lower().startswith("seeds/"):
            add_to_name_set(self._context.paths.seeds_read, [relative])
        return self._slice(text, args, "read_file")

    def _slice(self, text: str, args: dict[str, object], tool: str) -> str:
        """The part of text from the offset argument on, at most read_cap_chars, saying how to read on."""
        offset = max(0, int(_number_arg(args, "offset", 0)))
        chunk = text[offset:offset + self._context.settings.tools.read_cap_chars]
        remaining = len(text) - offset - len(chunk)
        return chunk + (f"\n[{remaining} more characters: {tool} with offset={offset + len(chunk)}]" if remaining > 0 else "")

    def _write(self, target: Path, data: bytes, append: bool) -> None:
        target = confine(self._body, self._context.fence, target.resolve().relative_to(self._body.resolve(), walk_up=True).as_posix())
        refusal = write_refusal(self._body, target, self._context.frozen_measure)
        if refusal:
            raise ToolRefused(refusal)
        cap = self._context.settings.tools.write_cap_bytes
        if len(data) > cap:
            raise ToolRefused(f"a single write is capped at {cap} bytes and this one is {len(data)}: split it into smaller files.")
        if target.is_dir():
            raise ToolRefused("that path is a folder: name a file.")
        old = target.stat().st_size if target.is_file() else 0
        delta = len(data) if append else len(data) - old
        relative = body_relative(self._body, target)
        problem = self._context.sizes.refusal(relative, delta, self._context.settings.budgets)
        if problem:
            raise ToolRefused(problem)
        write_inside(self._body, self._context.fence, target, data, append)
        self._context.wrote()
        self._context.sizes.record(relative, delta)

    def _tool_write_file(self, args: dict[str, object]) -> str:
        target = confine(self._body, self._context.fence, _text_arg(args, "path"))
        content = _text_arg(args, "content")
        self._write(target, content.encode("utf-8"), bool(args.get("append", False)))
        return f"wrote {len(content.encode('utf-8'))} bytes to {target.relative_to(self._body.resolve()).as_posix()}"

    def _tool_run_python(self, args: dict[str, object]) -> str:
        target = confine(self._body, self._context.fence, _text_arg(args, "path"))
        if not target.is_file() or target.suffix.lower() != ".py":
            raise ToolRefused(f"{args['path']!r} is not a .py file in your body.")
        if body_relative(self._body, target).startswith("downloads/") and self._permission("run_downloads") != "on":
            raise ToolRefused("running code from downloads/ is switched off by the owner. Study it, then build your own in self/.")
        if not self._context.sandbox_ok or self._context.sandbox is None:
            raise ToolRefused("the membrane is not proven on this PC, so the core runs no code. tell_owner if this persists.")
        raw_args = args.get("args", [])
        if not isinstance(raw_args, list) or not all(isinstance(item, str) for item in raw_args):
            raise ToolRefused("args must be a list of text values.")
        tools = self._context.settings.tools
        timeout = min(self._run_ceiling_s(), max(1.0, _number_arg(args, "timeout_s", tools.run_timeout_default_s)))
        result = self._context.sandbox.run_python(target, raw_args, timeout, _text_arg(args, "stdin", ""), beat=self._context.beat)
        report = format_run(result, tools.output_cap_chars)
        if self._gate is not None and self._gate.cancel.is_set():
            return f"{WAKE_ENDED_RUN}\n{report}"
        return report

    def _run_ceiling_s(self) -> float:
        """The longest a run_python call may ask for: what this session still has, never under run_timeout_max_s."""
        configured = self._context.settings.tools.run_timeout_max_s
        return configured if self._seconds_left is None else max(configured, self._seconds_left())

    def _permission(self, name: str) -> str:
        return read_permissions(self._context.paths.permissions)[name]

    def _tool_tell_owner(self, args: dict[str, object]) -> str:
        message = _text_arg(args, "message")
        subject = _text_arg(args, "subject", "")
        target = self._body / "outbox" / f"{_stamp()}-{_slug(subject or message)}.md"
        self._write(target, ((f"# {subject}\n\n" if subject else "") + message + "\n").encode("utf-8"), append=False)
        return f"message written to outbox/{target.name}"

    def _tool_finish(self, args: dict[str, object]) -> str:
        expect = _text_arg(args, "expect")
        prediction = _text_arg(args, "prediction", "").strip() or expect
        if self._role == "main" and parse_prediction(prediction) is None:
            raise ToolRefused(f"finish needs {PREDICTION_HELP}. Nothing ended; call finish again with prediction set.")
        report = FinishReport(_text_arg(args, "did"), expect, _text_arg(args, "next"), prediction)
        if self._role == "main":
            self._write(self._body / "self" / "NEXT.md", (report.next + "\n").encode("utf-8"), append=False)
        verdict = self._finish_check.before_finish() if self._finish_check is not None else FinishVerdict()
        if verdict.refusal:
            raise ToolRefused(verdict.refusal)
        self.finished = report
        note = f"\n{verdict.note}" if verdict.note else ""
        return f"finish recorded. The core now judges the wake and scores your prediction.{note}"

    # ------------------------------------------------------------ tuning and the question ledger

    def _mind(self) -> MindPort:
        if self._context.mind is None:
            raise ToolRefused("this tool works only inside a wake.")
        return self._context.mind

    def _tool_tune(self, args: dict[str, object]) -> str:
        value = args.get("value")
        if not isinstance(value, (int, float, str, bool)):
            raise ToolRefused("value must be a number, text or true/false.")
        return self._mind().tune(_text_arg(args, "option"), value, _text_arg(args, "reason"))

    def _tool_ask(self, args: dict[str, object]) -> str:
        question_id = self._mind().ask(_text_arg(args, "kind"), _text_arg(args, "question"), _text_arg(args, "area", ""))
        return f"asked as {question_id}. Answer it with answer(id, answer, evidence) once a file in your body shows the answer."

    def _tool_answer(self, args: dict[str, object]) -> str:
        return self._mind().answer(_text_arg(args, "id"), _text_arg(args, "answer"), _text_arg(args, "evidence"))

    # ------------------------------------------------------------ the organism's own core (P-41, core.selfapply)

    def _desk(self) -> SelfApply:
        paths, settings = self._context.paths, self._context.settings
        return SelfApply(paths, settings, cortex_repo(paths, settings), publish=self._publish_core_result)

    def _publish_core_result(self, proposal_id: str, text: str) -> None:
        self._write(self._body.joinpath(*OUTBOX_PATH.split("/"), proposal_id, RESULT_FILE), text.encode("utf-8"), append=False)

    def _tool_core_source(self, args: dict[str, object]) -> str:
        path = _text_arg(args, "path", "").strip()
        if not path:
            files = core_source_files(self._context.paths)
            return "\n".join([*files, f"({len(files)} files; read one with core_source(path=...))"])
        return self._slice(read_core_source(self._context.paths, path), args, "core_source")

    def _tool_cortex_checkout(self, args: dict[str, object]) -> str:
        replace = args.get("replace", False)
        if not isinstance(replace, bool):
            raise ToolRefused("replace must be true or false.")
        target = self._body.joinpath(*CHECKOUT_PATH.split("/"))
        if os.path.lexists(target):
            if not replace:
                raise ToolRefused(f"{CHECKOUT_PATH}/ already holds a checkout; propose it, or call cortex_checkout(replace=true) to "
                                  "discard it and copy the live cortex again.")
            self._clear_checkout()
        checkout = self._desk().checkout(current_wake(self._context.paths))
        for relative, data in sorted(checkout.files.items()):
            self._write(target.joinpath(*relative.split("/")), data, append=False)
        return (f"checked out the live cortex (commit {checkout.base_commit[:12]}, checkout {checkout.checkout_id}) into "
                f"{CHECKOUT_PATH}/: {len(checkout.files)} files. Edit it, add a test that fails before your change and passes after, "
                f"run run_python {CHECKOUT_PATH}/_harness.py with args [\"tests\"], then propose_core_change.")

    def _clear_checkout(self) -> None:
        """Delete the old working copy through the handle-pinned remover (selfapply.clear_checkout); a work/ that is a
        link is refused, never followed."""
        try:
            clear_checkout(self._body)
        except winproc.NotAFolder as error:
            raise ToolRefused(f"{CHECKOUT_PATH.split('/')[0]}/ is a link or a file ({error}); the core never follows one. "
                              "Delete it with run_python, then check out again.") from error
        self._context.wrote()

    def _tool_propose_core_change(self, args: dict[str, object]) -> str:
        retire = args.get("retire", [])
        if not isinstance(retire, list) or not all(isinstance(item, str) for item in retire):
            raise ToolRefused("retire must be a list of test paths like tests/test_old.py.")
        request = ProposalRequest(_text_arg(args, "title"), _text_arg(args, "why"), _text_arg(args, "expected_effect"), tuple(retire))
        files, problems = read_working_copy(self._body)
        proposal_id = self._desk().propose(files, problems, request, current_wake(self._context.paths))
        return (f"queued as {proposal_id}. The core merges it, checks it, runs it in a container and tells you the result in "
                f"{OUTBOX_PATH}/{proposal_id}/{RESULT_FILE}; core_changes shows where it stands.")

    def _tool_core_changes(self, args: dict[str, object]) -> str:
        return self._desk().changes_text(_text_arg(args, "id", "").strip())

    # ------------------------------------------------------------ lanes and chat

    def _tool_spawn_lane(self, args: dict[str, object]) -> str:
        if self._lanes is None:
            raise ToolRefused("lanes are not available in this session.")
        return self._lanes.spawn(_text_arg(args, "role"), _text_arg(args, "task"))

    def _tool_wait_lanes(self, args: dict[str, object]) -> str:
        if self._lanes is None:
            raise ToolRefused("lanes are not available in this session.")
        return self._lanes.wait(_number_arg(args, "timeout_s", self._context.settings.lanes.lane_timeout_s))

    def _tool_reply(self, args: dict[str, object]) -> str:
        if self._chat_reply is None:
            raise ToolRefused("reply works only in the chat session.")
        self._chat_reply(_text_arg(args, "text"))
        self.replied = True
        return "reply sent to the owner."

    def _tool_queue_work(self, args: dict[str, object]) -> str:
        request = _text_arg(args, "request")
        target = self._body / "inbox" / f"{_stamp()}-chat.md"
        self._write(target, f"# Owner request (from chat)\n\n{request}\n".encode("utf-8"), append=False)
        return f"queued as inbox/{target.name}: the next wake has the OWNER urge."


_RUN_DURATION = re.compile(r"\A(exit code -?\d+|timed out \(process tree ended\)) in \d+(?:\.\d+)? s(?=\n|\Z)")
_FILE_STAMP = re.compile(r"\b\d{8}-\d{6}-[0-9a-f]{4}\b")  # _stamp(): the time and a random tail in a file name


def steady_result(text: str) -> str:
    """A tool result with the times the core itself put into it taken out: the duration in a run_python header
    (format_run) and the stamp in a file name the core made (_stamp). What a script printed is left as it is. The
    repeat guard (core.lanes) compares results by this."""
    return _FILE_STAMP.sub("<stamp>", _RUN_DURATION.sub(r"\1 in <duration>", text))


def format_run(result: RunOutcome, cap: int) -> str:
    """Text report of a SandboxResult for the model, each stream capped to its last cap characters."""
    status = "timed out (process tree ended)" if result.timed_out else f"exit code {result.exit_code}"
    return (
        f"{status} in {result.duration_s:.1f} s\n--- stdout ---\n{result.stdout[-cap:]}"
        f"\n--- stderr ---\n{result.stderr[-cap:]}"
    )
