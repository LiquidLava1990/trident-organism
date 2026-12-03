"""Family negotiation_and_allocation: split items between agents, obeying every stated rule, with enough welfare.

Per seed: the agent names and whether envy is forgiven up to the bundle's most
or least valued item (EF1 or EFX). `x` gives each agent's value for each item
and the rule parameters. Level unlocks rules every two levels (item caps, a
value floor, items that must be apart, bounded envy, budgets, pair bonuses,
keeping at least the value of what one brought) and from level 16 adds one item
every three levels.

Many allocations can be right: the checker recomputes every rule and the
welfare from `x` and accepts any allocation that obeys them and reaches
`bound`. The bound is the exact optimum from a branch-and-bound search, less a
slack of 3, 2 and 1 at levels 1 to 9 and none after.
"""

from __future__ import annotations

import json
import random
from dataclasses import dataclass, replace
from functools import lru_cache
from itertools import combinations

from core.world.common import Variant, drop_variants, steps_of_three, unlocked, without
from core.world.engine import (
    INVALID, WRONG_ANSWER, WRONG_TYPE, DialectHooks, FamilyDef, GenerationError, JsonValue, canonical,
)

SCHEDULE = (("base", 1), ("cap", 1), ("floor", 3), ("apart", 5), ("envy", 7), ("budget", 9), ("bonus", 11),
            ("endowment", 13))
DROPPABLE = frozenset(name for name, _ in SCHEDULE) - {"base"}
AGENTS = ("ana", "ben", "cara", "dev", "eli", "fay", "gus", "hana")
ITEMS = ("lamp", "rug", "clock", "vase", "desk", "chair", "kettle", "mirror", "piano", "sofa", "radio", "stool",
         "easel", "globe")
INPUT_DRAWS = 60
WITNESS_TRIES = 40
RULE_MARKS = {"base": "own value is the sum", "cap": "`cap`", "floor": "`floor`", "apart": "`apart`", "envy": "envies",
              "budget": "`budget`", "bonus": "`bonus`", "endowment": "`owner`"}

type Bundles = dict[str, list[str]]


@dataclass(frozen=True)
class AllocSpec:
    level: int
    mechanisms: frozenset[str]
    agents: tuple[str, ...]
    item_count: int
    envy_any: bool  # True: envy may be cleared by removing any one item (EF1); False: even the least valued (EFX)

    def structure(self) -> int:
        """Rules plus items."""
        return len(self.mechanisms) + self.item_count


