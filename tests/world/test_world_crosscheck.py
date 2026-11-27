"""Every family's reference checked against an independent implementation or oracle."""

from __future__ import annotations

import dataclasses
from dataclasses import dataclass, field
import itertools
import json
import random
import sqlite3
import unittest
from collections import deque
from contextlib import closing

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

try:
    from .alt_impls import alt_grid_cost, alt_repair, alt_simulation, alt_stack, alt_text
except ImportError:  # discovered as a top-level module
    from alt_impls import alt_grid_cost, alt_repair, alt_simulation, alt_stack, alt_text  # type: ignore[no-redef]

from core.world import (  # noqa: E402
    codec,
    graph_search,
    long_spec,
    program_repair,
    record_parsing,
    rule_induction,
    scheduling,
    stack_lang,
    state_machine,
    step_simulation,
    table_queries,
    text_transforms,
)
from core.world.engine import rng_for  # noqa: E402


def specs(module: object, levels: range, seeds: int) -> list[tuple[object, random.Random]]:
    family = module.FAMILY  # type: ignore[attr-defined]
    return [(family.build_spec(rng_for("x", level, seed), level), rng_for("in", level, seed))
            for level in levels for seed in range(seeds)]


class TextAndParsing(unittest.TestCase):
    def test_text_transforms_match_alternative_ops(self) -> None:
        for spec, rng in specs(text_transforms, range(1, 31), 8):
            for _ in range(6):
                x = text_transforms.make_input(spec, rng)  # type: ignore[arg-type]
                self.assertEqual(text_transforms.reference(spec, x), alt_text(spec, str(x)))  # type: ignore[arg-type]

    def test_record_parsing_recovers_generated_records(self) -> None:
        for spec, rng in specs(record_parsing, range(1, 31), 20):
            for _ in range(4):
                text, records = record_parsing.generate_records(spec, rng)  # type: ignore[arg-type]
                self.assertEqual(record_parsing.reference(spec, text), records, repr(text))  # type: ignore[arg-type]


class Interpreters(unittest.TestCase):
    def test_stack_lang_matches_flat_interpreter(self) -> None:
        for spec, rng in specs(stack_lang, range(1, 31), 10):
            for _ in range(6):
                program = str(stack_lang.make_input(spec, rng))  # type: ignore[arg-type]
                self.assertEqual(stack_lang.reference(spec, program), alt_stack(spec, program), program)  # type: ignore[arg-type]

    def test_program_repair_text_matches_model_and_reference(self) -> None:
        for spec, rng in specs(program_repair, range(1, 31, 2), 6):
            intended = support.load_solve(program_repair.render_code(spec, ()))  # type: ignore[arg-type]
            faulty = support.load_solve(program_repair.render_code(spec, spec.faults))  # type: ignore[arg-type, attr-defined]
            inputs = [program_repair.make_input(spec, rng) for _ in range(12)]  # type: ignore[arg-type]
            self.assertEqual(support.run_cases_from(faulty)(inputs),
                             program_repair.run_program(spec, spec.faults, inputs))  # type: ignore[arg-type, attr-defined]
            for x in inputs:
                self.assertEqual(intended(x), program_repair.reference(spec, x))  # type: ignore[arg-type]
                self.assertEqual(intended(x), alt_repair(spec, x))  # type: ignore[arg-type]

    def test_program_repair_model_matches_text_for_every_fault_option(self) -> None:
        for spec, rng in specs(program_repair, range(10, 31, 5), 3):
            inputs = [program_repair.make_input(spec, rng) for _ in range(8)] + [[]]  # type: ignore[arg-type]
            for s, stage in enumerate(spec.stages):  # type: ignore[attr-defined]
                for i, site in enumerate(stage.sites):
                    for o in range(1, len(site.options)):
                        fault = (program_repair.Fault(s, i, o, site.options[o][1]),)
                        text = support.load_solve(program_repair.render_code(spec, fault))  # type: ignore[arg-type]
                        with self.subTest(stage=stage.kind, option=site.options[o][0]):
                            self.assertEqual(support.run_cases_from(text)(inputs),
                                             program_repair.run_program(spec, fault, inputs))  # type: ignore[arg-type]

    def test_state_machine_matches_indexed_runner(self) -> None:
        for spec, rng in specs(state_machine, range(1, 11), 20):
            for _ in range(5):
                events = state_machine.make_input(spec, rng)  # type: ignore[arg-type]
                self.assertEqual(state_machine.reference(spec, events), _alt_machine(spec, events))  # type: ignore[arg-type]

    def test_codec_round_trips(self) -> None:
        for spec, rng in specs(codec, range(1, 11), 25):
            for _ in range(6):
                plain = codec._plain(spec, rng)  # type: ignore[arg-type]  # noqa: SLF001
                encoded = codec.encode(spec, plain)  # type: ignore[arg-type]
                self.assertEqual(codec.decode(spec, encoded), plain)  # type: ignore[arg-type]


