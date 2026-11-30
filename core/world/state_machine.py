"""Family state_machine: run a state machine that is described only in prose.

Per seed: state, event and output names, the rule list with guards on
counters, actions, the rule order (first match wins), what happens to an
unmatched event, and (from level 6) a stay-too-long timeout. Level: more
states, events, counters and rules, guards that interact, longer event streams.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace

from core.world.engine import PROBED_TO, FamilyDef, JsonValue

SYLLABLES = ("ar", "be", "co", "di", "en", "fu", "ga", "ho", "il", "jo", "ku", "lo", "ma", "ne", "or", "pu")
GUARD_OPS = ("<", ">", "=", "!=", "even", "odd")
UNMATCHED = ("ignore", "emit", "reset")
MAX_GROWTH = 16  # states and events stop growing here; longer event streams keep growing


@dataclass(frozen=True)
class Guard:
    var: str
    op: str
    value: int


@dataclass(frozen=True)
class Rule:
    state: str  # "" means any state
    event: str
    guard: Guard | None
    actions: tuple[tuple[str, str, int], ...]  # ("emit", word, 0) | ("add", var, k) | ("set", var, k)
    target: str


@dataclass(frozen=True)
class MachineSpec:
    level: int
    states: tuple[str, ...]
    events: tuple[str, ...]
    variables: tuple[str, ...]
    rules: tuple[Rule, ...]
    unmatched: str
    unmatched_word: str
    timeout: tuple[int, str, str] | None  # (limit, target state, word)
    length: int


def _names(rng: random.Random, count: int, used: set[str], size: int) -> tuple[str, ...]:
    out: list[str] = []
    while len(out) < count:
        name = "".join(rng.choice(SYLLABLES) for _ in range(size))
        if name not in used:
            used.add(name)
            out.append(name)
    return tuple(out)


def _guard(rng: random.Random, variables: tuple[str, ...]) -> Guard | None:
    if not variables or rng.random() < 0.4:
        return None
    return Guard(rng.choice(variables), rng.choice(GUARD_OPS), rng.randint(0, 4))


def _actions(rng: random.Random, variables: tuple[str, ...], words: tuple[str, ...]) -> tuple[tuple[str, str, int], ...]:
    actions: list[tuple[str, str, int]] = []
    if rng.random() < 0.7:
        actions.append(("emit", rng.choice(words), 0))
    if variables and rng.random() < 0.7:
        if rng.random() < 0.75:
            actions.append(("add", rng.choice(variables), rng.choice((-2, -1, 1, 1, 2, 3))))
        else:
            actions.append(("set", rng.choice(variables), rng.randint(0, 3)))
    rng.shuffle(actions)
    return tuple(actions)


@dataclass(frozen=True)
class Names:
    states: tuple[str, ...]
    events: tuple[str, ...]
    variables: tuple[str, ...]
    words: tuple[str, ...]


def _rule(rng: random.Random, names: Names, state: str, event: str) -> Rule:
    actions = _actions(rng, names.variables, names.words)
    return Rule(state, event, _guard(rng, names.variables), actions, rng.choice(names.states))


def _rules(rng: random.Random, level: int, names: Names) -> tuple[Rule, ...]:
    rules: list[Rule] = []
    for state, event in ((s, e) for s in names.states for e in names.events):
        if rng.random() < 0.35:
            continue
        rules += [_rule(rng, names, state, event) for _ in range(1 if rng.random() < 0.5 else 2)]
    rules += [_rule(rng, names, "", rng.choice(names.events)) for _ in range(level // 3)]
    if level >= 4:
        rng.shuffle(rules)
    return tuple(rules)


def _draw_spec(rng: random.Random, level: int) -> MachineSpec:
    used: set[str] = set()
    size = min(level, MAX_GROWTH)
    states = _names(rng, 3 + size // 2, used, 2)
    events = _names(rng, 2 + size // 2, used, 3)
    variables = _names(rng, min(4, level // 2), used, 1)
    words = _names(rng, 3, used, 2)
    timeout = None
    if level >= 6:
        timeout = (rng.randint(2, 4), rng.choice(states), _names(rng, 1, used, 2)[0])
    return MachineSpec(
        level=level, states=states, events=events, variables=variables,
        rules=_rules(rng, level, Names(states, events, variables, words)), unmatched=rng.choice(UNMATCHED),
        unmatched_word=_names(rng, 1, used, 2)[0], timeout=timeout, length=5 + 2 * level,
    )


def build_spec(rng: random.Random, level: int) -> MachineSpec:
    """Redraw until guards, rule order, the unmatched rule and the timeout all change typical runs."""
    spec = _draw_spec(rng, level)
    for _ in range(100):
        if _every_rule_matters(spec):
            return spec
        spec = _draw_spec(rng, level)
    return spec


def _variants(spec: MachineSpec) -> list[MachineSpec]:
    out = [replace(spec, unmatched=next(u for u in UNMATCHED if u != spec.unmatched))]
    if any(rule.guard for rule in spec.rules):
        out.append(replace(spec, rules=tuple(replace(rule, guard=None) for rule in spec.rules)))
    if spec.level >= 4:
        out.append(replace(spec, rules=tuple(reversed(spec.rules))))
    if spec.timeout:
        out.append(replace(spec, timeout=None))
    return out


def _every_rule_matters(spec: MachineSpec) -> bool:
    probe = random.Random(spec.level * 613)
    inputs = [make_input(spec, probe) for _ in range(12)]
    full = [reference(spec, x) for x in inputs]
    if len({repr(out) for out in full}) < 8:
        return False
    for variant in _variants(spec):
        differing = sum(1 for x, out in zip(inputs, full, strict=True) if reference(variant, x) != out)
        if differing * 4 < len(inputs):
            return False
    return True


# ---------------------------------------------------------------- reference

def holds(guard: Guard | None, values: dict[str, int]) -> bool:
    if guard is None:
        return True
    v = values[guard.var]
    table = {"<": v < guard.value, ">": v > guard.value, "=": v == guard.value, "!=": v != guard.value,
             "even": v % 2 == 0, "odd": v % 2 == 1}
    return table[guard.op]


def _first_rule(spec: MachineSpec, state: str, event: str, values: dict[str, int]) -> Rule | None:
    for rule in spec.rules:
        if rule.event == event and rule.state in ("", state) and holds(rule.guard, values):
            return rule
    return None


def _fire(rule: Rule, values: dict[str, int], out: list[str]) -> str:
    for kind, name, k in rule.actions:
        if kind == "emit":
            out.append(name)
        elif kind == "add":
            values[name] += k
        else:
            values[name] = k
    return rule.target


def _unmatched(spec: MachineSpec, state: str, values: dict[str, int], out: list[str]) -> str:
    if spec.unmatched == "emit":
        out.append(spec.unmatched_word)
        return state
    if spec.unmatched == "reset":
        for name in values:
            values[name] = 0
        return spec.states[0]
    return state


def reference(spec: MachineSpec, x: JsonValue) -> JsonValue:
    state = spec.states[0]
    values = {name: 0 for name in spec.variables}
    out: list[str] = []
    streak = 0
    for event in (x if isinstance(x, list) else []):
        rule = _first_rule(spec, state, str(event), values)
        new = _fire(rule, values, out) if rule else _unmatched(spec, state, values, out)
        streak = streak + 1 if new == state else 0
        state = new
        if spec.timeout and streak == spec.timeout[0]:
            state, streak = spec.timeout[1], 0
            out.append(spec.timeout[2])
    return {"output": out, "state": state, "vars": values}


# ---------------------------------------------------------------- generation and statement

def make_input(spec: MachineSpec, rng: random.Random) -> JsonValue:
    return [rng.choice(spec.events) for _ in range(rng.randint(spec.length // 2, spec.length))]


def _guard_text(guard: Guard) -> str:
    if guard.op in ("even", "odd"):
        return f"`{guard.var}` is {guard.op}"
    return f"`{guard.var}` {guard.op} {guard.value}"


def _action_text(action: tuple[str, str, int]) -> str:
    kind, name, k = action
    if kind == "emit":
        return f"output `{name}`"
    if kind == "set":
        return f"set `{name}` to {k}"
    return f"add {k} to `{name}`" if k >= 0 else f"subtract {-k} from `{name}`"


def _rule_text(index: int, rule: Rule) -> str:
    where = f"In state `{rule.state}`" if rule.state else "In any state"
    guard = f", if {_guard_text(rule.guard)}" if rule.guard else ""
    actions = ", then ".join(_action_text(a) for a in rule.actions)
    doing = f"{actions}, then go to `{rule.target}`" if actions else f"go to `{rule.target}`"
    return f"{index}. {where}, on event `{rule.event}`{guard}: {doing}."


def _unmatched_text(spec: MachineSpec) -> str:
    if spec.unmatched == "emit":
        return f"If no rule matches an event, output `{spec.unmatched_word}` and stay in the same state."
    if spec.unmatched == "reset":
        return (f"If no rule matches an event, set every counter to 0 and go to `{spec.states[0]}` "
                "(nothing is output).")
    return "If no rule matches an event, nothing happens (the event is ignored)."


def describe(spec: MachineSpec) -> str:
    counters = ", ".join(f"`{v}`" for v in spec.variables)
    lines = [
        "`x` is a JSON list of event names. Process them in order with the machine below and return "
        "`{\"output\": [...], \"state\": s, \"vars\": {...}}`: every output word in the order produced, the "
        "final state, and the final counter values (an object with every counter; empty if there are none).",
        "",
        f"States: {', '.join(f'`{s}`' for s in spec.states)}. The machine starts in `{spec.states[0]}`."
        + (f" Integer counters {counters} start at 0." if spec.variables else ""),
        "",
        "For each event, the first rule in this list (top to bottom) that matches the current state, the event "
        "and its condition fires: its actions run in the order written, then the machine moves to the target "
        "state (which may be the same state). Conditions read the counters before any action of that rule.",
        "",
        *[_rule_text(i, rule) for i, rule in enumerate(spec.rules, start=1)],
        "",
        _unmatched_text(spec),
    ]
    if spec.timeout:
        limit, target, word = spec.timeout
        lines.append(
            f"Timeout: keep a streak count, starting at 0. After each event, if the state after the event equals "
            f"the state before it the streak grows by 1, otherwise it becomes 0. When the streak reaches {limit}, "
            f"the machine moves to `{target}`, outputs `{word}`, and the streak becomes 0.")
    return "\n".join(lines)


def difficulty(spec: MachineSpec) -> float:
    guarded = sum(1 for r in spec.rules if r.guard)
    return len(spec.rules) / 2 + guarded / 2 + len(spec.variables) + (3 if spec.timeout else 0) + spec.length / 5


FAMILY: FamilyDef[MachineSpec] = FamilyDef(
    name="state_machine",
    title="State machine from prose",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    top_level=PROBED_TO,  # proven: structure rises every 3 levels and the reference stays far inside the time limit
)
