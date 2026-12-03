"""The Driver (DESIGN.md 6c): the part that steers.

A core-run session of the mind with the cortex's text/driver.md (after the kernel's line) as its system prompt and no tools: a request with a wide
view of the run (DriverView), a JSON answer in the format at the end of driver.md, read by the cortex's driver_read
hook through the run's PolicyHost (read_answer), validated and clamped by the kernel. The answer is read leniently: a part that cannot be used is dropped and named, the rest stands. An answer with nothing usable
in it is sent back in the same session with the exact problem, up to DRIVER_TRIES tries. A run that still fails,
or that its timer cut off, runs again after the next wake and is shown what went wrong. It runs every
driver_every wakes, at once when an alarm opens or a milestone misses its budget, early when the run stalls (two
wakes in a row not kept, or its direction expired with none to replace it), and at the end of an epoch
(Steering.at_epoch_end). It takes a lane slot like any session.

Its state lives in state/driver/, out of the body's reach:
- plan.json       the road: milestones with target, measure, budget in wakes and state. The core marks a
                  milestone past its budget missed; a restated missed target stays missed (never extended).
- directive.json  the direction, shown to each wake through current_directive until it expires.
- log.jsonl       every run, direction and intervention, each with the gain and speed over the window after it,
                  written when that window closes (windows.json holds the ones still open).
- shares.json     the share factor the Driver last gave each loop (1 is neutral), so an undo restores it.

Interventions come from a fixed list and run only through the organism's loop book and tuning
(Organism.dynamics(), the same instances the wakes use); one
followed by lower yield over its window is undone. The Driver never writes the body except its outbox
messages and core proposals, written with the confined writer.
"""

from __future__ import annotations

import json
import logging
import secrets
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Protocol

from core.alarms import DRIVER_FLAT, FLAT, QUARANTINE, evaluate, open_alarms, quarantine_measure, save_json
from core import exam_memory
from core.cortex_contract import HOOKS
from core.cortex_host import KERNEL_LINE, PolicyHost, close_host, cortex_text
from core.errors import ModelRequestError, SeedError
from core.exams import world_text
from core.lanes import FLIGHT_WAKES, MAIN_SESSION, session_messages
from core.llm import CallCancelled, cancel_scope, deadline_scope, watch_scope
from core.loops import gain
from core.node_watch import NodeWatch
from core.outcome import WakeOutcome
from core.ratings import ratings_text
from core.referee import JsonlLog, tail_lines
from core.selfapply_view import CoreRequest, driver_text, record_request
from core.settings import OPTION_SPECS, REWARD_CHECKS, Paths, Settings, current_options
from core.speed import LaneUse, Pace, SpeedMeter, record_driver, record_wake, speed_summary, speed_text
from core.stones import StoneError, Stones, energy_of, stones_of
from core.tools import read_body_text, write_inside
from core.vitals import unread_inbox
from core.world_saturation import SATURATED_TEXT, world_saturated

if TYPE_CHECKING:
    from core.wake import Organism

log = logging.getLogger("organism.driver")

DRIVER_DIR = "driver"
PLAN_FILE, DIRECTIVE_FILE, STATUS_FILE, WINDOWS_FILE, RECENT_FILE, SHARES_FILE, LOG_FILE = (
    "plan.json", "directive.json", "status.json", "windows.json", "recent.json", "shares.json", "log.jsonl",
)
NEUTRAL_SHARE = 1.0
TUNING_REFUSAL = "REFUSED"
PROMPT_FILE = "driver.md"  # a cortex text (text/driver.md of the live slot)
PROMPT_CHARS = 40_000  # the most characters of the cortex's Driver prompt the kernel sends
WHO = "driver"
DRIVER_ROLE = "driver"
INTERVENTIONS = ("loop_share", "loop_state", "force_next", "set_option", "lane_hint", "birth", "archive", "tell_owner",
                 "request_core_change", "restart_from_stone")
CAUSES = ("circles", "easy checks", "misread", "starved", "bloat", "one idea", "no intake", "no finish", "none")
FORCE_KINDS = ("EXPLORE", "EXAM", "PRUNE", "PLAY")
LOOP_STATES = ("live", "dormant")
MILESTONE_STATES = ("open", "met", "missed")
DRIVER_TRIES = 3  # tries per run: the first answer and two repairs in the same session
# How a skipped run's problem opens when its model call failed, not the reading of its answer (core.policy_facts tells them apart)
REPLY_UNFINISHED, CALL_FAILED = "your reply did not finish", "the model call failed"
STALL_WAKES = 2  # wakes in a row not kept that run the Driver early
NOT_KEPT = ("REVERTED", "FAILED")
OWNER_GROUPS = ("Limits", "Wall", "Machine", "Dashboard", "Mind")  # the owner's: never set by the Driver
OWNER_KEYS = frozenset({"max_lanes", "node_busy_ceiling"})  # ceilings and politeness outside those groups
MAX_INTERVENTIONS = 3
LOOP_WORD = "loop"  # the argument name the mind reaches for when it means a loop's name or the kind of the next wake
MAX_LISTED_INTERVENTIONS = 20
MAX_MILESTONES = 7
MAX_BUDGET_WAKES = 1000
MAX_EXPIRES_WAKES = 200
TEXT_CAP = 4000
SHORT_CAP = 600
SHARE_LIMITS = (0.25, 4.0)
FLAT_DIRECTIONS = 3
RECENT_KEPT = 200
LOG_SCAN = 400
JOURNAL_ENTRIES = 30
VITALS_ROWS = 20
OWNER_ROWS = 10
PAST_ROWS = 12
FLIGHT_LINES_SHOWN = 8  # recorder lines of one stuck wake's main session the Driver is shown
NO_LINEAGES = "lineages do not exist yet (phase 5): nothing was done"


class AnswerError(SeedError):
    """Nothing in the Driver's answer can be used; the core sends the problem back and asks again (Driver._consult)."""


class InterventionRefused(SeedError):
    """An intervention the Driver may not make, or made with bad arguments."""


# ---------------------------------------------------------------- the interfaces it steers through

class LoopBookPort(Protocol):
    def status(self) -> list[dict[str, object]]: ...

    def set_share(self, name: str, factor: float, reason: str, who: str) -> object: ...

    def set_state(self, name: str, state: str, reason: str, who: str) -> object: ...

    def force_next(self, kind: str, reason: str, who: str) -> object: ...


class DriveBookPort(Protocol):
    def levels(self) -> dict[str, float]: ...

    def status(self) -> list[dict[str, object]]: ...

    def questions_status(self) -> dict[str, object]: ...


class TuningPort(Protocol):
    def apply(self, option: str, value: object, reason: str, who: str) -> str: ...

    def lock(self, option: str, locked: bool) -> None: ...

    def status(self) -> list[dict[str, object]]: ...


@dataclass(frozen=True)
class Books:
    """The loop book, the drives and the tuning; each None when the organism cannot give it."""

    loops: LoopBookPort | None = None
    drives: DriveBookPort | None = None
    tuning: TuningPort | None = None


