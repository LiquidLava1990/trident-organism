"""Lane pool and the model session loop every mind runs (main wake, lanes, chat).

At most max_lanes sessions run at once, the main wake and every lane at any
depth included; a lane may start lanes of its own. A session
runs the tool loop until finish or a budget ends, and compacts its message
list when the prompt passes the compaction threshold, never splitting a tool
call from its results. The threshold is lowered to what the node's context
window holds; a prompt the node refuses as over its window is compacted and
sent once more.

A session that makes the same call and gets the same result again and again
(RepeatGuard) is told so once, then ended early with a reason naming the call.
The flight recorder (FlightRecorder, state/flight.jsonl) keeps one short line
per step of every session of the last FLIGHT_WAKES wakes, so anyone can see
what a session did. TrajectoryRecorder keeps every message of a wake
(DESIGN.md 10b, Train).
"""

from __future__ import annotations

import gzip
import hashlib
import itertools
import json
import logging
import math
import os
import threading
import time
from collections import OrderedDict, deque
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Protocol

from core.cortex_contract import DEFAULT_WARNING
from core.cortex_host import PolicyHost
from core.llm import (
    CallCancelled, ContextOverflow, ModelClient, ModelNodeSilent, ModelReply, NodeObserver, SessionTimeUp, ToolCall, cancel_scope,
    deadline_scope, watch_scope,
)
from core.tools import FinishReport, steady_result
from core.vitals import EnergyMeter

log = logging.getLogger("organism.lanes")

REMINDER = "You wrote text without a tool call. Act through your tools, and end the wake with finish."
SUMMARY_REQUEST = (
    "Your context is full and is about to be compacted. Write a summary for yourself: the task, what you have "
    "done so far (files written, results seen), what you learned, and exactly what is left to do. No tool calls."
)
SUMMARY_PREFIX = "Summary of this session so far (older messages were compacted by the core):\n\n"
NO_SUMMARY = (
    "(No summary could be written: {why}. Older messages were dropped. "
    "Read your files and self/NEXT.md to see what was done.)"
)
WAIT_TICK_S = 0.25  # how often a waiting parent looks at the wake's cancel event and deadline
CHARS_PER_TOKEN = 4  # assumed until a reply's usage measures it: about four characters a token in English and code
Message = dict[str, object]
TIMEOUT_END = "timeout"  # the session's time ran out (its own clock or SessionTimeUp in a model call)
CANCELLED_END = "cancelled: the wake ended"  # the wake's cancel event was set
SILENT_END = "the model node did not answer"  # ModelNodeSilent: the start of the end reason, the node's words follow
ABSENT_SHARE = 0.5  # more than this share of a wake's wall time in model calls the node never answered: the mind was absent
ABSENT_STEPS = 3  # a session ended by time or by the node with fewer steps than this got almost nothing done
# The P-40 repeat guard, the kernel's backstop: the same call with the same result this many times in a row ends the
# session whatever the cortex's session_watch says (which warns, and may end it sooner: P-41 S9).
REPEAT_END_AT = 8
REPEAT_PERIODS = (1, 2)  # one call repeated, or two calls in strict alternation
REPEAT_PREFIX = "repeated call"
WATCH_CALLS = 2 * REPEAT_END_AT  # the session's latest calls session_watch sees: a whole alternating run
WATCH_STEP_FLOOR = REPEAT_END_AT  # session_watch may end a session only at or past this step, after a warning
WATCH_NOTE_CHARS = 1000  # the most characters of session_watch's note to the session
WATCH_NOTE_LABEL = "CORTEX NOTE (session_watch): "  # what a note in the cortex's words opens with, set by the kernel
WATCH_FROM_TIMES = 2  # a warning is honoured from the second time in a row a call repeats, once a run
FLIGHT_FILE = "flight.jsonl"  # in state/: the flight recorder
FLIGHT_WAKES = 5  # wakes whose steps the flight recorder keeps: the current one and the four before it
FLIGHT_ARGS_CHARS = 160  # the most characters of a call's arguments one recorder line keeps
FLIGHT_RESULT_CHARS = 160  # the most characters of a result one recorder line keeps
FLIGHT_TOOL_CHARS = 60
MAIN_SESSION = "main"  # the main wake's name in the flight recorder; a lane goes by its lane id
NO_TOOL_CALL = "(text)"  # the tool name a recorder line gives a reply without a tool call
StepWriter = Callable[[int, str, str, str], None]  # step, tool, arguments, result: one recorder line
TRAJECTORY_FOLDER = "trajectories"  # in state/: one gzip JSONL file per wake (TrajectoryRecorder)
TRAJECTORY_SUFFIX = ".jsonl.gz"
TranscriptWriter = Callable[[list[Message]], None]  # takes the messages of one session not handed over before


@dataclass
class LaneSlot:
    lane_id: str
    role: str
    task: str
    started: float
    step: int = 0
    last_tool: str = ""


