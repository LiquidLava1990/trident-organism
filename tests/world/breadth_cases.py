"""Per-family hooks for test_world_breadth: independent confirmation, other valid answers, near misses.

CONFIRM[name](spec, x, answer) is True when an implementation that shares no code
with the family agrees the answer is right. OTHER_VALID gives answers that differ
from the reference yet obey every rule; NEAR_MISSES gives answers one small step
away from valid, each of which the checker must refuse.
"""

from __future__ import annotations

import itertools
from fractions import Fraction
from typing import Callable

try:
    from . import alt_breadth as alt
except ImportError:  # discovered as a top-level module
    import alt_breadth as alt  # type: ignore[no-redef]

from core.world.engine import JsonValue  # noqa: E402

type Confirm = Callable[[object, JsonValue, JsonValue], bool]
type Others = Callable[[object, JsonValue, JsonValue], list[JsonValue]]
type Misses = Callable[[object, JsonValue, JsonValue], list[tuple[str, JsonValue]]]

BREADTH = ("constrained_writing", "data_analysis", "diagnosis", "estimation_and_units", "logic_grid", "long_reading",
           "negotiation_and_allocation", "operate_program", "planning", "probability", "spec_from_examples_and_text",
           "word_maths")


def _fraction_misses(spec: object, x: JsonValue, want: JsonValue) -> list[tuple[str, JsonValue]]:
    n, d = want  # type: ignore[misc]
    return [("not lowest terms", [2 * n, 2 * d]), ("float", n / d), ("off by one", [n + d, d])]


def _estimation_others(spec: object, x: JsonValue, want: JsonValue) -> list[JsonValue]:
    """Ranges that still contain the exact range and stay inside the width limit, placed differently."""
    lo, hi = alt.alt_estimation_range(spec, x)  # type: ignore[arg-type]
    room = (Fraction(2, spec.level) * (hi - lo)) * Fraction(9, 10)  # type: ignore[attr-defined]
    return [{"low": float(lo - room), "high": float(hi)}, {"low": float(lo), "high": float(hi + room)},
            {"low": float(lo - room / 2), "high": float(hi + room / 2)}]


def _estimation_misses(spec: object, x: JsonValue, want: JsonValue) -> list[tuple[str, JsonValue]]:
    lo, hi = alt.alt_estimation_range(spec, x)  # type: ignore[arg-type]
    width, room = hi - lo, Fraction(2, spec.level) * (hi - lo)  # type: ignore[attr-defined]
    return [("low too high", {"low": float(lo + width / 100), "high": float(hi)}),
            ("high too low", {"low": float(lo), "high": float(hi - width / 100)}),
            ("too wide", {"low": float(lo - room * Fraction(11, 20)), "high": float(hi + room * Fraction(11, 20))}),
            ("reversed", {"low": float(hi), "high": float(lo)}),
            ("missing key", {"low": float(lo)}), ("not numbers", {"low": str(lo), "high": str(hi)})]


def _diagnosis_others(spec: object, x: JsonValue, want: JsonValue) -> list[JsonValue]:
    """Equally cheap diagnoses of the same size or smaller, and the answer in another order."""
    cost = {p["name"]: p.get("cost", 1) for p in x["parts"]}  # type: ignore[index, union-attr]
    free = [n for n in cost if n not in set(x.get("certified", []))]  # type: ignore[union-attr]
    budget = sum(cost[n] for n in want)  # type: ignore[union-attr]
    found = [sorted(c) for size in range(len(want) + 1) for c in itertools.combinations(free, size)  # type: ignore[arg-type]
             if sum(cost[n] for n in c) == budget and sorted(c) != want and alt._diag_fits(spec, x, set(c))]  # noqa: SLF001
    return found[:3] + ([list(reversed(want))] if len(want) > 1 else [])  # type: ignore[arg-type]


def _diagnosis_misses(spec: object, x: JsonValue, want: JsonValue) -> list[tuple[str, JsonValue]]:
    names = [p["name"] for p in x["parts"]]  # type: ignore[index, union-attr]
    spare = next(n for n in names if n not in want and n not in x.get("certified", []))  # type: ignore[union-attr, operator]
    misses: list[tuple[str, JsonValue]] = [("one part too many", sorted([*want, spare])), ("unknown part", [*want, "zz"])]  # type: ignore[misc]
    if want:
        misses += [("one part missing", want[1:]), ("duplicate", [*want, want[0]])]  # type: ignore[index, misc]
    if x.get("certified"):  # type: ignore[union-attr]
        misses.append(("certified part blamed", sorted({*want, x["certified"][0]})))  # type: ignore[index, misc]
    return misses


def _planning_others(spec: object, x: JsonValue, want: JsonValue) -> list[JsonValue]:
    """Other valid plans within the bound (the bound has room above the optimum at low levels)."""
    plans = alt.alt_plans(spec, x, 0, x["bound"], 4)  # type: ignore[arg-type, index, call-overload]
    return [p for p in plans if p != want][:3]  # type: ignore[misc]


