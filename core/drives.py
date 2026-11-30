"""Drives and curiosity (DESIGN.md 6d): needs with levels that rise by their own rule and fall only on
what the core itself verified.

state/drives.json holds the levels, what last fed each drive, and intake still
being digested. state/predictions.jsonl holds every scored prediction and its
error; a miss makes the core write a why question into the body's question
ledger, state/questions.jsonl (copied into body/self/questions.jsonl every wake),
which the organism changes only through the ask and answer tools. The rise rates are genes: body/self/genes.json when it is
valid, the Drives options otherwise.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import statistics
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path, PureWindowsPath

from core.confine import is_inside_body
from core.errors import OptionError, ToolRefused
from core.loops import gain, world_gain
from core.outcome import ALMOST_BAND, DRIVE_NAMES, Observed, WakeOutcome, describe_actual, is_hit, score_text
from core.ratings import DOWN, UP, ratings_since
from core.referee import JsonlLog
from core.settings import OPTION_SPECS, REWARD_CHECKS, Paths, Settings
from core.tools import QUESTIONS_PATH, read_body_bytes, read_body_text, write_inside
from core.vitals import read_state, write_state

log = logging.getLogger("organism.drives")

QUESTION_KINDS = ("who", "what", "why", "where", "how")
GENES_FILE = "self/genes.json"
LESSONS_KIND = "memory/lessons.md"
START_LEVELS = {"hunger": 0.6, "curiosity": 0.6, "mastery": 0.2, "boredom": 0.0, "purpose": 0.3}
SURPRISE_FACTOR = 3.0
SIMILAR_SHARE = 0.5
QUESTION_CHARS, ANSWER_CHARS, EVIDENCE_CHARS = 500, 2000, 500
LEDGER_BYTES = 2_000_000
LEDGER_KEEP = 400
QUESTIONS_RECORD = "questions.jsonl"  # in state/: the ledger itself
COPIES_KEPT = 50
RATING_SHARE = 0.5  # how much of a full feed one thumbs up gives purpose
PREDICTION_WINDOW = 200
GENE_BYTES = 4096
_AREA = re.compile(r"^[a-z][a-z0-9_-]{0,31}$")
_EVIDENCE_SPLIT = re.compile(r"[\s,;]+")
MTIME_SLACK_S = 2.0  # file times are coarser than the clock (2 s on FAT): a file written just as the question was asked still counts
STARTER_QUESTIONS: dict[str, tuple[str, ...]] = {
    "who": ("Who am I?", "Who made me, and what do they want?", "Who else is doing what I am trying to do?",
            "Who would want what I can make?"),
    "what": ("What am I made of?", "What can I do right now, and what can I not?", "What exists out there that is better than me?"),
    "where": ("Where am I: this machine, what is on it, what I can reach?", "Where is the knowledge I lack?",
              "Where am I on the road to the objective?"),
    "why": ("Why do I exist?", "Why did the last thing fail?", "Why does the best system out there work?"),
    "how": ("How does each thing I depend on work inside?", "How would I build it myself?"),
}


def _clamp(value: float) -> float:
    return round(min(1.0, max(0.0, value)), 4)


def _alike(earlier: dict[str, object], outcome: WakeOutcome) -> bool:
    """Same loop and mostly the same kinds of change (Jaccard at least SIMILAR_SHARE)."""
    if earlier.get("loop") != (outcome.loop or outcome.urge):
        return False
    before, now = set(earlier.get("kinds", [])), set(outcome.kinds)  # type: ignore[call-overload]
    union = before | now
    return not union or len(before & now) / len(union) >= SIMILAR_SHARE


def _mastery_fed(outcome: WakeOutcome) -> str:
    """What fed mastery in this wake, "" when nothing did. Under steer.reward "world" only a World gain graded in it;
    under "checks" a level rise or more checks passing."""
    if outcome.reward != REWARD_CHECKS:
        paid = world_gain(outcome.world)
        return f"the World paid {paid:g} (a level rose or more hidden cases passed)" if paid > 0 else ""
    before, after = outcome.world_level_before, outcome.world_level_after
    if before is not None and after is not None and after > before:
        return "a level rose"
    if outcome.kept and outcome.score_after > outcome.score_before:
        return f"checks passing {outcome.score_before} -> {outcome.score_after}"
    return ""


def strength_word(level: float) -> str:
    return "strong" if level >= 0.75 else "rising" if level >= 0.5 else "mild" if level >= 0.25 else "quiet"


# ---------------------------------------------------------------- the question ledger

class QuestionLedger:
    """The question ledger. state/questions.jsonl is the record; body/self/questions.jsonl (QUESTIONS_PATH) is the
    copy the organism reads, rewritten from the record every wake (sync_body). An edit made to the copy around
    the ask and answer tools is overwritten and reported once. The copy is read and written only through the
    core's confined reader and writer."""

    def __init__(self, body: Path, record: Path) -> None:
        self._body = body
        self._path = body / QUESTIONS_PATH
        self._record = record
        self._written = record.with_name(record.stem + "_copies.json")  # digests of copies the core wrote
        self._lock = threading.Lock()

    @staticmethod
    def _parsed(text: str) -> list[dict[str, object]]:
        records = []
        for line in text.splitlines():
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if isinstance(record, dict) and record.get("kind") in QUESTION_KINDS and isinstance(record.get("id"), str):
                records.append(record)
        return records

    def records(self) -> list[dict[str, object]]:
        """The record in state/. Before it exists (a body from before this ledger moved), the body copy."""
        try:
            return self._parsed(self._record.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return self._parsed(read_body_text(self._body, self._path, LEDGER_BYTES))
        except OSError as error:
            log.error("the question record %s cannot be read (%s); no questions this wake", self._record, error)
            return []

    def _write(self, records: list[dict[str, object]]) -> None:
        open_ones = [record for record in records if record.get("state") == "open"]
        closed = [record for record in records if record.get("state") != "open"]
        kept = (closed + open_ones)[-LEDGER_KEEP:] if len(records) > LEDGER_KEEP else records
        text = "".join(json.dumps(record, ensure_ascii=False) + "\n" for record in kept)
        self._record.parent.mkdir(parents=True, exist_ok=True)
        side = self._record.with_name(self._record.name + ".new")
        side.write_bytes(text.encode("utf-8"))
        os.replace(side, self._record)
        self._copy(text.encode("utf-8"))

    def _copy(self, data: bytes) -> None:
        """Write the body copy and remember it, so a later revert to it is not taken for an edit."""
        written = read_state(self._written).get("digests", [])
        digest = hashlib.sha256(data).hexdigest()
        write_state(self._written, {"digests": [*[item for item in written if item != digest], digest][-COPIES_KEPT:]})  # type: ignore[union-attr]
        write_inside(self._body, None, self._path, data, append=False)

    def sync_body(self) -> str | None:
        """Rewrite the body copy from the record when it differs. Returns the notice to show once when the copy had
        been edited around the tools (it is not one the core wrote), else None."""
        with self._lock:
            if not self._record.exists():
                if not os.path.lexists(self._path):
                    return None
                self._write(self.records())  # adopt the body copy of an older body as the record
                return None
            wanted = self._record.read_bytes()
            current = read_body_bytes(self._body, self._path)
            if current == wanted:
                return None
            ours = current is None or hashlib.sha256(current).hexdigest() in read_state(self._written).get("digests", [])  # type: ignore[operator]
            self._copy(wanted)
        if ours:
            return None
        return (f"{QUESTIONS_PATH} had been edited without the ask and answer tools; the core's record in state/ is the "
                "ledger, so the edit was overwritten. Use ask and answer to change it.")

    def seed(self) -> bool:
        """Write the starter set for a newborn; False when the ledger already exists."""
        with self._lock:
            if self._record.exists() or os.path.lexists(self._path):
                return False
            starters = [(kind, text) for kind, texts in STARTER_QUESTIONS.items() for text in texts]
            records = [self._question(number, kind, text, area="self", by="core", wake=0) for number, (kind, text) in enumerate(starters, start=1)]
            self._write(records)
            return True

    @staticmethod
    def _question(number: int, kind: str, text: str, *, area: str, by: str, wake: int) -> dict[str, object]:
        return {"id": f"q{number}", "kind": kind, "area": area, "question": text, "by": by, "asked_wake": wake,
                "asked_at": time.time(), "state": "open", "answer": "", "evidence": "", "closed_wake": None}

    def ask(self, kind: str, question: str, area: str, by: str, wake: int) -> str:
        """Add one open question; ToolRefused when kind, text or area is not acceptable."""
        if kind not in QUESTION_KINDS:
            raise ToolRefused(f"kind must be one of {', '.join(QUESTION_KINDS)}, got {kind!r}.")
        if not question.strip() or len(question) > QUESTION_CHARS:
            raise ToolRefused(f"a question must be 1 to {QUESTION_CHARS} characters.")
        area = area.strip().lower() or "general"
        if not _AREA.match(area):
            raise ToolRefused("area must be a short tag of lower-case letters, digits, - or _ (like score, memory, web).")
        with self._lock:
            records = self.records()
            number = 1 + max((int(record["id"][1:]) for record in records if str(record["id"])[1:].isdigit()), default=0)
            records.append(self._question(number, kind, question.strip(), area=area, by=by, wake=wake))
            self._write(records)
        return f"q{number}"

    def answer(self, question_id: str, answer: str, evidence: str, wake: int) -> str:
        """Close an open question when the evidence names a file or folder in the body changed after it was asked."""
        if not answer.strip() or len(answer) > ANSWER_CHARS:
            raise ToolRefused(f"an answer must be 1 to {ANSWER_CHARS} characters.")
        if not self._cited_paths(evidence, since=None):
            raise ToolRefused("evidence must name at least one file or folder in your body that shows the answer "
                              "(like self/ME.md or MEASURE/check_x.py). Write it first, then answer.")
        with self._lock:
            records = self.records()
            match = next((record for record in records if record["id"] == question_id), None)
            if match is None or match.get("state") != "open":
                raise ToolRefused(f"{question_id!r} is not an open question. Open ones are listed in your wake context.")
            cited = self._cited_paths(evidence, since=_asked_at(match))
            if not cited:
                raise ToolRefused(f"evidence must name a file or folder changed after {question_id} was asked: a file that "
                                  "already stood then shows nothing new. Write what you found to a file, then answer.")
            match.update(state="closed", answer=answer.strip(), evidence=evidence.strip()[:EVIDENCE_CHARS], closed_wake=wake)
            self._write(records)
        return f"closed {question_id} with evidence {', '.join(cited)}"

    def _cited_paths(self, evidence: str, *, since: float | None) -> list[str]:
        """Body paths the evidence names that exist and, when since is given, changed at or after it."""
        if len(evidence) > EVIDENCE_CHARS:
            return []
        cited = []
        for token in _EVIDENCE_SPLIT.split(evidence):
            token = token.strip("'\"()[].")
            pure = PureWindowsPath(token)
            if not token or pure.drive or pure.root:
                continue
            path = self._body / token
            if is_inside_body(path, self._body) and path.exists() and (since is None or path.stat().st_mtime >= since - MTIME_SLACK_S):
                cited.append(token)
        return cited


def _asked_at(record: dict[str, object]) -> float | None:
    """When the question was asked; None for a record written before the time was kept, which any existing file answers."""
    value = record.get("asked_at")
    return float(value) if isinstance(value, (int, float)) else None


@dataclass
class DriveTurn:
    """One wake's move of the drives: the state being changed, the outcome, the rise rates and the fall."""

    data: dict[str, object]
    outcome: WakeOutcome
    rates: dict[str, float]
    fall: float

    @property
    def levels(self) -> dict[str, float]:
        return self.data["levels"]  # type: ignore[return-value]

    def rise(self, drive: str, factor: float = 1.0) -> None:
        self.levels[drive] += self.rates[drive] * factor

    def feed(self, drive: str, what: str, share: float = 1.0) -> None:
        """A core-verified satisfaction: the drive falls and remembers what fed it."""
        self.levels[drive] -= self.fall * share
        by = f"{self.outcome.loop or self.outcome.urge.lower()}: {what}"
        self.data["fed"][drive] = {"wake": self.outcome.wake_number, "by": by}  # type: ignore[index]


# ---------------------------------------------------------------- the drives

class DriveBook:
    """The five drives. Thread-safe: the dashboard and the Driver read while wakes run."""

    def __init__(self, paths: Paths, settings: Callable[[], Settings]) -> None:
        self._paths = paths
        self._settings = settings
        self._lock = threading.RLock()
        self._file = paths.state / "drives.json"
        self._predictions_file = paths.state / "predictions.jsonl"
        self.ledger = QuestionLedger(paths.body, paths.state / QUESTIONS_RECORD)
        self._notices: list[str] = []
        self._gene_problems: list[str] = []

    def _load(self) -> dict[str, object]:
        data = read_state(self._file)
        levels = data.setdefault("levels", {})
        for name in DRIVE_NAMES:
            levels.setdefault(name, START_LEVELS[name])  # type: ignore[union-attr]
        data.setdefault("fed", {})
        data.setdefault("undigested", [])
        data.setdefault("recent", [])
        data.setdefault("last_intake_wake", 0)
        data.setdefault("owner_quiet_wakes", 0)
        return data

    def levels(self) -> dict[str, float]:
        with self._lock:
            return {name: float(level) for name, level in self._load()["levels"].items()}  # type: ignore[union-attr]

    def unfed(self, *, owner_waiting: bool) -> frozenset[str]:
        """The drives with no food in reach now, which the play rule leaves out: purpose, fed only by the owner, while
        no owner message waits and no owner wake or rating came in the last digest_window wakes."""
        with self._lock:
            quiet = int(self._load()["owner_quiet_wakes"])  # type: ignore[call-overload]
        if owner_waiting or quiet <= self._settings().drives.digest_window:
            return frozenset()
        return frozenset({"purpose"})

    def rates(self) -> dict[str, float]:
        """Rise rates: the body's genes where valid, the options otherwise. Problems are kept for the context."""
        drives = self._settings().drives
        rates = {name: float(getattr(drives, f"{name}_rate")) for name in DRIVE_NAMES}
        self._gene_problems = []
        text = read_body_text(self._paths.body, self._paths.body / GENES_FILE, GENE_BYTES + 1)
        if not text:
            return rates
        genes, self._gene_problems = parse_genes(text)
        return rates | genes

    def problems(self) -> list[str]:
        """Gene problems, and the ledger notice of this wake (shown once, then dropped)."""
        notices, self._notices = self._notices, []
        return [*self._gene_problems, *notices]

    def seed_questions(self) -> bool:
        return self.ledger.seed()

    def sync_questions(self) -> bool:
        """Rewrite the body copy of the question ledger from state/. True when the copy changed (commit it)."""
        before = read_body_bytes(self._paths.body, self._paths.body / QUESTIONS_PATH)
        notice = self.ledger.sync_body()
        if notice:
            log.warning(notice)
            self._notices.append(notice)
        return read_body_bytes(self._paths.body, self._paths.body / QUESTIONS_PATH) != before

    # ------------------------------------------------------------ observing a finished wake

    def observe(self, outcome: WakeOutcome, pass_shares: Sequence[float] = ()) -> None:
        """Move every drive by its rule. pass_shares feed the almost band test, one per World family examined at
        its current level (the MEASURE checks passing as one share while the World is off)."""
        with self._lock:
            turn = DriveTurn(self._load(), outcome, self.rates(), self._settings().drives.fall)
            missed = self._score_prediction(outcome)
            self._hunger(turn)
            self._curiosity(turn, missed)
            self._mastery(turn, pass_shares)
            self._boredom(turn)
            self._purpose(turn)
            for name in DRIVE_NAMES:
                turn.levels[name] = _clamp(turn.levels[name])
            write_state(self._file, turn.data)

    def _hunger(self, turn: DriveTurn) -> None:
        outcome = turn.outcome
        turn.levels["hunger"] += self._digest(turn.data, outcome)
        if not outcome.intake:
            turn.rise("hunger")
            return
        turn.data["last_intake_wake"] = outcome.wake_number
        if outcome.kept and LESSONS_KIND in outcome.kinds:
            turn.data["undigested"].append({"wake": outcome.wake_number, "owed": turn.fall / 2, "intake": list(outcome.intake)[:5]})  # type: ignore[union-attr]
            turn.feed("hunger", f"took in {', '.join(outcome.intake[:3])} and wrote a lesson")

    def _digest(self, data: dict[str, object], outcome: WakeOutcome) -> float:
        """Intake used by a later kept wake that gained is digested; intake unused past the window comes back
        as hunger. Returns the hunger that comes back."""
        window, used = self._settings().drives.digest_window, outcome.kept and gain(outcome) > 0
        back, waiting = 0.0, []
        for item in data["undigested"]:  # type: ignore[union-attr]
            age = outcome.wake_number - int(item["wake"])
            if used and age > 0:
                continue  # digested: a later kept wake gained after it
            if age >= window:
                back += float(item["owed"])
                log.info("intake of wake %s was never used: hunger comes back by %.2f", item["wake"], item["owed"])
                continue
            waiting.append(item)
        data["undigested"] = waiting
        return back

    def _curiosity(self, turn: DriveTurn, missed: bool) -> None:
        """Rises while questions are open (three times after a missed prediction); falls when a question is
        closed with evidence, fully when that area's predictions are getting more accurate."""
        records = self.ledger.records()
        if any(record.get("state") == "open" for record in records):
            turn.rise("curiosity", SURPRISE_FACTOR if missed else 1.0)
        closed = [record for record in records if record.get("closed_wake") == turn.outcome.wake_number and record.get("evidence")]
        if not closed or not turn.outcome.kept:
            return
        progress = self.learning_progress()
        learning = any(progress.get(str(record.get("area")), {}).get("progress", 0.0) > 0 for record in closed)
        turn.feed("curiosity", f"closed {', '.join(str(record['id']) for record in closed[:3])} with evidence", 1.0 if learning else 0.5)

    @staticmethod
    def _mastery(turn: DriveTurn, pass_shares: Sequence[float]) -> None:
        """Falls on what _mastery_fed names; otherwise rises by the share of families in the almost band."""
        fed = _mastery_fed(turn.outcome)
        if fed:
            turn.feed("mastery", fed)
            return
        almost = sum(ALMOST_BAND[0] <= share <= ALMOST_BAND[1] for share in pass_shares)
        if almost:
            turn.rise("mastery", almost / len(pass_shares))

    def _boredom(self, turn: DriveTurn) -> None:
        outcome, recent = turn.outcome, turn.data["recent"]
        similar = sum(_alike(item, outcome) for item in recent)  # type: ignore[union-attr]
        if recent and similar / len(recent) >= SIMILAR_SHARE:  # type: ignore[arg-type]
            turn.rise("boredom")
        elif recent and similar == 0 and outcome.kept and outcome.verdict != "IDLE":
            turn.feed("boredom", "a different kind of wake was kept")
        window = self._settings().drives.boredom_window
        turn.data["recent"] = [*recent, {"loop": outcome.loop or outcome.urge, "kinds": list(outcome.kinds)}][-window:]  # type: ignore[misc]

    def _purpose(self, turn: DriveTurn) -> None:
        """Fed by owner work delivered, and by the owner's thumbs up since the last wake; a thumbs down makes it
        rise faster (state/ratings.jsonl, core.ratings)."""
        outcome = turn.outcome
        rated = ratings_since(self._paths, float(turn.data.get("ratings_seen", 0.0)))  # type: ignore[arg-type]
        if rated:
            turn.data["ratings_seen"] = max(float(row["time"]) for row in rated)  # type: ignore[arg-type]
        ups, downs = (sum(row.get("rating") == value for row in rated) for value in (UP, DOWN))
        heard = bool(rated) or outcome.urge == "OWNER"
        turn.data["owner_quiet_wakes"] = 0 if heard else int(turn.data.get("owner_quiet_wakes", 0)) + 1  # type: ignore[call-overload]
        if outcome.kept and outcome.urge == "OWNER" and any(kind.startswith("work") for kind in outcome.kinds):
            turn.feed("purpose", "owner work delivered in work/")
        elif ups:
            turn.feed("purpose", f"the owner rated {ups} answer(s) or message(s) up", min(1.0, RATING_SHARE * ups))
        else:
            turn.rise("purpose", 1.0 + downs)

    # ------------------------------------------------------------ predictions and learning progress

    def _score_prediction(self, outcome: WakeOutcome) -> bool:
        """Log the prediction's error; on a miss write the why question. True when it missed."""
        observed = Observed(outcome.score_before, outcome.score_after, outcome.world_level_before, outcome.world_level_after, outcome.seconds)
        scored = score_text(outcome.prediction, observed)
        if scored is None:
            return False
        prediction, error = scored
        JsonlLog(self._predictions_file, self._settings().storage.jsonl_max_bytes).append({
            "wake": outcome.wake_number, "area": prediction.subject, "prediction": outcome.prediction[:200],
            "error": round(error, 4), "hit": is_hit(error),
        })
        if is_hit(error):
            return False
        question = f"You expected '{outcome.prediction[:200]}', but {describe_actual(prediction.subject, observed)}. Why?"
        self.ledger.ask("why", question, prediction.subject, "core", outcome.wake_number)
        return True

    def learning_progress(self) -> dict[str, dict[str, float]]:
        """Per area: how fast prediction error is falling (older half minus newer half), and the recent error."""
        errors: dict[str, list[float]] = {}
        for entry in JsonlLog(self._predictions_file, 1).tail(PREDICTION_WINDOW):
            errors.setdefault(str(entry.get("area")), []).append(float(entry.get("error", 1.0)))  # type: ignore[arg-type]
        trend = {}
        for area, values in errors.items():
            half = len(values) // 2
            progress = statistics.fmean(values[:half]) - statistics.fmean(values[half:]) if half else 0.0
            trend[area] = {"progress": round(progress, 4), "recent_error": round(statistics.fmean(values[half:]), 4), "predictions": len(values)}
        return trend

    # ------------------------------------------------------------ reading

    def status(self) -> list[dict[str, object]]:
        """Each drive: name, level, the wake that last fed it and what fed it."""
        with self._lock:
            data = self._load()
        fed: dict[str, dict[str, object]] = data["fed"]  # type: ignore[assignment]
        return [{"name": name, "level": float(data["levels"][name]),  # type: ignore[index]
                 "last_fed_wake": fed.get(name, {}).get("wake"), "last_fed_by": fed.get(name, {}).get("by", "")}
                for name in DRIVE_NAMES]

    def questions_status(self) -> dict[str, object]:
        """Open questions by kind, how many are closed, and the prediction error trend by area."""
        records = self.ledger.records()
        open_by_kind = {kind: sum(record.get("kind") == kind and record.get("state") == "open" for record in records) for kind in QUESTION_KINDS}
        closed = sum(record.get("state") != "open" for record in records)
        return {"open": open_by_kind, "closed": closed, "error_trend": self.learning_progress()}

    def drives_text(self, wake_number: int) -> str:
        """The drives in words, strongest first, with what last fed each."""
        with self._lock:
            data = self._load()
        lines = []
        for row in sorted(self.status(), key=lambda item: -float(item["level"])):  # type: ignore[arg-type]
            level, name = float(row["level"]), str(row["name"])  # type: ignore[arg-type]
            fed = f"last fed at wake {row['last_fed_wake']} ({row['last_fed_by']})" if row["last_fed_wake"] else "never fed yet"
            extra = f", {wake_number - int(data['last_intake_wake'])} wakes since you took anything in" if name == "hunger" else ""  # type: ignore[arg-type]
            lines.append(f"- {name}: {strength_word(level)} ({level:.2f}){extra}; {fed}")
        return "\n".join(lines)

    def questions_text(self, limit: int) -> str:
        """Open questions, where learning is fastest first, capped to limit."""
        progress = self.learning_progress()
        open_ones = [record for record in self.ledger.records() if record.get("state") == "open"]
        open_ones.sort(key=lambda record: (-progress.get(str(record.get("area")), {}).get("progress", 0.0), int(record.get("asked_wake") or 0)))
        lines = [f"- {record['id']} [{record['kind']}, {record.get('area')}] {record['question']}" for record in open_ones[:limit]]
        more = f"\n({len(open_ones) - limit} more open)" if len(open_ones) > limit else ""
        return ("\n".join(lines) + more) if lines else "(none open: ask one with the ask tool)"


def parse_genes(text: str) -> tuple[dict[str, float], list[str]]:
    """Valid rise-rate genes from self/genes.json, and a problem line for each rejected entry."""
    if len(text.encode("utf-8")) > GENE_BYTES:
        return {}, [f"{GENES_FILE} is larger than {GENE_BYTES} bytes: the option defaults are used. Shrink it."]
    try:
        raw = json.loads(text)
    except ValueError as error:
        return {}, [f"{GENES_FILE} is not valid JSON ({error}): the option defaults are used. Fix it."]
    if not isinstance(raw, dict):
        return {}, [f"{GENES_FILE} must be one JSON object like {{\"hunger_rate\": 0.1}}: the option defaults are used."]
    genes, problems = {}, []
    for key, value in raw.items():
        drive = key.removesuffix("_rate")
        if drive not in DRIVE_NAMES or not key.endswith("_rate"):
            problems.append(f"{GENES_FILE}: unknown gene {key!r}; genes are {', '.join(f'{name}_rate' for name in DRIVE_NAMES)}.")
            continue
        try:
            genes[drive] = float(OPTION_SPECS[key].validate(key, value))  # type: ignore[arg-type]
        except OptionError as error:
            problems.append(f"{GENES_FILE}: {error} The option default is used for it.")
    return genes, problems
