"""The core's own RSI gauge (core/templates/OBJECTIVE.md, RSI): fitness gained per unit of energy, per epoch.

Counted only from the core's records, never from the organism's files: the gain of each wake is core.loops.row_gain of
its history row (under steer.reward "world" the whole World gain graded in it, never the loop ledger's retained share,
which shrinks as exams come further apart; P-57 F3), and its energy is the tokens it wrote (the row's tokens_out,
core.vitals.EnergyMeter). Voided wakes count for nothing, and under "world" so do the wakes paid by the old checks rule
(P-54). An epoch is steer.rsi_epoch_wakes counted wakes in a row, the owner's definition; the rate of an
epoch is its gain per RATE_TOKENS tokens written. RSI holds when that rate rises RSI_RISES epochs in a row.

Epochs are counted from an anchor wake kept in state/rsi_gauge.json, so their bounds never slide as history grows. Only
the wake moves the anchor (gauge_note): forward, to the first wake of the oldest epoch kept, once more than EPOCHS_KEPT
whole epochs lie behind it. Readers (measure, the dashboard) never write.
"""

from __future__ import annotations

import logging
from collections.abc import Callable
from dataclasses import dataclass, replace
from itertools import pairwise

from core.loops import row_gain
from core.owner_changes import owner_changes
from core.referee import JsonlLog
from core.settings import REWARD_WORLD, Paths, Settings
from core.vitals import VOIDED, read_state, write_state

log = logging.getLogger("organism.rsi_gauge")

ANCHOR_FILE = "rsi_gauge.json"  # in state/: {"wake": the first wake of the oldest epoch counted}
RATE_TOKENS = 100_000  # the rate is gain per this many tokens written
RSI_RISES = 5  # the objective: the rate rises across five epochs in a row
EPOCHS_KEPT = 12  # whole epochs kept behind the current one; the anchor moves past older ones
EPOCHS_SHOWN = 6  # whole epochs named in the line, newest last
ROWS_PER_WAKE = 2  # history rows read per counted wake: room for voided rows between them
GAUGE_HEAD = "Improvement rate (gain per 100k tokens written, counted by the core from its own records)"
GAUGE_SECTION = "Improvement rate (the core's count)"  # the wake prompt's section holding the gauge line


@dataclass(frozen=True)
class Epoch:
    """Counted wakes in a row: the first one's number, how many, their gain, the tokens they wrote, the last one's
    number, and what the owner changed that counts from inside it (P-57 F11: such an epoch's gain may be the owner's)."""

    first_wake: int
    wakes: int
    gain: float
    tokens_out: int
    last_wake: int = 0
    owner: tuple[str, ...] = ()

    @property
    def rate(self) -> float | None:
        """Gain per RATE_TOKENS tokens written; None for an epoch that wrote none."""
        return self.gain / self.tokens_out * RATE_TOKENS if self.tokens_out > 0 else None

    def add(self, gained: float, tokens: int, wake: int) -> Epoch:
        return Epoch(self.first_wake, self.wakes + 1, self.gain + gained, self.tokens_out + tokens, wake, self.owner)


@dataclass(frozen=True)
class Gauge:
    """The whole epochs counted (oldest first), the current one (None before any wake) and the epoch length."""

    epoch_wakes: int
    closed: tuple[Epoch, ...]
    current: Epoch | None

    def rising(self) -> int:
        """Whole epochs in a row, newest last, whose rate rose over the one before. An epoch holding an owner change
        ends the run: OBJECTIVE says a gain the owner made does not count."""
        return _streak(self.closed, lambda before, after: not after.owner and _rose(before, after))

    def not_risen(self) -> int:
        """Whole epochs in a row, newest last, whose rate did not rise (an epoch without a rate included)."""
        return _streak(self.closed, lambda before, after: not _rose(before, after), unmeasured=True)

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
        """Whether the rate rose, in one sentence, then the epochs shown that hold an owner change; before two whole
        epochs, how long until it can be told."""
        return self._rise_text() + self._owner_text()

    def _rise_text(self) -> str:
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

    def _owner_text(self) -> str:
        """The epochs shown that hold an owner change, named; "" when none does."""
        shown = [*self.closed[-EPOCHS_SHOWN:], *([self.current] if self.current is not None else [])]
        named = [f"from wake {epoch.first_wake} ({', '.join(epoch.owner)})" for epoch in shown if epoch.owner]
        return f" Epochs holding an owner change, which never count toward RSI: {'; '.join(named)}." if named else ""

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


def _rose(before: Epoch, after: Epoch) -> bool:
    """Whether after's rate is above before's; the caller checks both are measured."""
    return (after.rate or 0.0) > (before.rate or 0.0)


def _streak(epochs: tuple[Epoch, ...], rose: Callable[[Epoch, Epoch], bool], unmeasured: bool = False) -> int:
    """Pairs in a row at the end of epochs that pass rose(before, after); a pair with an unmeasured rate passes as
    unmeasured says."""
    count = 0
    for before, after in reversed(list(pairwise(epochs))):
        passed = unmeasured if before.rate is None or after.rate is None else rose(before, after)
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


def _epoch(rows: list[dict[str, object]], reward: str) -> Epoch:
    """One epoch of counted history rows: core.loops.row_gain of each."""
    epoch = Epoch(_whole(rows[0].get("wake")) or 0, 0, 0.0, 0)
    for row in rows:
        epoch = epoch.add(row_gain(row, reward), int(_number(row.get("tokens_out"))), _whole(row.get("wake")) or 0)
    return epoch


def _owner_in(changes: list[tuple[int, str]], after: int, before: int | None) -> tuple[str, ...]:
    """What the owner changed at wakes from after up to (not at) before, None for no end. A change at wake W counts
    from wake W + 1, so it belongs to the epoch holding W + 1."""
    return tuple(dict.fromkeys(what for wake, what in changes if wake >= after and (before is None or wake < before)))


def _cut_epochs(rows: list[dict[str, object]], size: int, reward: str, changes: list[tuple[int, str]]) -> list[Epoch]:
    """Counted rows cut into epochs of size wakes, each holding the owner changes made from the last wake before it
    up to its own last wake; the epoch still open holds every later change too."""
    epochs, after = [], (_whole(rows[0].get("wake")) or 0) - 1
    for start in range(0, len(rows), size):
        epoch = _epoch(rows[start:start + size], reward)
        epochs.append(replace(epoch, owner=_owner_in(changes, after, epoch.last_wake if epoch.wakes == size else None)))
        after = epoch.last_wake
    return epochs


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
    changes = owner_changes(paths, settings.storage.jsonl_max_bytes)
    epochs = _cut_epochs(rows, size, settings.steer.reward, changes)
    if epochs[-1].wakes < size:
        return Gauge(size, tuple(epochs[:-1]), epochs[-1])
    last = epochs[-1].last_wake
    return Gauge(size, tuple(epochs), Epoch(last + 1, 0, 0.0, 0, last, _owner_in(changes, last, None)))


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
        log.exception("the RSI gauge could not be counted: this wake's note goes without it. Check state/history.jsonl "
                      "and state/%s", ANCHOR_FILE)
        return ""
    return gauge.text()
