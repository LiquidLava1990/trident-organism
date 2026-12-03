"""Vital signs, energy accounting, urge selection, size budgets and the senses the core keeps.

Reflex selection is one pure function of the vitals (select_reflex); every
other wake goes to a loop chosen by core.loops. Energy is accounted and
reported, never used to stop the organism.
"""

from __future__ import annotations

import ctypes
import json
import logging
import os
import sys
import threading
import time
from ctypes import wintypes
from collections.abc import Callable, Iterable, Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path

from core.confine import is_inside_body
from core.settings import (
    BODY_FOLDERS, BODY_ROOT_FILES, OPTION_SPECS, REWARD_CHECKS, REWARD_WORLD, BudgetSettings, UrgeSettings,
)

AREAS = ("body", "self", "memory", "downloads")
UNSNAPSHOTTED = ("downloads", "world", "inbox", "outbox", "tmp", "memory/store")
NEVER_REVERTED_PARTS = ("memory/store", "tmp")
LOOSE_FILES = "loose_files"  # a parts-walk count, not bytes: files at the root outside the layout, tmp_* outside tmp/
COUNTED_PARTS = frozenset({LOOSE_FILES})  # parts the walk counts files of (1 each) instead of adding their sizes
LAYOUT_NAMES = frozenset(name.split("/", 1)[0].casefold() for name in (*BODY_FOLDERS, *BODY_ROOT_FILES))
SCRATCH_PREFIX = "tmp_"  # a file named like this belongs in tmp/
SCRATCH_FOLDER = "tmp"
SEED_WALK_SECONDS = 5.0
WALK_FACTOR = 2.0  # a size walk gets this many times its last complete walk, never under budgets.walk_seconds
WALK_CAP_S = float(OPTION_SPECS["walk_seconds"].high)  # and never more than the top of the walk_seconds range
SIZE_WALKS_FILE = "size_walks.json"  # in state/: the last complete walk per folder, read at start
WALKS_KEPT = 64  # folders whose last complete walk is kept in SIZE_WALKS_FILE
WALK_BEAT_S = 1.0  # a walk touches the heartbeat at most this often
WALK_CUT_TEXT = ("the last walk of your body was cut short, so the sizes are the larger of what it counted and the last "
                 "complete walk; the next walk gets more time")
WALK_PARTS = "parts"  # the WalkBook name of the whole-body walk (each budget area has its own)
KEPT = "KEPT"
REVERTED = "REVERTED"
TIDY = "TIDY"  # the reflex urge that asks the organism to sort its loose files (_tidy_urge)
NO_TIDY_SEEN = 1_000_000  # since_tidy when the history rows read hold no TIDY: above any tidy_gap (owner maximum 1000)
TIDY_WHY = ("{loose} loose files clutter your body (at or above tidy_at {tidy_at}): files at the body root outside its "
            "layout and tmp_* files outside tmp/. Sort what you keep into named tools (in self/ or work/), delete the "
            "rest, and set yourself a way to stay tidy: write throwaway scripts in tmp/ (emptied for you), or add a "
            'janitor loop in self/loops/ with the trigger "loose_files >= {tidy_at}"')
VOIDED = "VOIDED"  # a wake the model node disrupted, or the runner stopped in: the node's fault, never evidence (core.node_watch)
BETTER = "BETTER"
STAGNATION_SINCE = {REWARD_WORLD: "since an exam last paid you (checks earn nothing)", REWARD_CHECKS: "since the last BETTER verdict"}
_name_set_lock = threading.Lock()
log = logging.getLogger("organism.vitals")


# ---------------------------------------------------------------- sizes and budgets

def _under(relative: str, prefix: str) -> bool:
    return relative == prefix or relative.startswith(prefix + "/")


def areas_of(relative: str) -> tuple[str, ...]:
    """The budgets a body-relative path counts toward. "body" is the snapshotted part of the body."""
    relative = relative.lower()
    top = relative.split("/", 1)[0]
    if any(_under(relative, prefix) for prefix in UNSNAPSHOTTED):
        return (top,) if top in ("downloads", "memory") else ()
    return ("body", top) if top in ("self", "memory") else ("body",)


