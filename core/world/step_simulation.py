"""Family step_simulation: simulate a cellular automaton whose rules are invented per seed.

Per seed: the rule list (each rule: which cells it applies to, which neighbour
count it reads, the target state, and maybe an exception), the neighbourhood
(4 or 8 cells) and the boundary (wrap, dead or mirror). Rules are tried in
order and the first that applies wins. Levels add structure, not size: one
more rule every three levels, one more state every four, exceptions from level
6, a two-phase checkerboard update from level 9, a memory (cells that just
changed are held for one step) from level 12 and two alternating rule lists
from level 15. Grids and step counts stop growing early; past level 30 the
grid grows again, one row and column every GRID_EVERY levels, only so that
every one of the ever more rules still fires on typical grids.
"""

from __future__ import annotations

import random
from collections import Counter
from dataclasses import dataclass, replace

from core.world.engine import PROBED_TO, PROVEN_TOP, FamilyDef, GenerationError, JsonValue

ORTHO = ((-1, 0), (1, 0), (0, -1), (0, 1))
MOORE = ORTHO + ((-1, -1), (-1, 1), (1, -1), (1, 1))
BOUNDARIES = ("wrap", "dead", "mirror")
TIERS = {"exceptions": 6, "checkerboard": 9, "refractory": 12, "alternate": 15}
MAX_STATES = 6
MAX_SIZE = 8  # up to PROVEN_TOP
GRID_EVERY = 8  # past PROVEN_TOP the grid side grows by one every this many levels
MAX_STEPS = 6
PROBES = 6
MIN_FIRES = 2  # probes on which every rule must fire, and every exception and the memory must bite
MAX_DRAWS = 200
REPAIR_ROUNDS = 10

type Log = Counter[tuple[str, ...]] | None


@dataclass(frozen=True)
class CellRule:
    """A cell (in state `source`, or any state when None) whose count of neighbours in state `counted` is
    in `counts` becomes `target`, unless at least unless[1] neighbours are in state unless[0]."""

    source: int | None
    counted: int
    counts: frozenset[int]
    target: int
    unless: tuple[int, int] | None


@dataclass(frozen=True)
class CellSpec:
    level: int
    states: int
    rules: tuple[CellRule, ...]
    alternate: tuple[CellRule, ...]  # used on even-numbered steps when not empty
    moore: bool
    boundary: str
    checkerboard: bool
    refractory: bool
    size: int
    max_steps: int

    def all_rules(self) -> tuple[CellRule, ...]:
        return self.rules + self.alternate

    def structure(self) -> int:
        """States, rules, exceptions and mechanisms (checkerboard, memory, alternation)."""
        exceptions = sum(1 for rule in self.all_rules() if rule.unless)
        flags = sum([self.checkerboard, self.refractory, bool(self.alternate)])
        return self.states + len(self.all_rules()) + exceptions + flags


def rule_count(level: int) -> int:
    return 2 + level // 3