class LanePool:
    """Thread-safe count of running model sessions with a cap the owner can change between wakes."""

    def __init__(self, cap: int) -> None:
        self._lock = threading.Lock()
        self._cap = cap
        self._slots: dict[str, LaneSlot] = {}
        self._ids = itertools.count(1)
        self._peak = 0

    def take_peak(self) -> int:
        """The most sessions that ran at once since the last take (for the speed record); starts counting again."""
        with self._lock:
            peak, self._peak = self._peak, len(self._slots)
            return peak

    def set_cap(self, cap: int) -> None:
        with self._lock:
            self._cap = cap

    @property
    def cap(self) -> int:
        return self._cap

    def try_acquire(self, role: str, task: str) -> LaneSlot | None:
        """A slot, or None when the cap is reached."""
        with self._lock:
            if len(self._slots) >= self._cap:
                return None
            slot = LaneSlot(f"L{next(self._ids)}", role, task[:200], time.time())
            self._slots[slot.lane_id] = slot
            self._peak = max(self._peak, len(self._slots))
            return slot

    def release(self, slot: LaneSlot) -> None:
        with self._lock:
            self._slots.pop(slot.lane_id, None)

    def in_use(self) -> int:
        with self._lock:
            return len(self._slots)

    def status(self) -> list[dict[str, object]]:
        with self._lock:
            return [asdict(slot) for slot in self._slots.values()]


class ToolRunner(Protocol):
    finished: FinishReport | None

    def schemas(self) -> list[dict[str, object]]: ...

    def call(self, name: str, arguments: str) -> str: ...


@dataclass(frozen=True)
class SessionLimits:
    max_steps: int
    timeout_s: float
    compact_tokens: int  # the configured threshold; a smaller context window lowers it (Session._threshold)
    keep_messages: int
    head_messages: int = 2
    reply_tokens: int = 0  # the most tokens one reply may write (model.max_tokens), kept free in the window
    min_headroom: int = 0  # the least room kept for one step's growth: the largest tool result, in tokens


@dataclass
class SessionProgress:
    """How far one session is: steps used of max_steps and when it must end on the session's own clock. The session
    keeps it current (clock included); the finish gate reads it to tell whether a refusal still leaves room to fix
    anything."""

    max_steps: int
    steps: int = 0
    deadline: float = math.inf
    clock: Callable[[], float] = time.monotonic

    def steps_left(self) -> int:
        return self.max_steps - self.steps

    def seconds_left(self) -> float:
        return self.deadline - self.clock()


@dataclass(frozen=True)
class SessionOutcome:
    finish: FinishReport | None
    end_reason: str
    steps: int
    compactions: int
    last_text: str

    def ending(self) -> str:
        """How the session ended, in plain words, when it did not end with finish ("" when it did)."""
        if self.end_reason == "finish":
            return ""
        plain = {
            "max_steps": f"it used all {self.steps} of its steps without calling finish",
            TIMEOUT_END: f"its time ran out after {self.steps} steps, before it called finish",
            CANCELLED_END: "the wake ended while it still worked",
            "text without a tool call after a reminder": "it wrote text without a tool call twice in a row, so the core stopped it",
        }
        if self.end_reason.startswith(REPEAT_PREFIX):
            return f"the core stopped it after {self.steps} steps: {self.end_reason}"
        return plain.get(self.end_reason, self.end_reason)


def mind_absent(row: Mapping[str, object]) -> bool:
    """Whether the mind was absent for a wake, by its history row (or the same facts of its main session): the
    session did not end by its own doing (finish, the step limit, the repeat guard, text without a tool call) but
    by time, by the node not answering or by the wake being cancelled, and it got almost nothing done (fewer than
    ABSENT_STEPS steps). A long wake that merely ran out of time is not absent. One rule for every reader: self-tuning
    takes no sample from such a wake, an exam it held stays open, an exam graded in it is voided.
    The organism can end a wake by time after one step itself (one long command), so a row is judged by what only the
    core measures: more than ABSENT_SHARE of the wake's wall time went into model calls the node never answered
    (unanswered_s), and more of it than into tool calls (tool_s).
    Rows from older builds, without unanswered_s, are judged by end_reason and steps alone; a row without those is
    never absent."""
    reason, steps = row.get("end_reason"), row.get("steps")
    if not isinstance(reason, str) or not isinstance(steps, int) or isinstance(steps, bool):
        return False
    ended_from_outside = reason in (TIMEOUT_END, CANCELLED_END) or reason.startswith(SILENT_END)
    if not ended_from_outside or steps >= ABSENT_STEPS:
        return False
    if "unanswered_s" not in row:
        return True
    unanswered, wall, tools = row.get("unanswered_s"), row.get("wall_s"), row.get("tool_s", 0.0)
    if not (_is_number(unanswered) and _is_number(wall) and _is_number(tools)):
        return False
    return unanswered > ABSENT_SHARE * wall and unanswered > tools  # type: ignore[operator]


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _one_line(text: str, limit: int) -> str:
    """text on one line, whitespace runs made one space, cut to limit characters."""
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[:limit - 3] + "..."


def call_digest(arguments: str, limit: int = FLIGHT_ARGS_CHARS) -> str:
    """A call's arguments, short enough to log: the JSON as written when it fits, else its start and a hash of the
    whole, so two long calls that differ only at the end still read differently."""
    flat = _one_line(arguments, len(arguments) + 1)
    if len(flat) <= limit:
        return flat
    digest = hashlib.sha256(arguments.encode("utf-8", errors="replace")).hexdigest()[:10]
    return f"{flat[:limit - 16]}... #{digest}"


