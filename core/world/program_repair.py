"""Family program_repair: someone else's faulty program plus the intent it was meant to meet.

Per seed: which pipeline stages the program has, their constants, the final
reducer, and which faults are planted. The statement gives each stage's intent
without its constants, so the code must be read, and the faults are of named
kinds with rising subtlety: a wrong operator (level 1), swapped arguments
(level 3), an off-by-one boundary (level 5), a missing edge case (level 7),
state carried between calls (level 10) and, from level 13, a pair of faults
that interact (together they behave unlike either alone). Fault count is
1 + (level - 1) // 3. Every stateless fault gets a witness input in every
hidden case set, so leaving any of them in fails grading.
"""

from __future__ import annotations

import operator
import random
from dataclasses import dataclass
from typing import Callable

from core.world.engine import FamilyDef, GenerationError, JsonValue, rng_for

type Ints = list[int]
type Value = Ints | int
type State = dict[str, set[int]]

CRASH: JsonValue = {"__error__": "exception"}
KIND_UNLOCK = {"operator": 1, "swap": 3, "off_by_one": 5, "edge": 7, "state": 10}
INTERACTION_LEVEL = 13
INTERACTION_PROBES = 3  # probes (of PROBES) on which the pair must behave unlike its faults alone
PROBES = 60
MAX_DRAWS = 400
WITNESS_DRAWS = 80
KIND_WORDS = {
    "operator": "a wrong operator or function", "swap": "swapped arguments or operands",
    "off_by_one": "an off-by-one boundary or index", "edge": "a missing edge case",
    "state": "state kept between calls of solve",
}


@dataclass(frozen=True)
class Site:
    options: tuple[tuple[str, str], ...]  # (code text, fault kind); option 0 is the intended code


@dataclass(frozen=True)
class Stage:
    kind: str
    params: tuple[int, ...]
    intent: str
    lines: tuple[str, ...]  # may hold <<n>> placeholders for sites
    sites: tuple[Site, ...]


@dataclass(frozen=True)
class Fault:
    stage: int
    site: int
    option: int
    kind: str


@dataclass(frozen=True)
class RepairSpec:
    level: int
    stages: tuple[Stage, ...]
    faults: tuple[Fault, ...]
    interaction: tuple[int, int] | None  # indices into faults of a pair that interacts
    max_len: int


def _site(*options: tuple[str, str]) -> Site:
    return Site(options)


# ---------------------------------------------------------------- stages

def _filter_mod(rng: random.Random) -> Stage:
    m = rng.randint(2, 5)
    r = rng.randrange(m)
    return Stage("filter_mod", (m, r), "Keep only the values whose remainder modulo the modulus in the code equals the "
                 "residue in the code, keeping order. The remainder is the mathematical one, never negative.",
                 (f"xs = [v for v in xs if <<0>> <<1>> {r}]",),
                 (_site((f"v % {m}", ""), (f"{m} % v", "swap")), _site(("==", ""), ("!=", "operator"))))


def _filter_cmp(rng: random.Random) -> Stage:
    t = rng.randint(-5, 15)
    strict = rng.random() < 0.5
    op, other = (">", ">=") if strict else (">=", ">")
    words = "strictly greater than" if strict else "greater than or equal to"
    return Stage("filter_cmp", (t, int(strict)), f"Keep only the values {words} the threshold in the code, keeping order.",
                 (f"xs = [v for v in xs if v <<0>> {t}]",), (_site((op, ""), (other, "off_by_one"), ("<", "operator")),))


def _affine(rng: random.Random) -> Stage:
    a, b = rng.randint(2, 4), rng.randint(1, 9)
    return Stage("affine", (a, b), "Replace each value v by v times the factor in the code, plus the offset in the code.",
                 (f"xs = [v * {a} <<0>> {b} for v in xs]",), (_site(("+", ""), ("-", "operator")),))


def _prefix(rng: random.Random) -> Stage:
    return Stage("prefix", (), "Replace the list by its running sums: element i becomes the sum of the first i + 1 values.",
                 ("total = 0", "out = []", "for v in xs:", "    total <<0>> v", "    out.append(total)", "xs = out"),
                 (_site(("+=", ""), ("-=", "operator")),))


