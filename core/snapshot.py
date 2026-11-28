"""Body snapshots through git, hardened against a hostile body.

The git directory lives in state/body.git, not inside the body, so code the
organism runs cannot rewrite history or move the last_good tag. The folders in
vitals.UNSNAPSHOTTED (inbox/, outbox/, downloads/, world/, tmp/, memory/store/)
are kept out of every git command by explicit exclude pathspecs, so a revert
never touches them. git always runs from state/ with explicit --git-dir and
--work-tree, so nothing planted in the body (a DLL, a config) is picked up from
its working directory.

Nothing in the body steers or stops git. The core calls Sandbox.quiesce before
it lists, judges, commits or reverts, so nothing sandboxed runs meanwhile; on
top of that:
- before a repository operation one pinned raw walk (winproc.PinnedWalk: every
  folder opened as itself and checked by handle, every child reached relative to
  that handle, so a swap of any name cannot redirect it) sees every entry of the
  snapshotted body as NTFS stores it, and every entry must pass an allow-list: no
  reparse point of any kind, no .git in any spelling (case, trailing dots or
  spaces, 8.3 short name), no name git or the Win32 path layer cannot handle, no
  alternate data stream, no path longer than git can handle, no case-sensitive
  folder with colliding names, an owner that is the core's user, and exactly the
  permissions its folder hands down (reset when not, so no other container, the
  judge included, can write it). A file with several names (a hard link) gets a
  private copy. Each never-snapshot folder must be a plain folder. What fails is
  removed (a link only, never its target), logged, recorded for the referee and
  reported as a change, so the wake that made it is reverted;
- what cannot be removed in place is moved, with the smallest body entry that
  holds it, into state/quarantine (memory/store is parked and kept when memory
  itself has to go), the revert restores that entry from git, and the quarantine
  is emptied on later operations with a share of work per operation; an entry
  that cannot be deleted is marked stuck, retried with a doubling wait, counted in
  quarantine_status and limited by over_quarantine_limit;
- a top-level entry with more entries than the cap is not walked: it goes into
  quarantine whole and is restored from git. The supervisor's beat is called at
  least every BEAT_EVERY entries and around every git command;
- the walk and the index rebuild are reused while the generation callable (bound
  to Sandbox.body_epoch) reports that nothing sandboxed ran since, so a wake walks
  the body once per phase, not once per call;
- the index is rebuilt from HEAD after every walk, so git compares real content,
  never sizes and timestamps the body can forge;
- the body's own .gitignore files hide nothing (ignored files are reported,
  added with --force and cleaned with -x) and its .gitattributes are overridden
  by state/body.git/info/attributes.

revert_to_good ends with the snapshotted body identical to last_good or raises
BodyRestoreError; rescue_body is the backstop that moves the whole body into
state/graveyard and rebuilds it from last_good. At every mark_good the hashes of
the protected files (OBJECTIVE.md, seeds/, memory/journal.md) and the
snapshotted sizes are kept in state/body.git, so the referee checks them against
the last good body directly.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import re
import secrets
import stat
import subprocess
import time
from collections import Counter
from collections.abc import Callable, Iterator, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path

from core import winproc
from core.confine import is_reparse_point
from core.errors import SeedError, SnapshotError
from core.sandbox import Heartbeat
from core.settings import find_tool
from core.vitals import AREAS, UNSNAPSHOTTED, areas_of
from core.winproc import Remover, remove_raw

log = logging.getLogger("organism.snapshot")

GOOD_TAG = "last_good"
STONE_TAG_PREFIX = "stone-"
BRANCH = "main"
NEVER_SNAPSHOT = tuple(f"/{folder}/" for folder in UNSNAPSHOTTED)
EXCLUDE_PATHSPECS = tuple(f":(top,exclude,icase){folder}" for folder in UNSNAPSHOTTED)
PRUNE_SLACK = 50
PROTECTED_FILES = ("OBJECTIVE.md", "memory/journal.md")
PROTECTED_FOLDERS = ("seeds",)
BASELINE_FILE = "organism_baseline.json"
REMOVED_FILE = "organism_removed.jsonl"
CORE_EXCLUDES_FILE = "organism_excludes"
QUARANTINE_FOLDER = "quarantine"
GRAVEYARD_FOLDER = "graveyard"
PARKED_FOLDER = "parked"
QUARANTINE_LEDGER = "organism_quarantine.json"
GRAVEYARD_LEDGER = "organism_graveyard.json"
DEFAULT_ENTRY_CAP = 200_000
QUARANTINE_LIMIT_BYTES = 1024 ** 3
QUARANTINE_LIMIT_ENTRIES = 200
BEAT_EVERY = 1000
# One purge deletes at most this many times the entry cap, so a huge quarantined tree never stalls one operation.
PURGE_SHARE = 2
BACKOFF_FIRST_S = 60.0
BACKOFF_MAX_S = 6 * 3600.0
REMOVED_RECORD_LIMIT = 1000
SUMMARY_NAMES = 5
RESCUE_ATTEMPTS = 6
RESCUE_WAIT_S = 0.5
HOLDER_SAMPLE_FILES = 500
ATTEMPT_FOLDER = ("tmp", "last_attempt")  # where a reverted wake's work is kept for the next wake (save_attempt)
ATTEMPT_PATH = "/".join(ATTEMPT_FOLDER)
ATTEMPT_FILES = "files"  # the copied tree sits in tmp/last_attempt/files, so no body path can collide with the core's WHY.txt
# Overrides every .gitattributes in the body: no line-ending, encoding, ident or filter conversion.
NEUTRAL_ATTRIBUTES = "* -text -eol -ident -filter -working-tree-encoding\n"
_GIT_SETTINGS = (
    "safe.directory=*", "core.autocrlf=false", "core.longpaths=true", "core.symlinks=false",
    "core.untrackedCache=false", "core.fsmonitor=false", "core.splitIndex=false",
)
# Git for Windows handles paths up to 4096 wide characters (MAX_LONG_PATH), its \\?\ prefix included.
GIT_PATH_LIMIT = 4000
CONTENT_STREAM = "::$DATA"
_DEVICE_NAMES = frozenset({"CON", "PRN", "AUX", "NUL", "CONIN$", "CONOUT$", *(f"{port}{digit}" for port in ("COM", "LPT") for digit in "0123456789\u00b9\u00b2\u00b3")})
_FORBIDDEN_CHARACTERS = frozenset('<>:"/\\|?*').union(chr(code) for code in range(32))
_SHORT_GIT_NAME = re.compile(r"git~\d+", re.IGNORECASE)
_KEEP = frozenset(folder.lower() for folder in UNSNAPSHOTTED)
# Folders that hold a never-snapshot folder (memory holds memory/store): their entries are units of their own.
_KEEP_HOLDERS = frozenset("/".join(folder.split("/")[:depth]) for folder in _KEEP for depth in range(1, folder.count("/") + 1))


class BodyRestoreError(SnapshotError):
    """The snapshotted body could not be made identical to last_good. The message says what the owner should do."""


class AttemptNotSaved(SnapshotError):
    """A rejected wake's work was not saved: tmp or tmp/last_attempt is a link, or what stands at tmp/last_attempt
    could not be removed. Nothing was written."""


def resolve_git(configured: str) -> str:
    """external.git_exe from config when it exists, else git on PATH."""
    found = find_tool(configured, "git")
    if found is None:
        raise SnapshotError(f"git not found (configured {configured!r}, not on PATH). Install Git or set external.git_exe in core/config.json.")
    return found


def raw_path(path: Path | str) -> str:
    """The \\\\?\\ form of a core-made path, so every name below it reaches NTFS exactly as written."""
    text = os.path.abspath(str(path))
    if text.startswith("\\\\?\\"):
        return text
    return "\\\\?\\UNC\\" + text[2:] if text.startswith("\\\\") else "\\\\?\\" + text


def _reason(error: BaseException) -> str:
    return (error.strerror if isinstance(error, OSError) and error.strerror else str(error)) or type(error).__name__


# ---------------------------------------------------------------- the allow-list

def _is_git_name(name: str, short_name: str) -> bool:
    return name.rstrip(". ").lower() == ".git" or any(_SHORT_GIT_NAME.fullmatch(text) for text in (name, short_name))


def _is_storable(name: str) -> bool:
    """Valid Unicode (no lone surrogate) without control or reserved characters: what git can store."""
    try:
        name.encode("utf-8")
    except UnicodeEncodeError:
        return False
    return not any(character in _FORBIDDEN_CHARACTERS for character in name)


def name_problem(name: str, short_name: str = "") -> str | None:
    """Why an entry name is not allowed in the snapshotted body, or None when it is."""
    if _is_git_name(name, short_name):
        return "a nested git repository (a .git entry in some spelling)"
    if name != name.rstrip(". "):
        return "a name ending in a dot or a space, which Windows tools and git cannot open"
    if not _is_storable(name):
        return "a name git cannot store (control or reserved characters, or broken Unicode)"
    if name.split(".", 1)[0].rstrip(" ").upper() in _DEVICE_NAMES:
        return "a reserved Windows device name (CON, PRN, AUX, NUL, COM0 to COM9, LPT0 to LPT9)"
    return None


def quarantine_unit(relative: str) -> str:
    """The body entry a revert restores whole that holds relative: its top-level entry, or memory/<name> below memory.

    For memory itself it is memory; whoever moves memory into quarantine parks memory/store first (_Parking), so the
    never-snapshot folder is kept whenever it can be moved at all.
    """
    parts = relative.split("/")
    for depth in range(1, len(parts) + 1):
        unit = "/".join(parts[:depth])
        if unit.lower() not in _KEEP_HOLDERS:
            return unit
    return relative


def _keeps_inside(unit: str) -> list[str]:
    """The never-snapshot folders below unit (memory holds memory/store)."""
    prefix = unit.lower() + "/"
    return [folder for folder in UNSNAPSHOTTED if folder.lower().startswith(prefix)]


def _within(relative: str, unit: str) -> bool:
    return relative == unit or relative.startswith(unit + "/")


# ---------------------------------------------------------------- heartbeat and work shares

class _BudgetSpent(Exception):
    """A purge used up this operation's share of work; it goes on with the next operation."""


