"""Family estimation_and_units: bound a derived quantity from uncertain measurements in mixed units.

Per seed: the formula (which factors, their dimensions and powers), the unit
each dimension must be expressed in, and the temperature scale. `x` gives every
measurement with its own unit and uncertainty. The answer is a range
`{"low", "high"}` that must contain every value the formula can take, and be no
wider than a level-dependent factor times the true spread (3 at level 1,
1.2 at level 10, about 1.07 at level 30).

Level unlocks mechanisms every two levels (imperial units, plus-or-minus
readings, a difference of two readings, percent readings, powers, a temperature
difference, a sum of readings) and adds one product factor every three levels.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace
from fractions import Fraction

from core.world.common import Variant, drop_variants, is_int, rule_witnesses, steps_of_three, unlocked, without
from core.world.engine import INVALID, WRONG_ANSWER, WRONG_TYPE, FamilyDef, JsonValue

SCHEDULE = (("base", 1), ("imperial", 3), ("plus_minus", 5), ("difference", 7), ("percent", 9), ("power", 11),
            ("temperature", 13), ("sum", 15))
DROPPABLE = frozenset(name for name, _ in SCHEDULE) - {"base"}
METRIC = {
    "length": {"mm": Fraction(1, 1000), "cm": Fraction(1, 100), "m": Fraction(1), "km": Fraction(1000)},
    "mass": {"g": Fraction(1, 1000), "kg": Fraction(1), "t": Fraction(1000)},
    "time": {"s": Fraction(1), "min": Fraction(60), "h": Fraction(3600)},
    "volume": {"ml": Fraction(1, 1000), "l": Fraction(1), "m3": Fraction(1000)},
}
IMPERIAL = {
    "length": {"in": Fraction(254, 10000), "ft": Fraction(3048, 10000), "mi": Fraction(1609344, 1000)},
    "mass": {"lb": Fraction(45359237, 10 ** 8), "oz": Fraction(45359237, 16 * 10 ** 8)},
    "time": {"day": Fraction(86400)},
    "volume": {"gal": Fraction(3785411784, 10 ** 9), "qt": Fraction(3785411784, 4 * 10 ** 9)},
}
TEMPS = ("C", "F", "K")
SI_BASE = {"length": "m", "mass": "kg", "time": "s", "volume": "l"}
RULE_MARKS = {"base": "Express every", "imperial": "1 in = ", "plus_minus": "\"plus_minus\": d",
              "difference": "minus the", "percent": "\"percent\": p", "power": "raise the value", "temperature": "temperature",
              "sum": "the sum of"}


@dataclass(frozen=True)
class Factor:
    name: str
    dimension: str
    power: int  # 1, -1, 2 or 3


@dataclass(frozen=True)
class EstSpec:
    level: int
    mechanisms: frozenset[str]
    factors: tuple[Factor, ...]
    difference: tuple[str, str, str]  # (dimension, larger name, smaller name)
    summands: tuple[str, tuple[str, ...]]  # (dimension, names)
    temps: tuple[str, str]  # (hot name, cold name)
    targets: dict[str, str]  # dimension -> unit to express it in
    temp_scale: str
    loose: bool = False  # a misreading of the width rule; never set by build_spec

    def structure(self) -> int:
        """Mechanisms plus product factors."""
        return len(self.mechanisms) + len(self.factors)


def width_factor(level: int) -> Fraction:
    return 1 + Fraction(2, level)


def _units(mechanisms: frozenset[str], dimension: str) -> dict[str, Fraction]:
    table = dict(METRIC[dimension])
    if "imperial" in mechanisms:
        table.update(IMPERIAL[dimension])
    return table


def build_spec(rng: random.Random, level: int) -> EstSpec:
    mechanisms = unlocked(SCHEDULE, level)
    names = iter(rng.sample([f"{a}{b}" for a in "abcdefghkmnpqrstuvwz" for b in "123456789"], 30))
    dims = sorted(METRIC)
    factors = [Factor(next(names), rng.choice(dims), rng.choice((1, 1, -1))) for _ in range(2 + steps_of_three(level))]
    if "power" in mechanisms:
        factors[0] = Factor(factors[0].name, "length", rng.choice((2, 3)))
    targets = {d: rng.choice(sorted(_units(mechanisms, d))) for d in dims}
    spec = EstSpec(level, mechanisms, tuple(factors), (rng.choice(dims), next(names), next(names)),
                   (rng.choice(dims), tuple(next(names) for _ in range(3))), (next(names), next(names)), targets,
                   rng.choice(TEMPS))
    while _units_cancel(spec, rng):  # e.g. tonnes times millilitres is kilograms times litres
        spec = replace(spec, targets={d: rng.choice(sorted(_units(mechanisms, d))) for d in dims})
    return spec


def _units_cancel(spec: EstSpec, rng: random.Random) -> bool:
    """True when the target units differ from the SI base yet give the same answer, so stating them would not
    matter."""
    variant = dict(rule_variants(spec)).get("target_units")
    if variant is None:
        return False
    x = make_input(spec, rng)
    return reference(spec, x) == reference(variant, x)


# ---------------------------------------------------------------- exact ranges

type Range = tuple[Fraction, Fraction]


def _reading(spec: EstSpec, q: dict[str, JsonValue]) -> Range:
    """The interval a reading allows, in its own unit. Unknown forms count as exact values."""
    if "low" in q:
        return Fraction(int(q["low"])), Fraction(int(q["high"]))  # type: ignore[arg-type]
    value = Fraction(int(q["value"]))  # type: ignore[arg-type]
    if "plus_minus" in q and "plus_minus" in spec.mechanisms:
        return value - int(q["plus_minus"]), value + int(q["plus_minus"])  # type: ignore[arg-type]
    if "percent" in q and "percent" in spec.mechanisms:
        spread = value * int(q["percent"]) / 100  # type: ignore[arg-type]
        return value - spread, value + spread
    return value, value


def _converted(spec: EstSpec, q: JsonValue, dimension: str) -> Range:
    table = _units(spec.mechanisms, dimension)
    data = q if isinstance(q, dict) else {}
    scale = table.get(str(data.get("unit")), Fraction(1)) / table.get(spec.targets[dimension], Fraction(1))
    lo, hi = _reading(spec, data)
    return lo * scale, hi * scale


def _to_kelvin(value: Fraction, scale: str) -> Fraction:
    return {"C": value + Fraction(27315, 100), "F": (value - 32) * 5 / 9 + Fraction(27315, 100), "K": value}[scale]


def _temp(spec: EstSpec, q: JsonValue) -> Range:
    """A temperature reading in the target scale."""
    data = q if isinstance(q, dict) else {}
    lo, hi = _reading(spec, data)
    target = spec.temp_scale

    def convert(v: Fraction) -> Fraction:
        kelvin = _to_kelvin(v, str(data.get("unit")))
        return {"C": kelvin - Fraction(27315, 100), "F": (kelvin - Fraction(27315, 100)) * 9 / 5 + 32, "K": kelvin}[target]

    return convert(lo), convert(hi)


def _power(r: Range, power: int) -> Range:
    if power < 0:
        return 1 / r[1], 1 / r[0]
    return r[0] ** power, r[1] ** power


def _times(a: Range, b: Range) -> Range:
    return a[0] * b[0], a[1] * b[1]


def true_range(spec: EstSpec, x: dict[str, JsonValue]) -> Range:
    """Exact interval arithmetic: every reading appears once and every term stays positive."""
    out: Range = (Fraction(1), Fraction(1))
    for f in spec.factors:
        power = f.power if "power" in spec.mechanisms else min(1, max(-1, f.power))
        out = _times(out, _power(_converted(spec, x[f.name], f.dimension), power))
    if "difference" in spec.mechanisms:
        dim, big, small = spec.difference
        a, b = _converted(spec, x[big], dim), _converted(spec, x[small], dim)
        out = _times(out, (a[0] - b[1], a[1] - b[0]))
    if "temperature" in spec.mechanisms:
        hot, cold = _temp(spec, x[spec.temps[0]]), _temp(spec, x[spec.temps[1]])
        out = _times(out, (hot[0] - cold[1], hot[1] - cold[0]))
    if "sum" in spec.mechanisms:
        parts = [_converted(spec, x[n], spec.summands[0]) for n in spec.summands[1]]
        out = _times(out, (sum(p[0] for p in parts), sum(p[1] for p in parts)))
    return out


def reference(spec: EstSpec, x: JsonValue) -> JsonValue:
    lo, hi = true_range(spec, x if isinstance(x, dict) else {})
    if spec.loose:
        lo, hi = lo - (hi - lo) * 2, hi + (hi - lo) * 2
    return {"low": float(lo), "high": float(hi)}


def _number(value: object) -> bool:
    return is_int(value) or isinstance(value, float)


def check(spec: EstSpec, x: JsonValue, expected: JsonValue, got: JsonValue) -> str | None:
    if not isinstance(got, dict) or set(got) != {"low", "high"} or not all(_number(v) for v in got.values()):
        return WRONG_TYPE
    lo, hi = true_range(spec, x if isinstance(x, dict) else {})
    low, high = Fraction(got["low"]), Fraction(got["high"])  # type: ignore[arg-type]
    tol = max(abs(lo), abs(hi), Fraction(1)) / 10 ** 9
    if low > high:
        return INVALID
    if low > lo + tol or high < hi - tol:
        return WRONG_ANSWER
    return None if high - low <= width_factor(spec.level) * (hi - lo) + tol else WRONG_ANSWER


# ---------------------------------------------------------------- variants and witnesses

def rule_variants(spec: EstSpec) -> list[Variant[EstSpec]]:
    """Each mechanism ignored, the width rule ignored, and the target units ignored (SI base kept)."""
    out: list[Variant[EstSpec]] = [("width", replace(spec, loose=True))]
    if any(spec.targets[d] != SI_BASE[d] for d in used_dimensions(spec)):
        out.append(("target_units", replace(spec, targets=SI_BASE)))
    return out + drop_variants(spec, DROPPABLE)


def used_dimensions(spec: EstSpec) -> set[str]:
    """Dimensions whose unit choice can change the answer: those of factors that do not cancel."""
    exponent: dict[str, int] = {}
    for f in spec.factors:
        exponent[f.dimension] = exponent.get(f.dimension, 0) + f.power
    used = {d for d, total in exponent.items() if total != 0}
    used |= {spec.difference[0]} if "difference" in spec.mechanisms else set()
    return used | ({spec.summands[0]} if "sum" in spec.mechanisms else set())


def witnesses(spec: EstSpec, rng: random.Random) -> list[JsonValue]:
    return rule_witnesses(spec, rng, rule_variants(spec), make_input, reference, check=check, tries=30)


def mechanisms(spec: EstSpec) -> frozenset[str]:
    return spec.mechanisms


def blind(spec: EstSpec, unknown: frozenset[str]) -> EstSpec:
    return without(spec, unknown)


# ---------------------------------------------------------------- inputs

def _forms(spec: EstSpec) -> list[str]:
    return ["range"] + [m for m in ("plus_minus", "percent") if m in spec.mechanisms]


def _measure(spec: EstSpec, rng: random.Random, dimension: str, low: int, high: int) -> dict[str, JsonValue]:
    """A reading in a random unit of the dimension."""
    return _measure_in(spec, rng, rng.choice(sorted(_units(spec.mechanisms, dimension))), low, high)


def _measure_in(spec: EstSpec, rng: random.Random, unit: str, low: int, high: int) -> dict[str, JsonValue]:
    """A reading whose interval lies inside [low, high] (in its own unit), in a random form."""
    form = rng.choice(_forms(spec))
    centre = rng.randint(low + 10, high - 10)
    if form == "plus_minus":
        return {"value": centre, "plus_minus": rng.randint(1, 9), "unit": unit}
    if form == "percent":
        return {"value": centre, "percent": rng.randint(1, 9), "unit": unit}
    return {"low": centre - rng.randint(1, 9), "high": centre + rng.randint(1, 9), "unit": unit}


def _above(spec: EstSpec, rng: random.Random, dimension: str, other: dict[str, JsonValue]) -> dict[str, JsonValue]:
    """A reading of `dimension` whose whole interval is at least twice the top of `other`'s."""
    table = _units(spec.mechanisms, dimension)
    top_si = _reading(spec, other)[1] * table[str(other["unit"])]
    unit = rng.choice(sorted(table))
    floor = int(top_si * 2 / table[unit]) + 30
    return _measure_in(spec, rng, unit, floor, floor + 200)