def _diffs(rng: random.Random) -> Stage:
    return Stage("diffs", (), "Replace the list by the differences of neighbours: element i becomes xs[i + 1] - xs[i], "
                 "so the result is one shorter (fewer than two values give an empty list).",
                 ("xs = [<<0>> for i in range(len(xs)<<1>>)]",),
                 (_site(("xs[i + 1] - xs[i]", ""), ("xs[i] - xs[i + 1]", "swap")),
                  _site((" - 1", ""), (" - 2", "off_by_one"))))


def _clamp(rng: random.Random) -> Stage:
    lo = rng.randint(-5, 5)
    hi = lo + rng.randint(5, 20)
    return Stage("clamp", (lo, hi), "Clamp each value into the range given by the two bounds in the code (values below "
                 "the lower bound become it, values above the upper bound become it).",
                 ("xs = [<<0>> for v in xs]",),
                 (_site((f"min(max(v, {lo}), {hi})", ""), (f"min(max(v, {hi}), {lo})", "swap"),
                        (f"max(min(v, {lo}), {hi})", "operator")),))


def _dedupe(rng: random.Random) -> Stage:
    return Stage("dedupe", (), "Collapse every run of equal adjacent values into a single value.",
                 ("out = []", "for v in xs:", "    if <<0>>:", "        out.append(v)", "xs = out"),
                 (_site(("not out or out[-1] != v", ""), ("not out or out[0] != v", "off_by_one"),
                        ("out[-1] != v", "edge")),))


def _rotate(rng: random.Random) -> Stage:
    k = rng.randint(1, 7)
    return Stage("rotate", (k,), "Rotate left by the amount in the code: the value at index (amount mod n) moves to the "
                 "front, n being the length. An empty list stays empty.",
                 ("<<0>>", f"    k = {k} <<1>> len(xs)", "    xs = <<2>>"),
                 (_site(("if xs:", ""), ("if xs is not None:", "edge")), _site(("%", ""), ("//", "operator")),
                  _site(("xs[k:] + xs[:k]", ""), ("xs[:k] + xs[k:]", "swap"))))


def _chunks(rng: random.Random) -> Stage:
    c = rng.randint(2, 4)
    return Stage("chunks", (c,), "Cut the list into consecutive chunks of the size in the code (the last chunk may be "
                 "shorter) and reverse the order of the values inside each chunk.",
                 ("out = []", f"for i in range(0, <<0>>, {c}):", f"    out.extend(reversed(xs[i:i + {c}]))", "xs = out"),
                 (_site(("len(xs)", ""), (f"len(xs) - {c} + 1", "edge"), ("len(xs) - 1", "off_by_one")),))


def _sort_mod(rng: random.Random) -> Stage:
    m = rng.randint(3, 6)
    return Stage("sort_mod", (m,), "Sort by (v mod m) ascending, ties by v ascending, m being the modulus in the code.",
                 ("xs = sorted(xs, key=lambda v: <<0>>)",),
                 (_site((f"(v % {m}, v)", ""), (f"(v, v % {m})", "swap"), (f"(v % {m}, -v)", "operator")),))


def _scale_index(rng: random.Random) -> Stage:
    return Stage("scale_index", (), "Multiply the value at 0-based index i by i + 1.",
                 ("xs = [v * (i <<0>>) for i, v in enumerate(xs)]",),
                 (_site(("+ 1", ""), ("- 1", "operator"), ("+ 2", "off_by_one")),))


def _drop_every(rng: random.Random) -> Stage:
    n = rng.randint(2, 4)
    return Stage("drop_every", (n,), "Delete every value whose 1-based position is a multiple of the number in the code.",
                 (f"xs = [v for i, v in enumerate(xs) if <<0>> % {n} != 0]",), (_site(("(i + 1)", ""), ("i", "off_by_one")),))


def _unique(rng: random.Random) -> Stage:
    return Stage("unique", (), "Keep only the first occurrence of each value, in order. Every call of solve is "
                 "independent of the calls before it.",
                 ("seen = <<0>>", "out = []", "for v in xs:", "    if v not in seen:", "        seen.add(v)",
                  "        out.append(v)", "xs = out"),
                 (_site(("set()", ""), ("_SEEN", "state")),))


def _sum_abs(rng: random.Random) -> Stage:
    return Stage("sum_abs", (), "Return the sum of the absolute values (0 for an empty list).",
                 ("return sum(<<0>>(v) for v in xs)",), (_site(("abs", ""), ("int", "operator")),))


