"""Family rule_induction: infer a hidden list transformation from input/output examples.

Per seed: the hidden rule itself, a composition of parameterised steps (map,
filter, sort, slice, scan, rotate and others), each of a different kind. The
statement shows one trace (the list after every step, for one input) and the
worked examples. Identifiability is proven, not hoped for: every rule of the
stated shape that fits the trace is enumerated, and examples are added until
each rule that also fits the examples agrees with the hidden rule on a probe
pool drawn from the hidden-case distribution. Level: one more step every two
levels to level 16, then one every three; more examples, longer lists.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from typing import Callable

from core.world.engine import FamilyDef, GenerationError, JsonValue, rng_for, show

type Ints = list[int]


@dataclass(frozen=True)
class StepKind:
    apply: Callable[[Ints, int, int], Ints]
    sample: Callable[[random.Random], tuple[int, int]]
    vocabulary: str


def _unique(xs: Ints) -> Ints:
    return list(dict.fromkeys(xs))


def _dedupe(xs: Ints) -> Ints:
    return [v for i, v in enumerate(xs) if i == 0 or xs[i - 1] != v]


def _rotate(xs: Ints, k: int) -> Ints:
    return xs[k % len(xs):] + xs[: k % len(xs)] if xs else []


def _scan(xs: Ints) -> Ints:
    out: Ints = []
    for v in xs:
        out.append(v + (out[-1] if out else 0))
    return out


STEPS: dict[str, StepKind] = {
    "add": StepKind(lambda xs, a, b: [v + a for v in xs], lambda r: (r.choice([-5, -3, -2, -1, 1, 2, 3, 4, 7, 9]), 0),
                    "add a constant c (from -5 to 9, not 0) to every element"),
    "mul": StepKind(lambda xs, a, b: [v * a for v in xs], lambda r: (r.choice([-2, -1, 2, 3]), 0),
                    "multiply every element by a constant c (one of -2, -1, 2, 3)"),
    "mod": StepKind(lambda xs, a, b: [v % a for v in xs], lambda r: (r.randint(2, 7), 0),
                    "replace every element v by v mod m (mathematical, result 0..m-1), m from 2 to 7"),
    "abs": StepKind(lambda xs, a, b: [abs(v) for v in xs], lambda r: (0, 0),
                    "replace every element by its absolute value"),
    "keep_gt": StepKind(lambda xs, a, b: [v for v in xs if v > a], lambda r: (r.randint(-5, 15), 0),
                        "keep only elements greater than a constant t (from -5 to 15)"),
    "keep_mod": StepKind(lambda xs, a, b: [v for v in xs if v % a == b], lambda r: _mod_pair(r),
                         "keep only elements v with v mod m = r (m from 2 to 4)"),
    "reverse": StepKind(lambda xs, a, b: xs[::-1], lambda r: (0, 0), "reverse the list"),
    "sort": StepKind(lambda xs, a, b: sorted(xs, reverse=bool(a)), lambda r: (r.randint(0, 1), 0),
                     "sort ascending or descending"),
    "take": StepKind(lambda xs, a, b: xs[:a], lambda r: (r.randint(1, 5), 0),
                     "keep only the first k elements (k from 1 to 5)"),
    "drop": StepKind(lambda xs, a, b: xs[a:], lambda r: (r.randint(1, 4), 0),
                     "remove the first k elements (k from 1 to 4)"),
    "unique": StepKind(lambda xs, a, b: _unique(xs), lambda r: (0, 0),
                       "remove repeated values, keeping each value's first occurrence"),
    "dedupe": StepKind(lambda xs, a, b: _dedupe(xs), lambda r: (0, 0),
                       "collapse runs of equal adjacent elements into one"),
    "scan": StepKind(lambda xs, a, b: _scan(xs), lambda r: (0, 0),
                     "replace the list by its running sums"),
    "rotate": StepKind(lambda xs, a, b: _rotate(xs, a), lambda r: (r.randint(1, 4), 0),
                       "rotate left by k (k from 1 to 4)"),
}


def _mod_pair(rng: random.Random) -> tuple[int, int]:
    m = rng.randint(2, 4)
    return m, rng.randrange(m)



type Step = tuple[str, int, int]
type Steps = tuple[Step, ...]

PARAMS: dict[str, tuple[tuple[int, int], ...]] = {
    "add": tuple((c, 0) for c in range(-5, 10) if c), "mul": ((-2, 0), (-1, 0), (2, 0), (3, 0)),
    "mod": tuple((m, 0) for m in range(2, 8)), "abs": ((0, 0),), "keep_gt": tuple((t, 0) for t in range(-5, 16)),
    "keep_mod": tuple((m, r) for m in range(2, 5) for r in range(m)), "reverse": ((0, 0),),
    "sort": ((0, 0), (1, 0)), "take": tuple((k, 0) for k in range(1, 6)), "drop": tuple((k, 0) for k in range(1, 5)),
    "unique": ((0, 0),), "dedupe": ((0, 0),), "scan": ((0, 0),), "rotate": tuple((k, 0) for k in range(1, 5)),
}
SINGLES: tuple[Step, ...] = tuple((kind, a, b) for kind, params in PARAMS.items() for a, b in params)
MAX_RULE_SPACE = 3000  # rules of the stated shape that fit the trace; above this another trace or rule is drawn
TRACE_TRIES = 24
POOL_SIZE = 240
MAX_DRAWS = 3000


@dataclass(frozen=True)
class InductionSpec:
    level: int
    steps: Steps
    max_len: int
    trace: tuple[int, ...]  # input whose list after every step is shown


def step_count(level: int) -> int:
    """One more step every two levels to level 16, then one every three levels."""
    count = 1 + level // 2 if level <= 16 else 9 + (level - 16) // 3
    return min(len(STEPS), count)


def run_steps(steps: Steps, xs: Ints) -> Ints:
    for kind, a, b in steps:
        xs = STEPS[kind].apply(xs, a, b)
    return xs


def reference(spec: InductionSpec, x: JsonValue) -> JsonValue:
    return run_steps(spec.steps, [int(v) for v in x] if isinstance(x, list) else [])


def trace_lists(steps: Steps, xs: Ints) -> list[Ints]:
    """The input followed by the list after each step."""
    out = [list(xs)]
    for kind, a, b in steps:
        out.append(STEPS[kind].apply(out[-1], a, b))
    return out


def step_candidates(before: Ints, after: Ints) -> list[Step]:
    """Every single step of any kind and constant that turns `before` into `after`."""
    return [s for s in SINGLES if STEPS[s[0]].apply(list(before), s[1], s[2]) == after]


def _walk(per_step: list[list[Step]], prefix: Steps, out: list[Steps], limit: int) -> bool:
    """Depth-first over the per-step candidates, kinds distinct; False once more than `limit` rules exist."""
    if len(prefix) == len(per_step):
        out.append(prefix)
        return len(out) <= limit
    used = {kind for kind, _, _ in prefix}
    for step in per_step[len(prefix)]:
        if step[0] not in used and not _walk(per_step, prefix + (step,), out, limit):
            return False
    return True


def rule_space(steps: Steps, trace: Ints, limit: int = MAX_RULE_SPACE) -> list[Steps] | None:
    """Every rule of the stated shape (len(steps) steps, distinct kinds) that reproduces the trace.

    None when there are more than `limit`. The hidden rule is always among them.
    """
    lists = trace_lists(steps, trace)
    per_step = [step_candidates(a, b) for a, b in zip(lists, lists[1:], strict=False)]
    out: list[Steps] = []
    return out if _walk(per_step, (), out, limit) else None


def _probe(max_len: int) -> list[Ints]:
    rng = random.Random(max_len * 104729)
    return [[rng.randint(-20, 30) for _ in range(rng.randint(0, max_len))] for _ in range(40)]


def _every_step_matters(steps: Steps, probes: list[Ints]) -> bool:
    full = [run_steps(steps, p) for p in probes]
    if all(out == p for out, p in zip(full, probes, strict=True)):
        return False
    for i in range(len(steps)):
        reduced = steps[:i] + steps[i + 1:]
        if all(run_steps(reduced, p) == out for p, out in zip(probes, full, strict=True)):
            return False
    return sum(1 for out in full if out) * 2 >= len(full)


def _random_list(level: int, max_len: int, rng: random.Random) -> Ints:
    spread = 20 + level
    xs = [rng.randint(-spread, spread + 10) for _ in range(rng.randint(2, max_len))]
    for i in range(1, len(xs)):
        if rng.random() < 0.15:
            xs[i] = xs[i - 1]
    return xs


def _trace_width(steps: Steps, xs: Ints) -> int:
    """Upper bound on the rules that fit this trace: the product of per-step candidate counts."""
    width = 1
    lists = trace_lists(steps, xs)
    for before, after in zip(lists, lists[1:], strict=False):
        width *= len(step_candidates(before, after))
    return width


def _choose_trace(steps: Steps, level: int, max_len: int) -> tuple[int, ...] | None:
    """The candidate input that pins the steps best, if it leaves at most MAX_RULE_SPACE rules."""
    rng = rng_for("rule_induction_trace", repr(steps))
    options = [_random_list(level, max_len, rng) for _ in range(TRACE_TRIES)]
    best = min(options, key=lambda xs: _trace_width(steps, xs))
    return tuple(best) if rule_space(steps, best) is not None else None


def build_spec(rng: random.Random, level: int) -> InductionSpec:
    count, max_len = step_count(level), 6 + level
    probes = _probe(max_len)
    for _ in range(MAX_DRAWS):
        kinds = rng.sample(sorted(STEPS), count)
        steps = tuple((k, *STEPS[k].sample(rng)) for k in kinds)
        if not _every_step_matters(steps, probes):
            continue
        trace = _choose_trace(steps, level, max_len)
        if trace is not None:
            return InductionSpec(level, steps, max_len, trace)
    raise GenerationError(
        f"rule_induction found no identifiable {count}-step rule at level {level} in {MAX_DRAWS} draws. "
        "This is a World bug: widen the step kinds or lower step_count."
    )


def _pool(spec: InductionSpec) -> list[Ints]:
    """Probe inputs from the hidden-case distribution; identifiability is proven on them."""
    rng = rng_for("rule_induction_pool", repr(spec.steps))
    return [_random_list(spec.level, spec.max_len, rng) for _ in range(POOL_SIZE)]


def _agree(rules: list[Steps], x: Ints, want: Ints) -> list[Steps]:
    return [rule for rule in rules if run_steps(rule, x) == want]


def disambiguating_examples(spec: InductionSpec, chosen: list[JsonValue]) -> list[JsonValue]:
    """The trace input, then pool inputs until every rule that fits all examples matches the hidden rule.

    After this, any rule of the stated shape that is consistent with the trace and
    the examples gives the hidden rule's answer on every pool input.
    """
    rivals = [rule for rule in rule_space(spec.steps, list(spec.trace)) or [] if rule != spec.steps]
    for x in chosen:
        rivals = _agree(rivals, [int(v) for v in x], run_steps(spec.steps, [int(v) for v in x]))  # type: ignore[union-attr]
    extras: list[JsonValue] = [list(spec.trace)]
    pool = _pool(spec)
    answers = [run_steps(spec.steps, x) for x in pool]
    while rivals:
        splits = [sum(1 for r in rivals if run_steps(r, x) != want) for x, want in zip(pool, answers, strict=True)]
        best = max(range(len(pool)), key=splits.__getitem__)
        if splits[best] == 0:
            break
        extras.append(pool[best])
        rivals = _agree(rivals, pool[best], answers[best])
    return extras


def make_input(spec: InductionSpec, rng: random.Random) -> JsonValue:
    return _random_list(spec.level, spec.max_len, rng)


def _trace_text(spec: InductionSpec) -> list[str]:
    lists = trace_lists(spec.steps, list(spec.trace))
    rows = [f"- input: `{show(lists[0])}`"]
    rows += [f"- after step {i}: `{show(xs)}`" for i, xs in enumerate(lists[1:], start=1)]
    return ["Trace of one input (it is also one of the worked examples), showing the list after every step:", "",
            *rows]


def describe(spec: InductionSpec) -> str:
    vocabulary = [f"- {STEPS[k].vocabulary}" for k in sorted(STEPS)]
    return "\n".join([
        f"`x` is a JSON list of integers (length 2 to {spec.max_len}, values {-20 - spec.level} to "
        f"{30 + spec.level}). A hidden rule maps it "
        "to a JSON list of integers. Find the rule from the trace and the worked examples below and implement it.",
        "",
        f"The rule applies exactly {len(spec.steps)} step(s) in sequence, each of a different kind, chosen from "
        "the kinds below (each with its own fixed constant where it has one). Every step changes the result "
        "for at least one possible input.",
        "",
        *vocabulary,
        "",
        *_trace_text(spec),
    ])


def difficulty(spec: InductionSpec) -> float:
    return 3.0 * len(spec.steps) + spec.max_len / 4


def example_count(level: int) -> int:
    return 6 + 2 * level


FAMILY: FamilyDef[InductionSpec] = FamilyDef(
    name="rule_induction",
    title="Rule induction from examples",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    example_count=example_count,
    extend_examples=disambiguating_examples,
    reserved=True,  # the only family whose rule is never stated: induction, not specification following
)
