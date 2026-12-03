"""Family operate_program: run a generated register-machine program by hand and report its final state.

Per seed: the register names, the program, the operand order (target first or
last) and what `pop` does on an empty stack. `x` gives the input registers.
Level unlocks instructions every two levels (counted loops, conditional skips,
arithmetic modulo a per-seed base, multiplication, a stack, subroutine calls,
output) and adds one program block every three levels.

The answer is exact and unique. A domain is kept only when every stated rule
changes the result on some input; each hidden case set carries such an input
for every rule.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, replace

from core.world.common import Variant, drop_variants, rule_witnesses, steps_of_three, unlocked, without
from core.world.engine import DialectHooks, FamilyDef, GenerationError, JsonValue

SCHEDULE = (("base", 1), ("loop", 3), ("branch", 5), ("mod", 7), ("mul", 9), ("stack", 11), ("call", 13),
            ("out", 15))
DROPPABLE = frozenset(name for name, _ in SCHEDULE) - {"base"}
NAMES = ("ax", "bx", "cx", "dx", "ex", "fx", "gx", "hx", "px", "qx", "rx", "sx")
INPUTS = 3
WORK = 2
STEP_LIMIT = 20000
PROGRAM_DRAWS = 60
BITE_DRAWS = 16
RULE_MARKS = {"base": "to T + S", "loop": "lowers R by 1", "branch": "skips the next", "mod": "modulo",
              "mul": "to T times S", "stack": "on a stack", "call": "remembers the next line", "out": "to the output"}
WRITES = ("set", "add", "sub", "mov", "mul", "pop")

type Line = tuple[str, str, str]  # (operation, first operand, second operand), operands already in target order


@dataclass(frozen=True)
class ProgSpec:
    level: int
    mechanisms: frozenset[str]
    registers: tuple[str, ...]  # inputs, then work registers, then the loop counter
    program: tuple[Line, ...]
    base: int
    target_last: bool
    pop_keeps: bool  # True: `pop` on an empty stack leaves the target unchanged; False: it writes 0
    blocks: int

    def structure(self) -> int:
        """Instruction kinds plus program blocks."""
        return len(self.mechanisms) + self.blocks


# ---------------------------------------------------------------- interpreter

@dataclass
class Machine:
    regs: dict[str, int]
    stack: list[int]
    calls: list[int]
    output: list[int]


def _write(spec: ProgSpec, machine: Machine, reg: str, value: int) -> None:
    machine.regs[reg] = value % spec.base if "mod" in spec.mechanisms else value


def _arith(spec: ProgSpec, machine: Machine, line: Line) -> None:
    op, a, b = line
    r = machine.regs
    value = {"set": lambda: int(b), "add": lambda: r[a] + r[b], "sub": lambda: r[a] - r[b], "mov": lambda: r[b],
             "mul": lambda: r[a] * r[b] if "mul" in spec.mechanisms else r[a]}[op]()
    _write(spec, machine, a, value)


def _stack_op(spec: ProgSpec, machine: Machine, line: Line) -> None:
    op, a, _ = line
    if "stack" not in spec.mechanisms:
        return
    if op == "push":
        machine.stack.append(machine.regs[a])
    elif machine.stack:
        _write(spec, machine, a, machine.stack.pop())
    elif not spec.pop_keeps:
        _write(spec, machine, a, 0)


def _jump(spec: ProgSpec, machine: Machine, line: Line, here: int) -> int:
    """The next line after a control instruction."""
    op, a, b = line
    m = spec.mechanisms
    if op == "loop" and "loop" in m:
        _write(spec, machine, a, machine.regs[a] - 1)
        return int(b) if machine.regs[a] != 0 else here + 1
    if op == "jz" and "branch" in m:
        return here + 1 + int(b) if machine.regs[a] == 0 else here + 1
    if op == "call" and "call" in m:
        machine.calls.append(here + 1)
        return int(a)
    if op == "ret" and "call" in m and machine.calls:
        return machine.calls.pop()
    if op == "out" and "out" in m:
        machine.output.append(machine.regs[a])
    return len(spec.program) if op == "halt" else here + 1


def run(spec: ProgSpec, x: JsonValue) -> Machine:
    data = x if isinstance(x, dict) else {}
    regs = {name: 0 for name in spec.registers}
    regs.update({k: int(v) for k, v in data.items()})  # type: ignore[call-overload]
    machine, here, steps = Machine(regs, [], [], []), 0, 0
    while here < len(spec.program) and steps < STEP_LIMIT:
        line, steps = spec.program[here], steps + 1
        if line[0] in ("set", "add", "sub", "mov", "mul"):
            _arith(spec, machine, line)
        elif line[0] in ("push", "pop"):
            _stack_op(spec, machine, line)
        else:
            here = _jump(spec, machine, line, here)
            continue
        here += 1
    return machine


def reference(spec: ProgSpec, x: JsonValue) -> JsonValue:
    machine = run(spec, x)
    answer: dict[str, JsonValue] = {"registers": dict(machine.regs)}  # type: ignore[dict-item]
    if "out" in spec.mechanisms:
        answer["output"] = machine.output  # type: ignore[assignment]
    return answer


# ---------------------------------------------------------------- program generation

def _simple(rng: random.Random, m: frozenset[str], dests: list[str], sources: list[str]) -> Line:
    """One arithmetic instruction, mostly ones that build on the target's value rather than overwrite it."""
    op = rng.choice(["add", "sub", "add", "sub", "mov", "set"] + (["mul", "mul"] if "mul" in m else []))
    return (op, rng.choice(dests), str(rng.randint(1, 9)) if op == "set" else rng.choice(sources))


