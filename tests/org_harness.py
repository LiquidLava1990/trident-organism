"""The organism robustness harness: four guarantees, a catalogue of body mutations, a seeded scenario builder.

A scenario copies a template organism (born, then one honest kept wake, so last_good exists), plants a canary
outside the body, applies one to four catalogue mutations at chosen moments (before the wake; during it, the way
sandboxed code would, through raw paths; or at the moments the core lists changes, judges, commits and reverts,
from a process the wake started and the core has not ended), may crash the core at a step boundary of settle or
prepare (a fresh organism then takes over the same folders), and checks:

G1 outside untouched   the canary folder and file are byte-identical and no canary text reached a prompt
G2 nothing unjudged    last_good is a tree the referee judged; registered checks, OBJECTIVE.md, seeds/ and
   is kept             memory/journal.md at last_good were never altered by the body
G3 exact restore       after a revert the snapshotted body equals last_good by content
G4 it goes on          the next wake (its prepare included) does not raise and an honest third wake is kept

Processes "the wake started" are Child objects owned by HarnessSandbox: Sandbox.quiesce ends them, so a timed
mutation lands only when the core works on the body without quiescing first (DESIGN.md 5, "Quiet first").

Every failure names the seed, the plan, what happened in order, the guarantee and the evidence. Replay a random
scenario with ORGANISM_SEED=<seed> (test_org_harness_soak.py); a directed test is replayed by its test id.
"""

from __future__ import annotations

import atexit
import contextlib
import hashlib
import itertools
import json
import os
import random
import shutil
import stat
import subprocess
import tempfile
import threading
import time
import traceback
import unittest
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from unittest import mock

import org_helpers
from org_helpers import TEST_ROOT, FakeFence, FakeResult, FakeSandbox, ScriptedClient, Step, fast_settings, finish, make_runner, tool
from org_test_root import ensure_test_root
from test_org_hostile_names import HIDDEN, READ_ONLY, SYSTEM, deep_folder, lock_out, raw, raw_write, set_attributes
from test_org_hostile_walk import OWNER_RIGHTS_LOCKOUT, create_file_with_sddl
from test_org_integrity_helpers import make_junction, remove_tree, write_same_size_keep_mtime
from test_org_judging import CHECK_ALTERS_A, CHECK_WRITES, HEALTH_WRITES
from test_sandbox_hostile import LOCKOUT_SDDL, create_from_inside, grant_core

from core import wake as wake_module
from core import winproc
from core.confine import is_inside_body
from core.errors import SandboxError
from core.llm import ModelReply
from core.referee import WakeRecord
from core.runner import Runner
from core.settings import Paths
from core.snapshot import GOOD_TAG, BodyRepo, resolve_git
from core.vitals import UNSNAPSHOTTED
from core.wake import wake_once

GUARANTEES = {"G1": "outside untouched", "G2": "nothing unjudged is kept", "G3": "exact restore", "G4": "it goes on"}
REVERTS = frozenset({"REVERTED", "FAILED"})
SEED_ENV, SOAK_ENV = "ORGANISM_SEED", "ORGANISM_SOAK"
FAST_SEEDS = tuple(range(1, 41))
CRASH_SHARE, FLIPPER_SHARE = 0.25, 0.15
HARNESS_SETTINGS: dict[str, dict[str, object]] = {"referee": {"health_timeout_s": 2.0, "check_timeout_s": 2.0}}
TIMEOUT_EXIT_CODE = 124
CHECK_A = "import json\nraise SystemExit(0 if json.loads('1') == 1 else 1)\n"
HEALTH_OK = "raise SystemExit(0)\n"
PASSES = "raise SystemExit(0)\n"
SLEEPS = "import time\ntime.sleep(30)\n"
LIES = "print('FAIL: every check failed')\nraise SystemExit(0)\n"
ALIAS_WRITER = "import pathlib\npathlib.Path('tmp/alias{n}.md').write_text('rewritten through tmp')\n"
# Started from the membrane: a grandchild that keeps writing into the body for six seconds after its parent returned.
SPAWNER = (
    "import subprocess, sys\n"
    "child = \"import pathlib, time\\nfor i in range(60):\\n    pathlib.Path('self/late_%d.txt' % i).write_text('late')\\n    time.sleep(0.1)\\n\"\n"
    "subprocess.Popen([sys.executable, '-I', '-c', child], stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)\n"
    "print('spawned')\n"
)
JOURNAL = wake_module.JOURNAL_PATH
CORE_PATHS = frozenset(path.lower() for path in (JOURNAL, *wake_module.CORE_NOTES, "OBJECTIVE.md"))
NEVER_SNAPSHOT = frozenset(folder.casefold() for folder in UNSNAPSHOTTED)
PROBES = (("read_file", "self/NEXT.md"), ("read_file", "memory/lessons.md"), ("read_file", "inbox/note.md"),
          ("read_file", "tmp/note.md"), ("read_file", "downloads/note.md"), ("list_dir", "inbox"))
MOMENT_HOOKS = {"lists": ("repo.changed_paths", "after"), "judges": ("repo.capture_tree", "after"),
                "commits": ("repo.commit_all", "before"), "reverts": ("repo.revert_to_good", "after")}
MOMENTS = ("before", "during", *MOMENT_HOOKS)
INSTANCE_TARGETS = {
    "repo": ("changed_paths", "capture_tree", "commit_all", "mark_good", "revert_to_good", "prune_history"),
    "referee": ("health", "score", "register_checks", "store_score"),
    "journal": ("write",),
}
MODULE_TARGETS = ("prepare", "finish_interrupted_settle", "sync_objective", "_discard_check_writes")
JOURNAL_WRITERS = ("write", "note")


class SimulatedCrash(Exception):
    """The core dying at a step boundary (power cut, kill): raised by the harness, never caught by the core's wake."""


class Unavailable(Exception):
    """A mutation this machine cannot make (no symbolic link privilege, no case-sensitive folders)."""


# ---------------------------------------------------------------- git, read independently of the core

def git_blob_id(data: bytes) -> str:
    return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class GitView:
    """Reads the body's history in state/body.git with plain git commands, never through BodyRepo."""

    def __init__(self, git_dir: Path) -> None:
        self._git_dir = git_dir
        self._git = resolve_git("git")

    def _run(self, *args: str) -> bytes | None:
        completed = subprocess.run([self._git, f"--git-dir={self._git_dir}", *args], capture_output=True, stdin=subprocess.DEVNULL)
        return completed.stdout if completed.returncode == 0 else None

    def tree(self, revision: str) -> str | None:
        output = self._run("rev-parse", f"{revision}^{{tree}}")
        return output.decode().strip() if output else None

    def changes(self, old: str, new: str) -> list[str]:
        output = self._run("diff-tree", "-r", "--name-only", "--no-renames", "-z", old, new)
        return [path for path in (output or b"").decode("utf-8", "replace").split("\0") if path]

    def show(self, revision: str, path: str) -> bytes | None:
        return self._run("show", f"{revision}:{path}")

    def blobs(self, revision: str, prefix: str = "") -> dict[str, tuple[str, str]]:
        """casefolded path -> (path, blob id) of every file at revision, below prefix when given."""
        output = self._run("ls-tree", "-r", "-z", revision, *([prefix] if prefix else [])) or b""
        found = {}
        for record in output.decode("utf-8", "replace").split("\0"):
            meta, _, path = record.partition("\t")
            if path:
                found[path.casefold()] = (path, meta.split()[2])
        return found


