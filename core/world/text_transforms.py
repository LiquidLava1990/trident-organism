"""Family text_transforms: composed string rules, chosen and parameterised per seed.

Per seed: which operations, their parameters and order, and the rules around
them. Levels add mechanisms, not length: plain steps (level 1), chains of
conditions where the first that holds wins (level 3), per-word rule lists
(level 5) with exceptions (level 7), a switch that carries state from word to
word (level 9), per-word sub-pipelines (level 11) and chains with two or more
conditions (level 13). The count of rule units (operations, conditions,
exceptions, switches, compositions) is level + 1, and every rule is checked
to fire and change the text on typical inputs.
"""

from __future__ import annotations

import random
import string
from collections import Counter
from dataclasses import dataclass, replace
from typing import Callable

from core.world.engine import FamilyDef, GenerationError, JsonValue

type Args = tuple[int | str, ...]

VOWELS = "aeiouAEIOU"
LETTERS = string.ascii_letters
MAX_LEN = 48  # inputs stop growing here; levels add rules instead
TIERS = {"chain": 3, "words": 5, "exception": 7, "toggle": 9, "each": 11, "long_chain": 13}
WHOLE_ONLY = frozenset({"sort_words", "reverse_words", "reverse_each", "capitalize"})
MAX_PLAIN = 5
MAX_BRANCHES = 3  # conditions per chain and rules per word list; beyond this the level adds another step
MAX_SUB_OPS = 4
PROBES = 24
MIN_FIRES = 3  # probes on which every rule must fire and change the text
MAX_DRAWS = 200
REPAIR_ROUNDS = 12
TOP_LEVEL = 69  # proven (P-56): 140 seeds draw here; at 72 one of 40 found no spec whose every rule fires


@dataclass(frozen=True)
class OpKind:
    apply: Callable[[str, Args], str]
    describe: Callable[[Args], str]
    sample: Callable[[random.Random], Args]


@dataclass(frozen=True)
class Op:
    kind: str
    args: Args


@dataclass(frozen=True)
class Cond:
    """A condition on the current string (chains) or on one word (word rules, switches)."""

    kind: str
    arg: int | str


def _shift_letter(ch: str, k: int) -> str:
    if "a" <= ch <= "z":
        return chr((ord(ch) - 97 + k) % 26 + 97)
    if "A" <= ch <= "Z":
        return chr((ord(ch) - 65 + k) % 26 + 65)
    return ch


def _rotate(s: str, k: int) -> str:
    if not s:
        return s
    k %= len(s)
    return s[k:] + s[:k]


def _interleave(s: str) -> str:
    half = (len(s) + 1) // 2
    left, right = s[:half], s[half:]
    out = []
    for i, ch in enumerate(left):
        out.append(ch)
        if i < len(right):
            out.append(right[i])
    return "".join(out)


def _dedupe(s: str) -> str:
    out: list[str] = []
    for ch in s:
        if not out or out[-1] != ch:
            out.append(ch)
    return "".join(out)


def _run_length(s: str, k: int) -> str:
    out: list[str] = []
    i = 0
    while i < len(s):
        j = i
        while j < len(s) and s[j] == s[i]:
            j += 1
        run = j - i
        out.append(s[i] + str(run) if run >= k else s[i:j])
        i = j
    return "".join(out)


def _sort_words(s: str, mode: int) -> str:
    words = s.split(" ")
    if mode == 0:
        return " ".join(sorted(words, key=lambda w: (len(w), w)))
    return " ".join(sorted(words, key=lambda w: (-len(w), w)))


def _nth_upper(s: str, n: int) -> str:
    return "".join(ch.upper() if i % n == 0 else ch for i, ch in enumerate(s))


def _swap_pairs(s: str) -> str:
    chars = list(s)
    for i in range(0, len(chars) - 1, 2):
        chars[i], chars[i + 1] = chars[i + 1], chars[i]
    return "".join(chars)


def _words(s: str, fn: Callable[[str], str]) -> str:
    return " ".join(fn(w) for w in s.split(" "))


