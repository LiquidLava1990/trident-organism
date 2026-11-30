"""The core's own RSI gauge (core/templates/OBJECTIVE.md, RSI): fitness gained per unit of energy, per epoch.

Counted only from the core's records, never from the organism's files: the gain of each wake is core.loops.gain as
the loop ledger (state/loop_yield.jsonl) recorded it, and its energy is the tokens it wrote (the history row's
tokens_out, core.vitals.EnergyMeter). A history row the ledger lacks counts gain() of what the row says. Voided wakes
count for nothing, and under steer.reward "world" so do the wakes paid by the old checks rule (P-54). An epoch is steer.rsi_epoch_wakes counted wakes in a row, the owner's definition; the rate of an
epoch is its gain per RATE_TOKENS tokens written. RSI holds when that rate rises RSI_RISES epochs in a row.

Epochs are counted from an anchor wake kept in state/rsi_gauge.json, so their bounds never slide as history grows. Only
the wake moves the anchor (gauge_note): forward, to the first wake of the oldest epoch kept, once more than EPOCHS_KEPT
whole epochs lie behind it. Readers (measure, the dashboard) never write.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass
from itertools import pairwise

from core.loops import YIELD_LEDGER, gain
from core.outcome import WakeOutcome
from core.referee import JsonlLog
from core.settings import REWARD_CHECKS, REWARD_WORLD, Paths, Settings
from core.vitals import VOIDED, read_state, write_state

log = logging.getLogger("organism.rsi_gauge")

ANCHOR_FILE = "rsi_gauge.json"  # in state/: {"wake": the first wake of the oldest epoch counted}
RATE_TOKENS = 100_000  # the rate is gain per this many tokens written
RSI_RISES = 5  # the objective: the rate rises across five epochs in a row
EPOCHS_KEPT = 12  # whole epochs kept behind the current one; the anchor moves past older ones
EPOCHS_SHOWN = 6  # whole epochs named in the line, newest last
ROWS_PER_WAKE = 2  # history rows read per counted wake: room for voided rows between them
LEDGER_ROWS_PER_WAKE = 6  # loop ledger rows read per history row: notices and credits sit between the gains
GAUGE_HEAD = "Improvement rate (gain per 100k tokens written, counted by the core from its own records)"
GAUGE_SECTION = "Improvement rate (the core's count)"  # the wake prompt's section holding the gauge line


@dataclass(frozen=True)
class Epoch:
    """Counted wakes in a row: the first one's number, how many, their gain and the tokens they wrote."""

    first_wake: int
    wakes: int
    gain: float
    tokens_out: int

    @property
    def rate(self) -> float | None:
        """Gain per RATE_TOKENS tokens written; None for an epoch that wrote none."""
        return self.gain / self.tokens_out * RATE_TOKENS if self.tokens_out > 0 else None

    def add(self, gained: float, tokens: int) -> Epoch:
        return Epoch(self.first_wake, self.wakes + 1, self.gain + gained, self.tokens_out + tokens)