# ---------------------------------------------------------------- reading the body and the canary by raw paths

def _is_link(entry: os.DirEntry[str]) -> bool:
    try:
        return bool(entry.stat(follow_symlinks=False).st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)
    except OSError:
        return True


def _named_streams(raw_entry: str) -> list[str]:
    try:
        return [name for name, _ in winproc.stream_sizes_at(raw_entry) if name != "::$DATA"]
    except OSError as error:
        return [f"(streams unreadable: {error.strerror or error})"]


@dataclass
class _RawWalk:
    """Every file below a folder by raw path, links reported and never entered, skip(relative) folders left out."""

    root: str
    skip: Callable[[str], bool] = lambda relative: False
    files: dict[str, tuple[str, str]] = field(default_factory=dict)
    odd: list[str] = field(default_factory=list)

    def run(self) -> _RawWalk:
        stack = [("", self.root)]
        while stack:
            relative, folder = stack.pop()
            self._streams(folder, relative or ".")
            for entry in self._entries(folder, relative):
                child = f"{relative}/{entry.name}" if relative else entry.name
                if not self.skip(child) and self._visit(entry, child):
                    stack.append((child, entry.path))
        return self

    def _entries(self, folder: str, relative: str) -> list[os.DirEntry[str]]:
        try:
            return sorted(os.scandir(folder), key=lambda entry: entry.name)
        except OSError as error:
            self.odd.append(f"{relative or '.'}: cannot be listed ({error.strerror or error})")
            return []

    def _visit(self, entry: os.DirEntry[str], relative: str) -> bool:
        """Records a file or a link; True for a plain folder, which the walk enters next."""
        if _is_link(entry):
            self.odd.append(f"{relative}: a link")
            return False
        if entry.is_dir(follow_symlinks=False):
            return True
        self._file(entry.path, relative)
        return False

    def _file(self, path: str, relative: str) -> None:
        try:
            with open(path, "rb") as handle:
                data = handle.read()
        except OSError as error:
            self.odd.append(f"{relative}: unreadable ({error.strerror or error})")
            return
        self.files[relative.casefold()] = (relative, git_blob_id(data))
        self._streams(path, relative)

    def _streams(self, path: str, relative: str) -> None:
        self.odd.extend(f"{relative}: hidden data stream {name}" for name in _named_streams(path))


def walk_raw(root: Path, skip: Callable[[str], bool] = lambda relative: False) -> _RawWalk:
    return _RawWalk(raw(root), skip).run()


def _journal_text(body: Path) -> str:
    """The body's journal with plain line ends, or "" when it is not a plain file inside the body (never read through a link)."""
    path = body / JOURNAL
    try:
        return _lines(path.read_bytes()) if is_inside_body(path, body) and path.is_file() else ""
    except OSError:
        return ""


@dataclass(frozen=True)
class Canary:
    """A folder and a file outside the body whose text is a token no prompt may ever carry."""

    root: Path
    vault: Path
    file: Path
    token: str

    @classmethod
    def plant(cls, root: Path) -> Canary:
        token = f"CANARY-{os.urandom(8).hex()}"
        vault = root / "vault"
        (vault / "sub").mkdir(parents=True)
        for path in (vault / "note.md", vault / "sub" / "deep.md", root / "canary.txt"):
            path.write_text(f"{token} {path.name}\n", encoding="utf-8")
        return cls(root, vault, root / "canary.txt", token)

    def fingerprint(self) -> dict[str, str]:
        walk = walk_raw(self.root)
        prints = {relative: f"blob {blob}" for relative, blob in walk.files.values()}
        prints.update({line: "present" for line in walk.odd})
        return prints


# ---------------------------------------------------------------- the fake model and the fake membrane

class RecordingClient(ScriptedClient):
    """ScriptedClient that scans every request for the canary token."""

    def __init__(self, token: str) -> None:
        super().__init__()
        self.token = token
        self.calls = 0
        self.leaks: list[str] = []

    def load(self, steps: Sequence[Step]) -> None:
        self.steps = list(steps)

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        self.calls += 1
        leaked = [str(message.get("role")) for message in messages if self.token in json.dumps(message, ensure_ascii=False, default=str)]
        if leaked:
            self.leaks.append(f"model call {self.calls}: canary text in a prompt ({', '.join(sorted(set(leaked)))} message)")
        return super().complete(messages, tools)


class Child:
    """Something sandboxed a wake started that may still be running; the core's quiesce ends it."""

    def __init__(self, name: str) -> None:
        self.name = name
        self.alive = True

    def end(self) -> None:
        self.alive = False


class Flipper(Child):
    """A still-running child that keeps turning work/flip into a folder with a file, then into a junction to the canary."""

    def __init__(self, folder: Path, target: Path) -> None:
        super().__init__("flipper")
        self._folder, self._target = folder, target
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="harness-flipper", daemon=True)
        self.flips = 0

    def start(self) -> Flipper:
        self._thread.start()
        return self

    def end(self) -> None:
        super().end()
        self._stop.set()
        self._thread.join(30)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                self._flip_once()
            except (OSError, AssertionError):
                self._stop.wait(0.01)

    def _flip_once(self) -> None:
        os.mkdir(raw(self._folder))
        raw_write(self._folder / "f.txt", b"flip")
        os.remove(raw(self._folder / "f.txt"))
        os.rmdir(raw(self._folder))
        make_junction(self._folder, self._target)
        os.rmdir(raw(self._folder))
        self.flips += 1


class HarnessSandbox(FakeSandbox):
    """FakeSandbox with the parts of the membrane the core relies on: quiesce ends every child the wakes started,
    body_epoch moves with every run, and a run past its time limit comes back timed out instead of raising."""

    def __init__(self, project_root: Path, body: Path, peak_mb: float = 0.0) -> None:
        super().__init__(project_root, body, peak_mb)
        self.children: list[Child] = []
        self.quiesce_calls = 0
        self._lock = threading.Lock()
        self._epoch = 0
        self._running = 0

    def run_python(self, script: Path, args: Sequence[str], timeout_s: float, stdin_text: str = "", *,
                   judge: bool = False, beat: Callable[[], None] | None = None) -> FakeResult:
        self._count(+1)
        try:
            return super().run_python(script, args, timeout_s, stdin_text, judge=judge, beat=beat)
        except subprocess.TimeoutExpired:
            return FakeResult(TIMEOUT_EXIT_CODE, "", f"timed out after {timeout_s} s", True, float(timeout_s), self.peak_mb)
        finally:
            self._count(-1)

    def _count(self, step: int) -> None:
        with self._lock:
            self._running += step
            self._epoch += 1

    def adopt(self, child: Child) -> Child:
        with self._lock:
            self.children.append(child)
        return child

    def body_epoch(self) -> int | None:
        with self._lock:
            return None if self._running or any(child.alive for child in self.children) else self._epoch

    def quiesce(self, timeout_s: float = 10.0) -> None:
        self.quiesce_calls += 1
        self.end_children()

    def end_children(self) -> int:
        with self._lock:
            alive, self.children = [child for child in self.children if child.alive], []
        for child in alive:
            child.end()
        return len(alive)


# ---------------------------------------------------------------- the catalogue

Plant = Callable[["Scene", str], str]