def _capitalize(w: str) -> str:
    return w[:1].upper() + w[1:].lower()


WORD_NOTE = (
    "Words: split the current string at every space character (so two adjacent spaces "
    "give an empty word), transform, and join back with single spaces."
)

OPS: dict[str, OpKind] = {
    "reverse": OpKind(
        lambda s, a: s[::-1], lambda a: "Reverse the whole string.", lambda r: ()),
    "caesar": OpKind(
        lambda s, a: "".join(_shift_letter(c, int(a[0])) for c in s),
        lambda a: f"Shift every ASCII letter forward by {a[0]} places in the alphabet, wrapping "
        "z to a and Z to A and keeping its case. Other characters are unchanged.",
        lambda r: (r.randint(1, 25),)),
    "swapcase": OpKind(
        lambda s, a: "".join(c.lower() if c.isupper() else c.upper() for c in s),
        lambda a: "Swap the case of every ASCII letter.", lambda r: ()),
    "rotate": OpKind(
        lambda s, a: _rotate(s, int(a[0])),
        lambda a: f"Rotate left by {a[0]}: move the first ({a[0]} mod length) characters to the "
        "end, in order. An empty string stays empty.",
        lambda r: (r.randint(1, 9),)),
    "drop_vowels": OpKind(
        lambda s, a: "".join(c for c in s if c not in VOWELS),
        lambda a: "Delete every vowel (a, e, i, o, u in either case).", lambda r: ()),
    "drop_digits": OpKind(
        lambda s, a: "".join(c for c in s if not c.isdigit()),
        lambda a: "Delete every digit 0-9.", lambda r: ()),
    "dedupe": OpKind(
        lambda s, a: _dedupe(s),
        lambda a: "Collapse every run of identical adjacent characters to a single character "
        "(case-sensitive, spaces included).", lambda r: ()),
    "sort_words": OpKind(
        lambda s, a: _sort_words(s, int(a[0])),
        lambda a: WORD_NOTE + " Sort the words by "
        + ("increasing length" if a[0] == 0 else "decreasing length")
        + ", ties broken by plain character-code order (Python string comparison).",
        lambda r: (r.randint(0, 1),)),
    "reverse_words": OpKind(
        lambda s, a: " ".join(reversed(s.split(" "))),
        lambda a: WORD_NOTE + " Reverse the order of the words.", lambda r: ()),
    "reverse_each": OpKind(
        lambda s, a: _words(s, lambda w: w[::-1]),
        lambda a: WORD_NOTE + " Reverse the characters inside each word.", lambda r: ()),
    "capitalize": OpKind(
        lambda s, a: _words(s, _capitalize),
        lambda a: WORD_NOTE + " In each word make the first character upper case and every "
        "other character lower case (digits are unaffected).", lambda r: ()),
    "replace": OpKind(
        lambda s, a: s.replace(str(a[0]), str(a[1])),
        lambda a: f"Replace every `{a[0]}` with `{a[1]}` (case-sensitive).",
        lambda r: tuple(r.sample("abcdeilmnorstu", 2))),
    "nth_upper": OpKind(
        lambda s, a: _nth_upper(s, int(a[0])),
        lambda a: f"Upper-case the character at every 0-based position divisible by {a[0]} "
        "(positions 0, " + f"{a[0]}, {2 * int(a[0])}, ...). Non-letters are unchanged.",
        lambda r: (r.randint(2, 5),)),
    "digit_shift": OpKind(
        lambda s, a: "".join(str((int(c) + int(a[0])) % 10) if c.isdigit() else c for c in s),
        lambda a: f"Replace every digit d by (d + {a[0]}) mod 10.",
        lambda r: (r.randint(1, 9),)),
    "interleave": OpKind(
        lambda s, a: _interleave(s),
        lambda a: "Split the string into a first half of ceil(n/2) characters and a second "
        "half of the rest, then interleave: first[0], second[0], first[1], second[1], ... "
        "(the first half's extra character, if any, comes last).", lambda r: ()),
    "run_length": OpKind(
        lambda s, a: _run_length(s, int(a[0])),
        lambda a: f"Replace every maximal run of the same character of length at least {a[0]} "
        "by that character followed by the run length in decimal. Shorter runs stay as they are. "
        "Runs are found in one left-to-right pass over the current string.",
        lambda r: (r.randint(2, 3),)),
    "swap_pairs": OpKind(
        lambda s, a: _swap_pairs(s),
        lambda a: "Swap the characters at positions 0 and 1, 2 and 3, and so on. A final "
        "unpaired character stays in place.", lambda r: ()),
}