@dataclass(frozen=True)
class Gauge:
    """The whole epochs counted (oldest first), the current one (None before any wake) and the epoch length."""

    epoch_wakes: int
    closed: tuple[Epoch, ...]
    current: Epoch | None

    def rising(self) -> int:
        """Whole epochs in a row, newest last, whose rate rose over the one before."""
        return _streak(self._rates(), lambda before, after: after > before)

    def not_risen(self) -> int:
        """Whole epochs in a row, newest last, whose rate did not rise (an epoch without a rate included)."""
        return _streak(self._rates(), lambda before, after: not after > before, unmeasured=True)

    def _rates(self) -> list[float | None]:
        return [epoch.rate for epoch in self.closed]

    def counted(self) -> int:
        return sum(epoch.wakes for epoch in self.closed) + (self.current.wakes if self.current else 0)

    def text(self) -> str:
        """The kernel fact: one line on the rate per epoch and whether it rose."""
        if len(self.closed) < 2:
            first = f"first epoch {_rate_text(self.closed[0].rate)}; " if self.closed else ""
            return f"{GAUGE_HEAD}: {first}{self._current_text()}. {self.trend()}"
        rates = ", ".join(_rate_text(epoch.rate) for epoch in self.closed[-EPOCHS_SHOWN:])
        return f"{GAUGE_HEAD}, last epochs oldest first: {rates}; {self._current_text()}. {self.trend()}"

    def trend(self) -> str:
        """Whether the rate rose, in one sentence; before two whole epochs, how long until it can be told."""
        if len(self.closed) < 2:
            return (f"{_wakes(2 * self.epoch_wakes - self.counted())} until the first comparison of two epochs; RSI needs the "
                    f"rate to rise {RSI_RISES} epochs in a row.")
        rising, flat = self.rising(), self.not_risen()
        if rising >= RSI_RISES:
            return f"Risen {rising} epochs in a row: the objective's RSI measure ({RSI_RISES} in a row) holds."
        if rising:
            return f"Rising {_epochs(rising)} in a row; RSI needs {RSI_RISES}."
        if flat >= 2:
            return f"Not risen for {flat} epochs in a row; RSI needs {RSI_RISES} rises in a row."
        return f"Not risen in the last epoch; RSI needs {RSI_RISES} rises in a row."

    def _current_text(self) -> str:
        current = self.current
        if current is None:
            return "no wake counted yet"
        if current.wakes == 0:
            return f"current epoch just began (0 of {self.epoch_wakes} wakes)"
        return f"current epoch so far {_rate_text(current.rate)} ({current.wakes} of {self.epoch_wakes} wakes)"

    def as_dict(self) -> dict[str, object]:
        """The gauge for the dashboard status."""
        shown = self.closed[-EPOCHS_SHOWN:]
        return {
            "epoch_wakes": self.epoch_wakes, "rates": [_rounded(epoch.rate) for epoch in shown],
            "latest_rate": _rounded(shown[-1].rate) if shown else None,
            "current_rate": _rounded(self.current.rate) if self.current else None,
            "current_wakes": self.current.wakes if self.current else 0, "rising": self.rising(), "not_risen": self.not_risen(),
            "caption": f"{self.epochs_text()}{self.trend()}",
        }

    def epochs_text(self) -> str:
        """The dashboard tile's list: the whole epochs shown, oldest first, and the current one; "" before any epoch."""
        if not self.closed:
            return ""
        rates = ", ".join(_rate_text(epoch.rate) for epoch in self.closed[-EPOCHS_SHOWN:])
        current = self.current
        now = f"; now {_rate_text(current.rate)} ({current.wakes} of {self.epoch_wakes} wakes)" if current and current.wakes else ""
        return f"Epochs oldest first: {rates}{now}. "


def _streak(rates: list[float | None], rose: Callable[[float, float], bool], unmeasured: bool = False) -> int:
    """Pairs in a row at the end of rates that pass rose(before, after); a pair with an unmeasured rate passes as
    unmeasured says."""
    count = 0
    for before, after in reversed(list(pairwise(rates))):
        passed = unmeasured if before is None or after is None else rose(before, after)
        if not passed:
            break
        count += 1
    return count


def _rate_text(rate: float | None) -> str:
    return "n/a (no tokens written)" if rate is None else f"{rate:.2f}"


def _rounded(rate: float | None) -> float | None:
    return None if rate is None else round(rate, 3)


def _wakes(count: int) -> str:
    return "1 more wake" if count == 1 else f"{count} more wakes"


def _epochs(count: int) -> str:
    return "1 epoch" if count == 1 else f"{count} epochs"


# ---------------------------------------------------------------- reading the core's records


