"""Selection: health, MEASURE score, the add-only check registry, the verdict, and the journal.

Every check and the health script run in the sandbox. The verdict rule is a
pure function (judge). Before it, the referee lists every reason a wake must be
reverted whatever its score: tampered checks, changed protected files (checked
against git and against the hashes kept at the last good snapshot), links the
core had to remove, and budgets left exceeded (run_python writes are not
metered by the tools, so the body is measured here). The journal is written by
the core: markdown in body/memory/journal.md for the organism, jsonl in state/
for the dashboard.
"""

from __future__ import annotations

import hashlib
import hmac
import json
import logging
import os
import re
import shutil
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import BinaryIO

from core.confine import is_inside_body
from core.errors import SandboxError, ToolRefused
from core.settings import BudgetSettings, Paths, RefereeSettings
from core.snapshot import PROTECTED_FILES, PROTECTED_FOLDERS, Baseline, protected_digests, read_baseline, removed_summary
from core.tools import RunOutcome, SandboxPort, write_inside
from core.vitals import AREAS, VOIDED, budget_limits, measure_parts, read_state, write_state

log = logging.getLogger("organism.referee")

HEALTH_SCRIPT = "self/health.py"
CHECK_TIMES_FILE = "check_times.json"  # in state/: the seconds health and each check took in recent kept wakes
TIMES_KEPT = 5  # runs remembered per check
TIME_FACTOR = 3.0  # a check gets this many times its slowest recent kept run, never under the configured floor
CHECK_SHARE_OF_WAKE = 0.25  # one check (or health) is never given more than this share of the wake's time
NOT_RUN_TEXT = "not run, the referee's time for this wake was used up"  # a check a scoring pass had no time left for
ENTRY_MARK = "\n## Wake "
JOURNAL_HEAD = "# Journal\n"
JOURNAL_ARCHIVE = "memory/store/archive/journal"  # in the body: where trimmed journal entries go, never snapshotted or reverted
_ENTRY_WAKE = re.compile(r"^## Wake (\d+) ", re.MULTILINE)
AREA_NAMES = {"body": "the snapshotted body", "self": "self/", "memory": "memory/", "downloads": "downloads/"}
OUTPUT_TAIL_CHARS = 600  # the end of one failing check's output kept for the next wake
FAILURES_SHOWN = 5  # failing checks whose output the next wake is shown; the rest are counted
OUTPUT_INDENT = "    "  # every line a check printed starts with this in a note, so it never reads as a core line


@dataclass(frozen=True)
class Score:
    results: dict[str, bool] = field(default_factory=dict)
    outputs: dict[str, str] = field(default_factory=dict, compare=False)  # output_tail of each failing check; never stored
    timeouts: dict[str, float] = field(default_factory=dict, compare=False)  # seconds given each check that timed out
    not_run: frozenset[str] = field(default_factory=frozenset, compare=False)  # checks the pass had no time left for

    @property
    def passing(self) -> int:
        return sum(self.results.values())

    @property
    def total(self) -> int:
        return len(self.results)

    def failing(self) -> list[str]:
        return sorted(name for name, passed in self.results.items() if not passed)

    def text(self) -> str:
        return f"{self.passing}/{self.total}"


@dataclass(frozen=True)
class Verdict:
    outcome: str
    label: str
    reason: str
    detail: str = ""  # what the failing checks printed (failure_detail), for the next wake and WHY.txt; never journaled

    @property
    def kept(self) -> bool:
        return self.outcome not in ("REVERTED", "FAILED", VOIDED)


@dataclass(frozen=True)
class HealthResult:
    ok: bool
    output: str
    tail: str = ""  # output_tail of the run, the same shape a failing check's output has; "" when there is none
    timed_out_s: float | None = None  # the seconds it was given, when it ran out of them


def file_hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def failing_name(name: str, score: Score) -> str:
    """A failing check's name, with "(timed out after N s)" when it ran out of time instead of failing, or
    NOT_RUN_TEXT when its scoring pass had no time left for it."""
    if name in score.not_run:
        return f"{name} ({NOT_RUN_TEXT})"
    return f"{name} (timed out after {score.timeouts[name]:.0f} s)" if name in score.timeouts else name


def health_failure(health: HealthResult, failed: str) -> str:
    """How health failed: timed out, with the seconds, or the given words for a plain failure."""
    return f"{HEALTH_SCRIPT} timed out after {health.timed_out_s:.0f} s" if health.timed_out_s is not None else f"{HEALTH_SCRIPT} {failed}"