def _rule_index(spec: state_machine.MachineSpec) -> dict[tuple[str, str], list[int]]:
    """(state, event) -> rule positions, with "any state" rules expanded to every state."""
    by_key: dict[tuple[str, str], list[int]] = {}
    for index, rule in enumerate(spec.rules):
        for state in (spec.states if rule.state == "" else (rule.state,)):
            by_key.setdefault((state, rule.event), []).append(index)
    return by_key


@dataclass
class _Run:
    state: str
    counters: dict[str, int]
    out: list[str] = field(default_factory=list)


def _alt_event(spec: state_machine.MachineSpec, by_key: dict[tuple[str, str], list[int]], run: _Run,
               event: str) -> None:
    candidates = sorted(by_key.get((run.state, event), []))
    fired = next((spec.rules[i] for i in candidates if state_machine.holds(spec.rules[i].guard, run.counters)), None)
    if fired is None:
        run.out += [spec.unmatched_word] if spec.unmatched == "emit" else []
        if spec.unmatched == "reset":
            run.state, run.counters = spec.states[0], dict.fromkeys(spec.variables, 0)
        return
    run.out += [name for kind, name, _ in fired.actions if kind == "emit"]
    for kind, name, k in fired.actions:
        if kind != "emit":
            run.counters[name] = run.counters[name] + k if kind == "add" else k
    run.state = fired.target


def _alt_machine(spec: state_machine.MachineSpec, events: list[str]) -> dict[str, object]:
    by_key = _rule_index(spec)
    run, same = _Run(spec.states[0], dict.fromkeys(spec.variables, 0)), 0
    for event in events:
        before = run.state
        _alt_event(spec, by_key, run, event)
        same = same + 1 if run.state == before else 0
        if spec.timeout and same == spec.timeout[0]:
            run.state, same = spec.timeout[1], 0
            run.out.append(spec.timeout[2])
    return {"output": run.out, "state": run.state, "vars": run.counters}