def _alt_sum(rng: random.Random) -> Stage:
    return Stage("alt_sum", (), "Return xs[0] - xs[1] + xs[2] - xs[3] + ... (0 for an empty list).",
                 ("return sum(v if i % 2 <<0>> 0 else -v for i, v in enumerate(xs))",), (_site(("==", ""), ("!=", "operator")),))


def _max_default(rng: random.Random) -> Stage:
    d = rng.randint(-9, -1)
    return Stage("max_default", (d,), "Return the largest value, or the default number in the code for an empty list.",
                 ("return <<0>>",),
                 (_site((f"max(xs) if xs else {d}", ""), ("max(xs)", "edge"), (f"min(xs) if xs else {d}", "operator")),))


def _count_pos(rng: random.Random) -> Stage:
    return Stage("count_pos", (), "Return how many values are strictly positive.",
                 ("return sum(1 for v in xs if v <<0>> 0)",), (_site((">", ""), (">=", "off_by_one"), ("<", "operator")),))


def _mean_floor(rng: random.Random) -> Stage:
    d = rng.randint(-9, -1)
    return Stage("mean_floor", (d,), "Return the floor of the mean, sum // length, or the default number in the code for "
                 "an empty list.",
                 ("return <<0>>",),
                 (_site((f"sum(xs) // len(xs) if xs else {d}", ""), ("sum(xs) // len(xs)", "edge"),
                        (f"sum(xs) // (len(xs) + 1) if xs else {d}", "off_by_one"),
                        (f"len(xs) // sum(xs) if xs else {d}", "swap")),))


MIDDLE: tuple[Callable[[random.Random], Stage], ...] = (
    _filter_mod, _filter_cmp, _affine, _prefix, _diffs, _clamp, _dedupe, _rotate, _chunks, _sort_mod,
    _scale_index, _drop_every, _unique)
FINAL: tuple[Callable[[random.Random], Stage], ...] = (_sum_abs, _alt_sum, _max_default, _count_pos, _mean_floor)
FINAL_KINDS = frozenset({"sum_abs", "alt_sum", "max_default", "count_pos", "mean_floor"})
SHARED_STATE_LINE = "_SEEN = set()  # shared helper cache"


# ---------------------------------------------------------------- behaviour of the program text

CMP: dict[str, Callable[[int, int], bool]] = {
    "==": operator.eq, "!=": operator.ne, ">": operator.gt, ">=": operator.ge, "<": operator.lt}


def _prefix_sums(xs: Ints, subtract: bool) -> Ints:
    total, out = 0, []
    for v in xs:
        total = total - v if subtract else total + v
        out.append(total)
    return out


def _dedupe_as_written(xs: Ints, option: int) -> Ints:
    out: Ints = []
    for v in xs:
        if option == 2:
            keep = out[-1] != v  # raises IndexError on the first value, as the faulty text does
        else:
            keep = not out or out[0 if option == 1 else -1] != v
        if keep:
            out.append(v)
    return out


def _rotate_as_written(xs: Ints, k: int, c: tuple[int, ...]) -> Ints:
    if not xs and c[0] == 0:
        return xs
    shift = k % len(xs) if c[1] == 0 else k // len(xs)
    return xs[shift:] + xs[:shift] if c[2] == 0 else xs[:shift] + xs[shift:]


def _unique_as_written(xs: Ints, shared: bool, state: State) -> Ints:
    seen = state["seen"] if shared else set()
    out: Ints = []
    for v in xs:
        if v not in seen:
            seen.add(v)
            out.append(v)
    return out


def _clamp_as_written(v: int, lo: int, hi: int, option: int) -> int:
    if option == 1:
        return min(max(v, hi), lo)
    if option == 2:
        return max(min(v, lo), hi)
    return min(max(v, lo), hi)


def _sort_key(m: int, option: int) -> Callable[[int], tuple[int, int]]:
    if option == 1:
        return lambda v: (v, v % m)
    if option == 2:
        return lambda v: (v % m, -v)
    return lambda v: (v % m, v)


def _mean_as_written(xs: Ints, d: int, option: int) -> int:
    if option == 1 or xs:
        if option == 3:
            return len(xs) // sum(xs)
        return sum(xs) // (len(xs) + (1 if option == 2 else 0))
    return d


