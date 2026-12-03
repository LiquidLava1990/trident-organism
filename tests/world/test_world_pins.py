"""Byte pins (P-59 step 1): practice generation and grading, and P-57 dialect items, exactly as at 54e6637.

A pin that breaks is a BLOCKER, never a re-pin: practice tasks and P-57 dialects already issued must regenerate and
grade identically. Write the pins once at the base commit with
`python -I "<repo>/tests/world/test_world_pins.py" --write`.
"""

from __future__ import annotations

import hashlib
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.world as world  # noqa: E402
from core.world import dialects  # noqa: E402
from core.world.common import without  # noqa: E402
from core.world.engine import JsonValue, WorldTask, build_spec, canonical, classify  # noqa: E402

PINS = Path(__file__).with_name("pins.json")
SEEDS = (0, 7)
NONCES = (0, 1)
PLAIN_LEVELS = (1, 5, 15)  # the levels pinned for a family whose spec has no mechanisms, beside its top
P57_FAMILIES = ("data_analysis", "estimation_and_units", "logic_grid", "operate_program", "probability", "word_maths")
P57_SEED, P57_K = 11, 2
P57_REFUSALS = (("constrained_writing", 3, "banned"), ("negotiation_and_allocation", 3, "cap"))


def _mechanisms(family: str, level: int) -> frozenset[str]:
    spec = build_spec(world.family_def(family), level, 0)
    return frozenset(getattr(spec, "mechanisms", frozenset()))


def pinned_levels(family: str) -> list[int]:
    """Every level where the family's mechanisms change, plus 1 and its top; PLAIN_LEVELS and the top without any."""
    top = world.family_def(family).top_level
    if not _mechanisms(family, 1) and not _mechanisms(family, top):
        return sorted({*PLAIN_LEVELS, top})
    changes = [level for level in range(2, top + 1) if _mechanisms(family, level) != _mechanisms(family, level - 1)]
    return sorted({1, *changes, top})


def _verdict_kinds(family: str, level: int, seed: int, cases: list[tuple[JsonValue, JsonValue]]) -> list[object]:
    """For every hidden case, the verdict kind of the reference answer and of each one-rule-ignored answer."""
    definition = world.family_def(family)
    base = build_spec(definition, level, seed)
    rules = sorted(world.droppable_rules(family) & frozenset(getattr(base, "mechanisms", frozenset())))
    kinds: list[object] = []
    for x, expected in cases:
        answers = [expected, *(definition.reference(without(base, frozenset({rule})), x) for rule in rules)]  # type: ignore[type-var]
        kinds.append([classify(definition, base, x, expected, answer) for answer in answers])
    return kinds


def practice_digest(family: str) -> str:
    """One sha256 over the family's pinned practice tasks, hidden cases and verdict kinds."""
    digest = hashlib.sha256()
    for level in pinned_levels(family):
        for seed in SEEDS:
            task = world.generate(family, level, seed)
            digest.update(f"{task.task_id}\n{task.statement}\n".encode("utf-8"))
            for nonce in NONCES:
                cases = world.hidden_cases(task, nonce)
                digest.update(canonical(cases).encode("utf-8"))  # type: ignore[arg-type]
                digest.update(json.dumps(_verdict_kinds(family, level, seed, cases)).encode("utf-8"))
    return digest.hexdigest()


def _task_digest(task: WorldTask, dropped: frozenset[str]) -> str:
    digest = hashlib.sha256(f"{task.task_id}\n{task.statement}\n".encode("utf-8"))
    for nonce in NONCES:
        digest.update(canonical(dialects.hidden_cases(task, dropped, P57_K, nonce)).encode("utf-8"))  # type: ignore[arg-type]
    return digest.hexdigest()


def p57_digest(family: str) -> str:
    """The sha256 of the first P-57 signature admission admits at the family's least dialect level, seed P57_SEED."""
    level = dialects.dialect_level(family, 1)
    assert level is not None, f"{family} has no dialect level"
    for dropped in dialects.signatures(family, level, P57_K):
        if dialects.admission_problem(family, level, dropped, P57_SEED, P57_K) is None:
            return f"{sorted(dropped)} {_task_digest(dialects.issue(family, level, dropped, P57_SEED, P57_K), dropped)}"
    return "none admitted"


def p57_refusal(family: str, level: int, rule: str) -> str:
    return str(dialects.admission_problem(family, level, frozenset({rule}), P57_SEED, P57_K))


def practice_families() -> list[str]:
    return [name for name in world.families() if not world.family_def(name).ledger_only]


def current_pins() -> dict[str, dict[str, str]]:
    return {"practice": {family: practice_digest(family) for family in practice_families()},
            "p57": {family: p57_digest(family) for family in P57_FAMILIES},
            "p57_refusals": {f"{family}:{rule}@{level}": p57_refusal(family, level, rule) for family, level, rule in P57_REFUSALS}}


def _stored() -> dict[str, dict[str, str]]:
    if not PINS.exists():
        raise FileNotFoundError(f"{PINS} is missing: write it once at the base commit with this module's --write")
    return json.loads(PINS.read_text(encoding="utf-8"))


class PracticePinTests(unittest.TestCase):
    def test_practice_generation_and_grading_are_byte_identical(self) -> None:
        stored = _stored()["practice"]
        self.assertEqual(sorted(stored), practice_families())
        for family in practice_families():
            with self.subTest(family=family):
                self.assertEqual(stored[family], practice_digest(family))


class P57PinTests(unittest.TestCase):
    def test_p57_dialect_items_are_byte_identical(self) -> None:
        stored = _stored()["p57"]
        for family in P57_FAMILIES:
            with self.subTest(family=family):
                self.assertEqual(stored[family], p57_digest(family))

    def test_p57_refusals_are_word_for_word(self) -> None:
        stored = _stored()["p57_refusals"]
        for family, level, rule in P57_REFUSALS:
            with self.subTest(family=family):
                self.assertEqual(stored[f"{family}:{rule}@{level}"], p57_refusal(family, level, rule))


if __name__ == "__main__":
    if sys.argv[1:] == ["--write"]:
        PINS.write_text(json.dumps(current_pins(), indent=1, sort_keys=True) + "\n", encoding="utf-8")
        print(f"wrote {PINS}")
    else:
        unittest.main()