@dataclass(frozen=True)
class CondKind:
    holds: Callable[[str, int | str], bool]
    describe: Callable[[int | str], str]


CONDS: dict[str, CondKind] = {
    "contains": CondKind(lambda s, a: str(a) in s, lambda a: f"the current string contains `{a}`"),
    "even_len": CondKind(lambda s, a: len(s) % 2 == 0, lambda a: "the current length is even"),
    "digits_over": CondKind(
        lambda s, a: sum(c.isdigit() for c in s) > int(a),
        lambda a: f"the current string has more than {a} digits"),
    "starts_vowel": CondKind(
        lambda s, a: bool(s) and s[0] in VOWELS,
        lambda a: "the current string starts with a vowel (either case)"),
}


@dataclass(frozen=True)
class WordCondKind:
    holds: Callable[[str, int | str], bool]
    describe: Callable[[int | str], str]
    sample: Callable[[random.Random], int | str]


WORD_CONDS: dict[str, WordCondKind] = {
    "has_digit": WordCondKind(lambda w, a: any(c.isdigit() for c in w), lambda a: "contains a digit", lambda r: 0),
    "starts_vowel": WordCondKind(lambda w, a: bool(w) and w[0] in VOWELS,
                                 lambda a: "starts with a vowel (either case)", lambda r: 0),
    "longer": WordCondKind(lambda w, a: len(w) > int(a), lambda a: f"is longer than {a} characters",
                           lambda r: r.randint(2, 4)),
    "even_len": WordCondKind(lambda w, a: len(w) % 2 == 0,
                             lambda a: "has an even number of characters (an empty word counts as even)", lambda r: 0),
    "contains": WordCondKind(lambda w, a: str(a) in w, lambda a: f"contains `{a}`", lambda r: r.choice("aeiorst")),
    "upper_first": WordCondKind(lambda w, a: w[:1].isupper(), lambda a: "starts with an upper-case letter",
                                lambda r: 0),
}


# ---------------------------------------------------------------- step kinds

@dataclass(frozen=True)
class Plain:
    op: Op

    def units(self) -> int:
        return 1


@dataclass(frozen=True)
class Chain:
    """Conditions on the whole string, tried in order; the first that holds picks its operation."""

    branches: tuple[tuple[Cond, Op], ...]
    otherwise: Op

    def units(self) -> int:
        return 2 * len(self.branches) + 1


@dataclass(frozen=True)
class Words:
    """Per word: an exception leaves the word alone, else the first rule whose condition holds applies."""

    rules: tuple[tuple[Cond, Op], ...]
    exception: Cond | None

    def units(self) -> int:
        return 2 * len(self.rules) + (1 if self.exception else 0)


@dataclass(frozen=True)
class Toggle:
    """A switch, off at the start, flipped by every word that meets the trigger; words seen while on are changed."""

    trigger: Cond
    op: Op

    def units(self) -> int:
        return 3


@dataclass(frozen=True)
class EachWord:
    """A sub-pipeline applied to every word separately."""

    ops: tuple[Op, ...]

    def units(self) -> int:
        return len(self.ops) + 1


type Step = Plain | Chain | Words | Toggle | EachWord
type Log = Counter[tuple[int, str]] | None


@dataclass(frozen=True)
class TextSpec:
    level: int
    steps: tuple[Step, ...]
    max_len: int

    def structure(self) -> int:
        """Rule units: operations, conditions, exceptions, switches and compositions."""
        return sum(step.units() for step in self.steps)


# ---------------------------------------------------------------- reference

