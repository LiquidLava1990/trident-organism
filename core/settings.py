"""Locations, the typed view of core/config.json, and the owner options.

Nothing here is absolute: the root is found from this file's own location so a
moved copy works after `runner.py setup`. Unknown or missing config keys fail
loudly. Owner options (state/options.json) override a fixed list of settings,
each validated against a range, and are re-read every wake.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import math
import re
import shutil
import sys
import typing
from dataclasses import dataclass
from pathlib import Path

from core import discover
from core.errors import ConfigError, OptionError, SandboxError
from core.fence import load_fence
from core.sandbox import CORTEX_CANDIDATE_DIR, CORTEX_DIR, CORTEX_SCRATCH_DIR, CORTEX_SLOTS_DIR, GRANTED_ROOTS_FILE

log = logging.getLogger("organism.settings")

PROJECT_ROOT = Path(__file__).resolve().parent.parent
BODY_FOLDERS = (
    "MEASURE", "self", "memory", "memory/store", "seeds", "work", "world", "downloads", "inbox", "outbox", "tmp",
)
BODY_ROOT_FILES = ("OBJECTIVE.md",)  # the files that belong at the body root; any other root file is loose (P-58)


@dataclass(frozen=True)
class Paths:
    root: Path

    @classmethod
    def default(cls) -> "Paths":
        return cls(PROJECT_ROOT)

    def _state(self, name: str) -> Path:
        return self.root / "state" / name

    @property
    def core(self) -> Path:
        return self.root / "core"

    @property
    def body(self) -> Path:
        return self.root / "body"

    @property
    def state(self) -> Path:
        return self.root / "state"

    @property
    def logs(self) -> Path:
        return self.root / "logs"

    @property
    def cortex(self) -> Path:
        """The cortex tree (P-41): out of every tool's reach; its code runs only in the cortex containers (core.sandbox)."""
        return self.root / CORTEX_DIR

    @property
    def cortex_slots(self) -> Path:
        """The live cortex trees (A, B and seed): read-execute for the `cortex` container only."""
        return self.root / CORTEX_SLOTS_DIR

    @property
    def cortex_candidate(self) -> Path:
        """The cortex tree under test: read-execute for the `cortex_test` container only."""
        return self.root / CORTEX_CANDIDATE_DIR

    @property
    def cortex_scratch(self) -> Path:
        """The one folder the `cortex_test` container may write."""
        return self.root / CORTEX_SCRATCH_DIR

    @property
    def cortex_seed(self) -> Path:
        """The builder's cortex tree, shipped with the core; setup imports it (core.selfapply.import_seed)."""
        return self.core / "cortex_seed"

    @property
    def cortex_harness(self) -> Path:
        """The script that runs inside the cortex containers, copied into every slot as _harness.py."""
        return self.core / "cortex_harness.py"

    @property
    def cortex_git(self) -> Path:
        """The cortex history (a bare repository), in state/, out of the organism's reach."""
        return self._state("cortex.git")

    @property
    def selfapply(self) -> Path:
        """Self-apply's own state (P-41): the live record, the seed import record and, later, the pipeline."""
        return self._state("selfapply")

    @property
    def live_record(self) -> Path:
        """Which cortex slot is live, its commit and its manifest digest (core.selfapply.LiveRecord)."""
        return self.selfapply / "live.json"

    @property
    def seed_imported(self) -> Path:
        """The seed commit last materialized into cortex/slots/seed, with the harness and manifest digests."""
        return self.selfapply / "seed_imported.json"

    @property
    def config_file(self) -> Path:
        return self.core / "config.json"

    @property
    def genome(self) -> Path:
        return self.core / "genome.md"

    @property
    def genome_local(self) -> Path:
        """The owner's notes about this one machine, added to the laws under THIS COMPUTER. Hand-written, never shipped."""
        return self.state / "genome_local.md"

    @property
    def objective_template(self) -> Path:
        return self.core / "templates" / "OBJECTIVE.md"

    @property
    def core_seeds(self) -> Path:
        return self.core / "seeds"

    @property
    def start_script(self) -> Path:
        return self.root / "start.ps1"

    @property
    def body_git(self) -> Path:
        """The body's git directory lives in state/, out of the organism's reach."""
        return self._state("body.git")

    @property
    def stop_flag(self) -> Path:
        return self._state("STOP")

    @property
    def shutdown_flag(self) -> Path:
        return self._state("SHUTDOWN")

    @property
    def pid_file(self) -> Path:
        return self._state("runner.pid")

    @property
    def setup_marker(self) -> Path:
        return self._state("setup.json")

    @property
    def objective_canonical(self) -> Path:
        return self._state("OBJECTIVE.md")

    @property
    def registry(self) -> Path:
        return self._state("registry.json")

    @property
    def score_file(self) -> Path:
        return self._state("score.json")

    @property
    def heartbeat(self) -> Path:
        """Touched by the runner while it lives; start.ps1 restarts a runner whose heartbeat goes stale."""
        return self._state("heartbeat")

    @property
    def settle_pending(self) -> Path:
        """Present while a wake is between its commit and the registry and score update."""
        return self._state("settle_pending.json")

    @property
    def history(self) -> Path:
        return self._state("history.jsonl")

    @property
    def vitals_log(self) -> Path:
        return self._state("vitals.jsonl")

    @property
    def options(self) -> Path:
        return self._state("options.json")

    @property
    def chat(self) -> Path:
        return self._state("chat.jsonl")

    @property
    def inbox_seen(self) -> Path:
        return self._state("inbox_seen.json")

    @property
    def seeds_read(self) -> Path:
        return self._state("seeds_read.json")

    @property
    def intake(self) -> Path:
        """What the pores brought in from outside (core.pores.record_intake): a name set the organism cannot write."""
        return self._state("intake.json")

    @property
    def status_file(self) -> Path:
        return self._state("status.json")

    @property
    def permissions(self) -> Path:
        return self._state("permissions.json")

    @property
    def mcp_servers(self) -> Path:
        """The MCP servers setup found (core.pores): name, then command and args, or url."""
        return self._state("mcp_servers.json")

    @property
    def web_backends(self) -> Path:
        """Which loopback port is the search engine, the scrape API and the challenge solver (core.pores)."""
        return self._state("web_backends.json")

    @property
    def browser_actions(self) -> Path:
        """Every interact action the browser tool took in the owner's name (core.pores)."""
        return self._state("browser_actions.jsonl")

    @property
    def install_id(self) -> Path:
        """A random identity made once per install; the browser session key is derived from it."""
        return self._state("install_id.txt")

    @property
    def owner_key(self) -> Path:
        """The dashboard's owner key, protected for this Windows user with DPAPI (core.owner_key)."""
        return self._state("owner_key.bin")

    @property
    def owner_ticket(self) -> Path:
        """The single-use ticket `runner.py open` made: its SHA-256 and expiry only (core.owner_key)."""
        return self._state("owner_ticket.json")

    @property
    def dashboard_page(self) -> Path:
        """When this run's dashboard started listening and when an owner page last polled it (core.owner_key)."""
        return self._state("dashboard_page.json")

    @property
    def creature(self) -> Path:
        """The one creature of this install, picked once for life: species, name and birth time (core.creature)."""
        return self._state("creature.json")

    @property
    def long_memory(self) -> Path:
        """The long_memory ledger: every dossier issued and every question set, the answer key (core.exam_memory)."""
        return self._state("long_memory.json")

    @property
    def exam_copies(self) -> Path:
        """long_memory budget records: exam_<n>/<task_id>.py as taken at the call budget, or .absent (core.exam_memory)."""
        return self._state("exam_copies")

    @property
    def exam_calls(self) -> Path:
        """The open exam's model calls toward a long_memory call budget: {"exam", "calls", "taken"}, kept apart from
        world.json so a model call never rewrites it (core.exam_memory)."""
        return self._state("exam_calls.json")