@dataclass(frozen=True)
class RefereeTimes:
    """What bounds the referee's times, read live. command_s() is the longest one command of the organism may run
    (tools.run_timeout_max_s), what a check the referee never timed is given. wake_s() is the wake's time now
    (core.wake.wake_time_s): one check gets at most CHECK_SHARE_OF_WAKE of it, one scoring pass all of it."""

    command_s: Callable[[], float]
    wake_s: Callable[[], float]
    clock: Callable[[], float] = time.monotonic


class CheckTimes:
    """The seconds health and each check took in recent kept wakes (state/check_times.json, at most TIMES_KEPT runs
    per check, only checks still present), and the time each is given from them. A run counts once its wake is
    kept: keep() after a kept wake, forget() after any other. A run that timed out measured nothing."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._pending: dict[str, float] = {}

    def seconds_for(self, name: str, never_timed: float) -> float:
        """TIME_FACTOR times the slowest recent kept run, or never_timed when there is none (Referee.time_for
        bounds it)."""
        runs = self._stored().get(name)
        return TIME_FACTOR * max(runs) if runs else never_timed

    def measured(self, name: str, result: RunOutcome) -> None:
        if not result.timed_out:
            with self._lock:
                self._pending[name] = float(result.duration_s)

    def keep(self, present: set[str]) -> None:
        with self._lock:
            pending, self._pending = self._pending, {}
        stored = self._stored()
        for name, seconds in pending.items():
            stored[name] = [*stored.get(name, []), round(seconds, 3)][-TIMES_KEPT:]
        write_state(self._path, {name: runs for name, runs in stored.items() if name in present})

    def forget(self) -> None:
        with self._lock:
            self._pending.clear()

    def _stored(self) -> dict[str, list[float]]:
        numbers = (int, float)
        return {str(name): [float(run) for run in runs if isinstance(run, numbers) and not isinstance(run, bool)]
                for name, runs in read_state(self._path).items() if isinstance(runs, list)}


def is_protected(relative: str) -> bool:
    """A body-relative posix path only the core and the owner may change (DESIGN.md section 5)."""
    lowered = relative.lower().rstrip("/")
    return lowered in (name.lower() for name in PROTECTED_FILES) or any(
        lowered == folder or lowered.startswith(folder + "/") for folder in PROTECTED_FOLDERS)


def passed(result: RunOutcome) -> bool:
    return result.exit_code == 0 and not result.timed_out


def _status(result: RunOutcome, limit_s: float) -> str:
    if not result.timed_out:
        return f"exit code {result.exit_code}"
    return (f"timed out after {limit_s:.0f} s, the time the referee gives it (about {TIME_FACTOR:g} times its slowest recent kept run, "
            f"at most {CHECK_SHARE_OF_WAKE:.0%} of the wake's time and never more than the scoring pass had left)")


def describe(result: RunOutcome, limit_s: float) -> str:
    return f"{_status(result, limit_s)}\n--- stdout ---\n{result.stdout[-3000:]}\n--- stderr ---\n{result.stderr[-3000:]}"


def _ending(text: str) -> str:
    return text if len(text) <= OUTPUT_TAIL_CHARS else f"[earlier output cut]\n{text[-OUTPUT_TAIL_CHARS:]}"


def output_tail(result: RunOutcome, limit_s: float) -> str:
    """How a failing check ended: its status, then the last OUTPUT_TAIL_CHARS of its stdout followed by its stderr."""
    streams = f"--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"
    return f"{_status(result, limit_s)}\n{_ending(streams)}"


def _fenced(name: str, output: str) -> str:
    """One check's output between a begin line and an end line the core writes, every output line indented by
    OUTPUT_INDENT, so nothing a check prints can read as a core line or as another check's section."""
    body = "\n".join(OUTPUT_INDENT + line for line in output.splitlines() or [""])
    return f"=== output of {name} begins (what it printed, each line indented) ===\n{body}\n=== output of {name} ends ==="


def failure_detail(names: list[str], outputs: dict[str, str]) -> str:
    """The output of the first FAILURES_SHOWN failing checks, each fenced under its name, then how many more failed."""
    sections = [_fenced(name, outputs.get(name) or "(no output was kept)") for name in names[:FAILURES_SHOWN]]
    if len(names) > FAILURES_SHOWN:
        sections.append(f"and {len(names) - FAILURES_SHOWN} more failing checks, whose output is not shown")
    return "\n".join(sections)


def regressions(before: Score, after: Score) -> list[str]:
    """Checks that passed in before and do not pass in after (failing or gone), sorted."""
    return sorted(name for name, ok in before.results.items() if ok and not after.results.get(name, False))


