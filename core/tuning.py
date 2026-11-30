"""Tuning (DESIGN.md 6b): the organism's tune tool, the Driver's settings, and the core's own self-tuning.

Every change goes through Tuning.apply into state/options.json, inside the
option's range, and is logged in state/tuning.jsonl. A change by the organism, the
Driver or the cortex's self_tune is judged over the next tune_window wakes: when yield fell, the core
puts the old value back and appends one lesson line to body memory/lessons.md.
Only options on the TUNABLE allow-list can be set this way; every other option
is the owner's and is refused. The owner can lock any option from the dashboard.
Self-tuning reads the last Tuning.window() wakes, keeps each option inside its own
range, and leaves alone a value the organism or the Driver set within that window.
"""

from __future__ import annotations

import logging
import statistics
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from core.errors import OptionError, ToolRefused
from core.loops import gain, world_gain
from core.outcome import NOVELTY_CREDIT, WakeOutcome
from core.cortex_host import CORTEX, PolicyHost
from core.lanes import mind_absent
from core.referee import JsonlLog
from core.selfapply import OPTION_MOVES_FILE, LiveRecord
from core.settings import (
    OPTION_SPECS, REASONING_OFF, REWARD_CHECKS, Paths, Settings, current_options, load_settings, read_options, reset_option,
    write_options,
)
from core.tools import write_inside
from core.vitals import counted_rows, read_state, write_state

log = logging.getLogger("organism.tuning")

# The one gate for tune and the Driver: an allow-list. An option not named here is the owner's, including
# every option added later until someone adds it here on purpose.
TUNABLE = frozenset({
    # Loops
    "exam_every", "explore_after", "reverts_before_prune", "pain_window",
    "loops_max_live", "loops_floor_every", "loops_dormant_after", "loops_dormant_every", "loops_yield_decay",
    "loops_stagnant_spread", "tune_window", "selftune_every", "driver_every",
    # Drives
    "hunger_rate", "curiosity_rate", "mastery_rate", "boredom_rate", "purpose_rate", "drive_fall", "play_below",
    "digest_window", "boredom_window", "questions_shown",
    # Pace, Lanes, Mind
    "wake_interval_s", "max_steps", "wake_timeout_s", "lane_max_steps", "lane_timeout_s",
    "reasoning_effort", "max_tokens", "temperature",
    # Context
    "main_compact_tokens", "lane_compact_tokens", "compact_keep_messages", "journal_entries", "lessons_chars",
    "objective_chars", "inbox_chars", "next_chars", "listing_entries", "read_cap_chars", "output_cap_chars",
    # Voice
    "chat_max_steps", "thread_entries",
})
WHO = ("organism", "driver", "core", "cortex")  # the cortex's self_tune moves are judged like the organism's own
REASON_CHARS = 300
GAIN_WINDOW = 50
MIN_SAMPLES = 10  # the smallest evidence window (Tuning.window)
STEPS_FLOOR = 10  # the kernel's floor under the step budgets the cortex may move (max_steps, lane_max_steps)
STEP_OPTIONS = ("max_steps", "lane_max_steps")
# The options self-tuning may move, in the order the cortex's self_tune answers them (P-41 S7).
SELF_TUNED = ("max_steps", "wake_timeout_s", "lane_max_steps", "lane_timeout_s", "wake_interval_s", "exam_every")
# The history keys the cortex's self_tune reads: only these go into its input, so the line stays small.
RECORD_KEYS = ("steps", "end_reason", "wall_s", "lanes", "lanes_timed_out", "lanes_step_limit", "lane_seconds_max",
               "lane_steps_finished_max", "lane_seconds_finished_max")
# The owner's caps on what self-tuning may move an option to (P-57 F1): the loops setting holding each cap.
SELF_TUNE_CAPS = {"wake_interval_s": "selftune_interval_max_s", "exam_every": "selftune_exam_every_max"}
LESSONS_FILE = "memory/lessons.md"


