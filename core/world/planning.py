"""Family planning: reach a goal in a generated domain of facts and actions, within a bound.

Per seed: the facts, the actions (preconditions and effects) and every rule
parameter. `x` gives the start state, the goal and the bound. Level unlocks
mechanisms every two levels (negative preconditions, conditional effects,
action costs, forbidden fact pairs, an energy budget, milestones, actions
locked until a key action was used), adds one action every three levels and tightens the bound to the
optimum from level 7.

Many plans can be right: the checker simulates the plan and accepts any valid
plan within the bound. The reference is an optimal plan from an exact search.
Costs, locks and forbidden pairs are picked from the domain's own
plans, and a domain is kept only when every stated rule changes the answer of
some problem; each hidden case set carries such a problem for every rule.
"""

from __future__ import annotations

import heapq
import random
from dataclasses import dataclass, replace
from functools import cached_property, lru_cache
from itertools import islice
from typing import Iterator

from core.world.common import Variant, drop_variants, steps_of_three, unlocked, without
from core.world.engine import (
    INVALID, WRONG_ANSWER, WRONG_TYPE, DialectHooks, FamilyDef, GenerationError, JsonValue, canonical,
)

SCHEDULE = (("base", 1), ("delete", 1), ("negative", 3), ("conditional", 5), ("cost", 7), ("forbidden", 9), ("energy", 11),
            ("milestones", 13), ("unlock", 15))
DROPPABLE = frozenset(name for name, _ in SCHEDULE) - {"base"}
NOUNS = ("gate", "lamp", "pump", "cart", "valve", "drum", "hatch", "crane", "kiln", "boat", "mill", "bell")
STATES = ("open", "lit", "full", "ready", "loaded", "hot", "set", "clean")
VERBS = ("pull", "push", "turn", "lift", "fill", "light", "drain", "crank", "load", "seal", "ring", "wind", "tip",
         "sweep", "heat", "cool")
FACTS = 6
ALL_FACTS = (1 << FACTS) - 1
MAX_EXPANSIONS = 40000
DOMAIN_DRAWS = 80
BUILD_STARTS = 8
TUNE_TRIES = 6
TUNED = frozenset({"cost", "unlock", "forbidden"})
RULE_MARKS = {"base": "makes true", "delete": "makes false", "negative": "requires false", "conditional": "was true just before",
              "cost": "`cost`", "forbidden": "never be true together", "energy": "energy",
              "milestones": "`milestones`", "unlock": "only after"}

type State = tuple[int, int, int, int]  # facts, energy, milestones reached, key actions used
type Sampled = tuple[int, list[int], list[int]]  # start, plan, fact sets after each action


@dataclass(frozen=True)
class Action:
    name: str
    pre: int  # bit masks over the facts
    neg: int
    add: int
    remove: int
    cond: tuple[int, int, int]  # (when mask, extra add, extra remove); (0, 0, 0) for none
    cost: int
    energy: int  # energy used (negative restores)
    key: int  # index of the action that must have been used first; -1 for none


@dataclass(frozen=True)
class PlanSpec:
    level: int
    mechanisms: frozenset[str]
    facts: tuple[str, ...]
    actions: tuple[Action, ...]
    forbidden: tuple[int, ...]  # masks of fact pairs that may never both hold
    energy_cap: int

    @cached_property
    def keys(self) -> int:
        """Mask of the actions that unlock others."""
        return sum(1 << a.key for a in self.actions if a.key >= 0)

    @cached_property
    def sizes(self) -> tuple[int, ...]:
        """What each action adds to a plan's size: its cost under the cost rule, else 1."""
        return tuple(a.cost if "cost" in self.mechanisms else 1 for a in self.actions)

    def structure(self) -> int:
        """Mechanisms plus actions."""
        return len(self.mechanisms) + len(self.actions)


@dataclass(frozen=True)
class Problem:
    start: int
    goal: int
    goal_off: int
    energy: int
    milestones: int
    bound: int