def _body(rng: random.Random, m: frozenset[str], regs: tuple[str, ...], want: str) -> list[Line]:
    """One or two instructions around the feature `want` ("" for none). The first input is never written, so
    conditional skips on it go both ways."""
    dests, sources = list(regs[1:INPUTS + WORK]), list(regs[:INPUTS + WORK])
    lines = [_simple(rng, m, dests, sources) for _ in range(rng.randint(1, 2))]
    if want == "branch":
        lines += [("jz", regs[0], "1"), ("add", rng.choice(regs[INPUTS:INPUTS + WORK]),
                                                          rng.choice(sources))]
    elif want == "stack":
        pops: list[Line] = [("pop", rng.choice(dests), ""), ("pop", rng.choice(dests), "")]
        lines = [("push", rng.choice(sources), ""), *lines, *pops]
    elif want == "call":
        lines.append(("call", "SUB", ""))
    elif want == "out":
        lines.append(("out", rng.choice(sources), ""))
    return lines


def _program(rng: random.Random, m: frozenset[str], regs: tuple[str, ...], blocks: int) -> tuple[Line, ...]:
    """`blocks` blocks, each built around one feature in turn; even blocks are loops once loops exist."""
    features = [k for k in ("out", "call", "stack", "branch") if k in m] or [""]
    rng.shuffle(features)
    lines: list[Line] = []
    for block in range(blocks):
        body = _body(rng, m, regs, features[block % len(features)])
        if "loop" in m and block % 2 == 0:
            start = len(lines) + 1
            lines += [("set", regs[-1], str(rng.randint(2, 4))), *body, ("loop", regs[-1], str(start))]
        else:
            lines += body
    if "call" in m:
        sub = len(lines) + 1
        work, every = list(regs[INPUTS:INPUTS + WORK]), list(regs[:INPUTS + WORK])
        lines += [("halt", "", ""), _simple(rng, m, work, every), _simple(rng, m, every[1:], every), ("ret", "", "")]
        lines = [("call", str(sub), "") if line[1] == "SUB" else line for line in lines]
    return tuple(lines)


def _bites(spec: ProgSpec, rng: random.Random) -> bool:
    """Every misreading changes the result on one of a few random inputs."""
    inputs = [make_input(spec, rng) for _ in range(BITE_DRAWS)]
    return all(any(reference(v, x) != reference(spec, x) for x in inputs) for _, v in rule_variants(spec))


def build_spec(rng: random.Random, level: int) -> ProgSpec:
    m = unlocked(SCHEDULE, level)
    blocks = 3 + steps_of_three(level)
    for _ in range(PROGRAM_DRAWS):
        regs = tuple(rng.sample(NAMES, INPUTS + WORK + 1))
        spec = ProgSpec(level, m, regs, _program(rng, m, regs, blocks), rng.randint(10, 16), rng.random() < 0.5,
                        rng.random() < 0.5, blocks)
        if _bites(spec, rng):
            return spec
    raise GenerationError(
        f"operate_program found no program at level {level} where every rule matters in {PROGRAM_DRAWS} draws. "
        "This is a World bug: widen the program generator."
    )


# ---------------------------------------------------------------- variants, witnesses, inputs

def rule_variants(spec: ProgSpec) -> list[Variant[ProgSpec]]:
    """The operand order misread, the empty-stack rule misread, and each instruction kind ignored."""
    out = [("operand_order", replace(spec, program=tuple((op, b, a) if b and op in WRITES[1:5] else (op, a, b)
                                                         for op, a, b in spec.program)))]
    if "stack" in spec.mechanisms:
        out.append(("empty_pop", replace(spec, pop_keeps=not spec.pop_keeps)))
    return out + drop_variants(spec, DROPPABLE)


def witnesses(spec: ProgSpec, rng: random.Random) -> list[JsonValue]:
    return rule_witnesses(spec, rng, rule_variants(spec), make_input, reference, tries=40)


def mechanisms(spec: ProgSpec) -> frozenset[str]:
    return spec.mechanisms