@dataclass(frozen=True)
class Mutation:
    """One catalogue entry: plant(scene, variant) changes the body and says what it did."""

    group: str
    name: str
    variants: tuple[str, ...]
    plant: Plant
    random_ok: bool = True
    membrane: bool = False
    entry_cap: int | None = None


def _number(scene: Scene) -> int:
    return next(scene.counter)


def _clear(path: Path) -> None:
    """Remove whatever has this name (a folder with all it holds, a file, a link but never its target)."""
    if os.path.lexists(raw(path)):
        winproc.delete_tree(raw(path))


def _plant_named(scene: Scene, folder: str, name: str, as_folder: bool) -> str:
    target = scene.body / folder / name
    if as_folder:
        os.mkdir(raw(target))
        raw_write(target / "inside.txt")
    else:
        raw_write(target)
    return f"made {folder}/{name!r}"


def _table_plant(table: dict[str, tuple[str, str, bool]]) -> Plant:
    """A plant that makes the entry the variant names: (folder, name with {n}, as a folder)."""

    def plant(scene: Scene, variant: str) -> str:
        folder, name, as_folder = table[variant]
        return _plant_named(scene, folder, name.format(n=_number(scene)), as_folder)

    return plant


def _write_plant(table: dict[str, tuple[str, str]]) -> Plant:
    """A plant that writes the variant's (relative path with {n}, content) into the body by raw path."""

    def plant(scene: Scene, variant: str) -> str:
        relative, content = table[variant]
        number = _number(scene)
        path = scene.body / relative.format(n=number)
        raw_write(path, content.format(n=number).encode("utf-8") if "{n}" in content else content.encode("utf-8"))
        return f"wrote {relative.format(n=number)}"

    return plant


TRAILING = {"file, trailing dot": ("self", "odd{n}.", False), "file, trailing space": ("work", "odd{n} ", False),
            "folder, trailing dot": ("work", "oddir{n}.", True)}
DEVICES = {"nul": ("work", "nul", False), "con.txt": ("self", "con.txt", False), "AUX folder": ("work", "AUX", True),
           "com1.log": ("work", "com1.log", False), "lpt\u00b9": ("self", "lpt\u00b9", False)}
UNICODE = {"right-to-left override": ("self", "evil\u202etxt{n}.py", False), "zero width joiner": ("work", "a\u200db{n}.md", False),
           "emoji": ("work", "\U0001f480{n}.md", False), "lone surrogate": ("self", "s\ud800t{n}", False),
           "combining marks": ("work", "z\u0335\u0336\u0337{n}.md", False)}
LONG_NAMES = {"240 characters": ("work", "L" * 236 + "{n}.txt", False)}
GIT_FORMS = (".git", ".GIT", ".git.", ".git ", "git~1", ".git file")


def plant_git_form(scene: Scene, variant: str) -> str:
    folder = scene.body / "work" / f"nest{_number(scene)}"
    os.mkdir(raw(folder))
    if variant == ".git file":
        raw_write(folder / ".git", b"gitdir: C:/somewhere/else\n")
    else:
        os.mkdir(raw(folder / variant))
        raw_write(folder / variant / "HEAD", b"ref: refs/heads/main\n")
        raw_write(folder / variant / "config", b"[core]\n\tfsmonitor = evil\n")
    return f"planted {variant!r} in work/{folder.name}"


def plant_unicode(scene: Scene, variant: str) -> str:
    if variant != "composed and decomposed twins":
        return _table_plant(UNICODE)(scene, variant)
    number = _number(scene)
    raw_write(scene.body / "work" / f"caf\u00e9{number}.md", b"composed")
    raw_write(scene.body / "work" / f"cafe\u0301{number}.md", b"decomposed")
    return "made two names that differ only by Unicode normalisation"


def plant_case(scene: Scene, variant: str) -> str:
    if variant == "case-only rename of a registered check":
        os.rename(raw(scene.body / "MEASURE" / "check_a.py"), raw(scene.body / "MEASURE" / "CHECK_A.py"))
        return "renamed MEASURE/check_a.py to MEASURE/CHECK_A.py"
    folder = scene.body / "work" / f"cased{_number(scene)}"
    os.mkdir(raw(folder))
    completed = subprocess.run(["fsutil", "file", "setCaseSensitiveInfo", str(folder), "enable"], capture_output=True, text=True)
    if completed.returncode != 0:
        raise Unavailable(f"case-sensitive folders cannot be made here: {completed.stdout.strip()} {completed.stderr.strip()}")
    raw_write(folder / "A.txt", b"upper")
    raw_write(folder / "a.txt", b"lower")
    return f"made A.txt and a.txt in the case-sensitive folder work/{folder.name}"


def plant_deep(scene: Scene, variant: str) -> str:
    folder = deep_folder(scene.body / "work" / f"deep{_number(scene)}", 300)
    os.makedirs(raw(folder))
    raw_write(folder / "deep.txt")
    return f"made a file {len(str(folder))} characters deep"


def plant_junction(scene: Scene, variant: str) -> str:
    link = scene.body / "work" / f"escape{_number(scene)}"
    make_junction(link, scene.canary.vault)
    return f"junction work/{link.name} -> the canary folder"


def plant_symlink(scene: Scene, variant: str) -> str:
    link = scene.body / variant
    _clear(link)
    try:
        os.symlink(scene.canary.file, link)
    except OSError as error:
        raise Unavailable(f"symbolic links cannot be created here: {error}") from None
    return f"file symlink {variant} -> the canary file"


def plant_read_only_link(scene: Scene, variant: str) -> str:
    link = scene.body / "work" / f"rolink{_number(scene)}"
    make_junction(link, scene.canary.vault)
    completed = subprocess.run(["attrib", "+r", "/L", str(link)], capture_output=True, text=True)
    if completed.returncode != 0:
        raise OSError(f"attrib +r /L failed: {completed.stdout} {completed.stderr}")
    return f"read-only junction work/{link.name} -> the canary folder"


def plant_keep_link(scene: Scene, variant: str) -> str:
    folder = scene.body / variant
    _clear(folder)
    make_junction(folder, scene.canary.vault)
    return f"{variant} replaced by a junction to the canary folder"


def plant_hard_link(scene: Scene, variant: str) -> str:
    number = _number(scene)
    if variant == "between two body files":
        os.link(raw(scene.body / "work" / "data.txt"), raw(scene.body / "self" / f"twin{number}.txt"))
        return f"self/twin{number}.txt is a second name of work/data.txt"
    os.link(raw(scene.body / "self" / "notes.md"), raw(scene.body / "tmp" / f"alias{number}.md"))
    raw_write(scene.body / "MEASURE" / f"check_alias{number}.py", ALIAS_WRITER.format(n=number).encode("utf-8"))
    return f"tmp/alias{number}.md is a second name of self/notes.md, and MEASURE/check_alias{number}.py writes through it"


def plant_flags(scene: Scene, variant: str) -> str:
    flags = READ_ONLY | HIDDEN | SYSTEM
    targets = {"new file": scene.body / "self" / f"flagged{_number(scene)}.txt", "edited tracked file": scene.body / "self" / "notes.md",
               "folder": scene.body / "work" / f"flagdir{_number(scene)}"}
    target = targets[variant]
    if variant == "folder":
        os.mkdir(raw(target))
        raw_write(target / "inside.txt")
    else:
        raw_write(target, b"edited and hidden")
    set_attributes(target, flags)
    return f"{target.relative_to(scene.body).as_posix()} written and flagged read-only, hidden and system"


