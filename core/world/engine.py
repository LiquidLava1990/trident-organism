"""The World engine: family definitions, seeded randomness, generation, hidden verification.

A family is a `FamilyDef`: it builds a spec from (rng, level), describes the spec
in prose, samples inputs, and computes reference outputs. The engine turns that
into a `WorldTask` and, at verification time, into a fresh hidden case set
derived from (seed, nonce). Nothing hidden ever reaches a statement or feedback.
"""

from __future__ import annotations

import hashlib
import json
import random
from collections import Counter
from collections.abc import Mapping
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Callable

from core.errors import SeedError

type JsonValue = None | bool | int | float | str | list[JsonValue] | dict[str, JsonValue]
type RunCases = Callable[[list[JsonValue]], list[JsonValue]]
type Checker[S] = Callable[[S, JsonValue, JsonValue, JsonValue], str | None]

WRONG_ANSWER = "wrong answer"
WRONG_TYPE = "wrong type"
INVALID = "invalid output"
ERROR = "error"
TIMEOUT = "timeout"
_MAX_RESAMPLE = 200
STAGES = 3  # the parts of a staged chain at levels 1 to 3, and of every chain seeded the old way (staged_seed)
STAGES_MAX = 64  # the most parts a chain has (stages_for), and the radix of a staged seed's part and part count
STAGED_SEEDS_FROM = 2 ** 40  # a staged seed under this is the old encoding, base * STAGES + (part - 1): always STAGES parts
PROVEN_TOP = 30  # the top level of a family that proves no higher one: every family is proven to here (FAMILIES.md)
PROBED_TO = 120  # the highest level P-56 probed: a family that held all the way there has it as its top
BASELINE_ANSWERS = 3  # the commonest expected answers constant_baseline tries as constant solvers
# Generic constants constant_baseline tries too, one per answer type, for checks that accept answers no case expects.
# A family's own error result is an expected answer wherever it occurs, so the commonest answers cover it.
GENERIC_ANSWERS: tuple[JsonValue, ...] = ([], "", 0, None, {}, False)


class WorldError(SeedError):
    """Root of every error the World raises on purpose."""


class UnknownFamilyError(WorldError):
    """A family name that is not in `families()`."""


class InvalidLevelError(WorldError):
    """A level below 1 or not an integer."""


class InvalidSeedError(WorldError):
    """A seed that is not an integer."""


class TaskMismatchError(WorldError):
    """A task whose fields do not match what (family, level, seed) generates."""


class GenerationError(WorldError):
    """A family could not produce enough distinct inputs for a task."""


class InvalidKindError(WorldError):
    """A family kind that is not "all", "practice" or "reserved"."""


class FamilyRegistrationError(WorldError):
    """A module offered as a new family does not meet the family interface."""


@dataclass(frozen=True)
class WorldTask:
    task_id: str
    family: str
    level: int
    seed: int
    statement: str
    time_limit_s: float


@dataclass(frozen=True)
class WorldVerdict:
    """One grading. baseline is the most of these cases one constant answer passes (constant_baseline): only cases
    passed above it show skill (paid_share)."""

    passed: bool
    cases_total: int
    cases_passed: int
    feedback: str
    baseline: int = 0


def _default_examples(level: int) -> int:
    return 3


def _default_hidden(level: int) -> int:
    return min(10 + level, 30)


def _default_time(level: int) -> float:
    return 10.0 + float(level)


@dataclass(frozen=True)
class DialectHooks[S]:
    """How a family's dialects differ at revision P59 (P-59); read only by core.world.dialects. Every field is
    optional: the defaults give the module's DROPPABLE rules ignored (common.without) on make_input draws."""

    excluded: str = ""  # non-empty: no dialects at P59, and why (owner-visible in FAMILIES.md and the coverage test)
    rules: frozenset[str] | None = None  # the dialect rules; None: the module's DROPPABLE
    dialect_input: Callable[[S, random.Random], JsonValue] | None = None  # a signature-free draw where every rule binds
    deviate: Callable[[S, frozenset[str]], S] | None = None  # the office spec reading those rules its way; None: ignored
    readings: Mapping[str, str] = field(default_factory=dict, hash=False)  # rule -> its reading, needed with deviate
    top: int | None = None  # the highest level P59 dialects are proven fair at (coverage test); None: top_level


