"""One wake: heal check, vitals, urge, context, tool loop, judgement, journal, snapshot or revert.

Also the chat responder: a short side session outside the lane cap that
answers the owner at once and can queue work into inbox/.
"""

from __future__ import annotations

import json
import logging
import os
import random
import threading
import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from pathlib import Path

from core import winproc
from core.alarms import RESCUE_FILE, RESCUED, update_alarm
from core.confine import is_inside_body
from core.cortex_host import KERNEL_LINE, PolicyHost, StartWorker, close_host, cortex_text, open_policy_host
from core.drives import DriveBook
from core.errors import SandboxError, SeedError
from core.exams import WORLD_LOG, ExamBook
from core.finish_gate import FinishGate
from core.lanes import (
    CHARS_PER_TOKEN, MAIN_SESSION, TRAJECTORY_FOLDER, mind_absent, FlightRecorder, LaneFamily, LanePool, LaneRunner, LaneSlot, Session,
    SessionLimits, SessionOutcome, SessionProgress, TrajectoryRecorder, session_messages,
)
from core.llm import ModelClient
from core.loops import EXAM, PLAY, PRUNE, LoopBook, LoopChoice, world_gain
from core.node_watch import NODE_UP, NodeWatch
from core.outcome import PREDICTION_HELP, FamilyGain, Observed, WakeOutcome, is_hit, score_text
from core.policy_facts import policy_note
from core.body_view import tail_view
from core.pores import Pores, intake_marks
from core.rsi_gauge import GAUGE_SECTION, gauge_note
from core.selfapply_view import wake_notices
from core.referee import (
    HEALTH_SCRIPT, HealthResult, Journal, JsonlLog, Referee, Score, Verdict, WakeRecord, failure_detail, judge, tail_lines,
)
from core.settings import BODY_FOLDERS, MEMBRANE_REACH, REWARD_CHECKS, Paths, Settings, read_permissions
from core.snapshot import ATTEMPT_FILES, ATTEMPT_FOLDER, ATTEMPT_PATH, BodyRepo, BodyRestoreError, SavedAttempt, raw_path
from core.speed import Pace, lane_signals, speed_log
from core.tools import (
    QUESTIONS_PATH, QUIESCE_S, SCHEMAS, FinishReport, Fence, MeteredSandbox, MindPort, ToolContext, Toolbox, WakeGate,
    read_body_bytes, read_body_text, write_inside,
)
from core.tuning import Tuning
from core.vitals import (
    UNSNAPSHOTTED, VOIDED, EnergyMeter, Ram, SizeLedger, Urge, Vitals, budget_limits, core_working_set_mb, is_stagnant,
    loop_signals, mark_inbox_read, read_state, select_reflex, size_percents, summarize_history,
    unread_inbox, unread_seeds, write_state,
)

TRAJECTORY_WORLD_ROWS = 10  # the newest state/world.jsonl rows looked through for the results of the wake being saved
REWARD_NOTE = ("Your last wake was kept as NEUTRAL: no exam paid in it. Checks guard you and cannot be broken; exams pay "
               "you; writing a new check earns nothing. Gain comes from the World: a level risen, more hidden cases "
               "passed, a new family passed at first meeting.")
NOTE_CHARS = 4000  # the most characters of the wake note's own words beside the kernel's facts (wake_note)
CORTEX_NOTE_LABEL = "Cortex note:"  # the line the cortex's own words (wake_note) are shown under, after the kernel's facts
log = logging.getLogger("organism.wake")

LANE_PREAMBLE = (
    "\n\nYOU ARE A LANE. The session that started you gave you one task. Do it with your tools, then call finish: "
    "did is your report to that session. You may start lanes of your own; every lane counts toward the same total."
)
CHAT_PREAMBLE = (
    "\n\nYOU ARE ANSWERING THE OWNER IN CHAT, outside your wake. Answer at once and briefly with reply. "
    "You can look at your body with list_dir and read_file. When the owner asks for work, call queue_work "
    "so your next wake does it, and say so in the reply."
)
REPLIED = FinishReport("replied in chat", "", "")
GUIDE_FILE = "guide.md"  # a cortex text (text/guide.md of the live slot): how to work and grow, after the kernel genome
BYTES_PER_CHAR = 4  # UTF-8 worst case: reading chars * 4 bytes always fills a cap of chars
LANE_JOIN_S = 5.0  # after the toolboxes are closed, lanes only need to notice; slots are freed regardless
GATE_MARGIN_S = 60.0  # beyond the longest run_python, for the sandbox to end the process tree
FINAL_GATE_WAIT_S = 15.0  # after the core ended every sandboxed process, for the ended command's tool call to return
JOURNAL_PATH = "memory/journal.md"
CORE_NOTES = frozenset({QUESTIONS_PATH, "memory/lessons.md", JOURNAL_PATH})  # body files the core itself writes outside a wake
LEFT_OPEN_ROWS = 5  # history rows searched for the wake that left an exam open
VOID_HISTORY_ROWS = 2000  # history rows read at start to find exams graded in wakes the mind never answered
KINDS_CAP = 30
TOP_FOLDERS = tuple(folder for folder in BODY_FOLDERS if "/" not in folder)
NESTED_FOLDERS = tuple(folder for folder in BODY_FOLDERS if "/" in folder)
PREPARE_FAILURES_FILE = "prepare_failures.json"
PREPARE_RESCUE_AFTER = 3  # prepare failing this many times in a row rescues the body
FILES_PATH = f"{ATTEMPT_PATH}/{ATTEMPT_FILES}"
WHY_PATH = f"{ATTEMPT_PATH}/WHY.txt"
LAST_ATTEMPT_FILE = "last_attempt.json"  # in state/: what the core kept of the last reverted wake, for the next note
WAKE_OPEN_FILE = "wake_open.json"  # in state/: the wake that began last; without a history row it was stopped with the runner
RUNNER_STOPPED = "the runner stopped mid-wake"
NAMES_LISTED = 200  # paths WHY.txt lists in each of its lists; the rest are counted


