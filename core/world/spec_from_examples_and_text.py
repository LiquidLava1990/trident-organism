"""Family spec_from_examples_and_text: recover a price rule from its text and a few priced orders, then apply it.

Per seed: the order kinds, the coupon word and whether prices round up or
down. The statement gives the rule's shape and every parameter's range; `x`
gives some parameter values (`known`), priced `examples` and `queries`. The
other parameters must be worked out from the examples. Level unlocks rule
parts every two levels (bulk pricing, per-kind multipliers, rounding, an
express surcharge, a cap, a minimum, a coupon) and from level 16 adds one order
kind every three levels.

Inputs are generated so that every parameter setting in range that fits the
examples gives the same query prices; the reference searches those settings
exhaustively, so the answer is unique and needs no human judgement.
"""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass, replace

from core.world.common import Variant, drop_variants, rule_witnesses, steps_of_three, unlocked, without
from core.world.engine import DialectHooks, FamilyDef, GenerationError, JsonValue

SCHEDULE = (("base", 1), ("fee", 1), ("bulk", 3), ("kind", 5), ("round", 7), ("express", 9), ("cap", 11), ("minimum", 13),
            ("coupon", 15))
DROPPABLE = frozenset(name for name, _ in SCHEDULE) - {"base"}
KINDS = ("oak", "pine", "ash", "elm", "fir", "yew", "beech", "birch", "cedar", "maple")
WORDS = ("SPRING", "HELLO", "THANKS", "WINTER", "FRIEND", "SUMMER")
RANGES = {"rate": range(1, 10), "fee": range(1, 21), "threshold": range(4, 13), "bulk_rate": range(1, 9),
          "step": range(2, 11), "surcharge": range(5, 31), "cap": range(50, 401, 10), "minimum": range(5, 41),
          "discount": range(5, 31), "mult": range(1, 5)}
OWNER = {"rate": "base", "fee": "fee", "threshold": "bulk", "bulk_rate": "bulk", "step": "round",
         "surcharge": "express", "cap": "cap", "minimum": "minimum", "discount": "coupon", "mult": "kind"}
STATED = ("fee", "threshold", "step", "cap")
EXAMPLE_LIMIT = 9
INPUT_DRAWS = 40
RULE_MARKS = {"base": "cost `rate`", "fee": "Add a fee of", "bulk": "every further unit", "kind": "`mult_",
              "round": "to a multiple of", "express": "`surcharge`", "cap": "is above", "minimum": "`minimum`",
              "coupon": "`discount`"}

type Params = dict[str, int]
type Order = dict[str, JsonValue]


@dataclass(frozen=True)
class TariffSpec:
    level: int
    mechanisms: frozenset[str]
    kinds: tuple[str, ...]
    coupon: str
    round_up: bool
    stated: tuple[tuple[str, int], ...]  # parameters whose values the statement gives

    def stated_value(self, name: str) -> int:
        return dict(self.stated)[name]

    def structure(self) -> int:
        """Rule parts plus order kinds."""
        return len(self.mechanisms) + len(self.kinds)


def build_spec(rng: random.Random, level: int) -> TariffSpec:
    kinds = tuple(rng.sample(KINDS, 2 + max(0, steps_of_three(level) - 4)))
    m = unlocked(SCHEDULE, level)
    stated = tuple((n, rng.choice(value_range(n))) for n in STATED if OWNER[n] in m)
    return TariffSpec(level, m, kinds, rng.choice(WORDS), rng.random() < 0.5, stated)


def parameters(spec: TariffSpec) -> list[str]:
    """The parameters of the active rule parts, multipliers named `mult_<kind>`."""
    names = [p for p, owner in OWNER.items() if owner in spec.mechanisms and p != "mult"]
    return names + ([f"mult_{k}" for k in spec.kinds] if "kind" in spec.mechanisms else [])


def value_range(name: str) -> range:
    return RANGES["mult" if name.startswith("mult_") else name]


# ---------------------------------------------------------------- the rule