class Search(unittest.TestCase):
    def test_scheduling_dp_matches_permutations(self) -> None:
        for spec, rng in specs(scheduling, range(1, 9), 8):
            small = dataclasses.replace(spec, jobs=min(spec.jobs, 6))  # type: ignore[attr-defined, type-var]
            for _ in range(3):
                x = scheduling.make_input(small, rng)
                inst = scheduling._instance(small, x)  # noqa: SLF001
                best = scheduling.schedule_cost(small, inst, scheduling.reference(small, x))  # type: ignore[arg-type]
                self.assertEqual(best, _by_permutation(small, inst))

    def test_scheduling_dp_matches_exhaustive_start_times(self) -> None:
        for spec, rng in specs(scheduling, range(3, 9), 6):
            tiny = dataclasses.replace(spec, jobs=3, windows=1)  # type: ignore[type-var]
            x = scheduling.make_input(tiny, rng)
            inst = scheduling._instance(tiny, x)  # noqa: SLF001
            horizon = 4 + sum(j.p for j in inst.jobs) + max([j.r for j in inst.jobs] + [b for _, b in inst.windows])
            horizon += 3 * inst.setup + inst.available
            costs = [scheduling.schedule_cost(tiny, inst, dict(zip([j.name for j in inst.jobs], starts)))
                     for starts in itertools.product(range(horizon), repeat=3)]
            best = min(c for c in costs if c is not None)
            self.assertEqual(scheduling.schedule_cost(tiny, inst, scheduling.reference(tiny, x)), best)  # type: ignore[arg-type]

    def test_graph_search_matches_relaxation(self) -> None:
        sampled = specs(graph_search, range(1, 10), 5) + specs(graph_search, range(12, 31, 6), 2)
        for spec, rng in sampled:
            for _ in range(2):
                x = graph_search.make_input(spec, rng)  # type: ignore[arg-type]
                self.assertEqual(graph_search.reference(spec, x), alt_grid_cost(spec, x["grid"]), x)  # type: ignore[arg-type, index]

    def test_step_simulation_matches_padded_grid(self) -> None:
        for spec, rng in specs(step_simulation, range(1, 31), 6):
            for _ in range(3):
                x = step_simulation.make_input(spec, rng)  # type: ignore[arg-type]
                self.assertEqual(step_simulation.reference(spec, x), alt_simulation(spec, x))  # type: ignore[arg-type]


def _by_permutation(spec: scheduling.SchedSpec, inst: scheduling.Instance) -> int | None:
    best = None
    for order in itertools.permutations(inst.jobs):
        starts: dict[str, int] = {}
        ends: dict[str, int] = {}
        prev, prev_end = None, 0
        for job in order:
            if not inst.preds[job.name] <= set(starts):
                break
            starts[job.name] = scheduling.place(inst, job, prev, prev_end, ends)
            ends[job.name] = prev_end = starts[job.name] + job.p
            prev = job
        cost = scheduling.schedule_cost(spec, inst, starts) if len(starts) == len(inst.jobs) else None
        if cost is not None and (best is None or cost < best):
            best = cost
    return best


class Queries(unittest.TestCase):
    def test_table_queries_match_sqlite(self) -> None:
        for spec, rng in specs(table_queries, range(1, 31), 8):
            for _ in range(4):
                x = table_queries.make_input(spec, rng)  # type: ignore[arg-type]
                expected = table_queries.reference(spec, x)  # type: ignore[arg-type]
                self.assertEqual(expected, _sqlite_answer(spec, x), spec)  # type: ignore[arg-type]


def _sql_pred(pred: object, params: list[object]) -> str:
    params.append(pred.value)  # type: ignore[attr-defined]
    if pred.op == "startswith":  # type: ignore[attr-defined]
        return f"substr({pred.col}, 1, {len(str(pred.value))}) = ?"  # type: ignore[attr-defined]
    return f"{pred.col} {pred.op} ?"  # type: ignore[attr-defined]


def _sql_base(spec: object) -> str:
    left = ", ".join(f"t.{c}" for c in (spec.text_col, *spec.int_cols))  # type: ignore[attr-defined]
    cols = left + ("".join(f", r.{c}" for c in spec.right_cols) if spec.join else "")  # type: ignore[attr-defined]
    if spec.derived:  # type: ignore[attr-defined]
        name, a, k, b = spec.derived  # type: ignore[attr-defined]
        cols += f", ({a} * {k} + {b}) AS {name}"
    join = f" JOIN r ON t.{spec.text_col} = r.{spec.text_col}" if spec.join else ""  # type: ignore[attr-defined]
    return f"(SELECT {cols} FROM t{join}) AS base"


def _sqlite_answer(spec: object, x: dict[str, list[list[object]]]) -> list[list[object]]:
    with closing(sqlite3.connect(":memory:")) as db:
        return _run_sql(db, spec, x)


