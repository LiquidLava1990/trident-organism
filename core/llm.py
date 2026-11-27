"""Model client for any OpenAI-compatible model server (Ollama, LM Studio, llama.cpp, vLLM), polite to a shared node.

- The model id comes from GET /v1/models, never hardcoded: the entry the owner named (model.name), or the first
  one when no name is set. A name the server does not list fails the call with the names it does.
- Reasoning effort goes through chat_template_kwargs.reasoning_effort; "off" sends no chat_template_kwargs at all.
- Connect errors, 429 and 5xx back off exponentially (capped) and retry
  forever; only a shutdown request ends the wait.
- Before every call the node's Prometheus gauges are read and the call waits
  while running + waiting requests are at or above node_busy_ceiling, except
  that up to busy_floor_lanes calls of this client still run (the node floor),
  so shared load slows the organism and never stops it.
- Every reply carries the tokens it wrote and the seconds its call took, for
  the speed record; reachability is reported to on_reach after every attempt.
- Every call has a silence limit, a total deadline and a response size cap;
  passing any is retried like a network error. A chat call gets the time the
  measured pace allows (pace_scope, core.speed.Pace), never less than the
  model settings; a chat call cut by time is retried with twice the time,
  at most MAX_TIME_DOUBLINGS times, and the cut is reported to the pace.
  When the doublings are used up the call fails with ModelNodeSilent.
- No attempt gets more time than its session has left (deadline_scope):
  once that time is over the call ends with SessionTimeUp.
- The node's context window is the owner's model.context_tokens when set, else
  its /models entry's max_model_len when it reports one. A 400 that says the prompt is over that window raises
  ContextOverflow, so the session can compact and send it again.
- A wake runs its sessions inside cancel_scope(event): once the event is set,
  the node wait and the retry loop end with CallCancelled.
- Inside watch_scope(watch) every attempt is reported to the wake's disruption
  detector (core.node_watch.NodeWatch): an answer (a 429 included), a failed
  attempt (refused, reset, 5xx), an attempt cut at its full time (never one cut
  by its session's deadline) and a call that went silent, and every metrics
  read gives it the node's process start time. After a failed attempt the
  metrics are read again, so a restart is seen before the retry. The watch only
  suspects on these: probe() is the core's own look that confirms or clears it.
- answers() is the runner's probe after a disruption: one model list read and
  one tiny chat call, no retry.
- While an attempt runs, its watchdog asks should_stop every tick: a shutdown
  ends the attempt at once with ShutdownRequested. The runner's should_stop
  also touches the heartbeat, so a call keeps it fresh only while its attempt
  is within its time; a read stuck past that lets the heartbeat go stale.
"""

from __future__ import annotations

import http.client
import json
import logging
import random
import re
import socket
import threading
import time
import urllib.parse
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass, field
from typing import Protocol

from core.errors import ModelRequestError, SeedError, ShutdownRequested
from core.node_watch import NODE_DOWN, NODE_RESTARTED, NODE_UP
from core.settings import REASONING_OFF, ModelSettings

log = logging.getLogger("organism.llm")

LOAD_GAUGES = ("vllm:num_requests_running", "vllm:num_requests_waiting")
_GAUGE_LINE = re.compile(r"^(vllm:[a-z_]+)(?:\{[^}]*\})?\s+([0-9.eE+-]+)\s*$")
_START_LINE = re.compile(r"^process_start_time_seconds(?:\{[^}]*\})?\s+([0-9.eE+-]+)\s*$", re.M)  # the node process's start
PROBE_MAX_BYTES = 4_000_000
READ_CHUNK = 65536
INVALID_CALL_NAME = "invalid_tool_call"
WATCH_TICK_S = 0.25  # how often a running call looks at its deadline, its wake's cancel event and the shutdown flag
MAX_TIME_DOUBLINGS = 4  # a chat call cut by time gets at most 16 times its first time: a slow node is waited for, a dead one fails
MAX_CALL_S = 86400.0  # last resort: no attempt waits longer than a day, the longest any session may run
LEAST_ATTEMPT_S = 0.05  # an attempt clamped to its session's last moments still gets this much, so its socket stays valid
OFFERED_SHOWN = 20  # the most model names an error about a model the server does not offer lists
# How vLLM and other OpenAI-compatible servers word a prompt that is over the context window.
CONTEXT_OVERFLOW = re.compile(r"maximum context length|context length|context window|max_model_len|too many tokens|prompt is too long", re.I)
_scope = threading.local()


class CallCancelled(SeedError):
    """The wake that owns this model call was cancelled; the session ends without the reply."""


class SessionTimeUp(CallCancelled):
    """The session that owns this model call ran out of time; the session ends without the reply."""


