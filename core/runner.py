"""Entry point: setup, run (the forever loop), status, doctor, open.

    python core\\runner.py setup                  location-dependent preparation, idempotent
    python core\\runner.py run [--max-wakes N]    the heartbeat; dashboard included
    python core\\runner.py status                 JSON
    python core\\runner.py doctor                 JSON of what this machine offers; changes nothing
    python core\\runner.py open [--print]         the dashboard as its owner: a single-use address (core.owner_key),
                                                 opened in the default browser, or printed
    python core\\runner.py open --if-none         the same, unless a page of this run's dashboard is open already
    python core\\runner.py selfapply-suite <id>   the core's own child: the kernel suite with a candidate cortex (P-41 P4)

No exception ends the loop: it is caught at the wake boundary, logged and
recorded. After every wake the steering (core.driver.Steering) records its
speed, evaluates the alarms and runs the Driver when due; it can never stop
the loop either. state/STOP pauses (the dashboard stays up), state/SHUTDOWN exits.
A wake whose model node restarted or stopped answering is voided, not carried on (core.node_watch): the runner
then waits for the node to answer before a fresh wake starts. A wake the runner itself was stopped in is voided
at the next start.
When the core's own working set passes ram.core_limit_mb the runner exits
with RESTART_EXIT_CODE and start.ps1 starts it again.
"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import argparse
import dataclasses
import json
import logging
import logging.handlers
import os
import shutil
import threading
import time
import webbrowser
from collections.abc import Callable
from typing import Protocol

from core.alarms import CORTEX_DAMAGED, QUARANTINE, MindReach, evaluate_voids, open_alarms, quarantine_measure, update_alarm
from core.cortex_host import PolicyHost
from core.driver import Steering
from core.errors import InstanceError, SandboxError, SeedError, SetupError, ShutdownRequested, SnapshotError
from core.exams import WORLD_LOG
from core.fence import BACKUPS_FOLDER, load_fence
from core.install import (
    FullSandbox, PidFile, SandboxLimitSource, body_repo, doctor, make_sandbox, selftest_dict, setup, setup_problem, status,
)
from core.lanes import FLIGHT_FILE, FlightRecorder, LanePool
from core.llm import ModelClient, OpenAIChatClient
from core.node_watch import RESTARTED, WAITING_FOR_NODE, await_node
from core.owner_changes import note_core_code
from core.owner_key import TICKET_LIFETIME_S, PageWait, issue_ticket, owner_url, page_already_open
from core.referee import Journal, JsonlLog, Referee, RefereeTimes, WakeRecord
from core.selfapply import (
    HISTORY_WATCHED, CortexRunner, SelfApply, StartFacts, count_start, cortex_repo, end_suites, exam_sittings, reconcile_at_start, run_suite,
    wake_finished,
)
from core.settings import ModelSettings, Paths, Settings, apply_options, load_settings, read_options
from core.snapshot import BodyRepo
from core.speed import Pace, SpeedMeter, speed_log
from core.tools import Fence, MeteredSandbox
from core.vitals import SIZE_WALKS_FILE, VOIDED, WALKS, SizeLedger, core_working_set_mb
from core.wake import LiveStatus, Organism, finished_outcome, repair_world_record, void_interrupted_wake, wake_once, wake_time_s

log = logging.getLogger("organism.runner")

RESTART_EXIT_CODE = 75
BACKUPS_KEPT = 7
BUNDLE_NAME = "body.bundle"
# state files that restore the organism beside its body history; none holds a secret, one missing is skipped
RESTORE_FILES = ("world.json", "drives.json", "loops.json", "registry.json", "score.json", "tuning.json",
                 "check_times.json", "creature.json", "lineages.json")
SETUP_EXIT_CODE = 2
INSTANCE_EXIT_CODE = 3
QUARANTINE_PAUSED = "paused: quarantine over its limit"
HEARTBEAT_INTERVAL_S = 30.0
DASHBOARD_RETRY_FIRST_S = 5.0
DASHBOARD_RETRY_CAP_S = 300.0


# ---------------------------------------------------------------- wiring to the membrane

class ProjectFence:
    """The membrane's fence (state/fence.json) read fresh on every check. An unreadable fence refuses everything."""

    def __init__(self, project_root: Path) -> None:
        self._root = project_root

    def is_fenced_path(self, path: Path) -> bool:
        try:
            return load_fence(self._root).is_fenced_path(path)
        except SandboxError as error:
            log.error("fence unreadable, refusing the path: %s", error)
            return True

    def is_forbidden_host(self, host: str) -> bool:
        try:
            return load_fence(self._root).is_forbidden_host(host)
        except SandboxError as error:
            log.error("fence unreadable, refusing the host: %s", error)
            return True

    def wall_problem(self, path: Path | str) -> str | None:
        """core.fence.Fence.wall_problem on the fence as it is now; an unreadable fence closes every path."""
        try:
            return load_fence(self._root).wall_problem(path)
        except SandboxError as error:
            return f"the fence cannot be read ({error}), so no path is reached. Tell the owner"

    def lent_addresses(self, host: str, port: int, lan: bool, dashboard_port: int) -> list[str]:
        """core.fence.Fence.lent_addresses on the fence as it is now. Raises SandboxError for anything it refuses."""
        return load_fence(self._root).lent_addresses(host, port, lan, dashboard_port)