class LiveStatus:
    """What the runner is doing right now, shared with the dashboard and mirrored to state/status.json."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._data: dict[str, object] = {"state": "starting", "started": time.time(), "wake": 0, "urge": "", "tool": ""}

    def update(self, **values: object) -> None:
        with self._lock:
            self._data.update(values, updated=time.time())
            text = json.dumps(self._data)
        try:
            self._path.write_text(text, encoding="utf-8")
        except OSError as error:
            log.warning("could not write %s: %s", self._path, error)

    def snapshot(self) -> dict[str, object]:
        with self._lock:
            return dict(self._data)


@dataclass(frozen=True)
class Dynamics:
    """The organs of DESIGN.md 6b and 6d, one set per runner: the Driver and the dashboard reach them
    through Organism.dynamics()."""

    loops: LoopBook
    drives: DriveBook
    tuning: Tuning

    @classmethod
    def build(cls, paths: Paths, settings: Callable[[], Settings], rng: random.Random | None = None) -> Dynamics:
        return cls(LoopBook(paths, settings, rng), DriveBook(paths, settings), Tuning(paths, settings))


@dataclass(frozen=True)
class WakeMind:
    """tune, ask and answer for every session of one wake (core.tools.MindPort)."""

    dynamics: Dynamics
    wake_number: int

    def tune(self, option: str, value: object, reason: str) -> str:
        return self.dynamics.tuning.apply(option, value, reason, "organism")

    def ask(self, kind: str, question: str, area: str) -> str:
        return self.dynamics.drives.ledger.ask(kind, question, area, "organism", self.wake_number)

    def answer(self, question_id: str, answer: str, evidence: str) -> str:
        return self.dynamics.drives.ledger.answer(question_id, answer, evidence, self.wake_number)


@dataclass
class Organism:
    """Everything a wake needs. settings is replaced every wake when the owner options change."""

    paths: Paths
    settings: Settings
    sandbox: MeteredSandbox
    sandbox_ok: bool
    fence: Fence
    sizes: SizeLedger
    repo: BodyRepo
    referee: Referee
    journal: Journal
    pool: LanePool
    client: ModelClient
    live: LiveStatus
    vitals_log: JsonlLog
    flight: FlightRecorder  # one short line per step of every session of the last few wakes (state/flight.jsonl)
    chat_lock: threading.Lock = field(default_factory=threading.Lock)
    beat: Callable[[], None] = field(default=lambda: None)  # the runner's heartbeat, touched on every tool call
    dynamics_cache: Dynamics | None = field(default=None, repr=False)
    finished: WakeOutcome | None = field(default=None, repr=False)  # the outcome of the wake just finished
    exams_cache: ExamBook | None = field(default=None, repr=False)
    node_load: Callable[[], float | None] = field(default=lambda: None)  # the model node's load now, for self-tuning
    pace_cache: Pace | None = field(default=None, repr=False)  # the runner hands in the one its SpeedMeter feeds
    cortex_worker: StartWorker | None = field(default=None, repr=False)  # Sandbox.start_cortex_worker, from the runner
    active_host: PolicyHost | None = field(default=None, repr=False)  # the open wake's host: the pace asks it per call
    node_watch: NodeWatch | None = field(default=None, repr=False)  # the disruption detector of the current wake (core.node_watch)
    node_starts: set[float] = field(default_factory=set, repr=False)  # the node's process start times seen, across wakes
    tool_texts_cache: tuple[PolicyHost | None, dict[str, str]] | None = field(default=None, repr=False)  # per wake host
    trajectories_cache: TrajectoryRecorder | None = field(default=None, repr=False)

    def pace(self) -> Pace:
        """The node's measured pace (core.speed.Pace) that session times and self-tuning follow; built unmeasured
        on first use when the runner handed none in."""
        if self.pace_cache is None:
            self.pace_cache = Pace(lambda: self.settings.model, host=lambda: self.active_host)
        return self.pace_cache

    def policy_host(self) -> PolicyHost:
        """A new host to the cortex (live slot, then the seed slot): one per wake and one per Driver run, each closed
        by whoever opened it (core.cortex_host.close_host)."""
        return open_policy_host(self.paths, self.cortex_worker)

    def tool_context(self, mind: MindPort | None = None, pores: Pores | None = None) -> ToolContext:
        return ToolContext(self.paths, self.settings, self.sandbox, self.sandbox_ok, self.fence, self.sizes, self.beat, mind,
                           self.repo.invalidate_walk, frozen_measure=lambda: self.repo.good_paths_under("MEASURE"), pores=pores,
                           tool_texts=self.tool_texts())

    def pores(self) -> Pores:
        """The lent tools for one wake (DESIGN.md section 7); the wake closes them when it ends."""
        return Pores(self.paths, self.settings, self.fence, self.sizes, self.repo.invalidate_walk)

    def quiet(self) -> None:
        """End every sandboxed process and confirm it (DESIGN.md 5, quiet first): called before the core lists
        changes, judges, commits, reverts or rescues, and after every judge run."""
        self.sandbox.quiesce(QUIESCE_S)

    def revert(self) -> None:
        """Quiet, then back to last good. A body that cannot be restored in place is rescued (the backstop)."""
        self.quiet()
        try:
            self.repo.revert_to_good()
        except BodyRestoreError as error:
            rescue(self, f"the body could not be restored to last good in place: {error}")

    def dynamics(self) -> Dynamics:
        """Loops, drives and tuning, built on first use and reading the settings in force at each call."""
        if self.dynamics_cache is None:
            self.dynamics_cache = Dynamics.build(self.paths, lambda: self.settings)
        return self.dynamics_cache

    def trajectories(self) -> TrajectoryRecorder:
        if self.trajectories_cache is None:
            self.trajectories_cache = TrajectoryRecorder(self.paths.state / TRAJECTORY_FOLDER)
        return self.trajectories_cache

    def exams(self) -> ExamBook:
        """The World's curriculum and gauges (core.exams), built on first use."""
        if self.exams_cache is None:
            self.exams_cache = ExamBook(self.paths, lambda: self.settings, self.sandbox, self.beat)
        return self.exams_cache

    def watch_node(self) -> NodeWatch:
        """A fresh disruption detector for the wake that begins now, its grace following the measured pace and its
        suspicions settled by the core's own probe of the node (NODE_UP for a client that cannot probe)."""
        probe = getattr(self.client, "probe", None)
        self.node_watch = NodeWatch(self.pace().silence_grace_s, probe if callable(probe) else lambda seen: NODE_UP,
                                    seen=self.node_starts)
        return self.node_watch

    def tool_texts(self) -> dict[str, str]:
        """Each own tool's description from the cortex (text/tools/<tool>.md, P-41), read once per wake host and
        reused by every session of that wake; with no wake open they are the kernel's seed copies."""
        host = self.active_host
        if self.tool_texts_cache is None or self.tool_texts_cache[0] is not host:
            cap = self.settings.wake.cortex_text_chars
            texts = {name: cortex_text(host, self.paths, f"tools/{name}.md", cap) for name in SCHEMAS}
            self.tool_texts_cache = (host, texts)
        return self.tool_texts_cache[1]

    def _this_computer(self) -> str:
        """The owner's own notes about this one machine (its name, a mailbox), from state/genome_local.md: a law
        like the rest, but never part of core, so core names no machine. Empty when the owner wrote none; cut to the
        owner's local_notes_chars. A file that cannot be read, or is not UTF-8, is logged and left out: the wake runs."""
        notes = self.paths.genome_local
        try:
            text = notes.read_text(encoding="utf-8").strip() if notes.is_file() else ""
        except (OSError, UnicodeDecodeError) as error:
            log.error("the owner's notes in %s were left out of this wake (%s): save that file as UTF-8 text so "
                      "the organism reads it under THIS COMPUTER", notes, error)
            return ""
        return f"\n\nTHIS COMPUTER\n{_capped(text, self.settings.wake.local_notes_chars)}" if text else ""

    def genome(self, role_line: str = "") -> str:
        """The kernel genome (laws, walls, judging, owner limits) and role_line, then KERNEL_LINE, then the cortex's
        guide (text/guide.md, P-41): cortex text always comes after the line, so it never reads as a law. Only known
        placeholders are filled, by plain replace: the cortex's text may hold any braces."""
        kernel = self.paths.genome.read_text(encoding="utf-8").rstrip() + self._this_computer()
        guide = cortex_text(self.active_host, self.paths, GUIDE_FILE, self.settings.wake.cortex_text_chars)
        text = f"{kernel}{role_line}\n\n{KERNEL_LINE}\n\n{guide}"
        return text.replace("{max_lanes}", str(self.settings.lanes.max_lanes)).replace(
            "{watch_wakes}", str(self.settings.selfapply.watch_wakes))


def _capped(text: str, limit: int, tail: bool = False) -> str:
    if len(text) <= limit:
        return text
    return f"[earlier part cut]\n{text[-limit:]}" if tail else f"{text[:limit]}\n[cut at {limit} characters]"


def _read_body(org: Organism, path: Path, chars: int, tail: bool = False) -> str:
    """A body file for the prompt, through the core's one confined reader, capped to chars. Read from its end (tail),
    a marker says what was cut and how to read it (core.body_view.tail_view)."""
    if tail:
        return tail_view(org.paths.body, path, chars, BYTES_PER_CHAR)
    return _capped(read_body_text(org.paths.body, path, chars * BYTES_PER_CHAR), chars)


# ---------------------------------------------------------------- vitals and context

def compute_vitals(org: Organism, health: HealthResult, healed: bool) -> Vitals:
    score = org.referee.stored_score() or Score()
    sizes = org.sizes.remeasure(org.settings.budgets.walk_seconds)
    records = org.journal.history.tail(org.settings.caps.history_rows)
    peak = float(records[-1].get("peak_job_mb", 0.0)) if records else 0.0
    ram = org.settings.ram
    return Vitals(
        health_ok=health.ok, health_detail=health.output, failing_checks=score.failing(),
        score_passing=score.passing, score_total=score.total, size_bytes=sizes,
        size_percent=size_percents(sizes, budget_limits(org.settings.budgets)),
        unread_seeds=unread_seeds(org.paths.body, org.paths.seeds_read),
        unread_owner=len(unread_inbox(org.paths.body, org.paths.inbox_seen)),
        journal_empty=org.journal.is_empty(), healed=healed,
        history=summarize_history(records, org.settings.urges.pain_window, org.settings.steer.reward),
        ram=Ram(core_working_set_mb(), peak, ram.core_limit_mb, ram.job_limit_mb),
        world_level=org.exams().level_total(), world_pass_rate=org.exams().pass_rate(), size_walk_cut=org.sizes.walk_cut(),
        loose_files=org.sizes.loose_files(), exam_pending=org.exams().pending() is not None,
    )


def _owner_messages(org: Organism, messages: list[Path]) -> str:
    limit = org.settings.wake.inbox_chars
    parts = [f"### inbox/{path.name}\n{_read_body(org, path, limit)}" for path in messages]
    return _capped("\n\n".join(parts), limit) if parts else "(none)"


def _listing_entry(entry: os.DirEntry[str]) -> str:
    if entry.is_symlink() or entry.is_junction():
        return f"{entry.name} (link, not followed)"
    if not entry.is_dir(follow_symlinks=False):
        return entry.name
    try:
        with os.scandir(entry.path) as inner:
            count = sum(1 for _ in inner)
    except OSError:
        return f"{entry.name}/ (unreadable)"
    return f"{entry.name}/ ({count} entries)"


def _body_listing(org: Organism) -> str:
    """One level of the body. Links and junctions are named, never followed."""
    with os.scandir(org.paths.body) as scan:
        entries = sorted(scan, key=lambda entry: entry.name.lower())[: org.settings.wake.listing_entries]
    return "\n".join(_listing_entry(entry) for entry in entries)


def reach_text(org: Organism, pores: Pores | None = None) -> str:
    """What the organism's own code can reach in the current membrane mode, the owner switches, and the tools
    the core lends it this wake (its legs, see YOUR LEGS in the genome)."""
    permissions = read_permissions(org.paths.permissions)
    switches = ", ".join(f"{name}={value}" for name, value in permissions.items())
    lent = pores.reach_text() if pores is not None else "(none outside a wake)"
    return (
        f"Membrane {permissions['membrane']}: code you run with run_python has {MEMBRANE_REACH[permissions['membrane']]}\n"
        "Your scripts can import Python modules that sit next to them in your body.\n"
        f"Owner switches: {switches}.\nTools the core lends you this wake (your legs: use them, do not rebuild them first):\n{lent}"
    )


def driver_direction(paths: Paths) -> str:
    """The Driver's current directive (core.driver, DESIGN.md 6c), or "" while there is none."""
    try:
        from core.driver import current_directive
    except ImportError:
        return ""
    try:
        return str(current_directive(paths) or "").strip()
    except Exception:  # the Driver's state must never stop a wake
        log.exception("the Driver's directive could not be read; this wake runs without it")
        return ""


def _loop_section(org: Organism, choice: LoopChoice) -> str:
    rows = {str(row["name"]): row for row in org.dynamics().loops.status()}
    row = rows.get(choice.name)
    record = f"Recent yield {row['recent_yield']} over {row['runs']} runs." if row else "Not a loop: a one-off wake."
    play = "\nThis is a play wake: a neutral result costs nothing." if choice.name == PLAY else ""
    return f"## This wake's loop: {choice.name}\n{choice.instruction}{play}\nIt feeds: {choice.feeds or 'nothing'}. {record}"