class ModelNodeSilent(ModelRequestError):
    """A chat call was cut by time on every attempt, the doublings included: the node is down or overloaded."""


class ModelCallLimit(http.client.HTTPException):
    """A model call passed its total deadline or its response size cap. Retried like a network error."""


class ModelCallTimeout(ModelCallLimit):
    """A model call ran out of time: the node stayed silent too long, or the total time passed."""


class ContextOverflow(ModelRequestError):
    """The node refused the request because the prompt does not fit its context window. Compact, then send again."""


@dataclass(frozen=True)
class CallPace:
    """What one chat call may take, from the measured pace (core.speed.Pace), and who is told when an attempt is cut.
    on_cut gets the seconds the cut attempt ran and the time it had."""

    budget_s: float
    on_cut: Callable[[float, float], None] = lambda seconds, budget_s: None


@dataclass(frozen=True)
class CallTimes:
    """The silence limit and the total time of one call attempt, and how often they were doubled."""

    silence_s: float
    total_s: float
    doublings: int = 0

    def longer(self) -> CallTimes:
        """Twice the time (never past MAX_CALL_S), or the same once MAX_TIME_DOUBLINGS doublings were given."""
        if self.doublings >= MAX_TIME_DOUBLINGS:
            return self
        return CallTimes(min(MAX_CALL_S, self.silence_s * 2), min(MAX_CALL_S, self.total_s * 2), self.doublings + 1)

    def within(self, seconds: float | None) -> CallTimes:
        """These times, cut to the seconds the session has left (None: no session limit)."""
        if seconds is None:
            return self
        seconds = max(LEAST_ATTEMPT_S, seconds)
        return CallTimes(min(self.silence_s, seconds), min(self.total_s, seconds), self.doublings)


@contextmanager
def _scoped(name: str, value: object) -> Iterator[None]:
    previous = getattr(_scope, name, None)
    setattr(_scope, name, value)
    try:
        yield
    finally:
        setattr(_scope, name, previous)


def cancel_scope(cancel: threading.Event | None) -> AbstractContextManager[None]:
    """Model calls made by this thread inside the block end with CallCancelled once cancel is set."""
    return _scoped("cancel", cancel)


def pace_scope(pace: CallPace | None) -> AbstractContextManager[None]:
    """Chat calls made by this thread inside the block get pace.budget_s (never under the model settings) and report
    every cut to pace.on_cut."""
    return _scoped("pace", pace)


def deadline_scope(deadline: float | None) -> AbstractContextManager[None]:
    """Model calls made by this thread inside the block end with SessionTimeUp at deadline (time.monotonic): no
    attempt is given more time than is left."""
    return _scoped("deadline", deadline)


class NodeObserver(Protocol):
    """What a wake's disruption detector (core.node_watch.NodeWatch) is told about the node."""

    def saw_start(self, started: float) -> None: ...

    def answered(self) -> None: ...

    def failed(self, seconds: float) -> None: ...

    def cut(self, seconds: float = 0.0) -> None: ...

    def silent(self) -> None: ...


def watch_scope(watch: NodeObserver | None) -> AbstractContextManager[None]:
    """Model calls made by this thread inside the block report every attempt and every metrics read to watch."""
    return _scoped("watch", watch)


def _observer() -> NodeObserver | None:
    return getattr(_scope, "watch", None)


def _seconds_left() -> float | None:
    deadline = getattr(_scope, "deadline", None)
    return None if deadline is None else deadline - time.monotonic()


def _raise_if_cancelled() -> None:
    cancel = getattr(_scope, "cancel", None)
    if cancel is not None and cancel.is_set():
        raise CallCancelled("the wake ended while this model call was waiting; the call was dropped")
    left = _seconds_left()
    if left is not None and left <= 0:
        raise SessionTimeUp("this session's time is over, so its model call was dropped")


@dataclass(frozen=True)
class ToolCall:
    """One tool call. problem is non-empty when the model sent it malformed: it is answered, never run."""

    id: str
    name: str
    arguments: str
    problem: str = ""


@dataclass(frozen=True)
class ModelReply:
    content: str | None
    tool_calls: list[ToolCall] = field(default_factory=list)
    prompt_tokens: int | None = None
    completion_tokens: int | None = None  # tokens the model wrote, from usage
    seconds: float | None = None  # how long the successful attempt took, node wait and retries excluded

    def as_message(self) -> dict[str, object]:
        message: dict[str, object] = {"role": "assistant", "content": self.content or ""}
        if self.tool_calls:
            message["tool_calls"] = [
                {"id": call.id, "type": "function", "function": {"name": call.name, "arguments": call.arguments}}
                for call in self.tool_calls
            ]
        return message


class ModelClient(Protocol):
    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply: ...