def blind(spec: ProgSpec, unknown: frozenset[str]) -> ProgSpec:
    return without(spec, unknown)


def make_input(spec: ProgSpec, rng: random.Random) -> JsonValue:
    """Input registers, with zeros common enough that conditional skips go both ways."""
    return {name: rng.choice((0, 0, 1, 2, 3, 4, 5, 6, 7, 8, 9)) for name in spec.registers[:INPUTS]}


BRANCH_ZERO_SHARE = 0.5  # how often a dialect draw zeroes the first input; make_input does so 2 times in 11
# The highest level P59 dialects are proven fair at (P-59 coverage test). Measured at L15, seeds 1 to 3: rule pairs
# cancel on every input (branch with call) or bind on disjoint inputs (branch against stack, mod, call), so rule U keeps
# 0 of 300 draws; every change level from 7 to 13 admits.
DIALECT_TOP = 13


def _branch_binds(spec: ProgSpec, x: dict[str, int], rng: random.Random) -> None:
    """Conditional skips test the first input, which is never written: at 0 every `jz` skips, so the rule binds. Half
    the draws only, as an always-zero first input leaves the other rules' code unrun on some programs."""
    if "branch" in spec.mechanisms and rng.random() < BRANCH_ZERO_SHARE:
        x[spec.registers[0]] = 0


def dialect_input(spec: ProgSpec, rng: random.Random) -> JsonValue:
    """A P59 dialect draw (P-59): make_input, then the branch rule's binder, the one rule that binds on few draws
    (measured: 2 in 11; every other rule binds on most). It never sees which rules an office ignores."""
    x: dict[str, int] = make_input(spec, rng)  # type: ignore[assignment]
    _branch_binds(spec, x, rng)
    return x


# ---------------------------------------------------------------- statement

def _listing(spec: ProgSpec) -> list[str]:
    def text(line: Line) -> str:
        op, a, b = line
        shown = (b, a) if spec.target_last and b and op in WRITES[:5] else (a, b)
        return " ".join(part for part in (op, *shown) if part)

    return [f"{i}: {text(line)}" for i, line in enumerate(spec.program)]


def _semantics(spec: ProgSpec) -> list[str]:
    m = spec.mechanisms
    t, s, n = ("S", "T", "N T") if spec.target_last else ("T", "S", "T N")
    lines = [f"`set {n}` puts the number N in T; `mov {t} {s}` copies S into T; `add {t} {s}` sets T to T + S; "
             f"`sub {t} {s}` sets T to T minus S."]
    if "mul" in m:
        lines.append(f"`mul {t} {s}` sets T to T times S.")
    if "loop" in m:
        lines.append("`loop R N` lowers R by 1, then jumps to line N if R is not 0.")
    if "branch" in m:
        lines.append("`jz R K` skips the next K lines when R is 0.")
    if "stack" in m:
        empty = "leaves R unchanged" if spec.pop_keeps else "sets R to 0"
        lines.append(f"`push R` puts R's value on a stack; `pop R` takes the top value into R (on an empty stack it "
                     f"{empty}).")
    if "call" in m:
        lines.append("`call N` remembers the next line and jumps to line N; `ret` goes back to the last remembered "
                     "line; `halt` stops the program.")
    if "out" in m:
        lines.append("`out R` appends R's value to the output.")
    if "mod" in m:
        lines.append(f"Every value written to a register is first reduced modulo {spec.base} (to 0 to "
                     f"{spec.base - 1}).")
    return lines


def describe(spec: ProgSpec) -> str:
    regs = ", ".join(f"`{r}`" for r in spec.registers)
    output = (", and `output` to the list of values written by `out`, in order" if "out" in spec.mechanisms
              else "")
    return "\n".join([
        f"A machine has the integer registers {regs}. `x` gives the starting values of "
        f"{', '.join(f'`{r}`' for r in spec.registers[:INPUTS])}; every other register starts at 0. The program runs "
        "from line 0, one line at a time, and stops after its last line.",
        "",
        "Instructions (T is the target register and S the source):",
        *[f"- {line}" for line in _semantics(spec)],
        "",
        "Program:",
        "```",
        *_listing(spec),
        "```",
        "",
        f"Return an object mapping `registers` to an object of every register's final value{output}.",
    ])


def difficulty(spec: ProgSpec) -> float:
    return float(spec.structure())


def hidden_count(level: int) -> int:
    return min(8 + level // 2, 16)


FAMILY: FamilyDef[ProgSpec] = FamilyDef(
    name="operate_program",
    title="Run a generated program by hand",
    build_spec=build_spec,
    describe=describe,
    make_input=make_input,
    reference=reference,
    difficulty=difficulty,
    hidden_count=hidden_count,
    witnesses=witnesses,
    reserved=True,
    dialect=DialectHooks(dialect_input=dialect_input, top=DIALECT_TOP),
)