def result_kind(result: str) -> str:
    """refused, error or ok: how a tool result starts tells."""
    return "refused" if result.startswith("REFUSED") else "error" if result.startswith("ERROR") else "ok"


def _call_key(name: str, arguments: str, result: str) -> tuple[str, str, str]:
    """What makes two calls the same: the tool, the arguments read as JSON (key order ignored) and the result with
    the core's own times taken out (core.tools.steady_result). wait_lanes keeps how long each lane has run: that is
    a lane still working, not noise, so polling a live lane never counts as a repeat."""
    try:
        normal = json.dumps(json.loads(arguments), sort_keys=True, ensure_ascii=False)
    except ValueError:
        normal = arguments
    return name, normal, hashlib.sha256(steady_result(result).encode("utf-8", errors="replace")).hexdigest()


@dataclass
class RepeatGuard:
    """Counts the same call with the same result in a row: one call over and over, or two in strict alternation.
    Calls that repeat with a changing result (polling, reading on) never count."""

    recent: list[tuple[str, str, str]] = field(default_factory=list)  # the last two calls' keys
    period: int = 0  # 1 or 2 while a repeat runs, 0 when none does
    run: int = 0  # calls in the repeating run, the first of them included
    warned: bool = False
    names: list[str] = field(default_factory=list)  # tool and digest of the last two calls, for the end reason

    def see(self, name: str, arguments: str, result: str) -> int:
        """Count one call; returns how many times in a row the repeating call (or pair) came, 1 when it is new."""
        key = _call_key(name, arguments, result)
        period = next((step for step in REPEAT_PERIODS if len(self.recent) >= step and self.recent[-step] == key), 0)
        if period and period == self.period:
            self.run += 1
        else:
            self.period, self.run, self.warned = period, period + 1 if period else 1, False
        self.recent = [*self.recent[-1:], key]
        self.names = [*self.names[-1:], f"{name} {call_digest(arguments, 80)}"]
        return self.run // self.period if self.period else 1

    def seen(self) -> dict[str, object]:
        """The last call as session_watch sees it: its tool, its canonical arguments, the digest of its result."""
        name, arguments, digest = self.recent[-1]
        return {"tool": name, "args": call_digest(arguments, 80), "result": f"sha256:{digest}"}

    def described(self, times: int) -> str:
        """The end reason for a repeat that went on."""
        if self.period == 2:
            return f"{REPEAT_PREFIX}s: {self.names[0]} and {self.names[1]} alternated with the same results {times} times in a row"
        return f"{REPEAT_PREFIX}: {self.names[-1]} gave the same result {times} times in a row"


class FlightRecorder:
    """state/flight.jsonl: one short line per step of every session (main and lanes) of the last FLIGHT_WAKES wakes.

    Append only while a wake runs; the wakes kept are trimmed once, when a wake begins. Past half of max_bytes the
    file moves to flight.1.jsonl (one older file kept), so both together stay under max_bytes. Lines are capped
    excerpts only. An unreadable or corrupt file is never an error: bad lines are skipped, a file that cannot be
    read starts over. Thread safe: lanes write from their own threads.
    """

    def __init__(self, path: Path, max_bytes: int) -> None:
        self._path = path
        self._older = path.with_suffix(".1.jsonl")
        self._max_bytes = max_bytes
        self._lock = threading.Lock()
        self._wake = 0
        self._size: int | None = None
        self._failed = False

    def begin_wake(self, wake: int) -> None:
        """Start recording wake; keep only the lines of the FLIGHT_WAKES - 1 wakes before it."""
        with self._lock:
            self._wake = wake
            kept = [line for line in self._rows() if wake - FLIGHT_WAKES < _row_wake(line) < wake]
            text = "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in kept)
            try:
                self._path.parent.mkdir(parents=True, exist_ok=True)
                self._path.write_text(text, encoding="utf-8")
                self._older.unlink(missing_ok=True)
                self._size = len(text.encode("utf-8"))
            except OSError as error:
                log.warning("the flight recorder could not start wake %d in %s (%s); it tries again at the next step", wake, self._path, error)
                self._size = None

    def session(self, name: str) -> StepWriter:
        """The step writer for one session of the current wake."""
        origin = (self._wake, name)
        return lambda step, tool, arguments, result: self._append(_step_row(origin, step, tool, arguments, result))

    def lines(self, wake: int, session: str, count: int) -> list[str]:
        """The last count steps of one session, as readable lines."""
        return self.lines_of([wake], session, count)[wake]

    def lines_of(self, wakes: list[int], session: str, count: int) -> dict[int, list[str]]:
        """The last count steps of the named session in each of wakes, reading the files once."""
        with self._lock:
            rows = [row for row in self._rows() if _row_wake(row) in wakes and row.get("session") == session]
        if count <= 0:
            return {wake: [] for wake in wakes}
        return {wake: [_readable(row) for row in rows if _row_wake(row) == wake][-count:] for wake in wakes}

    def calls_of(self, wake: int, session: str) -> list[tuple[str, str]]:
        """The tool and the arguments (as recorded) of every step of one session of wake, in order; results left out."""
        with self._lock:
            rows = [row for row in self._rows() if _row_wake(row) == wake and row.get("session") == session]
        return [(str(row.get("tool", "")), str(row.get("args", ""))) for row in rows]

    def _append(self, row: dict[str, object]) -> None:
        line = (json.dumps(row, ensure_ascii=False) + "\n").encode("utf-8")
        with self._lock:
            try:
                self._rotate_when_full(len(line))
                with self._path.open("ab") as handle:
                    handle.write(line)
                self._size = (self._size or 0) + len(line)
                self._failed = False
            except OSError as error:
                if not self._failed:
                    log.warning("the flight recorder could not write %s (%s); the session goes on", self._path, error)
                self._failed, self._size = True, None

    def _rotate_when_full(self, adding: int) -> None:
        if self._size is None:
            self._size = self._path.stat().st_size if self._path.is_file() else 0
        if self._size + adding <= self._max_bytes // 2:
            return
        if self._path.is_file():
            self._path.replace(self._older)
        self._size = 0

    def _rows(self) -> list[dict[str, object]]:
        rows: list[dict[str, object]] = []
        for path in (self._older, self._path):
            try:
                text = path.read_text(encoding="utf-8", errors="replace") if path.is_file() else ""
            except OSError as error:
                log.warning("the flight recorder could not read %s (%s); its lines are skipped", path, error)
                continue
            rows.extend(row for row in map(_parsed_row, text.splitlines()) if row is not None)
        return rows