class _Walk:
    """Regular files under a root, never following links or junctions, skipping some folders, until deadline,
    touching beat at most every WALK_BEAT_S so a long walk is never taken for a hang. cut is True when the deadline
    stopped it before every folder was seen; root_seen is True once the root folder itself was scanned."""

    def __init__(self, where: tuple[Path, frozenset[str]], deadline: float, clock: Callable[[], float], beat: Callable[[], None]) -> None:
        self._root, self._skip = where
        self._deadline = deadline
        self._clock = clock
        self._beat = beat
        self.cut = False
        self.root_seen = False

    def files(self) -> Iterator[tuple[Path, int]]:
        stack = [self._root]
        beaten: float | None = None
        while stack:
            now = self._clock()
            if now >= self._deadline:
                self.cut = True
                return
            if beaten is None or now - beaten >= WALK_BEAT_S:
                self._beat()
                beaten = now
            files, folders = _scan(stack.pop(), self._skip)
            self.root_seen = True  # the root is the first folder popped
            stack.extend(folders)
            yield from files


def _scan(folder: Path, skip: frozenset[str]) -> tuple[list[tuple[Path, int]], list[Path]]:
    """Files with sizes and subfolders to visit in one folder; links, junctions and skipped folders left out."""
    try:
        entries = list(os.scandir(folder))
    except OSError:
        return [], []
    files: list[tuple[Path, int]] = []
    folders: list[Path] = []
    for entry in entries:
        if entry.is_symlink() or entry.is_junction():
            continue
        if entry.is_dir() and os.path.normcase(entry.path) not in skip:
            folders.append(Path(entry.path))
        elif entry.is_file():
            files.append((Path(entry.path), entry.stat().st_size))
    return files, folders


def _area_walk(body: Path, area: str) -> tuple[Path, frozenset[str]]:
    """Where to walk for one area, and the folders that cannot count toward it."""
    if area != "body":
        return body / area, frozenset()
    return body, frozenset(os.path.normcase(str(body / prefix)) for prefix in UNSNAPSHOTTED)


def _is_loose(relative: str) -> bool:
    """Whether a body-relative file is clutter: directly at the root, or directly inside a root folder, under a root
    name outside the layout (so shoving loose files into one new folder still counts them), or named tmp_* anywhere
    but under tmp/. Case never matters (the body is on Windows)."""
    segments = relative.casefold().split("/")
    if len(segments) <= 2 and segments[0] not in LAYOUT_NAMES:
        return True
    return segments[-1].startswith(SCRATCH_PREFIX) and segments[0] != SCRATCH_FOLDER


def _parts_of(relative: str) -> Iterator[str]:
    """The budget areas, never-reverted parts and counted parts (COUNTED_PARTS) a body-relative path counts toward."""
    yield from areas_of(relative)
    yield from (part for part in NEVER_REVERTED_PARTS if _under(relative.lower(), part))
    if _is_loose(relative):
        yield LOOSE_FILES


def _is_number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _complete_walks(raw: dict[str, object]) -> dict[str, tuple[float, dict[str, int]]]:
    """The well-formed entries of SIZE_WALKS_FILE, the last WALKS_KEPT; anything malformed is skipped."""
    walks: dict[str, tuple[float, dict[str, int]]] = {}
    for key, entry in list(raw.items())[-WALKS_KEPT:]:
        seconds, sizes = (entry.get("seconds"), entry.get("sizes")) if isinstance(entry, dict) else (None, None)
        if _is_number(seconds) and isinstance(sizes, dict):
            walks[str(key)] = (float(seconds), {str(name): int(count) for name, count in sizes.items() if _is_number(count)})  # type: ignore[arg-type]
    return walks


def _cut_figure(name: str, counted: int, last: int, root_seen: bool) -> int:
    """What a cut walk reports for one name. A size is the larger of what it counted and the last complete walk, so a
    cut walk never shrinks a budget. A file count (COUNTED_PARTS) is never kept high from a stale walk, or a tidied
    body would go on reading as cluttered: it is the cut walk's own count once the root was scanned, else the last
    complete count."""
    if name not in COUNTED_PARTS:
        return max(counted, last)
    return counted if root_seen else last


