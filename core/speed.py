"""Speed: how fast the mind answers and how much of it each wake uses (DESIGN.md 6c and 10b, Speed).

Every model call made through SpeedMeter is timed and its tokens out counted; each call, each wake, each
Driver run and each call cut by time is one line in state/speed.jsonl (size capped, rotated). From those lines
speed_summary derives tokens per second per call, seconds, calls and tokens per wake, wakes per day, and lanes
used against lanes allowed: the numbers the Driver steers by and Home shows.

Pace is the one live measure of the node's speed that every time limit reads: the chat call's time, the lane,
Driver and chat timers, the lane reminder, and the grace before a silent node voids a wake (core.node_watch). SpeedMeter feeds it with every finished call, and it is seeded
from the speed log at start so a restart does not forget.
"""

from __future__ import annotations

import math
import statistics
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from core.cortex_contract import HOOKS
from core.cortex_host import PolicyHost
from core.llm import MAX_CALL_S, MAX_TIME_DOUBLINGS, CallPace, ModelClient, ModelReply, pace_scope
from core.node_watch import NODE_UP
from core.referee import JsonlLog
from core.settings import ModelSettings, Paths

SPEED_FILE = "speed.jsonl"
CALL, WAKE, DRIVER, CUT = "call", "wake", "driver", "cut"
UNCUT = "uncut"  # the carried doubling of the cuts before it was dropped (Pace.forget_cuts)
DAY_S = 86400.0
LANE_REMINDER_WAKES = 3  # the lane reminder looks at this many of the latest wakes
LANE_REMINDER_TAIL = 2000  # speed lines read to find them (calls sit between the wake lines)
PACE_WINDOW = 400  # calls the pace remembers: steady percentiles, and an old load pattern is forgotten
PACE_SEED_TAIL = PACE_WINDOW * 2  # speed lines read at start: wake, Driver and cut lines sit between the calls
PACE_RECENT = 40  # the last few dozen calls: enough for a median, few enough to follow a load change within a wake
PACE_MIN_CALLS = 8  # fewer measured calls give no number: one odd call must not move every timer
PACE_MIN_TOKENS = 64  # a call that wrote fewer tokens measures the node's latency, not its speed
SLOW_END = 0.10  # a full reply is planned for the slow tenth of calls
LONG_END = 0.90  # nine calls in ten end within the typical call time
SLOWED_SHARE = 0.6  # a recent rate under this share of the usual one is a node that slowed, not noise
LONGEST_CALL_FACTOR = 2.5  # room over the measured time to first answer for the core's own probe of the node
CALLS_PER_SESSION = 2  # a lane and the Driver always get time for at least this many full replies
CALLS_PER_WAKE = 3  # the main session of a wake always gets time for at least this many full replies
BUSY_CEILING = 1.0  # node load as a share of node_busy_ceiling: at 1.0 the node is at its busy ceiling


def _no_host() -> PolicyHost | None:
    return None


def speed_log(paths: Paths, max_bytes: int) -> JsonlLog:
    return JsonlLog(paths.state / SPEED_FILE, max_bytes)


@dataclass(frozen=True)
class CallTally:
    """Model calls since the last take: how many, their seconds, and the tokens they wrote."""

    calls: int = 0
    seconds: float = 0.0
    tokens_out: int = 0


@dataclass(frozen=True)
class LaneUse:
    """The most sessions a wake ran at once, against the lanes it was allowed."""

    peak: int
    allowed: int


def _quantile(values: list[float], share: float) -> float:
    ordered = sorted(values)
    return ordered[round(share * (len(ordered) - 1))]


