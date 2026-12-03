"""Fakes for the Driver, alarm and speed tests: a light organism, scripted Driver answers, and books with the
signatures the loop book, the drives and the tuning promise (core/loops.py, core/drives.py, core/tuning.py).

Nothing here imports core.wake or core.runner, so these tests run whatever state the wake code is in.
No test case lives here.
"""

from __future__ import annotations

import dataclasses
import json
import logging
import shutil
import tempfile
from dataclasses import dataclass, field
from pathlib import Path

from org_cortex_helpers import seed_cortex, seed_host
from org_test_root import TEST_ROOT, ensure_test_root

from core.cortex_host import PolicyHost, open_policy_host
from core.driver import Books, DriverAnswer, read_answer
from core.lanes import LanePool
from core.llm import ModelReply, ToolCall
from core.outcome import WakeOutcome
from core.referee import JsonlLog, Score
from core.settings import BODY_FOLDERS, Paths, Settings, current_options, load_settings
from core.snapshot import BodyRepo

DRIVER_MARK = "YOU ARE THE DRIVER"
PROJECT = Path(__file__).resolve().parent.parent
CORE_FILES = ("config.json", "genome.md", "templates/OBJECTIVE.md")
logging.getLogger("organism").setLevel(logging.CRITICAL)


def project(test: object) -> Paths:
    """A project copy under the test temp root (org_test_root) with the fixed core files the Driver reads, removed after the test."""
    ensure_test_root()
    root = Path(tempfile.mkdtemp(prefix="drv", dir=TEST_ROOT))
    test.addCleanup(shutil.rmtree, root, True)  # type: ignore[attr-defined]
    for name in CORE_FILES:
        (root / "core" / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(PROJECT / "core" / name, root / "core" / name)
    shutil.copytree(PROJECT / "core" / "cortex_seed", root / "core" / "cortex_seed", ignore=shutil.ignore_patterns("__pycache__"))  # the kernel's own cortex texts
    return Paths(root)


def answer(**overrides: object) -> dict[str, object]:
    """A valid Driver answer as driver.md defines it; overrides replace top-level fields."""
    base: dict[str, object] = {
        "standing": "Score 0 of 0, no World level. It has not started yet.",
        "moving": False,
        "diagnosis": {"cause": "none", "evidence": "wakes 1 to 5 show nothing yet"},
        "road": [{"target": "first passing check", "measure": "score passing at least 1", "budget_wakes": 10, "state": "open"}],
        "direction": {"text": "Write one MEASURE check that proves health.py runs.", "expires_after_wakes": 5},
        "interventions": [],
        "core_proposal": "",
        "owner": "",
    }
    return base | overrides


def text_of(data: dict[str, object]) -> str:
    return json.dumps(data)


class DriverClient:
    """Answers Driver requests with scripted texts (then a malformed one forever) and every other request with finish."""

    def __init__(self, answers: list[str] | None = None, seconds: float = 2.0, tokens: int = 40) -> None:
        self.answers = list(answers or [])
        self.driver_calls = 0
        self.other_calls = 0
        self.seconds = seconds
        self.tokens = tokens
        self.last_view = ""
        self.deadline_seen: float | None = None  # the end of the Driver's time, as its model call saw it
        self.last_messages: list[dict[str, object]] = []

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        if DRIVER_MARK in str(messages[0].get("content", ""))[:1000]:  # after the kernel's line (core.cortex_host.KERNEL_LINE)
            from core import llm
            self.deadline_seen = getattr(llm._scope, "deadline", None)
            self.driver_calls += 1
            self.last_view = str(messages[1]["content"])
            self.last_messages = list(messages)
            text = self.answers.pop(0) if self.answers else "not json"
            return ModelReply(text, [], 100, self.tokens, self.seconds)
        self.other_calls += 1
        if tools is None:
            return ModelReply("summary", [], 10, self.tokens, self.seconds)
        call = ToolCall(f"c{self.other_calls}", "finish", json.dumps({"did": "a thing", "expect": "score same", "next": "go on"}))
        return ModelReply(None, [call], 100, self.tokens, self.seconds)


class FakeLoops:
    def __init__(self) -> None:
        self.rows = {name: {"name": name, "state": "live", "share": 1.0, "recent_yield": 0.0, "feeds": ["mastery"], "made_by": "core", "runs": 0}
                     for name in ("improve", "explore", "exam", "study")}
        self.calls: list[tuple[str, ...]] = []
        self.factors: dict[str, float] = {}  # like core.loops: an absolute factor per loop, 1 is neutral, not in status

    def status(self) -> list[dict[str, object]]:
        return [dict(row) for row in self.rows.values()]

    def set_share(self, name: str, factor: float, reason: str, who: str) -> None:
        self.calls.append(("set_share", name, str(factor), who))
        self.factors[name] = factor

    def set_state(self, name: str, state: str, reason: str, who: str) -> None:
        self.calls.append(("set_state", name, state, who))
        self.rows[name]["state"] = state

    def force_next(self, kind: str, reason: str, who: str) -> None:
        self.calls.append(("force_next", kind, who))


class FakeDrives:
    def levels(self) -> dict[str, float]:
        return {"hunger": 0.7, "curiosity": 0.4}

    def status(self) -> list[dict[str, object]]:
        return [{"name": "hunger", "level": 0.7, "fed_by": "seed read", "fed_at": 3}, {"name": "curiosity", "level": 0.4}]

    def questions_status(self) -> dict[str, object]:
        return {"open_by_kind": {"why": 2}, "prediction_error_trend": [0.5, 0.4]}


class FakeTuning:
    def __init__(self, settings: Settings) -> None:
        self.values = current_options(settings)
        self.applied: list[tuple[str, object, str]] = []
        self.locks: dict[str, bool] = {}

    def apply(self, option: str, value: object, reason: str, who: str) -> str:
        self.applied.append((option, value, who))
        self.values[option] = value
        return f"{option} is now {value}"

    def lock(self, option: str, locked: bool) -> None:
        self.locks[option] = locked

    def status(self) -> list[dict[str, object]]:
        return [{"option": "exam_every", "value": self.values["exam_every"], "changed": "2026-11-23 10:00:00",
                 "who": "core", "reason": "levels moving <b>fast</b>", "locked": self.locks.get("exam_every", False)}]


@dataclass
class FakeJournal:
    entries: list[str] = field(default_factory=list)

    def last_entries(self, count: int) -> list[str]:
        return self.entries[-count:]


class FakeReferee:
    def __init__(self, passing: int = 0) -> None:
        self.passing = passing

    def stored_score(self) -> Score:
        return Score({f"check_{index}": True for index in range(self.passing)})


@dataclass
class FakeOrg:
    """What the Driver and the steering read from the organism, without a wake."""

    paths: Paths
    settings: Settings
    pool: LanePool
    client: object
    referee: FakeReferee
    vitals_log: JsonlLog
    journal: FakeJournal
    beats: int = 0
    finished: WakeOutcome | None = None
    cortex_worker: object = None  # what starts a cortex worker; seed_cortex hands in worker_starter()

    def policy_host(self) -> PolicyHost:
        return open_policy_host(self.paths, self.cortex_worker)  # type: ignore[arg-type]

    @property
    def repo(self) -> BodyRepo:
        """A repository object over the project's paths; only its quarantine status is read (no git runs)."""
        return BodyRepo("git", self.paths.body_git, self.paths.body)

    def beat(self) -> None:
        self.beats += 1


def fake_settings(paths: Paths, **steer: object) -> Settings:
    settings = load_settings(paths.config_file)
    return dataclasses.replace(settings, steer=dataclasses.replace(settings.steer, **steer))


def make_org(test: object, client: object, **steer: object) -> FakeOrg:
    paths = project(test)
    for folder in BODY_FOLDERS:
        (paths.body / folder).mkdir(parents=True, exist_ok=True)
    paths.state.mkdir(parents=True, exist_ok=True)
    paths.objective_canonical.write_text("Become RSI, then AGI, then ASI.", encoding="utf-8")
    settings = fake_settings(paths, **steer)
    org = FakeOrg(paths, settings, LanePool(settings.lanes.max_lanes), client, FakeReferee(),
                  JsonlLog(paths.vitals_log, 1_000_000), FakeJournal())
    return seed_cortex(org)  # type: ignore[return-value]


def parse(text: str, max_chars: int) -> DriverAnswer:
    """The Driver's answer as the kernel reads it now: through the policy host and the seed's driver_read."""
    return read_answer(seed_host(), text, max_chars)


def books_for(org: FakeOrg) -> tuple[Books, FakeLoops, FakeTuning]:
    loops, tuning = FakeLoops(), FakeTuning(org.settings)
    return Books(loops, FakeDrives(), tuning), loops, tuning  # type: ignore[arg-type]


def write_history(paths: Paths, rows: list[dict[str, object]]) -> None:
    log = JsonlLog(paths.history, 10_000_000)
    for row in rows:
        log.append(row)


def tree_snapshot(root: Path, skip: tuple[str, ...] = ()) -> dict[str, bytes]:
    """Every file under root by relative path, except under the named top folders."""
    return {path.relative_to(root).as_posix(): path.read_bytes() for path in root.rglob("*")
            if path.is_file() and path.relative_to(root).parts[0] not in skip}
