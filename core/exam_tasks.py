"""An exam task as the core keeps it, how it is stated and graded, and what one run found (split from core.exams).

A dialect item (core.world.dialects) is stated and graded through its own module; every other task through the World."""

from __future__ import annotations

import secrets
from collections.abc import Callable
from dataclasses import dataclass

from core import world
from core.world import dialects
from core.world.engine import paid_share

type Grader = Callable[[world.RunCases, int], world.WorldVerdict]

PRACTICE, RESERVED = "practice", "reserved"
RELIABILITY_RUNS = 3  # runs of each novelty task, each on its own nonce


@dataclass(frozen=True)
class ExamTask:
    """One task of an open exam, as kept in state (never its hidden cases)."""

    family: str
    level: int
    seed: int
    task_id: str
    dialect: tuple[str, ...] = ()  # a dialect item's ignored rules (core.world.dialects): in state only, never its folder
    k: int = 0  # the most rules a dialect item's statement says may be ignored
    nonces: tuple[int, ...] = ()  # a dialect item's graded nonces, each proven at admission; () draws fresh ones

    def as_dict(self) -> dict[str, object]:
        task = {"family": self.family, "level": self.level, "seed": self.seed, "task_id": self.task_id}
        return task | ({"dialect": list(self.dialect), "k": self.k, "nonces": list(self.nonces)} if self.dialect else {})

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> ExamTask:
        """The task as_dict wrote (a record from before dialects has no dialect, one from before nonces none)."""
        dialect, nonces = raw.get("dialect"), raw.get("nonces")
        return cls(str(raw["family"]), int(raw["level"]), int(raw["seed"]), str(raw["task_id"]),  # type: ignore[call-overload]
                   tuple(str(rule) for rule in dialect) if isinstance(dialect, list) else (), int(raw.get("k") or 0),  # type: ignore[call-overload]
                   tuple(int(nonce) for nonce in nonces) if isinstance(nonces, list) else ())

    def nonce(self, run: int) -> int:
        """The nonce run number run is graded at: the stored one (admission proved it), else a fresh secret one. Never a
        fixed public nonce: a solver could precompute the hidden cases at it."""
        return self.nonces[run] if run < len(self.nonces) else secrets.randbits(62)


@dataclass(frozen=True)
class Graded:
    """What one verification found: passed, hidden cases passed of total, and how many of them one constant answer
    passes (the baseline pay starts above)."""

    passed: bool
    cases_passed: int
    cases_total: int
    baseline: int = 0

    def paid(self) -> float:
        """The share of cases passed above the constant baseline (core.world.engine.paid_share)."""
        return paid_share(self.cases_passed, self.cases_total, self.baseline)


def generated(task: ExamTask) -> world.WorldTask:
    """The task as the World states it: a dialect item through core.world.dialects, any other through world.generate."""
    if task.dialect:
        return dialects.issue(task.family, task.level, frozenset(task.dialect), task.seed, task.k)
    return world.generate(task.family, task.level, task.seed)


def grader(task: ExamTask, stated: world.WorldTask) -> Grader:
    """How the task's solution is graded on hidden cases from a nonce."""
    if task.dialect:
        dropped = frozenset(task.dialect)
        return lambda run_cases, nonce: dialects.verify(stated, dropped, task.k, run_cases, nonce)
    return lambda run_cases, nonce: world.verify(stated, run_cases, nonce)


def no_solution(inputs: list[world.JsonValue]) -> list[world.JsonValue]:
    """The answers of a task with no solution written: an error for every case, so its count is graded without a run."""
    return [{"__error__": "no solution"} for _ in inputs]


def full_marks(run: Graded) -> bool:
    return run.passed and run.cases_passed == run.cases_total


def first_share(runs: list[Graded]) -> float:
    """The share of hidden cases the first run passed (the run levels and first meetings count)."""
    return share(runs[0].cases_passed, runs[0].cases_total) or 0.0


def count_reliability(data: dict[str, object], runs: list[Graded]) -> None:
    """Repeated runs of one novelty task: the reliability gauge."""
    reliability: dict[str, int] = data["reliability"]  # type: ignore[assignment]
    reliability["runs"] += len(runs)
    reliability["passes"] += sum(run.passed for run in runs)


def share(passed: int, total: int) -> float | None:
    return round(passed / total, 3) if total else None