def _loops_table(org: Organism) -> str:
    loops = org.dynamics().loops
    lines = [f"- {row['name']}: {row['state']}, {float(row['share']):.0%} of recent loop wakes, yield {row['recent_yield']}, "  # type: ignore[arg-type]
             f"feeds {row['feeds'] or 'nothing'}, made by {row['made_by']}, {row['runs']} runs" for row in loops.status()]
    lines.append(f"Gain per lane (information only, the lanes are yours to use): {loops.lane_report()}")
    return "## Your loops (write your own in self/loops/<name>.json)\n" + "\n".join(lines)


def _dynamics_sections(org: Organism, plan: WakePlan | None, wake_number: int) -> list[str]:
    """Loop, drives, loops table, notices and open questions (DESIGN.md 6b and 6d)."""
    dynamics = org.dynamics()
    sections = [_loop_section(org, plan.choice)] if plan is not None and plan.choice is not None else []
    sections += [f"## Your drives (strongest first)\n{dynamics.drives.drives_text(wake_number)}", _loops_table(org)]
    notices = [*dynamics.loops.take_notices(), *dynamics.drives.problems()]
    if notices:
        sections.append("## Notices\n" + "\n".join(f"- {notice}" for notice in notices))
    shown = org.settings.drives.questions_shown
    sections.append(f"## Open questions (where you learn fastest first)\n{dynamics.drives.questions_text(shown)}")
    sections.append(f"## Your prediction\nEnd with finish and {PREDICTION_HELP}. A miss becomes a why question.")
    return sections


def build_context(org: Organism, urge: Urge, vitals: Vitals, note: str, inbox: list[Path], *, plan: WakePlan | None = None,
                  exam: str = "", pores: Pores | None = None) -> str:
    """The one user message every wake starts from (DESIGN.md section 4, step 2, with 6b, 6c, 6d and 9)."""
    wake, body = org.settings.wake, org.paths.body
    direction = driver_direction(org.paths)
    sections = [f"## Direction from the Driver\n{direction}"] if direction else []
    sections.append(f"# Wake now\n\nUrge: {urge.name}. Why: {urge.why}.")
    if exam:
        sections.append(f"## Your exam\n{exam}")
    if note:
        sections.append(f"## What broke\n{_capped(note, 4000, tail=True)}")
    gauge = gauge_note(org.paths, org.settings)
    if gauge:
        sections.append(f"## {GAUGE_SECTION}\n{gauge}")
    if urge.name == "EXPLORE":
        kinds = ", ".join(vitals.history.recent_kinds) or "none recorded"
        sections.append(f"## Explore\nRecent wakes changed: {kinds}. Try a different kind of change this time.")
    sections += _dynamics_sections(org, plan, vitals.history.wakes + 1)
    sections += [
        f"## Vitals\n{vitals.text()}",
        f"## What you can reach\n{reach_text(org, pores)}",
        f"## OBJECTIVE.md\n{_read_body(org, body / 'OBJECTIVE.md', wake.objective_chars)}",
        f"## Unread owner messages\n{_owner_messages(org, inbox)}",
        f"## self/NEXT.md\n{_read_body(org, body / 'self' / 'NEXT.md', wake.next_chars) or '(none)'}",
        "## Recent journal\n" + ("\n\n".join(org.journal.last_entries(wake.journal_entries)) or "(empty: you were just born)"),
        f"## memory/lessons.md\n{_read_body(org, body / 'memory' / 'lessons.md', wake.lessons_chars, tail=True) or '(none)'}",
        "## Failing checks\n" + (", ".join(vitals.failing_checks) or "(none)"),
        f"## Your body\n{_body_listing(org)}",
    ]
    return "\n\n".join(sections)


# ---------------------------------------------------------------- sessions

