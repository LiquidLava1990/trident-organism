"""The model node's disruptions, confirmed by the core's own probe of the node (P-42).

A wake rides on one model node. When that node restarts or stops answering, the wake's sessions lose their model
state, so the wake is not carried on: it is voided and a fresh one starts once the node answers again. NodeWatch is
the one detector of a wake, fed by every model call of its main session, its lanes and the Driver (core.llm reports
to the watch in scope, watch_scope).

What the organism's calls see only raises suspicion, never a void on its own:

- a process start time (process_start_time_seconds in the node's metrics) newer than every one seen before. An
  older or already seen one is another process of the same node, never a restart;
- refused or reset connections and 5xx, with no answer from the node for longer than the grace
  (core.speed.Pace.silence_grace_s, the measured typical call, never under the owner's least silence time) over at
  least SILENCE_FAILURES attempts. A shorter blip is absorbed, and a 429 is the node answering that it is busy;
- a call cut at its full budget (a cut by the session's or the wake's own deadline is no signal at all);
- ModelNodeSilent: the doublings of one call were used up without an answer.

On suspicion the core probes the node itself, outside the organism's sessions and lanes (core.llm.OpenAIChatClient
.probe: its metrics, its model list and a one-token chat within a deadline from the measured time to first answer).
Only a probe that finds the node down or restarted trips the watch, for good: every event bound to it is set (the
wake's cancel event), so every session and lane of the wake ends with CallCancelled. A probe the node answers voids
nothing: a slow or busy node, or one that refuses one payload, is judged like any other wake. await_node is the
runner's wait for the node afterwards.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable

log = logging.getLogger("organism.node_watch")

RESTARTED = "the model node restarted"
STOPPED = "the model node stopped answering for {seconds:.0f} s"
WAITING_FOR_NODE = "waiting for the model node"  # the live state while the runner waits for the node to answer
SILENCE_FAILURES = 2  # failed attempts in a row it takes, past the grace, to suspect the node stopped: one is a blip
NODE_UP, NODE_DOWN, NODE_RESTARTED = "up", "down", "restarted"  # what the core's own probe found
PROBE_BEAT_S = 1.0  # how often a wait for a running probe touches the heartbeat

Probe = Callable[[frozenset[float]], str]  # the start times already seen -> NODE_UP, NODE_DOWN or NODE_RESTARTED


def _in_thread(job: Callable[[], None]) -> None:
    threading.Thread(target=job, name="node-probe", daemon=True).start()


class NodeWatch:
    """The disruption detector of one wake. Thread safe: the main session, every lane and the Driver report to it.

    grace_s returns how long the node may answer nothing before the core probes it, read at each failure so it
    follows the pace measured now. probe is the core's own look at the node (one at a time, counted in probes), run
    by start_probe (its own thread unless a test runs it in place). seen holds the node's process start times known
    so far; the organism shares one set across its wakes. clock is time.monotonic unless a test moves it by hand."""

    def __init__(
        self, grace_s: Callable[[], float], probe: Probe, clock: Callable[[], float] = time.monotonic, *,
        seen: set[float] | None = None, start_probe: Callable[[Callable[[], None]], None] = _in_thread,
    ) -> None:
        self._grace_s = grace_s
        self._probe = probe
        self._clock = clock
        self._start_probe = start_probe
        self._seen = seen if seen is not None else set()
        self._lock = threading.Lock()
        self._silent_since: float | None = None
        self._failures = 0
        self._last_answer: float | None = None
        self._reason = ""
        self._bound: list[threading.Event] = []
        self._probing = False
        self._idle = threading.Event()
        self._idle.set()
        self.probes = 0
        self.tripped = threading.Event()

    @property
    def disruption(self) -> str:
        """What disrupted the node in plain words ("" while nothing did)."""
        with self._lock:
            return self._reason

    def bind(self, event: threading.Event) -> None:
        """Set event once the watch trips (at once when it has tripped already)."""
        with self._lock:
            self._bound.append(event)
            tripped = bool(self._reason)
        if tripped:
            event.set()

    def saw_start(self, started: float) -> None:
        """The node's process start time, read from its metrics. Only one newer than every time seen is suspect."""
        with self._lock:
            if not self._seen or started <= max(self._seen):
                self._seen.add(started)
                return
        self._suspect(0.0, started)

    def answered(self) -> None:
        """The node answered (a 429 included): any silence ends."""
        with self._lock:
            self._heard()

    def failed(self, seconds: float) -> None:
        """One attempt refused, reset or answered with a 5xx after seconds. Suspect once the node has answered
        nothing for longer than the grace, over at least SILENCE_FAILURES failed attempts."""
        silence, failures = self._silence(seconds, 1)
        if failures >= SILENCE_FAILURES and silence > self._grace_s():
            self._suspect(silence)

    def cut(self, seconds: float = 0.0) -> None:
        """A call attempt cut by time at its full budget after seconds: suspect at once."""
        self._suspect(self._silence(seconds, 0)[0])

    def silent(self) -> None:
        """A call used up every doubling of its time without an answer (core.llm.ModelNodeSilent): suspect at once."""
        self._suspect(self._silence(0.0, 0)[0])

    def wait_for_probe(self, beat: Callable[[], None]) -> None:
        """Return once no probe runs, calling beat every PROBE_BEAT_S meanwhile (the runner's heartbeat)."""
        while not self._idle.wait(PROBE_BEAT_S):
            beat()

    def _heard(self) -> None:
        """The node answered now: the silence and the failed attempts in a row start from zero. Call it with the lock held."""
        self._last_answer = self._clock()
        self._silent_since = None
        self._failures = 0

    def _silence(self, seconds: float, failures: int) -> tuple[float, int]:
        """Count an attempt that got no answer after seconds: how long the node has answered nothing, and the failed
        attempts in a row."""
        with self._lock:
            now = self._clock()
            began = max(now - seconds, self._last_answer if self._last_answer is not None else now - seconds)
            self._silent_since = began if self._silent_since is None else min(self._silent_since, began)
            self._failures += failures
            return now - self._silent_since, self._failures

    def _suspect(self, silence: float, started: float | None = None) -> None:
        """Probe the node, unless the watch tripped or a probe runs already."""
        with self._lock:
            if self._reason or self._probing:
                return
            self._probing = True
            self.probes += 1
            self._idle.clear()
            seen, since = frozenset(self._seen), self._clock() - silence
        self._start_probe(lambda: self._run_probe(seen, since, started))

    def _run_probe(self, seen: frozenset[float], since: float, started: float | None) -> None:
        try:
            verdict = self._probe(seen)
        except Exception:
            log.exception("the core's own probe of the model node failed; nothing is voided on it, fix the probe")
            verdict = NODE_UP
        try:
            self._settle(verdict, since, started)
        finally:
            with self._lock:
                self._probing = False
            self._idle.set()

    def _settle(self, verdict: str, since: float, started: float | None) -> None:
        """Act on what the probe found: a start time it looked at is known from now on, an answer ends the silence,
        a node down or restarted trips the watch."""
        with self._lock:
            if started is not None:
                self._seen.add(started)
            if verdict == NODE_UP:
                self._heard()
            silence = self._clock() - since
        if verdict == NODE_RESTARTED:
            self._trip(RESTARTED)
        elif verdict == NODE_DOWN:
            self._trip(STOPPED.format(seconds=silence))

    def _trip(self, reason: str) -> None:
        with self._lock:
            if self._reason:
                return
            self._reason = reason
            bound = list(self._bound)
        log.warning("%s (confirmed by the core's own probe): the wake is ended and voided, and a fresh wake starts "
                    "once the node answers again", reason)
        self.tripped.set()
        for event in bound:
            event.set()


def await_node(
    answers: Callable[[], bool], backoff_s: Callable[[int], float], should_stop: Callable[[], bool],
    sleep: Callable[[float], None], tick_s: float,
) -> bool:
    """Wait until answers() says the node answers again, trying again after backoff_s(attempt), slept in ticks of at
    most tick_s that each ask should_stop (which also keeps the heartbeat fresh). True once the node answers, False
    as soon as should_stop says the runner shuts down."""
    attempt = 0
    while not should_stop():
        if answers():
            return True
        if not _rest(backoff_s(attempt), tick_s, should_stop, sleep):
            return False
        attempt = min(attempt + 1, 30)
    return False


def _rest(seconds: float, tick_s: float, should_stop: Callable[[], bool], sleep: Callable[[float], None]) -> bool:
    """Sleep seconds in ticks of at most tick_s; False as soon as should_stop says the runner shuts down."""
    slept = 0.0
    while slept < seconds:
        if should_stop():
            return False
        step = min(tick_s, seconds - slept)
        sleep(step)
        slept += step
    return True
