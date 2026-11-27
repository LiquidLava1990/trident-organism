"""Independent implementations and first-principles checkers for the breadth families.

Written from the statements, sharing no code with core/world beyond reading spec
fields, so a reference bug shows up as a disagreement in test_world_breadth.
"""

from __future__ import annotations

import heapq
import itertools
import re
from collections import defaultdict
from fractions import Fraction

# ---------------------------------------------------------------- word maths

_TO_BASE = {"mm": Fraction(1, 1000), "cm": Fraction(1, 100), "m": 1, "km": 1000, "g": Fraction(1, 1000), "kg": 1,
            "t": 1000, "ml": Fraction(1, 1000), "cl": Fraction(1, 100), "l": 1}
_MINUTES = {"s": Fraction(1, 60), "min": 1, "h": 60}


def _story_amount(spec: object, x: dict, containers: Fraction) -> Fraction:
    size = x["size"]
    each = Fraction(size["value"]) * _TO_BASE[size["unit"]] if isinstance(size, dict) else Fraction(size)
    amount = containers * each
    for step in spec.steps:  # type: ignore[attr-defined]
        kind = step.effect if step.kind == "when" else step.kind
        if step.kind == "when" and not x[step.flag]:
            continue
        k = Fraction(x[step.key])
        amount = {"plus": amount + k, "minus": amount - k, "share": amount / k, "grow": amount * (1 + k / 100),
                  "shrink": amount * (1 - k / 100)}[kind]
    if "pool" in spec.mechanisms:  # type: ignore[attr-defined]
        amount += x["second_site"] * each
    if "rate" in spec.mechanisms:  # type: ignore[attr-defined]
        amount = amount / x["rate"]["value"] * _MINUTES[x["rate"]["per"]]
    return amount


def alt_word_maths(spec: object, x: dict) -> list[int]:
    """Forward story, or for the inverse question a search over whole container counts."""
    if "inverse" not in spec.mechanisms:  # type: ignore[attr-defined]
        value = _story_amount(spec, x, Fraction(x["containers"]))
        return [value.numerator, value.denominator]
    target = Fraction(x["target_num"], x["target_den"])
    count = next(n for n in range(0, 200) if _story_amount(spec, x, Fraction(n)) == target)
    return [count, 1]


# ---------------------------------------------------------------- probability (explicit sample-space tree)

def _faces(spec: object, x: dict) -> dict[int, Fraction]:
    """One die: the first roll, and the second roll when the first is rerolled."""
    sides, out = x["sides"], defaultdict(Fraction)
    for first in range(1, sides + 1):
        if "reroll" in spec.mechanisms and first <= x["reroll_max"]:  # type: ignore[attr-defined]
            for second in range(1, sides + 1):
                out[second] += Fraction(1, sides * sides)
        else:
            out[first] += Fraction(1, sides)
    return out


def _dice_outcomes(spec: object, x: dict) -> dict[tuple[int, int], Fraction]:
    faces, out = _faces(spec, x), defaultdict(Fraction)
    for roll in itertools.product(faces, repeat=x["dice"]):
        chance = Fraction(1)
        for face in roll:
            chance *= faces[face]
        score = sum(sorted(roll)[1:]) if spec.drop_lowest else sum(roll)  # type: ignore[attr-defined]
        if "bonus" in spec.mechanisms and min(roll) == max(roll):  # type: ignore[attr-defined]
            score += x["bonus"]
        out[(roll[0], score)] += chance
    return out


def _ordered_draws(counts: list[int], points: list[int], left: int, put_back: bool) -> dict[int, Fraction]:
    if left == 0:
        return {0: Fraction(1)}
    out, size = defaultdict(Fraction), sum(counts)
    for i, count in enumerate(counts):
        if count == 0:
            continue
        rest = counts if put_back else counts[:i] + [count - 1] + counts[i + 1:]
        for gained, chance in _ordered_draws(rest, points, left - 1, put_back).items():
            out[gained + points[i]] += Fraction(count, size) * chance
    return out


def _flips(x: dict) -> dict[int, Fraction]:
    heads = Fraction(*x["heads"])
    out, alive = defaultdict(Fraction), Fraction(1)
    for flip in range(x["max_flips"]):
        out[flip * x["head_points"]] += alive * (1 - heads)
        alive *= heads
    out[x["max_flips"] * x["head_points"]] += alive
    return out


def _then(states: dict[tuple[int, int], Fraction], gains: dict[int, Fraction]) -> dict[tuple[int, int], Fraction]:
    out = defaultdict(Fraction)
    for (first, score), chance in states.items():
        for gained, more in gains.items():
            out[(first, score + gained)] += chance * more
    return out