def _session_limits(org: Organism, max_steps: int, timeout_s: float, compact_tokens: int) -> SessionLimits:
    """Limits with what the context window must keep free: one full reply, and room for the largest tool result
    (a read_file slice, or both capped run_python streams)."""
    settings = org.settings
    largest_result = max(settings.tools.read_cap_chars, 2 * settings.tools.output_cap_chars)
    return SessionLimits(max_steps, timeout_s, compact_tokens, settings.wake.compact_keep_messages,
                         reply_tokens=settings.model.max_tokens, min_headroom=largest_result // CHARS_PER_TOKEN)


def wake_time_s(org: Organism) -> float:
    """The main session's time: wake_timeout_s, or CALLS_PER_WAKE call budgets of the node's measured pace when that
    is longer, whatever value is stored. The referee's time for a wake follows it too."""
    return org.pace().wake_time_s(org.settings.wake.wake_timeout_s)


def main_limits(org: Organism) -> SessionLimits:
    wake = org.settings.wake
    return _session_limits(org, wake.max_steps, wake_time_s(org), wake.main_compact_tokens)


def lane_limits(org: Organism) -> SessionLimits:
    """A lane's time is lane_timeout_s, or two call budgets of the node's measured pace when that is longer."""
    lanes = org.settings.lanes
    return _session_limits(org, lanes.lane_max_steps, org.pace().session_time_s(lanes.lane_timeout_s), lanes.lane_compact_tokens)


def chat_limits(org: Organism) -> SessionLimits:
    """A chat answer's time is chat.timeout_s, or max_steps typical calls when that is measured and longer."""
    chat = org.settings.chat
    return _session_limits(org, chat.max_steps, org.pace().chat_time_s(chat.timeout_s, chat.max_steps),
                           org.settings.lanes.lane_compact_tokens)


@dataclass
class LaneTally:
    """How the lanes of one wake ended, for its history row: self-tuning moves the lane budgets from these."""

    timed_out: int = 0
    step_limit: int = 0
    steps_max: int = 0
    seconds_max: float = 0.0
    finished_steps_max: int = 0
    finished_seconds_max: float = 0.0
    lock: threading.Lock = field(default_factory=threading.Lock, repr=False, compare=False)

    def add(self, outcome: SessionOutcome, seconds: float) -> None:
        """Count one lane. Only a lane that ended on its own (not cut by a limit) is a sample of how long lanes need."""
        cut = outcome.end_reason in ("timeout", "max_steps")
        with self.lock:
            self.timed_out += outcome.end_reason == "timeout"
            self.step_limit += outcome.end_reason == "max_steps"
            self.steps_max = max(self.steps_max, outcome.steps)
            self.seconds_max = max(self.seconds_max, round(seconds, 1))
            if not cut:
                self.finished_steps_max = max(self.finished_steps_max, outcome.steps)
                self.finished_seconds_max = max(self.finished_seconds_max, round(seconds, 1))

    def write_into(self, record: WakeRecord) -> None:
        with self.lock:
            record.lanes_timed_out, record.lanes_step_limit = self.timed_out, self.step_limit
            record.lane_steps_max, record.lane_seconds_max = self.steps_max, self.seconds_max
            record.lane_steps_finished_max, record.lane_seconds_finished_max = self.finished_steps_max, self.finished_seconds_max


class CountedLane(Session):
    """A lane session that adds how it ended to its wake's LaneTally (set by WakeLanes.session)."""

    tally: LaneTally | None = None

    def run(self) -> SessionOutcome:
        started = time.monotonic()
        outcome = super().run()
        if self.tally is not None:
            self.tally.add(outcome, time.monotonic() - started)
        return outcome


@dataclass(frozen=True)
class WakeLanes:
    """What every lane of one wake shares, at any depth: the gate (cancel event), the family (count) and the tally
    of how the lanes ended."""

    org: Organism
    start: WakeStart
    gate: WakeGate
    family: LaneFamily
    tally: LaneTally = field(default_factory=LaneTally)

    def runner(self) -> LaneRunner:
        """spawn_lane and wait_lanes for one session; the lanes it starts report back to that session."""
        return LaneRunner(self.org.pool, self.session, LANE_JOIN_S, self.org.settings.caps.lane_reports, family=self.family)

    def tool_called(self, name: str) -> None:
        self.org.beat()

    def wake_seconds_left(self) -> float:
        return self.family.deadline - time.monotonic()

    def session(self, slot: LaneSlot) -> Session:
        org = self.org
        task = f"Role: {slot.role}\nThe main wake's urge: {self.start.urge.name}\n\nTask:\n{slot.task}"
        limits = lane_limits(org)
        progress = SessionProgress(limits.max_steps)
        messages = session_messages(org.genome(LANE_PREAMBLE), task)
        toolbox = Toolbox(org.tool_context(self.start.mind, self.start.pores), "lane", lanes=self.runner(), on_call=self.tool_called,
                          gate=self.gate, seconds_left=lambda: min(progress.seconds_left(), self.wake_seconds_left()))
        lane = CountedLane(org.client, toolbox, messages, limits, energy=self.start.energy, slot=slot, cancel=self.gate.cancel,
                           progress=progress, recorder=org.flight.session(slot.lane_id), watch=org.node_watch, host=self.start.host,
                           transcript=org.trajectories().session(slot.lane_id))
        lane.tally = self.tally
        return lane


@dataclass(frozen=True)
class WakeWork:
    outcome: SessionOutcome
    lanes: int  # how many lanes the wake started
    lanes_peak: int  # the most sessions that ran at once (LanePool.take_peak, the one measure of it)
    finish_refusals: int = 0  # times the finish gate refused the main session's finish
    lane_tally: LaneTally | None = None  # how the lanes ended


def _main_tool_called(org: Organism, lanes: WakeLanes, name: str) -> None:
    org.live.update(tool=name)
    lanes.tool_called(name)


def _run_main(org: Organism, start: WakeStart, context: str) -> WakeWork:
    slot = org.pool.try_acquire("main", start.urge.name)
    if slot is None:
        raise SeedError(f"no free lane for the main wake ({org.pool.in_use()} still running). It retries next cycle.")
    wake = org.settings.wake
    gate = WakeGate()
    if org.node_watch is not None:
        org.node_watch.bind(gate.cancel)  # a disrupted node ends every session and lane of the wake at once
    family = LaneFamily(org.pool, gate.cancel, time.monotonic() + wake_time_s(org))
    wake_lanes = WakeLanes(org, start, gate, family)
    lane_runner = wake_lanes.runner()
    progress = SessionProgress(wake.max_steps)
    finish_gate = FinishGate(org.referee, start.before, wake.finish_refusals_max, progress, org.paths.state,
                             running_lanes=family.running, cancel=gate.cancel)
    toolbox = Toolbox(org.tool_context(start.mind, start.pores), "main", lanes=lane_runner,
                      on_call=lambda name: _main_tool_called(org, wake_lanes, name), gate=gate, finish_check=finish_gate,
                      seconds_left=lambda: min(progress.seconds_left(), wake_lanes.wake_seconds_left()))
    limits = main_limits(org)
    try:
        outcome = Session(
            org.client, toolbox, session_messages(org.genome(), context), limits, energy=start.energy, slot=slot, cancel=gate.cancel,
            progress=progress, recorder=org.flight.session(MAIN_SESSION), watch=org.node_watch, host=start.host,
            transcript=org.trajectories().session(MAIN_SESSION),
        ).run()
    finally:
        org.pool.release(slot)
        lanes = _end_lanes(org, gate, lane_runner)
    return WakeWork(outcome, lanes, max(1, org.pool.take_peak()), finish_gate.refusals, wake_lanes.tally)


def _end_running_commands(org: Organism, gate: WakeGate) -> bool:
    """End the commands still running after the wake ended; True once no tool call of the wake runs any more."""
    log.warning("a command of this wake still runs after the wake ended; the core ends every sandboxed process")
    try:
        org.quiet()
    except SandboxError as error:
        log.error("the sandboxed processes could not all be ended: %s", error)
    return gate.close(FINAL_GATE_WAIT_S)


def _end_lanes(org: Organism, gate: WakeGate, lane_runner: LaneRunner) -> int:
    """Close every toolbox of the wake, wait for tool calls still running, free every lane slot.

    The wait is run_timeout_max_s plus the margin. A run_python call may ask for more (what its session still
    has), so a command still running after that is ended with every sandboxed process (quiet), then a short final
    wait lets its tool call return. After this nothing the wake started can change the body: lanes still in a model
    call find their tools closed. Returns how many lanes ran.
    """
    quiet = gate.close(org.settings.tools.run_timeout_max_s + GATE_MARGIN_S) or _end_running_commands(org, gate)
    lanes = lane_runner.join_all()
    if not quiet:
        raise SeedError(
            "a tool call of this wake was still running long after its time limit, so the wake cannot be judged "
            "and its changes are undone. If this repeats, check the sandbox (logs/organism.log)."
        )
    return lanes


# ---------------------------------------------------------------- judgement and settling

@dataclass(frozen=True)
class Judgement:
    verdict: Verdict
    after: Score
    kinds: list[str]
    judged_tree: str | None  # content identity (git tree id) of the body the referee judged; None when unchanged
    change_kinds: tuple[str, ...] = ()  # one or two path levels of every change, for sameness and digestion


def change_kinds(changed: list[str]) -> tuple[str, ...]:
    """The kinds of change a wake made: each path cut to its first two levels (self/loops, memory/lessons.md)."""
    return tuple(sorted({"/".join(path.split("/")[:2]) for path in changed}))[:KINDS_CAP]


def _judging_problems(org: Organism, judged_tree: str) -> list[str]:
    """After health and the checks ran the body's own code: nothing protected changed, and the body is still
    exactly, by content, what was judged. Both run read-only; this is the second line."""
    org.quiet()
    problems = org.referee.tampering(org.repo.changed_paths())
    written = org.repo.tree_changes(judged_tree, org.repo.capture_tree())
    if written:
        problems.append(
            f"the body changed while the referee judged it ({', '.join(written[:10])}): self/health.py or a MEASURE "
            "check wrote into it. They run read-only; have them write only under tmp/"
        )
    return problems


def _judge_changes(org: Organism, before: Score, world_gained: float | None) -> Judgement:
    """Judge what the wake changed; world_gained is the World's gain under "world", None under "checks"."""
    org.quiet()
    changed = org.repo.changed_paths()
    if not changed:
        return Judgement(judge(before, before, [], HealthResult(True, ""), False), before, [], None)
    judged_tree = org.repo.capture_tree()
    org.beat()
    problems = org.referee.tampering(changed)
    with org.referee.scoring_pass():  # health and every check share one wake time (core.referee)
        health = org.referee.health() if not problems else HealthResult(True, "")
        after = org.referee.score() if not problems and health.ok else before
    if not problems:
        problems = _judging_problems(org, judged_tree)
    kinds = sorted({path.split("/", 1)[0] for path in changed})
    return Judgement(judge(before, after, problems, health, True, world_gain=world_gained), after, kinds, judged_tree, change_kinds(changed))


def _late_changes(org: Organism, expected_tree: str, current_tree: str) -> list[str]:
    """Body paths whose content differs from expected_tree (the journal is the core's own)."""
    return [path for path in org.repo.tree_changes(expected_tree, current_tree) if path != JOURNAL_PATH]


def _discard_check_writes(org: Organism) -> None:
    """Health or checks run before the wake wrote into the body: back to last good, so the wake starts clean."""
    org.quiet()
    written = org.repo.changed_paths()
    if written:
        log.warning("discarding %d file(s) written by health or checks before the wake: %s", len(written), ", ".join(written[:10]))
        org.revert()


def _commit(org: Organism, message: str, expected_tree: str) -> None:
    """Re-check the body by content right before committing: anything not judged undoes the wake instead.

    The pending marker names the tree about to be committed, so a runner that dies between the commit and
    mark_good is finished by the next prepare (finish_interrupted_settle).
    """
    org.quiet()
    tree = org.repo.capture_tree()
    late = _late_changes(org, expected_tree, tree)
    if late:
        org.revert()
        raise SeedError(
            f"body files changed while the wake was settling ({', '.join(late[:10])}), so the wake was undone. "
            "If this repeats, a lane or a sandboxed process is outliving its wake."
        )
    org.paths.settle_pending.write_text(json.dumps({"commit": message, "tree": tree}), encoding="utf-8")
    org.repo.commit_all(message)
    org.beat()
    org.repo.mark_good()


def _pending_tree(org: Organism) -> str | None:
    try:
        tree = json.loads(org.paths.settle_pending.read_text(encoding="utf-8")).get("tree")
    except (OSError, ValueError, AttributeError):
        return None
    return tree if isinstance(tree, str) and tree else None


def finish_interrupted_settle(org: Organism) -> None:
    """A settle that stopped after it wrote its pending marker: bring last good, registry and score in line.

    Run by prepare after leftovers were reverted. When the body is exactly the tree the marker names, the
    commit happened and only mark_good was missed, so it runs now. Otherwise, a marker without a readable tree
    included, the body goes back to last good. Either way every check present is then registered and the body
    re-scored.
    """
    if not org.paths.settle_pending.exists():
        return
    log.warning("the last wake stopped while settling: finishing it against the last good body")
    org.quiet()
    tree = _pending_tree(org)
    if tree is not None and org.repo.capture_tree() == tree:
        org.repo.mark_good()
    else:
        org.revert()
    org.referee.register_checks()
    org.referee.store_score(org.referee.score())
    org.quiet()
    org.paths.settle_pending.unlink(missing_ok=True)


def _late_verdict(org: Organism, verdict: Verdict, judged_tree: str | None) -> Verdict:
    """A kept wake whose body changed by content after it was judged is reverted."""
    if not verdict.kept or judged_tree is None:
        return verdict
    org.quiet()
    late = _late_changes(org, judged_tree, org.repo.capture_tree())
    if not late:
        return verdict
    return Verdict("REVERTED", "", f"files changed after the referee judged them ({', '.join(late[:10])}); the wake was undone")


def _listed(lines: list[str]) -> str:
    more = [f"and {len(lines) - NAMES_LISTED} more"] if len(lines) > NAMES_LISTED else []
    return "\n".join([*lines[:NAMES_LISTED], *more]) or "(none)"


def _not_saved_lines(saved: SavedAttempt) -> str:
    lines = _listed([f"{path}: not saved, {why}" for path, why in saved.not_saved])
    if not saved.over_limit:
        return lines
    bulk = f"and {saved.over_limit} more files over the limit of {saved.file_limit} files looked at, not even opened"
    return bulk if not saved.not_saved else f"{lines}\n{bulk}"


def why_text(wake: int, verdict: Verdict, saved: SavedAttempt) -> str:
    """WHY.txt: the core's account of a reverted wake, written beside the files folder holding what it saved."""
    output = verdict.detail or "(no check output: the reason above says what happened)"
    return (
        f"Wake {wake} was REVERTED: the core put your body back to its last good state.\n"
        f"Reason: {verdict.reason}\n\n"
        f"What the failing checks printed (the end of each):\n{output}\n\n"
        f"Saved in {FILES_PATH}/ at the paths they had in your body ({len(saved.saved)} files, {saved.total_bytes} bytes):\n"
        f"{_listed(saved.saved)}\n\n"
        f"Not saved ({len(saved.not_saved) + saved.over_limit}):\n{_not_saved_lines(saved)}\n\n"
        "Fix the cause first, then copy back what was good. This folder stays for your next wake only: it is emptied "
        "at the start of the wake after that, and the next reverted wake replaces it.\n"
    )


def _record_attempt(org: Organism, record: dict[str, object]) -> bool:
    """Write state/last_attempt.json; False (logged) when it cannot be written."""
    try:
        write_state(org.paths.state / LAST_ATTEMPT_FILE, record)
    except OSError as error:
        log.error("could not write state/%s (%s): the next wake is told only the verdict's reason", LAST_ATTEMPT_FILE, error)
        return False
    return True


def _keep_attempt(org: Organism, wake: int, verdict: Verdict) -> None:
    """Before a REVERTED wake is undone (DESIGN.md 5): with every sandboxed process ended, save the files it changed
    into tmp/last_attempt/files with a WHY.txt beside that folder, and record for the next wake's note what was kept
    or why nothing was. A failure here is logged and never stops the revert."""
    org.quiet()
    try:
        saved = org.repo.save_attempt(org.repo.changed_paths(), org.settings.storage.last_attempt_bytes)
        why = why_text(wake, verdict, saved).encode("utf-8")
        write_inside(org.paths.body, None, org.paths.body / WHY_PATH, why, append=False)
        kept: dict[str, object] = {"saved": len(saved.saved), "not_saved": len(saved.not_saved) + saved.over_limit}
    except Exception as error:  # the revert and the wake go on whatever saving does
        log.exception("wake %d: the rejected work could not be saved; the revert goes on", wake)
        kept = {"problem": f"{type(error).__name__}: {error}"[:500]}
    _record_attempt(org, {"wake": wake, "detail": verdict.detail} | kept)


def settle(org: Organism, record: WakeRecord, verdict: Verdict, after: Score, judged_tree: str | None = None) -> WakeRecord:
    """Keep or revert, journal, commit; only then advance the check registry and the stored score.

    judged_tree is the content the referee judged: a kept wake whose body differs from it is reverted. A REVERTED
    wake's work is saved into tmp/last_attempt first (_keep_attempt).
    """
    org.beat()
    verdict = _late_verdict(org, verdict, judged_tree)
    if verdict.outcome == "REVERTED":
        _keep_attempt(org, record.wake, verdict)
    if not verdict.kept:
        org.referee.forget_timings()
        org.revert()
    record.verdict, record.label, record.reason = verdict.outcome, verdict.label, verdict.reason
    record.score_after = (after if verdict.kept else org.referee.stored_score() or Score()).text()
    record.peak_job_mb, record.core_mb = org.sandbox.take_peak(), core_working_set_mb()
    org.journal.write(record)
    org.repo.invalidate_walk()
    org.beat()
    expected = judged_tree if verdict.kept and judged_tree is not None else org.repo.good_tree()
    _commit(org, f"wake {record.wake} {record.urge}: {verdict.outcome} {verdict.label}".strip(), expected)
    if verdict.kept:
        org.referee.register_checks()
        org.referee.store_score(after)
    org.paths.settle_pending.unlink(missing_ok=True)
    org.repo.prune_history(org.settings.storage.snapshot_keep)
    return record


# ---------------------------------------------------------------- the backstop

def rescue(org: Organism, why: str) -> dict[str, object]:
    """Quiet, move the whole body into state/graveyard and rebuild it from last good (BodyRepo.rescue_body);
    journal it, keep the record for the rescue alarm, and raise that alarm naming what was left behind."""
    org.quiet()
    log.error("rescuing the body: %s", why)
    result = org.repo.rescue_body()
    left = ", ".join(f"{item['name']} ({item['reason']})" for item in result["left_behind"]) or "nothing"  # type: ignore[union-attr]
    measured = f"the body was rescued ({why[:300]}); the old one is in {result['graveyard']}; left behind: {left}"
    write_state(org.paths.state / RESCUE_FILE, {"time": time.time(), "measured": measured} | result)
    update_alarm(org.paths, RESCUED, measured)
    org.journal.note(f"The core rescued your body: {why[:500]}. You go on from your last good body. Left behind: {left}.")
    org.repo.invalidate_walk()
    org.repo.commit_all("the core rescued the body")
    org.repo.mark_good()
    return result


@dataclass(frozen=True)
class WakePlan:
    """What this wake is for: a reflex urge (choice None) or the loop the loop book chose."""

    urge: Urge
    choice: LoopChoice | None

    @property
    def loop(self) -> str:
        return self.choice.name if self.choice is not None and self.choice.name != PRUNE else ""


def plan_wake(org: Organism, vitals: Vitals) -> WakePlan:
    """Reflexes first (DESIGN.md 6b); otherwise the loop chosen by yield and the drives (6d)."""
    reflex = select_reflex(vitals, org.settings.urges)
    if reflex is not None:
        return WakePlan(reflex, None)
    dynamics, urges = org.dynamics(), org.settings.urges
    signals = loop_signals(vitals, urges, org.settings.world.enabled)
    unfed = dynamics.drives.unfed(owner_waiting=bool(vitals.unread_owner))
    choice = dynamics.loops.choose(dynamics.drives.levels(), is_stagnant(vitals, urges), signals, host=org.active_host, unfed=unfed)
    return WakePlan(Urge(choice.name.upper(), choice.reason), choice)


@dataclass(frozen=True)
class WakeStart:
    """What is fixed when a wake begins."""

    number: int
    plan: WakePlan
    before: Score
    energy: EnergyMeter
    started: float
    vitals: Vitals
    mind: WakeMind
    intake_marks: frozenset[str]
    exam: str = ""  # the exam this wake opened, as its context shows it; "" when it is not an exam wake
    left_open: str = ""  # what grading an exam an interrupted wake left open found
    pores: Pores | None = None  # the lent tools of this wake, closed when it ends
    host: PolicyHost | None = None  # this wake's way to the cortex, closed when it ends

    @property
    def urge(self) -> Urge:
        return self.plan.urge

    def record(self, graded: str = "") -> WakeRecord:
        reading = self.energy.reading()
        return WakeRecord(
            time=time.strftime("%Y-%m-%d %H:%M:%S"), wake=self.number, urge=self.urge.name, why=self.urge.why,
            score_before=self.before.text(), model_calls=reading.model_calls, tokens_out=reading.tokens_out,
            lane_seconds=reading.lane_seconds, unanswered_s=reading.unanswered_s, tool_s=reading.tool_s,
            wall_s=round(time.monotonic() - self.started, 1), loop=self.plan.loop,
            exam="; ".join(line for line in (self.left_open, graded) if line),
            cortex_faults=len(self.host.faults()) if self.host is not None else 0,
        )


def failed_wake(org: Organism, start: WakeStart, error: BaseException, graded: str = "",
                world: tuple[FamilyGain, ...] = ()) -> WakeRecord:
    """A wake that raised: undo its partial changes and record FAILED so the next wake knows. graded is what
    grading its exam found and world what it moved; exam results never change a verdict."""
    record = start.record(graded)
    record.end_reason, record.world_gain = "error", world_gain(world)
    reason = f"the wake stopped on an error and its changes were undone: {type(error).__name__}: {error}"
    return settle(org, record, Verdict("FAILED", "", reason[:1500]), start.before)


def _void(org: Organism, record: WakeRecord, why: str) -> WakeRecord:
    """Settle a voided wake: never judged or scored, the body set back to how it was when the wake began (last good,
    which prepare made it), and its history row and journal entry saying why. It is no evidence of anything."""
    log.warning("wake %d is voided: %s", record.wake, why)
    record.end_reason = why
    reason = (f"{why}, so the wake was voided: nothing it did was judged or kept, and the body was set back to how it "
              "was when the wake began")
    return settle(org, record, Verdict(VOIDED, "", reason), org.referee.stored_score() or Score())


def void_wake(org: Organism, start: WakeStart, why: str) -> WakeRecord:
    """A wake the model node disrupted (core.node_watch): its exam held for the next wake, then voided. The runner
    waits for the node before the next wake (Runner._node_ready), dropping the carried doubling after a restart."""
    return _void(org, start.record(_hold_voided_exam(org, start.number)), why)


def _hold_voided_exam(org: Organism, wake: int) -> str:
    """With every sandboxed process ended, hold the voided wake's exam and set its folder back to how the core
    issued it (ExamBook.hold_voided)."""
    org.quiet()
    return org.exams().hold_voided(wake)


def _disruption(org: Organism) -> str:
    """What disrupted the model node in the current wake, "" while nothing did. A probe of the node still running
    is waited for first (the heartbeat kept fresh), so its finding decides."""
    if org.node_watch is None:
        return ""
    org.node_watch.wait_for_probe(org.beat)
    return org.node_watch.disruption


def _mark_open(org: Organism, start: WakeStart) -> None:
    """Remember the wake that begins now, so a runner stopped in it voids it at its next start."""
    write_state(org.paths.state / WAKE_OPEN_FILE, {"wake": start.number, "urge": start.urge.name, "why": start.urge.why})


def void_interrupted_wake(org: Organism) -> int | None:
    """At start: a wake that began and has no history row was stopped with the runner (a machine restart, a killed
    process). It is never resumed: its exam is held, the body goes back to how it was when it began and it is
    recorded VOIDED. Returns the wake voided, or None when the last wake that began was recorded."""
    opened = read_state(org.paths.state / WAKE_OPEN_FILE)
    wake = opened.get("wake")
    last = org.journal.history.tail(1)
    if not isinstance(wake, int) or isinstance(wake, bool) or (last and int(last[0].get("wake", 0)) >= wake):  # type: ignore[call-overload]
        return None
    record = WakeRecord(time=time.strftime("%Y-%m-%d %H:%M:%S"), wake=wake, urge=str(opened.get("urge") or "?"),
                        why=str(opened.get("why") or ""), score_before=(org.referee.stored_score() or Score()).text(),
                        exam=_hold_voided_exam(org, wake))
    _void(org, record, RUNNER_STOPPED)
    return wake


def _finished_record(start: WakeStart, work: WakeWork, kinds: list[str], graded: str) -> WakeRecord:
    record = start.record(graded)
    finished = work.outcome.finish
    if finished:
        record.did, record.expect, record.next, record.prediction = finished.did, finished.expect, finished.next, finished.prediction
    record.steps, record.end_reason, record.compactions = work.outcome.steps, work.outcome.end_reason, work.outcome.compactions
    record.ended = work.outcome.ending()
    record.lanes, record.kinds, record.finish_refusals = work.lanes, kinds, work.finish_refusals
    if work.lane_tally is not None:
        work.lane_tally.write_into(record)
    return record


# ---------------------------------------------------------------- the wake

def sync_objective(org: Organism) -> None:
    """The owner's canonical OBJECTIVE.md in state/ wins over the body copy, committed as last good.

    The body copy is read and written only through the confined reader and writer.
    """
    canonical, body_copy = org.paths.objective_canonical, org.paths.body / "OBJECTIVE.md"
    if not canonical.is_file():
        canonical.write_bytes(read_body_bytes(org.paths.body, body_copy) or b"")
        return
    wanted = canonical.read_bytes()
    if read_body_bytes(org.paths.body, body_copy) == wanted:
        return
    write_inside(org.paths.body, None, body_copy, wanted, append=False)
    org.repo.commit_all("owner objective")
    org.repo.mark_good()


def _receive_attempt(org: Organism, number: int) -> bool:
    """Whether wake number receives the saved work of the wake just reverted: state/last_attempt.json names the last
    journaled wake, which was REVERTED, records no problem and was not handed to a wake yet. It is marked handed to
    this wake now, before the model runs, so a wake that dies before its journal record still uses it up."""
    last = org.journal.history.tail(1)
    if not last or last[0].get("verdict") != "REVERTED":
        return False
    record = read_state(org.paths.state / LAST_ATTEMPT_FILE)
    if record.get("wake") != last[0].get("wake") or record.get("problem") or "handed_to" in record:
        return False
    return _record_attempt(org, record | {"handed_to": number})


def _empty_tmp(org: Organism, keep_attempt: bool) -> None:
    """tmp/ is scratch space: emptied through its opened handle, so a link put there is removed as a link, with a
    beat counted for every entry. With keep_attempt the saved work (tmp/last_attempt, a plain folder) stays."""
    keep = frozenset({ATTEMPT_FOLDER[1]}) if keep_attempt else frozenset()
    try:
        with winproc.open_folder(raw_path(org.paths.body / "tmp")) as tmp:
            winproc.empty_folder(tmp, keep=keep, tick=org.repo.tick)
    except OSError as error:
        log.warning("tmp/ could not be emptied fully (%s); what is left is tried again at the next wake", error)


def _lay_out_body(org: Organism, keep_attempt: bool) -> None:
    """Every body folder exists as a plain folder (a FILE named tmp, inbox, outbox, downloads or world never stops
    a wake: it is replaced), and tmp/ is empty but for the saved work with keep_attempt. Nested ones are opened folder
    by folder, never through a link."""
    replaced = org.repo.ensure_plain_folders(TOP_FOLDERS)
    if replaced:
        log.warning("replaced %s in the body: each was not a plain folder", ", ".join(replaced))
    _empty_tmp(org, keep_attempt)
    try:
        with winproc.open_folder(raw_path(org.paths.body)) as root:
            for folder in NESTED_FOLDERS:
                winproc.open_inside(root, folder.split("/"), create=True).close()
    except OSError as error:
        log.warning("a nested body folder could not be made (%s); the walk removes what is in its way", error)
    org.repo.invalidate_walk()


@dataclass(frozen=True)
class Prepared:
    """What prepare found: health before the wake, whether the body was healed, and whether this wake received the
    saved work of the wake just reverted (_receive_attempt)."""

    health: HealthResult
    healed: bool
    received_attempt: bool


def prepare(org: Organism, number: int) -> Prepared:
    """Quiet, clean leftovers, finish an interrupted settle, hand over the last reverted wake's saved work, lay out
    the body, sync the objective, run health and heal if it fails, then sweep the data streams of every never-snapshot
    folder before sizes are counted."""
    org.beat()
    org.quiet()
    if org.repo.changed_paths():
        org.revert()
    org.beat()
    finish_interrupted_settle(org)
    received = _receive_attempt(org, number)
    _lay_out_body(org, received)
    sync_objective(org)
    org.beat()
    if org.referee.stored_score() is None:
        org.referee.store_score(org.referee.score())
    health = org.referee.health()
    healed = not health.ok
    if healed:
        log.warning("health failed before the wake: healing to last good")
        org.revert()
        org.referee.store_score(org.referee.score())
        health = HealthResult(org.referee.health().ok, health.output)
    _discard_check_writes(org)
    for folder in UNSNAPSHOTTED:
        org.repo.sweep_streams(folder)
    return Prepared(health, healed, received)


def _prepare_counted(org: Organism, number: int) -> Prepared:
    """prepare, counting failures in a row in state/. At PREPARE_RESCUE_AFTER the body is rescued and the count
    starts again, so the next wake runs on the rescued body."""
    counter = org.paths.state / PREPARE_FAILURES_FILE
    try:
        prepared = prepare(org, number)
    except Exception as error:
        failures = int(read_state(counter).get("failures", 0)) + 1  # type: ignore[call-overload]
        rescuing = failures >= PREPARE_RESCUE_AFTER
        write_state(counter, {"failures": 0 if rescuing else failures, "last_error": f"{type(error).__name__}: {error}"[:500]})
        if rescuing:
            rescue(org, f"preparing the body failed {failures} times in a row; the last error: {type(error).__name__}: {error}")
        raise
    counter.unlink(missing_ok=True)
    return prepared


def _attempt_where(org: Organism, record: dict[str, object], received: bool) -> str:
    """The note's line on where the reverted wake's work is, or why it is not there."""
    if record.get("problem"):
        return f"The rejected work could not be saved: {record['problem']}"
    if not received:
        return (f"Its saved work was not kept for this wake (an earlier start of this wake that stopped early received it, or "
                f"the core could not record the hand-over), so {ATTEMPT_PATH}/ has been emptied.")
    why = org.paths.body / WHY_PATH
    if not (is_inside_body(why, org.paths.body) and why.is_file()):
        return f"Your rejected work was saved, but {ATTEMPT_PATH}/ is gone now."
    return (f"Your rejected work is in {FILES_PATH}/ ({record.get('saved', 0)} files saved, {record.get('not_saved', 0)} not saved). "
            f"Read {WHY_PATH} first, fix the cause, then bring back what was good.")


def _attempt_note(org: Organism, wake: object, received: bool) -> str:
    """What the reverted wake numbered wake left for this one: the failing checks' output and where its work is.
    received says whether this wake was handed the saved folder (_receive_attempt)."""
    record = read_state(org.paths.state / LAST_ATTEMPT_FILE)
    if record.get("wake") != wake:
        return ""
    detail = str(record.get("detail") or "")
    lines = [f"What the failing checks printed (the end of each):\n{detail}"] if detail else []
    lines.append(_attempt_where(org, record, received))
    return "\n" + "\n".join(lines)


def _ending_note(last: dict[str, object]) -> str:
    """One line on how the last wake's main session ended, when it did not end with finish."""
    ended = str(last.get("ended") or "")
    return f"Your last wake did not end with finish: {ended}. Plan this wake so it ends with finish." if ended else ""


def _verdict_note(org: Organism, last: dict[str, object], verdict: str, received: bool) -> str:
    if verdict not in ("REVERTED", "FAILED"):
        return ""
    note = f"Your last wake ended {verdict}: {last.get('reason', '')}"
    return note + (_attempt_note(org, last.get("wake"), received) if verdict == "REVERTED" else "")


def _reward_note(org: Organism, last: dict[str, object]) -> str:
    """Under steer.reward "world", after a wake kept as NEUTRAL: plainly, checks guard and only exams pay (P-49)."""
    if org.settings.steer.reward == REWARD_CHECKS or last.get("verdict") != "KEPT" or last.get("label") != "NEUTRAL":
        return ""
    return REWARD_NOTE


def _voided_note(last: dict[str, object]) -> str:
    """The note after a voided wake: why it was voided and that nothing of it was kept."""
    return (f"Your last wake (wake {last.get('wake')}) was voided because {last.get('end_reason') or 'the model node was disrupted'}. "
            "Nothing it did was kept: the core set your body back to how it was when that wake began, and this is a fresh wake.")


def wake_note_text(host: PolicyHost, facts: list[str], signals: dict[str, object]) -> str:
    """The note a wake opens with: the kernel's mandatory facts, printed here word for word, then the cortex's own words
    (wake_note, P-41 S10, at most NOTE_CHARS) under CORTEX_NOTE_LABEL, never mixed into the facts."""
    facts = [fact for fact in facts if fact]
    words = str(host.call("wake_note", {"facts": facts, "char_cap": NOTE_CHARS, "signals": signals}).output["text"])
    return "\n\n".join(part for part in ("\n".join(facts), f"{CORTEX_NOTE_LABEL}\n{words}" if words else "") if part)


def _note(org: Organism, prepared: Prepared, vitals: Vitals, host: PolicyHost) -> str:
    """The note a wake opens with (What broke). Every wake's note ends with the kernel's lines on what a policy
    governed in the last wake and on closed exam folders written in after grading."""
    last = org.journal.history.tail(1)
    kernel = [_policy_note(org, last), _closed_exam_note(org)]
    if prepared.healed or not last or last[0].get("verdict") == VOIDED:
        return "\n\n".join(part for part in (_plain_note(prepared, last), *kernel) if part)
    facts = [_ending_note(last[0]), _verdict_note(org, last[0], vitals.history.last_verdict, prepared.received_attempt),
             _reward_note(org, last[0]), _core_notices(org, last[0].get("wake")), *kernel]
    lanes = lane_signals(speed_log(org.paths, org.settings.storage.jsonl_max_bytes), org.settings.lanes.lane_reminder_below_percent,
                         pace=org.pace(), node_load=org.node_load)
    return wake_note_text(host, facts, lanes | {"last_verdict": vitals.history.last_verdict})


def _plain_note(prepared: Prepared, last: list[dict[str, object]]) -> str:
    """The note when the cortex adds nothing: the health script failed and the body was restored, the last wake was
    voided, or there was no wake before ("")."""
    if prepared.healed:
        output = failure_detail([HEALTH_SCRIPT], {HEALTH_SCRIPT: prepared.health.output})
        return f"{HEALTH_SCRIPT} failed and the core restored your last good body.\n{output}"
    return _voided_note(last[0]) if last else ""


def _closed_exam_note(org: Organism) -> str:
    """The lines naming kept closed exam folders written in after grading and pinned folders pruned past the cap
    (ExamBook.closed_work_text), "" when there are none. A record or folder that cannot be read never stops a wake."""
    try:
        return org.exams().closed_work_text()
    except Exception:  # the exam record must never stop a wake
        log.exception("closed exam folders could not be checked for late solutions: this wake's note goes without that "
                      "line. Check state/world.jsonl and body/world/")
        return ""


def _policy_note(org: Organism, last: list[dict[str, object]]) -> str:
    """The lines tying the last wake's losses to the cortex policy that governs each (core.policy_facts), from its
    history row and its main session's flight record; "" when there is none. A record that cannot be read never stops
    a wake."""
    if not last or not isinstance(wake := last[0].get("wake"), int):
        return ""
    try:
        return policy_note(org.paths, org.settings, last[0], org.flight.calls_of(wake, MAIN_SESSION))
    except Exception:  # the policy facts are information only: they must never cost a wake
        log.exception("the last wake's losses could not be tied to their policies: this wake's note goes without those "
                      "lines. Check state/flight.jsonl, state/speed.jsonl, state/driver/log.jsonl and state/selfapply/")
        return ""


def _core_notices(org: Organism, last_wake: object) -> str:
    """What happened to the core after the last wake: a proposal's result, an apply, a rollback, policy faults."""
    if not isinstance(last_wake, int) or isinstance(last_wake, bool):
        return ""
    return wake_notices(org.paths, org.settings.storage.jsonl_max_bytes, last_wake)


def _intake_marks(org: Organism) -> frozenset[str]:
    """Everything already taken in from outside (core.pores.intake_marks): seeds ever opened and what the pores
    brought in, never a file the organism wrote into downloads/ itself (P-57 F8)."""
    return intake_marks(org.paths)


def _commit_core_notes(org: Organism, message: str) -> None:
    """Commit what the core itself wrote into the body (questions, lessons) as last good. Anything else that
    changed is not the core's and is undone, the core's notes with it."""
    org.repo.invalidate_walk()
    org.quiet()
    changed = org.repo.changed_paths()
    if not changed:
        return
    stray = [path for path in changed if path.lower() not in CORE_NOTES]
    if stray:
        log.error("body files changed outside a wake (%s): back to last good, the core's notes are dropped this time", ", ".join(stray[:10]))
        org.revert()
        return
    org.repo.commit_all(message)
    org.repo.mark_good()


def _pass_shares(org: Organism, vitals: Vitals) -> tuple[float, ...]:
    """The shares for the mastery band: per World family at its current level, else the MEASURE checks passing."""
    rates = org.exams().pass_rates() if org.settings.world.enabled else {}
    if rates:
        return tuple(rates.values())
    return (vitals.score_passing / vitals.score_total,) if vitals.score_total else ()


def build_outcome(org: Organism, start: WakeStart, record: WakeRecord, *, score_after: int, kinds: tuple[str, ...], lanes_peak: int,
                  world: tuple[FamilyGain, ...]) -> WakeOutcome:
    """The WakeOutcome of a settled wake: the World level before it (its vitals) and after its exam was graded, and
    world, what the exams graded in it moved (_take_world)."""
    seconds = round(time.monotonic() - start.started, 1)
    level_before, level_after = start.vitals.world_level, org.exams().level_total()
    observed = Observed(start.before.passing, score_after, level_before, level_after, seconds)
    scored = score_text(record.prediction, observed)
    verdict = record.label if record.verdict == "KEPT" and record.label else record.verdict
    return WakeOutcome(
        wake_number=start.number, loop=start.plan.loop, urge=start.urge.name, verdict=verdict, reason=record.reason,
        score_before=start.before.passing, score_after=score_after, world_level_before=level_before, world_level_after=level_after,
        model_calls=record.model_calls, tokens_out=record.tokens_out, lane_seconds=record.lane_seconds,
        seconds=seconds, lanes_peak=lanes_peak, lanes_allowed=org.settings.lanes.max_lanes,
        intake=tuple(sorted(_intake_marks(org) - start.intake_marks)), prediction=record.prediction,
        prediction_hit=None if scored is None else is_hit(scored[1]), kinds=kinds, reward=org.settings.steer.reward, world=world,
    )


def _after_wake(org: Organism, start: WakeStart, outcome: WakeOutcome) -> None:
    """Teach the loops, move the drives, judge tunes, self-tune, then commit the core's notes. The wake itself
    is settled already, so a failure here is logged and never undoes it."""
    org.finished = outcome
    _save_trajectory(org, outcome)
    dynamics = org.dynamics()
    try:
        dynamics.loops.record(outcome)
        dynamics.drives.observe(outcome, _pass_shares(org, start.vitals))
        dynamics.tuning.judge(outcome)
        if outcome.wake_number % org.settings.loops.selftune_every == 0 and start.host is not None:
            for move in self_tune(org, org.journal.history.tail(dynamics.tuning.window()), start.host):
                log.info("self-tuning: %s", move)
        _commit_core_notes(org, f"wake {outcome.wake_number}: the core's notes (questions, lessons)")
    except Exception:  # the settled wake stands whatever happens here
        log.exception("wake %d: loops, drives or tuning failed after the wake was settled", outcome.wake_number)


def _save_trajectory(org: Organism, outcome: WakeOutcome) -> None:
    """Save the wake's exchange and judgement (TrajectoryRecorder); a failure is logged, never stops the wake."""
    try:
        org.trajectories().save(_trajectory_summary(org, outcome), org.settings.storage.trajectories_bytes)
    except Exception:  # the settled wake goes on whatever saving does
        log.exception("wake %d: its trajectory could not be saved in state/%s; the wake goes on. Check the disk and "
                      "that folder", outcome.wake_number, TRAJECTORY_FOLDER)


def _trajectory_summary(org: Organism, outcome: WakeOutcome) -> dict[str, object]:
    """The wake's journal row, its outcome (World levels) and its graded World results."""
    number = outcome.wake_number
    record = next((row for row in org.journal.history.tail(1) if row.get("wake") == number), {})
    world_log = JsonlLog(org.paths.state / WORLD_LOG, org.settings.storage.jsonl_max_bytes)
    world = [row for row in world_log.tail(TRAJECTORY_WORLD_ROWS) if row.get("wake") == number]
    return {"record": record, "outcome": asdict(outcome), "world": world}


def self_tune(org: Organism, history: list[dict[str, object]], host: PolicyHost) -> list[str]:
    """Self-tuning (core.tuning, its moves from the cortex's self_tune through host) from the wake history, the
    node's load now and whether the measured pace slowed. The call budget floors stay at run time (wake_time_s,
    lane_limits): self-tuning never stores them."""
    return org.dynamics().tuning.self_tune(history, org.node_load(), org.pace(), host=host)


def finished_outcome(org: Organism) -> WakeOutcome | None:
    """The WakeOutcome of the wake just finished (None before the first). The runner and the Driver read it."""
    return org.finished


def _answered(start: WakeStart, outcome: SessionOutcome | None) -> bool:
    """Whether the mind was there in this wake (core.lanes.mind_absent on the row this wake is writing); a wake that
    raised before its session ended counts as answered."""
    if outcome is None:
        return True
    return not mind_absent(asdict(start.record()) | {"end_reason": outcome.end_reason, "steps": outcome.steps})


def _grade_left_open(org: Organism) -> str:
    """At the start of a wake: grade an exam an interrupted wake left open, unless it was held open on purpose for
    this wake. The interrupted wake's history row, when it has one, tells whether its mind answered."""
    exams = org.exams()
    pending = exams.pending()
    if pending is None or exams.is_held():
        return ""
    row = next((row for row in org.journal.history.tail(LEFT_OPEN_ROWS) if row.get("wake") == pending.get("wake")), None)
    return _grade_exam(org, row is None or not mind_absent(row))


def _grade_exam(org: Organism, answered: bool) -> str:
    """Grade the open exam, if any: the journal line, or why it was not graded (it stays open for the next wake).
    answered False: the wake that held it never answered (ExamBook.grade_pending). An exam result never changes the
    wake's verdict."""
    exams = org.exams()
    if exams.pending() is None:
        return ""
    try:
        return exams.grade_pending(answered)
    except Exception as error:  # grading is the core's; a failure here must never cost the wake
        log.exception("the open exam could not be graded")
        return f"the exam could not be graded yet ({type(error).__name__}: {error}); it is graded at the next wake"
    finally:
        org.quiet()


def _take_world(org: Organism) -> tuple[FamilyGain, ...]:
    """What the exams graded since the last wake moved (ExamBook.take_gains); unreadable pays nothing."""
    try:
        return org.exams().take_gains()
    except Exception:  # the World's record must never stop a wake
        log.exception("the exam results to pay could not be read: this wake is paid nothing for them. Check state/world.json")
        return ()


def _reward_gain(org: Organism, world: tuple[FamilyGain, ...]) -> float | None:
    """What the referee labels a kept wake by: the World's gain under steer.reward "world", None under "checks"."""
    return None if org.settings.steer.reward == REWARD_CHECKS else world_gain(world)


def _open_exam(org: Organism, plan: WakePlan, number: int) -> str:
    """An exam held open from a wake whose mind never answered is shown again; else an exam wake opens fresh tasks
    in world/. The text for the wake's context, or "" for any other wake."""
    if org.exams().pending() is not None:
        return org.exams().reopen(number)
    if plan.choice is None or plan.choice.name != EXAM or not org.settings.world.enabled:
        return ""
    try:
        opened = org.exams().open_exam(number)
    except (OSError, SeedError) as error:
        log.error("the exam could not be opened in world/ (%s); this wake runs without one", error)
        return ""
    org.repo.invalidate_walk()
    return opened


def repair_world_record(org: Organism) -> list[int]:
    """At start: void every exam graded in a wake whose mind never answered (ExamBook.void_unanswered), tell the
    organism in one core line of its journal, and commit that line as last good. Returns the exams voided now."""
    voided = org.exams().void_unanswered(org.journal.history.tail(VOID_HISTORY_ROWS))
    if not voided:
        return []
    named = ", ".join(f"exam {number}" for number in voided)
    log.warning("voided %s: graded in a wake whose model node never answered; their results no longer count", named)
    org.journal.note(f"{named} never counted: the model node did not answer in the wake that held it and nothing was "
                     "written, so it was graded by mistake. Its results are removed from every pass rate, and its "
                     "reserved families wait to be met for the first time again.")
    _commit_core_notes(org, f"the core voided {named}")
    return voided


def _begin(org: Organism, number: int, host: PolicyHost) -> tuple[WakeStart, str, list[Path]]:
    """Prepare the body, grade an exam an interrupted wake left open, seed a newborn's questions, read the vitals
    and plan the wake. Returns the start, the note about what broke, and the unread owner messages."""
    started = time.monotonic()
    org.sandbox.take_peak()
    org.pool.take_peak()
    prepared = _prepare_counted(org, number)
    org.exams().sweep_memos()  # before the mind starts: a rescue or unpark may have brought old memos back (P-58)
    org.flight.begin_wake(number)
    org.trajectories().begin_wake(number)
    left_open = _grade_left_open(org)
    drives = org.dynamics().drives
    if drives.seed_questions() | drives.sync_questions():
        _commit_core_notes(org, "the core's question ledger, copied from state/")
    vitals = compute_vitals(org, prepared.health, prepared.healed)
    org.vitals_log.append(vitals.as_dict())
    plan = plan_wake(org, vitals)
    org.live.update(state="waking", wake=number, urge=plan.urge.name, tool="", wake_started=time.time())
    inbox = unread_inbox(org.paths.body, org.paths.inbox_seen)
    start = WakeStart(number, plan, org.referee.stored_score() or Score(), EnergyMeter(), started, vitals,
                      WakeMind(org.dynamics(), number), _intake_marks(org), _open_exam(org, plan, number), left_open, org.pores(), host)
    _count_exam_calls(org, start)
    return start, _note(org, prepared, vitals, host), inbox


def _count_exam_calls(org: Organism, start: WakeStart) -> None:
    """Every model call of a wake that opened or reopened an exam, main and lanes at any depth, counts toward that
    exam's long_memory call budget (ExamBook.note_call, P-58)."""
    pending = org.exams().pending()
    if not start.exam or pending is None:
        return
    exam = int(pending["exam"])  # type: ignore[call-overload]
    start.energy.observe(lambda: org.exams().note_call(exam))


def wake_once(org: Organism, number: int) -> WakeRecord:
    """One full wake. A failure inside the model work becomes a FAILED wake; the caller catches the rest.
    The WakeOutcome is left for finished_outcome. A wake whose model node is disrupted is voided (void_wake) and
    leaves no outcome; its watch stays in org.node_watch for the Driver and the runner's wait for the node."""
    org.watch_node()
    host = org.active_host = org.policy_host()
    try:
        start, note, inbox = _begin(org, number, host)
        _mark_open(org, start)
        try:
            return _wake_body(org, start, note, inbox)
        finally:
            if start.pores is not None:
                start.pores.close()
    finally:
        org.active_host = None
        close_host(host, org.paths, org.settings.storage.jsonl_max_bytes, (number, "wake"))


def _wake_body(org: Organism, start: WakeStart, note: str, inbox: list[Path]) -> WakeRecord:
    """The model work, the judgement and the settling of one wake that has begun."""
    number = start.number
    context = build_context(org, start.urge, start.vitals, note, inbox, plan=start.plan, exam=start.exam, pores=start.pores)
    try:
        work = _run_main(org, start, context)
    except Exception as error:
        if _disruption(org):
            return void_wake(org, start, _disruption(org))
        log.exception("wake %d failed", number)
        graded = _grade_exam(org, _answered(start, None))
        world = _take_world(org)
        settled = failed_wake(org, start, error, graded, world)
        _after_wake(org, start, build_outcome(
            org, start, settled, score_after=start.before.passing, kinds=(), lanes_peak=max(1, org.pool.take_peak()), world=world,
        ))
        return settled
    if _disruption(org):
        return void_wake(org, start, _disruption(org))
    graded = _grade_exam(org, _answered(start, work.outcome))
    world = _take_world(org)
    judgement = _judge_changes(org, start.before, _reward_gain(org, world))
    record = _finished_record(start, work, judgement.kinds, graded)
    record.world_gain = world_gain(world)
    settled = settle(org, record, judgement.verdict, judgement.after, judgement.judged_tree)
    mark_inbox_read(org.paths.inbox_seen, inbox)
    after = judgement.after.passing if settled.verdict not in ("REVERTED", "FAILED") else start.before.passing
    _after_wake(org, start, build_outcome(
        org, start, settled, score_after=after, kinds=judgement.change_kinds, lanes_peak=work.lanes_peak, world=world,
    ))
    return settled


# ---------------------------------------------------------------- chat

class ChatThread:
    """The owner conversation, bounded to max_messages, shared by every channel."""

    def __init__(self, path: Path, max_messages: int) -> None:
        self._path = path
        self._max = max_messages
        self._lock = threading.Lock()

    def append(self, role: str, text: str) -> None:
        entry = {"id": f"c{time.time_ns()}", "time": time.strftime("%Y-%m-%d %H:%M:%S"), "role": role, "text": text[:8000]}
        with self._lock:
            entries = [*self.recent(self._max - 1), entry]
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in entries), encoding="utf-8")

    def recent(self, count: int) -> list[dict[str, object]]:
        entries = []
        for line in tail_lines(self._path, count):
            try:
                entries.append(json.loads(line))
            except ValueError:
                continue
        return entries