def slack(level: int) -> int:
    """How far above the optimum the bound sits: 2 at levels 1 to 3, 1 at 4 to 6, 0 from 7 (when costs arrive)."""
    return max(0, 2 - (level - 1) // 3)


# ---------------------------------------------------------------- domain generation

def _bits(rng: random.Random, pool: list[int], low: int, high: int) -> int:
    mask = 0
    for i in rng.sample(pool, min(len(pool), rng.randint(low, high))):
        mask |= 1 << i
    return mask


def _free(used: int) -> list[int]:
    return [i for i in range(FACTS) if not used >> i & 1]


def _condition(rng: random.Random, used: int) -> tuple[int, int, int]:
    """A conditional effect on facts the action neither requires, forbids nor changes."""
    free = _free(used)
    if len(free) < 2:
        return 0, 0, 0
    when, extra = rng.sample(free, 2)
    return (1 << when, 1 << extra, 0) if rng.random() < 0.6 else (1 << when, 0, 1 << extra)


def _action(rng: random.Random, name: str, m: frozenset[str]) -> Action:
    pre = _bits(rng, list(range(FACTS)), 0, 2)
    add = _bits(rng, _free(pre), 1, 2)
    remove = _bits(rng, _free(add), 0, 1)
    neg = _bits(rng, _free(pre | add | remove), 0, 1) if "negative" in m else 0
    cond = _condition(rng, pre | neg | add | remove) if "conditional" in m and rng.random() < 0.6 else (0, 0, 0)
    return Action(name, pre, neg, add, remove, cond, 1, rng.choice((1, 2, 2)) if "energy" in m else 0, -1)


def _forced(rng: random.Random, a: Action, index: int, m: frozenset[str]) -> Action:
    """Action 0 always has a negative precondition, action 1 a conditional effect, action 2 restores energy
    and needs nothing."""
    if index == 0 and "negative" in m and not a.neg:
        return replace(a, neg=1 << rng.choice(_free(a.pre | a.add | a.remove)))
    if index == 1 and "conditional" in m and not a.cond[0]:
        return replace(a, remove=0, cond=_condition(rng, a.pre | a.neg | a.add))
    if index == 2 and "energy" in m:
        return replace(a, pre=0, neg=0, energy=-3)  # a restore that is always usable
    return a


def _sample_plans(spec: PlanSpec, rng: random.Random) -> list[Sampled]:
    """Optimal plans to every reachable goal from a few random starts."""
    out: list[Sampled] = []
    for _ in range(3):
        start = rng.getrandbits(FACTS)
        for plan in first_plans(spec, _probe(spec, start, 3)).values():
            out.append((start, plan, states_on(spec, start, 3, plan)))
    return out


def _forbidden_pairs(rng: random.Random, plans: list[Sampled]) -> list[int]:
    """Pairs of facts that are both true midway through some plan, never both at its start, shuffled."""
    pairs = sorted({1 << a | 1 << b for start, _, states in plans for facts in states[:-1]
                    for a in range(FACTS) for b in range(a + 1, FACTS)
                    if facts >> a & 1 and facts >> b & 1 and not (start >> a & 1 and start >> b & 1)})
    rng.shuffle(pairs)
    return pairs or [3, 12]


def _draw_domain(rng: random.Random, level: int) -> PlanSpec | None:
    """Random actions; then, chosen from the domain's own plans, the costly action, the lock and the bans.
    None when no candidate keeps every rule set so far changing some answer."""
    m = unlocked(SCHEDULE, level)
    facts = tuple(f"{n}_{s}" for n, s in zip(rng.sample(NOUNS, FACTS), rng.choices(STATES, k=FACTS), strict=True))
    count = 4 + steps_of_three(level)
    names = rng.sample(VERBS, min(len(VERBS), count))
    actions = tuple(_forced(rng, _action(rng, names[i], m), i, m) for i in range(count))
    spec: PlanSpec | None = PlanSpec(level, m - TUNED, facts, actions, (), rng.randint(4, 6))
    if not _all_bite(spec, [], ""):  # type: ignore[arg-type]
        return None
    for rule in (r for r in ("cost", "unlock", "forbidden") if r in m):
        plans = _sample_plans(spec, rng)  # type: ignore[arg-type]
        starts = list(dict.fromkeys(start for start, _, _ in plans))
        spec = next((o for o in _options(spec, rule, plans, rng) if _all_bite(o, starts, rule)), None)  # type: ignore[arg-type]
        if spec is None:
            return None
    return spec


def _options(spec: PlanSpec, rule: str, plans: list[Sampled], rng: random.Random) -> list[PlanSpec]:
    """Candidate settings of one tuned rule, the likeliest to matter first."""
    count, m = len(spec.actions), spec.mechanisms | {rule}
    if rule == "cost":
        base = [rng.choice((1, 1, 2)) for _ in range(count)]
        return [replace(spec, mechanisms=m, actions=tuple(replace(a, cost=6 if i == heavy else base[i])
                                                          for i, a in enumerate(spec.actions)))
                for heavy in _by_use(plans)[:TUNE_TRIES]]
    if rule == "unlock":
        pairs = [(locked, key) for locked in _by_use(plans)[:2] for key in rng.sample(range(count), count)
                 if key != locked]
        return [replace(spec, mechanisms=m, actions=tuple(replace(a, key=key if i == locked else -1)
                                                          for i, a in enumerate(spec.actions)))
                for locked, key in pairs[:2 * TUNE_TRIES]]
    pairs = _forbidden_pairs(rng, plans)
    return [replace(spec, mechanisms=m, forbidden=(pair, rng.choice(pairs))) for pair in pairs[:TUNE_TRIES]]


def _all_bite(spec: PlanSpec, first: list[int], newest: str) -> bool:
    """Every rule changes the answer of some problem, trying the starts in `first` before random ones. The rule
    `newest` is checked first, as it is the likeliest to fail."""
    probe = random.Random(spec.level)
    variants = sorted(rule_variants(spec), key=lambda labelled: labelled[0] != newest)
    return all(_bite(spec, variant, probe, BUILD_STARTS, first) is not None for _, variant in variants)


def _by_use(plans: list[Sampled]) -> list[int]:
    """Action indices, most used in the plans first."""
    counts: dict[int, int] = {}
    for _, plan, _ in plans:
        for i in plan:
            counts[i] = counts.get(i, 0) + 1
    return sorted(counts, key=lambda i: -counts[i]) or [0]


def build_spec(rng: random.Random, level: int) -> PlanSpec:
    """Redraw the domain until every stated rule changes the answer of some problem."""
    for _ in range(DOMAIN_DRAWS):
        spec = _draw_domain(rng, level)
        if spec is not None:
            return spec
    raise GenerationError(
        f"planning found no domain at level {level} where every rule matters in {DOMAIN_DRAWS} draws. This is a "
        "World bug: give the action generator more room."
    )


# ---------------------------------------------------------------- semantics

def _mask(spec: PlanSpec, names: object) -> int:
    index = {f: i for i, f in enumerate(spec.facts)}
    return sum(1 << index[str(n)] for n in names) if isinstance(names, list) else 0


def problem(spec: PlanSpec, x: JsonValue) -> Problem:
    """The problem as this spec reads it: fields of rules it does not know are ignored."""
    data = x if isinstance(x, dict) else {}
    m = spec.mechanisms
    energy = int(data.get("energy", 0)) if "energy" in m else 0  # type: ignore[arg-type]
    marks = _mask(spec, data.get("milestones", [])) if "milestones" in m else 0
    goal_off = _mask(spec, data.get("goal_false")) if "negative" in m else 0
    return Problem(_mask(spec, data.get("start")), _mask(spec, data.get("goal")), goal_off, energy, marks,
                   int(data.get("bound", 0)))  # type: ignore[arg-type]


def _allowed(spec: PlanSpec, facts: int) -> bool:
    return "forbidden" not in spec.mechanisms or all(facts & pair != pair for pair in spec.forbidden)


def step(spec: PlanSpec, prob: Problem, state: State, index: int) -> State | None:
    """The state after action `index`, or None when it cannot be applied here."""
    a, (facts, energy, seen, used) = spec.actions[index], state
    m = spec.mechanisms
    if facts & a.pre != a.pre or ("negative" in m and facts & a.neg):
        return None
    if ("unlock" in m and a.key >= 0 and not used >> a.key & 1) or ("energy" in m and energy < a.energy):
        return None
    after = (facts | a.add) & ~(a.remove if "delete" in m else 0)
    if "conditional" in m and a.cond[0] and facts & a.cond[0] == a.cond[0]:
        after = (after | a.cond[1]) & ~a.cond[2]
    if not _allowed(spec, after):
        return None
    energy = min(spec.energy_cap, energy - a.energy) if "energy" in m else energy
    if "unlock" in m:
        used |= 1 << index & spec.keys
    return after, energy, seen | (after & prob.milestones), used


def done(prob: Problem, state: State) -> bool:
    facts, _, seen, _ = state
    return facts & prob.goal == prob.goal and not facts & prob.goal_off and seen == prob.milestones


def initial(prob: Problem) -> State:
    return prob.start, prob.energy, prob.start & prob.milestones, 0


def plan_cost(spec: PlanSpec, prob: Problem, plan: list[int]) -> int | None:
    """Size of a plan that is valid and reaches the goal, else None."""
    state: State | None = initial(prob)
    total = 0
    for index in plan:
        state = step(spec, prob, state, index)  # type: ignore[arg-type]
        if state is None:
            return None
        total += spec.sizes[index]
    return total if done(prob, state) else None  # type: ignore[arg-type]


# ---------------------------------------------------------------- optimal search

type Parents = dict[State, tuple[State, int] | None]


def _settled(spec: PlanSpec, prob: Problem) -> Iterator[tuple[State, Parents]]:
    """States in the order uniform-cost search settles them, with the parent links (final for settled states)."""
    start = initial(prob)
    frontier: list[tuple[int, int, State]] = [(0, 0, start)]
    parent: Parents = {start: None}
    best = {start: 0}
    tick = 0
    while frontier and tick < MAX_EXPANSIONS:
        cost, _, state = heapq.heappop(frontier)
        if cost > best[state]:
            continue
        yield state, parent
        for index, size in enumerate(spec.sizes):
            nxt = step(spec, prob, state, index)
            new = cost + size
            if nxt is not None and new < best.get(nxt, new + 1):
                best[nxt], parent[nxt] = new, (state, index)
                tick += 1
                heapq.heappush(frontier, (new, tick, nxt))


def _unwind(parent: Parents, state: State) -> list[int]:
    plan: list[int] = []
    link = parent[state]
    while link is not None:
        state, index = link
        plan.append(index)
        link = parent[state]
    return plan[::-1]


@lru_cache(maxsize=4096)
def _cached_plan(spec: PlanSpec, x_text: str, prob: Problem) -> tuple[int, ...] | None:
    found = next((_unwind(parent, state) for state, parent in _settled(spec, prob) if done(prob, state)), None)
    return tuple(found) if found is not None else None


def optimal_plan(spec: PlanSpec, x: JsonValue) -> list[int] | None:
    """The cheapest plan (fewest actions without the cost rule), or None."""
    found = _cached_plan(spec, canonical(x), problem(spec, x))
    return list(found) if found is not None else None


def reference(spec: PlanSpec, x: JsonValue) -> JsonValue:
    found = optimal_plan(spec, x)
    return [spec.actions[i].name for i in found] if found is not None else []


def check(spec: PlanSpec, x: JsonValue, expected: JsonValue, got: JsonValue) -> str | None:
    if not isinstance(got, list) or not all(isinstance(n, str) for n in got):
        return WRONG_TYPE
    index = {a.name: i for i, a in enumerate(spec.actions)}
    if not all(n in index for n in got):
        return INVALID
    prob = problem(spec, x)
    cost = plan_cost(spec, prob, [index[str(n)] for n in got])
    if cost is None:
        return INVALID
    return None if cost <= prob.bound else WRONG_ANSWER


# ---------------------------------------------------------------- every plan from one start, in one sweep

def _subsets(mask: int) -> Iterator[int]:
    sub = mask
    while True:
        yield sub
        if sub == 0:
            return
        sub = (sub - 1) & mask


def _probe(spec: PlanSpec, start: int, energy: int) -> Problem:
    return Problem(start, 0, 0, energy if "energy" in spec.mechanisms else 0, 0, 0)


def first_plans(spec: PlanSpec, prob: Problem) -> dict[int, list[int]]:
    """For each goal fact set (exact once negative goals exist, else at least), the plan the search returns."""
    return dict(_first_plans(spec, prob))


@lru_cache(maxsize=1024)
def _first_plans(spec: PlanSpec, prob: Problem) -> dict[int, list[int]]:
    settled: dict[int, State] = {}
    parent: Parents = {}
    for state, parent in _settled(spec, prob):
        for key in ((state[0],) if "negative" in spec.mechanisms else _subsets(state[0])):
            settled.setdefault(key, state)
    return {key: _unwind(parent, state) for key, state in settled.items()}


def states_on(spec: PlanSpec, start: int, energy: int, plan: list[int]) -> list[int]:
    """The fact sets after each action of the plan under `spec`'s rules (stopping where it becomes invalid)."""
    prob = _probe(spec, start, energy)
    state: State | None = initial(prob)
    out = []
    for index in plan:
        state = step(spec, prob, state, index)  # type: ignore[arg-type]
        if state is None:
            break
        out.append(state[0])
    return out


# ---------------------------------------------------------------- variants and witnesses

def rule_variants(spec: PlanSpec) -> list[Variant[PlanSpec]]:
    return drop_variants(spec, DROPPABLE)


def witnesses(spec: PlanSpec, rng: random.Random) -> list[JsonValue]:
    """For every misreading, two problems on which the misreading's plan fails (two, as the engine drops one that
    equals a shown example). Every start and energy is tried, so the problem build_spec found is among them."""
    out: list[JsonValue] = []
    for _, variant in rule_variants(spec):
        found = list(islice(_bites(spec, variant, rng, starts=1 << FACTS, first=(), every_energy=True), 2))
        out += found or [make_input(spec, rng)]
    return out


def _bite(spec: PlanSpec, variant: PlanSpec, rng: random.Random, starts: int,
          first: list[int] | tuple[()] = ()) -> JsonValue | None:
    """A problem on which the misreading's plan is invalid or too large, or None."""
    return next(_bites(spec, variant, rng, starts=starts, first=first, every_energy=False), None)


def _bites(spec: PlanSpec, variant: PlanSpec, rng: random.Random, *, starts: int, first: list[int] | tuple[()],
           every_energy: bool) -> Iterator[JsonValue]:
    """Problems on which the misreading's plan fails, at most one per start: the starts in `first`, then up to
    `starts` random ones, each with one random energy or (`every_energy`) with each energy in turn."""
    order = [s for s in range(1 << FACTS) if _allowed(spec, s)]
    rng.shuffle(order)
    for start in [s for s in first if _allowed(spec, s)] + order[:starts]:
        energies = rng.sample((1, 2, 3), 3) if every_energy and "energy" in spec.mechanisms else [rng.randint(1, 3)]
        found = next((x for x in (_bite_from(spec, variant, rng, start, e) for e in energies) if x is not None), None)
        if found is not None:
            yield found


def _bite_from(spec: PlanSpec, variant: PlanSpec, rng: random.Random, start: int, energy: int) -> JsonValue | None:
    mine = first_plans(spec, _probe(spec, start, energy))
    theirs = first_plans(variant, _probe(variant, start, energy))
    marks = "milestones" in spec.mechanisms - variant.mechanisms
    targets = sorted(set(mine) - {start})
    rng.shuffle(targets)
    for end in targets:
        plan = theirs.get(end, [])
        passed = start
        for facts in states_on(variant, start, energy, plan):
            passed |= facts
        avoided = rng.sample(_names(spec, ~passed & ALL_FACTS), FACTS - bin(passed).count("1")) if marks else [""]
        for mark in avoided:
            x = _instance(spec, start, energy, end, marks=[mark] if mark else [], best=None if marks else mine[end])
            cost = plan_cost(spec, problem(spec, x), plan) if x is not None else 0
            if x is not None and (cost is None or cost > int(x["bound"])):  # type: ignore[call-overload]
                return x
    return None


def mechanisms(spec: PlanSpec) -> frozenset[str]:
    return spec.mechanisms


def blind(spec: PlanSpec, unknown: frozenset[str]) -> PlanSpec:
    return without(spec, unknown)


# ---------------------------------------------------------------- inputs

def _names(spec: PlanSpec, mask: int) -> list[str]:
    return [f for i, f in enumerate(spec.facts) if mask >> i & 1]


def _walk(spec: PlanSpec, rng: random.Random, prob: Problem) -> tuple[int, int]:
    """A random walk of valid actions: (final facts, facts true on the way)."""
    state = initial(prob)
    passed = 0
    for _ in range(rng.randint(3, 10)):
        options = [s for s in (step(spec, prob, state, i) for i in range(len(spec.actions))) if s is not None]
        if not options:
            break
        state = rng.choice(options)
        passed |= state[0]
    return state[0], passed


def _start(spec: PlanSpec, rng: random.Random) -> int:
    start = rng.getrandbits(FACTS)
    while not _allowed(spec, start):
        start = rng.getrandbits(FACTS)
    return start


def _instance(spec: PlanSpec, start: int, energy: int, end: int, *, marks: list[str],
              best: list[int] | None = None) -> JsonValue | None:
    """The problem of reaching `end` (every fact's value, once negative goals exist), or None if unsolvable.
    `best`, when given, is already known to be an optimal plan for it."""
    x: dict[str, JsonValue] = {"start": _names(spec, start), "goal": _names(spec, end)}
    if "negative" in spec.mechanisms:
        x["goal_false"] = _names(spec, ~end & ALL_FACTS)
    if "energy" in spec.mechanisms:
        x["energy"] = energy
    if "milestones" in spec.mechanisms:
        x["milestones"] = marks  # type: ignore[assignment]
    x["bound"] = 0
    found = best if best is not None else optimal_plan(spec, x)
    if not found:
        return None
    x["bound"] = (plan_cost(spec, problem(spec, x), found) or 0) + slack(spec.level)
    return x


def make_input(spec: PlanSpec, rng: random.Random) -> JsonValue:
    """The goal is the final state of a random walk, so a plan exists."""
    for _ in range(200):
        start, energy = _start(spec, rng), rng.randint(1, 3)
        end, passed = _walk(spec, rng, Problem(start, 0, 0, energy, 0, 0))
        on_the_way = _names(spec, passed & ~start & ~end)
        x = _instance(spec, start, energy, end, marks=rng.sample(on_the_way, min(2, len(on_the_way))))
        if end != start and x is not None:
            return x
    raise GenerationError(
        f"planning found no solvable problem at level {spec.level} in 200 draws. This is a World bug: widen the "
        "domain generator so goals stay reachable."
    )


# ---------------------------------------------------------------- statement

def _fact_list(spec: PlanSpec, mask: int) -> str:
    return ", ".join(f"`{f}`" for f in _names(spec, mask))


def _action_text(spec: PlanSpec, a: Action) -> str:
    m, parts = spec.mechanisms, []
    if a.pre:
        parts.append(f"requires true {_fact_list(spec, a.pre)}")
    if "negative" in m and a.neg:
        parts.append(f"requires false {_fact_list(spec, a.neg)}")
    parts.append(f"makes true {_fact_list(spec, a.add)}")
    if "delete" in m and a.remove:
        parts.append(f"makes false {_fact_list(spec, a.remove)}")
    if "conditional" in m and a.cond[0]:
        effect = f"true {_fact_list(spec, a.cond[1])}" if a.cond[1] else f"false {_fact_list(spec, a.cond[2])}"
        parts.append(f"if {_fact_list(spec, a.cond[0])} was true just before, it also makes {effect}")
    if "cost" in m:
        parts.append(f"`cost` {a.cost}")
    if "energy" in m:
        parts.append(f"uses {a.energy} energy" if a.energy >= 0 else f"restores {-a.energy} energy")
    if "unlock" in m and a.key >= 0:
        parts.append(f"may be used only after `{spec.actions[a.key].name}` has been used at least once")
    return f"- `{a.name}`: " + "; ".join(parts) + "."


def _rules(spec: PlanSpec) -> list[str]:
    m, rules = spec.mechanisms, []
    if "forbidden" in m:
        pairs = "; ".join(_fact_list(spec, p) for p in spec.forbidden)
        rules.append(f"These pairs may never be true together after any action (an action that would cause it "
                     f"cannot be used): {pairs}.")
    if "energy" in m:
        rules.append(f"You start with `energy` units of energy, never more than {spec.energy_cap}. An action "
                     f"needs at least the energy it uses; restoring stops at {spec.energy_cap}.")
    if "milestones" in m:
        rules.append("Every fact in `milestones` must be true at some point (the start counts).")
    measure = "the sum of the actions' `cost`" if "cost" in m else "the number of actions"
    rules.append(f"The plan's size is {measure}; it must be at most `bound`.")
    return rules


def describe(spec: PlanSpec) -> str:
    goal_off = " and every fact in `goal_false` false" if "negative" in spec.mechanisms else ""
    return "\n".join([
        f"A world has the facts {', '.join(f'`{f}`' for f in spec.facts)}, each true or false. `x` gives `start` (the "
        f"facts true at the start; all others are false), `goal`{', `goal_false`' if goal_off else ''} and `bound`.",
        "Actions (an action can be used only when its requirements hold; it then makes its listed facts true or "
        "false, all at once, and changes nothing else):",
        *[_action_text(spec, a) for a in spec.actions],
        "",
        *_rules(spec),
        f"Return a list of action names, in order, that ends with every fact in `goal` true{goal_off}. Any such "
        "plan that obeys every rule is accepted.",
    ])


def difficulty(spec: PlanSpec) -> float:
    return float(spec.structure())


def hidden_count(level: int) -> int:
    return min(8 + level // 2, 16)


FAMILY: FamilyDef[PlanSpec] = FamilyDef(
    name="planning",
    title="Plan in a generated domain",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    check=check,
    hidden_count=hidden_count,
    witnesses=witnesses,
    reserved=True,
    dialect=DialectHooks(excluded=(  # P-59: no P59 dialects
        "the goal and bound in x are solved by the manual, so ignored rules only relax; solved by the "
        "office, x would name the dialect")),
)
