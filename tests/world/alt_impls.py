"""Independent re-implementations of World references, written from the statements.

They share no code with core/world beyond reading the spec objects, so a bug
in a reference shows up as a disagreement in test_world_crosscheck.
"""

from __future__ import annotations

import math
import re
import string
from collections import deque
from fractions import Fraction
from itertools import zip_longest

LOW, UP = string.ascii_lowercase, string.ascii_uppercase
VOWELS = "aeiouAEIOU"
CONTROL = ("when", "loop")
DOOR_LETTERS = "ABCD"
UNARY = ("neg", "inc", "dec", "sq", "dup", "drop", "abs", "dbl", "sign", "not")


# ---------------------------------------------------------------- text transforms

def _caesar(s: str, k: int) -> str:
    return s.translate(str.maketrans(LOW + UP, LOW[k:] + LOW[:k] + UP[k:] + UP[:k]))


def _rotate(s: str, k: int) -> str:
    if not s:
        return s
    d = deque(s)
    d.rotate(-(k % len(s)))
    return "".join(d)


def _interleave(s: str) -> str:
    half = (len(s) + 1) // 2
    return "".join(a + b for a, b in zip_longest(s[:half], s[half:], fillvalue=""))


def _run_length(s: str, k: int) -> str:
    def repl(m: re.Match[str]) -> str:
        run = m.group(0)
        return run[0] + str(len(run)) if len(run) >= k else run

    return re.sub(r"(.)\1*", repl, s, flags=re.S)


def _nth_upper(s: str, n: int) -> str:
    chars = list(s)
    chars[::n] = [c.upper() for c in chars[::n]]
    return "".join(chars)


def _sort_words(s: str, mode: int) -> str:
    words = sorted(s.split(" "))
    words.sort(key=len, reverse=bool(mode))
    return " ".join(words)


ALT_OPS = {
    "reverse": lambda s, a: "".join(reversed(s)),
    "caesar": lambda s, a: _caesar(s, int(a[0])),
    "swapcase": lambda s, a: s.swapcase(),
    "rotate": lambda s, a: _rotate(s, int(a[0])),
    "drop_vowels": lambda s, a: re.sub("[aeiouAEIOU]", "", s),
    "drop_digits": lambda s, a: re.sub("[0-9]", "", s),
    "dedupe": lambda s, a: re.sub(r"(.)\1+", r"\1", s, flags=re.S),
    "sort_words": lambda s, a: _sort_words(s, int(a[0])),
    "reverse_words": lambda s, a: " ".join(s.split(" ")[::-1]),
    "reverse_each": lambda s, a: " ".join("".join(reversed(w)) for w in s.split(" ")),
    "capitalize": lambda s, a: " ".join(w.capitalize() for w in s.split(" ")),
    "replace": lambda s, a: re.sub(re.escape(str(a[0])), str(a[1]), s),
    "nth_upper": lambda s, a: _nth_upper(s, int(a[0])),
    "digit_shift": lambda s, a: s.translate(str.maketrans("0123456789", "".join(
        str((d + int(a[0])) % 10) for d in range(10)))),
    "interleave": lambda s, a: _interleave(s),
    "run_length": lambda s, a: _run_length(s, int(a[0])),
    "swap_pairs": lambda s, a: "".join(s[i:i + 2][::-1] for i in range(0, len(s), 2)),
}

ALT_CONDS = {
    "contains": lambda s, a: str(a) in s,
    "even_len": lambda s, a: len(s) % 2 == 0,
    "digits_over": lambda s, a: len(re.findall("[0-9]", s)) > int(a),
    "starts_vowel": lambda s, a: s != "" and s[0] in VOWELS,
}


ALT_WORD_CONDS = {
    "has_digit": lambda w, a: re.search("[0-9]", w) is not None,
    "starts_vowel": lambda w, a: w[:1] != "" and w[:1] in VOWELS,
    "longer": lambda w, a: len(w) >= int(a) + 1,
    "even_len": lambda w, a: len(w) % 2 == 0,
    "contains": lambda w, a: w.find(str(a)) >= 0,
    "upper_first": lambda w, a: w[:1] in UP and w[:1] != "",
}


def _alt_op(op: object, s: str) -> str:
    return ALT_OPS[op.kind](s, op.args)  # type: ignore[attr-defined]


def _alt_word_rules(step: object, w: str) -> str:
    exc = step.exception  # type: ignore[attr-defined]
    if exc is not None and ALT_WORD_CONDS[exc.kind](w, exc.arg):
        return w
    hits = [op for cond, op in step.rules if ALT_WORD_CONDS[cond.kind](w, cond.arg)]  # type: ignore[attr-defined]
    return _alt_op(hits[0], w) if hits else w