class ChatResponder:
    def __init__(self, org: Organism, thread: ChatThread) -> None:
        self._org = org
        self._thread = thread

    def respond(self, owner_text: str) -> None:
        """Record the owner message and the organism's answer in the thread. Never raises."""
        self._thread.append("owner", owner_text)
        with self._org.chat_lock:
            try:
                self._answer()
            except Exception as error:  # the owner always gets an answer
                log.exception("chat responder failed")
                self._thread.append("organism", f"(the chat responder failed: {type(error).__name__}: {error}. Your message is kept.)")

    def _answer(self) -> None:
        org = self._org
        toolbox = Toolbox(org.tool_context(), "chat", chat_reply=lambda text: self._thread.append("organism", text))
        messages = session_messages(org.genome(CHAT_PREAMBLE), self._context())
        outcome = Session(org.client, _ChatTools(toolbox), messages, chat_limits(org), energy=EnergyMeter(), host=org.active_host).run()
        if not toolbox.replied:
            self._thread.append("organism", outcome.last_text.strip() or "(no answer was produced; ask again or put the request in inbox/)")

    def _context(self) -> str:
        org = self._org
        vitals = org.vitals_log.tail(1)
        thread = "\n".join(f"{entry.get('role')}: {entry.get('text')}" for entry in self._thread.recent(org.settings.chat.thread_entries))
        return "\n\n".join((
            "## Vitals (last wake)\n" + (json.dumps(vitals[0], ensure_ascii=False)[:3000] if vitals else "(no wake yet)"),
            "## Recent journal\n" + ("\n\n".join(org.journal.last_entries(3)) or "(empty)"),
            f"## Chat thread (newest last)\n{thread}",
        ))


class _ChatTools:
    """Ends the chat session as soon as the reply is sent."""

    def __init__(self, toolbox: Toolbox) -> None:
        self._toolbox = toolbox
        self.finished: FinishReport | None = None

    def schemas(self) -> list[dict[str, object]]:
        return self._toolbox.schemas()

    def call(self, name: str, arguments: str) -> str:
        result = self._toolbox.call(name, arguments)
        if self._toolbox.replied:
            self.finished = REPLIED
        return result