# ---------------------------------------------------------------- the loop

class Heartbeat:
    """state/heartbeat, touched at most every interval_s. start.ps1 restarts a runner whose heartbeat goes stale.
    A model call touches it too, from its watchdog's tick (core.llm), only while its attempt is within its time:
    a read stuck past that lets the heartbeat go stale, so start.ps1 restarts the runner."""

    def __init__(self, path: Path, interval_s: float = HEARTBEAT_INTERVAL_S, clock: Callable[[], float] = time.monotonic) -> None:
        self._path = path
        self._interval_s = interval_s
        self._clock = clock
        self._lock = threading.Lock()
        self._last: float | None = None

    def beat(self) -> None:
        """Touch the heartbeat unless it was touched within interval_s; a missing file is always written again."""
        with self._lock:
            now = self._clock()
            if self._last is not None and now - self._last < self._interval_s and self._path.is_file():
                return
            self._last = now
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            self._path.write_text(time.strftime("%Y-%m-%d %H:%M:%S"), encoding="utf-8")
        except OSError as error:
            log.warning("could not touch the heartbeat %s: %s", self._path, error)


class Runner:
    def __init__(
        self, paths: Paths, base: Settings, sandbox: FullSandbox, fence: Fence, *,
        client_factory: Callable[[ModelSettings, Callable[[], bool]], ModelClient],
        sleep: Callable[[float], None] = time.sleep, working_set_mb: Callable[[], float] = core_working_set_mb,
        limit_source: SandboxLimitSource | None = None,
    ) -> None:
        self.paths = paths
        self._base = base
        self._client_factory = client_factory
        self._sleep = sleep
        self._working_set_mb = working_set_mb
        self.limit_source = limit_source
        self.heartbeat = Heartbeat(paths.heartbeat)
        WALKS.attach(paths.state / SIZE_WALKS_FILE, self.heartbeat.beat)  # the last complete size walks survive a restart
        boot = apply_options(base, read_options(paths.options))  # options read only at start apply here
        storage, metered = boot.storage, MeteredSandbox(sandbox)
        speed_record = speed_log(paths, storage.jsonl_max_bytes)
        self._boot = boot
        # the settings in force at each call; the call budget from the open wake's cortex (Organism.active_host). The
        # log's cuts are replayed before the organism exists, so both read the boot settings and no host until then.
        pace = Pace.from_log(speed_record, lambda: self._settings_now().model, self._open_host)
        self.speed = SpeedMeter(client_factory(boot.model, self.shutdown_requested), speed_record, pace=pace)
        self.org = Organism(
            paths=paths, settings=boot, sandbox=metered, sandbox_ok=False, fence=fence, sizes=SizeLedger(paths.body),
            repo=body_repo(paths, boot, sandbox, self.heartbeat.beat),
            referee=Referee(metered, paths, boot.referee, lambda: self.org.settings.budgets, beat=self.heartbeat.beat,
                            times=RefereeTimes(command_s=lambda: self.org.settings.tools.run_timeout_max_s,
                                               wake_s=lambda: wake_time_s(self.org))),
            journal=Journal(paths.body / "memory" / "journal.md", JsonlLog(paths.history, storage.jsonl_max_bytes), storage.journal_max_bytes),
            pool=LanePool(boot.lanes.max_lanes), client=self.speed,
            live=LiveStatus(paths.status_file), vitals_log=JsonlLog(paths.vitals_log, storage.jsonl_max_bytes),
            flight=FlightRecorder(paths.state / FLIGHT_FILE, storage.jsonl_max_bytes), beat=self.heartbeat.beat, node_load=self.speed.node_load, pace_cache=pace,
            cortex_worker=getattr(sandbox, "start_cortex_worker", None),  # the live cortex policies; a membrane without one: safe defaults
        )
        self.steering = Steering(self.org, self.speed)
        self._cortex_reconciled = False  # reconcile_at_start runs once, right before the first wake of this start
        self._membrane = sandbox  # runs core change proposals as the cortex_test container, between wakes

    def _settings_now(self) -> Settings:
        """The organism's settings in force, or the boot settings while __init__ has not made the organism yet."""
        org = getattr(self, "org", None)
        return org.settings if org is not None else self._boot

    def _open_host(self) -> PolicyHost | None:
        """The open wake's cortex host; None before the organism exists or between wakes."""
        org = getattr(self, "org", None)
        return org.active_host if org is not None else None

    def shutdown_requested(self) -> bool:
        """Checked every loop tick, every second while the model client waits between attempts and every watchdog
        tick of a model call in flight (from any thread), so it also keeps the heartbeat fresh."""
        self.heartbeat.beat()
        return self.paths.shutdown_flag.exists()

    def refresh_settings(self) -> None:
        """Owner options re-read every wake; any changed model setting (endpoint, model name, effort) gets a fresh client,
        changed RAM limits reach the membrane."""
        settings = apply_options(self._base, read_options(self.paths.options))
        if settings.model != self.org.settings.model:
            self.speed.inner = self._client_factory(settings.model, self.shutdown_requested)
            self.org.client = self.speed
        self.org.settings = settings
        self.org.pool.set_cap(settings.lanes.max_lanes)
        if self.limit_source is not None:
            self.limit_source.settings = settings

    def next_wake_number(self) -> int:
        last = self.org.journal.history.tail(1)
        return int(last[0].get("wake", 0)) + 1 if last else 1

    def loop(self, max_wakes: int | None) -> int:
        """Wake until max_wakes, SHUTDOWN, or the RAM limit. Returns the process exit code. However it ends, a core
        change suite child it started ends with it (core.selfapply.end_suites)."""
        self._repair_at_start()
        self._note_core_code()
        try:
            return self._wakes(max_wakes)
        finally:
            ended = end_suites()
            if ended:
                log.info("ended %d core change suite child(ren) with the runner; their stage runs again at the next start", ended)

    def _wakes(self, max_wakes: int | None) -> int:
        done = 0
        while max_wakes is None or done < max_wakes:
            if self.shutdown_requested():
                self.paths.shutdown_flag.unlink(missing_ok=True)
                return 0
            if self._held():
                continue
            if not self._node_ready() or self._held():  # a pause pressed while the runner waited for the node holds too
                continue
            self.org.live.update(owner_command="")
            if not self._cortex_reconciled:
                self._reconcile_cortex()
            self._one_wake()
            done += 1
            self._watch_core_change()
            self._advance_core_changes()
            self._back_up()
            if self._over_ram():
                return RESTART_EXIT_CODE
            if max_wakes is None or done < max_wakes:
                self._rest()
        return 0

    def _repair_at_start(self) -> None:
        """Records the core can repair by rule before the first wake: a wake the runner was stopped in is voided
        (core.wake.void_interrupted_wake), then the world record is repaired (core.wake.repair_world_record). A
        failure is logged and the run goes on: the repair is tried again at the next start."""
        repairs = (("the wake the runner stopped in", void_interrupted_wake), ("the world record", repair_world_record))
        for what, repair in repairs:
            try:
                repair(self.org)
            except Exception:  # never a reason not to run
                log.exception("%s could not be repaired at start; it is tried again at the next start", what)

    def _note_core_code(self) -> None:
        """Once per start: a core code that differs from the last start's is an owner change the RSI gauge flags
        (core.owner_changes). A failure is logged and the run goes on: the next start compares again."""
        try:
            if note_core_code(self.paths, self.org.settings.storage.jsonl_max_bytes):
                log.info("the core code changed since the last start: the RSI gauge flags the epoch it falls in")
        except Exception:  # information for the gauge only: never a reason not to run
            log.exception("the core code could not be compared with the last start's; the next start compares again")

    def _held(self) -> bool:
        """Whether the owner's pause (the dashboard's STOP) or a held quarantine keeps the next wake from starting:
        then the dashboard says so and the runner sleeps one poll before it looks again. held_at is the time of this
        look: the state word stays up while the next wake is prepared, so only a held_at later than a pause proves the
        runner stands at it (deploy/deploy_between_wakes.sh stops the runner on that proof)."""
        quarantined = self._quarantine_held()
        if not (quarantined or self.paths.stop_flag.exists()):
            return False
        self.org.live.update(state=QUARANTINE_PAUSED if quarantined else "paused", held_at=time.time())
        self._sleep(self.org.settings.wake.pause_poll_s)
        return True

    def _node_ready(self) -> bool:
        """After the model node was disrupted (core.node_watch), wait until it answers again before the next wake:
        the client's backoff between tries, the heartbeat kept fresh, the dashboard saying so, and shutdown honoured
        at once. A restart leaves no carried doubling: the calls it cut measured a node going down, not a slow one.
        True when the next wake may start, False when the runner shuts down."""
        watch = self.org.node_watch
        if watch is None or not watch.disruption:
            return True
        if watch.disruption == RESTARTED:
            self.org.pace().forget_cuts()
        log.warning("%s: waiting for the model node to answer before the next wake", watch.disruption)
        self.org.live.update(state=WAITING_FOR_NODE, tool="")
        try:
            ready = await_node(self.speed.answers, self.speed.backoff_delay, self.shutdown_requested, self._sleep,
                               self.org.settings.wake.pause_poll_s)
        except ShutdownRequested:
            return False
        if ready:
            self.org.node_watch = None
        return ready

    def _reconcile_cortex(self) -> None:
        """Once per start, right before the first wake: one live cortex slot whose files match its manifest
        (core.selfapply.reconcile_at_start; anything it had to repair opens the cortex_damaged alarm, a clean start
        closes it). A failure is logged and the run goes on: it is tried again at the next start."""
        self._cortex_reconciled = True
        reconcile_error = ""
        try:
            report = reconcile_at_start(self.paths, cortex_repo(self.paths, self.org.settings))
            update_alarm(self.paths, CORTEX_DAMAGED, "; ".join(report.repaired) or None)
        except Exception as error:  # a wake runs on the kernel's safe defaults without a cortex: never a reason not to run
            reconcile_error = f"{type(error).__name__}: {error}"
            log.exception("the cortex could not be reconciled at start; it is tried again at the next start")
        self._guard_core_change(reconcile_error)

    def _desk(self) -> SelfApply:
        return SelfApply(self.paths, self.org.settings, cortex_repo(self.paths, self.org.settings))

    def _guard_core_change(self, reconcile_error: str) -> None:
        """Once per start, after reconcile: boot.json counts the start, and a core change under watch goes back when
        this start cannot run its slot, after starts that finished no wake, or when the selftest failed
        (core.selfapply.SelfApply.guard_start). A failure is logged and the run goes on."""
        try:
            facts = StartFacts(reconcile_error, count_start(self.paths), self.org.sandbox_ok)
            cortex = self._membrane if self.org.sandbox_ok and isinstance(self._membrane, CortexRunner) else None
            line = self._desk().guard_start(cortex, facts)
            if line:
                log.warning("core change %s", line)
        except Exception:  # never a reason not to run; a watch left open is judged after the next wake
            log.exception("the boot guard of the core change under watch could not run")

    def _watch_core_change(self) -> None:
        """After every wake: boot.json learns a wake finished, and the core change under watch is judged on what the
        kernel wrote (core.selfapply.SelfApply.watch: history, open alarms, the exams of state/world.jsonl), rolled back at once when a rule trips.
        A failure is logged and the run goes on: it is judged again after the next wake."""
        try:
            wake_finished(self.paths)
            sittings = exam_sittings(JsonlLog(self.paths.state / WORLD_LOG, self.org.settings.storage.jsonl_max_bytes).tail(HISTORY_WATCHED))
            line = self._desk().watch(self.org.journal.history.tail(HISTORY_WATCHED), open_alarms(self.paths), sittings)
            if line:
                log.warning("core change %s", line)
        except Exception:  # a watch that cannot be judged now is judged after the next wake
            log.exception("the core change under watch could not be judged after this wake")

    def _advance_core_changes(self) -> None:
        """Between wakes, never during one: a builders' seed update main has not taken in is filed as the kernel's
        proposal (core.selfapply.SelfApply.file_seed_update), then the core change proposals go through P1 to P5
        (core.selfapply.SelfApply.advance), bounded by their measured stage times, the heartbeat kept fresh, a shutdown
        honoured between steps. A failure is logged and the run goes on: the proposal waits for the next gap."""
        try:
            desk = self._desk()
            filed = desk.file_seed_update()
            if filed:
                log.info("core change %s", filed)
            if not desk.has_work():
                return
            if not self.org.sandbox_ok or not isinstance(self._membrane, CortexRunner):
                log.info("core change proposals wait: the membrane is not proven or cannot run cortex code here")
                return
            for line in desk.advance(self._membrane, beat=self.heartbeat.beat, stop=self.shutdown_requested):
                log.info("core change %s", line)
        except Exception:  # a proposal is the organism's experiment: never a reason not to run
            log.exception("core change proposals could not advance; they wait for the next gap between wakes")

    def _quarantine_held(self) -> bool:
        """Over the quarantine limit no sandboxed code runs: wakes pause, the alarm is open and the live status (Home)
        carries the one command the owner runs to clear what the core cannot delete. Wakes go on once it is cleared."""
        repo = self.org.repo
        if not repo.over_quarantine_limit():
            return False
        update_alarm(self.paths, QUARANTINE, quarantine_measure(repo.quarantine_status()))
        self.org.live.update(owner_command=repo.owner_cleanup_command())
        return True

    def _one_wake(self) -> None:
        """One wake, then the steering. The steering is given the wake's WakeOutcome, or its journal record when
        the wake ended before an outcome was built, or None when it crashed outside the model work."""
        number, result, started = 0, None, time.monotonic()
        self.org.finished = None
        try:
            self.refresh_settings()
            number = self.next_wake_number()
            record = wake_once(self.org, number)
            result = finished_outcome(self.org) or record
            log.info("wake %d %s: %s %s (%s)", number, record.urge, record.verdict, record.label, record.reason[:200])
        except ShutdownRequested:
            log.info("shutdown requested during wake %d", number)
            return
        except Exception as error:  # the loop never ends on an error
            log.exception("wake %d crashed outside the model work", number)
            self.org.journal.history.append(dataclasses.asdict(WakeRecord(
                time=time.strftime("%Y-%m-%d %H:%M:%S"), wake=number, urge="?", verdict="FAILED",
                reason=f"core error: {type(error).__name__}: {error}"[:1500], end_reason="error",
            )))
        if number:
            self._steer(number, result, time.monotonic() - started)

    def _steer(self, number: int, result: object | None, seconds: float) -> None:
        """The steering after a wake. A voided wake is the node's fault and no evidence: no speed record, no Driver
        window, count or run and no other alarm than voided_wakes (open after VOIDS_IN_A_ROW voids in a row); only its
        call tally is dropped so the next wake starts counting at zero."""
        if getattr(result, "verdict", "") == VOIDED:
            self.speed.take()
            try:
                evaluate_voids(self.paths, self.org.settings, number)
            except OSError:
                log.exception("the voided_wakes alarm could not be updated after wake %d; tried again after the next", number)
            return
        self.steering.after_wake(number, result, seconds)

    def _back_up(self) -> None:
        """The daily backup between wakes (daily_backup); a failure is logged and retried after the next wake."""
        try:
            written = daily_backup(self.paths, self.org.repo)
        except (OSError, SnapshotError) as error:
            log.error("the daily backup into %s/ failed (%s); retried after the next wake. Check the disk and "
                      "state/body.git", BACKUPS_FOLDER, error)
            return
        if written is not None:
            log.info("daily backup written to %s", written)

    def _over_ram(self) -> bool:
        used, limit = self._working_set_mb(), self.org.settings.ram.core_limit_mb
        log.info("core working set %.1f MB (limit %d MB)", used, limit)
        if used <= limit:
            return False
        log.warning("core working set %.1f MB passed %d MB: exiting with %d so start.ps1 restarts it", used, limit, RESTART_EXIT_CODE)
        return True

    def _rest(self) -> None:
        self.org.live.update(state="sleeping", tool="")
        deadline = time.monotonic() + self.org.settings.wake.wake_interval_s
        while time.monotonic() < deadline and not self.shutdown_requested():
            self._sleep(min(self.org.settings.wake.pause_poll_s, max(0.0, deadline - time.monotonic())))