def _alt_switch(step: object, words: list[str]) -> list[str]:
    flips = [ALT_WORD_CONDS[step.trigger.kind](w, step.trigger.arg) for w in words]  # type: ignore[attr-defined]
    return [_alt_op(step.op, w) if sum(flips[: i + 1]) % 2 else w for i, w in enumerate(words)]  # type: ignore[attr-defined]


def _alt_sub_pipeline(step: object, w: str) -> str:
    for op in step.ops:  # type: ignore[attr-defined]
        w = _alt_op(op, w)
    return w


def _alt_step(step: object, s: str) -> str:
    name = type(step).__name__
    words = s.split(" ")
    if name == "Plain":
        return _alt_op(step.op, s)  # type: ignore[attr-defined]
    if name == "Chain":
        hits = [op for cond, op in step.branches if ALT_CONDS[cond.kind](s, cond.arg)]  # type: ignore[attr-defined]
        return _alt_op((hits + [step.otherwise])[0], s)  # type: ignore[attr-defined]
    if name == "Words":
        return " ".join(_alt_word_rules(step, w) for w in words)
    if name == "Toggle":
        return " ".join(_alt_switch(step, words))
    return " ".join(_alt_sub_pipeline(step, w) for w in words)


def alt_text(spec: object, s: str) -> str:
    for step in spec.steps:  # type: ignore[attr-defined]
        s = _alt_step(step, s)
    return s


# ---------------------------------------------------------------- stack language

class _Fault(Exception):
    pass