def organism_books(org: Organism) -> Books:
    """The organism's own books (Organism.dynamics()), so the Driver, the dashboard and the wakes share one set.
    Books that cannot be built leave the panels empty and the interventions refused, never an error."""
    try:
        dynamics = org.dynamics()
    except Exception:  # a book that cannot load must not stop the Driver or the dashboard
        log.exception("the loop book, drives or tuning could not be built; the Driver works without them")
        return Books()
    return Books(dynamics.loops, dynamics.drives, dynamics.tuning)  # type: ignore[arg-type]


# ---------------------------------------------------------------- state files

def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _number(value: object, default: float = 0.0) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else default


class DriverStore:
    """state/driver/: every file read fresh and written whole, so a restart continues where it stopped."""

    def __init__(self, paths: Paths, max_bytes: int) -> None:
        self.folder = paths.state / DRIVER_DIR
        self.log = JsonlLog(self.folder / LOG_FILE, max_bytes)

    def table(self, name: str) -> dict[str, object]:
        data = _read_json(self.folder / name)
        return data if isinstance(data, dict) else {}

    def rows(self, name: str) -> list[dict[str, object]]:
        data = _read_json(self.folder / name)
        return [row for row in data if isinstance(row, dict)] if isinstance(data, list) else []

    def write(self, name: str, data: object) -> None:
        save_json(self.folder / name, data)

    def milestones(self) -> list[dict[str, object]]:
        found = self.table(PLAN_FILE).get("milestones")
        return [row for row in found if isinstance(row, dict)] if isinstance(found, list) else []


def _next_wake(paths: Paths) -> int:
    lines = tail_lines(paths.history, 1)
    try:
        return int(json.loads(lines[-1]).get("wake", 0)) + 1 if lines else 1
    except (ValueError, AttributeError, TypeError):
        return 1


def current_directive(paths: Paths) -> str:
    """The Driver's direction for the next wake, or "" when there is none or it has expired. Reads only."""
    directive = _read_json(paths.state / DRIVER_DIR / DIRECTIVE_FILE)
    if not isinstance(directive, dict):
        return ""
    text, until = directive.get("text"), directive.get("until_wake")
    if not isinstance(text, str) or not isinstance(until, int) or isinstance(until, bool):
        return ""
    return text if _next_wake(paths) <= until else ""


# ---------------------------------------------------------------- the answer

@dataclass(frozen=True)
class Milestone:
    target: str
    measure: str
    budget_wakes: int
    state: str


@dataclass(frozen=True)
class Intervention:
    do: str
    args: dict[str, object]
    reason: str
    problem: str = ""  # not empty: it was badly written; it is refused with this text and the rest of the answer stands


@dataclass(frozen=True)
class DriverAnswer:
    """One read answer. An empty direction or road means the one from before stays; expires_after None means the
    Driver gave no expiry; dropped names every part the core could not use, and why."""

    standing: str
    moving: bool
    cause: str
    evidence: str
    road: tuple[Milestone, ...]
    direction: str
    expires_after: int | None
    interventions: tuple[Intervention, ...]
    core_proposal: str
    owner: str
    dropped: tuple[str, ...] = ()

    def usable(self) -> bool:
        return bool(self.direction or self.road or self.interventions or self.core_proposal or self.owner)


def _answer_input(text: str, max_chars: int) -> dict[str, object]:
    """The driver_read hook's input: the answer text and every bound the kernel owns (core.cortex_contract)."""
    caps = {"text": TEXT_CAP, "short": SHORT_CAP, "milestones": MAX_MILESTONES, "budget_wakes": MAX_BUDGET_WAKES,
            "expires_wakes": MAX_EXPIRES_WAKES, "interventions": MAX_LISTED_INTERVENTIONS}
    return {"text": text, "max_chars": max_chars, "caps": caps, "causes": list(CAUSES), "milestone_states": list(MILESTONE_STATES),
            "interventions": list(INTERVENTIONS)}


def _driver_answer(read: dict[str, object], dropped: list[str]) -> DriverAnswer:
    road = tuple(Milestone(row["target"], row["measure"], row["budget_wakes"], row["state"]) for row in read["road"])
    items = tuple(Intervention(row["do"], row["args"], row["reason"], row["problem"]) for row in read["interventions"])
    return DriverAnswer(read["standing"], read["moving"], read["cause"], read["evidence"], road, read["direction"], read["expires_after"],
                        items, read["core_proposal"], read["owner"], tuple(dropped))


def read_answer(host: PolicyHost, text: str, max_chars: int) -> DriverAnswer:
    """The Driver's answer as the cortex's driver_read reads it, validated and clamped by the kernel. AnswerError when
    it holds nothing usable, and when the cortex could not answer (the safe default: the answer is unusable)."""
    result = host.call("driver_read", _answer_input(text, max_chars))
    output = result.output
    if output["answer"] is None:
        raise AnswerError(str(output["error"]))
    return _driver_answer(output["answer"], output["dropped"])


# ---------------------------------------------------------------- interventions

@dataclass(frozen=True)
class Done:
    """What one intervention did, and how to put it back (None when nothing can or needs to be put back)."""

    result: str
    undo: dict[str, object] | None = None
    executed: bool = True


def option_refusal(option: str, value: object) -> str | None:
    """Why the Driver may not set option to value, or None. The range itself is checked by the tuning."""
    spec = OPTION_SPECS.get(option)
    if spec is None:
        return f"{option!r} is not an option"
    if spec.group in OWNER_GROUPS or option in OWNER_KEYS:
        return f"{option} is the owner's ({spec.group} group): only the owner sets it, on the Settings page"
    if spec.section == "drives" and _number(value, 1.0) <= 0:
        return f"{option} cannot be set to {value!r}: a drive is never switched off"
    return None


def _tuned_value(tuning: TuningPort, option: str, settings: Settings) -> object:
    """The option's value now: the tuning's own record when it has one, else the settings in force."""
    row = next((row for row in tuning.status() if row.get("option") == option), None)
    return row.get("value") if row is not None and "value" in row else current_options(settings).get(option)


def _arg_text(args: dict[str, object], name: str, limit: int = SHORT_CAP) -> str:
    value = args.get(name)
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise InterventionRefused(f'"{name}" must be non-empty text of at most {limit} characters')
    return value.strip()


def _loop_named(args: dict[str, object], name: str) -> dict[str, object]:
    """args with the loop under name: the mind often writes "loop" for it, which means the same thing."""
    return args if name in args or LOOP_WORD not in args else args | {name: args[LOOP_WORD]}


def _said(result: object) -> str:
    """What a book call answered, for the log ("" when it answered nothing)."""
    return f": {result}" if result not in (None, "") else ""


def _stamp() -> str:
    return time.strftime("%Y%m%d-%H%M%S") + "-" + secrets.token_hex(2)


def write_outbox(paths: Paths, folder: str, title: str, text: str) -> str:
    """A Driver message in the body's outbox (or a folder under it), through the core's confined writer."""
    target = paths.body.joinpath("outbox", *([folder] if folder else []), f"{_stamp()}-driver.md")
    body = f"# {title}\n\n(written by the core's Driver, not by the owner)\n\n{text}\n"
    write_inside(paths.body, None, target, body.encode("utf-8"), append=False)
    return target.relative_to(paths.body).as_posix()


