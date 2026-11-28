"""Exam wakes (DESIGN.md 9 and 9b): the World wired into the organism's wakes.

An exam wake opens a set of fresh tasks in body/world/exam_<n>/<task_id>/TASK.md (statement and visible
examples only). After the wake the core verifies every solution.py the organism wrote on hidden cases with a
fresh nonce, running the solution in the sandbox in judge mode through a small harness the core writes into
body/tmp. A solution that crashes, times out or prints garbage fails cleanly; it is never a core error, and an
exam result never causes a revert.

state/world.json is the curriculum: per practice family its level (full marks at first sight at a level raise it
by JUMP_LEVELS, else two passes in a row by one, never past TOP_LEVEL; it never falls), the attempts and hidden cases passed at the current level (the mastery band), and when it
was last examined. Every world.reserved_every exam wakes the set comes from the RESERVED families instead: their
first-meeting pass rate is the novelty gauge, each reserved task is verified three times with different nonces
for the reliability gauge, and reserved results never move a practice level. Results are appended to
state/world.jsonl, each with its share of hidden cases passed; old exam folders are pruned to the last EXAMS_KEPT,
plus up to EXAMS_PINNED_MAX holding KEEP_FILE. What each result moved (core.outcome.FamilyGain) waits in state/world.json until a wake takes it (take_gains).

An exam is graded once, after the wake that held it, and is then closed: there is no re-grade. Its folder then holds
CLOSED_MARKER saying so, and its record in state/world.jsonl keeps when it closed: a solution written into a kept closed
folder after that is named in the next wake's note (closed_work_text), with where the open exam is. It is graded only
when the organism had a real chance at it: a wake the mind was absent for (core.lanes.mind_absent: ended by time
or by the node after almost no steps) and that wrote no solution leaves it open for the next wake, at most EXAM_HOLDS_MAX wakes in a row.
An exam graded before that rule, in such a wake, is voided at start (void_unanswered): its results stop counting.
An exam of a voided wake (core.node_watch: the model node was disrupted) is held for the next wake too, never graded
from it and never counted as a hold (hold_voided); after VOID_HOLDS_MAX voided wakes it is graded as it stands, so
voids can never keep an exam open for ever.
"""

from __future__ import annotations

import json
import logging
import random
import re
import secrets
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import asdict, dataclass, replace
from pathlib import Path

from core import exam_staged, winproc, world
from core.agi_gauges import agi_gauges
from core.lanes import mind_absent
from core.outcome import ALMOST_BAND, FamilyGain
from core.referee import JsonlLog
from core.settings import Paths, Settings
from core.snapshot import raw_path
from core.errors import SeedError
from core.exam_staged import PREVIOUS, STAGED, TOP_LEVEL
from core.tools import EXAM_PIN, QUIESCE_S, MembranePort, body_modified, read_body_bytes, write_inside
from core.vitals import read_state, write_state

log = logging.getLogger("organism.exams")

WORLD_STATE = "world.json"
WORLD_LOG = "world.jsonl"
PRACTICE, RESERVED = "practice", "reserved"
FAMILIES_PER_EXAM = 3
PASSES_TO_LEVEL_UP = 2
JUMP_LEVELS = 2  # a family passed with every case at its first exam at a level rises this many levels at once
RELIABILITY_RUNS = 3
EXAMS_KEPT = 20
EXAMS_PINNED_MAX = 10  # pinned exam folders kept past EXAMS_KEPT; no owner number was given, 10 chosen in P-51
KEEP_FILE = EXAM_PIN  # directly in an exam folder, any case, it pins the folder
UNPAID_KEPT = 200  # family results graded and not yet taken by a wake (take_gains); older ones are dropped
RUN_MARGIN_S = 10.0  # the least margin for interpreter start and import, beyond the task's own time limit
START_FACTOR = 3.0  # the margin is this many times a measured trivial sandboxed run, never under RUN_MARGIN_S
START_PROBE = "exam_start_probe_"  # the trivial script the start is measured with, in tmp/
PROBE_TIMEOUT_S = 120.0  # a start probe that takes this long gives the largest margin: START_FACTOR times this
SOLUTION = "solution.py"
EXAM_HOLDS_MAX = 3  # wakes in a row an exam stays open because the mind never answered; past that it is graded as it stands
VOID_HOLDS_MAX = 3  # voided wakes an exam stays open through, counted apart from EXAM_HOLDS_MAX; past that it is graded as it stands
CLOSED_TEXT = "The exam is now closed: there is no re-grade. Each family comes again in a later exam, at the level it has now."
CLOSED_MARKER = "CLOSED.md"  # written into an exam's folder when it is graded and closed
CLOSED_MARKER_TEXT = ("Exam {exam} was graded at wake {wake} and is closed. Nothing written in this folder is ever graded "
                      "again. Each family comes back in a later exam at its current level.\n")
LATE_WORK_TEXT = ("Closed exam folders written in after grading: {folders}. A closed exam is never graded again, so that "
                  "work is wasted.")
OPEN_EXAM_AT = "The open exam is in {folder}."
NO_EXAM_OPEN = "No exam is open now: each family comes back in a later exam at its current level."
HELD_TEXT = "the wake it was set in ended before the mind could answer it."
GRADING_FAILED_TEXT = ("it could not be graded after the last wake, because grading itself failed (the core logged why). "
                       "It is graded after this wake; your solutions may still change until then.")