class WalkBook:
    """Size walks that keep up with the body. Per folder walked it remembers how long the last complete walk took
    and what it counted (kept in state/ once attached, so a restart does not forget them). A walk gets WALK_FACTOR
    times that, never under the configured floor (budgets.walk_seconds) and never over WALK_CAP_S. A walk cut short
    says so (logged, and cut_note), never counts less than the last complete walk, and gives the next walk the time
    it used, so a grown body is soon walked whole again."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock = clock
        self._lock = threading.Lock()
        self._seconds: dict[str, float] = {}
        self._complete: dict[str, tuple[float, dict[str, int]]] = {}
        self._cut: dict[str, str] = {}
        self._file: Path | None = None
        self._beat: Callable[[], None] = lambda: None

    def attach(self, state_file: Path, beat: Callable[[], None]) -> None:
        """Keep the last complete walk per folder in state_file (at most WALKS_KEPT) and read it now: a missing or
        corrupt file starts empty. Every walk from now on touches beat while it runs."""
        complete = _complete_walks(read_state(state_file))
        with self._lock:
            self._file, self._beat = state_file, beat
            self._complete = complete
            self._seconds = {key: seconds for key, (seconds, _) in complete.items()}
            self._cut.clear()

    @staticmethod
    def _key(root: Path, part: str) -> str:
        return f"{os.path.normcase(str(root))}|{part}"

    def time_for(self, root: Path, floor: float, part: str = WALK_PARTS) -> float:
        with self._lock:
            last = self._seconds.get(self._key(root, part))
        return floor if last is None else max(floor, min(WALK_CAP_S, WALK_FACTOR * last))

    def walk(self, where: tuple[Path, frozenset[str]], floor: float, part: str) -> _Walk:
        """A walk of where (a root and the folders to skip) with the time time_for gives it."""
        return _Walk(where, self._clock() + self.time_for(where[0], floor, part), self._clock, self._beat)

    def cut_note(self, root: Path, part: str = WALK_PARTS) -> str:
        """Why the last walk of root was not whole, or "" when it was."""
        with self._lock:
            return self._cut.get(self._key(root, part), "")

    def parts(self, body: Path, floor: float) -> dict[str, int]:
        """Bytes per budget area plus the never-reverted parts in NEVER_REVERTED_PARTS, and the file counts in
        COUNTED_PARTS, in one walk."""
        sizes = dict.fromkeys((*AREAS, *NEVER_REVERTED_PARTS, *sorted(COUNTED_PARTS)), 0)
        return self._measure((body, frozenset()), floor, WALK_PARTS, sizes, _parts_of)

    def area(self, body: Path, area: str, floor: float) -> int:
        return self._measure(_area_walk(body, area), floor, area, {area: 0}, lambda relative: (area,))[area]

    def _measure(self, where: tuple[Path, frozenset[str]], floor: float, part: str, sizes: dict[str, int],
                 counts: Callable[[str], Iterable[str]]) -> dict[str, int]:
        """One walk of where (a root and the folders to skip), adding each file's size to the names counts gives it
        (1 instead of the size for a name in COUNTED_PARTS)."""
        root = where[0]
        started = self._clock()
        walk = self.walk(where, floor, part)
        for path, size in walk.files():
            for name in counts(path.relative_to(root).as_posix()):
                sizes[name] += 1 if name in COUNTED_PARTS else size
        return self._settle(self._key(root, part), sizes, walk, self._clock() - started)

    def _settle(self, key: str, sizes: dict[str, int], walk: _Walk, took: float) -> dict[str, int]:
        with self._lock:
            if not walk.cut:
                self._seconds[key] = took
                self._keep_complete(key, took, sizes)
                self._cut.pop(key, None)
                return sizes
            self._seconds[key] = max(self._seconds.get(key, 0.0), took)
            last = self._complete.get(key, (0.0, {}))[1]
            note = (f"the size walk of {key.split('|')[0]} ({key.split('|')[1]}) was cut short after {took:.1f} s: the sizes "
                    "used are the larger of what it counted and the last complete walk, and the next walk gets more time")
            self._cut[key] = note
        log.warning(note)
        return {name: _cut_figure(name, count, last.get(name, 0), walk.root_seen) for name, count in sizes.items()}

    def _keep_complete(self, key: str, took: float, sizes: dict[str, int]) -> None:
        """Remember a complete walk, the newest last, at most WALKS_KEPT, and write them to the attached state file
        (called under the lock). A project whose state/ is gone is not written: the walks are measured again."""
        self._complete.pop(key, None)
        self._complete[key] = (took, dict(sizes))
        while len(self._complete) > WALKS_KEPT:
            self._complete.pop(next(iter(self._complete)))
        if self._file is None or not self._file.parent.is_dir():
            return
        try:
            write_state(self._file, {name: {"seconds": round(seconds, 3), "sizes": counted}
                                     for name, (seconds, counted) in self._complete.items()})
        except OSError as error:
            log.warning("could not keep the size walks in %s (%s): after a restart they are measured again", self._file, error)


WALKS = WalkBook()  # the core's one book of size walks: the referee, the vitals and the write budgets share it


def measure_parts(body: Path, seconds: float) -> dict[str, int]:
    """Bytes per budget area plus the never-reverted parts, in one walk given at least `seconds` (WalkBook)."""
    return WALKS.parts(body, seconds)


def measure_area(body: Path, area: str, seconds: float) -> int:
    return WALKS.area(body, area, seconds)


def budget_limits(budgets: BudgetSettings) -> dict[str, int]:
    return {
        "body": budgets.body_bytes, "self": budgets.self_bytes,
        "memory": budgets.memory_bytes, "downloads": budgets.downloads_bytes,
    }


def size_percents(sizes: dict[str, int], limits: dict[str, int]) -> dict[str, float]:
    return {area: round(100.0 * sizes[area] / limits[area], 2) for area in AREAS}


def _largest_files(body: Path, area: str, seconds: float, count: int = 5) -> list[str]:
    walk = WALKS.walk(_area_walk(body, area), seconds, area)
    files = [(size, path.relative_to(body).as_posix()) for path, size in walk.files()]
    return [f"{name} ({size} bytes)" for size, name in sorted(files, reverse=True)[:count]]


class SizeLedger:
    """Body sizes measured once per wake, then kept current by the tools' own writes.

    A write that would cross a budget re-measures only the affected area before
    refusing, so files deleted by the organism's code since the wake began count.
    """

    def __init__(self, body: Path) -> None:
        self._body = body
        self._lock = threading.Lock()
        self._sizes = dict.fromkeys(AREAS, 0)
        self._loose = 0

    def remeasure(self, seconds: float) -> dict[str, int]:
        """Bytes per budget area, in the one whole-body parts walk (measure_parts), which also counts the loose files."""
        parts = measure_parts(self._body, seconds)
        sizes = {area: parts[area] for area in AREAS}
        with self._lock:
            self._sizes, self._loose = sizes, parts[LOOSE_FILES]
        return dict(sizes)

    def sizes(self) -> dict[str, int]:
        with self._lock:
            return dict(self._sizes)

    def loose_files(self) -> int:
        """The loose files the last remeasure counted (_is_loose)."""
        with self._lock:
            return self._loose

    def walk_cut(self) -> bool:
        """True when the last size walk of the body ran out of time (WalkBook.cut_note)."""
        return bool(WALKS.cut_note(self._body))

    def refusal(self, relative: str, delta_bytes: int, budgets: BudgetSettings) -> str | None:
        """None when a write of delta_bytes to relative fits every budget, else what to delete."""
        if delta_bytes <= 0:
            return None
        limits = budget_limits(budgets)
        for area in areas_of(relative):
            if self.sizes()[area] + delta_bytes <= limits[area]:
                continue
            measured = measure_area(self._body, area, budgets.walk_seconds)
            with self._lock:
                self._sizes[area] = measured
            if measured + delta_bytes > limits[area]:
                largest = "; ".join(_largest_files(self._body, area, budgets.walk_seconds)) or "nothing large found"
                return (
                    f"the {area} budget is {limits[area]} bytes and holds {measured}; this write adds "
                    f"{delta_bytes}. Delete or shrink files in {area} first. Largest: {largest}."
                )
        return None

    def record(self, relative: str, delta_bytes: int) -> None:
        with self._lock:
            for area in areas_of(relative):
                self._sizes[area] = max(0, self._sizes[area] + delta_bytes)


# ---------------------------------------------------------------- RAM

class _MemoryCounters(ctypes.Structure):
    _fields_ = [
        ("cb", wintypes.DWORD), ("PageFaultCount", wintypes.DWORD),
        ("PeakWorkingSetSize", ctypes.c_size_t), ("WorkingSetSize", ctypes.c_size_t),
        ("QuotaPeakPagedPoolUsage", ctypes.c_size_t), ("QuotaPagedPoolUsage", ctypes.c_size_t),
        ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t), ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
        ("PagefileUsage", ctypes.c_size_t), ("PeakPagefileUsage", ctypes.c_size_t),
    ]


def core_working_set_mb() -> float:
    """This process's working set in MB (GetProcessMemoryInfo). 0.0 where it cannot be read."""
    if sys.platform != "win32":
        return 0.0
    counters = _MemoryCounters()
    counters.cb = ctypes.sizeof(counters)
    psapi, kernel32 = ctypes.WinDLL("psapi"), ctypes.WinDLL("kernel32")
    kernel32.GetCurrentProcess.restype = wintypes.HANDLE
    psapi.GetProcessMemoryInfo.argtypes = [wintypes.HANDLE, ctypes.POINTER(_MemoryCounters), wintypes.DWORD]
    if not psapi.GetProcessMemoryInfo(kernel32.GetCurrentProcess(), ctypes.byref(counters), counters.cb):
        return 0.0
    return round(counters.WorkingSetSize / 1048576, 1)