def alt_probability(spec: object, x: dict) -> dict:
    mechanisms = spec.mechanisms  # type: ignore[attr-defined]
    roll = _dice_outcomes(spec, x)
    states = roll
    if "retry" in mechanisms:
        states = defaultdict(Fraction)
        for (first, score), chance in roll.items():
            for (_, again), more in (roll.items() if score < x["retry_below"] else [((first, score), Fraction(1))]):
                states[(first, again)] += chance * more
    if "urn" in mechanisms:
        counts, points = [x["urn"][c] for c in spec.colours], [x["points"][c] for c in spec.colours]  # type: ignore[attr-defined]
        states = _then(states, _ordered_draws(counts, points, x["draws"], spec.replace_draws))  # type: ignore[attr-defined]
    if "streak" in mechanisms:
        states = _then(states, _flips(x))
    given = x["given"] if "condition" in mechanisms else 1
    limit = x.get("limit", 10 ** 9) if "bust" in mechanisms else 10 ** 9
    final = defaultdict(Fraction)
    for (first, score), chance in states.items():
        if first >= given:
            bust = score >= limit if spec.bust_at else score > limit  # type: ignore[attr-defined]
            final[(0 if bust else score) + spec.base] += chance  # type: ignore[attr-defined]
    whole = sum(final.values())
    test = {"at_least": lambda s: s >= x["target"], "more_than": lambda s: s > x["target"],
            "exactly": lambda s: s == x["target"], "at_most": lambda s: s <= x["target"]}[spec.event]  # type: ignore[attr-defined]
    p = sum(c for s, c in final.items() if test(s)) / whole
    e = sum(s * c for s, c in final.items()) / whole
    return {"probability": [p.numerator, p.denominator], "expected": [e.numerator, e.denominator]}


# ---------------------------------------------------------------- estimation (direction probing at the corners)

_SI = {"mm": Fraction(1, 1000), "cm": Fraction(1, 100), "m": 1, "km": 1000, "in": Fraction(254, 10000),
       "ft": Fraction(3048, 10000), "mi": Fraction(1609344, 1000), "g": Fraction(1, 1000), "kg": 1, "t": 1000,
       "lb": Fraction(45359237, 10 ** 8), "oz": Fraction(45359237, 16 * 10 ** 8), "s": 1, "min": 60, "h": 3600,
       "day": 86400, "ml": Fraction(1, 1000), "l": 1, "m3": 1000, "gal": Fraction(3785411784, 10 ** 9),
       "qt": Fraction(3785411784, 4 * 10 ** 9)}


def _bounds(reading: dict) -> tuple[Fraction, Fraction]:
    if "low" in reading:
        return Fraction(reading["low"]), Fraction(reading["high"])
    v = Fraction(reading["value"])
    d = reading["plus_minus"] if "plus_minus" in reading else v * Fraction(reading["percent"], 100)
    return v - d, v + d


def _celsius(t: Fraction, scale: str) -> Fraction:
    return {"C": t, "K": t - Fraction(27315, 100), "F": (t - 32) * Fraction(5, 9)}[scale]


def _quantity(spec: object, x: dict, pick: dict[str, Fraction]) -> Fraction:
    """The formula at one point; `pick` holds each reading's value in its own unit."""
    def si(name: str, dim: str) -> Fraction:
        return pick[name] * _SI[x[name]["unit"]] / _SI[spec.targets[dim]]  # type: ignore[attr-defined]

    m, out = spec.mechanisms, Fraction(1)  # type: ignore[attr-defined]
    for f in spec.factors:  # type: ignore[attr-defined]
        out *= si(f.name, f.dimension) ** f.power
    if "difference" in m:
        dim, big, small = spec.difference  # type: ignore[attr-defined]
        out *= si(big, dim) - si(small, dim)
    if "temperature" in m:
        hot, cold = spec.temps  # type: ignore[attr-defined]
        delta = _celsius(pick[hot], x[hot]["unit"]) - _celsius(pick[cold], x[cold]["unit"])
        out *= delta * Fraction(9, 5) if spec.temp_scale == "F" else delta  # type: ignore[attr-defined]
    if "sum" in m:
        dim, names = spec.summands  # type: ignore[attr-defined]
        out *= sum(si(n, dim) for n in names)
    return out