class Interventions:
    """Runs the fixed list, and nothing else, through the loop book and the tuning.

    shares holds the share factor the Driver last set per loop; a loop_share updates it, and its undo
    restores the factor that was in force before.
    """

    def __init__(self, books: Books, paths: Paths, settings: Settings, shares: dict[str, float], wake: int = 0, *,
                 stones: Callable[[], Stones] | None = None) -> None:
        self._stones = stones
        self._books = books
        self._wake = wake  # the wake the Driver runs after: a core change request is told to the next one
        self._paths = paths
        self._settings = settings
        self.shares = shares
        self.hints: list[str] = []

    def run(self, item: Intervention) -> Done:
        if item.problem:
            return Done(f"refused: {item.problem}", executed=False)
        handler = getattr(self, f"_do_{item.do}", None) if item.do in INTERVENTIONS else None
        if handler is None:
            return Done(f"refused: {item.do!r} is not one of {', '.join(INTERVENTIONS)}", executed=False)
        try:
            return handler(item.args, item.reason)
        except InterventionRefused as error:
            return Done(f"refused: {error}", executed=False)
        except Exception as error:  # a failing book never ends the Driver's run
            log.exception("intervention %s failed", item.do)
            return Done(f"failed: {type(error).__name__}: {error}", executed=False)

    def _loops(self) -> LoopBookPort:
        if self._books.loops is None:
            raise InterventionRefused("loops do not exist yet")
        return self._books.loops

    def _do_request_core_change(self, args: dict[str, object], reason: str) -> Done:
        """Ask the organism to repair one cortex policy: its next wake is told (core.selfapply_view), and a copy goes to
        outbox/core_proposals/. Nothing to undo: the change itself goes through the pipeline and its own watch."""
        hook = args.get("hook")
        if hook not in HOOKS:
            raise InterventionRefused(f'"hook" must be one of {", ".join(HOOKS)}')
        request = CoreRequest(str(hook), _arg_text(args, "problem"), _arg_text(args, "evidence"))
        record_request(self._paths, self._settings.storage.jsonl_max_bytes, self._wake, request)
        text = f"Hook: {request.hook}\n\nProblem: {request.problem}\n\nEvidence: {request.evidence}\n\nWhy: {reason}"
        written = write_outbox(self._paths, "core_proposals", "Core change requested by the Driver", text)
        return Done(f"the next wake is asked to repair {request.hook}; copy in {written}")

    def _do_loop_share(self, args: dict[str, object], reason: str) -> Done:
        name, factor = _arg_text(_loop_named(args, "name"), "name"), args.get("factor")
        low, high = SHARE_LIMITS
        if isinstance(factor, bool) or not isinstance(factor, (int, float)) or not low <= factor <= high:
            raise InterventionRefused(f'"factor" must be a number from {low} to {high}')
        previous = self.shares.get(name, NEUTRAL_SHARE)
        result = self._loops().set_share(name, float(factor), reason, WHO)
        self.shares[name] = float(factor)
        return Done(f"loop {name} share factor {factor:g} (was {previous:g}){_said(result)}",
                    {"do": "loop_share", "args": {"name": name, "factor": previous}})

    def _do_loop_state(self, args: dict[str, object], reason: str) -> Done:
        name, state = _arg_text(_loop_named(args, "name"), "name"), args.get("state")
        if state not in LOOP_STATES:
            raise InterventionRefused(f'"state" must be one of {", ".join(LOOP_STATES)}')
        loops = self._loops()
        previous = next((row.get("state") for row in loops.status() if row.get("name") == name), None)
        result = loops.set_state(name, str(state), reason, WHO)
        undo = {"do": "loop_state", "args": {"name": name, "state": previous}} if previous in LOOP_STATES and previous != state else None
        return Done(f"loop {name} set {state}{_said(result)}", undo)

    def _do_force_next(self, args: dict[str, object], reason: str) -> Done:
        kind = str(_loop_named(args, "kind").get("kind", "")).upper()
        if kind not in FORCE_KINDS:
            raise InterventionRefused(f'"kind" must be one of {", ".join(FORCE_KINDS)}')
        return Done(f"next wake forced to {kind}{_said(self._loops().force_next(kind, reason, WHO))}")

    def _do_set_option(self, args: dict[str, object], reason: str) -> Done:
        option, value = _arg_text(args, "option", 80), args.get("value")
        refusal = option_refusal(option, value)
        if refusal:
            raise InterventionRefused(refusal)
        tuning = self._books.tuning
        if tuning is None:
            raise InterventionRefused("self-tuning does not exist yet")
        previous = _tuned_value(tuning, option, self._settings)
        result = tuning.apply(option, value, reason, WHO)
        if str(result).startswith(TUNING_REFUSAL):
            raise InterventionRefused(f"the tuning refused it: {result}")
        return Done(f"{option} set to {value!r}{_said(result)}", {"do": "set_option", "args": {"option": option, "value": previous}})

    def _do_lane_hint(self, args: dict[str, object], reason: str) -> Done:
        self.hints.append(_arg_text(args, "text"))
        return Done("lane hint added to the direction (advice only)")

    def _do_tell_owner(self, args: dict[str, object], reason: str) -> Done:
        return Done(f"message written to {write_outbox(self._paths, '', 'From the Driver', _arg_text(args, 'text', TEXT_CAP))}")

    def _do_restart_from_stone(self, args: dict[str, object], reason: str) -> Done:
        if self._stones is None or not self._settings.steer.stones:
            raise InterventionRefused("restarting from a stone is off (the owner's steer.stones) or unavailable")
        try:
            return Done(self._stones().restart(self._wake, reason))
        except StoneError as error:
            raise InterventionRefused(str(error)) from error

    def _do_birth(self, args: dict[str, object], reason: str) -> Done:
        return Done(NO_LINEAGES, executed=False)

    def _do_archive(self, args: dict[str, object], reason: str) -> Done:
        return Done(NO_LINEAGES, executed=False)


# ---------------------------------------------------------------- what each wake amounted to

@dataclass(frozen=True)
class WakeFacts:
    """One finished wake as the Driver judges by it: its gain and its speed. graded: whether its gain is a verdict now
    (P-57 F7): under the World reward only a wake whose exams were graded, or one that failed or was reverted; any
    other wake is paid later."""

    wake: int
    verdict: str
    gain: float
    seconds: float
    model_calls: int
    tokens_out: int
    lanes_peak: int
    lanes_allowed: int
    graded: bool = True


def _passing(value: object) -> int:
    """Checks passing from an int score or a "passing/total" text."""
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    head = str(value or "").split("/", 1)[0].strip()
    return int(head) if head.isdigit() else 0


def wake_gain(result: object | None, reward: str) -> float:
    """The loop book's gain for a WakeOutcome. A wake that left only its journal record (it failed before an
    outcome was built) counts, none when reverted or failed, its World gain under steer.reward "world" and the checks
    it gained under "checks"."""
    if isinstance(result, WakeOutcome):
        return gain(result)
    if result is None or getattr(result, "verdict", "") in ("REVERTED", "FAILED"):
        return 0.0
    if reward != REWARD_CHECKS:
        world = getattr(result, "world_gain", 0.0)
        return float(world) if isinstance(world, (int, float)) and not isinstance(world, bool) else 0.0
    return float(_passing(getattr(result, "score_after", 0)) - _passing(getattr(result, "score_before", 0)))


