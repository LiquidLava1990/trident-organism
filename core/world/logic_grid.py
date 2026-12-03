"""Family logic_grid: solve a generated grid puzzle whose clues have exactly one solution.

Per seed: the attributes and their values, the code word of every clue kind,
and which end position 1 is at. `x` gives the clues. Level unlocks clue kinds
every two levels (not together, next to, immediately left of, one of two,
somewhere left of, two apart, exactly one of two links) and from level 16
adds one attribute every three levels.

The puzzle generator adds true clues until a complete search finds exactly one
solution, so the answer is unique. Each permutation of an attribute is a bit in
a 24-bit mask and clues become pairwise tables, which keeps the search fast.
"""

from __future__ import annotations

import itertools
import random
from dataclasses import dataclass, replace
from functools import lru_cache

from core.world.common import Variant, drop_variants, find_input, steps_of_three, unlocked, without
from core.world.engine import DialectHooks, FamilyDef, GenerationError, JsonValue

SCHEDULE = (("base", 1), ("at", 1), ("not", 3), ("next", 5), ("left", 7), ("either", 9), ("before", 11), ("gap", 13),
            ("xor", 15))
DROPPABLE = frozenset(name for name, _ in SCHEDULE) - {"base"}
PEOPLE = 4
PERMS = tuple(itertools.permutations(range(PEOPLE)))  # perm[value index] = position (0-based)
ALL = (1 << len(PERMS)) - 1
POOLS = {"colour": ("red", "blue", "green", "white", "yellow", "black"),
         "pet": ("dog", "cat", "fish", "bird", "horse", "snake"),
         "drink": ("tea", "coffee", "milk", "juice", "water", "cocoa"),
         "job": ("baker", "pilot", "nurse", "judge", "miner", "tailor"),
         "sport": ("golf", "chess", "tennis", "rowing", "boxing", "skiing"),
         "city": ("oslo", "lima", "cairo", "quito", "delhi", "perth"),
         "fruit": ("apple", "plum", "mango", "pear", "lemon", "kiwi"),
         "tool": ("saw", "drill", "hammer", "chisel", "wrench", "file")}
CODES = ("ka", "lu", "mo", "ni", "po", "ru", "si", "tu", "va", "wo", "xe", "zo", "be", "de", "fi", "go")
KINDS = ("at", "same", "not", "next", "left", "either", "before", "gap", "xor")
KIND_RULE = {"at": "at", "same": "base", "not": "not", "next": "next", "left": "left", "either": "either",
             "before": "before", "gap": "gap", "xor": "xor"}
CLUE_TRIES = 400
PUZZLE_DRAWS = 20
WITNESS_TRIES = 12
HELD_SPREAD = 4
HELD_CLUES = 24
# The highest level P59 dialects are proven fair at (P-59 coverage test). A dialect rule binds only where the first
# solution the search finds without its clues is not the true one: each binds on 20 to 40 percent of draws, so rule U
# (every rule and pair binding at once) keeps 2 to 5 percent at L7 and none from L9 (seeds 1 to 3). Puzzles whose
# dialect clues come last, trimmed to the clues they need, or one held kind per draw, keep no more (measured).
DIALECT_TOP = 5
RULE_MARKS = {"base": "same person", "at": "is at position", "not": "different people", "next": "next to each other",
              "left": "immediately left of", "either": "one of", "before": "somewhere left of",
              "gap": "exactly one position between", "xor": "exactly one of these"}

type Clue = tuple[str, ...]  # (kind, value names..., or a position as text for `at`)


@dataclass(frozen=True)
class GridSpec:
    level: int
    mechanisms: frozenset[str]
    attributes: tuple[tuple[str, tuple[str, ...]], ...]
    codes: tuple[tuple[str, str], ...]  # (kind, code word)
    one_at_left: bool  # True: position 1 is the leftmost; False: the rightmost

    def structure(self) -> int:
        """Clue kinds plus attributes."""
        return len(self.mechanisms) + len(self.attributes)

    def where(self, value: str) -> tuple[int, int]:
        """(attribute index, value index) of a value name."""
        return next((a, vals.index(value)) for a, (_, vals) in enumerate(self.attributes) if value in vals)


def attribute_count(level: int) -> int:
    return 2 + max(0, steps_of_three(level) - 4)