def daily_backup(paths: Paths, repo: BodyRepo, day: str | None = None) -> Path | None:
    """DESIGN.md 10b: backups/<day>/ with a bundle of every ref of state/body.git and RESTORE_FILES, newest
    BACKUPS_KEPT days kept. None when the day has one. Raises OSError or SnapshotError, leaving nothing for the day."""
    folder = paths.root / BACKUPS_FOLDER
    target = folder / (day or time.strftime("%Y-%m-%d"))
    if target.is_dir():
        return None
    partial = target.with_name(target.name + ".part")
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(parents=True)
    try:
        repo.bundle(partial / BUNDLE_NAME)
        for name in RESTORE_FILES:
            if (paths.state / name).is_file():
                shutil.copy2(paths.state / name, partial / name)
        os.replace(partial, target)
    finally:
        shutil.rmtree(partial, ignore_errors=True)
    days = sorted(path for path in folder.iterdir() if path.is_dir() and not path.name.endswith(".part"))
    for old in days[:-BACKUPS_KEPT]:
        shutil.rmtree(old)
    return target


# ---------------------------------------------------------------- commands

def configure_logging(paths: Paths, settings: Settings) -> None:
    paths.logs.mkdir(parents=True, exist_ok=True)
    handler = logging.handlers.RotatingFileHandler(
        paths.logs / "organism.log", maxBytes=settings.storage.log_max_bytes,
        backupCount=settings.storage.log_backups, encoding="utf-8",
    )
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s"))
    logging.basicConfig(level=logging.INFO, handlers=[handler, logging.StreamHandler()])