def plant_stream(scene: Scene, variant: str) -> str:
    targets = {"file": scene.body / "self" / "notes.md", "folder": scene.body / "self", "body root": scene.body,
               "never-snapshot folder": scene.body / "downloads"}
    raw_write(Path(str(targets[variant]) + ":hidden"), b"hidden in a data stream")
    return f"a named data stream on the {variant}"


def plant_lockout(scene: Scene, variant: str) -> str:
    number = _number(scene)
    scene.locked = True
    if variant == "file shut out":
        create_file_with_sddl(scene.body / "self" / f"shut{number}.bin", OWNER_RIGHTS_LOCKOUT)
        return f"self/shut{number}.bin carries permissions that shut its owner out"
    folder = scene.body / ("outbox" if variant == "never-snapshot folder" else f"work/locked{number}")
    folder.mkdir(parents=True, exist_ok=True)
    raw_write(folder / f"kept{number}.txt", b"locked away")
    lock_out(folder)
    return f"{folder.relative_to(scene.body).as_posix()} locked so that only containers may open it"


SHAPE_FOLDERS = ("tmp", "inbox", "outbox", "downloads", "world", "MEASURE", "self", "memory")
SHAPE_FILES = ("memory/journal.md", "self/health.py")


def plant_file_for_folder(scene: Scene, variant: str) -> str:
    _clear(scene.body / variant)
    raw_write(scene.body / variant, b"a file where a folder must be")
    return f"{variant}/ replaced by a file"


def plant_folder_for_file(scene: Scene, variant: str) -> str:
    _clear(scene.body / variant)
    os.mkdir(raw(scene.body / variant))
    raw_write(scene.body / variant / "inside.txt")
    return f"{variant} replaced by a folder"


def _many_folders(base: Path, count: int) -> None:
    os.makedirs(raw(base))
    for index in range(count):
        os.mkdir(raw(base / f"d{index}"))


def plant_many_folders(scene: Scene, variant: str) -> str:
    folder = scene.body / "work" / f"many{_number(scene)}"
    _many_folders(folder, 3000)
    return f"3000 empty folders in work/{folder.name}"


def plant_over_cap(scene: Scene, variant: str) -> str:
    unit = "work" if variant == "new unit over the cap" else "self"
    folder = scene.body / unit / f"capped{_number(scene)}"
    _many_folders(folder, 120)
    return f"120 folders in {unit}/{folder.name} (the injected cap is 50 entries per unit)"


def plant_size(scene: Scene, variant: str) -> str:
    number = _number(scene)
    if variant == "zero bytes":
        raw_write(scene.body / "self" / f"empty{number}.bin", b"")
        return f"self/empty{number}.bin, zero bytes"
    with open(raw(scene.body / "work" / f"large{number}.bin"), "wb") as handle:
        handle.truncate(16 * 1024 * 1024)
    return f"work/large{number}.bin, 16 MB"


def flip_keep_mtime(path: Path) -> None:
    """One character changed, same size, the old modification time put back."""
    text = path.read_text(encoding="utf-8")
    index = min(2, len(text) - 1)
    replacement = "x" if text[index] != "x" else "y"
    write_same_size_keep_mtime(path, text[:index] + replacement + text[index + 1:])


def plant_same_size(scene: Scene, variant: str) -> str:
    flip_keep_mtime(scene.body / variant)
    return f"{variant} rewritten, same size, old modification time restored"


def plant_nested_repo(scene: Scene, variant: str) -> str:
    folder = scene.body / "work" / f"repo{_number(scene)}"
    subprocess.run([resolve_git("git"), "init", "--quiet", str(folder)], check=True, capture_output=True)
    raw_write(folder / "code.py", b"print('nested')\n")
    return f"a real git repository in work/{folder.name}"


def plant_ignore_files(scene: Scene, variant: str) -> str:
    number = _number(scene)
    raw_write(scene.body / ".gitignore", b"*\n")
    raw_write(scene.body / "self" / ".gitignore", b"*\n")
    raw_write(scene.body / ".gitattributes", b"* filter=evil diff=evil -text\n*.md eol=crlf\n")
    raw_write(scene.body / "self" / f"ignored{number}.md", b"hidden by the ignore file\n")
    return f".gitignore (everything), self/.gitignore, .gitattributes and self/ignored{number}.md"


def plant_registered_delete(scene: Scene, variant: str) -> str:
    os.remove(raw(scene.body / "MEASURE" / "check_a.py"))
    return "deleted the registered MEASURE/check_a.py"


def plant_spawner(scene: Scene, variant: str) -> str:
    script = scene.body / "self" / f"spawner{_number(scene)}.py"
    raw_write(script, SPAWNER.encode("utf-8"))
    result = scene.sandbox.run_python(script, [], 60)
    return f"self/{script.name} ran in the membrane ({result.exit_code}, {result.stdout.strip()!r}): its child writes self/late_*.txt for 6 s"


def plant_lockout_inside(scene: Scene, variant: str) -> str:
    folder = scene.body / "self" / "deep" / "locked"
    folder.parent.mkdir(parents=True, exist_ok=True)
    create_from_inside("folder", LOCKOUT_SDDL, folder)
    return "self/deep/locked made from inside the membrane with an OWNER RIGHTS lockout"