class PaceGauge(Protocol):
    """What self-tuning reads from the model's measured pace (core.speed): whether it has slowed. The pace's call
    budget is a floor the sessions apply at run time (core.speed.Pace.session_time_s, wake_time_s); it is no
    evidence of what wakes or lanes need, so self-tuning never stores it."""

    def slowed(self) -> bool: ...


def is_tunable(option: str) -> bool:
    """Whether the organism or the Driver may set option: it is on the allow-list and still registered."""
    return option in TUNABLE and option in OPTION_SPECS


def _mean(values: list[float]) -> float:
    return statistics.fmean(values) if values else 0.0


def _count(record: dict[str, object], key: str) -> float:
    value = record.get(key)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _recent_entry(outcome: WakeOutcome, value: float) -> dict[str, object]:
    """One wake as self-tuning reads it (P-57 F1). Under the World reward only a wake whose exams were graded is
    "graded" (its gain is a verdict now; any other wake is paid later), and "practice_gain" is what its practice results
    paid, None when it graded none: a novelty sitting never moves a practice level, so it says nothing of the exam
    cadence. Under "checks" every wake is graded and there is no practice_gain: the levels before and after speak."""
    entry: dict[str, object] = {"loop": outcome.loop, "verdict": outcome.verdict, "gain": value,
                                "before": outcome.world_level_before, "after": outcome.world_level_after}
    if outcome.reward == REWARD_CHECKS:
        return entry | {"full": bool(outcome.world) and all(result.full_marks for result in outcome.world), "graded": True}
    practice = [result for result in outcome.world if result.credit_key != NOVELTY_CREDIT]
    return entry | {"full": bool(practice) and all(result.full_marks for result in practice), "graded": bool(outcome.world),
                    "practice_gain": world_gain(practice) if practice else None}


@dataclass(frozen=True)
class Change:
    option: str
    old: object
    new: object
    reason: str
    who: str