def build_spec(rng: random.Random, level: int) -> GridSpec:
    names = rng.sample(sorted(POOLS), attribute_count(level))
    attributes = tuple((n, tuple(rng.sample(POOLS[n], PEOPLE))) for n in names)
    codes = tuple(zip(KINDS, rng.sample(CODES, len(KINDS)), strict=True))
    return GridSpec(level, unlocked(SCHEDULE, level), attributes, codes, rng.random() < 0.5)


def active_kinds(spec: GridSpec) -> list[str]:
    return [k for k in KINDS if KIND_RULE[k] in spec.mechanisms]


# ---------------------------------------------------------------- clue meaning

def holds(spec: GridSpec, clue: Clue, pos: dict[str, int]) -> bool:
    """Whether a clue holds, given the 0-based positions of the values it names. Positions grow to the left when
    position 1 is the rightmost."""
    kind, *items = clue
    p = [pos[v] for v in items if not v.isdigit()]
    step = 1 if spec.one_at_left else -1
    if kind == "at":
        return p[0] == int(items[1]) - 1
    if kind in ("same", "not"):
        return (p[0] == p[1]) == (kind == "same")
    if kind == "next":
        return abs(p[0] - p[1]) == 1
    if kind == "left":
        return p[1] - p[0] == step
    if kind == "before":
        return (p[1] - p[0]) * step > 0
    if kind == "gap":
        return abs(p[0] - p[1]) == 2
    if kind == "either":
        return p[0] in (p[1], p[2])
    return (p[0] == p[1]) != (p[2] == p[3])  # xor


def _named(spec: GridSpec, clue: Clue) -> dict[int, list[tuple[str, int]]]:
    """For each attribute the clue names, its (value name, value index) pairs."""
    out: dict[int, list[tuple[str, int]]] = {}
    for v in clue[1:]:
        if not v.isdigit():
            a, i = spec.where(v)
            out.setdefault(a, []).append((v, i))
    return out


@lru_cache(maxsize=512)
def _groups(indices: tuple[int, ...]) -> tuple[tuple[tuple[int, ...], int], ...]:
    """Permutations grouped by where they put the values at `indices`: (positions, mask of permutations)."""
    out: dict[tuple[int, ...], int] = {}
    for n, perm in enumerate(PERMS):
        key = tuple(perm[i] for i in indices)
        out[key] = out.get(key, 0) | 1 << n
    return tuple(out.items())


def _bits(mask: int) -> list[int]:
    return [i for i in range(len(PERMS)) if mask >> i & 1]


# ---------------------------------------------------------------- solver over permutation bit masks

@dataclass
class Tables:
    domains: list[int]
    pairs: dict[tuple[int, int], list[int]]  # (a, b) -> for each perm of a, the mask of allowed perms of b


def _narrow(t: Tables, a: int, b: int, allowed: list[tuple[int, int]]) -> None:
    """AND the (a, b) table with `allowed`: pairs of (mask of perms of a, mask of perms of b they allow)."""
    rows = [0] * len(PERMS)
    for mask_a, mask_b in allowed:
        for i in _bits(mask_a):
            rows[i] |= mask_b
    old = t.pairs.get((a, b), [ALL] * len(PERMS))
    t.pairs[(a, b)] = [x & y for x, y in zip(old, rows, strict=True)]


def _add(spec: GridSpec, t: Tables, clue: Clue) -> None:
    """Narrow the tables by one clue: a domain mask when it names one attribute, else both pairwise tables. Only
    the positions of the named values matter, so each group of permutations is checked once."""
    named = _named(spec, clue)
    attrs = sorted(named)
    groups = [_groups(tuple(i for _, i in named[a])) for a in attrs]
    names = [[v for v, _ in named[a]] for a in attrs]

    def ok(*keys: tuple[int, ...]) -> bool:
        return holds(spec, clue, {v: p for vs, key in zip(names, keys, strict=True) for v, p in zip(vs, key, strict=True)})

    if len(attrs) == 1:
        t.domains[attrs[0]] &= sum(mask for key, mask in groups[0] if ok(key))
        return
    a, b = attrs
    links = [(ma, mb) for ka, ma in groups[0] for kb, mb in groups[1] if ok(ka, kb)]
    _narrow(t, a, b, [(ma, sum(mb for m2, mb in links if m2 == ma)) for ma in {ma for ma, _ in links}])
    _narrow(t, b, a, [(mb, sum(ma for ma, m2 in links if m2 == mb)) for mb in {mb for _, mb in links}])


def _tables(spec: GridSpec, clues: list[Clue]) -> Tables:
    t = Tables([ALL] * len(spec.attributes), {})
    for clue in clues:
        _add(spec, t, clue)
    return t