def _behaviour(stage: Stage, xs: Ints, c: tuple[int, ...], state: State) -> Value:
    """What the stage's code does with these site options. Mirrors the builders above, option for option."""
    p = stage.params
    table: dict[str, Callable[[], Value]] = {
        "filter_mod": lambda: [v for v in xs if CMP[("==", "!=")[c[1]]](v % p[0] if c[0] == 0 else p[0] % v, p[1])],
        "filter_cmp": lambda: [v for v in xs if CMP[stage.sites[0].options[c[0]][0]](v, p[0])],
        "affine": lambda: [v * p[0] + p[1] if c[0] == 0 else v * p[0] - p[1] for v in xs],
        "prefix": lambda: _prefix_sums(xs, c[0] == 1),
        "diffs": lambda: [xs[i + 1] - xs[i] if c[0] == 0 else xs[i] - xs[i + 1] for i in range(len(xs) - 1 - c[1])],
        "clamp": lambda: [_clamp_as_written(v, p[0], p[1], c[0]) for v in xs],
        "dedupe": lambda: _dedupe_as_written(xs, c[0]),
        "rotate": lambda: _rotate_as_written(xs, p[0], c),
        "chunks": lambda: [v for i in range(0, len(xs) - (0, p[0] - 1, 1)[c[0]], p[0]) for v in reversed(xs[i:i + p[0]])],
        "sort_mod": lambda: sorted(xs, key=_sort_key(p[0], c[0])),
        "scale_index": lambda: [v * (i + (1, -1, 2)[c[0]]) for i, v in enumerate(xs)],
        "drop_every": lambda: [v for i, v in enumerate(xs) if (i + 1 - c[0]) % p[0] != 0],
        "unique": lambda: _unique_as_written(xs, c[0] == 1, state),
        "sum_abs": lambda: sum(abs(v) if c[0] == 0 else int(v) for v in xs),
        "alt_sum": lambda: sum(v if (i % 2 == 0) == (c[0] == 0) else -v for i, v in enumerate(xs)),
        "max_default": lambda: (min if c[0] == 2 else max)(xs) if xs or c[0] == 1 else p[0],
        "count_pos": lambda: sum(1 for v in xs if CMP[(">", ">=", "<")[c[0]]](v, 0)),
        "mean_floor": lambda: _mean_as_written(xs, p[0], c[0]),
    }
    return table[stage.kind]()


def _options(spec: RepairSpec, faults: tuple[Fault, ...], s_index: int) -> tuple[int, ...]:
    chosen = {(f.stage, f.site): f.option for f in faults}
    return tuple(chosen.get((s_index, i), 0) for i in range(len(spec.stages[s_index].sites)))


def _run_once(spec: RepairSpec, faults: tuple[Fault, ...], x: JsonValue, state: State) -> JsonValue:
    value: Value = [int(v) for v in x] if isinstance(x, list) else []
    try:
        for s_index, stage in enumerate(spec.stages):
            value = _behaviour(stage, value if isinstance(value, list) else [], _options(spec, faults, s_index), state)
    except (ArithmeticError, IndexError, ValueError):  # what the faulty text raises: x % 0, out[-1] of [], max([])
        return CRASH
    return value


def run_program(spec: RepairSpec, faults: tuple[Fault, ...], inputs: list[JsonValue]) -> list[JsonValue]:
    """Outputs of the program text with these faults when solve is called on each input in turn, in one process."""
    state: State = {"seen": set()}
    return [_run_once(spec, faults, x, state) for x in inputs]


def reference(spec: RepairSpec, x: JsonValue) -> JsonValue:
    """The intended program's answer: the program text with no fault."""
    return _run_once(spec, (), x, {"seen": set()})


def render_code(spec: RepairSpec, faults: tuple[Fault, ...]) -> str:
    """The program text with the given faults (none gives the intended program)."""
    lines = [SHARED_STATE_LINE, ""] if any(stage.kind == "unique" for stage in spec.stages) else []
    lines += ["def solve(x):", "    xs = list(x)"]
    for s_index, stage in enumerate(spec.stages):
        options = _options(spec, faults, s_index)
        for line in stage.lines:
            for i, site in enumerate(stage.sites):
                line = line.replace(f"<<{i}>>", site.options[options[i]][0])
            lines.append("    " + line)
    if spec.stages[-1].kind not in FINAL_KINDS:
        lines.append("    return xs")
    return "\n".join(lines) + "\n"


# ---------------------------------------------------------------- planting faults

