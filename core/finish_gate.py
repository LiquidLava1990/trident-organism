"""The finish gate: before the main session's finish goes through, the core runs self/health.py and every MEASURE
check exactly as the referee will (core.referee.Referee: the judge identity, the same timeouts from Referee.time_for,
the same bootstrap). A check that ran out of time is named as timed out, with the seconds it was given.

While health fails, or a check that passes in last good fails now, finish is refused with the fenced end of what
failed and the wake goes on. A check made in this wake that fails is never a reason: it is listed for information.
The gate only advises. It judges, reverts and records no verdict; the referee runs again after the wake and stays the
only authority. While lanes of the wake still run it refuses too: the checks run only on a body at rest. It stays out
of the way when it cannot help: switched off (0 refusals allowed), the wake cancelled, its refusals used up, too few
steps or too little time left (judged from its last measured run), or any error of its own, which is logged and named
in one line of the finish result.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable
from pathlib import Path

from core.lanes import SessionProgress
from core.referee import HEALTH_SCRIPT, HealthResult, Referee, Score, failing_name, failure_detail, health_failure, regressions
from core.tools import FinishVerdict
from core.vitals import read_state, write_state

log = logging.getLogger("organism.finish_gate")

FINISH_GATE_FILE = "finish_gate.json"  # in state/: how long the gate's last full run of health and the checks took
STEPS_NEEDED = 2  # a refusal helps only while a step to fix and a step to call finish again are left
TIME_FACTOR = 2.0  # and time for this run of the checks plus one more


class FinishGate:
    """The core.tools.FinishCheck of one wake's main session. refusals counts the times it refused finish."""

    def __init__(self, referee: Referee, before: Score, limit: int, progress: SessionProgress, state: Path, *,
                 running_lanes: Callable[[], int], cancel: threading.Event) -> None:
        """before is the score of last good; limit the owner's finish_refusals_max; state the core's state folder;
        running_lanes() the lanes of this wake still running; cancel the wake's cancel event."""
        self._referee = referee
        self._before = before
        self._limit = limit
        self._progress = progress
        self._record = state / FINISH_GATE_FILE
        self._running_lanes = running_lanes
        self._cancel = cancel
        self.refusals = 0

    def before_finish(self) -> FinishVerdict:
        """Refuse finish, or let it through with a note. Never raises: an error here lets finish through."""
        try:
            return self._decide()
        except Exception as error:  # the gate must never stall or break a wake
            log.exception("the finish gate failed; finish goes through and the referee decides")
            return FinishVerdict(note=f"The core's check before finish could not run ({type(error).__name__}: {error}), so the referee decides as usual.")

    def _decide(self) -> FinishVerdict:
        if self._limit <= 0:
            return FinishVerdict()
        skipped = self._skip_reason()
        if skipped:
            return FinishVerdict(note=skipped)
        lanes = self._running_lanes()
        if lanes:
            self.refusals += 1
            return FinishVerdict(refusal=self._lanes_refusal(lanes))
        health, after = self._run()
        drafts = _drafts_line(self._before, after)
        regressed = regressions(self._before, after)
        if health.ok and not regressed:
            return FinishVerdict(note=drafts)
        self.refusals += 1
        return FinishVerdict(refusal=self._refusal(health, after, regressed, drafts))

    def _skip_reason(self) -> str:
        """Why the gate lets finish through unchecked, or "" when it runs."""
        if self._cancel.is_set():
            return "Finish went through unchecked: the wake is over (stopped or out of time), so the core did not start your checks."
        if self.refusals >= self._limit:
            return f"Finish was refused {_times(self.refusals)} this wake, the most allowed, so it went through unchecked: the referee decides."
        if self._progress.steps_left() < STEPS_NEEDED:
            return "Finish went through unchecked: too few steps are left in this wake to fix anything. The referee decides."
        return self._time_skip()

    def _time_skip(self) -> str:
        """The note when too little time is left for the last measured run, or "". A skip halves the stored time, so one
        slow run never switches the gate off for good: a later wake soon measures again."""
        last, left = self._last_seconds(), self._progress.seconds_left()
        if left >= last * TIME_FACTOR:
            return ""
        write_state(self._record, {"seconds": round(last / 2, 3)})
        return (f"Finish went through unchecked: {max(left, 0.0):.0f} s are left in this wake and the last run of your checks "
                f"took {last:.0f} s, too little time to fix anything. The referee decides.")

    def _count_line(self) -> str:
        return (f"(Refusal {self.refusals} of at most {self._limit} this wake; after that finish goes through unchecked and the "
                "referee decides.)")

    def _lanes_refusal(self, lanes: int) -> str:
        running = "1 lane is" if lanes == 1 else f"{lanes} lanes are"
        return (f"finish is not done: {running} still running. The core runs your checks only on a body at rest, so call "
                f"wait_lanes until they have finished, then call finish again. {self._count_line()}")

    def _last_seconds(self) -> float:
        seconds = read_state(self._record).get("seconds", 0.0)
        return float(seconds) if isinstance(seconds, (int, float)) and not isinstance(seconds, bool) else 0.0

    def _run(self) -> tuple[HealthResult, Score]:
        """health and every check, as the referee runs them, in one scoring pass with the referee's one budget; how
        long that took is kept for the time rule."""
        started = time.monotonic()
        with self._referee.scoring_pass():
            health = self._referee.health()
            after = self._referee.score()
        write_state(self._record, {"seconds": round(time.monotonic() - started, 3)})
        return health, after

    def _refusal(self, health: HealthResult, after: Score, regressed: list[str], drafts: str) -> str:
        names = ([] if health.ok else [HEALTH_SCRIPT]) + regressed
        failing = ", ".join(failing_name(name, after) for name in regressed)
        broken = ([health_failure(health, "fails")] if not health.ok else []) + (
            [f"checks that pass in your last good body fail now: {failing}"] if regressed else [])
        lines = [
            f"finish is not done: the core ran your checks the way the referee will, and {'; '.join(broken)}. "
            "Finishing now would undo the whole wake.",
            failure_detail(names, after.outputs | {HEALTH_SCRIPT: health.tail}),
            f"Fix it and call finish again, the wake is not over. {self._count_line()}",
        ]
        return "\n".join([*lines, drafts] if drafts else lines)


def _times(count: int) -> str:
    return "1 time" if count == 1 else f"{count} times"


def _drafts_line(before: Score, after: Score) -> str:
    """The checks new since last good that fail: allowed (a check it cannot pass yet), named for information."""
    drafts = sorted(name for name, ok in after.results.items() if not ok and name not in before.results)
    if not drafts:
        return ""
    return f"New checks of this wake that fail (allowed, a check you cannot pass yet is fine): {', '.join(drafts)}."