def _whole(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _number(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _ledger_gains(paths: Paths, settings: Settings, rows: int) -> dict[int, float]:
    """The gain the loop book recorded for each wake it learned from (LoopBook.record)."""
    ledger = JsonlLog(paths.state / YIELD_LEDGER, settings.storage.jsonl_max_bytes).tail(rows * LEDGER_ROWS_PER_WAKE)
    return {wake: _number(row.get("gain")) for row in ledger
            if "event" not in row and (wake := _whole(row.get("wake"))) is not None and "gain" in row}


def _row_gain(row: dict[str, object]) -> float:
    """gain() of what a history row says, for a wake the loop ledger lacks (World levels unknown: no rise counted)."""
    verdict = str(row.get("verdict") or "")
    label = str(row.get("label") or "")
    outcome = WakeOutcome(
        wake_number=_whole(row.get("wake")) or 0, loop=str(row.get("loop") or ""), urge=str(row.get("urge") or ""),
        verdict=label if verdict == "KEPT" and label else verdict, reason="", score_before=0, score_after=0,
        world_level_before=None, world_level_after=None, model_calls=0, tokens_out=0, lane_seconds=0.0, seconds=0.0,
        lanes_peak=1, lanes_allowed=1, intake=(), prediction="", prediction_hit=None, kinds=(),
        reward=REWARD_CHECKS, world=(),  # a row the ledger lacks is counted by its label: World results are unknown
    )
    return gain(outcome)


def _counted_rows(paths: Paths, settings: Settings) -> list[dict[str, object]]:
    """The history rows of counted wakes (not voided), oldest first, one per wake."""
    limit = (EPOCHS_KEPT + 2) * settings.steer.rsi_epoch_wakes * ROWS_PER_WAKE
    rows = JsonlLog(paths.history, settings.storage.jsonl_max_bytes).tail(limit)
    by_wake = {wake: row for row in rows if (wake := _whole(row.get("wake"))) is not None and row.get("verdict") != VOIDED}
    counted = [by_wake[wake] for wake in sorted(by_wake)]
    return _world_era(counted) if settings.steer.reward == REWARD_WORLD else counted


def _world_era(rows: list[dict[str, object]]) -> list[dict[str, object]]:
    """Under the World reward, the rows from the first one that carries a World gain (P-49 wrote it from then on).
    Rows before it were paid by self-written checks: their rates are not comparable, so they are never counted."""
    first = next((index for index, row in enumerate(rows) if "world_gain" in row), None)
    return rows if first is None else rows[first:]


def _anchor(paths: Paths) -> int | None:
    return _whole(read_state(paths.state / ANCHOR_FILE).get("wake"))


def _epoch(rows: list[dict[str, object]], gains: dict[int, float]) -> Epoch:
    """One epoch of counted history rows: the ledger's gain of each wake, else gain() of its row."""
    epoch = Epoch(_whole(rows[0].get("wake")) or 0, 0, 0.0, 0)
    for row in rows:
        wake = _whole(row.get("wake")) or 0
        epoch = epoch.add(gains[wake] if wake in gains else _row_gain(row), int(_number(row.get("tokens_out"))))
    return epoch


def measure(paths: Paths, settings: Settings) -> Gauge:
    """The gauge from the core's records, epochs counted from the anchor wake (the oldest counted wake read when there
    is none yet). Read only."""
    size = settings.steer.rsi_epoch_wakes
    rows = _counted_rows(paths, settings)
    anchor = _anchor(paths)
    if anchor is not None:
        rows = [row for row in rows if (_whole(row.get("wake")) or 0) >= anchor]
    if not rows:
        return Gauge(size, (), None)
    gains = _ledger_gains(paths, settings, len(rows))
    epochs = [_epoch(rows[start:start + size], gains) for start in range(0, len(rows), size)]
    if epochs[-1].wakes < size:
        return Gauge(size, tuple(epochs[:-1]), epochs[-1])
    return Gauge(size, tuple(epochs), Epoch((_whole(rows[-1].get("wake")) or 0) + 1, 0, 0.0, 0))


def _keep_anchor(paths: Paths, gauge: Gauge) -> None:
    """Fix the anchor at the first counted wake, and move it past whole epochs beyond EPOCHS_KEPT."""
    epochs = [*gauge.closed, *([gauge.current] if gauge.current is not None and gauge.current.wakes else [])]
    if not epochs:
        return
    first = epochs[max(0, len(gauge.closed) - EPOCHS_KEPT)].first_wake
    if first != _anchor(paths):
        write_state(paths.state / ANCHOR_FILE, {"wake": first})


def gauge_note(paths: Paths, settings: Settings) -> str:
    """The gauge's line for a wake's kernel facts; the anchor kept in step. A record that cannot be read or written
    never stops a wake: the line is left out and the error logged."""
    try:
        gauge = measure(paths, settings)
        _keep_anchor(paths, gauge)
    except Exception:  # the gauge is information only: it must never cost a wake
        log.exception("the RSI gauge could not be counted: this wake's note goes without it. Check state/history.jsonl, "
                      "state/%s and state/%s", YIELD_LEDGER, ANCHOR_FILE)
        return ""
    return gauge.text()