def alt_estimation_range(spec: object, x: dict) -> tuple[Fraction, Fraction]:
    """For each reading, probe which end lowers the quantity, then evaluate at the two extreme corners."""
    ends = {name: _bounds(reading) for name, reading in x.items()}
    middle = {name: (lo + hi) / 2 for name, (lo, hi) in ends.items()}
    low_pick, high_pick = {}, {}
    for name, (lo, hi) in ends.items():
        down = _quantity(spec, x, {**middle, name: lo}) <= _quantity(spec, x, {**middle, name: hi})
        low_pick[name], high_pick[name] = (lo, hi) if down else (hi, lo)
    return _quantity(spec, x, low_pick), _quantity(spec, x, high_pick)


def alt_estimation_confirms(spec: object, x: dict, answer: dict) -> bool:
    lo, hi = alt_estimation_range(spec, x)
    tol = max(abs(lo), abs(hi), 1) / 10 ** 9
    return abs(Fraction(answer["low"]) - lo) <= tol and abs(Fraction(answer["high"]) - hi) <= tol


# ---------------------------------------------------------------- data analysis (from the statement)

def _fr(value: Fraction) -> list[int]:
    return [value.numerator, value.denominator]


def _alt_kept(spec: object, x: dict) -> list[dict]:
    tests = {"month_from": lambda r, v: r["month"] >= v, "month_to": lambda r, v: r["month"] <= v,
             "min_units": lambda r, v: r["units"] >= v, "not_product": lambda r, v: r["product"] != v,
             "not_store": lambda r, v: r["store"] != v, "max_price": lambda r, v: r["price"] <= v}
    return [r for r in x["rows"] if all(tests[f.kind](r, f.value) for f in spec.filters)]  # type: ignore[attr-defined]


def _alt_ranks(totals: dict[str, int], dense: bool) -> dict[str, int]:
    order = sorted(totals, key=lambda k: -totals[k])
    ranks, previous, rank = {}, None, 0
    for position, key in enumerate(order, start=1):
        if totals[key] != previous:
            rank = rank + 1 if dense else position
        ranks[key], previous = rank, totals[key]
    return ranks


def _alt_series(spec: object, rows: list[dict], value: object) -> list[int]:
    months = sorted({r["month"] for r in rows})
    span = range(months[0], months[-1] + 1) if spec.missing_zero else months  # type: ignore[attr-defined]
    return [sum(value(r) for r in rows if r["month"] == m) for m in span]  # type: ignore[operator]


def alt_data_analysis(spec: object, x: dict) -> dict:
    import statistics
    rows, g, m = _alt_kept(spec, x), spec.group, spec.mechanisms  # type: ignore[attr-defined]
    extra = spec.extra  # type: ignore[attr-defined]
    value = (lambda r: r["units"] * r["price"] + extra) if spec.revenue else (lambda r: r["units"] * extra)  # type: ignore[attr-defined]
    groups = sorted({r[g] for r in rows})
    totals = {k: sum(value(r) for r in rows if r[g] == k) for k in groups}
    out: dict = {"totals": totals}
    if "by_city" in m:
        city = {s["store"]: s["city"] for s in x["stores"]}
        names = [city.get(r["store"], "unknown" if spec.left_join else None) for r in rows]  # type: ignore[attr-defined]
        out["by_city"] = {c: sum(value(r) for r, n in zip(rows, names) if n == c) for c in set(names) if c}
    if "rank" in m:
        out["rank"] = _alt_ranks(totals, spec.dense_rank)  # type: ignore[attr-defined]
    if "change" in m:
        out["change"] = {}
        for k in groups:
            mine = [r for r in rows if r[g] == k]
            first, last = min(r["month"] for r in mine), max(r["month"] for r in mine)
            a = sum(value(r) for r in mine if r["month"] == first)
            b = sum(value(r) for r in mine if r["month"] == last)
            out["change"][k] = None if first == last else _fr(Fraction(100 * (b - a), b if spec.change_on_last else a))  # type: ignore[attr-defined]
    if "moving" in m:
        series, k = (_alt_series(spec, rows, value) if rows else []), spec.window  # type: ignore[attr-defined]
        out["moving"] = [_fr(Fraction(sum(series[i - k:i]), k)) for i in range(k, len(series) + 1)]
    if "outliers" in m:
        pick = statistics.median if spec.median_mean else statistics.median_low  # type: ignore[attr-defined]
        middle = {k: Fraction(pick([r["units"] for r in rows if r[g] == k])) for k in groups}
        out["outliers"] = sorted(r["id"] for r in rows if r["units"] > spec.outlier_factor * middle[r[g]])  # type: ignore[attr-defined]
    if "weighted" in m:
        out["weighted"] = {k: _fr(Fraction(sum(r["units"] * r["price"] for r in rows if r[g] == k),
                                           sum(r["units"] for r in rows if r[g] == k))) for k in groups}
    if "coverage" in m:
        ranked, whole = sorted(totals.values(), reverse=True), sum(totals.values())
        out["coverage"] = next((n for n in range(1, len(ranked) + 1)
                                if sum(ranked[:n]) * 100 >= spec.coverage_pct * whole), 0)  # type: ignore[attr-defined]
    return out


