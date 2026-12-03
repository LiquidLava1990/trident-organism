"""Family diagnosis: the cheapest set of faulty parts that explains every observation of a system.

Per seed: the words for the two states, the names of the part kinds, how a
vote counts (at least half or more than half) and what a faulty sensor shows
(the opposite or always the failing word). `x` gives a generated system of parts
with their dependencies and the observed states. Level unlocks part kinds and
rules every two levels (any-of parts, votes, sensors, certified parts, repair
costs, trip parts, a second observation round after a replacement) and adds one
part every three levels.

Many diagnoses can be right: the checker accepts any set that explains every
observation and is as cheap as the cheapest, found by an exact search.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace

from core.world.common import Variant, drop_variants, rule_witnesses, steps_of_three, unlocked, without
from core.world.engine import INVALID, WRONG_ANSWER, WRONG_TYPE, DialectHooks, FamilyDef, JsonValue

SCHEDULE = (("all", 1), ("any", 3), ("vote", 5), ("sensor", 7), ("certified", 9), ("cost", 11), ("trip", 13),
            ("rounds", 15))
DROPPABLE = frozenset(name for name, _ in SCHEDULE) - {"all"}
GATES = ("all", "any", "vote", "trip")
STATE_WORDS = (("ok", "fail"), ("up", "down"), ("green", "red"), ("live", "dead"), ("on", "off"), ("good", "bad"))
KIND_WORDS = ("chain", "relay", "hub", "gate", "link", "node", "valve", "pump", "bus", "cell", "probe", "lamp")
RULE_MARKS = {"all": "works when every input works", "any": "at least one input works", "vote": "`need`",
              "sensor": "Only sensors are observed", "certified": "`certified`", "cost": "`cost`",
              "trip": "input fails", "rounds": "`seen_after`"}


@dataclass(frozen=True)
class DiagSpec:
    level: int
    mechanisms: frozenset[str]
    words: tuple[str, str]  # (working, failing)
    kinds: dict[str, str]  # mechanism kind -> its name in x
    vote_strict: bool  # True: more than half of the inputs; False: at least `need`
    sensor_stuck: bool  # True: a faulty sensor always shows the working word; False: it shows the opposite

    def structure(self) -> int:
        """Mechanisms plus parts per system."""
        return len(self.mechanisms) + part_count(self.level)


def part_count(level: int) -> int:
    return 5 + steps_of_three(level)


def build_spec(rng: random.Random, level: int) -> DiagSpec:
    names = rng.sample(KIND_WORDS, 5)
    return DiagSpec(level, unlocked(SCHEDULE, level), rng.choice(STATE_WORDS),
                    dict(zip((*GATES, "sensor"), names, strict=True)), rng.random() < 0.5, rng.random() < 0.5)


# ---------------------------------------------------------------- simulation

@dataclass(frozen=True)
class Part:
    name: str
    kind: str  # mechanism kind ("all", "any", "vote", "trip", "sensor") as understood by this spec
    inputs: tuple[str, ...]
    need: int
    cost: int


@dataclass(frozen=True)
class System:
    parts: tuple[Part, ...]  # in dependency order
    seen: tuple[dict[str, bool], ...]  # per round: part name -> observed working
    certified: frozenset[str]
    replaced: str


def parse(spec: DiagSpec, x: JsonValue) -> System:
    """The system as this spec reads it; kinds whose mechanism is unknown read as `all`."""
    data = x if isinstance(x, dict) else {}
    by_word = {word: kind for kind, word in spec.kinds.items() if kind == "all" or kind in spec.mechanisms}
    parts = tuple(Part(str(p["name"]), by_word.get(str(p["kind"]), "all"), tuple(p.get("inputs", ())),  # type: ignore[index, union-attr, arg-type]
                       int(p.get("need", 1)), int(p.get("cost", 1)) if "cost" in spec.mechanisms else 1)  # type: ignore[union-attr, arg-type]
                  for p in data.get("parts", []))  # type: ignore[union-attr]
    rounds = [data.get("seen", {})] + ([data.get("seen_after", {})] if "rounds" in spec.mechanisms else [])
    seen = tuple({str(k): v == spec.words[0] for k, v in r.items()} for r in rounds)  # type: ignore[union-attr]
    certified = frozenset(data.get("certified", [])) if "certified" in spec.mechanisms else frozenset()  # type: ignore[arg-type]
    return System(parts, seen, certified, str(data.get("replaced", "")))


def works(spec: DiagSpec, part: Part, faulty: bool, state: dict[str, bool]) -> bool:
    """A part's state given its own fault and its inputs' states."""
    ups = [state[i] for i in part.inputs]
    if part.kind == "sensor":
        if not faulty:
            return ups[0]
        return True if spec.sensor_stuck else not ups[0]
    if faulty:
        return False
    if part.kind == "any":
        return any(ups)
    if part.kind == "vote":
        return 2 * sum(ups) > len(ups) if spec.vote_strict else sum(ups) >= part.need
    if part.kind == "trip":
        return not ups[0]
    return all(ups)


def explains(spec: DiagSpec, system: System, faults: frozenset[str]) -> bool:
    for round_index, seen in enumerate(system.seen):
        broken = faults - {system.replaced} if round_index else faults
        state: dict[str, bool] = {}
        for part in system.parts:
            state[part.name] = works(spec, part, part.name in broken, state)
            if part.name in seen and seen[part.name] != state[part.name]:
                return False
    return True


# ---------------------------------------------------------------- exact cheapest diagnosis

@dataclass
class Search:
    spec: DiagSpec
    system: System
    best_cost: float
    best: frozenset[str] | None


def _consistent(search: Search, index: int, states: list[dict[str, bool]], faults: frozenset[str]) -> bool:
    """Set the state of part `index` in every round and compare it with what was seen."""
    part = search.system.parts[index]
    for round_index, seen in enumerate(search.system.seen):
        broken = part.name in faults and not (round_index and part.name == search.system.replaced)
        states[round_index][part.name] = works(search.spec, part, broken, states[round_index])
        if part.name in seen and seen[part.name] != states[round_index][part.name]:
            return False
    return True


def _dfs(search: Search, index: int, states: list[dict[str, bool]], faults: frozenset[str], cost: int) -> None:
    if cost >= search.best_cost:
        return
    if index == len(search.system.parts):
        search.best_cost, search.best = cost, faults
        return
    part = search.system.parts[index]
    options = [False] if part.name in search.system.certified else [False, True]
    for broken in options:
        chosen = faults | {part.name} if broken else faults
        branch = [dict(s) for s in states]
        if _consistent(search, index, branch, chosen):
            _dfs(search, index + 1, branch, chosen, cost + (part.cost if broken else 0))


def cheapest(spec: DiagSpec, system: System) -> frozenset[str] | None:
    search = Search(spec, system, float("inf"), None)
    _dfs(search, 0, [{} for _ in system.seen], frozenset(), 0)
    return search.best


def cost_of(system: System, faults: frozenset[str]) -> int:
    return sum(p.cost for p in system.parts if p.name in faults)


def reference(spec: DiagSpec, x: JsonValue) -> JsonValue:
    best = cheapest(spec, parse(spec, x))
    return sorted(best) if best is not None else []


def check(spec: DiagSpec, x: JsonValue, expected: JsonValue, got: JsonValue) -> str | None:
    if not isinstance(got, list) or not all(isinstance(n, str) for n in got):
        return WRONG_TYPE
    system = parse(spec, x)
    names = {p.name for p in system.parts}
    faults = frozenset(got)  # type: ignore[arg-type]
    if len(faults) != len(got) or not faults <= names or faults & system.certified:
        return INVALID
    if not explains(spec, system, faults):
        return WRONG_ANSWER
    best = frozenset(expected) if isinstance(expected, list) else frozenset()  # type: ignore[arg-type]
    return None if cost_of(system, faults) == cost_of(system, best) else WRONG_ANSWER


# ---------------------------------------------------------------- variants and witnesses

def rule_variants(spec: DiagSpec) -> list[Variant[DiagSpec]]:
    out: list[Variant[DiagSpec]] = [("state_words", replace(spec, words=(spec.words[1], spec.words[0])))]
    if "vote" in spec.mechanisms:
        out.append(("vote_rule", replace(spec, vote_strict=not spec.vote_strict)))
    if "sensor" in spec.mechanisms:
        out.append(("sensor_fault", replace(spec, sensor_stuck=not spec.sensor_stuck)))
    return out + drop_variants(spec, DROPPABLE)


def witnesses(spec: DiagSpec, rng: random.Random) -> list[JsonValue]:
    return rule_witnesses(spec, rng, rule_variants(spec), make_input, reference, check=check, tries=40)


def mechanisms(spec: DiagSpec) -> frozenset[str]:
    return spec.mechanisms


def blind(spec: DiagSpec, unknown: frozenset[str]) -> DiagSpec:
    return without(spec, unknown)


# ---------------------------------------------------------------- inputs

def _part(spec: DiagSpec, rng: random.Random, index: int, kind: str, earlier: list[str]) -> dict[str, JsonValue]:
    width = {"all": rng.randint(1, 2), "any": rng.randint(2, 3), "vote": 3, "trip": 1}[kind]
    # listed in descending order: answers are ascending, so an input list never spells out a hidden answer
    inputs = sorted(rng.sample(earlier, min(width, len(earlier))), reverse=True)
    part: dict[str, JsonValue] = {"name": f"p{index}", "kind": spec.kinds[kind], "inputs": inputs}
    if kind == "vote":
        part["need"] = rng.choice((1, 3)) if len(inputs) == 3 else 1  # never the plain majority
    if "cost" in spec.mechanisms:
        part["cost"] = rng.randint(1, 5)
    return part


def _kinds(spec: DiagSpec, rng: random.Random) -> list[str]:
    """Two sources, then every active gate kind at least once, then random gate kinds."""
    gates = [g for g in GATES if g in spec.mechanisms]
    rest = gates + [rng.choice(gates) for _ in range(part_count(spec.level) - 2 - len(gates))]
    rng.shuffle(rest)
    return ["all", "all", *rest]


def _layout(spec: DiagSpec, rng: random.Random) -> list[dict[str, JsonValue]]:
    """Parts in dependency order; each sensor comes right after the part it watches."""
    parts: list[dict[str, JsonValue]] = []
    for i, kind in enumerate(_kinds(spec, rng)):
        parts.append(_part(spec, rng, i, kind, [str(p["name"]) for p in parts]))
    if "sensor" not in spec.mechanisms:
        return parts
    watched = set(rng.sample([str(p["name"]) for p in parts], max(3, len(parts) * 2 // 3)))
    out: list[dict[str, JsonValue]] = []
    for part in parts:
        out.append(part)
        if part["name"] in watched:
            sensor: dict[str, JsonValue] = {"name": f"s{len(out)}", "kind": spec.kinds["sensor"], "inputs": [part["name"]]}
            if "cost" in spec.mechanisms:
                sensor["cost"] = rng.randint(1, 5)
            out.append(sensor)
    return out


def _observe(spec: DiagSpec, x: dict[str, JsonValue], faults: frozenset[str], rng: random.Random) -> None:
    """Simulate the planted faults and write what is seen (sensors only, or about two thirds of the parts)."""
    system = parse(spec, {**x, "seen": {}, "seen_after": {}})
    names = [p.name for p in system.parts if p.kind == "sensor"] if "sensor" in spec.mechanisms else \
        rng.sample([p.name for p in system.parts], max(3, len(system.parts) * 2 // 3))
    rounds = (("seen", faults), ("seen_after", faults - {str(x.get("replaced", ""))}))
    for key, broken in rounds[:2 if "rounds" in spec.mechanisms else 1]:
        state: dict[str, bool] = {}
        for part in system.parts:
            state[part.name] = works(spec, part, part.name in broken, state)
        x[key] = {n: spec.words[0] if state[n] else spec.words[1] for n in sorted(names)}


def _certify(spec: DiagSpec, x: dict[str, JsonValue], faults: frozenset[str], rng: random.Random) -> None:
    """Certify sound parts that a solver ignoring certification would blame, else random sound parts."""
    names = [str(p["name"]) for p in x["parts"]]  # type: ignore[union-attr, index]
    tempting = cheapest(without(spec, frozenset({"certified"})), parse(spec, x)) or frozenset()
    others = [n for n in names if n not in faults and n not in tempting]
    pool = sorted(tempting - faults) + rng.sample(others, min(2, len(others)))
    x["certified"] = sorted(pool[:2])


def _plant(spec: DiagSpec, rng: random.Random, parts: list[dict[str, JsonValue]]) -> frozenset[str]:
    """1 + level // 6 faults (at most 4); with sensors, often a part together with its own sensor."""
    names = [str(p["name"]) for p in parts]
    faults = set(rng.sample(names, min(4, 1 + spec.level // 6)))
    sensors = [p for p in parts if p["kind"] == spec.kinds["sensor"]] if "sensor" in spec.mechanisms else []
    if sensors and rng.random() < 0.6:
        sensor = rng.choice(sensors)
        faults |= {str(sensor["name"]), str(sensor["inputs"][0])}  # type: ignore[index]
    return frozenset(faults)


def make_input(spec: DiagSpec, rng: random.Random) -> JsonValue:
    parts = _layout(spec, rng)
    faults = _plant(spec, rng, parts)
    x: dict[str, JsonValue] = {"parts": parts}  # type: ignore[dict-item]
    if "rounds" in spec.mechanisms:
        x["replaced"] = rng.choice(sorted(faults))
    _observe(spec, x, faults, rng)
    if "certified" in spec.mechanisms:
        _certify(spec, x, faults, rng)
    return x


# ---------------------------------------------------------------- statement

def _kind_lines(spec: DiagSpec) -> list[str]:
    k = spec.kinds
    vote = ("works when more than half of its inputs work (`need` is ignored)" if spec.vote_strict
            else "works when at least `need` of its inputs work")
    sensor = (f"always shows `{spec.words[0]}`" if spec.sensor_stuck else "shows the opposite of its input's state")
    lines = {
        "all": f"`{k['all']}`: works when every input works (a part with no inputs simply works).",
        "any": f"`{k['any']}`: works when at least one input works.",
        "vote": f"`{k['vote']}`: {vote}.",
        "trip": f"`{k['trip']}`: works when its single input fails.",
        "sensor": f"`{k['sensor']}`: shows the state of its single input. A faulty sensor {sensor}.",
    }
    return [lines[name] for name in (*GATES, "sensor") if name == "all" or name in spec.mechanisms]


def _extra_rules(spec: DiagSpec) -> list[str]:
    m, extra = spec.mechanisms, []
    if "certified" in m:
        extra.append("Parts listed in `certified` are known to be sound and cannot be faulty.")
    if "rounds" in m:
        extra.append("`seen_after` was observed after the part named `replaced` was swapped for a sound one; every "
                     "other fault was still present. A diagnosis must explain `seen` and `seen_after`.")
    goal = ("the smallest total `cost` (each part has a repair `cost`)" if "cost" in m
            else "the fewest faulty parts")
    extra.append(f"Return a list of the names of faulty parts with {goal} that explains every observation. Any "
                 "such list is accepted, in any order.")
    return extra


def describe(spec: DiagSpec) -> str:
    ok, bad = spec.words
    seen = ("Only sensors are observed: `seen` maps sensor names to what they show." if "sensor" in spec.mechanisms
            else "`seen` maps some part names to their observed state.")
    return "\n".join([
        f"`x` describes a system: `parts` is a list of parts (`name`, `kind`, `inputs`, plus the fields named "
        f"below), each listed after all of its inputs. Every part is in state `{ok}` (works) or `{bad}` (fails).",
        "A faulty part fails, whatever its inputs do (except sensors, below). A sound part follows its kind:",
        "",
        *[f"- {line}" for line in _kind_lines(spec)],
        "",
        seen,
        *_extra_rules(spec),
    ])


def difficulty(spec: DiagSpec) -> float:
    return float(spec.structure())


def hidden_count(level: int) -> int:
    return min(8 + level // 2, 18)


FAMILY: FamilyDef[DiagSpec] = FamilyDef(
    name="diagnosis",
    title="Cheapest diagnosis of a faulty system",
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
        "the observations in x are simulated by the manual's physics, so readers of other gate kinds cannot "
        "explain them (rule U keeps 0 inputs)")),
)