class TrajectoryRecorder:
    """Every message of every session of a wake, appended to state/trajectories/wake-<n>.jsonl as it comes, then
    gzipped behind a summary row when the wake ends. Thread safe."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder
        self._lock = threading.Lock()
        self._wake = 0

    def _open_file(self, wake: int) -> Path:
        return self._folder / f"wake-{wake:06d}.jsonl"

    def begin_wake(self, wake: int) -> None:
        """Compress what a crash left open (marked interrupted), then start wake's file empty."""
        with self._lock:
            self._wake = wake
            try:
                for left in self._folder.glob("wake-*.jsonl"):
                    self._pack(left, int(left.stem.split("-")[1]), {"interrupted": True})
                self._folder.mkdir(parents=True, exist_ok=True)
                self._open_file(wake).write_bytes(b"")
            except (OSError, ValueError) as error:
                log.warning("the trajectory of wake %d could not start in %s (%s); it is tried at the next step", wake, self._folder, error)

    def session(self, name: str) -> TranscriptWriter:
        return lambda messages: self._add(name, messages)

    def _add(self, name: str, messages: list[Message]) -> None:
        lines = "".join(json.dumps({"kind": "message", "session": name, "message": message}, ensure_ascii=False, default=str) + "\n"
                        for message in messages)
        with self._lock:
            self._folder.mkdir(parents=True, exist_ok=True)
            with self._open_file(self._wake).open("a", encoding="utf-8") as handle:
                handle.write(lines)

    def save(self, summary: dict[str, object], max_bytes: int) -> Path:
        """Gzip the wake's file behind its summary row, then drop the oldest files past max_bytes. Raises OSError."""
        with self._lock:
            source = self._open_file(self._wake)
            if not source.is_file():
                self._folder.mkdir(parents=True, exist_ok=True)
                source.write_bytes(b"")
            path = self._pack(source, self._wake, summary)
        self._hold_to(max_bytes, path)
        return path

    def _pack(self, source: Path, wake: int, summary: dict[str, object]) -> Path:
        path = self._folder / f"{time.strftime('%Y%m%d-%H%M%S')}-wake-{wake:06d}{TRAJECTORY_SUFFIX}"
        partial = path.with_name(path.name + ".part")
        with gzip.open(partial, "wt", encoding="utf-8") as packed, source.open(encoding="utf-8") as lines:
            packed.write(json.dumps({"kind": "wake", "wake": wake, **summary}, ensure_ascii=False, default=str) + "\n")
            for line in lines:
                packed.write(line)
        os.replace(partial, path)
        source.unlink()
        return path

    def _hold_to(self, max_bytes: int, newest: Path) -> None:
        for stale in self._folder.glob(f"*{TRAJECTORY_SUFFIX}.part"):
            stale.unlink(missing_ok=True)
        files = sorted(self._folder.glob(f"*{TRAJECTORY_SUFFIX}"))
        total = sum(path.stat().st_size for path in files)
        for path in files:
            if total <= max_bytes or path == newest:
                return
            total -= path.stat().st_size
            path.unlink()
            log.info("trajectory %s dropped: the saved wakes were over the owner's cap of %d bytes", path.name, max_bytes)


def _step_row(origin: tuple[int, str], step: int, tool: str, arguments: str, result: str) -> dict[str, object]:
    """One recorder line: origin is the wake and the session's name; everything else is a capped excerpt."""
    wake, session = origin
    return {"wake": wake, "session": session, "step": step, "tool": _one_line(tool, FLIGHT_TOOL_CHARS),
            "args": call_digest(arguments), "outcome": result_kind(result), "result": _one_line(result, FLIGHT_RESULT_CHARS)}