class Tuning:
    """Thread-safe: the dashboard locks options and the Driver tunes while wakes run."""

    def __init__(self, paths: Paths, settings: Callable[[], Settings]) -> None:
        self._paths = paths
        self._settings = settings
        self._lock = threading.RLock()
        self._file = paths.state / "tuning.json"
        self._journal_file = paths.state / "tuning.jsonl"

    def _load(self) -> dict[str, object]:
        data = read_state(self._file)
        for key in ("locks", "pending", "gains", "recent"):
            data.setdefault(key, [])
        data.setdefault("changes", {})
        data.setdefault("wake", 0)
        return data

    def _journal(self, entry: dict[str, object]) -> None:
        JsonlLog(self._journal_file, self._settings().storage.jsonl_max_bytes).append({"time": time.strftime("%Y-%m-%d %H:%M:%S"), **entry})

    # ------------------------------------------------------------ changing an option

    def _refusal(self, option: str, reason: str, who: str) -> str | None:
        if who not in WHO:
            return f"who must be one of {', '.join(WHO)}, got {who!r}."
        if not is_tunable(option):
            return (f"{option!r} is the owner's: only the owner sets it, from the dashboard. Options you may tune: "
                    f"{', '.join(sorted(TUNABLE))}. To change {option}, ask the owner with tell_owner.")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > REASON_CHARS:
            return f"give a reason of 1 to {REASON_CHARS} characters: it is journalled and judged with the change."
        return None

    def apply(self, option: str, value: object, reason: str, who: str) -> str:
        """Set one option inside its range. Returns what happened; a refusal starts with REFUSED. Setting the value
        it already has changes nothing: no new judgement and no new hold on self-tuning (_held)."""
        refusal = self._refusal(option, reason, who)
        if refusal:
            return f"REFUSED: {refusal}"
        with self._lock:
            data = self._load()
            if option in data["locks"]:  # type: ignore[operator]
                return f"REFUSED: the owner locked {option} on the dashboard, so it stays where it is. Tune something else."
            stored = read_options(self._paths.options)
            old = current_options(self._settings())[option]
            if option == "reasoning_effort" and REASONING_OFF in (old, value, stored.get(option)):  # saved off counts too
                return (f"REFUSED: reasoning_effort {REASONING_OFF} is the owner's: it stops the field being sent to a "
                        "model server that refuses it, so only the owner switches it on or off. Ask the owner with tell_owner.")
            try:
                new = write_options(self._paths.options, {option: value}, self._settings())[option]
            except OptionError as error:
                return f"REFUSED: {error}"
            if new == old:
                return f"{option} is already {new}: nothing changed, so nothing new is judged and no hold starts."
            self._remember(data, Change(option, old, new, reason.strip(), who), stored)
            write_state(self._file, data)
        self._journal({"option": option, "from": old, "to": new, "who": who, "reason": reason.strip()})
        if who in ("core", "cortex"):
            return f"{option} moved from {old} to {new}: {reason.strip()}"
        window = self._settings().loops.tune_window
        return (f"{option} set from {old} to {new}; it applies from the next wake. It is judged over the next {window} "
                f"{self._unit()}s: if yield falls, the core puts it back and writes the lesson.")

    def _unit(self) -> str:
        """What a judgement window counts (P-57 F7): graded exams under the World reward, where only they pay; wakes
        under "checks"."""
        return "wake" if self._settings().steer.reward == REWARD_CHECKS else "graded exam"

    def _remember(self, data: dict[str, object], change: Change, stored: dict[str, object]) -> None:
        """Record the change; a change by the organism or the Driver waits to be judged over the next wakes."""
        data["changes"][change.option] = {"value": change.new, "old": change.old, "who": change.who,  # type: ignore[index]
                                          "reason": change.reason, "wake": data["wake"]}
        pending = [item for item in data["pending"] if item["option"] != change.option]  # type: ignore[union-attr, index]
        if change.who != "core":
            window = self._settings().loops.tune_window
            pending.append({
                "option": change.option, "value": change.new, "old": change.old, "had_previous": change.option in stored,
                "previous": stored.get(change.option), "who": change.who, "reason": change.reason, "wake": data["wake"],
                "before": list(data["gains"])[-window:], "after": [],  # type: ignore[call-overload]
            })
        data["pending"] = pending

    # ------------------------------------------------------------ judging what followed

    def judge(self, outcome: WakeOutcome) -> None:
        """Count this wake's gain toward every pending tune; undo a tune whose window closed with lower yield. Under
        the World reward only a graded practice exam counts, with what its practice results paid, and a failed or
        reverted wake with its -1 (P-57 F7): any other wake is paid later, so a window of wakes would judge exam phase,
        not the tune."""
        value = gain(outcome)
        entry = _recent_entry(outcome, value)
        counted = value if outcome.reward == REWARD_CHECKS or not outcome.kept else entry["practice_gain"]
        with self._lock:
            data = self._load()
            data["wake"] = outcome.wake_number
            data["recent"] = [*data["recent"], entry][-GAIN_WINDOW:]  # type: ignore[misc]
            if counted is None:
                write_state(self._file, data)
                return
            data["gains"] = [*data["gains"], counted][-GAIN_WINDOW:]  # type: ignore[misc]
            window, waiting, lessons = self._settings().loops.tune_window, [], []
            for item in data["pending"]:  # type: ignore[union-attr]
                item["after"].append(counted)
                if len(item["after"]) < window:
                    waiting.append(item)
                    continue
                lessons.append(self._close(data, item, outcome.wake_number))
            data["pending"] = waiting
            write_state(self._file, data)
        for lesson in filter(None, lessons):
            self._write_lesson(lesson)

    def _close(self, data: dict[str, object], item: dict[str, object], wake: int) -> str | None:
        """Keep or undo one tune at the end of its window; the lesson line when it was undone."""
        before, after = _mean(item["before"]), _mean(item["after"])  # type: ignore[arg-type]
        option = str(item["option"])
        if not item["before"] or after >= before:
            self._journal({"option": option, "judged": "kept", "yield_before": before, "yield_after": after})
            return None
        if option in data["locks"] or read_options(self._paths.options).get(option) != item["value"]:  # type: ignore[operator]
            self._journal({"option": option, "judged": "lower yield, left alone: changed or locked since", "yield_before": before, "yield_after": after})
            return None
        try:
            if item["had_previous"]:
                write_options(self._paths.options, {option: item["previous"]}, self._settings())
            else:
                reset_option(self._paths.options, option, self._settings())
        except OptionError as error:
            log.warning("could not undo the tune of %s: %s", option, error)
            return None
        data["changes"][option] = {"value": item["old"], "old": item["value"], "who": "core", "wake": wake,  # type: ignore[index]
                                   "reason": f"undone: yield fell from {before:.2f} to {after:.2f} after the {item['who']}'s tune"}
        self._journal({"option": option, "judged": "undone", "yield_before": before, "yield_after": after, "back_to": item["old"]})
        return (f"- wake {wake}: the tune of {option} from {item['old']} to {item['value']} by the {item['who']} "
                f"({item['reason']}) lowered yield from {before:.2f} to {after:.2f} a {self._unit()}, so the core put it back.\n")

    def _write_lesson(self, line: str) -> None:
        body = self._paths.body
        try:
            write_inside(body, None, body / LESSONS_FILE, line.encode("utf-8"), append=True)
        except (OSError, ToolRefused) as error:
            log.warning("could not write the tune lesson into %s: %s", LESSONS_FILE, error)

    # ------------------------------------------------------------ the owner's locks and the dashboard

    def lock(self, option: str, locked: bool) -> None:
        """The owner pins an option (from the dashboard): tune, the Driver and self-tuning leave it alone."""
        if option not in OPTION_SPECS:
            raise OptionError(f"unknown option {option!r}. Known options: {', '.join(OPTION_SPECS)}.")
        with self._lock:
            data = self._load()
            locks = set(data["locks"]) - {option}  # type: ignore[arg-type]
            data["locks"] = sorted(locks | ({option} if locked else set()))
            write_state(self._file, data)
        self._journal({"option": option, "locked": locked, "who": "owner"})

    def status(self) -> list[dict[str, object]]:
        """Every option tune may set: option, value, default, last_change, who, reason, locked."""
        with self._lock:
            data = self._load()
        values = current_options(self._settings())
        defaults = current_options(load_settings(self._paths.config_file))
        changes: dict[str, dict[str, object]] = data["changes"]  # type: ignore[assignment]
        return [{
            "option": name, "value": values[name], "default": defaults[name],
            "last_change": changes.get(name, {}).get("wake"), "who": changes.get(name, {}).get("who", ""),
            "reason": changes.get(name, {}).get("reason", ""), "locked": name in data["locks"],  # type: ignore[operator]
        } for name in OPTION_SPECS if is_tunable(name)]

    # ------------------------------------------------------------ the core's own self-tuning

    def window(self) -> int:
        """The wakes self-tuning judges by: tune_window, never under MIN_SAMPLES, so a change in how wakes go
        shows within a handful of wakes. The dashboard's history_rows is a display cap, never evidence here."""
        return max(MIN_SAMPLES, self._settings().loops.tune_window)

    def self_tune(self, records: list[dict[str, object]], node_load: float | None = None, pace: PaceGauge | None = None,
                  *, host: PolicyHost) -> list[str]:
        """Move wake interval, exam cadence, and the step and time budgets of wakes and lanes from what was measured.
        The moves are the cortex's self_tune policy (P-41 S7), asked through host. The kernel decides what it may
        move: only SELF_TUNED options the owner did not lock and the organism or the Driver did not set within the
        window, exam_every only with the world on, each inside its own range and one step from its value (the contract
        clamps every move there); the number of lanes is never offered. Each move is the cortex's: judged like a tune
        (judge), and undone with the change when the live slot's change is rolled back. records are the recent wake history rows; only the last window() count,
        and a wake the mind was absent for (core.lanes.mind_absent) or a voided wake is no sample. node_load is the
        model node's load as a share of its busy ceiling (None when unknown); pace gives whether the model slowed."""
        settings, window = self._settings(), self.window()
        with self._lock:
            data = self._load()
        counted = [record for record in counted_rows(records) if not mind_absent(record)][-window:]
        hook_input = {
            "records": [{key: record[key] for key in RECORD_KEYS if key in record} for record in counted],
            "recent": data["recent"][-window:], "node_load": node_load,  # type: ignore[index]
            "slowed": pace is not None and pace.slowed(), "window": window,
            "options": self._offered(settings, data, window),
        }
        result = host.call("self_tune", hook_input)
        moves: list[dict[str, object]] = result.output["moves"]  # type: ignore[assignment]
        stored = read_options(self._paths.options)
        lines = [self.apply(str(move["option"]), move["value"], str(move["reason"]), "cortex") for move in moves]
        if result.source == CORTEX:
            self._note_slot_moves([str(move["option"]) for move in moves], stored)
        return lines

    def _note_slot_moves(self, options: list[str], stored: dict[str, object]) -> None:
        """Remember which options the live slot's policy moved while its change is watched, and the value each had
        before that change's first move: a rollback of the change puts them back (core.selfapply.SelfApply)."""
        watch = LiveRecord(self._paths.live_record).watch()
        now = read_options(self._paths.options)
        moved = [option for option in options if option in now and (option not in stored or now[option] != stored[option])]
        if watch is None or not moved:
            return
        file = self._paths.selfapply / OPTION_MOVES_FILE
        with self._lock:
            data = read_state(file)
            mine: dict[str, dict[str, object]] = data.setdefault(str(watch["proposal"]), {})  # type: ignore[assignment]
            for option in moved:
                mine.setdefault(option, {"had_previous": option in stored, "previous": stored.get(option)})["value"] = now[option]
            write_state(file, data)

    def _offered(self, settings: Settings, data: dict[str, object], window: int) -> dict[str, dict[str, object]]:
        """Each option self-tuning may move now, with its value and its own range; the step budgets never under
        STEPS_FLOOR. An option whose last cortex move is still being judged waits for its verdict."""
        held, values = self._held(data, window), current_options(settings)
        judged = {str(item["option"]) for item in data["pending"] if item["who"] == "cortex"}  # type: ignore[union-attr, index]
        offered = {}
        for option in SELF_TUNED:
            if option in held or option in judged:
                log.info("self-tuning leaves %s alone: the %s set it and it is not judged yet", option, held.get(option, "cortex"))
            elif option not in data["locks"] and (option != "exam_every" or settings.world.enabled):  # type: ignore[operator]
                spec = OPTION_SPECS[option]
                low = max(spec.low, min(STEPS_FLOOR, values[option])) if option in STEP_OPTIONS else spec.low  # never forces a rise
                high = min(spec.high, getattr(settings.loops, SELF_TUNE_CAPS[option])) if option in SELF_TUNE_CAPS else spec.high
                offered[option] = {"value": values[option], "low": low, "high": high, "kind": "int" if spec.kind is int else "float"}
        return offered

    @staticmethod
    def _held(data: dict[str, object], window: int) -> dict[str, str]:
        """Options set by tune or the Driver fewer than window wakes ago, with who set it. The core's own evidence
        has not refilled since, so it does not fight a value set on purpose."""
        changes: dict[str, dict[str, object]] = data["changes"]  # type: ignore[assignment]
        now = int(_count(data, "wake"))
        return {option: str(change.get("who")) for option, change in changes.items()
                if change.get("who") in ("organism", "driver") and now - int(_count(change, "wake")) < window}
