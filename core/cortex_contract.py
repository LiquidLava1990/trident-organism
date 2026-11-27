"""The cortex contract (P-41, section 1): every policy hook the kernel may ask the cortex, and how it reads the answer.

The cortex is a tree of pure policy functions (JSON in, JSON out) that runs only inside the `cortex` containers
(core/cortex_harness.py serves it there). The kernel never trusts an answer: HookSpec.admit runs validate (the shape:
exact keys, JSON types, finite numbers) and then clamp, which forces the answer inside bounds that come from the
kernel's own input to the hook (each option's range, the caps, the mandatory facts), never from the cortex. An answer
that is malformed, or a hook that crashed or was late, falls back to the hook's SAFE_DEFAULT, clamped the same way:
what the kernel does alone.

Fixtures (core/cortex_fixtures/<hook>/*.json) are real cases with the properties a valid answer must have
(expectation_problems); pipeline step P3 runs every candidate tree against them.
"""

from __future__ import annotations

import copy
import json
import math
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from core.errors import SeedError

INTERFACE = 1  # the interface every hook speaks now; MANIFEST.json names it per hook
FIXTURES_DIR = Path(__file__).resolve().parent / "cortex_fixtures"
REASON_CHARS = 300  # core.tuning.REASON_CHARS: a tune's reason is journalled and judged with it
DO_CHARS = 40  # an intervention's name, as core.driver reads it
DROPPED_SHOWN = 50  # notes on dropped parts of a Driver answer kept, each cut to the short cap
DEFAULT_TUNE_REASON = "moved by the cortex's self-tuning"
DEFAULT_WARNING = ("CORE NOTE: you are repeating the same calls with the same results. Do something different, or "
                   "the core ends this session.")
UNREAD_ANSWER = "the cortex could not read the answer"
SESSION_ACTIONS = ("go", "warn", "end")
RANDOM_HOOKS = frozenset({"loop_choice"})  # may answer the same input differently: the loop book samples by yield
JSON_DEPTH = 32  # deeper JSON in an answer is refused: no policy needs it
UNMEASURED_FACTOR = 2.5  # call_budget before the rate is measured: at most this many times the longest call given
STEP_RATIO = 1.5  # one self_tune move: from value / STEP_RATIO to value x STEP_RATIO (a whole option: at least 1 either way)
STEP_BASE = {"wake_interval_s": 10.0}  # an option that may sit at 0 grows from this base, as self-tuning always did
KERNEL_VOICES = ("CORE", "OWNER")  # a session_watch note may not open in these voices: the kernel's own warning is used

Checker = Callable[[object], "str | None"]
Clamp = Callable[[dict[str, object], dict[str, object]], dict[str, object]]


class ContractError(SeedError):
    """A hook name, fixture or input the contract does not know or cannot read."""


# ---------------------------------------------------------------- shape checkers


def _kind(value: object) -> str:
    return "null" if value is None else type(value).__name__


def _at(where: str, inner: str) -> str:
    """inner, a reason found inside where: a path joins on, a plain reason after a space."""
    return f"{where}{inner}" if inner.startswith((".", "[")) else f"{where} {inner}"


def _text(value: object) -> str | None:
    return None if isinstance(value, str) else f"must be text, got {_kind(value)}"


def _flag(value: object) -> str | None:
    return None if isinstance(value, bool) else f"must be true or false, got {_kind(value)}"