def _parsed_row(line: str) -> dict[str, object] | None:
    try:
        row = json.loads(line)
    except ValueError:
        return None
    return row if isinstance(row, dict) else None


def _row_wake(row: dict[str, object]) -> int:
    wake = row.get("wake")
    return wake if isinstance(wake, int) and not isinstance(wake, bool) else -1


def _readable(row: dict[str, object]) -> str:
    return f"step {row.get('step')} {row.get('tool')} {row.get('args')} -> {row.get('outcome')}: {row.get('result')}"


def session_messages(system: str, user: str) -> list[Message]:
    """The head every session starts from: the fixed core prompt, then the core-built context."""
    return [{"role": "system", "content": system}, {"role": "user", "content": user}]


_windows_said: set[int] = set()  # context windows already reported as too small, so each is logged once
_windows_lock = threading.Lock()


def _say_window_too_small(window: int, reply_tokens: int, headroom: int, configured: int) -> None:
    with _windows_lock:
        if window in _windows_said:
            return
        _windows_said.add(window)
    log.warning(
        "the model's context window is %d tokens, too small for one reply of %d tokens (max_tokens) plus %d tokens of "
        "room for a tool result. Compaction keeps its configured threshold of %d tokens. Lower max_tokens or the tool "
        "output caps (read_cap_chars, output_cap_chars), or serve the model with a larger context window.",
        window, reply_tokens, headroom, configured,
    )


def _chars(messages: list[Message]) -> int:
    """The size of a message list in characters, as it is sent."""
    return len(json.dumps(messages, ensure_ascii=False, default=str))


def compact_messages(messages: list[Message], summary: str, head: int, keep: int) -> list[Message]:
    """head messages + summary + the last `keep` messages, moved back so no tool result loses its call."""
    start = max(head, len(messages) - keep)
    while head < start < len(messages) and messages[start].get("role") == "tool":
        start -= 1
    return [*messages[:head], {"role": "user", "content": SUMMARY_PREFIX + summary}, *messages[start:]]