def _temperature(spec: EstSpec, rng: random.Random, kelvin: int) -> dict[str, JsonValue]:
    unit = rng.choice(TEMPS)
    value = {"K": kelvin, "C": kelvin - 273, "F": (kelvin - 273) * 9 // 5 + 32}[unit]
    return {"value": value, "plus_minus": rng.randint(1, 3), "unit": unit} if "plus_minus" in spec.mechanisms \
        else {"low": value - rng.randint(1, 3), "high": value + rng.randint(1, 3), "unit": unit}


def make_input(spec: EstSpec, rng: random.Random) -> JsonValue:
    x: dict[str, JsonValue] = {f.name: _measure(spec, rng, f.dimension, 10, 400) for f in spec.factors}
    dim, big, small = spec.difference
    if "difference" in spec.mechanisms:
        x[small] = _measure(spec, rng, dim, 10, 400)
        x[big] = _above(spec, rng, dim, x[small])  # type: ignore[arg-type]
    if "temperature" in spec.mechanisms:
        cold = rng.randint(250, 300)
        x[spec.temps[1]] = _temperature(spec, rng, cold)
        x[spec.temps[0]] = _temperature(spec, rng, cold + rng.randint(30, 80))
    if "sum" in spec.mechanisms:
        for name in spec.summands[1]:
            x[name] = _measure(spec, rng, spec.summands[0], 10, 400)
    return x


# ---------------------------------------------------------------- statement

def _formula(spec: EstSpec) -> str:
    words = {1: "", -1: " divided out", 2: " squared", 3: " cubed"}
    parts = [f"`{f.name}`{words[f.power if 'power' in spec.mechanisms else max(-1, min(1, f.power))]}"
             f" ({f.dimension})" for f in spec.factors]
    if "difference" in spec.mechanisms:
        dim, big, small = spec.difference
        parts.append(f"(`{big}` minus the `{small}`, both {dim})")
    if "temperature" in spec.mechanisms:
        hot, cold = spec.temps
        parts.append(f"(temperature `{hot}` minus temperature `{cold}`, in degrees {spec.temp_scale})")
    if "sum" in spec.mechanisms:
        dim, names = spec.summands
        parts.append(f"(the sum of {', '.join(f'`{n}`' for n in names)}, all {dim})")
    return " times ".join(parts)


def _unit_table(spec: EstSpec) -> str:
    lines = []
    for dim in sorted(METRIC):
        units = _units(spec.mechanisms, dim)
        base = SI_BASE[dim]
        listed = ", ".join(f"1 {u} = {units[u]} {base}" for u in sorted(units) if u != base)
        lines.append(f"- {dim}: {listed}.")
    return "\n".join(lines)


def describe(spec: EstSpec) -> str:
    forms = ["`{\"low\": a, \"high\": b, \"unit\": u}`: the true value lies in [a, b]"]
    if "plus_minus" in spec.mechanisms:
        forms.append("`{\"value\": v, \"plus_minus\": d, \"unit\": u}`: it lies in [v - d, v + d]")
    if "percent" in spec.mechanisms:
        forms.append("`{\"value\": v, \"percent\": p, \"unit\": u}`: it lies in [v - v*p/100, v + v*p/100]")
    targets = ", ".join(f"{d} in {u}" for d, u in sorted(spec.targets.items()))
    temp = ("Temperatures come in C, F or K (K = C + 273.15, F = C * 9/5 + 32)." if "temperature" in spec.mechanisms
            else "")
    factor = width_factor(spec.level)
    powers = (" 'Squared' and 'cubed' raise the value (in the unit it is expressed in) to the power 2 and 3."
              if "power" in spec.mechanisms else "")
    return "\n".join([
        "`x` maps names to measurements. Each measurement is one of: " + "; ".join(forms) + ".",
        "Unit conversions (exact):",
        _unit_table(spec),
        f"Express every {targets}. {temp}".rstrip(),
        "",
        f"The quantity is: {_formula(spec)}. 'Divided out' means the factor divides instead of multiplying.{powers}",
        "",
        "Every measurement can independently take any value in its interval. Return `{\"low\": L, \"high\": H}` "
        "(numbers) such that every value the quantity can take lies in [L, H], and H - L is at most "
        f"{factor} times the width of the exact range of the quantity. A relative error of 1e-9 is allowed.",
    ])


def difficulty(spec: EstSpec) -> float:
    return float(spec.structure())


FAMILY: FamilyDef[EstSpec] = FamilyDef(
    name="estimation_and_units",
    title="Bounds from uncertain measurements in mixed units",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    check=check,
    witnesses=witnesses,
    reserved=True,
)
