"""Dialect items at a novelty sitting (P-57 Part 3): issuing the items core.novelty picks, and counting one meeting
(split from core.exams). A dialect's first run pays as novelty, its runs count toward reliability, and no practice
level moves."""

from __future__ import annotations

import random

from core import novelty, world
from core.exam_tasks import ExamTask, Graded, count_reliability, first_share, full_marks
from core.outcome import NOVELTY_CREDIT, FamilyGain
from core.world import dialects


def dialect_tasks(data: dict[str, object], count: int, rng: random.Random, taken: set[str],
                  exam: int) -> list[tuple[ExamTask, world.WorldTask]]:
    """Up to count dialect items for exam (core.novelty.pick), each issued as its task."""
    return [_issued(item) for item in novelty.pick(data, count, rng, taken, exam)]


def record_dialect(data: dict[str, object], exam: int, task: ExamTask, runs: list[Graded]) -> tuple[str, FamilyGain]:
    """A dialect item's one meeting: its first run's share of telling hidden cases passed above what one constant
    answer passes pays as novelty (novel_share), its runs count toward reliability, and no practice level moves."""
    share, paid = first_share(runs), round(runs[0].paid(), 3)
    novelty.record_meeting(data, exam, task.family, share, runs[0].passed)
    count_reliability(data, runs)
    passes = sum(run.passed for run in runs)
    text = f"{task.family} (dialect, level {task.level}) passed {passes} of {len(runs)} runs, {share:.0%} of the cases at first"
    return text, FamilyGain(task.family, full_marks=full_marks(runs[0]), novel_share=paid, credit_key=NOVELTY_CREDIT)


def _issued(item: novelty.Item) -> tuple[ExamTask, world.WorldTask]:
    generated = dialects.issue(item.family, item.level, item.dropped, item.seed, item.k)
    return (ExamTask(item.family, item.level, item.seed, generated.task_id, tuple(sorted(item.dropped)), item.k, item.nonces),
            generated)