class Pace:
    """The node's measured speed over the last PACE_WINDOW calls, and the times that follow from it. Thread safe.

    model returns the model settings in force now: max_tokens and the floor call_deadline_s are read live.
    Every rate is None until PACE_MIN_CALLS calls are measured; until then the call budget follows the longest call
    that answered, never under its floor.

    A call cut by time leaves the doubling it earned (carried_s): the next call, in this wake or the next one after
    a void, starts at twice the time the cut attempt had, so a node slower than the budget is waited for across
    voided wakes. It never passes MAX_TIME_DOUBLINGS doublings of the budget nor MAX_CALL_S, and the first call that
    answers clears it. The cuts and their clearing are kept in the speed log, so a restart does not forget them.
    """

    def __init__(self, model: Callable[[], ModelSettings], log: JsonlLog | None = None,
                 host: Callable[[], PolicyHost | None] | None = None) -> None:
        self._model = model
        self._log = log
        self._host = host or _no_host
        self._lock = threading.Lock()
        self._calls: deque[tuple[float, int]] = deque(maxlen=PACE_WINDOW)
        self._carried: float | None = None
        self._answered: float | None = None  # the cortex's last call_budget: it stands while no host is open

    @classmethod
    def from_log(cls, log: JsonlLog, model: Callable[[], ModelSettings], host: Callable[[], PolicyHost | None] | None = None) -> Pace:
        """A pace seeded with the calls, cuts and cleared cuts the speed log still holds, in their order."""
        pace = cls(model, log, host)
        for row in log.tail(PACE_SEED_TAIL):
            kind = row.get("kind")
            if kind == CALL:
                pace.record(_number(row, "seconds"), _number(row, "tokens_out"))
            elif kind == CUT:
                pace.record_cut(_number(row, "budget_s"))
            elif kind == UNCUT:
                pace.clear_cuts()
        return pace

    def record(self, seconds: float, tokens_out: float) -> None:
        """One finished model call: it answered, so any carried doubling is cleared. A call without a finite,
        positive duration or with a token count that is not a finite number of at least zero measures nothing (a
        damaged log line, for one)."""
        self.clear_cuts()
        if not (math.isfinite(seconds) and seconds > 0 and math.isfinite(tokens_out) and tokens_out >= 0):
            return
        with self._lock:
            self._calls.append((seconds, int(tokens_out)))

    def record_cut(self, budget_s: float) -> None:
        """A call attempt cut by time after budget_s: the next call starts at twice that, within the ceiling."""
        if not (math.isfinite(budget_s) and budget_s > 0):
            return
        ceiling = min(MAX_CALL_S, self._measured_budget_s() * 2 ** MAX_TIME_DOUBLINGS)
        with self._lock:
            self._carried = min(ceiling, max(self._carried or 0.0, 2 * budget_s))

    def clear_cuts(self) -> None:
        with self._lock:
            self._carried = None

    def forget_cuts(self) -> None:
        """Drop the carried doubling and say so in the speed log: the cuts measured a node that restarted, not a
        slow one (core.runner.Runner._node_ready)."""
        self.clear_cuts()
        if self._log is not None:
            self._log.append({"kind": UNCUT, "time": time.time()})

    def carried_s(self) -> float | None:
        """The time the last cut call earned for the next call, None when no cut waits for an answer."""
        with self._lock:
            return self._carried

    def _recent(self, count: int = PACE_WINDOW) -> list[tuple[float, int]]:
        with self._lock:
            return list(self._calls)[-count:]

    @staticmethod
    def _rates(calls: list[tuple[float, int]]) -> list[float] | None:
        rates = [tokens / seconds for seconds, tokens in calls if tokens >= PACE_MIN_TOKENS]
        return rates if len(rates) >= PACE_MIN_CALLS else None

    def rate(self) -> float | None:
        """Slow-end tokens a second: the slow tenth of the measured calls."""
        rates = self._rates(self._recent())
        return None if rates is None else _quantile(rates, SLOW_END)

    def recent_rate(self) -> float | None:
        """Median tokens a second over the last PACE_RECENT calls."""
        rates = self._rates(self._recent(PACE_RECENT))
        return None if rates is None else statistics.median(rates)

    def usual_rate(self) -> float | None:
        """Median tokens a second over every call the pace remembers."""
        rates = self._rates(self._recent())
        return None if rates is None else statistics.median(rates)

    def slowed(self) -> bool:
        """True when the recent rate is clearly under the usual one: the node, not the organism, is slow now."""
        recent, usual = self.recent_rate(), self.usual_rate()
        return recent is not None and usual is not None and recent < SLOWED_SHARE * usual

    def typical_call_s(self) -> float | None:
        """Seconds within which nine of the last PACE_RECENT calls in ten ended."""
        seconds = [call_s for call_s, _ in self._recent(PACE_RECENT)]
        return _quantile(seconds, LONG_END) if len(seconds) >= PACE_MIN_CALLS else None

    def silence_grace_s(self) -> float:
        """How long the node may answer nothing before it counts as stopped (core.node_watch): the typical call time
        measured now, never under model.call_timeout_s, the owner's least silence time. A shorter outage is a blip."""
        return max(self._model().call_timeout_s, self.typical_call_s() or 0.0)

    def first_answer_s(self) -> float | None:
        """Seconds a call waits before the node starts answering (its queue and prompt work): for nine of the last
        PACE_RECENT calls in ten, a call's time less its tokens at the fast-end rate. None until measured."""
        recent = self._recent(PACE_RECENT)
        rates = self._rates(recent)
        if rates is None:
            return None
        fast = _quantile(rates, LONG_END)
        return _quantile([max(0.0, seconds - tokens / fast) for seconds, tokens in recent], LONG_END)

    def probe_time_s(self) -> float:
        """How long the core's own one-token probe of the node may wait (core.node_watch): LONGEST_CALL_FACTOR times
        the measured time to first answer, never under model.call_timeout_s, the owner's least silence time, so a
        node with a queue is never taken for a dead one."""
        return max(self._model().call_timeout_s, LONGEST_CALL_FACTOR * (self.first_answer_s() or 0.0))

    def call_budget_s(self) -> float:
        """The time one call may take: the cortex's call_budget (_measured_budget_s), never under
        model.call_deadline_s and never over the worst case the contract allows. A call cut by this budget is retried
        with twice the time; when that retry answers it is the longest recent call, so the budget learns it. A
        doubling carried from a cut call that never answered (carried_s) raises it until a call answers."""
        return max(self._measured_budget_s(), self.carried_s() or 0.0)

    def _budget_input(self) -> dict[str, object]:
        model = self._model()
        return {"calls": [{"seconds": seconds, "tokens": tokens} for seconds, tokens in self._recent(PACE_RECENT)],
                "call_deadline_s": model.call_deadline_s, "max_tokens": model.max_tokens, "slow_rate": self.rate(),
                "max_call_s": MAX_CALL_S}

    def _measured_budget_s(self) -> float:
        """The budget from the calls that answered: the cortex's call_budget policy (P-41 S8), asked on every call
        through the open policy host and clamped by the contract between the floor call_deadline_s and the ceiling (a
        full max_tokens reply at the slow-end rate with room, never over MAX_CALL_S). While no host is open (between
        wakes, for the Driver and chat) the cortex's last answer stands, clamped again against what is measured now;
        before any answer it is the floor."""
        given, host = self._budget_input(), self._host()
        if host is None:
            with self._lock:
                last = self._answered or 0.0
            return float(HOOKS["call_budget"].clamp({"budget_s": last}, given)["budget_s"])  # type: ignore[arg-type]
        budget = float(host.call("call_budget", given).output["budget_s"])  # type: ignore[arg-type]
        with self._lock:
            self._answered = budget
        return budget

    def session_time_s(self, configured_s: float) -> float:
        """A lane's or the Driver's time: configured_s, or CALLS_PER_SESSION call budgets when that is longer."""
        return max(configured_s, CALLS_PER_SESSION * self.call_budget_s())

    def wake_time_s(self, configured_s: float) -> float:
        """A wake's main session time: configured_s, or CALLS_PER_WAKE call budgets when that is longer. Whatever
        value is stored, a wake is never given less."""
        return max(configured_s, CALLS_PER_WAKE * self.call_budget_s())

    def chat_time_s(self, configured_s: float, max_steps: int) -> float:
        """A chat answer's time: configured_s, or max_steps typical calls when that is measured and longer."""
        typical = self.typical_call_s()
        return configured_s if typical is None else max(configured_s, max_steps * typical)