# ---------------------------------------------------------------- permissions

PERMISSION_CHOICES: dict[str, tuple[str, ...]] = {
    "web_search": ("on", "off"),
    "web_read": ("on", "off"),
    "downloads": ("on", "off"),
    "browser": ("interact", "read", "off"),
    "rea": ("all", "web", "off"),
    "host_tools": ("on", "off"),
    "lan": ("allowed", "blocked"),
    "run_downloads": ("on", "off"),
    "membrane": ("fenced", "sealed"),
}
PERMISSION_DEFAULTS: dict[str, str] = {name: choices[0] for name, choices in PERMISSION_CHOICES.items()}

MEMBRANE_REACH: dict[str, str] = {
    "fenced": "internet: yes. Local network and loopback: no. Files: your body and the folders the owner granted, nothing else.",
    "sealed": "network: no. Files: your body only.",
}


def read_permissions(path: Path) -> dict[str, str]:
    """Owner switches, read fresh. Missing, corrupt or out-of-range entries mean the defaults."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError) as error:
        log.warning("permissions file %s unreadable (%s): using defaults", path, error)
        raw = {}
    raw = raw if isinstance(raw, dict) else {}
    return {
        name: raw[name] if raw.get(name) in choices else PERMISSION_DEFAULTS[name]
        for name, choices in PERMISSION_CHOICES.items()
    }


def ensure_permissions(path: Path) -> None:
    """Create the switch file with the defaults when it does not exist yet. Never overwrites."""
    if path.is_file():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(PERMISSION_DEFAULTS, indent=1), encoding="utf-8")


@dataclass(frozen=True)
class ModelSettings:
    base_url: str
    name: str  # the model id the server is asked for; "" is the first model its /models lists
    context_tokens: int  # the context window the owner set; 0 is what the server reports (vLLM's max_model_len)
    reasoning_effort: str
    temperature: float
    max_tokens: int
    connect_timeout_s: float
    call_timeout_s: float
    call_deadline_s: float
    max_response_bytes: int
    backoff_initial_s: float
    backoff_cap_s: float
    node_busy_ceiling: int
    busy_poll_s: float
    metrics_timeout_s: float
    busy_floor_lanes: int

    @property
    def metrics_url(self) -> str:
        """vLLM serves Prometheus text at /metrics beside /v1."""
        return self.base_url.rstrip("/").removesuffix("/v1") + "/metrics"


@dataclass(frozen=True)
class LaneSettings:
    max_lanes: int
    lane_max_steps: int
    lane_timeout_s: float
    lane_compact_tokens: int
    lane_reminder_below_percent: int


@dataclass(frozen=True)
class WakeSettings:
    max_steps: int
    wake_timeout_s: float
    wake_interval_s: float
    main_compact_tokens: int
    compact_keep_messages: int
    journal_entries: int
    lessons_chars: int
    objective_chars: int
    inbox_chars: int
    next_chars: int
    cortex_text_chars: int  # owner only: the most of each cortex text (the guide, a tool's description) sent
    local_notes_chars: int  # owner only: the most of state/genome_local.md (THIS COMPUTER) put under the laws
    listing_entries: int
    pause_poll_s: float
    watchdog_stale_minutes: int
    finish_refusals_max: int  # owner only: how often finish may be refused per wake (core.finish_gate); 0 is off


@dataclass(frozen=True)
class UrgeSettings:
    exam_every: int
    explore_after: int
    prune_at_percent: int
    reverts_before_prune: int
    pain_window: int
    tidy_reflex: bool = True  # False keeps the reflex order of before P-58 (strangler flag); the vital stays
    tidy_at: int = 60  # loose files at or above which the TIDY reflex fires
    tidy_gap: int = 10  # counted wakes between two TIDY wakes at least


NOVELTY_DIALECTS = "dialects"  # world.novelty_supply: novelty sittings set never-met families, then dialect items (P-57)
NOVELTY_RESERVED = "reserved"  # world.novelty_supply: the old rule, novelty sittings draw reserved families only


@dataclass(frozen=True)
class WorldSettings:
    enabled: bool
    reserved_every: int
    novelty_supply: str = NOVELTY_DIALECTS  # or NOVELTY_RESERVED, the old rule kept as the fallback (P-57 strangler flag)
    long_memory: bool = True  # long_memory dossiers and questions (P-58); False is the old behaviour (strangler flag)
    admissible_dialects: bool = True  # P59 dialect items (P-59); False sets P-57 ones, whose hidden inputs leak (strangler flag)


@dataclass(frozen=True)
class ToolSettings:
    write_cap_bytes: int
    read_cap_chars: int
    output_cap_chars: int
    run_timeout_default_s: float
    run_timeout_max_s: float


@dataclass(frozen=True)
class BudgetSettings:
    body_bytes: int
    self_bytes: int
    memory_bytes: int
    downloads_bytes: int
    walk_seconds: float


@dataclass(frozen=True)
class RefereeSettings:
    health_timeout_s: float
    check_timeout_s: float


@dataclass(frozen=True)
class StorageSettings:
    log_max_bytes: int
    log_backups: int
    jsonl_max_bytes: int
    journal_max_bytes: int
    snapshot_keep: int
    chat_max_messages: int
    walk_entry_cap: int
    quarantine_limit_bytes: int
    quarantine_limit_entries: int
    last_attempt_bytes: int  # the most of a reverted wake's work kept in tmp/last_attempt
    trajectories_bytes: int  # owner only: the most all saved wake trajectories (state/trajectories/) may hold


@dataclass(frozen=True)
class ChatSettings:
    max_steps: int
    timeout_s: float
    thread_entries: int


@dataclass(frozen=True)
class DashboardSettings:
    host: str
    port: int


@dataclass(frozen=True)
class ExternalSettings:
    """Per-machine tools. An empty or missing path falls back to discovery on PATH."""

    python_exe: str
    git_exe: str
    node_exe: str


@dataclass(frozen=True)
class DoctorSettings:
    crawlrx_ports: str
    ss_chromium_dir: str
    rea_dir: str
    ollama_url: str
    probe_timeout_s: float


@dataclass(frozen=True)
class RamSettings:
    job_limit_mb: int
    process_limit_mb: int
    max_processes: int
    core_limit_mb: int


@dataclass(frozen=True)
class CapSettings:
    """Counts that bound every in-memory structure of the core."""

    history_rows: int
    chart_points: int
    journal_rows: int
    outbox_items: int
    lane_reports: int
    vitals_rows: int


@dataclass(frozen=True)
class SteerSettings:
    """The Driver, the alarms and speed (DESIGN.md 6c and 10b). Owner-only: the Driver and tune never set these."""

    driver_every: int
    driver_answer_chars: int
    driver_part_chars: int
    alarm_flat_wakes: int
    stones: bool  # the archive of stepping stones and restarts from one (core.stones); owner-only
    rsi_epoch_wakes: int  # counted wakes per epoch of the core's RSI gauge (core.rsi_gauge): a definition, never tuned
    reward: str  # what pays the organism (P-49): REWARD_WORLD, or REWARD_CHECKS, the old rule kept one release as the fallback


@dataclass(frozen=True)
class LoopSettings:
    """Dynamic loops and tuning (DESIGN.md 6b)."""

    max_live: int
    floor_every: int
    dormant_after: int
    dormant_every: int
    yield_decay: float
    stagnant_spread: float
    tune_window: int
    selftune_every: int
    selftune_interval_max_s: float  # the most self-tuning may move wake_interval_s to (P-57 F1): the owner's backstop
    selftune_exam_every_max: int  # the most self-tuning may move exam_every to (P-57 F1)


@dataclass(frozen=True)
class DriveSettings:
    """Drives and curiosity (DESIGN.md 6d). The rates are the defaults a body's self/genes.json may override."""

    hunger_rate: float
    curiosity_rate: float
    mastery_rate: float
    boredom_rate: float
    purpose_rate: float
    fall: float
    play_below: float
    digest_window: int
    boredom_window: int
    questions_shown: int