class _Retryable(Exception):
    """Internal: a failure worth retrying after a backoff."""


class _Busy(_Retryable):
    """Internal: the node answered 429, too busy now. It is up: never a disruption."""


class _NodeDown(_Retryable):
    """Internal: the node did not answer at all: refused, reset, unreachable, or a 5xx."""


class _TimedOut(_NodeDown):
    """Internal: the attempt ran out of time; a chat call is retried with more."""


class _ServerError(_NodeDown):
    """Internal: the node answered with a 5xx."""


def _after_cut(times: CallTimes, seconds: float) -> CallTimes:
    """The times for the retry of a chat call cut by time, said in the log and reported to this thread's pace.
    Raises ModelNodeSilent once the doublings are used up: a node that answers slowly is waited for, a dead one not."""
    pace = getattr(_scope, "pace", None)
    if isinstance(pace, CallPace):
        pace.on_cut(seconds, times.total_s)
    if times.doublings >= MAX_TIME_DOUBLINGS:
        watch = _observer()
        if watch is not None:
            watch.silent()
        raise ModelNodeSilent(
            f"the model node gave no answer to this call in {MAX_TIME_DOUBLINGS + 1} attempts, the last one {times.total_s:.0f} s long. "
            "The call was dropped. Check that the node is up and not overloaded."
        )
    longer = times.longer()
    log.warning("the model call was cut after %.0f s (it had %.0f s); the same call is retried with twice the time, %.0f s",
                seconds, times.total_s, longer.total_s)
    return longer


def _refusal(status: int, data: bytes) -> ModelRequestError:
    """The error for a 4xx answer: ContextOverflow when a 400 says the prompt is over the context window."""
    if status == 400 and CONTEXT_OVERFLOW.search(data[:2000].decode("utf-8", errors="replace")):
        return ContextOverflow(f"the prompt does not fit the node's context window (HTTP 400): {data[:500]!r}. Compact the session and send it again.")
    return ModelRequestError(f"model endpoint refused the request (HTTP {status}): {data[:500]!r}. The request is malformed or too large.")


def _attempt_failure(error: OSError | http.client.HTTPException) -> _Retryable:
    """How an attempt that got no usable answer is retried: cut by time, over a cap (the node answered), or the node
    not reached at all (refused, reset, unreachable)."""
    if isinstance(error, ModelCallTimeout):
        return _TimedOut(str(error))
    if isinstance(error, ModelCallLimit):
        return _Retryable(f"{type(error).__name__}: {error}")
    return _NodeDown(f"{type(error).__name__}: {error}")


def _status_problem(status: int, data: bytes) -> Exception | None:
    """The error an HTTP status stands for: 429 busy (retried, the node is up), 5xx down (retried), another 4xx a
    refusal (ContextOverflow or ModelRequestError); None for a success."""
    if status == 429:
        return _Busy(f"HTTP {status}")
    if status >= 500:
        return _ServerError(f"HTTP {status}")
    return _refusal(status, data) if status >= 400 else None


def _json_object(data: bytes) -> dict[str, object]:
    """The answer as a JSON object; anything else is retried."""
    try:
        parsed = json.loads(data)
    except ValueError as error:
        raise _Retryable(f"unparseable response: {data[:200]!r}") from error
    if not isinstance(parsed, dict):
        raise _Retryable(f"the response is not a JSON object: {data[:200]!r}")
    return parsed


def _window_of(entry: dict[str, object]) -> int | None:
    """max_model_len from one /models entry, or None when it is absent or not a positive number."""
    value = entry.get("max_model_len")
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        return None
    return int(value)


def _model_entries(raw: dict[str, object]) -> list[dict[str, object]]:
    """The entries of a /models answer that carry an id, in the server's order."""
    models = raw.get("data")
    return [entry for entry in models if isinstance(entry, dict) and entry.get("id")] if isinstance(models, list) else []


def _not_offered(name: str, base_url: str, entries: list[dict[str, object]]) -> ModelRequestError:
    """The error for a model name the server does not list, naming at most OFFERED_SHOWN of those it does."""
    ids = [str(entry["id"]) for entry in entries]
    shown = ", ".join(ids[:OFFERED_SHOWN]) + (f" and {len(ids) - OFFERED_SHOWN} more" if len(ids) > OFFERED_SHOWN else "")
    return ModelRequestError(
        f"the model server at {base_url} does not offer the model {name!r}; it offers {shown}. "
        "Pick one of these under Settings, Model, or leave the model empty to use the first one it offers."
    )


