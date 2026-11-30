"""Family long_spec: an order-pricing specification with many interacting rules.

Per seed: category names, which rules are active (bulk discount, category
sales, buy-X-get-one-free, tier and loyalty discounts, coupons, cheapest unit
free, a discount cap, tax with exemptions, shipping with heavy goods and a
weekend surcharge), every rule parameter, how order discounts combine, and the
rounding mode. Level: more active rules (2 + level, then extra sale categories
and coupon codes), more order lines.

Every stated rule must bite: a spec is kept only if dropping any one rule (or
flipping the rounding mode, or the combining mode when two order discounts
exist) changes some answer, and every hidden case set carries a witness input
for each of them, so a solution that ignores a rule always fails.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace

from core.world.engine import PROBED_TO, FamilyDef, GenerationError, JsonValue

CATEGORY_POOL = ("books", "tools", "food", "toys", "garden", "audio", "paint", "shoes", "tea", "lamps")
TIERS = ("basic", "silver", "gold")
DAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")
WEEKEND = ("sat", "sun")
RULES = ("bulk", "sale", "bogo", "tier", "loyalty", "coupon", "cheapest_free", "cap", "tax", "shipping")
ORDER_DISCOUNTS = frozenset({"tier", "loyalty", "coupon"})
PROBES = 80
WITNESS_DRAWS = 120
MAX_DRAWS = 300


@dataclass(frozen=True)
class PriceSpec:
    level: int
    categories: tuple[str, ...]
    rules: frozenset[str]
    half_up: bool
    stack_discounts: bool  # True: order discounts add up; False: only the largest applies
    bulk: tuple[int, int]  # (min qty, percent)
    sales: dict[str, int]  # category -> percent
    bogo: tuple[str, int]  # (category, every n-th unit free)
    tier_pct: dict[str, int]
    excluded: str  # category excluded from tier and loyalty discounts
    loyalty: tuple[int, int]  # (percent per year, cap percent)
    coupons: dict[str, tuple[str, int, int]]  # code -> ("fixed", cents, min subtotal) | ("pct", percent, 0)
    cheapest_units: int
    cap_pct: int
    tax: tuple[int, frozenset[str]]  # (percent, exempt categories)
    shipping: tuple[int, int, str, int, int]  # (fee, free threshold, heavy category, per heavy unit, weekend fee)
    max_lines: int


def _rule_set(rng: random.Random, level: int) -> frozenset[str]:
    return frozenset(rng.sample(RULES, min(len(RULES), 2 + level)))


def _coupons(rng: random.Random, level: int) -> dict[str, tuple[str, int, int]]:
    count = 1 + max(0, level - 8) // 2
    out: dict[str, tuple[str, int, int]] = {}
    while len(out) < count:
        code = "".join(rng.choice("ABCDEFGHJKMNPQRSTUVWXYZ") for _ in range(4)) + str(rng.randint(2, 9))
        if rng.random() < 0.5:
            out[code] = ("fixed", rng.choice((500, 1000, 1500, 2500)), rng.choice((2000, 5000, 8000)))
        else:
            out[code] = ("pct", rng.choice((5, 10, 15, 20)), 0)
    return out


def _draw_spec(rng: random.Random, level: int) -> PriceSpec:
    categories = tuple(rng.sample(CATEGORY_POOL, 5))
    sale_count = 1 + max(0, level - 6) // 2
    return PriceSpec(
        level=level, categories=categories, rules=_rule_set(rng, level), half_up=rng.random() < 0.5,
        stack_discounts=rng.random() < 0.5, bulk=(rng.randint(3, 5), rng.choice((5, 10, 15))),
        sales={c: rng.choice((10, 20, 25, 30)) for c in rng.sample(categories, min(4, sale_count))},
        bogo=(rng.choice(categories), rng.randint(2, 4)),
        tier_pct={"basic": 0, "silver": rng.choice((3, 5)), "gold": rng.choice((8, 10, 12))},
        excluded=rng.choice(categories), loyalty=(rng.randint(1, 2), rng.choice((4, 6, 8))),
        coupons=_coupons(rng, level), cheapest_units=rng.randint(5, 8), cap_pct=rng.choice((20, 25, 30)),
        tax=(rng.choice((5, 7, 8, 10, 20)), frozenset(rng.sample(categories, rng.randint(1, 2)))),
        shipping=(rng.choice((499, 599, 799)), rng.choice((5000, 7500, 10000)), rng.choice(categories),
                  rng.choice((100, 150, 250)), rng.choice((200, 300))),
        max_lines=2 + level,
    )


def build_spec(rng: random.Random, level: int) -> PriceSpec:
    """Redraw until every stated rule changes the answer for some typical order."""
    for _ in range(MAX_DRAWS):
        spec = _draw_spec(rng, level)
        probes = [make_input(spec, random.Random(level * 7 + i)) for i in range(PROBES)]
        answers = [reference(spec, x) for x in probes]
        if all(any(reference(v, x) != y for x, y in zip(probes, answers, strict=True)) for _, v in rule_variants(spec)):
            return spec
    raise GenerationError(
        f"long_spec found no spec at level {level} where every rule bites in {MAX_DRAWS} draws. "
        "This is a World bug: widen the order generator."
    )


def rule_variants(spec: PriceSpec) -> list[tuple[str, PriceSpec]]:
    """The spec with one stated rule ignored: each active rule dropped, the rounding mode flipped, and the
    combining mode flipped when at least two order discounts exist."""
    out = [(rule, replace(spec, rules=spec.rules - {rule})) for rule in sorted(spec.rules)]
    out.append(("rounding", replace(spec, half_up=not spec.half_up)))
    if len(spec.rules & ORDER_DISCOUNTS) >= 2:
        out.append(("combining", replace(spec, stack_discounts=not spec.stack_discounts)))
    return out


def witnesses(spec: PriceSpec, rng: random.Random) -> list[JsonValue]:
    """For every rule variant, a fresh order on which ignoring that rule gives a different answer."""
    found: list[JsonValue] = []
    for _, variant in rule_variants(spec):
        draws = [make_input(spec, rng) for _ in range(WITNESS_DRAWS)]
        found.append(next((x for x in draws if reference(variant, x) != reference(spec, x)), draws[0]))
    return found


# ---------------------------------------------------------------- reference

@dataclass(frozen=True)
class Line:
    cat: str
    qty: int
    price: int


@dataclass(frozen=True)
class Order:
    lines: tuple[Line, ...]
    tier: str
    years: int
    coupon: str | None
    day: str


def parse_order(x: JsonValue) -> Order:
    """The order as typed records. Fields the statement does not use are ignored."""
    data = x if isinstance(x, dict) else {}
    items = data.get("items", [])
    lines = tuple(Line(str(i["cat"]), int(i["qty"]), int(i["price"]))  # type: ignore[arg-type, index, call-overload]
                  for i in (items if isinstance(items, list) else []))
    coupon = data.get("coupon")
    return Order(lines, str(data.get("tier", "basic")), int(data.get("years", 0)),  # type: ignore[arg-type]
                 coupon if isinstance(coupon, str) else None, str(data.get("day", "mon")))


def pct(spec: PriceSpec, amount: int, percent: int) -> int:
    """percent % of amount, rounded as the spec says (half up, or down)."""
    if spec.half_up:
        return (amount * percent + 50) // 100
    return amount * percent // 100


def _line_amount(spec: PriceSpec, line: Line) -> int:
    paid = line.qty
    if "bogo" in spec.rules and line.cat == spec.bogo[0]:
        paid -= line.qty // spec.bogo[1]
    rates = [0]
    if "bulk" in spec.rules and line.qty >= spec.bulk[0]:
        rates.append(spec.bulk[1])
    if "sale" in spec.rules:
        rates.append(spec.sales.get(line.cat, 0))
    gross = paid * line.price
    return gross - pct(spec, gross, max(rates))


def _order_discounts(spec: PriceSpec, order: Order, amounts: list[int], subtotal: int) -> list[int]:
    """Step 2: every order discount that applies (tier and loyalty on the base, coupons on the subtotal)."""
    base = subtotal - sum(a for a, line in zip(amounts, order.lines, strict=True) if line.cat == spec.excluded)
    found: list[int] = []
    if "tier" in spec.rules:
        found.append(pct(spec, base, spec.tier_pct.get(order.tier, 0)))
    if "loyalty" in spec.rules:
        found.append(pct(spec, base, min(spec.loyalty[1], spec.loyalty[0] * order.years)))
    coupon = spec.coupons.get(order.coupon) if order.coupon is not None else None
    if "coupon" in spec.rules and coupon is not None:
        kind, value, minimum = coupon
        if kind == "pct":
            found.append(pct(spec, subtotal, value))
        elif subtotal >= minimum:
            found.append(min(value, subtotal))
    return found


def _discount(spec: PriceSpec, order: Order, amounts: list[int], subtotal: int) -> int:
    """Step 3: combine order discounts, add the cheapest unit, then the cap and the subtotal bound."""
    found = _order_discounts(spec, order, amounts, subtotal)
    total = sum(found) if spec.stack_discounts else max(found, default=0)
    units = sum(line.qty for line in order.lines)
    if "cheapest_free" in spec.rules and order.lines and units >= spec.cheapest_units:
        total += min(line.price for line in order.lines)
    if "cap" in spec.rules:
        total = min(total, pct(spec, subtotal, spec.cap_pct))
    return min(total, subtotal)


def _tax(spec: PriceSpec, order: Order, amounts: list[int], discount: int) -> int:
    if "tax" not in spec.rules:
        return 0
    percent, exempt = spec.tax
    taxable = sum(a for a, line in zip(amounts, order.lines, strict=True) if line.cat not in exempt)
    return pct(spec, max(0, taxable - discount), percent)


def _shipping(spec: PriceSpec, order: Order, net: int) -> int:
    """Step 4: free above the threshold, else the fee plus heavy units plus the weekend surcharge."""
    if "shipping" not in spec.rules:
        return 0
    fee, threshold, heavy, per_unit, weekend = spec.shipping
    if net >= threshold:
        return 0
    heavy_units = sum(line.qty for line in order.lines if line.cat == heavy)
    return fee + per_unit * heavy_units + (weekend if order.day in WEEKEND else 0)


def reference(spec: PriceSpec, x: JsonValue) -> JsonValue:
    order = parse_order(x)
    amounts = [_line_amount(spec, line) for line in order.lines]
    subtotal = sum(amounts)
    discount = _discount(spec, order, amounts, subtotal)
    tax = _tax(spec, order, amounts, discount)
    shipping = _shipping(spec, order, subtotal - discount)
    total = subtotal - discount + tax + shipping
    return {"subtotal": subtotal, "discount": discount, "tax": tax, "shipping": shipping, "total": total}


# ---------------------------------------------------------------- generation

def make_input(spec: PriceSpec, rng: random.Random) -> JsonValue:
    items = []
    for i in range(rng.randint(1, spec.max_lines)):
        items.append({"sku": f"S{rng.randint(100, 999)}{i}", "cat": rng.choice(spec.categories),
                      "qty": rng.randint(1, 7), "price": rng.randint(1, 60) * 50 + rng.choice((0, 49, 99))})
    coupon = rng.choice(list(spec.coupons)) if rng.random() < 0.6 else rng.choice(["NOPE1", None])
    return {"items": items, "tier": rng.choice(TIERS), "years": rng.randint(0, 9),
            "coupon": coupon, "day": rng.choice(DAYS)}


# ---------------------------------------------------------------- statement

def _line_rules(spec: PriceSpec) -> list[str]:
    out = []
    if "bogo" in spec.rules:
        n = spec.bogo[1]
        out.append(f"Free units: in a line of category `{spec.bogo[0]}`, units number {n}, {2 * n}, {3 * n}, ... "
                   f"are free, so the paid units are qty - floor(qty / {n}).")
    if "bulk" in spec.rules:
        out.append(f"Bulk rate: a line with qty >= {spec.bulk[0]} qualifies for {spec.bulk[1]}% off.")
    if "sale" in spec.rules:
        sales = ", ".join(f"`{c}` {p}%" for c, p in sorted(spec.sales.items()))
        out.append(f"Sale rates by category: {sales}.")
    out.append("Line amount = paid units * price, minus the line's single largest qualifying rate (rates never "
               "add up; with no rate the discount is 0) taken as a percentage of that amount.")
    return out


def _order_rules(spec: PriceSpec) -> list[str]:
    base = f"the subtotal minus the line amounts of category `{spec.excluded}`"
    out = []
    if "tier" in spec.rules:
        tiers = ", ".join(f"`{t}` {p}%" for t, p in spec.tier_pct.items())
        out.append(f"Tier discount: by `tier` ({tiers}) of {base}.")
    if "loyalty" in spec.rules:
        out.append(f"Loyalty discount: {spec.loyalty[0]}% per year in `years`, at most {spec.loyalty[1]}%, of {base}.")
    if "coupon" in spec.rules:
        out += [_coupon_text(code, c) for code, c in sorted(spec.coupons.items())]
        out.append("Any other coupon value (including null) gives nothing.")
    if not out:
        return ["There are no order discounts: the step 2 amount is 0."]
    combine = ("The step 2 amount is the sum of all of these that apply." if spec.stack_discounts
               else "The step 2 amount is the largest of these (0 if none applies).")
    return out + [combine]


def _coupon_text(code: str, coupon: tuple[str, int, int]) -> str:
    kind, value, minimum = coupon
    if kind == "pct":
        return f"Coupon `{code}`: {value}% of the subtotal."
    return f"Coupon `{code}`: {value} cents off when the subtotal is at least {minimum} (never more than the subtotal)."


def _final_rules(spec: PriceSpec) -> list[str]:
    out = ["The discount starts as the step 2 amount."]
    if "cheapest_free" in spec.rules:
        out.append(f"Cheapest unit free: if the order has at least {spec.cheapest_units} units in total (sum of qty), "
                   "add the lowest unit `price` among all lines to the discount.")
    if "cap" in spec.rules:
        out.append(f"Cap: the discount may not exceed {spec.cap_pct}% of the subtotal.")
    out.append("The discount never exceeds the subtotal.")
    if "tax" in spec.rules:
        exempt = ", ".join(f"`{c}`" for c in sorted(spec.tax[1]))
        out.append(f"Tax: {spec.tax[0]}% of max(0, T - discount), where T is the sum of line amounts whose "
                   f"category is not exempt (exempt: {exempt}). Without this rule tax is 0.")
    else:
        out.append("Tax is 0.")
    return out


def _shipping_text(spec: PriceSpec) -> str:
    if "shipping" not in spec.rules:
        return "Shipping is 0."
    fee, threshold, heavy, per_unit, weekend = spec.shipping
    return (f"Shipping: 0 if subtotal - discount >= {threshold}. Otherwise {fee}, plus {per_unit} per unit of "
            f"category `{heavy}`, plus {weekend} if `day` is `sat` or `sun`.")


def describe(spec: PriceSpec) -> str:
    rounding = ("rounded half up to a whole cent (floor((a * p + 50) / 100))" if spec.half_up
                else "rounded down to a whole cent (floor(a * p / 100))")
    sections = [
        "`x` is an order: `{\"items\": [{\"sku\": s, \"cat\": category, \"qty\": n, \"price\": cents}, ...], "
        "\"tier\": \"basic\"|\"silver\"|\"gold\", \"years\": n, \"coupon\": string or null, \"day\": "
        "\"mon\"..\"sun\"}`. All money is in integer cents. Fields not used by the rules below are ignored.",
        f"Every percentage p of an amount a is {rounding}, computed separately each time a rule uses one.",
        "",
        "Step 1, lines:", *[f"- {r}" for r in _line_rules(spec)],
        "Subtotal = sum of line amounts.",
        "",
        "Step 2, order discounts (all computed from the subtotal of step 1):", *[f"- {r}" for r in _order_rules(spec)],
        "",
        "Step 3, discount and tax:", *[f"- {r}" for r in _final_rules(spec)],
        "",
        "Step 4: " + _shipping_text(spec),
        "",
        "Return `{\"subtotal\": int, \"discount\": int, \"tax\": int, \"shipping\": int, \"total\": int}` with "
        "total = subtotal - discount + tax + shipping.",
    ]
    return "\n".join(sections)


def difficulty(spec: PriceSpec) -> float:
    return 2.0 * len(spec.rules) + len(spec.sales) + len(spec.coupons) + spec.max_lines / 2


FAMILY: FamilyDef[PriceSpec] = FamilyDef(
    name="long_spec",
    title="Long specification with interacting rules",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    witnesses=witnesses,
    top_level=PROBED_TO,  # proven: structure rises every 3 levels and the reference stays far inside the time limit
)