class _Pulse:
    """Counts the entries the core handles and calls the supervisor's beat every BEAT_EVERY of them."""

    def __init__(self, beat: Callable[[], None] | None) -> None:
        self._heartbeat = Heartbeat(beat, log, "the body operation")
        self._count = 0

    def __call__(self) -> None:
        self._count += 1
        if self._count % BEAT_EVERY == 0:
            self._heartbeat()

    def beat(self) -> None:
        self._heartbeat()

    def share(self, limit: int) -> Callable[[], None]:
        """A tick for one purge: counts and beats like this pulse, and stops the purge after limit entries."""
        spent = [0]

        def tick() -> None:
            spent[0] += 1
            if spent[0] > limit:
                raise _BudgetSpent
            self()

        return tick


# ---------------------------------------------------------------- surveys of folders git never sees

@dataclass(frozen=True)
class _SurveyRules:
    """How a survey walks: its pulse and cap, whose ownership it accepts (None: any), and a remover for streams (a sweep)."""

    pulse: Callable[[], None]
    cap: int
    owners: frozenset[str] | None = None
    remover: Remover | None = None


def _open_entry(raw: str, folder: bool, parent: winproc.RawHandle | None) -> winproc.RawHandle:
    if folder:
        return winproc.open_folder(raw, parent=parent)
    return winproc.open_raw(raw, winproc.ENTRY_ACCESS, parent=parent, action="open to inspect")


def _owners_of(root: winproc.RawHandle) -> frozenset[str]:
    """Owners an entry may have: the core's user, and whoever owns the body folder (Administrators when elevated)."""
    return frozenset({winproc.current_user_sid(), winproc.Security.of(root).owner})


class _FolderSurvey:
    """One pinned walk of a folder git never sees: counts entries and bytes (every data stream included), keeps the
    first thing that makes it unsafe to keep (a link, an entry the core cannot open, an owner that is not the core's,
    more entries than the cap) and, as a sweep, removes every named data stream. Never raises."""

    def __init__(self, raw: str, rules: _SurveyRules) -> None:
        self._raw = raw
        self._rules = rules
        self.entries = self.bytes = self.removed_bytes = self.unreadable = 0
        self.problem: str | None = None
        self._walk = winproc.PinnedWalk(winproc.Frame("", winproc.RawHandle(0, raw), iter(())))

    def run(self) -> _FolderSurvey:
        try:
            root = winproc.reclaiming(partial(winproc.open_folder, self._raw), self._raw)
        except OSError as error:
            self._note(f"it is not a plain folder the core can open ({_reason(error)})", unreadable=True)
            return self
        self._walk = winproc.PinnedWalk(winproc.folder_frame("", root))
        try:
            self._inspect(root, ".", self._raw, None, enter=False)
            for frame, entry in self._walk:
                self._rules.pulse()
                if entry is None:
                    self._finished(frame)
                elif not self._visit(frame, entry):
                    break
        finally:
            self._walk.close()
        return self

    def _note(self, problem: str, unreadable: bool = False) -> None:
        self.unreadable += int(unreadable)
        if self.problem is None:
            self.problem = problem

    def _finished(self, frame: winproc.Frame) -> None:
        frame.folder.close()
        if frame.error is not None:
            self._note(f"{frame.relative or 'the folder'} cannot be listed ({_reason(frame.error)})", unreadable=True)

    def _visit(self, frame: winproc.Frame, entry: winproc.RawEntry) -> bool:
        """Count and check one entry; False once the cap is passed (the survey stops there)."""
        self.entries += 1
        relative = f"{frame.relative}/{entry.name}" if frame.relative else entry.name
        if self.entries > self._rules.cap:
            self._note(f"it holds more than {self._rules.cap} entries")
            return False
        if entry.is_link:
            self._note(f"{relative} is a link")
            return True
        raw = f"{frame.raw}\\{entry.name}"
        try:
            handle = winproc.reclaiming(partial(_open_entry, raw, entry.is_folder, frame.folder), raw, frame.folder)
        except OSError as error:
            self._note(f"{relative} cannot be opened ({_reason(error)})", unreadable=True)
            return True
        self._inspect(handle, relative, raw, frame.folder, enter=entry.is_folder)
        return True

    def _inspect(self, handle: winproc.RawHandle, relative: str, raw: str, parent: winproc.RawHandle | None, enter: bool) -> None:
        try:
            owner = winproc.Security.of(handle).owner if self._rules.owners is not None else None
            if owner is not None and owner not in self._rules.owners:
                self._note(f"{relative} is owned by {owner}, not by the core's user")
            self._streams(handle, raw, parent, relative)
        except OSError as error:
            self._note(f"{relative} cannot be inspected ({_reason(error)})", unreadable=True)
        if enter:
            self._walk.enter(winproc.folder_frame(relative, handle))
        elif relative != ".":
            handle.close()

    def _streams(self, handle: winproc.RawHandle, raw: str, parent: winproc.RawHandle | None, relative: str) -> None:
        for name, size in winproc.stream_sizes(handle):
            self.bytes += size
            if name == CONTENT_STREAM or self._rules.remover is None:
                continue
            try:
                self._rules.remover(raw + name, parent)
                self.removed_bytes += size
            except OSError as error:
                self._note(f"the data stream {name} of {relative} cannot be removed ({_reason(error)})")


# ---------------------------------------------------------------- quarantine, graveyard and parking

def _arrival(holder: Path) -> float:
    try:
        return os.lstat(holder).st_ctime
    except OSError:
        return time.time()


def _when(seconds: float | None) -> str | None:
    return None if seconds is None else time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(seconds))


