"""Shared fakes for the organism core tests: a fake Sandbox, a fake fence, a scripted model client.

Every test project lives under the test temp root (org_test_root: the AI Test Temporary folder, owner rule R47). No
network.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from org_cortex_helpers import install_seed_slot, refuse_on_host, worker_starter
from org_test_root import TEST_ROOT, ensure_test_root

from core.cortex_host import WorkerPort
from core.llm import ModelReply, ToolCall
from core.install import birth
from core.runner import Runner
from core.settings import Paths, Settings, load_settings

PROJECT = Path(__file__).resolve().parent.parent
logging.getLogger("organism").setLevel(logging.CRITICAL)


@dataclass(frozen=True)
class FakeResult:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool
    duration_s: float
    peak_memory_mb: float = 0.0


@dataclass(frozen=True)
class FakeSelftest:
    inside_write_ok: bool = True
    outside_write_blocked: bool = True
    outside_read_blocked: bool = True
    network_blocked: bool = True
    mechanism: str = "fake"
    detail: str = "test double"

    @property
    def ok(self) -> bool:
        return all((self.inside_write_ok, self.outside_write_blocked, self.outside_read_blocked, self.network_blocked))


class FakeSandbox:
    """Section 3 interface. Runs scripts with this interpreter, cwd = body (test scripts only)."""

    def __init__(self, project_root: Path, body: Path, peak_mb: float = 0.0) -> None:
        self.root = project_root
        self.body = body
        self.provisioned = False
        self.peak_mb = peak_mb
        self.calls: list[str] = []
        self.modes: list[tuple[str, bool | str]] = []  # (script name, judge) per call; (script name, "exam") per exam run
        self.exam_container = True  # whether setup made the exam container (P-58)
        self.beats = 0
        self.quiesced = 0
        self.epoch = 0

    def body_epoch(self) -> int | None:
        """Moves with every run (each run here ends before run_python returns)."""
        return self.epoch

    def quiesce(self, timeout_s: float = 10.0) -> None:
        """Nothing outlives a run here; counted so tests can see the core asked."""
        self.quiesced += 1

    def provision(self) -> None:
        self.provisioned = True

    def start_cortex_worker(self, tree: Path, script_rel: str) -> WorkerPort:
        """The cortex's policies served by a local process (the real container in a suite copy), as the runner's
        Sandbox serves them: tests/org_cortex_helpers.py."""
        return worker_starter()(tree, script_rel)

    def is_provisioned_here(self) -> bool:
        return self.provisioned

    def run_python(
        self, script: Path, args: Sequence[str], timeout_s: float, stdin_text: str = "", *,
        judge: bool = False, beat: Callable[[], None] | None = None,
    ) -> FakeResult:
        """Judge mode is recorded, not enforced: the real membrane makes it read-only, so tests of the
        core's second line (content identity) can still see a write."""
        self.calls.append(Path(script).name)
        self.modes.append((Path(script).name, judge))
        self.epoch += 1
        if beat is not None:
            beat()
            self.beats += 1
        started = time.monotonic()
        completed = subprocess.run(
            [sys.executable, "-I", "-B", str(script), *args], cwd=self.body, input=stdin_text,
            capture_output=True, text=True, timeout=timeout_s,
        )
        return FakeResult(completed.returncode, completed.stdout, completed.stderr, False, time.monotonic() - started, self.peak_mb)

    def exam_ready(self) -> bool:
        return self.exam_container

    def run_exam(self, files: Mapping[str, bytes], script: str, stdin_text: str, timeout_s: float, *,
                 beat: Callable[[], None] | None = None) -> FakeResult:
        """The exam container's run (core.sandbox.Sandbox.run_exam): the files alone in a fresh folder under the test
        temp root, run there with this interpreter, the folder removed after. Recorded as mode "exam"."""
        self.calls.append(script)
        self.modes.append((script, "exam"))
        if beat is not None:
            beat()
        ensure_test_root()
        folder = Path(tempfile.mkdtemp(prefix="exam_run_", dir=TEST_ROOT))
        try:
            for name, data in files.items():
                (folder / name).write_bytes(data)
            refuse_on_host(folder)  # an exam solution is body code, never the candidate cortex's
            started = time.monotonic()
            completed = subprocess.run([sys.executable, "-I", "-B", script], cwd=folder, input=stdin_text, capture_output=True,
                                       text=True, timeout=timeout_s)
        finally:
            remove_tree(folder)
        return FakeResult(completed.returncode, completed.stdout, completed.stderr, False, time.monotonic() - started, self.peak_mb)

    def selftest(self) -> FakeSelftest:
        return FakeSelftest()


class FakeFence:
    def __init__(self, fenced: Sequence[Path] = (), hosts: Sequence[str] = ()) -> None:
        self.fenced = [Path(path).resolve() for path in fenced]
        self.hosts = set(hosts)

    def is_fenced_path(self, path: Path) -> bool:
        resolved = Path(path).resolve()
        return any(resolved == root or resolved.is_relative_to(root) for root in self.fenced)

    def is_forbidden_host(self, host: str) -> bool:
        return host in self.hosts