def price(spec: TariffSpec, p: Params, order: Order) -> int:
    m, qty = spec.mechanisms, int(order["qty"])  # type: ignore[arg-type]
    if "bulk" in m:
        total = p["rate"] * min(qty, p["threshold"]) + p["bulk_rate"] * max(0, qty - p["threshold"])
    else:
        total = p["rate"] * qty
    if "kind" in m:
        total *= p[f"mult_{order['kind']}"]
    total += p["fee"] if "fee" in m else 0
    if "express" in m and order.get("express"):
        total += p["surcharge"]
    if "coupon" in m and order.get("code") == spec.coupon:
        total -= p["discount"]
    if "cap" in m:
        total = min(total, p["cap"])
    if "minimum" in m:
        total = max(total, p["minimum"])
    if "round" in m:
        total = -(-total // p["step"]) * p["step"] if spec.round_up else total // p["step"] * p["step"]
    return total


def open_parameters(spec: TariffSpec) -> list[str]:
    """The parameters the statement does not give: `x` gives some, the examples fix the others."""
    return [n for n in parameters(spec) if n not in STATED]


def fits(spec: TariffSpec, x: dict) -> list[Params]:
    """Every parameter setting in range that agrees with the statement and `known` and reproduces every example."""
    known = {**dict(spec.stated), **{k: int(v) for k, v in x.get("known", {}).items()}}
    open_names = [n for n in parameters(spec) if n not in known]
    out = []
    for values in itertools.product(*(value_range(n) for n in open_names)):
        p = {**known, **dict(zip(open_names, values, strict=True))}
        if all(price(spec, p, e["order"]) == e["price"] for e in x["examples"]):
            out.append(p)
    return out


def reference(spec: TariffSpec, x: JsonValue) -> JsonValue:
    """The query prices under the first fitting setting (every fitting setting agrees, by construction)."""
    found = fits(spec, x)  # type: ignore[arg-type]
    if not found:
        return []
    return [price(spec, found[0], q) for q in x["queries"]]  # type: ignore[index, union-attr]


# ---------------------------------------------------------------- inputs

def _true_params(spec: TariffSpec, rng: random.Random) -> Params:
    p = {**{n: rng.choice(value_range(n)) for n in open_parameters(spec)}, **dict(spec.stated)}
    if "bulk" in spec.mechanisms:
        p["rate"], p["bulk_rate"] = max(p["rate"], 2), rng.randint(1, max(p["rate"], 2) - 1)
    return p


def _order(spec: TariffSpec, rng: random.Random) -> Order:
    m = spec.mechanisms
    order: Order = {"qty": rng.randint(1, 20) if rng.random() < 0.7 else rng.randint(1, 3)}  # small orders meet `minimum`
    if "kind" in m:
        order["kind"] = rng.choice(spec.kinds)
    if "express" in m:
        order["express"] = rng.random() < 0.5
    if "coupon" in m:
        order["code"] = rng.choice((spec.coupon, rng.choice(WORDS), ""))
    return order


def _settled(spec: TariffSpec, x: dict) -> bool:
    """Every fitting setting gives the same query prices."""
    answers = {tuple(price(spec, p, q) for q in x["queries"]) for p in fits(spec, x)}
    return len(answers) == 1


def _attempt(spec: TariffSpec, rng: random.Random) -> dict | None:
    truth = _true_params(spec, rng)
    names = open_parameters(spec)
    hidden = set(rng.sample(names, min(len(names), 1 if spec.level < 3 else 2)))
    x: dict = {"known": {n: truth[n] for n in names if n not in hidden}, "examples": [],
               "queries": [_order(spec, rng) for _ in range(3)]}
    while len(x["examples"]) < EXAMPLE_LIMIT:
        order = _order(spec, rng)
        x["examples"].append({"order": order, "price": price(spec, truth, order)})
        if len(x["examples"]) >= 2 and _settled(spec, x):
            return x
    return None


def make_input(spec: TariffSpec, rng: random.Random) -> JsonValue:
    for _ in range(INPUT_DRAWS):
        x = _attempt(spec, rng)
        if x is not None:
            return x
    raise GenerationError(
        f"spec_from_examples_and_text found no input whose examples settle the queries at level {spec.level} in "
        f"{INPUT_DRAWS} draws. This is a World bug: raise EXAMPLE_LIMIT."
    )


# ---------------------------------------------------------------- variants and witnesses

def rule_variants(spec: TariffSpec) -> list[Variant[TariffSpec]]:
    """Each rule part ignored, and the rounding direction misread."""
    out = drop_variants(spec, DROPPABLE)
    if "round" in spec.mechanisms:
        out.append(("round_direction", replace(spec, round_up=not spec.round_up)))
    return out


def witnesses(spec: TariffSpec, rng: random.Random) -> list[JsonValue]:
    return rule_witnesses(spec, rng, rule_variants(spec), make_input, reference, tries=40)


def mechanisms(spec: TariffSpec) -> frozenset[str]:
    return spec.mechanisms


def blind(spec: TariffSpec, unknown: frozenset[str]) -> TariffSpec:
    return without(spec, unknown)


# ---------------------------------------------------------------- statement

def _steps(spec: TariffSpec) -> list[str]:
    m = spec.mechanisms
    lines = [f"The first {spec.stated_value('threshold')} units cost `rate` each and every further unit costs "
             "`bulk_rate`." if "bulk" in m else "Units cost `rate` per unit."]
    if "kind" in m:
        lines.append("That is multiplied by the multiplier of the order's `kind`: `mult_<kind>`.")
    if "fee" in m:
        lines.append(f"Add a fee of {spec.stated_value('fee')}.")
    if "express" in m:
        lines.append("If the order is `express`, add `surcharge`.")
    if "coupon" in m:
        lines.append(f"If the order's `code` is `{spec.coupon}`, subtract `discount`.")
    if "cap" in m:
        lines.append(f"If the price is above {spec.stated_value('cap')}, it becomes {spec.stated_value('cap')}.")
    if "minimum" in m:
        lines.append("If the price is below `minimum`, it becomes `minimum`.")
    if "round" in m:
        lines.append(f"Round {'up' if spec.round_up else 'down'} to a multiple of {spec.stated_value('step')}.")
    return lines


def _ranges(spec: TariffSpec) -> str:
    shown = sorted({n if not n.startswith("mult_") else "mult_<kind>" for n in open_parameters(spec)})
    return "; ".join(f"`{n}` {value_range(n).start} to {value_range(n)[-1]}" for n in shown)


def _order_fields(spec: TariffSpec) -> str:
    m = spec.mechanisms
    kinds = f", a `kind` (one of {', '.join(f'`{k}`' for k in spec.kinds)})" if "kind" in m else ""
    express = ", `express` true or false" if "express" in m else ""
    return f"`qty` units{kinds}{express}{', a `code`' if 'coupon' in m else ''}"


def describe(spec: TariffSpec) -> str:
    return "\n".join([
        f"A shop prices each order ({_order_fields(spec)}) in whole numbers, in this order:",
        *[f"{i}. {line}" for i, line in enumerate(_steps(spec), 1)],
        "",
        f"The other parameters are whole numbers: {_ranges(spec)}. `x[\"known\"]` gives some parameters; the rest follow "
        "from `x[\"examples\"]` (orders with their prices), which pin down the price of every query.",
        "Return the list of prices of `x[\"queries\"]`, in order.",
    ])


def difficulty(spec: TariffSpec) -> float:
    return float(spec.structure())


def hidden_count(level: int) -> int:
    return min(8 + level // 2, 14)


FAMILY: FamilyDef[TariffSpec] = FamilyDef(
    name="spec_from_examples_and_text",
    title="Recover a price rule from text and examples",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    hidden_count=hidden_count,
    witnesses=witnesses,
    reserved=True,
    dialect=DialectHooks(excluded=(  # P-59: no P59 dialects
        "x holds its own priced examples: priced by the manual the office has no answer, priced by the "
        "office x names the dialect")),
)
