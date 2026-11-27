"""Family scheduling: optimal single-machine scheduling under constraints chosen per seed.

Per seed: the objective (makespan, weighted completion, total tardiness, maximum
lateness or number of late jobs), which constraint kinds exist (release times,
precedence, forbidden maintenance windows, group setup gaps, hard deadlines)
and the setup gap. Precedence is always on. Level: more jobs (up to 9), more
constraint kinds, then one more precedence edge and one more window every three
levels. Any valid optimal schedule is accepted: the checker verifies validity
and compares the objective with a subset dynamic program.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Callable

from core.world.engine import INVALID, WRONG_ANSWER, WRONG_TYPE, FamilyDef, JsonValue

OBJECTIVES = ("makespan", "weighted", "tardiness", "lateness", "late_count")
FEATURES = ("release", "precedence", "windows", "setup", "deadline")
GROUPS = ("x", "y", "z")
MAX_JOBS = 9


@dataclass(frozen=True)
class SchedSpec:
    level: int
    objective: str
    features: frozenset[str]
    setup: int
    jobs: int
    windows: int
    available: int
    edges: int  # precedence pairs per instance


@dataclass(frozen=True)
class Job:
    name: str
    p: int
    w: int
    r: int
    due: int
    deadline: int
    group: str


@dataclass(frozen=True)
class Instance:
    jobs: tuple[Job, ...]
    preds: dict[str, frozenset[str]]
    windows: tuple[tuple[int, int], ...]
    setup: int
    available: int


def build_spec(rng: random.Random, level: int) -> SchedSpec:
    count = min(len(FEATURES), (level + 1) // 2 + 1)
    others = [f for f in FEATURES if f != "precedence"]
    jobs = min(MAX_JOBS, 3 + level)
    return SchedSpec(
        level=level, objective=rng.choice(OBJECTIVES),
        features=frozenset(["precedence", *rng.sample(others, count - 1)]),
        setup=rng.randint(1, 3), jobs=jobs, windows=1 + level // 3,
        available=rng.randint(0, 4), edges=min(jobs * (jobs - 1) // 2, jobs // 2 + level // 3),
    )


# ---------------------------------------------------------------- instance access

def _instance(spec: SchedSpec, x: JsonValue) -> Instance:
    data = x if isinstance(x, dict) else {}
    jobs = tuple(
        Job(j["id"], j["p"], j.get("w", 1), j.get("release", 0), j.get("due", 0), j.get("deadline", 10**9),
            j.get("group", "")) for j in data.get("jobs", []))
    preds: dict[str, frozenset[str]] = {job.name: frozenset() for job in jobs}
    for before, after in data.get("precedence", []):
        preds[after] = preds[after] | {before}
    windows = tuple((int(a), int(b)) for a, b in data.get("windows", []))
    return Instance(jobs, preds, windows, spec.setup if "setup" in spec.features else 0, spec.available)


def _job_cost(objective: str, job: Job, end: int) -> int:
    if objective == "weighted":
        return job.w * end
    if objective == "tardiness":
        return max(0, end - job.due)
    if objective == "lateness":
        return end - job.due
    if objective == "late_count":
        return 1 if end > job.due else 0
    return end


def _combine(objective: str, total: int | None, cost: int) -> int:
    if total is None:
        return cost
    if objective in ("makespan", "lateness"):
        return max(total, cost)
    return total + cost


def _clear_of_windows(inst: Instance, start: int, p: int) -> int:
    """Earliest t >= start such that [t, t + p) avoids every window."""
    moved = True
    while moved:
        moved = False
        for a, b in inst.windows:
            if start < b and a < start + p:
                start, moved = b, True
    return start


def place(inst: Instance, job: Job, prev: Job | None, prev_end: int, ends: dict[str, int]) -> int:
    """Earliest start for `job` appended after `prev` (the greedy step of an order)."""
    gap = inst.setup if prev is not None and prev.group != job.group else 0
    start = max(prev_end + gap, job.r, inst.available, max((ends[q] for q in inst.preds[job.name]), default=0))
    return _clear_of_windows(inst, start, job.p)


# ---------------------------------------------------------------- optimum (reference)

type Entry = tuple[int, int, tuple[tuple[str, int], ...]]  # end time, cost, (job, start) so far


def _pred_mask(inst: Instance, job: Job) -> int:
    names = inst.preds[job.name]
    return sum(1 << i for i, other in enumerate(inst.jobs) if other.name in names)


def _extend(spec: SchedSpec, inst: Instance, last: int, entry: Entry, j: int) -> Entry | None:
    """Append job j after the partial order. Every scheduled job (so every
    predecessor) already ends by `end`, so the start depends only on end and last."""
    end, cost, starts = entry
    job = inst.jobs[j]
    gap = inst.setup if last >= 0 and inst.jobs[last].group != job.group else 0
    start = _clear_of_windows(inst, max(end + gap, job.r, inst.available), job.p)
    if start + job.p > job.deadline:
        return None
    job_cost = _job_cost(spec.objective, job, start + job.p)
    new_cost = _combine(spec.objective, cost if starts else None, job_cost)
    return start + job.p, new_cost, starts + ((job.name, start),)


def _pareto(entries: list[Entry]) -> list[Entry]:
    kept: list[Entry] = []
    for entry in sorted(entries, key=lambda e: (e[0], e[1])):
        if not kept or entry[1] < kept[-1][1]:
            kept.append(entry)
    return kept


def optimum(spec: SchedSpec, inst: Instance) -> Entry | None:
    """Best (end, cost, starts) over all job orders, by dynamic programming over
    (scheduled set, last job) with a Pareto front of (end, cost); None if infeasible."""
    n = len(inst.jobs)
    masks = [_pred_mask(inst, job) for job in inst.jobs]
    layers: dict[tuple[int, int], list[Entry]] = {(0, -1): [(0, 0, ())]}
    for _ in range(n):
        nxt: dict[tuple[int, int], list[Entry]] = {}
        for (mask, last), entries in layers.items():
            for j in (j for j in range(n) if not mask >> j & 1 and not masks[j] & ~mask):
                grown = [e for e in (_extend(spec, inst, last, entry, j) for entry in entries) if e]
                nxt.setdefault((mask | 1 << j, j), []).extend(grown)
        layers = {key: _pareto(entries) for key, entries in nxt.items() if entries}
    finals = [entry for entries in layers.values() for entry in entries]
    return min(finals, key=lambda e: (e[1], e[0])) if finals else None


def reference(spec: SchedSpec, x: JsonValue) -> JsonValue:
    best = optimum(spec, _instance(spec, x))
    return dict(sorted(best[2])) if best else None


# ---------------------------------------------------------------- checking

def schedule_cost(spec: SchedSpec, inst: Instance, starts: dict[str, int]) -> int | None:
    """Objective of a schedule, or None when it breaks any rule."""
    if set(starts) != {job.name for job in inst.jobs}:
        return None
    order = sorted(inst.jobs, key=lambda job: starts[job.name])
    durations = {job.name: job.p for job in inst.jobs}
    total: int | None = None
    prev: Job | None = None
    for job in order:
        start, end = starts[job.name], starts[job.name] + job.p
        gap = inst.setup if prev is not None and prev.group != job.group else 0
        prev_end = starts[prev.name] + prev.p if prev else 0
        bad = start < max(job.r, inst.available) or (prev is not None and start < prev_end + gap) or end > job.deadline
        bad = bad or any(starts[q] + durations[q] > start for q in inst.preds[job.name])
        bad = bad or any(start < b and a < end for a, b in inst.windows)
        if bad:
            return None
        total = _combine(spec.objective, total, _job_cost(spec.objective, job, end))
        prev = job
    return total


def check(spec: SchedSpec, x: JsonValue, expected: JsonValue, got: JsonValue) -> str | None:
    if not isinstance(got, dict) or not all(type(v) is int for v in got.values()):
        return WRONG_TYPE
    inst = _instance(spec, x)
    if not isinstance(expected, dict):
        return WRONG_ANSWER
    mine = schedule_cost(spec, inst, {str(k): v for k, v in got.items()})
    if mine is None:
        return INVALID
    best = schedule_cost(spec, inst, {str(k): int(v) for k, v in expected.items() if type(v) is int})
    return None if mine == best else WRONG_ANSWER


# ---------------------------------------------------------------- generation

def _jobs(spec: SchedSpec, rng: random.Random) -> list[dict[str, JsonValue]]:
    names = rng.sample("ABCDEFGHJKLMNPQRSTUVWXYZ", spec.jobs)
    total = 0
    jobs: list[dict[str, JsonValue]] = []
    for name in names:
        p = rng.randint(1, 6)
        total += p
        job: dict[str, JsonValue] = {"id": name, "p": p}
        if spec.objective == "weighted":
            job["w"] = rng.randint(1, 5)
        if spec.objective in ("tardiness", "lateness", "late_count"):
            job["due"] = rng.randint(p, max(p, total + 4))
        if "release" in spec.features:
            job["release"] = rng.randint(0, 2 * spec.jobs)
        if "setup" in spec.features:
            job["group"] = rng.choice(GROUPS)
        jobs.append(job)
    return jobs


def _add_deadlines(spec: SchedSpec, data: dict[str, JsonValue], rng: random.Random) -> None:
    """Deadlines come from a feasible order, so every instance has a valid schedule."""
    inst = _instance(spec, data)
    order = list(inst.jobs)
    ends: dict[str, int] = {}
    prev, prev_end = None, 0
    for job in order:
        start = place(inst, job, prev, prev_end, ends)
        ends[job.name] = prev_end = start + job.p
        prev = job
    for job_data in data["jobs"]:  # type: ignore[union-attr]
        if rng.random() < 0.6:
            job_data["deadline"] = ends[job_data["id"]] + rng.randint(0, 4)  # type: ignore[index]


def make_input(spec: SchedSpec, rng: random.Random) -> JsonValue:
    jobs = _jobs(spec, rng)
    data: dict[str, JsonValue] = {"jobs": jobs}
    names = [str(j["id"]) for j in jobs]
    if "precedence" in spec.features:
        pairs = [(a, b) for i, a in enumerate(names) for b in names[i + 1:]]
        data["precedence"] = [list(e) for e in rng.sample(pairs, min(len(pairs), spec.edges))]
    if "windows" in spec.features:
        horizon = sum(int(j["p"]) for j in jobs) + 2 * spec.jobs
        starts = sorted(rng.sample(range(1, horizon), spec.windows))
        data["windows"] = [[s, s + rng.randint(1, 3)] for s in starts]
    if "deadline" in spec.features:
        _add_deadlines(spec, data, rng)
    rng.shuffle(jobs)
    return data


# ---------------------------------------------------------------- statement

OBJECTIVE_TEXT = {
    "makespan": "minimise the makespan: the largest completion time",
    "weighted": "minimise the sum over jobs of w * C (weight times completion time)",
    "tardiness": "minimise total tardiness: the sum over jobs of max(0, C - due)",
    "lateness": "minimise the maximum lateness: the largest value of C - due (it may be negative)",
    "late_count": "minimise the number of late jobs: jobs with C > due",
}
FEATURE_TEXT: dict[str, Callable[[SchedSpec], str]] = {
    "release": lambda s: "Each job has `release`: it may not start before that time.",
    "precedence": lambda s: "`precedence` lists pairs [a, b]: job b may not start before job a completes.",
    "windows": lambda s: "`windows` lists maintenance periods [a, b): no job may be in process at any time t "
               "with a <= t < b (a job occupying [S, C) must satisfy C <= a or S >= b).",
    "setup": lambda s: f"Each job has `group`. When a job directly follows (in time order on the machine) a job "
               f"of a different group, at least {s.setup} idle time units must separate them. The first job needs "
               "no setup.",
    "deadline": lambda s: "Some jobs have `deadline`: such a job must complete by then (C <= deadline). An "
                "instance always has a valid schedule.",
}


def describe(spec: SchedSpec) -> str:
    keys = ["`id` (string)", "`p` (processing time, positive integer)"]
    keys += ["`w` (weight)"] if spec.objective == "weighted" else []
    keys += ["`due` (due date)"] if spec.objective in ("tardiness", "lateness", "late_count") else []
    keys += ["`release`"] if "release" in spec.features else []
    keys += ["`group`"] if "setup" in spec.features else []
    keys += ["`deadline` (optional per job)"] if "deadline" in spec.features else []
    extra = [k for k in ("precedence", "windows") if k in spec.features]
    lines = [
        "One machine processes jobs one at a time, without interruption. Jobs start at integer times and the "
        f"machine is available from time {spec.available}, so no job may start earlier. "
        f"`x` is an object with `jobs` (a list of objects with keys {', '.join(keys)})"
        + "".join(f" and `{k}`" for k in extra) + ".",
        "A job starting at S completes at C = S + p.",
        "",
        "Rules:",
        *[f"- {FEATURE_TEXT[f](spec)}" for f in FEATURES if f in spec.features],
        "",
        f"Objective: {OBJECTIVE_TEXT[spec.objective]}.",
        "",
        "Return a JSON object mapping every job id to its integer start time. Any schedule that obeys every "
        "rule and reaches the optimal objective value is accepted; the examples show one of them.",
    ]
    return "\n".join(lines)


def difficulty(spec: SchedSpec) -> float:
    return spec.jobs + 2.0 * len(spec.features) + spec.windows + spec.edges


def hidden_count(level: int) -> int:
    return min(8 + level, 20)


FAMILY: FamilyDef[SchedSpec] = FamilyDef(
    name="scheduling",
    title="Optimal scheduling under constraints",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    check=check,
    hidden_count=hidden_count,
    reserved=True,  # the only family with many right answers and an optimisation checker
)
