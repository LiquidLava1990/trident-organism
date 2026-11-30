"""self_tune (P-41 S7): the core's own tuning moves, from the wakes it measured.

Moved out of core/tuning.py (Tuning.self_tune and its helpers). The kernel offers only the options it lets the cortex
move (tunable, not locked by the owner, not set by the organism or the Driver within the window, exam_every only with
the world on), each with its value and its own range; it validates and clamps every move again and applies it as the
core (core/cortex_contract.py). Standard library only.
"""

from __future__ import annotations

import math
import statistics

MIN_SAMPLES = 10  # measured runs a budget move needs
CUT_SHARE = 0.2  # share of runs that hit a limit at which the limit rises
STEPS_FLOOR = 10  # step budgets never move below this many replies
BUSY_CEILING = 1.0  # node load as a share of its busy ceiling at which the node counts as busy
FULL_MARKS_STEP = 1.5  # every family of the last exam at full marks: exams come this many times as often


def _p90(values: list) -> float:
    return statistics.quantiles(values, n=10)[-1] if len(values) > 1 else (values[0] if values else 0.0)


def _share(part: float, whole: float) -> float:
    return part / whole if whole else 0.0


def _count(record: dict, key: str) -> float:
    value = record.get(key)
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def _halfway(bounds: dict, target: float, floor: float = 0.0):
    """Halfway from the option's value toward target, never under floor, inside its range; None under a 10% step."""
    current = bounds["value"]
    value = min(bounds["high"], max(bounds["low"], floor, current + (target - current) / 2))
    if bounds["kind"] == "int":
        value = round(value)
    return None if abs(value - current) < max(1e-9, 0.1 * abs(current)) else value


def _budget_move(option: str, bounds: dict, samples: list, *, cut: float, floor: float, what: str):
    """A limit CUT_SHARE of runs hit rises by half; otherwise it moves toward twice the 90th percentile of what the
    runs that were not cut took, never under its floor."""
    if not bounds["value"]:
        return None
    if cut >= CUT_SHARE:
        value = _halfway(bounds, bounds["value"] * 1.5, floor)
        return None if value is None else {"option": option, "value": value, "reason": f"{cut:.0%} of {what} hit the limit"}
    if not samples:
        return None
    p90 = _p90(samples)
    value = _halfway(bounds, max(floor, p90 * 2), floor)
    if value is None:
        return None
    return {"option": option, "value": value, "reason": f"90th percentile of {what} {p90:.0f}, {cut:.0%} hit the limit"}


def _measured(records: list, key: str) -> list:
    return [float(record[key]) for record in records if record.get("end_reason") and isinstance(record.get(key), (int, float))]


def _wake_move(option: str, bounds: dict, records: list, measure: tuple, floor: float):
    """A wake budget from the wakes' own runs: measure is the history key and the end_reason of hitting it."""
    key, ended_by = measure
    values = _measured(records, key)
    if len(values) < MIN_SAMPLES:
        return None
    cut = _share(sum(record.get("end_reason") == ended_by for record in records), len(values))
    not_cut = _measured([record for record in records if record.get("end_reason") != ended_by], key)
    return _budget_move(option, bounds, not_cut, cut=cut, floor=floor, what=f"wake {key}")


def _lane_moves(options: dict, records: list) -> list:
    """The lane budgets from each wake's lane counts; a lane cut by a limit is no sample of what lanes need."""
    ran = [record for record in records if _count(record, "lanes") > 0 and "lane_seconds_max" in record]
    lanes = sum(_count(record, "lanes") for record in ran)
    if lanes < MIN_SAMPLES:
        return []
    finished = [record for record in ran if _count(record, "lanes") > _count(record, "lanes_timed_out") + _count(record, "lanes_step_limit")]
    moves = []
    if "lane_max_steps" in options:
        steps = [_count(record, "lane_steps_finished_max") for record in finished]
        cut = _share(sum(_count(record, "lanes_step_limit") for record in ran), lanes)
        moves.append(_budget_move("lane_max_steps", options["lane_max_steps"], steps, cut=cut, floor=STEPS_FLOOR, what="lane steps"))
    if "lane_timeout_s" in options:
        seconds = [_count(record, "lane_seconds_finished_max") for record in finished]
        cut = _share(sum(_count(record, "lanes_timed_out") for record in ran), lanes)
        moves.append(_budget_move("lane_timeout_s", options["lane_timeout_s"], seconds, cut=cut, floor=0.0, what="lane seconds"))
    return moves