class SpeedMeter:
    """A model client that times every call of the client inside it and writes one speed line per call.

    inner can be replaced (a changed model endpoint gets a fresh client); the tally carries on. pace, when given,
    is fed with every call and sets each chat call's time. (The heartbeat is kept by the client's own call
    watchdog, core.llm, so it stops with the attempt it watches.)
    """

    def __init__(
        self, inner: ModelClient, log: JsonlLog, clock: Callable[[], float] = time.monotonic, *, pace: Pace | None = None,
    ) -> None:
        self.inner = inner
        self.pace = pace
        self._log = log
        self._clock = clock
        self._lock = threading.Lock()
        self._tally = CallTally()

    @property
    def log(self) -> JsonlLog:
        return self._log

    @property
    def discovered_model(self) -> str | None:
        return getattr(self.inner, "discovered_model", None)

    @property
    def context_window(self) -> int | None:
        """The node's context window in tokens, None while unknown."""
        return getattr(self.inner, "context_window", None)

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        started = self._clock()
        budget = self.pace.call_budget_s() if self.pace is not None else 0.0
        with pace_scope(CallPace(budget, self._record_cut)):
            reply = self.inner.complete(messages, tools)
        seconds = reply.seconds if reply.seconds is not None else self._clock() - started
        tokens = reply.completion_tokens or 0
        with self._lock:
            tally = self._tally
            self._tally = CallTally(tally.calls + 1, tally.seconds + seconds, tally.tokens_out + tokens)
        if self.pace is not None:
            self.pace.record(seconds, tokens)
        self._log.append({"kind": CALL, "time": time.time(), "seconds": round(seconds, 3), "tokens_out": tokens})
        return reply

    def _record_cut(self, seconds: float, budget_s: float) -> None:
        """One speed line for a call attempt cut by time; the call itself is retried with more, and the doubling it
        earned is carried in the pace until a call answers."""
        self._log.append({"kind": CUT, "time": time.time(), "seconds": round(seconds, 3), "budget_s": round(budget_s, 3)})
        if self.pace is not None:
            self.pace.record_cut(budget_s)

    def answers(self) -> bool:
        """Whether the model node answers now (the client's probe, core.llm.OpenAIChatClient.answers); True for a
        client that cannot tell (a test double). Never timed or recorded: the probe is no call of the organism's."""
        probe = getattr(self.inner, "answers", None)
        return bool(probe()) if callable(probe) else True

    def probe(self, seen: frozenset[float]) -> str:
        """The core's own look at the node (core.llm.OpenAIChatClient.probe) within the pace's probe time; NODE_UP for
        a client that cannot tell (a test double). Never timed or recorded: the probe is no call of the organism's."""
        probe = getattr(self.inner, "probe", None)
        if not callable(probe):
            return NODE_UP
        return str(probe(seen, self.pace.probe_time_s() if self.pace is not None else 0.0))  # the client keeps its floor

    def backoff_delay(self, attempt: int) -> float:
        """The client's backoff before try attempt + 1 (0 for a client that has none)."""
        delay = getattr(self.inner, "backoff_delay", None)
        return float(delay(attempt)) if callable(delay) else 0.0

    def node_load(self) -> float | None:
        """The model node's running plus waiting requests as a share of its busy ceiling, None when the client
        cannot tell (a test double, or the node's metrics did not answer)."""
        gauge = getattr(self.inner, "node_load", None)
        return gauge() if callable(gauge) else None

    def take(self) -> CallTally:
        """The calls since the last take; counting starts again from zero."""
        with self._lock:
            tally, self._tally = self._tally, CallTally()
            return tally


