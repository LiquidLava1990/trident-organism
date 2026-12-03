"""Self-apply (P-41): the cortex history, its slots, the live record, the seed import and reconcile at start.

- CortexRepo: the cortex history in state/cortex.git, a bare repository only the kernel writes. Branches: `upstream`
  holds the builder's seeds (core/cortex_seed/) as imported, `main` what is live or about to be. Plumbing only,
  through the kernel's own index file, so git never writes into a folder by itself.
- Slots: cortex/slots/{A,B,seed}/, each one commit's tree plus the harness as _harness.py. A slot is written whole as
  <slot>.partial and renamed into place; the slot it replaces is renamed to <slot>.retired first and deleted after.
  A or B is live; seed is the fallback.
- LiveRecord: state/selfapply/live.json names the live slot, its commit and the digest of its manifest. It is
  written to a temporary file, flushed to disk and put in place with os.replace; the one it replaces stays as
  live.json.prev. live.json is the truth about what runs.
- import_seed (setup): the seed becomes a commit on upstream and is materialized into the seed slot; the first time
  it is main too, and slot A goes live with it. A later changed seed refreshes only the seed slot: it reaches main
  through the pipeline, never by itself: between wakes SelfApply.file_seed_update files the builders' proposal that
  three-way merges it onto main (the organism's version wins a file both changed, and is named), once per upstream.
- reconcile_at_start (the runner, before the first wake): whatever a crash left behind, it ends with one live slot
  whose files match its manifest: the live record, then the previous one, then the seed slot, each slot rebuilt from
  its commit when its files changed.
- SelfApply, the organism's desk (core.tools: core_source, cortex_checkout, propose_core_change, core_changes):
  checkout copies the live slot out; propose is P0 intake (allowed kinds, sizes, no links, streams or paths out of the
  tree, the harness unchanged, MANIFEST hooks the kernel's, a test with every policy change, frozen tests kept, queue
  and day allowance); advance runs P1 merge, P2 static checks and P3 contained runs as `cortex_test` between wakes
  (the runner), each stage writing RESULT.md, a ledger line and the outbox copy. P4 onwards are later steps.
"""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import itertools
import json
import logging
import math
import msvcrt
import os
import re
import secrets
import shutil
import stat
import statistics
import subprocess
import sys
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Protocol, runtime_checkable

from core import winproc
from core.confine import is_reparse_point
from core.cortex_contract import HOOKS, ContractError, Fixture, HookSpec, expectation_problems, load_fixtures
from core.errors import OptionError, SandboxError
from core.settings import Paths, Settings, read_options, reset_option, write_options
from core.snapshot import NEUTRAL_ATTRIBUTES, name_problem, raw_path, resolve_git
from core.vitals import VOIDED

log = logging.getLogger("organism.selfapply")