def _run_sql(db: sqlite3.Connection, spec: object, x: dict[str, list[list[object]]]) -> list[list[object]]:
    left = (spec.text_col, *spec.int_cols)  # type: ignore[attr-defined]
    db.execute(f"CREATE TABLE t ({', '.join(left)})")
    db.executemany(f"INSERT INTO t VALUES ({', '.join('?' * len(left))})", x.get(spec.table, []))  # type: ignore[attr-defined]
    right = (spec.text_col, *spec.right_cols)  # type: ignore[attr-defined]
    db.execute(f"CREATE TABLE r ({', '.join(right)})")
    db.executemany("INSERT INTO r VALUES (?, ?, ?)", x.get(spec.right_table, []))  # type: ignore[attr-defined]
    params: list[object] = []
    where = " OR ".join("(" + " AND ".join(_sql_pred(p, params) for p in group) + ")"
                        for group in spec.where)  # type: ignore[attr-defined]
    funcs = {"count_all": "COUNT(*)", "count": "COUNT({c})", "sum": "SUM({c})", "min": "MIN({c})", "max": "MAX({c})"}
    if spec.group:  # type: ignore[attr-defined]
        select = ", ".join([spec.group] + [f"{funcs[a.func].format(c=a.col)} AS {a.out}" for a in spec.aggs])  # type: ignore[attr-defined]
        tail = f" GROUP BY {spec.group}"  # type: ignore[attr-defined]
        if spec.having:  # type: ignore[attr-defined]
            tail += " HAVING " + _sql_pred(spec.having, params)  # type: ignore[attr-defined]
    else:
        select = ("DISTINCT " if spec.distinct else "") + ", ".join(spec.select)  # type: ignore[attr-defined]
        tail = ""
    outputs = table_queries.output_columns(spec)  # type: ignore[arg-type]
    keys = list(spec.order) + [(c, False) for c in outputs if c not in {k for k, _ in spec.order}]  # type: ignore[attr-defined]
    order = ", ".join(f"{c} {'DESC' if d else 'ASC'}" for c, d in keys)
    limit = spec.limit if spec.limit is not None else -1  # type: ignore[attr-defined]
    sql = f"SELECT {select} FROM {_sql_base(spec)} WHERE {where}{tail} ORDER BY {order} LIMIT {limit} OFFSET {spec.offset}"  # type: ignore[attr-defined]
    return [list(row) for row in db.execute(sql, params).fetchall()]


class Induction(unittest.TestCase):
    def test_rules_are_identifiable_at_every_level(self) -> None:
        """Enumerate every rule the statement allows that fits the shown trace and examples: all must agree on hidden cases."""
        definition = support.world.family_def("rule_induction")
        for level in range(1, 25):
            for seed in range(8):
                task = support.world.generate("rule_induction", level, seed)
                spec = support.spec_of(task)
                trace = _shown_trace(spec)
                self.assertIn(f"after step {len(trace) - 1}: `{json.dumps(trace[-1])}`", task.statement)
                examples = support.world.engine.example_inputs(definition, spec, level, seed)
                pairs = [(x, definition.reference(spec, x)) for x in examples]
                fits = [rule for rule in _rules_through(trace) if _fits(rule, pairs)]
                hidden = [x for nonce in (3, 4) for x, _ in support.world.hidden_cases(task, nonce)]
                answers = {tuple(tuple(rule_induction.run_steps(r, list(x))) for x in hidden) for r in fits}  # type: ignore[arg-type]
                with self.subTest(level=level, seed=seed):
                    self.assertEqual(len(answers), 1, f"{len(fits)} rules fit the trace and examples")

    def test_steps_match_alternative_definitions(self) -> None:
        rng = random.Random(5)
        for _ in range(300):
            xs = [rng.randint(-20, 30) for _ in range(rng.randint(0, 10))]
            k = rng.randint(1, 4)
            rotated = deque(xs)
            rotated.rotate(-k)
            self.assertEqual(rule_induction.run_steps((("rotate", k, 0),), xs), list(rotated))
            self.assertEqual(rule_induction.run_steps((("scan", 0, 0),), xs), list(itertools.accumulate(xs)))
            self.assertEqual(rule_induction.run_steps((("dedupe", 0, 0),), xs), [v for v, _ in itertools.groupby(xs)])
            seen: list[int] = []
            for v in xs:
                seen += [] if v in seen else [v]
            self.assertEqual(rule_induction.run_steps((("unique", 0, 0),), xs), seen)