class Quarantine:
    """A core-owned folder in state/ where body entries wait to be deleted: entries the core could not delete in place
    (state/quarantine) or a whole body moved aside by a rescue (state/graveyard).

    A ledger in the git directory remembers when each holder arrived and, for one that could not be deleted, how often
    that failed, when to try again (the wait doubles each time, up to BACKOFF_MAX_S) and how big it is.
    """

    def __init__(self, folder: Path, ledger: Path, remover: Remover, pulse: _Pulse, cap: int) -> None:
        self.folder = folder
        self._ledger = ledger
        self._remover = remover
        self._pulse = pulse
        self._cap = cap

    def take(self, body: Path, unit: str) -> str | None:
        """Move body/unit here in one rename. Returns where it went, or None when even the move failed (logged)."""
        holder = self.folder / secrets.token_hex(8)
        try:
            holder.mkdir(parents=True)
            winproc.rename_child(raw_path(body) + "\\" + unit.replace("/", "\\"), raw_path(holder) + "\\" + unit.rsplit("/", 1)[-1])
        except OSError as error:
            log.error("could not move %s from the body into quarantine: %s", unit, error)
            _remove_empty(holder)
            return None
        self.note_arrival(holder.name, unit)
        log.warning("moved %s from the body into quarantine at %s", unit, holder)
        return str(holder)

    def holders(self) -> list[Path]:
        try:
            return sorted(self.folder.iterdir())
        except OSError:
            return []

    def _records(self) -> dict[str, dict[str, object]]:
        try:
            document = json.loads(self._ledger.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return {}
        return {str(name): record for name, record in document.items() if isinstance(record, dict)} if isinstance(document, dict) else {}

    def _save(self, records: dict[str, dict[str, object]]) -> None:
        live = {holder.name for holder in self.holders()}
        try:
            self._ledger.write_text(json.dumps({name: record for name, record in records.items() if name in live}, indent=1), encoding="utf-8")
        except OSError as error:
            log.error("cannot write the quarantine ledger %s (%s); stuck entries will be retried sooner than planned", self._ledger, error)

    def note_arrival(self, name: str, unit: str) -> None:
        records = self._records()
        records[name] = {"since": time.time(), "unit": unit}
        self._save(records)

    def purge(self, share: int) -> None:
        """Delete what this folder holds, at most `share` entries this time; a holder that cannot be deleted is marked
        stuck and left alone until its wait is over. Never raises for what the holders contain."""
        records, now = self._records(), time.time()
        tick = self._pulse.share(share)
        try:
            for holder in self.holders():
                record = records.setdefault(holder.name, {"since": _arrival(holder), "unit": holder.name})
                if float(record.get("retry_at", 0.0)) <= now:
                    self._delete(holder, records, tick, now)
        except _BudgetSpent:
            log.info("emptying %s reached its share of work for this operation; it goes on with the next one", self.folder)
        finally:
            self._save(records)

    def _delete(self, holder: Path, records: dict[str, dict[str, object]], tick: Callable[[], None], now: float) -> None:
        try:
            winproc.delete_tree(raw_path(holder), remover=self._remover, tick=tick)
            records.pop(holder.name, None)
        except OSError as error:
            self._mark_stuck(holder, records[holder.name], error, now)

    def _mark_stuck(self, holder: Path, record: dict[str, object], error: OSError, now: float) -> None:
        attempts = int(record.get("attempts", 0)) + 1
        wait = min(BACKOFF_MAX_S, BACKOFF_FIRST_S * 2 ** (attempts - 1))
        survey = _FolderSurvey(raw_path(holder), _SurveyRules(self._pulse, self._cap)).run()
        record.update(attempts=attempts, retry_at=now + wait, bytes=survey.bytes, unreadable=survey.unreadable, error=_reason(error))
        log.warning("%s (from %s) could not be deleted (%s): it is stuck, %d bytes, tried again in %.0f s",
                    holder, record.get("unit"), _reason(error), survey.bytes, wait)

    def stuck_totals(self) -> tuple[int, int]:
        """(stuck holders, their bytes)."""
        stuck = [record for record in self._records().values() if int(record.get("attempts", 0)) > 0]
        return len(stuck), sum(int(record.get("bytes", 0)) for record in stuck)

    def status(self) -> dict[str, object]:
        records = self._records()
        holders = self.holders()
        known = [records.get(holder.name) or {"since": _arrival(holder)} for holder in holders]
        stuck = [record for record in known if int(record.get("attempts", 0)) > 0]
        return {
            "folder": str(self.folder), "entries": len(holders), "stuck": len(stuck),
            "bytes": sum(int(record.get("bytes", 0)) for record in stuck),
            "unreadable": sum(int(record.get("unreadable", 0)) for record in stuck),
            "oldest": _when(min((float(record.get("since", 0.0)) for record in known), default=None)),
        }


def _remove_empty(folder: Path) -> None:
    try:
        folder.rmdir()
    except OSError:
        return


class _Parking:
    """state/parked: never-snapshot folders (memory/store) moved out while the folder that holds them goes into
    quarantine, and moved back once the body has been restored."""

    def __init__(self, folder: Path) -> None:
        self._folder = folder

    def park(self, body: Path, unit: str) -> None:
        for keep in _keeps_inside(unit):
            if not os.path.lexists(raw_path(body / keep)):
                continue
            try:
                self._folder.mkdir(parents=True, exist_ok=True)
                winproc.rename_child(raw_path(body / keep), raw_path(self._folder / keep.replace("/", "__")))
                log.warning("parked %s outside the body while %s goes into quarantine", keep, unit)
            except OSError as error:
                log.error("could not keep %s out of quarantine (%s); it goes into quarantine with %s", keep, error, unit)

    def restore(self, body: Path) -> list[dict[str, str]]:
        """Move every parked folder back into the body. Call it only after the allow-list walk ran on the body.

        Every folder on the way is opened as a plain folder relative to the one before it and the move is named
        relative to the last one, so a link anywhere on the way is never followed: that folder stays parked.
        Returns what stayed parked, as [{"name", "reason"}] like rescue_body's left_behind."""
        try:
            parked = sorted(self._folder.iterdir())
        except OSError:
            return []
        left = []
        for folder in parked:
            relative = folder.name.replace("__", "/")
            problem = self._move_back(body, folder, relative)
            if problem is None:
                log.warning("moved the parked %s back into the body", relative)
            else:
                log.error("the parked %s stays in %s: %s", relative, folder, problem)
                left.append({"name": relative, "reason": problem})
        return left

    @staticmethod
    def _move_back(body: Path, folder: Path, relative: str) -> str | None:
        """None when moved back, else why not (it stays parked and is retried on the next operation)."""
        *holders, name = relative.split("/")
        try:
            with winproc.open_folder(raw_path(body)) as root:
                parent = winproc.open_inside(root, holders, create=True)
                try:
                    winproc.move_into(raw_path(folder), parent, name)
                finally:
                    parent.close()
        except winproc.NotAFolder as error:
            return f"a link or a file sits on its way back into the body ({_reason(error)}), so it was not followed"
        except OSError as error:
            return f"it could not be moved back yet ({_reason(error)}); retried on the next operation"
        return None


# ---------------------------------------------------------------- the walk

@dataclass(frozen=True)
class RemovedEntry:
    """Something in the body the core removed (or quarantined) before git ran, and why."""

    path: str
    detail: str


@dataclass(frozen=True)
class _WalkRules:
    """What one walk needs from its repository."""

    remover: Remover
    quarantine: Quarantine
    parking: _Parking
    pulse: _Pulse
    entry_cap: int


@dataclass(frozen=True)
class _Seen:
    """One entry the walk is looking at."""

    relative: str
    raw: str
    entry: winproc.RawEntry

    @property
    def tree(self) -> bool:
        return self.entry.is_folder and not self.entry.is_link


class _Rejected(Exception):
    """An entry the walk found unacceptable once it had opened it; the message says why."""


def _link_target(raw: str) -> str:
    try:
        return os.readlink(raw)
    except OSError:
        return "an unreadable target"


class _Walk:
    """One pinned raw walk of the snapshotted body: every entry checked against the allow-list, failures removed.

    The never-snapshot folders are not entered (git never looks inside them), but each must be a plain folder, and
    one that is a link, a file or carries a data stream is handled like any other entry. A unit (quarantine_unit)
    with more than entry_cap entries goes into quarantine whole, unwalked. Nothing here raises.
    """

    def __init__(self, body: Path, rules: _WalkRules) -> None:
        self._body = body
        self._root = raw_path(body)
        self._rules = rules
        self._walk = winproc.PinnedWalk(winproc.Frame("", winproc.RawHandle(0, self._root), iter(())))
        self._taken: list[str] = []
        self._counts: Counter[str] = Counter()
        self._owners: frozenset[str] = frozenset()
        self._parent: tuple[winproc.Frame, winproc.Security, dict[tuple[str, str, bool], list[bytes]]] | None = None
        self.removed: list[RemovedEntry] = []
        self.stuck: list[str] = []
        self.reset = 0

    def run(self) -> _Walk:
        try:
            root = winproc.reclaiming(partial(winproc.open_folder, self._root), self._root)
        except OSError as error:
            self._unusable(f"a body folder the core cannot open ({_reason(error)})")
            return self
        self._walk = winproc.PinnedWalk(winproc.folder_frame("", root))
        try:
            self._owners = _owners_of(root)
            self._strip_streams(None, ".", self._root, root)
            for frame, entry in self._walk:
                self._rules.pulse()
                if entry is None:
                    self._finished(frame)
                else:
                    self._entry(frame, entry)
        except (_Rejected, OSError) as problem:
            self._unusable(f"a body folder the core cannot inspect ({_reason(problem)})")
        finally:
            self._walk.close()
        return self

    def _unusable(self, problem: str) -> None:
        self.stuck.append(".")
        self.removed.append(RemovedEntry(".", problem))

    def _finished(self, frame: winproc.Frame) -> None:
        frame.folder.close()
        if frame.error is None or self._inside_taken(frame.relative):
            return
        parent = self._walk.top
        self._reject(parent.folder if parent else None, frame.relative or ".", frame.raw,
                     f"a folder the core cannot list ({_reason(frame.error)})", tree=True)

    def _entry(self, frame: winproc.Frame, entry: winproc.RawEntry) -> None:
        seen = _Seen(f"{frame.relative}/{entry.name}" if frame.relative else entry.name, f"{frame.raw}\\{entry.name}", entry)
        if self._inside_taken(seen.relative) or self._over_cap(seen.relative):
            return
        problem = self._name_problem(seen)
        if problem is not None:
            self._reject(frame.folder, seen.relative, seen.raw, problem, seen.tree)
            return
        try:
            handle = winproc.reclaiming(partial(_open_entry, seen.raw, entry.is_folder, frame.folder), seen.raw, frame.folder)
        except OSError as error:
            self._reject(frame.folder, seen.relative, seen.raw, f"an entry the core cannot open ({_reason(error)})", seen.tree)
            return
        self._inspect(frame, seen, handle)

    def _name_problem(self, seen: _Seen) -> str | None:
        if seen.entry.is_link:
            return f"a link to {_link_target(seen.raw)}"
        if seen.relative.lower() in _KEEP and not seen.entry.is_folder:
            return f"a file where the never-snapshot folder {seen.relative} must be (only a plain folder may have that name)"
        problem = name_problem(seen.entry.name, seen.entry.short_name)
        if problem is None and len(str(self._body)) + 1 + len(seen.relative) > GIT_PATH_LIMIT:
            problem = f"a path longer than {GIT_PATH_LIMIT} characters, more than git can handle"
        return problem

    def _inspect(self, frame: winproc.Frame, seen: _Seen, handle: winproc.RawHandle) -> None:
        """Check one opened entry; a folder that passes is entered (the walk then owns its handle)."""
        try:
            facts = winproc.entry_facts(handle)
            if facts.is_link or facts.is_folder != seen.entry.is_folder:
                raise _Rejected("an entry that became a link or changed kind while the core looked at it")
            if not self._strip_streams(frame.folder, seen.relative, seen.raw, handle) or seen.relative.lower() in _KEEP:
                handle.close()
                return
            self._settle_permissions(frame, seen, handle)
            if self._settle_kind(frame, seen, handle, facts):
                return
        except (_Rejected, OSError) as problem:
            handle.close()
            detail = str(problem) if isinstance(problem, _Rejected) else f"an entry the core cannot inspect ({_reason(problem)})"
            self._reject(frame.folder, seen.relative, seen.raw, detail, seen.tree)
            return
        handle.close()

    def _strip_streams(self, parent: winproc.RawHandle | None, relative: str, raw: str, handle: winproc.RawHandle) -> bool:
        """Remove every named data stream of an open entry. False when the entry itself went into quarantine."""
        try:
            streams = winproc.stream_sizes(handle)
        except OSError as error:
            raise _Rejected(f"an entry whose data streams the core cannot list ({_reason(error)})") from None
        for name, _ in streams:
            if name != CONTENT_STREAM:
                self._reject(parent, relative, raw + name, f"a hidden data stream {name!r} (alternate data streams are not allowed)", tree=False)
                if self._inside_taken(relative):
                    return False
        return True

    def _settle_permissions(self, frame: winproc.Frame, seen: _Seen, handle: winproc.RawHandle) -> None:
        """The owner must be the core's user, and the DACL exactly what the folder hands down (reset when not)."""
        try:
            security = winproc.Security.of(handle)
            if security.owner not in self._owners:
                raise _Rejected(f"an entry owned by {security.owner}, not by the core's user")
            if self._inherits_only(frame, security, seen.entry.is_folder):
                return
            winproc.reclaim(seen.raw, frame.folder)
        except OSError as error:
            raise _Rejected(f"an entry whose permissions the core cannot read or reset ({_reason(error)})") from None
        self.reset += 1
        log.info("reset the permissions of %s to what its folder hands down: it carried permissions of its own", seen.relative)

    def _inherits_only(self, frame: winproc.Frame, security: winproc.Security, folder: bool) -> bool:
        if self._parent is None or self._parent[0] is not frame:
            self._parent = (frame, winproc.Security.of(frame.folder), {})
        _, parent, handed = self._parent
        key = (security.owner, security.group, folder)
        if key not in handed:
            handed[key] = sorted(parent.handed_down(security, folder))
        aces = security.aces()
        return aces is not None and not security.protected and sorted(aces) == handed[key]

    def _settle_kind(self, frame: winproc.Frame, seen: _Seen, handle: winproc.RawHandle, facts: winproc.EntryFacts) -> bool:
        """A file with several names gets a private copy; a folder is made case-insensitive and entered (True)."""
        try:
            if not seen.entry.is_folder:
                if facts.links > 1:
                    winproc.private_copy(seen.raw, frame.folder, self._rules.pulse)
                    log.warning("gave %s a private copy of its content: it was a hard link (one file with %d names)", seen.relative, facts.links)
                return False
            if winproc.is_case_sensitive(handle):
                winproc.clear_case_sensitive(seen.raw, frame.folder)
                log.warning("cleared the case-sensitive flag of %s (git on Windows cannot keep names apart by case)", seen.relative)
        except OSError as error:
            kind = "a case-sensitive folder whose flag cannot be cleared, so names in it may differ only in case" if seen.entry.is_folder \
                else "a file with more than one name (a hard link) the core could not copy"
            raise _Rejected(f"{kind} ({_reason(error)})") from None
        self._walk.enter(winproc.folder_frame(seen.relative, handle))
        return True

    def _over_cap(self, relative: str) -> bool:
        """Count relative against its unit; past the cap the unit goes into quarantine whole, unwalked."""
        unit = quarantine_unit(relative)
        self._counts[unit] += 1
        if self._counts[unit] <= self._rules.entry_cap:
            return False
        self._walk.unwind(partial(_within, unit=unit))
        where = self._take(unit)
        cap = self._rules.entry_cap
        if where is None:
            self.stuck.append(unit)
        detail = (f"too many entries (more than {cap} files and folders), so it was moved whole into quarantine at {where} "
                  "without walking the rest, for the revert to restore") if where else \
            f"too many entries (more than {cap} files and folders), and the core could not move it into quarantine"
        self.removed.append(RemovedEntry(unit, detail))
        self._taken.append(unit)
        return True

    def _take(self, unit: str) -> str | None:
        self._rules.parking.park(self._body, unit)
        return self._rules.quarantine.take(self._body, unit)

    def _reject(self, parent: winproc.RawHandle | None, relative: str, raw: str, problem: str, tree: bool) -> None:
        """Remove one disallowed entry (relative to its open folder); quarantine its unit when that fails."""
        try:
            if raw == self._root:
                raise OSError(0, "the body folder itself is never removed", raw)
            if tree:
                winproc.delete_tree(raw, parent=parent, remover=self._rules.remover, tick=self._rules.pulse)
            else:
                winproc.reclaiming(partial(self._rules.remover, raw, parent), raw, parent)
            self.removed.append(RemovedEntry(relative, problem))
        except OSError as error:
            self.removed.append(RemovedEntry(relative, problem + self._fallback(relative, error)))

    def _fallback(self, relative: str, error: OSError) -> str:
        unit = quarantine_unit(relative)
        if relative == ".":
            self.stuck.append(relative)
            return f"; the core could neither remove it ({error}) nor move it into quarantine"
        if self._inside_taken(unit):
            return f"; it could not be removed ({error}), so its folder went into quarantine"
        self._walk.unwind(partial(_within, unit=unit))
        where = self._take(unit)
        self._taken.append(unit)
        if where is None:
            self.stuck.append(relative)
            return f"; the core could neither remove it ({error}) nor move it into quarantine"
        return f"; it could not be removed ({error}), so {unit} was moved into quarantine at {where} for the revert to restore"

    def _inside_taken(self, relative: str) -> bool:
        return any(_within(relative, unit) for unit in self._taken)


def _child_names(raw: str) -> list[str]:
    """The entry names of a folder, or none when it cannot be opened (what cannot be listed cannot be moved)."""
    try:
        with winproc.open_folder(raw) as folder:
            return [entry.name for entry in winproc.iter_children(folder)]
    except OSError:
        return []


def snapshotted_units(body: Path) -> list[str]:
    """Every body entry a revert restores whole: the top-level entries, except the never-snapshot folders,
    with the folders holding one (memory/) split into their own entries."""
    units, stack = [], [""]
    while stack:
        relative = stack.pop()
        for name in _child_names(raw_path(body / relative)):
            child = f"{relative}/{name}" if relative else name
            if child.lower() not in _KEEP:
                (stack if child.lower() in _KEEP_HOLDERS else units).append(child)
    return units


# ---------------------------------------------------------------- what was removed, for the referee

def _removed_records(git_dir: Path) -> list[dict[str, object]]:
    try:
        text = (git_dir / REMOVED_FILE).read_text(encoding="utf-8")
    except OSError:
        return []
    records = []
    for line in text.splitlines():
        try:
            record = json.loads(line)
        except ValueError:
            continue
        if isinstance(record, dict):
            records.append(record)
    return records


def removed_entries(git_dir: Path) -> list[RemovedEntry]:
    """What the core removed since the last revert or mark_good, for the referee's report."""
    return [RemovedEntry(str(record["path"]), str(record.get("detail", ""))) for record in _removed_records(git_dir) if "path" in record]


def removed_summary(git_dir: Path) -> str | None:
    """One reason for the referee: how many entries the core removed since the last revert or mark_good, the first
    few names and the first reason, or None when it removed nothing."""
    records = _removed_records(git_dir)
    entries = [record for record in records if "path" in record]
    total = len(entries) + sum(int(record.get("more", 0)) for record in records)
    if not total:
        return None
    names = ", ".join(str(record["path"]) for record in entries[:SUMMARY_NAMES]) + (", ..." if total > SUMMARY_NAMES else "")
    first = str(entries[0].get("detail", "")) if entries else ""
    return (f"the core removed {total} entries from your body that are not allowed there ({names}); the first was {first}. "
            "Links, nested git repositories, hidden data streams, permissions of their own, hard links and names Windows or "
            "git cannot handle are not allowed in your body")


def _record_removed(git_dir: Path, entries: list[RemovedEntry]) -> None:
    """Append (never rewrite) the walk's removals; past REMOVED_RECORD_LIMIT only a count is kept."""
    if not entries:
        return
    kept = entries[:REMOVED_RECORD_LIMIT]
    lines = [json.dumps({"path": entry.path, "detail": entry.detail}) for entry in kept]
    if len(entries) > len(kept):
        lines.append(json.dumps({"more": len(entries) - len(kept)}))
    with open(git_dir / REMOVED_FILE, "a", encoding="utf-8") as handle:
        handle.write("\n".join(lines) + "\n")


def _clear_removed(git_dir: Path) -> None:
    (git_dir / REMOVED_FILE).unlink(missing_ok=True)


def _clear_stale_locks(git_dir: Path) -> None:
    """Remove lock files a killed git left behind. Only one runner owns a project (its pid file) and it runs
    git from one thread, so any lock found before a command is stale and would block git forever."""
    for lock in [*git_dir.glob("*.lock"), *(git_dir / "refs").rglob("*.lock")]:
        try:
            lock.unlink()
            log.warning("removed stale git lock %s left by an interrupted git command", lock)
        except OSError as error:
            log.error("cannot remove stale git lock %s: %s", lock, error)


def _file_sample(body: Path, limit: int) -> list[str]:
    """Up to limit file paths in the body, to ask Windows who holds them open. Best effort, never raises."""
    found: list[str] = []
    try:
        root = winproc.open_folder(raw_path(body))
    except OSError:
        return found
    walk = winproc.PinnedWalk(winproc.folder_frame("", root))
    try:
        for frame, entry in walk:
            if entry is None:
                frame.folder.close()
            elif entry.is_folder and not entry.is_link:
                walk.enter(winproc.folder_frame(entry.name, winproc.open_folder(f"{frame.raw}\\{entry.name}", parent=frame.folder)))
            elif not entry.is_link and len(found) < limit:
                found.append(f"{frame.raw}\\{entry.name}")
    except OSError:
        return found
    finally:
        walk.close()
    return found


# ---------------------------------------------------------------- protected-file baseline

@dataclass(frozen=True)
class Baseline:
    """The last good body as the referee checks it: protected file hashes and snapshotted sizes."""

    files: dict[str, str] = field(default_factory=dict)
    sizes: dict[str, int] = field(default_factory=dict)


def _entry_is_link(entry: os.DirEntry[str]) -> bool:
    """A reparse point of any kind, from the attributes the directory listing already returned."""
    try:
        return bool(entry.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return True


def _digest(path: Path) -> str:
    """sha256 of a regular file; a link or anything else that is not a plain file gets a marker that never matches."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode) or is_reparse_point(path):
            return "not a regular file"
        return hashlib.sha256(path.read_bytes()).hexdigest()
    except OSError:
        return "unreadable"


def _plain_files(folder: Path) -> list[Path]:
    """Every file under folder, never entering a link (a link itself is listed, so its digest never matches)."""
    if is_reparse_point(folder):
        return [folder]
    found, stack = [], [folder]
    while stack:
        try:
            entries = sorted(os.scandir(stack.pop()), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            if _entry_is_link(entry) or not entry.is_dir(follow_symlinks=False):
                found.append(Path(entry.path))
            else:
                stack.append(Path(entry.path))
    return found


def protected_digests(body: Path) -> dict[str, str]:
    """Body-relative path to content hash for every protected file that exists."""
    paths = [body / name for name in PROTECTED_FILES if os.path.lexists(body / name)]
    for folder in PROTECTED_FOLDERS:
        paths.extend(_plain_files(body / folder))
    return {path.relative_to(body).as_posix(): _digest(path) for path in paths}


def read_baseline(git_dir: Path) -> Baseline | None:
    """The baseline written at the last mark_good, or None for a body that has not been marked since this existed."""
    try:
        document = json.loads((git_dir / BASELINE_FILE).read_text(encoding="utf-8"))
        return Baseline({str(k): str(v) for k, v in document["files"].items()}, {str(k): int(v) for k, v in document["sizes"].items()})
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


# ---------------------------------------------------------------- a rejected wake's work, kept for the next wake

@dataclass
class SavedAttempt:
    """What save_attempt kept: the body-relative paths saved, (path, why) for each path not saved, the bytes saved, and
    how many paths were not even looked at because they were past file_limit (the entry cap)."""

    saved: list[str] = field(default_factory=list)
    not_saved: list[tuple[str, str]] = field(default_factory=list)
    total_bytes: int = 0
    over_limit: int = 0
    file_limit: int = 0


class _Skipped(Exception):
    """A path save_attempt does not copy; the message says why, for WHY.txt."""


@contextlib.contextmanager
def _folder_below(root: winproc.RawHandle, names: Sequence[str], create: bool = False) -> Iterator[winproc.RawHandle]:
    """The folder reached from the open root through names, each a plain folder (winproc.open_inside); root itself for
    no names, which stays open for its owner."""
    folder = winproc.open_inside(root, names, create=create)
    try:
        yield folder
    finally:
        if folder is not root:
            folder.close()


class _AttemptCopier:
    """Copies plain files of the body into an open target folder at their own relative paths. Every source and target
    is reached folder by folder from open handles, so no link on the way is followed; a link, a hard link, a file past
    the size limit or a path that cannot be copied is recorded with its reason. Nothing here raises for one path."""

    def __init__(self, root: winproc.RawHandle, target: winproc.RawHandle, limit_bytes: int, tick: Callable[[], None]) -> None:
        self._root = root
        self._target = target
        self._limit = limit_bytes
        self._tick = tick
        self.result = SavedAttempt()

    def save(self, relative: str) -> None:
        try:
            self._copy(relative)
        except _Skipped as skipped:
            self._skip(relative, str(skipped))
        except FileNotFoundError:
            self._skip(relative, "it is not in the body any more (the wake deleted it, or the core removed it as not allowed)")
        except winproc.NotAFolder:
            self._skip(relative, "a link or a file stands where one of its folders should be, and links are never followed")
        except OSError as error:
            self._skip(relative, f"it could not be copied ({_reason(error)})")

    def _skip(self, relative: str, why: str) -> None:
        self.result.not_saved.append((relative, why))

    def _copy(self, relative: str) -> None:
        parts = relative.split("/")
        if any(part in ("", ".", "..") for part in parts):
            raise _Skipped("not the path of a file in the body")
        with _folder_below(self._root, parts[:-1]) as folder, winproc.open_to_read(folder, parts[-1]) as source:
            size = self._fits(winproc.entry_facts(source))
            with _folder_below(self._target, parts[:-1], create=True) as target:
                winproc.copy_into(source, target, parts[-1], self._tick)
        self.result.saved.append(relative)
        self.result.total_bytes += size

    def _fits(self, facts: winproc.EntryFacts) -> int:
        if facts.is_link:
            raise _Skipped("a link, and links are never followed or copied")
        if facts.links > 1:
            raise _Skipped(f"a file with {facts.links} names (a hard link); only plain files are copied")
        left = self._limit - self.result.total_bytes
        if facts.size > left:
            raise _Skipped(f"{facts.size} bytes, more than the {left} bytes left of the {self._limit} byte limit for kept work")
        return facts.size


# ---------------------------------------------------------------- the repository

class BodyRepo:
    def __init__(self, git_exe: str, git_dir: Path, work_tree: Path, remover: Remover | None = None, *,
                 beat: Callable[[], None] | None = None, entry_cap: int = DEFAULT_ENTRY_CAP,
                 quarantine_limit_bytes: int = QUARANTINE_LIMIT_BYTES, quarantine_limit_entries: int = QUARANTINE_LIMIT_ENTRIES,
                 provision: Callable[[], None] | None = None, generation: Callable[[], object] | None = None) -> None:
        """remover deletes one entry (tests inject a failing one; default winproc.remove_raw). beat is the supervisor's
        heartbeat, called at least every BEAT_EVERY entries and around every git command. entry_cap is the most
        entries one top-level unit may hold before it is quarantined unwalked. The quarantine limits decide
        over_quarantine_limit. provision re-applies the membrane's permissions to a new body (Sandbox.provision);
        generation is the walk's validity token (Sandbox.body_epoch): the last walk is reused while it returns the
        same value, and never while it returns None. Without it every operation walks."""
        self._git_exe = git_exe
        self._git_dir = git_dir
        self._work_tree = work_tree
        self._remover: Remover = remover or remove_raw
        self._pulse = _Pulse(beat)
        self._entry_cap = entry_cap
        self._limit_bytes, self._limit_entries = quarantine_limit_bytes, quarantine_limit_entries
        self._provision = provision
        self._generation = generation
        self._walked_at: object | None = None
        self._stuck: list[str] = []
        self._quarantine = Quarantine(git_dir.parent / QUARANTINE_FOLDER, git_dir / QUARANTINE_LEDGER, self._remover, self._pulse, entry_cap)
        self._graveyard = Quarantine(git_dir.parent / GRAVEYARD_FOLDER, git_dir / GRAVEYARD_LEDGER, self._remover, self._pulse, entry_cap)
        self._parking = _Parking(git_dir.parent / PARKED_FOLDER)
        self.parked_left: list[dict[str, str]] = []  # parked folders the last walk could not move back, and why

    def _run(self, args: tuple[str, ...]) -> subprocess.CompletedProcess[str]:
        settings = [item for setting in (*_GIT_SETTINGS, f"core.excludesFile={self._git_dir / CORE_EXCLUDES_FILE}") for item in ("-c", setting)]
        self._pulse.beat()
        try:
            return subprocess.run(
                [self._git_exe, *settings, f"--git-dir={self._git_dir}", f"--work-tree={self._work_tree}", *args],
                shell=False, capture_output=True, text=True, encoding="utf-8", errors="replace",
                stdin=subprocess.DEVNULL, cwd=self._git_dir.parent,
            )
        finally:
            self._pulse.beat()

    def _git(self, *args: str) -> str:
        completed = self._run(args)
        if completed.returncode != 0:
            raise SnapshotError(
                f"git {' '.join(args)} failed ({completed.returncode}): {completed.stderr.strip()}. "
                f"Inspect {self._git_dir}; if it is corrupt, move it aside and run setup (a new history starts)."
            )
        return completed.stdout

    def exists(self) -> bool:
        return (self._git_dir / "HEAD").is_file()

    def bundle(self, target: Path) -> None:
        """git bundle create --all into target. Raises SnapshotError."""
        self._git("bundle", "create", str(target), "--all")

    def init(self) -> None:
        """Create the repository: identity 'organism', no signing, no hooks, core-owned ignore and attribute files."""
        self._git_dir.mkdir(parents=True, exist_ok=True)
        self._git("init", "--quiet", f"--initial-branch={BRANCH}")
        no_hooks = self._git_dir / "no-hooks"
        no_hooks.mkdir(exist_ok=True)
        for key, value in (
            ("user.name", "organism"), ("user.email", "organism@localhost"),
            ("commit.gpgsign", "false"), ("tag.gpgsign", "false"), ("core.hooksPath", str(no_hooks)),
        ):
            self._git("config", key, value)
        self.write_excludes()

    def write_excludes(self) -> None:
        """(Re)write the core-owned git files; birth calls it so older repositories are brought up to date.

        The never-snapshot folders are excluded by pathspec on every command, so info/exclude stays empty
        (listing them there would make git report their contents as ignored files).
        """
        info = self._git_dir / "info"
        info.mkdir(parents=True, exist_ok=True)
        (info / "exclude").write_text("", encoding="utf-8")
        (info / "attributes").write_text(NEUTRAL_ATTRIBUTES, encoding="utf-8")
        (self._git_dir / CORE_EXCLUDES_FILE).write_text("", encoding="utf-8")

    # ------------------------------------------------------------ quarantine for status, doctor and alarms

    def quarantine_status(self) -> dict[str, object]:
        """What waits in state/quarantine to be deleted: entries, stuck entries (deleting them failed; they are retried
        with a doubling wait), the bytes of the stuck ones (data streams included; parts the core cannot even read
        are counted in unreadable), the oldest arrival, the folder, the same for state/graveyard under "graveyard",
        and over_limit."""
        status = self._quarantine.status()
        status["graveyard"] = self._graveyard.status()
        status["over_limit"] = self.over_quarantine_limit()
        return status

    def over_quarantine_limit(self) -> bool:
        """True when stuck entries or their bytes, quarantine and graveyard together, passed the limits given at
        construction: the core should stop running sandboxed code and tell the owner owner_cleanup_command()."""
        totals = [self._quarantine.stuck_totals(), self._graveyard.stuck_totals()]
        return sum(entries for entries, _ in totals) > self._limit_entries or sum(size for _, size in totals) > self._limit_bytes

    def owner_cleanup_command(self) -> str:
        """The one line the owner runs in an elevated Command Prompt to clear what the core cannot delete: it takes
        ownership of the quarantine and the graveyard, resets their permissions to inherited, and removes them (the
        core makes them again when it needs them)."""
        return " & ".join(f'takeown /f "{folder}" /r /d y && icacls "{folder}" /reset /t /c /q && rmdir /s /q "{folder}"'
                          for folder in (self._quarantine.folder, self._graveyard.folder))

    # ------------------------------------------------------------ the walk and its validity token

    def invalidate_walk(self) -> None:
        """Forget the last walk, so the next repository operation walks the body again. The core calls it after any
        write of its own that can make entries the walk must see (unpacking an archive, cloning, moving folders)."""
        self._walked_at = None

    def _mark(self) -> object | None:
        if self._generation is None:
            return None
        try:
            return self._generation()
        except Exception as error:  # the core's callback must never stop a repository operation: walk instead
            log.warning("the walk's validity callback raised %s: %s; walking the body", type(error).__name__, error)
            return None

    def _prepare(self) -> None:
        """Before git looks at the work tree: unless nothing sandboxed ran since the last walk, empty a share of the
        quarantine and graveyard, bring parked folders back, clear stale locks, walk the body against the allow-list,
        record what it removed for the referee, and rebuild the index from HEAD (no size or timestamp for any file,
        so git has to compare content)."""
        mark = self._mark()
        if mark is not None and mark == self._walked_at:
            return
        self._walked_at = None
        for folder in (self._quarantine, self._graveyard):
            folder.purge(PURGE_SHARE * self._entry_cap)
        _clear_stale_locks(self._git_dir)
        walk = _Walk(self._work_tree, _WalkRules(self._remover, self._quarantine, self._parking, self._pulse, self._entry_cap)).run()
        for entry in walk.removed:
            log.warning("removed %s from the body: it was %s", entry.path, entry.detail)
        _record_removed(self._git_dir, walk.removed)
        self.parked_left = self._parking.restore(self._work_tree)
        (self._git_dir / "index").unlink(missing_ok=True)
        if self._run(("rev-parse", "--verify", "--quiet", "HEAD")).returncode == 0:
            self._git("read-tree", "HEAD")
        self._stuck = walk.stuck
        self._walked_at = mark if not walk.stuck else None

    # ------------------------------------------------------------ reading and committing

    def _status_paths(self) -> list[str]:
        output = self._git("status", "--porcelain", "--untracked-files=all", "--ignored=matching", "--no-renames", "-z", "--", *EXCLUDE_PATHSPECS)
        return [entry[3:] for entry in output.split("\0") if len(entry) > 3]

    def changed_paths(self) -> list[str]:
        """Body-relative posix paths that differ from HEAD (untracked, ignored and removed entries included), plus
        everything the core removed from the body since the last revert or mark_good.

        Never raises for what is in the body: a body git cannot read is reported as the change ".".
        """
        self._prepare()
        try:
            changed = self._status_paths()
        except SnapshotError as error:
            log.error("git could not read the body: %s", error)
            _record_removed(self._git_dir, [RemovedEntry(".", f"a body git could not read ({error})")])
            changed = []
        removed = [entry.path for entry in removed_entries(self._git_dir)]
        return list(dict.fromkeys([*changed, *self._case_spelling(fix=False), *removed]))

    def _add_all(self, purpose: str) -> None:
        try:
            self._git("add", "--all", "--force", "--", *EXCLUDE_PATHSPECS)
        except SnapshotError as error:
            raise self._unreadable(purpose, error) from error

    def _unreadable(self, purpose: str, error: SnapshotError) -> BodyRestoreError:
        self.invalidate_walk()
        return BodyRestoreError(f"git could not {purpose} the body ({error}). The core reverts the wake (revert_to_good) and, "
                                "when that fails too, rescues the body (rescue_body).")

    def commit_all(self, message: str) -> bool:
        """Commit every change, ignored files included. False when there was nothing to commit. Raises
        BodyRestoreError when git cannot read the body."""
        self._prepare()
        self._add_all("commit")
        try:
            if not self._git("diff", "--cached", "--name-only").strip():
                return False
            self._git("commit", "--quiet", "-m", message)
        except SnapshotError as error:
            raise self._unreadable("commit", error) from error
        return True

    def mark_good(self) -> None:
        """Move last_good to HEAD and keep the baseline the referee checks the next wake against."""
        self._git("tag", "--force", GOOD_TAG, "HEAD")
        baseline = {"files": protected_digests(self._work_tree), "sizes": self._tracked_sizes()}
        (self._git_dir / BASELINE_FILE).write_text(json.dumps(baseline, indent=1), encoding="utf-8")
        _clear_removed(self._git_dir)

    def _tracked_sizes(self) -> dict[str, int]:
        """Bytes per budget area of the snapshotted body at HEAD, read from git (no walk; the walk removed every stream)."""
        sizes = dict.fromkeys(AREAS, 0)
        for record in self._git("ls-tree", "-r", "-l", "-z", "HEAD").split("\0"):
            meta, _, path = record.partition("\t")
            fields = meta.split()
            if len(fields) == 4 and fields[3].isdigit():
                for area in areas_of(path):
                    sizes[area] += int(fields[3])
        return sizes

    # ------------------------------------------------------------ reverting

    def revert_to_good(self) -> list[dict[str, str]]:
        """Make the snapshotted body identical to last_good; the never-snapshot folders are untouched.

        When a first restore leaves any difference, every snapshotted entry is moved into quarantine and the
        body is restored whole from git. Raises BodyRestoreError when even that fails: never a half-restored
        body without an error. Returns the parked folders that could not be moved back ([{"name", "reason"}]),
        after the walk of the restored body.
        """
        problem = self._restore_attempt()
        if problem:
            log.error("restoring the body left a difference (%s); quarantining the snapshotted body and restoring it whole", problem)
            for unit in snapshotted_units(self._work_tree):
                self._quarantine.take(self._work_tree, unit)
            problem = self._restore_attempt()
        if problem:
            raise BodyRestoreError(
                f"the body could not be restored to last_good: {problem}. The core rescues the body next (rescue_body moves it "
                f"whole into state/graveyard and rebuilds it from last_good). If that fails too: stop the organism (stop.ps1), close "
                f"any program that has files in {self._work_tree} open, check that the disk has free space, then start it again."
            )
        self.parked_left = self._parking.restore(self._work_tree)
        _clear_removed(self._git_dir)
        return self.parked_left

    def _restore_attempt(self) -> str | None:
        """Reset and clean to last_good, then verify. Returns what is still wrong, or None when restored."""
        try:
            self._prepare()
            self._git("reset", "--quiet", "--hard", GOOD_TAG)
            self._git("clean", "--quiet", "-d", "-ff", "-x", *(f"--exclude={pattern}" for pattern in NEVER_SNAPSHOT))
            self._case_spelling(fix=True)
            return self._difference_from_good()
        except SnapshotError as error:
            return str(error)

    def _difference_from_good(self) -> str | None:
        self._prepare()
        if self._stuck:
            return f"{', '.join(self._stuck[:5])} could not be removed"
        if self._git("rev-parse", "HEAD") != self._git("rev-parse", GOOD_TAG):
            return f"HEAD is not {GOOD_TAG}"
        left = [*self._status_paths(), *self._case_spelling(fix=False)]
        return f"{len(left)} path(s) still differ from {GOOD_TAG}: {', '.join(left[:5])}" if left else None

    # ------------------------------------------------------------ exact spelling (NTFS and git here ignore case)

    def _tree_children(self) -> dict[str, set[str]]:
        """Folder (body-relative, "" for the body) to the exact names HEAD's tree has in it."""
        children: dict[str, set[str]] = {}
        for path in filter(None, self._git("ls-tree", "-r", "-z", "--name-only", "HEAD").split("\0")):
            parts = path.split("/")
            for depth in range(len(parts)):
                children.setdefault("/".join(parts[:depth]), set()).add(parts[depth])
        return children

    def _case_spelling(self, fix: bool) -> list[str]:
        """Snapshotted entries whose on-disk name differs from HEAD's tree only in case, as the tree spells them.
        With fix, each is renamed back to the tree's spelling (parents first, two steps through a temporary name)."""
        if self._run(("rev-parse", "--verify", "--quiet", "HEAD")).returncode != 0:
            return []
        found: list[str] = []
        children = self._tree_children()
        for folder in sorted(children, key=lambda name: (name.count("/") + bool(name), name)):
            found += self._spelling_in(folder, children[folder], fix)
        return found

    def _spelling_in(self, folder: str, wanted: set[str], fix: bool) -> list[str]:
        base = self._work_tree / folder if folder else self._work_tree
        try:
            on_disk = {name.casefold(): name for name in os.listdir(raw_path(base))}
        except OSError:
            return []
        found = []
        for name in sorted(wanted):
            actual = on_disk.get(name.casefold())
            if actual is None or actual == name:
                continue
            relative = f"{folder}/{name}" if folder else name
            found.append(relative)
            if fix:
                middle = base / f"{name}.case-{secrets.token_hex(4)}"
                winproc.rename_child(raw_path(base / actual), raw_path(middle))
                winproc.rename_child(raw_path(middle), raw_path(base / name))
                log.warning("renamed %s back to %s: names in the body are compared exactly", actual, relative)
        return found

    # ------------------------------------------------------------ never-snapshot folders

    def sweep_streams(self, folder: str) -> int:
        """Remove every named data stream in one never-snapshot folder (on the folder itself and everything in it),
        through opened handles, never entering a link, with beats, stopping at the entry cap. Returns the bytes
        removed. The core calls it once per wake for each never-snapshot folder, before it counts their sizes."""
        if folder.lower() not in _KEEP:
            raise ValueError(f"{folder!r} is not a never-snapshot folder ({', '.join(UNSNAPSHOTTED)}): the snapshotted body loses its "
                             "data streams in the walk before every repository operation. Pass one of those names.")
        survey = _FolderSurvey(raw_path(self._work_tree / folder), _SurveyRules(self._pulse, self._entry_cap, remover=self._remover)).run()
        if survey.problem is not None and os.path.lexists(raw_path(self._work_tree / folder)):
            log.info("sweeping the data streams of %s: %s", folder, survey.problem)
        return survey.removed_bytes

    def save_attempt(self, paths: Sequence[str], limit_bytes: int) -> SavedAttempt:
        """Copy the plain files among paths (body-relative, as changed_paths lists them) into a fresh
        tmp/last_attempt/files at their own relative paths, at most limit_bytes in all. Only the first entry_cap paths
        are looked at; the rest are counted in over_limit. Whatever stood at tmp/last_attempt is removed first (a plain
        folder or a plain file). Links, hard links, files past the limit and paths that cannot be copied are listed in
        not_saved. Every path is counted on the supervisor's beat, so many empty files never stall it. Call after
        Sandbox.quiesce and before revert_to_good; it writes nothing outside tmp/last_attempt and reads nothing
        through a link. Raises AttemptNotSaved (nothing written) when tmp or tmp/last_attempt is a link or what is
        there cannot be removed, OSError when the folder cannot be made."""
        handled = paths[:self._entry_cap]
        with winproc.open_folder(raw_path(self._work_tree)) as root, self._fresh_attempt(root) as target:
            copier = _AttemptCopier(root, target, limit_bytes, self._pulse)
            for path in handled:
                self._pulse()
                copier.save(path)
        copier.result.over_limit, copier.result.file_limit = len(paths) - len(handled), self._entry_cap
        return copier.result

    def _fresh_attempt(self, root: winproc.RawHandle) -> winproc.RawHandle:
        """tmp/last_attempt made anew as a plain folder (what stood there removed through its handles), and its
        ATTEMPT_FILES folder, where the copied tree goes, opened."""
        tmp_name, attempt_name = ATTEMPT_FOLDER
        try:
            tmp = winproc.open_folder(f"{root.raw}\\{tmp_name}", parent=root, create=True)
        except OSError as error:
            raise AttemptNotSaved(f"{tmp_name} is not a plain folder ({_reason(error)}), so nothing was saved") from error
        with tmp:
            raw = f"{tmp.raw}\\{attempt_name}"
            self._clear_attempt(tmp, raw)
            with winproc.open_folder(raw, parent=tmp, create=True) as attempt:
                return winproc.open_folder(f"{attempt.raw}\\{ATTEMPT_FILES}", parent=attempt, create=True)

    def _clear_attempt(self, tmp: winproc.RawHandle, raw: str) -> None:
        """Remove what stands at tmp/last_attempt. Raises AttemptNotSaved for a link or a junction (never followed or
        removed) and for an entry the core cannot remove."""
        try:
            self._remove_attempt(tmp, raw)
        except FileNotFoundError:
            return
        except winproc.NotAFolder as error:
            raise AttemptNotSaved(f"{ATTEMPT_PATH} is a link or a junction, which the core never follows, so nothing was saved. "
                                  f"Do not put links in {ATTEMPT_PATH}") from error
        except OSError as error:
            raise AttemptNotSaved(f"{ATTEMPT_PATH} could not be removed ({_reason(error)}), so nothing was saved. Close whatever "
                                  "keeps files in it open; tmp/ is emptied at a later wake") from error

    def _remove_attempt(self, tmp: winproc.RawHandle, raw: str) -> None:
        """Delete the plain folder at raw inside tmp with everything in it, or the plain file there. Raises NotAFolder
        for a link, OSError when something cannot be deleted."""
        try:
            winproc.reclaiming(partial(winproc.open_folder, raw, parent=tmp), raw, tmp).close()
        except winproc.NotAFolder as error:
            if error.is_link:
                raise
            winproc.reclaiming(partial(self._remover, raw, tmp), raw, tmp)
            log.warning("removed a file standing at %s so the rejected work could be saved there", ATTEMPT_PATH)
            return
        winproc.delete_tree(raw, parent=tmp, remover=self._remover, tick=self._pulse)

    def tick(self) -> None:
        """Count one entry the core handled on the supervisor's beat (it beats every BEAT_EVERY entries)."""
        self._pulse()

    def ensure_plain_folders(self, names: Sequence[str]) -> list[str]:
        """Make each name directly under the body a plain folder the core can open: anything else in its place (a file,
        a link, a folder the core cannot open even after resetting its permissions) is removed by raw path, or moved
        into quarantine when that fails, and an empty folder made. A missing folder is made. Returns the names it
        replaced. Raises BodyRestoreError when a name can be neither cleared nor made a folder."""
        replaced = []
        for name in names:
            if not name or any(separator in name for separator in "/\\:"):
                raise ValueError(f"{name!r} is not a single folder name directly under the body; pass names like 'tmp' or 'inbox'.")
            if self._make_plain(name):
                replaced.append(name)
        if replaced:
            self.invalidate_walk()
        return replaced

    def _make_plain(self, name: str) -> bool:
        raw = raw_path(self._work_tree / name)
        try:
            winproc.reclaiming(partial(winproc.open_folder, raw), raw).close()
            return False
        except FileNotFoundError:
            replaced = False
        except OSError as problem:
            log.warning("%s in the body is not a plain folder (%s): replacing it", name, _reason(problem))
            self._clear_name(name, raw)
            replaced = True
        try:
            os.mkdir(raw)
        except OSError as error:
            raise BodyRestoreError(f"the folder {self._work_tree / name} could not be made ({_reason(error)}). Check the disk, then start "
                                   "the organism again.") from error
        return replaced

    def _clear_name(self, name: str, raw: str) -> None:
        try:
            winproc.delete_tree(raw, remover=self._remover, tick=self._pulse)
        except OSError as error:
            if self._quarantine.take(self._work_tree, name) is None:
                raise BodyRestoreError(f"{self._work_tree / name} is not a plain folder and could neither be removed ({_reason(error)}) nor "
                                       "moved into quarantine. Close programs using it, then start the organism again.") from error

    # ------------------------------------------------------------ the backstop

    def rescue_body(self) -> dict[str, object]:
        """The last resort when the body cannot be brought back to last_good in place. Call it after Sandbox.quiesce.

        The whole body folder is renamed, in one step by raw path, to state/graveyard/body_<time>; a new empty body
        folder is made and its permissions re-applied (provision); last_good is written into it from git; each
        never-snapshot folder is moved back only when it is a plain folder that passes the survey within the entry
        cap (no link, nothing the core cannot open, owned by the core's user); tmp, scratch space, is not. Returns
        {"graveyard": path, "rescued": [names], "left_behind": [{"name", "reason"}]}. Raises BodyRestoreError when the
        body cannot be moved aside (naming the programs that hold it open when Windows can tell) or rebuilt.
        """
        self.invalidate_walk()
        grave = self._graveyard.folder / f"body_{time.strftime('%Y%m%d_%H%M%S')}_{secrets.token_hex(2)}"
        self._move_body_aside(grave)
        self._graveyard.note_arrival(grave.name, "the whole body, moved aside by a rescue")
        self._build_new_body()
        rescued, left = self._bring_back(grave)
        _clear_removed(self._git_dir)
        log.warning("rescued the body: the old one is in %s; moved back %s; left behind %s", grave, rescued or "nothing",
                    [item["name"] for item in left] or "nothing")
        return {"graveyard": str(grave), "rescued": rescued, "left_behind": left}

    def _move_body_aside(self, grave: Path) -> None:
        grave.parent.mkdir(parents=True, exist_ok=True)
        failure: OSError | None = None
        for _ in range(RESCUE_ATTEMPTS):
            self._pulse.beat()
            try:
                winproc.rename_child(raw_path(self._work_tree), raw_path(grave))
                return
            except FileNotFoundError:
                return
            except OSError as error:
                failure = error
                time.sleep(RESCUE_WAIT_S)
        holders = winproc.file_holders(_file_sample(self._work_tree, HOLDER_SAMPLE_FILES))
        who = f"it is held open by {', '.join(holders)}" if holders else \
            "Windows could not tell which program holds it (a window or terminal whose current folder is inside it can)"
        raise BodyRestoreError(f"the body folder {self._work_tree} could not be moved aside to rescue it ({_reason(failure or OSError())}): "
                               f"{who}. Close that program, then start the organism again: the core retries the rescue.")

    def _build_new_body(self) -> None:
        try:
            os.mkdir(raw_path(self._work_tree))
            if self._provision is not None:
                self._provision()
            (self._git_dir / "index").unlink(missing_ok=True)
            self._git("reset", "--quiet", "--hard", GOOD_TAG)
        except (OSError, SeedError) as error:
            raise BodyRestoreError(f"a new body could not be built from {GOOD_TAG} ({error}). Check that {self._work_tree.parent} is "
                                   "writable and the disk has free space, run setup again, then start the organism.") from error

    def _bring_back(self, grave: Path) -> tuple[list[str], list[dict[str, str]]]:
        rescued: list[str] = []
        left: list[dict[str, str]] = []
        for keep in UNSNAPSHOTTED:
            source = grave / keep
            if not os.path.lexists(raw_path(source)):
                continue
            reason = self._keep_problem(keep, source) or self._move_back(keep, source)
            if reason is None:
                rescued.append(keep)
            else:
                left.append({"name": keep, "reason": reason})
        return rescued, left

    def _keep_problem(self, keep: str, source: Path) -> str | None:
        if keep == "tmp":
            return "scratch space, emptied every wake"
        try:
            with winproc.open_folder(raw_path(self._work_tree)) as root:
                owners = _owners_of(root)
        except OSError as error:
            return f"the new body cannot be inspected ({_reason(error)})"
        return _FolderSurvey(raw_path(source), _SurveyRules(self._pulse, self._entry_cap, owners=owners)).run().problem

    def _move_back(self, keep: str, source: Path) -> str | None:
        target = self._work_tree / keep
        if os.path.lexists(raw_path(target)):
            return "the new body already has it"
        try:
            os.makedirs(raw_path(target.parent), exist_ok=True)
            winproc.rename_child(raw_path(source), raw_path(target))
        except OSError as error:
            return f"it could not be moved back ({_reason(error)})"
        return None

    # ------------------------------------------------------------ trees and history

    def capture_tree(self) -> str:
        """The content identity of the snapshotted body now: a git tree id built from the real file contents.

        After a walk the index is rebuilt from HEAD, so sizes and modification times the body can forge play no part.
        Raises BodyRestoreError when git cannot read the body.
        """
        self._prepare()
        self._add_all("read")
        return self._git("write-tree").strip()

    def good_tree(self) -> str:
        """The tree id of the last good body."""
        return self._git("rev-parse", f"{GOOD_TAG}^{{tree}}").strip()

    def good_paths_under(self, folder: str) -> frozenset[str]:
        """Every file path under folder (a top-level body folder) in the last good body, lower-cased posix, read from
        git and never from the working folder. Raises SnapshotError when git cannot list last good."""
        prefix = folder.lower().rstrip("/") + "/"
        listed = self._git("ls-tree", "-r", "-z", "--name-only", GOOD_TAG).split("\0")
        return frozenset(path.lower() for path in listed if path.lower().startswith(prefix))

    def tree_changes(self, old_tree: str, new_tree: str) -> list[str]:
        """Body-relative paths whose content differs between two trees."""
        if old_tree == new_tree:
            return []
        output = self._git("diff-tree", "-r", "--name-only", "--no-renames", "-z", old_tree, new_tree)
        return [path for path in output.split("\0") if path]

    def commit_count(self) -> int:
        return int(self._git("rev-list", "--count", "HEAD").strip())

    def head(self) -> str:
        return self._git("rev-parse", "HEAD").strip()

    def good_commit(self) -> str:
        return self._git("rev-parse", GOOD_TAG).strip()

    def tag_stone(self, commit: str) -> None:
        """Keep a commit alive past prune_history under a stone tag."""
        self._git("tag", "--force", f"{STONE_TAG_PREFIX}{commit[:12]}", commit)

    def drop_stone(self, commit: str) -> None:
        self._git("tag", "--delete", f"{STONE_TAG_PREFIX}{commit[:12]}")

    def point_good_at(self, commit: str) -> None:
        """Move last_good to a kept commit; revert_to_good then makes it the body."""
        self._git("tag", "--force", GOOD_TAG, commit)

    def prune_history(self, keep: int) -> bool:
        """Keep only the last `keep` commits reachable once the history passes keep plus a slack.

        The oldest kept commit becomes a parentless root with the same tree, so
        every kept tree is unchanged. Only run right after mark_good (HEAD is last_good).
        """
        if self.commit_count() <= keep + PRUNE_SLACK:
            return False
        records = self._git("log", f"-{keep}", "--reverse", "--format=%T%x00%B%x01").split("\x01")
        parent = ""
        for record in (item.strip("\n") for item in records if item.strip()):
            tree, _, message = record.partition("\0")
            args = ["commit-tree", tree, "-m", message.strip() or "snapshot"]
            parent = self._git(*args, *(["-p", parent] if parent else [])).strip()
        self._git("update-ref", f"refs/heads/{BRANCH}", parent)
        self._git("tag", "--force", GOOD_TAG, parent)
        self._git("reflog", "expire", "--expire=now", "--all")
        self._git("gc", "--quiet", "--prune=now")
        return True
