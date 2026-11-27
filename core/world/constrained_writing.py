"""Family constrained_writing: write a text that meets every stated constraint, checked by program.

Per seed: the text's first and last words and whether numerals count as words.
`x` gives the constraint values.
Level unlocks constraints every two levels (banned letters, an exact sentence
count, an acrostic, required words in order, a sentence length limit, numerals
with a given sum, a repeat limit) and adds one required word every three levels.

Many texts are right: the checker tokenises the answer and tests every active
constraint, accepting any text that meets them all. The reference builds one
such text from a fixed word list; a writer that ignores a constraint builds a
text that breaks it, which every hidden case set demonstrates.
"""

from __future__ import annotations

import random
import re
from dataclasses import dataclass, replace

from core.world.common import Variant, drop_variants, rule_witnesses, steps_of_three, unlocked, without
from core.world.engine import INVALID, WRONG_TYPE, FamilyDef, JsonValue

SCHEDULE = (("base", 1), ("required", 1), ("banned", 3), ("sentences", 5), ("acrostic", 7), ("order", 9), ("longest", 11),
            ("numbers", 13), ("repeat", 15))
DROPPABLE = frozenset(name for name, _ in SCHEDULE) - {"base"}
FILLER = ("big", "cold", "dark", "fast", "good", "kind", "warm", "wide", "plain", "quick", "bright", "calm", "deep",
          "fair", "glad", "high", "just", "keen", "late", "mild", "near", "open", "proud", "quiet", "rich", "safe",
          "true", "vast", "wise", "young", "every", "often", "maybe", "never", "today", "under", "above", "after",
          "again", "along", "among", "below", "early", "since", "until", "while", "about", "also", "back", "down",
          "even", "here", "just", "most", "much", "only", "over", "soon", "then", "well", "very", "yet", "now",
          "twice", "zero", "jolly", "lucky", "fuzzy", "humble", "nimble", "gentle", "simple", "steady", "sunny",
          "windy", "dusty", "misty", "rocky", "sandy", "snowy", "stormy", "frozen", "golden", "silver", "velvet")
REQUIRED = ("river", "lantern", "harbor", "meadow", "forest", "candle", "mirror", "pebble", "thunder", "orchard",
            "compass", "canyon", "garden", "island", "marble", "planet", "window", "violin", "tunnel", "ribbon")
BANNABLE = "bcdfgkmpw"
OPENINGS = ("so", "yes", "alas", "hey", "oh", "lo", "ah", "hush", "hark", "ahoy", "sure", "aye", "hi", "yo", "thus",
            "hence", "indeed", "say", "look", "listen")
CLOSINGS = ("amen", "end", "finis", "too", "there", "sir", "okay", "aloha", "adieu", "ciao", "ever", "anyway", "still",
            "forth", "hooray", "home", "afar", "away", "aside", "onward")
RULE_MARKS = {"base": "`min_words`", "required": "every word in `required`", "banned": "`banned`",
              "sentences": "`sentences`", "acrostic": "`acrostic`",
              "order": "in the order", "longest": "`max_sentence_words`", "numbers": "numeral",
              "repeat": "`max_repeat`"}
WORD = re.compile(r"[A-Za-z]+")
NUMERAL = re.compile(r"[0-9]+")
SENTENCE_END = re.compile(r"[.!?]")


@dataclass(frozen=True)
class WriteSpec:
    level: int
    mechanisms: frozenset[str]
    numerals_are_words: bool
    opening: str  # the text's first word
    closing: str  # the text's last word

    def structure(self) -> int:
        """Constraint kinds plus required words."""
        return len(self.mechanisms) + required_count(self.level)


def required_count(level: int) -> int:
    return 1 + steps_of_three(level)


def build_spec(rng: random.Random, level: int) -> WriteSpec:
    return WriteSpec(level, unlocked(SCHEDULE, level), rng.random() < 0.5, rng.choice(OPENINGS), rng.choice(CLOSINGS))


# ---------------------------------------------------------------- reading a text

def _count(spec: WriteSpec, piece: str) -> int:
    numerals = len(NUMERAL.findall(piece)) if "numbers" in spec.mechanisms and spec.numerals_are_words else 0
    return len(WORD.findall(piece)) + numerals