@dataclass(frozen=True)
class Ram:
    core_mb: float = 0.0
    job_peak_mb: float = 0.0
    core_limit_mb: int = 1
    job_limit_mb: int = 1

    @property
    def percent(self) -> dict[str, float]:
        return {
            "core": round(100.0 * self.core_mb / self.core_limit_mb, 1),
            "job": round(100.0 * self.job_peak_mb / self.job_limit_mb, 1),
        }


# ---------------------------------------------------------------- energy

@dataclass(frozen=True)
class Energy:
    model_calls: int = 0
    lane_seconds: float = 0.0
    tokens_out: int = 0
    unanswered_s: float = 0.0  # model call time no answer came back for (core.lanes.Session._counted)
    tool_s: float = 0.0  # time the tool calls ran


class EnergyMeter:
    """Lane-seconds, model calls, tokens written, model time unanswered and tool time for one wake, shared by the
    main session and its lanes."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._calls = 0
        self._seconds = 0.0
        self._tokens = 0
        self._unanswered = 0.0
        self._tools = 0.0
        self._on_call: Callable[[], None] | None = None

    def observe(self, on_call: Callable[[], None]) -> None:
        """on_call runs at every model call counted from now on, main and lanes alike, as the call starts (so after
        the calls before it and everything their replies did): the open exam's call budget (P-58)."""
        self._on_call = on_call

    def add_unanswered(self, seconds: float) -> None:
        with self._lock:
            self._unanswered += max(0.0, seconds)

    def add_tool_seconds(self, seconds: float) -> None:
        with self._lock:
            self._tools += max(0.0, seconds)

    def add_call(self) -> None:
        with self._lock:
            self._calls += 1
            on_call = self._on_call
        if on_call is not None:
            on_call()

    def add_seconds(self, seconds: float) -> None:
        with self._lock:
            self._seconds += seconds

    def add_tokens(self, tokens: int) -> None:
        with self._lock:
            self._tokens += max(0, tokens)

    def reading(self) -> Energy:
        with self._lock:
            return Energy(self._calls, round(self._seconds, 1), self._tokens, round(self._unanswered, 1), round(self._tools, 1))


