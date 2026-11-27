"""Family data_analysis: exact answers to analysis questions over a generated sales table.

Per seed: the grouping column, the measure (revenue or units), the ranking tie
rule, the join convention for unknown stores, the moving-window size and how
missing months count, the median convention, the outlier factor, the
percent-change base, the coverage share and the row filters. Level unlocks one
question every two levels (totals, join, rank, change, moving window,
outliers, weighted mean, coverage) and adds a row filter every three levels.

Every stated convention bites: each hidden case set carries a witness on which
misreading it (or skipping a filter) changes the answer.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace
from fractions import Fraction

from core.world.common import Variant, drop_variants, fraction_json, rule_witnesses, steps_of_three, unlocked, without
from core.world.engine import FamilyDef, JsonValue

SCHEDULE = (("totals", 1), ("by_city", 3), ("rank", 5), ("change", 7), ("moving", 9), ("outliers", 11),
            ("weighted", 13), ("coverage", 15))
DROPPABLE = frozenset(name for name, _ in SCHEDULE) - {"totals"}
STORES = ("north", "south", "east", "west", "harbour", "market", "airport", "station", "mill", "bridge")
PRODUCTS = ("tea", "rice", "soap", "rope", "salt", "ink", "wool", "nails", "glue", "lamps")
CITIES = ("Avon", "Brill", "Corran", "Dunmore", "Elstow")
# The order filters are added in; repeated kinds exclude a different store or product each time, so none is redundant.
FILTER_ORDER = ("month_from", "min_units", "not_store", "not_product", "max_price", "month_to", "not_store",
                "not_product", "not_store")
RULE_MARKS = {"totals": "`totals`", "by_city": "`by_city`", "rank": "`rank`", "change": "`change`",
              "moving": "`moving`", "outliers": "`outliers`", "weighted": "`weighted`", "coverage": "`coverage`"}

type Row = dict[str, JsonValue]


@dataclass(frozen=True)
class Filter:
    kind: str
    value: JsonValue


@dataclass(frozen=True)
class DataSpec:
    level: int
    mechanisms: frozenset[str]
    group: str  # "store" or "product"
    revenue: bool  # measure: units * price + extra (a handling charge), else units * extra (pack size)
    extra: int
    dense_rank: bool
    left_join: bool  # rows of unlisted stores go to city "unknown"; else they are left out of by_city
    window: int
    missing_zero: bool  # a month with no rows counts as 0; else it is skipped
    median_mean: bool  # even count: mean of the two middle values; else the lower one
    outlier_factor: int
    change_on_last: bool  # percent change relative to the last month's value; else the first month's
    coverage_pct: int
    filters: tuple[Filter, ...]
    stores: tuple[str, ...]
    products: tuple[str, ...]

    def structure(self) -> int:
        """Questions plus row filters."""
        return len(self.mechanisms) + len(self.filters)


def _filters(rng: random.Random, count: int, stores: tuple[str, ...], products: tuple[str, ...]) -> tuple[Filter, ...]:
    excluded = {"not_store": iter(rng.sample(stores, 3)), "not_product": iter(rng.sample(products, 2))}
    values = {"month_from": lambda: rng.randint(2, 3), "month_to": lambda: rng.randint(6, 7),
              "min_units": lambda: rng.randint(2, 3), "not_product": lambda: next(excluded["not_product"]),
              "not_store": lambda: next(excluded["not_store"]), "max_price": lambda: rng.randint(16, 19)}
    return tuple(Filter(kind, values[kind]()) for kind in FILTER_ORDER[:count])


def build_spec(rng: random.Random, level: int) -> DataSpec:
    stores, products = tuple(rng.sample(STORES, 7)), tuple(rng.sample(PRODUCTS, 6))
    return DataSpec(
        level=level, mechanisms=unlocked(SCHEDULE, level), group=rng.choice(("store", "product")),
        revenue=rng.random() < 0.5, extra=rng.randint(2, 40), dense_rank=rng.random() < 0.5, left_join=rng.random() < 0.5,
        window=rng.randint(2, 3), missing_zero=rng.random() < 0.5, median_mean=rng.random() < 0.5,
        outlier_factor=rng.randint(2, 3), change_on_last=rng.random() < 0.5, coverage_pct=rng.choice((50, 60, 70, 75)),
        filters=_filters(rng, steps_of_three(level), stores, products), stores=stores, products=products)


# ---------------------------------------------------------------- reference

def _keeps(f: Filter, row: Row) -> bool:
    checks = {"month_from": lambda: row["month"] >= f.value, "month_to": lambda: row["month"] <= f.value,  # type: ignore[operator]
              "min_units": lambda: row["units"] >= f.value, "not_product": lambda: row["product"] != f.value,  # type: ignore[operator]
              "not_store": lambda: row["store"] != f.value, "max_price": lambda: row["price"] <= f.value}  # type: ignore[operator]
    return bool(checks[f.kind]())


def kept_rows(spec: DataSpec, x: JsonValue) -> list[Row]:
    rows = x.get("rows", []) if isinstance(x, dict) else []
    return [r for r in rows if all(_keeps(f, r) for f in spec.filters)]  # type: ignore[union-attr, arg-type]


def _measure(spec: DataSpec, row: Row) -> int:
    units = int(row["units"])  # type: ignore[arg-type]
    return units * int(row["price"]) + spec.extra if spec.revenue else units * spec.extra  # type: ignore[arg-type]


def _totals(spec: DataSpec, rows: list[Row]) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in rows:
        key = str(row[spec.group])
        out[key] = out.get(key, 0) + _measure(spec, row)
    return out


def _by_city(spec: DataSpec, rows: list[Row], x: dict[str, JsonValue]) -> dict[str, int]:
    city = {str(s["store"]): str(s["city"]) for s in x.get("stores", [])}  # type: ignore[union-attr, index]
    out: dict[str, int] = {}
    for row in rows:
        name = city.get(str(row["store"]), "unknown" if spec.left_join else "")
        if name:
            out[name] = out.get(name, 0) + _measure(spec, row)
    return out


def _rank(spec: DataSpec, totals: dict[str, int]) -> dict[str, int]:
    values = sorted(set(totals.values()), reverse=True)
    if spec.dense_rank:
        return {k: values.index(v) + 1 for k, v in totals.items()}
    return {k: 1 + sum(1 for other in totals.values() if other > v) for k, v in totals.items()}


def _change(spec: DataSpec, rows: list[Row]) -> dict[str, JsonValue]:
    monthly: dict[str, dict[int, int]] = {}
    for row in rows:
        months = monthly.setdefault(str(row[spec.group]), {})
        months[int(row["month"])] = months.get(int(row["month"]), 0) + _measure(spec, row)  # type: ignore[arg-type]
    out: dict[str, JsonValue] = {}
    for key, months in monthly.items():
        first, last = months[min(months)], months[max(months)]
        base = last if spec.change_on_last else first
        out[key] = fraction_json(Fraction(100 * (last - first), base)) if len(months) > 1 else None
    return out


def _moving(spec: DataSpec, rows: list[Row]) -> list[JsonValue]:
    by_month: dict[int, int] = {}
    for row in rows:
        by_month[int(row["month"])] = by_month.get(int(row["month"]), 0) + _measure(spec, row)  # type: ignore[arg-type]
    if not by_month:
        return []
    months = range(min(by_month), max(by_month) + 1) if spec.missing_zero else sorted(by_month)
    series = [by_month.get(m, 0) for m in months]
    k = spec.window
    return [fraction_json(Fraction(sum(series[i:i + k]), k)) for i in range(len(series) - k + 1)]


def median(spec: DataSpec, values: list[int]) -> Fraction:
    ordered, n = sorted(values), len(values)
    if n % 2:
        return Fraction(ordered[n // 2])
    return Fraction(ordered[n // 2 - 1] + ordered[n // 2], 2) if spec.median_mean else Fraction(ordered[n // 2 - 1])


def _outliers(spec: DataSpec, rows: list[Row]) -> list[JsonValue]:
    groups: dict[str, list[int]] = {}
    for row in rows:
        groups.setdefault(str(row[spec.group]), []).append(int(row["units"]))  # type: ignore[arg-type]
    middle = {k: median(spec, v) for k, v in groups.items()}
    return sorted(str(r["id"]) for r in rows if r["units"] > spec.outlier_factor * middle[str(r[spec.group])])  # type: ignore[operator]


def _weighted(spec: DataSpec, rows: list[Row]) -> dict[str, JsonValue]:
    paid: dict[str, list[int]] = {}
    for row in rows:
        sums = paid.setdefault(str(row[spec.group]), [0, 0])
        sums[0] += int(row["units"]) * int(row["price"])  # type: ignore[arg-type]
        sums[1] += int(row["units"])  # type: ignore[arg-type]
    return {k: fraction_json(Fraction(a, b)) for k, (a, b) in paid.items()}


def _coverage(spec: DataSpec, totals: dict[str, int]) -> int:
    grand, running = sum(totals.values()), 0
    for count, value in enumerate(sorted(totals.values(), reverse=True), start=1):
        running += value
        if 100 * running >= spec.coverage_pct * grand:
            return count
    return 0


def reference(spec: DataSpec, x: JsonValue) -> JsonValue:
    rows = kept_rows(spec, x)
    totals = _totals(spec, rows)
    m = spec.mechanisms
    answers: dict[str, JsonValue] = {"totals": dict(totals)}  # type: ignore[dict-item]
    parts = {"by_city": lambda: _by_city(spec, rows, x if isinstance(x, dict) else {}), "rank": lambda: _rank(spec, totals),
             "change": lambda: _change(spec, rows), "moving": lambda: _moving(spec, rows),
             "outliers": lambda: _outliers(spec, rows), "weighted": lambda: _weighted(spec, rows),
             "coverage": lambda: _coverage(spec, totals)}
    answers.update({name: make() for name, make in parts.items() if name in m})  # type: ignore[misc]
    return answers


# ---------------------------------------------------------------- variants and witnesses

def rule_variants(spec: DataSpec) -> list[Variant[DataSpec]]:
    """Each convention misread, each filter skipped, each question left out."""
    out: list[Variant[DataSpec]] = [("measure", replace(spec, revenue=not spec.revenue))]
    flips = {"by_city": "left_join", "rank": "dense_rank", "change": "change_on_last", "moving": "missing_zero",
             "outliers": "median_mean"}
    out += [(f"{name}_convention", replace(spec, **{field: not getattr(spec, field)}))
            for name, field in flips.items() if name in spec.mechanisms]
    out += [(f"filter{i}", replace(spec, filters=spec.filters[:i] + spec.filters[i + 1:]))
            for i in range(len(spec.filters))]
    return out + drop_variants(spec, DROPPABLE)


def witnesses(spec: DataSpec, rng: random.Random) -> list[JsonValue]:
    return rule_witnesses(spec, rng, rule_variants(spec), make_input, reference, tries=40)


def mechanisms(spec: DataSpec) -> frozenset[str]:
    return spec.mechanisms


def blind(spec: DataSpec, unknown: frozenset[str]) -> DataSpec:
    return without(spec, unknown)


# ---------------------------------------------------------------- inputs

def make_input(spec: DataSpec, rng: random.Random) -> JsonValue:
    """Rows with small values (so ties, even groups and gaps happen) and a store table missing one store."""
    rows: list[Row] = []
    months = sorted(rng.sample(range(1, 9), rng.randint(4, 7)))
    for i in range(rng.randint(10, 16) + spec.level // 2):
        rows.append({"id": f"r{i + 1:02d}", "store": rng.choice(spec.stores), "product": rng.choice(spec.products),
                     "month": rng.choice(months), "units": rng.choice((1, 2, 2, 3, 3, 4, 5, 9, 14)),
                     "price": rng.randint(10, 20)})
    if rng.random() < 0.5:
        rows = _tied(spec, rows, rng)
    listed = rng.sample(spec.stores, len(spec.stores) - 1)
    return {"rows": rows, "stores": [{"store": s, "city": rng.choice(CITIES)} for s in listed]}


def _tied(spec: DataSpec, rows: list[Row], rng: random.Random) -> list[Row]:
    """One group's rows replaced by a copy of another group's rows, so their totals tie."""
    labels = spec.stores if spec.group == "store" else spec.products
    source, target = rng.sample(labels, 2)
    kept = [r for r in rows if r[spec.group] != target]
    copies = [{**r, spec.group: target} for r in kept if r[spec.group] == source]
    return [{**r, "id": f"r{i + 1:02d}"} for i, r in enumerate(kept + copies)]


# ---------------------------------------------------------------- statement

FILTER_TEXT = {"month_from": "`month` >= {v}", "month_to": "`month` <= {v}", "min_units": "`units` >= {v}",
               "not_product": "`product` is not `{v}`", "not_store": "`store` is not `{v}`",
               "max_price": "`price` <= {v}"}


def _questions(spec: DataSpec) -> list[str]:
    g = f"`{spec.group}`"
    tie = ("dense: equal totals share a rank and the next rank follows on (1, 2, 2, 3)" if spec.dense_rank
           else "competition: equal totals share a rank and ranks are then skipped (1, 2, 2, 4)")
    join = ("rows whose store is not listed count under the city `unknown`" if spec.left_join
            else "rows whose store is not listed are left out")
    gaps = ("a month between the first and last month with no rows counts as 0" if spec.missing_zero
            else "only months that have rows form the series (gaps are skipped)")
    middle = "the mean of the two middle values" if spec.median_mean else "the lower of the two middle values"
    base = "the last month's value" if spec.change_on_last else "the first month's value"
    text = {
        "totals": f"`totals`: object, for each {g} the sum of the measure.",
        "by_city": f"`by_city`: object, for each city (from `stores`) the sum of the measure; {join}.",
        "rank": f"`rank`: object, for each {g} its rank by total, highest total rank 1; ties are {tie}.",
        "change": f"`change`: object, for each {g}: 100 * (M_last - M_first) / B, where M_first and M_last are its "
                  f"measure in its earliest and latest month and B is {base}; null if it has rows in only one month.",
        "moving": f"`moving`: list, the mean of every {spec.window} consecutive months of the monthly measure (all "
                  f"rows), from the first month with rows to the last, full windows only, oldest first; {gaps}.",
        "outliers": f"`outliers`: sorted list of the `id` of rows whose `units` exceed {spec.outlier_factor} times "
                    f"the median `units` of the rows of the same {g}; for an even count the median is {middle}.",
        "weighted": f"`weighted`: object, for each {g}: sum of units * price over sum of units.",
        "coverage": f"`coverage`: integer, the smallest number of {g} values whose totals (largest first) add up to "
                    f"at least {spec.coverage_pct}% of all totals.",
    }
    return [text[name] for name, _ in SCHEDULE if name in spec.mechanisms]


def describe(spec: DataSpec) -> str:
    measure = (f"`units` * `price` + {spec.extra} (a handling charge per row)" if spec.revenue
               else f"`units` * {spec.extra} (every unit is a pack of {spec.extra} items)")
    filters = [FILTER_TEXT[f.kind].format(v=f.value) for f in spec.filters]
    keep = (f"First drop every row that fails any of these: {'; '.join(filters)}. Everything below uses the rows "
            "that remain (the `stores` table is not filtered)." if filters else "Every row is used.")
    return "\n".join([
        "`x` has `rows` (objects with `id`, `store`, `product`, `month` 1-8, `units`, `price`) and `stores` (objects "
        "with `store` and `city`).",
        keep,
        f"The measure of a row is {measure}. Fractions are exact `[numerator, denominator]` in lowest terms.",
        "Return an object with these keys (a group with no rows left does not appear):",
        "",
        *[f"- {q}" for q in _questions(spec)],
    ])


def difficulty(spec: DataSpec) -> float:
    return float(spec.structure())


FAMILY: FamilyDef[DataSpec] = FamilyDef(
    name="data_analysis",
    title="Exact analysis of a sales table",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    witnesses=witnesses,
    reserved=True,
)
