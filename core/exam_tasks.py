"""An exam task as the core keeps it, how it is stated and graded, and what one run found (split from core.exams).

A dialect item (core.world.dialects) is stated and graded through its own module; every other task through the World."""

from __future__ import annotations

import json
import logging
import secrets
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from core import world
from core.errors import SeedError
from core.world import dialects
from core.world.engine import paid_share

type Grader = Callable[[world.RunCases, int], world.WorldVerdict]

PRACTICE, RESERVED = "practice", "reserved"
RELIABILITY_RUNS = 3  # runs of each novelty task, each on its own nonce
LEDGER_ONLY_TEXT = ("{family} is stated and graded only through the core's ledger, and {task_id} reached the bare-seed "
                    "path without it. This is a core bug: pass the ledger view (core.exam_memory_desk.MemoryDesk)")

log = logging.getLogger("organism.exam_tasks")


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
    revision: int = dialects.P57  # a dialect item's revision (core.world.dialects): it is stated and graded by it (P-59)
    # a P59 item's worked example inputs, stored at issue so a later process never recomputes them (P-59 review)
    examples: tuple[world.JsonValue, ...] = ()

    def as_dict(self) -> dict[str, object]:
        """The task for state: a dialect's fields only for a dialect, its revision and worked examples only when not
        P57 (P-59)."""
        task = {"family": self.family, "level": self.level, "seed": self.seed, "task_id": self.task_id}
        if not self.dialect:
            return task
        revised = {"revision": self.revision} if self.revision != dialects.P57 else {}
        stored = {"examples": list(self.examples)} if self.examples and self.revision != dialects.P57 else {}
        return task | {"dialect": list(self.dialect), "k": self.k, "nonces": list(self.nonces)} | revised | stored

    @classmethod
    def from_dict(cls, raw: dict[str, object]) -> ExamTask:
        """The task as_dict wrote (a record from before dialects has no dialect, one from before nonces none, one from
        before P-59 no revision: P57, and none before the P-59 review worked examples)."""
        dialect, nonces, examples = raw.get("dialect"), raw.get("nonces"), raw.get("examples")
        return cls(str(raw["family"]), int(raw["level"]), int(raw["seed"]), str(raw["task_id"]),  # type: ignore[call-overload]
                   tuple(str(rule) for rule in dialect) if isinstance(dialect, list) else (), int(raw.get("k") or 0),  # type: ignore[call-overload]
                   tuple(int(nonce) for nonce in nonces) if isinstance(nonces, list) else (),
                   int(raw.get("revision") or dialects.P57),  # type: ignore[call-overload]
                   _valid_examples(examples, str(raw["task_id"])))

    def stored_examples(self) -> list[world.JsonValue] | None:
        """The worked examples kept at issue, or None when the record has none (the World computes them)."""
        return list(self.examples) if self.examples else None

    def nonce(self, run: int) -> int:
        """The nonce run number run is graded at: the stored one (admission proved it), else a fresh secret one. Never a
        fixed public nonce: a solver could precompute the hidden cases at it."""
        return self.nonces[run] if run < len(self.nonces) else secrets.randbits(62)


def _valid_examples(examples: object, task_id: str) -> tuple[world.JsonValue, ...]:
    """Stored worked examples when they are a list of JSON values, else () so the World recomputes them: a malformed
    record in core state is logged and never crashes stating or grading."""
    if examples is None:
        return ()
    try:
        if not isinstance(examples, list):
            raise TypeError(f"a {type(examples).__name__}, not a list")
        json.dumps(examples, allow_nan=False)
    except (TypeError, ValueError) as error:
        log.warning("exam task %s: its stored worked examples are not a list of JSON values (%s); they are recomputed "
                    "instead. Check what wrote the task's \"examples\" in state/world.json.", task_id, error)
        return ()
    return tuple(examples)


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


class MemoryView(Protocol):
    """The ledger view a ledger_only family is stated and graded through (core.exam_memory_desk.MemoryDesk)."""

    def statement(self, task: ExamTask) -> world.WorldTask: ...

    def grade(self, task: ExamTask, run_cases: world.RunCases, nonce: int) -> world.WorldVerdict: ...


def _ledger_view(task: ExamTask, memory: MemoryView | None) -> MemoryView | None:
    """The view to state task through: memory for a ledger_only family (SeedError without one), else None."""
    if not world.family_def(task.family).ledger_only:
        return None
    if memory is None:
        raise SeedError(LEDGER_ONLY_TEXT.format(family=task.family, task_id=task.task_id))
    return memory


def generated(task: ExamTask, memory: MemoryView | None = None) -> world.WorldTask:
    """The task as the World states it: a ledger_only family through its ledger view, a dialect item through
    core.world.dialects, any other through world.generate."""
    view = _ledger_view(task, memory)
    if view is not None:
        return view.statement(task)
    if task.dialect:
        return dialects.issue(task.family, task.level, frozenset(task.dialect), task.seed, task.k, revision=task.revision,
                              examples=task.stored_examples())
    return world.generate(task.family, task.level, task.seed)


def grader(task: ExamTask, stated: world.WorldTask, memory: MemoryView | None = None) -> Grader:
    """How the task's solution is graded on hidden cases from a nonce."""
    view = _ledger_view(task, memory)
    if view is not None:
        return lambda run_cases, nonce: view.grade(task, run_cases, nonce)
    if task.dialect:
        dropped, examples = frozenset(task.dialect), task.stored_examples()
        return lambda run_cases, nonce: dialects.verify(stated, dropped, task.k, run_cases, nonce, revision=task.revision,
                                                        examples=examples)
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