def sentences(spec: WriteSpec, text: str) -> list[str]:
    return [s for s in SENTENCE_END.split(text) if _count(spec, s) > 0]


def _first_seen(words: list[str], wanted: list[str]) -> list[int]:
    return [words.index(w) if w in words else -1 for w in wanted]


def broken(spec: WriteSpec, x: dict, text: str) -> list[str]:
    """The constraints `text` breaks."""
    m, words = spec.mechanisms, [w.lower() for w in WORD.findall(text)]
    parts, required = sentences(spec, text), [w.lower() for w in x["required"]]
    tests = {
        "base": x["min_words"] <= _count(spec, text) <= x["max_words"] and words[:1] == [spec.opening]
        and words[-1:] == [spec.closing],
        "required": all(w in words for w in required),
        "banned": not any(set(w) & set(x.get("banned", "")) for w in words),
        "sentences": len(parts) == x.get("sentences"),
        "acrostic": "".join((WORD.findall(p) or ["?"])[0][0].lower() for p in parts) == x.get("acrostic"),
        "order": _first_seen(words, required) == sorted(_first_seen(words, required)),
        "longest": all(_count(spec, p) <= x.get("max_sentence_words", 0) for p in parts),
        "numbers": sum(int(n) for n in NUMERAL.findall(text)) == x.get("digit_total"),
        "repeat": all(words.count(w) <= x.get("max_repeat", 0) for w in set(words)),
    }
    return [name for name, ok in tests.items() if name in m and not ok]


def check(spec: WriteSpec, x: JsonValue, expected: JsonValue, got: JsonValue) -> str | None:
    if not isinstance(got, str):
        return WRONG_TYPE
    return INVALID if broken(spec, x, got) else None  # type: ignore[arg-type]


# ---------------------------------------------------------------- writing a text

def _words(spec: WriteSpec, x: dict) -> list[str]:
    """Filler words in list order, without banned letters when that rule is known."""
    banned = set(x.get("banned", "")) if "banned" in spec.mechanisms else set()
    return [w for w in dict.fromkeys(FILLER) if not set(w) & banned]


def _heads(spec: WriteSpec, x: dict, count: int, words: list[str]) -> list[str]:
    """The first word of each sentence: a different word starting with each acrostic letter, once that rule is
    known."""
    if "acrostic" not in spec.mechanisms:
        return [spec.opening]
    heads = [spec.opening]  # the acrostic starts with the opening's letter
    for letter in x["acrostic"][1:count]:
        heads.append(next(w for w in words if w[0] == letter and w not in heads))
    return heads