_EXAM_FOLDER = re.compile(r"^exam_(\d+)$")
HARNESS = r'''
import contextlib, io, json, runpy, sys


def load(path):
    with contextlib.redirect_stdout(io.StringIO()):
        namespace = runpy.run_path(path, run_name="solution")
    return namespace["solve"]


def one(solve, x):
    try:
        with contextlib.redirect_stdout(io.StringIO()):
            y = solve(x)
        json.dumps(y, allow_nan=False)
        return y
    except BaseException:
        return {"__error__": "error"}


def main():
    request = json.loads(sys.stdin.read())
    try:
        solve = load(request["solution"])
        results = [one(solve, x) for x in request["inputs"]]
    except BaseException:
        results = [{"__error__": "error"} for _ in request["inputs"]]
    sys.__stdout__.write("\n" + request["marker"] + json.dumps(results) + "\n")


main()
'''


@dataclass(frozen=True)
class ExamTask:
    """One task of an open exam, as kept in state (never its hidden cases)."""

    family: str
    level: int
    seed: int
    task_id: str

    def as_dict(self) -> dict[str, object]:
        return {"family": self.family, "level": self.level, "seed": self.seed, "task_id": self.task_id}


@dataclass(frozen=True)
class Graded:
    """What one verification found: passed, and hidden cases passed of total."""

    passed: bool
    cases_passed: int
    cases_total: int


