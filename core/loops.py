"""Dynamic loops (DESIGN.md 6b): every wake that no reflex claims goes to a loop chosen by yield.

Built-in loops (improve, explore, exam, study, play) are the core's; the organism
adds its own as body/self/loops/<name>.json, read through the core's confined
reader and validated strictly. Records live in state/loops.json, the yield
ledger in state/loop_yield.jsonl. Selection is Thompson sampling on a decayed
Beta posterior of gain per energy, multiplied by the level of the drive the loop
feeds (6d), with a floor per live loop, a wider spread while stagnant, dormancy
after gainless runs and rare trials of dormant loops. gain() is the one gain
source: section 10 replaces it with fitness. Under steer.reward "world" (P-49)
it is the World's learning progress only, and a World gain at an exam is
credited per family to the wakes that ran since that family's last exam.
"""

from __future__ import annotations

import json
import logging
import operator
import os
import random
import re
import statistics
import threading
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from core.confine import is_inside_body
from core.cortex_host import PolicyHost
from core.errors import SeedError
from core.outcome import DRIVE_NAMES, FamilyGain, WakeOutcome
from core.referee import JsonlLog
from core.settings import REWARD_CHECKS, Paths, Settings
from core.tools import read_body_text
from core.vitals import read_state, write_state

log = logging.getLogger("organism.loops")

LIVE, DORMANT, RETIRED = "live", "dormant", "retired"
PLAY, PRUNE, EXAM = "play", "prune", "exam"
NEVER_DORMANT = (PLAY, EXAM)
FORCE_KINDS = ("EXPLORE", "EXAM", "PRUNE", "PLAY")
RESERVED_NAMES = frozenset({"birth", "heal-repair", "heal_repair", "owner", PRUNE})
WORLD_WEIGHT = 3.0  # gain per World level risen: it counts most
FIRST_MEETING_GAIN = 1.0  # a reserved family passed at its first meeting: new ground, a third of a level
RAN_KEPT = 200  # loop wakes remembered for the per-family World credit
IDLE_PENALTY = 0.25  # a wake that changed nothing spent energy for nothing
YIELD_LEDGER = "loop_yield.jsonl"  # in state/: one row per learned wake with its gain (LoopBook.record), and the notices
DIGEST_SHARE = 0.5  # share of a later gain credited to the loop whose intake fed it
PRIOR = 1.0
SHARE_WINDOW = 100
ENERGY_WINDOW = 50
SHARE_FACTORS = (0.1, 10.0)
LOOP_FILE_BYTES = 8192
LOOP_FILES_SCANNED = 64
TEXT_CAPS = {"purpose": 300, "instruction": 1500}
DEFINITION_KEYS = frozenset({"name", "purpose", "instruction", "feeds", "trigger", "min_gap"})
TRIGGER_CHARS = 200
_NAME = re.compile(r"^[a-z][a-z0-9_]{1,23}$")
_NUMBER = re.compile(r"-?\d+(?:\.\d+)?")
_OR = re.compile(r"\bor\b")
_AND = re.compile(r"\band\b")
_TERM = r"([a-z_][a-z0-9_]*|-?\d+(?:\.\d+)?)"
_CLAUSE = re.compile(rf"^\s*{_TERM}\s*(<=|>=|==|!=|<|>)\s*{_TERM}\s*$")
_OPERATORS: dict[str, Callable[[float, float], bool]] = {
    "<": operator.lt, "<=": operator.le, ">": operator.gt, ">=": operator.ge, "==": operator.eq, "!=": operator.ne,
}
Trigger = tuple[tuple[tuple[str, str, str], ...], ...]


class LoopError(SeedError):
    """A loop control request named an unknown loop or asked for an impossible change."""


@dataclass(frozen=True)
class LoopDef:
    name: str
    purpose: str
    instruction: str
    feeds: tuple[str, ...]
    trigger: str = ""
    min_gap: int = 1
    made_by: str = "core"
    needs_world: bool = False


@dataclass(frozen=True)
class LoopChoice:
    name: str
    instruction: str
    feeds: str
    reason: str


