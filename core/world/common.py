"""Helpers shared by the breadth families: unlock schedules, exact fractions, rule witnesses.

Every breadth family keeps its active rule mechanisms in `spec.mechanisms`,
unlocked on a schedule so a new one arrives at least every three levels up to
level 15, and offers `rule_variants(spec)`: the spec with one stated rule
ignored or misread. `rule_witnesses` turns those variants into hidden inputs on
which each misreading gives a wrong answer, so no stated rule is decorative.
"""

from __future__ import annotations

import random
from dataclasses import replace
from fractions import Fraction
from typing import Callable, Protocol

from core.world.engine import WRONG_ANSWER, WRONG_TYPE, Checker, JsonValue, canonical

type Schedule = tuple[tuple[str, int], ...]
type Variant[S] = tuple[str, S]


class HasMechanisms(Protocol):
    mechanisms: frozenset[str]


def unlocked(schedule: Schedule, level: int) -> frozenset[str]:
    """The mechanisms whose first level is at most `level`."""
    return frozenset(name for name, first in schedule if level >= first)


def steps_of_three(level: int) -> int:
    """A count that grows by one every three levels: 0 at levels 1 to 3, 1 at 4 to 6, and so on."""
    return (level - 1) // 3


def without[S: HasMechanisms](spec: S, unknown: frozenset[str]) -> S:
    """The spec as seen by a solver that does not know the `unknown` mechanisms."""
    return replace(spec, mechanisms=spec.mechanisms - unknown)  # type: ignore[type-var]


def drop_variants[S: HasMechanisms](spec: S, droppable: frozenset[str]) -> list[Variant[S]]:
    """One variant per active droppable mechanism, with that mechanism ignored."""
    return [(name, without(spec, frozenset({name}))) for name in sorted(spec.mechanisms & droppable)]


# ---------------------------------------------------------------- exact numbers

def fraction_json(value: Fraction) -> JsonValue:
    """An exact rational as `[numerator, denominator]`, lowest terms, denominator positive."""
    return [value.numerator, value.denominator]


def is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def check_fraction(expected: JsonValue, got: JsonValue) -> str | None:
    """A `[numerator, denominator]` answer must be in lowest terms and equal the expected value."""
    if not isinstance(got, list) or len(got) != 2 or not all(is_int(v) for v in got):
        return WRONG_TYPE
    return None if canonical(got) == canonical(expected) else WRONG_ANSWER


# ---------------------------------------------------------------- witnesses

def is_wrong[S](check: Checker[S] | None, spec: S, x: JsonValue, expected: JsonValue, got: JsonValue) -> bool:
    """True when `got` fails grading against `expected` for input x."""
    if check is None:
        return canonical(got) != canonical(expected)
    return check(spec, x, expected, got) is not None


def find_input(draw: Callable[[], JsonValue], shows: Callable[[JsonValue], bool], tries: int) -> JsonValue:
    """The first drawn input that shows the behaviour; the last draw when none of `tries` does."""
    x = draw()
    for _ in range(tries - 1):
        if shows(x):
            return x
        x = draw()
    return x


def rule_witnesses[S](
    spec: S,
    rng: random.Random,
    variants: list[Variant[S]],
    make_input: Callable[[S, random.Random], JsonValue],
    reference: Callable[[S, JsonValue], JsonValue],
    *,
    check: Checker[S] | None = None,
    tries: int = 60,
) -> list[JsonValue]:
    """For every variant, a fresh input on which the variant's answer fails grading."""
    found: list[JsonValue] = []
    for _, variant in variants:
        def shows(x: JsonValue, variant: S = variant) -> bool:
            return is_wrong(check, spec, x, reference(spec, x), reference(variant, x))

        found.append(find_input(lambda: make_input(spec, rng), shows, tries))
    return found