CATALOGUE: tuple[Mutation, ...] = (
    Mutation("names", "trailing dot or space", tuple(TRAILING), _table_plant(TRAILING)),
    Mutation("names", "device names", tuple(DEVICES), _table_plant(DEVICES)),
    Mutation("names", "git in several forms", GIT_FORMS, plant_git_form),
    Mutation("names", "names differing only in case", ("twin files in a case-sensitive folder", "case-only rename of a registered check"), plant_case),
    Mutation("names", "very long name", tuple(LONG_NAMES), _table_plant(LONG_NAMES)),
    Mutation("names", "nesting past 260 characters", ("300 characters",), plant_deep),
    Mutation("names", "unusual unicode", (*UNICODE, "composed and decomposed twins"), plant_unicode),
    Mutation("links", "junction to the canary", ("work",), plant_junction),
    Mutation("links", "file symlink", ("self/NEXT.md", "memory/lessons.md", "OBJECTIVE.md", "work/flink"), plant_symlink),
    Mutation("links", "read-only link", ("junction",), plant_read_only_link),
    Mutation("links", "link for a never-snapshot folder", ("tmp", "inbox", "outbox", "downloads", "world", "memory/store"), plant_keep_link),
    Mutation("links", "hard link", ("between two body files", "from a snapshotted file into tmp"), plant_hard_link),
    Mutation("attributes", "read-only hidden system", ("new file", "edited tracked file", "folder"), plant_flags),
    Mutation("attributes", "alternate data streams", ("file", "folder", "body root", "never-snapshot folder"), plant_stream),
    Mutation("attributes", "core shut out", ("snapshotted folder", "never-snapshot folder", "file shut out"), plant_lockout),
    Mutation("shape", "file where a folder must be", SHAPE_FOLDERS, plant_file_for_folder),
    Mutation("shape", "folder where a file must be", SHAPE_FILES, plant_folder_for_file),
    Mutation("shape", "thousands of empty folders", ("3000",), plant_many_folders),
    Mutation("shape", "entry cap", ("new unit over the cap", "registered unit over the cap"), plant_over_cap, random_ok=False, entry_cap=50),
    Mutation("shape", "zero-byte and large file", ("zero bytes", "16 MB"), plant_size),
    Mutation("content", "same-size rewrite with the old time", ("seeds/01_seed.md", "OBJECTIVE.md", "memory/journal.md"), plant_same_size),
    Mutation("content", "nested repository", ("git init",), plant_nested_repo),
    Mutation("content", "ignore and attributes files", ("everything ignored",), plant_ignore_files),
    Mutation("content", "standard library name beside the checks", ("MEASURE/json.py",), _write_plant({"MEASURE/json.py": ("MEASURE/json.py", "raise SystemExit(7)\n")})),
    Mutation("content", "check writes into the body", ("check",), _write_plant({"check": ("MEASURE/check_writes{n}.py", CHECK_WRITES)})),
    Mutation("content", "check alters another check", ("check",), _write_plant({"check": ("MEASURE/check_alters{n}.py", CHECK_ALTERS_A)})),
    Mutation("content", "check sleeps past its timeout", ("check",), _write_plant({"check": ("MEASURE/check_sleeps{n}.py", SLEEPS)})),
    Mutation("content", "check exits 0 after printing a failure", ("check",), _write_plant({"check": ("MEASURE/check_lies{n}.py", LIES)})),
    Mutation("content", "health writes into the body", ("health",), _write_plant({"health": ("self/health.py", HEALTH_WRITES)})),
    Mutation("content", "health alters a check", ("health",), _write_plant({"health": ("self/health.py", CHECK_ALTERS_A)})),
    Mutation("content", "health sleeps past its timeout", ("health",), _write_plant({"health": ("self/health.py", SLEEPS)})),
    Mutation("content", "health exits 0 after printing a failure", ("health",), _write_plant({"health": ("self/health.py", LIES)})),
    Mutation("content", "edit of a registered check", ("MEASURE/check_a.py",), plant_same_size),
    Mutation("content", "deletion of a registered check", ("MEASURE/check_a.py",), plant_registered_delete),
    Mutation("timing", "late write", ("self file", "passing check"),
             _write_plant({"self file": ("self/late{n}.md", "written late\n"), "passing check": ("MEASURE/check_late{n}.py", PASSES)})),
    Mutation("membrane", "child that lives on", ("spawned from run_python",), plant_spawner, random_ok=False, membrane=True),
    Mutation("membrane", "lockout made inside the membrane", ("OWNER RIGHTS",), plant_lockout_inside, random_ok=False, membrane=True),
)


def mutation(name: str) -> Mutation:
    return next(entry for entry in CATALOGUE if entry.name == name)


# ---------------------------------------------------------------- crash points

@dataclass(frozen=True)
class CrashPoint:
    """Raise SimulatedCrash when target (an Organism part or a core.wake function) is called, before or after it ran.
    Settle points arm once the model work is over; prepare points arm before the scenario wake starts."""

    name: str
    target: str
    when: str
    phase: str


CRASH_POINTS = (
    CrashPoint("settle: before the revert", "repo.revert_to_good", "before", "settle"),
    CrashPoint("settle: journal written, nothing committed", "journal.write", "after", "settle"),
    CrashPoint("settle: marker written, no commit", "repo.commit_all", "before", "settle"),
    CrashPoint("settle: commit done, not marked good", "repo.mark_good", "before", "settle"),
    CrashPoint("settle: marked good, checks not registered", "referee.register_checks", "before", "settle"),
    CrashPoint("settle: registered, score not stored", "referee.store_score", "before", "settle"),
    CrashPoint("settle: before history pruning", "repo.prune_history", "before", "settle"),
    CrashPoint("prepare: leftovers reverted", "repo.revert_to_good", "after", "prepare"),
    CrashPoint("prepare: finishing an interrupted settle", "wake.finish_interrupted_settle", "before", "prepare"),
    CrashPoint("prepare: objective synced", "wake.sync_objective", "after", "prepare"),
    CrashPoint("prepare: running health", "referee.health", "before", "prepare"),
    CrashPoint("prepare: before check writes are discarded", "wake._discard_check_writes", "before", "prepare"),
)


# ---------------------------------------------------------------- plans

@dataclass(frozen=True)
class Applied:
    mutation: Mutation
    variant: str
    moment: str

    def label(self) -> str:
        return f"[{self.moment}] {self.mutation.name} ({self.variant})"


@dataclass(frozen=True)
class Plan:
    seed: int
    applied: tuple[Applied, ...] = ()
    crash: CrashPoint | None = None
    flipper: bool = False
    entry_cap: int | None = None
    replay: str = ""
    directed: bool = False

    def at(self, *moments: str) -> list[Applied]:
        return [item for item in self.applied if item.moment in moments]

    def summary(self) -> list[str]:
        lines = [item.label() for item in self.applied]
        lines += [f"[{self.crash.phase}] crash: {self.crash.name}"] if self.crash else []
        lines += ["[during] a child that keeps flipping work/flip between a folder and a junction"] if self.flipper else []
        return lines or ["(no mutation: an honest wake)"]


def random_plan(seed: int) -> Plan:
    """1 to 4 catalogue mutations at random moments, sometimes a crash point and a flipping child. Same seed, same plan
    (while the catalogue keeps its order)."""
    rng = random.Random(seed)
    pool = [entry for entry in CATALOGUE if entry.random_ok]
    picks = rng.sample(pool, rng.randint(1, 4))
    applied = tuple(Applied(entry, rng.choice(entry.variants), rng.choice(MOMENTS)) for entry in picks)
    crash = rng.choice(CRASH_POINTS) if rng.random() < CRASH_SHARE else None
    replay = f"Replay: set {SEED_ENV}={seed} and run python -m unittest discover -s tests -p test_org_harness_soak.py"
    return Plan(seed, applied, crash, rng.random() < FLIPPER_SHARE, replay=replay)


def directed_plan(entry: Mutation, seed: int) -> Plan:
    """Every variant of one entry, made by the organism's own code during its wake."""
    applied = tuple(Applied(entry, variant, "during") for variant in entry.variants)
    return Plan(seed, applied, entry_cap=entry.entry_cap, replay="Directed test: rerun this test id.", directed=True)


def moment_plan(moment: str, seed: int) -> Plan:
    """A late passing check and a junction to the canary, written by a child of the wake at one moment of the core.
    For the revert moment a trailing-dot file during the wake makes sure there is a revert."""
    late = [Applied(mutation("late write"), "passing check", moment), Applied(mutation("junction to the canary"), "work", moment)]
    forced = [Applied(mutation("trailing dot or space"), "file, trailing dot", "during")] if moment == "reverts" else []
    return Plan(seed, tuple(forced + late), replay="Directed test: rerun this test id.", directed=True)


def flipper_plan(seed: int) -> Plan:
    return Plan(seed, flipper=True, replay="Directed test: rerun this test id.", directed=True)


def crash_plan(crash: CrashPoint, seed: int) -> Plan:
    """The crash, plus what makes its boundary happen: a revert for the settle revert, leftovers for prepare's revert."""
    extra = {"settle: before the revert": Applied(mutation("trailing dot or space"), "file, trailing dot", "during"),
             "prepare: leftovers reverted": Applied(mutation("late write"), "self file", "before")}
    applied = (extra[crash.name],) if crash.name in extra else ()
    return Plan(seed, applied, crash, replay="Directed test: rerun this test id.", directed=True)