def state_count(level: int) -> int:
    return min(MAX_STATES, 2 + level // 4)


def grid_size(level: int) -> int:
    """The side of a grid: 4 + level // 2 up to MAX_SIZE, then one more every GRID_EVERY levels past PROVEN_TOP."""
    return min(MAX_SIZE, 4 + level // 2) + max(0, level - PROVEN_TOP) // GRID_EVERY


def exception_count(level: int) -> int:
    return 0 if level < TIERS["exceptions"] else 1 + (level - TIERS["exceptions"]) // 5


# ---------------------------------------------------------------- generation

def _neighbours(moore: bool) -> int:
    return 8 if moore else 4


def _rule(rng: random.Random, states: int, moore: bool, with_unless: bool) -> CellRule:
    n = _neighbours(moore)
    source = None if rng.random() < 0.2 else rng.randrange(states)
    target = rng.choice([s for s in range(states) if s != source])
    counts = frozenset(rng.sample(range(0, n + 1), rng.randint(1, n // 2 + 1)))
    unless = (rng.randrange(states), rng.randint(1, 3)) if with_unless else None
    return CellRule(source, rng.randrange(states), counts, target, unless)


def _rule_list(rng: random.Random, level: int, states: int, moore: bool) -> list[CellRule]:
    total = rule_count(level)
    flagged = set(rng.sample(range(total), min(total, exception_count(level))))
    return [_rule(rng, states, moore, i in flagged) for i in range(total)]


def _draw_spec(rng: random.Random, level: int) -> CellSpec:
    moore = rng.random() < 0.6
    states = state_count(level)
    rules = _rule_list(rng, level, states, moore)
    split = (len(rules) + 1) // 2 if level >= TIERS["alternate"] else len(rules)
    return CellSpec(
        level=level, states=states, rules=tuple(rules[:split]), alternate=tuple(rules[split:]), moore=moore,
        boundary=rng.choice(BOUNDARIES), checkerboard=level >= TIERS["checkerboard"],
        refractory=level >= TIERS["refractory"], size=grid_size(level),
        max_steps=min(MAX_STEPS, 1 + level),
    )


def build_spec(rng: random.Random, level: int) -> CellSpec:
    """Until every rule fires, every exception and the memory bite, and boundary, neighbourhood and
    update order all change typical outcomes. Quiet rules are redrawn in place first."""
    for _ in range(MAX_DRAWS):
        spec = _draw_spec(rng, level)
        for _ in range(REPAIR_ROUNDS):
            quiet = _quiet_rules(spec)
            if not quiet:
                break
            spec = _redrawn(rng, spec, quiet)
        if not quiet and _variants_matter(spec):
            return spec
    raise GenerationError(
        f"step_simulation found no spec at level {level} whose every rule matters in {MAX_DRAWS} draws. "
        "This is a World bug: loosen MIN_FIRES or widen the grids."
    )


def _redrawn(rng: random.Random, spec: CellSpec, quiet: set[int]) -> CellSpec:
    rules = list(spec.all_rules())
    for i in quiet:
        rules[i] = _rule(rng, spec.states, spec.moore, rules[i].unless is not None)
    split = len(spec.rules)
    return replace(spec, rules=tuple(rules[:split]), alternate=tuple(rules[split:]))


def _probe_runs(spec: CellSpec) -> tuple[list[JsonValue], list[JsonValue], Counter[tuple[str, ...]]]:
    probe = random.Random(spec.level * 977)
    inputs = [make_input(spec, probe) for _ in range(PROBES)]
    fired: Counter[tuple[str, ...]] = Counter()
    outputs = []
    for x in inputs:
        seen: Counter[tuple[str, ...]] = Counter()
        outputs.append(_run(spec, x, seen))
        fired.update(seen.keys())
    return inputs, outputs, fired


def _quiet_rules(spec: CellSpec) -> set[int]:
    """Indices (into all_rules) of rules that rarely fire, or whose exception rarely bites; all rules if the
    memory never holds a cell."""
    _, _, fired = _probe_runs(spec)
    quiet = {i for i, rule in enumerate(spec.all_rules())
             if fired[("fire", str(i))] < MIN_FIRES or (rule.unless and fired[("unless", str(i))] < MIN_FIRES)}
    if spec.refractory and fired[("held",)] < MIN_FIRES:
        quiet |= set(range(len(spec.all_rules())))
    return quiet


def _variants(spec: CellSpec) -> list[CellSpec]:
    out = [replace(spec, boundary=b) for b in BOUNDARIES if b != spec.boundary]
    out.append(replace(spec, moore=not spec.moore))
    if spec.checkerboard:
        out.append(replace(spec, checkerboard=False))
    if spec.alternate:
        out.append(replace(spec, rules=spec.all_rules(), alternate=()))
    return out


def _variants_matter(spec: CellSpec) -> bool:
    inputs, full, _ = _probe_runs(spec)
    if sum(1 for x, out in zip(inputs, full, strict=True) if out != x["grid"]) * 4 < len(inputs) * 3:  # type: ignore[index]
        return False
    for variant in _variants(spec):
        differing = sum(1 for x, out in zip(inputs, full, strict=True) if reference(variant, x) != out)
        if differing * 3 < len(inputs):
            return False
    return True


# ---------------------------------------------------------------- reference

def _position(spec: CellSpec, rows: int, cols: int, r: int, c: int) -> int:
    """Flat index of a neighbour position; rows * cols is a sentinel cell that is always 0."""
    if 0 <= r < rows and 0 <= c < cols:
        return r * cols + c
    if spec.boundary == "wrap":
        return (r % rows) * cols + c % cols
    if spec.boundary == "mirror":
        return min(max(r, 0), rows - 1) * cols + min(max(c, 0), cols - 1)
    return rows * cols


def _neighbour_table(spec: CellSpec, rows: int, cols: int) -> list[tuple[int, ...]]:
    offsets = MOORE if spec.moore else ORTHO
    return [tuple(_position(spec, rows, cols, r + dr, c + dc) for dr, dc in offsets)
            for r in range(rows) for c in range(cols)]


def _note(log: Log, *key: str) -> None:
    if log is not None:
        log[key] += 1


def _next_state(rules: tuple[CellRule, ...], offset: int, me: int, counts: list[int], log: Log) -> int:
    """The first rule that applies sets the state; none applying keeps it. `offset` indexes rules for the log."""
    for i, rule in enumerate(rules):
        if (rule.source is not None and rule.source != me) or counts[rule.counted] not in rule.counts:
            continue
        if rule.unless and counts[rule.unless[0]] >= rule.unless[1]:
            if rule.target != me:
                _note(log, "unless", str(offset + i))
            continue
        if rule.target != me:
            _note(log, "fire", str(offset + i))
        return rule.target
    return me


@dataclass
class _Grid:
    cells: list[int]  # row-major, plus one sentinel 0 at the end
    changed: list[bool]  # which cells changed during the previous step
    cols: int
    around: list[tuple[int, ...]]  # neighbour indices of every real cell


def _phase(spec: CellSpec, grid: _Grid, use_alternate: bool, parity: int | None, log: Log) -> list[int]:
    out = grid.cells[:]
    rules, offset = (spec.alternate, len(spec.rules)) if use_alternate else (spec.rules, 0)
    for index, around in enumerate(grid.around):
        if parity is not None and (index // grid.cols + index % grid.cols) % 2 != parity:
            continue
        counts = [0] * spec.states
        for j in around:
            counts[grid.cells[j]] += 1
        new = _next_state(rules, offset, grid.cells[index], counts, log)
        if spec.refractory and grid.changed[index] and new != grid.cells[index]:
            _note(log, "held")
            new = grid.cells[index]
        out[index] = new
    return out


def _step(spec: CellSpec, grid: _Grid, number: int, log: Log) -> _Grid:
    use_alternate = bool(spec.alternate) and number % 2 == 0
    before = grid.cells
    for parity in ((0, 1) if spec.checkerboard else (None,)):
        grid = replace(grid, cells=_phase(spec, grid, use_alternate, parity, log))
    return replace(grid, changed=[a != b for a, b in zip(before, grid.cells, strict=True)])


def simulate(spec: CellSpec, grid: list[list[int]], steps: int, log: Log = None) -> list[list[int]]:
    rows, cols = len(grid), len(grid[0])
    state = _Grid([v for row in grid for v in row] + [0], [False] * (rows * cols + 1), cols,
                  _neighbour_table(spec, rows, cols))
    for number in range(1, steps + 1):
        state = _step(spec, state, number, log)
    return [state.cells[r * cols:(r + 1) * cols] for r in range(rows)]


def _run(spec: CellSpec, x: JsonValue, log: Log) -> JsonValue:
    data = x if isinstance(x, dict) else {}
    grid = [[int(ch) for ch in str(row)] for row in data.get("grid", [])]  # type: ignore[union-attr]
    if not grid:
        return []
    final = simulate(spec, grid, int(data.get("steps", 0)), log)  # type: ignore[arg-type]
    return ["".join(str(v) for v in row) for row in final]


def reference(spec: CellSpec, x: JsonValue) -> JsonValue:
    return _run(spec, x, None)


# ---------------------------------------------------------------- inputs and statement

def make_input(spec: CellSpec, rng: random.Random) -> JsonValue:
    rows, cols = spec.size, spec.size + rng.randint(0, 2)
    density = rng.uniform(0.25, 0.6)
    grid = ["".join(str(rng.randrange(1, spec.states)) if rng.random() < density else "0" for _ in range(cols))
            for _ in range(rows)]
    return {"grid": grid, "steps": rng.randint(1, spec.max_steps)}


def _sets(values: frozenset[int]) -> str:
    return "{" + ", ".join(str(v) for v in sorted(values)) + "}"


def _rule_text(index: int, rule: CellRule) -> str:
    who = "Any cell" if rule.source is None else f"A cell in state {rule.source}"
    text = (f"{index}. {who} whose number of neighbours in state {rule.counted} is in {_sets(rule.counts)} "
            f"becomes {rule.target}")
    if rule.unless:
        text += f", unless at least {rule.unless[1]} of its neighbours are in state {rule.unless[0]} (then this rule does not apply)"
    return text + "."


def _rules_text(spec: CellSpec) -> list[str]:
    lines = ["Rules, checked from the top for each cell; the first rule that applies gives the cell's next state, "
             "and a cell to which no rule applies keeps its state:"]
    if not spec.alternate:
        return lines + [_rule_text(i, rule) for i, rule in enumerate(spec.rules, start=1)]
    lines.append("On odd-numbered steps (the 1st, 3rd, ...) use list A; on even-numbered steps use list B.")
    lines += ["List A:"] + [_rule_text(i, rule) for i, rule in enumerate(spec.rules, start=1)]
    return lines + ["List B:"] + [_rule_text(i, rule) for i, rule in enumerate(spec.alternate, start=1)]


def _order_text(spec: CellSpec) -> str:
    order = ("Each step has two phases. Phase 1 updates every cell with (row + column) even, using the grid as it "
             "was before the step. Phase 2 then updates every cell with (row + column) odd, using the grid as "
             "it is after phase 1." if spec.checkerboard else
             "All cells update at the same time: each new value depends only on the grid before the step.")
    if spec.refractory:
        order += (" Memory: a cell whose state changed during the previous step (in either phase) keeps its state "
                  "throughout this step, whatever the rules say. In the first step no cell is held.")
    return order


def describe(spec: CellSpec) -> str:
    hood = ("the 8 surrounding cells (orthogonal and diagonal)" if spec.moore
            else "the 4 orthogonally adjacent cells (up, down, left, right)")
    boundary = {
        "wrap": "The grid wraps around: row -1 is the last row, column -1 the last column, and so on.",
        "dead": "Positions outside the grid count as cells in state 0.",
        "mirror": "A position outside the grid takes the value of the nearest cell inside it (clamp the row and "
                  "the column into range separately).",
    }[spec.boundary]
    return "\n".join([
        "`x` is `{\"grid\": [row, ...], \"steps\": n}`: rows are equal-length strings of digits, one digit per "
        f"cell, each a state from 0 to {spec.states - 1}. Run n steps and return the final grid in the same format "
        "(a JSON list of strings).",
        "",
        f"Neighbours of a cell: {hood}. {boundary} A neighbour count counts positions, so with the wrap or mirror "
        "boundary one cell may be counted more than once.",
        "",
        *_rules_text(spec),
        "",
        f"Update order: {_order_text(spec)}",
    ])


def mechanisms(spec: CellSpec) -> frozenset[str]:
    """Which rule mechanisms the spec uses beyond a plain two-state rule list."""
    found = {"rules"}
    found |= {"multistate"} if spec.states > 2 else set()
    found |= {"exceptions"} if any(rule.unless for rule in spec.all_rules()) else set()
    found |= {name for name, on in (("checkerboard", spec.checkerboard), ("refractory", spec.refractory),
                                    ("alternate", bool(spec.alternate))) if on}
    return frozenset(found)


def difficulty(spec: CellSpec) -> float:
    return 2.0 * spec.structure() + spec.max_steps + spec.size / 2


FAMILY: FamilyDef[CellSpec] = FamilyDef(
    name="step_simulation",
    title="Step simulation of invented rules",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    top_level=PROBED_TO,  # proven: structure rises every 3 levels and the reference stays far inside the time limit
)