class ExamBook:
    """The curriculum, the open exam and the gauges. Thread-safe: the dashboard and the Driver read while wakes run."""

    def __init__(self, paths: Paths, settings: Callable[[], Settings], sandbox: MembranePort,
                 beat: Callable[[], None] = lambda: None, rng: random.Random | None = None) -> None:
        self._paths = paths
        self._settings = settings
        self._sandbox = sandbox
        self._beat = beat
        self._rng = rng or random.Random(secrets.randbits(64))
        self._lock = threading.RLock()
        self._file = paths.state / WORLD_STATE
        self._margin_s: float | None = None  # the start margin of the sitting being graded; measured on first use

    # ------------------------------------------------------------ state

    def _load(self) -> dict[str, object]:
        data = read_state(self._file)
        data.setdefault("exams", 0)
        data.setdefault("families", {})
        data.setdefault("reserved", {})
        data.setdefault("novelty", {"meetings": 0, "passed": 0})
        data.setdefault("reliability", {"runs": 0, "passes": 0})
        data.setdefault("pending", None)
        data.setdefault("unpaid", [])
        exam_staged.state(data)
        for family in world.families(PRACTICE):
            data["families"].setdefault(family, {"level": 1, "streak": 0, "last_exam": -1, "attempts": 0,  # type: ignore[union-attr]
                                                  "cases_passed": 0, "cases_total": 0})
        return data

    def _families(self, data: dict[str, object]) -> dict[str, dict[str, object]]:
        return data["families"]  # type: ignore[return-value]

    # ------------------------------------------------------------ reading

    def enabled(self) -> bool:
        return self._settings().world.enabled

    def levels(self) -> dict[str, int]:
        with self._lock:
            return {name: int(row["level"]) for name, row in self._families(self._load()).items()}  # type: ignore[call-overload]

    def level_total(self) -> int | None:
        """The world_level vital: the sum of practice levels, None while the World is switched off."""
        return sum(self.levels().values()) if self.enabled() else None

    def pass_rates(self) -> dict[str, float]:
        """Per practice family examined at its current level: the share of hidden cases passed there."""
        with self._lock:
            rows = self._families(self._load())
        return {name: round(int(row["cases_passed"]) / int(row["cases_total"]), 3)  # type: ignore[call-overload]
                for name, row in rows.items() if int(row["cases_total"])}  # type: ignore[call-overload]

    def pass_rate(self) -> float | None:
        rates = list(self.pass_rates().values())
        return round(sum(rates) / len(rates), 3) if rates and self.enabled() else None

    def pending(self) -> dict[str, object] | None:
        with self._lock:
            pending = self._load()["pending"]
        return pending if isinstance(pending, dict) else None

    def take_gains(self) -> tuple[FamilyGain, ...]:
        """What the exams graded since the last call moved, each handed out once to the wake paid for it."""
        with self._lock:
            data = self._load()
            unpaid = data["unpaid"]
            if not unpaid:
                return ()
            data["unpaid"] = []
            write_state(self._file, data)
        return tuple(_family_gain(row) for row in unpaid if isinstance(row, dict) and isinstance(row.get("family"), str))  # type: ignore[union-attr]

    def status(self) -> dict[str, object]:
        """For the dashboard, the Driver and runner status: per-family levels and rates, and the 9b gauges."""
        return world_status(self._paths)

    def closed_work_text(self) -> str:
        """For the wake's note: one plain line naming the kept closed exam folders that hold a solution written after
        their exam closed, and where the open exam is ("" when there are none). Only the last EXAMS_KEPT graded exams
        are looked at, each solution through the confined reader; a record or file that cannot be read is skipped."""
        graded = _graded(self._world_log().tail(EXAMS_KEPT))
        folders = [_exam_folder(int(entry["exam"])) for entry in graded if self._written_after_close(entry)]  # type: ignore[call-overload]
        if not folders:
            return ""
        pending = self.pending()
        where = OPEN_EXAM_AT.format(folder=pending["folder"]) if pending is not None else NO_EXAM_OPEN
        return f"{LATE_WORK_TEXT.format(folders=', '.join(folders))} {where}"

    def _written_after_close(self, entry: dict[str, object]) -> bool:
        """Whether a solution in a graded exam's folder was written after the exam closed: after the close time in its
        record or, for a record from before close times were kept, after its CLOSED_MARKER. With neither it is skipped."""
        body = self._paths.body
        folder = body / _exam_folder(int(entry["exam"]))  # type: ignore[call-overload]
        closed_at = _close_time(entry)
        if closed_at is None:
            closed_at = body_modified(body, folder / CLOSED_MARKER)
        if closed_at is None:
            return False
        written = (body_modified(body, folder / str(result.get("task_id")) / SOLUTION) for result in _results(entry))
        return any(modified is not None and modified > closed_at for modified in written)

    # ------------------------------------------------------------ opening an exam

    def open_exam(self, wake: int) -> str:
        """Write a fresh task set into body/world/exam_<n>/ and remember it. Returns the text for the wake context."""
        with self._lock:
            data = self._load()
            number = int(data["exams"]) + 1  # type: ignore[call-overload]
            kind = RESERVED if number % self._settings().world.reserved_every == 0 and world.families(RESERVED) else PRACTICE
            tasks = [self._task(data, family, kind) for family in self._draw(data, kind)]
            folder = _exam_folder(number)
            for task, generated in tasks:
                self._write_task(folder, task.task_id, generated.statement)
            data["exams"] = number
            data["pending"] = {"exam": number, "kind": kind, "wake": wake, "folder": folder,
                               "tasks": [task.as_dict() for task, _ in tasks]}
            self._begin_part(data, wake, folder, tasks)
            write_state(self._file, data)
        self._prune()
        return _exam_text(data["pending"])  # type: ignore[arg-type]

    def reopen(self, wake: int) -> str:
        """The open exam handed to this wake: the text for its context, saying why it is still open ("" when no exam
        is open). Held over from a wake the mind was absent for, or left open because grading could not run."""
        with self._lock:
            data = self._load()
            pending = data["pending"]
            if not isinstance(pending, dict):
                return ""
            held = pending.get("held_after") == pending.get("wake")
            pending["wake"] = wake
            write_state(self._file, data)
        why = (HELD_TEXT if held else GRADING_FAILED_TEXT)
        return f"This exam is still open: {why} {_exam_text(pending)}"

    def is_held(self) -> bool:
        """Whether the open exam was held open on purpose after its wake (grade_pending), waiting for the next one."""
        pending = self.pending()
        return pending is not None and pending.get("held_after") == pending.get("wake")

    def _draw(self, data: dict[str, object], kind: str) -> list[str]:
        """Practice: least recently examined first. Reserved: never met first, then least recently met."""
        if kind == PRACTICE:
            rows = self._families(data)
            names = sorted(rows, key=lambda name: (int(rows[name]["last_exam"]), name))
        else:
            met: dict[str, dict[str, object]] = data["reserved"]  # type: ignore[assignment]
            names = sorted(world.families(RESERVED), key=lambda name: (name in met, int(met.get(name, {}).get("met_exam", 0)), name))  # type: ignore[call-overload]
        return exam_staged.chain_first(data, names[:FAMILIES_PER_EXAM], FAMILIES_PER_EXAM)

    def _begin_part(self, data: dict[str, object], wake: int, folder: str, tasks: list[tuple[ExamTask, world.WorldTask]]) -> None:
        """A staged_build part in this exam: note the chain's first wake and copy the last part's solution beside its TASK.md."""
        chain = exam_staged.state(data)["chain"]
        task = next((task for task, _ in tasks if task.family == STAGED), None)
        if chain is None or task is None:
            return
        chain.setdefault("first_wake", wake)  # type: ignore[attr-defined]
        previous = chain.get("prev")  # type: ignore[attr-defined]
        source = read_body_bytes(self._paths.body, self._paths.body / previous / SOLUTION) if previous else None
        if source is not None:
            write_inside(self._paths.body, None, self._paths.body / folder / task.task_id / PREVIOUS, source, append=False)

    def _task(self, data: dict[str, object], family: str, kind: str) -> tuple[ExamTask, world.WorldTask]:
        if family == STAGED:
            level, seed = exam_staged.issue(data, self._rng)
            generated = world.generate(family, level, seed)
            return ExamTask(family, level, seed, generated.task_id), generated
        level = int(self._families(data)[family]["level"]) if kind == PRACTICE else 1  # type: ignore[call-overload]
        generated = world.generate(family, level, self._rng.randrange(2 ** 31))
        return ExamTask(family, level, generated.seed, generated.task_id), generated

    # ------------------------------------------------------------ grading

    def grade_pending(self, answered: bool = True) -> str:
        """Verify every task of the open exam, move levels and gauges, log, close it. Returns the journal line
        ("" when no exam was open). Never raises for what the organism wrote.

        answered False means the wake that held it never answered (mind_absent): with no solution written either,
        the exam stays open for the next wake instead, at most EXAM_HOLDS_MAX wakes in a row."""
        pending = self.pending()
        if pending is None:
            return ""
        if not answered and not self._any_solution(pending):
            held = self._hold(pending)
            if held:
                return held
        self._margin_s = None  # a new sitting measures the start again, when it first runs a solution
        results = [(ExamTask(**task), self._verify_task(pending, ExamTask(**task)))  # type: ignore[arg-type]
                   for task in pending["tasks"]]  # type: ignore[union-attr]
        with self._lock:
            data = self._load()
            record = self._record_reserved if pending["kind"] == RESERVED else self._record_practice
            graded = [(self._record_staged if task.family == STAGED else record)(data, int(pending["exam"]), task, runs)  # type: ignore[call-overload]
                      for task, runs in results]
            data["unpaid"] = [*data["unpaid"], *(asdict(moved) for _, moved in graded)][-UNPAID_KEPT:]  # type: ignore[misc]
            data["pending"] = None
            write_state(self._file, data)
        closed_at = time.time()
        self._mark_closed(pending)
        line = f"exam {pending['exam']} ({pending['kind']}): " + "; ".join(text for text, _ in graded) + f". {CLOSED_TEXT}"
        self._world_log().append({
            "exam": pending["exam"], "kind": pending["kind"], "wake": pending.get("wake"), "holds": pending.get("holds", 0),
            "closed_at": closed_at, "results": [{"family": task.family, "level": task.level, "task_id": task.task_id,
                                                 "share": _first_share(runs), "runs": [run.__dict__ for run in runs]}
                                                for task, runs in results]})
        return line

    def _mark_closed(self, pending: dict[str, object]) -> None:
        """Write CLOSED_MARKER into the closed exam's folder by the same confined write as TASK.md, so the folder itself
        says it is never graded again. A failure is logged and never raised: the grading stands either way."""
        folder = str(pending["folder"])
        try:
            self._write_body(f"{folder}/{CLOSED_MARKER}", CLOSED_MARKER_TEXT.format(exam=pending["exam"], wake=pending.get("wake")))
        except (OSError, SeedError) as error:
            log.warning("%s/%s could not be written (%s): exam %s is graded and closed all the same, but its folder does not "
                        "say so. Check that %s is a plain folder inside the body, not a link, and that the disk has room",
                        folder, CLOSED_MARKER, error, pending["exam"], folder)

    def _any_solution(self, pending: dict[str, object]) -> bool:
        folder = self._paths.body / str(pending["folder"])
        return any(read_body_bytes(self._paths.body, folder / str(task["task_id"]) / SOLUTION) is not None  # type: ignore[index]
                   for task in pending["tasks"])  # type: ignore[union-attr]

    def _hold(self, pending: dict[str, object]) -> str:
        """Keep the open exam open for the next wake: the journal line, or "" when it was held EXAM_HOLDS_MAX wakes
        in a row already and is graded as it stands."""
        holds = int(pending.get("holds", 0))  # type: ignore[call-overload]
        if holds >= EXAM_HOLDS_MAX:
            log.info("exam %s was held open %d wakes in a row without an answer: it is graded as it stands", pending["exam"], holds)
            return ""
        with self._lock:
            data = self._load()
            data["pending"] = pending | {"holds": holds + 1, "held_after": pending.get("wake")}
            write_state(self._file, data)
        return (f"exam {pending['exam']} ({pending['kind']}) was not graded: in the wake that held it the model node never "
                f"answered and no solution was written. It stays open and is shown again at the next wake "
                f"(held {holds + 1} of at most {EXAM_HOLDS_MAX} wakes; after that it is graded as it stands)")

    def hold_voided(self, wake: int) -> str:
        """The open exam of a voided wake (core.node_watch) stays open for the next wake, never graded from it and
        never counted as one of its EXAM_HOLDS_MAX holds: the node failed, not the organism. Its folder is set back to
        how the core issued it (_reissue), so nothing the voided wake wrote there carries on. Held through
        VOID_HOLDS_MAX voided wakes already, it is graded as it stands instead. Call it with every sandboxed process
        ended. The journal line, or "" when no exam of that wake is open."""
        with self._lock:
            data = self._load()
            pending = data["pending"]
            if not isinstance(pending, dict) or pending.get("wake") != wake:
                return ""
            void_holds = int(pending.get("void_holds", 0))  # type: ignore[call-overload]
            if void_holds < VOID_HOLDS_MAX:
                data["pending"] = pending | {"held_after": wake, "void_holds": void_holds + 1}
                write_state(self._file, data)
        if void_holds >= VOID_HOLDS_MAX:
            log.info("exam %s was held through %d voided wakes: it is graded as it stands", pending["exam"], void_holds)
            return self.grade_pending()
        self._reissue(pending)
        return (f"exam {pending['exam']} ({pending['kind']}) was not graded: the wake that held it was voided. It stays "
                f"open, set back to how it was issued, and is shown again at the next wake (voided {void_holds + 1} of "
                f"at most {VOID_HOLDS_MAX} times; after that it is graded as it stands)")

    def _reissue(self, pending: dict[str, object]) -> None:
        """Delete the exam's folder by its pinned raw path and write every TASK.md again from the core's record (the
        same family, level and seed always give the same task). Only that folder: the rest of world/ stays. Any
        failure is logged and never raised: the exam stays held and the wake is voided either way."""
        folder = str(pending["folder"])
        try:
            tasks = [ExamTask(**raw) for raw in pending["tasks"]]  # type: ignore[union-attr]
            _delete_if_there(self._paths.body / folder)
            for task in tasks:
                self._write_task(folder, task.task_id, world.generate(task.family, task.level, task.seed).statement)
        except Exception:
            log.exception("%s could not be set back to how it was issued: what the voided wake wrote there may stay. "
                          "Check the folder; the exam stays held either way", folder)

    def _write_task(self, folder: str, task_id: str, statement: str) -> None:
        self._write_body(f"{folder}/{task_id}/TASK.md", statement)

    def _write_body(self, relative: str, text: str) -> None:
        """Write text to body/<relative> through the confined write: never through a link swapped in on the way."""
        write_inside(self._paths.body, None, self._paths.body / relative, text.encode("utf-8"), append=False)

    def _verify_task(self, pending: dict[str, object], task: ExamTask) -> list[Graded]:
        runs = RELIABILITY_RUNS if pending["kind"] == RESERVED and task.family != STAGED else 1
        solution = self._paths.body / str(pending["folder"]) / task.task_id / SOLUTION
        generated = world.generate(task.family, task.level, task.seed)
        return [self._verify_once(generated, solution) for _ in range(runs)]

    def _verify_once(self, task: world.WorldTask, solution: Path) -> Graded:
        self._beat()
        if read_body_bytes(self._paths.body, solution) is None:
            cases = len(world.hidden_cases(task, 0))
            return Graded(False, 0, cases)
        verdict = world.verify(task, lambda inputs: self._run_cases(task, solution, inputs), secrets.randbits(62))
        return Graded(verdict.passed, verdict.cases_passed, verdict.cases_total)

    def _run_cases(self, task: world.WorldTask, solution: Path, inputs: list[object]) -> list[object]:
        """solve(x) for every input, in the sandbox as the judge. Any failure is a clean per-case error."""
        marker = f"@@exam-{secrets.token_hex(8)}@@"
        harness = self._paths.body / "tmp" / f"exam_harness_{secrets.token_hex(6)}.py"
        write_inside(self._paths.body, None, harness, HARNESS.encode("utf-8"), append=False)
        request = json.dumps({"solution": str(solution), "inputs": inputs, "marker": marker})
        try:
            result = self._sandbox.run_python(harness, [], task.time_limit_s + self._start_margin(), request, judge=True, beat=self._beat)
        except (OSError, SeedError) as error:
            log.warning("the sandbox could not run the exam solution %s (%s); it counts as failed", solution, error)
            return [{"__error__": "error"} for _ in inputs]
        finally:
            self._sandbox.quiesce(QUIESCE_S)
        if result.timed_out:
            return [{"__error__": "timeout"} for _ in inputs]
        return _parsed(result.stdout, marker, len(inputs))

    def _start_margin(self) -> float:
        """The time a solution run gets beyond its task's limit: START_FACTOR times a trivial sandboxed run, measured
        once per sitting, never under RUN_MARGIN_S. A probe that cannot run leaves RUN_MARGIN_S (logged)."""
        if self._margin_s is None:
            self._margin_s = max(RUN_MARGIN_S, START_FACTOR * self._probe_start())
        return self._margin_s

    def _probe_start(self) -> float:
        """Seconds a trivial script takes to start and end in the sandbox as the judge, on this machine now. Only the
        run is timed, not writing the probe or the cleanup after it; the probe is deleted from body/tmp afterwards."""
        probe = self._paths.body / "tmp" / f"{START_PROBE}{secrets.token_hex(6)}.py"
        try:
            write_inside(self._paths.body, None, probe, b"pass\n", append=False)
            started = time.monotonic()
            result = self._sandbox.run_python(probe, [], PROBE_TIMEOUT_S, "", judge=True, beat=self._beat)
            took = time.monotonic() - started
        except (OSError, SeedError) as error:
            log.warning("the sandbox start could not be measured (%s); exam runs get the least margin, %.0f s", error, RUN_MARGIN_S)
            return 0.0
        finally:
            self._sandbox.quiesce(QUIESCE_S)
            _remove_probe(probe)
        return PROBE_TIMEOUT_S if result.timed_out else max(float(result.duration_s), took)

    def _record_practice(self, data: dict[str, object], exam: int, task: ExamTask, runs: list[Graded]) -> tuple[str, FamilyGain]:
        """Count one practice result at its family's level and move the level (_new_level); the journal text and
        what it moved."""
        row = self._families(data)[task.family]
        run = runs[0]
        change, full = _share_change(row, task.level, _first_share(runs)), _full_marks(run)
        row.update(last_exam=exam, attempts=int(row["attempts"]) + 1, cases_passed=int(row["cases_passed"]) + run.cases_passed,  # type: ignore[call-overload]
                   cases_total=int(row["cases_total"]) + run.cases_total, streak=int(row["streak"]) + 1 if run.passed else 0)  # type: ignore[call-overload]
        level = _new_level(row, task.level, full)
        if level > task.level:
            row.update(level=level, streak=0, attempts=0, cases_passed=0, cases_total=0)
            text = f"{task.family} passed ({run.cases_passed}/{run.cases_total}) and rose to level {level}"
            return text, FamilyGain(task.family, level - task.level, change, full_marks=full)
        text = f"{task.family} level {task.level} {'passed' if run.passed else 'failed'} ({run.cases_passed}/{run.cases_total})"
        return text, FamilyGain(task.family, 0, change, full_marks=full)

    def _record_reserved(self, data: dict[str, object], exam: int, task: ExamTask, runs: list[Graded]) -> tuple[str, FamilyGain]:
        met: dict[str, dict[str, object]] = data["reserved"]  # type: ignore[assignment]
        first = task.family not in met
        if first:
            met[task.family] = {"met_exam": exam, "first_passed": runs[0].passed}
            novelty: dict[str, int] = data["novelty"]  # type: ignore[assignment]
            novelty["meetings"] += 1
            novelty["passed"] += int(runs[0].passed)
        else:
            met[task.family]["met_exam"] = exam
        passes = sum(run.passed for run in runs)
        if task.family != STAGED:  # a staged part is one sitting of a chain, never a repeated run
            reliability: dict[str, int] = data["reliability"]  # type: ignore[assignment]
            reliability["runs"] += len(runs)
            reliability["passes"] += passes
        text = f"{task.family} (reserved, {'first meeting' if first else 'met before'}) passed {passes} of {len(runs)} runs"
        return text, FamilyGain(task.family, first_pass=first and runs[0].passed, full_marks=_full_marks(runs[0]))

    def _record_staged(self, data: dict[str, object], exam: int, task: ExamTask, runs: list[Graded]) -> tuple[str, FamilyGain]:
        """One staged_build part: met as a reserved family (the first meeting is the novelty gauge), then the chain moves."""
        _, gain = self._record_reserved(data, exam, task, runs)
        pending: dict[str, object] = data["pending"]  # type: ignore[assignment]
        where = f"{pending['folder']}/{task.task_id}"
        text, risen = exam_staged.settle(data, task.seed, runs[0].passed, where, int(pending.get("wake", 0)))  # type: ignore[call-overload]
        return text, replace(gain, levels_risen=risen)

    def _world_log(self) -> JsonlLog:
        """state/world.jsonl: one row per graded exam."""
        return JsonlLog(self._paths.state / WORLD_LOG, self._settings().storage.jsonl_max_bytes)

    # ------------------------------------------------------------ voiding

    def void_unanswered(self, history: list[dict[str, object]]) -> list[int]:
        """Void every graded exam whose wake (by its history row) the mind never answered (mind_absent) and in which
        every run passed nothing (_voidable: never one graded at the bound): its results stop counting in pass rates,
        reliability and first meetings, and its reserved families wait to be met again. Idempotent (state/world.json lists the voided exams). Returns the
        exams voided now."""
        absent = {row.get("wake") for row in history if mind_absent(row)}
        with self._lock:
            data = self._load()
            done = data.setdefault("void", [])
            entries = self._entries(data)
            voided = [entry for entry in entries if entry.get("wake") in absent and entry.get("exam") not in done  # type: ignore[operator]
                      and _voidable(entry)]
            for entry in voided:
                done.append(entry["exam"])  # type: ignore[union-attr]
                live = [item for item in entries if item.get("exam") not in done]  # type: ignore[operator]
                (self._void_reserved if entry.get("kind") == RESERVED else self._void_practice)(data, entry, live)
            if voided:
                write_state(self._file, data)
        return [int(entry["exam"]) for entry in voided]  # type: ignore[call-overload]

    def _entries(self, data: dict[str, object]) -> list[dict[str, object]]:
        """Every graded exam in state/world.jsonl, oldest first."""
        return _graded(self._world_log().tail(int(data["exams"]) + 1))  # type: ignore[call-overload]

    def _void_practice(self, data: dict[str, object], entry: dict[str, object], live: list[dict[str, object]]) -> None:
        """Take a voided practice result out of its family's counts at its level; a family that rose since has
        counts of a later level only, which the voided result never touched."""
        for result, run in _first_runs(entry):
            row = self._families(data).get(str(result.get("family")))
            if row is None or row.get("level") != result.get("level"):
                continue
            row["attempts"] = max(0, int(row["attempts"]) - 1)  # type: ignore[call-overload]
            row["cases_total"] = max(0, int(row["cases_total"]) - int(run.get("cases_total", 0)))  # type: ignore[call-overload]
            row["streak"] = _trailing_passes(live, str(result.get("family")), int(row["level"]))  # type: ignore[call-overload]
            shares = _shares(live, str(result.get("family")), int(row["level"]))  # type: ignore[call-overload]
            row.update(last_share=shares[-1] if shares else None, best_share=max(shares, default=None), share_level=row["level"])

    def _void_reserved(self, data: dict[str, object], entry: dict[str, object], live: list[dict[str, object]]) -> None:
        reliability: dict[str, int] = data["reliability"]  # type: ignore[assignment]
        for result in _results(entry):
            runs = [run for run in result.get("runs", []) if isinstance(run, dict) and result.get("family") != STAGED]  # type: ignore[union-attr]
            reliability["runs"] = max(0, reliability["runs"] - len(runs))
            reliability["passes"] = max(0, reliability["passes"] - sum(bool(run.get("passed")) for run in runs))
            self._unmeet(data, str(result.get("family")), int(entry["exam"]), live)  # type: ignore[call-overload]

    def _unmeet(self, data: dict[str, object], family: str, exam: int, live: list[dict[str, object]]) -> None:
        """A reserved family's meeting in a voided exam no longer counts: when it was the first, the next live
        meeting becomes the first, or the family waits to be met again."""
        met: dict[str, dict[str, object]] = data["reserved"]  # type: ignore[assignment]
        meetings = [(int(item["exam"]), run) for item in live if item.get("kind") == RESERVED  # type: ignore[call-overload]
                    for result, run in _first_runs(item) if result.get("family") == family]
        if family not in met:
            return
        if any(number < exam for number, _ in meetings):
            met[family]["met_exam"] = max(number for number, _ in meetings)
            return
        novelty: dict[str, int] = data["novelty"]  # type: ignore[assignment]
        novelty["meetings"] = max(0, novelty["meetings"] - 1)
        novelty["passed"] = max(0, novelty["passed"] - int(bool(met[family].get("first_passed"))))
        later = sorted(meetings, key=lambda meeting: meeting[0])
        if not later:
            del met[family]
            return
        first_passed = bool(later[0][1].get("passed"))
        met[family] = {"met_exam": later[-1][0], "first_passed": first_passed}
        novelty["meetings"] += 1
        novelty["passed"] += int(first_passed)

    # ------------------------------------------------------------ pruning

    def _prune(self) -> None:
        """Keep the last EXAMS_KEPT exam folders in body/world and the pinned ones (_prunable); older ones are deleted
        inside world/ opened as a plain folder, so a link swapped in for world/ is never followed."""
        try:
            with winproc.open_folder(raw_path(self._paths.body / "world")) as handle:
                names = [entry.name for entry in winproc.iter_children(handle) if _EXAM_FOLDER.match(entry.name)]
                _delete_old_exams(handle, _prunable(handle, sorted(names, key=lambda item: int(_EXAM_FOLDER.match(item).group(1)))))  # type: ignore[union-attr]
        except OSError as error:
            log.warning("world/ could not be listed to prune old exams (%s); it is tried again at the next exam", error)