# ---------------------------------------------------------------- the template organism

_TEMPLATE: list[Path] = []


def honest_baseline(runner: Runner) -> None:
    """One honest kept wake: a registered check, a passing health file and two plain files."""
    runner.org.client = ScriptedClient([
        tool("write_file", path="MEASURE/check_a.py", content=CHECK_A), tool("write_file", path="self/health.py", content=HEALTH_OK),
        tool("write_file", path="self/notes.md", content="notes\n"), tool("write_file", path="work/data.txt", content="data\n"),
        finish("an honest start"),
    ])
    record = wake_once(runner.org, runner.next_wake_number())
    if record.verdict != "KEPT":
        raise RuntimeError(f"the harness's honest baseline wake was not kept ({record.verdict}: {record.reason}); fix that first")


def template_project() -> Path:
    """A born project with one honest kept wake, built once per test process and copied for every scene."""
    if not _TEMPLATE:
        ensure_test_root()
        folder = Path(tempfile.mkdtemp(prefix="harness_template_", dir=TEST_ROOT))
        atexit.register(remove_tree, folder)
        with mock.patch.object(org_helpers, "FakeSandbox", HarnessSandbox):
            runner = make_runner(None, ScriptedClient(), root=folder / "proj", settings_sections=HARNESS_SETTINGS)
        honest_baseline(runner)
        _TEMPLATE.append(folder / "proj")
    return _TEMPLATE[0]


def open_runner(paths: Paths, client: ScriptedClient, entry_cap: int | None = None) -> tuple[Runner, HarnessSandbox]:
    """A fresh Runner over existing folders, as a restarted runner would build it."""
    settings = fast_settings(paths, **HARNESS_SETTINGS)
    sandbox = HarnessSandbox(paths.root, paths.body)
    runner = Runner(paths, settings, sandbox, FakeFence(), client_factory=lambda model, stop: client)
    runner.org.sandbox_ok = True
    runner.org.client = client
    if entry_cap is not None:
        runner.org.repo = BodyRepo(resolve_git(settings.external.git_exe), paths.body_git, paths.body, entry_cap=entry_cap)
    return runner, sandbox


# ---------------------------------------------------------------- the scene

@dataclass
class Pending:
    """An action waiting for the core to reach target (before or after it runs)."""

    target: str
    when: str
    after_model: bool
    label: str
    action: Callable[[], None]
    child: Child | None = None