BUILTIN_LOOPS: tuple[LoopDef, ...] = (
    LoopDef("improve", "make yourself better at the objective, by one change",
            "You are healthy: make yourself better at the objective by one change. A check guards it and earns nothing: "
            "only exams pay, so aim at what the World tests you on.",
            ("mastery", "purpose")),
    LoopDef("explore", "try a kind of change not tried recently",
            "Try a different kind of change from the recent ones: a new idea, a new part of yourself, a new kind of tool.",
            ("curiosity", "boredom")),
    LoopDef(EXAM, "be tested by the World",
            "The World is testing you: fresh tasks are in world/. Write a solution.py beside each TASK.md. This is what "
            "pays you: a level risen, more hidden cases passed.",
            ("mastery",), trigger="kept_since_exam >= exam_every", needs_world=True),
    LoopDef("study", "take in something from outside and learn from it",
            "Take in something you have not read yet: an unread seed, a page, a repository. Write what you can use "
            "into memory/lessons.md, one line each, and use it in a later wake: unused intake comes back as hunger. "
            "Study that makes the next exam better is paid when that exam is graded.",
            ("hunger",)),
    LoopDef(PLAY, "make anything, with no goal",
            "Play: make anything you like, with no goal. A neutral result costs nothing here, and what you make is "
            "kept as a stepping stone.", ()),
)
_BUILTIN = {loop.name: loop for loop in BUILTIN_LOOPS}
FORCED_PRUNE = "You were told to prune: merge, forget or delete what is never used. One small, safe simplification."


def family_gain(result: FamilyGain) -> float:
    """One family's World learning progress at one exam: levels risen weigh most, then the change in hidden cases
    passed share at its level, then a first-meeting pass on a reserved family, and a dialect item's share of
    discriminating hidden cases passed at its one meeting (novel_share), weighed as a first meeting."""
    first = FIRST_MEETING_GAIN if result.first_pass else 0.0
    return WORLD_WEIGHT * result.levels_risen + result.share_change + first + FIRST_MEETING_GAIN * result.novel_share


def _credit_key(result: FamilyGain) -> str:
    """What a result's loop credit is counted since: its credit key (NOVELTY_CREDIT for a novelty result), else its family."""
    return result.credit_key or result.family


def world_gain(results: Sequence[FamilyGain]) -> float:
    """The World's learning progress graded in one wake: what BETTER means under steer.reward "world"."""
    return round(sum(family_gain(result) for result in results), 3)


def gain(outcome: WakeOutcome) -> float:
    """The one gain source: -1 for REVERTED and FAILED, else world_gain ("world") or the old rule ("checks"),
    less IDLE_PENALTY for an IDLE wake that is not play."""
    value = _checks_gain(outcome) if outcome.reward == REWARD_CHECKS else world_gain(outcome.world)
    return _settled_gain(outcome.verdict, outcome.loop, value)


def row_gain(row: Mapping[str, object], reward: str) -> float:
    """gain() of a wake from its history row (core.referee.WakeRecord), for readers of the history such as the RSI
    gauge. Under "world" it is the whole World gain graded in the wake (the row's world_gain), never the share the loop
    ledger kept after passing the rest on. Under "checks" a BETTER label counts 1 (the row holds no World levels)."""
    verdict, label = str(row.get("verdict") or ""), str(row.get("label") or "")
    named = label if verdict == "KEPT" and label else verdict
    if reward == REWARD_CHECKS:
        value = 1.0 if named == "BETTER" else 0.0
    else:
        paid = row.get("world_gain")
        value = float(paid) if isinstance(paid, (int, float)) and not isinstance(paid, bool) else 0.0
    return _settled_gain(named, str(row.get("loop") or ""), value)


def _settled_gain(verdict: str, loop: str, value: float) -> float:
    """-1 for REVERTED and FAILED, else value less IDLE_PENALTY for an IDLE wake that is not play."""
    if verdict in ("REVERTED", "FAILED"):
        return -1.0
    return value - IDLE_PENALTY if verdict == "IDLE" and loop != PLAY else value


def _paid_later(outcome: WakeOutcome, value: float) -> bool:
    """Under "world" a kept wake of a loop other than the exam is paid later, at an exam: its zero now is no verdict."""
    return outcome.reward != REWARD_CHECKS and outcome.loop != EXAM and value == 0.0


def _checks_gain(outcome: WakeOutcome) -> float:
    """The old rule, kept one release under steer.reward "checks": World level rise, plus 1 for BETTER."""
    value = 0.0
    before, after = outcome.world_level_before, outcome.world_level_after
    if before is not None and after is not None and after > before:
        value += WORLD_WEIGHT * (after - before)
    return value + (1.0 if outcome.verdict == "BETTER" else 0.0)


# ---------------------------------------------------------------- triggers and definitions

def _is_number(term: str) -> bool:
    return bool(_NUMBER.fullmatch(term))


def parse_trigger(text: str) -> Trigger:
    """'name op number' clauses joined by and/or (and binds tighter). Never evaluated as code."""
    if len(text) > TRIGGER_CHARS:
        raise ValueError(f"trigger is longer than {TRIGGER_CHARS} characters")
    groups = []
    for part in _OR.split(text):
        clauses = []
        for piece in _AND.split(part):
            match = _CLAUSE.match(piece)
            if match is None:
                raise ValueError(f"trigger part {piece.strip()!r} is not like 'stagnation >= 6' (a named vital, a comparison, a number)")
            clauses.append((match.group(1), match.group(2), match.group(3)))
        groups.append(tuple(clauses))
    return tuple(groups)


