"""Family graph_search: cheapest path on a grid whose movement rules are invented per seed.

Per seed: 4 or 8 directions, extra diagonal cost, terrain symbols and their
costs, and which twists exist (keys and doors, teleporter pads, one-way arrow
cells, breaking through walls, turning costs). Level: one more twist per level
until all five are on (level 5), then more terrain kinds, key colours, pad
pairs and allowed wall breaks, each on its own schedule, so the rule set
grows at least every three levels. Past level 30 one more terrain kind joins
every three levels (EXTRA_TERRAIN) until they run out; the proven top is where
that growth ends. Grids stop growing at MAX_SIZE.
"""

from __future__ import annotations

import heapq
import random
from dataclasses import dataclass, replace

from core.world.engine import PROVEN_TOP, FamilyDef, JsonValue

TWISTS = ("keys", "teleport", "oneway", "breaks", "turns")
TERRAIN_SYMBOLS = ("~", "%", "&", "=", "*", "+")
ORTHO = ((-1, 0), (1, 0), (0, -1), (0, 1))
DIAG = ((-1, -1), (-1, 1), (1, -1), (1, 1))
ARROWS = {"^": (-1, 0), "v": (1, 0), "<": (0, -1), ">": (0, 1)}
KEYS = "abcd"
MAX_SIZE = 18  # beyond this, levels add rules (terrain, keys, pads, breaks) instead of area
EXTRA_TERRAIN = ("!", "$", "?", ":", ";", "@", "|", "_", "-", "/", "(", ")", "[", "]", "{", "}")  # past PROVEN_TOP
TOP_LEVEL = 80  # proven: the last window in which structure still rises every 3 levels (EXTRA_TERRAIN ends at 78)


@dataclass(frozen=True)
class GridSpec:
    level: int
    diagonal: bool
    diag_extra: int
    terrain: dict[str, int]
    twists: frozenset[str]
    teleport_cost: int
    break_limit: int
    break_cost: int
    turn_cost: int
    size: int
    key_kinds: int
    pad_pairs: int