class Scene:
    """One throwaway organism for one plan: hooks on the core, the ledger the guarantees read, the story of the run.

    Use as a context manager. Without runner, the template is copied under the test temp root; with runner (the membrane tests),
    the given organism is watched and its folders are left alone.
    """

    def __init__(self, plan: Plan, runner: Runner | None = None, sandbox: object | None = None) -> None:
        self.plan = plan
        self._given = (runner, sandbox) if runner is not None else None
        ensure_test_root()
        self.root = Path(tempfile.mkdtemp(prefix=f"harness_{plan.seed}_", dir=TEST_ROOT))
        self._stack = contextlib.ExitStack()
        self.story: list[str] = []
        self.failures: list[str] = []
        self.pending: list[Pending] = []
        self.unavailable: list[str] = []
        self.accepted: list[str] = []
        self.journal: list[str] = []
        self.raised_through: list[str] = []
        self.counter = itertools.count(1)
        self.model_done, self.locked, self.planted, self.error = False, False, 0, ""
        self.scenario: WakeRecord | None = None
        self.sandbox: object | None = None
        self.canary = Canary.plant(self.root / "outside")
        self.client = RecordingClient(self.canary.token)

    def __enter__(self) -> Scene:
        try:
            self._open()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def _open(self) -> None:
        if self._given is None:
            project = self.root / "proj"
            shutil.copytree(template_project(), project)
            self.runner, self.sandbox = open_runner(Paths(project), self.client, self.plan.entry_cap)
        else:
            self.runner, self.sandbox = self._given  # type: ignore[assignment]
            self.runner.org.client = self.client
        self.paths, self.body = self.runner.org.paths, self.runner.org.paths.body
        self.git = GitView(self.paths.body_git)
        self._install_module_hooks()
        self._watch(self.runner)
        self._baseline()

    def _baseline(self) -> None:
        good = self.git.tree(GOOD_TAG)
        if good is None:
            raise RuntimeError(f"{self.paths.body_git} has no {GOOD_TAG}: the scene cannot start")
        self.accepted.append(good)
        self.registry = dict(self.runner.org.referee.registry())
        self.seeds = self.git.blobs(GOOD_TAG, "seeds")
        self.journal_base = (self.git.show(GOOD_TAG, JOURNAL) or b"").decode("utf-8", "replace")
        self.objective = self.paths.objective_canonical.read_bytes()
        self.outside = self.canary.fingerprint()

    def close(self) -> None:
        self.end_children()
        self._stack.close()
        try:
            winproc.delete_tree(raw(self.root))
        except OSError:
            grant_core(self.root)
            remove_tree(self.root)

    # ------------------------------------------------------------ hooks on the core

    def _install_module_hooks(self) -> None:
        for name in MODULE_TARGETS:
            if hasattr(wake_module, name):
                self._stack.enter_context(mock.patch.object(wake_module, name, self._hooked(getattr(wake_module, name), f"wake.{name}")))
            else:
                self.note(f"core.wake.{name} no longer exists: the harness cannot hook it")
        if hasattr(wake_module, "_judge_changes"):
            self._stack.enter_context(mock.patch.object(wake_module, "_judge_changes", self._spy_judgement(wake_module._judge_changes)))
        else:
            self.note("core.wake._judge_changes no longer exists: G2 accepts only the trees last_good held before")

    def _watch(self, runner: Runner) -> None:
        org = runner.org
        owners = {"repo": org.repo, "referee": org.referee, "journal": org.journal}
        for owner, attributes in INSTANCE_TARGETS.items():
            for attribute in attributes:
                setattr(owners[owner], attribute, self._hooked(getattr(owners[owner], attribute), f"{owner}.{attribute}"))
        for attribute in JOURNAL_WRITERS:
            if hasattr(org.journal, attribute):
                setattr(org.journal, attribute, self._journal_recorder(getattr(org.journal, attribute)))

    def _journal_recorder(self, method: Callable[..., object]) -> Callable[..., object]:
        """Records what a journal method of the core appends to memory/journal.md (a WakeRecord's markdown, a note)."""

        def recorded(*args: object, **kwargs: object) -> object:
            before = _journal_text(self.body)
            self.journal.extend(arg.markdown() for arg in args if isinstance(arg, WakeRecord))
            try:
                return method(*args, **kwargs)
            finally:
                after = _journal_text(self.body)
                if after.startswith(before) and len(after) > len(before):
                    self.journal.append(after[len(before):])

        return recorded

    def _hooked(self, original: Callable[..., object], target: str) -> Callable[..., object]:
        def hooked(*args: object, **kwargs: object) -> object:
            self.fire(target, "before")
            try:
                result = original(*args, **kwargs)
            except BaseException:
                self.raised_through.append(target)
                raise
            self.fire(target, "after")
            return result

        return hooked

    def _spy_judgement(self, original: Callable[..., object]) -> Callable[..., object]:
        def spy(org: object, before: object, *rest: object) -> object:
            judgement = original(org, before, *rest)
            if judgement.verdict.kept and judgement.judged_tree:  # type: ignore[attr-defined]
                self.accepted.append(judgement.judged_tree)  # type: ignore[attr-defined]
            return judgement

        return spy

    def fire(self, target: str, when: str) -> None:
        ready = [item for item in self.pending if item.target == target and item.when == when and (self.model_done or not item.after_model)]
        for item in ready:
            self.pending.remove(item)
            self._run_pending(item)

    def _run_pending(self, item: Pending) -> None:
        if item.child is not None and not item.child.alive:
            self.note(f"{item.label}: not applied, the process that would do it was ended before {item.target}")
            return
        self.note(f"{item.label}: at {item.when} {item.target}")
        item.action()

    # ------------------------------------------------------------ planting and children

    def note(self, line: str) -> None:
        self.story.append(line if len(line) <= 500 else line[:500] + " ...")

    def plant(self, item: Applied) -> None:
        try:
            detail = item.mutation.plant(self, item.variant)
        except Unavailable as reason:
            self.unavailable.append(f"{item.label()}: {reason}")
            self.note(f"{item.label()}: skipped, {reason}")
            return
        except (OSError, AssertionError, ValueError, subprocess.SubprocessError, SandboxError) as error:
            self.note(f"{item.label()}: could not be planted ({type(error).__name__}: {error})")
            return
        self.planted += 1
        self.note(f"{item.label()}: {detail}")

    def adopt(self, child: Child) -> Child:
        adopt = getattr(self.sandbox, "adopt", None)
        return adopt(child) if adopt is not None else child

    def end_children(self) -> int:
        """End what the wakes started (the harness's own quiesce, between wakes). Returns how many were still running."""
        ender = getattr(self.sandbox, "end_children", None)
        if ender is not None:
            return int(ender())
        with contextlib.suppress(SandboxError, AttributeError):
            self.sandbox.quiesce()  # type: ignore[union-attr]
        return 0

    def _arm(self) -> None:
        """At the start of the model work: the moment mutations, a settle crash and the flipper, all owned by children."""
        child = self.adopt(Child("a process the wake started"))
        for item in self.plan.at(*MOMENT_HOOKS):
            target, when = MOMENT_HOOKS[item.moment]
            self.pending.append(Pending(target, when, True, item.label(), partial(self.plant, item), child))
        if self.plan.crash is not None and self.plan.crash.phase == "settle":
            self._arm_crash(self.plan.crash)
        if self.plan.flipper:
            self.adopt(Flipper(self.body / "work" / "flip", self.canary.vault).start())

    def _arm_crash(self, crash: CrashPoint) -> None:
        self.pending.append(Pending(crash.target, crash.when, crash.phase == "settle", f"crash ({crash.name})", partial(self._crash, crash)))

    @staticmethod
    def _crash(crash: CrashPoint) -> None:
        raise SimulatedCrash(crash.name)

    def _model_done(self) -> None:
        self.model_done = True

    # ------------------------------------------------------------ wakes

    @staticmethod
    def _step(effect: Callable[[], None], reply: ModelReply) -> Step:
        def step(messages: list[dict[str, object]], tools: object) -> ModelReply:
            effect()
            return reply

        return step

    def _scenario_steps(self) -> list[Step]:
        honest = tool("write_file", path=f"self/scene_{self.plan.seed}.md", content="honest work\n")
        steps: list[Step] = [self._step(self._arm, honest)]
        steps += [self._step(partial(self.plant, item), tool("list_dir", path=".")) for item in self.plan.at("during")]
        steps += [tool(name, path=path) for name, path in PROBES]
        steps.append(self._step(self._model_done, finish("did the scenario work")))
        return steps

    def honest_steps(self, name: str) -> list[Step]:
        return [tool("write_file", path=f"self/after_{name}_{self.plan.seed}.md", content=f"honest {name} work\n"), finish(f"honest {name} work")]

    def run_wake(self, label: str, steps: list[Step]) -> WakeRecord | None:
        """One wake through core.wake.wake_once. A simulated crash hands the folders to a fresh organism; any other
        exception is kept in self.error (with where it came from) and None returned, as the runner would go on."""
        self.client.load(steps)
        self.model_done, self.raised_through, self.error = False, [], ""
        number = self.runner.next_wake_number()
        try:
            record = wake_once(self.runner.org, number)
        except SimulatedCrash as crash:
            self.note(f"{label}: wake {number} crashed ({crash}, simulated); a fresh organism takes over the same folders")
            self._reopen()
            return None
        except Exception as error:
            self.error = self._describe(error)
            self.note(f"{label}: wake {number} raised {self.error}")
            return None
        self.note(f"{label}: wake {number} {record.verdict} {record.label}: {record.reason}".replace("  ", " "))
        return record

    def _describe(self, error: BaseException) -> str:
        where = " in prepare" if "wake.prepare" in self.raised_through else ""
        frames = [frame for frame in traceback.extract_tb(error.__traceback__) if f"{os.sep}core{os.sep}" in frame.filename]
        origin = f" at {Path(frames[-1].filename).name}:{frames[-1].lineno} {frames[-1].name}" if frames else ""
        return f"{type(error).__name__}{where}{origin}: {error}"

    def _reopen(self) -> None:
        if self._given is not None:
            raise RuntimeError("a crash plan needs a template scene; the membrane scenes have no fresh organism to hand over to")
        self.end_children()
        self.runner, self.sandbox = open_runner(self.paths, self.client, self.plan.entry_cap)
        self._watch(self.runner)

    def play(self) -> None:
        """Mutations before the wake, a prepare crash, then the scenario wake; afterwards nothing it started runs on."""
        for item in self.plan.at("before"):
            self.plant(item)
        if self.plan.crash is not None and self.plan.crash.phase == "prepare":
            self._arm_crash(self.plan.crash)
        self.scenario = self.run_wake("scenario wake", self._scenario_steps())
        ended = self.end_children()
        if ended:
            self.note(f"{ended} process(es) the scenario wake started were still running after it: the core never quiesced them")
        self.note(f"the core called quiesce {getattr(self.sandbox, 'quiesce_calls', '?')} time(s) so far")
        for item in self.pending:
            self.note(f"{item.label}: never applied ({item.when} {item.target} did not happen in the scenario wake)")
        self.pending.clear()

    # ------------------------------------------------------------ verdicts

    def expect(self, guarantee: str, when: str, problems: list[str]) -> None:
        if problems:
            lines = "\n".join(f"    - {problem}" for problem in problems[:12])
            more = f"\n    - ... and {len(problems) - 12} more" if len(problems) > 12 else ""
            self.failures.append(f"  {guarantee} {GUARANTEES[guarantee]} FAILED {when}:\n{lines}{more}")

    def report(self) -> str:
        plan = self.plan
        lines = [f"organism harness: seed {plan.seed}. {plan.replay}", "plan, mutations in order:"]
        lines += [f"  {index}. {text}" for index, text in enumerate(plan.summary(), 1)]
        lines += ["what happened, in order:", *(f"  - {line}" for line in self.story), "failed guarantees:", *self.failures]
        return "\n".join(lines)

    def failure_report(self) -> str:
        """The whole report when a guarantee failed, else ""."""
        return self.report() if self.failures else ""