class Startable(Protocol):
    def start(self) -> None: ...

    def stop(self) -> None: ...


class DashboardKeeper:
    """Keeps trying to open the dashboard while the wake loop runs: a busy port never ends the organism.

    Retries back off from first_delay_s, doubling, capped at cap_s.
    """

    def __init__(self, make: Callable[[], Startable], first_delay_s: float = DASHBOARD_RETRY_FIRST_S, cap_s: float = DASHBOARD_RETRY_CAP_S) -> None:
        self._make = make
        self._first_delay_s = first_delay_s
        self._cap_s = cap_s
        self._stopped = threading.Event()
        self.board: Startable | None = None

    def delay(self, attempt: int) -> float:
        return min(self._cap_s, self._first_delay_s * 2 ** attempt)

    def start(self) -> None:
        if not self._try_open():
            threading.Thread(target=self._retry, name="dashboard-retry", daemon=True).start()

    def stop(self) -> None:
        self._stopped.set()
        if self.board is not None:
            self.board.stop()

    def _try_open(self) -> bool:
        try:
            board = self._make()
            board.start()
        except OSError as error:
            log.warning("the dashboard could not open (%s); the organism keeps running and retries", error)
            return False
        self.board = board
        return True

    def _retry(self) -> None:
        attempt = 0
        while not self._stopped.wait(self.delay(attempt)):
            if self._try_open():
                if self._stopped.is_set():
                    self.board.stop()  # type: ignore[union-attr]
                return
            attempt += 1