def run_op(op: Op, text: str) -> str:
    return OPS[op.kind].apply(text, op.args)


def word_holds(cond: Cond, word: str) -> bool:
    return WORD_CONDS[cond.kind].holds(word, cond.arg)


def _note(log: Log, index: int, part: str, before: str, after: str) -> None:
    """Count a rule part that fired and changed its text (used only to check that every rule matters)."""
    if log is not None and before != after:
        log[(index, part)] += 1


def _apply_chain(step: Chain, text: str, log: Log, index: int) -> str:
    for j, (cond, op) in enumerate(step.branches):
        if CONDS[cond.kind].holds(text, cond.arg):
            out = run_op(op, text)
            _note(log, index, f"branch{j}", text, out)
            return out
    out = run_op(step.otherwise, text)
    _note(log, index, "otherwise", text, out)
    return out


def _word_by_rules(step: Words, word: str, log: Log, index: int) -> str:
    for j, (cond, op) in enumerate(step.rules):
        if word_holds(cond, word):
            out = run_op(op, word)
            _note(log, index, f"rule{j}", word, out)
            return out
    return word


def _apply_words(step: Words, text: str, log: Log, index: int) -> str:
    out = []
    for word in text.split(" "):
        if step.exception is not None and word_holds(step.exception, word):
            _note(log, index, "exception", word, _word_by_rules(step, word, None, index))
            out.append(word)
        else:
            out.append(_word_by_rules(step, word, log, index))
    return " ".join(out)


def _apply_toggle(step: Toggle, text: str, log: Log, index: int) -> str:
    on, out = False, []
    for word in text.split(" "):
        on = on != word_holds(step.trigger, word)
        changed = run_op(step.op, word)
        _note(log, index, "on" if on else "off", word, changed)
        out.append(changed if on else word)
    return " ".join(out)


def _apply_each(step: EachWord, text: str, log: Log, index: int) -> str:
    out = []
    for word in text.split(" "):
        for j, op in enumerate(step.ops):
            changed = run_op(op, word)
            _note(log, index, f"op{j}", word, changed)
            word = changed
        out.append(word)
    return " ".join(out)


def _apply_plain(step: Plain, text: str, log: Log, index: int) -> str:
    return run_op(step.op, text)


APPLY: dict[type, Callable[[Step, str, Log, int], str]] = {  # type: ignore[type-arg]
    Plain: _apply_plain, Chain: _apply_chain, Words: _apply_words, Toggle: _apply_toggle, EachWord: _apply_each,
}


def run_steps(steps: tuple[Step, ...], text: str, log: Log = None) -> str:
    for index, step in enumerate(steps):
        text = APPLY[type(step)](step, text, log, index)
    return text


def reference(spec: TextSpec, x: JsonValue) -> JsonValue:
    return run_steps(spec.steps, str(x))


# ---------------------------------------------------------------- generation

def _sample_op(rng: random.Random, previous: str = "", word_level: bool = False) -> Op:
    kinds = [k for k in sorted(OPS) if k != previous and not (word_level and k in WHOLE_ONLY)]
    kind = rng.choice(kinds)
    return Op(kind, OPS[kind].sample(rng))


def _sample_cond(rng: random.Random) -> Cond:
    kind = rng.choice(sorted(CONDS))
    arg: int | str = 0
    if kind == "contains":
        arg = rng.choice("aeiorst")
    elif kind == "digits_over":
        arg = rng.randint(1, 4)
    return Cond(kind, arg)


def _word_cond(rng: random.Random) -> Cond:
    kind = rng.choice(sorted(WORD_CONDS))
    return Cond(kind, WORD_CONDS[kind].sample(rng))


def _word_rule(rng: random.Random) -> tuple[Cond, Op]:
    return _word_cond(rng), _sample_op(rng, word_level=True)


