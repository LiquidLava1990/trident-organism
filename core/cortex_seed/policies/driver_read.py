"""driver_read (P-41 S6): the Driver's answer text, read leniently into the shape the kernel acts on.

Moved out of core/driver.py (parse_answer and _Reader). A part that cannot be used is dropped and named in "dropped",
the rest stands. "error" (with "answer" null) only when the text is not one JSON object or nothing in it can be used.
Every cap, the causes, the milestone states and the intervention list come from the input: the kernel owns them, and
it validates and clamps this answer again (core/cortex_contract.py). Standard library only.
"""

from __future__ import annotations

import json
import re

ANSWER_KEYS = frozenset({"standing", "moving", "diagnosis", "road", "direction", "interventions", "core_proposal", "owner"})
MILESTONE_KEYS = frozenset({"target", "measure", "budget_wakes", "state"})
DIAGNOSIS_KEYS = frozenset({"cause", "evidence"})
DIRECTION_KEYS = frozenset({"text"})
# The expiry as driver.md writes it, then the spellings the mind reaches for; read in "direction" or at the top.
EXPIRY_KEYS = frozenset({"expires_after_wakes", "expires_after", "expires_in_wakes", "expire_after_wakes", "expires", "expiry_wakes"})
INTERVENTION_KEYS = frozenset({"do", "args", "reason"})
NAME_CHARS = 40  # a cause or an intervention's name
_FENCE = re.compile(r"^```(?:json)?\s*(.*?)\s*```$", re.DOTALL)


class AnswerError(Exception):
    """Nothing in the answer can be used; the message goes back to the Driver."""


def _dumped(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, default=str)


