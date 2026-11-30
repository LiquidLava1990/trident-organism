"""Family stack_lang: write an interpreter for a tiny stack language invented per seed.

Per seed: the word for every operation, which operations exist, operand order
of subtraction, floor or truncating division, the sign rule of modulo, what
happens on underflow and on division by zero, optional modular arithmetic, the
loop cap and the error word. Level: one more operation per level up to level
12, then one more every two levels, longer programs, conditional units, blocks
and loops (nested from level 7). Past level 30, when the operations have run
out, one more defined word every three levels: a word that runs a fixed list of
words (earlier defined words among them) as one unit. Every hidden set carries,
for each stated convention, a program whose answer changes when that convention
is misread.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace

from core.world.engine import PROBED_TO, PROVEN_TOP, FamilyDef, JsonValue

SYLLABLES = ("bo", "ka", "zu", "mi", "te", "ro", "vi", "na", "pe", "lu", "gi", "sa", "du", "fe")
BASIC = ("add", "sub", "mul", "dup", "drop", "swap")
EXTRA = ("div", "mod", "neg", "over", "rot", "inc", "dec", "max", "min", "eq", "lt", "depth", "sq",
         "abs", "dbl", "sign", "not", "gt", "ne", "nip", "tuck", "dup2")
CONTROL = frozenset({"when", "loop"})
LIMIT = 10**9
ARITH = frozenset({"add", "sub", "mul", "div", "mod", "neg", "inc", "dec", "sq", "abs", "dbl"})
ERROR_WORDS = ("error", "ERR", "fault", "crash", "bad")
MACRO_SHARE = 0.25  # share of word draws that take a defined word, once the spec has any
ERROR_SHARE = 0.2  # share of random programs allowed to fault, so the error answer is tested but never most of a set
MACRO_PARTS = (2, 4)  # words in one defined word's body, at least and at most
ARITY = {
    "add": 2, "sub": 2, "mul": 2, "div": 2, "mod": 2, "max": 2, "min": 2, "eq": 2, "lt": 2,
    "neg": 1, "inc": 1, "dec": 1, "sq": 1, "dup": 1, "drop": 1, "swap": 2, "over": 2, "rot": 3,
    "depth": 0, "when": 1, "loop": 1, "abs": 1, "dbl": 1, "sign": 1, "not": 1, "gt": 2, "ne": 2,
    "nip": 2, "tuck": 2, "dup2": 2,
}
MEANING = {
    "add": "pop b, pop a, push a + b",
    "mul": "pop b, pop a, push a * b",
    "neg": "pop a, push -a",
    "inc": "pop a, push a + 1",
    "dec": "pop a, push a - 1",
    "sq": "pop a, push a * a",
    "dup": "pop a, push a, push a",
    "drop": "pop a and discard it",
    "swap": "pop b, pop a, push b, push a",
    "over": "pop b, pop a, push a, push b, push a",
    "rot": "pop c, pop b, pop a, push b, push c, push a",
    "max": "pop b, pop a, push the larger of a and b",
    "min": "pop b, pop a, push the smaller of a and b",
    "eq": "pop b, pop a, push 1 if a equals b else 0",
    "lt": "pop b, pop a, push 1 if a < b else 0",
    "depth": "push the number of values on the stack (before this push)",
    "abs": "pop a, push the absolute value of a",
    "dbl": "pop a, push 2 * a",
    "sign": "pop a, push -1, 0 or 1 for a negative, zero or positive",
    "not": "pop a, push 1 if a is 0 else 0",
    "gt": "pop b, pop a, push 1 if a > b else 0",
    "ne": "pop b, pop a, push 1 if a differs from b else 0",
    "nip": "pop b, pop a, push b",
    "tuck": "pop b, pop a, push b, push a, push b",
    "dup2": "pop b, pop a, push a, push b, push a, push b",
}


def extra_count(level: int) -> int:
    """Operations beyond the basic six: one per level to level 12, then one per two levels."""
    count = level + 1 if level <= 12 else 13 + (level - 12) // 2
    return min(len(EXTRA), count)


def macro_count(level: int) -> int:
    """Defined words: none up to PROVEN_TOP (EXTRA runs out there), then one more every 3 levels."""
    return max(0, (level - PROVEN_TOP) // 3)


class StackFault(Exception):
    """The program hit an error condition of the invented language."""


@dataclass(frozen=True)
class StackSpec:
    level: int
    names: dict[str, str]  # operation -> word
    sub_top_first: bool
    floor_div: bool
    mod_follows_divisor: bool
    underflow_zero: bool
    zero_div_zero: bool
    modulus: int  # 0 means unbounded integers
    loop_cap: int
    error_word: str
    open_word: str
    close_word: str
    length: int
    nesting: int
    macros: tuple[tuple[str, tuple[str, ...]], ...] = ()  # defined word -> the words it runs, in order


def _word(rng: random.Random) -> str:
    return "".join(rng.choice(SYLLABLES) for _ in range(rng.randint(2, 3)))


def _words(rng: random.Random, count: int) -> list[str]:
    used: set[str] = set()
    while len(used) < count:
        used.add(_word(rng))
    words = sorted(used)
    rng.shuffle(words)
    return words


def build_spec(rng: random.Random, level: int) -> StackSpec:
    ops = list(BASIC) + rng.sample(EXTRA, extra_count(level))
    if level >= 3:
        ops.append("when")
    if level >= 5:
        ops.append("loop")
    words = _words(rng, len(ops) + 2)
    spec = StackSpec(
        level=level, names=dict(zip(ops, words, strict=False)), sub_top_first=rng.random() < 0.5,
        floor_div=rng.random() < 0.5, mod_follows_divisor=rng.random() < 0.5,
        underflow_zero=rng.random() < 0.4, zero_div_zero=rng.random() < 0.5,
        modulus=rng.choice((0, 0, 97, 1000, 256)) if level >= 2 else 0,
        loop_cap=rng.randint(3, 6), error_word=rng.choice(ERROR_WORDS),
        open_word=words[-2], close_word=words[-1],
        length=5 + 3 * level, nesting=0 if level < 5 else (1 if level < 7 else 2),
    )
    return _with_macros(rng, spec)


def _with_macros(rng: random.Random, spec: StackSpec) -> StackSpec:
    """The spec with its defined words; drawn after everything else, so levels up to PROVEN_TOP never change. Each
    body draws from the plain words and the defined words before it."""
    count = macro_count(spec.level)
    if not count:
        return spec
    taken = {*spec.names.values(), spec.open_word, spec.close_word}
    pool = [word for op, word in spec.names.items() if op not in CONTROL]
    macros: list[tuple[str, tuple[str, ...]]] = []
    while len(macros) < count:
        word = _word(rng)
        if word in taken:
            continue
        taken.add(word)
        macros.append((word, tuple(rng.choice(pool) for _ in range(rng.randint(*MACRO_PARTS)))))
        pool.append(word)
    return replace(spec, macros=tuple(macros))


# ---------------------------------------------------------------- interpreter (reference)

type Unit = int | str | list[Unit]


def _expand(ops: dict[str, str], defined: dict[str, tuple[str, ...]], word: str) -> list[Unit]:
    """A defined word as one block of the operations it runs, its own defined words expanded in turn."""
    return [_expand(ops, defined, part) if part in defined else ops[part] for part in defined[word]]


def parse(spec: StackSpec, program: str) -> list[Unit]:
    ops = {word: op for op, word in spec.names.items()}
    defined = dict(spec.macros)
    stack: list[list[Unit]] = [[]]
    for token in program.split():
        if token == spec.open_word:
            stack.append([])
        elif token == spec.close_word:
            if len(stack) == 1:
                raise StackFault("unbalanced close")
            block = stack.pop()
            stack[-1].append(block)
        elif token in ops:
            stack[-1].append(ops[token])
        elif token in defined:
            stack[-1].append(_expand(ops, defined, token))
        else:
            stack[-1].append(int(token))
    if len(stack) != 1:
        raise StackFault("unbalanced open")
    return stack[0]


def _pop(spec: StackSpec, stack: list[int]) -> int:
    if stack:
        return stack.pop()
    if spec.underflow_zero:
        return 0
    raise StackFault("underflow")


def _divide(spec: StackSpec, a: int, b: int, want_mod: bool) -> int:
    if b == 0:
        if spec.zero_div_zero:
            return 0
        raise StackFault("division by zero")
    if want_mod:
        r = a % b
        if not spec.mod_follows_divisor and r != 0 and (a < 0) != (b < 0):
            r -= b
        return r
    q = a // b
    if not spec.floor_div and q < 0 and q * b != a:
        q += 1
    return q


def _binary(spec: StackSpec, op: str, a: int, b: int) -> list[int]:
    table = {
        "add": lambda: [a + b], "mul": lambda: [a * b],
        "sub": lambda: [b - a] if spec.sub_top_first else [a - b],
        "div": lambda: [_divide(spec, a, b, False)], "mod": lambda: [_divide(spec, a, b, True)],
        "max": lambda: [max(a, b)], "min": lambda: [min(a, b)],
        "eq": lambda: [int(a == b)], "lt": lambda: [int(a < b)],
        "gt": lambda: [int(a > b)], "ne": lambda: [int(a != b)],
        "swap": lambda: [b, a], "over": lambda: [a, b, a],
        "nip": lambda: [b], "tuck": lambda: [b, a, b], "dup2": lambda: [a, b, a, b],
    }
    return table[op]()


def _apply(spec: StackSpec, op: str, stack: list[int]) -> None:
    if op == "depth":
        stack.append(len(stack))
        return
    if op == "rot":
        c, b, a = _pop(spec, stack), _pop(spec, stack), _pop(spec, stack)
        stack.extend([b, c, a])
        return
    if ARITY[op] == 1:
        a = _pop(spec, stack)
        unary = {"neg": [-a], "inc": [a + 1], "dec": [a - 1], "sq": [a * a], "dup": [a, a], "drop": [],
                 "abs": [abs(a)], "dbl": [2 * a], "sign": [(a > 0) - (a < 0)], "not": [int(a == 0)]}
        result = unary[op]
    else:
        b = _pop(spec, stack)
        a = _pop(spec, stack)
        result = _binary(spec, op, a, b)
    if spec.modulus and op in ARITH:
        result = [v % spec.modulus for v in result]
    if any(abs(v) > LIMIT for v in result):
        raise StackFault("overflow")
    stack.extend(result)


def run_units(spec: StackSpec, units: list[Unit], stack: list[int]) -> None:
    i = 0
    while i < len(units):
        unit = units[i]
        i += 1
        if isinstance(unit, int):
            stack.append(unit)
        elif isinstance(unit, list):
            run_units(spec, unit, stack)
        elif unit in CONTROL:
            count = _control_count(spec, unit, _pop(spec, stack))
            end = _unit_end(units, i)
            body = units[i:end]
            i = end
            for _ in range(count):
                run_units(spec, body, stack)
        else:
            _apply(spec, unit, stack)


def _unit_end(units: list[Unit], start: int) -> int:
    """End of the unit at `start`: a control word carries its own next unit with it."""
    end = start
    while end < len(units) and isinstance(units[end], str) and units[end] in CONTROL:
        end += 1
    return min(end + 1, len(units))


def _control_count(spec: StackSpec, op: str, value: int) -> int:
    if op == "when":
        return 1 if value != 0 else 0
    return max(0, min(value, spec.loop_cap))


def reference(spec: StackSpec, x: JsonValue) -> JsonValue:
    stack: list[int] = []
    try:
        run_units(spec, parse(spec, str(x)), stack)
    except StackFault:
        return spec.error_word
    return stack


# ---------------------------------------------------------------- generation

def _next_word(spec: StackSpec, rng: random.Random, depth: int) -> str:
    if depth < 2 or rng.random() < 0.3:
        return str(rng.randint(-9, 20))
    if spec.macros and rng.random() < MACRO_SHARE:
        return rng.choice(spec.macros)[0]
    ops = [op for op in spec.names if ARITY[op] <= depth or rng.random() < 0.05]
    return spec.names[rng.choice(ops)]


def _sequence(spec: StackSpec, rng: random.Random, length: int, nest: int) -> list[str]:
    tokens: list[str] = []
    depth = 0
    while len(tokens) < length:
        if nest > 0 and depth >= 1 and rng.random() < 0.15:
            inner = _sequence(spec, rng, rng.randint(2, 4), nest - 1)
            tokens += [spec.open_word, *inner, spec.close_word]
            continue
        token = _next_word(spec, rng, depth)
        tokens.append(token)
        depth = depth + 1 if token.lstrip("-").isdigit() else max(0, depth - 1)
    return tokens


def rule_variants(spec: StackSpec) -> list[tuple[str, StackSpec]]:
    """The spec with one stated convention misread, for each convention a program can expose."""
    out = [("sub_order", replace(spec, sub_top_first=not spec.sub_top_first)),
           ("underflow", replace(spec, underflow_zero=not spec.underflow_zero))]
    if "div" in spec.names:
        out.append(("division_rounding", replace(spec, floor_div=not spec.floor_div)))
    if "mod" in spec.names:
        out.append(("remainder_sign", replace(spec, mod_follows_divisor=not spec.mod_follows_divisor)))
    if "div" in spec.names or "mod" in spec.names:
        out.append(("zero_division", replace(spec, zero_div_zero=not spec.zero_div_zero)))
    return out


def _probe(spec: StackSpec, rng: random.Random, convention: str) -> str:
    """A short program whose answer differs under the misread convention (operands keep the two readings
    apart even after modular reduction)."""
    words = spec.names
    a, b = rng.randint(1, 20), rng.randint(21, 40)
    divisor = rng.randint(2, 5)
    negative = -(divisor * rng.randint(1, 4) + rng.randint(1, divisor - 1))
    probes = {
        "sub_order": f"{a} {b} {words['sub']}",
        "underflow": f"{a} {words['add']}",
        "division_rounding": f"{negative} {divisor} {words.get('div')}",
        "remainder_sign": f"{negative} {divisor} {words.get('mod')}",
        "zero_division": f"{a} 0 {words.get('div') or words.get('mod')}",
    }
    return probes[convention]


def witnesses(spec: StackSpec, rng: random.Random) -> list[JsonValue]:
    """For every convention a program can expose, a fresh probe whose answer the misreading changes."""
    return [_probe(spec, rng, name) for name, _ in rule_variants(spec)]


def make_input(spec: StackSpec, rng: random.Random) -> JsonValue:
    """A random program; one in ERROR_SHARE may fault. Past PROVEN_TOP, where long programs nearly always fault, a
    program that should not fault and kept faulting is cut back to its longest unit prefix that runs (P-57 review),
    so the error answer stays near ERROR_SHARE of the cases. Levels up to PROVEN_TOP keep their proven inputs."""
    allow_error = rng.random() < ERROR_SHARE
    tokens: list[str] = []
    for _ in range(40):
        tokens = _sequence(spec, rng, spec.length, spec.nesting)
        if allow_error or reference(spec, " ".join(tokens)) != spec.error_word:
            return " ".join(tokens)
    return " ".join(tokens) if spec.level <= PROVEN_TOP else _running_prefix(spec, tokens)


def _running_prefix(spec: StackSpec, tokens: list[str]) -> str:
    """The longest prefix of tokens, cut after a whole top-level unit, that runs without a fault, found by halving (a
    run that faults keeps faulting as the program grows); every prefix returned is run to prove it. "" when even the
    first unit faults."""
    ends = _unit_ends(spec, tokens)
    low, high, best = 0, len(ends), ""
    while low < high:
        units = (low + high + 1) // 2
        program = " ".join(tokens[:ends[units - 1]])
        if reference(spec, program) != spec.error_word:
            low, best = units, program
        else:
            high = units - 1
    return best


def _unit_ends(spec: StackSpec, tokens: list[str]) -> list[int]:
    """The token counts at which a top-level unit ends: after each word outside a block, and after each block."""
    ends, depth = [], 0
    for count, token in enumerate(tokens, start=1):
        depth += (token == spec.open_word) - (token == spec.close_word)
        if depth == 0:
            ends.append(count)
    return ends


# ---------------------------------------------------------------- statement

def _meaning(spec: StackSpec, op: str) -> str:
    if op == "sub":
        return "pop b, pop a, push " + ("b - a" if spec.sub_top_first else "a - b")
    if op == "div":
        rule = "rounded down (toward negative infinity)" if spec.floor_div else "rounded toward zero"
        return f"pop b, pop a, push a / b {rule}"
    if op == "mod":
        sign = "the sign of b (like Python `%`)" if spec.mod_follows_divisor else "the sign of a (like C `%`)"
        return f"pop b, pop a, push the remainder of a / b, which has {sign} or is 0"
    if op == "when":
        return "pop v; if v is not 0, run the next unit, otherwise skip it"
    if op == "loop":
        return f"pop n; run the next unit max(0, min(n, {spec.loop_cap})) times"
    return MEANING[op]


def _rules(spec: StackSpec) -> list[str]:
    under = ("Popping an empty stack yields 0 (it is not an error)." if spec.underflow_zero
             else "Popping an empty stack is an error.")
    zero = ("Division or remainder by zero pushes 0." if spec.zero_div_zero
            else "Division or remainder by zero is an error.")
    reduced = ", ".join(f"`{word}`" for op, word in spec.names.items() if op in ARITH)
    arith = ("Integers are unbounded." if not spec.modulus else
             f"Every value pushed by the arithmetic words ({reduced}) is "
             f"reduced to the range 0..{spec.modulus - 1} (mathematical modulo {spec.modulus}). "
             "Literals and other words are not reduced.")
    overflow = f"Pushing any value whose absolute value exceeds {LIMIT} is an error (checked after any reduction)."
    return [under, zero, arith, overflow]


def describe(spec: StackSpec) -> str:
    lines = [
        "`x` is a program: tokens separated by single spaces. Run it on an initially empty stack of "
        "integers and return the final stack as a JSON list of integers, bottom first. If an error "
        f"occurs, stop and return the JSON string `\"{spec.error_word}\"` instead.",
        "",
        "Tokens: an integer literal (optional `-`, then digits) pushes itself. Every other token is "
        "one of these words (\"pop\" takes the top value):",
        "",
    ]
    for op, word in spec.names.items():
        lines.append(f"- `{word}`: {_meaning(spec, op)}")
    for word, body in spec.macros:
        lines.append(f"- `{word}`: a defined word: run `{' '.join(body)}` in order, as one unit")
    if spec.nesting:
        lines.append(f"- `{spec.open_word}` ... `{spec.close_word}` groups the tokens between them into one "
                     "block. Blocks may nest. Running a block runs its tokens in order.")
    lines += ["", "Rules:"] + [f"- {rule}" for rule in _rules(spec)]
    if "when" in spec.names or "loop" in spec.names:
        lines.append("- A unit is one literal, one word, or one whole block. When the next unit is itself a "
                     "conditional or loop word, the unit is that word together with its own next unit "
                     "(recursively). If there is no next unit inside the current block (or program), the "
                     "condition or count is still popped and nothing more happens.")
    if spec.macros:
        lines.append("- A defined word is one unit, like a block: running it runs its words in order, and a "
                     "conditional or loop word before it runs or repeats all of them.")
    return "\n".join(lines)


def difficulty(spec: StackSpec) -> float:
    return len(spec.names) + len(spec.macros) + spec.length / 3 + 3 * spec.nesting + (2 if spec.modulus else 0)


FAMILY: FamilyDef[StackSpec] = FamilyDef(
    name="stack_lang",
    title="Interpreter for a tiny stack language",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    witnesses=witnesses,
    top_level=PROBED_TO,  # proven: structure rises every 3 levels and the reference stays far inside the time limit
)