class NodeFloor:
    """Counts this client's model calls in flight. While the node is busy, a call may still start as long as fewer
    than floor calls are in flight; beyond the floor it waits. An idle node admits every call."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._in_flight = 0

    @property
    def in_flight(self) -> int:
        with self._lock:
            return self._in_flight

    def try_enter(self, busy: bool, floor: int) -> bool:
        with self._lock:
            if busy and self._in_flight >= floor:
                return False
            self._in_flight += 1
            return True

    def leave(self) -> None:
        with self._lock:
            self._in_flight = max(0, self._in_flight - 1)


class _Watchdog:
    """Shuts the connection's socket down when the call's total deadline passes, the wake that owns the call is
    cancelled or should_stop says the runner shuts down, so no read can outlive any of them and a cancelled lane
    never holds the node. should_stop is asked every tick until the deadline and never after it: the runner's
    should_stop touches the heartbeat, so a read stuck past its deadline lets the heartbeat go stale."""

    def __init__(
        self, connection: http.client.HTTPConnection, seconds: float, wake_cancel: threading.Event | None,
        should_stop: Callable[[], bool] | None = None,
    ) -> None:
        self._connection = connection
        self._deadline = time.monotonic() + seconds
        self._wake_cancel = wake_cancel
        self._should_stop = should_stop or (lambda: False)
        self._done = threading.Event()
        self.expired = False
        self.cancelled = False
        self.shutdown = False
        threading.Thread(target=self._watch, name="model-call-watchdog", daemon=True).start()

    def _watch(self) -> None:
        while not self._done.wait(min(WATCH_TICK_S, max(0.0, self._deadline - time.monotonic()))):
            reason = self._reason_to_stop()
            if reason:
                setattr(self, reason, True)
                self._shut()
                return

    def _reason_to_stop(self) -> str:
        """The flag to raise this tick ("cancelled", "shutdown", "expired"), or "" to go on watching."""
        if self._wake_cancel is not None and self._wake_cancel.is_set():
            return "cancelled"
        if time.monotonic() >= self._deadline:
            return "expired"
        return "shutdown" if self._should_stop() else ""

    def _shut(self) -> None:
        """Shut the socket down and really close it. On Windows shutdown alone never wakes a read blocked on a
        silent node, and sock.close() waits for the response's file object, so the handle is detached and
        closed on its own."""
        sock = self._connection.sock
        if sock is None:
            return
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
        handle = sock.detach()
        if handle == -1:
            return
        try:
            socket.socket(fileno=handle).close()
        except OSError as error:  # the call ended on its own in the meantime
            log.debug("model call socket already gone: %s", error)

    def cancel(self) -> None:
        self._done.set()

    def stopped_call(self, total_s: float) -> Exception | None:
        """Why the watchdog ended the call, as the error to raise, or None when it did not."""
        if self.cancelled:
            return CallCancelled("the wake ended while this model call was running; the connection was closed")
        if self.shutdown:
            return ShutdownRequested("shutdown requested while a model call was running; the connection was closed")
        if self.expired:
            return ModelCallTimeout(f"the call passed its total deadline of {total_s:g} s and was dropped")
        return None


def _read_capped(response: http.client.HTTPResponse, max_bytes: int) -> bytes:
    declared = response.getheader("Content-Length")
    if declared and declared.isdigit() and int(declared) > max_bytes:
        raise ModelCallLimit(f"the response declares {declared} bytes, over the cap of {max_bytes}. Lower max_tokens or raise max_response_bytes.")
    chunks: list[bytes] = []
    total = 0
    while chunk := response.read(READ_CHUNK):
        total += len(chunk)
        if total > max_bytes:
            raise ModelCallLimit(f"the response passed the cap of {max_bytes} bytes and was dropped. Lower max_tokens or raise max_response_bytes.")
        chunks.append(chunk)
    return b"".join(chunks)


def _exchange(
    connection: http.client.HTTPConnection, method: str, path: str, payload: bytes | None, *, read_timeout_s: float, max_bytes: int,
) -> tuple[int, bytes]:
    """Send the request and read the capped answer on a connected socket. Silence past read_timeout_s is a
    ModelCallTimeout: the node was reached and did not answer in time."""
    connection.sock.settimeout(read_timeout_s)
    try:
        connection.request(method, path, body=payload, headers={"Content-Type": "application/json"})
        response = connection.getresponse()
        return response.status, _read_capped(response, max_bytes)
    except TimeoutError as error:
        raise ModelCallTimeout(f"the node stayed silent for {read_timeout_s:g} s and the call was dropped") from error


def _request(
    method: str, url: str, payload: bytes | None, *, connect_timeout_s: float, read_timeout_s: float,
    deadline_s: float | None = None, max_bytes: int = PROBE_MAX_BYTES, should_stop: Callable[[], bool] | None = None,
) -> tuple[int, bytes]:
    """One HTTP call bounded per receive (read_timeout_s), in total (deadline_s) and in size (max_bytes). It ends at
    once with CallCancelled when this thread's wake is cancelled and with ShutdownRequested when should_stop says so."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "http" or not parts.hostname or parts.username or parts.password:
        raise ModelRequestError(f"{url!r} is not a plain http://host:port URL. Fix model.base_url in config or the options.")
    total_s = deadline_s if deadline_s is not None else connect_timeout_s + read_timeout_s
    connection = http.client.HTTPConnection(parts.hostname, parts.port or 80, timeout=connect_timeout_s)
    watchdog = _Watchdog(connection, total_s, getattr(_scope, "cancel", None), should_stop)
    try:
        connection.connect()  # a connect timeout stays a plain network error: the node was not reached
        path = parts.path + (f"?{parts.query}" if parts.query else "")
        status, data = _exchange(connection, method, path, payload, read_timeout_s=read_timeout_s, max_bytes=max_bytes)
        stopped = watchdog.stopped_call(total_s)
        if stopped is not None:  # a shut-down socket can look like a clean end of the body
            raise stopped
        return status, data
    except (OSError, http.client.HTTPException) as error:
        stopped = watchdog.stopped_call(total_s)
        if isinstance(stopped, (CallCancelled, ShutdownRequested)) or (stopped is not None and not isinstance(error, ModelCallLimit)):
            raise stopped from error
        raise
    finally:
        watchdog.cancel()
        connection.close()