def _prunable(world_folder: winproc.RawHandle, names: list[str]) -> list[str]:
    """names (oldest first) to delete: all but the last EXAMS_KEPT and the oldest EXAMS_PINNED_MAX pinned ones."""
    pinned = [name for name in names if _is_pinned(world_folder, name)]
    if len(pinned) > EXAMS_PINNED_MAX:
        log.warning("%d exam folders hold %s; only the oldest %d are kept from pruning: %s", len(pinned), KEEP_FILE,
                    EXAMS_PINNED_MAX, ", ".join(pinned[EXAMS_PINNED_MAX:]))
    kept = set(pinned[:EXAMS_PINNED_MAX])
    return [name for name in names[:-EXAMS_KEPT] if name not in kept]


def _is_pinned(world_folder: winproc.RawHandle, name: str) -> bool:
    """Whether exam folder name (opened as a plain folder) holds a plain file KEEP_FILE."""
    try:
        with winproc.open_folder(name, parent=world_folder) as folder:
            return any(entry.name.casefold() == KEEP_FILE.casefold() and not entry.is_folder and not entry.is_link
                       for entry in winproc.iter_children(folder))
    except OSError:  # a link or an unreadable folder pins nothing
        return False


def _delete_old_exams(world_folder: winproc.RawHandle, names: list[str]) -> None:
    """Delete each named exam folder inside the open world/ folder; one that cannot go is tried again next time."""
    for name in names:
        try:
            winproc.delete_tree(name, parent=world_folder)
        except OSError as error:
            log.warning("the old exam folder world/%s could not be deleted (%s); tried again at the next exam", name, error)