def judge(before: Score, after: Score, problems: list[str], health: HealthResult, changed: bool, *,
          world_gain: float | None = None) -> Verdict:
    """Pure verdict rule. Order: idle, problems (tampering, links, budgets), health, regression, then better or neutral
    (kept_label). A health or regression verdict carries what the failing scripts printed in its detail. world_gain is
    the World's learning progress graded in this wake under steer.reward "world", None under "checks"."""
    if not changed:
        return Verdict("IDLE", "", "the wake changed nothing in the body")
    if problems:
        return Verdict("REVERTED", "", "; ".join(problems))
    if not health.ok:
        detail = failure_detail([HEALTH_SCRIPT], {HEALTH_SCRIPT: health.tail})
        return Verdict("REVERTED", "", f"health check failed after the wake: {health_failure(health, 'did not pass')}", detail)
    regressed = regressions(before, after)
    if regressed:
        named = ", ".join(failing_name(name, after) for name in regressed)
        return Verdict("REVERTED", "", f"regression: checks that passed now fail: {named}", failure_detail(regressed, after.outputs))
    reason = f"score {before.text()} -> {after.text()}"
    if world_gain is not None:
        reason += f", World gain {world_gain:g}"
    return Verdict("KEPT", kept_label(before, after, world_gain), reason)


def kept_label(before: Score, after: Score, world_gain: float | None) -> str:
    """A kept wake's label. Under steer.reward "world" (world_gain given) BETTER only when the World measured a gain:
    checks are a floor, never a reward. Under "checks" (None) the old rule: more checks pass, or new ones pass."""
    if world_gain is not None:
        return "BETTER" if world_gain > 0 else "NEUTRAL"
    old_passing = sum(after.results.get(name, False) for name in before.results)
    new_passing = [name for name, ok in after.results.items() if ok and name not in before.results]
    return "BETTER" if old_passing > before.passing or new_passing else "NEUTRAL"


def _revertable_bytes(area: str, sizes: dict[str, int]) -> int:
    """The part of an area's bytes a revert can undo (downloads/ and memory/store/ are never reverted)."""
    if area == "downloads":
        return 0
    if area == "memory":
        return sizes["memory"] - sizes["memory/store"]
    return sizes[area]