def _required(rng: random.Random, level: int) -> list[Step]:
    """One step of every mechanism unlocked at this level."""
    steps: list[Step] = []
    if level >= TIERS["chain"]:
        branches = 2 if level >= TIERS["long_chain"] else 1
        steps.append(Chain(tuple((_sample_cond(rng), _sample_op(rng)) for _ in range(branches)), _sample_op(rng)))
    if level >= TIERS["words"]:
        exception = _word_cond(rng) if level >= TIERS["exception"] else None
        steps.append(Words((_word_rule(rng),), exception))
    if level >= TIERS["toggle"]:
        steps.append(Toggle(_word_cond(rng), _sample_op(rng, word_level=True)))
    if level >= TIERS["each"]:
        steps.append(EachWord(tuple(_sample_op(rng, word_level=True) for _ in range(2))))
    return steps


def _new_steps(left: int, level: int) -> list[tuple[str, int]]:
    """Composite steps that fit in `left` more units at this level."""
    costs = {"new_chain": (3, TIERS["chain"]), "new_words": (2, TIERS["words"]), "new_toggle": (3, TIERS["toggle"]),
             "new_each": (3, TIERS["each"])}
    return [(kind, -1) for kind, (cost, first) in costs.items() if left >= cost and level >= first]


def _growths(steps: list[Step], left: int, level: int) -> list[tuple[str, int]]:
    """Ways to spend more rule units: a new step, or a bigger chain, rule list or sub-pipeline (each capped)."""
    options = [("plain", -1)] if sum(isinstance(s, Plain) for s in steps) < MAX_PLAIN else []
    for i, step in enumerate(steps):
        if isinstance(step, Chain) and left >= 2 and level >= TIERS["long_chain"] and len(step.branches) < MAX_BRANCHES:
            options.append(("chain", i))
        elif isinstance(step, Words) and left >= 2 and len(step.rules) < MAX_BRANCHES:
            options.append(("words", i))
        elif isinstance(step, EachWord) and len(step.ops) < MAX_SUB_OPS:
            options.append(("each", i))
    return options + _new_steps(left, level) or [("plain", -1)]


def _grow(rng: random.Random, steps: list[Step], kind: str, i: int) -> None:
    if kind == "plain":
        previous = steps[-1].op.kind if steps and isinstance(steps[-1], Plain) else ""
        steps.append(Plain(_sample_op(rng, previous)))
    elif kind.startswith("new_"):
        steps.append(_new_step(rng, kind))
    elif kind == "chain":
        chain: Chain = steps[i]  # type: ignore[assignment]
        steps[i] = replace(chain, branches=chain.branches + ((_sample_cond(rng), _sample_op(rng)),))
    elif kind == "words":
        words: Words = steps[i]  # type: ignore[assignment]
        steps[i] = replace(words, rules=words.rules + (_word_rule(rng),))
    else:
        each: EachWord = steps[i]  # type: ignore[assignment]
        steps[i] = replace(each, ops=each.ops + (_sample_op(rng, word_level=True),))


def _new_step(rng: random.Random, kind: str) -> Step:
    if kind == "new_chain":
        return Chain(((_sample_cond(rng), _sample_op(rng)),), _sample_op(rng))
    if kind == "new_words":
        return Words((_word_rule(rng),), None)
    if kind == "new_toggle":
        return Toggle(_word_cond(rng), _sample_op(rng, word_level=True))
    return EachWord(tuple(_sample_op(rng, word_level=True) for _ in range(2)))


def rule_units(level: int) -> int:
    return 1 + level


def _draw_spec(rng: random.Random, level: int) -> TextSpec:
    steps = _required(rng, level)
    while (left := rule_units(level) - sum(s.units() for s in steps)) > 0:
        _grow(rng, steps, *rng.choice(_growths(steps, left, level)))
    rng.shuffle(steps)
    return TextSpec(level, tuple(steps), min(MAX_LEN, 12 + 4 * level))


def build_spec(rng: random.Random, level: int) -> TextSpec:
    """Until every step changes the answer and every rule inside a step fires and changes text.

    Failing parts are resampled in place (same shape, same rule units) for a few
    rounds before the whole spec is redrawn.
    """
    for _ in range(MAX_DRAWS):
        spec = _draw_spec(rng, level)
        for _ in range(REPAIR_ROUNDS):
            failing = _failing_parts(spec)
            if not failing:
                return spec
            spec = _resampled(rng, spec, failing)
    raise GenerationError(
        f"text_transforms found no spec at level {level} whose every rule matters in {MAX_DRAWS} draws. "
        "This is a World bug: loosen MIN_FIRES or widen the inputs."
    )