class Session:
    """One mind's tool loop. cancel, when given, is the wake's cancel event: once set the loop ends."""

    def __init__(
        self, client: ModelClient, tools: ToolRunner, messages: list[Message], limits: SessionLimits, *,
        energy: EnergyMeter, slot: LaneSlot | None = None, clock: Callable[[], float] = time.monotonic,
        cancel: threading.Event | None = None, progress: SessionProgress | None = None, recorder: StepWriter | None = None,
        watch: NodeObserver | None = None, host: PolicyHost | None = None, transcript: TranscriptWriter | None = None,
    ) -> None:
        """progress, when given, is kept current with the steps used, the deadline and this session's clock.
        recorder, when given, gets one line per tool call and per reply without one (FlightRecorder.session).
        transcript, when given, gets every message once, after the step that made it.
        watch, when given, is the wake's disruption detector every model call of this session reports to.
        host, when given, is the way to the cortex: its session_watch is asked after every tool call."""
        self._client = client
        self._tools = tools
        self.messages = messages
        self._limits = limits
        self._energy = energy
        self._slot = slot
        self._clock = clock
        self._cancel = cancel
        self._keep = limits.keep_messages
        self._compacted_last_step = False
        self._compactions = 0
        self._chars_per_token = float(CHARS_PER_TOKEN)
        self._sent_chars = 0  # characters of the last request, to measure characters per token from its usage
        self._last_prompt: int | None = None
        self._growth = 0  # the largest growth in prompt tokens between two consecutive replies
        self.progress = progress or SessionProgress(limits.max_steps)
        self._recorder = recorder
        self._repeats = RepeatGuard()
        self._repeat_end = ""  # the end reason once the repeat guard or session_watch ends the session
        self._host = host
        self._seen: deque[dict[str, object]] = deque(maxlen=WATCH_CALLS)
        self._watch = watch
        self._transcript = transcript
        self._transcribed = 0  # messages[:_transcribed] were handed to the transcript already

    def run(self) -> SessionOutcome:
        started = self._clock()
        self.progress.clock, self.progress.deadline = self._clock, started + self._limits.timeout_s
        try:
            with cancel_scope(self._cancel), deadline_scope(time.monotonic() + self._limits.timeout_s), watch_scope(self._watch):
                return self._loop(started + self._limits.timeout_s)
        finally:
            self._energy.add_seconds(self._clock() - started)
            self._transcribe()

    def _stop_reason(self, deadline: float) -> str:
        if self._cancel is not None and self._cancel.is_set():
            return CANCELLED_END
        return TIMEOUT_END if self._clock() >= deadline else ""

    def _loop(self, deadline: float) -> SessionOutcome:
        steps, reminded, last_text, end = 0, False, "", "max_steps"
        while steps < self._limits.max_steps:
            reply, stop = self._next_reply(deadline)
            if reply is None:
                end = stop
                break
            steps += 1
            self.progress.steps = steps
            if self._slot:
                self._slot.step = steps
            self.messages.append(reply.as_message())
            last_text = reply.content or last_text
            ended = self._step(reply, steps, reminded)
            self._transcribe()
            if ended:
                end = ended
                break
            reminded = not reply.tool_calls
            self._maybe_compact(self._prompt_tokens(reply))
        return SessionOutcome(self._tools.finished, end, steps, self._compactions, last_text)

    def _step(self, reply: ModelReply, step: int, reminded: bool) -> str:
        """Act on one reply: run its calls, or remind once of the tools. The end reason when the session ends here."""
        if reply.tool_calls:
            self._run_calls(reply.tool_calls, step)
            return "finish" if self._tools.finished else self._repeat_end
        self._record(step, NO_TOOL_CALL, "", reply.content or "")
        if reminded:
            return "text without a tool call after a reminder"
        self.messages.append({"role": "user", "content": REMINDER})
        return ""

    def _next_reply(self, deadline: float) -> tuple[ModelReply | None, str]:
        """The next step's reply, or None and why the session ends: its wake ended, its time is over, or the node
        never answered."""
        stop = self._stop_reason(deadline)
        if stop:
            return None, stop
        try:
            return self._complete(self._tools.schemas()), ""
        except SessionTimeUp:
            return None, TIMEOUT_END
        except CallCancelled:
            return None, CANCELLED_END
        except ModelNodeSilent as silent:
            log.warning("session ends: %s", silent)
            return None, f"{SILENT_END}: {silent}"

    def _complete(self, tools: list[dict[str, object]] | None) -> ModelReply:
        """One step's model call. A prompt over the node's context window is compacted and sent once more."""
        try:
            return self._sent(tools)
        except ContextOverflow as overflow:
            log.warning("the prompt did not fit the model's context window (%s); compacting and sending it once more", overflow)
            self._keep //= 2
            self._compact()
            self._compacted_last_step = True
            return self._sent(tools)

    def _sent(self, tools: list[dict[str, object]] | None) -> ModelReply:
        self._sent_chars = _chars(self.messages)
        return self._counted(self.messages, tools)

    def _prompt_tokens(self, reply: ModelReply) -> int:
        """The prompt size to judge compaction by: the node's usage when it reports one (which also measures the
        characters per token), else an estimate from the characters of the messages now. Tracks the growth."""
        if reply.prompt_tokens:
            self._chars_per_token = max(1.0, self._sent_chars / reply.prompt_tokens)
            tokens = reply.prompt_tokens
        else:
            tokens = int(_chars(self.messages) / self._chars_per_token)
        if self._last_prompt is not None:
            self._growth = max(self._growth, tokens - self._last_prompt)
        self._last_prompt = tokens
        return tokens

    def _threshold(self) -> int:
        """The configured threshold, lowered to what the node's context window holds: the window less one full
        reply and the headroom (the largest growth seen, never under min_headroom). A window that cannot hold even
        that keeps the configured threshold: compacting could never make room, so it is said once instead."""
        configured = self._limits.compact_tokens
        window = getattr(self._client, "context_window", None)
        if not isinstance(window, int) or isinstance(window, bool) or window <= 0:
            return configured
        headroom = max(self._limits.min_headroom, self._growth)
        room = window - self._limits.reply_tokens - headroom
        if room <= 0:
            _say_window_too_small(window, self._limits.reply_tokens, headroom, configured)
            return configured
        return min(configured, room)

    def _counted(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        """One model call, counted in the energy account with the tokens it produced and the time no answer came
        back for: the whole call when it ended without one (the node silent, the session's time or the wake over),
        else the call less its answering attempt (failed and cut attempts, their backoff, waits on a busy node)."""
        self._energy.add_call()
        started = self._clock()
        try:
            reply = self._client.complete(messages, tools)
        except (CallCancelled, ModelNodeSilent):
            self._energy.add_unanswered(self._clock() - started)
            raise
        took = self._clock() - started
        self._energy.add_unanswered(took - (reply.seconds if reply.seconds is not None else took))
        self._energy.add_tokens(reply.completion_tokens or 0)
        return reply

    def _run_calls(self, calls: list[ToolCall], step: int) -> None:
        for call in calls:
            if self._slot:
                self._slot.last_tool = call.name
            result = self._answer(call)
            self._record(step, call.name, call.arguments, result)
            note = self._repeat_note(call, result, step)
            self.messages.append({"role": "tool", "tool_call_id": call.id, "content": result + note})

    def _repeat_note(self, call: ToolCall, result: str, step: int) -> str:
        """The core's line after a call: session_watch's warning, or "" (also when it ends the session after this
        reply). The kernel's repeat guard ends the session at REPEAT_END_AT whatever session_watch said, and honours a
        warning only once a repeating run, from its WATCH_FROM_TIMES-th call; a note in the cortex's words opens with
        WATCH_NOTE_LABEL, the kernel's own warning (DEFAULT_WARNING) with nothing."""
        guard = self._repeats
        times = guard.see(call.name, call.arguments, result)
        self._seen.append(guard.seen())
        if times >= REPEAT_END_AT:
            self._end_for_repeats(guard.described(times))
            return ""
        verdict = self._watched(step)
        if verdict["action"] == "end":
            reason = str(verdict["reason"]) or "no reason given"
            self._end_for_repeats(reason if reason.startswith(REPEAT_PREFIX) else f"{REPEAT_PREFIX}s, as session_watch saw them: {reason}")
            return ""
        if verdict["action"] != "warn" or guard.warned or times < WATCH_FROM_TIMES:
            return ""
        guard.warned = True
        note = str(verdict["note"])
        return "\n\n" + (note if DEFAULT_WARNING.startswith(note) else WATCH_NOTE_LABEL + note)

    def _watched(self, step: int) -> dict[str, object]:
        """session_watch's verdict on the latest call, validated and clamped by the contract; go with no host."""
        if self._host is None:
            return {"action": "go", "note": "", "reason": ""}
        payload = {"calls": list(self._seen), "step": step, "warned": self._repeats.warned, "step_floor": WATCH_STEP_FLOOR,
                   "note_cap": WATCH_NOTE_CHARS}
        return self._host.call("session_watch", payload).output

    def _end_for_repeats(self, reason: str) -> None:
        self._repeat_end = reason
        log.warning("session ends: %s", reason)

    def _record(self, step: int, tool: str, arguments: str, result: str) -> None:
        """One flight recorder line; a recorder that fails never stops the session."""
        if self._recorder is None:
            return
        try:
            self._recorder(step, tool, arguments, result)
        except Exception:  # the recorder is a witness, never a cause of failure
            log.exception("the flight recorder failed on step %d", step)

    def _transcribe(self) -> None:
        fresh, self._transcribed = self.messages[self._transcribed:], len(self.messages)
        self._hand_over(fresh)

    def _hand_over(self, messages: list[Message]) -> None:
        """Messages to the transcript; a transcript that fails never stops the session."""
        if self._transcript is None or not messages:
            return
        try:
            self._transcript(messages)
        except Exception:  # the transcript is a witness, never a cause of failure
            log.exception("the wake's trajectory could not take %d messages; the session goes on", len(messages))

    def _answer(self, call: ToolCall) -> str:
        """The tool result text for one call. Never raises: a malformed call or a crashing tool becomes text."""
        if call.problem:
            return f"ERROR: your tool call was malformed: {call.problem} Nothing ran; send the call again in the right form."
        started = self._clock()
        try:
            return self._tools.call(call.name, call.arguments)
        except Exception as error:  # the session survives anything a tool runner does
            log.exception("tool runner failed on %s", call.name)
            return f"ERROR: {call.name} failed with {type(error).__name__}: {error}. The core logged it; try another way."
        finally:
            self._energy.add_tool_seconds(self._clock() - started)

    def _maybe_compact(self, prompt_tokens: int) -> None:
        """Compact when over the threshold. If the last step compacted and the prompt is still over,
        keep half as many tail messages, and stop once nothing is left to drop."""
        threshold = self._threshold()
        if prompt_tokens < threshold:
            self._keep, self._compacted_last_step = self._limits.keep_messages, False
            return
        if self._compacted_last_step:
            if self._keep == 0:
                log.warning("prompt still over %d tokens with nothing left to compact; not compacting again", threshold)
                return
            self._keep //= 2
        self._compact()
        self._compacted_last_step = True

    def _compact(self) -> None:
        """Summarize, then keep the head, the summary and the last messages. A summary request that is over the
        context window or ends without an answer is replaced by a plain note from the core; a session whose wake
        ended or whose time is over then stops at its next step."""
        request = [*self.messages, {"role": "user", "content": SUMMARY_REQUEST}]
        try:
            summary = self._counted(request, None).content or "(no summary)"
        except ContextOverflow:
            summary = NO_SUMMARY.format(why="the session was over the model's context window")
        except (CallCancelled, ModelNodeSilent) as ended:
            summary = NO_SUMMARY.format(why=f"the model call for it ended early ({ended})")
        self._transcribe()
        summary_at = min(self._limits.head_messages, len(self.messages))  # where compact_messages puts the summary
        self.messages[:] = compact_messages(self.messages, summary, self._limits.head_messages, self._keep)
        self._transcribed = len(self.messages)
        self._hand_over([self.messages[summary_at]])  # the rest was handed over before
        self._compactions += 1
        self._last_prompt = None  # the next prompt is smaller by design: no growth to learn from it
        log.info("session compacted to %d messages (tail %d)", len(self.messages), self._keep)


class LaneFamily:
    """Every lane of one wake at any depth: the shared count, the wake's cancel event and deadline.

    end() runs at wake end, after the wake's toolboxes are closed: it waits a bounded time for every
    lane thread, then frees the slots of lanes still stuck in a model call (their tools are closed,
    so they can no longer change the body).
    """

    def __init__(self, pool: LanePool, cancel: threading.Event, deadline: float) -> None:
        self.pool = pool
        self.cancel = cancel
        self.deadline = deadline
        self._lock = threading.Lock()
        self._threads: dict[str, threading.Thread] = {}
        self._slots: dict[str, LaneSlot] = {}
        self.spawned = 0

    def add(self, slot: LaneSlot, thread: threading.Thread) -> None:
        with self._lock:
            self._threads[slot.lane_id] = thread
            self._slots[slot.lane_id] = slot
            self.spawned += 1

    def done(self, slot: LaneSlot) -> None:
        self.pool.release(slot)
        with self._lock:
            self._slots.pop(slot.lane_id, None)

    def running(self) -> int:
        """How many lanes of the wake, at any depth, are still running now."""
        with self._lock:
            return sum(thread.is_alive() for thread in self._threads.values())

    def progress_of(self, lane_id: str) -> str:
        """How far a running lane is, for wait_lanes: how long it has run and its step, so polling a lane that works
        never reads as the same result twice."""
        with self._lock:
            slot = self._slots.get(lane_id)
        if slot is None:
            return lane_id
        return f"{lane_id} (running {int(time.time() - slot.started)} s, step {slot.step})"

    def should_stop_waiting(self) -> bool:
        return self.cancel.is_set() or time.monotonic() >= self.deadline

    def end(self, join_timeout_s: float) -> int:
        """Join every lane at every depth (bounded), free every slot still held. Returns how many lanes ran."""
        deadline = time.monotonic() + join_timeout_s
        while True:
            with self._lock:
                alive = [thread for thread in self._threads.values() if thread.is_alive()]
            if not alive or time.monotonic() >= deadline:
                break
            alive[0].join(max(0.0, min(WAIT_TICK_S, deadline - time.monotonic())))
        with self._lock:
            stuck = list(self._slots.values())
            self._slots.clear()
        for slot in stuck:
            log.warning("lane %s is still in a model call at wake end; its slot is freed and its tools are closed", slot.lane_id)
            self.pool.release(slot)
        return self.spawned


class LaneRunner:
    """spawn_lane and wait_lanes for one session (the main wake or a lane). Lanes run in threads and
    report to the session that started them; every lane of the wake is counted in one LaneFamily.

    Finished threads are forgotten once their report is delivered, and at most max_reports
    undelivered reports are kept (oldest dropped first). wait returns early when the wake is
    cancelled or its deadline passes, so a parent never waits past its wake.
    """

    def __init__(
        self, pool: LanePool, make_session: Callable[[LaneSlot], Session], join_timeout_s: float, max_reports: int,
        *, family: LaneFamily | None = None,
    ) -> None:
        self._family = family or LaneFamily(pool, threading.Event(), float("inf"))
        self._make_session = make_session
        self._join_timeout_s = join_timeout_s
        self._max_reports = max_reports
        self._lock = threading.Lock()
        self._threads: dict[str, threading.Thread] = {}
        self._reports: OrderedDict[str, str] = OrderedDict()

    @property
    def family(self) -> LaneFamily:
        return self._family

    def spawn(self, role: str, task: str) -> str:
        if self._family.cancel.is_set():
            return "REFUSED: this wake has ended, so no lane starts any more."
        pool = self._family.pool
        slot = pool.try_acquire(role, task)
        if slot is None:
            return (
                f"REFUSED: all {pool.cap} lanes are in use (the main wake and every lane at any depth count). "
                "Call wait_lanes for running lanes to finish, then spawn again."
            )
        thread = threading.Thread(target=self._run, args=(slot,), name=f"lane-{slot.lane_id}", daemon=True)
        with self._lock:
            self._threads[slot.lane_id] = thread
        self._family.add(slot, thread)
        thread.start()
        return f"lane {slot.lane_id} started as {role}. Call wait_lanes for its report."

    def _run(self, slot: LaneSlot) -> None:
        try:
            outcome = self._make_session(slot).run()
            done = outcome.finish
            report = f"did: {done.did}\nexpect: {done.expect}\nnext: {done.next}" if done else (
                f"ended without finish ({outcome.end_reason}). Last words: {outcome.last_text[:1500]}"
            )
        except Exception as error:  # a lane failure is reported, never raised into the wake
            log.exception("lane %s failed", slot.lane_id)
            report = f"lane failed: {type(error).__name__}: {error}"
        finally:
            self._family.done(slot)
        with self._lock:
            self._reports[slot.lane_id] = f"[{slot.lane_id} {slot.role}] {report[:4000]}"
            while len(self._reports) > self._max_reports:
                self._reports.popitem(last=False)

    def wait(self, timeout_s: float) -> str:
        """Wait up to timeout_s for the lanes this session started; return every report not yet delivered."""
        deadline = time.monotonic() + max(0.0, timeout_s)
        for thread in self._snapshot_threads():
            while thread.is_alive() and time.monotonic() < deadline and not self._family.should_stop_waiting():
                thread.join(min(WAIT_TICK_S, max(0.0, deadline - time.monotonic())))
        with self._lock:
            reports = list(self._reports.values())
            self._reports.clear()
            self._threads = {lane: thread for lane, thread in self._threads.items() if thread.is_alive()}
            running = list(self._threads)
        tail = f"\nstill running: {', '.join(map(self._family.progress_of, running))}" if running else ""
        return ("\n\n".join(reports) or "no lane reports yet") + tail

    def join_all(self) -> int:
        """Called at wake end, after the wake's toolboxes are closed: see LaneFamily.end."""
        return self._family.end(self._join_timeout_s)

    def _snapshot_threads(self) -> list[threading.Thread]:
        with self._lock:
            return list(self._threads.values())