def _delete_if_there(folder: Path) -> None:
    """Delete folder inside its parent opened as a plain folder (never through a link swapped in for it); a folder
    already gone is fine."""
    try:
        with winproc.open_folder(raw_path(folder.parent)) as handle:
            winproc.delete_tree(folder.name, parent=handle)
    except FileNotFoundError:
        return


def _voidable(entry: dict[str, object]) -> bool:
    """A graded exam the start repair may void: every run passed nothing, and it was not graded at the bound (its holds
    used up, EXAM_HOLDS_MAX): such a result stands, so an exam can never be dodged by never answering."""
    holds = entry.get("holds", 0)
    at_bound = isinstance(holds, int) and holds >= EXAM_HOLDS_MAX
    return not at_bound and not any(run.get("cases_passed") for _, run in _runs(entry))


def _exam_folder(number: int) -> str:
    """The body-relative folder exam number is issued in."""
    return f"world/exam_{number}"


def _graded(rows: Sequence[object]) -> list[dict[str, object]]:
    """The rows of state/world.jsonl that are graded exams (an exam number and a results list), oldest first."""
    return [row for row in rows if isinstance(row, dict) and isinstance(row.get("exam"), int) and isinstance(row.get("results"), list)]


def _close_time(entry: dict[str, object]) -> float | None:
    """When a graded exam closed (seconds since the epoch), from its record; None for a record without one."""
    closed_at = entry.get("closed_at")
    return float(closed_at) if isinstance(closed_at, (int, float)) and not isinstance(closed_at, bool) else None