def record_wake(log: JsonlLog, wake: int, tally: CallTally, seconds: float, lanes: LaneUse) -> None:
    """One speed line for a finished wake."""
    log.append({
        "kind": WAKE, "time": time.time(), "wake": wake, "calls": tally.calls, "call_seconds": round(tally.seconds, 3),
        "tokens_out": tally.tokens_out, "seconds": round(seconds, 3), "lanes_peak": lanes.peak, "lanes_allowed": lanes.allowed,
    })


def record_driver(log: JsonlLog, wake: int, tally: CallTally) -> None:
    """One speed line for a Driver run, so its calls never count toward a wake."""
    log.append({"kind": DRIVER, "time": time.time(), "wake": wake, "calls": tally.calls,
                "call_seconds": round(tally.seconds, 3), "tokens_out": tally.tokens_out})


def _number(row: dict[str, object], name: str) -> float:
    value = row.get(name)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _mean(values: list[float]) -> float | None:
    return round(sum(values) / len(values), 2) if values else None


def _wakes_per_day(wakes: list[dict[str, object]]) -> float | None:
    """Wakes finished per day over the span the rows cover; None until two wakes are known."""
    times = [_number(row, "time") for row in wakes]
    span = times[-1] - times[0] if len(times) >= 2 else 0.0
    return round((len(times) - 1) * DAY_S / span, 1) if span > 0 else None