def _resampled(rng: random.Random, spec: TextSpec, failing: list[tuple[int, str]]) -> TextSpec:
    steps = list(spec.steps)
    for i, part in failing:
        steps[i] = _resample_part(rng, steps[i], part)
    return replace(spec, steps=tuple(steps))


def _resample_part(rng: random.Random, step: Step, part: str) -> Step:
    """The step with one part drawn again; part "*" redraws every part of the step."""
    if isinstance(step, Plain):
        return Plain(_sample_op(rng))
    if part == "*":
        return _new_shape_like(rng, step)
    if isinstance(step, Chain):
        return _resample_chain(rng, step, part)
    if isinstance(step, Words):
        return _resample_words(rng, step, part)
    if isinstance(step, Toggle):
        return Toggle(_word_cond(rng), _sample_op(rng, word_level=True))
    return replace(step, ops=_swap_in(step.ops, int(part.removeprefix("op")), _sample_op(rng, word_level=True)))  # type: ignore[arg-type]


def _resample_chain(rng: random.Random, step: Chain, part: str) -> Chain:
    if part == "otherwise":
        return replace(step, otherwise=_sample_op(rng))
    j = int(part.removeprefix("branch"))
    return replace(step, branches=_swap_in(step.branches, j, (_sample_cond(rng), _sample_op(rng))))


def _resample_words(rng: random.Random, step: Words, part: str) -> Words:
    if part == "exception":
        return replace(step, exception=_word_cond(rng))
    return replace(step, rules=_swap_in(step.rules, int(part.removeprefix("rule")), _word_rule(rng)))


def _swap_in[T](items: tuple[T, ...], index: int, item: T) -> tuple[T, ...]:
    return items[:index] + (item,) + items[index + 1:]


def _new_shape_like(rng: random.Random, step: Step) -> Step:
    for part in _parts(step):
        step = _resample_part(rng, step, part)
    return step


def _parts(step: Step) -> list[str]:
    """The parts of a step that must each fire and change text."""
    if isinstance(step, Chain):
        return [f"branch{j}" for j in range(len(step.branches))] + ["otherwise"]
    if isinstance(step, Words):
        return [f"rule{j}" for j in range(len(step.rules))] + (["exception"] if step.exception else [])
    if isinstance(step, Toggle):
        return ["on", "off"]
    if isinstance(step, EachWord):
        return [f"op{j}" for j in range(len(step.ops))]
    return []


def _failing_parts(spec: TextSpec) -> list[tuple[int, str]]:
    """(step index, part) for every part that rarely fires, then (index, "*") for steps whose removal barely matters."""
    probe = random.Random(spec.level * 31 + len(spec.steps))
    inputs = [str(make_input(spec, probe)) for _ in range(PROBES)]
    fired: Counter[tuple[int, str]] = Counter()
    full = []
    for x in inputs:
        seen: Counter[tuple[int, str]] = Counter()
        full.append(run_steps(spec.steps, x, seen))
        fired.update(seen.keys())
    quiet = [(i, part) for i, step in enumerate(spec.steps) for part in _parts(step) if fired[(i, part)] < MIN_FIRES]
    if quiet:
        return quiet
    weak = []
    for i in range(len(spec.steps)):
        reduced = spec.steps[:i] + spec.steps[i + 1:]
        differing = sum(1 for x, out in zip(inputs, full, strict=True) if run_steps(reduced, x) != out)
        if differing * 10 < len(inputs) * 3:
            weak.append((i, "*"))
    return weak


# ---------------------------------------------------------------- statement

def _op_text(op: Op) -> str:
    return OPS[op.kind].describe(op.args)


def _word_text(op: Op) -> str:
    return f"apply this to the word alone, as if it were the whole string: {_op_text(op)}"


