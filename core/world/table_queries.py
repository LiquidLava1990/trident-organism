"""Family table_queries: answer a query, written in prose, over tables given as input.

Per seed: table and column names, column types, the filter (which columns,
operators and constants, arranged as OR of AND groups), an optional derived
column, grouping with aggregates and a HAVING filter, DISTINCT, a join, the
sort keys and directions, OFFSET and LIMIT. Level: one more predicate every
two levels and one more OR group every five, more clauses at once, nulls with
SQL semantics (from level 4), joins (from level 5), more rows.
"""

from __future__ import annotations

import random
from dataclasses import dataclass
from functools import cmp_to_key

from core.world.engine import PROBED_TO, FamilyDef, JsonValue, canonical

WORDS = ("amber", "birch", "cedar", "delta", "ember", "flint", "grove", "haven", "iris", "jade",
         "kelp", "lumen", "maple", "north", "onyx", "pearl")
COL_NAMES = ("qty", "price", "score", "age", "rank", "load", "level", "size", "cost", "speed", "tier", "gain")
TEXT_NAMES = ("city", "team", "color", "kind", "tag", "zone")
INT_OPS = ("=", "!=", "<", "<=", ">", ">=")
AGGS = ("count_all", "count", "sum", "min", "max")
type Value = int | str | None
type Row = dict[str, Value]


@dataclass(frozen=True)
class Pred:
    col: str
    op: str  # one of INT_OPS, or "startswith"
    value: int | str


@dataclass(frozen=True)
class Agg:
    func: str
    col: str  # "" for count_all
    out: str


@dataclass(frozen=True)
class TableSpec:
    level: int
    table: str
    int_cols: tuple[str, ...]
    text_col: str
    vocab: tuple[str, ...]
    right_table: str
    right_cols: tuple[str, ...]  # join key is text_col; these are extra int columns
    join: bool
    nulls: bool
    where: tuple[tuple[Pred, ...], ...]  # a row passes when every predicate of at least one group holds
    derived: tuple[str, str, int, str] | None  # (name, col a, k, col b): a * k + b
    group: str | None
    aggs: tuple[Agg, ...]
    having: Pred | None
    distinct: bool
    select: tuple[str, ...]
    order: tuple[tuple[str, bool], ...]  # (column, descending)
    offset: int
    limit: int | None
    rows: int


def _pred(rng: random.Random, int_cols: list[str], text_col: str, vocab: tuple[str, ...]) -> Pred:
    if rng.random() < 0.3:
        if rng.random() < 0.5:
            return Pred(text_col, rng.choice(("=", "!=")), rng.choice(vocab))
        return Pred(text_col, "startswith", rng.choice(vocab)[: rng.randint(1, 2)])
    return Pred(rng.choice(int_cols), rng.choice(INT_OPS), rng.randint(0, 60))


