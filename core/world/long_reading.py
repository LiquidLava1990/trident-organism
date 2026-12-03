"""Family long_reading: read a generated staff log and report where someone stands.

Per seed: the people, their nicknames, the field values and the whole log,
which the statement carries. `x` asks for one person's field (on one day once
days exist). Level unlocks log entry kinds every two levels (changes,
nicknames, cancelled changes, days, group moves, swaps, scheduled changes) and
adds one person every three levels.

The reference replays the log. A log is kept only when every entry kind changes
the answer to some question; each hidden case set carries such a question for
every kind.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace
from functools import lru_cache

from core.world.common import Variant, drop_variants, steps_of_three, unlocked, without
from core.world.engine import DialectHooks, FamilyDef, GenerationError, JsonValue

SCHEDULE = (("base", 1), ("update", 1), ("alias", 3), ("cancel", 5), ("day", 7), ("group", 9), ("swap", 11),
            ("pending", 13))
DROPPABLE = frozenset(name for name, _ in SCHEDULE) - {"base"}
PEOPLE = ("Ada", "Bo", "Cy", "Di", "Ed", "Flo", "Gil", "Hal", "Ida", "Jo", "Kit", "Lev", "Mo", "Ned", "Ola", "Pia")
NICKS = ("Ace", "Buzz", "Chip", "Dot", "Fox", "Gem", "Jazz", "Moss", "Pip", "Rook", "Sky", "Tad")
FIELDS = {"team": ("red", "blue", "green", "gold", "grey"), "room": ("north", "south", "east", "west", "attic"),
          "project": ("kite", "lens", "mint", "oak", "reef")}
DAYS = 4
LOG_DRAWS = 40
ASKS = 3
SPECIAL_EACH = 3
RULE_MARKS = {"base": "starts with", "update": "changed", "alias": "goes by", "cancel": "was cancelled",
              "day": "Day 1", "group": "Everyone", "swap": "swapped", "pending": "will change"}

type Event = tuple[str, int, tuple[str, ...]]  # (kind, day, arguments)
type State = dict[tuple[str, str], str]


@dataclass(frozen=True)
class ReadSpec:
    level: int
    mechanisms: frozenset[str]
    people: tuple[str, ...]
    nicks: tuple[tuple[str, str], ...]  # (person, nickname)
    start: tuple[tuple[str, str, str], ...]  # (person, field, value)
    events: tuple[Event, ...]

    def structure(self) -> int:
        """Entry kinds plus people."""
        return len(self.mechanisms) + len(self.people)


# ---------------------------------------------------------------- replaying the log

def _who(spec: ReadSpec, name: str) -> str | None:
    """The person a name refers to, or None when it is a nickname this reader does not know."""
    if name in spec.people:
        return name
    return dict((n, p) for p, n in spec.nicks).get(name) if "alias" in spec.mechanisms else None


def _apply(spec: ReadSpec, state: State, history: list[tuple[str, str, str]], event: Event) -> None:
    kind, _, args = event
    if kind not in spec.mechanisms:
        return
    if kind in ("update", "pending"):
        person = _who(spec, args[0])
        if person is not None and kind == "update":
            history.append((person, args[1], state[(person, args[1])]))
        if person is not None:
            state[(person, args[1])] = args[2]
    elif kind == "cancel":
        person = _who(spec, args[0])
        undo = next((h for h in reversed(history) if h[:2] == (person, args[1])), None)
        if undo is not None:
            history.remove(undo)
            state[(person, args[1])] = undo[2]
    elif kind == "group":
        for p in [p for p in spec.people if state[(p, args[0])] == args[1]]:
            state[(p, args[2])] = args[3]
    elif kind == "swap":
        a, b = _who(spec, args[0]), _who(spec, args[1])
        if a is not None and b is not None:
            state[(a, args[2])], state[(b, args[2])] = state[(b, args[2])], state[(a, args[2])]


@lru_cache(maxsize=512)
def states_by_day(spec: ReadSpec) -> tuple[tuple[tuple[tuple[str, str], str], ...], ...]:
    """The state at the end of each day (index 0 is the start)."""
    state: State = {(p, f): v for p, f, v in spec.start}
    history: list[tuple[str, str, str]] = []
    out = [tuple(sorted(state.items()))]
    for day in range(1, DAYS + 1):
        due = [e for e in spec.events if e[1] == day and e[0] != "pending"]
        due += [e for e in spec.events if e[0] == "pending" and int(e[2][3]) == day]
        for event in due:
            _apply(spec, state, history, event)
        out.append(tuple(sorted(state.items())))
    return tuple(out)


def reference(spec: ReadSpec, x: JsonValue) -> JsonValue:
    data = x if isinstance(x, dict) else {}
    day = int(data.get("day", DAYS)) if "day" in spec.mechanisms else DAYS  # type: ignore[arg-type]
    state = dict(states_by_day(spec)[day])
    return [state[(str(p), str(f))] for p, f in data["ask"]]  # type: ignore[union-attr, misc]


# ---------------------------------------------------------------- log generation

def _event(spec: ReadSpec, rng: random.Random, kind: str, day: int) -> Event:
    """One random entry of `kind`; people are named by nickname half the time once nicknames exist."""
    def name(p: str) -> str:
        nick = dict(spec.nicks).get(p)
        return nick if nick and "alias" in spec.mechanisms and rng.random() < 0.7 else p

    person, other = rng.sample(spec.people, 2)
    field, other_field = rng.sample(sorted(FIELDS), 2)
    if kind == "group":
        return kind, day, (field, rng.choice(FIELDS[field]), other_field, rng.choice(FIELDS[other_field]))
    if kind == "swap":
        return kind, day, (name(person), name(other), field)
    changed = [e for e in spec.events if e[0] == "update"]
    if kind == "cancel" and changed:
        target = changed[-1][2] if rng.random() < 0.7 else rng.choice(changed)[2]
        return kind, day, (target[0], target[1])
    kind = "update" if kind == "cancel" else kind
    when = str(min(DAYS, day + rng.randint(1, 2)))
    return kind, day, (name(person), field, rng.choice(FIELDS[field]), when)


def _draw_log(rng: random.Random, level: int) -> ReadSpec:
    m = unlocked(SCHEDULE, level)
    people = tuple(rng.sample(PEOPLE, 6 + steps_of_three(level)))
    nicks = tuple(zip(people, rng.sample(NICKS, min(len(NICKS), len(people))), strict=False))
    start = tuple((p, f, rng.choice(vals)) for p in people for f, vals in sorted(FIELDS.items()))
    spec = ReadSpec(level, m, people, nicks, start, ())
    special = sorted(m - {"base", "alias", "day", "update"})
    kinds = special * SPECIAL_EACH + ["update"] * (8 + level // 3) * ("update" in m)
    rng.shuffle(kinds)
    for i, kind in enumerate(kinds):
        spec = replace(spec, events=(*spec.events, _event(spec, rng, kind, 1 + i * DAYS // len(kinds))))
    return spec


type Atom = tuple[int, str, str]  # (day, person, field)


def _atoms(spec: ReadSpec) -> list[Atom]:
    days = range(1, DAYS + 1) if "day" in spec.mechanisms else [DAYS]
    return [(d, p, f) for d in days for p in spec.people for f in sorted(FIELDS)]


def _differs(spec: ReadSpec, variant: ReadSpec) -> list[Atom]:
    """The facts a reader with `variant`'s rules gets wrong (one that ignores days reads the end of the log)."""
    theirs = states_by_day(variant)
    return [(d, p, f) for d, p, f in _atoms(spec)
            if dict(states_by_day(spec)[d])[(p, f)] != dict(theirs[d if "day" in variant.mechanisms else DAYS])[(p, f)]]