def unknown_signals(trigger: Trigger, signals: Mapping[str, float]) -> list[str]:
    return sorted({term for group in trigger for left, _, right in group for term in (left, right)
                   if not _is_number(term) and term not in signals})


def trigger_holds(trigger: Trigger, signals: Mapping[str, float]) -> bool:
    def value(term: str) -> float:
        return float(term) if _is_number(term) else float(signals[term])
    return any(all(_OPERATORS[op](value(left), value(right)) for left, op, right in group) for group in trigger)


def _text_field(raw: dict[str, object], key: str) -> str:
    value = raw.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be non-empty text")
    if len(value) > TEXT_CAPS[key]:
        raise ValueError(f"{key} is longer than {TEXT_CAPS[key]} characters")
    return value.strip()


def _checked_name(raw: dict[str, object], stem: str) -> str:
    name = raw.get("name")
    if not isinstance(name, str) or not _NAME.match(name):
        raise ValueError("name must be 2 to 24 characters: a lower-case letter, then letters, digits or _")
    if name != stem:
        raise ValueError(f"name {name!r} must match the file name {stem}.json")
    if name in _BUILTIN or name in RESERVED_NAMES:
        raise ValueError(f"{name!r} is a built-in loop or a reflex: pick another name")
    return name


def _optional_fields(raw: dict[str, object]) -> tuple[str, int]:
    trigger = raw.get("trigger", "")
    if not isinstance(trigger, str):
        raise ValueError("trigger must be text, like 'stagnation >= 6 and unread_seeds > 0'")
    if trigger.strip():
        parse_trigger(trigger)
    gap = raw.get("min_gap", 1)
    if isinstance(gap, bool) or not isinstance(gap, int) or not 1 <= gap <= 100:
        raise ValueError("min_gap must be a whole number of wakes from 1 to 100")
    return trigger.strip(), gap


def parse_definition(file_name: str, text: str) -> LoopDef:
    """A body-written loop definition, or ValueError saying what is wrong."""
    if len(text.encode("utf-8")) > LOOP_FILE_BYTES:
        raise ValueError(f"the file is larger than {LOOP_FILE_BYTES} bytes")
    try:
        raw = json.loads(text)
    except ValueError as error:
        raise ValueError(f"not valid JSON ({error})") from None
    if not isinstance(raw, dict):
        raise ValueError("it must be one JSON object")
    unknown = sorted(raw.keys() - DEFINITION_KEYS)
    if unknown:
        raise ValueError(f"unknown keys {unknown}; allowed: {sorted(DEFINITION_KEYS)}")
    name = _checked_name(raw, file_name.removesuffix(".json"))
    feeds = raw.get("feeds")
    if feeds not in DRIVE_NAMES:
        raise ValueError(f"feeds must name the one drive it feeds: {', '.join(DRIVE_NAMES)}")
    trigger, gap = _optional_fields(raw)
    return LoopDef(name, _text_field(raw, "purpose"), _text_field(raw, "instruction"), (str(feeds),), trigger, gap, "organism")


def read_body_loops(body: Path) -> tuple[list[LoopDef], list[str]]:
    """Every valid body/self/loops/*.json, and one problem line per file that is not."""
    folder = body / "self" / "loops"
    if not is_inside_body(folder, body) or not folder.is_dir():
        return [], []
    with os.scandir(folder) as scan:
        entries = sorted((entry for entry in scan if entry.name.lower().endswith(".json")), key=lambda entry: entry.name)
    loops, problems = [], []
    for entry in entries[:LOOP_FILES_SCANNED]:
        text = read_body_text(body, Path(entry.path), LOOP_FILE_BYTES + 1)
        try:
            if not text:
                raise ValueError("it is empty, unreadable, or reached through a link")
            loops.append(parse_definition(entry.name, text))
        except ValueError as error:
            problems.append(f"self/loops/{entry.name}: {error}. Fix the file or delete it; until then that loop does not run.")
    return loops, problems


# ---------------------------------------------------------------- the book

def _new_record(definition: LoopDef, choices: int) -> dict[str, object]:
    return {
        "state": LIVE, "alpha": PRIOR, "beta": PRIOR, "yield_sum": 0.0, "weight": 0.0, "runs": 0, "picks": 0,
        "gainless": 0, "last_pick": None, "registered": choices, "share_factor": 1.0, "made_by": definition.made_by,
    }