def _planning_misses(spec: object, x: JsonValue, want: JsonValue) -> list[tuple[str, JsonValue]]:
    bound = x["bound"]  # type: ignore[index, call-overload]
    over = alt.alt_plans(spec, x, bound + 1, bound + 4, 1)  # type: ignore[arg-type, operator]
    misses: list[tuple[str, JsonValue]] = [("last step missing", want[:-1]), ("unknown action", [*want, "zz"]),  # type: ignore[index, misc]
                                           ("not a list", " ".join(want))]  # type: ignore[arg-type]
    return misses + [("over the bound", plan) for plan in over]  # type: ignore[misc]


def _alloc_others(spec: object, x: JsonValue, want: JsonValue) -> list[JsonValue]:
    """Other allocations that obey every rule and reach the bound (listed only when items are few)."""
    valid = alt.alt_allocations(spec, x) or []  # type: ignore[arg-type]
    good = [a for a in valid if a != want and alt.alt_alloc_welfare(spec, x, a) >= x["bound"]]  # type: ignore[arg-type, index, call-overload]
    return good[:3]  # type: ignore[return-value]


def _alloc_misses(spec: object, x: JsonValue, want: JsonValue) -> list[tuple[str, JsonValue]]:
    """One item moved to another agent where that breaks a rule or the bound, plus malformed answers."""
    moved = [{**want, item: agent} for item in want for agent in spec.agents if agent != want[item]]  # type: ignore[attr-defined, union-attr, index, misc]
    broken = [m for m in moved if not alt.alt_alloc_obeys(spec, x, m) or  # type: ignore[arg-type]
              alt.alt_alloc_welfare(spec, x, m) < x["bound"]][:3]  # type: ignore[arg-type, index, call-overload]
    first = sorted(want)[0]  # type: ignore[arg-type]
    misses: list[tuple[str, JsonValue]] = [("item missing", {k: v for k, v in want.items() if k != first}),  # type: ignore[union-attr]
                                           ("unknown agent", {**want, first: "zz"})]  # type: ignore[dict-item]
    return misses + [("one item moved", m) for m in broken]


def _writing_others(spec: object, x: JsonValue, want: JsonValue) -> list[JsonValue]:
    """Rewordings that still meet every rule: other end marks, upper case, one more word where there is room."""
    text = str(want)
    candidates = [text.replace(".", "!"), text.upper(), text.replace(".", " zest.", 1), text.replace(".", " oh.", 1)]
    return [c for c in candidates if c != text and alt.alt_writing_ok(spec, x, c)]  # type: ignore[arg-type]


def _writing_misses(spec: object, x: JsonValue, want: JsonValue) -> list[tuple[str, JsonValue]]:
    """Texts one step from valid, each checked to break a rule independently of the family."""
    text, last = str(want), str(x["required"][-1])  # type: ignore[index, call-overload]
    candidates = [("required word dropped", text.replace(last, "", 1)), ("not a string", text.split()),
                  ("too many words", text.replace(".", " " + " ".join(["zest"] * 40) + ".", 1)),
                  ("two sentences merged", text.replace(".", ",", 1)), ("banned letter", text.replace(".", " bdfgkmpw.", 1)),
                  ("numeral off by one", text.replace("1", "2", 1) if "1" in text else text + " 1."),
                  ("first word changed", "Zest " + text.split(" ", 1)[1]), ("last word dropped", text.rsplit(" ", 1)[0] + ".")]
    return [(label, c) for label, c in candidates if not alt.alt_writing_ok(spec, x, c)]  # type: ignore[arg-type]


CONFIRM: dict[str, Confirm] = {
    "constrained_writing": alt.alt_writing_ok,  # type: ignore[dict-item]
    "diagnosis": alt.alt_diagnosis_confirms,  # type: ignore[dict-item]
    "data_analysis": lambda spec, x, want: alt.alt_data_analysis(spec, x) == want,  # type: ignore[arg-type]
    "estimation_and_units": alt.alt_estimation_confirms,  # type: ignore[dict-item]
    "logic_grid": alt.alt_logic_grid_confirms,  # type: ignore[dict-item]
    "long_reading": lambda spec, x, want: alt.alt_long_reading(spec, x) == want,  # type: ignore[arg-type]
    "negotiation_and_allocation": alt.alt_alloc_confirms,  # type: ignore[dict-item]
    "operate_program": lambda spec, x, want: alt.alt_operate_program(spec, x) == want,  # type: ignore[arg-type]
    "planning": alt.alt_planning_confirms,  # type: ignore[dict-item]
    "probability": lambda spec, x, want: alt.alt_probability(spec, x) == want,  # type: ignore[arg-type]
    "spec_from_examples_and_text": alt.alt_tariff_confirms,  # type: ignore[dict-item]
    "word_maths": lambda spec, x, want: alt.alt_word_maths(spec, x) == want,  # type: ignore[arg-type]
}
OTHER_VALID: dict[str, Others] = {
    "constrained_writing": _writing_others,
    "diagnosis": _diagnosis_others,
    "estimation_and_units": _estimation_others,
    "negotiation_and_allocation": _alloc_others,
    "planning": _planning_others,
}
NEAR_MISSES: dict[str, Misses] = {
    "constrained_writing": _writing_misses,
    "diagnosis": _diagnosis_misses,
    "estimation_and_units": _estimation_misses,
    "negotiation_and_allocation": _alloc_misses,
    "planning": _planning_misses,
    "word_maths": _fraction_misses,
}
SPEC_LIMIT: dict[str, int] = {"long_reading": 4000, "planning": 3600}