def _whole_number(value: object) -> int | None:
    """A whole number written as a number or as digits; None for anything else."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return int(value.strip()) if isinstance(value, str) and value.strip().isdigit() else None


def _text(container: dict[str, object], key: str, limit: int, required: bool = True) -> str:
    value = container.get(key)
    if not isinstance(value, str):
        raise AnswerError(f'"{key}" must be text, got {type(value).__name__}')
    if required and not value.strip():
        raise AnswerError(f'"{key}" must not be empty')
    if len(value) > limit:
        raise AnswerError(f'"{key}" is {len(value)} characters, over its cap of {limit}')
    return value.strip()


class Reader:
    """Reads one answer leniently against the input's caps; notes holds every part dropped, and why."""

    def __init__(self, given: dict[str, object]) -> None:
        self.caps: dict[str, int] = given["caps"]
        self.causes: list[str] = given["causes"]
        self.states: list[str] = given["milestone_states"]
        self.notes: list[str] = []

    def unknown(self, raw: dict[str, object], known: frozenset[str], where: str) -> None:
        extra = sorted(str(key) for key in raw.keys() - known)
        if extra:
            self.notes.append(f"unknown key(s) in {where} were dropped: {', '.join(extra)}")

    def text(self, container: dict[str, object], key: str, limit: int) -> str:
        value = container.get(key)
        if value is None:
            return ""
        if not isinstance(value, str):
            self.notes.append(f'"{key}" must be text, got {type(value).__name__}: it was dropped')
            return ""
        if len(value.strip()) > limit:
            self.notes.append(f'"{key}" is {len(value.strip())} characters, over its cap of {limit}: it was cut to the cap')
        return value.strip()[:limit]

    def whole(self, value: object, what: str, low: int, high: int) -> int | None:
        number = _whole_number(value)
        if number is None:
            self.notes.append(f"{what} must be a whole number from {low} to {high}, got {value!r}: it was dropped")
            return None
        kept = min(high, max(low, number))
        if kept != number:
            self.notes.append(f"{what} must be a whole number from {low} to {high}, got {number}: {kept} was used")
        return kept

    def moving(self, value: object) -> bool:
        if isinstance(value, bool):
            return value
        if value is not None:
            self.notes.append(f'"moving" must be true or false, got {value!r}: it was read as false')
        return False

    def diagnosis(self, raw: object) -> tuple[str, str]:
        if not isinstance(raw, dict):
            if raw is not None:
                self.notes.append('"diagnosis" must be a JSON object with "cause" and "evidence": it was dropped')
            return "none", ""
        self.unknown(raw, DIAGNOSIS_KEYS, '"diagnosis"')
        cause = self.text(raw, "cause", NAME_CHARS).lower()
        known = next((name for name in self.causes if cause.startswith(name)), None)
        if known is None:
            self.notes.append(f"the diagnosis cause must be one of {', '.join(self.causes)}, got {cause!r}: it was read as none")
        return known or "none", self.text(raw, "evidence", self.caps["text"])

    def direction(self, data: dict[str, object]) -> tuple[str, int | None]:
        raw = data.get("direction")
        source: dict[str, object] = {"text": raw} if isinstance(raw, str) else raw if isinstance(raw, dict) else {}
        if isinstance(raw, dict):
            self.unknown(raw, DIRECTION_KEYS | EXPIRY_KEYS, '"direction"')
        elif raw is not None and not isinstance(raw, str):
            self.notes.append('"direction" must be a JSON object with "text" and "expires_after_wakes": it was dropped')
        text = self.text(source, "text", self.caps["text"])
        if not text:
            self.notes.append("no direction text: the direction from before stays")
        given = next((place[key] for place in (source, data) for key in sorted(EXPIRY_KEYS) if key in place), None)
        return text, None if given is None else self.whole(given, '"expires_after_wakes"', 1, self.caps["expires_wakes"])

    def milestone(self, raw: object) -> dict[str, object] | None:
        if not isinstance(raw, dict):
            self.notes.append("a road milestone must be a JSON object: it was dropped")
            return None
        self.unknown(raw, MILESTONE_KEYS, "a road milestone")
        target = self.text(raw, "target", self.caps["short"])
        budget = self.whole(raw.get("budget_wakes"), '"budget_wakes"', 1, self.caps["budget_wakes"])
        if not target or budget is None:
            self.notes.append(f"a milestone without a target or a budget was dropped: {_dumped(raw)[:200]}")
            return None
        state = str(raw.get("state") or "open").strip().lower()
        if state not in self.states:
            self.notes.append(f"a milestone state must be one of {', '.join(self.states)}, got {state!r}: it was read as open")
            state = "open"
        return {"target": target, "measure": self.text(raw, "measure", self.caps["short"]), "budget_wakes": budget, "state": state}

    def road(self, raw: object) -> list[dict[str, object]]:
        if raw is not None and not isinstance(raw, list):
            self.notes.append(f'"road" must be a list of milestones, got {type(raw).__name__}: the road from before stays')
            return []
        items, most = raw or [], self.caps["milestones"]
        if len(items) > most:
            self.notes.append(f'"road" has {len(items)} milestones, over the {most} allowed: the first {most} were read')
        read = [self.milestone(item) for item in items[:most]]
        road = [milestone for milestone in read if milestone is not None]
        if len(road) < len(read):
            self.notes.append(f"{len(read) - len(road)} of {len(read)} milestones could not be used: the road from before stays")
            return []
        if not road:
            self.notes.append("no road: the road from before stays")
        return road

    def interventions(self, raw: object) -> list[dict[str, object]]:
        if raw is None:
            return []
        if not isinstance(raw, list):
            self.notes.append(f'"interventions" must be a list, got {type(raw).__name__}: none were made')
            return []
        most = self.caps["interventions"]
        if len(raw) > most:
            self.notes.append(f'"interventions" lists {len(raw)}, over {most}: the first {most} were read')
        return [self.intervention(self.folded(item)) for item in raw[:most]]

    def folded(self, raw: object) -> object:
        """An intervention with every key other than do, args and reason moved into args, where the Driver meant it
        (live: {"do": "lane_hint", "text": ...}). An args entry of the same name wins; the one beside it is named as
        dropped. Anything that is not an object with object args is left for intervention to refuse."""
        if not isinstance(raw, dict) or not isinstance(raw.get("args", {}), dict):
            return raw
        stray = {key: value for key, value in raw.items() if key not in INTERVENTION_KEYS}
        if not stray:
            return raw
        args: dict[str, object] = raw.get("args", {})
        for key in sorted(stray.keys() & args.keys()):
            self.notes.append(f'{raw.get("do")}: "{key}" was given both in "args" and beside it; the one beside it '
                              f"({_dumped(stray[key])[:200]}) was dropped")
        kept = {key: value for key, value in raw.items() if key in INTERVENTION_KEYS}
        return kept | {"args": stray | args}

    def intervention(self, raw: object) -> dict[str, object]:
        """One intervention, or a refused stand-in when it is badly written: one bad adjustment never costs the
        Driver its direction and its road."""
        try:
            return self.well_formed(raw)
        except AnswerError as error:
            named = raw.get("do") if isinstance(raw, dict) else None
            return {"do": named[:NAME_CHARS] if isinstance(named, str) else "", "args": {}, "reason": "", "problem": str(error)}

    def well_formed(self, raw: object) -> dict[str, object]:
        if not isinstance(raw, dict):
            raise AnswerError("an intervention must be a JSON object")
        item = {"args": {}, "reason": ""} | raw
        missing, unknown = INTERVENTION_KEYS - item.keys(), item.keys() - INTERVENTION_KEYS
        if missing or unknown:
            raise AnswerError(f"an intervention: missing {sorted(missing)}, unknown {sorted(unknown)}")
        if not isinstance(item["args"], dict):
            raise AnswerError('an intervention\'s "args" must be a JSON object')
        return {"do": _text(item, "do", NAME_CHARS), "args": item["args"],
                "reason": _text(item, "reason", self.caps["short"], required=False), "problem": ""}