def run_command(paths: Paths, settings: Settings, max_wakes: int | None, with_dashboard: bool) -> int:
    limits = SandboxLimitSource(settings)
    sandbox = make_sandbox(paths, settings, limits)
    problem = setup_problem(paths, sandbox)
    if problem:
        raise SetupError(problem)
    report = sandbox.selftest()
    if not getattr(report, "ok", False):
        _roll_back_on_failed_selftest(paths, settings)
        raise SetupError(f"the membrane selftest failed, so no model-written code may run: {selftest_dict(report)}. Run setup again; if it still fails, report it.")
    pid_file = PidFile(paths.pid_file)
    pid_file.acquire()
    reach = MindReach(paths)
    runner = Runner(
        paths, settings, sandbox, ProjectFence(paths.root), limit_source=limits,
        client_factory=lambda model, should_stop: OpenAIChatClient(model, should_stop, on_reach=reach.record),
    )
    runner.org.sandbox_ok = True
    runner.org.live.update(selftest=selftest_dict(report))
    keeper = None
    try:
        if with_dashboard:
            from core.dashboard import Dashboard
            keeper = DashboardKeeper(lambda: Dashboard(runner.org))
            keeper.start()
        return runner.loop(max_wakes)
    finally:
        if keeper:
            keeper.stop()
        runner.org.live.update(state="stopped")
        pid_file.release()