MAIN, UPSTREAM = "main", "upstream"
SEED_SLOT = "seed"
FIRST_SLOT = "A"
SLOT_NAMES = ("A", "B", SEED_SLOT)
OTHER_SLOT = {"A": "B", "B": "A"}  # where a change is applied: the slot that is not live (A when the seed runs)
MEGABYTE = 1024 * 1024
HARNESS_NAME = "_harness.py"
PARTIAL, RETIRED = ".partial", ".retired"
MANIFEST_NAME, POLICIES, TESTS, TEXTS = "MANIFEST.json", "policies", "tests", "text"
KINDS_HELP = "policies/*.py, tests/test_*.py, tests/fixtures/*.json, text/**/*.md and MANIFEST.json"
CHECKOUTS_FILE, PIPELINE_FILE, LEDGER_FILE, REGISTRY_FILE = "checkouts.json", "pipeline.json", "ledger.jsonl", "test_registry.json"
# The options each watched change's policy moved (core.tuning.Tuning.self_tune): {proposal: {option: {had_previous,
# previous, value}}}; a rollback of the change puts each back that nobody changed since.
OPTION_MOVES_FILE = "option_moves.json"
# The builders' seed updates (file_seed_update): {"taken_in": the upstream commit main last took in, "upstream": the one
# last filed, "proposal": its proposal}. One filed and not kept is not filed again until upstream moves.
SEED_INTAKE_FILE = "seed_intake.json"
SEED_AUTHOR = "builders"  # a proposal's "author" when the kernel filed it for a builder's seed update
PROPOSALS_DIR, TREE_DIR, BASE_DIR = "proposals", "tree", "base"
PROPOSAL_FILE, DIFF_FILE, STATIC_FILE, CONTAINED_LOG, RESULT_FILE = "PROPOSAL.json", "diff.patch", "static.json", "contained.log", "RESULT.md"
CHECKOUT_PATH = "work/cortex"  # the organism's working copy, in its body
OUTBOX_PATH = "outbox/core_proposals"  # RESULT.md of every proposal, in the body, never reverted
# The one set of proposal states (P-41 section 3), shared with core.selfapply_view. A proposal's "state" is the stage it
# waits for or runs (P0 intake to P5 apply), then a final state; an applied proposal is watched (stage WATCH in
# pipeline.json) until it is kept or rolled back.
INTAKE, MERGE, STATIC, CONTAINED, SUITE, APPLY, WATCH = "intake", "merge", "static", "contained", "suite", "apply", "watch"
REFUSED, REJECTED, APPLIED, KEPT, ROLLED_BACK = "refused", "rejected", "applied", "kept", "rolled_back"
ACTIVE_STAGES = (INTAKE, MERGE, STATIC, CONTAINED, SUITE, APPLY, WATCH)
FINAL_STATES = (REFUSED, REJECTED, APPLIED, KEPT, ROLLED_BACK)
ENDED_STATES = frozenset({REFUSED, REJECTED, KEPT, ROLLED_BACK})  # nothing follows these; APPLIED is watched first
STAGE_STEPS = {MERGE: STATIC, STATIC: CONTAINED, CONTAINED: SUITE, SUITE: APPLY, APPLY: APPLIED}  # stage run -> state after
ACCEPTED, PASSED, REJECTED_VERDICT, REFUSED_VERDICT = "ACCEPTED", "PASSED", "REJECTED", "REFUSED"
APPLIED_VERDICT, KEPT_VERDICT, ROLLED_BACK_VERDICT = "APPLIED", "KEPT", "ROLLED BACK"
DEFAULT_STAGE_S = {MERGE: 10.0, STATIC: 10.0, CONTAINED: 180.0, SUITE: 60.0, APPLY: 120.0}  # until measured (SUITE: its start)
TIMINGS_KEPT = 5
STAGE_TRIES = 2  # a stage that cannot run (not the change's fault) is tried again once, then the proposal is rejected
# P4, the full kernel suite (P-41 section 3)
SUITE_DIR, SUITE_LOG, SUITE_MARK = "suite", "suite.log", "selfapply-suite"
SUITE_FLOOR_S, SUITE_CEILING_S = 1800.0, 7200.0  # 2 x the median suite time, bounded 30 to 120 minutes
SUITE_PROCESSES = 32
SUITE_DISK_FACTOR = 3  # free disk needed before a suite starts: 3 x what the copy holds
SUITE_COPIED = ("core", "tests", "deploy", "start.ps1", "stop.ps1")
SUITE_SKIPPED = ("__pycache__", ".testtmp", "suite_tmp")
SUITE_COPY_FILE = "SELFAPPLY_SUITE_COPY"  # written by _copy_project into each suite copy: with SUITE_ENV_MARK, the tests' suite mode
SUITE_PASSED, SUITE_RED, SUITE_NOT_RUN = 0, 1, 3  # exit codes of `runner.py selfapply-suite`
# The suite child's whole environment: what Windows and Python need, plus the mark that tells the copy's tests that
# core/cortex_seed there is the candidate (tests/org_cortex_helpers.py then serves it only from a sealed container).
SUITE_ENV_KEPT = ("SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "TEMP", "TMP", "PATH", "PATHEXT", "COMSPEC", "USERPROFILE", "LOCALAPPDATA",
                  "APPDATA", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE")
SUITE_ENV_MARK = "ORGANISM_SELFAPPLY_SUITE"
# P5 and P6, apply, watch, rollback, probation and rates (P-41 section 4)
RATES_FILE, BOOT_FILE, WATCH_FILE = "rates.json", "boot.json", "watch.json"
START_ALLOWANCE, OUTCOMES_KEPT, COOLDOWN_CAP_WAKES = 2, 5, 32
LINES_FLOOR, LINES_CEILING, LINES_PASS_FACTOR, LINES_ROLLBACK_FACTOR = 100, 1500, 1.5, 0.5
BASELINE_SAMPLES, WATCH_CAP_WAKES = 20, 20
WATCH_DOUBLED_HOOKS = frozenset({"loop_choice", "self_tune"})  # changes to these are watched twice as long
NOT_KEPT_VERDICTS, FAILED_VERDICT = frozenset({"REVERTED", "IDLE", "FAILED"}), "FAILED"
FALLBACKS_LIMIT, FALLBACK_WAKES_LIMIT, BOOT_STARTS_LIMIT = 3, 2, 2
WATCH_IGNORED_ALARMS = frozenset({"mind_unreachable"})
HISTORY_WATCHED = 200  # history rows the runner hands the watcher: the baseline before the apply and the window after
PROBATION_SITTINGS, PROBATION_DROP = 2, 0.25
PROBATION_PASSED, PROBATION_FAILED, PROBATION_UNMEASURED = "passed", "failed", "unmeasured"
ADVANCE_CEILING_S = 600.0  # the longest one gap between wakes is spent on proposals
CALL_CAP_S = 240.0  # the longest one contained run may take: the heartbeat is touched between runs
WARMUP_S = 30.0  # a candidate worker's start and its first import of a hook, before answers are timed
QUEUE_CAP = 5  # proposals waiting; one more is in flight
MAX_FILE_BYTES = 256 * 1024
MAX_TREE_FILES = 200
MAX_TREE_BYTES = 4 * 1024 * 1024
MAX_CHANGED_LINES = 300  # the starting rates of P-41 section 4
MAX_CHANGED_FILES = 12
MAX_RETIRED = 2
TITLE_CHARS, TEXT_CHARS = 200, 2000
DAY_S = 24 * 3600.0
OUTPUT_TAIL = 3000  # the failing output a RESULT.md carries
RECENT_SHOWN = 10
LEDGER_MAX_BYTES = 5_000_000
SKIPPED_FOLDERS = frozenset({"__pycache__"})  # a test run of the working copy leaves these; never part of a proposal
CORE_SOURCE_ROOT_FILES = ("DESIGN.md", "LEDGER.md")
# hidden cases and grading (P-41 section 1), and the long_memory answer key and its generator (P-58)
CORE_SOURCE_HIDDEN = frozenset({"core/exams.py", "core/exam_memory.py", "core/exam_memory_desk.py", "core/world/long_memory.py"})
CONTENT_STREAM = "::$DATA"
# Modules no cortex code may import: process, network, native code, persistence and import machinery. Policies are pure
# functions of their JSON input, so they may not touch files, the interpreter or threads either.
TEST_FORBIDDEN = frozenset({
    "ctypes", "_ctypes", "socket", "_socket", "ssl", "_ssl", "select", "selectors", "asyncio", "subprocess", "_winapi",
    "_posixsubprocess", "multiprocessing", "_multiprocessing", "concurrent", "signal", "http", "urllib", "ftplib", "smtplib",
    "poplib", "imaplib", "nntplib", "telnetlib", "xmlrpc", "socketserver", "webbrowser", "winreg", "msvcrt", "winsound",
    "mmap", "_overlapped", "pickle", "_pickle", "marshal", "shelve", "dbm", "sqlite3", "_sqlite3", "faulthandler", "site",
    "sysconfig", "venv", "ensurepip", "idlelib", "tkinter", "turtle", "turtledemo", "pydoc", "code", "codeop", "runpy",
    "zipimport", "pkgutil", "importlib", "builtins", "gc",
})
POLICY_FORBIDDEN = TEST_FORBIDDEN | frozenset({
    "os", "nt", "posix", "sys", "io", "_io", "pathlib", "shutil", "tempfile", "glob", "threading", "_thread", "inspect",
    "atexit", "zipfile", "tarfile", "unittest",
})
# What a policy may not name even without importing anything: the builtins that reach files, code, namespaces or an
# attribute by name (named at all, so an alias is caught too), and every dunder but __name__ (what the seed reads of a type).
POLICY_BUILTINS_FORBIDDEN = frozenset({
    "open", "exec", "eval", "compile", "__import__", "globals", "locals", "vars", "breakpoint", "getattr", "setattr", "delattr",
})
# The only standard modules a policy may import: pure computation on its input. An allowlist, so a module that hands out
# attributes by name (operator, functools, string, types) or evaluates text as code (typing, dataclasses) never slips through.
POLICY_MODULES_ALLOWED = frozenset({
    "__future__", "bisect", "collections", "datetime", "decimal", "difflib", "enum", "fractions", "heapq",
    "itertools", "json", "math", "random", "re", "statistics", "textwrap", "time", "unicodedata",
})
# str.format and format_map reach attributes named inside the text, however the text was built; f-strings are parsed
# as code, so their attributes meet the dunder rule instead.
POLICY_ATTRIBUTES_FORBIDDEN = frozenset({"format", "format_map"})
_DUNDER_TEXT = re.compile(r"__[A-Za-z0-9_]+__")  # a dunder written inside a string, as str.format reaches attributes by it
POLICY_DUNDERS_ALLOWED = frozenset({"__name__"})
_ID_PATTERN = re.compile(r"\d{8}-\d{6}-[0-9a-f]{6}")
_INDEX_FILE = "kernel.index"
_EXCLUDES_FILE = "kernel_excludes"
_COMMIT_PATTERN = re.compile(r"[0-9a-f]{40}")
_DIGEST_PATTERN = re.compile(r"[0-9a-f]{64}")
_HASH_CHUNK = 1024 * 1024
_GIT_SETTINGS = (
    "safe.directory=*", "core.autocrlf=false", "core.longpaths=true", "core.symlinks=false", "core.fsmonitor=false",
    "user.name=organism", "user.email=organism@localhost", "commit.gpgsign=false",
)


class CortexError(Exception):
    """The cortex history or its slots could not be brought to a sound state. The message says what to do."""


def _write_point(name: str) -> None:
    """A point between two writes, where a power loss may strike. Tests replace it to crash at each one in turn."""


# ---------------------------------------------------------------- the history


class CortexRepo:
    """The cortex history: a bare repository in state/, written through the kernel's own index file."""

    def __init__(self, git_exe: str, git_dir: Path) -> None:
        self._git_exe = git_exe
        self._git_dir = git_dir

    def _completed(self, args: tuple[str, ...], work_tree: Path | None) -> subprocess.CompletedProcess[str]:
        settings = [item for setting in (*_GIT_SETTINGS, f"core.excludesFile={self._git_dir / _EXCLUDES_FILE}") for item in ("-c", setting)]
        tree = [f"--work-tree={work_tree}"] if work_tree is not None else []
        return subprocess.run(
            [self._git_exe, *settings, f"--git-dir={self._git_dir}", *tree, *args], shell=False, capture_output=True, text=True,
            encoding="utf-8", errors="replace", stdin=subprocess.DEVNULL, cwd=self._git_dir.parent,
            env=os.environ | {"GIT_INDEX_FILE": str(self._git_dir / _INDEX_FILE)},
        )

    def _git(self, *args: str, work_tree: Path | None = None) -> str:
        completed = self._completed(args, work_tree)
        if completed.returncode != 0:
            raise CortexError(f"git {' '.join(args)} failed ({completed.returncode}): {completed.stderr.strip()}. Inspect "
                              f"{self._git_dir}; if it is corrupt, move it aside and start the runner again (the seed is imported anew).")
        return completed.stdout.strip()

    def exists(self) -> bool:
        return (self._git_dir / "HEAD").is_file()

    def init(self) -> None:
        """Create the bare repository: no hooks, no attribute conversion, no excludes but the kernel's (empty)."""
        self._git_dir.mkdir(parents=True, exist_ok=True)
        (self._git_dir / _EXCLUDES_FILE).write_text("", encoding="utf-8")
        self._git("init", "--quiet", "--bare", f"--initial-branch={MAIN}")
        (self._git_dir / "no-hooks").mkdir(exist_ok=True)
        self._git("config", "core.hooksPath", str(self._git_dir / "no-hooks"))
        (self._git_dir / "info").mkdir(exist_ok=True)
        (self._git_dir / "info" / "attributes").write_text(NEUTRAL_ATTRIBUTES, encoding="utf-8")

    def head(self, branch: str) -> str | None:
        """The commit branch points at, or None when it does not exist."""
        completed = self._completed(("rev-parse", "--verify", "--quiet", f"refs/heads/{branch}^{{commit}}"), None)
        return completed.stdout.strip() if completed.returncode == 0 else None

    def has_commit(self, commit: str) -> bool:
        return bool(_COMMIT_PATTERN.fullmatch(commit)) and self._completed(("cat-file", "-e", f"{commit}^{{commit}}"), None).returncode == 0

    def tree_of(self, source: Path) -> str:
        """The tree id of every file in the folder source (written into the repository, nothing committed)."""
        self._git("read-tree", "--empty")
        self._git("add", "--all", "--force", ".", work_tree=source)
        return self._git("write-tree")

    def tree_id(self, commit: str) -> str:
        return self._git("rev-parse", f"{commit}^{{tree}}")

    def commit_tree(self, source: Path, branch: str, message: str) -> str:
        """Commit the folder source on branch (after its current head, if any); returns the new commit."""
        parent = self.head(branch)
        commit = self.commit_of(self.tree_of(source), [parent] if parent else [], message)
        self.set_branch(branch, commit)
        return commit

    def commit_of(self, tree: str, parents: Sequence[str], message: str) -> str:
        """A commit of tree after parents, on no branch; returns it."""
        return self._git("commit-tree", tree, *(item for parent in parents for item in ("-p", parent)), "-m", message)

    def set_branch(self, branch: str, commit: str) -> None:
        self._git("update-ref", f"refs/heads/{branch}", commit)

    def set_tag(self, tag: str, commit: str) -> None:
        self._git("update-ref", f"refs/tags/{tag}", commit)

    def tag(self, tag: str) -> str | None:
        """The commit tag points at, or None when there is no such tag."""
        completed = self._completed(("rev-parse", "--verify", "--quiet", f"refs/tags/{tag}^{{commit}}"), None)
        return completed.stdout.strip() if completed.returncode == 0 else None

    def delete_branch(self, branch: str) -> None:
        self._git("update-ref", "-d", f"refs/heads/{branch}")

    def merge_tree(self, base: str, ours: str, theirs: str) -> tuple[str | None, list[str], str]:
        """Three-way merge of theirs onto ours from base, nothing written to any folder: (the merged tree or None on a
        conflict, the conflicting files, git's whole report)."""
        completed = self._completed(("merge-tree", "--write-tree", "--name-only", f"--merge-base={base}", ours, theirs), None)
        if completed.returncode not in (0, 1):
            raise CortexError(f"git merge-tree failed ({completed.returncode}): {completed.stderr.strip()}. Inspect {self._git_dir}.")
        lines = completed.stdout.splitlines()
        if completed.returncode == 0:
            return lines[0].strip(), [], completed.stdout
        conflicts = list(dict.fromkeys(itertools.takewhile(bool, (line.strip() for line in lines[1:]))))
        return None, conflicts, completed.stdout

    def merge_base(self, first: str, second: str) -> str | None:
        """The best common ancestor of two commits, or None when they share none."""
        completed = self._completed(("merge-base", first, second), None)
        return completed.stdout.strip() if completed.returncode == 0 else None

    def tree_with_files_of(self, commit: str, source: str, paths: Sequence[str]) -> str:
        """The tree of commit with each of paths as it is in source (gone where source has none); returns its id."""
        self._git("read-tree", commit)
        for path in paths:
            entries = [entry for entry in self._git("ls-tree", "-r", "-z", source, "--", path).split("\0") if entry]
            if not entries:
                self._git("update-index", "--force-remove", "--", path)
            for entry in entries:
                info, name = entry.split("\t", 1)
                mode, _, blob = info.split()
                self._git("update-index", "--add", "--cacheinfo", f"{mode},{blob},{name}")
        return self._git("write-tree")

    def changes(self, old: str, new: str) -> list[tuple[str, str]]:
        """(status letter A, M, D or T, path) of every file that differs from old to new, renames as delete and add."""
        fields = self._git("diff", "--name-status", "--no-renames", "-z", old, new).strip("\0").split("\0")
        return [(fields[index][:1], fields[index + 1]) for index in range(0, len(fields) - 1, 2)]

    def changed_lines(self, old: str, new: str) -> int:
        """Lines added plus lines deleted from old to new; a binary file counts as MAX_CHANGED_LINES + 1."""
        total = 0
        for row in self._git("diff", "--numstat", "--no-renames", "-z", old, new).strip("\0").split("\0"):
            added, deleted = (row.split("\t") + ["", ""])[:2]
            total += int(added) + int(deleted) if added.isdigit() and deleted.isdigit() else (MAX_CHANGED_LINES + 1 if row else 0)
        return total

    def diff(self, old: str, new: str) -> str:
        return self._git("diff", "--no-color", "--no-renames", "--no-ext-diff", old, new)

    def file_text(self, commit: str, path: str) -> str | None:
        """The text of one file of commit, or None when it has no such file."""
        completed = self._completed(("show", f"{commit}:{path}"), None)
        return completed.stdout if completed.returncode == 0 else None

    def checkout_into(self, commit: str, folder: Path) -> None:
        """Write every file of commit's tree into the folder (which must exist)."""
        self._git("read-tree", commit)
        self._git("checkout-index", "--all", "--force", work_tree=folder)


# ---------------------------------------------------------------- manifests and slots


def tree_manifest(folder: Path) -> dict[str, str]:
    """Relative path (with /) to the sha256 of every file under folder; a link is listed as "link" and not followed.
    A missing folder has the empty manifest."""
    manifest: dict[str, str] = {}
    for current, folders, files in os.walk(folder):
        base = Path(current)
        for name in list(folders):
            if (base / name).is_symlink() or (base / name).is_junction():
                manifest[(base / name).relative_to(folder).as_posix()] = "link"
                folders.remove(name)
        for name in files:
            path = base / name
            manifest[path.relative_to(folder).as_posix()] = "link" if path.is_symlink() else _file_sha256(path)
    return dict(sorted(manifest.items()))


def manifest_digest(manifest: dict[str, str]) -> str:
    """One sha256 for a whole manifest: equal digests mean equal trees."""
    return hashlib.sha256(json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode("utf-8")).hexdigest()


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while chunk := handle.read(_HASH_CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def kernel_digest(paths: Paths) -> str:
    """One sha256 for the kernel's code: every file under core/ but the seed (upstream covers it) and the bytecode
    Python writes as the kernel runs."""
    manifest = tree_manifest(paths.cortex_seed.parent)
    seed = f"{paths.cortex_seed.name}/"
    return manifest_digest({relative: digest for relative, digest in manifest.items()
                            if not relative.startswith(seed) and "__pycache__" not in relative.split("/")})


def _harness_digest(harness: Path) -> str:
    return _file_sha256(harness) if harness.is_file() else ""


def _remove(path: Path) -> None:
    """Delete a folder (read-only files included) or a file; missing is fine."""
    def writable_and_retry(function: Callable[[str], object], target: str, error: BaseException) -> None:
        os.chmod(target, stat.S_IWRITE)
        function(target)

    if path.is_dir() and not path.is_symlink() and not path.is_junction():
        shutil.rmtree(path, onexc=writable_and_retry)
    elif path.exists() or path.is_symlink():
        path.unlink()


def materialize(repo: CortexRepo, commit: str, slot: Path, harness: Path) -> str:
    """Write commit's tree plus the harness (when it exists) into the slot folder; returns the slot's manifest digest.

    The slot is written whole as <slot>.partial and renamed into place, the old slot renamed to <slot>.retired first
    and deleted after, so a crash leaves either the old slot or the new one (or none: reconcile rebuilds it). Never
    call it for the live slot while a worker runs from it."""
    partial, retired = slot.with_name(slot.name + PARTIAL), slot.with_name(slot.name + RETIRED)
    _write_point("materialize:start")
    _remove(partial)
    _remove(retired)
    partial.mkdir(parents=True)
    _write_point("materialize:partial_made")
    repo.checkout_into(commit, partial)
    _write_point("materialize:checked_out")
    if harness.is_file():
        shutil.copyfile(harness, partial / HARNESS_NAME)
        _write_point("materialize:harness_copied")
    digest = manifest_digest(tree_manifest(partial))
    if slot.exists():
        os.rename(slot, retired)
        _write_point("materialize:old_retired")
    os.rename(partial, slot)
    _write_point("materialize:renamed")
    _remove(retired)
    _write_point("materialize:retired_removed")
    return digest


# ---------------------------------------------------------------- the live record


@dataclass(frozen=True)
class LiveSlot:
    """Which slot runs, the commit it holds and the digest of its manifest."""

    slot: str
    commit: str
    manifest: str

    @classmethod
    def from_json(cls, data: object) -> LiveSlot | None:
        """The record in data, or None when it is not a well-formed one."""
        if not isinstance(data, dict):
            return None
        slot, commit, manifest = data.get("slot"), data.get("commit"), data.get("manifest")
        if slot not in SLOT_NAMES or not isinstance(commit, str) or not isinstance(manifest, str):
            return None
        return cls(slot, commit, manifest) if _COMMIT_PATTERN.fullmatch(commit) and _DIGEST_PATTERN.fullmatch(manifest) else None


def _read_json(path: Path) -> object:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def _write_durably(path: Path, data: object, point: str) -> Path:
    """data as JSON in a temporary file beside path, flushed to disk; returns the temporary file."""
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8") as handle:
        json.dump(data, handle, indent=1)
        handle.flush()
        os.fsync(handle.fileno())
    _write_point(point)
    return temporary


class LiveRecord:
    """state/selfapply/live.json and the record it replaced, live.json.prev."""

    def __init__(self, path: Path) -> None:
        self.path = path
        self.previous_path = path.with_name(path.name + ".prev")

    def read(self) -> LiveSlot | None:
        return LiveSlot.from_json(_read_json(self.path))

    def previous(self) -> LiveSlot | None:
        return LiveSlot.from_json(_read_json(self.previous_path))

    def watch(self) -> dict[str, object] | None:
        """The watch block of the applied change under watch (P6): proposal, applied_wake, window, previous and what
        the watcher measures against; None when nothing is watched."""
        data = _read_json(self.path)
        watch = data.get("watch") if isinstance(data, dict) else None
        return watch if isinstance(watch, dict) and isinstance(watch.get("proposal"), str) else None

    def write(self, live: LiveSlot, watch: dict[str, object] | None = None) -> None:
        """Put live (with the watch block, when one is given) in place by os.replace, last; the record it replaces
        becomes live.json.prev."""
        data: dict[str, object] = {"slot": live.slot, "commit": live.commit, "manifest": live.manifest}
        temporary = _write_durably(self.path, data | ({"watch": watch} if watch else {}), "live:temp_written")
        if self.path.exists():
            os.replace(self.path, self.previous_path)
            _write_point("live:old_kept")
        os.replace(temporary, self.path)
        _write_point("live:replaced")

    def drop_watch(self) -> None:
        """live.json without its watch block, replaced in place: live.json.prev stays the record before the apply."""
        data = _read_json(self.path)
        if isinstance(data, dict) and "watch" in data:
            kept = {key: value for key, value in data.items() if key != "watch"}
            os.replace(_write_durably(self.path, kept, "live:watch_dropping"), self.path)


# ---------------------------------------------------------------- seed import and reconcile


def import_seed(paths: Paths, repo: CortexRepo) -> dict[str, object]:
    """Setup's step (idempotent): the seed becomes a commit on upstream (only when it changed) and is materialized into
    the seed slot (only when that slot is stale or altered). The first time, main starts at it and slot A goes live
    with it. Raises CortexError when the seed or the history cannot be used."""
    if not paths.cortex_seed.is_dir():
        raise CortexError(f"the cortex seed {paths.cortex_seed} is missing. Deploy the whole core/ folder and run setup again.")
    if not repo.exists():
        repo.init()
        _write_point("seed:repo_made")
    upstream = _commit_seed(paths, repo)
    if repo.head(MAIN) is None:
        repo.set_branch(MAIN, upstream)
        _write_point("seed:main_set")
    refreshed = _refresh_seed_slot(paths, repo, upstream)
    live = _first_live(paths, repo)
    return {"upstream": upstream, "seed_slot": "refreshed" if refreshed else "kept", "live": live.slot if live else None}


def _commit_seed(paths: Paths, repo: CortexRepo) -> str:
    head = repo.head(UPSTREAM)
    if head is not None and repo.tree_id(head) == repo.tree_of(paths.cortex_seed):
        return head
    commit = repo.commit_tree(paths.cortex_seed, UPSTREAM, "seed from core/cortex_seed")
    _write_point("seed:committed")
    return commit


def _seed_record(paths: Paths) -> dict[str, object]:
    data = _read_json(paths.seed_imported)
    return data if isinstance(data, dict) else {}


def _refresh_seed_slot(paths: Paths, repo: CortexRepo, upstream: str) -> bool:
    """Materialize upstream into the seed slot unless it already holds exactly that (and the same harness)."""
    record, harness, slot = _seed_record(paths), _harness_digest(paths.cortex_harness), paths.cortex_slots / SEED_SLOT
    if (record.get("commit"), record.get("harness")) == (upstream, harness) and record.get("manifest") == manifest_digest(tree_manifest(slot)):
        return False
    digest = materialize(repo, upstream, slot, paths.cortex_harness)
    os.replace(_write_durably(paths.seed_imported, {"commit": upstream, "harness": harness, "manifest": digest}, "seed:record_written"), paths.seed_imported)
    _write_point("seed:recorded")
    live = LiveRecord(paths.live_record)
    current = live.read()
    if current is not None and current.slot == SEED_SLOT:
        live.write(LiveSlot(SEED_SLOT, upstream, digest))
    return True


def _first_live(paths: Paths, repo: CortexRepo) -> LiveSlot | None:
    """Slot A goes live with main when there never was a live record (neither live.json nor live.json.prev exists)."""
    live = LiveRecord(paths.live_record)
    if live.path.exists() or live.previous_path.exists():
        return live.read()
    main = repo.head(MAIN)
    if main is None:
        raise CortexError(f"the cortex history {paths.cortex_git} has no main branch. Move it aside and run setup again.")
    first = LiveSlot(FIRST_SLOT, main, materialize(repo, main, paths.cortex_slots / FIRST_SLOT, paths.cortex_harness))
    live.write(first)
    return first


@dataclass(frozen=True)
class ReconcileReport:
    """The slot that is live after reconcile_at_start, its commit, and what had to be repaired (empty: nothing)."""

    slot: str
    commit: str
    repaired: tuple[str, ...]


def reconcile_at_start(paths: Paths, repo: CortexRepo) -> ReconcileReport:
    """End with one live slot whose files match its manifest, whatever a crash left behind: half-written slots are
    deleted, an unfinished seed import is finished, then the live record, the previous record and the seed slot are
    tried in turn, a slot whose files changed rebuilt from its commit. Raises CortexError when none can be used."""
    repaired = _clear_leftovers(paths.cortex_slots)
    import_seed(paths, repo)
    record = LiveRecord(paths.live_record)
    seed = _seed_record(paths)
    candidates = (("live record", record.read()), ("previous live record", record.previous()),
                  ("seed slot", LiveSlot.from_json(seed | {"slot": SEED_SLOT})))
    for source, candidate in candidates:
        if candidate is None:
            repaired.append(f"the {source} is missing or unreadable")
            continue
        sound = _sound(paths, repo, candidate, repaired)
        if sound is None:
            continue
        if sound != record.read():
            record.write(sound, record.watch())  # a watch survives restarts; the boot guard judges a slot that changed
        return ReconcileReport(sound.slot, sound.commit, tuple(repaired))
    raise CortexError(f"no cortex slot could be made sound ({'; '.join(repaired)}). Move {paths.cortex_git} and "
                      f"{paths.selfapply} aside and run setup again: the seed is imported anew.")


def _clear_leftovers(slots: Path) -> list[str]:
    """Delete every half-written (.partial) or replaced (.retired) slot a crash left in cortex/slots/."""
    left = [entry for entry in slots.iterdir() if entry.name.endswith((PARTIAL, RETIRED))] if slots.is_dir() else []
    for entry in left:
        _remove(entry)
    return [f"{entry.name} was left by an interrupted write and deleted" for entry in left]


def _sound(paths: Paths, repo: CortexRepo, live: LiveSlot, repaired: list[str]) -> LiveSlot | None:
    """live when its slot matches its manifest; else the slot rebuilt from its commit; None when the commit is gone."""
    folder = paths.cortex_slots / live.slot
    if manifest_digest(tree_manifest(folder)) == live.manifest:
        return live
    if not repo.has_commit(live.commit):
        repaired.append(f"slot {live.slot} does not match its manifest and its commit {live.commit} is not in the history")
        return None
    repaired.append(f"slot {live.slot} did not match its manifest and was rebuilt from {live.commit}")
    return LiveSlot(live.slot, live.commit, materialize(repo, live.commit, folder, paths.cortex_harness))


def cortex_repo(paths: Paths, settings: Settings) -> CortexRepo:
    """The cortex history in state/cortex.git, with the git the body uses."""
    return CortexRepo(resolve_git(settings.external.git_exe), paths.cortex_git)


# ---------------------------------------------------------------- what a proposal may hold (P0, P2)


class DeskRefused(Exception):
    """A call of the organism's core tools that it must change; the message says what is wrong and how to fix it."""


class ProposalRefused(DeskRefused):
    """P0 refused a proposal; every reason says what is wrong and how to fix it. Nothing was queued."""

    def __init__(self, reasons: Sequence[str]) -> None:
        self.reasons = list(reasons)
        super().__init__("the core change was refused and nothing was queued:\n" + "\n".join(f"- {reason}" for reason in self.reasons))


def path_problem(relative: object) -> str | None:
    """Why a path of a proposal is not a plain path inside the tree, or None."""
    if not isinstance(relative, str) or not relative:
        return "a file has no name; name every file by its path inside work/cortex/"
    parts = relative.split("/")
    if "\\" in relative or ":" in relative or relative.startswith("/") or any(part in ("", ".", "..") for part in parts):
        return f"{relative} leads outside the tree or is not a plain path; name files inside work/cortex/ by plain relative paths"
    problem = next((found for found in map(name_problem, parts) if found), None)
    return f"{relative} has {problem}; rename it" if problem else None


def kind_problem(relative: str) -> str | None:
    """Why a changed path is not a kind of file a cortex change may touch, or None."""
    parts = relative.split("/")
    name = parts[-1]
    python = name.endswith(".py") and name[:-3].isidentifier()
    allowed = (relative == MANIFEST_NAME
               or (len(parts) == 2 and parts[0] == POLICIES and python)
               or (len(parts) == 2 and parts[0] == TESTS and python and name.startswith("test_"))
               or (len(parts) == 3 and parts[:2] == [TESTS, "fixtures"] and name.endswith(".json"))
               or (len(parts) >= 2 and parts[0] == TEXTS and name.endswith(".md")))
    return None if allowed else (f"{relative} is not a kind of file a cortex change may touch; only {KINDS_HELP} may change. "
                                 "Remove it, or move what it holds into one of those")


def _is_test_file(relative: str) -> bool:
    return relative.startswith(f"{TESTS}/test_") and relative.endswith(".py") and relative.count("/") == 1


def _manifest_hooks(text: str | None) -> dict[str, object] | None:
    """The "hooks" object of a MANIFEST.json text, or None when it is not one."""
    try:
        data = json.loads(text or "")
    except ValueError:
        return None
    hooks = data.get("hooks") if isinstance(data, dict) else None
    return hooks if isinstance(hooks, dict) else None


def _tree_files(folder: Path) -> list[str]:
    """Every plain file under a kernel-made folder, by relative path with /; caches and links left out."""
    found: list[str] = []
    for current, folders, files in os.walk(folder):
        base = Path(current)
        folders[:] = sorted(name for name in folders if name not in SKIPPED_FOLDERS and not is_reparse_point(base / name))
        found += [(base / name).relative_to(folder).as_posix() for name in files if not is_reparse_point(base / name)]
    return sorted(found)


# ---------------------------------------------------------------- the organism's working copy (read for P0)


LINK_PROBLEM = "is a link (a junction or symbolic link), which the core never follows; replace it with a plain file or folder"


def open_in_body(body: Path, names: Sequence[str], *, create: bool = False) -> winproc.RawHandle:
    """The folder body/<names...>, each component opened by handle relative to the one before it, so the organism
    (which runs alongside the core) cannot swap any of them for a link that leads the core out of the body. Raises
    winproc.NotAFolder when one is a link or a file, OSError when one cannot be opened."""
    with winproc.open_folder(raw_path(body)) as root:
        return winproc.open_inside(root, names, create=create)


def clear_checkout(body: Path) -> None:
    """Delete the organism's working copy (body/work/cortex/) through the handle-pinned remover: each folder is opened
    by handle and emptied relative to it, a link is removed as a link and never descended through. Raises
    winproc.NotAFolder when work/ is a link or a file, OSError when something cannot be deleted."""
    *holders, name = CHECKOUT_PATH.split("/")
    with open_in_body(body, holders) as holder:
        winproc.delete_tree(f"{holder.raw}\\{name}", parent=holder)


class _CopyWalk:
    """One walk of the organism's working copy in its body, every folder held open by handle while its entries are
    read relative to it (winproc.PinnedWalk), so no swap meanwhile can lead the read out of the body. A link, a file
    with another name, a hidden data stream or a name git cannot store is refused and never followed; the walk stops
    at the caps."""

    def __init__(self, root: winproc.RawHandle) -> None:
        self._walk = winproc.PinnedWalk(winproc.folder_frame("", root))
        self.files: dict[str, bytes] = {}
        self.problems: list[str] = []
        self._bytes = 0

    def run(self) -> _CopyWalk:
        try:
            for frame, entry in self._walk:
                if entry is None:
                    self._leave(frame)
                elif self._full():
                    break
                else:
                    self._entry(frame, entry)
        finally:
            self._walk.close()
        return self

    def _full(self) -> bool:
        return len(self.files) > MAX_TREE_FILES or self._bytes > MAX_TREE_BYTES

    def _leave(self, frame: winproc.Frame) -> None:
        frame.folder.close()
        if frame.error is not None:
            self.problems.append(f"{frame.relative or CHECKOUT_PATH + '/'} cannot be listed ({frame.error}); make it a plain folder you can list")

    def _entry(self, frame: winproc.Frame, entry: winproc.RawEntry) -> None:
        relative = frame.relative + entry.name
        if entry.is_link:
            self.problems.append(f"{relative} {LINK_PROBLEM}")
            return
        if entry.is_folder and entry.name in SKIPPED_FOLDERS:
            return
        problem = name_problem(entry.name)
        if problem:
            self.problems.append(f"{relative} has {problem}; rename it")
        elif entry.is_folder:
            self._enter(frame, entry.name, relative)
        elif entry.size > MAX_FILE_BYTES:
            self.problems.append(f"{relative} is {entry.size} bytes, over the limit of {MAX_FILE_BYTES} bytes for one file; split it or make it smaller")
        else:
            self._file(frame.folder, entry.name, relative)

    def _enter(self, frame: winproc.Frame, name: str, relative: str) -> None:
        try:
            folder = winproc.open_folder(f"{frame.raw}\\{name}", parent=frame.folder)
        except winproc.NotAFolder:
            self.problems.append(f"{relative} {LINK_PROBLEM}")
            return
        except OSError as error:
            self.problems.append(f"{relative}/ cannot be listed ({error}); make it a plain folder you can list")
            return
        self._walk.enter(winproc.folder_frame(relative + "/", folder))

    def _file(self, folder: winproc.RawHandle, name: str, relative: str) -> None:
        try:
            with winproc.open_to_read(folder, name) as opened:
                problem = _opened_file_problem(opened)
                data = b"" if problem else winproc.read_content(opened, MAX_FILE_BYTES + 1)
        except OSError as error:
            self.problems.append(f"{relative} cannot be read ({error}); make it a plain file of your body")
            return
        if problem or len(data) > MAX_FILE_BYTES:
            self.problems.append(f"{relative} {problem or f'is over the limit of {MAX_FILE_BYTES} bytes for one file; make it smaller'}")
            return
        self.files[relative] = data
        self._bytes += len(data)
        if len(self.files) > MAX_TREE_FILES:
            self.problems.append(f"{CHECKOUT_PATH}/ holds more than {MAX_TREE_FILES} files; delete what the change does not need")
        elif self._bytes > MAX_TREE_BYTES:
            self.problems.append(f"{CHECKOUT_PATH}/ holds more than {MAX_TREE_BYTES} bytes; delete what the change does not need")


def _opened_file_problem(opened: winproc.RawHandle) -> str | None:
    """What makes a file opened as itself unfit to read into a proposal, or None."""
    facts = winproc.entry_facts(opened)
    if facts.is_link:
        return LINK_PROBLEM
    if facts.links > 1:
        return "has more than one name (a hard link); copy its content into a new file and delete the old one"
    streams = [name for name, _ in winproc.stream_sizes(opened) if name != CONTENT_STREAM]
    if streams:
        return f"carries a hidden data stream ({', '.join(streams)}); copy its content into a new file and delete the old one"
    return None


def read_working_copy(body: Path) -> tuple[dict[str, bytes], list[str]]:
    """Every file of the organism's working copy (body/work/cortex/) by relative path with /, and what is wrong with
    it. Each folder is opened by handle from the body down and read relative to that handle (_CopyWalk)."""
    try:
        root = open_in_body(body, CHECKOUT_PATH.split("/"))
    except winproc.NotAFolder:
        return {}, [f"{CHECKOUT_PATH}/ or a folder above it is a link or a file, which the core never follows; delete it and call cortex_checkout"]
    except FileNotFoundError:
        return {}, [f"{CHECKOUT_PATH}/ does not exist; call cortex_checkout, edit {CHECKOUT_PATH}/, then propose_core_change"]
    except OSError as error:
        return {}, [f"{CHECKOUT_PATH}/ cannot be opened ({error}); make it a plain folder of your body and call cortex_checkout"]
    with root:
        walk = _CopyWalk(root).run()
    return walk.files, walk.problems


# ---------------------------------------------------------------- the kernel's source, for reading (core_source)


def core_source_files(paths: Paths) -> list[str]:
    """What core_source shows, relative to the project with /: core/*.py and core/*.md, everything under
    core/cortex_seed/ but caches, DESIGN.md and LEDGER.md. Never core/world/, the exams or core/config.json."""
    with os.scandir(paths.core) as scan:
        found = [f"core/{entry.name}" for entry in scan if entry.is_file(follow_symlinks=False) and entry.name.endswith((".py", ".md"))]
    found += [f"core/cortex_seed/{relative}" for relative in _tree_files(paths.cortex_seed)]
    found += [name for name in CORE_SOURCE_ROOT_FILES if (paths.root / name).is_file()]
    return sorted(name for name in found if name not in CORE_SOURCE_HIDDEN)


def read_core_source(paths: Paths, path: str) -> str:
    """The text of one file core_source_files lists; DeskRefused for anything else."""
    wanted = path.strip().replace("\\", "/")
    if wanted not in core_source_files(paths):
        raise DeskRefused(f"{path!r} is not core source you may read. Call core_source with no path to list what you may read "
                          "(core/*.py, core/*.md, core/cortex_seed/, DESIGN.md and LEDGER.md).")
    return (paths.root / wanted).read_text(encoding="utf-8", errors="replace")


# ---------------------------------------------------------------- P2: static checks of a candidate (nothing runs)


def static_problems(folder: Path, changes: Sequence[tuple[str, str]], frozen: dict[str, str], retired: Sequence[str]) -> list[str]:
    """Everything wrong with the candidate tree in folder that shows without running it: changed files of a kind a
    change may not touch, files that do not compile or are not valid JSON or UTF-8, imports from outside the standard
    library and the tree or of forbidden modules, a MANIFEST.json that does not match the kernel's hooks, and frozen
    tests that are gone or changed without being retired."""
    files = [relative for relative in _tree_files(folder) if relative != HARNESS_NAME]
    modules = {POLICIES, TESTS} | {Path(relative).stem for relative in files if relative.startswith(f"{TESTS}/") and relative.endswith(".py")}
    problems = [problem for _, path in changes if (problem := kind_problem(path))]
    for relative in files:
        problems += _file_problems((folder / relative).read_bytes(), relative, modules)
    problems += _manifest_entry_problems(folder)
    problems += [f"the frozen test {path} is missing or changed in the candidate; keep it as it is, or name it in retire and add a "
                 "test that replaces it" for path, digest in frozen.items()
                 if path not in retired and ((folder / path).is_file() and _file_sha256(folder / path)) != digest]
    return problems


def _file_problems(data: bytes, relative: str, modules: set[str]) -> list[str]:
    try:
        text = data.decode("utf-8")
        if relative.endswith(".json"):
            json.loads(text)
    except (UnicodeDecodeError, ValueError) as error:
        return [f"{relative} is not valid {'JSON in ' if relative.endswith('.json') else ''}UTF-8 ({error}); fix it"]
    if not relative.endswith(".py"):
        return []
    try:
        tree = ast.parse(text, filename=relative)
    except (SyntaxError, ValueError) as error:
        return [f"{relative} does not compile ({error}); fix it and run the tests of work/cortex/ before you propose"]
    is_policy = relative.startswith(f"{POLICIES}/")
    forbidden = POLICY_FORBIDDEN if is_policy else TEST_FORBIDDEN
    problems = [problem for name in _imported(tree) if (problem := _import_problem(relative, name, modules, forbidden))]
    return problems + (_policy_reach_problems(tree, relative) if is_policy else [])


def _policy_reach_problems(tree: ast.AST, relative: str) -> list[str]:
    """Defence in depth behind the container: every way a policy reaches past its JSON input without an import
    statement (POLICY_BUILTINS_FORBIDDEN, a dunder, format or format_map, a dunder in a match pattern or a string)."""
    return [f"{relative} line {node.lineno} {reach}, which a policy (a pure function of its JSON input) may not; remove it"
            for node in ast.walk(tree) if (reach := _policy_reach(node))]


def _policy_reach(node: ast.AST) -> str | None:
    if isinstance(node, ast.Name) and (node.id in POLICY_BUILTINS_FORBIDDEN or _is_dunder(node.id)):
        return f"uses {node.id}"
    if isinstance(node, ast.Attribute) and (_is_dunder(node.attr) or node.attr in POLICY_ATTRIBUTES_FORBIDDEN):
        return f"reaches the attribute {node.attr}" + (" (use an f-string)" if node.attr in POLICY_ATTRIBUTES_FORBIDDEN else "")
    if isinstance(node, ast.MatchClass) and (dunders := [name for name in node.kwd_attrs if _is_dunder(name)]):
        return f"reaches the attribute {', '.join(dunders)} in a match pattern"
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        dunders = [found for found in _DUNDER_TEXT.findall(node.value) if _is_dunder(found)]
        return f"writes {', '.join(dunders)} in a string" if dunders else None
    return None


def _is_dunder(name: str) -> bool:
    return len(name) > 4 and name.startswith("__") and name.endswith("__") and name not in POLICY_DUNDERS_ALLOWED


def _imported(tree: ast.AST) -> list[str]:
    """Every module a file imports by name; a call of __import__ counts as importing "__import__"."""
    names: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names += [alias.name for alias in node.names]
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.append(node.module)
        elif isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "__import__":
            names.append("__import__")
    return names


def _import_problem(relative: str, name: str, modules: set[str], forbidden: frozenset[str]) -> str | None:
    top = name.split(".")[0]
    if top in modules:
        return None
    is_policy = relative.startswith(f"{POLICIES}/")
    if is_policy and top not in POLICY_MODULES_ALLOWED:
        allowed = ", ".join(sorted(POLICY_MODULES_ALLOWED))
        return f"{relative} imports {name}, which a policy (a pure function of its JSON input) may not use; it may import only {allowed}"
    if top in forbidden or top == "__import__":
        kind = "a policy (a pure function of its JSON input)" if is_policy else "cortex code"
        return f"{relative} imports {name}, which {kind} may not use; remove it"
    if top in sys.stdlib_module_names:
        return None
    return f"{relative} imports {name}, which is neither the standard library nor part of the tree; remove it (the containers hold nothing else)"


def _manifest_entry_problems(folder: Path) -> list[str]:
    """_manifest_problems of the candidate's MANIFEST.json, then each known hook's entry against the tree."""
    manifest = folder / MANIFEST_NAME
    text = manifest.read_text(encoding="utf-8", errors="replace") if manifest.is_file() else None
    problems = _manifest_problems(text, None)
    hooks = _manifest_hooks(text) or {}
    return problems + [problem for name, entry in hooks.items() if name in HOOKS for problem in _hook_entry_problems(folder, HOOKS[name], entry)]


def _hook_entry_problems(folder: Path, spec: HookSpec, entry: object) -> list[str]:
    name = spec.name
    if not isinstance(entry, dict):
        return [f"the {MANIFEST_NAME} entry of {name} must be an object with module, function and interface"]
    module, function, interface = entry.get("module"), entry.get("function"), entry.get("interface")
    problems = []
    if isinstance(interface, bool) or interface != spec.interface:
        problems.append(f"{MANIFEST_NAME} gives {name} the interface {interface!r}; the kernel speaks interface {spec.interface}: set it")
    parts = module.split(".") if isinstance(module, str) else []
    if len(parts) != 2 or parts[0] != POLICIES or not parts[1].isidentifier():
        return [*problems, f"the module of {name} must be {POLICIES}.<name> (the file {POLICIES}/<name>.py), not {module!r}"]
    if not isinstance(function, str) or function not in _top_functions(folder / POLICIES / f"{parts[1]}.py"):
        problems.append(f"{POLICIES}/{parts[1]}.py has no top-level function {function!r} for {name}; name the function that answers it")
    return problems


def _top_functions(source: Path) -> set[str]:
    try:
        tree = ast.parse(source.read_text(encoding="utf-8"))
    except (OSError, SyntaxError, ValueError):
        return set()
    return {node.name for node in tree.body if isinstance(node, ast.FunctionDef)}


# ---------------------------------------------------------------- P0: intake checks of a proposal


@dataclass(frozen=True)
class ProposalRequest:
    """What the organism says about its change (propose_core_change)."""

    title: str
    why: str
    expected_effect: str
    retire: tuple[str, ...] = ()


def _request_problems(request: ProposalRequest) -> list[str]:
    problems = [f"{name} is empty; say in a sentence {meaning}" for name, value, meaning in (
        ("title", request.title, "what the change is"), ("why", request.why, "what was wrong"),
        ("expected_effect", request.expected_effect, "what should go better"),
    ) if not value.strip()]
    if len(request.title) > TITLE_CHARS:
        problems.append(f"the title is {len(request.title)} characters; keep it under {TITLE_CHARS}")
    problems += [f"{name} is {len(value)} characters; keep it under {TEXT_CHARS}" for name, value in (
        ("why", request.why), ("expected_effect", request.expected_effect)) if len(value) > TEXT_CHARS]
    return problems


def _shape_problems(files: dict[str, bytes], harness: bytes | None) -> list[str]:
    """Problems of the files themselves: paths, sizes, counts, and a harness that is not the kernel's."""
    problems = [problem for relative in files if (problem := path_problem(relative))]
    problems += [f"{relative} is {len(data)} bytes, over the limit of {MAX_FILE_BYTES} bytes for one file; split it or make it smaller"
                 for relative, data in files.items() if len(data) > MAX_FILE_BYTES]
    if len(files) > MAX_TREE_FILES:
        problems.append(f"the tree holds more than {MAX_TREE_FILES} files; delete what the change does not need")
    if HARNESS_NAME in files and files[HARNESS_NAME] != harness:
        problems.append(f"{HARNESS_NAME} was changed; it is the kernel's and no change may touch it: copy it back from a fresh "
                        "cortex_checkout (or delete it from the working copy)")
    return problems


def _size_problems(changed_files: int, changed_lines: int, lines_cap: int = MAX_CHANGED_LINES) -> list[str]:
    """Too many changed files, or more changed lines than the cap the rates allow now (Rates.lines_cap)."""
    problems = []
    if changed_files > MAX_CHANGED_FILES:
        problems.append(f"it changes {changed_files} files, over the limit of {MAX_CHANGED_FILES} files; split it into smaller proposals")
    if changed_lines > lines_cap:
        problems.append(f"it changes {changed_lines} lines, over the limit of {lines_cap} changed lines; split it into smaller proposals")
    return problems


def _manifest_problems(new_text: str | None, base_text: str | None) -> list[str]:
    """A MANIFEST.json that is not one, names a hook the kernel does not know, or drops one base_text names."""
    hooks = _manifest_hooks(new_text)
    if hooks is None:
        return [f'{MANIFEST_NAME} must be a JSON object with a "hooks" object; fix it, or copy it back from a fresh cortex_checkout']
    problems = [f"{MANIFEST_NAME} names the hook {name!r}, which the kernel does not know; use only the kernel's hooks: {', '.join(HOOKS)}"
                for name in hooks if name not in HOOKS]
    return problems + [f"{MANIFEST_NAME} drops the hook {name!r}, which the live cortex answers; keep it (point it at another function "
                       "if you must)" for name in (_manifest_hooks(base_text) or {}) if name not in hooks]


def _test_problems(changes: Sequence[tuple[str, str]], retire: Sequence[str], frozen: dict[str, str]) -> list[str]:
    """A policy change needs a new or changed test; frozen tests stay unless retired (at most MAX_RETIRED), each
    retired one replaced by a new test."""
    changed = {path: status for status, path in changes}
    policies = [path for path in changed if path.startswith(f"{POLICIES}/")]
    problems = []
    if policies and not any(_is_test_file(path) and status != "D" for path, status in changed.items()):
        problems.append(f"it changes {', '.join(policies)} but adds or changes no test: add a tests/test_*.py that fails before "
                        "your change and passes after it")
    if len(retire) > MAX_RETIRED:
        problems.append(f"it retires {len(retire)} tests; retire at most {MAX_RETIRED} frozen tests in one change")
    problems += [f"{path} is not a frozen test, so there is nothing to retire; drop it from retire" for path in retire if path not in frozen]
    problems += [f"{path} is a frozen test (it guards an applied change) and this change {'deletes' if status == 'D' else 'changes'} it; "
                 "keep it as it is, or name it in retire and add a new test that replaces it"
                 for path, status in changed.items() if path in frozen and path not in retire]
    added = sum(1 for path, status in changed.items() if status == "A" and _is_test_file(path))
    retired = [path for path in retire if path in frozen]
    if retired and added < len(retired):
        problems.append(f"it retires {len(retired)} frozen tests but adds {added} new tests; add one new tests/test_*.py for each one it retires")
    return problems


# ---------------------------------------------------------------- P3: what runs a candidate (core.sandbox.Sandbox)


class CortexRun(Protocol):
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool


class CortexWorkerPort(Protocol):
    def ask(self, line: str, timeout_s: float) -> str: ...

    def close(self) -> None: ...


@runtime_checkable
class CortexRunner(Protocol):
    """The part of core.sandbox.Sandbox that runs a candidate as the `cortex_test` container."""

    def run_cortex(self, tree: Path, script_rel: str, args: Sequence[str], timeout_s: float, stdin_text: str = "", *,
                   test: bool) -> CortexRun: ...

    def start_cortex_worker(self, tree: Path, script_rel: str, *, test: bool = False) -> CortexWorkerPort: ...


@dataclass(frozen=True)
class StageOutcome:
    """What one stage found: passed or not, why, the output that shows it, and whether it was cut short (the runner
    stopping, or a stage that could not run): then the proposal stays at its stage and the stage runs again. waiting:
    the stage is not done yet and is looked at again in the next gap (a suite still running, an apply the rates hold)."""

    passed: bool
    reason: str
    output: str = ""
    interrupted: bool = False
    waiting: bool = False


class _NoAnswer(Exception):
    """A candidate's worker gave no usable answer; the message says which hook and why."""


class _FixtureCheck:
    """Asks a candidate's worker every kernel fixture of a hook: once untimed to start it, then each answer timed
    against the hook's deadline, admitted by the contract, held to the fixture's expectations, and asked twice when the
    hook must be deterministic."""

    def __init__(self, worker: CortexWorkerPort) -> None:
        self._worker = worker
        self._asked = 0
        self.log: list[str] = []

    def close(self) -> None:
        self._worker.close()

    def hook(self, spec: HookSpec) -> str:
        """Why the hook fails its fixtures, or "" when it answers every one well."""
        try:
            fixtures = load_fixtures(spec.name)
            self._answer(spec.name, fixtures[0].input, WARMUP_S, "the start-up allowance")
            return next((problem for fixture in fixtures if (problem := self._fixture(spec, fixture))), "")
        except ContractError as error:
            return f"the kernel holds no usable fixtures for {spec.name} ({error}), so the hook cannot be proven"
        except _NoAnswer as error:
            return str(error)

    def _fixture(self, spec: HookSpec, fixture: Fixture) -> str:
        where = f"{spec.name} on the fixture {fixture.name}"
        output, seconds = self._answer(spec.name, fixture.input, spec.deadline_s, "its deadline")
        self.log.append(f"{where}: {seconds:.3f} s, answered {json.dumps(output)[:500]}")
        if seconds > spec.deadline_s:
            return f"{where} took {seconds:.2f} s, over its deadline of {spec.deadline_s:g} s"
        answer, fault = spec.admit(output, fixture.input)
        if fault:
            return f"{where}: {fault}"
        problems = expectation_problems(answer, fixture.expect)
        if problems:
            return f"{where} misses what the fixture expects: {'; '.join(problems)}"
        again = self._answer(spec.name, fixture.input, spec.deadline_s, "its deadline")[0] if spec.deterministic else output
        if again != output:
            return (f"{where} answered the same input differently twice ({json.dumps(output)[:200]}, then {json.dumps(again)[:200]}); "
                    f"{spec.name} must be deterministic")
        return ""

    def _answer(self, hook: str, payload: object, timeout_s: float, limit: str) -> tuple[object, float]:
        self._asked += 1
        line = json.dumps({"id": self._asked, "hook": hook, "input": payload}, ensure_ascii=True)
        started = time.monotonic()
        try:
            text = self._worker.ask(line, timeout_s)
        except SandboxError as error:
            raise _NoAnswer(f"{hook} gave no answer within {timeout_s:g} s, {limit} ({error})") from error
        seconds = time.monotonic() - started
        try:
            answer = json.loads(text)
        except ValueError as error:
            raise _NoAnswer(f"{hook} answered with a line that is not JSON: {text[:300]}") from error
        if not isinstance(answer, dict) or answer.get("ok") is not True:
            reason = answer.get("error") if isinstance(answer, dict) else answer
            raise _NoAnswer(f"{hook} failed: {str(reason)[:OUTPUT_TAIL]}")
        return answer.get("output"), seconds


def _run_text(result: CortexRun) -> str:
    status = "timed out (its whole tree was ended)" if result.timed_out else f"exit code {result.exit_code}"
    return f"{status}\n--- stdout ---\n{result.stdout}\n--- stderr ---\n{result.stderr}"


def _tests_report(stdout: str) -> dict[str, object] | None:
    """The harness's tests result (its last output line), or None when there is none."""
    lines = [line for line in stdout.splitlines() if line.strip()]
    try:
        report = json.loads(lines[-1]) if lines else None
    except ValueError:
        return None
    return report if isinstance(report, dict) and report.get("mode") == "tests" else None


def _call_timeout(deadline: float) -> float:
    return max(1.0, min(CALL_CAP_S, deadline - time.monotonic()))


# ---------------------------------------------------------------- P4: the full kernel suite, in a child of its own


SuiteCommand = Callable[[str], list[str]]  # proposal id -> the argv of the suite child


class SuiteRun:
    """One P4 child in flight: its process tree, born in a job of its own (memory capped at selfapply.suite_ram_mb,
    SUITE_PROCESSES processes, idle priority, ended when the core closes it or exits), and how long it may take."""

    def __init__(self, process: winproc.ContainedProcess, timeout_s: float) -> None:
        self._process = process
        self.timeout_s = timeout_s
        self._started = time.monotonic()

    @property
    def pid(self) -> int:
        return self._process.pid

    @property
    def seconds(self) -> float:
        return time.monotonic() - self._started

    def exit_code(self) -> int | None:
        """The child's exit code, or None while it runs."""
        return self._process.wait(0)

    def limits_hit(self) -> list[str]:
        return self._process.limits_hit()

    def end(self) -> None:
        """End the whole tree at once (a no-op once it ended) and let go of it."""
        self._process.close()


_SUITES: dict[str, SuiteRun] = {}
_SUITES_LOCK = threading.Lock()


def end_suites() -> int:
    """End every suite child this core started (the runner calls it when it stops); returns how many there were."""
    with _SUITES_LOCK:
        runs = list(_SUITES.values())
        _SUITES.clear()
    for run in runs:
        run.end()
    return len(runs)


def _suite_of(proposal_id: str) -> SuiteRun | None:
    with _SUITES_LOCK:
        return _SUITES.get(proposal_id)


def _forget_suite(proposal_id: str) -> None:
    with _SUITES_LOCK:
        _SUITES.pop(proposal_id, None)


def _suite_env() -> dict[str, str]:
    """SUITE_ENV_KEPT of the core's environment and the suite mark, nothing else: no secret the core holds and nothing
    that steers Python from outside reaches the suite."""
    kept = {name.upper(): value for name, value in os.environ.items() if name.upper() in SUITE_ENV_KEPT}
    return kept | {SUITE_ENV_MARK: "1"}


def start_suite(argv: list[str], cwd: Path, log_path: Path, ram_mb: int, timeout_s: float) -> SuiteRun:
    """Start argv in a job of its own with its output appended to log_path. Raises SandboxError or OSError."""
    log_path.parent.mkdir(parents=True, exist_ok=True)
    with log_path.open("ab") as output, open(os.devnull, "rb") as nothing:
        output.write(f"===== {SUITE_MARK} {_now_text(time.time())}: {subprocess.list2cmdline(argv)}\n".encode("utf-8"))
        output.flush()
        handles = winproc.StdHandles(msvcrt.get_osfhandle(nothing.fileno()), msvcrt.get_osfhandle(output.fileno()),
                                     msvcrt.get_osfhandle(output.fileno()))
        limits = winproc.JobLimits(ram_mb, ram_mb, SUITE_PROCESSES)
        process = winproc.spawn_alone(winproc.JobLaunch(argv, cwd, _suite_env(), handles, limits))
    return SuiteRun(process, timeout_s)


def suite_timeout(measured: Sequence[float]) -> float:
    """2 x the median of the last suite times, bounded SUITE_FLOOR_S to SUITE_CEILING_S; the ceiling until one is measured."""
    recent = [value for value in measured if value > 0][-TIMINGS_KEPT:]
    return min(SUITE_CEILING_S, max(SUITE_FLOOR_S, 2 * statistics.median(recent))) if recent else SUITE_CEILING_S


def suite_output(log_path: Path) -> str:
    """What the last suite attempt printed (after its start mark)."""
    try:
        text = log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    return text[text.rfind(f"===== {SUITE_MARK}"):] if SUITE_MARK in text else text


def failing_tests(output: str) -> list[str]:
    """The FAIL: and ERROR: lines unittest printed, once each."""
    return list(dict.fromkeys(line.strip() for line in output.splitlines() if line.startswith(("FAIL: ", "ERROR: "))))


def project_bytes(paths: Paths) -> int:
    """Bytes of what a suite copy holds (SUITE_COPIED), caches left out."""
    total = 0
    for name in SUITE_COPIED:
        source = paths.root / name
        if source.is_file():
            total += source.stat().st_size
        for current, folders, files in os.walk(source):
            folders[:] = [folder for folder in folders if folder not in SUITE_SKIPPED]
            total += sum((Path(current) / file).stat().st_size for file in files)
    return total


def _copy_project(paths: Paths, target: Path) -> None:
    """core/ (its cortex_seed replaced by the candidate, harness left out), tests/, deploy/ and the scripts into target."""
    skipped = shutil.ignore_patterns(*SUITE_SKIPPED)
    for name in SUITE_COPIED:
        source = paths.root / name
        if source.is_dir():
            shutil.copytree(source, target / name, ignore=skipped)
        elif source.is_file():
            shutil.copyfile(source, target / name)
    seed = target / paths.cortex_seed.relative_to(paths.root)
    _remove(seed)
    shutil.copytree(paths.cortex_candidate / TREE_DIR, seed, ignore=shutil.ignore_patterns(*SUITE_SKIPPED, HARNESS_NAME))
    (target / SUITE_COPY_FILE).write_text("A suite copy made by core.selfapply; its tests keep their data in suite_tmp/.\n", encoding="utf-8")


def run_suite(paths: Paths, proposal_id: str) -> int:
    """The P4 child (runner.py selfapply-suite <id>): the project copied to cortex/suite/<id>/ with the candidate as its
    cortex seed, the whole kernel suite run there (unittest discover), the copy deleted after. Prints what it does; returns
    SUITE_PASSED, SUITE_RED (tests failed) or SUITE_NOT_RUN (the suite could not run: the core's trouble)."""
    if not _ID_PATTERN.fullmatch(proposal_id) or not (paths.cortex_candidate / TREE_DIR).is_dir():
        print(f"no candidate to test for {proposal_id!r}: cortex/candidate/tree is missing", flush=True)
        return SUITE_NOT_RUN
    copy = paths.cortex / SUITE_DIR / proposal_id
    try:
        _remove(copy)
        _copy_project(paths, copy)
        print(f"copied the project to {copy}; running the kernel suite", flush=True)
        code = subprocess.run([sys.executable, "-E", "-s", "-m", "unittest", "discover", "-s", "tests"], cwd=copy,
                              env=_suite_env(), stdin=subprocess.DEVNULL, check=False).returncode
    except (OSError, shutil.Error, subprocess.SubprocessError) as error:
        print(f"the suite could not run: {type(error).__name__}: {error}", flush=True)
        return SUITE_NOT_RUN
    finally:
        _remove(copy)
    return {0: SUITE_PASSED, 1: SUITE_RED}.get(code, SUITE_NOT_RUN)


# ---------------------------------------------------------------- rates, watch, probation (P-41 section 4)


def _bounded_lines(value: float) -> int:
    return int(min(LINES_CEILING, max(LINES_FLOOR, value)))


@dataclass
class Rates:
    """rates.json: applies allowed per 24 hours (ceiling selfapply.max_per_day), the changed-lines cap, the applies of
    the last day by proposal, the last outcomes by proposal, the wake before which nothing is applied after a rollback,
    and the kept change on probation. Every change is recorded once per proposal, so a step repeated after a crash
    counts once."""

    allowance: int = START_ALLOWANCE
    lines_cap: int = MAX_CHANGED_LINES
    applied: dict[str, float] = field(default_factory=dict)
    outcomes: list[list[str]] = field(default_factory=list)
    cooldown_until: int = 0
    probation: dict[str, object] | None = None

    @classmethod
    def load(cls, path: Path) -> Rates:
        data = _read_json(path)
        data = data if isinstance(data, dict) else {}
        applied = data.get("applied") if isinstance(data.get("applied"), dict) else {}
        outcomes = data.get("outcomes") if isinstance(data.get("outcomes"), list) else []
        probation = data.get("probation")
        return cls(_count(data.get("allowance"), START_ALLOWANCE), _bounded_lines(_count(data.get("lines_cap"), MAX_CHANGED_LINES)),
                   {key: float(value) for key, value in applied.items() if isinstance(value, (int, float))},
                   [[str(item) for item in row] for row in outcomes if isinstance(row, list) and len(row) == 2],
                   _count(data.get("cooldown_until"), 0), probation if isinstance(probation, dict) else None)

    def save(self, path: Path) -> None:
        os.replace(_write_durably(path, dataclasses.asdict(self), "rates:written"), path)

    def apply_problem(self, now: float, wake: int, ceiling: int, *, counted: bool = True) -> str | None:
        """Why no change may be applied now, or None. An uncounted change (the builders' seed) waits only for a cooldown."""
        if wake < self.cooldown_until:
            return f"after a rollback nothing is applied before wake {self.cooldown_until} (this is wake {wake})"
        if not counted:
            return None
        recent = [moment for moment in self.applied.values() if now - moment < DAY_S]
        allowance = max(1, min(self.allowance, ceiling))
        if len(recent) >= allowance:
            return f"{len(recent)} changes were applied in the last 24 hours and the allowance is {allowance}; it waits until {_now_text(min(recent) + DAY_S)}"
        return None

    def note_applied(self, proposal_id: str, now: float) -> None:
        self.applied = {key: moment for key, moment in self.applied.items() if now - moment < DAY_S} | {proposal_id: self.applied.get(proposal_id, now)}

    def _note_outcome(self, proposal_id: str, outcome: str) -> bool:
        if any(row[0] == proposal_id and row[1] == outcome for row in self.outcomes):
            return False
        self.outcomes = [*self.outcomes, [proposal_id, outcome]][-OUTCOMES_KEPT:]
        return True

    def note_kept(self, proposal_id: str, probation: dict[str, object]) -> None:
        if self._note_outcome(proposal_id, KEPT):
            self.probation = probation

    def note_rolled_back(self, proposal_id: str, wake: int) -> None:
        """Allowance halved (at least 1), lines cap x0.5, and 2^r wakes without an apply (r = rollbacks of the last 5)."""
        if not self._note_outcome(proposal_id, ROLLED_BACK):
            return
        rollbacks = sum(1 for row in self.outcomes if row[1] == ROLLED_BACK)
        self.allowance = max(1, self.allowance // 2)
        self.lines_cap = _bounded_lines(self.lines_cap * LINES_ROLLBACK_FACTOR)
        self.cooldown_until = wake + min(COOLDOWN_CAP_WAKES, 2 ** rollbacks)

    def note_probation_passed(self, ceiling: int) -> None:
        self.allowance = min(max(1, ceiling), self.allowance + 1)
        self.lines_cap = _bounded_lines(self.lines_cap * LINES_PASS_FACTOR)
        self.probation = None


def _count(value: object, default: int) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else default


def _row_wake(row: dict[str, object]) -> int:
    return _count(row.get("wake"), 0)


def _is_sample(row: dict[str, object]) -> bool:
    """A wake in which the mind wrote tokens: only those say how the cortex did."""
    return _count(row.get("tokens_out"), 0) > 0


def _not_kept(row: dict[str, object]) -> bool:
    """REVERTED, IDLE or FAILED: doing nothing does not count as doing well."""
    return row.get("verdict") in NOT_KEPT_VERDICTS


def not_kept_baseline(rows: Sequence[dict[str, object]], applied_wake: int) -> float:
    """b: the not-kept rate over the last BASELINE_SAMPLES samples up to the apply (0 when there are none)."""
    before = [row for row in rows if _row_wake(row) <= applied_wake and _is_sample(row) and row.get("verdict") != VOIDED][-BASELINE_SAMPLES:]
    return sum(1 for row in before if _not_kept(row)) / len(before) if before else 0.0


@dataclass(frozen=True)
class WatchVerdict:
    """What the watcher found after a wake: why the change goes back ("" when it does not), whether its window ended
    well (kept), and what it measured."""

    rollback: str = ""
    kept: bool = False
    measured: dict[str, object] = field(default_factory=dict)


def _fault_trigger(after: Sequence[dict[str, object]]) -> str:
    faulty = [(_row_wake(row), _count(row.get("cortex_faults"), 0)) for row in after if _count(row.get("cortex_faults"), 0)]
    total = sum(count for _, count in faulty)
    if total >= FALLBACKS_LIMIT:
        return f"the live cortex fell back to the kernel's safe defaults {total} times since it was applied"
    if len(faulty) >= FALLBACK_WAKES_LIMIT:
        return f"the live cortex fell back to the kernel's safe defaults in {len(faulty)} wakes (wakes {', '.join(str(wake) for wake, _ in faulty)})"
    return ""


def _alarm_trigger(alarms: Sequence[dict[str, object]], applied_time: str) -> str:
    new = [str(entry.get("name")) for entry in alarms
           if entry.get("name") not in WATCH_IGNORED_ALARMS and str(entry.get("since", "")) >= applied_time]
    return f"the alarm {', '.join(new)} opened since it was applied" if new else ""


def watch_verdict(watch: dict[str, object], rows: Sequence[dict[str, object]], alarms: Sequence[dict[str, object]]) -> WatchVerdict:
    """The rollback rules of P-41 section 4 that a wake can trip (1, 2, 5 and 6; 3 and 4 are judged at a start), measured
    only on what the kernel wrote: the history rows of the wakes after the apply against the not-kept baseline of the
    wakes before it, and the open alarms."""
    applied_wake, window = _count(watch.get("applied_wake"), 0), max(1, _count(watch.get("window"), 1))
    baseline = float(watch["baseline"]) if isinstance(watch.get("baseline"), (int, float)) else 0.0
    after = [row for row in rows if _row_wake(row) > applied_wake and row.get("verdict") != VOIDED]  # the node's fault, no evidence
    samples = [row for row in after if _is_sample(row)][:window]
    not_kept, limit = sum(1 for row in samples if _not_kept(row)), math.ceil(window * baseline) + 1
    measured = {"samples": len(samples), "window": window, "not_kept": not_kept, "limit": limit, "baseline": round(baseline, 3)}
    failed = next((row for row in after if row.get("verdict") == FAILED_VERDICT), None)
    reasons = (
        f"wake {_row_wake(failed)} FAILED" if failed else "",
        _fault_trigger(after),
        _alarm_trigger(alarms, str(watch.get("applied_time", ""))),
        f"{not_kept} of its {len(samples)} watched wakes were not kept (REVERTED, IDLE or FAILED), over the limit of {limit}" if not_kept > limit else "",
    )
    reason = next((text for text in reasons if text), "")
    return WatchVerdict(reason, not reason and len(samples) >= window, measured)


def _sittings(rows: Sequence[dict[str, object]]) -> list[dict[str, object]]:
    return [row for row in rows if _count(row.get("exam_cases"), 0) > 0]


def _pass_rate(sittings: Sequence[dict[str, object]]) -> float:
    cases = sum(_count(row.get("exam_cases"), 0) for row in sittings)
    return sum(_count(row.get("exam_cases_passed"), 0) for row in sittings) / cases if cases else 0.0


def _levels(row: dict[str, object]) -> dict[str, int]:
    levels = row.get("exam_levels")
    return {str(name): level for name, level in levels.items() if isinstance(level, int)} if isinstance(levels, dict) else {}


def exam_sittings(entries: Sequence[object]) -> list[dict[str, object]]:
    """One row per graded exam of state/world.jsonl (core.exams): its wake, its hidden cases and the cases passed (the
    first run of each task), and the level each family sat it at. What probation_verdict measures."""
    rows: list[dict[str, object]] = []
    for entry in (item for item in entries if isinstance(item, dict)):
        results = [result for result in entry.get("results") or [] if isinstance(result, dict)]
        firsts = [result["runs"][0] for result in results if isinstance(result.get("runs"), list) and result["runs"] and isinstance(result["runs"][0], dict)]
        rows.append({"wake": entry.get("wake"), "exam_cases": sum(_count(run.get("cases_total"), 0) for run in firsts),
                     "exam_cases_passed": sum(_count(run.get("cases_passed"), 0) for run in firsts),
                     "exam_levels": {str(result.get("family")): result["level"] for result in results if isinstance(result.get("level"), int)}})
    return rows


def probation_verdict(probation: dict[str, object], rows: Sequence[dict[str, object]]) -> tuple[str, str] | None:
    """Probation of a kept change: its first PROBATION_SITTINGS exam sittings against the ones before its apply. None
    while they are not all sat; else (PASSED, FAILED or UNMEASURED, why)."""
    sittings = _sittings(rows)
    before = [row for row in sittings if _row_wake(row) <= _count(probation.get("applied_wake"), 0)][-PROBATION_SITTINGS:]
    after = [row for row in sittings if _row_wake(row) > _count(probation.get("kept_wake"), 0)][:PROBATION_SITTINGS]
    if len(after) < PROBATION_SITTINGS:
        return None
    if len(before) < PROBATION_SITTINGS:
        return PROBATION_UNMEASURED, f"fewer than {PROBATION_SITTINGS} exam sittings before its apply to compare with"
    old, new = _pass_rate(before), _pass_rate(after)
    old_levels, new_levels = _levels(before[-1]), _levels(after[-1])
    risen = [name for name, level in new_levels.items() if level > old_levels.get(name, level)]
    how = f"exam case pass rate {old:.2f} before its apply, {new:.2f} in the {PROBATION_SITTINGS} sittings after it was kept"
    if old - new > PROBATION_DROP and not risen:
        return PROBATION_FAILED, f"{how}, with no family level risen"
    return PROBATION_PASSED, how + (f"; levels risen: {', '.join(risen)}" if risen else "")


def count_start(paths: Paths) -> int:
    """boot.json at a start: how many starts before this one finished no wake (returned), then this start counted."""
    path = paths.selfapply / BOOT_FILE
    data = _read_json(path)
    before = _count(data.get("starts_without_wake"), 0) if isinstance(data, dict) else 0
    os.replace(_write_durably(path, {"starts_without_wake": before + 1}, "boot:counted"), path)
    return before


def wake_finished(paths: Paths) -> None:
    """boot.json after a finished wake: no start is left without one."""
    path = paths.selfapply / BOOT_FILE
    os.replace(_write_durably(path, {"starts_without_wake": 0}, "boot:reset"), path)


# ---------------------------------------------------------------- RESULT.md and the outbox copy


Publisher = Callable[[str, str], None]  # (proposal id, RESULT.md text): the copy in the body's outbox/core_proposals/<id>/


def outbox_publisher(paths: Paths) -> Publisher:
    """Writes RESULT.md into body/outbox/core_proposals/<id>/ between wakes: every folder opened by handle from the body
    down (made when missing), the file put in place by one rename relative to that handle, so a link anywhere on the
    way is refused (winproc.NotAFolder) or replaced as a link, never written through."""
    def publish(proposal_id: str, text: str) -> None:
        with open_in_body(paths.body, [*OUTBOX_PATH.split("/"), proposal_id], create=True) as folder:
            winproc.replace_content(folder, RESULT_FILE, text.encode("utf-8"))
    return publish


def result_text(record: dict[str, object], output: str) -> str:
    """RESULT.md of a proposal: where it stands, why, every stage so far and the failing output (its end)."""
    history = record.get("history") if isinstance(record.get("history"), list) else []
    stages = [f"- {row.get('time')} {row.get('stage')}: {row.get('verdict')}, {row.get('reason')}" for row in history if isinstance(row, dict)]
    lines = [f"# Core change {record.get('id')}: {record.get('title')}", "", f"State: {record.get('state')}",
             f"Verdict: {record.get('verdict')}", f"Reason: {record.get('reason')}", "", f"Why: {record.get('why')}",
             f"Expected effect: {record.get('expected_effect')}", f"Base: {record.get('base')}",
             f"Changed: {len(record.get('changes') or [])} files, {record.get('lines')} lines"]
    if record.get("author"):
        lines.append(f"Author: {record['author']} (the kernel filed it for their seed {record.get('seed_upstream')})")
    if record.get("conflicts"):
        lines.append(f"Both changed, your version kept: {', '.join(map(str, record['conflicts']))}")  # type: ignore[call-overload]
    lines += ["", "## Stages", *stages]
    tail = output[-OUTPUT_TAIL:].replace("```", "'''")
    if tail.strip():
        lines += ["", f"## Output (its last {OUTPUT_TAIL} characters)", "```text", tail, "```"]
    return "\n".join(lines) + "\n"


def _now_text(moment: float) -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(moment))


# ---------------------------------------------------------------- the organism's desk: checkout, intake, pipeline


@dataclass(frozen=True)
class _Submission:
    """A proposal committed at intake, before its checks: its id, base, commit, changed files and changed lines."""

    proposal_id: str
    base: str
    commit: str
    changes: list[tuple[str, str]]
    lines: int


@dataclass(frozen=True)
class KernelProposal:
    """A proposal the kernel files itself (a revert, the builders' seed): its id, the main it is committed after, its
    commit, what the organism reads of it, and the reason its intake records."""

    proposal_id: str
    main: str
    commit: str
    title: str
    why: str
    expected_effect: str
    reason: str


@dataclass(frozen=True)
class Checkout:
    """A copy of the live cortex for the organism to edit: its id, the commit it was taken from and its files."""

    checkout_id: str
    base_commit: str
    files: dict[str, bytes] = field(repr=False)


@dataclass(frozen=True)
class StartFacts:
    """What a start found before its first wake, for the boot guard (SelfApply.guard_start): why reconcile failed ("" when
    it did not), how many starts before this one finished no wake (boot.json), and whether the membrane selftest passed."""

    reconcile_error: str = ""
    starts_without_wake: int = 0
    selftest_ok: bool = True


class SelfApply:
    """The organism's side of self-apply (P-41 sections 2 to 4): its checkout and P0 intake (tool calls), P1 to P5 run
    between wakes by advance, the watch of an applied change after each wake (watch) and at a start (guard_start), its
    rollback, and the probation of a kept change. State lives in state/selfapply/; one lock guards it."""

    _lock = threading.RLock()

    def __init__(self, paths: Paths, settings: Settings, repo: CortexRepo, *, publish: Publisher | None = None,
                 clock: Callable[[], float] = time.time, suite_command: SuiteCommand | None = None) -> None:
        self.paths = paths
        self.settings = settings
        self.repo = repo
        self._publish = publish or outbox_publisher(paths)
        self._clock = clock
        self._suite_command = suite_command or self._runner_suite_command
        self._live = LiveRecord(paths.live_record)

    def _runner_suite_command(self, proposal_id: str) -> list[str]:
        return [sys.executable, "-I", str(self.paths.core / "runner.py"), "selfapply-suite", proposal_id]

    # ------------------------------------------------------------ state files

    def _load(self, path: Path) -> dict[str, object]:
        data = _read_json(path)
        return data if isinstance(data, dict) else {}

    def _save(self, path: Path, data: object) -> None:
        os.replace(_write_durably(path, data, f"selfapply:{path.name}"), path)

    def _pipeline(self) -> dict[str, object]:
        data = self._load(self.paths.selfapply / PIPELINE_FILE)
        seconds = data.get("seconds") if isinstance(data.get("seconds"), dict) else {}
        queue = [_entry_id(item) for item in data.get("queue", [])] if isinstance(data.get("queue"), list) else []
        return {"active": _entry_id(data.get("active")), "queue": [item for item in queue if item],
                "accepted": _numbers(data.get("accepted")), "suite_runs": _numbers(data.get("suite_runs")), "seconds": seconds}

    def _save_pipeline(self, state: dict[str, object]) -> None:
        """pipeline.json: the proposal in flight with its stage, the queue with titles, intake, stage and suite times."""
        active = state["active"]
        record = self._read_record(str(active)) if active else None
        queue = [{"id": item, "title": (self._read_record(item) or {}).get("title", "")} for item in state["queue"]]  # type: ignore[attr-defined]
        self._save(self.paths.selfapply / PIPELINE_FILE, {
            "active": {"id": active, "stage": _stage_of(record)} if active else None, "queue": queue,
            "accepted": state["accepted"], "suite_runs": state["suite_runs"], "seconds": state["seconds"],
        })

    def queue(self) -> list[str]:
        """The proposals waiting, first to be taken first."""
        return list(self._pipeline()["queue"])  # type: ignore[call-overload]

    def has_work(self) -> bool:
        """Whether advance has a stage to run. While a change is watched the queue waits: one change in flight."""
        state = self._pipeline()
        record = self._read_record(str(state["active"])) if state["active"] else None
        return record.get("state") in STAGE_STEPS if record is not None else bool(state["queue"])

    def _folder(self, proposal_id: str) -> Path:
        return self.paths.selfapply / PROPOSALS_DIR / proposal_id

    def _read_record(self, proposal_id: str) -> dict[str, object] | None:
        data = self._load(self._folder(proposal_id) / PROPOSAL_FILE) if _ID_PATTERN.fullmatch(proposal_id) else {}
        return data or None

    def _save_record(self, record: dict[str, object]) -> None:
        self._save(self._folder(str(record["id"])) / PROPOSAL_FILE, record)

    def _frozen(self) -> dict[str, str]:
        """The frozen cortex tests (test_registry.json): path to sha256."""
        data = self._load(self.paths.selfapply / REGISTRY_FILE)
        return {path: digest for path, digest in data.items() if isinstance(digest, str)}

    def _rates(self) -> Rates:
        return Rates.load(self.paths.selfapply / RATES_FILE)

    def _save_rates(self, rates: Rates) -> None:
        rates.save(self.paths.selfapply / RATES_FILE)

    def _ledger(self, record: dict[str, object], stage: str, seconds: float) -> None:
        """One line per transition in ledger.jsonl, rotated once past LEDGER_MAX_BYTES."""
        path = self.paths.selfapply / LEDGER_FILE
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.is_file() and path.stat().st_size > LEDGER_MAX_BYTES:
            path.replace(path.with_suffix(".1.jsonl"))
        line = {"time": _now_text(self._clock()), "wake": current_wake(self.paths), "id": record["id"], "title": record["title"],
                "stage": stage, "state": record["state"], "verdict": record["verdict"], "reason": record["reason"], "seconds": round(seconds, 2)}
        if record.get("author"):
            line["author"] = record["author"]
        with path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(line, ensure_ascii=False) + "\n")

    def _publish_result(self, record: dict[str, object], output: str) -> None:
        """RESULT.md in proposals/<id>/ and its copy in the body's outbox; a copy that cannot be written is logged."""
        text = result_text(record, output)
        (self._folder(str(record["id"])) / RESULT_FILE).write_text(text, encoding="utf-8")
        try:
            self._publish(str(record["id"]), text)
        except Exception:  # the body's copy is a courtesy: the record in state/selfapply is the truth
            log.exception("RESULT.md of proposal %s could not be copied to the body's outbox", record["id"])

    def _record_stage(self, record: dict[str, object], stage: str, verdict: str, reason: str, seconds: float) -> None:
        history = record.setdefault("history", [])
        if isinstance(history, list):
            history.append({"time": _now_text(self._clock()), "stage": stage, "verdict": verdict, "reason": reason, "seconds": round(seconds, 2)})
        record.update(verdict=verdict, reason=reason)

    def _end(self, record: dict[str, object], stage: str, state: str, verdict: str, reason: str) -> None:
        """A watched change reaches its end (kept or rolled back): ledger and RESULT.md first (a crash repeats a line, never
        loses one), then its record, then the pipeline is free again (_settle frees it after a crash)."""
        record["state"] = state
        self._record_stage(record, stage, verdict, reason, 0.0)
        self._ledger(record, stage, 0.0)
        self._publish_result(record, "")
        self._save_record(record)
        self._settle()

    def _settle(self) -> None:
        """pipeline.json lets go of a proposal in flight that ended (a crash between its record and pipeline.json) or
        whose record cannot be read."""
        state = self._pipeline()
        record = self._read_record(str(state["active"])) if state["active"] else None
        if state["active"] and (record is None or record.get("state") in ENDED_STATES):
            log.warning("proposal %s is %s; it leaves the pipeline", state["active"], record.get("state") if record else "unreadable")
            self._save_pipeline(state | {"active": None})

    # ------------------------------------------------------------ checkout and intake (tool calls, inside a wake)

    def checkout(self, wake: int) -> Checkout:
        """The live slot's files (the harness included) and a recorded checkout of its commit."""
        live = self._live.read()
        if live is None:
            raise DeskRefused("there is no live cortex yet; the core sets one up when it starts. Try again next wake.")
        folder = self.paths.cortex_slots / live.slot
        files = {relative: (folder / relative).read_bytes() for relative in _tree_files(folder)}
        entry = {"checkout_id": _new_id(), "base_commit": live.commit, "wake": wake, "time": self._clock()}
        with self._lock:
            history = self._load(self.paths.selfapply / CHECKOUTS_FILE).get("history")
            kept = [item for item in history if isinstance(item, dict)][-19:] if isinstance(history, list) else []
            self._save(self.paths.selfapply / CHECKOUTS_FILE, {"latest": entry, "history": [*kept, entry]})
        return Checkout(str(entry["checkout_id"]), live.commit, files)

    def propose(self, files: dict[str, bytes], walk_problems: Sequence[str], request: ProposalRequest, wake: int) -> str:
        """P0 intake: the working copy becomes a commit on proposal/<id> from its checkout's base and joins the queue.
        Returns the id; ProposalRefused names every problem and how to fix it, nothing is kept but a ledger line."""
        proposal_id = _new_id()
        try:
            with self._lock:
                record = self._intake(proposal_id, files, walk_problems, request, wake)
        except ProposalRefused as refusal:
            self._ledger({"id": proposal_id, "title": request.title[:TITLE_CHARS], "state": REFUSED, "verdict": REFUSED_VERDICT,
                          "reason": "; ".join(refusal.reasons)[:OUTPUT_TAIL]}, INTAKE, 0.0)
            raise
        self._ledger(record, INTAKE, 0.0)
        self._publish_result(record, "")
        return proposal_id

    def _intake(self, proposal_id: str, files: dict[str, bytes], walk_problems: Sequence[str], request: ProposalRequest,
                wake: int) -> dict[str, object]:
        checkout = self._latest_checkout()
        harness = self.paths.cortex_harness.read_bytes() if self.paths.cortex_harness.is_file() else None
        problems = [*self._rate_problems(), *_request_problems(request), *walk_problems, *_shape_problems(files, harness)]
        if problems:
            raise ProposalRefused(problems)
        base = str(checkout["base_commit"])
        commit = self._commit_proposal(proposal_id, {path: data for path, data in files.items() if path != HARNESS_NAME}, base)
        submission = _Submission(proposal_id, base, commit, self.repo.changes(base, commit), self.repo.changed_lines(base, commit))
        problems = self._change_problems(submission, request)
        if problems:
            self._drop(proposal_id)
            raise ProposalRefused(problems)
        return self._enqueue(submission, request, checkout, wake)

    def _latest_checkout(self) -> dict[str, object]:
        entry = self._load(self.paths.selfapply / CHECKOUTS_FILE).get("latest")
        if not isinstance(entry, dict) or not self.repo.has_commit(str(entry.get("base_commit", ""))):
            raise ProposalRefused([f"there is no checkout to propose: call cortex_checkout, edit {CHECKOUT_PATH}/, then propose_core_change"])
        return entry

    def _rate_problems(self) -> list[str]:
        state, now = self._pipeline(), self._clock()
        seed = self._load(self.paths.selfapply / SEED_INTAKE_FILE).get("proposal")  # the builders' proposal is not the organism's
        problems = []
        if len([item for item in state["queue"] if item != seed]) >= QUEUE_CAP:  # type: ignore[attr-defined]
            problems.append(f"the queue already holds {QUEUE_CAP} proposals waiting to be tested; wait until core_changes shows "
                            "one of them finished, then propose again")
        recent = [moment for moment in state["accepted"] if now - moment < DAY_S]  # type: ignore[attr-defined]
        allowance = self.settings.selfapply.max_per_day
        if len(recent) >= allowance:
            problems.append(f"you made {len(recent)} proposals in the last 24 hours and your allowance is {allowance}; wait until "
                            f"{_now_text(min(recent) + DAY_S)}, then propose again")
        return problems

    def _commit_proposal(self, proposal_id: str, files: dict[str, bytes], base: str) -> str:
        tree = self._folder(proposal_id) / TREE_DIR
        for relative, data in files.items():
            (tree / relative).parent.mkdir(parents=True, exist_ok=True)
            (tree / relative).write_bytes(data)
        tree.mkdir(parents=True, exist_ok=True)
        commit = self.repo.commit_of(self.repo.tree_of(tree), [base], f"proposal {proposal_id}")
        self.repo.set_branch(f"proposal/{proposal_id}", commit)
        return commit

    def _change_problems(self, submission: _Submission, request: ProposalRequest) -> list[str]:
        changes = submission.changes
        if not changes:
            return [f"{CHECKOUT_PATH}/ is the same as the live cortex it was checked out from; change something, then propose"]
        problems = [problem for _, path in changes if (problem := kind_problem(path))]
        problems += _size_problems(len(changes), submission.lines, self._rates().lines_cap)
        problems += _manifest_problems(self.repo.file_text(submission.commit, MANIFEST_NAME), self.repo.file_text(submission.base, MANIFEST_NAME))
        return problems + _test_problems(changes, request.retire, self._frozen())

    def _drop(self, proposal_id: str) -> None:
        _remove(self._folder(proposal_id))
        if self.repo.head(f"proposal/{proposal_id}"):
            self.repo.delete_branch(f"proposal/{proposal_id}")

    def _enqueue(self, submission: _Submission, request: ProposalRequest, checkout: dict[str, object], wake: int) -> dict[str, object]:
        state, now, proposal_id = self._pipeline(), self._clock(), submission.proposal_id
        record: dict[str, object] = {
            "id": proposal_id, "title": request.title, "why": request.why, "expected_effect": request.expected_effect,
            "retire": list(request.retire), "checkout": checkout.get("checkout_id"), "base": submission.base,
            "commit": submission.commit, "wake": wake, "created": _now_text(now), "state": MERGE,
            "changes": [list(row) for row in submission.changes], "lines": submission.lines, "history": [], "attempts": {},
        }
        self._record_stage(record, INTAKE, ACCEPTED, f"queued, {len(state['queue']) + 1} of {QUEUE_CAP} waiting", 0.0)  # type: ignore[arg-type]
        accepted = [moment for moment in state["accepted"] if now - moment < DAY_S] + [now]  # type: ignore[attr-defined]
        self._queue_record(record, state | {"accepted": accepted}, first=False)
        return record

    def _queue_record(self, record: dict[str, object], state: dict[str, object], *, first: bool) -> None:
        """A new proposal's diff and record written, and its id put last in the queue (first for a revert)."""
        proposal_id = str(record["id"])
        self._folder(proposal_id).mkdir(parents=True, exist_ok=True)
        (self._folder(proposal_id) / DIFF_FILE).write_text(self.repo.diff(str(record["base"]), str(record["commit"])) + "\n", encoding="utf-8")
        self._save_record(record)
        waiting = [item for item in state["queue"] if item != proposal_id]  # type: ignore[attr-defined]
        self._save_pipeline(state | {"queue": [proposal_id, *waiting] if first else [*waiting, proposal_id]})

    # ------------------------------------------------------------ what the organism reads back (core_changes)

    def changes_text(self, proposal_id: str = "") -> str:
        """One proposal's RESULT.md, or the recent proposals with state and result, the queue and the allowance."""
        if proposal_id:
            path = self._folder(proposal_id) / RESULT_FILE
            if not _ID_PATTERN.fullmatch(proposal_id) or not path.is_file():
                raise DeskRefused(f"there is no proposal {proposal_id!r}; call core_changes with no id to list yours")
            return path.read_text(encoding="utf-8")
        state, now = self._pipeline(), self._clock()
        folder = self.paths.selfapply / PROPOSALS_DIR
        names = sorted((entry.name for entry in folder.iterdir() if _ID_PATTERN.fullmatch(entry.name)), reverse=True) if folder.is_dir() else []
        records = [record for name in names[:RECENT_SHOWN] if (record := self._read_record(name))]
        recent = sum(1 for moment in state["accepted"] if now - moment < DAY_S)  # type: ignore[attr-defined]
        lines = [f"in flight: {state['active'] or 'none'}; waiting: {len(state['queue'])} of {QUEUE_CAP}; "  # type: ignore[arg-type]
                 f"proposals in the last 24 hours: {recent} of {self.settings.selfapply.max_per_day}"]
        lines += [f"{record['id']}  {record.get('state')}  {record.get('verdict')}  {record.get('title')}: {str(record.get('reason'))[:300]}"
                  for record in records] or ["no proposals yet"]
        return "\n".join([*lines, "Read one with core_changes(id=...)."])

    # ------------------------------------------------------------ the builders' seed updates, between wakes (the runner)

    def file_seed_update(self) -> str:
        """When upstream holds a seed main has not taken in and no proposal is in flight, the kernel files the builders'
        proposal that merges it onto main, first in the queue, outside the organism's queue cap and allowance. Filed once
        per upstream commit and kernel: one that ends without being kept is filed again after upstream moves, or after the
        kernel that judged it changed (a kernel fault can sink a sound seed). Call it between wakes only. Returns what was
        filed ("")."""
        with self._lock:
            self._settle()
            upstream, main = self.repo.head(UPSTREAM), self.repo.head(MAIN)
            if upstream is None or main is None or self._pipeline()["active"]:
                return ""
            intake = self._seed_intake(main, upstream)
            if intake.get("pending") or upstream == intake.get("taken_in"):
                return ""
            kernel = kernel_digest(self.paths)
            again = upstream == intake.get("upstream")
            if again and intake.get("kernel") == kernel:
                return ""
            if not intake.get("taken_in"):
                raise CortexError(f"main and upstream in {self.paths.cortex_git} share no commit, so the builders' seed has no base to merge "
                                  f"from. Write the upstream commit main last took in as taken_in in {self.paths.selfapply / SEED_INTAKE_FILE}.")
            return self._file_seed(str(intake["taken_in"]), main, upstream, kernel, again=again)

    def _seed_intake(self, main: str, upstream: str) -> dict[str, object]:
        """seed_intake.json brought up to date: the builders' proposal filed last moves taken_in once it is kept, and is
        pending while it has not ended. A main that never took a seed in took the upstream commit it started at."""
        path = self.paths.selfapply / SEED_INTAKE_FILE
        intake = self._load(path)
        intake.setdefault("taken_in", self.repo.merge_base(main, upstream))
        record = self._read_record(str(intake.get("proposal") or ""))
        if record is not None and record.get("state") == KEPT and intake.get("taken_in") != intake.get("upstream"):
            intake["taken_in"] = intake.get("upstream")
            self._save(path, intake)
        return intake | {"pending": record is not None and record.get("state") not in ENDED_STATES}

    def _seed_tree(self, base: str, main: str, upstream: str) -> tuple[str, list[str]]:
        """main with the seed upstream merged in from base, and the files both changed: those keep main's version (the
        seed's side of them is taken back to base), the rest of the seed goes in."""
        tree, conflicts, _ = self.repo.merge_tree(base, main, upstream)
        if tree is not None:
            return tree, []
        theirs = self.repo.commit_of(self.repo.tree_with_files_of(upstream, base, conflicts), [upstream], "the seed, minus the files main changed too")
        tree, left, report = self.repo.merge_tree(base, main, theirs)
        if tree is None:
            raise CortexError(f"the builders' seed {upstream[:12]} cannot be merged onto main {main[:12]} even with the organism's version "
                              f"of {', '.join(conflicts)} kept ({', '.join(left)} still conflict): {report.strip()[:OUTPUT_TAIL]}. "
                              "Merge it by hand into main in state/cortex.git, or ship a seed that does not touch those files.")
        return tree, conflicts

    def _file_seed(self, base: str, main: str, upstream: str, kernel: str, *, again: bool) -> str:
        """The builders' proposal, committed after main and the seed, its record written and queued first. again: the
        same seed, filed once more because the kernel changed since it last ended unkept."""
        tree, conflicts = self._seed_tree(base, main, upstream)
        path = self.paths.selfapply / SEED_INTAKE_FILE
        if tree == self.repo.tree_id(main):
            log.warning("the builders' seed %s holds nothing main lacks (both changed: %s)", upstream[:12], ", ".join(conflicts) or "none")
            self._save(path, {"taken_in": upstream, "upstream": upstream, "proposal": None, "kernel": kernel})
            return ""
        proposal_id = _new_id()
        commit = self.repo.commit_of(tree, [main, upstream], f"proposal {proposal_id}: the builders' seed {upstream}")
        both = f"; you and the builders both changed {', '.join(conflicts)}: your version is kept, the rest of the seed goes in" if conflicts else ""
        why = "the builders shipped a new core/cortex_seed/" + ("; filed again: the kernel changed since it last ended unkept" if again else "")
        record = self._queue_kernel_proposal(
            KernelProposal(proposal_id, main, commit, f"seed update from the builders ({upstream[:12]})", why,
                           "the live cortex holds the builders' seed with your changes kept",
                           f"filed by the kernel for the builders' seed {upstream[:12]}, first in line{both}"),
            author=SEED_AUTHOR, seed_base=base, seed_upstream=upstream, conflicts=conflicts)
        self._save(path, {"taken_in": base, "upstream": upstream, "proposal": proposal_id, "kernel": kernel})
        self._publish_result(record, "")
        return f"{proposal_id} filed: the builders' seed {upstream[:12]}" + (f" (both changed: {', '.join(conflicts)})" if conflicts else "")

    def _queue_kernel_proposal(self, proposal: KernelProposal, **extra: object) -> dict[str, object]:
        """A proposal the kernel files (a revert, the builders' seed): its commit on proposal/<id>, its record written,
        queued first in line and its ledger line; returns the record."""
        main, commit = proposal.main, proposal.commit
        self.repo.set_branch(f"proposal/{proposal.proposal_id}", commit)
        record: dict[str, object] = {
            "id": proposal.proposal_id, "title": proposal.title[:TITLE_CHARS], "why": proposal.why, "expected_effect": proposal.expected_effect,
            "retire": [], "checkout": None, "base": main, "commit": commit, "wake": current_wake(self.paths), "created": _now_text(self._clock()),
            "state": MERGE, "changes": [list(row) for row in self.repo.changes(main, commit)], "lines": self.repo.changed_lines(main, commit),
            "history": [], "attempts": {}, **extra,
        }
        self._record_stage(record, INTAKE, ACCEPTED, proposal.reason, 0.0)
        self._queue_record(record, self._pipeline(), first=True)
        self._ledger(record, INTAKE, 0.0)
        return record

    # ------------------------------------------------------------ P1 to P5, between wakes (the runner)

    def advance(self, cortex: CortexRunner, *, beat: Callable[[], None], stop: Callable[[], bool],
                budget_s: float = ADVANCE_CEILING_S) -> list[str]:
        """Run the stages of the proposal in flight (the next one from the queue when none is), one at a time, while the
        longest measured time of the next stage still fits budget_s (never past ADVANCE_CEILING_S) and stop() is False.
        A stage that waits (the suite running, an apply the rates hold) ends the gap's work. Call it between wakes only.
        Returns one line per stage run."""
        deadline = time.monotonic() + min(budget_s, ADVANCE_CEILING_S)
        done: list[str] = []
        while not stop():
            record = self._in_flight()
            stage = str(record.get("state")) if record else ""
            if record is None or stage not in STAGE_STEPS:
                break
            if time.monotonic() + self._estimate(stage) > deadline:
                log.info("%s of proposal %s waits for the next gap between wakes: too little time is left", stage, record["id"])
                break
            beat()
            started = time.monotonic()
            outcome = self._run_stage(stage, record, cortex, deadline, stop)
            beat()
            if outcome.interrupted or outcome.waiting:
                done.append(f"{record['id']} {stage}: {'cut short' if outcome.interrupted else 'waiting'} ({outcome.reason})")
                break
            self._finish_stage(record, stage, outcome, time.monotonic() - started)
            done.append(f"{record['id']} {stage}: {record['verdict']}")
        return done

    def _in_flight(self) -> dict[str, object] | None:
        """The record of the proposal in flight, the next waiting one taken when none is. One that ended (a crash between
        its record and pipeline.json) or cannot be read leaves the pipeline."""
        with self._lock:
            self._settle()
            state = self._pipeline()
            if state["active"] is None and state["queue"]:
                queue = list(state["queue"])  # type: ignore[call-overload]
                state |= {"active": queue.pop(0), "queue": queue}
                self._save_pipeline(state)
            return self._read_record(str(state["active"])) if state["active"] else None

    def _estimate(self, stage: str) -> float:
        measured = self._pipeline()["seconds"].get(stage)  # type: ignore[attr-defined]
        times = [value for value in measured if isinstance(value, (int, float))] if isinstance(measured, list) else []
        return max(times or [DEFAULT_STAGE_S[stage]])

    def _run_stage(self, stage: str, record: dict[str, object], cortex: CortexRunner, deadline: float,
                   stop: Callable[[], bool]) -> StageOutcome:
        stages: dict[str, Callable[[], StageOutcome]] = {
            MERGE: lambda: self._merge(record), STATIC: lambda: self._static(record),
            CONTAINED: lambda: self._contained(record, cortex, deadline, stop), SUITE: lambda: self._suite(record),
            APPLY: lambda: self._apply(record, cortex),
        }
        try:
            return stages[stage]()
        except (CortexError, SandboxError, OSError) as error:
            log.exception("%s of proposal %s could not run", stage, record["id"])
            return self._failed_try(record, stage, f"{stage} could not run ({type(error).__name__}: {error})")

    def _failed_try(self, record: dict[str, object], stage: str, reason: str) -> StageOutcome:
        """A stage that could not run (the core's trouble, not the change's) runs again once; then the proposal is rejected."""
        attempts = record.setdefault("attempts", {})
        tries = int(attempts.get(stage, 0)) + 1 if isinstance(attempts, dict) else STAGE_TRIES
        if isinstance(attempts, dict):
            attempts[stage] = tries
        self._save_record(record)
        if tries < STAGE_TRIES:
            return StageOutcome(False, reason, interrupted=True)
        return StageOutcome(False, f"{reason} {tries} times; this is the core's trouble, not your change's: propose it again later")

    def _finish_stage(self, record: dict[str, object], stage: str, outcome: StageOutcome, seconds: float) -> None:
        following = STAGE_STEPS[stage]
        verdict = (APPLIED_VERDICT if following == APPLIED else PASSED) if outcome.passed else REJECTED_VERDICT
        record["state"] = following if outcome.passed else REJECTED
        self._record_stage(record, stage, verdict, outcome.reason, seconds)
        with self._lock:
            self._save_record(record)
            state = self._pipeline()
            timings = dict(state["seconds"])  # type: ignore[call-overload]
            timings[stage] = [*(timings.get(stage) if isinstance(timings.get(stage), list) else []), round(seconds, 2)][-TIMINGS_KEPT:]
            self._save_pipeline(state | {"seconds": timings, "active": state["active"] if outcome.passed else None})
        self._ledger(record, stage, seconds)
        self._publish_result(record, outcome.output)

    def _merge(self, record: dict[str, object]) -> StageOutcome:
        """P1: the proposal three-way merged onto the live history (main), then written into cortex/candidate/tree."""
        base, commit = str(record["base"]), str(record["commit"])
        main = self.repo.head(MAIN) or base
        candidate = commit
        if main != base:
            tree, conflicts, report = self.repo.merge_tree(base, main, commit)
            if tree is None:
                return StageOutcome(False, f"it conflicts with the live cortex, which changed since your checkout, in {', '.join(conflicts)}: "
                                           "call cortex_checkout(replace=true), make the change again on the new base and propose it", report)
            candidate = self.repo.commit_of(tree, [main, commit], f"proposal {record['id']} merged onto {main}")
        self.repo.set_branch(f"candidate/{record['id']}", candidate)
        record.update(main=main, candidate=candidate)
        record["candidate_manifest"] = materialize(self.repo, candidate, self.paths.cortex_candidate / TREE_DIR, self.paths.cortex_harness)
        how = "applies on the live cortex as it is" if main == base else f"merges cleanly onto the live cortex {main[:12]}"
        return StageOutcome(True, f"it {how}")

    def _candidate(self, record: dict[str, object]) -> Path:
        """cortex/candidate/tree holding exactly the proposal's candidate (written again when anything changed it)."""
        folder = self.paths.cortex_candidate / TREE_DIR
        if manifest_digest(tree_manifest(folder)) != record.get("candidate_manifest"):
            record["candidate_manifest"] = materialize(self.repo, str(record["candidate"]), folder, self.paths.cortex_harness)
        return folder

    def _static(self, record: dict[str, object]) -> StageOutcome:
        """P2: nothing runs; static_problems of the candidate, written to static.json. The builders' seed may change any
        kind of file the seed holds."""
        folder = self._candidate(record)
        changes = [] if _is_seed(record) else self.repo.changes(str(record["main"]), str(record["candidate"]))
        problems = static_problems(folder, changes, self._frozen(), [str(path) for path in record.get("retire") or []])  # type: ignore[union-attr]
        self._save(self._folder(str(record["id"])) / STATIC_FILE, {"ok": not problems, "problems": problems})
        if problems:
            return StageOutcome(False, f"the static checks found {len(problems)} problems: fix them in {CHECKOUT_PATH}/ and propose again",
                                "\n".join(problems))
        return StageOutcome(True, "every file compiles and imports only the standard library and the tree; MANIFEST.json matches the kernel's hooks")

    def _contained(self, record: dict[str, object], cortex: CortexRunner, deadline: float, stop: Callable[[], bool]) -> StageOutcome:
        """P3, as `cortex_test`: red on base, every candidate test passes, every hook answers every fixture well."""
        candidate = self._candidate(record)
        checks: tuple[Callable[[], StageOutcome], ...] = (
            lambda: self._red_on_base(record, cortex, deadline), lambda: self._candidate_tests(record, candidate, cortex, deadline),
            lambda: self._fixtures(record, candidate, cortex, stop),
        )
        notes = []
        for check in checks:
            if stop():
                return StageOutcome(False, "the runner is stopping", interrupted=True)
            outcome = check()
            if not outcome.passed:
                return outcome
            notes.append(outcome.reason)
        return StageOutcome(True, "; ".join(notes))

    def _run_tests(self, record: dict[str, object], title: str, cortex: CortexRunner, tree: Path, deadline: float) -> tuple[dict[str, object] | None, str]:
        result = cortex.run_cortex(tree, HARNESS_NAME, ["tests"], _call_timeout(deadline), "", test=True)
        output = _run_text(result)
        self._log_run(record, title, output)
        return _tests_report(result.stdout), output

    def _log_run(self, record: dict[str, object], title: str, output: str) -> None:
        with (self._folder(str(record["id"])) / CONTAINED_LOG).open("a", encoding="utf-8") as handle:
            handle.write(f"===== {_now_text(self._clock())} {title}\n{output}\n")

    def _red_on_base(self, record: dict[str, object], cortex: CortexRunner, deadline: float) -> StageOutcome:
        """(a) The new or changed tests laid over the live cortex: at least one must fail there. Waived when the
        change touches no policy and not MANIFEST.json, and for the kernel's revert of a change that failed probation."""
        if record.get("revert_of"):
            return StageOutcome(True, f"red on base waived: it reverts proposal {record['revert_of']}")
        if _is_seed(record):
            return StageOutcome(True, "red on base waived: it is the builders' seed update")
        changes = [(str(row[0]), str(row[1])) for row in record.get("changes") or []]  # type: ignore[union-attr]
        if not any(path.startswith(f"{POLICIES}/") or path == MANIFEST_NAME for _, path in changes):
            return StageOutcome(True, "red on base waived: the change touches no policy and not MANIFEST.json")
        base = self.paths.cortex_candidate / BASE_DIR
        materialize(self.repo, str(record["main"]), base, self.paths.cortex_harness)
        try:
            for path in (path for status, path in changes if status != "D" and path.startswith(f"{TESTS}/")):
                if (self.paths.cortex_candidate / TREE_DIR / path).is_file():
                    (base / path).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(self.paths.cortex_candidate / TREE_DIR / path, base / path)
            report, output = self._run_tests(record, "red on base", cortex, base, deadline)
        finally:
            _remove(base)
        if report is None:
            return StageOutcome(False, "the tests could not run on the live cortex with your tests laid over it; the output says why: fix it and propose again", output)
        if report.get("failed") or report.get("errors"):
            return StageOutcome(True, "red on base: your tests fail on the live cortex")
        return StageOutcome(False, "red on base failed: your new and changed tests all pass on the live cortex too, so none of them shows "
                                   "what your change fixes. Add a test that fails before your change and passes after it", output)

    def _candidate_tests(self, record: dict[str, object], candidate: Path, cortex: CortexRunner, deadline: float) -> StageOutcome:
        """(b) Every test of the candidate passes."""
        report, output = self._run_tests(record, "candidate tests", cortex, candidate, deadline)
        if report is not None and report.get("ok") is True:
            return StageOutcome(True, f"all {report.get('ran')} candidate tests pass")
        return StageOutcome(False, "the candidate's tests (the live cortex with your change merged) do not all pass; the output names the "
                                   f"failures: fix them, check with run_python {CHECKOUT_PATH}/{HARNESS_NAME} tests, and propose again", output)

    def _fixtures(self, record: dict[str, object], candidate: Path, cortex: CortexRunner, stop: Callable[[], bool]) -> StageOutcome:
        """(c) Every hook the candidate's MANIFEST.json names answers every kernel fixture validly within its deadline,
        a deterministic one the same way twice."""
        hooks = _known_hooks(candidate)
        if not hooks:
            return StageOutcome(True, "no hook to hold to the kernel's fixtures")
        check = _FixtureCheck(cortex.start_cortex_worker(candidate, HARNESS_NAME, test=True))
        try:
            problem = _first_problem(check, hooks, stop)
        finally:
            check.close()
        log_text = "\n".join([*check.log, *([problem] if problem else [])])
        self._log_run(record, "fixtures", log_text)
        if problem is None:
            return StageOutcome(False, "the runner is stopping", interrupted=True)
        if problem:
            return StageOutcome(False, f"{problem}. The kernel holds every hook to its fixtures (core/cortex_fixtures/<hook>/): "
                                       "make the policy answer them validly and in time", log_text)
        return StageOutcome(True, f"{', '.join(hooks)} answer every fixture validly in time")

    def _smoke(self, folder: Path, cortex: CortexRunner) -> str:
        """Why the slot in folder fails the kernel's fixtures run as the live `cortex` container; "" when every hook
        answers every fixture well."""
        hooks = _known_hooks(folder)
        if not hooks:
            return ""
        try:
            check = _FixtureCheck(cortex.start_cortex_worker(folder, HARNESS_NAME))
        except SandboxError as error:
            return f"its worker could not start ({error})"
        try:
            return _first_problem(check, hooks, lambda: False) or ""
        finally:
            check.close()

    # ------------------------------------------------------------ P4, the full kernel suite (never waited for)

    def _suite(self, record: dict[str, object]) -> StageOutcome:
        """P4: the whole kernel suite on a copy of the project with the candidate as its cortex (run_suite), in a child of
        its own that runs while wakes go on. Each gap starts it or looks whether it ended; a hang is ended at its timeout."""
        proposal_id = str(record["id"])
        run = _suite_of(proposal_id)
        if run is None:
            return self._start_suite(record)
        code = run.exit_code()
        if code is None and run.seconds <= run.timeout_s:
            return StageOutcome(False, f"the kernel suite runs ({run.seconds:.0f} s of at most {run.timeout_s:.0f} s)", waiting=True)
        _forget_suite(proposal_id)
        hits = run.limits_hit()
        run.end()
        record.pop("suite_started", None)
        return self._suite_result(record, code, hits, run)

    def _start_suite(self, record: dict[str, object]) -> StageOutcome:
        proposal_id = str(record["id"])
        if record.pop("suite_started", None):  # its child ended with the runner (a restart or a deploy) before it finished
            return self._failed_try(record, SUITE, "the kernel suite was cut short: the runner stopped while it ran")
        free, needed = shutil.disk_usage(self.paths.root).free, SUITE_DISK_FACTOR * project_bytes(self.paths)
        if free < needed:
            return StageOutcome(False, f"the kernel suite waits for disk space: {free // MEGABYTE} MB free, {needed // MEGABYTE} MB needed", waiting=True)
        self._candidate(record)
        timeout = suite_timeout(self._pipeline()["suite_runs"])  # type: ignore[arg-type]
        run = start_suite(self._suite_command(proposal_id), self.paths.root, self._folder(proposal_id) / SUITE_LOG,
                          self.settings.selfapply.suite_ram_mb, timeout)
        with _SUITES_LOCK:
            _SUITES[proposal_id] = run
        record["suite_started"] = _now_text(self._clock())
        self._save_record(record)
        return StageOutcome(False, f"the kernel suite started; it may take {timeout:.0f} s", waiting=True)

    def _suite_result(self, record: dict[str, object], code: int | None, hits: list[str], run: SuiteRun) -> StageOutcome:
        """A limit message counts against a run that did not pass: a green suite whose code handled a refused allocation
        (the kernel suite has tests that ask for a huge block on purpose) passes, with the refusal named."""
        output = suite_output(self._folder(str(record["id"])) / SUITE_LOG)
        if code is None:
            return StageOutcome(False, f"the kernel suite timed out after {run.timeout_s:.0f} s with your change as the live cortex "
                                       "and was ended: find what hangs in the output's end, fix it and propose again", output)
        if code == SUITE_PASSED:
            self._note_suite_time(run.seconds)
            handled = f" (its code handled what the job refused: {', '.join(hits)})" if hits else ""
            return StageOutcome(True, f"the whole kernel suite passed in {run.seconds:.0f} s with your change as the live cortex{handled}")
        if hits:
            return StageOutcome(False, f"the kernel suite ran into its limits ({', '.join(hits)}; {self.settings.selfapply.suite_ram_mb} MB) "
                                       "with your change as the live cortex: make it lighter and propose again", output)
        if code != SUITE_RED:
            return self._failed_try(record, SUITE, f"the kernel suite could not run (exit code {code})")
        self._note_suite_time(run.seconds)
        failing = failing_tests(output)
        return StageOutcome(False, f"the kernel suite failed with your change as the live cortex: {'; '.join(failing[:20]) or 'see the output'}. "
                                   "Find out why from the output, fix it and propose again", output)

    def _note_suite_time(self, seconds: float) -> None:
        with self._lock:
            state = self._pipeline()
            self._save_pipeline(state | {"suite_runs": [*state["suite_runs"], round(seconds, 1)][-TIMINGS_KEPT:]})  # type: ignore[misc]

    # ------------------------------------------------------------ P5, apply (in the gap between wakes)

    def _apply(self, record: dict[str, object], cortex: CortexRunner) -> StageOutcome:
        """P5: when the rates allow, the candidate goes live (_swap_in: the other slot written and smoked, then live.json
        switched with its watch block), then main moves to it and it is tagged applied/<id>. Run again after a crash, it
        finishes what was begun: live.json is the truth."""
        rates, now, wake = self._rates(), self._clock(), current_wake(self.paths)
        proposal_id, candidate = str(record["id"]), str(record["candidate"])
        watch = self._live.watch()
        if not (watch and watch.get("proposal") == proposal_id):
            problem = rates.apply_problem(now, wake, self.settings.selfapply.max_per_day, counted=not _is_seed(record))
            if problem:
                return StageOutcome(False, f"it waits to be applied: {problem}", waiting=True)
            problem = self._swap_in(record, cortex, wake, now)
            if problem:
                return StageOutcome(False, problem)
            watch = self._live.watch() or {}
        self.repo.set_branch(MAIN, candidate)
        self.repo.set_tag(f"applied/{proposal_id}", candidate)
        _write_point("apply:main_moved")
        if not _is_seed(record):  # the builders' seed costs the organism none of its applies
            rates.note_applied(proposal_id, now)
            self._save_rates(rates)
        live = self._live.read()
        return StageOutcome(True, f"applied after wake {watch.get('applied_wake')}: slot {live.slot if live else '?'} runs it now; "
                                  f"it is watched for {watch.get('window')} wakes and put back at once if they go worse")

    def _swap_in(self, record: dict[str, object], cortex: CortexRunner, wake: int, now: float) -> str:
        """The candidate written into the slot that is not live and asked every fixture as the live `cortex` container,
        then live.json switched to it with the watch block and the slot before as previous. Returns why it may not go
        live ("" when it went live)."""
        live = self._live.read()
        if live is None:
            raise CortexError("there is no live cortex record to apply onto; the runner reconciles it at its next start")
        slot = OTHER_SLOT.get(live.slot, FIRST_SLOT)
        folder = self.paths.cortex_slots / slot
        digest = materialize(self.repo, str(record["candidate"]), folder, self.paths.cortex_harness)
        _write_point("apply:slot_written")
        problem = self._smoke(folder, cortex)
        if problem:
            return f"in its last check, as the live cortex container in slot {slot}, it failed: {problem}. Fix it and propose again"
        previous = {"slot": live.slot, "commit": live.commit, "manifest": live.manifest}
        record["previous"] = previous
        self._save_record(record)
        watch = {"proposal": record["id"], "applied_wake": wake, "window": self._window(record), "applied_time": _now_text(now), "previous": previous}
        self._live.write(LiveSlot(slot, str(record["candidate"]), digest), watch)
        _write_point("apply:live_written")
        return ""

    def _window(self, record: dict[str, object]) -> int:
        """N: selfapply.watch_wakes, doubled when the change touches loop_choice or self_tune, at most WATCH_CAP_WAKES."""
        base, candidate = str(record["main"]), str(record["candidate"])
        old = _manifest_hooks(self.repo.file_text(base, MANIFEST_NAME)) or {}
        new = _manifest_hooks(self.repo.file_text(candidate, MANIFEST_NAME)) or {}
        changed = {path for _, path in self.repo.changes(base, candidate)}
        touched = {name for name, entry in new.items() if entry != old.get(name) or _hook_file(entry) in changed}
        return min(WATCH_CAP_WAKES, self.settings.selfapply.watch_wakes * (2 if touched & WATCH_DOUBLED_HOOKS else 1))

    # ------------------------------------------------------------ P6, the watch, rollback and probation

    def watch(self, rows: Sequence[dict[str, object]], alarms: Sequence[dict[str, object]],
              sittings: Sequence[dict[str, object]] = ()) -> str:
        """After every wake: the applied change under watch goes back at once on any rollback rule a wake can trip
        (watch_verdict), or is kept once its window passed; a kept change's probation is judged once its exam sittings
        are in. rows: the history's last HISTORY_WATCHED rows; alarms: the open alarms; sittings: exam_sittings of
        state/world.jsonl. Returns what happened ("")."""
        with self._lock:
            self._settle()
            self._drop_stale_watch()
            record, watch = self._watched()
            if record is None:
                return self._judge_probation(sittings)
            if record.get("rolling_back") or watch is None:
                return self._roll_back(record, str(record.get("rolling_back") or "the live cortex no longer runs it: a start fell back to another slot"))
            measures = self._load(self._folder(str(record["id"])) / WATCH_FILE)
            baseline = measures.get("baseline")
            if not isinstance(baseline, (int, float)):
                baseline = not_kept_baseline(rows, _count(watch.get("applied_wake"), 0))
            verdict = watch_verdict(watch | {"baseline": baseline}, rows, alarms)
            self._save(self._folder(str(record["id"])) / WATCH_FILE, verdict.measured | {"baseline": baseline, "rollback": verdict.rollback})
            if verdict.rollback:
                return self._roll_back(record, verdict.rollback)
            return self._keep(record, watch, verdict) if verdict.kept else ""

    def guard_start(self, cortex: CortexRunner | None, facts: StartFacts) -> str:
        """At a start, before its first wake: the change under watch goes back when this start cannot run its slot
        (reconcile failed or fell back, or its first calls fail as the live `cortex` container: the boot guard), after
        BOOT_STARTS_LIMIT starts with no finished wake, or when the selftest failed. Finishes a rollback a crash cut short.
        Returns what happened ("")."""
        with self._lock:
            self._settle()
            self._drop_stale_watch()
            record, watch = self._watched()
            if record is None:
                return ""
            reason = self._start_problem(record, watch, cortex, facts)
            return self._roll_back(record, reason) if reason else ""

    def _start_problem(self, record: dict[str, object], watch: dict[str, object] | None, cortex: CortexRunner | None,
                       facts: StartFacts) -> str:
        if record.get("rolling_back"):
            return str(record["rolling_back"])
        if facts.starts_without_wake >= BOOT_STARTS_LIMIT:
            return f"{facts.starts_without_wake} starts in a row ended before a wake finished"
        if not facts.selftest_ok:
            return "the membrane selftest failed at a start"
        if facts.reconcile_error:
            return f"the start could not reconcile the live cortex ({facts.reconcile_error})"
        live = self._live.read()
        if watch is None or live is None or live.commit != record.get("candidate"):
            return "the start could not run its slot and fell back to another one"
        problem = self._smoke(self.paths.cortex_slots / live.slot, cortex) if cortex is not None else ""
        return f"its live slot failed its first calls at a start: {problem}" if problem else ""

    def _watched(self) -> tuple[dict[str, object] | None, dict[str, object] | None]:
        """The change in flight once it went live (applied, or an apply a crash cut short after live.json was switched),
        with its watch block (None when live.json lost it)."""
        state = self._pipeline()
        record = self._read_record(str(state["active"])) if state["active"] else None
        if record is None or record.get("state") not in (APPLY, APPLIED):
            return None, None
        watch = self._live.watch()
        mine = watch if watch is not None and watch.get("proposal") == record["id"] else None
        return (None, None) if record.get("state") == APPLY and mine is None else (record, mine)

    def _drop_stale_watch(self) -> None:
        """live.json loses a watch block whose change is no longer applied (kept or rolled back before a crash)."""
        watch = self._live.watch()
        record = self._read_record(str(watch["proposal"])) if watch is not None else None
        if watch is not None and (record is None or record.get("state") not in (APPLY, APPLIED)):
            self._live.drop_watch()

    def _keep(self, record: dict[str, object], watch: dict[str, object], verdict: WatchVerdict) -> str:
        """The change survived its window: its tests are frozen, it is the new base, and its probation starts. The builders'
        seed is the new base only: its tests stay the builders' to change and it moves none of the organism's rates."""
        proposal_id, seed = str(record["id"]), _is_seed(record)
        record["frozen"] = [] if seed else self._freeze(record)
        if not seed:
            rates = self._rates()
            rates.note_kept(proposal_id, {"proposal": proposal_id, "applied_wake": _count(watch.get("applied_wake"), 0),
                                          "kept_wake": current_wake(self.paths)})
            self._save_rates(rates)
        measured = verdict.measured
        self._end(record, WATCH, KEPT, KEPT_VERDICT, f"kept: {measured.get('samples')} watched wakes, {measured.get('not_kept')} not kept "
                                                     f"(the limit was {measured.get('limit')})" + ("" if seed else "; its tests are frozen now"))
        self._live.drop_watch()
        return f"{proposal_id} kept"

    def _freeze(self, record: dict[str, object]) -> list[str]:
        """The change's new and changed tests enter test_registry.json by the sha256 of the live slot's file; its retired
        tests leave it. Returns the frozen paths."""
        live = self._live.read()
        if live is None or live.commit != record.get("candidate"):
            raise CortexError(f"the live slot no longer holds proposal {record['id']}, so its tests cannot be frozen; the next start judges it")
        changes = self.repo.changes(str(record["main"]), str(record["candidate"]))
        added = [path for status, path in changes if status != "D" and _is_test_file(path)]
        registry = {path: digest for path, digest in self._frozen().items() if path not in (record.get("retire") or [])}
        registry |= {path: _file_sha256(self.paths.cortex_slots / live.slot / path) for path in added}
        self._save(self.paths.selfapply / REGISTRY_FILE, registry)
        return added

    def _roll_back(self, record: dict[str, object], reason: str) -> str:
        """Put the slot before the change back live (verified, rebuilt from its commit, else the seed), commit the tree
        before it on main (tag rolledback/<id>), record ROLLED_BACK and slow the rates. Each step can be repeated, so
        a rollback a crash cut short is finished at the next start or wake."""
        proposal_id = str(record["id"])
        record["rolling_back"] = reason
        self._save_record(record)
        _write_point("rollback:marked")
        target = self._restorable(record)
        if self._live.read() != target or self._live.watch() is not None:
            self._live.write(target)
        _write_point("rollback:live_written")
        self._restore_main(record, target, reason)
        _write_point("rollback:main_moved")
        restored = self._undo_option_moves(proposal_id)
        _write_point("rollback:options_restored")
        if not _is_seed(record):  # the builders' seed going back slows none of the organism's rates
            rates = self._rates()
            rates.note_rolled_back(proposal_id, current_wake(self.paths))
            self._save_rates(rates)
        record.pop("rolling_back", None)
        options = f"; the options it moved are back: {', '.join(restored)}" if restored else ""
        self._end(record, WATCH, ROLLED_BACK, ROLLED_BACK_VERDICT,
                  f"rolled back: {reason}. Slot {target.slot} ({target.commit[:12]}) is live again; nothing of the change runs{options}")
        _write_point("rollback:recorded")
        return f"{proposal_id} rolled back: {reason}"

    def _restorable(self, record: dict[str, object]) -> LiveSlot:
        """The slot that ran before the change, sound (rebuilt from its commit when its files changed), else the seed slot."""
        repaired: list[str] = []
        for candidate in (LiveSlot.from_json(record.get("previous")), LiveSlot.from_json(_seed_record(self.paths) | {"slot": SEED_SLOT})):
            sound = _sound(self.paths, self.repo, candidate, repaired) if candidate is not None else None
            if sound is not None:
                return sound
        raise CortexError(f"neither the slot before proposal {record['id']} nor the seed slot can be made sound ({'; '.join(repaired)}). "
                          f"Move {self.paths.cortex_git} and {self.paths.selfapply} aside and run setup again: the seed is imported anew.")

    def _undo_option_moves(self, proposal_id: str) -> list[str]:
        """Put back each option the change's policy moved (OPTION_MOVES_FILE) to its value before the change, unless it
        was changed since; returns the options put back. Can be repeated: a put-back option no longer has the moved value."""
        file = self.paths.selfapply / OPTION_MOVES_FILE
        moves = self._load(file)
        mine = moves.get(proposal_id)
        if not isinstance(mine, dict):
            return []
        current, restored = read_options(self.paths.options), []
        for option, move in mine.items():
            if not isinstance(move, dict) or option not in current or current[option] != move.get("value"):
                continue  # changed since, by the owner, the organism, the Driver or a judge: left as it is
            try:
                if move.get("had_previous"):
                    write_options(self.paths.options, {option: move.get("previous")}, self.settings)
                else:
                    reset_option(self.paths.options, option, self.settings)
            except OptionError as error:
                log.warning("the rollback of %s could not put %s back: %s", proposal_id, option, error)
                continue
            restored.append(option)
        moves.pop(proposal_id)
        self._save(file, moves)
        return restored

    def _restore_main(self, record: dict[str, object], target: LiveSlot, reason: str) -> None:
        main = self.repo.head(MAIN)
        if main is None:
            return
        tree = self.repo.tree_id(target.commit)
        if self.repo.tree_id(main) != tree:
            main = self.repo.commit_of(tree, [main], f"roll back proposal {record['id']}: {reason}"[:TEXT_CHARS])
            self.repo.set_branch(MAIN, main)
        self.repo.set_tag(f"rolledback/{record['id']}", main)

    def _judge_probation(self, sittings: Sequence[dict[str, object]]) -> str:
        """A kept change's probation (probation_verdict), once its exam sittings are in: passed raises the rates; failed
        queues the kernel's revert of it first in line (through P1 to P5 like any change)."""
        rates = self._rates()
        found = probation_verdict(rates.probation, sittings) if rates.probation else None
        if found is None:
            return ""
        outcome, how = found
        proposal_id = str(rates.probation.get("proposal")) if rates.probation else ""
        record = self._read_record(proposal_id)
        if record is not None:
            if outcome == PROBATION_FAILED:
                self._queue_revert(record, f"it failed its probation: {how}")
            self._record_stage(record, "probation", outcome.upper(), how, 0.0)
            self._save_record(record)
            self._publish_result(record, "")
        if outcome == PROBATION_PASSED:
            rates.note_probation_passed(self.settings.selfapply.max_per_day)
        rates.probation = None
        self._save_rates(rates)
        return f"{proposal_id} probation {outcome}: {how}"

    def _queue_revert(self, record: dict[str, object], why: str) -> None:
        """The change undone on main by a three-way merge (from its candidate back to the commit before it), queued first."""
        existing = str(record.get("reverted_by") or "")
        if existing and self._read_record(existing):
            return
        main, previous = self.repo.head(MAIN), str((record.get("previous") or {}).get("commit", ""))  # type: ignore[union-attr]
        tree, conflicts, _ = self.repo.merge_tree(str(record["candidate"]), main, previous) if main and previous else (None, [], "")
        if tree is None or main is None:
            log.error("proposal %s failed its probation but cannot be reverted on main (conflicts: %s)", record["id"], ", ".join(conflicts) or "none")
            return
        revert_id = existing or _new_id()
        commit = self.repo.commit_of(tree, [main], f"revert proposal {record['id']}: {why}"[:TEXT_CHARS])
        self._save(self.paths.selfapply / REGISTRY_FILE, {path: digest for path, digest in self._frozen().items() if path not in (record.get("frozen") or [])})
        record["reverted_by"] = revert_id
        self._save_record(record)
        self._queue_kernel_proposal(
            KernelProposal(revert_id, main, commit, f"revert {record['id']}: {record.get('title')}", why,
                           "the exam case pass rate returns to where it was before the change", f"queued first by the kernel: proposal {record['id']} {why}"),
            revert_of=record["id"])


def _numbers(value: object) -> list[float]:
    return [item for item in value if isinstance(item, (int, float)) and not isinstance(item, bool)] if isinstance(value, list) else []


def _is_seed(record: dict[str, object]) -> bool:
    """Whether the kernel filed the proposal for a builder's seed update (file_seed_update)."""
    return record.get("author") == SEED_AUTHOR


def _stage_of(record: dict[str, object] | None) -> str | None:
    """The stage pipeline.json shows for a record: its state, WATCH once it is applied."""
    if record is None:
        return None
    state = record.get("state")
    return WATCH if state == APPLIED else str(state)


def _new_id() -> str:
    return f"{time.strftime('%Y%m%d-%H%M%S')}-{secrets.token_hex(3)}"


def _known_hooks(folder: Path) -> list[str]:
    """The kernel's hooks the MANIFEST.json in folder names, sorted."""
    manifest = folder / MANIFEST_NAME
    text = manifest.read_text(encoding="utf-8") if manifest.is_file() else None
    return sorted(name for name in _manifest_hooks(text) or {} if name in HOOKS)


def _first_problem(check: _FixtureCheck, hooks: Sequence[str], stop: Callable[[], bool]) -> str | None:
    """The first hook's fixture problem, "" when every hook answers well, None when stop() cut it short."""
    for name in hooks:
        if stop():
            return None
        problem = check.hook(HOOKS[name])
        if problem:
            return problem
    return ""


def _hook_file(entry: object) -> str:
    module = entry.get("module") if isinstance(entry, dict) else None
    return f"{module.replace('.', '/')}.py" if isinstance(module, str) else ""


def _entry_id(entry: object) -> str | None:
    """The proposal id of a pipeline.json entry: {"id": ...} (or a bare id)."""
    found = entry.get("id") if isinstance(entry, dict) else entry
    return found if isinstance(found, str) and _ID_PATTERN.fullmatch(found) else None


def current_wake(paths: Paths) -> int:
    """The wake the runner is in or last ran (state/status.json), 0 when unknown."""
    wake = _read_json(paths.status_file)
    number = wake.get("wake") if isinstance(wake, dict) else None
    return number if isinstance(number, int) and not isinstance(number, bool) else 0