def probe_url(url: str, timeout_s: float) -> dict[str, object]:
    """One GET for doctor: reachable, status and the first bytes, or the error. Never raises."""
    try:
        status, data = _request("GET", url, None, connect_timeout_s=timeout_s, read_timeout_s=timeout_s, deadline_s=timeout_s * 2)
    except (OSError, http.client.HTTPException, ModelRequestError) as error:
        return {"reachable": False, "error": f"{type(error).__name__}: {error}"}
    return {"reachable": True, "status": status, "body": data[:400].decode("utf-8", errors="replace")}


@dataclass(frozen=True)
class ServedModel:
    """One model a server offers: its id and its context window in tokens (None when the server does not say)."""

    id: str
    context_window: int | None

    def as_dict(self) -> dict[str, object]:
        return {"id": self.id, "context_window": self.context_window}


def _not_a_model_list(base_url: str, what: str) -> ModelRequestError:
    return ModelRequestError(
        f"the server at {base_url} answered /models with {what}, so it does not speak the OpenAI-compatible protocol "
        "there. Check the address: it is the server's OpenAI-compatible base, which ends in /v1."
    )


def _served(base_url: str, status: int, data: bytes) -> list[ServedModel]:
    """The models of one /models answer, or ModelRequestError saying how the answer is not a model list."""
    if status != 200:
        raise _not_a_model_list(base_url, f"HTTP {status}")
    try:
        raw = json.loads(data)
    except ValueError:
        raw = None
    if not isinstance(raw, dict) or not isinstance(raw.get("data"), list):
        raise _not_a_model_list(base_url, f"something other than a model list ({data[:120]!r})")
    return [ServedModel(str(entry["id"]), _window_of(entry)) for entry in _model_entries(raw)]


def list_models(base_url: str, settings: ModelSettings) -> list[ServedModel]:
    """Every model the server at base_url offers, from one GET /models: no retry, connect_timeout_s to connect and
    again to answer, max_response_bytes at most, plain http only and no redirect followed. ModelRequestError says
    what went wrong and what to do."""
    timeout = settings.connect_timeout_s
    try:
        status, data = _request("GET", base_url.rstrip("/") + "/models", None, connect_timeout_s=timeout,
                                read_timeout_s=timeout, max_bytes=settings.max_response_bytes)
    except (OSError, http.client.HTTPException) as error:
        raise ModelRequestError(
            f"the model server at {base_url} does not answer ({type(error).__name__}: {error}). Check that it is "
            "running and that the address is right, then try again."
        ) from error
    return _served(base_url, status, data)


def parse_load(metrics_text: str) -> int | None:
    """running + waiting from Prometheus text, or None when a gauge is missing."""
    totals: dict[str, float] = {}
    for line in metrics_text.splitlines():
        match = _GAUGE_LINE.match(line)
        if match and match.group(1) in LOAD_GAUGES:
            totals[match.group(1)] = totals.get(match.group(1), 0.0) + float(match.group(2))
    if set(LOAD_GAUGES) - totals.keys():
        return None
    return int(sum(totals.values()))


def parse_start_time(metrics_text: str) -> float | None:
    """The node process's start time (process_start_time_seconds) from Prometheus text, or None when not reported."""
    match = _START_LINE.search(metrics_text)
    return float(match.group(1)) if match else None