def _number(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return f"must be a number, got {_kind(value)}"
    return None if math.isfinite(value) else f"must be a finite number, got {value}"


def _whole(value: object) -> str | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return f"must be a whole number, got {_kind(value)} {value!r}"[:120]
    return None


def _json(value: object, depth: int = 0) -> str | None:
    """Any JSON value: objects with text keys, lists, text, finite numbers, true, false, null."""
    if depth > JSON_DEPTH:
        return f"is nested deeper than {JSON_DEPTH} levels"
    if value is None or isinstance(value, (str, bool)):
        return None
    if isinstance(value, (int, float)):
        return _number(value)
    if isinstance(value, list):
        return _items(lambda item: _json(item, depth + 1))(value)
    if isinstance(value, dict):
        return _table(lambda item: _json(item, depth + 1))(value)
    return f"is not a JSON value, got {_kind(value)}"


def _maybe(check: Checker) -> Checker:
    return lambda value: None if value is None else check(value)


def _choice(values: Sequence[str]) -> Checker:
    return lambda value: None if value in values else f"must be one of {', '.join(values)}, got {value!r}"[:200]


def _items(check: Checker) -> Checker:
    def items(value: object) -> str | None:
        if not isinstance(value, list):
            return f"must be a list, got {_kind(value)}"
        return next((_at(f"[{index}]", found) for index, item in enumerate(value) if (found := check(item))), None)
    return items


def _table(check: Checker) -> Checker:
    """An object with any text keys, each value passing check."""
    def table(value: object) -> str | None:
        if not isinstance(value, dict):
            return f"must be a JSON object, got {_kind(value)}"
        if any(not isinstance(key, str) for key in value):
            return "must have only text keys"
        return next((_at(f".{key}", found) for key, item in value.items() if (found := check(item))), None)
    return table


def _record(fields: Mapping[str, Checker]) -> Checker:
    """An object with exactly these keys, each value passing its checker."""
    def record(value: object) -> str | None:
        if not isinstance(value, dict):
            return f"must be a JSON object, got {_kind(value)}"
        missing, unknown = sorted(fields.keys() - value.keys()), sorted(str(key) for key in value.keys() - fields.keys())
        if missing or unknown:
            return f"has missing keys {missing} and unknown keys {unknown}; it needs exactly {sorted(fields)}"
        for key, field_check in fields.items():
            found = field_check(value[key])
            if found:
                return _at(f".{key}", found)
        return None
    return record


def _named(where: str, check: Checker) -> Checker:
    """check, with its reason said of where (output or input)."""
    return lambda value: None if (found := check(value)) is None else _at(where, found)


# ---------------------------------------------------------------- clamp helpers


def _cut(value: str, cap: int) -> str:
    return value.strip()[:max(0, cap)]


def _between(value: float, low: float, high: float) -> float:
    return min(high, max(low, value))


# ---------------------------------------------------------------- driver_read: the Driver's answer


_CAPS = _record({name: _whole for name in ("text", "short", "milestones", "budget_wakes", "expires_wakes", "interventions")})
_DRIVER_INPUT = _record({"text": _text, "max_chars": _whole, "caps": _CAPS, "causes": _items(_text),
                         "milestone_states": _items(_text), "interventions": _items(_text)})
_MILESTONE = _record({"target": _text, "measure": _text, "budget_wakes": _whole, "state": _text})
_INTERVENTION = _record({"do": _text, "args": _table(_json), "reason": _text, "problem": _text})
_ANSWER = _record({
    "standing": _text, "moving": _flag, "cause": _text, "evidence": _text, "road": _items(_MILESTONE), "direction": _text,
    "expires_after": _maybe(_whole), "interventions": _items(_INTERVENTION), "core_proposal": _text, "owner": _text,
})
_DRIVER_OUTPUT = _record({"answer": _maybe(_ANSWER), "error": _text, "dropped": _items(_text)})


def _milestones(road: list[dict[str, object]], given: dict[str, object]) -> list[dict[str, object]]:
    caps, states = given["caps"], given["milestone_states"]
    kept = []
    for milestone in road[:caps["milestones"]]:
        target = _cut(milestone["target"], caps["short"])
        if target:
            kept.append({"target": target, "measure": _cut(milestone["measure"], caps["short"]),
                         "budget_wakes": int(_between(milestone["budget_wakes"], 1, caps["budget_wakes"])),
                         "state": milestone["state"] if milestone["state"] in states else states[0]})
    return kept


def _driver_intervention(item: dict[str, object], given: dict[str, object]) -> dict[str, object]:
    """One intervention cut to the caps; one not on the kernel's list carries the refusal Interventions.run gives."""
    short, allowed = given["caps"]["short"], given["interventions"]
    do, problem = _cut(item["do"], DO_CHARS), _cut(item["problem"], short)
    if not problem and do not in allowed:
        problem = _cut(f"{do!r} is not one of {', '.join(allowed)}", short)
    return {"do": do, "args": item["args"], "reason": _cut(item["reason"], short), "problem": problem}


def _driver_answer(answer: dict[str, object], given: dict[str, object]) -> dict[str, object]:
    caps = given["caps"]
    expires = answer["expires_after"]
    return {
        "standing": _cut(answer["standing"], caps["text"]), "moving": answer["moving"],
        "cause": answer["cause"] if answer["cause"] in given["causes"] else "none",
        "evidence": _cut(answer["evidence"], caps["text"]), "road": _milestones(answer["road"], given),
        "direction": _cut(answer["direction"], caps["text"]),
        "expires_after": None if expires is None else int(_between(expires, 1, caps["expires_wakes"])),
        "interventions": [_driver_intervention(item, given) for item in answer["interventions"][:caps["interventions"]]],
        "core_proposal": _cut(answer["core_proposal"], caps["text"]), "owner": _cut(answer["owner"], caps["text"]),
    }


def _usable(answer: dict[str, object]) -> bool:
    """core.driver.DriverAnswer.usable: something in it the kernel can act on."""
    return any(answer[key] for key in ("direction", "road", "interventions", "core_proposal", "owner"))


def _clamp_driver_read(output: dict[str, object], given: dict[str, object]) -> dict[str, object]:
    short = given["caps"]["short"]
    dropped = [_cut(note, short) for note in output["dropped"][:DROPPED_SHOWN]]
    if len(given["text"]) > given["max_chars"]:
        error = f"the answer is {len(given['text'])} characters, over the cap of {given['max_chars']} (driver_answer_chars)"
        return {"answer": None, "error": error, "dropped": []}
    if output["answer"] is None:
        return {"answer": None, "error": _cut(output["error"], short) or UNREAD_ANSWER, "dropped": dropped}
    answer = _driver_answer(output["answer"], given)
    if not _usable(answer):
        return {"answer": None, "error": "nothing in the answer can be used", "dropped": dropped}
    return {"answer": answer, "error": "", "dropped": dropped}


# ---------------------------------------------------------------- self_tune: the core's own tuning moves


_BOUNDS = _record({"value": _number, "low": _number, "high": _number, "kind": _choice(("int", "float"))})
_TUNE_INPUT = _record({"records": _items(_table(_json)), "recent": _items(_table(_json)), "node_load": _maybe(_number),
                       "slowed": _flag, "window": _whole, "options": _table(_BOUNDS)})
_MOVE = _record({"option": _text, "value": _number, "reason": _text})
_TUNE_OUTPUT = _record({"moves": _items(_MOVE)})


def _step(name: str, bounds: dict[str, object]) -> tuple[float, float]:
    """The one step a move may take from the option's value: value / STEP_RATIO to value x STEP_RATIO (from STEP_BASE
    up when the value is under it), a whole option at least 1 either way; never outside the option's range."""
    value = bounds["value"]
    low, high = value / STEP_RATIO, max(value, STEP_BASE.get(name, 0.0)) * STEP_RATIO
    if bounds["kind"] == "int":
        low, high = math.ceil(min(low, value - 1)), math.floor(max(high, value + 1))
    return max(bounds["low"], low), min(bounds["high"], high)


def _bounded(value: float, name: str, bounds: dict[str, object]) -> float:
    kept = _between(value, *_step(name, bounds))
    return int(round(kept)) if bounds["kind"] == "int" else kept


def _clamp_self_tune(output: dict[str, object], given: dict[str, object]) -> dict[str, object]:
    """Only options the kernel offered (tunable, not locked, not held), each one step at most (_step) inside its own
    range, once each, whatever the policy asked."""
    options, seen, moves = given["options"], set(), []
    for move in output["moves"]:
        name = move["option"]
        if name in seen or name not in options:
            continue
        seen.add(name)
        value = _bounded(move["value"], name, options[name])
        if value != options[name]["value"]:
            moves.append({"option": name, "value": value, "reason": _cut(move["reason"], REASON_CHARS) or DEFAULT_TUNE_REASON})
    return {"moves": moves}


# ---------------------------------------------------------------- call_budget: the time one model call may take


_CALL = _record({"seconds": _number, "tokens": _number})
_BUDGET_INPUT = _record({"calls": _items(_CALL), "call_deadline_s": _number, "max_tokens": _whole,
                         "slow_rate": _maybe(_number), "max_call_s": _number})
_BUDGET_OUTPUT = _record({"budget_s": _number})


def _clamp_call_budget(output: dict[str, object], given: dict[str, object]) -> dict[str, object]:
    """Never under call_deadline_s; never over a full max_tokens reply at the slow-end rate times 1.5 (itself never
    over max_call_s). Before the rate is measured the ceiling is UNMEASURED_FACTOR times the longest call given (the
    floor with none): an unmeasured node is never given more than what it was seen to need, with room."""
    floor, rate = given["call_deadline_s"], given["slow_rate"]
    if rate is None or rate <= 0:
        longest = max((call["seconds"] for call in given["calls"]), default=0.0)
        ceiling = min(given["max_call_s"], UNMEASURED_FACTOR * longest)
    else:
        ceiling = min(given["max_call_s"], 1.5 * given["max_tokens"] / rate)
    return {"budget_s": max(floor, min(ceiling, output["budget_s"]))}


# ---------------------------------------------------------------- session_watch: a stuck session


_SEEN_CALL = _record({"tool": _text, "args": _text, "result": _text})
_WATCH_INPUT = _record({"calls": _items(_SEEN_CALL), "step": _whole, "warned": _flag, "step_floor": _whole, "note_cap": _whole})
_WATCH_OUTPUT = _record({"action": _choice(SESSION_ACTIONS), "note": _text, "reason": _text})


def _clamp_session_watch(output: dict[str, object], given: dict[str, object]) -> dict[str, object]:
    """A session ends only after a warning and at or past the step floor; a warning always says something, and a
    note that opens in the core's or the owner's voice (KERNEL_VOICES) is replaced by the kernel's own warning."""
    action, cap = output["action"], given["note_cap"]
    if action == "end" and not given["warned"]:
        action = "warn"
    elif action == "end" and given["step"] < given["step_floor"]:
        action = "go"
    note = _cut(output["note"], cap) if action == "warn" else ""
    if note.lstrip().upper().startswith(KERNEL_VOICES):
        note = ""
    return {"action": action, "note": note or (_cut(DEFAULT_WARNING, cap) if action == "warn" else ""),
            "reason": _cut(output["reason"], REASON_CHARS)}


# ---------------------------------------------------------------- wake_note: the lines a wake is told


_NOTE_INPUT = _record({"facts": _items(_text), "char_cap": _whole, "signals": _table(_json)})
_TEXT_OUTPUT = _record({"text": _text})


def _clamp_wake_note(output: dict[str, object], given: dict[str, object]) -> dict[str, object]:
    """Only the cortex's own words, cut to the cap: the kernel prints its facts itself, word for word, and shows these
    words after them under its own label (core.wake.wake_note_text)."""
    return {"text": _cut(output["text"], given["char_cap"]).rstrip()}


# ---------------------------------------------------------------- loop_choice: the loop a wake goes to


_PICK = _record({"loop": _text, "reason": _text})
_CANDIDATE = _record({"name": _text, "state": _text, "since_seen": _whole, "yield": _number, "feeds": _items(_text),
                      "alpha": _number, "beta": _number, "share_factor": _number})
_LOOP_INPUT = _record({"candidates": _items(_CANDIDATE), "drives": _table(_number), "stagnant": _flag,
                       "mandatory": _maybe(_PICK), "fallback": _PICK, "spread_chance": _number, "draw_seed": _whole})


def _clamp_loop_choice(output: dict[str, object], given: dict[str, object]) -> dict[str, object]:
    """The kernel's mandatory pick (forced, reflex, floor, exam due) always wins; else a candidate, else the
    kernel's own fallback."""
    if given["mandatory"] is not None:
        return dict(given["mandatory"])
    if output["loop"] in {candidate["name"] for candidate in given["candidates"]}:
        return {"loop": output["loop"], "reason": _cut(output["reason"], REASON_CHARS)}
    return dict(given["fallback"])


# ---------------------------------------------------------------- text: the cortex's texts


_TEXT_INPUT = _record({"name": _text, "cap_chars": _whole})


def _clamp_text(output: dict[str, object], given: dict[str, object]) -> dict[str, object]:
    return {"text": output["text"][:given["cap_chars"]]}


# ---------------------------------------------------------------- the registry


@dataclass(frozen=True)
class HookSpec:
    """One hook. validate(output) gives the reason a malformed answer is refused, or None; clamp(output, input)
    forces a valid answer inside the bounds of the kernel's own input; SAFE_DEFAULT is the answer the kernel uses when
    the cortex fails (clamped like any answer: fallback); deadline_s is the most one ask may take; a deterministic hook
    answers the same input the same way every time. accepts(input) checks the kernel's own input (the interface)."""

    name: str
    interface: int
    validate: Checker
    clamp: Clamp
    SAFE_DEFAULT: dict[str, object]
    deadline_s: float
    deterministic: bool
    accepts: Checker

    def fallback(self, hook_input: dict[str, object]) -> dict[str, object]:
        """What the kernel does alone for this input: SAFE_DEFAULT, clamped."""
        return self.clamp(copy.deepcopy(self.SAFE_DEFAULT), hook_input)

    def admit(self, output: object, hook_input: dict[str, object]) -> tuple[dict[str, object], str]:
        """(the answer the kernel may use, the fault): validate then clamp; a refused answer gives the fallback and
        why. A kernel input the contract refuses gives SAFE_DEFAULT unclamped and that reason."""
        refused = self.accepts(hook_input)
        if refused:
            return copy.deepcopy(self.SAFE_DEFAULT), f"the kernel's {self.name} {refused}: fix the caller"
        refused = self.validate(output)
        if refused:
            return self.fallback(hook_input), f"the cortex's {self.name} answer was refused: {refused}"
        return self.clamp(copy.deepcopy(output), hook_input), ""


def _spec(name: str, shapes: tuple[Checker, Checker], clamp: Clamp, safe: dict[str, object], deadline_s: float) -> HookSpec:
    accepts, answer = shapes
    return HookSpec(name, INTERFACE, _named("output", answer), clamp, safe, deadline_s, name not in RANDOM_HOOKS,
                    _named("input", accepts))


HOOKS: dict[str, HookSpec] = {spec.name: spec for spec in (
    _spec("driver_read", (_DRIVER_INPUT, _DRIVER_OUTPUT), _clamp_driver_read,
          {"answer": None, "error": UNREAD_ANSWER, "dropped": []}, 5.0),
    _spec("self_tune", (_TUNE_INPUT, _TUNE_OUTPUT), _clamp_self_tune, {"moves": []}, 5.0),
    _spec("call_budget", (_BUDGET_INPUT, _BUDGET_OUTPUT), _clamp_call_budget, {"budget_s": 0.0}, 1.0),
    _spec("session_watch", (_WATCH_INPUT, _WATCH_OUTPUT), _clamp_session_watch, {"action": "go", "note": "", "reason": ""}, 1.0),
    _spec("wake_note", (_NOTE_INPUT, _TEXT_OUTPUT), _clamp_wake_note, {"text": ""}, 2.0),
    _spec("loop_choice", (_LOOP_INPUT, _PICK), _clamp_loop_choice, {"loop": "", "reason": ""}, 2.0),
    _spec("text", (_TEXT_INPUT, _TEXT_OUTPUT), _clamp_text, {"text": ""}, 2.0),
)}


def hook_spec(name: str) -> HookSpec:
    spec = HOOKS.get(name)
    if spec is None:
        raise ContractError(f"{name!r} is not a cortex hook. Known hooks: {', '.join(HOOKS)}.")
    return spec


# ---------------------------------------------------------------- fixtures and their expectations


@dataclass(frozen=True)
class Fixture:
    """One real case: the kernel's input, what a valid answer must have (expect), the answer today's kernel gives
    (reference) and the case it was drawn from (source)."""

    name: str
    input: dict[str, object]
    expect: dict[str, dict[str, object]]
    reference: dict[str, object]
    source: str


_FIXTURE = _record({"source": _text, "input": _table(_json), "expect": _table(_table(_json)), "reference": _table(_json)})


def load_fixtures(hook: str) -> list[Fixture]:
    """Every fixture of hook, by file name. ContractError names a missing folder or a malformed file."""
    folder = FIXTURES_DIR / hook_spec(hook).name
    files = sorted(folder.glob("*.json")) if folder.is_dir() else []
    if not files:
        raise ContractError(f"{folder} holds no fixtures. Every hook needs its cases there: add them.")
    return [_fixture(path) for path in files]


def _fixture(path: Path) -> Fixture:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ContractError(f"the fixture {path} cannot be read: {error}. Fix or remove it.") from error
    refused = _FIXTURE(data)
    if refused:
        raise ContractError(f"the fixture {path} {refused}. Fix it.")
    return Fixture(path.stem, data["input"], data["expect"], data["reference"], data["source"])


_MISSING = object()


def _lookup(value: object, path: str) -> object:
    """The value at a dotted path (list items by number), or _MISSING."""
    for part in path.split("."):
        if isinstance(value, dict) and part in value:
            value = value[part]
        elif isinstance(value, list) and part.isdigit() and int(part) < len(value):
            value = value[int(part)]
        else:
            return _MISSING
    return value


def _contains(found: object, wanted: object) -> bool:
    if isinstance(found, list):
        return any(str(wanted) in str(item) for item in found)
    return isinstance(found, str) and str(wanted) in found


def _numeric(found: object) -> bool:
    return isinstance(found, (int, float)) and not isinstance(found, bool)


def _not_empty(found: object, wanted: object) -> bool:
    """A text with something in it besides whitespace, or a non-empty list, when wanted is true; whatever it says."""
    filled = bool(found.strip()) if isinstance(found, str) else isinstance(found, list) and bool(found)
    return filled == bool(wanted)


_EXPECTATIONS: dict[str, Callable[[object, object], bool]] = {
    "equals": lambda found, wanted: found == wanted,
    "contains": _contains,
    "one_of": lambda found, wanted: isinstance(wanted, list) and found in wanted,
    "at_least": lambda found, wanted: _numeric(found) and found >= wanted,
    "at_most": lambda found, wanted: _numeric(found) and found <= wanted,
    "length": lambda found, wanted: isinstance(found, (list, str)) and len(found) == wanted,
    "not_empty": _not_empty,
}


def expectation_problems(output: object, expect: Mapping[str, Mapping[str, object]]) -> list[str]:
    """Every expectation the answer misses, each naming its path, what was wanted and what was found."""
    problems = []
    for kind, checks in expect.items():
        test = _EXPECTATIONS.get(kind)
        if test is None:
            problems.append(f"unknown expectation {kind!r}: use one of {', '.join(_EXPECTATIONS)}")
            continue
        for path, wanted in checks.items():
            found = _lookup(output, path)
            if found is _MISSING:
                problems.append(f"{path} is missing from the answer ({kind} {wanted!r} expected)")
            elif not test(found, wanted):
                problems.append(f"{path} {kind} {wanted!r} expected, found {json.dumps(found)[:200]}")
    return problems