def _numerals(spec: WriteSpec, x: dict) -> list[str]:
    if "numbers" not in spec.mechanisms:
        return []
    total = int(x["digit_total"])
    return [str(total // 2), str(total - total // 2)]


def compose(spec: WriteSpec, x: dict) -> str:
    """The opening and the other acrostic heads, the required words spread over the sentences, the numerals and the
    closing at the end, a filler in any sentence still without a word, then fillers up to `min_words` after each
    sentence's first word (into the shortest sentence once the length limit is known, else into the first)."""
    m = spec.mechanisms
    count = int(x["sentences"]) if "sentences" in m else 1
    required = (list(x["required"]) if "order" in m else sorted(x["required"])) if "required" in m else []
    words = _words(spec, x)
    heads = _heads(spec, x, count, words)
    body = [[h] for h in heads] + [[] for _ in range(count - len(heads))]
    for i, word in enumerate(required):
        body[i * count // len(required)].append(word)
    body[-1] += [*_numerals(spec, x), spec.closing]
    unused = [w for w in words if w not in heads]
    fillers = iter((unused if "repeat" in m else unused[:3]) * x["max_words"])  # unaware of the limit: few words
    for sentence in (s for s in body if not any(w.isalpha() for w in s)):
        sentence.insert(0, next(fillers))
    for _ in range(x["min_words"] - _count(spec, " ".join(w for s in body for w in s))):
        target = min(body, key=len) if "longest" in m else body[0]
        target.insert(1, next(fillers))
    return " ".join(" ".join(s).capitalize() + "." for s in body)


def reference(spec: WriteSpec, x: JsonValue) -> JsonValue:
    return compose(spec, x)  # type: ignore[arg-type]


# ---------------------------------------------------------------- inputs

def make_input(spec: WriteSpec, rng: random.Random) -> JsonValue:
    m = spec.mechanisms
    x: dict[str, JsonValue] = {}
    if "banned" in m:
        x["banned"] = "".join(sorted(rng.sample(sorted(set(BANNABLE) - set(spec.opening + spec.closing)), 2)))
    allowed = [w for w in REQUIRED if not set(w) & set(str(x.get("banned", "")))]
    required = rng.sample(allowed, min(len(allowed), required_count(spec.level)))
    count = rng.randint(2, 5) if "sentences" in m else 1
    x["required"] = required  # type: ignore[assignment]
    x["min_words"] = len(required) + count + rng.randint(5, 12)
    x["max_words"] = x["min_words"] + rng.randint(0, 6)  # type: ignore[operator]
    if "sentences" in m:
        x["sentences"] = count
    if "acrostic" in m:
        letters = sorted({w[0] for w in _words(spec, x)} - {spec.opening[0]})
        x["acrostic"] = spec.opening[0] + "".join(rng.sample(letters, count - 1))
    if "longest" in m:
        x["max_sentence_words"] = -(-int(x["max_words"]) // count) + rng.randint(2, 3)  # type: ignore[call-overload]
    if "numbers" in m:
        x["digit_total"] = rng.randint(10, 99)
    if "repeat" in m:
        x["max_repeat"] = rng.randint(1, 2)
    return x


# ---------------------------------------------------------------- variants and witnesses

def rule_variants(spec: WriteSpec) -> list[Variant[WriteSpec]]:
    """Each constraint ignored, and whether numerals count as words misread."""
    out = drop_variants(spec, DROPPABLE)
    if "numbers" in spec.mechanisms:
        out.append(("numeral_words", replace(spec, numerals_are_words=not spec.numerals_are_words)))
    return out


def witnesses(spec: WriteSpec, rng: random.Random) -> list[JsonValue]:
    return rule_witnesses(spec, rng, rule_variants(spec), make_input, reference, check=check, tries=30)


def mechanisms(spec: WriteSpec) -> frozenset[str]:
    return spec.mechanisms


def blind(spec: WriteSpec, unknown: frozenset[str]) -> WriteSpec:
    return without(spec, unknown)


# ---------------------------------------------------------------- statement

def _rules(spec: WriteSpec) -> list[str]:
    m = spec.mechanisms
    rules = ["It has between `min_words` and `max_words` words.",
             f"Its first word is `{spec.opening}` and its last word is `{spec.closing}`."]
    if "required" in m:
        rules.append("It uses every word in `required`.")
    if "banned" in m:
        rules.append("No word contains a letter of `banned`.")
    if "sentences" in m:
        rules.append("It has exactly `sentences` sentences.")
    if "acrostic" in m:
        rules.append("The first letters of the sentences' first words spell `acrostic`, in lower case.")
    if "order" in m:
        rules.append("The first uses of the `required` words come in the order listed.")
    if "longest" in m:
        rules.append("No sentence has more than `max_sentence_words` words.")
    if "numbers" in m:
        counted = "count" if spec.numerals_are_words else "do not count"
        rules.append(f"It contains numerals (runs of digits) that add up to `digit_total`; numerals {counted} as "
                     "words.")
    if "repeat" in m:
        rules.append("No word is used more than `max_repeat` times (ignoring case).")
    return rules


def describe(spec: WriteSpec) -> str:
    return "\n".join([
        "Write a short English-like text. A word is a run of letters a to z (any case). The text is split into "
        "sentences at every `.`, `!` or `?`; pieces without words are ignored. Word matching ignores case.",
        "",
        *[f"- {rule}" for rule in _rules(spec)],
        "",
        "Return the text as a string. Any text that meets every rule is accepted.",
    ])


def difficulty(spec: WriteSpec) -> float:
    return float(spec.structure())


def hidden_count(level: int) -> int:
    return min(8 + level // 2, 16)


FAMILY: FamilyDef[WriteSpec] = FamilyDef(
    name="constrained_writing",
    title="Write under checkable constraints",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    check=check,
    hidden_count=hidden_count,
    witnesses=witnesses,
    reserved=True,
)
