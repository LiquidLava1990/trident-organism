"""Family probability: exact probability and expected value of a generated dice-and-urn game.

Per seed: which event is asked about (at least, more than, exactly or at most a
target), whether the lowest die is dropped, whether urn draws are put back, and
whether a bust happens above or at the limit. Level unlocks rules every two
levels (rerolls, a matching bonus, an urn, a conditional question, a bust
limit, a second chance, a coin streak) and from level 16 adds one urn colour
every three levels. Answers are exact fractions computed with integer weights.

Every stated rule and convention bites: each hidden case set carries a witness
on which ignoring it changes the answer.
"""

from __future__ import annotations

import itertools
import math
import random
from dataclasses import dataclass, replace
from fractions import Fraction

from core.world.common import Variant, drop_variants, fraction_json, rule_witnesses, steps_of_three, unlocked, without
from core.world.engine import FamilyDef, JsonValue

SCHEDULE = (("dice", 1), ("reroll", 3), ("bonus", 5), ("urn", 7), ("condition", 9), ("bust", 11), ("retry", 13),
            ("streak", 15))
DROPPABLE = frozenset(name for name, _ in SCHEDULE) - {"dice"}
EVENTS = ("at_least", "more_than", "exactly", "at_most")
EVENT_TEXT = {"at_least": "at least", "more_than": "more than", "exactly": "exactly", "at_most": "at most"}
EVENT_MISREAD = {"at_least": "more_than", "more_than": "at_least", "exactly": "at_least", "at_most": "more_than"}
COLOURS = ("red", "blue", "green", "white", "black", "amber", "violet", "grey", "pink", "teal", "gold")
RULE_MARKS = {"dice": "dice score", "reroll": "rerolled once", "bonus": "all dice show the same",
              "urn": "drawn from the urn", "condition": "given that", "bust": "busts", "retry": "Second chance",
              "streak": "coin"}

type Dist = dict[tuple[bool, int], int]  # (condition holds, score) -> integer weight


@dataclass(frozen=True)
class ProbSpec:
    level: int
    mechanisms: frozenset[str]
    event: str
    drop_lowest: bool
    replace_draws: bool
    bust_at: bool  # True: the score busts when it reaches the limit; False: when it exceeds it
    colours: tuple[str, ...]
    base: int  # points every game adds at the very end

    def structure(self) -> int:
        """Rules plus urn colours."""
        return len(self.mechanisms) + len(self.colours)


def colour_count(level: int) -> int:
    return 2 + max(0, steps_of_three(level) - 4)


def build_spec(rng: random.Random, level: int) -> ProbSpec:
    return ProbSpec(level, unlocked(SCHEDULE, level), rng.choice(EVENTS), rng.random() < 0.5, rng.random() < 0.5,
                    rng.random() < 0.5, tuple(rng.sample(COLOURS, colour_count(level))), rng.randint(0, 20))


# ---------------------------------------------------------------- exact distributions with integer weights

def _die(spec: ProbSpec, x: dict[str, JsonValue]) -> tuple[dict[int, int], int]:
    """Weights of one die's final face, and their total."""
    sides = int(x["sides"])  # type: ignore[arg-type]
    if "reroll" not in spec.mechanisms:
        return {v: 1 for v in range(1, sides + 1)}, sides
    low = int(x["reroll_max"])  # type: ignore[arg-type]
    return {v: (sides if v > low else 0) + low for v in range(1, sides + 1)}, sides * sides


def _roll(spec: ProbSpec, x: dict[str, JsonValue]) -> tuple[Dist, int]:
    """(first die meets the condition, dice score) after rerolls, dropping and the matching bonus."""
    weights, total = _die(spec, x)
    dice = int(x["dice"])  # type: ignore[arg-type]
    given = int(x.get("given", 1)) if "condition" in spec.mechanisms else 1  # type: ignore[arg-type]
    out: Dist = {}
    for faces in itertools.product(weights, repeat=dice):
        score = sum(faces) - (min(faces) if spec.drop_lowest else 0)
        if "bonus" in spec.mechanisms and len(set(faces)) == 1:
            score += int(x["bonus"])  # type: ignore[arg-type]
        key = (faces[0] >= given, score)
        out[key] = out.get(key, 0) + math.prod(weights[f] for f in faces)
    return out, total ** dice


def _retry(spec: ProbSpec, x: dict[str, JsonValue], dist: Dist, total: int) -> tuple[Dist, int]:
    """Scores below the threshold are replaced by a fresh roll's score (the condition stays the first roll's)."""
    below = int(x["retry_below"])  # type: ignore[arg-type]
    fresh: dict[int, int] = {}
    for (_, score), w in dist.items():
        fresh[score] = fresh.get(score, 0) + w
    out: Dist = {}
    for (cond, score), w in dist.items():
        options = fresh.items() if score < below else ((score, total),)
        for new, v in options:
            out[(cond, new)] = out.get((cond, new), 0) + w * v
    return out, total * total