def fault_count(level: int) -> int:
    return 1 + (level - 1) // 3


def planned_kinds(level: int) -> list[str]:
    """Newest unlocked kind first, then older ones, cycling; state at most once."""
    unlocked = [kind for kind, first in KIND_UNLOCK.items() if level >= first][::-1]
    plan: list[str] = []
    i = 0
    while len(plan) < fault_count(level):
        kind = unlocked[i % len(unlocked)]
        i += 1
        if kind != "state" or "state" not in plan:
            plan.append(kind)
    return plan


def _probes(spec: RepairSpec) -> list[JsonValue]:
    rng = rng_for("program_repair_probes", spec.level, repr(spec.stages))
    return [make_input(spec, rng) for _ in range(PROBES)]


def _wrong_on(spec: RepairSpec, faults: tuple[Fault, ...], probes: list[JsonValue], want: list[JsonValue]) -> list[bool]:
    return [got != expected for got, expected in zip(run_program(spec, faults, probes), want, strict=True)]


def _pick(spec: RepairSpec, rng: random.Random, kinds: list[str], probes: list[JsonValue],
          want: list[JsonValue]) -> tuple[Fault, ...] | None:
    """One observable fault per planned kind, each at its own site."""
    chosen: list[Fault] = []
    for kind in kinds:
        used = {(f.stage, f.site) for f in chosen}
        options = [Fault(s, i, o, kind) for s, stage in enumerate(spec.stages) for i, site in enumerate(stage.sites)
                   for o, (_, k) in enumerate(site.options) if k == kind and (s, i) not in used]
        rng.shuffle(options)
        found = next((f for f in options if sum(_wrong_on(spec, (f,), probes, want)) >= 2), None)
        if found is None:
            return None
        chosen.append(found)
    return tuple(chosen)


def _interacting_pair(spec: RepairSpec, faults: tuple[Fault, ...], probes: list[JsonValue],
                      want: list[JsonValue]) -> tuple[int, int] | None:
    """Two stateless faults whose joint effect differs from their separate effects on several probes."""
    alone = [_wrong_on(spec, (f,), probes, want) for f in faults]
    for i in range(len(faults)):
        for j in range(i + 1, len(faults)):
            if "state" in (faults[i].kind, faults[j].kind):
                continue
            both = _wrong_on(spec, (faults[i], faults[j]), probes, want)
            if sum(b != (a or c) for a, b, c in zip(alone[i], both, alone[j], strict=True)) >= INTERACTION_PROBES:
                return i, j
    return None


def interacts_on(spec: RepairSpec, x: JsonValue) -> bool:
    """True when the interacting pair, planted together, is right or wrong on x unlike its two faults alone."""
    if spec.interaction is None:
        return False
    first, second = (spec.faults[i] for i in spec.interaction)
    want = reference(spec, x)
    wrong = [run_program(spec, faults, [x])[0] != want for faults in ((first,), (second,), (first, second))]
    return wrong[2] != (wrong[0] or wrong[1])