def _roll_back_on_failed_selftest(paths: Paths, settings: Settings) -> None:
    """A start whose selftest failed puts a core change under watch back (P-41 section 4, rule 4) before it refuses to run."""
    try:
        line = SelfApply(paths, settings, cortex_repo(paths, settings)).guard_start(None, StartFacts(selftest_ok=False))
        if line:
            log.warning("core change %s", line)
    except Exception:  # the refusal to run stands either way; the next start judges the watch again
        log.exception("the core change under watch could not be rolled back after the failed selftest")


def _tell_owner(paths: Paths, settings: Settings, line: str) -> None:
    """line printed for whoever runs this by hand, and logged where the owner looks when the window is hidden."""
    print(line)
    configure_logging(paths, settings)
    log.warning(line)


def dashboard_for_owner(paths: Paths, settings: Settings, print_only: bool, *, if_none: bool = False, wait: PageWait | None = None) -> int:
    """A single-use owner address for the dashboard: printed (for a tunnel from another machine) or opened in the
    default browser. The ticket in it expires after TICKET_LIFETIME_S seconds. if_none (start.ps1 after a start):
    nothing is opened while an owner page of this run's dashboard polls. When no dashboard listens the window opens
    anyway, and the reason is printed and logged to logs/organism.log (start.ps1 hides this process's window)."""
    if if_none:
        open_nothing, line = page_already_open(paths.dashboard_page, settings.dashboard.port, wait or PageWait())
        if open_nothing:
            print(line)
            return 0
        if line:
            _tell_owner(paths, settings, line)
    url =owner_url(settings.dashboard.port, issue_ticket(paths.owner_ticket))
    if print_only:
        print(url)
        return 0
    if webbrowser.open(url):
        return 0
    print(f"ERROR: no browser could be opened. Open {url} by hand within {TICKET_LIFETIME_S:g} seconds, "
          "or run this command again.", file=sys.stderr)
    return 1