# ---------------------------------------------------------------- senses kept by the core

def read_name_set(path: Path) -> set[str]:
    try:
        return set(json.loads(path.read_text(encoding="utf-8")))
    except (OSError, ValueError, TypeError):
        return set()


def add_to_name_set(path: Path, names: list[str]) -> None:
    with _name_set_lock:
        current = read_name_set(path)
        if set(names) <= current:
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(sorted(current | set(names)), indent=0), encoding="utf-8")


def read_state(path: Path) -> dict[str, object]:
    """A core-owned JSON object in state/. Missing or unreadable means empty (logged), never a crash."""
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except (OSError, ValueError) as error:
        log.warning("state file %s unreadable (%s): starting it fresh", path, error)
        return {}
    return data if isinstance(data, dict) else {}


def write_state(path: Path, data: dict[str, object]) -> None:
    """Write a core-owned JSON object whole: to a side file first, then replace, so a crash leaves the old one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    side = path.with_name(path.name + ".new")
    side.write_text(json.dumps(data, indent=1, ensure_ascii=False), encoding="utf-8")
    side.replace(path)


def _inbox_key(path: Path) -> str:
    stat = path.stat()
    return f"{path.name}|{stat.st_mtime_ns}|{stat.st_size}"


def unread_inbox(body: Path, seen_file: Path) -> list[Path]:
    """Owner messages in inbox/ not yet shown to a completed wake (a changed file counts as new)."""
    inbox = body / "inbox"
    if not inbox.is_dir():
        return []
    seen = read_name_set(seen_file)
    messages = [path for path in inbox.iterdir() if is_inside_body(path, body) and path.is_file()]
    return sorted(path for path in messages if _inbox_key(path) not in seen)


def mark_inbox_read(seen_file: Path, messages: list[Path]) -> None:
    add_to_name_set(seen_file, [_inbox_key(path) for path in messages if path.is_file()])


def unread_seeds(body: Path, read_file: Path) -> list[str]:
    seeds = body / "seeds"
    if not seeds.is_dir():
        return []
    already = read_name_set(read_file)
    walk = _Walk((seeds, frozenset()), time.monotonic() + SEED_WALK_SECONDS, time.monotonic, lambda: None)
    return sorted(path.relative_to(body).as_posix() for path, _ in walk.files() if path.relative_to(body).as_posix() not in already)


# ---------------------------------------------------------------- history summary

@dataclass(frozen=True)
class HistorySummary:
    last_verdict: str = ""
    reverts_in_row: int = 0
    reverts_recent: int = 0
    stagnation: int = 0
    kept_since_exam: int = 0
    since_tidy: int = NO_TIDY_SEEN  # counted wakes since the last TIDY wake; NO_TIDY_SEEN when the rows read hold none
    last_energy: Energy = Energy()
    energy_per_better: Energy | None = None
    recent_kinds: list[str] = field(default_factory=list)
    wakes: int = 0
    reward: str = REWARD_WORLD  # the steer.reward rule stagnation was counted by (_paid)


def _trailing(records: list[dict[str, object]], stop: Callable[[dict[str, object]], bool]) -> int:
    count = 0
    for record in reversed(records):
        if stop(record):
            break
        count += 1
    return count


def _since_tidy(records: list[dict[str, object]]) -> int:
    """Counted wakes since the last TIDY row; NO_TIDY_SEEN when the rows read hold none, so a tidy_gap longer than the
    history window still fires (the window, not the organism, ran out)."""
    if not any(record.get("urge") == TIDY for record in records):
        return NO_TIDY_SEEN
    return _trailing(records, lambda record: record.get("urge") == TIDY)


def _paid(record: dict[str, object], reward: str) -> bool:
    """Whether a history row ended stagnation: under steer.reward "world" the World measured a gain in that wake (its
    world_gain), under "checks" it was labelled BETTER."""
    if reward == REWARD_CHECKS:
        return record.get("label") == BETTER
    return _spent(record, "world_gain") > 0


def _kept_since_exam(records: list[dict[str, object]]) -> int:
    since = _trailing(records, lambda record: record.get("urge") == "EXAM")
    return sum(record.get("verdict") == KEPT for record in records[len(records) - since:])


ENERGY_PARTS = ("model_calls", "lane_seconds", "tokens_out")  # the fields of Energy, as a wake record names them


def _spent(record: dict[str, object], part: str) -> float:
    """One number of a wake's journal record (a part of its energy, its World gain); 0 when the record is older than
    the field."""
    value = record.get(part, 0)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def counted_rows(records: list[dict[str, object]]) -> list[dict[str, object]]:
    """The history rows that are evidence of how the organism does: every one but a voided wake's. A voided wake is
    no revert, no pain, no kept wake and no sample for self-tuning or the alarms."""
    return [record for record in records if record.get("verdict") != VOIDED]


def summarize_history(records: list[dict[str, object]], pain_window: int, reward: str) -> HistorySummary:
    """Pure summary of the wake history used by the vitals. Voided wakes count only toward the wake number. reward is
    the steer.reward rule stagnation counts by (_paid)."""
    wakes = int(records[-1].get("wake", len(records))) if records else 0  # type: ignore[call-overload]
    records = counted_rows(records)
    if not records:
        return HistorySummary(wakes=wakes, reward=reward)
    better = [record for record in records if record.get("label") == BETTER]
    total = {part: sum(_spent(record, part) for record in records) for part in ENERGY_PARTS}
    per_better = (Energy(round(total["model_calls"] / len(better)), round(total["lane_seconds"] / len(better), 1),
                         round(total["tokens_out"] / len(better))) if better else None)
    kinds: list[str] = []
    for record in records[-pain_window:]:
        kinds.extend(kind for kind in record.get("kinds", []) if kind not in kinds)
    last = records[-1]
    return HistorySummary(
        last_verdict=str(last.get("verdict", "")),
        reverts_in_row=_trailing(records, lambda record: record.get("verdict") != REVERTED),
        reverts_recent=sum(record.get("verdict") == REVERTED for record in records[-pain_window:]),
        stagnation=_trailing(records, lambda record: _paid(record, reward)),
        kept_since_exam=_kept_since_exam(records),
        since_tidy=_since_tidy(records),
        last_energy=Energy(int(_spent(last, "model_calls")), _spent(last, "lane_seconds"), int(_spent(last, "tokens_out"))),
        energy_per_better=per_better,
        recent_kinds=kinds,
        wakes=wakes,
        reward=reward,
    )


# ---------------------------------------------------------------- vitals and urges

@dataclass(frozen=True)
class Vitals:
    health_ok: bool
    health_detail: str
    failing_checks: list[str]
    score_passing: int
    score_total: int
    size_bytes: dict[str, int]
    size_percent: dict[str, float]
    unread_seeds: list[str]
    unread_owner: int
    journal_empty: bool
    healed: bool
    history: HistorySummary
    ram: Ram = Ram()
    world_level: int | None = None
    world_pass_rate: float | None = None
    size_walk_cut: bool = False  # the last size walk of the body ran out of time (WalkBook.cut_note)
    loose_files: int = 0  # files at the body root outside its layout, and tmp_* files outside tmp/ (_is_loose)
    exam_pending: bool = False  # an exam is open or held: it is shown in the next wake whatever the urge
    time: str = field(default_factory=lambda: time.strftime("%Y-%m-%d %H:%M:%S"))

    def as_dict(self) -> dict[str, object]:
        return asdict(self) | {"ram_percent": self.ram.percent}

    def text(self) -> str:
        """The vitals as the organism reads them in its wake context."""
        history, per_better = self.history, self.history.energy_per_better
        world = "not active yet" if self.world_level is None else f"level {self.world_level}, pass rate {self.world_pass_rate}"
        sizes = ", ".join(f"{area} {self.size_bytes[area]} bytes ({self.size_percent[area]}%)" for area in AREAS)
        better = f"{per_better.model_calls} calls, {per_better.lane_seconds} lane-s" if per_better else "no BETTER wake yet"
        walk = (f"- size walk: {WALK_CUT_TEXT}",) if self.size_walk_cut else ()
        return "\n".join((
            f"- health: {'ok' if self.health_ok else 'FAILING'} ({self.health_detail[:300]})",
            f"- pain: {len(self.failing_checks)} failing checks, {history.reverts_recent} reverts in the last wakes",
            f"- score: {self.score_passing}/{self.score_total} checks pass",
            f"- world_level: {world}",
            f"- stagnation: {history.stagnation} wakes {STAGNATION_SINCE.get(history.reward, STAGNATION_SINCE[REWARD_WORLD])}",
            f"- energy: last wake {history.last_energy.model_calls} calls, {history.last_energy.lane_seconds} lane-s; per BETTER wake: {better}",
            f"- size: {sizes}",
            *walk,
            f"- clutter: {self.loose_files} loose files (files at the body root outside its layout, and tmp_* files "
            f"outside tmp/); loop signal {LOOSE_FILES}",
            f"- ram: core {self.ram.core_mb} MB ({self.ram.percent['core']}%), "
            f"peak of your processes last wake {self.ram.job_peak_mb} MB ({self.ram.percent['job']}%)",
            f"- unread_seeds: {len(self.unread_seeds)}",
        ))


@dataclass(frozen=True)
class Urge:
    name: str
    why: str


def _tidy_urge(vitals: Vitals, policy: UrgeSettings) -> Urge | None:
    """TIDY when urges.tidy_reflex is on, loose files reach tidy_at, tidy_gap counted wakes passed since the last TIDY
    and no exam is open, held or due (so the exam loop keeps its wakes)."""
    history = vitals.history
    if not policy.tidy_reflex or vitals.loose_files < policy.tidy_at or history.since_tidy < policy.tidy_gap:
        return None
    exam_due = vitals.world_level is not None and history.kept_since_exam >= policy.exam_every
    if exam_due or vitals.exam_pending:
        return None
    return Urge(TIDY, TIDY_WHY.format(loose=vitals.loose_files, tidy_at=policy.tidy_at))


def select_reflex(vitals: Vitals, policy: UrgeSettings) -> Urge | None:
    """The reflexes of DESIGN.md sections 6 and 6b, first match wins: BIRTH, HEAL-REPAIR (or PRUNE after
    repeated reverts), OWNER, PRUNE, TIDY. None means no reflex fires and the wake goes to a loop (core.loops)."""
    history = vitals.history
    if vitals.journal_empty:
        return Urge("BIRTH", "your journal is empty: you have just been born")
    if vitals.healed or history.last_verdict == REVERTED:
        if history.reverts_in_row >= policy.reverts_before_prune:
            return Urge("PRUNE", f"{history.reverts_in_row} reverts in a row: make one small, safe simplification")
        cause = "the core restored your last good body" if vitals.healed else "your last wake was reverted"
        return Urge("HEAL-REPAIR", f"{cause}: find the cause and fix it")
    if vitals.unread_owner:
        return Urge("OWNER", f"{vitals.unread_owner} unread owner message(s) in inbox/")
    full = [area for area, percent in vitals.size_percent.items() if percent >= policy.prune_at_percent]
    if full:
        return Urge("PRUNE", f"size at or above {policy.prune_at_percent}% of budget in: {', '.join(full)}")
    return _tidy_urge(vitals, policy)


def is_stagnant(vitals: Vitals, policy: UrgeSettings) -> bool:
    return vitals.history.stagnation >= policy.explore_after


def loop_signals(vitals: Vitals, policy: UrgeSettings, world_enabled: bool) -> dict[str, float]:
    """The named numbers a loop trigger may compare (DESIGN.md 6b: named vitals, numbers, comparisons)."""
    history = vitals.history
    return {
        "score_passing": vitals.score_passing, "score_total": vitals.score_total,
        "failing_checks": len(vitals.failing_checks), "stagnation": history.stagnation,
        "kept_since_exam": history.kept_since_exam, "exam_every": policy.exam_every,
        "reverts_recent": history.reverts_recent, "wakes": history.wakes,
        "unread_seeds": len(vitals.unread_seeds), "world_enabled": 1 if world_enabled else 0,
        "world_level": -1 if vitals.world_level is None else vitals.world_level,
        "size_percent_max": max(vitals.size_percent.values(), default=0.0),
        LOOSE_FILES: vitals.loose_files, "tidy_at": policy.tidy_at,
    }