def _draw_stages(rng: random.Random, level: int, need_state: bool) -> RepairSpec:
    builders = rng.sample(MIDDLE, min(len(MIDDLE), 2 + level // 3))
    if need_state and _unique not in builders:
        builders[rng.randrange(len(builders))] = _unique
    stages = [builder(rng) for builder in builders]
    if rng.random() < 0.5:
        stages.append(rng.choice(FINAL)(rng))
    return RepairSpec(level, tuple(stages), (), None, min(30, 6 + level))


def _varied_answers(spec: RepairSpec, probes: list[JsonValue], want: list[JsonValue]) -> bool:
    """The intended program must give varied answers, so no constant answer can pass."""
    texts = [repr(out) for out in want]
    return sum(1 for out in texts if out != "[]") * 10 >= len(texts) * 7 and len(set(texts)) * 2 >= len(texts)


def _try_build(rng: random.Random, level: int) -> RepairSpec | None:
    kinds = planned_kinds(level)
    base = _draw_stages(rng, level, "state" in kinds)
    probes = _probes(base)
    want = run_program(base, (), probes)
    if not _varied_answers(base, probes, want):
        return None
    faults = _pick(base, rng, kinds, probes, want)
    if faults is None or not any(_wrong_on(base, faults, probes, want)):
        return None
    pair = _interacting_pair(base, faults, probes, want) if level >= INTERACTION_LEVEL else None
    if level >= INTERACTION_LEVEL and pair is None:
        return None
    return RepairSpec(level, base.stages, faults, pair, base.max_len)


def build_spec(rng: random.Random, level: int) -> RepairSpec:
    for _ in range(MAX_DRAWS):
        spec = _try_build(rng, level)
        if spec is not None:
            return spec
    raise GenerationError(
        f"program_repair could not plant {fault_count(level)} observable faults at level {level} in {MAX_DRAWS} "
        "draws. This is a World bug: add stages with sites of the missing fault kinds."
    )


def witnesses(spec: RepairSpec, rng: random.Random) -> list[JsonValue]:
    """Fresh inputs that expose each stateless fault alone, the whole faulty program, and the interacting pair."""
    groups = [(f,) for f in spec.faults if f.kind != "state"] + [spec.faults]
    found = [_witness(spec, rng, lambda x, faults=faults: _fails(spec, faults, x)) for faults in groups]
    if spec.interaction is not None:
        found.append(_witness(spec, rng, lambda x: interacts_on(spec, x)))
    return found


def _fails(spec: RepairSpec, faults: tuple[Fault, ...], x: JsonValue) -> bool:
    return run_program(spec, faults, [x]) != [reference(spec, x)]


def _witness(spec: RepairSpec, rng: random.Random, shows: Callable[[JsonValue], bool]) -> JsonValue:
    """A fresh input that shows the fault behaviour; a build-time probe if fresh draws find none."""
    for _ in range(WITNESS_DRAWS):
        x = make_input(spec, rng)
        if shows(x):
            return x
    probes = _probes(spec)
    return next((x for x in probes if shows(x)), probes[0])


# ---------------------------------------------------------------- statement and inputs

def describe(spec: RepairSpec) -> str:
    final = spec.stages[-1].kind in FINAL_KINDS
    steps = [f"{i}. {stage.intent}" for i, stage in enumerate(spec.stages, start=1)]
    result = "the integer from the last stage" if final else "the final list as a JSON list of integers"
    kinds = [KIND_WORDS[k] for k in KIND_UNLOCK if spec.level >= KIND_UNLOCK[k]]
    interact = (" Some faults interact: one can hide or change the effect of another, so a program with only some "
                "of them fixed can still be wrong on inputs the original got right." if spec.interaction else "")
    return "\n".join([
        f"`x` is a JSON list of at most {spec.max_len} integers (it may be empty). The intended `solve(x)` runs these "
        f"stages in order, each on the result of the previous one, and returns {result}:",
        "",
        *steps,
        "",
        f"A colleague wrote the program below for it. It contains exactly {len(spec.faults)} fault(s). Each fault is "
        f"one small local mistake of one of these kinds: {'; '.join(kinds)}. The numbers written in the code "
        "(thresholds, moduli, bounds, amounts, defaults) are the intended ones; the faults are in how they are "
        f"used.{interact} The grader imports your file once and calls solve on every hidden case in turn, so the "
        "answer for one input must not depend on earlier calls. Repair the program (or write your own correct "
        "version).",
        "",
        "```python",
        render_code(spec, spec.faults).rstrip("\n"),
        "```",
    ])


def _random_list(spec: RepairSpec, rng: random.Random) -> Ints:
    if rng.random() < 0.08:
        return []
    length = rng.randint(1, spec.max_len)
    values = [rng.randint(-15, 30) for _ in range(length)]
    for i in range(1, length):
        if rng.random() < 0.2:
            values[i] = values[i - 1]
    return values


def make_input(spec: RepairSpec, rng: random.Random) -> JsonValue:
    """Mostly inputs whose answer is not an empty list, so constant answers fail; sometimes an empty list."""
    values = _random_list(spec, rng)
    for _ in range(30):
        if not values or reference(spec, values) != []:
            return values
        values = _random_list(spec, rng)
    return values


def difficulty(spec: RepairSpec) -> float:
    kinds = {f.kind for f in spec.faults}
    return len(spec.stages) + 2.0 * len(spec.faults) + 2.0 * len(kinds) + (3 if spec.interaction else 0)


FAMILY: FamilyDef[RepairSpec] = FamilyDef(
    name="program_repair",
    title="Repair a faulty program",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    witnesses=witnesses,
    reserved=True,  # the only family that hands over someone else's code to diagnose
)