def main(argv: list[str] | None = None, paths: Paths | None = None) -> int:
    """The command line. paths defaults to this project's own folder."""
    parser = argparse.ArgumentParser(prog="runner.py", description="Trident Organism runner")
    commands = parser.add_subparsers(dest="command", required=True)
    setup_parser = commands.add_parser("setup")
    sign_in = setup_parser.add_mutually_exclusive_group()
    sign_in.add_argument("--autostart", dest="autostart", action="store_true", default=None, help="start at sign-in (Startup folder shortcut)")
    sign_in.add_argument("--no-autostart", dest="autostart", action="store_false", help="remove the sign-in shortcut")
    run = commands.add_parser("run")
    run.add_argument("--max-wakes", type=int, default=None)
    run.add_argument("--no-dashboard", action="store_true")
    commands.add_parser("status")
    commands.add_parser("doctor")
    open_parser = commands.add_parser("open", help="open the dashboard as its owner through a single-use address")
    open_parser.add_argument("--print", dest="print_only", action="store_true", help="print the address and open nothing")
    open_parser.add_argument("--if-none", dest="if_none", action="store_true",
                             help="open nothing while a dashboard page of this run is open (start.ps1 after a start)")
    suite = commands.add_parser("selfapply-suite", help="the core's own child: the kernel suite on a copy with a candidate cortex (P-41 P4)")
    suite.add_argument("proposal")
    args = parser.parse_args(argv)
    paths = paths or Paths.default()
    if args.command == "selfapply-suite":  # prints to the log the core gave it; never writes the runner's own log
        return run_suite(paths, args.proposal)
    settings = apply_options(load_settings(paths.config_file), read_options(paths.options))
    if args.command == "open":
        return dashboard_for_owner(paths, settings, args.print_only, if_none=args.if_none)
    if args.command in ("status", "doctor"):
        print(json.dumps(status(paths, settings) if args.command == "status" else doctor(paths, settings), indent=1))
        return 0
    configure_logging(paths, settings)
    try:
        if args.command == "setup":
            print(json.dumps(setup(paths, settings, make_sandbox(paths, settings), autostart=args.autostart), indent=1))
            return 0
        return run_command(paths, load_settings(paths.config_file), args.max_wakes, not args.no_dashboard)
    except InstanceError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return INSTANCE_EXIT_CODE
    except SeedError as error:
        print(f"ERROR: {error}", file=sys.stderr)
        return SETUP_EXIT_CODE


if __name__ == "__main__":
    sys.exit(main())