def _search(t: Tables, domains: list[int], chosen: dict[int, int], found: list[dict[int, int]], limit: int) -> None:
    """Depth-first search choosing the attribute with the fewest permutations left; stops at `limit` solutions."""
    open_attrs = [a for a in range(len(domains)) if a not in chosen]
    if not open_attrs:
        found.append(dict(chosen))
        return
    a = min(open_attrs, key=lambda i: bin(domains[i]).count("1"))
    for i in (i for i in range(len(PERMS)) if domains[a] >> i & 1):
        nxt = list(domains)
        for b in open_attrs:
            if b != a and (a, b) in t.pairs:
                nxt[b] &= t.pairs[(a, b)][i]
        if all(nxt[b] for b in open_attrs if b != a):
            chosen[a] = i
            _search(t, nxt, chosen, found, limit)
            del chosen[a]
        if len(found) >= limit:
            return


def solutions(spec: GridSpec, clues: list[Clue], limit: int) -> list[dict[int, int]]:
    return _solve(_tables(spec, clues), limit)


def _solve(t: Tables, limit: int) -> list[dict[int, int]]:
    found: list[dict[int, int]] = []
    if all(t.domains):
        _search(t, list(t.domains), {}, found, limit)
    return found


def _read(spec: GridSpec, x: JsonValue) -> list[Clue]:
    """The clues of kinds this spec knows (by code word)."""
    known = {code: kind for kind, code in spec.codes if KIND_RULE[kind] in spec.mechanisms}
    clues = x.get("clues", []) if isinstance(x, dict) else []
    return [(known[c[0]], *(str(v) for v in c[1:])) for c in clues if c[0] in known]  # type: ignore[index]


def reference(spec: GridSpec, x: JsonValue) -> JsonValue:
    found = solutions(spec, _read(spec, x), 1)
    if not found:
        return {}
    return {name: [vals[PERMS[found[0][a]].index(p)] for p in range(PEOPLE)]
            for a, (name, vals) in enumerate(spec.attributes)}


# ---------------------------------------------------------------- puzzle generation

def _items(spec: GridSpec, rng: random.Random, kind: str) -> list[str]:
    """Value names for a clue of `kind`: linking kinds take values of different attributes (and `either` two
    alternatives of one attribute); `not` never names two values of one attribute, which would say nothing."""
    pair = rng.sample(range(len(spec.attributes)), 2)
    first, second = (spec.attributes[a][1] for a in pair)
    if kind == "either":
        return [rng.choice(first), *rng.sample(second, 2)]
    if kind == "xor":
        u, w = rng.sample(first, 2)
        v, z = rng.sample(second, 2)
        return [u, v, w, z]
    if kind in ("same", "not"):
        return [rng.choice(first), rng.choice(second)]
    return rng.sample([v for _, vals in spec.attributes for v in vals], 2)


def _random_clue(spec: GridSpec, rng: random.Random, kind: str, truth: list[tuple[int, ...]]) -> Clue | None:
    """A clue of `kind` that holds in `truth`, or None when the random pick did not hold."""
    pos = {v: truth[a][i] for a, (_, vals) in enumerate(spec.attributes) for i, v in enumerate(vals)}
    if kind == "at":
        v = rng.choice(sorted(pos))
        return ("at", v, str(pos[v] + 1))
    clue = (kind, *_items(spec, rng, kind))
    return clue if holds(spec, clue, pos) else None


def _puzzle(spec: GridSpec, rng: random.Random, held: frozenset[str]) -> list[Clue] | None:
    """True clues, kinds taken in turn, until the solution is unique; None after CLUE_TRIES draws. A clue that
    repeats one or narrows nothing is skipped. Kinds of the rules in `held` come last: other clues that would leave
    fewer than HELD_SPREAD solutions are skipped, so the held clues are needed and a reader ignoring them is
    unlikely to land on the right solution."""
    truth = [rng.choice(PERMS) for _ in spec.attributes]
    first = [k for k in active_kinds(spec) if KIND_RULE[k] not in held]
    last = [k for k in active_kinds(spec) if KIND_RULE[k] in held]
    clues: list[Clue] = []
    t, skipped = Tables([ALL] * len(spec.attributes), {}), 0
    for attempt in range(CLUE_TRIES):
        late = sum(KIND_RULE[c[0]] in held for c in clues)
        kinds = first if skipped < 3 or not last else (last if late < HELD_CLUES else first + last)
        clue = _random_clue(spec, rng, kinds[attempt % len(kinds)], truth)
        if clue is None or clue in clues:
            skipped += clue is not None and kinds is first
            continue
        before = Tables(list(t.domains), dict(t.pairs))
        _add(spec, t, clue)
        if t == before:
            skipped += kinds is first
            continue
        left = len(_solve(t, HELD_SPREAD))
        if left == 1 and (kinds is not first or not last):
            return [*clues, clue]
        if kinds is first and last and left < HELD_SPREAD:
            t, skipped = before, skipped + 1
        else:
            clues.append(clue)
    return None