def speed_summary(log: JsonlLog, rows: int) -> dict[str, object]:
    """The derived numbers over the last `rows` speed lines. Every value is None until it has been measured."""
    lines = log.tail(rows)
    calls = [row for row in lines if row.get("kind") == CALL and _number(row, "seconds") > 0]
    wakes = [row for row in lines if row.get("kind") == WAKE]
    per_call = [_number(row, "tokens_out") / _number(row, "seconds") for row in calls if _number(row, "tokens_out") > 0]
    allowed = int(_number(wakes[-1], "lanes_allowed")) if wakes else None
    use = [_number(row, "lanes_peak") / _number(row, "lanes_allowed") * 100 for row in wakes if _number(row, "lanes_allowed") > 0]
    cuts = sum(row.get("kind") == CUT for row in lines)
    return ({"calls_cut": cuts} if cuts else {}) | {
        "calls_measured": len(calls), "wakes_measured": len(wakes),
        "tokens_per_second": _mean(per_call),
        "seconds_per_wake": _mean([_number(row, "seconds") for row in wakes]),
        "calls_per_wake": _mean([_number(row, "calls") for row in wakes]),
        "tokens_per_wake": _mean([_number(row, "tokens_out") for row in wakes]),
        "wakes_per_day": _wakes_per_day(wakes),
        "lanes_peak": _mean([_number(row, "lanes_peak") for row in wakes]), "lanes_allowed": allowed,
        "lane_use_percent": _mean(use),
    }


def at_busy_ceiling(node_load: float | None) -> bool:
    """True when the node's load (a share of node_busy_ceiling) is at or over its busy ceiling."""
    return node_load is not None and node_load >= BUSY_CEILING


def node_is_slow(pace: Pace | None, node_load: Callable[[], float | None] | None) -> bool:
    """True while the node, not the organism, is what is slow: its recent rate fell, or it is at its busy ceiling."""
    if pace is not None and pace.slowed():
        return True
    return at_busy_ceiling(node_load() if node_load is not None else None)


def lane_signals(
    log: JsonlLog, below_percent: int, *, pace: Pace | None = None, node_load: Callable[[], float | None] | None = None,
) -> dict[str, object]:
    """What the cortex's wake_note reads of the lanes (P-41 S10): over the latest LANE_REMINDER_WAKES measured wakes,
    their number, the average peak of lanes running together and the lanes allowed; the owner's threshold below_percent (0: no
    reminder) and whether the node is slow now (node_is_slow: more lanes would not make it faster then)."""
    wakes = [row for row in log.tail(LANE_REMINDER_TAIL) if row.get("kind") == WAKE and _number(row, "lanes_allowed") > 0]
    recent = wakes[-LANE_REMINDER_WAKES:]
    peak = sum(_number(row, "lanes_peak") for row in recent) / len(recent) if recent else 0.0
    return {"wakes": len(recent), "lanes_peak": round(peak, 3), "lanes_allowed": int(_number(recent[-1], "lanes_allowed")) if recent else 0,
            "below_percent": below_percent, "node_slow": node_is_slow(pace, node_load)}


def _shown(value: object, unit: str) -> str:
    return "not measured yet" if value is None else f"{value}{unit}"


def speed_text(summary: dict[str, object]) -> str:
    """The summary in words, for the Driver's view."""
    cuts = summary.get("calls_cut")
    cut_line = (f"- model calls cut for time: {cuts}. Each was retried with twice the time: the node was slower than "
                "its measured pace.",) if cuts else ()
    return "\n".join((
        f"- tokens per second per call: {_shown(summary.get('tokens_per_second'), '')}",
        f"- seconds per wake: {_shown(summary.get('seconds_per_wake'), ' s')}",
        f"- model calls per wake: {_shown(summary.get('calls_per_wake'), '')}",
        f"- tokens written per wake: {_shown(summary.get('tokens_per_wake'), '')}",
        f"- wakes per day: {_shown(summary.get('wakes_per_day'), '')}",
        f"- lanes used at peak, on average: {_shown(summary.get('lanes_peak'), '')} of "
        f"{_shown(summary.get('lanes_allowed'), '')} allowed ({_shown(summary.get('lane_use_percent'), '%')})",
        f"- measured over {summary.get('wakes_measured', 0)} wakes and {summary.get('calls_measured', 0)} calls",
        *cut_line,
    ))