@dataclass(frozen=True)
class FamilyDef[S]:
    """Everything the engine needs to know about one task family.

    `witnesses`, when set, returns inputs that every hidden case set must contain
    (drawn fresh from the per-nonce rng), so a planted fault is always caught.
    `reserved` families appear only in the novelty yardstick, never in practice.
    `top_level` is the highest level proven for the family (core/world/FAMILIES.md): structure still grows there and
    the reference solves every hidden case well inside the time limit. Exams never raise a family past it.
    `joined_late`: the family joined practice after the organism was born, so its level 1 adds nothing to the level total.
    `ledger_only`: exams state and grade it only through the core's ledger (core.exam_memory), never from a bare seed.
    """

    name: str
    title: str
    build_spec: Callable[[random.Random, int], S]
    describe: Callable[[S], str]
    make_input: Callable[[S, random.Random], JsonValue]
    reference: Callable[[S, JsonValue], JsonValue]
    difficulty: Callable[[S], float]
    check: Checker[S] | None = None
    example_count: Callable[[int], int] = field(default=_default_examples)
    hidden_count: Callable[[int], int] = field(default=_default_hidden)
    time_limit: Callable[[int], float] = field(default=_default_time)
    extend_examples: Callable[[S, list[JsonValue]], list[JsonValue]] | None = None
    witnesses: Callable[[S, random.Random], list[JsonValue]] | None = None
    reserved: bool = False
    with_part: Callable[[S, int, int], S] | None = None  # a staged family: the spec as stated at a part of a chain of so many parts
    top_level: int = PROVEN_TOP
    joined_late: bool = False
    ledger_only: bool = False
    dialect: DialectHooks[S] | None = None  # how its dialects differ at revision P59; None: the defaults


def rng_for(*parts: object) -> random.Random:
    """A deterministic Random seeded from a stable hash of the parts."""
    text = "|".join(str(part) for part in parts)
    digest = hashlib.sha256(text.encode("utf-8")).digest()
    return random.Random(int.from_bytes(digest[:8], "big"))


def canonical(value: JsonValue) -> str:
    """Stable compact JSON. Raises TypeError or ValueError for non-JSON values."""
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False)


def show(value: JsonValue) -> str:
    """Readable JSON for statements."""
    return json.dumps(value, sort_keys=True)


def check_level(level: object) -> int:
    if isinstance(level, bool) or not isinstance(level, int) or level < 1:
        raise InvalidLevelError(
            f"level {level!r} is not allowed: levels are integers from 1 upward. "
            "Pass level=1 for a family that has not been examined yet."
        )
    return level


def check_seed(seed: object) -> int:
    if isinstance(seed, bool) or not isinstance(seed, int):
        raise InvalidSeedError(
            f"seed {seed!r} is not allowed: seeds are integers. Pass an int such as the exam counter."
        )
    return seed