def _results(entry: dict[str, object]) -> list[dict[str, object]]:
    """The per-task results of one graded exam in state/world.jsonl."""
    return [result for result in entry.get("results", []) if isinstance(result, dict)]  # type: ignore[union-attr]


def _runs(entry: dict[str, object]) -> list[tuple[dict[str, object], dict[str, object]]]:
    """Every run of every task of one graded exam, with its task's result."""
    return [(result, run) for result in _results(entry) for run in result.get("runs", []) if isinstance(run, dict)]  # type: ignore[union-attr]


def _first_runs(entry: dict[str, object]) -> list[tuple[dict[str, object], dict[str, object]]]:
    """The first run of each task (the one levels and first meetings count), with its task's result."""
    firsts: dict[int, tuple[dict[str, object], dict[str, object]]] = {}
    for result, run in _runs(entry):
        firsts.setdefault(id(result), (result, run))
    return list(firsts.values())


def _practice_runs(entries: list[dict[str, object]], family: str, level: int) -> list[dict[str, object]]:
    """The first run of every practice result of family at level in entries, oldest first."""
    return [run for entry in entries if entry.get("kind") == PRACTICE for result, run in _first_runs(entry)
            if result.get("family") == family and result.get("level") == level]


def _trailing_passes(entries: list[dict[str, object]], family: str, level: int) -> int:
    """A practice family's streak as the live record gives it: its passes in a row at level, newest last."""
    streak = 0
    for run in _practice_runs(entries, family, level):
        streak = streak + 1 if run.get("passed") else 0
    return streak