class OpenAIChatClient:
    def __init__(
        self, settings: ModelSettings, should_stop: Callable[[], bool], sleep: Callable[[float], None] = time.sleep,
        rng: random.Random | None = None, *, gauge: Callable[[], int | None] | None = None,
        on_reach: Callable[[bool], None] | None = None,
    ) -> None:
        """gauge returns the node's running + waiting requests (None when unreadable; default: its metrics).
        on_reach is told after every attempt whether the node answered."""
        self._settings = settings
        self._should_stop = should_stop
        self._sleep = sleep
        self._rng = rng or random.Random()
        self._model_id: str | None = None
        self._context_window: int | None = None
        self._gauge = gauge or self._node_load
        self._on_reach = on_reach or (lambda reached: None)
        self.floor = NodeFloor()

    @property
    def discovered_model(self) -> str | None:
        """The model id found on the node, or None before the first call. Never contacts the node."""
        return self._model_id

    @property
    def context_window(self) -> int | None:
        """The context window in tokens: the owner's context_tokens when set, else the node's max_model_len on its
        /models entry, None before the first call or when the node does not report one. Never contacts the node."""
        return self._settings.context_tokens or self._context_window

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        self._wait_for_node()
        try:
            body: dict[str, object] = {
                "model": self.model_id(),
                "messages": messages,
                "max_tokens": self._settings.max_tokens,
                "temperature": self._settings.temperature,
            }
            if self._settings.reasoning_effort != REASONING_OFF:  # off: a server that refuses unknown fields
                body["chat_template_kwargs"] = {"reasoning_effort": self._settings.reasoning_effort}
            if tools:
                body["tools"] = tools
                body["tool_choice"] = "auto"
            raw, seconds = self._with_retries("POST", "/chat/completions", json.dumps(body).encode("utf-8"), self._chat_times(), grows=True)
        finally:
            self.floor.leave()
        return _parse_reply(raw, seconds)

    def model_id(self) -> str:
        if self._model_id is None:
            raw, _ = self._with_retries("GET", "/models", None, self._list_times())
            self._discovered(raw)
        return self._model_id  # type: ignore[return-value]

    def answers(self) -> bool:
        """Whether the node answers now: its model list read afresh (a restarted node may serve another model) and one
        tiny chat call, each one attempt with the model settings' times and no retry. ShutdownRequested passes."""
        try:
            self._discovered(self._once("GET", self._settings.base_url + "/models", None, self._list_times()))
            self._tiny_chat(self._list_times())
        except (_Retryable, ModelRequestError) as problem:
            log.info("the model node does not answer yet: %s", problem)
            return False
        return True

    def probe(self, seen: frozenset[float], deadline_s: float) -> str:
        """The core's own look at the node after a call raised suspicion (core.node_watch), in a thread of its own and
        outside every session: NODE_RESTARTED when two metrics reads both give a process start time newer than every
        one in seen; NODE_DOWN when the model list is refused, reset or answered with a 5xx, or a one-token chat is
        refused, reset or unanswered within deadline_s (never under call_timeout_s, the owner's least silence time);
        NODE_UP when the node answers, whatever it answers."""
        if seen and all(started is not None and started > max(seen) for started in (self._start_time(), self._start_time())):
            return NODE_RESTARTED
        deadline_s = max(deadline_s, self._settings.call_timeout_s)
        times = CallTimes(deadline_s, deadline_s)
        try:
            self._discovered(self._once("GET", self._settings.base_url + "/models", None, times))
        except _NodeDown as problem:
            log.warning("the core's probe found the model node down, its model list: %s", problem)
            return NODE_DOWN
        except (_Retryable, ModelRequestError):
            pass  # the node answered, if not with a model list
        return self._chat_probe(times)

    def _chat_probe(self, times: CallTimes) -> str:
        """NODE_DOWN when a one-token chat is refused, reset or unanswered within times, else NODE_UP."""
        try:
            self._tiny_chat(times)
        except _NodeDown as problem:
            if isinstance(problem, _ServerError):
                return NODE_UP  # a 5xx is an answer: the node is up
            log.warning("the core's probe found the model node down, a one-token chat in %.0f s: %s", times.total_s, problem)
            return NODE_DOWN
        except (_Retryable, ModelRequestError):
            pass  # the node answered, if not with a reply
        return NODE_UP

    def _tiny_chat(self, times: CallTimes) -> None:
        """One chat call asking for a single token, one attempt within times."""
        settings = self._settings
        tiny = {"model": self._model_id, "messages": [{"role": "user", "content": "ping"}], "max_tokens": 1,
                "temperature": settings.temperature}
        self._once("POST", settings.base_url + "/chat/completions", json.dumps(tiny).encode("utf-8"), times)

    def _list_times(self) -> CallTimes:
        return CallTimes(self._settings.call_timeout_s, self._settings.call_deadline_s)

    def _discovered(self, raw: dict[str, object]) -> None:
        """Take the model id and context window from a /models answer: the entry of the model the owner named, or
        the first one when no name is set. A name the server does not list raises ModelRequestError."""
        entries, name, base_url = _model_entries(raw), self._settings.name, self._settings.base_url
        if not entries:
            raise ModelRequestError(f"{base_url}/models lists no model. Load a model on the server, or pick another "
                                    "server under Settings, Model.")
        chosen = next((entry for entry in entries if entry["id"] == name), None) if name else entries[0]
        if chosen is None:
            raise _not_offered(name, base_url, entries)
        self._model_id, self._context_window = str(chosen["id"]), _window_of(chosen)
        log.info("model discovered: %s, context window %s tokens", self._model_id, self._context_window or "not reported")

    def backoff_delay(self, attempt: int) -> float:
        """Exponential backoff, capped, with jitter so lanes that failed together do not retry together."""
        delay = min(self._settings.backoff_cap_s, self._settings.backoff_initial_s * 2 ** attempt)
        return self._rng.uniform(delay / 2, delay)

    def _chat_times(self) -> CallTimes:
        """The pace's budget for this thread's chat call as silence limit and total time, never under the settings and
        never over MAX_CALL_S (the session's time left cuts each attempt further, CallTimes.within)."""
        pace = getattr(_scope, "pace", None)
        budget = max(self._settings.call_deadline_s, pace.budget_s if isinstance(pace, CallPace) else 0.0)
        budget = min(MAX_CALL_S, budget)
        return CallTimes(min(MAX_CALL_S, max(self._settings.call_timeout_s, budget)), budget)

    def _with_retries(
        self, method: str, path: str, payload: bytes | None, times: CallTimes, *, grows: bool = False,
    ) -> tuple[dict[str, object], float]:
        """The parsed answer and the seconds its successful attempt took. No attempt gets more than its session has
        left. grows: an attempt cut by time is retried with twice the time (CallTimes.longer), until the doublings
        are used up (ModelNodeSilent). A cut is told to the pace even when the wake ended meanwhile, so the doubling
        it earned carries on (core.speed.Pace.carried_s); an attempt cut short by its session's end is no cut."""
        attempt = 0
        while True:
            _raise_if_cancelled()
            started, attempt_times = time.monotonic(), times.within(_seconds_left())
            full_time = attempt_times.total_s >= times.total_s  # not cut short by the session's deadline
            try:
                parsed = self._once(method, self._settings.base_url + path, payload, attempt_times)
                self._reached(True, None, started, full_time)
                return parsed, time.monotonic() - started
            except _Retryable as problem:
                self._reached(False, problem, started, full_time)
                if grows and isinstance(problem, _TimedOut) and full_time:
                    times = _after_cut(times, time.monotonic() - started)  # the node's slowness, even when it voids the wake
                _raise_if_cancelled()  # an attempt cut by its session's end is not retried
                delay = self.backoff_delay(attempt)
                log.warning("model endpoint: %s; retrying in %.0f s", problem, delay)
                self._pause(delay)
                self._look_again()
                attempt = min(attempt + 1, 30)

    def _reached(self, answered: bool, problem: _Retryable | None, started: float, full_time: bool) -> None:
        """Tell on_reach whether the node answered, and the wake's watch in scope how: an answer or a 429 (the node
        is up and busy) is an answer; an attempt cut at its full time a cut, one cut by its session's deadline
        nothing at all; a refused, reset or 5xx attempt a failure that lasted since started."""
        self._on_reach(answered)
        watch = _observer()
        if watch is None:
            return
        if isinstance(problem, _TimedOut):
            if full_time:
                watch.cut(time.monotonic() - started)
        elif isinstance(problem, _NodeDown):
            watch.failed(time.monotonic() - started)
        elif answered or isinstance(problem, _Busy):
            watch.answered()

    def _look_again(self) -> None:
        """After a failed attempt of a watched call, read the node's metrics again so a restart is seen before the
        retry runs on a fresh node."""
        if _observer() is not None:
            self._gauge()

    def _once(self, method: str, url: str, payload: bytes | None, times: CallTimes) -> dict[str, object]:
        settings = self._settings
        try:
            status, data = _request(
                method, url, payload, connect_timeout_s=settings.connect_timeout_s, read_timeout_s=times.silence_s,
                deadline_s=times.total_s, max_bytes=settings.max_response_bytes, should_stop=self._should_stop,
            )
        except (OSError, http.client.HTTPException) as error:
            raise _attempt_failure(error) from error
        if status == 404:
            self._model_id = None
        problem = _status_problem(status, data)
        if problem is not None:
            raise problem
        return _json_object(data)

    def _pause(self, seconds: float) -> None:
        deadline = time.monotonic() + seconds
        while time.monotonic() < deadline:
            if self._should_stop():
                raise ShutdownRequested("shutdown requested while waiting for the model node")
            _raise_if_cancelled()
            self._sleep(min(1.0, max(0.0, deadline - time.monotonic())))

    def _wait_for_node(self) -> None:
        """Return once this call may run, counted in the floor; the caller leaves the floor when the call ends."""
        while True:
            _raise_if_cancelled()
            load = self._gauge()
            busy = load is not None and load >= self._settings.node_busy_ceiling
            if self.floor.try_enter(busy, self._settings.busy_floor_lanes):
                return
            log.info("node busy (%d running+waiting) and %d calls already run on the floor; waiting", load, self.floor.in_flight)
            self._pause(self._settings.busy_poll_s)

    def node_load(self) -> float | None:
        """Running plus waiting requests on the node as a share of node_busy_ceiling (1.0 is at the ceiling), for the
        core's self-tuning of the wake interval. None when the node's metrics do not answer."""
        load = self._gauge()
        return None if load is None else round(load / max(1, self._settings.node_busy_ceiling), 3)

    def _node_load(self) -> int | None:
        text = self._metrics()
        if text is None:
            return None
        started, watch = parse_start_time(text), _observer()
        if started is not None and watch is not None:
            watch.saw_start(started)
        return parse_load(text)

    def _start_time(self) -> float | None:
        """The node process's start time read afresh, None when its metrics do not say."""
        text = self._metrics()
        return None if text is None else parse_start_time(text)

    def _metrics(self) -> str | None:
        """The node's Prometheus text, None when its metrics do not answer."""
        timeout = self._settings.metrics_timeout_s
        try:
            status, data = _request(
                "GET", self._settings.metrics_url, None, connect_timeout_s=timeout, read_timeout_s=timeout, deadline_s=timeout * 2,
            )
        except (OSError, http.client.HTTPException):
            return None
        return data.decode("utf-8", errors="replace") if status == 200 else None