def slack(level: int) -> int:
    return max(0, 3 - (level - 1) // 3)


def build_spec(rng: random.Random, level: int) -> AllocSpec:
    return AllocSpec(level, unlocked(SCHEDULE, level), tuple(rng.sample(AGENTS, 3)),
                     5 + max(0, steps_of_three(level) - 4), rng.random() < 0.5)


# ---------------------------------------------------------------- value and rules

def own_value(spec: AllocSpec, x: dict, agent: str, bundle: list[str]) -> int:
    """What `agent` gets from `bundle`, pair bonuses included."""
    total = sum(x["values"][agent][item] for item in bundle)
    if "bonus" in spec.mechanisms:
        total += sum(extra for who, a, b, extra in x["bonus"] if who == agent and a in bundle and b in bundle)
    return total


def _envy_ok(spec: AllocSpec, x: dict, bundles: Bundles) -> bool:
    for i, j in ((i, j) for i in bundles for j in bundles if i != j and bundles[j]):
        values = [x["values"][i][g] for g in bundles[j]]
        forgiven = max(values) if spec.envy_any else min(values)
        if own_value(spec, x, i, bundles[i]) < own_value(spec, x, i, bundles[j]) - forgiven:
            return False
    return True


def _local_ok(spec: AllocSpec, x: dict, agent: str, bundle: list[str]) -> bool:
    """Rules that one bundle can break on its own (checked while the bundle grows)."""
    m = spec.mechanisms
    if "cap" in m and len(set(bundle) & set(x["heavy"])) > x["cap"]:
        return False
    if "apart" in m and any(a in bundle and b in bundle for a, b in x["apart"]):
        return False
    return not ("budget" in m and sum(x["price"][g] for g in bundle) > x["budget"][agent])


def needs(spec: AllocSpec, x: dict) -> dict[str, int]:
    """The least own value each agent must end with: the floor, and the worth of what it brought."""
    m, out = spec.mechanisms, {}
    for agent in spec.agents:
        brought = [g for g, o in x["owner"].items() if o == agent] if "endowment" in m else []
        out[agent] = max(x["floor"] if "floor" in m else 0, own_value(spec, x, agent, brought))
    return out


def _final_ok(spec: AllocSpec, x: dict, bundles: Bundles) -> bool:
    """Rules that need the whole allocation."""
    need = needs(spec, x)
    if any(own_value(spec, x, a, b) < need[a] for a, b in bundles.items()):
        return False
    return "envy" not in spec.mechanisms or _envy_ok(spec, x, bundles)


def welfare(spec: AllocSpec, x: dict, bundles: Bundles) -> int:
    return sum(own_value(spec, x, a, b) for a, b in bundles.items())


# ---------------------------------------------------------------- exact search

@dataclass
class Search:
    """One branch-and-bound run over item indices (most valued first) and agent indices. `room[k]` bounds what the
    items from k on can add to the welfare and `rest[a][k]` what they can add to agent a's own value; `owner`,
    `count` (of heavy items), `spend` and `owns` are the partial allocation."""
    spec: AllocSpec
    x: dict
    items: list[str]
    value: list[list[int]]  # [agent][item]
    order: list[list[int]]  # per item, agents by value, highest first
    partners: list[list[list[tuple[int, int]]]]  # [agent][item] -> (other item, bonus)
    apart: list[list[int]]  # per item, the items it must not share an agent with
    heavy: list[int]  # per item, 1 when it is in `heavy`
    room: list[int]
    rest: list[list[int]]
    need: list[int]
    owner: list[int]
    count: list[int]
    spend: list[int]
    owns: list[int]
    score: int = -1
    bundles: Bundles | None = None


def _allowed(run: Search, a: int, k: int) -> bool:
    """Whether agent a may also take item k under the cap, apart and budget rules."""
    m, x = run.spec.mechanisms, run.x
    if "cap" in m and run.heavy[k] and run.count[a] >= x["cap"]:
        return False
    if any(run.owner[j] == a for j in run.apart[k]):
        return False
    return not ("budget" in m and run.spend[a] + x["price"][run.items[k]] > x["budget"][run.spec.agents[a]])


def _leaf(run: Search) -> None:
    bundles = {name: [g for g, o in zip(run.items, run.owner, strict=True) if o == a]
               for a, name in enumerate(run.spec.agents)}
    if "envy" not in run.spec.mechanisms or _envy_ok(run.spec, run.x, bundles):
        run.score, run.bundles = sum(run.owns), bundles


def _walk(run: Search, k: int) -> None:
    """Branch and bound over item owners, the agent who values the item most first (a good allocation is found
    early, so the welfare bound prunes hard), pruning also on each agent's needed value."""
    if sum(run.owns) + run.room[k] <= run.score or any(o + r[k] < n for o, r, n in zip(run.owns, run.rest, run.need, strict=True)):
        return
    if k == len(run.items):
        _leaf(run)
        return
    price = run.x["price"][run.items[k]] if "budget" in run.spec.mechanisms else 0
    heavy = run.heavy[k]
    for a in (a for a in run.order[k] if _allowed(run, a, k)):
        gain = run.value[a][k] + sum(extra for j, extra in run.partners[a][k] if run.owner[j] == a)
        run.owner[k], run.count[a], run.spend[a], run.owns[a] = a, run.count[a] + heavy, run.spend[a] + price, run.owns[a] + gain
        _walk(run, k + 1)
        run.owner[k], run.count[a], run.spend[a], run.owns[a] = -1, run.count[a] - heavy, run.spend[a] - price, run.owns[a] - gain


def optimum(spec: AllocSpec, x: dict) -> Search:
    """The best allocation under this spec's rules (highest welfare, first found among equals), cached on the
    input without its bound."""
    return _cached_optimum(spec, canonical({k: v for k, v in x.items() if k != "bound"}))


def _links(spec: AllocSpec, x: dict, items: list[str]) -> tuple[list[list[list[tuple[int, int]]]], list[list[int]]]:
    """Per agent and item the bonus partners, and per item the items it must be kept apart from."""
    at = {g: k for k, g in enumerate(items)}
    partners: list[list[list[tuple[int, int]]]] = [[[] for _ in items] for _ in spec.agents]
    for who, g, h, extra in x["bonus"] if "bonus" in spec.mechanisms else []:
        a = spec.agents.index(who)
        partners[a][at[g]].append((at[h], extra))
        partners[a][at[h]].append((at[g], extra))
    apart: list[list[int]] = [[] for _ in items]
    for g, h in x["apart"] if "apart" in spec.mechanisms else []:
        apart[at[g]].append(at[h])
        apart[at[h]].append(at[g])
    return partners, apart


@lru_cache(maxsize=2048)
def _cached_optimum(spec: AllocSpec, text: str) -> Search:
    x = json.loads(text)
    items = sorted(x["values"][spec.agents[0]], key=lambda g: -max(x["values"][a][g] for a in spec.agents))
    value = [[x["values"][a][g] for g in items] for a in spec.agents]
    extra = [sum(e for who, _, _, e in x["bonus"] if who == a) if "bonus" in spec.mechanisms else 0
             for a in spec.agents]
    rest = [[sum(row[k:]) + more for k in range(len(items))] + [0] for row, more in zip(value, extra, strict=True)]
    tops = [max(column) for column in zip(*value, strict=True)]
    room = [sum(tops[k:]) + sum(extra) for k in range(len(items))] + [0]
    order = [sorted(range(len(spec.agents)), key=lambda a: -value[a][k]) for k in range(len(items))]
    need = needs(spec, x)
    zeros = [0] * len(spec.agents)
    heavy = [int("cap" in spec.mechanisms and g in x["heavy"]) for g in items]
    run = Search(spec, x, items, value, order, *_links(spec, x, items), heavy, room, rest, [need[a] for a in spec.agents],
                 [-1] * len(items), list(zeros), list(zeros), list(zeros))
    _walk(run, 0)
    return run


def reference(spec: AllocSpec, x: JsonValue) -> JsonValue:
    found = optimum(spec, x).bundles  # type: ignore[arg-type]
    return {g: a for a, bundle in (found or {}).items() for g in sorted(bundle)}


def check(spec: AllocSpec, x: JsonValue, expected: JsonValue, got: JsonValue) -> str | None:
    items = sorted(x["values"][spec.agents[0]])  # type: ignore[index, call-overload]
    if not isinstance(got, dict) or sorted(got) != items or not all(isinstance(a, str) for a in got.values()):
        return WRONG_TYPE
    if any(a not in spec.agents for a in got.values()):
        return INVALID
    bundles: Bundles = {a: [g for g in items if got[g] == a] for a in spec.agents}
    if not all(_local_ok(spec, x, a, b) for a, b in bundles.items()) or not _final_ok(spec, x, bundles):  # type: ignore[arg-type]
        return INVALID
    return None if welfare(spec, x, bundles) >= x["bound"] else WRONG_ANSWER  # type: ignore[arg-type, index, call-overload]


# ---------------------------------------------------------------- inputs

def _rules(spec: AllocSpec, rng: random.Random, items: list[str]) -> dict[str, JsonValue]:
    """Rule parameters tight enough to bind often, loose enough to leave a valid allocation most of the time."""
    m, n, x = spec.mechanisms, len(items), {}
    if "cap" in m:
        x["heavy"] = sorted(rng.sample(items, max(2, n // 2)))
        x["cap"] = rng.randint(-(-len(x["heavy"]) // 3), 2)  # type: ignore[arg-type]
    if "floor" in m:
        x["floor"] = rng.randint(2, n)
    if "apart" in m:
        x["apart"] = [list(p) for p in rng.sample(list(combinations(items, 2)), 2)]
    if "budget" in m:
        x["price"] = {g: rng.randint(1, 5) for g in items}
        share = sum(x["price"].values()) // 3  # type: ignore[union-attr]
        x["budget"] = {a: share + rng.randint(1, 4) for a in spec.agents}
    if "bonus" in m:
        x["bonus"] = [[a, *rng.sample(items, 2), rng.randint(3, 8)] for a in rng.sample(spec.agents, 2)]
    if "endowment" in m:
        x["owner"] = {g: rng.choice(spec.agents) for g in rng.sample(items, n // 2)}
    return x  # type: ignore[return-value]


def make_input(spec: AllocSpec, rng: random.Random) -> JsonValue:
    return _draw(spec, rng, "")


def _value(rng: random.Random, style: str, beside_keen: bool) -> int:
    """One agent's worth for one item: 6 to 9 for a keen agent, 1 or 2 for an aloof one, 1 to 5 for the others
    beside a keen one, else 1 to 9."""
    if style:
        return rng.randint(6, 9) if style == "keen" else rng.randint(1, 2)
    return rng.randint(1, 5 if beside_keen else 9)


def _raw(spec: AllocSpec, rng: random.Random, style: str) -> dict:
    """Random values and rules. A `style` singles out one agent: "keen" values every item more than the others do,
    "aloof" values every item at 1 or 2, so the best allocation tends to be lopsided."""
    items = rng.sample(ITEMS, spec.item_count)
    odd = rng.choice(spec.agents) if style else ""
    values = {a: {g: _value(rng, style if a == odd else "", style == "keen") for g in items} for a in spec.agents}
    return {"values": values, **_rules(spec, rng, items)}


def _solved(spec: AllocSpec, x: dict) -> dict | None:
    """`x` with its bound, or None when no allocation obeys every rule."""
    best = optimum(spec, x)
    return {**x, "bound": best.score - slack(spec.level)} if best.bundles is not None else None


def _draw(spec: AllocSpec, rng: random.Random, style: str) -> JsonValue:
    """A solvable input; `style` applies to the first half of the draws."""
    for draw in range(INPUT_DRAWS):
        x = _solved(spec, _raw(spec, rng, style if draw < INPUT_DRAWS // 2 else ""))
        if x is not None:
            return x
    raise GenerationError(
        f"negotiation_and_allocation found no input with a valid allocation at level {spec.level} in {INPUT_DRAWS} "
        "draws. This is a World bug: loosen the rule parameters in _rules."
    )


# ---------------------------------------------------------------- variants and witnesses

def rule_variants(spec: AllocSpec) -> list[Variant[AllocSpec]]:
    """Each rule ignored, and the envy convention misread."""
    out = drop_variants(spec, DROPPABLE)
    if "envy" in spec.mechanisms:
        out.append(("envy_item", replace(spec, envy_any=not spec.envy_any)))
    return out


def witnesses(spec: AllocSpec, rng: random.Random) -> list[JsonValue]:
    """For every misreading, an input on which its best allocation breaks a rule or falls short of the bound."""
    return [_witness(spec, label, variant, rng) for label, variant in rule_variants(spec)]


def _witness(spec: AllocSpec, label: str, variant: AllocSpec, rng: random.Random) -> JsonValue:
    """Random inputs (plain, then with a keen or an aloof agent) until one shows the misreading."""
    for attempt in range(WITNESS_TRIES):
        x = _raw(spec, rng, ("", "keen", "aloof")[attempt % 3])
        got = reference(variant, x)
        found = _shown(spec, label, x, got, rng) if got else None  # type: ignore[arg-type]
        if found is not None:
            return found
    return make_input(spec, rng)


def _obeys(spec: AllocSpec, x: dict, got: dict) -> bool:
    bundles = {a: [g for g in got if got[g] == a] for a in spec.agents}
    return all(_local_ok(spec, x, a, b) for a, b in bundles.items()) and _final_ok(spec, x, bundles)


def _shown(spec: AllocSpec, label: str, x: dict, got: dict, rng: random.Random) -> JsonValue | None:
    """A solvable form of `x` on which the misreading's answer `got` fails: `x` itself when `got` breaks a rule
    (or, for misreadings that change the welfare, falls short of the bound), else `x` with the misread rule
    tightened against `got` (the misreading ignores that rule, so its answer stays the same)."""
    if not _obeys(spec, x, got):
        return _solved(spec, x)
    if label in ("bonus", "envy_item"):
        solved = _solved(spec, x)
        if solved is not None and check(spec, solved, None, got) is not None:
            return solved
    tighter = _tighten(spec, label, x, got, rng)
    return tighter if tighter is not None and check(spec, tighter, None, got) is not None else None


def _tighten(spec: AllocSpec, rule: str, x: dict, got: dict, rng: random.Random) -> JsonValue | None:
    """`x` with `rule` set so that the allocation `got` breaks it, with the bound recomputed; None if every way to
    do that leaves no valid allocation or the rule cannot be tightened this way."""
    for y in _tightenings(spec, rule, x, got, rng):
        best = optimum(spec, y)
        if best.bundles is not None:
            return {**y, "bound": best.score - slack(spec.level)}
    return None


def _tightenings(spec: AllocSpec, rule: str, x: dict, got: dict, rng: random.Random) -> list[dict]:
    """Candidate inputs, one per agent the change could centre on, the likeliest to stay solvable first."""
    bundles = {a: [g for g, owner in got.items() if owner == a] for a in spec.agents}
    mine = {a: own_value(spec, x, a, b) for a, b in bundles.items()}
    by_size = sorted((a for a in spec.agents if bundles[a]), key=lambda a: -len(bundles[a]))
    others = {a: [g for g in got if got[g] != a] for a in spec.agents}
    if rule == "cap":
        return [{**x, "heavy": sorted(bundles[a]), "cap": len(bundles[a]) - 1} for a in by_size if len(bundles[a]) > 1]
    if rule == "floor":
        return [{**x, "floor": min(mine.values()) + 1}]
    if rule == "apart":
        return [{**x, "apart": [rng.sample(bundles[a], 2), *x["apart"][1:]]} for a in by_size if len(bundles[a]) > 1]
    if rule == "budget":
        return [{**x, "budget": {**x["budget"], a: sum(x["price"][g] for g in bundles[a]) - 1}} for a in by_size]
    if rule == "bonus":
        return [{**x, "bonus": [[a, *rng.sample(others[a], 2), 9], *x["bonus"][1:]]} for a in spec.agents
                if len(others[a]) > 1]
    if rule == "endowment":
        return [{**x, "owner": {**x["owner"], **{g: a for g in got if got[g] != a}}}
                for a in sorted(spec.agents, key=lambda a: mine[a])]
    return []


def mechanisms(spec: AllocSpec) -> frozenset[str]:
    return spec.mechanisms


def blind(spec: AllocSpec, unknown: frozenset[str]) -> AllocSpec:
    return without(spec, unknown)


# ---------------------------------------------------------------- statement

def _rule_lines(spec: AllocSpec) -> list[str]:
    m, lines = spec.mechanisms, []
    if "cap" in m:
        lines.append("No agent gets more than `cap` of the items in `heavy`.")
    if "floor" in m:
        lines.append("Every agent's own value is at least `floor`.")
    if "apart" in m:
        lines.append("The two items of each pair in `apart` go to different agents.")
    if "budget" in m:
        lines.append("The `price` of an agent's items adds up to at most that agent's `budget`.")
    if "bonus" in m:
        lines.append("Each `bonus` entry `[agent, item, item, extra]` adds `extra` to that agent's own value when it "
                     "gets both items.")
    if "endowment" in m:
        lines.append("`owner` says who brought some of the items. Every agent's own value is at least what the "
                     "items it brought would be worth to it as a bundle.")
    if "envy" in m:
        which = "its most valued item" if spec.envy_any else "even its least valued item"
        lines.append(f"No agent envies another by more than one item: an agent's own value is at least what it "
                     f"would give the other's bundle once {which} (by the envious agent's values) is removed.")
    return lines


def describe(spec: AllocSpec) -> str:
    agents = ", ".join(f"`{a}`" for a in spec.agents)
    return "\n".join([
        f"The agents {agents} split some items; every item goes to exactly one agent. `x[\"values\"][agent][item]` is "
        "what an item is worth to an agent. An agent's own value is the sum of its items' worth to it.",
        "",
        *[f"- {line}" for line in _rule_lines(spec)],
        "",
        "The welfare is the sum of every agent's own value; it must be at least `bound`. Return an object mapping "
        "every item to the agent that gets it. Any allocation that obeys every rule and reaches the bound is "
        "accepted.",
    ])


def difficulty(spec: AllocSpec) -> float:
    return float(spec.structure())


def hidden_count(level: int) -> int:
    return min(8 + level // 2, 14)


FAMILY: FamilyDef[AllocSpec] = FamilyDef(
    name="negotiation_and_allocation",
    title="Split items fairly and well",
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
        "the bound in x is solved by the manual, so ignored rules only relax; solved by the office, x would "
        "name the dialect")),
)