def _urn(spec: ProbSpec, x: dict[str, JsonValue]) -> tuple[dict[int, int], int]:
    """Points from the draws: weights over the points total."""
    counts = [int(x["urn"][c]) for c in spec.colours]  # type: ignore[index, call-overload]
    points = [int(x["points"][c]) for c in spec.colours]  # type: ignore[index, call-overload]
    draws, size = int(x["draws"]), sum(counts)  # type: ignore[arg-type]
    out: dict[int, int] = {}
    for taken in _compositions(draws, len(counts)):
        if spec.replace_draws:
            w = math.factorial(draws) * math.prod(c ** k for c, k in zip(counts, taken, strict=True))
            w //= math.prod(math.factorial(k) for k in taken)
        else:
            w = math.prod(math.comb(c, k) for c, k in zip(counts, taken, strict=True))
        gained = sum(p * k for p, k in zip(points, taken, strict=True))
        out[gained] = out.get(gained, 0) + w
    return out, (size ** draws if spec.replace_draws else math.comb(size, draws))


def _compositions(total: int, parts: int) -> list[tuple[int, ...]]:
    if parts == 1:
        return [(total,)]
    return [(k, *rest) for k in range(total + 1) for rest in _compositions(total - k, parts - 1)]


def _streak(x: dict[str, JsonValue]) -> tuple[dict[int, int], int]:
    """Heads before the first tail, at most `max_flips` flips; each head adds points."""
    a, b = (int(v) for v in x["heads"])  # type: ignore[union-attr]
    flips, each = int(x["max_flips"]), int(x["head_points"])  # type: ignore[arg-type]
    out = {h * each: a ** h * (b - a) * b ** (flips - h - 1) for h in range(flips)}
    out[flips * each] = out.get(flips * each, 0) + a ** flips
    return out, b ** flips


def _add(dist: Dist, total: int, extra: tuple[dict[int, int], int]) -> tuple[Dist, int]:
    gains, scale = extra
    out: Dist = {}
    for (cond, score), w in dist.items():
        for gain, v in gains.items():
            out[(cond, score + gain)] = out.get((cond, score + gain), 0) + w * v
    return out, total * scale


def final_distribution(spec: ProbSpec, x: dict[str, JsonValue]) -> Dist:
    dist, total = _roll(spec, x)
    if "retry" in spec.mechanisms:
        dist, total = _retry(spec, x, dist, total)
    if "urn" in spec.mechanisms:
        dist, total = _add(dist, total, _urn(spec, x))
    if "streak" in spec.mechanisms:
        dist, total = _add(dist, total, _streak(x))
    if "bust" not in spec.mechanisms:
        return dist
    limit = int(x["limit"])  # type: ignore[arg-type]
    out: Dist = {}
    for (cond, score), w in dist.items():
        busted = score >= limit if spec.bust_at else score > limit
        key = (cond, 0 if busted else score)
        out[key] = out.get(key, 0) + w
    return out


def _event(spec: ProbSpec, score: int, target: int) -> bool:
    return {"at_least": score >= target, "more_than": score > target, "exactly": score == target,
            "at_most": score <= target}[spec.event]


def reference(spec: ProbSpec, x: JsonValue) -> JsonValue:
    data = x if isinstance(x, dict) else {}
    dist = final_distribution(spec, data)
    target = int(data["target"])  # type: ignore[arg-type]
    kept: dict[int, int] = {}
    for (cond, score), w in dist.items():
        if cond:
            kept[score + spec.base] = kept.get(score + spec.base, 0) + w
    whole = sum(kept.values())
    hits = sum(w for score, w in kept.items() if _event(spec, score, target))
    mean = sum(score * w for score, w in kept.items())
    return {"probability": fraction_json(Fraction(hits, whole)), "expected": fraction_json(Fraction(mean, whole))}


# ---------------------------------------------------------------- variants and witnesses

def rule_variants(spec: ProbSpec) -> list[Variant[ProbSpec]]:
    """Each rule ignored, and each per-seed convention misread."""
    out = [("event", replace(spec, event=EVENT_MISREAD[spec.event])),
           ("drop_lowest", replace(spec, drop_lowest=not spec.drop_lowest))]
    if "urn" in spec.mechanisms:
        out.append(("replacement", replace(spec, replace_draws=not spec.replace_draws)))
    if "bust" in spec.mechanisms:
        out.append(("bust_edge", replace(spec, bust_at=not spec.bust_at)))
    return out + drop_variants(spec, DROPPABLE)