def _productive(recent: list):
    """The share of graded wakes that paid; None when none was graded. Under the World reward only a wake whose exams
    were graded is (its record says graded False otherwise: it is paid later, at an exam); an older record is."""
    graded = [item for item in recent if item.get("graded", True)]
    return sum(float(item["gain"]) > 0 for item in graded) / len(graded) if graded else None


def _interval_factor(recent: list, busy: bool) -> tuple:
    failed = sum(item["verdict"] == "FAILED" for item in recent) / len(recent) if recent else 0.0
    productive = _productive(recent)
    if failed > 0.3:
        factor = 1.5
    elif productive is None:
        factor = 1.0
    else:
        factor = 0.75 if productive >= 0.5 else 1.25 if productive < 0.1 else 1.0
    return (max(factor, 1.25) if busy else factor), failed, productive


def _over_cap(option: str, bounds: dict):
    """A value above the highest the kernel offers (the owner's cap on self-tuning) comes back down to it."""
    if bounds["value"] <= bounds["high"]:
        return None
    return {"option": option, "value": bounds["high"], "reason": f"above the most self-tuning may set, {bounds['high']:g}"}


def _interval_move(bounds: dict, recent: list, node_load, slowed: bool):
    """Failures, a busy node and a slowed model lengthen the interval; productive wakes on a node with room shorten it."""
    capped = _over_cap("wake_interval_s", bounds)
    if capped is not None:
        return capped
    busy = slowed or (node_load is not None and node_load >= BUSY_CEILING)
    if len(recent) < MIN_SAMPLES and not busy:
        return None
    factor, failed, productive = _interval_factor(recent, busy)
    current = bounds["value"]
    if factor == 1.0:
        return None
    value = min(bounds["high"], max(bounds["low"], max(current, 10.0) * factor if factor > 1 else current * factor))
    if math.isclose(value, current):
        return None
    load = f", the model node at {node_load:.0%} of its busy ceiling" if node_load is not None else ""
    pace = ", the model has slowed" if slowed else ""
    paid = "no exam was graded" if productive is None else f"{productive:.0%} produced a gain"
    return {"option": "wake_interval_s", "value": round(value, 1),
            "reason": f"{failed:.0%} of recent wakes failed, {paid}{load}{pace}"}


def _practice_exams(recent: list) -> list:
    """(record, moving) of each exam wake that speaks of the exam cadence. A record with practice_gain (the World
    reward) counts when its practice results were graded, moving when they paid; a novelty sitting, which never moves
    a practice level, is left out. An older record counts by its World level before and after."""
    exams = []
    for item in recent:
        if item["loop"] != "exam":
            continue
        if "practice_gain" in item:
            if item["practice_gain"] is not None:
                exams.append((item, float(item["practice_gain"]) > 0))
        elif item["before"] is not None and item["after"] is not None:
            exams.append((item, int(item["after"]) > int(item["before"])))
    return exams


def _exam_move(bounds: dict, recent: list):
    """Exams much sooner while every family passes at full marks, sooner while practice pays, later while flat."""
    capped = _over_cap("exam_every", bounds)
    if capped is not None:
        return capped
    exams = _practice_exams(recent)
    if not exams:
        return None
    last, moving = exams[-1]
    current = bounds["value"]
    if last.get("full"):
        target, reason = min(current - 1, math.ceil(current / FULL_MARKS_STEP)), "every family passed at full marks: exams come much sooner"
    else:
        target, reason = (current - 1, "levels are moving: exams come sooner") if moving else (current + 1, "levels are flat: exams come later")
    value = int(max(bounds["low"], min(bounds["high"], target)))
    return None if value == current else {"option": "exam_every", "value": value, "reason": reason}


def tune(given: dict) -> dict:
    """The moves for the options offered, in the kernel's order: wake budgets, lane budgets, interval, exams."""
    options, records, recent = given["options"], given["records"], given["recent"]
    moves = []
    if "max_steps" in options:
        moves.append(_wake_move("max_steps", options["max_steps"], records, ("steps", "max_steps"), STEPS_FLOOR))
    if "wake_timeout_s" in options:
        moves.append(_wake_move("wake_timeout_s", options["wake_timeout_s"], records, ("wall_s", "timeout"), 0.0))
    moves.extend(_lane_moves(options, records))
    if "wake_interval_s" in options:
        moves.append(_interval_move(options["wake_interval_s"], recent, given["node_load"], given["slowed"]))
    if "exam_every" in options:
        moves.append(_exam_move(options["exam_every"], recent))
    return {"moves": [move for move in moves if move is not None]}