def _definition_fields(definition: LoopDef) -> dict[str, object]:
    return {"feeds": list(definition.feeds), "instruction": definition.instruction, "purpose": definition.purpose,
            "trigger": definition.trigger, "min_gap": definition.min_gap, "needs_world": definition.needs_world}


def _as_definition(name: str, record: dict[str, object]) -> LoopDef:
    return LoopDef(name, str(record["purpose"]), str(record["instruction"]), tuple(record["feeds"]),  # type: ignore[arg-type]
                   str(record["trigger"]), int(record["min_gap"]), str(record["made_by"]), bool(record["needs_world"]))


class LoopBook:
    """The loops, their yields and the choice of each loop wake. Thread-safe: the Driver and the dashboard
    call status and the set methods while wakes run."""

    def __init__(self, paths: Paths, settings: Callable[[], Settings], rng: random.Random | None = None) -> None:
        self._paths = paths
        self._settings = settings
        self._rng = rng or random.Random()
        self._lock = threading.RLock()
        self._file = paths.state / "loops.json"
        self._ledger_file = paths.state / YIELD_LEDGER
        self._problems: list[str] = []

    # ------------------------------------------------------------ state

    def _load(self) -> dict[str, object]:
        data = read_state(self._file)
        data.setdefault("choices", 0)
        data.setdefault("loops", {})
        for key in ("recent", "energies", "since_exam", "ran", "intakes", "notices"):
            data.setdefault(key, [])
        data.setdefault("examined", {})
        data.setdefault("forced", None)
        data.setdefault("lanes", {})
        return data

    def _save(self, data: dict[str, object]) -> None:
        write_state(self._file, data)

    def _ledger(self, entry: dict[str, object]) -> None:
        JsonlLog(self._ledger_file, self._settings().storage.jsonl_max_bytes).append(entry)

    @staticmethod
    def _records(data: dict[str, object]) -> dict[str, dict[str, object]]:
        return data["loops"]  # type: ignore[return-value]

    def _live_count(self, data: dict[str, object]) -> int:
        return sum(record["state"] == LIVE and name != PLAY for name, record in self._records(data).items())

    def _sync(self, data: dict[str, object]) -> None:
        """Bring the records in line with the built-ins and the body's loop files: new ones registered while
        there is room, edited ones updated, deleted ones retired."""
        records, choices = self._records(data), int(data["choices"])  # type: ignore[arg-type]
        body_loops, self._problems = read_body_loops(self._paths.body)
        present = {loop.name for loop in body_loops}
        for name, record in records.items():
            if record["made_by"] == "organism" and name not in present and record["state"] != RETIRED:
                record["state"] = RETIRED
        for definition in (*BUILTIN_LOOPS, *body_loops):
            record = records.get(definition.name)
            if record is None or record["state"] == RETIRED:
                if definition.name != PLAY and self._live_count(data) >= self._settings().loops.max_live:
                    self._problems.append(self._cap_refusal(definition.name))
                    continue
                records[definition.name] = record = _new_record(definition, choices)
            record.update(_definition_fields(definition))

    def _cap_refusal(self, name: str) -> str:
        cap = self._settings().loops.max_live
        return (f"self/loops/{name}.json was refused: {cap} loops are live, the most allowed. Retire one first "
                "(delete its file in self/loops/), then this one gets its trial.")

    # ------------------------------------------------------------ choosing

    def choose(self, drives: Mapping[str, float], stagnant: bool, signals: Mapping[str, float] | None = None, *,
               host: PolicyHost | None = None, unfed: frozenset[str] = frozenset()) -> LoopChoice:
        """The loop for this wake. signals are the named vitals loop triggers compare (core.vitals.loop_signals). The
        kernel's own picks come first and the cortex cannot override them: a forced kind, a trigger that holds, a
        play wake, the floor. Only then is the cortex's loop_choice (P-41 S11) asked through host, among the loops
        that may run now; an answer naming none of them, or no host, gives the loop neglected longest. unfed names
        drives with no food in reach (DriveBook.unfed), which the play test leaves out."""
        with self._lock:
            data = self._load()
            self._sync(data)
            choice = (
                self._forced(data) or self._triggered(data, signals or {}) or self._play(data, drives, unfed)
                or self._floor(data) or self._free(data, drives, stagnant, host)
            )
            self._mark_pick(data, choice.name)
            self._save(data)
            return choice

    def _choice(self, data: dict[str, object], name: str, reason: str) -> LoopChoice:
        definition = _as_definition(name, self._records(data)[name])
        return LoopChoice(name, definition.instruction, ",".join(definition.feeds), reason)

    def _world_on(self) -> bool:
        return self._settings().world.enabled

    def _since_seen(self, data: dict[str, object], record: dict[str, object]) -> int:
        seen = record["last_pick"] if record["last_pick"] is not None else record["registered"]
        return int(data["choices"]) - int(seen)  # type: ignore[arg-type]

    def _candidates(self, data: dict[str, object], state: str) -> list[str]:
        """Loops in state that may run now: not play, World present when needed, minimum gap kept."""
        names = []
        for name, record in self._records(data).items():
            if name == PLAY or record["state"] != state or (record["needs_world"] and not self._world_on()):
                continue
            if record["last_pick"] is None or self._since_seen(data, record) + 1 >= int(record["min_gap"]):  # type: ignore[arg-type]
                names.append(name)
        return names

    def _free_names(self, data: dict[str, object], state: str) -> list[str]:
        """Candidates for the free pick: never the exam, which runs on its trigger, a force or the floor."""
        return [name for name in self._candidates(data, state) if name != EXAM]

    def _forced(self, data: dict[str, object]) -> LoopChoice | None:
        forced = data["forced"]
        if not isinstance(forced, dict):
            return None
        data["forced"] = None
        kind, why = str(forced["kind"]), f"forced by the {forced['who']}: {forced['reason']}"
        if kind == "PRUNE":
            return LoopChoice(PRUNE, FORCED_PRUNE, "", why)
        name = kind.lower()
        if name in self._records(data) and (name != EXAM or self._world_on()):
            return self._choice(data, name, why)
        log.warning("forced %s dropped: the loop is not available now", kind)
        return None

    def _triggered(self, data: dict[str, object], signals: Mapping[str, float]) -> LoopChoice | None:
        if not signals:
            return None
        for name in self._candidates(data, LIVE):
            text = str(self._records(data)[name]["trigger"])
            if not text:
                continue
            trigger = parse_trigger(text)
            unknown = unknown_signals(trigger, signals)
            if unknown:
                self._problems.append(f"loop {name}: its trigger names {unknown}, which are not vitals. Known: {', '.join(sorted(signals))}.")
            elif trigger_holds(trigger, signals):
                return self._choice(data, name, f"its trigger holds: {text}")
        return None

    def _play(self, data: dict[str, object], drives: Mapping[str, float], unfed: frozenset[str]) -> LoopChoice | None:
        """A play wake when every drive that can be fed now is below play_below; one with no food in reach (unfed)
        would rise for good and keep play out, so it is left out of the test."""
        below = self._settings().drives.play_below
        counted = {name: level for name, level in drives.items() if name not in unfed}
        if not counted or any(level >= below for level in counted.values()):
            return None
        left_out = sorted(set(drives) & unfed)
        aside = f" ({', '.join(left_out)} left out: no food in reach)" if left_out else ""
        return self._choice(data, PLAY, f"every drive is below {below}{aside}: this is a play wake")

    def _floor(self, data: dict[str, object]) -> LoopChoice | None:
        loops = self._settings().loops
        for state, every, words in ((LIVE, loops.floor_every, "the floor"), (DORMANT, loops.dormant_every, "a dormant loop's trial")):
            overdue = [name for name in self._candidates(data, state) if self._since_seen(data, self._records(data)[name]) >= every - 1]
            if overdue:
                name = max(overdue, key=lambda item: self._since_seen(data, self._records(data)[item]))
                return self._choice(data, name, f"{words}: every {state} loop gets at least one wake in {every}")
        return None

    def _free(self, data: dict[str, object], drives: Mapping[str, float], stagnant: bool, host: PolicyHost | None) -> LoopChoice:
        """The free pick among the loops that may run now (live ones, else dormant ones; none: a play wake)."""
        names = self._free_names(data, LIVE) or self._free_names(data, DORMANT)
        if not names:
            return self._choice(data, PLAY, "no loop may run now: a play wake")
        records = self._records(data)
        neglected = max(names, key=lambda name: self._since_seen(data, records[name]))
        fallback = {"loop": neglected, "reason": "the core's own pick: the loop neglected longest"}
        if host is None:
            return self._choice(data, neglected, str(fallback["reason"]))
        candidates = [{"name": name, "state": str(records[name]["state"]), "since_seen": self._since_seen(data, records[name]),
                       "yield": self._yield_of(records[name]), "feeds": list(records[name]["feeds"]),  # type: ignore[call-overload]
                       "alpha": float(records[name]["alpha"]), "beta": float(records[name]["beta"]),  # type: ignore[arg-type]
                       "share_factor": float(records[name]["share_factor"])} for name in names]  # type: ignore[arg-type]
        payload = {"candidates": candidates, "drives": dict(drives), "stagnant": stagnant, "mandatory": None, "fallback": fallback,
                   "spread_chance": self._settings().loops.stagnant_spread, "draw_seed": self._rng.randrange(2**31)}
        picked = host.call("loop_choice", payload).output
        return self._choice(data, str(picked["loop"]), str(picked["reason"]))

    @staticmethod
    def _yield_of(record: dict[str, object]) -> float:
        weight = float(record["weight"])  # type: ignore[arg-type]
        return round(float(record["yield_sum"]) / weight, 3) if weight else 0.0  # type: ignore[arg-type]

    def _mark_pick(self, data: dict[str, object], name: str) -> None:
        record = self._records(data).get(name)
        if record is None:
            return
        data["choices"] = int(data["choices"]) + 1  # type: ignore[arg-type]
        record["last_pick"] = data["choices"]
        record["picks"] = int(record["picks"]) + 1  # type: ignore[arg-type]
        data["recent"] = [*data["recent"], name][-SHARE_WINDOW:]  # type: ignore[misc]

    # ------------------------------------------------------------ learning from outcomes

    def record(self, outcome: WakeOutcome) -> None:
        """Learn from one finished wake: yield, dormancy, World and digestion credit, the ledger line."""
        with self._lock:
            data = self._load()
            value = gain(outcome) + self._credit_world(data, outcome)
            self._credit_digestion(data, outcome, value)
            self._count_lanes(data, outcome, value)
            record = self._records(data).get(outcome.loop)
            if record is not None and record["state"] != RETIRED:
                relative = self._relative_energy(data, outcome)
                self._update_yield(record, value, relative)
                if not _paid_later(outcome, value):
                    self._update_state(data, outcome.loop, record, value)
            self._save(data)
            self._ledger({
                "wake": outcome.wake_number, "loop": outcome.loop or outcome.urge, "verdict": outcome.verdict,
                "gain": round(value, 3), "score_change": outcome.score_after - outcome.score_before,
                "model_calls": outcome.model_calls, "lane_seconds": outcome.lane_seconds, "lanes_peak": outcome.lanes_peak,
            })

    def _relative_energy(self, data: dict[str, object], outcome: WakeOutcome) -> float:
        energy = max(1.0, outcome.model_calls + outcome.lane_seconds / 60.0)
        energies = data["energies"]
        typical = statistics.median(energies) if energies else energy  # type: ignore[arg-type]
        data["energies"] = [*energies, energy][-ENERGY_WINDOW:]  # type: ignore[misc]
        return min(4.0, max(0.25, energy / typical))

    def _update_yield(self, record: dict[str, object], value: float, relative: float) -> None:
        decay = self._settings().loops.yield_decay
        record["alpha"] = PRIOR + (float(record["alpha"]) - PRIOR) * decay + max(value, 0.0) / relative  # type: ignore[arg-type]
        record["beta"] = PRIOR + (float(record["beta"]) - PRIOR) * decay + (1.0 if value <= 0 else 0.0) + max(-value, 0.0)  # type: ignore[arg-type]
        record["yield_sum"] = float(record["yield_sum"]) * decay + value / relative  # type: ignore[arg-type]
        record["weight"] = float(record["weight"]) * decay + 1.0  # type: ignore[arg-type]
        record["runs"] = int(record["runs"]) + 1  # type: ignore[arg-type]

    def _update_state(self, data: dict[str, object], name: str, record: dict[str, object], value: float) -> None:
        loops = self._settings().loops
        if value > 0:
            self._wake_up(data, name, record, "produced a gain on its trial")
            return
        if name in NEVER_DORMANT:
            return  # play carries no penalty; the exam is the World's measure, not a mutation
        record["gainless"] = int(record["gainless"]) + 1  # type: ignore[arg-type]
        if record["state"] == LIVE and int(record["gainless"]) >= loops.dormant_after:  # type: ignore[arg-type]
            record["state"] = DORMANT
            rework = f"Rework self/loops/{name}.json or delete it." if record["made_by"] == "organism" else "Try it differently when it comes back."
            self._notice(data, f"your loop {name} went dormant: no gain in its last {loops.dormant_after} runs. "
                               f"It still gets one wake in {loops.dormant_every}. {rework}")

    def _wake_up(self, data: dict[str, object], name: str, record: dict[str, object], why: str) -> None:
        record["gainless"] = 0
        if record["state"] != DORMANT:
            return
        max_live = self._settings().loops.max_live
        if self._live_count(data) < max_live:
            record["state"] = LIVE
            self._notice(data, f"your loop {name} {why} and is live again.")
            return
        self._notice(data, f"your loop {name} {why} and waits for a free live place: all {max_live} are taken. "
                           f"It goes live when a live loop goes dormant or is retired.")

    def _notice(self, data: dict[str, object], text: str) -> None:
        data["notices"] = [*data["notices"], text][-20:]  # type: ignore[misc]
        self._ledger({"event": "notice", "text": text})

    def _credit(self, data: dict[str, object], names: list[str], amount: float, why: str) -> None:
        for name in names:
            record = self._records(data).get(name)
            if record is not None and record["state"] != RETIRED:
                record["alpha"] = float(record["alpha"]) + amount  # type: ignore[arg-type]
                self._wake_up(data, name, record, "was paid by a World gain")
        self._ledger({"event": "credit", "loops": names, "amount": round(amount, 3), "why": why})

    def _credit_world(self, data: dict[str, object], outcome: WakeOutcome) -> float:
        """World gain goes to the loops that ran before it: per family under "world", pooled under "checks". Returns
        what the graded wake's own gain must give back: under "world" the shares it passed on, so a gain is paid once."""
        passed_on = 0.0
        if outcome.reward == REWARD_CHECKS:
            self._credit_level_rise(data, outcome)
        elif outcome.verdict not in ("REVERTED", "FAILED"):
            passed_on, paid = self._credit_families(data, outcome)
            self._count_unpaid(data, outcome, paid)
        if outcome.loop == EXAM:
            data["since_exam"] = []
        elif outcome.loop in self._records(data):
            data["since_exam"] = [*data["since_exam"], outcome.loop][-RAN_KEPT:]  # type: ignore[misc]
            data["ran"] = [*data["ran"], {"wake": outcome.wake_number, "loop": outcome.loop}][-RAN_KEPT:]  # type: ignore[misc]
        return -passed_on

    def _credit_level_rise(self, data: dict[str, object], outcome: WakeOutcome) -> None:
        """The old rule: a World level rise at an exam is shared by the loops that ran since the previous exam."""
        before, after = outcome.world_level_before, outcome.world_level_after
        since = [name for name in dict.fromkeys(data["since_exam"]) if name != EXAM]  # type: ignore[arg-type]
        if before is not None and after is not None and after > before and since:
            self._credit(data, since, WORLD_WEIGHT * (after - before) / len(since), f"World level {before} -> {after}")

    def _count_unpaid(self, data: dict[str, object], outcome: WakeOutcome, paid: set[str]) -> None:
        """Under "world" a loop's own wakes gain nothing until an exam pays: each graded exam that paid a loop that ran
        since the last one nothing counts once toward its dormancy."""
        if not outcome.world:
            return
        for name in dict.fromkeys(data["since_exam"]):  # type: ignore[call-overload]
            record = self._records(data).get(str(name))
            if name not in paid and record is not None and record["state"] != RETIRED:
                self._update_state(data, str(name), record, 0.0)

    def _credit_families(self, data: dict[str, object], outcome: WakeOutcome) -> tuple[float, set[str]]:
        """Each result's gain is split evenly over the wakes since its credit key's last exam (its family's, or the last
        novelty sitting's for a novelty result) and the graded wake itself; a loss pays no one. Returns the shares
        passed on to the earlier wakes and the loops they went to."""
        examined: dict[str, int] = data["examined"]  # type: ignore[assignment]
        last = {_credit_key(result): examined.get(_credit_key(result), -1) for result in outcome.world}
        examined.update(dict.fromkeys(last, outcome.wake_number))
        passed_on, paid = 0.0, set()
        for result in outcome.world:
            since = last[_credit_key(result)]
            amount = family_gain(result)
            wakes = [str(entry["loop"]) for entry in data["ran"] if int(entry["wake"]) > since]  # type: ignore[union-attr, index]
            if amount <= 0 or not wakes:
                continue
            why = f"{result.family} gained {amount:g} at wake {outcome.wake_number}"
            for name, count in Counter(wakes).items():
                self._credit(data, [name], amount * count / (len(wakes) + 1), why)
            passed_on += amount * len(wakes) / (len(wakes) + 1)
            paid.update(wakes)
        return passed_on, paid

    def _credit_digestion(self, data: dict[str, object], outcome: WakeOutcome, value: float) -> None:
        """Part of a later gain goes to the loop whose intake came before it, inside the digestion window."""
        window = self._settings().drives.digest_window
        intakes = [item for item in data["intakes"] if outcome.wake_number - int(item["wake"]) <= window]  # type: ignore[union-attr, index]
        fed = [str(item["loop"]) for item in intakes if item["loop"] != outcome.loop]  # type: ignore[index]
        if value > 0 and fed:
            self._credit(data, fed, value * DIGEST_SHARE / len(fed), f"wake {outcome.wake_number} gained after their intake")
            intakes = [item for item in intakes if item["loop"] == outcome.loop]  # type: ignore[index]
        if outcome.kept and outcome.intake and outcome.loop in self._records(data):
            intakes.append({"loop": outcome.loop, "wake": outcome.wake_number})
        data["intakes"] = intakes[-50:]

    def _count_lanes(self, data: dict[str, object], outcome: WakeOutcome, value: float) -> None:
        bucket = data["lanes"].setdefault(str(max(1, outcome.lanes_peak)), [0.0, 0.0, 0])  # type: ignore[union-attr]
        bucket[0], bucket[1], bucket[2] = bucket[0] + value, bucket[1] + outcome.lane_seconds, bucket[2] + 1

    # ------------------------------------------------------------ reading and steering

    def status(self) -> list[dict[str, object]]:
        """Every live and dormant loop: name, state, share of recent loop wakes, recent yield, feeds, made_by, runs."""
        with self._lock:
            data = self._load()
        recent = data["recent"]
        rows = []
        for name, record in self._records(data).items():
            if record["state"] == RETIRED:
                continue
            rows.append({
                "name": name, "state": record["state"],
                "share": round(recent.count(name) / len(recent), 3) if recent else 0.0,  # type: ignore[union-attr]
                "recent_yield": self._yield_of(record),
                "feeds": ",".join(record["feeds"]), "made_by": record["made_by"], "runs": record["runs"],  # type: ignore[arg-type]
            })
        return rows

    def lane_report(self) -> str:
        """Gain per lane-minute by how many lanes ran at once: information only, the core never sets the count."""
        with self._lock:
            lanes = self._load()["lanes"]
        parts = [f"{count} lane(s): {gained / max(seconds / 60.0, 1.0):.3f} gain per lane-minute over {runs} wakes"
                 for count, (gained, seconds, runs) in sorted(lanes.items(), key=lambda item: int(item[0]))]  # type: ignore[union-attr]
        return "; ".join(parts) or "no wakes measured yet"

    def take_notices(self) -> list[str]:
        """Loop news for the next wake context (dormant, live again) plus every malformed or refused loop file.
        The news is cleared once taken; the file problems stay until the files are fixed."""
        with self._lock:
            data = self._load()
            notices = list(data["notices"])  # type: ignore[call-overload]
            data["notices"] = []
            self._save(data)
            return [*notices, *self._problems]

    def _steered(self, name: str) -> tuple[dict[str, object], dict[str, object]]:
        data = self._load()
        self._sync(data)
        record = self._records(data).get(name)
        if record is None or record["state"] == RETIRED:
            known = ", ".join(row["name"] for row in self.status()) or "none"  # type: ignore[misc]
            raise LoopError(f"there is no loop named {name!r}. Known loops: {known}.")
        return data, record

    def set_share(self, name: str, factor: float, reason: str, who: str) -> None:
        """Multiply a loop's chance of being chosen by factor (0.1 to 10; 1 is neutral)."""
        low, high = SHARE_FACTORS
        if isinstance(factor, bool) or not isinstance(factor, (int, float)) or not low <= factor <= high:
            raise LoopError(f"a share factor must be a number from {low} to {high} (1 is neutral), got {factor!r}.")
        with self._lock:
            data, record = self._steered(name)
            record["share_factor"] = float(factor)
            self._save(data)
        self._ledger({"event": "share", "loop": name, "factor": float(factor), "reason": reason, "who": who})

    def set_state(self, name: str, state: str, reason: str, who: str) -> None:
        """Wake a loop (live) or put it to sleep (dormant)."""
        if state not in (LIVE, DORMANT):
            raise LoopError(f"a loop state must be {LIVE!r} or {DORMANT!r}, got {state!r}.")
        with self._lock:
            data, record = self._steered(name)
            cap = self._settings().loops.max_live
            if state == LIVE and record["state"] != LIVE and name != PLAY and self._live_count(data) >= cap:
                raise LoopError(f"{cap} loops are live already, the most allowed: put one to sleep before waking {name}.")
            record["state"], record["gainless"] = state, 0
            self._save(data)
        self._ledger({"event": "state", "loop": name, "state": state, "reason": reason, "who": who})

    def force_next(self, kind: str, reason: str, who: str) -> None:
        """Make the next non-reflex wake EXPLORE, EXAM, PRUNE or PLAY. Owner work and repairs still come first."""
        kind = kind.upper() if isinstance(kind, str) else ""
        if kind not in FORCE_KINDS:
            raise LoopError(f"the next wake can be forced to {', '.join(FORCE_KINDS)} only, not {kind!r}.")
        if kind == "EXAM" and not self._world_on():
            raise LoopError("the World is switched off (world_enabled), so there is no exam to force. Switch it on in Settings first.")
        with self._lock:
            data = self._load()
            data["forced"] = {"kind": kind, "reason": reason, "who": who}
            self._save(data)
        self._ledger({"event": "force", "kind": kind, "reason": reason, "who": who})