# ---------------------------------------------------------------- diagnosis (forward simulation and subset search)

def _diag_state(spec: object, x: dict, broken: set[str]) -> dict[str, bool]:
    kind_of = {word: kind for kind, word in spec.kinds.items()}  # type: ignore[attr-defined]
    state: dict[str, bool] = {}
    for p in x["parts"]:
        kind, ins = kind_of[p["kind"]], [state[i] for i in p["inputs"]]
        bad = p["name"] in broken
        if kind == "sensor":
            state[p["name"]] = (spec.sensor_stuck or not ins[0]) if bad else ins[0]  # type: ignore[attr-defined]
            continue
        rule = {"all": lambda: all(ins), "any": lambda: any(ins), "trip": lambda: not ins[0],
                "vote": lambda: (sum(ins) * 2 > len(ins)) if spec.vote_strict else sum(ins) >= p["need"]}  # type: ignore[attr-defined]
        state[p["name"]] = not bad and rule[kind]()
    return state


def _diag_fits(spec: object, x: dict, faults: set[str]) -> bool:
    rounds = [("seen", faults)]
    if "seen_after" in x:
        rounds.append(("seen_after", faults - {x["replaced"]}))
    ok = spec.words[0]  # type: ignore[attr-defined]
    for key, broken in rounds:
        state = _diag_state(spec, x, broken)
        if any(state[n] != (word == ok) for n, word in x[key].items()):
            return False
    return True


def alt_diagnosis_confirms(spec: object, x: dict, answer: list[str]) -> bool:
    """The answer explains every observation; no cheaper set does (exhaustive when small, else up to two parts)."""
    cost = {p["name"]: p.get("cost", 1) for p in x["parts"]}
    free = [n for n in cost if n not in set(x.get("certified", []))]
    if not set(answer) <= set(free) or not _diag_fits(spec, x, set(answer)):
        return False
    budget = sum(cost[n] for n in answer)
    sizes = range(len(free) + 1) if len(free) <= 12 else range(3)
    return not any(sum(cost[n] for n in combo) < budget and _diag_fits(spec, x, set(combo))
                   for size in sizes for combo in itertools.combinations(free, size))


# ---------------------------------------------------------------- planning

def _plan_sets(spec: object, mask: int) -> frozenset[str]:
    return frozenset(f for i, f in enumerate(spec.facts) if mask >> i & 1)  # type: ignore[attr-defined]


def _plan_move(spec: object, x: dict, state: tuple, action: object) -> tuple | None:
    """One action on (facts, energy, milestones seen, actions used) with sets of names, or None if not allowed."""
    m, (facts, energy, seen, used) = spec.mechanisms, state  # type: ignore[attr-defined]
    if not _plan_sets(spec, action.pre) <= facts or ("negative" in m and _plan_sets(spec, action.neg) & facts):  # type: ignore[attr-defined]
        return None
    if "unlock" in m and action.key >= 0 and spec.actions[action.key].name not in used:  # type: ignore[attr-defined]
        return None
    if "energy" in m and energy < action.energy:  # type: ignore[attr-defined]
        return None
    after = (facts | _plan_sets(spec, action.add)) - _plan_sets(spec, action.remove)  # type: ignore[attr-defined]
    when, plus, minus = action.cond  # type: ignore[attr-defined]
    if "conditional" in m and when and _plan_sets(spec, when) <= facts:
        after = (after | _plan_sets(spec, plus)) - _plan_sets(spec, minus)
    if "forbidden" in m and any(_plan_sets(spec, pair) <= after for pair in spec.forbidden):  # type: ignore[attr-defined]
        return None
    energy = min(spec.energy_cap, energy - action.energy) if "energy" in m else 0  # type: ignore[attr-defined]
    marks = set(x.get("milestones", [])) if "milestones" in m else set()
    return after, energy, seen | (after & marks), used | {action.name}  # type: ignore[attr-defined]


def _plan_start(spec: object, x: dict) -> tuple:
    marks = set(x.get("milestones", [])) if "milestones" in spec.mechanisms else set()  # type: ignore[attr-defined]
    start = frozenset(x["start"])
    return start, x.get("energy", 0) if "energy" in spec.mechanisms else 0, start & marks, frozenset()  # type: ignore[attr-defined]