@dataclass(frozen=True)
class SelfApplySettings:
    """The owner's limits on the organism changing its own cortex (P-41 D3, core.selfapply). Owner-only."""

    max_per_day: int  # proposals taken in per 24 hours, and the ceiling of applies per 24 hours
    watch_wakes: int  # wakes watched after an apply before it is kept
    suite_ram_mb: int  # memory the full test suite of a candidate may use


@dataclass(frozen=True)
class FindSettings:
    """Find Servers on the Model card (core.model_hunt). Owner-only: the organism, tune and the Driver never set these."""

    extra_ports: str  # ports looked at beside those of the usual local servers
    connect_ms: int  # the most one TCP connect may take
    workers: int  # connects at once
    deadline_s: float  # the whole hunt ends here, with what it found


@dataclass(frozen=True)
class Settings:
    external: ExternalSettings
    model: ModelSettings
    find: FindSettings
    lanes: LaneSettings
    wake: WakeSettings
    urges: UrgeSettings
    world: WorldSettings
    tools: ToolSettings
    budgets: BudgetSettings
    referee: RefereeSettings
    storage: StorageSettings
    chat: ChatSettings
    dashboard: DashboardSettings
    doctor: DoctorSettings
    ram: RamSettings
    caps: CapSettings
    steer: SteerSettings
    loops: LoopSettings
    drives: DriveSettings
    selfapply: SelfApplySettings


_SCALARS: dict[object, tuple[type, ...]] = {int: (int,), float: (int, float), str: (str,), bool: (bool,)}


def _coerce(owner: str, name: str, expected: object, value: object) -> object:
    if dataclasses.is_dataclass(expected):
        return _build(typing.cast(type, expected), value, f"{owner}.{name}")
    is_fake_number = isinstance(value, bool) and expected in (int, float)
    if not isinstance(value, _SCALARS[expected]) or is_fake_number:
        raise ConfigError(f"config key {owner}.{name} must be {expected}, got {value!r}. Fix core/config.json.")
    return float(value) if expected is float else value


def _build(cls: type, raw: object, owner: str) -> object:
    if not isinstance(raw, dict):
        raise ConfigError(f"config section {owner} must be an object. Fix core/config.json.")
    hints = typing.get_type_hints(cls)
    names = {field.name for field in dataclasses.fields(cls)}
    missing, unknown = names - raw.keys(), raw.keys() - names
    if missing or unknown:
        raise ConfigError(
            f"config section {owner}: missing {sorted(missing)}, unknown {sorted(unknown)}. "
            "Make core/config.json match core/settings.py."
        )
    return cls(**{name: _coerce(owner, name, hints[name], raw[name]) for name in names})


ORGANISM_WRITABLE = ("body", "state", "sandbox")  # folders the organism's own code can reach or the core rewrites


def _inside(path: Path, folder: Path) -> bool:
    return path == folder or path.is_relative_to(folder)