def build_spec(rng: random.Random, level: int) -> GridSpec:
    symbols = rng.sample(TERRAIN_SYMBOLS, min(len(TERRAIN_SYMBOLS), 1 + level // 5))
    spec = GridSpec(
        level=level, diagonal=rng.random() < 0.4, diag_extra=rng.randint(0, 2),
        terrain={s: rng.randint(2, 9) for s in symbols}, twists=frozenset(rng.sample(TWISTS, min(len(TWISTS), level))),
        teleport_cost=rng.randint(0, 3), break_limit=1 + level // 7, break_cost=rng.randint(3, 8),
        turn_cost=rng.randint(1, 3), size=min(MAX_SIZE, 4 + level),
        key_kinds=min(len(KEYS), 1 + level // 8), pad_pairs=min(9, 1 + level // 6),
    )
    return _with_extra_terrain(rng, spec)


def extra_terrain_count(level: int) -> int:
    """Terrain kinds beyond TERRAIN_SYMBOLS: none up to PROVEN_TOP, then one more every 3 levels."""
    return min(len(EXTRA_TERRAIN), max(0, (level - PROVEN_TOP) // 3))


def _with_extra_terrain(rng: random.Random, spec: GridSpec) -> GridSpec:
    """The spec with its extra terrain kinds; drawn after everything else, so levels up to PROVEN_TOP never change."""
    count = extra_terrain_count(spec.level)
    if not count:
        return spec
    return replace(spec, terrain=spec.terrain | {symbol: rng.randint(2, 9) for symbol in EXTRA_TERRAIN[:count]})


# ---------------------------------------------------------------- search (reference)

type State = tuple[int, int, int, int, int]  # row, col, keys mask, breaks used, last direction index


def _directions(spec: GridSpec) -> tuple[tuple[int, int], ...]:
    return ORTHO + DIAG if spec.diagonal else ORTHO


def _pads(grid: list[str]) -> dict[tuple[int, int], tuple[int, int]]:
    seen: dict[str, list[tuple[int, int]]] = {}
    for r, row in enumerate(grid):
        for c, ch in enumerate(row):
            if ch.isdigit():
                seen.setdefault(ch, []).append((r, c))
    pairs: dict[tuple[int, int], tuple[int, int]] = {}
    for cells in seen.values():
        if len(cells) == 2:
            pairs[cells[0]], pairs[cells[1]] = cells[1], cells[0]
    return pairs


def _enter(spec: GridSpec, ch: str, keys: int, broken: int) -> tuple[int, int, int] | None:
    """(cost, keys, breaks) for stepping onto a cell, or None when not allowed."""
    if ch == "#":
        if "breaks" in spec.twists and broken < spec.break_limit:
            return spec.break_cost, keys, broken + 1
        return None
    if "keys" in spec.twists and ch in KEYS.upper() and not keys >> KEYS.index(ch.lower()) & 1:
        return None
    if "keys" in spec.twists and ch in KEYS:
        keys |= 1 << KEYS.index(ch)
    return spec.terrain.get(ch, 1), keys, broken


def _moves(spec: GridSpec, grid: list[str], state: State) -> list[tuple[int, State]]:
    r, c, keys, broken, last = state
    here = grid[r][c]
    dirs = _directions(spec)
    allowed = range(len(dirs))
    if "oneway" in spec.twists and here in ARROWS:
        allowed = [dirs.index(ARROWS[here])]
    out: list[tuple[int, State]] = []
    for d in allowed:
        nr, nc = r + dirs[d][0], c + dirs[d][1]
        if not (0 <= nr < len(grid) and 0 <= nc < len(grid[0])):
            continue
        step = _enter(spec, grid[nr][nc], keys, broken)
        if step is None:
            continue
        cost = step[0] + (spec.diag_extra if d >= 4 else 0)
        if "turns" in spec.twists and last >= 0 and last != d:
            cost += spec.turn_cost
        out.append((cost, (nr, nc, step[1], step[2], d)))
    return out


def neighbours(spec: GridSpec, grid: list[str], pads: dict[tuple[int, int], tuple[int, int]],
               state: State) -> list[tuple[int, State]]:
    out = _moves(spec, grid, state)
    r, c, keys, broken, _ = state
    if "teleport" in spec.twists and (r, c) in pads:
        tr, tc = pads[(r, c)]
        out.append((spec.teleport_cost, (tr, tc, keys, broken, -1)))
    return out


def _find(grid: list[str], ch: str) -> tuple[int, int]:
    for r, row in enumerate(grid):
        if ch in row:
            return r, row.index(ch)
    return -1, -1


def reference(spec: GridSpec, x: JsonValue) -> JsonValue:
    grid = [str(row) for row in (x.get("grid", []) if isinstance(x, dict) else [])]
    start, goal = _find(grid, "S"), _find(grid, "G")
    pads = _pads(grid)
    first: State = (start[0], start[1], 0, 0, -1)
    best: dict[State, int] = {first: 0}
    heap: list[tuple[int, State]] = [(0, first)]
    while heap:
        cost, state = heapq.heappop(heap)
        if cost > best.get(state, cost):
            continue
        if state[:2] == goal:
            return cost
        for step, nxt in neighbours(spec, grid, pads, state):
            if cost + step < best.get(nxt, cost + step + 1):
                best[nxt] = cost + step
                heapq.heappush(heap, (cost + step, nxt))
    return -1


# ---------------------------------------------------------------- generation

def _place(cells: list[list[str]], rng: random.Random, symbol: str) -> None:
    free = [(r, c) for r, row in enumerate(cells) for c, ch in enumerate(row) if ch == "."]
    if free:
        r, c = rng.choice(free)
        row = cells[r]
        row[c] = symbol


def _random_grid(spec: GridSpec, rng: random.Random) -> list[str]:
    rows, cols = spec.size, spec.size + rng.randint(-1, 2)
    weights = {".": 6.0, "#": 2.5}
    weights.update({s: 1.0 for s in spec.terrain})
    symbols, w = list(weights), list(weights.values())
    cells = [[rng.choices(symbols, w)[0] for _ in range(cols)] for _ in range(rows)]
    cells_all = [(r, c) for r in range(rows) for c in range(cols)]
    start = rng.choice(cells_all)
    far = [p for p in cells_all if abs(p[0] - start[0]) + abs(p[1] - start[1]) >= spec.size // 2 + 1]
    goal = rng.choice(far)
    cells[start[0]][start[1]], cells[goal[0]][goal[1]] = "S", "G"
    extras: list[str] = []
    if "keys" in spec.twists:
        extras += [f"{k}{k.upper()}" for k in KEYS[: spec.key_kinds]]
    if "teleport" in spec.twists:
        extras += [str(i) * 2 for i in range(1, 1 + spec.pad_pairs)]
    if "oneway" in spec.twists:
        extras += [rng.choice("^v<>") for _ in range(1 + spec.level // 2)]
    for item in extras:
        for symbol in item:
            _place(cells, rng, symbol)
    return ["".join(row) for row in cells]


def make_input(spec: GridSpec, rng: random.Random) -> JsonValue:
    allow_unreachable = rng.random() < 0.1
    grid = _random_grid(spec, rng)
    for _ in range(40):
        if allow_unreachable or reference(spec, {"grid": grid}) != -1:
            break
        grid = _random_grid(spec, rng)
    return {"grid": grid}


# ---------------------------------------------------------------- statement

def _letters(letters: str) -> str:
    return ", ".join(f"`{ch}`" for ch in letters)


def _twist_rules(spec: GridSpec) -> list[str]:
    keys = KEYS[: spec.key_kinds]
    rules: dict[str, str] = {
        "keys": f"Keys and doors: entering a key cell ({_letters(keys)}) picks that key up for good. A door "
                f"({_letters(keys.upper())}) can be entered only while holding the matching lower-case key.",
        "teleport": f"Teleporters: a digit cell whose digit appears exactly twice in the grid is a pad. While "
                    f"standing on a pad you may jump to the other pad with the same digit for cost "
                    f"{spec.teleport_cost}. A jump is not a move in any direction.",
        "oneway": "One-way cells: from an arrow cell (`^` up, `v` down, `<` left, `>` right) the only "
                  "allowed move is one step in the arrow's direction. Entering it is unrestricted.",
        "breaks": f"Breaking walls: up to {spec.break_limit} times per path you may step onto a `#` cell; "
                  f"each such step costs {spec.break_cost} instead of being forbidden. Stepping onto a "
                  "`#` again counts again.",
        "turns": f"Turning: a move whose direction differs from the direction of the previous move costs "
                 f"{spec.turn_cost} extra. The first move, and the first move after a teleport jump, "
                 "has no turning cost.",
    }
    return [f"- {rules[t]}" for t in TWISTS if t in spec.twists]


def describe(spec: GridSpec) -> str:
    moves = ("8 directions (also diagonal; a diagonal move ignores the cells beside it)"
             if spec.diagonal else "4 directions (up, down, left, right)")
    terrain = ", ".join(f"`{s}` costs {c}" for s, c in sorted(spec.terrain.items()))
    diag = (f" A diagonal move costs {spec.diag_extra} more than that." if spec.diagonal and spec.diag_extra
            else "")
    special = ("arrows, " if "oneway" in spec.twists else "") + ("digits, " if "teleport" in spec.twists else "")
    special += "keys and doors, " if "keys" in spec.twists else ""
    lines = [
        "`x` is an object `{\"grid\": [row, ...]}`: rows are strings of equal length. `S` is the start, "
        "`G` the goal (each appears once), `#` is a wall that cannot be entered"
        + (" (except by breaking, below)" if "breaks" in spec.twists else "")
        + ". Any other cell is open.",
        "",
        f"Moves: one step in {moves}, staying inside the grid. The cost of a step is the cost of the cell "
        f"stepped onto: {terrain}; every other open cell ({special}`.`, `S`, `G`) costs 1.{diag}",
    ]
    lines += [""] + _twist_rules(spec) if spec.twists else []
    lines += ["", "Return the minimum total cost of a path from S to G as a JSON integer, or -1 if G cannot "
              "be reached."]
    return "\n".join(lines)


def difficulty(spec: GridSpec) -> float:
    sizes = len(spec.terrain) + spec.key_kinds + spec.pad_pairs + spec.break_limit
    return spec.size + 3.0 * len(spec.twists) + sizes + (1 if spec.diagonal else 0)


FAMILY: FamilyDef[GridSpec] = FamilyDef(
    name="graph_search",
    title="Grid search with invented movement rules",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    top_level=TOP_LEVEL,
)