def _group_parts(rng: random.Random, level: int, cols: list[str]) -> tuple[tuple[Agg, ...], Pred | None]:
    funcs = rng.sample(AGGS, min(len(AGGS), 1 + level // 3))
    aggs = tuple(Agg(f, "" if f == "count_all" else rng.choice(cols), f"{f}_{i}") for i, f in enumerate(funcs))
    having = None
    if level >= 4 and rng.random() < 0.7:
        having = Pred(rng.choice(aggs).out, rng.choice((">", ">=", "<", "!=")), rng.randint(1, 40))
    return aggs, having


def _where(rng: random.Random, level: int, cols: list[str], text_col: str,
           vocab: tuple[str, ...]) -> tuple[tuple[Pred, ...], ...]:
    """1 + level // 2 predicates dealt into 1 + (level + 2) // 5 OR groups (never an empty group)."""
    preds = [_pred(rng, cols, text_col, vocab) for _ in range(1 + level // 2)]
    groups: list[list[Pred]] = [[] for _ in range(min(len(preds), 1 + (level + 2) // 5))]
    for index, pred in enumerate(preds):
        groups[index % len(groups)].append(pred)
    return tuple(tuple(group) for group in groups)


def _order(rng: random.Random, outputs: list[str]) -> tuple[tuple[str, bool], ...]:
    keys = rng.sample(outputs, min(len(outputs), rng.randint(1, 2)))
    return tuple((k, rng.random() < 0.5) for k in keys)


def _draw_spec(rng: random.Random, level: int) -> TableSpec:
    int_cols = rng.sample(COL_NAMES, 2 + min(4, level // 2))
    text_col = rng.choice(TEXT_NAMES)
    vocab = tuple(rng.sample(WORDS, min(len(WORDS), 4 + level // 3)))
    right_cols = tuple(rng.sample([c for c in COL_NAMES if c not in int_cols], 2))
    join = level >= 5 and rng.random() < 0.6
    cols = int_cols + (list(right_cols) if join else [])
    derived = None
    if level >= 3 and rng.random() < 0.6:
        derived = ("calc", rng.choice(cols), rng.randint(2, 5), rng.choice(cols))
        cols = cols + ["calc"]
    where = _where(rng, level, cols, text_col, vocab)
    group = text_col if level >= 3 and rng.random() < 0.5 else None
    aggs, having = _group_parts(rng, level, cols) if group else ((), None)
    select = tuple(rng.sample(cols + [text_col], min(len(cols) + 1, 2 + level // 3)))
    outputs = [group] + [a.out for a in aggs] if group else list(select)
    return TableSpec(
        level=level, table=rng.choice(("orders", "items", "runs", "trips", "units")), int_cols=tuple(int_cols),
        text_col=text_col, vocab=vocab, right_table=rng.choice(("info", "extra", "meta")), right_cols=right_cols,
        join=join, nulls=level >= 4, where=where, derived=derived, group=group,
        aggs=aggs, having=having, distinct=not group and level >= 2 and rng.random() < 0.4, select=select,
        order=_order(rng, outputs), offset=rng.randint(0, 2) if level >= 2 else 0,
        limit=rng.randint(2, 6) if level >= 2 and rng.random() < 0.6 else None, rows=5 + 3 * level,
    )


def build_spec(rng: random.Random, level: int) -> TableSpec:
    """Redraw until the query gives varied, mostly non-empty answers on sample tables."""
    spec = _draw_spec(rng, level)
    for _ in range(80):
        if _varied_answers(spec, rng):
            return spec
        spec = _draw_spec(rng, level)
    return spec


def _varied_answers(spec: TableSpec, rng: random.Random) -> bool:
    outputs = [canonical(reference(spec, _tables(spec, rng))) for _ in range(12)]
    return sum(1 for out in outputs if out != "[]") >= 9 and len(set(outputs)) >= 8


# ---------------------------------------------------------------- evaluation (reference)

def compare(a: Value, op: str, b: Value) -> bool:
    if a is None or b is None:
        return False
    if op == "startswith":
        return str(a).startswith(str(b))
    table = {"=": a == b, "!=": a != b, "<": a < b, "<=": a <= b, ">": a > b, ">=": a >= b}  # type: ignore[operator]
    return table[op]


def _base_rows(spec: TableSpec, x: dict[str, JsonValue]) -> list[Row]:
    left_cols = (spec.text_col, *spec.int_cols)
    rows: list[Row] = [dict(zip(left_cols, r, strict=True)) for r in x.get(spec.table, [])]  # type: ignore[arg-type]
    if not spec.join:
        return rows
    right_cols = (spec.text_col, *spec.right_cols)
    right: list[Row] = [dict(zip(right_cols, r, strict=True)) for r in x.get(spec.right_table, [])]  # type: ignore[arg-type]
    return [{**a, **b} for a in rows for b in right
            if a[spec.text_col] is not None and a[spec.text_col] == b[spec.text_col]]


def _with_derived(spec: TableSpec, rows: list[Row]) -> list[Row]:
    if spec.derived is None:
        return rows
    name, a, k, b = spec.derived
    out = []
    for row in rows:
        va, vb = row[a], row[b]
        out.append({**row, name: None if va is None or vb is None else int(va) * k + int(vb)})
    return out


def _aggregate(agg: Agg, rows: list[Row]) -> Value:
    if agg.func == "count_all":
        return len(rows)
    values = [int(r[agg.col]) for r in rows if r[agg.col] is not None]  # type: ignore[arg-type]
    if agg.func == "count":
        return len(values)
    if not values:
        return None
    return {"sum": sum, "min": min, "max": max}[agg.func](values)


def _grouped(spec: TableSpec, rows: list[Row]) -> list[list[Value]]:
    groups: dict[Value, list[Row]] = {}
    for row in rows:
        groups.setdefault(row[spec.group or ""], []).append(row)
    out: list[list[Value]] = []
    for key, members in groups.items():
        values: list[Value] = [key] + [_aggregate(a, members) for a in spec.aggs]
        named = dict(zip([spec.group or ""] + [a.out for a in spec.aggs], values, strict=True))
        if spec.having is None or compare(named[spec.having.col], spec.having.op, spec.having.value):
            out.append(values)
    return out


def output_columns(spec: TableSpec) -> list[str]:
    return [spec.group] + [a.out for a in spec.aggs] if spec.group else list(spec.select)


def _cmp_value(a: Value, b: Value) -> int:
    if a == b:
        return 0
    if a is None:
        return -1
    if b is None:
        return 1
    return -1 if a < b else 1  # type: ignore[operator]


def _sort(spec: TableSpec, table: list[list[Value]]) -> list[list[Value]]:
    cols = output_columns(spec)
    keys = list(spec.order) + [(c, False) for c in cols if c not in {k for k, _ in spec.order}]

    def cmp(r1: list[Value], r2: list[Value]) -> int:
        for col, desc in keys:
            i = cols.index(col)
            result = _cmp_value(r1[i], r2[i])
            if result:
                return -result if desc else result
        return 0

    return sorted(table, key=cmp_to_key(cmp))


def passes(spec: TableSpec, row: Row) -> bool:
    return any(all(compare(row[p.col], p.op, p.value) for p in group) for group in spec.where)


def reference(spec: TableSpec, x: JsonValue) -> JsonValue:
    data = x if isinstance(x, dict) else {}
    rows = _with_derived(spec, _base_rows(spec, data))
    rows = [r for r in rows if passes(spec, r)]
    if spec.group:
        table = _grouped(spec, rows)
    else:
        table = [[r[c] for c in spec.select] for r in rows]
        if spec.distinct:
            table = [list(t) for t in dict.fromkeys(tuple(r) for r in table)]
    table = _sort(spec, table)[spec.offset:]
    return table[: spec.limit] if spec.limit is not None else table


# ---------------------------------------------------------------- generation

def _cell(spec: TableSpec, rng: random.Random, text: bool) -> Value:
    if spec.nulls and rng.random() < 0.12:
        return None
    return rng.choice(spec.vocab) if text else rng.randint(0, 60)


def _tables(spec: TableSpec, rng: random.Random) -> dict[str, JsonValue]:
    width = len(spec.int_cols)
    left = [[_cell(spec, rng, True)] + [_cell(spec, rng, False) for _ in range(width)]
            for _ in range(rng.randint(spec.rows // 2, spec.rows))]
    data: dict[str, JsonValue] = {spec.table: left}  # type: ignore[dict-item]
    if spec.join:
        keys = rng.sample(spec.vocab, rng.randint(2, len(spec.vocab)))
        keys += rng.sample(keys, 1)
        data[spec.right_table] = [[k, _cell(spec, rng, False), _cell(spec, rng, False)] for k in keys]
    return data


def make_input(spec: TableSpec, rng: random.Random) -> JsonValue:
    """Prefer inputs with a non-empty answer, so constant answers fail."""
    data = _tables(spec, rng)
    for _ in range(30):
        if reference(spec, data):
            return data
        data = _tables(spec, rng)
    return data


# ---------------------------------------------------------------- statement

def _pred_text(pred: Pred) -> str:
    if pred.op == "startswith":
        return f"`{pred.col}` starts with `{pred.value}`"
    value = f'"{pred.value}"' if isinstance(pred.value, str) else str(pred.value)
    return f"`{pred.col}` {pred.op} {value}"


AGG_TEXT = {
    "count_all": "the number of rows in the group",
    "count": "the number of non-null values of `{col}` in the group",
    "sum": "the sum of the non-null values of `{col}` (null if there are none)",
    "min": "the smallest non-null value of `{col}` (null if there are none)",
    "max": "the largest non-null value of `{col}` (null if there are none)",
}


def _input_text(spec: TableSpec) -> list[str]:
    left = ", ".join([spec.text_col, *spec.int_cols])
    nulls = " Any cell may be null." if spec.nulls else ""
    lines = [f"`x` is an object. `x[\"{spec.table}\"]` is a list of rows, each a list [{left}]: `{spec.text_col}` "
             f"is a string, the others are integers.{nulls}"]
    if spec.join:
        right = ", ".join([spec.text_col, *spec.right_cols])
        lines.append(f"`x[\"{spec.right_table}\"]` is a list of rows [{right}] in the same style.")
    return lines


def _filter_text(spec: TableSpec) -> str:
    if len(spec.where) == 1:
        return "keep the rows for which all of these hold: " + "; ".join(_pred_text(p) for p in spec.where[0]) + "."
    groups = " OR ".join("(" + " and ".join(_pred_text(p) for p in group) + ")" for group in spec.where)
    return (f"keep the rows for which at least one of these {len(spec.where)} groups holds, a group holding when "
            f"every condition in it holds: {groups}.")


def _steps(spec: TableSpec) -> list[str]:
    steps: list[str] = []
    if spec.join:
        steps.append(f"Join: pair every `{spec.table}` row with every `{spec.right_table}` row that has the same "
                     f"`{spec.text_col}` (a null never matches). Each pair is one row with all columns of both; "
                     f"`{spec.table}` rows without a partner disappear.")
    if spec.derived:
        name, a, k, b = spec.derived
        steps.append(f"Add a column `{name}` = `{a}` * {k} + `{b}` (null if either is null).")
    steps.append(f"Filter: {_filter_text(spec)} A comparison involving null is false. Strings compare by "
                 "character code.")
    if spec.group:
        aggs = "; ".join(f"`{a.out}` = " + AGG_TEXT[a.func].format(col=a.col) for a in spec.aggs)
        steps.append(f"Group the rows by `{spec.group}` (all null values form one group). Each group gives one "
                     f"output row [`{spec.group}`, " + ", ".join(f"`{a.out}`" for a in spec.aggs) + f"] with {aggs}.")
        if spec.having:
            steps.append(f"Keep only the groups where {_pred_text(spec.having)} (null compares false).")
    else:
        steps.append("Each row gives one output row [" + ", ".join(f"`{c}`" for c in spec.select) + "].")
        if spec.distinct:
            steps.append("Remove duplicate output rows, keeping one copy of each.")
    return steps


def describe(spec: TableSpec) -> str:
    order = ", then ".join(f"`{c}` {'descending' if d else 'ascending'}" for c, d in spec.order)
    steps = _steps(spec)
    steps.append(f"Sort the output rows by {order}, then by every remaining output column ascending from left to "
                 "right. Null is smaller than every value.")
    if spec.offset or spec.limit is not None:
        limit = f", then keep at most the first {spec.limit}" if spec.limit is not None else ""
        steps.append(f"Skip the first {spec.offset} rows{limit}.")
    lines = _input_text(spec) + ["", "Compute:"]
    lines += [f"{i}. {step}" for i, step in enumerate(steps, start=1)]
    lines += ["", "Return the output rows as a JSON list of lists (null for null), in the final order."]
    return "\n".join(lines)


def difficulty(spec: TableSpec) -> float:
    clauses = sum([spec.join, spec.derived is not None, spec.group is not None, spec.having is not None,
                   spec.distinct, spec.limit is not None, spec.nulls])
    predicates = sum(len(group) for group in spec.where)
    return predicates + len(spec.where) + 2.0 * clauses + len(spec.order) + spec.rows / 10


FAMILY: FamilyDef[TableSpec] = FamilyDef(
    name="table_queries",
    title="Queries over random tables",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    top_level=PROBED_TO,  # proven: structure rises every 3 levels and the reference stays far inside the time limit
)