def _granted_roots(root: Path) -> list[Path]:
    """The owner-granted folders the organism's code can write (state/granted_roots.json). The membrane
    refuses a malformed file itself; here a malformed entry is skipped."""
    try:
        document = json.loads((root / GRANTED_ROOTS_FILE).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    entries = document if isinstance(document, list) else []
    return [Path(entry).resolve() for entry in entries if isinstance(entry, str) and Path(entry).is_absolute()]


def _reach_problem(root: Path, candidate: Path) -> str | None:
    """Where candidate sits that the organism's code can write or must never touch, or None."""
    for folder in [*(root / name for name in ORGANISM_WRITABLE), *_granted_roots(root)]:
        if _inside(candidate, folder.resolve()):
            return f"inside {folder.resolve()}, where the organism's own code can write"
    try:
        fenced = load_fence(root).is_fenced_path(candidate)
    except SandboxError as error:
        return f"not provably outside the fence: {error}"
    return "behind the fence (state/fence.json)" if fenced else None


def executable_problem(root: Path, name: str, configured: str) -> str | None:
    """Why a configured executable may not be used, or None. The core starts it with its own rights, so it
    must never sit in the body, state, sandbox, a granted root or behind the fence, as written or as found on PATH."""
    if not configured:
        return None
    candidates = [Path(configured).resolve()]
    found = discover.on_path(configured)
    if found:
        candidates.append(Path(found).resolve())
    for candidate in candidates:
        problem = _reach_problem(root, candidate)
        if problem:
            return (
                f"config key external.{name} is {configured!r}, {problem}. Set it in core/config.json to an executable "
                f"outside {', '.join(ORGANISM_WRITABLE)}, the granted roots and the fence (or empty to use PATH)."
            )
    return None


def load_settings(path: Path) -> Settings:
    """Parse and validate the config file. path is <root>/core/config.json."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ConfigError(f"cannot read {path}: {error}. Restore core/config.json from git.") from error
    settings = typing.cast(Settings, _build(Settings, raw, "config"))
    root = path.resolve().parent.parent
    for field in dataclasses.fields(settings.external):
        problem = executable_problem(root, field.name, getattr(settings.external, field.name))
        if problem:
            raise ConfigError(problem)
    return settings


def find_tool(configured: str, fallback_name: str, root: Path = PROJECT_ROOT) -> str | None:
    """The first discovered executable (core.discover: configured, py launcher, PATH, registry) that passes
    executable_problem for this project, else None. A refused one is logged with its reason."""
    for candidate in discover.executable_candidates(configured, fallback_name):
        problem = executable_problem(root, fallback_name, candidate)
        if problem is None:
            return str(Path(candidate))
        log.warning("not using %s: %s", candidate, problem)
    return None


def find_python(configured: str, root: Path = PROJECT_ROOT) -> str:
    """The Python to use for the core's own child processes: discovered (find_tool), or this interpreter."""
    return find_tool(configured, "python", root) or sys.executable


# ---------------------------------------------------------------- options
#
# Every value in core/config.json is an owner option: config.json gives the
# default, state/options.json the owner's choice, each validated against a
# range. The dashboard Settings page renders every entry of OPTION_SPECS, in
# OPTION_GROUPS order. An option with a scale is shown in a larger unit (GB,
# MB, KB) and stored in the section field as value * scale. An option marked
# restart is read when the runner starts, so a change applies at the next start;
# every other option applies from the next wake.

_URL_V1 = re.compile(r"^http://[A-Za-z0-9.\-]+(:\d{1,5})?/v1/?$")
_URL = re.compile(r"^http://[A-Za-z0-9.\-]+(:\d{1,5})?/?$")
_PORTS = re.compile(r"^(\d{1,5}(,\d{1,5})*)?$")
_PATH_CHARS = re.compile(r'^[^\x00-\x1f"<>|?*]{0,260}$')
MODEL_ID_CHARS = 200  # the longest model id an owner may name; ids look like qwen2.5-coder:32b or org/name
REWARD_WORLD = "world"  # steer.reward: only the World's exams pay; checks are a floor that earns nothing (P-49)
REWARD_CHECKS = "checks"  # steer.reward: the old rule, a new passing check makes a wake BETTER; dies after one release
REASONING_OFF = "off"  # the reasoning effort that sends no chat_template_kwargs at all (core.llm)
GB = 1_000_000_000
MB = 1_000_000
KB = 1024
OPTION_GROUPS = ("Mind", "Lanes", "Pace", "Loops", "Drives", "Context", "Limits", "Wall", "Voice", "Dashboard", "Machine")


DASHBOARD_HOSTS = ("127.0.0.1", "localhost")  # the only names the dashboard's Host check answers to


def is_model_id(value: str) -> bool:
    """A model id as servers list them, or "" for the first one: at most MODEL_ID_CHARS characters, none of them
    whitespace or a control character."""
    return len(value) <= MODEL_ID_CHARS and value.isprintable() and not any(char.isspace() for char in value)


def is_loopback_host(host: str) -> bool:
    """127.0.0.1 or localhost: the dashboard never listens anywhere else, and its Host check knows exactly these."""
    return host in DASHBOARD_HOSTS


_TEXT_RULES: dict[str, tuple[typing.Callable[[str], bool], str]] = {
    "url_v1": (lambda value: bool(_URL_V1.match(value)), "look like http://host:port/v1"),
    "url": (lambda value: bool(_URL.match(value)), "look like http://host:port"),
    "ports": (lambda value: bool(_PORTS.match(value)), "be port numbers separated by commas, like 7337,8888"),
    "path": (lambda value: bool(_PATH_CHARS.match(value)), "be a Windows path (or empty) without quotes or control characters"),
    "loopback": (is_loopback_host, "be 127.0.0.1 or localhost (a loopback address)"),
    "model_id": (is_model_id, f"be a model id of at most {MODEL_ID_CHARS} characters without spaces or control characters, "
                              "or empty for the first model the server offers"),
}


@dataclass(frozen=True)
class OptionSpec:
    section: str
    key: str
    kind: type
    low: float = 0
    high: float = 0
    choices: tuple[str, ...] = ()
    label: str = ""
    group: str = ""
    meaning: str = ""
    scale: int = 1
    text: str = ""
    restart: bool = False

    def validate(self, name: str, value: object) -> object:
        """The value in the option's type, or OptionError saying the allowed range."""
        if self.kind is str:
            return self._validate_text(name, value)
        if self.kind is bool:
            if not isinstance(value, bool):
                raise OptionError(f"option {name} must be true or false, got {value!r}.")
            return value
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise OptionError(f"option {name} must be a number from {self.low:g} to {self.high:g}, got {value!r}.")
        if self.kind is int and value != int(value):
            raise OptionError(f"option {name} must be a whole number from {self.low:g} to {self.high:g}, got {value!r}.")
        if not self.low <= value <= self.high:
            raise OptionError(f"option {name} must be from {self.low:g} to {self.high:g}, got {value!r}.")
        return int(value) if self.kind is int else float(value)

    def _validate_text(self, name: str, value: object) -> str:
        if not isinstance(value, str):
            raise OptionError(f"option {name} must be text, got {value!r}.")
        if self.choices:
            if value not in self.choices:
                raise OptionError(f"option {name} must be one of {', '.join(self.choices)}, got {value!r}.")
            return value
        check, wording = _TEXT_RULES[self.text]
        if not check(value):
            raise OptionError(f"option {name} must {wording}, got {value!r}.")
        return value

    def range_text(self) -> str:
        """The allowed values in plain words, for the Settings page."""
        if self.choices:
            return ", ".join(self.choices)
        if self.kind is bool:
            return "true or false"
        if self.kind is str:
            return _TEXT_RULES[self.text][1].removeprefix("be ").removeprefix("look ")
        return f"{self.low:g} to {self.high:g}"

    def to_setting(self, value: object) -> object:
        return int(value * self.scale) if self.scale != 1 else value  # type: ignore[operator]

    def from_setting(self, value: object) -> object:
        return value // self.scale if self.scale != 1 else value  # type: ignore[operator]


def _spec(group: str, field: str, kind: type, bounds: tuple[float, float] | tuple[str, ...] | str | None, *,
          label: str, meaning: str, scale: int = 1, restart: bool = False) -> OptionSpec:
    """One registry row. field is "section.key"; bounds: (low, high) for numbers, a tuple of choices,
    a text rule name, or None for a switch."""
    section, key = field.split(".")
    common = {"label": label, "group": group, "meaning": meaning, "restart": restart}
    if bounds is None:
        return OptionSpec(section, key, kind, **common)
    if isinstance(bounds, str):
        return OptionSpec(section, key, kind, text=bounds, **common)
    if isinstance(bounds[0], str):
        return OptionSpec(section, key, kind, choices=typing.cast(tuple[str, ...], bounds), **common)
    low, high = typing.cast(tuple[float, float], bounds)
    return OptionSpec(section, key, kind, low, high, scale=scale, **common)


OPTION_SPECS: dict[str, OptionSpec] = {
    # Mind
    "base_url": _spec("Mind", "model.base_url", str, "url_v1", label="model endpoint", meaning="Where the model node answers, an OpenAI-compatible http://host:port/v1."),
    "model_name": _spec("Mind", "model.name", str, "model_id", label="model", meaning="The model the server is asked for, by the id its /v1/models lists. Empty means the first model the server offers."),
    "context_tokens": _spec("Mind", "model.context_tokens", int, (0, 100_000_000), label="context window (tokens)", meaning="The most tokens one prompt and reply may hold on the model. 0 means what the server reports; servers other than vLLM usually do not report it, so set the model's context length here and compaction starts early enough to fit it."),
    "reasoning_effort": _spec("Mind", "model.reasoning_effort", str, ("low", "high", "max", REASONING_OFF), label="reasoning effort", meaning=f"How hard the model thinks before each reply, sent as chat_template_kwargs. {REASONING_OFF} sends no such field, for servers that refuse fields they do not know; only the owner switches it {REASONING_OFF} or back."),
    "max_tokens": _spec("Mind", "model.max_tokens", int, (256, 131072), label="max tokens per reply", meaning="The most tokens the model may write in one reply."),
    "temperature": _spec("Mind", "model.temperature", float, (0, 2), label="temperature", meaning="Randomness of the model's replies: 0 is the most predictable."),
    "connect_timeout_s": _spec("Mind", "model.connect_timeout_s", float, (1, 120), label="connect timeout (s)", meaning="How long to wait for the node to accept a connection."),
    "call_timeout_s": _spec("Mind", "model.call_timeout_s", float, (10, 3600), label="least silence time (s)", meaning="The least time the node may stay silent during one reply. A slow node gets more, from its measured speed. Also the silence limit of the model list request."),
    "call_deadline_s": _spec("Mind", "model.call_deadline_s", float, (30, 7200), label="least call time (s)", meaning="The least time one reply gets in total. A slow node gets more, from its measured speed; a reply cut by time is retried with twice the time."),
    "max_response_bytes": _spec("Mind", "model.max_response_bytes", int, (100_000, 100_000_000), label="max reply size (bytes)", meaning="A bigger reply is dropped and the call retried."),
    "backoff_initial_s": _spec("Mind", "model.backoff_initial_s", float, (0.5, 600), label="first retry wait (s)", meaning="Wait before the first retry after the node failed; it doubles each time."),
    "backoff_cap_s": _spec("Mind", "model.backoff_cap_s", float, (1, 3600), label="longest retry wait (s)", meaning="The doubling retry wait never goes above this."),
    "find_extra_ports": _spec("Mind", "find.extra_ports", str, "ports", label="Find Servers extra ports", meaning="Ports Find Servers looks at beside those of Ollama, LM Studio, llama.cpp and vLLM, like 5000,9000 (a container's published port, say). Ports above 65535 are skipped. Only the owner sets it."),
    "find_connect_ms": _spec("Mind", "find.connect_ms", int, (20, 5000), label="Find Servers connect time (ms)", meaning="The most Find Servers waits for one address and port to accept a connection. A starting value, to be measured on real networks. Only the owner sets it."),
    "find_workers": _spec("Mind", "find.workers", int, (1, 512), label="Find Servers connects at once", meaning="How many connections Find Servers tries at the same time. A starting value, to be measured on real networks. Only the owner sets it."),
    "find_deadline_s": _spec("Mind", "find.deadline_s", float, (1, 600), label="Find Servers longest search (s)", meaning="Find Servers stops after this long and shows what it found so far. Only the owner sets it."),
    "metrics_timeout_s": _spec("Mind", "model.metrics_timeout_s", float, (1, 60), label="load probe timeout (s)", meaning="How long to wait for the node's load figures before each call."),
    # Lanes
    "max_lanes": _spec("Lanes", "lanes.max_lanes", int, (1, 64), label="lanes (main wake included)", meaning="How many minds may work at once in one wake."),
    "lane_max_steps": _spec("Lanes", "lanes.lane_max_steps", int, (1, 1000), label="steps per lane", meaning="The most model replies one lane may use."),
    "lane_timeout_s": _spec("Lanes", "lanes.lane_timeout_s", float, (30, 86400), label="time per lane (s)", meaning="How long one lane may work before it is stopped. A slow node gives it more: at least two full replies at the measured speed."),
    "lane_reminder_below_percent": _spec("Lanes", "lanes.lane_reminder_below_percent", int, (0, 100), label="lane reminder below (%)", meaning="When its latest wakes used a smaller share of the lanes than this, every wake is told so in plain words; 0 never reminds."),
    # Pace
    "wake_interval_s": _spec("Pace", "wake.wake_interval_s", float, (0, 86400), label="seconds between wakes", meaning="Rest between the end of one wake and the start of the next."),
    "max_steps": _spec("Pace", "wake.max_steps", int, (1, 2000), label="steps per wake", meaning="The most model replies the main wake may use."),
    "wake_timeout_s": _spec("Pace", "wake.wake_timeout_s", float, (60, 86400), label="time per wake (s)", meaning="How long one wake may work before it is stopped and judged."),
    "node_busy_ceiling": _spec("Pace", "model.node_busy_ceiling", int, (1, 1000), label="node busy ceiling", meaning="Wait while the node already runs or queues this many requests."),
    "busy_poll_s": _spec("Pace", "model.busy_poll_s", float, (0.5, 600), label="busy recheck (s)", meaning="How often to look again while the node is busy."),
    "pause_poll_s": _spec("Pace", "wake.pause_poll_s", float, (0.01, 60), label="pause recheck (s)", meaning="How often a paused organism looks for Resume."),
    "watchdog_stale_minutes": _spec("Pace", "wake.watchdog_stale_minutes", int, (5, 120), label="watchdog (minutes)", meaning="start.ps1 restarts the runner when its heartbeat is older than this.", restart=True),
    "finish_refusals_max": _spec("Pace", "wake.finish_refusals_max", int, (0, 20), label="finish refusals per wake", meaning="Before finish goes through the core runs every check; while one that passed in the last good body fails, finish is refused, at most this many times per wake. 0 switches this off."),
    # Loops
    "exam_every": _spec("Loops", "urges.exam_every", int, (1, 100), label="kept wakes between exams", meaning="How many kept wakes pass before an EXAM wake."),
    "explore_after": _spec("Loops", "urges.explore_after", int, (1, 100), label="stagnant wakes before EXPLORE", meaning="Wakes without a gain (an exam that paid under the world reward, a BETTER verdict under checks) before it tries a different kind of change."),
    "reverts_before_prune": _spec("Loops", "urges.reverts_before_prune", int, (1, 100), label="reverts before PRUNE", meaning="Reverted wakes in a row before it takes a small safe PRUNE wake."),
    "pain_window": _spec("Loops", "urges.pain_window", int, (1, 100), label="pain window (wakes)", meaning="How many recent wakes count when reverts are tallied as pain."),
    "world_enabled": _spec("Loops", "world.enabled", bool, None, label="World exams", meaning="Whether EXAM wakes use the World."),
    "world_reserved_every": _spec("Loops", "world.reserved_every", int, (2, 100), label="exams between novelty exams", meaning="Every this many exams the tasks come from families the organism has never practised: the novelty gauge."),
    "world_novelty_supply": _spec("Loops", "world.novelty_supply", str, (NOVELTY_DIALECTS, NOVELTY_RESERVED), label="what novelty exams set", meaning=f"{NOVELTY_DIALECTS}: never-met families first, then dialects of practice families (a manual with a hidden set of its rules ignored, shown only by the examples), each set once, so novelty never runs out. {NOVELTY_RESERVED}: the old rule, reserved families only, kept as the fallback."),
    "world_long_memory": _spec("Loops", "world.long_memory", bool, None, label="long_memory dossiers", meaning="Whether every exam shows a dossier to keep and later exams ask about earlier ones (the long_memory family). Off: no dossiers and no questions; a question already open still grades. Owner-only."),
    "world_admissible_dialects": _spec("Loops", "world.admissible_dialects", bool, None, label="admissible dialects", meaning="Whether novelty exams set P-59 dialect items: their hidden inputs are the same for every set of departed rules, so a solver reading x alone can only guess among the unset ones (at worst 1 in 4 at the last item); five families whose inputs are solved by the manual have none. Off: the P-57 dialects, whose hidden inputs show which rules bind, so a solver that ignores the worked examples can earn full pay. An item already set grades as it was set. Owner-only."),
    # Context
    "main_compact_tokens": _spec("Context", "wake.main_compact_tokens", int, (16000, 480000), label="main compaction tokens", meaning="The main wake summarizes its history past this many prompt tokens."),
    "lane_compact_tokens": _spec("Context", "lanes.lane_compact_tokens", int, (16000, 480000), label="lane compaction tokens", meaning="A lane summarizes its history past this many prompt tokens."),
    "compact_keep_messages": _spec("Context", "wake.compact_keep_messages", int, (0, 100), label="messages kept on compaction", meaning="Newest messages kept word for word when a session is summarized."),
    "journal_entries": _spec("Context", "wake.journal_entries", int, (0, 100), label="journal entries shown", meaning="How many recent journal entries each wake reads."),
    "lessons_chars": _spec("Context", "wake.lessons_chars", int, (0, 200000), label="lessons shown (chars)", meaning="How much of memory/lessons.md each wake reads (the newest part)."),
    "objective_chars": _spec("Context", "wake.objective_chars", int, (100, 200000), label="objective shown (chars)", meaning="How much of OBJECTIVE.md each wake reads."),
    "inbox_chars": _spec("Context", "wake.inbox_chars", int, (100, 200000), label="owner messages shown (chars)", meaning="How much of the unread owner messages each wake reads."),
    "next_chars": _spec("Context", "wake.next_chars", int, (100, 200000), label="NEXT.md shown (chars)", meaning="How much of self/NEXT.md each wake reads."),
    "cortex_text_chars": _spec("Context", "wake.cortex_text_chars", int, (1000, 200000), label="cortex text shown (chars)", meaning="How much of each text the organism's cortex writes (its guide, each tool's description) a session reads."),
    "local_notes_chars": _spec("Context", "wake.local_notes_chars", int, (100, 200000), label="notes about this computer (chars)", meaning="How much of state\\genome_local.md, the owner's notes about this computer, is put under the laws as THIS COMPUTER. Only the owner sets it."),
    "listing_entries": _spec("Context", "wake.listing_entries", int, (10, 1000), label="body listing entries", meaning="How many top-level body entries each wake is shown."),
    "read_cap_chars": _spec("Context", "tools.read_cap_chars", int, (1000, 1000000), label="read_file slice (chars)", meaning="How much one read_file call returns."),
    "output_cap_chars": _spec("Context", "tools.output_cap_chars", int, (1000, 1000000), label="run output shown (chars)", meaning="How much of a run's stdout and stderr the model sees."),
    # Limits
    "job_limit_mb": _spec("Limits", "ram.job_limit_mb", int, (1024, 24576), label="total RAM (MB)", meaning="Memory all processes of one run may use together."),
    "process_limit_mb": _spec("Limits", "ram.process_limit_mb", int, (512, 24576), label="RAM per process (MB)", meaning="Memory one process may use; never above the total."),
    "max_processes": _spec("Limits", "ram.max_processes", int, (1, 256), label="processes per run", meaning="How many processes one run may have at once."),
    "core_limit_mb": _spec("Limits", "ram.core_limit_mb", int, (256, 16384), label="core RAM (MB)", meaning="Past this the core restarts itself between wakes."),
    "memory_gb": _spec("Limits", "budgets.memory_bytes", int, (5, 400), label="memory store (GB)", meaning="Size budget of memory/, the bulk store included.", scale=GB),
    "downloads_gb": _spec("Limits", "budgets.downloads_bytes", int, (1, 100), label="downloads (GB)", meaning="Size budget of downloads/.", scale=GB),
    "self_mb": _spec("Limits", "budgets.self_bytes", int, (1, 10000), label="self/ (MB)", meaning="Size budget of self/.", scale=MB),
    "body_gb": _spec("Limits", "budgets.body_bytes", int, (1, 100), label="snapshotted body (GB)", meaning="Size budget of the part of the body kept in snapshots.", scale=GB),
    "write_cap_kb": _spec("Limits", "tools.write_cap_bytes", int, (1, 10240), label="single write (KB)", meaning="The largest one write_file call may be.", scale=KB),
    "prune_at_percent": _spec("Limits", "urges.prune_at_percent", int, (20, 90), label="prune point (%)", meaning="A PRUNE wake starts when any size budget is this full."),
    "tidy_reflex": _spec("Limits", "urges.tidy_reflex", bool, None, label="TIDY reflex", meaning="Whether a TIDY wake asks the organism to sort its loose files (root files outside the layout, tmp_* files outside tmp/). Off keeps the old reflex order. Owner-only."),
    "tidy_at": _spec("Limits", "urges.tidy_at", int, (10, 100000), label="tidy point (loose files)", meaning="A TIDY wake starts when this many loose files are in the body. Owner-only."),
    "tidy_gap": _spec("Limits", "urges.tidy_gap", int, (1, 1000), label="wakes between TIDY wakes", meaning="At most one TIDY wake per this many counted wakes. Owner-only."),
    "walk_seconds": _spec("Limits", "budgets.walk_seconds", float, (1, 600), label="size walk (s)", meaning="The longest one measurement of body sizes may take."),
    "run_timeout_default_s": _spec("Limits", "tools.run_timeout_default_s", float, (1, 3600), label="run time default (s)", meaning="Time a run_python call gets when it does not ask."),
    "run_timeout_max_s": _spec("Limits", "tools.run_timeout_max_s", float, (1, 3600), label="run time maximum (s)", meaning="The longest a run_python call may take, unless its lane or wake still has more time: then it may ask for that."),
    "health_timeout_s": _spec("Limits", "referee.health_timeout_s", float, (1, 3600), label="least health check time (s)", meaning="The least time self/health.py is given. Above it the time follows its recent kept runs (3 times the slowest), at most a quarter of the wake's time; health and all checks share one wake's time per scoring pass."),
    "check_timeout_s": _spec("Limits", "referee.check_timeout_s", float, (1, 3600), label="least check time (s)", meaning="The least time one MEASURE check is given. Above it the time follows its recent kept runs (3 times the slowest), at most a quarter of the wake's time; a check the scoring pass has no time left for is not run and fails."),
    "snapshot_keep": _spec("Limits", "storage.snapshot_keep", int, (10, 100000), label="snapshots kept", meaning="How many body snapshots stay in history."),
    "log_max_bytes": _spec("Limits", "storage.log_max_bytes", int, (100_000, 1_000_000_000), label="log file size (bytes)", meaning="logs/organism.log rotates at this size.", restart=True),
    "log_backups": _spec("Limits", "storage.log_backups", int, (0, 100), label="log files kept", meaning="Rotated log files kept beside the current one.", restart=True),
    "jsonl_max_bytes": _spec("Limits", "storage.jsonl_max_bytes", int, (100_000, 1_000_000_000), label="history file size (bytes)", meaning="state/*.jsonl files rotate at this size.", restart=True),
    "journal_max_bytes": _spec("Limits", "storage.journal_max_bytes", int, (10_000, 100_000_000), label="journal size (bytes)", meaning="memory/journal.md is trimmed to this size.", restart=True),
    "walk_entry_cap": _spec("Limits", "storage.walk_entry_cap", int, (1000, 10_000_000), label="entries per body folder", meaning="A top-level body folder holding more entries than this is quarantined unwalked.", restart=True),
    "quarantine_limit_mb": _spec("Limits", "storage.quarantine_limit_bytes", int, (10, 1_000_000), label="stuck quarantine size (MB)", meaning="Past this much stuck in quarantine and graveyard, sandboxed code stops until the owner clears them.", scale=MB, restart=True),
    "quarantine_limit_entries": _spec("Limits", "storage.quarantine_limit_entries", int, (1, 100_000), label="stuck quarantine entries", meaning="Past this many stuck entries in quarantine and graveyard, sandboxed code stops until the owner clears them.", restart=True),
    "last_attempt_mb": _spec("Limits", "storage.last_attempt_bytes", int, (1, 10_000), label="rejected work kept (MB)", meaning="How much of a reverted wake's changed files is kept in tmp/last_attempt for the next wake; a file past it is skipped.", scale=MB),
    "trajectories_gb": _spec("Limits", "storage.trajectories_bytes", int, (1, 1000), label="wake trajectories kept (GB)", meaning="Every wake's exchange is saved in state/trajectories/; past this the oldest go. Only the owner sets it.", scale=GB),
    # Voice
    "chat_max_steps": _spec("Voice", "chat.max_steps", int, (1, 100), label="chat steps", meaning="The most model replies one chat answer may use."),
    "chat_timeout_s": _spec("Voice", "chat.timeout_s", float, (10, 3600), label="chat time (s)", meaning="The longest one chat answer may take. A slow node gives it more: chat steps times the measured typical call."),
    "thread_entries": _spec("Voice", "chat.thread_entries", int, (1, 500), label="chat messages shown", meaning="How many recent chat messages the page and the responder see."),
    "chat_max_messages": _spec("Voice", "storage.chat_max_messages", int, (10, 10000), label="chat messages kept", meaning="The chat thread keeps this many messages.", restart=True),
    # Dashboard
    "dashboard_host": _spec("Dashboard", "dashboard.host", str, "loopback", label="dashboard address", meaning="The dashboard listens here; loopback only.", restart=True),
    "dashboard_port": _spec("Dashboard", "dashboard.port", int, (1024, 65535), label="dashboard port", meaning="The dashboard's port on this PC.", restart=True),
    "history_rows": _spec("Dashboard", "caps.history_rows", int, (10, 10000), label="history rows read", meaning="Recent wakes read for vitals and charts."),
    "chart_points": _spec("Dashboard", "caps.chart_points", int, (10, 5000), label="chart points", meaning="Wakes drawn in the score chart."),
    "journal_rows": _spec("Dashboard", "caps.journal_rows", int, (1, 200), label="journal rows shown", meaning="Journal entries listed on Home."),
    "outbox_items": _spec("Dashboard", "caps.outbox_items", int, (1, 200), label="outbox items shown", meaning="Outbox messages listed on Home."),
    "vitals_rows": _spec("Dashboard", "caps.vitals_rows", int, (10, 5000), label="vitals rows", meaning="Vitals readings drawn in the size chart."),
    "lane_reports": _spec("Dashboard", "caps.lane_reports", int, (1, 1000), label="lane reports kept", meaning="Undelivered lane reports kept per wake."),
    # Machine
    "python_exe": _spec("Machine", "external.python_exe", str, "path", label="python.exe", meaning="The Python for the core's helpers; empty means find it (py launcher, PATH, registry).", restart=True),
    "git_exe": _spec("Machine", "external.git_exe", str, "path", label="git.exe", meaning="The git for body snapshots; empty means the one on PATH.", restart=True),
    "node_exe": _spec("Machine", "external.node_exe", str, "path", label="node.exe", meaning="The Node.js doctor reports; empty means the one on PATH."),
    "crawlrx_ports": _spec("Machine", "doctor.crawlrx_ports", str, "ports", label="CrawlRX ports", meaning="Loopback ports setup and doctor probe to tell apart the search engine, the scrape API, the challenge solver and MCP servers such as REA (core.pores)."),
    "ss_chromium_dir": _spec("Machine", "doctor.ss_chromium_dir", str, "path", label="SS Chromium folder", meaning="Where doctor looks for SS Chromium; empty means find it (ORGANISM_SS_DIR, then the top of each drive)."),
    "rea_dir": _spec("Machine", "doctor.rea_dir", str, "path", label="REA folder", meaning="Where doctor looks for REA; empty means find it (ORGANISM_REA_DIR, then the top of each drive)."),
    "ollama_url": _spec("Machine", "doctor.ollama_url", str, "url", label="Ollama address", meaning="Where doctor looks for Ollama."),
    "probe_timeout_s": _spec("Machine", "doctor.probe_timeout_s", float, (1, 60), label="doctor probe time (s)", meaning="How long doctor waits for each probe."),
}

OPTION_SPECS.update({
    # The Driver, alarms and the node floor (DESIGN.md 6c, 10b): owner limits, never set by the Driver or tune, except
    # driver_every, the Driver's cadence, which the Driver and the organism may move inside its range (core.tuning)
    "busy_floor_lanes": _spec("Limits", "model.busy_floor_lanes", int, (0, 64), label="model calls kept going on a busy node", meaning="While the node is over its busy ceiling this many model calls still run instead of waiting; 0 waits like everyone."),
    "driver_every": _spec("Loops", "steer.driver_every", int, (1, 20), label="wakes between Driver runs", meaning="The Driver looks at the whole run and steers after this many wakes at most; at once when an alarm opens; early when the run stalls or its direction expires. After failed runs in a row it waits 1, 2, 4 ... wakes, never more than this."),
    "driver_answer_chars": _spec("Limits", "steer.driver_answer_chars", int, (1000, 200000), label="largest Driver answer (chars)", meaning="A longer Driver answer is sent back to the Driver to shorten; the previous direction stays until one is used."),
    "driver_part_chars": _spec("Limits", "steer.driver_part_chars", int, (500, 100000), label="Driver view per part (chars)", meaning="How much of each part of the run (journal, loops, speed and the rest) the Driver is shown."),
    "alarm_flat_wakes": _spec("Limits", "steer.alarm_flat_wakes", int, (10, 10000), label="flat wakes before an alarm", meaning="An alarm opens when this many wakes pass with no BETTER wake and no World level rise."),
    "reward": _spec("Loops", "steer.reward", str, (REWARD_WORLD, REWARD_CHECKS), label="what pays the organism", meaning=f"{REWARD_WORLD}: only World exams pay (a level risen, more hidden cases passed at a level, a first meeting passed); checks guard the body and earn nothing. {REWARD_CHECKS}: the old rule, a new passing check made a wake BETTER, kept one release as the fallback. Only the owner sets it."),
    "rsi_epoch_wakes": _spec("Loops", "steer.rsi_epoch_wakes", int, (2, 1000), label="wakes per RSI epoch", meaning="The core's improvement rate (gain per 100k tokens written) is counted per epoch of this many wakes, voided ones left out; RSI holds when it rises five epochs in a row. A definition: the Driver and the organism never set it."),
    "stones": _spec("Limits", "steer.stones", bool, None, label="stepping stones", meaning="Whether the core archives kept bodies and may restart from one after a flat stretch. Owner-only."),
})

OPTION_SPECS.update({
    # The organism changing its own cortex (P-41 D3, core.selfapply): owner limits, never set by the Driver or tune
    "selfapply_max_per_day": _spec("Limits", "selfapply.max_per_day", int, (1, 24), label="core changes per day", meaning="How many changes of its own cortex the organism may propose in 24 hours, and the most that may be applied in 24 hours."),
    "selfapply_watch_wakes": _spec("Limits", "selfapply.watch_wakes", int, (3, 20), label="wakes watched after a core change", meaning="An applied core change is watched this many wakes (twice as many for loop choice and self-tuning) and undone when they go worse."),
    "selfapply_suite_ram_mb": _spec("Limits", "selfapply.suite_ram_mb", int, (512, 24576), label="core change test RAM (MB)", meaning="Memory the full test suite of a proposed core change may use."),
})

OPTION_SPECS.update({
    # Dynamic loops and tuning (DESIGN.md 6b)
    "loops_max_live": _spec("Loops", "loops.max_live", int, (1, 30), label="live loops at most", meaning="How many loops may compete for wakes at once; a new one past this means retiring one."),
    "loops_floor_every": _spec("Loops", "loops.floor_every", int, (2, 200), label="loop floor (wakes)", meaning="Every live loop gets at least one wake in this many loop wakes, so nothing starves."),
    "loops_dormant_after": _spec("Loops", "loops.dormant_after", int, (2, 200), label="gainless runs before dormant", meaning="A loop with no gain in this many runs in a row goes dormant and the organism is told."),
    "loops_dormant_every": _spec("Loops", "loops.dormant_every", int, (5, 1000), label="dormant loop trial (wakes)", meaning="A dormant loop is still tried once in this many loop wakes."),
    "loops_yield_decay": _spec("Loops", "loops.yield_decay", float, (0.5, 0.999), label="yield memory", meaning="How much of a loop's past yield each new run keeps; lower means recent runs count more."),
    "loops_stagnant_spread": _spec("Loops", "loops.stagnant_spread", float, (0, 1), label="spread when stagnant", meaning="While nothing improves, the share of loop wakes given to the most neglected loop."),
    "tune_window": _spec("Loops", "loops.tune_window", int, (2, 100), label="tune judged over (wakes)", meaning="A tune is judged by the yield of this many wakes after it and undone when yield fell."),
    "selftune_every": _spec("Loops", "loops.selftune_every", int, (1, 1000), label="self-tuning every (wakes)", meaning="How often the core moves wake interval, exam cadence, steps and time from what it measured."),
    "selftune_interval_max_s": _spec("Limits", "loops.selftune_interval_max_s", float, (10, 86400), label="self-tuned rest at most (s)", meaning="Self-tuning never moves the seconds between wakes above this, and brings a value above it back down. The organism and the Driver may still set more with tune."),
    "selftune_exam_every_max": _spec("Limits", "loops.selftune_exam_every_max", int, (1, 100), label="self-tuned exam gap at most (wakes)", meaning="Self-tuning never moves the kept wakes between exams above this, and brings a value above it back down: exams are the only thing that pays."),
    # Drives and curiosity (DESIGN.md 6d); the five rates are the genes a body's self/genes.json may set
    "hunger_rate": _spec("Drives", "drives.hunger_rate", float, (0.01, 0.5), label="hunger rise", meaning="How much hunger grows each wake that takes nothing in from outside."),
    "curiosity_rate": _spec("Drives", "drives.curiosity_rate", float, (0.01, 0.5), label="curiosity rise", meaning="How much curiosity grows each wake with open questions, three times this after a missed prediction."),
    "mastery_rate": _spec("Drives", "drives.mastery_rate", float, (0.01, 0.5), label="mastery rise", meaning="How much mastery grows each wake a skill sits in the almost band (30 to 80 percent passed)."),
    "boredom_rate": _spec("Drives", "drives.boredom_rate", float, (0.01, 0.5), label="boredom rise", meaning="How much boredom grows each wake that looks like the recent ones."),
    "purpose_rate": _spec("Drives", "drives.purpose_rate", float, (0.01, 0.5), label="purpose rise", meaning="How much purpose grows each wake that delivers nothing anyone used."),
    "drive_fall": _spec("Drives", "drives.fall", float, (0.1, 1), label="satisfaction fall", meaning="How far a drive falls when the core verifies what it wanted really happened."),
    "play_below": _spec("Drives", "drives.play_below", float, (0.05, 0.9), label="play below", meaning="When every drive is under this level the wake is a play wake."),
    "digest_window": _spec("Drives", "drives.digest_window", int, (1, 100), label="digestion window (wakes)", meaning="Intake no later kept wake used within this many wakes comes back as hunger."),
    "boredom_window": _spec("Drives", "drives.boredom_window", int, (2, 50), label="sameness window (wakes)", meaning="How many recent wakes are compared when boredom looks for sameness."),
    "questions_shown": _spec("Drives", "drives.questions_shown", int, (0, 50), label="open questions shown", meaning="How many open questions each wake is shown, where learning is fastest first."),
})


READ_ONLY_GROUPS = ("Machine",)  # executables and paths the core starts: edited in core/config.json by hand only


def is_read_only(name: str) -> bool:
    spec = OPTION_SPECS.get(name)
    return spec is not None and spec.group in READ_ONLY_GROUPS


def _refuse_read_only(names: typing.Iterable[str]) -> None:
    locked = sorted(name for name in names if is_read_only(name))
    if locked:
        raise OptionError(
            f"{', '.join(locked)} cannot be set from the dashboard: the core starts what these name, so edit "
            "core/config.json by hand and restart."
        )


def validate_options(raw: dict[str, object]) -> dict[str, object]:
    """Every entry validated; the first bad one raises OptionError."""
    clean: dict[str, object] = {}
    for name, value in raw.items():
        spec = OPTION_SPECS.get(name)
        if spec is None:
            raise OptionError(f"unknown option {name!r}. Known options: {', '.join(OPTION_SPECS)}.")
        clean[name] = spec.validate(name, value)
    return clean


def read_options(path: Path) -> dict[str, object]:
    """Valid owner options from disk. Bad entries are logged and skipped, never fatal."""
    try:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
    except (OSError, ValueError) as error:
        log.warning("ignoring unreadable %s: %s", path, error)
        return {}
    if not isinstance(raw, dict):
        return {}
    clean: dict[str, object] = {}
    for name, value in raw.items():
        if is_read_only(name):
            log.warning("ignoring option %s in %s: it is set in core/config.json only", name, path)
            continue
        try:
            clean.update(validate_options({name: value}))
        except OptionError as error:
            log.warning("ignoring option: %s", error)
    return clean


WATCHDOG_MARGIN_S = 60.0  # the least slack the watchdog keeps over the longest single step
WATCHDOG_MARGIN_SHARE = 0.25  # and at least this share of that step


def ram_problem(settings: Settings) -> str | None:
    ram = settings.ram
    if ram.process_limit_mb > ram.job_limit_mb:
        return (f"RAM per process ({ram.process_limit_mb} MB) cannot be above the total RAM ({ram.job_limit_mb} MB): "
                "lower RAM per process or raise the total RAM.")
    return None


def watchdog_problem(settings: Settings) -> str | None:
    """start.ps1 restarts a runner whose heartbeat is older than watchdog_stale_minutes: it must be comfortably
    longer than the longest single step the runner can spend in one call. A model call is not such a step: it keeps
    the heartbeat fresh while it runs (core.speed.SpeedMeter), however long the node takes."""
    steps = {
        "run_timeout_max_s": settings.tools.run_timeout_max_s, "check_timeout_s": settings.referee.check_timeout_s,
        "health_timeout_s": settings.referee.health_timeout_s,
    }
    name, longest = max(steps.items(), key=lambda item: item[1])
    needed = longest + max(WATCHDOG_MARGIN_S, longest * WATCHDOG_MARGIN_SHARE)
    minutes = settings.wake.watchdog_stale_minutes
    if minutes * 60 >= needed:
        return None
    return (
        f"watchdog_stale_minutes ({minutes} min = {minutes * 60} s) must be comfortably longer than the longest single "
        f"step, {name} ({longest:g} s): at least {needed:g} s. Raise watchdog_stale_minutes to {math.ceil(needed / 60)} "
        f"or lower {name}."
    )


def limits_problem(settings: Settings) -> str | None:
    """Why a set of values cannot hold together, or None."""
    return ram_problem(settings) or watchdog_problem(settings)


def _store(path: Path, options: dict[str, object]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(options, indent=1), encoding="utf-8")


def write_options(path: Path, updates: dict[str, object], base: Settings | None = None) -> dict[str, object]:
    """Validate updates, merge into the stored options, return the merged set.

    With base (the config defaults) the merged set must also hold together, like RAM per process
    never above the total. Options of the read-only groups are refused.
    """
    _refuse_read_only(updates)
    merged = read_options(path) | validate_options(updates)
    problem = limits_problem(_written_into(base, merged)) if base is not None else None
    if problem:
        raise OptionError(problem)
    _store(path, merged)
    return merged


def reset_option(path: Path, name: str, base: Settings | None = None) -> dict[str, object]:
    """Drop one owner option so its config.json default applies again; return what is left.
    With base (the config defaults) what is left must still hold together."""
    if name not in OPTION_SPECS:
        raise OptionError(f"unknown option {name!r}. Known options: {', '.join(OPTION_SPECS)}.")
    _refuse_read_only([name])
    remaining = {key: value for key, value in read_options(path).items() if key != name}
    problem = limits_problem(_written_into(base, remaining)) if base is not None else None
    if problem:
        raise OptionError(problem)
    _store(path, remaining)
    return remaining


def _written_into(settings: Settings, options: dict[str, object]) -> Settings:
    """A copy of settings with each owner option written into its section (scaled to the field's unit)."""
    for name, value in options.items():
        spec = OPTION_SPECS[name]
        section = getattr(settings, spec.section)
        settings = dataclasses.replace(settings, **{spec.section: dataclasses.replace(section, **{spec.key: spec.to_setting(value)})})
    return settings


def apply_options(settings: Settings, options: dict[str, object]) -> Settings:
    """settings with the owner options applied. A RAM per process above the total is lowered to the total,
    so a hand-edited options file cannot break the membrane. A watchdog too short for the longest step is
    logged (the dashboard refuses to save one; start.ps1 reads the value at its next start)."""
    settings = _written_into(settings, options)
    problem = ram_problem(settings)
    if problem:
        log.warning("%s Using the total for both.", problem)
        settings = dataclasses.replace(settings, ram=dataclasses.replace(settings.ram, process_limit_mb=settings.ram.job_limit_mb))
    watchdog = watchdog_problem(settings)
    if watchdog:
        log.warning("%s", watchdog)
    return settings


def current_options(settings: Settings) -> dict[str, object]:
    """The effective value of every option in the option's own unit, for the dashboard."""
    return {name: spec.from_setting(getattr(getattr(settings, spec.section), spec.key)) for name, spec in OPTION_SPECS.items()}


def write_permission(path: Path, name: str, value: str) -> dict[str, str]:
    """Set one owner switch after checking it against its choices; return every switch."""
    choices = PERMISSION_CHOICES.get(name)
    if choices is None or value not in choices:
        raise OptionError(f"{name} must be one of {', '.join(choices or ())}, got {value!r}.")
    switches = read_permissions(path) | {name: value}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(switches, indent=1), encoding="utf-8")
    return switches