def _make(spec: GridSpec, rng: random.Random, held: frozenset[str]) -> JsonValue:
    code = dict(spec.codes)
    for _ in range(PUZZLE_DRAWS):
        made = _puzzle(spec, rng, held)
        if made is not None:
            return {"clues": [[code[c[0]], *(int(v) if v.isdigit() else v for v in c[1:])] for c in made]}
    raise GenerationError(
        f"logic_grid found no unique puzzle at level {spec.level} in {PUZZLE_DRAWS} draws. This is a World bug: "
        "raise CLUE_TRIES."
    )


def make_input(spec: GridSpec, rng: random.Random) -> JsonValue:
    return _make(spec, rng, frozenset())


# ---------------------------------------------------------------- variants and witnesses

def rule_variants(spec: GridSpec) -> list[Variant[GridSpec]]:
    """Each clue kind ignored, and the end position 1 is at misread."""
    out = drop_variants(spec, DROPPABLE)
    if spec.mechanisms & {"left", "before"}:
        out.append(("direction", replace(spec, one_at_left=not spec.one_at_left)))
    return out


def witnesses(spec: GridSpec, rng: random.Random) -> list[JsonValue]:
    """For every misreading, a puzzle whose clues of the misread kinds come last, so they are needed."""
    found = []
    for label, variant in rule_variants(spec):
        held = frozenset({label}) if label in DROPPABLE else spec.mechanisms & {"left", "before"}

        def shows(x: JsonValue, variant: GridSpec = variant) -> bool:
            return reference(variant, x) != reference(spec, x)

        found.append(find_input(lambda held=held: _make(spec, rng, held), shows, WITNESS_TRIES))  # type: ignore[misc]
    return found


def mechanisms(spec: GridSpec) -> frozenset[str]:
    return spec.mechanisms


def blind(spec: GridSpec, unknown: frozenset[str]) -> GridSpec:
    return without(spec, unknown)


# ---------------------------------------------------------------- statement

KIND_TEXT = {"at": "A is at position N", "same": "A and B belong to the same person",
             "not": "A and B belong to different people", "next": "the people with A and B are next to each other",
             "left": "the person with A is immediately left of the person with B",
             "either": "the person with A also has one of B and C",
             "before": "the person with A is somewhere left of the person with B",
             "gap": "there is exactly one position between the people with A and B",
             "xor": "exactly one of these is true: A and B belong to the same person; C and D belong to the same person"}


def _kind_line(spec: GridSpec, kind: str) -> str:
    args = {"at": "A, N", "either": "A, B, C", "xor": "A, B, C, D"}.get(kind, "A, B")
    return f"- `[\"{dict(spec.codes)[kind]}\", {args}]`: {KIND_TEXT[kind]}."


def describe(spec: GridSpec) -> str:
    end = "leftmost" if spec.one_at_left else "rightmost"
    attrs = "; ".join(f"`{name}`: {', '.join(f'`{v}`' for v in vals)}" for name, vals in spec.attributes)
    return "\n".join([
        f"{PEOPLE} people stand in a row at positions 1 to {PEOPLE}; position 1 is the {end}. Each person has exactly "
        f"one value of every attribute, and no two people share a value. Attributes: {attrs}.",
        "`x` gives `clues`, a list of true statements. Clue forms:",
        *[_kind_line(spec, k) for k in active_kinds(spec)],
        "",
        "The clues have exactly one solution. Return an object mapping each attribute to the list of its values at "
        f"positions 1 to {PEOPLE}, in order.",
    ])


def difficulty(spec: GridSpec) -> float:
    return float(spec.structure())


def hidden_count(level: int) -> int:
    return min(8 + level // 2, 14)


FAMILY: FamilyDef[GridSpec] = FamilyDef(
    name="logic_grid",
    title="Solve a generated grid puzzle",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    hidden_count=hidden_count,
    witnesses=witnesses,
    reserved=True,
    dialect=DialectHooks(top=DIALECT_TOP),
)