def stages_for(level: int) -> int:
    """The parts of a staged chain started at level (P-57 F9): STAGES, one more every 3 levels, at most STAGES_MAX."""
    return min(STAGES_MAX, STAGES + (level - 1) // 3)


def staged_seed(base: int, part: int, stages: int | None = None) -> int:
    """The seed of `part` in the chain of `stages` parts that starts from `base`: every part shares the base spec.
    stages None is the old encoding (STAGES parts), kept for chains and exams opened before parts grew."""
    if stages is None:
        return base * STAGES + part - 1
    return STAGED_SEEDS_FROM + (base * STAGES_MAX + stages - 1) * STAGES_MAX + part - 1


def staged_parts(seed: int) -> tuple[int, int, int]:
    """(base, parts in the chain, this part) of a staged family's seed, in either encoding."""
    if seed < STAGED_SEEDS_FROM:
        return seed // STAGES, STAGES, seed % STAGES + 1
    rest = seed - STAGED_SEEDS_FROM
    return rest // STAGES_MAX ** 2, rest // STAGES_MAX % STAGES_MAX + 1, rest % STAGES_MAX + 1


def stage_of(seed: int) -> int:
    """The part (1 to its chain's parts) a staged family's seed stands for."""
    return staged_parts(seed)[2]


def stages_of(seed: int) -> int:
    """How many parts the chain of a staged family's seed has."""
    return staged_parts(seed)[1]


@lru_cache(maxsize=256)
def _cached_spec(family: FamilyDef[object], level: int, seed: int) -> object:
    if family.with_part is None:
        return family.build_spec(rng_for(family.name, level, seed, "spec"), level)
    base, stages, part = staged_parts(seed)
    spec = family.build_spec(rng_for(family.name, level, base, "spec"), level)
    return family.with_part(spec, part, stages)


def build_spec[S](family: FamilyDef[S], level: int, seed: int) -> S:
    """The spec for (family, level, seed). Specs are immutable, so repeat calls share one build."""
    return _cached_spec(family, level, seed)  # type: ignore[arg-type, return-value]


def sample_inputs[S](
    family: FamilyDef[S], spec: S, count: int, rng: random.Random, avoid: set[str]
) -> list[JsonValue]:
    """Draw `count` distinct inputs whose canonical form is not in `avoid`."""
    seen = set(avoid)
    chosen: list[JsonValue] = []
    attempts = 0
    while len(chosen) < count:
        attempts += 1
        if attempts > count * _MAX_RESAMPLE:
            raise GenerationError(
                f"family {family.name} produced only {len(chosen)} distinct inputs of {count}. "
                "This is a World bug: widen the family's input space."
            )
        candidate = family.make_input(spec, rng)
        key = canonical(candidate)
        if key not in seen:
            seen.add(key)
            chosen.append(candidate)
    return chosen


def example_inputs[S](family: FamilyDef[S], spec: S, level: int, seed: int) -> list[JsonValue]:
    rng = rng_for(family.name, level, seed, "examples")
    chosen = sample_inputs(family, spec, family.example_count(level), rng, set())
    if family.extend_examples is None:
        return chosen
    seen = {canonical(x) for x in chosen}
    for extra in family.extend_examples(spec, chosen):
        if canonical(extra) not in seen:
            seen.add(canonical(extra))
            chosen.append(extra)
    return chosen


def hidden_inputs[S](
    family: FamilyDef[S], spec: S, level: int, seed: int, nonce: int
) -> list[JsonValue]:
    """Hidden cases: derived from (seed, nonce), never equal to a shown example."""
    shown = {canonical(x) for x in example_inputs(family, spec, level, seed)}
    rng = rng_for(family.name, level, seed, "hidden", nonce)
    count = family.hidden_count(level)
    forced = _witness_inputs(family, spec, rng, shown)[:count]
    taken = shown | {canonical(x) for x in forced}
    cases = forced + sample_inputs(family, spec, count - len(forced), rng, taken)
    if forced:
        rng.shuffle(cases)
    return cases


def _witness_inputs[S](family: FamilyDef[S], spec: S, rng: random.Random, shown: set[str]) -> list[JsonValue]:
    """The family's must-include inputs, minus shown examples and repeats."""
    if family.witnesses is None:
        return []
    seen = set(shown)
    chosen: list[JsonValue] = []
    for x in family.witnesses(spec, rng):
        key = canonical(x)
        if key not in seen:
            seen.add(key)
            chosen.append(x)
    return chosen


def task_id_for(family: str, level: int, seed: int) -> str:
    digest = hashlib.sha256(f"{family}|{level}|{seed}".encode("utf-8")).hexdigest()[:10]
    return f"{family}-L{level}-S{seed}-{digest}"


def render_statement[S](family: FamilyDef[S], spec: S, level: int, seed: int) -> str:
    examples = example_inputs(family, spec, level, seed)
    return statement_text(family, spec, answered=spec, level=level, task_id=task_id_for(family.name, level, seed), examples=examples)


def statement_text[S](
    family: FamilyDef[S], stated: S, *, answered: S, level: int, task_id: str, examples: list[JsonValue], note: str = ""
) -> str:
    """A task statement: the manual of the `stated` spec, then `note` (a dialect's line, "" for none), then worked
    examples whose outputs the `answered` spec gives (the same spec for a practice task)."""
    blocks = []
    for index, x in enumerate(examples, start=1):
        y = family.reference(answered, x)
        blocks.append(
            f"Example {index}\n\nInput `x`:\n```json\n{show(x)}\n```\n"
            f"Return value:\n```json\n{show(y)}\n```"
        )
    limit = family.time_limit(level)
    hidden = family.hidden_count(level)
    return "\n".join(
        [
            f"# World task: {family.title} (level {level})",
            "",
            f"Task id: `{task_id}`",
            "",
            "## What to deliver",
            "",
            "Write `solution.py` next to this file. It must define `solve(x)`. The grader",
            "imports it and calls `solve(x)` once per test input. `x` is a JSON value",
            "(dict, list, str, int, bool or null) and `solve` must return a JSON value of",
            "the exact shape described below. Use the Python standard library only. Do",
            "not read files, print, or use the network: only the return value counts.",
            "",
            f"Grading: {hidden} hidden cases, freshly generated for every verification, so",
            "they differ from the examples and from any earlier run. All cases of one run",
            f"share a time limit of {limit:g} seconds. The task passes only if every case",
            "returns exactly the right value. Integers must be JSON integers, not floats.",
            "",
            "## Specification",
            "",
            family.describe(stated),
            "",
            *([note, ""] if note else []),
            "## Worked examples",
            "",
            "\n\n".join(blocks),
            "",
        ]
    )


def classify[S](family: FamilyDef[S], spec: S, x: JsonValue, expected: JsonValue, got: JsonValue) -> str | None:
    """None when `got` is right, else the failure kind (never the values)."""
    if isinstance(got, dict) and set(got) == {"__error__"}:
        kind = got["__error__"]
        if kind == TIMEOUT:
            return TIMEOUT
        return ERROR
    try:
        got_text = canonical(got)
    except (TypeError, ValueError):
        return WRONG_TYPE
    if family.check is not None:
        return family.check(spec, x, expected, got)
    if json_kind(got) != json_kind(expected):
        return WRONG_TYPE
    return None if got_text == canonical(expected) else WRONG_ANSWER


def graded[S](family: FamilyDef[S], spec: S, cases: list[tuple[JsonValue, JsonValue]], run_cases: RunCases) -> WorldVerdict:
    """Run a solution on the (input, expected) cases and grade every output against spec; the verdict carries the
    constant baseline of the cases. A broken runner passes nothing."""
    baseline = constant_baseline(family, spec, cases)
    outputs, problem = run_safely(run_cases, [x for x, _ in cases])
    if outputs is None:
        return WorldVerdict(False, len(cases), 0, f"Passed 0 of {len(cases)} hidden cases: {problem}.", baseline)
    kinds = [classify(family, spec, x, want, got) for (x, want), got in zip(cases, outputs, strict=True)]
    passed = sum(1 for kind in kinds if kind is None)
    return WorldVerdict(passed == len(cases), len(cases), passed, feedback_text(len(cases), kinds), baseline)


def constant_baseline[S](family: FamilyDef[S], spec: S, cases: list[tuple[JsonValue, JsonValue]]) -> int:
    """The most of cases one constant answer passes: each of the BASELINE_ANSWERS commonest expected answers, and each
    GENERIC_ANSWERS constant a lenient check may accept though no case expects it, is graded as if a solver returned
    it for every input, and the best count is kept. 0 for no cases."""
    if not cases:
        return 0
    common = [json.loads(text) for text, _ in Counter(canonical(want) for _, want in cases).most_common(BASELINE_ANSWERS)]
    return max(sum(classify(family, spec, x, want, answer) is None for x, want in cases)
               for answer in [*common, *GENERIC_ANSWERS])


def paid_share(passed: int, total: int, baseline: int) -> float:
    """The share of cases passed above the constant baseline, rescaled so all of them is 1.0: a constant answer earns
    0, and so does any total the baseline already covers."""
    if total <= baseline:
        return 0.0
    return max(0, passed - baseline) / (total - baseline)


def json_kind(value: JsonValue) -> str:
    if value is None:
        return "null"
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, (int, float)):
        return "number"
    return type(value).__name__


def run_safely(run_cases: RunCases, inputs: list[JsonValue]) -> tuple[list[JsonValue] | None, str]:
    """Call the caller's runner; a broken runner fails the task instead of crashing."""
    try:
        outputs = run_cases(inputs)
    except Exception as exc:  # noqa: BLE001 - the runner is outside our control
        return None, f"the case runner raised {type(exc).__name__}; no case was graded"
    if not isinstance(outputs, list) or len(outputs) != len(inputs):
        return None, "the case runner returned the wrong number of results; no case was graded"
    return outputs, ""


def feedback_text(total: int, kinds: list[str | None]) -> str:
    """Counts and failure kinds only. Never an input or an expected output."""
    passed = sum(1 for kind in kinds if kind is None)
    counts = Counter(kind for kind in kinds if kind is not None)
    if not counts:
        return f"Passed {passed} of {total} hidden cases."
    parts = ", ".join(f"{kind} x{count}" for kind, count in sorted(counts.items()))
    return f"Passed {passed} of {total} hidden cases. Failures: {parts}."