def _question(spec: ReadSpec, rng: random.Random, atom: Atom) -> JsonValue:
    """Ask about `atom` and two other facts of the same day, in random order."""
    day, person, field = atom
    others = [(p, f) for p in spec.people for f in sorted(FIELDS) if (p, f) != (person, field)]
    ask = [[person, field], *[list(pf) for pf in rng.sample(others, ASKS - 1)]]
    rng.shuffle(ask)
    return {"ask": ask, **({"day": day} if "day" in spec.mechanisms else {})}  # type: ignore[dict-item]


def build_spec(rng: random.Random, level: int) -> ReadSpec:
    """Redraw the log until every entry kind changes some answer."""
    for _ in range(LOG_DRAWS):
        spec = _draw_log(rng, level)
        if all(_differs(spec, v) for _, v in rule_variants(spec)):
            return spec
    raise GenerationError(
        f"long_reading found no log at level {level} where every entry kind matters in {LOG_DRAWS} draws. This is "
        "a World bug: add entries per day."
    )


def make_input(spec: ReadSpec, rng: random.Random) -> JsonValue:
    return _question(spec, rng, rng.choice(_atoms(spec)))


# ---------------------------------------------------------------- variants and witnesses

def rule_variants(spec: ReadSpec) -> list[Variant[ReadSpec]]:
    """Each entry kind ignored (days ignored means answering for the end of the log)."""
    return drop_variants(spec, DROPPABLE)