class Referee:
    """Runs health and every check in the sandbox's read-only judge mode (writes allowed only under body/tmp),
    touching the runner's heartbeat while they run so a long judgement is never mistaken for a hang."""

    def __init__(
        self, sandbox: SandboxPort, paths: Paths, settings: RefereeSettings, budgets: Callable[[], BudgetSettings], *,
        times: RefereeTimes, beat: Callable[[], None] = lambda: None,
    ) -> None:
        """budgets() returns the size budgets in force now: the same settings the tools meter writes against.
        settings holds the floors of health's and each check's time; times holds what bounds them (RefereeTimes)."""
        self._sandbox = sandbox
        self._paths = paths
        self._settings = settings
        self._budgets = budgets
        self._beat = beat
        self._limits = times
        self._times = CheckTimes(paths.state / CHECK_TIMES_FILE)
        self._pass = threading.local()  # the deadline of the scoring pass open on this thread, if any

    def time_for(self, name: str) -> float:
        """The seconds health (HEALTH_SCRIPT) or one check is given: TIME_FACTOR times its slowest recent kept run
        (what a command may run for when never timed), at most CHECK_SHARE_OF_WAKE of the wake's time, never under
        the configured floor (an owner setting). The finish gate runs through this referee, so both give the same."""
        floor = self._settings.health_timeout_s if name == HEALTH_SCRIPT else self._settings.check_timeout_s
        ceiling = CHECK_SHARE_OF_WAKE * self._limits.wake_s()
        return max(floor, min(ceiling, self._times.seconds_for(name, self._limits.command_s())))

    @contextmanager
    def scoring_pass(self) -> Iterator[None]:
        """One scoring pass, health and every check, has one wake time (RefereeTimes.wake_s) in all: a check the
        pass has no time left for is not run and fails (NOT_RUN_TEXT). A pass already open on this thread is
        joined; health() and score() called alone each open their own."""
        if getattr(self._pass, "deadline", None) is not None:
            yield
            return
        self._pass.deadline = self._limits.clock() + self._limits.wake_s()
        try:
            yield
        finally:
            self._pass.deadline = None

    def _seconds_left(self) -> float:
        """What the open scoring pass has left (called inside scoring_pass only)."""
        return float(self._pass.deadline) - self._limits.clock()

    def _run_timed(self, name: str, script: Path) -> tuple[RunOutcome, float]:
        """One judge-mode run with the time this check is given, never more than its pass has left; its seconds
        wait to be kept with a kept wake."""
        limit = min(self.time_for(name), self._seconds_left())
        result = self._sandbox.run_python(script, [], limit, judge=True, beat=self._beat)
        self._times.measured(name, result)
        return result, limit

    def forget_timings(self) -> None:
        """The wake was not kept: what its runs took does not count."""
        self._times.forget()

    def health(self) -> HealthResult:
        script = self._paths.body / HEALTH_SCRIPT
        if not script.is_file():
            return HealthResult(True, "no self/health.py yet (fine for a newborn)")
        self._beat()
        with self.scoring_pass():
            if self._seconds_left() <= 0:
                return HealthResult(False, f"{HEALTH_SCRIPT}: {NOT_RUN_TEXT}", NOT_RUN_TEXT)
            try:
                result, limit = self._run_timed(HEALTH_SCRIPT, script)
            except SandboxError as error:
                problem = f"the sandbox could not run self/health.py: {error}"
                return HealthResult(False, problem, _ending(problem))
        return HealthResult(passed(result), describe(result, limit), output_tail(result, limit), limit if result.timed_out else None)

    def checks(self) -> list[Path]:
        measure = self._paths.body / "MEASURE"
        if not is_inside_body(measure, self._paths.body) or not measure.is_dir():
            return []
        return sorted(check for check in measure.glob("*.py") if is_inside_body(check, self._paths.body))

    def _named_checks(self) -> list[tuple[str, Path]]:
        """Every check with its registered spelling when the name on disk differs only in case (NTFS ignores
        case, so MEASURE/CHECK_A.py is the registered check_a.py)."""
        registered = {name.casefold(): name for name in self.registry()}
        return [(registered.get(check.name.casefold(), check.name), check) for check in self.checks()]

    def score(self) -> Score:
        """Every check's result under its registered spelling, with the end of each failing check's output, the
        seconds given each one that timed out, and the checks the scoring pass had no time left for (failing)."""
        results: dict[str, bool] = {}
        outputs: dict[str, str] = {}
        timeouts: dict[str, float] = {}
        not_run: set[str] = set()
        with self.scoring_pass():
            for name, check in self._named_checks():
                if self._seconds_left() <= 0:
                    results[name], outputs[name] = False, NOT_RUN_TEXT
                    not_run.add(name)
                    continue
                results[name], output, timed_out = self._run_check(name, check)
                if not results[name]:
                    outputs[name] = output
                if timed_out is not None:
                    timeouts[name] = timed_out
        return Score(results, outputs, timeouts, frozenset(not_run))

    def _run_check(self, name: str, check: Path) -> tuple[bool, str, float | None]:
        """Whether the check passed, output_tail of its run, and the seconds it was given when it timed out."""
        self._beat()
        try:
            result, limit = self._run_timed(name, check)
        except SandboxError as error:
            return False, f"the sandbox could not run it: {error}", None
        return passed(result), output_tail(result, limit), limit if result.timed_out else None

    def registry(self) -> dict[str, str]:
        try:
            return json.loads(self._paths.registry.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}

    def tampering(self, changed_paths: list[str]) -> list[str]:
        """Every reason the wake must be reverted whatever its score, each one saying what happened.

        What the core removed from the body (one summary line), registered checks missing or edited, protected files changed, and budgets
        the wake left exceeded. Call it after BodyRepo.changed_paths, which removes the links.
        """
        removed = removed_summary(self._paths.body_git)
        return [*([removed] if removed else []), *self._measure_problems(), *self._protected_problems(changed_paths), *self._budget_problems()]

    def _measure_problems(self) -> list[str]:
        problems = []
        for name, digest in self.registry().items():
            check = self._paths.body / "MEASURE" / name
            if not is_inside_body(check, self._paths.body) or not check.is_file():
                problems.append(f"measure tampered: MEASURE/{name} was deleted")
            elif not hmac.compare_digest(file_hash(check), str(digest)):
                problems.append(f"measure tampered: MEASURE/{name} was modified")
        return problems

    def _protected_problems(self, changed_paths: list[str]) -> list[str]:
        """Protected files changed since the last good snapshot, by git and by the hashes kept in state/.

        The baseline is the body as the wake was prepared (last good, objective synced), so an owner edit of
        the canonical objective during the wake is never blamed on the organism.
        """
        touched = {path for path in changed_paths if is_protected(path)}
        baseline = read_baseline(self._paths.body_git)
        if baseline is not None:
            current = protected_digests(self._paths.body)
            touched.update(path for path in baseline.files.keys() | current.keys() if baseline.files.get(path) != current.get(path))
        return [f"protected file changed: {path} (only the core and the owner change it)" for path in sorted(touched)]

    def _budget_problems(self) -> list[str]:
        """Budgets left exceeded. A revert undoes only snapshotted growth; past that the overrun is logged for PRUNE."""
        budgets = self._budgets()
        sizes = measure_parts(self._paths.body, budgets.walk_seconds)
        self._empty_tmp_when_over(sizes["tmp"], budgets.body_bytes)
        limits = budget_limits(budgets)
        before = (read_baseline(self._paths.body_git) or Baseline()).sizes
        problems = []
        for area in (area for area in AREAS if sizes[area] > limits[area]):
            overrun = f"budget exceeded: {AREA_NAMES[area]} holds {sizes[area]} bytes and its limit is {limits[area]} bytes"
            added = _revertable_bytes(area, sizes) - before.get(area, 0)
            if added > 0:
                problems.append(f"{overrun}; this wake added {added} bytes there. Delete or shrink files in {AREA_NAMES[area]} instead of adding")
            else:
                log.warning("%s; a revert cannot undo it, so the wake is judged on its merits and the PRUNE urge fires next", overrun)
        return problems

    def _empty_tmp_when_over(self, size: int, limit: int) -> None:
        """tmp/ is never reverted; past its limit (the snapshotted-body budget) the core empties it at once."""
        tmp = self._paths.body / "tmp"
        if size <= limit or not is_inside_body(tmp, self._paths.body):
            return
        log.warning("tmp/ holds %d bytes, over its %d byte limit: emptying it", size, limit)
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(exist_ok=True)

    def register_checks(self) -> None:
        """After a kept wake: every check present becomes add-only."""
        registry = self.registry()
        registry.update({check.name: file_hash(check) for check in self.checks() if check.name not in registry})
        self._paths.registry.write_text(json.dumps(registry, indent=1), encoding="utf-8")

    def stored_score(self) -> Score | None:
        """The score of the last good body, or None when it was never measured."""
        try:
            return Score(json.loads(self._paths.score_file.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            return None

    def store_score(self, score: Score) -> None:
        """The score of the new last good body; the timings of its runs are kept with it (CheckTimes)."""
        self._paths.score_file.write_text(json.dumps(score.results, indent=1), encoding="utf-8")
        self._times.keep({HEALTH_SCRIPT, *(name for name, _ in self._named_checks())})


# ---------------------------------------------------------------- journal

@dataclass
class WakeRecord:
    time: str
    wake: int
    urge: str
    why: str = ""
    did: str = ""
    expect: str = ""
    next: str = ""
    score_before: str = ""
    score_after: str = ""
    verdict: str = ""
    label: str = ""
    reason: str = ""
    steps: int = 0
    end_reason: str = ""
    compactions: int = 0
    lanes: int = 0
    model_calls: int = 0
    tokens_out: int = 0
    lane_seconds: float = 0.0
    wall_s: float = 0.0
    peak_job_mb: float = 0.0
    core_mb: float = 0.0
    kinds: list[str] = field(default_factory=list)
    loop: str = ""
    prediction: str = ""
    exam: str = ""  # what the core's grading of this wake's exam found (core.exams), "" when there was none
    finish_refusals: int = 0  # times the finish gate (core.finish_gate) refused finish in this wake
    lanes_timed_out: int = 0  # lanes of this wake stopped by lane_timeout_s
    lanes_step_limit: int = 0  # lanes of this wake that used every one of lane_max_steps
    lane_steps_max: int = 0  # the most steps one lane of this wake used
    lane_seconds_max: float = 0.0  # the longest one lane of this wake ran
    lane_steps_finished_max: int = 0  # the most steps one lane used among the lanes that ended on their own
    lane_seconds_finished_max: float = 0.0  # the longest one lane ran among the lanes that ended on their own
    unanswered_s: float = 0.0  # model call time of the wake no answer came back for (core.lanes.mind_absent reads it)
    tool_s: float = 0.0  # time the wake's tool calls ran, main session and lanes
    ended: str = ""  # how the main session ended in plain words, when it did not end with finish (SessionOutcome.ending)
    cortex_faults: int = 0  # cortex answers the kernel did not use in this wake (core.cortex_host; each in state/selfapply/faults.jsonl)
    world_gain: float = 0.0  # the World's learning progress graded in this wake (core.loops.world_gain): what pays under steer.reward "world"

    def markdown(self) -> str:
        verdict = f"{self.verdict} ({self.label})" if self.label else self.verdict
        exam = f"- exam: {self.exam}\n" if self.exam else ""
        ended = f"- ended: without finish: {self.ended}\n" if self.ended else ""
        times = "1 time" if self.finish_refusals == 1 else f"{self.finish_refusals} times"
        refused = f"- finish refused: {times} by the core's check before finish\n" if self.finish_refusals else ""
        return (
            f"{ENTRY_MARK}{self.wake} - {self.time} - {self.urge}\n"
            f"- why: {self.why or '-'}\n- did: {self.did or '-'}\n- expect: {self.expect or '-'}\n"
            f"- prediction: {self.prediction or '-'}\n"
            f"- next: {self.next or '-'}\n- score: {self.score_before} -> {self.score_after}\n"
            f"- verdict: {verdict}: {self.reason}\n{exam}{refused}{ended}"
            f"- steps: {self.steps}, ended by: {self.end_reason}, compactions: {self.compactions}, lanes: {self.lanes}\n"
            f"- energy: {self.model_calls} model calls, {self.lane_seconds} lane-seconds, {self.wall_s} s wall\n"
            f"- ram: core {self.core_mb} MB, peak of your processes {self.peak_job_mb} MB\n"
        )


RELOAD_JOURNAL = "reload the journal to start again from the newest wake"


@dataclass(frozen=True)
class LogPage:
    """One page of a JsonlLog read backwards: (cursor, record) pairs newest first, and whether older records remain."""

    rows: tuple[tuple[str, dict[str, object]], ...]
    more: bool


class JsonlLog:
    """Append-only jsonl with one rotated backup past max_bytes."""

    def __init__(self, path: Path, max_bytes: int) -> None:
        self._path = path
        self._files = (path, path.with_suffix(".1.jsonl"))  # the live file, then the one backup append keeps
        self._max_bytes = max_bytes
        self._lock = threading.Lock()

    def append(self, record: dict[str, object]) -> None:
        with self._lock:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._rotate_if_full()
            with self._path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")

    def _rotate_if_full(self) -> None:
        """Move a live file past max_bytes to the backup. Windows refuses the move while a reader (tail, page) has
        either file open; the record then goes into the full file and the next append tries again, so a record is
        never lost to a reader."""
        if not self._path.is_file() or self._path.stat().st_size <= self._max_bytes:
            return
        try:
            self._path.replace(self._files[1])
        except OSError as error:
            log.warning("could not rotate %s now (%s); the next append tries again", self._path.name, error)

    def tail(self, count: int) -> list[dict[str, object]]:
        """The last `count` records, oldest first, reading only the end of the file (memory stays bounded). When the
        live file holds fewer than `count` lines (just after a rotation) the rest come from the end of the backup, so
        a reader never sees the history start again."""
        lines = tail_lines(self._path, count)
        if len(lines) < count:
            lines = tail_lines(self._files[1], count - len(lines)) + lines
        records = []
        for line in lines:
            try:
                records.append(json.loads(line))
            except ValueError:
                continue
        return records

    def page(self, before: str | None, count: int) -> LogPage:
        """Up to `count` records older than the cursor `before` (None: from the newest), newest first, each with its
        own cursor "<file identity>:<offset>". The identity is the file's index, which a rename keeps, so a cursor
        follows its file when append rotates the live file into the backup: pages neither shift nor repeat. Reading
        runs on from the live file into the backup, never the other way. Lines that are not JSON objects are skipped.
        A cursor this log did not give, past the end of its file, or naming a file no longer kept raises ValueError;
        a file that is there but cannot be read now raises OSError."""
        target = None if before is None else _parse_cursor(before)
        with _open_logs(self._files) as files:
            try:
                start, end = _locate(files, target)
                found = _records_before(files[start:], end, count + 1)  # one more than the page tells whether there is more
            except ValueError as error:
                raise ValueError(f"journal cursor {before!r} no longer fits the log ({error}): {RELOAD_JOURNAL}") from error
        return LogPage(tuple(found[:count]), len(found) > count)


@contextmanager
def _open_logs(paths: tuple[Path, ...]) -> Iterator[list[tuple[int, BinaryIO]]]:
    """(identity, handle) for each of the log's files that is there, live first. The identity comes from the open
    handle itself, so a rotation between finding a file and reading it cannot mislabel its rows; a file met twice
    (rotated between the two opens) is kept once."""
    opened: list[tuple[int, BinaryIO]] = []
    try:
        for path in paths:
            handle = _open_if_there(path)
            if handle is None:
                continue
            identity = os.fstat(handle.fileno()).st_ino
            if any(identity == seen for seen, _ in opened):
                handle.close()
                continue
            opened.append((identity, handle))
        yield opened
    finally:
        for _, handle in opened:
            handle.close()


def _open_if_there(path: Path) -> BinaryIO | None:
    """The file open for reading, or None when it is not there. Any other failure to open it is raised."""
    try:
        return path.open("rb")
    except FileNotFoundError:
        return None


def _parse_cursor(cursor: str) -> tuple[int, int]:
    """(file identity, byte offset) of a cursor JsonlLog.page gave."""
    identity, colon, offset = cursor.partition(":")
    if colon and identity.isascii() and identity.isdigit() and offset.isascii() and offset.isdigit():
        return int(identity), int(offset)
    raise ValueError(f"journal cursor {cursor!r} is not one this log gave: {RELOAD_JOURNAL}")


def _locate(files: list[tuple[int, BinaryIO]], target: tuple[int, int] | None) -> tuple[int, int | None]:
    """(index of the file to start in, the offset to read before there) for a parsed cursor; None starts at the newest."""
    if target is None:
        return 0, None
    identity, offset = target
    for index, (seen, _) in enumerate(files):
        if seen == identity:
            return index, offset
    raise ValueError("the file it names is no longer kept: the history rotated past it")


def _records_before(files: list[tuple[int, BinaryIO]], end: int | None, wanted: int) -> list[tuple[str, dict[str, object]]]:
    """Up to `wanted` records, newest first, from before `end` in the first file and then from the end of each next one."""
    found: list[tuple[str, dict[str, object]]] = []
    for index, (identity, handle) in enumerate(files):
        found += _records_in(identity, handle, end if index == 0 else None, wanted - len(found))
        if len(found) >= wanted:
            break
    return found


def _records_in(identity: int, handle: BinaryIO, end: int | None, wanted: int) -> list[tuple[str, dict[str, object]]]:
    """Up to `wanted` records before `end` in one open file, newest first. Each read asks for `wanted` lines, so a run
    of lines that are not records costs a read per `wanted` lines, not one per line."""
    found: list[tuple[str, dict[str, object]]] = []
    while len(found) < wanted:
        lines = read_lines_before(handle, end, wanted)
        found += _cursor_records(identity, lines)
        if len(lines) < wanted:
            break
        end = lines[0][0]
    return found[:wanted]


def _cursor_records(identity: int, lines: list[tuple[int, str]]) -> list[tuple[str, dict[str, object]]]:
    """(cursor, record) for each line that holds a JSON object, newest first."""
    records = []
    for offset, line in reversed(lines):
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append((f"{identity}:{offset}", record))
    return records


def tail_lines(path: Path, count: int, block: int = 65536) -> list[str]:
    """The last `count` non-blank lines of a text file, read backwards in blocks; lines split on a newline only, so a
    record holding U+2028, U+0085, a form feed or a lone carriage return comes back whole. A file that is not there or
    cannot be read holds no lines."""
    try:
        return [text for _, text in lines_before(path, None, count, block)]
    except OSError:
        return []


def lines_before(path: Path, end: int | None, count: int, block: int = 65536) -> list[tuple[int, str]]:
    """read_lines_before on the file at path. A file that is not there holds no lines (an `end` inside it is then
    refused with ValueError); one that is there but cannot be opened or read raises OSError."""
    if count <= 0:
        return []
    handle = _open_if_there(path)
    if handle is None:
        if end:
            raise ValueError(f"byte {end} is past the end of {path.name}, which is not there")
        return []
    with handle:
        return read_lines_before(handle, end, count, block)


def read_lines_before(handle: BinaryIO, end: int | None, count: int, block: int = 65536) -> list[tuple[int, str]]:
    """Up to `count` whole non-blank lines that end at or before byte `end` (None: the end of the file, where a last
    line without its newline still counts), oldest first, each with the byte offset where it starts. Read backwards in
    blocks, so memory follows the lines asked for. Bytes between the last newline and `end` are a fragment and never
    returned. An `end` outside the file raises ValueError; a failed read raises OSError."""
    if count <= 0:
        return []
    size = handle.seek(0, 2)
    stop = size if end is None else end
    if not 0 <= stop <= size:
        raise ValueError(f"byte {stop} is outside a file of {size} bytes")
    return _read_lines_back(handle, stop, count, block, keep_last=end is None)


def _read_lines_back(handle: BinaryIO, stop: int, count: int, block: int, keep_last: bool) -> list[tuple[int, str]]:
    """The reading loop of read_lines_before. Lines are parsed only once the newlines read could hold `count` lines
    (n newlines hold at most n whole lines), and again only after enough more newlines for what was short."""
    blocks: list[bytes] = []
    position, newlines, parse_at = stop, 0, count
    while True:
        if position == 0 or newlines >= parse_at:
            lines = _whole_lines(b"".join(reversed(blocks)), position, keep_last)
            if position == 0 or len(lines) >= count:
                return lines[-count:]
            parse_at = newlines + _more_newlines(newlines, len(lines), count - len(lines))
        step = min(block, position)
        position -= step
        handle.seek(position)
        blocks.append(handle.read(step))
        newlines += blocks[-1].count(b"\n")


def _more_newlines(newlines: int, found: int, short: int) -> int:
    """How many more newlines to read before parsing again, `short` lines being missing: as many as the share of
    non-blank lines read so far says they take, and as many again as were read when most lines were blank."""
    if found * 2 < newlines:
        return max(short, newlines)
    return max(short, -(-short * newlines // found))


def _whole_lines(data: bytes, base: int, keep_last: bool) -> list[tuple[int, str]]:
    """(offset, text) of each non-blank whole line in data, which starts at byte `base` of its file. The first piece
    is whole only at the start of the file, the last piece (no newline after it) only when keep_last."""
    pieces = data.split(b"\n")
    lines, offset = [], base
    for index, piece in enumerate(pieces):
        start, offset = offset, offset + len(piece) + 1
        partial = (index == 0 and base > 0) or (index == len(pieces) - 1 and not keep_last)
        text = piece.decode("utf-8", errors="replace").rstrip("\r")
        if not partial and text.strip():
            lines.append((start, text))
    return lines


class Journal:
    """The markdown the organism reads and the jsonl history the dashboard and vitals read.

    The markdown lives at body/memory/journal.md and is never read or written through a link: the body is
    its grandparent folder, and the organism's code can turn memory/ into a junction at any time.
    """

    def __init__(self, markdown_path: Path, history: JsonlLog, max_bytes: int) -> None:
        self._markdown = markdown_path
        self._body = markdown_path.parent.parent
        self.history = history
        self._max_bytes = max_bytes

    def _confined(self) -> bool:
        if is_inside_body(self._markdown, self._body):
            return True
        log.error("%s leads out of the body through a link: not touching it. The next snapshot removes the link.", self._markdown)
        return False

    def write(self, record: WakeRecord) -> None:
        """Append to the markdown (when it is safely inside the body) and always to the jsonl history."""
        if self._confined():
            self._markdown.parent.mkdir(parents=True, exist_ok=True)
            text = self._markdown.read_text(encoding="utf-8") if self._markdown.is_file() else "# Journal\n"
            self._markdown.write_text(self._trimmed(text + record.markdown()), encoding="utf-8")
        self.history.append(asdict(record))

    def note(self, text: str) -> None:
        """A line from the core between wakes (a rescue, an edit it overwrote), shown with the latest entry."""
        if not self._confined():
            log.warning("core note not journaled (memory/ leads out of the body): %s", text)
            return
        self._markdown.parent.mkdir(parents=True, exist_ok=True)
        before = self._markdown.read_text(encoding="utf-8") if self._markdown.is_file() else "# Journal\n"
        self._markdown.write_text(self._trimmed(f"{before}> core note, {time.strftime('%Y-%m-%d %H:%M:%S')}: {text}\n"), encoding="utf-8")

    def _trimmed(self, text: str) -> str:
        """Past max_bytes the older part is archived (_archived) and the newest half stays."""
        if len(text.encode("utf-8")) <= self._max_bytes:
            return text
        cut = text.find(ENTRY_MARK, len(text) - self._max_bytes // 2)
        cut = cut if cut >= 0 else len(text) // 2
        return f"{JOURNAL_HEAD}\n({self._archived(text[:cut])})\n" + text[cut:]

    def _archived(self, part: str) -> str:
        """Append part to JOURNAL_ARCHIVE/<first>-<last>.md, never through a link; the journal's line saying where."""
        wakes = _ENTRY_WAKE.findall(part)
        name = f"{wakes[0]}-{wakes[-1]}.md" if wakes else f"notes-{time.strftime('%Y%m%d-%H%M%S')}.md"
        relative = f"{JOURNAL_ARCHIVE}/{name}"
        body = part.removeprefix(JOURNAL_HEAD).lstrip("\n")
        heading = f"# Journal archive: wakes {wakes[0]} to {wakes[-1]}\n\n" if wakes else "# Journal archive: core notes\n\n"
        try:
            write_inside(self._body, None, self._body / relative, (heading + body).encode("utf-8"), append=True)
        except (OSError, ToolRefused) as error:
            log.error("the trimmed part of the journal could not be archived in %s (%s); it is dropped", relative, error)
            return f"older entries trimmed by the core; they could not be archived: {error}"
        return f"older entries moved by the core to {relative}; earlier archives sit beside it"

    def is_empty(self) -> bool:
        return not self.last_entries(1)

    def last_entries(self, count: int) -> list[str]:
        if not self._confined():
            return []
        try:
            text = self._markdown.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return []
        return [("## Wake " + part).strip() for part in text.split(ENTRY_MARK)[1:][-count:]]