def _fits(steps: tuple[tuple[str, int, int], ...], pairs: list[tuple[object, object]]) -> bool:
    try:
        return all(rule_induction.run_steps(steps, list(x)) == y for x, y in pairs)  # type: ignore[call-overload]
    except (ZeroDivisionError, ValueError):
        return False


def _shown_trace(spec: object) -> list[list[int]]:
    """The lists the statement shows: the trace input and the list after each step."""
    lists = [list(spec.trace)]  # type: ignore[attr-defined]
    for step in spec.steps:  # type: ignore[attr-defined]
        lists.append(rule_induction.run_steps((step,), lists[-1]))
    return lists


def _rules_through(trace: list[list[int]]) -> list[tuple[tuple[str, int, int], ...]]:
    """Every sequence of distinct-kind steps from the stated vocabulary that reproduces the trace."""
    singles = [(kind, a, b) for kind, params in rule_induction.PARAMS.items() for a, b in params]
    per_step = [[s for s in singles if rule_induction.run_steps((s,), before) == after]
                for before, after in zip(trace, trace[1:])]
    return [rule for rule in itertools.product(*per_step) if len({k for k, _, _ in rule}) == len(rule)]


class Pricing(unittest.TestCase):
    def test_long_spec_invariants(self) -> None:
        for spec, rng in specs(long_spec, range(1, 13), 25):
            for _ in range(5):
                x = long_spec.make_input(spec, rng)  # type: ignore[arg-type]
                out = long_spec.reference(spec, x)  # type: ignore[arg-type]
                self.assertEqual(out["total"], out["subtotal"] - out["discount"] + out["tax"] + out["shipping"])  # type: ignore[index]
                self.assertTrue(0 <= out["discount"] <= out["subtotal"])  # type: ignore[index, operator]
                if "cap" in spec.rules:  # type: ignore[attr-defined]
                    self.assertLessEqual(out["discount"], long_spec.pct(spec, out["subtotal"], spec.cap_pct))  # type: ignore[arg-type, attr-defined, index]

    def test_long_spec_hand_computed_order(self) -> None:
        spec = long_spec.PriceSpec(
            level=1, categories=("books", "tools", "food", "toys", "tea"), rules=frozenset(RULES_ALL),
            half_up=False, stack_discounts=True, bulk=(3, 10), sales={"tools": 25}, bogo=("tea", 3),
            tier_pct={"basic": 0, "silver": 5, "gold": 10}, excluded="food", loyalty=(1, 4),
            coupons={"SAVE5": ("fixed", 500, 2000)}, cheapest_units=5, cap_pct=30,
            tax=(10, frozenset({"food"})), shipping=(499, 100000, "tools", 100, 200), max_lines=4)
        order = {"items": [{"sku": "a", "cat": "tools", "qty": 4, "price": 1000},
                           {"sku": "b", "cat": "tea", "qty": 3, "price": 300},
                           {"sku": "c", "cat": "food", "qty": 1, "price": 999}],
                 "tier": "gold", "years": 7, "coupon": "SAVE5", "day": "sun"}
        # tools: 4 * 1000 = 4000, max(10% bulk, 25% sale) = 1000 off -> 3000
        # tea: 2 paid * 300 = 600, bulk 10% -> 540. food: 999. subtotal 4539
        # base = 4539 - 999 = 3540: gold 354, loyalty 4% -> 141, coupon 500 -> 995, +cheapest 300 = 1295
        # cap 30% of 4539 = 1361 -> discount 1295. tax 10% of (3540 - 1295) = 224
        # shipping 499 + 4 * 100 + 200 = 1099. total 4539 - 1295 + 224 + 1099 = 4567
        expected = {"subtotal": 4539, "discount": 1295, "tax": 224, "shipping": 1099, "total": 4567}
        self.assertEqual(long_spec.reference(spec, order), expected)


RULES_ALL = long_spec.RULES


if __name__ == "__main__":
    unittest.main()