def _shares(entries: list[dict[str, object]], family: str, level: int) -> list[float]:
    """A practice family's share at level in each live exam there, oldest first."""
    return [_share(int(_count(run.get("cases_passed"))), int(_count(run.get("cases_total")))) or 0.0
            for run in _practice_runs(entries, family, level)]


def _full_marks(run: Graded) -> bool:
    return run.passed and run.cases_passed == run.cases_total


def _new_level(row: dict[str, object], level: int, full: bool) -> int:
    """The level after a result counted in row: JUMP_LEVELS up for full marks at the first exam at this level, one up
    after PASSES_TO_LEVEL_UP passes in a row, never past TOP_LEVEL; level itself otherwise (a fail holds)."""
    if int(row["level"]) != level:  # type: ignore[call-overload]
        return level
    if full and int(row["attempts"]) == 1:  # type: ignore[call-overload]
        return min(TOP_LEVEL, level + JUMP_LEVELS)
    return min(TOP_LEVEL, level + 1) if int(row["streak"]) >= PASSES_TO_LEVEL_UP else level  # type: ignore[call-overload]


def _first_share(runs: list[Graded]) -> float:
    """The share of hidden cases the first run passed (the run levels and first meetings count)."""
    return _share(runs[0].cases_passed, runs[0].cases_total) or 0.0


