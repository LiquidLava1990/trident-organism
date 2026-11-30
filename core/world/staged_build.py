"""Family staged_build: one list pipeline that arrives in parts, one part on each sitting of this family.

Per chain (a seed base): the full rule list. A chain has STAGES parts at levels 1 to 3 and one more every 3 levels
(engine.stages_for; the seed says how many). A part adds the next share of the rules to the end of the pipeline. Part
N is graded on rules 1 to N, so a solution that only handles the new rules fails. The level sets the length of the
pipeline (one more rule every 3 levels, so never fewer rules than parts), the rules and their order.
"""

from __future__ import annotations

import random
from collections.abc import Callable
from dataclasses import dataclass, replace

from core.world.engine import PROBED_TO, STAGES, FamilyDef, JsonValue

type Rule = tuple[str, int]

NAME = "staged_build"
OPS: dict[str, Callable[[list[int], int], list[int]]] = {
    "add": lambda xs, k: [v + k for v in xs],
    "mul": lambda xs, k: [v * k for v in xs],
    "cap": lambda xs, c: [min(v, c) for v in xs],
    "floor_sub": lambda xs, k: [max(v - k, 0) for v in xs],
    "reverse": lambda xs, _: xs[::-1],
    "rotate": lambda xs, k: xs[k:] + xs[:k],
    "skip": lambda xs, n: [v for i, v in enumerate(xs, start=1) if i % n],
}
PARAMS = {"add": (1, 9), "mul": (2, 4), "cap": (8, 20), "floor_sub": (1, 9), "reverse": (0, 0), "rotate": (1, 5), "skip": (3, 5)}
WORDS = {
    "add": "Add {} to every number.",
    "mul": "Multiply every number by {}.",
    "cap": "Replace every number above {0} with {0}.",
    "floor_sub": "Subtract {} from every number, but never go below 0.",
    "reverse": "Reverse the list.",
    "rotate": "Move the first {} numbers to the end, keeping their order.",
    "skip": "Remove every {}th number, counting from 1 on the list as it is now.",
}


@dataclass(frozen=True)
class Spec:
    rules: tuple[Rule, ...]
    part: int = 1
    stages: int = STAGES

    def shown(self) -> int:
        """How many rules the statement of this part states: its share of them, all at the last part."""
        return -(-len(self.rules) * self.part // self.stages)


def build_spec(rng: random.Random, level: int) -> Spec:
    count = 3 + level // 3
    kinds = [rng.choice(sorted(OPS)) for _ in range(count)]
    return Spec(tuple((kind, rng.randint(*PARAMS[kind])) for kind in kinds))


def with_part(spec: Spec, part: int, stages: int) -> Spec:
    return replace(spec, part=part, stages=stages)


def describe(spec: Spec) -> str:
    lines = [f"{index}. {WORDS[kind].format(arg)} (part {_part_of(spec, index)})"
             for index, (kind, arg) in enumerate(spec.rules[:spec.shown()], start=1)]
    return "\n".join([
        f"This task comes in {spec.stages} parts, one on each of {spec.stages} sittings of this family. This is part "
        f"{spec.part} of {spec.stages}.",
        "Each part adds rules to the end of the list below, and the hidden cases test every rule listed, parts 1 to "
        f"{spec.part}. If `previous_solution.py` is beside this file it is your last solution: start from it and extend it.",
        "",
        "`x` is a list of integers. Apply the rules in order, each to the list the one before it returned. "
        "Return the final list of integers.",
        "", *lines,
    ])


def _part_of(spec: Spec, index: int) -> int:
    """The part that first states rule number `index` (counting from 1)."""
    return next(part for part in range(1, spec.stages + 1) if index <= replace(spec, part=part).shown())


def make_input(spec: Spec, rng: random.Random) -> JsonValue:
    return [rng.randint(0, 30) for _ in range(rng.randint(12, 20))]


def reference(spec: Spec, x: JsonValue) -> JsonValue:
    values = list(x)  # type: ignore[call-overload]
    for kind, arg in spec.rules[:spec.shown()]:
        values = OPS[kind](values, arg)
    return values


FAMILY: FamilyDef[Spec] = FamilyDef(
    name=NAME, title="Staged build", build_spec=build_spec, describe=describe, make_input=make_input,
    reference=reference, difficulty=lambda spec: float(len(spec.rules)), with_part=with_part, reserved=True,
    top_level=PROBED_TO,  # proven: structure rises every 3 levels and the reference stays far inside the time limit
)