def _plan_done(spec: object, x: dict, state: tuple) -> bool:
    facts, _, seen, _ = state
    off = set(x.get("goal_false", [])) if "negative" in spec.mechanisms else set()  # type: ignore[attr-defined]
    marks = set(x.get("milestones", [])) if "milestones" in spec.mechanisms else set()  # type: ignore[attr-defined]
    return set(x["goal"]) <= facts and not off & facts and seen == marks


def _plan_price(spec: object, action: object) -> int:
    return action.cost if "cost" in spec.mechanisms else 1  # type: ignore[attr-defined]


def alt_planning_optimum(spec: object, x: dict) -> int | None:
    """Dijkstra over states built from sets of fact names: the cheapest plan's size, or None."""
    start = _plan_start(spec, x)
    best, frontier, tick = {start: 0}, [(0, 0, start)], 0
    while frontier:
        cost, _, state = heapq.heappop(frontier)
        if _plan_done(spec, x, state):
            return cost
        for action in spec.actions:  # type: ignore[attr-defined]
            nxt = _plan_move(spec, x, state, action)
            if nxt is not None and cost + _plan_price(spec, action) < best.get(nxt, 1 << 30):
                tick += 1
                best[nxt] = cost + _plan_price(spec, action)
                heapq.heappush(frontier, (best[nxt], tick, nxt))
    return None


def alt_plan_size(spec: object, x: dict, plan: list[str]) -> int | None:
    """Size of the plan if every step is allowed and it ends at the goal, else None."""
    named = {a.name: a for a in spec.actions}  # type: ignore[attr-defined]
    state: tuple | None = _plan_start(spec, x)
    for name in plan:
        if name not in named or state is None:
            return None
        state = _plan_move(spec, x, state, named[name])
    ok = state is not None and _plan_done(spec, x, state)
    return sum(_plan_price(spec, named[n]) for n in plan) if ok else None