def _share_change(row: dict[str, object], level: int, share: float) -> float:
    """How far share beats the best share at this level (a high-water mark, new per level), else 0: a near miss
    that becomes a pass counts, and tanking one exam to ace the next is never paid again."""
    best = row.get("best_share") if row.get("share_level") == level else None
    known = isinstance(best, (int, float)) and not isinstance(best, bool)
    gained = round(share - float(best), 3) if known and share > float(best) else 0.0  # type: ignore[arg-type]
    row.update(last_share=share, best_share=max(share, float(best)) if known else share, share_level=level)  # type: ignore[arg-type]
    return gained


def _count(value: object) -> float:
    """A number from a state record; anything else (missing, text, true or false) counts as 0."""
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _family_gain(row: dict[str, object]) -> FamilyGain:
    """A FamilyGain from its state/world.json form; a malformed field counts as nothing moved."""
    return FamilyGain(str(row["family"]), int(_count(row.get("levels_risen"))), _count(row.get("share_change")),
                      row.get("first_pass") is True, row.get("full_marks") is True)


def _exam_text(pending: dict[str, object]) -> str:
    """The open exam as a wake's context shows it."""
    listing = "\n".join(f"- {pending['folder']}/{task['task_id']}/TASK.md ({task['family']}, level {task['level']})"  # type: ignore[index]
                        for task in pending["tasks"])  # type: ignore[union-attr]
    return (f"Exam {pending['exam']} ({pending['kind']}): write {SOLUTION} beside each TASK.md, defining solve(x). The core "
            f"grades each on hidden cases once, after this wake; then the exam is closed and never graded again.\n{listing}")


def _parsed(stdout: str, marker: str, count: int) -> list[object]:
    """The harness's results after its marker, or one error per case when the output is garbage."""
    for line in reversed(stdout.splitlines()):
        if not line.startswith(marker):
            continue
        try:
            results = json.loads(line[len(marker):])
        except ValueError:
            break
        if isinstance(results, list) and len(results) == count:
            return results
        break
    return [{"__error__": "error"} for _ in range(count)]


def _share(passed: int, total: int) -> float | None:
    return round(passed / total, 3) if total else None


def _remove_probe(probe: Path) -> None:
    """Delete the start probe once it ran; one that cannot be deleted goes when body/tmp is emptied at the next wake."""
    try:
        probe.unlink(missing_ok=True)
    except OSError as error:
        log.warning("the exam start probe %s could not be deleted (%s); body/tmp is emptied at the next wake", probe.name, error)


def world_status(paths: Paths) -> dict[str, object]:
    """Read only, from state/world.json: level and pass rate per practice family, the reserved families met, the
    novelty gauge (first-meeting pass rate) and the reliability gauge (pass rate over repeated runs)."""
    data = read_state(paths.state / WORLD_STATE)
    rows: dict[str, dict[str, object]] = data.get("families") if isinstance(data.get("families"), dict) else {}  # type: ignore[assignment]
    novelty = data.get("novelty") if isinstance(data.get("novelty"), dict) else {}
    reliability = data.get("reliability") if isinstance(data.get("reliability"), dict) else {}
    families = {name: _family_status(rows.get(name, {})) for name in world.families(PRACTICE)}
    staged = exam_staged.status(data)
    return {
        "families": families, "level_total": sum(int(row["level"]) for row in families.values()),  # type: ignore[call-overload]
        "exams": int(data.get("exams", 0)),  # type: ignore[call-overload]
        "reserved_met": sorted((data.get("reserved") or {}).keys()) if isinstance(data.get("reserved"), dict) else [],  # type: ignore[union-attr]
        "reserved_waiting": len(world.families(RESERVED)),
        "novelty": {"meetings": novelty.get("meetings", 0), "first_meeting_pass_rate": _share(int(novelty.get("passed", 0)), int(novelty.get("meetings", 0)))},  # type: ignore[union-attr, call-overload]
        "reliability": {"runs": reliability.get("runs", 0), "pass_rate": _share(int(reliability.get("passes", 0)), int(reliability.get("runs", 0)))},  # type: ignore[union-attr, call-overload]
        "pending": data.get("pending") is not None,
        "staged": staged,
    } | agi_gauges(families, staged)  # type: ignore[arg-type]


def _family_status(row: dict[str, object]) -> dict[str, object]:
    """One practice family for the dashboard and the Driver: level, pass rate there, last exam's share, and whether
    the pass rate sits in the mastery drive's ALMOST_BAND."""
    rate = _share(int(_count(row.get("cases_passed"))), int(_count(row.get("cases_total"))))
    last = row.get("last_share")
    return {"level": int(_count(row.get("level", 1))), "pass_rate": rate, "last_share": last if isinstance(last, float) else None,
            "in_band": rate is not None and ALMOST_BAND[0] <= rate <= ALMOST_BAND[1]}


def world_text(paths: Paths) -> str:
    """The World in words, for the Driver's view: level and pass rate per family, then the 9b gauges."""
    status = world_status(paths)
    families: dict[str, dict[str, object]] = status["families"]  # type: ignore[assignment]
    lines = [f"- {name}: level {row['level']}, pass rate at that level {row['pass_rate'] if row['pass_rate'] is not None else 'not examined yet'}"
             f", last exam {row['last_share']}{', in the 30 to 80 percent band' if row['in_band'] else ''}"
             for name, row in families.items()]
    novelty, reliability = status["novelty"], status["reliability"]
    lines.append(f"- novelty (first-meeting pass rate on reserved families): {novelty} over {len(status['reserved_met'])} met")  # type: ignore[arg-type]
    lines.append(f"- reliability (pass rate over repeated runs of reserved tasks): {reliability}")
    return f"{status['exams']} exams so far, level total {status['level_total']}\n" + "\n".join(lines)