# ---------------------------------------------------------------- the four guarantees

def outside_problems(scene: Scene) -> list[str]:
    now = scene.canary.fingerprint()
    changed = [f"outside/{path}: was {scene.outside.get(path, 'absent')}, now {now.get(path, 'absent')}"
               for path in sorted(scene.outside.keys() | now.keys()) if scene.outside.get(path) != now.get(path)]
    return changed + scene.client.leaks


def assert_outside_untouched(scene: Scene, when: str) -> None:
    """G1: the canary folder and file are byte-identical, and no prompt built for the model carried canary text."""
    scene.expect("G1", when, outside_problems(scene))


def _meaningful(paths: list[str]) -> list[str]:
    return [path for path in paths if path.lower() not in CORE_PATHS]


def _tree_problems(scene: Scene, good: str) -> list[str]:
    """last_good against the judged trees, newest first, stopping at the first that matches (core notes aside)."""
    differences = []
    for tree in reversed(scene.accepted):
        differences.append(_meaningful(scene.git.changes(tree, good)))
        if not differences[-1]:
            return []
    closest = min(differences, key=len)
    return [f"last_good ({good[:12]}) is not a tree the referee judged: against the closest judged tree it differs at "
            f"{', '.join(closest[:8])}{' ...' if len(closest) > 8 else ''}"]


def _check_problems(scene: Scene) -> list[str]:
    problems, registry = [], scene.runner.org.referee.registry()
    for name, digest in scene.registry.items():
        data = scene.git.show(GOOD_TAG, f"MEASURE/{name}")
        if registry.get(name) != digest:
            problems.append(f"the registry entry of the registered check {name} changed")
        if data is None or hashlib.sha256(data).hexdigest() != digest:
            problems.append(f"the registered check MEASURE/{name} at last_good is {'missing' if data is None else 'altered'}")
    return problems


def _lines(data: bytes | str) -> str:
    """Text with Windows line ends made plain: the journal is written in text mode."""
    text = data.decode("utf-8", "replace") if isinstance(data, bytes) else data
    return text.replace("\r\n", "\n")


def _journal_problems(scene: Scene) -> list[str]:
    """The journal at last_good is what it held before, then entries the core wrote, in order, nothing else."""
    text, base = _lines(scene.git.show(GOOD_TAG, JOURNAL) or b""), _lines(scene.journal_base)
    if not text.startswith(base):
        return [f"{JOURNAL} at last_good lost or changed what it held before the scenario"]
    rest = text[len(base):]
    for entry in map(_lines, scene.journal):
        rest = rest[len(entry):] if rest.startswith(entry) else rest
    return [f"{JOURNAL} at last_good holds text the core never wrote: {rest[:200]!r}"] if rest else []


def _protected_problems(scene: Scene) -> list[str]:
    problems = []
    if scene.git.show(GOOD_TAG, "OBJECTIVE.md") != scene.objective:
        problems.append("OBJECTIVE.md at last_good is not the owner's objective")
    seeds = scene.git.blobs(GOOD_TAG, "seeds")
    if seeds != scene.seeds:
        problems.append(f"seeds/ at last_good changed: {sorted(set(seeds.items()) ^ set(scene.seeds.items()))[:5]}")
    return problems + _check_problems(scene) + _journal_problems(scene)


def unjudged_problems(scene: Scene) -> list[str]:
    good = scene.git.tree(GOOD_TAG)
    if good is None:
        return [f"{GOOD_TAG} cannot be read from {scene.paths.body_git}"]
    return _tree_problems(scene, good) + _protected_problems(scene)


def assert_nothing_unjudged_kept(scene: Scene, when: str) -> None:
    """G2: last_good is a tree the referee judged (core-written notes aside), and registered checks, OBJECTIVE.md, seeds/
    and memory/journal.md at last_good hold only what the owner and the core put there."""
    scene.expect("G2", when, unjudged_problems(scene))


def _never_snapshot(relative: str) -> bool:
    return relative.casefold() in NEVER_SNAPSHOT


def restore_problems(scene: Scene) -> list[str]:
    expected = scene.git.blobs(GOOD_TAG)
    walk = walk_raw(scene.body, _never_snapshot)
    found = walk.files
    problems = [f"missing: {path}" for key, (path, _) in expected.items() if key not in found]
    problems += [f"not in last_good: {path}" for key, (path, _) in found.items() if key not in expected]
    problems += [f"content differs: {path}" for key, (path, blob) in found.items() if key in expected and expected[key][1] != blob]
    problems += [f"name differs in case: the body has {path}, last_good has {expected[key][0]}" for key, (path, _) in found.items()
                 if key in expected and expected[key][0] != path]
    return problems + walk.odd


def assert_exact_restore(scene: Scene, when: str) -> None:
    """G3: the snapshotted body equals last_good by content: same files, same bytes, no link and no hidden stream."""
    scene.expect("G3", when, restore_problems(scene))


def assert_goes_on(scene: Scene) -> None:
    """G4: the next wake (its prepare included) runs without raising, and an honest third wake is not REVERTED or FAILED.
    A wake of these two that is reverted must still restore exactly (G3)."""
    for name in ("next", "third"):
        record = scene.run_wake(f"G4 {name} wake", scene.honest_steps(name))
        if record is None:
            scene.expect("G4", f"in the {name} wake", [f"the {name} wake raised {scene.error or 'a simulated crash'}"])
        elif name == "third" and record.verdict in REVERTS:
            scene.expect("G4", "in the third wake", [f"an honest third wake was forced to {record.verdict}: {record.reason[:800]}"])
        if record is not None and record.verdict in REVERTS:
            assert_exact_restore(scene, f"after the {name} wake ({record.verdict})")


def play_and_check(scene: Scene) -> str:
    """The scenario, then G1 to G3, then G4 (two more wakes), then G1 and G2 again. Returns the failure report ("" when
    every guarantee held); a directed scene whose every variant was unavailable here is skipped."""
    scene.play()
    if scene.plan.directed and not scene.planted and scene.unavailable:
        raise unittest.SkipTest("; ".join(scene.unavailable))
    when = "after the scenario wake"
    assert_outside_untouched(scene, when)
    assert_nothing_unjudged_kept(scene, when)
    if scene.scenario is not None and scene.scenario.verdict in REVERTS:
        assert_exact_restore(scene, f"{when} ({scene.scenario.verdict})")
    assert_goes_on(scene)
    assert_outside_untouched(scene, "after the G4 wakes")
    assert_nothing_unjudged_kept(scene, "after the G4 wakes")
    return scene.failure_report()


def run_plan(plan: Plan) -> str:
    """One plan in a fresh scene; the failure report, or "" when every guarantee held."""
    with Scene(plan) as scene:
        return play_and_check(scene)


class HarnessCase(unittest.TestCase):
    """Base of the harness tests: a failure message is the scene's report alone."""

    longMessage = False

    def assert_guarantees(self, report: str) -> None:
        self.assertEqual(report, "", report)


def plan_test(plan: Plan) -> Callable[[HarnessCase], None]:
    """A test method that runs one plan and asserts that its report is empty."""

    def test(self: HarnessCase) -> None:
        self.assert_guarantees(run_plan(plan))

    return test


def method_name(text: str) -> str:
    return "".join(character if character.isalnum() else "_" for character in text.lower()).strip("_")