class _Machine:
    """Flat program counter over tokens with a precomputed bracket table."""

    def __init__(self, spec: object, program: str) -> None:
        self.spec = spec
        self.tokens = program.split()
        self.words = {w: op for op, w in spec.names.items()}  # type: ignore[attr-defined]
        self.match = self._brackets()
        self.stack: list[int] = []

    def _brackets(self) -> dict[int, int]:
        opened: list[int] = []
        match: dict[int, int] = {}
        for i, t in enumerate(self.tokens):
            if t == self.spec.open_word:  # type: ignore[attr-defined]
                opened.append(i)
            elif t == self.spec.close_word:  # type: ignore[attr-defined]
                if not opened:
                    raise _Fault("close")
                match[opened.pop()] = i
        if opened:
            raise _Fault("open")
        return match

    def pop(self) -> int:
        if self.stack:
            return self.stack.pop()
        if self.spec.underflow_zero:  # type: ignore[attr-defined]
            return 0
        raise _Fault("underflow")

    def push(self, values: list[int], arithmetic: bool) -> None:
        m = self.spec.modulus  # type: ignore[attr-defined]
        for v in values:
            v = v % m if (arithmetic and m) else v
            if abs(v) > 10**9:
                raise _Fault("overflow")
            self.stack.append(v)

    def unit_end(self, i: int, hi: int) -> int:
        if i >= hi:
            return hi
        if self.tokens[i] == self.spec.open_word:  # type: ignore[attr-defined]
            return self.match[i] + 1
        if self.words.get(self.tokens[i]) in CONTROL:
            return self.unit_end(i + 1, hi)
        return i + 1

    def run(self, lo: int, hi: int) -> None:
        pc = lo
        while pc < hi:
            token = self.tokens[pc]
            op = self.words.get(token)
            if token == self.spec.open_word:  # type: ignore[attr-defined]
                self.run(pc + 1, self.match[pc])
                pc = self.match[pc] + 1
            elif op in CONTROL:
                value = self.pop()
                end = self.unit_end(pc + 1, hi)
                times = (1 if value else 0) if op == "when" else max(0, min(value, self.spec.loop_cap))  # type: ignore[attr-defined]
                for _ in range(times):
                    self.run(pc + 1, end)
                pc = end
            else:
                self.apply(op) if op else self.stack.append(int(token))
                pc += 1

    def divide(self, a: int, b: int, remainder: bool) -> int:
        if b == 0:
            if self.spec.zero_div_zero:  # type: ignore[attr-defined]
                return 0
            raise _Fault("zero")
        truncated = abs(a) // abs(b) * (1 if (a >= 0) == (b >= 0) else -1)
        if not remainder:
            return a // b if self.spec.floor_div else truncated  # type: ignore[attr-defined]
        if self.spec.mod_follows_divisor:  # type: ignore[attr-defined]
            return a - b * (a // b)
        return a - b * truncated

    def apply(self, op: str) -> None:
        if op == "depth":
            self.push([len(self.stack)], False)
            return
        if op == "rot":
            c, b, a = self.pop(), self.pop(), self.pop()
            self.push([b, c, a], False)
            return
        if op in UNARY:
            a = self.pop()
            table = {"neg": [-a], "inc": [a + 1], "dec": [a - 1], "sq": [a * a], "dup": [a, a], "drop": [],
                     "abs": [-a if a < 0 else a], "dbl": [a + a], "sign": [0 if a == 0 else (1 if a > 0 else -1)],
                     "not": [0 if a else 1]}
            self.push(table[op], op in ("neg", "inc", "dec", "sq", "abs", "dbl"))
            return
        b, a = self.pop(), self.pop()
        sub = b - a if self.spec.sub_top_first else a - b  # type: ignore[attr-defined]
        results = {
            "add": lambda: [a + b], "sub": lambda: [sub], "mul": lambda: [a * b],
            "div": lambda: [self.divide(a, b, False)], "mod": lambda: [self.divide(a, b, True)],
            "max": lambda: [a if a > b else b], "min": lambda: [a if a < b else b],
            "eq": lambda: [1 if a == b else 0], "lt": lambda: [1 if a < b else 0],
            "gt": lambda: [1 if b < a else 0], "ne": lambda: [0 if a == b else 1],
            "swap": lambda: [b, a], "over": lambda: [a, b, a],
            "nip": lambda: [b], "tuck": lambda: [b, a, b], "dup2": lambda: [a, b, a, b],
        }
        self.push(results[op](), op in ("add", "sub", "mul", "div", "mod"))


def alt_stack(spec: object, program: str) -> object:
    try:
        machine = _Machine(spec, program)
        machine.run(0, len(machine.tokens))
    except _Fault:
        return spec.error_word  # type: ignore[attr-defined]
    return machine.stack


# ---------------------------------------------------------------- grid search

def _grid_moves(spec: object, grid: list[str], state: tuple) -> list[tuple[int, tuple]]:
    r, c, keys, used, last = state
    twists = spec.twists  # type: ignore[attr-defined]
    arrows = {"^": (-1, 0), "v": (1, 0), "<": (0, -1), ">": (0, 1)}
    dirs = [(-1, 0), (1, 0), (0, -1), (0, 1)] + ([(-1, -1), (-1, 1), (1, -1), (1, 1)] if spec.diagonal else [])  # type: ignore[attr-defined]
    if "oneway" in twists and grid[r][c] in arrows:
        dirs = [arrows[grid[r][c]]]
    out = []
    for d in dirs:
        nr, nc = r + d[0], c + d[1]
        if not (0 <= nr < len(grid) and 0 <= nc < len(grid[0])):
            continue
        ch, new_keys, new_used = grid[nr][nc], keys, used
        if ch == "#":
            if "breaks" not in twists or used >= spec.break_limit:  # type: ignore[attr-defined]
                continue
            cost, new_used = spec.break_cost, used + 1  # type: ignore[attr-defined]
        elif "keys" in twists and ch in DOOR_LETTERS and ch.lower() not in keys:
            continue
        else:
            cost = spec.terrain.get(ch, 1)  # type: ignore[attr-defined]
            new_keys = keys | {ch} if ("keys" in twists and ch in DOOR_LETTERS.lower()) else keys
        cost += spec.diag_extra if d[0] and d[1] else 0  # type: ignore[attr-defined]
        cost += spec.turn_cost if ("turns" in twists and last is not None and last != d) else 0  # type: ignore[attr-defined]
        out.append((cost, (nr, nc, new_keys, new_used, d)))
    return out


def alt_grid_cost(spec: object, grid: list[str]) -> int:
    """Label-correcting relaxation (queue based) instead of Dijkstra."""
    cells = {(r, c): ch for r, row in enumerate(grid) for c, ch in enumerate(row)}
    start = next(p for p, ch in cells.items() if ch == "S")
    pads: dict[str, list[tuple[int, int]]] = {}
    for p, ch in cells.items():
        if ch.isdigit():
            pads.setdefault(ch, []).append(p)
    first = (start[0], start[1], frozenset(), 0, None)
    dist = {first: 0}
    queue = deque([first])
    while queue:
        state = queue.popleft()
        moves = _grid_moves(spec, grid, state)
        here = grid[state[0]][state[1]]
        if "teleport" in spec.twists and len(pads.get(here, [])) == 2:  # type: ignore[attr-defined]
            other = [p for p in pads[here] if p != (state[0], state[1])][0]
            moves.append((spec.teleport_cost, (other[0], other[1], state[2], state[3], None)))  # type: ignore[attr-defined]
        for cost, nxt in moves:
            if dist[state] + cost < dist.get(nxt, 1 << 60):
                dist[nxt] = dist[state] + cost
                queue.append(nxt)
    found = [d for s, d in dist.items() if grid[s[0]][s[1]] == "G"]
    return min(found) if found else -1


# ---------------------------------------------------------------- cellular automaton

def _padded(spec: object, g: list[list[int]]) -> list[list[int]]:
    rows, cols = len(g), len(g[0])

    def value(i: int, j: int) -> int:
        if spec.boundary == "wrap":  # type: ignore[attr-defined]
            return g[i % rows][j % cols]
        if spec.boundary == "mirror":  # type: ignore[attr-defined]
            return g[max(0, min(rows - 1, i))][max(0, min(cols - 1, j))]
        return g[i][j] if 0 <= i < rows and 0 <= j < cols else 0

    return [[value(i - 1, j - 1) for j in range(cols + 2)] for i in range(rows + 2)]


def _rule(spec: object, rules: tuple, p: list[list[int]], i: int, j: int) -> int:
    offs = [(-1, 0), (1, 0), (0, -1), (0, 1)] + ([(-1, -1), (-1, 1), (1, -1), (1, 1)] if spec.moore else [])  # type: ignore[attr-defined]
    around = [p[i + a][j + b] for a, b in offs]
    me = p[i][j]
    applying = [rule.target for rule in rules
                if rule.source in (None, me) and around.count(rule.counted) in rule.counts
                and not (rule.unless and around.count(rule.unless[0]) >= rule.unless[1])]
    return applying[0] if applying else me


def _phase_grid(spec: object, rules: tuple, g: list[list[int]], parity: int | None,
                held: list[list[bool]]) -> list[list[int]]:
    p = _padded(spec, g)
    out = [row[:] for row in g]
    for r in range(len(g)):
        for c in range(len(g[0])):
            if (parity is None or (r + c) % 2 == parity) and not held[r][c]:
                out[r][c] = _rule(spec, rules, p, r + 1, c + 1)
    return out


def alt_simulation(spec: object, x: dict) -> list[str]:
    g = [[int(ch) for ch in row] for row in x["grid"]]
    held = [[False] * len(g[0]) for _ in g]
    phases = (0, 1) if spec.checkerboard else (None,)  # type: ignore[attr-defined]
    for number in range(1, x["steps"] + 1):
        rules = spec.alternate if spec.alternate and number % 2 == 0 else spec.rules  # type: ignore[attr-defined]
        start = [row[:] for row in g]
        for parity in phases:
            g = _phase_grid(spec, rules, g, parity, held)
        held = [[spec.refractory and a != b for a, b in zip(r0, r1)] for r0, r1 in zip(start, g)]  # type: ignore[attr-defined]
    return ["".join(map(str, row)) for row in g]


# ---------------------------------------------------------------- order pricing (from the statement)

def _alt_pct(spec: object, amount: int, percent: int) -> int:
    exact = Fraction(amount * percent, 100)
    return math.floor(exact + Fraction(1, 2)) if spec.half_up else math.floor(exact)  # type: ignore[attr-defined]


def _alt_line(spec: object, line: dict) -> int:
    rules, qty, price, cat = spec.rules, line["qty"], line["price"], line["cat"]  # type: ignore[attr-defined]
    every = spec.bogo[1]  # type: ignore[attr-defined]
    paid = qty - qty // every if ("bogo" in rules and cat == spec.bogo[0]) else qty  # type: ignore[attr-defined]
    rates = [0]
    if "bulk" in rules and qty >= spec.bulk[0]:  # type: ignore[attr-defined]
        rates.append(spec.bulk[1])  # type: ignore[attr-defined]
    if "sale" in rules:
        rates.append(spec.sales.get(cat, 0))  # type: ignore[attr-defined]
    return paid * price - _alt_pct(spec, paid * price, max(rates))


def _alt_offers(spec: object, x: dict, amounts: list[int], subtotal: int) -> list[int]:
    rules = spec.rules  # type: ignore[attr-defined]
    base = subtotal - sum(a for a, line in zip(amounts, x["items"]) if line["cat"] == spec.excluded)  # type: ignore[attr-defined]
    offers = []
    if "tier" in rules:
        offers.append(_alt_pct(spec, base, spec.tier_pct[x["tier"]]))  # type: ignore[attr-defined]
    if "loyalty" in rules:
        per_year, cap = spec.loyalty  # type: ignore[attr-defined]
        offers.append(_alt_pct(spec, base, min(cap, per_year * x["years"])))
    coupon = spec.coupons.get(x["coupon"]) if isinstance(x["coupon"], str) else None  # type: ignore[attr-defined]
    if "coupon" in rules and coupon is not None:
        kind, value, minimum = coupon
        if kind == "pct":
            offers.append(_alt_pct(spec, subtotal, value))
        elif subtotal >= minimum:
            offers.append(min(value, subtotal))
    return offers


def alt_long_spec(spec: object, x: dict) -> dict:
    rules, items = spec.rules, x["items"]  # type: ignore[attr-defined]
    amounts = [_alt_line(spec, line) for line in items]
    subtotal = sum(amounts)
    offers = _alt_offers(spec, x, amounts, subtotal)
    discount = sum(offers) if spec.stack_discounts else max(offers + [0])  # type: ignore[attr-defined]
    if "cheapest_free" in rules and sum(line["qty"] for line in items) >= spec.cheapest_units:  # type: ignore[attr-defined]
        discount += min(line["price"] for line in items)
    if "cap" in rules:
        discount = min(discount, _alt_pct(spec, subtotal, spec.cap_pct))  # type: ignore[attr-defined]
    discount = min(discount, subtotal)
    tax = 0
    if "tax" in rules:
        percent, exempt = spec.tax  # type: ignore[attr-defined]
        taxable = sum(a for a, line in zip(amounts, items) if line["cat"] not in exempt)
        tax = _alt_pct(spec, max(0, taxable - discount), percent)
    shipping = 0
    fee, threshold, heavy, per_unit, weekend = spec.shipping  # type: ignore[attr-defined]
    if "shipping" in rules and subtotal - discount < threshold:
        heavy_units = sum(line["qty"] for line in items if line["cat"] == heavy)
        shipping = fee + per_unit * heavy_units + (weekend if x["day"] in ("sat", "sun") else 0)
    return {"subtotal": subtotal, "discount": discount, "tax": tax, "shipping": shipping,
            "total": subtotal - discount + tax + shipping}


# ---------------------------------------------------------------- program repair (from the prose)

def _prose_stage(stage: object, xs: list[int]) -> list[int] | int:
    p = stage.params  # type: ignore[attr-defined]
    table = {
        "filter_mod": lambda: [v for v in xs if v % p[0] == p[1]],
        "filter_cmp": lambda: [v for v in xs if (v > p[0] if p[1] else v >= p[0])],
        "affine": lambda: [v * p[0] + p[1] for v in xs],
        "prefix": lambda: [sum(xs[: i + 1]) for i in range(len(xs))],
        "diffs": lambda: [b - a for a, b in zip(xs, xs[1:], strict=False)],
        "clamp": lambda: [p[0] if v < p[0] else p[1] if v > p[1] else v for v in xs],
        "dedupe": lambda: [v for i, v in enumerate(xs) if i == 0 or xs[i - 1] != v],
        "rotate": lambda: (xs[p[0] % len(xs):] + xs[: p[0] % len(xs)]) if xs else [],
        "chunks": lambda: [v for i in range(0, len(xs), p[0]) for v in xs[i:i + p[0]][::-1]],
        "sort_mod": lambda: sorted(xs, key=lambda v: (v % p[0], v)),
        "scale_index": lambda: [v * (i + 1) for i, v in enumerate(xs)],
        "drop_every": lambda: [v for i, v in enumerate(xs) if (i + 1) % p[0] != 0],
        "unique": lambda: [v for i, v in enumerate(xs) if v not in xs[:i]],
        "sum_abs": lambda: sum(abs(v) for v in xs),
        "alt_sum": lambda: sum(v * (-1) ** i for i, v in enumerate(xs)),
        "max_default": lambda: max(xs) if xs else p[0],
        "count_pos": lambda: len([v for v in xs if v > 0]),
        "mean_floor": lambda: math.floor(Fraction(sum(xs), len(xs))) if xs else p[0],
    }
    return table[stage.kind]()  # type: ignore[attr-defined]


def alt_repair(spec: object, x: list[int]) -> list[int] | int:
    """The specification's prose, step by step, written independently of the program text."""
    value: list[int] | int = list(x)
    for stage in spec.stages:  # type: ignore[attr-defined]
        value = _prose_stage(stage, value if isinstance(value, list) else [])
    return value