def _describe_chain(step: Chain) -> str:
    parts = [f"{'If' if j == 0 else 'Otherwise, if'} {CONDS[c.kind].describe(c.arg)}: {_op_text(op)}"
             for j, (c, op) in enumerate(step.branches)]
    return ("Take the first case that holds. " + " ".join(parts)
            + f" Otherwise (no condition holds): {_op_text(step.otherwise)}")


def _describe_words(step: Words) -> str:
    rules = "; ".join(f"({chr(97 + j)}) if the word {WORD_CONDS[c.kind].describe(c.arg)}, {_word_text(op)}"
                      for j, (c, op) in enumerate(step.rules))
    exception = (f" Exception: a word that {WORD_CONDS[step.exception.kind].describe(step.exception.arg)} stays "
                 "unchanged, whatever the rules say." if step.exception else "")
    return (f"For each word: apply the first of these rules whose condition holds, checked on the word before any "
            f"change; a word that matches no rule stays unchanged. {rules}.{exception}")


def _describe_toggle(step: Toggle) -> str:
    return ("Go through the words from left to right with a switch that is off at the start. For each word: first, "
            f"if the word {WORD_CONDS[step.trigger.kind].describe(step.trigger.arg)}, flip the switch; then, if the "
            f"switch is on, {_word_text(step.op)} Words passed while the switch is off stay unchanged.")


def _describe_each(step: EachWord) -> str:
    ops = "; ".join(f"({chr(97 + j)}) {_op_text(op)}" for j, op in enumerate(step.ops))
    return (f"For each word separately, treating the word as if it were the whole string, apply these in order: "
            f"{ops}.")


def _describe_step(index: int, step: Step) -> str:
    if isinstance(step, Plain):
        body = _op_text(step.op)
    elif isinstance(step, Chain):
        body = _describe_chain(step)
    elif isinstance(step, Words):
        body = _describe_words(step)
    elif isinstance(step, Toggle):
        body = _describe_toggle(step)
    else:
        body = _describe_each(step)
    return f"{index}. {body}"


def describe(spec: TextSpec) -> str:
    lines = [
        f"`x` is a string of at most {spec.max_len} characters drawn from ASCII letters, digits "
        "and the space character. Return the string obtained by applying these steps in order, "
        "each step to the result of the previous one:",
        "",
    ]
    lines += [_describe_step(i, step) for i, step in enumerate(spec.steps, start=1)]
    lines += ["", WORD_NOTE + " Conditions on a word are checked on the word as it is when the step reaches it.",
              "", "Return a JSON string."]
    return "\n".join(lines)


def make_input(spec: TextSpec, rng: random.Random) -> JsonValue:
    alphabet = LETTERS + string.digits + "aeiou"
    words: list[str] = []
    total = 0
    target = rng.randint(spec.max_len // 2, spec.max_len)
    while total < target:
        word = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 6)))
        if rng.random() < 0.4:
            pos = rng.randrange(len(word))
            word = word[:pos] + word[pos] * rng.randint(2, 4) + word[pos + 1:]
        words.append(word)
        total += len(word) + 1
    text = " ".join(words)
    if rng.random() < 0.15:
        text = text.replace(" ", "  ", 1)
    return text[: spec.max_len]


def mechanisms(spec: TextSpec) -> frozenset[str]:
    """Which rule mechanisms the spec uses (plain, chain, long_chain, words, exception, toggle, each)."""
    found = set()
    for step in spec.steps:
        found.add({Plain: "plain", Chain: "chain", Words: "words", Toggle: "toggle", EachWord: "each"}[type(step)])
        if isinstance(step, Chain) and len(step.branches) > 1:
            found.add("long_chain")
        if isinstance(step, Words) and step.exception is not None:
            found.add("exception")
    return frozenset(found)


def difficulty(spec: TextSpec) -> float:
    return spec.structure() + 1.5 * len(mechanisms(spec)) + spec.max_len / 20


FAMILY: FamilyDef[TextSpec] = FamilyDef(
    name="text_transforms",
    title="Composed text transforms",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    top_level=TOP_LEVEL,
)