ARGUMENTS_HINT = 'send arguments as a JSON object in text, like "{\\"path\\": \\"self/x.md\\"}".'


def _parse_arguments(arguments: object) -> tuple[str, str]:
    """(arguments as JSON text, problem). Accepts JSON text or an object; anything else is a problem."""
    if arguments is None or arguments == "":
        return "{}", ""
    if isinstance(arguments, dict):
        return json.dumps(arguments), ""
    if isinstance(arguments, str):
        return arguments, ""
    return "{}", f'"arguments" was a {type(arguments).__name__}: {ARGUMENTS_HINT}'


def _parse_call(index: int, call: object) -> ToolCall:
    """One tool call from the reply. A malformed call becomes a ToolCall with a problem, never an exception."""
    entry = call if isinstance(call, dict) else {}
    call_id = str(entry.get("id") or f"call_{index}")
    function = entry.get("function")
    if not isinstance(function, dict):
        return ToolCall(call_id, INVALID_CALL_NAME, "{}", 'the tool call has no "function" object with "name" and "arguments".')
    name = function.get("name")
    if not isinstance(name, str) or not name.strip():
        return ToolCall(call_id, INVALID_CALL_NAME, "{}", "the tool call has no function name: name one of your tools.")
    arguments, problem = _parse_arguments(function.get("arguments"))
    return ToolCall(call_id, INVALID_CALL_NAME if problem else name, arguments, problem)


def _usage_count(usage: object, name: str) -> int | None:
    value = usage.get(name) if isinstance(usage, dict) else None
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _parse_reply(raw: dict[str, object], seconds: float | None = None) -> ModelReply:
    """The reply in the core's shape. Only a reply without choices[0].message raises; the model's own output never does."""
    try:
        message = raw["choices"][0]["message"]  # type: ignore[index]
    except (KeyError, IndexError, TypeError) as error:
        raise ModelRequestError(f"model reply has no choices[0].message: {str(raw)[:300]}. Check the endpoint is OpenAI-compatible.") from error
    if not isinstance(message, dict):
        raise ModelRequestError(f"model reply message is not an object: {str(message)[:300]}. Check the endpoint is OpenAI-compatible.")
    raw_calls = message.get("tool_calls") or []
    content = message.get("content")
    usage = raw.get("usage")
    return ModelReply(
        content if content is None or isinstance(content, str) else json.dumps(content),
        [_parse_call(index, call) for index, call in enumerate(raw_calls if isinstance(raw_calls, list) else [raw_calls])],
        _usage_count(usage, "prompt_tokens"), _usage_count(usage, "completion_tokens"), seconds,
    )