def alt_planning_confirms(spec: object, x: dict, answer: list[str]) -> bool:
    """The answer is a valid plan whose size is the optimum, and the bound is the optimum plus the level's slack."""
    best = alt_planning_optimum(spec, x)
    slack = max(0, 2 - (spec.level - 1) // 3)  # type: ignore[attr-defined]
    return best is not None and alt_plan_size(spec, x, answer) == best and x["bound"] == best + slack


def alt_plans(spec: object, x: dict, low: int, high: int, limit: int) -> list[list[str]]:
    """Up to `limit` valid plans whose size lies in [low, high], by depth-first search with a visit cap."""
    found: list[list[str]] = []
    stack: list[tuple[tuple, list[str], int]] = [(_plan_start(spec, x), [], 0)]
    visits = 0
    while stack and len(found) < limit and visits < 50000:
        state, plan, cost = stack.pop()
        visits += 1
        if low <= cost and _plan_done(spec, x, state) and plan:
            found.append(plan)
        for action in spec.actions:  # type: ignore[attr-defined]
            nxt = _plan_move(spec, x, state, action)
            if nxt is not None and cost + _plan_price(spec, action) <= high:
                stack.append((nxt, [*plan, action.name], cost + _plan_price(spec, action)))  # type: ignore[attr-defined]
    return found


# ---------------------------------------------------------------- operate program

def _listing_from_statement(spec: object) -> list[list[str]]:
    """The program as printed in the statement, one token list per line, operands in printed order."""
    from core.world import operate_program
    text = operate_program.describe(spec)  # type: ignore[arg-type]
    block = text.split("Program:\n```\n", 1)[1].split("\n```", 1)[0]
    return [line.split(": ", 1)[1].split() for line in block.splitlines()]


def _alt_arith(spec: object, regs: dict[str, int], op: str, args: list[str]) -> tuple[str, int]:
    """(target, new value) for set, mov, add, sub and mul, honouring the printed operand order."""
    target, source = (args[1], args[0]) if spec.target_last else (args[0], args[1])  # type: ignore[attr-defined]
    if op == "set":
        return target, int(source)
    value = {"mov": regs[source], "add": regs[target] + regs[source], "sub": regs[target] - regs[source],
             "mul": regs[target] * regs[source]}[op]
    return target, value


def alt_operate_program(spec: object, x: dict) -> dict:
    """A second interpreter over the printed listing."""
    program, m = _listing_from_statement(spec), spec.mechanisms  # type: ignore[attr-defined]
    regs = {r: x.get(r, 0) for r in spec.registers}  # type: ignore[attr-defined]
    stack, returns, output, pc = [], [], [], 0
    norm = (lambda v: v % spec.base) if "mod" in m else (lambda v: v)  # type: ignore[attr-defined]
    while pc < len(program):
        op, *args = program[pc]
        pc += 1
        if op in ("set", "mov", "add", "sub", "mul"):
            target, value = _alt_arith(spec, regs, op, args)
            regs[target] = norm(value)
        elif op == "push":
            stack.append(regs[args[0]])
        elif op == "pop" and (stack or not spec.pop_keeps):  # type: ignore[attr-defined]
            regs[args[0]] = norm(stack.pop() if stack else 0)
        elif op == "loop":
            regs[args[0]] = norm(regs[args[0]] - 1)
            pc = int(args[1]) if regs[args[0]] else pc
        elif op == "jz" and regs[args[0]] == 0:
            pc += int(args[1])
        elif op == "call":
            returns.append(pc)
            pc = int(args[0])
        elif op == "ret":
            pc = returns.pop()
        elif op == "halt":
            pc = len(program)
        elif op == "out":
            output.append(regs[args[0]])
    return {"registers": regs, **({"output": output} if "out" in m else {})}


# ---------------------------------------------------------------- logic grid

def _grid_clue_true(spec: object, clue: list, place: dict[str, int]) -> bool:
    """One clue against positions numbered 1 to 4 from position 1's end; `left` means toward position 1 when
    position 1 is the leftmost."""
    kind = dict((code, kind) for kind, code in spec.codes)[clue[0]]  # type: ignore[attr-defined]
    args = clue[1:]
    p = [place.get(a) for a in args]
    toward = 1 if spec.one_at_left else -1  # type: ignore[attr-defined]
    tests = {
        "at": lambda: p[0] == args[1], "same": lambda: p[0] == p[1], "not": lambda: p[0] != p[1],
        "next": lambda: abs(p[0] - p[1]) == 1, "left": lambda: p[0] + toward == p[1],
        "before": lambda: (p[1] - p[0]) * toward > 0, "gap": lambda: abs(p[0] - p[1]) == 2,
        "either": lambda: p[0] == p[1] or p[0] == p[2], "xor": lambda: (p[0] == p[1]) != (p[2] == p[3]),
    }
    return tests[kind]()


def _grid_count(spec: object, clues: list[list], place: dict[str, int], attr: int, limit: int) -> int:
    """Grids consistent with the clues, extending `place` one attribute at a time (at most `limit`)."""
    if attr == len(spec.attributes):  # type: ignore[attr-defined]
        return 1
    total = 0
    for order in itertools.permutations(spec.attributes[attr][1]):  # type: ignore[attr-defined]
        trial = {**place, **{v: i + 1 for i, v in enumerate(order)}}
        ready = [c for c in clues if all(a in trial or isinstance(a, int) for a in c[1:])]
        if all(_grid_clue_true(spec, c, trial) for c in ready):
            total += _grid_count(spec, clues, trial, attr + 1, limit - total)
        if total >= limit:
            break
    return total


def alt_logic_grid_confirms(spec: object, x: dict, answer: dict) -> bool:
    """The answer satisfies every clue and an attribute-by-attribute search finds no second grid."""
    place = {v: i + 1 for vals in answer.values() for i, v in enumerate(vals)}
    clues = x["clues"]
    return all(_grid_clue_true(spec, c, place) for c in clues) and _grid_count(spec, clues, {}, 0, 2) == 1


# ---------------------------------------------------------------- negotiation and allocation

def _alloc_worth(spec: object, x: dict, agent: str, items: list[str]) -> int:
    worth = sum(x["values"][agent][g] for g in items)
    for who, a, b, extra in x.get("bonus", []) if "bonus" in spec.mechanisms else []:  # type: ignore[attr-defined]
        worth += extra if who == agent and a in items and b in items else 0
    return worth


def _alloc_envy_free(spec: object, x: dict, held: dict[str, list[str]]) -> bool:
    for i, j in itertools.permutations(held, 2):
        if not held[j]:
            continue
        drop = (max if spec.envy_any else min)(x["values"][i][g] for g in held[j])  # type: ignore[attr-defined]
        if _alloc_worth(spec, x, i, held[i]) + drop < _alloc_worth(spec, x, i, held[j]):
            return False
    return True


def alt_alloc_obeys(spec: object, x: dict, alloc: dict) -> bool:
    """Every stated rule, checked from the statement's wording; the bound is not part of it."""
    m, agents = spec.mechanisms, spec.agents  # type: ignore[attr-defined]
    held = {a: [g for g, who in alloc.items() if who == a] for a in agents}
    worth = {a: _alloc_worth(spec, x, a, held[a]) for a in agents}
    brought = {a: [g for g, who in x.get("owner", {}).items() if who == a] for a in agents}
    rules = [
        "cap" not in m or all(sum(g in x["heavy"] for g in held[a]) <= x["cap"] for a in agents),
        "floor" not in m or min(worth.values()) >= x["floor"],
        "apart" not in m or all(alloc[a] != alloc[b] for a, b in x["apart"]),
        "budget" not in m or all(sum(x["price"][g] for g in held[a]) <= x["budget"][a] for a in agents),
        "endowment" not in m or all(worth[a] >= _alloc_worth(spec, x, a, brought[a]) for a in agents),
        "envy" not in m or _alloc_envy_free(spec, x, held),
    ]
    return sorted(alloc) == sorted(x["values"][agents[0]]) and set(alloc.values()) <= set(agents) and all(rules)


def alt_alloc_welfare(spec: object, x: dict, alloc: dict) -> int:
    return sum(_alloc_worth(spec, x, a, [g for g, who in alloc.items() if who == a]) for a in spec.agents)  # type: ignore[attr-defined]


def alt_allocations(spec: object, x: dict) -> list[dict] | None:
    """Every allocation obeying the rules, by brute force; None when there are too many to list."""
    items = sorted(x["values"][spec.agents[0]])  # type: ignore[attr-defined]
    if len(items) > 7:
        return None
    every = (dict(zip(items, owners, strict=True)) for owners in itertools.product(spec.agents, repeat=len(items)))  # type: ignore[attr-defined]
    return [alloc for alloc in every if alt_alloc_obeys(spec, x, alloc)]


def alt_alloc_confirms(spec: object, x: dict, answer: dict) -> bool:
    """The answer obeys every rule and reaches the bound; with few items, the bound is also the brute-force best
    less the level's slack."""
    if not alt_alloc_obeys(spec, x, answer) or alt_alloc_welfare(spec, x, answer) < x["bound"]:
        return False
    valid = alt_allocations(spec, x)
    slack = max(0, 3 - (spec.level - 1) // 3)  # type: ignore[attr-defined]
    return valid is None or max(alt_alloc_welfare(spec, x, a) for a in valid) - slack == x["bound"]


# ---------------------------------------------------------------- spec from examples and text

_TARIFF_RANGES = {"rate": (1, 9), "fee": (1, 20), "threshold": (4, 12), "bulk_rate": (1, 8), "step": (2, 10),
                  "surcharge": (5, 30), "minimum": (5, 40), "discount": (5, 30), "mult": (1, 4)}


def _tariff(spec: object, p: dict, order: dict) -> int:
    """The price, step by step as the statement lists them."""
    m, qty = spec.mechanisms, order["qty"]  # type: ignore[attr-defined]
    units = [p["rate"] if "bulk" not in m or n < p["threshold"] else p["bulk_rate"] for n in range(qty)]
    total = sum(units) * (p["mult_" + order["kind"]] if "kind" in m else 1) + p["fee"]
    total += p["surcharge"] if "express" in m and order["express"] else 0
    total -= p["discount"] if "coupon" in m and order["code"] == spec.coupon else 0  # type: ignore[attr-defined]
    total = min(total, p["cap"]) if "cap" in m else total
    total = max(total, p["minimum"]) if "minimum" in m else total
    if "round" in m:
        down = total - total % p["step"]
        total = down if not spec.round_up or down == total else down + p["step"]  # type: ignore[attr-defined]
    return total


def _tariff_choices(name: str) -> list[int]:
    """The range of a parameter the statement does not give (`cap` always is given)."""
    low, high = _TARIFF_RANGES["mult" if name.startswith("mult_") else name]
    return list(range(low, high + 1))


def alt_tariff_confirms(spec: object, x: dict, answer: list[int]) -> bool:
    """Every parameter setting in range that reproduces the examples gives exactly `answer` for the queries."""
    m = spec.mechanisms  # type: ignore[attr-defined]
    owners = {"threshold": "bulk", "bulk_rate": "bulk", "step": "round", "surcharge": "express", "cap": "cap",
              "minimum": "minimum", "discount": "coupon"}
    names = ["rate", "fee", *(n for n, owner in owners.items() if owner in m)]
    names += [f"mult_{k}" for k in spec.kinds] if "kind" in m else []  # type: ignore[attr-defined]
    given = {**dict(spec.stated), **x["known"]}  # type: ignore[attr-defined]
    free = [n for n in names if n not in given]
    seen = set()
    for values in itertools.product(*(_tariff_choices(n) for n in free)):
        p = {**given, **dict(zip(free, values, strict=True))}
        if all(_tariff(spec, p, e["order"]) == e["price"] for e in x["examples"]):
            seen.add(tuple(_tariff(spec, p, q) for q in x["queries"]))
    return seen == {tuple(answer)}


# ---------------------------------------------------------------- long reading

def _read_log(spec: object) -> list[str]:
    from core.world import long_reading
    text = long_reading.describe(spec)  # type: ignore[arg-type]
    return text.split("```\n", 1)[1].split("\n```", 1)[0].splitlines()


def _log_entry(state: dict, names: dict, undo: list, line: str) -> None:
    """Apply one log line to `state`, a map from (person, field) to value; `undo` keeps plain changes."""
    words = line.rstrip(".").split()
    if " starts with " in line:
        for part in line.split(" starts with ", 1)[1].rstrip(".").split(", "):
            field, value = part.split()
            state[(words[0], field)] = value
    elif " goes by " in line:
        names[words[3]] = words[0]
    elif " changed " in line and not line.startswith("The last"):
        who = names.get(words[0], words[0])
        undo.append((who, words[2], state[(who, words[2])]))
        state[(who, words[2])] = words[4]
    elif " set " in line:
        state[(names.get(words[0], words[0]), words[2])] = words[4]
    elif line.startswith("The last"):
        who, field = names.get(words[5].removesuffix("'s"), words[5].removesuffix("'s")), words[6]
        match = [u for u in undo if u[:2] == (who, field)]
        if match:
            undo.remove(match[-1])
            state[(who, field)] = match[-1][2]
    elif line.startswith("Everyone whose"):
        for (who, field), value in list(state.items()):
            if field == words[2] and value == words[4]:
                state[(who, words[7])] = words[8]
    elif " swapped " in line:
        a, b, field = names.get(words[0], words[0]), names.get(words[2], words[2]), words[4]
        state[(a, field)], state[(b, field)] = state[(b, field)], state[(a, field)]


def alt_long_reading(spec: object, x: dict) -> list[str]:
    """Replay the log exactly as printed in the statement, by its wording alone."""
    state: dict = {}
    names: dict = {}
    undo: list = []
    day, later = 0, []
    stop = x.get("day", 10 ** 6)
    for line in _read_log(spec) + ["Day 999:"]:
        if line.startswith("Day "):
            for entry in [e for d, e in later if d == day]:
                _log_entry(state, names, undo, entry)
            day = int(line.split()[1].rstrip(":"))
            if day > stop:
                break
        elif " will change " in line:
            words = line.rstrip(".").split()
            later.append((int(words[-1]), f"{words[0]} set {words[3]} to {words[5]}."))
        else:
            _log_entry(state, names, undo, line)
    return [state[(p, f)] for p, f in x["ask"]]


# ---------------------------------------------------------------- constrained writing

def _writing_size(spec: object, chunk: str) -> int:
    """Words in `chunk`, numerals included when the statement says they count."""
    numerals_count = "numbers" in spec.mechanisms and spec.numerals_are_words  # type: ignore[attr-defined]
    return sum(1 for t in re.findall(r"[A-Za-z]+|[0-9]+", chunk) if t.isalpha() or numerals_count)


def alt_writing_ok(spec: object, x: dict, text: object) -> bool:
    """Every active rule of the statement, tested on the text with its own tokeniser."""
    if not isinstance(text, str):
        return False
    m = spec.mechanisms  # type: ignore[attr-defined]
    tokens = re.findall(r"[A-Za-z]+|[0-9]+", text)
    letter_words = [t.lower() for t in tokens if t.isalpha()]
    parts = [p for p in re.split(r"[.!?]", text) if _writing_size(spec, p)]
    firsts = [next(t for t in re.findall(r"[A-Za-z]+|[0-9]+", p) if t.isalpha()) if re.search("[A-Za-z]", p) else "?"
              for p in parts]
    order = [letter_words.index(w) if w in letter_words else -1 for w in x["required"]]
    checks = [
        x["min_words"] <= _writing_size(spec, text) <= x["max_words"] and set(x["required"]) <= set(letter_words),
        bool(letter_words) and (letter_words[0], letter_words[-1]) == (spec.opening, spec.closing),  # type: ignore[attr-defined]
        "banned" not in m or not any(c in w for w in letter_words for c in x["banned"]),
        "sentences" not in m or len(parts) == x["sentences"],
        "acrostic" not in m or "".join(f[0].lower() for f in firsts) == x["acrostic"],
        "order" not in m or order == sorted(order),
        "longest" not in m or max(_writing_size(spec, p) for p in parts) <= x["max_sentence_words"],
        "numbers" not in m or sum(int(t) for t in tokens if t.isdigit()) == x["digit_total"],
        "repeat" not in m or max(letter_words.count(w) for w in letter_words) <= x["max_repeat"],
    ]
    return all(checks)