def witnesses(spec: ReadSpec, rng: random.Random) -> list[JsonValue]:
    """For every misreading, two questions that include a fact it gets wrong (two, as the engine drops one that
    equals a shown example)."""
    return [_question(spec, rng, rng.choice(_differs(spec, v))) for _, v in rule_variants(spec) for _ in range(2)]


def mechanisms(spec: ReadSpec) -> frozenset[str]:
    return spec.mechanisms


def blind(spec: ReadSpec, unknown: frozenset[str]) -> ReadSpec:
    return without(spec, unknown)


# ---------------------------------------------------------------- statement

def _entry_text(spec: ReadSpec, event: Event) -> str:
    kind, _, args = event
    if kind == "update":
        return f"{args[0]} changed {args[1]} to {args[2]}."
    if kind == "pending":
        return f"{args[0]} will change {args[1]} to {args[2]} on day {args[3]}."
    if kind == "cancel":
        return f"The last \"changed\" entry for {args[0]}'s {args[1]} that still stands was cancelled."
    if kind == "group":
        return f"Everyone whose {args[0]} is {args[1]} now has {args[2]} {args[3]}."
    return f"{args[0]} and {args[1]} swapped {args[2]}."


def _log(spec: ReadSpec) -> list[str]:
    lines = [f"{p} starts with " + ", ".join(f"{f} {v}" for q, f, v in spec.start if q == p) + "."
             for p in spec.people]
    if "alias" in spec.mechanisms:
        lines += [f"{p} goes by {n}." for p, n in spec.nicks]
    for day in range(1, DAYS + 1):
        entries = [_entry_text(spec, e) for e in spec.events if e[1] == day]
        if "day" in spec.mechanisms:
            lines.append(f"Day {day}:")
        lines += entries
    return lines


def _rules(spec: ReadSpec) -> list[str]:
    m, rules = spec.mechanisms, []
    if "cancel" in m:
        rules.append("A cancelled entry is undone: the field goes back to its value just before that entry.")
    if "pending" in m:
        rules.append("A scheduled change takes effect at its day, after that day's other entries.")
    return rules


def describe(spec: ReadSpec) -> str:
    when = "at the end of day `x[\"day\"]`" if "day" in spec.mechanisms else "at the end of the log"
    return "\n".join([
        "Read this staff log. Entries apply in order; later entries override earlier ones.",
        *[f"- {rule}" for rule in _rules(spec)],
        "",
        "```",
        *_log(spec),
        "```",
        "",
        f"`x[\"ask\"]` lists `[person, field]` pairs. Return the list of their values (strings) {when}, in order.",
    ])


def difficulty(spec: ReadSpec) -> float:
    return float(spec.structure())


def hidden_count(level: int) -> int:
    """Room for every misreading's two witnesses plus some random questions."""
    return min(8 + level // 2, 16)


FAMILY: FamilyDef[ReadSpec] = FamilyDef(
    name="long_reading",
    title="Read a long log closely",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    hidden_count=hidden_count,
    witnesses=witnesses,
    reserved=True,
    dialect=DialectHooks(excluded=(  # P-59: no P59 dialects
        "different signatures give one shared answer on every input that tells them all (rule U keeps 0 "
        "inputs at levels 3, 9 and 30)")),
)