# ---------------------------------------------------------------- the view it is given

def _capped(text: str, limit: int, tail: bool = False) -> str:
    if len(text) <= limit:
        return text
    return f"[earlier part cut]\n{text[-limit:]}" if tail else f"{text[:limit]}\n[cut at {limit} characters]"


def _dumped(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _dossier_redactor(paths: Paths) -> Callable[[list[str]], list[str]]:
    """What withholds the lines quoting a kept long_memory dossier (exam_memory.redact; P-58). A ledger that exists
    but cannot be read withholds every line: which names it keeps cannot be known."""
    ledger = exam_memory.read_ledger(paths.long_memory)
    if ledger is None:
        return lambda lines: [exam_memory.WITHHELD for _ in lines]
    return lambda lines: exam_memory.redact(lines, ledger)


class DriverView:
    """Everything the Driver is shown, one capped part at a time. A part that fails says so instead."""

    def __init__(self, org: Organism, books: Books, store: DriverStore, speed_log: JsonlLog) -> None:
        self._org = org
        self._books = books
        self._store = store
        self._speed_log = speed_log

    def text(self, reason: str, cap: int) -> str:
        parts: list[tuple[str, Callable[[], str], bool]] = [
            ("Why you run now", lambda: reason, False),
            ("What the core did with your last answer", self.last_answer, False),
            ("Objective", self.objective, False),
            ("Measured standing (the core's own numbers)", self.standing, False),
            ("What the organism says about itself (self/STANDING.md)", self.claimed, False),
            ("Your road (state from the core)", self.road, False),
            ("Vitals over time, oldest first", self.vitals, True),
            (f"Last {JOURNAL_ENTRIES} journal entries", self.journal, True),
            ("How recent wakes ended that changed nothing or ended without finish: the last steps of their main "
             "session, from the core's flight recorder", self.endings, True),
            ("Loops", self.loops, False),
            ("Drives and open questions", self.drives, False),
            ("Speed", self.speed, False),
            ("Open alarms", self.alarms, False),
            ("Core changes: pending proposals, the change under watch, recent results and rollbacks",
             lambda: driver_text(self._org.paths, self._org.settings.storage.jsonl_max_bytes), False),
            ("The World: level and pass rate per family, novelty and reliability",
             lambda: world_text(self._org.paths, admissible=self._org.settings.world.admissible_dialects), False),
            ("Owner ratings (thumbs on chat answers and outbox items), newest last", lambda: ratings_text(self._org.paths), True),
            ("Owner messages, newest last", self.owner, True),
            ("Your past directions and interventions, with what followed", self.past, True),
        ]
        return "\n\n".join(f"## {title}\n{_capped(self._safe(part) or '(none)', cap, tail)}" for title, part, tail in parts)

    @staticmethod
    def _safe(part: Callable[[], str]) -> str:
        try:
            return part()
        except Exception as error:  # one unreadable part never hides the rest
            log.exception("a part of the Driver's view failed")
            return f"(unavailable: {type(error).__name__}: {error})"

    def objective(self) -> str:
        try:
            return self._org.paths.objective_canonical.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return ""

    def standing(self) -> str:
        score = self._org.referee.stored_score()
        last = self._org.vitals_log.tail(1)
        vitals = last[0] if last else {}
        lines = [
            f"- score: {score.text() if score else 'not measured yet'} checks pass",
            f"- world level: {vitals.get('world_level', 'not active yet')}",
            f"- stagnation: {(vitals.get('history') or {}).get('stagnation', '?')} wakes since the last gain",
            speed_text(speed_summary(self._speed_log, self._org.settings.caps.history_rows)),
        ]
        if self._books.loops is not None:
            lines.append("- loops: " + ", ".join(f"{row.get('name')} {row.get('state')} share {row.get('share')}" for row in self._books.loops.status()))
        if self._books.drives is not None:
            lines.append("- drives: " + ", ".join(f"{name} {level:.2f}" for name, level in self._books.drives.levels().items()))
        return "\n".join(lines)

    def claimed(self) -> str:
        return read_body_text(self._org.paths.body, self._org.paths.body / "self" / "STANDING.md", 200_000) or "(it has not written one)"

    def road(self) -> str:
        rows = self._store.milestones()
        lines = [f"- [{row.get('state')}] {row.get('target')} (measure: {row.get('measure')}; budget {row.get('budget_wakes')} wakes "
                 f"from wake {row.get('started_wake')})" for row in rows]
        missed = any(row.get("state") == "missed" for row in rows)
        return "\n".join(lines + (["A milestone missed its budget: replan, smaller or different."] if missed else [])) or "(no road yet: set one)"

    def vitals(self) -> str:
        keep = ("time", "score_passing", "score_total", "world_level", "size_percent", "unread_owner")
        return "\n".join(_dumped({key: row.get(key) for key in keep}) for row in self._org.vitals_log.tail(VITALS_ROWS))

    def journal(self) -> str:
        return "\n\n".join(self._org.journal.last_entries(JOURNAL_ENTRIES))

    def endings(self) -> str:
        """For each recent wake that was IDLE or ended without finish: how it ended and the last FLIGHT_LINES_SHOWN
        steps of its main session, so a stuck wake is diagnosed from facts."""
        rows = [row for row in self._org.journal.history.tail(FLIGHT_WAKES) if row.get("verdict") == "IDLE" or row.get("ended")]
        wakes = [wake for wake in (row.get("wake") for row in rows) if isinstance(wake, int)]
        steps = self._org.flight.lines_of(wakes, MAIN_SESSION, FLIGHT_LINES_SHOWN) if wakes else {}  # the files read once
        withhold = _dossier_redactor(self._org.paths)
        return "\n".join(self._ending(row, steps.get(row.get("wake"), []), withhold) for row in rows)  # type: ignore[arg-type]

    @staticmethod
    def _ending(row: dict[str, object], steps: list[str], withhold: Callable[[list[str]], list[str]]) -> str:
        """One wake's ending; every line quoting a kept long_memory dossier withheld (P-58)."""
        wake = row.get("wake")
        how = f"ended without finish: {row['ended']}" if row.get("ended") else "ended with finish and changed nothing"
        how = withhold([how])[0]
        shown = "\n".join(f"  {_capped(line, SHORT_CAP)}" for line in withhold(steps)) or "  (the flight recorder kept no step of it)"
        return f"- wake {wake} ({row.get('verdict')}, {row.get('steps')} steps): {_capped(how, SHORT_CAP)}\n{shown}"

    def loops(self) -> str:
        return _dumped(self._books.loops.status()) if self._books.loops is not None else "(loops do not exist yet)"

    def drives(self) -> str:
        drives = self._books.drives
        if drives is None:
            return "(drives do not exist yet)"
        return f"{_dumped(drives.status())}\nquestions: {_dumped(drives.questions_status())}"

    def speed(self) -> str:
        return speed_text(speed_summary(self._speed_log, self._org.settings.caps.history_rows))

    def alarms(self) -> str:
        return "\n".join(f"- {row.get('name')}: {row.get('measured')} (since {row.get('since')})" for row in open_alarms(self._org.paths))

    def owner(self) -> str:
        chat = [json.loads(line) for line in tail_lines(self._org.paths.chat, OWNER_ROWS * 4)]
        lines = [f"chat {row.get('time')}: {row.get('text')}" for row in chat if isinstance(row, dict) and row.get("role") == "owner"]
        body = self._org.paths.body
        inbox = [f"inbox/{path.name}: {read_body_text(body, path, 4000)}" for path in unread_inbox(body, self._org.paths.inbox_seen)]
        return "\n".join(lines[-OWNER_ROWS:] + inbox[-OWNER_ROWS:])

    def last_answer(self) -> str:
        record = self._store.table(STATUS_FILE).get("last_answer")
        return describe_answer(record) if isinstance(record, dict) else "(this is your first run)"

    def past(self) -> str:
        kinds = ("direction", "intervention", "refused", "skipped")
        closed = [row for row in self._store.log.tail(LOG_SCAN) if row.get("kind") in kinds][-PAST_ROWS:]
        pending = [row | {"followed": f"window open: {row.get('wakes')} of {row.get('window')} wakes"} for row in self._store.rows(WINDOWS_FILE)]
        return "\n".join(describe_entry(row) for row in closed + pending)


def _tries(count: object) -> str:
    return "1 try" if count == 1 else f"{count} tries"


def describe_answer(record: dict[str, object]) -> str:
    """What the core did with one Driver answer, in words: unusable and why, or used with what it dropped and
    refused. The Driver sees it on its next run."""
    head = f"Your answer after wake {record.get('wake')} took {_tries(record.get('tries'))}"
    if not record.get("used"):
        return (f"{head} and could not be used: {record.get('problem')}. The direction from before stayed. "
                "Write the answer as one JSON object, every key exactly as in the shape at the end of your instructions.")
    dropped, refused = record.get("dropped") or [], record.get("refused") or []
    lines = [f"- dropped: {note}" for note in dropped] + [f"- refused: {line}" for line in refused]  # type: ignore[union-attr]
    return "\n".join([f"{head} and was used. What the core dropped or refused, and why:", *lines]) if lines else (
        f"{head} and was used whole: nothing was dropped or refused.")


def describe_entry(row: dict[str, object]) -> str:
    """One logged direction or intervention and what followed it, in words."""
    what = row.get("text") or f"{row.get('do')} {_dumped(row.get('args', {}))}"
    head = f"- after wake {row.get('issued_wake', row.get('wake'))}, {row.get('kind')}: {_capped(str(what), 300)}"
    if row.get("followed"):
        return f"{head}. {row.get('followed')}"
    if row.get("kind") in ("refused", "skipped"):
        return f"{head}. {row.get('result') or row.get('problem')}"
    undone = f" Undone: {row.get('undone')}" if row.get("undone") else ""
    graded = f", {row.get('graded')} of them graded" if row.get("graded") is not None and row.get("graded") != row.get("wakes") else ""
    return (f"{head}. Followed by gain {row.get('gain')} over {row.get('wakes')} wakes{graded} ({row.get('gain_per_wake')} per "
            f"graded wake against {row.get('baseline')} before), {row.get('tokens_per_second')} tokens per second.{undone}")


# ---------------------------------------------------------------- the Driver

@dataclass
class _Issue:
    """What one run issues: the windows it opens and the lane hints for the direction."""

    windows: list[dict[str, object]] = field(default_factory=list)
    hints: list[str] = field(default_factory=list)
    refused: list[str] = field(default_factory=list)  # each refused intervention and why, for the next run


class Driver:
    def __init__(self, org: Organism, speed_log: JsonlLog, books_of: Callable[[], Books] | None = None, pace: Pace | None = None) -> None:
        """pace is the node's measured pace its own timer follows; unmeasured when none is given."""
        self._org = org
        self._speed_log = speed_log
        self._books_of = books_of or (lambda: organism_books(org))
        self.pace = pace or Pace(lambda: org.settings.model)
        self.store = DriverStore(org.paths, org.settings.storage.jsonl_max_bytes)

    @property
    def _settings(self) -> Settings:
        return self._org.settings

    # ---- every wake

    def observe(self, facts: WakeFacts) -> None:
        """Fill the open windows with one finished wake, close the full ones, and mark missed milestones."""
        store = self.store
        store.write(RECENT_FILE, [*store.rows(RECENT_FILE), asdict(facts)][-RECENT_KEPT:])
        still_open = []
        for entry in store.rows(WINDOWS_FILE):
            entry = _add_wake(entry, facts)
            if int(_number(entry.get("graded"))) >= int(_number(entry.get("window"), 1)):
                self._close(entry, facts.wake)
            else:
                still_open.append(entry)
        store.write(WINDOWS_FILE, still_open)
        self._mark_missed(facts.wake)
        status = store.table(STATUS_FILE)
        store.write(STATUS_FILE, status | {"wakes_since_run": int(_number(status.get("wakes_since_run"))) + 1})

    def due(self) -> str:
        """Why the Driver should run now, or "" when it should not: conditions first, then the count."""
        status = self.store.table(STATUS_FILE)
        for condition in (self._replan, self._retry, self._stalled, self._expired, self._counted):
            reason = condition(status)
            if reason:
                return reason
        return ""

    @staticmethod
    def _replan(status: dict[str, object]) -> str:
        return "a milestone ran past its budget: replan" if status.get("replan") else ""

    def _retry(self, status: dict[str, object]) -> str:
        """After failed runs in a row, wait 1, 2, 4 ... wakes, never more than driver_every; a good run resets it."""
        problem = status.get("retry")
        if not problem or _number(status.get("wakes_since_run")) < self._retry_wait(status):
            return ""
        return (f"your last answer could not be used: {problem}. Answer again with one JSON object, every key exactly as in "
                "the shape at the end of your instructions")

    def _retry_wait(self, status: dict[str, object]) -> int:
        """Wakes to wait after `failures` failed runs in a row: 1 after the first, doubling, capped at driver_every."""
        every = self._settings.steer.driver_every
        doublings = min(max(0, int(_number(status.get("failures"))) - 1), every.bit_length())
        return min(every, 2 ** doublings)

    def _stalled(self, status: dict[str, object]) -> str:
        """STALL_WAKES wakes in a row not kept, all since the last run: one early run per stall."""
        recent = self.store.rows(RECENT_FILE)[-STALL_WAKES:]
        if _number(status.get("wakes_since_run")) < STALL_WAKES or len(recent) < STALL_WAKES:
            return ""
        if any(row.get("verdict") not in NOT_KEPT for row in recent):
            return ""
        wakes = ", ".join(str(row.get("wake")) for row in recent)
        return f"{STALL_WAKES} wakes in a row were not kept (wakes {wakes}): the run is stalling"

    def _expired(self, status: dict[str, object]) -> str:
        """The direction expired and no run since has replaced it."""
        until = self.store.table(DIRECTIVE_FILE).get("until_wake")
        if not isinstance(until, int) or isinstance(until, bool) or current_directive(self._org.paths):
            return ""
        if _number(status.get("last_run_wake")) > until:
            return ""
        return f"your direction expired after wake {until} and nothing replaces it"

    def _counted(self, status: dict[str, object]) -> str:
        every = self._settings.steer.driver_every
        return f"{every} wakes since your last run" if _number(status.get("wakes_since_run")) >= every else ""

    def flat_directions(self) -> str | None:
        """What was measured when the last three directions were all followed by no gain, else None."""
        closed = [row for row in self.store.log.tail(LOG_SCAN) if row.get("kind") == "direction"][-FLAT_DIRECTIONS:]
        if len(closed) < FLAT_DIRECTIONS or any(_number(row.get("gain")) > 0 for row in closed):
            return None
        wakes = ", ".join(str(row.get("issued_wake")) for row in closed)
        return f"the last {FLAT_DIRECTIONS} Driver directions (after wakes {wakes}) were each followed by no gain"

    def _close(self, entry: dict[str, object], wake: int) -> None:
        """Log a full window: gain per graded wake (every wake under "checks", each graded exam under the World
        reward), speed per wake; an intervention whose gain per graded wake fell below its baseline is undone."""
        wakes = max(1, int(_number(entry.get("wakes"))))
        seconds = _number(entry.get("seconds"))
        closed = entry | {
            "closed_wake": wake, "gain_per_wake": round(_number(entry.get("gain")) / max(1, int(_number(entry.get("graded")))), 4),
            "seconds_per_wake": round(seconds / wakes, 1),
            "tokens_per_second": round(_number(entry.get("tokens_out")) / seconds, 2) if seconds > 0 else None,
        }
        undo = entry.get("undo")
        if closed["gain_per_wake"] < _number(entry.get("baseline")) and isinstance(undo, dict):
            closed["undone"] = self._undo(undo, entry)
        self.store.log.append(closed)

    def _undo(self, undo: dict[str, object], entry: dict[str, object]) -> str:
        args = undo.get("args") if isinstance(undo.get("args"), dict) else {}
        reason = f"undo: yield fell after the Driver's {entry.get('do')} at wake {entry.get('issued_wake')}"
        runner = self._interventions()
        done = runner.run(Intervention(str(undo.get("do")), args, reason))  # type: ignore[arg-type]
        self.store.write(SHARES_FILE, runner.shares)
        log.info("Driver intervention %s undone: %s", entry.get("id"), done.result)
        return done.result

    def _mark_missed(self, wake: int) -> None:
        plan = self.store.table(PLAN_FILE)
        milestones = self.store.milestones()
        late = [row for row in milestones if row.get("state") == "open"
                and wake >= int(_number(row.get("started_wake"))) + int(_number(row.get("budget_wakes")))]
        for row in late:
            row.update(state="missed", missed_wake=wake)
            self.store.log.append({"kind": "milestone_missed", "wake": wake, "target": row.get("target"), "budget_wakes": row.get("budget_wakes")})
        if late:
            self.store.write(PLAN_FILE, plan | {"milestones": milestones})
            self.store.write(STATUS_FILE, self.store.table(STATUS_FILE) | {"replan": True})

    # ---- a run

    def run(self, reason: str, wake: int) -> str:
        """One Driver run in a lane slot. A run that found no free lane stays due; one that failed runs again after
        _retry_wait wakes (_retry)."""
        slot = self._org.pool.try_acquire(DRIVER_ROLE, reason)
        if slot is None:
            log.info("the Driver waits: all %d lanes are in use", self._org.pool.cap)
            return "skipped: no free lane"
        host = self._org.policy_host()
        try:
            return self._consult(reason, wake, host)
        finally:
            self._org.pool.release(slot)
            close_host(host, self._org.paths, self._settings.storage.jsonl_max_bytes, (wake, "driver"))
            if not self._node_disruption():  # a run the node cut is no run: it stays due
                status = self.store.table(STATUS_FILE)
                self.store.write(STATUS_FILE, status | {"wakes_since_run": 0, "replan": False, "last_run_wake": wake,
                                                       "runs": int(_number(status.get("runs"))) + 1})

    def _watch(self) -> NodeWatch | None:
        """The disruption detector of the wake this run follows (core.node_watch), None outside a wake."""
        return getattr(self._org, "node_watch", None)

    def _node_disruption(self) -> str:
        watch = self._watch()
        return watch.disruption if watch is not None else ""

    def _consult(self, reason: str, wake: int, host: PolicyHost) -> str:
        """Ask, and while the answer cannot be used send the exact problem back in the same session, up to
        DRIVER_TRIES tries. Every try is one model call, counted in the run's speed record like any call. All tries
        share the run's one deadline (pace.session_time_s): a try cut by it (SessionTimeUp) or ended by
        ModelNodeSilent is a failed run that runs again after the next wake and is told why."""
        view = DriverView(self._org, self._books_of(), self.store, self._speed_log).text(reason, self._settings.steer.driver_part_chars)
        messages = session_messages(self._prompt(host), view)
        seconds = self.pace.session_time_s(self._settings.lanes.lane_timeout_s)
        watch = self._watch()
        with deadline_scope(time.monotonic() + seconds), cancel_scope(watch.tripped if watch else None), watch_scope(watch):
            return self._answer_tries(reason, wake, messages, host)

    def _answer_tries(self, reason: str, wake: int, messages: list[dict[str, object]], host: PolicyHost) -> str:
        chars = self._settings.steer.driver_answer_chars
        problem = ""
        for attempt in range(1, DRIVER_TRIES + 1):
            try:
                text = self._ask(messages)
            except (CallCancelled, ModelRequestError) as error:
                return self._failed(reason, wake, attempt, f"{REPLY_UNFINISHED} ({type(error).__name__}: {error})")
            except Exception as error:  # any other failure of the call is a failed run too: it runs again after the next wake
                log.exception("the Driver's model call failed")
                return self._failed(reason, wake, attempt, f"{CALL_FAILED} ({type(error).__name__}: {error})")
            try:
                answer = read_answer(host, text, chars)
            except AnswerError as error:
                problem = str(error)
                messages += _repair_messages(text[:chars], problem, attempt + 1)
                continue
            self._apply(answer, reason, wake, attempt)
            return "directed"
        return self._failed(reason, wake, DRIVER_TRIES, problem)

    def _failed(self, reason: str, wake: int, tries: int, problem: str) -> str:
        """A run with no usable answer: the direction from before stays and the Driver runs again after a wait that
        doubles with each failed run in a row (_retry_wait). A run the model node cut (core.node_watch) is the node's
        fault: it is no failed run and stays due for when the node answers again."""
        disruption = self._node_disruption()
        if disruption:
            log.warning("the Driver's run was cut: %s. It is not counted and runs again once the node answers", disruption)
            return f"skipped: {disruption}; the Driver runs again once the node answers"
        log.warning("Driver answer skipped after %s, the previous direction stays and it runs again later: %s", _tries(tries), problem)
        self.store.log.append({"kind": "skipped", "wake": wake, "reason": reason, "tries": tries, "problem": problem[:TEXT_CAP]})
        failures = int(_number(self.store.table(STATUS_FILE).get("failures"))) + 1
        self._remember({"wake": wake, "used": False, "tries": tries, "problem": problem[:TEXT_CAP]}, retry=problem[:SHORT_CAP],
                       failures=failures)
        return f"skipped: {problem}"

    def _remember(self, record: dict[str, object], retry: str, failures: int) -> None:
        """What became of this run's answer, shown on the next run; retry not empty runs the Driver again after
        _retry_wait wakes; failures counts failed runs in a row (0 after a good run)."""
        self.store.write(STATUS_FILE, self.store.table(STATUS_FILE) | {"last_answer": record, "retry": retry, "failures": failures})

    def _ask(self, messages: list[dict[str, object]]) -> str:
        """One model call inside the run's deadline (set by _consult)."""
        self._org.beat()
        try:
            return self._org.client.complete(messages, None).content or ""
        finally:
            self._org.beat()

    def _prompt(self, host: PolicyHost) -> str:
        """The Driver's prompt: the kernel's line, then the cortex's text/driver.md (P-41 S10)."""
        return f"{KERNEL_LINE}\n\n{cortex_text(host, self._org.paths, PROMPT_FILE, PROMPT_CHARS)}"

    def _apply(self, answer: DriverAnswer, reason: str, wake: int, tries: int) -> None:
        """Carry out a usable answer. A part it left out or the core dropped keeps what was there before."""
        if answer.road:
            self._save_road(answer.road, wake)
        issue = self._intervene(answer.interventions, wake)
        if answer.direction:
            self._direct(answer, issue, reason, wake)
        baseline = self._baseline()
        self.store.write(WINDOWS_FILE, [*self.store.rows(WINDOWS_FILE), *({**row, "baseline": baseline} for row in issue.windows)])
        self._messages(answer)
        self.store.log.append({"kind": "run", "wake": wake, "reason": reason, "standing": answer.standing, "moving": answer.moving,
                               "cause": answer.cause, "evidence": answer.evidence, "road": len(answer.road), "tries": tries,
                               "dropped": list(answer.dropped)})
        self._remember({"wake": wake, "used": True, "tries": tries, "dropped": list(answer.dropped), "refused": issue.refused}, retry="", failures=0)

    def _direct(self, answer: DriverAnswer, issue: _Issue, reason: str, wake: int) -> None:
        """The new direction with its lane hints, until it expires (driver_every wakes when no expiry was given)."""
        expires = answer.expires_after or self._settings.steer.driver_every
        hints = f"\n\nLane hint from the Driver (advice; how you use your lanes stays your choice): {' '.join(issue.hints)}" if issue.hints else ""
        self.store.write(DIRECTIVE_FILE, {"text": answer.direction + hints, "issued_wake": wake, "expires_after_wakes": expires,
                                          "until_wake": wake + expires, "reason": reason})
        issue.windows.append(self._window("direction", wake, {"text": answer.direction}))

    def _intervene(self, items: tuple[Intervention, ...], wake: int) -> _Issue:
        issue = _Issue()
        runner = self._interventions(wake)
        counted = 0  # a badly written one is refused for what is wrong with it and does not use up the allowance
        for item in items:
            done = runner.run(item) if item.problem or counted < MAX_INTERVENTIONS else Done(
                f"refused: at most {MAX_INTERVENTIONS} interventions per run", executed=False)
            counted += not item.problem
            record = {"do": item.do, "args": item.args, "reason": item.reason, "result": done.result}
            if done.executed:
                issue.windows.append(self._window("intervention", wake, record | {"undo": done.undo}))
            else:
                self.store.log.append(record | {"kind": "refused", "issued_wake": wake})
                issue.refused.append(f"{item.do or 'an intervention'}: {done.result}")
        self.store.write(SHARES_FILE, runner.shares)
        issue.hints = runner.hints
        return issue

    def _interventions(self, wake: int = 0) -> Interventions:
        shares = {name: _number(value, NEUTRAL_SHARE) for name, value in self.store.table(SHARES_FILE).items()}
        return Interventions(self._books_of(), self._org.paths, self._settings, shares, wake, stones=lambda: stones_of(self._org))

    def _window(self, kind: str, wake: int, extra: dict[str, object]) -> dict[str, object]:
        """A window over the next driver_every wakes; the baseline is added when the run's windows are saved."""
        window = self._settings.steer.driver_every
        return {"id": f"{kind}-{wake}-{secrets.token_hex(3)}", "kind": kind, "issued_wake": wake, "window": window,
                "wakes": 0, "gain": 0.0, "seconds": 0.0, "tokens_out": 0, "calls": 0} | extra

    def _baseline(self) -> float:
        """Gain per graded wake over the last driver_every graded wakes: what an intervention must not fall below."""
        graded = [row for row in self.store.rows(RECENT_FILE) if row.get("graded", True)]
        recent = graded[-self._settings.steer.driver_every:]
        return round(sum(_number(row.get("gain")) for row in recent) / len(recent), 4) if recent else 0.0

    def _save_road(self, road: tuple[Milestone, ...], wake: int) -> None:
        """The new road. A target already on the road keeps its start and budget; a missed one stays missed."""
        prior = {str(row.get("target", "")).casefold(): row for row in self.store.milestones()}
        milestones = []
        for milestone in road:
            before = prior.get(milestone.target.casefold())
            row = asdict(milestone) | {"started_wake": wake}
            if before is not None and before.get("state") == "missed":
                row |= {"state": "missed", "budget_wakes": before.get("budget_wakes"), "started_wake": before.get("started_wake")}
            elif before is not None and before.get("state") == "open":
                row |= {"budget_wakes": before.get("budget_wakes"), "started_wake": before.get("started_wake")}
            milestones.append(row)
        self.store.write(PLAN_FILE, {"issued_wake": wake, "milestones": milestones})

    def _messages(self, answer: DriverAnswer) -> None:
        """The owner line to the outbox, a core proposal (or a misread diagnosis) to outbox/core_proposals/."""
        proposal = answer.core_proposal or (f"The Driver diagnosed a misreading: {answer.evidence}" if answer.cause == "misread" else "")
        messages = [("", "From the Driver", answer.owner), ("core_proposals", "Core proposal from the Driver", proposal)]
        for folder, title, text in messages:
            if not text:
                continue
            try:
                write_outbox(self._org.paths, folder, title, text)
            except (OSError, SeedError) as error:  # a refused write (a link in outbox/) loses the message, never the run
                log.warning("the Driver's %s message was not written: %s", folder or "outbox", error)


def _repair_messages(answer: str, problem: str, next_try: int) -> list[dict[str, object]]:
    """The answer the core could not use, then the exact problem and the request to answer again."""
    request = (f"The core could not use your answer: {problem}. Send the whole answer again as one JSON object and "
               f"nothing else, every key exactly as in the shape at the end of your instructions. This is try {next_try} "
               f"of {DRIVER_TRIES}.")
    return [{"role": "assistant", "content": answer}, {"role": "user", "content": request}]


def _add_wake(entry: dict[str, object], facts: WakeFacts) -> dict[str, object]:
    """One wake into an open window: its speed always, its gain only when graded (WakeFacts.graded)."""
    return entry | {
        "wakes": int(_number(entry.get("wakes"))) + 1, "graded": int(_number(entry.get("graded"))) + int(facts.graded),
        "gain": round(_number(entry.get("gain")) + (facts.gain if facts.graded else 0.0), 4),
        "seconds": round(_number(entry.get("seconds")) + facts.seconds, 3),
        "tokens_out": int(_number(entry.get("tokens_out"))) + facts.tokens_out,
        "calls": int(_number(entry.get("calls"))) + facts.model_calls,
    }


# ---------------------------------------------------------------- wiring for the runner

class Steering:
    """After every wake: record its speed, fill the Driver's windows, evaluate the alarms, run the Driver when it
    is due or an alarm opened. Each step is guarded on its own: none of them can stop the wake loop."""

    def __init__(self, org: Organism, speed: SpeedMeter, books_of: Callable[[], Books] | None = None) -> None:
        self._org = org
        self._speed = speed
        self.driver = Driver(org, speed.log, books_of, speed.pace)

    def after_wake(self, number: int, result: object | None, seconds: float) -> None:
        facts = _guarded("the speed record", lambda: self._record(number, result, seconds))
        if facts is not None:
            _guarded("the Driver's windows", lambda: self.driver.observe(facts))
        opened = _guarded("the alarms", lambda: evaluate(self._org.paths, self._org.settings, number, self._measured_here())) or []
        _guarded("the stones", lambda: self._stones(number, result, opened))
        reason = f"alarm opened: {', '.join(opened)}" if opened else _guarded("the Driver's schedule", self.driver.due)
        if reason:
            self.run_driver(reason, number)

    def _stones(self, number: int, result: object | None, opened: list[str]) -> None:
        """Archive a finished wake; the flat alarm that just opened starts the next wake from a stone, unless the World
        is saturated (core.world_saturation): then the measure ran out, not the organism, and the body stays. The
        Driver's own flat alarm never does (P-57 F5): it is about 15 wakes at any plateau, and DESIGN 6c sends it to the
        owner, never to a rollback of kept work."""
        if not self._org.settings.steer.stones:
            return
        book = stones_of(self._org)  # type: ignore[arg-type]
        if isinstance(result, WakeOutcome):
            book.record(number, result.kept, gain(result), energy_of(result))
        if FLAT not in opened:
            return
        if world_saturated(self._org.paths.state, self._org.settings):
            log.info("no restart from a stone: %s", SATURATED_TEXT)
            return
        try:
            book.restart(number, "the flat alarm opened")
        except StoneError as error:
            log.info("no restart from a stone: %s", error)

    def at_epoch_end(self, epoch: int, wake: int) -> None:
        """The epoch-end Driver run (phase 5 calls this when an epoch closes)."""
        self.run_driver(f"epoch {epoch} ended", wake)

    def run_driver(self, reason: str, wake: int) -> None:
        _guarded("the Driver", lambda: self.driver.run(reason, wake))
        _guarded("the Driver's speed record", lambda: record_driver(self._speed.log, wake, self._speed.take()))

    def _measured_here(self) -> dict[str, str | None]:
        """Alarm conditions measured outside core.alarms: the Driver's own record and stuck quarantine entries."""
        return {DRIVER_FLAT: self.driver.flat_directions(), QUARANTINE: quarantine_measure(self._org.repo.quarantine_status())}

    def _lanes_peak(self, number: int) -> int:
        """The wake's lane peak as the wake measured it (WakeOutcome.lanes_peak, the one measure); the pool's own
        peak only when no outcome of this wake exists (a wake that failed before it ran)."""
        outcome = self._org.finished
        if outcome is not None and outcome.wake_number == number:
            return outcome.lanes_peak
        return self._org.pool.take_peak()

    def _record(self, number: int, result: object | None, seconds: float) -> WakeFacts:
        tally, pool = self._speed.take(), self._org.pool
        peak = self._lanes_peak(number)
        record_wake(self._speed.log, number, tally, seconds, LaneUse(peak, pool.cap))
        verdict = str(getattr(result, "verdict", "FAILED")) if result is not None else "FAILED"
        reward = self._org.settings.steer.reward
        gained = wake_gain(result, reward)
        graded = reward == REWARD_CHECKS or verdict in NOT_KEPT or bool(getattr(result, "world", ())) or bool(getattr(result, "exam", ""))
        return WakeFacts(number, verdict, gained, seconds, tally.calls, tally.tokens_out, peak, pool.cap, graded)


def _guarded[T](what: str, step: Callable[[], T]) -> T | None:
    try:
        return step()
    except Exception:  # steering never stops the wake loop
        log.exception("%s failed after the wake; the wake loop continues", what)
        return None


# ---------------------------------------------------------------- for the dashboard

def _road_position(milestones: list[dict[str, object]]) -> str:
    if not milestones:
        return "no road yet"
    met = sum(row.get("state") == "met" for row in milestones)
    current = next((row for row in milestones if row.get("state") == "open"), None)
    at = f"working on: {current.get('target')}" if current else "no open milestone: a replan is due"
    return f"{met} of {len(milestones)} milestones claimed met by the Driver (its own word, not checked by the core); {at}"


def driver_panel(paths: Paths, max_bytes: int) -> dict[str, object]:
    """The Driver panel: the road and where it is on it, the direction, the last interventions and what each bought."""
    store = DriverStore(paths, max_bytes)
    milestones = store.milestones()
    directive = store.table(DIRECTIVE_FILE)
    rows = [row for row in store.log.tail(LOG_SCAN) if row.get("kind") in ("intervention", "refused", "direction")][-8:]
    pending = [row | {"followed": f"window open: {row.get('wakes')} of {row.get('window')} wakes"} for row in store.rows(WINDOWS_FILE)]
    status = store.table(STATUS_FILE)
    return {
        "road": milestones, "position": _road_position(milestones),
        "directive": directive.get("text", ""), "directive_live": bool(current_directive(paths)),
        "issued_wake": directive.get("issued_wake"), "until_wake": directive.get("until_wake"),
        "runs": status.get("runs", 0), "last_run_wake": status.get("last_run_wake"),
        "interventions": [describe_entry(row) for row in (rows + pending)[-10:]][::-1],
    }


def _panel(make: Callable[[], object]) -> object:
    try:
        return make()
    except Exception as error:  # a panel that cannot be built says so; Home still renders
        log.exception("a Home panel failed")
        return {"error": f"{type(error).__name__}: {error}"}


def steer_status(paths: Paths, settings: Settings, speed_log: JsonlLog, books: Books) -> dict[str, object]:
    """Driver, loops, drives, speed and alarms for Home. Missing books show as None (the page says not yet)."""
    loops, drives = books.loops, books.drives
    return {
        "driver": _panel(lambda: driver_panel(paths, settings.storage.jsonl_max_bytes)),
        "loops": _panel(loops.status) if loops is not None else None,
        "drives": _panel(lambda: {"drives": drives.status(), "questions": drives.questions_status()}) if drives is not None else None,
        "speed": _panel(lambda: speed_summary(speed_log, settings.caps.history_rows)),
        "alarms": _panel(lambda: open_alarms(paths)),
    }