def witnesses(spec: ProbSpec, rng: random.Random) -> list[JsonValue]:
    return rule_witnesses(spec, rng, rule_variants(spec), make_input, reference, tries=20)


def mechanisms(spec: ProbSpec) -> frozenset[str]:
    return spec.mechanisms


def blind(spec: ProbSpec, unknown: frozenset[str]) -> ProbSpec:
    return without(spec, unknown)


# ---------------------------------------------------------------- inputs

def make_input(spec: ProbSpec, rng: random.Random) -> JsonValue:
    m = spec.mechanisms
    dice, sides = rng.randint(2, 3), rng.randint(4, 8)
    x: dict[str, JsonValue] = {"dice": dice, "sides": sides}
    if "reroll" in m:
        x["reroll_max"] = rng.randint(1, sides - 2)
    if "bonus" in m:
        x["bonus"] = rng.randint(1, 6)
    if "urn" in m:
        x["urn"] = {c: rng.randint(1, 5) for c in spec.colours}
        x["points"] = {c: rng.randint(0, 4) for c in spec.colours}
        x["draws"] = rng.randint(2, min(3, sum(x["urn"].values())))  # type: ignore[union-attr]
    if "condition" in m:
        x["given"] = rng.randint(2, sides)
    if "retry" in m:
        x["retry_below"] = rng.randint(dice + 1, dice * sides // 2 + 2)
    if "streak" in m:
        b = rng.randint(2, 6)
        x["heads"], x["max_flips"], x["head_points"] = [rng.randint(1, b - 1), b], rng.randint(1, 3), rng.randint(1, 4)
    top = max(score for _, score in final_distribution(without(spec, frozenset({"bust"})), x))
    if "bust" in m:
        x["limit"] = rng.randint(top // 2 + 1, max(top // 2 + 1, top - 1))
    x["target"] = spec.base + rng.randint(max(1, top // 4), max(1, top * 3 // 4))
    return x


# ---------------------------------------------------------------- statement

def _rules(spec: ProbSpec) -> list[str]:
    m = spec.mechanisms
    drop = " minus the lowest die (one die if several tie)" if spec.drop_lowest else ""
    lines = []
    if "reroll" in m:
        lines.append("Every die showing at most `reroll_max` is rerolled once; the new face stands, even if low.")
    lines.append(f"The dice score is the sum of the final faces{drop}.")
    if "bonus" in m:
        lines.append("If all dice show the same final face, add `bonus` to the score.")
    if "retry" in m:
        lines.append("Second chance: if the score so far is below `retry_below`, all dice are rolled again (with the "
                     "same reroll and bonus rules) and the new dice score replaces it. This happens at most once.")
    if "urn" in m:
        how = "each ball is put back before the next draw" if spec.replace_draws else "balls are not put back"
        lines.append(f"Then `draws` balls are drawn from the urn, one at a time ({how}). `urn` maps each colour to "
                     "its ball count and `points` maps each colour to the points one ball of it adds.")
    if "streak" in m:
        lines.append("Then a coin with heads probability `heads[0]` / `heads[1]` is flipped until the first tails "
                     "or until `max_flips` flips; every head adds `head_points`.")
    if "bust" in m:
        edge = "reaches or exceeds" if spec.bust_at else "exceeds"
        lines.append(f"Finally the player busts if the score {edge} `limit`: the score becomes 0.")
    return lines


def describe(spec: ProbSpec) -> str:
    condition = ("Both answers are given that the first die of the first roll shows at least `given` after its "
                 "reroll (a conditional probability and a conditional expectation)." if "condition" in spec.mechanisms
                 else "")
    return "\n".join([
        "`x` describes one game. Roll `dice` fair dice with faces 1 to `sides`. All random events are independent.",
        "",
        *[f"- {line}" for line in _rules(spec)],
        "",
        f"The final score is the score from these rules plus {spec.base}.",
        f"Return `{{\"probability\": P, \"expected\": E}}`: P is the probability that the final score is "
        f"{EVENT_TEXT[spec.event]} `target`, and E is the expected final score. {condition}".rstrip(),
        "Both are exact fractions `[numerator, denominator]` in lowest terms with a positive denominator.",
    ])


def difficulty(spec: ProbSpec) -> float:
    return float(spec.structure())


def hidden_count(level: int) -> int:
    return min(8 + level // 2, 16)


FAMILY: FamilyDef[ProbSpec] = FamilyDef(
    name="probability",
    title="Exact probability of a generated game",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    hidden_count=hidden_count,
    witnesses=witnesses,
    reserved=True,
)
