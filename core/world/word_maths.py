"""Family word_maths: a story problem whose quantities arrive in `x`, answered as an exact fraction.

Per seed: the material and its unit system, the container words, the order and
kinds of the story steps, which steps carry a condition, and the key names.
Level unlocks mechanisms every two levels (sharing, percent change, mixed
units, conditional steps, the inverse question, a time rate with its own unit,
a second pooled site) and adds one story step every three levels. From level 9
`x` also carries distractor quantities the story mentions but never uses.

Every stated step and convention bites: each hidden case set carries a witness
on which ignoring that step (or misreading the unit, the condition or the rate)
gives a different answer.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace
from fractions import Fraction

from core.world.common import (
    Variant,
    check_fraction,
    drop_variants,
    fraction_json,
    rule_witnesses,
    steps_of_three,
    unlocked,
    without,
)
from core.world.engine import FamilyDef, JsonValue

SCHEDULE = (("base", 1), ("share", 3), ("percent", 5), ("units", 7), ("condition", 9), ("inverse", 11),
            ("rate", 13), ("pool", 15))
STEP_MECHANISM = {"plus": "base", "minus": "base", "share": "share", "grow": "percent", "shrink": "percent",
                  "when": "condition"}
DROPPABLE = frozenset({"units", "rate", "pool"})
DISTRACTOR_LEVEL = 9
UNITS = {
    "length": (("m", "metres"), {"mm": Fraction(1, 1000), "cm": Fraction(1, 100), "m": Fraction(1), "km": Fraction(1000)}),
    "mass": (("kg", "kilograms"), {"g": Fraction(1, 1000), "kg": Fraction(1), "t": Fraction(1000)}),
    "volume": (("l", "litres"), {"ml": Fraction(1, 1000), "cl": Fraction(1, 100), "l": Fraction(1)}),
}
THEMES = (("cable", "length", "drum"), ("rope", "length", "coil"), ("flour", "mass", "sack"),
          ("gravel", "mass", "truck"), ("juice", "volume", "barrel"), ("paint", "volume", "tin"),
          ("wire", "length", "spool"), ("sand", "mass", "bag"), ("oil", "volume", "drum"))
PER_MINUTES = {"s": Fraction(1, 60), "min": Fraction(1), "h": Fraction(60)}
KEY_POOLS = {"plus": ("delivered", "top_up", "refill", "gift", "returned"), "minus": ("lost", "waste", "spilt", "sample"),
             "share": ("teams", "crews", "branches", "parts"), "grow": ("growth", "rise", "boost", "markup"),
             "shrink": ("used", "cut", "drain", "trim")}
FLAG_POOL = ("rainy", "audit", "express", "holiday", "night_shift", "inspection")
DISTRACTORS = ("price_cents", "staff", "year_opened", "doors", "trucks_owned")
RULE_MARKS = {"base": "are added", "share": "split equally", "percent": "percent", "units": "convert it to",
              "condition": "is true:", "inverse": "has no `containers`", "rate": "minutes a machine",
              "pool": "second site"}


@dataclass(frozen=True)
class Step:
    kind: str  # plus, minus, share, grow, shrink, when
    key: str
    flag: str = ""  # for when: the boolean field
    effect: str = ""  # for when: plus or shrink


@dataclass(frozen=True)
class MathSpec:
    level: int
    mechanisms: frozenset[str]
    material: str
    dimension: str
    container: str
    steps: tuple[Step, ...]
    distractors: tuple[str, ...]

    def structure(self) -> int:
        """Mechanisms plus story steps."""
        return len(self.mechanisms) + len(self.steps)


def _step_kinds(rng: random.Random, mechanisms: frozenset[str], count: int) -> list[str]:
    """Every active step mechanism at least once, then random kinds from the active ones."""
    kinds = [k for k in STEP_MECHANISM if STEP_MECHANISM[k] in mechanisms]
    must = {"base": "plus", "share": "share", "percent": rng.choice(("grow", "shrink")), "condition": "when"}
    chosen = [must[m] for m in ("base", "share", "percent", "condition") if m in mechanisms]
    chosen += [rng.choice(kinds) for _ in range(count - len(chosen))]
    rng.shuffle(chosen)
    return chosen


def _fresh_key(rng: random.Random, pool: tuple[str, ...], used: set[str]) -> str:
    """A key name from the pool not used yet, numbered when the pool runs out."""
    free = [name for name in pool if name not in used]
    key = rng.choice(free) if free else f"{rng.choice(pool)}_{len(used) + 1}"
    used.add(key)
    return key


def build_spec(rng: random.Random, level: int) -> MathSpec:
    mechanisms = unlocked(SCHEDULE, level)
    material, dimension, container = rng.choice(THEMES)
    used: set[str] = set()
    steps = []
    for kind in _step_kinds(rng, mechanisms, 2 + steps_of_three(level)):
        effect = rng.choice(("plus", "shrink")) if kind == "when" else ""
        key = _fresh_key(rng, KEY_POOLS[effect or kind], used)
        steps.append(Step(kind, key, rng.choice(FLAG_POOL), effect) if kind == "when" else Step(kind, key))
    distractors = tuple(rng.sample(DISTRACTORS, 2)) if level >= DISTRACTOR_LEVEL else ()
    return MathSpec(level, mechanisms, material, dimension, container, tuple(steps), distractors)


# ---------------------------------------------------------------- reference

def _amount(spec: MathSpec, value: JsonValue) -> Fraction:
    """A quantity in the base unit; with units active it arrives as {"value", "unit"}."""
    if isinstance(value, dict):
        raw = Fraction(int(value["value"]))  # type: ignore[arg-type]
        return raw * UNITS[spec.dimension][1][str(value["unit"])] if "units" in spec.mechanisms else raw
    return Fraction(int(value))  # type: ignore[arg-type]


def _apply(spec: MathSpec, step: Step, q: Fraction, x: dict[str, JsonValue]) -> Fraction:
    if STEP_MECHANISM[step.kind] not in spec.mechanisms:
        return q
    k = Fraction(int(x[step.key]))  # type: ignore[arg-type]
    kind = step.kind
    if kind == "when":
        if not x[step.flag]:
            return q
        kind = step.effect
    if kind == "plus":
        return q + k
    if kind == "minus":
        return q - k
    if kind == "share":
        return q / k
    if kind == "grow":
        return q * (100 + k) / 100
    return q * (100 - k) / 100


def forward(spec: MathSpec, x: dict[str, JsonValue], start: Fraction) -> Fraction:
    """The answer the story asks for when the first site starts with `start` containers."""
    q = start * _amount(spec, x["size"])
    for step in spec.steps:
        q = _apply(spec, step, q, x)
    if "pool" in spec.mechanisms:
        q += Fraction(int(x["second_site"])) * _amount(spec, x["size"])  # type: ignore[arg-type]
    if "rate" in spec.mechanisms:
        rate = x["rate"]
        per = PER_MINUTES[str(rate["per"])] if "units" in spec.mechanisms else Fraction(1)  # type: ignore[index]
        q = q / Fraction(int(rate["value"])) * per  # type: ignore[index, arg-type]
    return q


def reference(spec: MathSpec, x: JsonValue) -> JsonValue:
    data = x if isinstance(x, dict) else {}
    if "inverse" not in spec.mechanisms:
        return fraction_json(forward(spec, data, Fraction(int(data.get("containers", 0)))))  # type: ignore[arg-type]
    base = forward(spec, data, Fraction(0))
    slope = forward(spec, data, Fraction(1)) - base
    return fraction_json((Fraction(int(data["target_num"]), int(data["target_den"])) - base) / slope)  # type: ignore[arg-type]


def check(spec: MathSpec, x: JsonValue, expected: JsonValue, got: JsonValue) -> str | None:
    return check_fraction(expected, got)


# ---------------------------------------------------------------- variants and witnesses

def rule_variants(spec: MathSpec) -> list[Variant[MathSpec]]:
    """Each story step dropped, the condition always applied, and each droppable mechanism ignored."""
    out: list[Variant[MathSpec]] = [
        (f"step{i}", replace(spec, steps=spec.steps[:i] + spec.steps[i + 1:])) for i in range(len(spec.steps))]
    out += [(f"always{i}", replace(spec, steps=spec.steps[:i] + (Step(s.effect, s.key),) + spec.steps[i + 1:]))
            for i, s in enumerate(spec.steps) if s.kind == "when"]
    return out + drop_variants(spec, DROPPABLE)


def witnesses(spec: MathSpec, rng: random.Random) -> list[JsonValue]:
    return rule_witnesses(spec, rng, rule_variants(spec), make_input, reference, check=check)


def mechanisms(spec: MathSpec) -> frozenset[str]:
    return spec.mechanisms


def blind(spec: MathSpec, unknown: frozenset[str]) -> MathSpec | None:
    """A solver that has never met the inverse question cannot answer it at all."""
    return None if "inverse" in unknown else without(spec, unknown)


# ---------------------------------------------------------------- inputs

def _size(spec: MathSpec, rng: random.Random) -> JsonValue:
    if "units" not in spec.mechanisms:
        return rng.randint(2, 40)
    unit = rng.choice(sorted(UNITS[spec.dimension][1]))
    return {"value": rng.randint(2, 40) * (10 if UNITS[spec.dimension][1][unit] < 1 else 1), "unit": unit}


def _draw(spec: MathSpec, rng: random.Random) -> dict[str, JsonValue]:
    ranges = {"plus": (1, 60), "minus": (1, 20), "share": (2, 9), "grow": (5, 60), "shrink": (5, 60)}
    x: dict[str, JsonValue] = {"containers": rng.randint(2, 30), "size": _size(spec, rng)}
    for step in spec.steps:
        x[step.key] = rng.randint(*ranges[step.effect or step.kind])
        if step.flag:
            x[step.flag] = rng.random() < 0.5
    if "pool" in spec.mechanisms:
        x["second_site"] = rng.randint(1, 20)
    if "rate" in spec.mechanisms:
        x["rate"] = {"value": rng.randint(2, 30), "per": rng.choice(sorted(PER_MINUTES))}
    for name in spec.distractors:
        x[name] = rng.randint(3, 2000)
    return x


def _positive_story(spec: MathSpec, x: dict[str, JsonValue]) -> bool:
    q = Fraction(int(x["containers"])) * _amount(spec, x["size"])  # type: ignore[arg-type]
    for step in spec.steps:
        q = _apply(spec, step, q, x)
        if q <= 0:
            return False
    return True


def make_input(spec: MathSpec, rng: random.Random) -> JsonValue:
    """A story whose amount stays positive throughout; the inverse form replaces the count by the result."""
    x = _draw(spec, rng)
    for _ in range(30):
        if _positive_story(spec, x):
            break
        x = _draw(spec, rng)
    if "inverse" in spec.mechanisms:
        result = forward(spec, x, Fraction(int(x.pop("containers"))))  # type: ignore[arg-type]
        x["target_num"], x["target_den"] = result.numerator, result.denominator
    return x


# ---------------------------------------------------------------- statement

def _step_text(spec: MathSpec, step: Step) -> str:
    unit = UNITS[spec.dimension][0][1]
    texts = {
        "plus": f"`{step.key}` {unit} of {spec.material} are added.",
        "minus": f"`{step.key}` {unit} of {spec.material} are lost.",
        "share": f"The {spec.material} is split equally into `{step.key}` parts and only one part is kept.",
        "grow": f"The amount grows by `{step.key}` percent.",
        "shrink": f"`{step.key}` percent of the amount is used up.",
    }
    if step.kind != "when":
        return texts[step.kind]
    effect = texts[step.effect]
    return f"If `{step.flag}` is true: {effect[0].lower()}{effect[1:]} If it is false, nothing happens at this step."


def _units_text(spec: MathSpec) -> str:
    base, word = UNITS[spec.dimension][0]
    if "units" not in spec.mechanisms:
        return f"`size` is a number of {word}."
    factors = ", ".join(f"1 {u} = {f} {base}" for u, f in sorted(UNITS[spec.dimension][1].items()) if u != base)
    return f"`size` is an object {{\"value\": n, \"unit\": u}}; convert it to {word} ({factors})."


def _question(spec: MathSpec) -> str:
    word = UNITS[spec.dimension][0][1]
    lines = []
    thing = f"the final amount in {word}"
    if "rate" in spec.mechanisms:
        thing = "the number of minutes a machine needs to process the final amount"
        lines.append(f"`rate` is {{\"value\": r, \"per\": p}}: the machine handles r {word} per p, where p is `s`, "
                     "`min` or `h` (60 s = 1 min, 60 min = 1 h).")
    if "inverse" in spec.mechanisms:
        lines.append(f"`x` has no `containers`. Instead the story's result ({thing}) is known: it equals "
                     f"`target_num` / `target_den`. Return how many {spec.container}s the first site started with.")
    else:
        lines.append(f"Return {thing}.")
    return "\n".join(lines)


def describe(spec: MathSpec) -> str:
    story = [f"1. The first site starts with `containers` {spec.container}s, each holding `size` of {spec.material}."]
    story += [f"{i}. {_step_text(spec, step)}" for i, step in enumerate(spec.steps, start=2)]
    if "pool" in spec.mechanisms:
        story.append(f"{len(story) + 1}. A second site's {spec.container}s are poured in: `second_site` "
                     f"{spec.container}s, each holding the same `size` (no earlier step touched them).")
    extra = ([f"`x` also has fields the story mentions only in passing ({', '.join(f'`{d}`' for d in spec.distractors)}"
              f": the site's records); they change nothing."] if spec.distractors else [])
    return "\n".join([
        f"`x` is an object of numbers (and booleans) describing a {spec.material} store. Steps happen in this order, "
        "each to the amount left by the previous one:",
        "",
        *story,
        "",
        _units_text(spec),
        *extra,
        _question(spec),
        "Answer exactly, as `[numerator, denominator]` in lowest terms with a positive denominator "
        "(a whole number n is `[n, 1]`).",
    ])


def difficulty(spec: MathSpec) -> float:
    return float(spec.structure())


FAMILY: FamilyDef[MathSpec] = FamilyDef(
    name="word_maths",
    title="Word problems with exact answers",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    check=check,
    witnesses=witnesses,
    reserved=True,
)