def _json_in(text: str) -> object:
    """The JSON value in text: the whole text, a fenced block, or the outermost braces with prose around them."""
    fenced = _FENCE.match(text)
    candidates = [fenced.group(1) if fenced else text]
    start, end = text.find("{"), text.rfind("}")
    if 0 <= start < end:
        candidates.append(text[start:end + 1])
    problem: ValueError | None = None
    for candidate in candidates:
        try:
            return json.loads(candidate)
        except ValueError as error:
            problem = problem or error
    raise AnswerError(f"the answer is not one JSON object: {problem}")


def _answer_object(text: str, max_chars: int) -> dict[str, object]:
    if len(text) > max_chars:
        raise AnswerError(f"the answer is {len(text)} characters, over the cap of {max_chars} (driver_answer_chars)")
    data = _json_in(text.strip())
    if not isinstance(data, dict):
        raise AnswerError(f"the answer must be a JSON object, got a JSON {type(data).__name__}")
    return data


def _usable(answer: dict[str, object]) -> bool:
    return any(answer[key] for key in ("direction", "road", "interventions", "core_proposal", "owner"))


def _read_answer(given: dict[str, object]) -> tuple[dict[str, object], list[str]]:
    data = _answer_object(given["text"], given["max_chars"])
    reader, text_cap = Reader(given), given["caps"]["text"]
    reader.unknown(data, ANSWER_KEYS | EXPIRY_KEYS, "the answer")
    cause, evidence = reader.diagnosis(data.get("diagnosis"))
    direction, expires = reader.direction(data)
    answer = {
        "standing": reader.text(data, "standing", text_cap), "moving": reader.moving(data.get("moving")), "cause": cause,
        "evidence": evidence, "road": reader.road(data.get("road")), "direction": direction, "expires_after": expires,
        "interventions": reader.interventions(data.get("interventions")),
        "core_proposal": reader.text(data, "core_proposal", text_cap), "owner": reader.text(data, "owner", text_cap),
    }
    if not _usable(answer):
        raise AnswerError("nothing in the answer can be used: " + "; ".join(reader.notes))
    return answer, reader.notes


def read(given: dict[str, object]) -> dict[str, object]:
    """The hook: {"answer", "error", "dropped"} for the Driver's answer text in given."""
    try:
        answer, dropped = _read_answer(given)
    except AnswerError as error:
        return {"answer": None, "error": str(error), "dropped": []}
    return {"answer": answer, "error": "", "dropped": dropped}