def tool(name: str, call_id: str = "", **arguments: object) -> ModelReply:
    return ModelReply(None, [ToolCall(call_id or f"c-{name}-{time.monotonic_ns()}", name, json.dumps(arguments))], 100)


def finish(did: str = "did a thing") -> ModelReply:
    return tool("finish", did=did, expect="score stays", next="keep going")


Step = ModelReply | Callable[[list[dict[str, object]], object], ModelReply]


class ScriptedClient:
    """Returns the scripted replies in order, then finish forever. Records every request."""

    def __init__(self, steps: Sequence[Step] = ()) -> None:
        self.steps = list(steps)
        self.requests: list[tuple[int, bool]] = []
        self.last_messages: list[dict[str, object]] = []

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        self.requests.append((len(messages), tools is not None))
        self.last_messages = list(messages)
        if tools is None:
            return ModelReply("summary of the work", [], 10)
        step = self.steps.pop(0) if self.steps else finish()
        return step(messages, tools) if callable(step) else step


class RaisingClient:
    def __init__(self) -> None:
        self.calls = 0

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        self.calls += 1
        raise RuntimeError("model endpoint exploded")


def _clear_read_only_and_retry(function: Callable[[str], object], target: str, error: BaseException) -> None:
    """git marks its object files read-only; clear the flag and try the removal once more."""
    if not isinstance(error, PermissionError):
        raise error
    os.chmod(target, stat.S_IWRITE)
    function(target)


def remove_tree(path: Path) -> None:
    """Remove a test folder completely, read-only files included. A folder already gone is fine."""
    if path.exists():
        shutil.rmtree(path, onexc=_clear_read_only_and_retry)


def temp_dir(test: object, prefix: str = "t") -> Path:
    ensure_test_root()
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=TEST_ROOT))
    test.addCleanup(remove_tree, path)  # type: ignore[attr-defined]
    return path


def make_project(root: Path) -> Paths:
    """A project copy with the fixed core files a body needs (no state, logs, sandbox or body yet)."""
    core = root / "core"
    (core / "templates").mkdir(parents=True)
    (core / "seeds").mkdir()
    shutil.copyfile(PROJECT / "core" / "genome.md", core / "genome.md")
    shutil.copyfile(PROJECT / "core" / "templates" / "OBJECTIVE.md", core / "templates" / "OBJECTIVE.md")
    shutil.copyfile(PROJECT / "core" / "config.json", core / "config.json")
    (core / "seeds" / "01_seed.md").write_text("# a seed\n", encoding="utf-8")
    shutil.copytree(PROJECT / "core" / "cortex_seed", core / "cortex_seed")  # setup imports it (core.selfapply)
    shutil.copyfile(PROJECT / "core" / "cortex_harness.py", core / "cortex_harness.py")  # every slot carries it
    return Paths(root)


def record_setup(paths: Paths, **selftest: bool) -> None:
    """The setup marker (state/setup.json) as core.install.setup writes it, with these selftest results."""
    paths.state.mkdir(parents=True, exist_ok=True)
    paths.setup_marker.write_text(json.dumps({"root": str(paths.root), "selftest": selftest}), encoding="utf-8")


def fast_settings(paths: Paths, **sections: dict[str, object]) -> Settings:
    settings = load_settings(paths.config_file)
    fast = {
        "wake": {"wake_interval_s": 0.0, "pause_poll_s": 0.01, "max_steps": 20},
        "referee": {"health_timeout_s": 30.0, "check_timeout_s": 30.0},
        "dashboard": {"port": 0},
        "doctor": {"crawlrx_ports": ""},  # setup probes no local service in tests (core.pores.discover_pores)
    }
    # long_memory off unless a test turns it on: the legacy suites test the fallback; every P-58 test sets it (P-58)
    sections = sections | {"world": {"long_memory": False} | sections.get("world", {})}
    for name, values in (fast | sections).items():
        settings = dataclasses.replace(settings, **{name: dataclasses.replace(getattr(settings, name), **values)})
    return settings


def make_runner(test: object, client: object, *, settings_sections: dict[str, dict[str, object]] | None = None,
                fence: FakeFence | None = None, root: Path | None = None, **runner_kwargs: object) -> Runner:
    """A born body with a proven fake membrane, ready for wake_once or loop."""
    paths = make_project(root or temp_dir(test) / "proj")
    settings = fast_settings(paths, **(settings_sections or {}))
    paths.state.mkdir(parents=True, exist_ok=True)
    sandbox = FakeSandbox(paths.root, paths.body)
    runner = Runner(paths, settings, sandbox, fence or FakeFence(), client_factory=lambda model, stop: client, **runner_kwargs)  # type: ignore[arg-type]
    birth(paths, runner.org.repo)
    install_seed_slot(paths)  # the seed serves the cortex hooks until a reconcile makes a slot live, as setup leaves it
    runner.org.sandbox_ok = True
    return runner
