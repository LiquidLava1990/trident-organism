"""The World: unlimited fresh programming tasks with hidden, randomized verification.

Public contract (DESIGN.md section 9):

    families() -> list[str]
    generate(family, level, seed) -> WorldTask
    verify(task, run_cases, nonce) -> WorldVerdict

Hidden cases are derived from (seed, nonce) and graded against references that
live only in this package, inside the core process.

Reserved families (DESIGN.md section 9b, novelty gauge) appear only in the
yardstick: `families(kind="practice")` never returns them. New family modules
enter through `register_family`, reserved by default.
"""

from __future__ import annotations

import dataclasses
from types import ModuleType

from core.world import (
    codec,
    constrained_writing,
    data_analysis,
    diagnosis,
    estimation_and_units,
    engine,
    graph_search,
    logic_grid,
    long_memory,
    long_reading,
    long_spec,
    negotiation_and_allocation,
    operate_program,
    planning,
    probability,
    program_repair,
    record_parsing,
    rule_induction,
    scheduling,
    spec_from_examples_and_text,
    stack_lang,
    staged_build,
    state_machine,
    step_simulation,
    table_queries,
    text_transforms,
    word_maths,
)
from core.world.engine import (
    FamilyDef,
    FamilyRegistrationError,
    GenerationError,
    InvalidKindError,
    InvalidLevelError,
    InvalidSeedError,
    JsonValue,
    RunCases,
    STAGES,
    TaskMismatchError,
    UnknownFamilyError,
    WorldError,
    WorldTask,
    WorldVerdict,
    build_spec,
    canonical,
    check_level,
    check_seed,
    graded,
    hidden_inputs,
    render_statement,
    stage_of,
    staged_parts,
    staged_seed,
    stages_for,
    stages_of,
    task_id_for,
)

FAMILY_KINDS = ("all", "practice", "reserved")
_PROBE_LEVELS = (1, 3)

_BUILT_IN_MODULES: tuple[ModuleType, ...] = (
    codec, graph_search, long_spec, program_repair, record_parsing, rule_induction, scheduling,
    stack_lang, state_machine, step_simulation, table_queries, text_transforms,
    # breadth families (DESIGN.md section 12): reserved until the core releases them
    constrained_writing, data_analysis, diagnosis, estimation_and_units, logic_grid, long_reading,
    negotiation_and_allocation, operate_program, planning, probability,
    spec_from_examples_and_text, word_maths,
    # multi-sitting family (DESIGN.md section 9): reserved too
    staged_build,
    # memory family (P-58): practice, stated and graded only through the core's ledger (core.exam_memory)
    long_memory,
)
_REGISTRY: dict[str, FamilyDef[object]] = {module.FAMILY.name: module.FAMILY for module in _BUILT_IN_MODULES}  # type: ignore[attr-defined]
_BUILT_IN = frozenset(_REGISTRY)


def _droppable_of(module: ModuleType) -> frozenset[str]:
    """A family module's DROPPABLE: the stated rules a dialect may ignore (core.world.dialects); none when absent."""
    rules = getattr(module, "DROPPABLE", frozenset())
    return frozenset(rules) if isinstance(rules, (set, frozenset)) else frozenset()


_DROPPABLE: dict[str, frozenset[str]] = {module.FAMILY.name: _droppable_of(module) for module in _BUILT_IN_MODULES}  # type: ignore[attr-defined]


def droppable_rules(name: str) -> frozenset[str]:
    """The stated rules of family `name` a dialect may ignore (its module's DROPPABLE); empty for a family with none."""
    family_def(name)
    return _DROPPABLE.get(name, frozenset())


def families(kind: str = "all") -> list[str]:
    """Family names, sorted and stable. kind: "all" (default), "practice" (never reserved, stated from a bare seed) or
    "reserved". A ledger_only family is in "all" only: it joins practice through the core's ledger (core.novelty)."""
    if kind not in FAMILY_KINDS:
        raise InvalidKindError(
            f"family kind {kind!r} is not known. Use one of: {', '.join(FAMILY_KINDS)} "
            "(\"practice\" for exams, \"reserved\" for the novelty yardstick)."
        )
    if kind == "all":
        return sorted(_REGISTRY)
    want_reserved = kind == "reserved"
    return sorted(name for name, family in _REGISTRY.items() if family.reserved == want_reserved and not family.ledger_only)


def register_family(module: ModuleType, reserved: bool = True) -> str:
    """Add a family module (one defining FAMILY = FamilyDef(...)). New families enter reserved.

    The module is checked before it is accepted: a FamilyDef named with a fresh
    identifier, whose spec, statement, inputs and reference outputs work at two
    levels. Returns the family name.
    """
    family = _offered_family(module)
    _smoke_test(family, module.__name__)
    _REGISTRY[family.name] = dataclasses.replace(family, reserved=reserved)  # type: ignore[arg-type]
    _DROPPABLE[family.name] = _droppable_of(module)
    return family.name


def unregister_family(name: str) -> None:
    """Remove a family added with register_family. Built-in families cannot be removed."""
    family_def(name)
    if name in _BUILT_IN:
        raise FamilyRegistrationError(f"{name!r} is a built-in family and cannot be unregistered.")
    _REGISTRY.pop(name)
    _DROPPABLE.pop(name, None)


def _offered_family(module: ModuleType) -> FamilyDef[object]:
    family = getattr(module, "FAMILY", None)
    where = f"module {module.__name__!r}"
    if family is None:
        raise FamilyRegistrationError(f"{where} defines no FAMILY. Add FAMILY = FamilyDef(...) at module level.")
    if not isinstance(family, FamilyDef):
        raise FamilyRegistrationError(
            f"{where}: FAMILY is a {type(family).__name__}, not a FamilyDef. Build it with core.world.engine.FamilyDef."
        )
    if not isinstance(family.name, str) or not family.name.isidentifier():
        raise FamilyRegistrationError(f"{where}: family name {family.name!r} must be a Python identifier.")
    if family.name in _REGISTRY:
        raise FamilyRegistrationError(f"{where}: a family named {family.name!r} is already registered. Rename it.")
    return family


def _smoke_test(family: FamilyDef[object], module_name: str) -> None:
    """Build, describe, sample and solve once per probe level; any failure refuses the module."""
    for level in _PROBE_LEVELS:
        try:
            spec = family.build_spec(engine.rng_for(family.name, level, "probe"), level)
            text = family.describe(spec)
            x = family.make_input(spec, engine.rng_for(family.name, level, "probe-input"))
            canonical(x)
            canonical(family.reference(spec, x))
        except (TypeError, ValueError) as exc:
            raise FamilyRegistrationError(
                f"module {module_name!r} level {level}: an input or reference output is not plain JSON ({exc}). "
                "Return only dict, list, str, int, bool or None."
            ) from exc
        except Exception as exc:  # noqa: BLE001 - any failure of foreign code refuses the module
            raise FamilyRegistrationError(
                f"module {module_name!r} level {level}: {type(exc).__name__}: {exc}. Fix the family and register again."
            ) from exc
        if not isinstance(text, str) or not text:
            raise FamilyRegistrationError(f"module {module_name!r}: describe() must return the statement text.")


def family_def(name: str) -> FamilyDef[object]:
    family = _REGISTRY.get(name)
    if family is None:
        raise UnknownFamilyError(
            f"unknown World family {name!r}. Use one of: {', '.join(families())}."
        )
    return family


def generate(family: str, level: int, seed: int) -> WorldTask:
    """The task for (family, level, seed). The same arguments always give the same task."""
    definition = family_def(family)
    level = check_level(level)
    seed = check_seed(seed)
    spec = build_spec(definition, level, seed)
    return WorldTask(
        task_id=task_id_for(family, level, seed),
        family=family,
        level=level,
        seed=seed,
        statement=render_statement(definition, spec, level, seed),
        time_limit_s=definition.time_limit(level),
    )


def _cases(definition: FamilyDef[object], spec: object, task: WorldTask, nonce: int) -> list[tuple[JsonValue, JsonValue]]:
    inputs = hidden_inputs(definition, spec, task.level, task.seed, nonce)
    return [(x, definition.reference(spec, x)) for x in inputs]


def hidden_cases(task: WorldTask, nonce: int) -> list[tuple[JsonValue, JsonValue]]:
    """(input, expected) pairs for one verification. Core-only: never show these to the organism."""
    definition = family_def(task.family)
    spec = build_spec(definition, check_level(task.level), check_seed(task.seed))
    return _cases(definition, spec, task, nonce)


def verify(task: WorldTask, run_cases: RunCases, nonce: int) -> WorldVerdict:
    """Grade a solution on fresh hidden cases derived from (task.seed, nonce)."""
    definition = family_def(task.family)
    level = check_level(task.level)
    seed = check_seed(task.seed)
    if task.task_id != task_id_for(task.family, level, seed):
        raise TaskMismatchError(
            f"task {task.task_id!r} does not match family {task.family!r}, level {level}, seed {seed}. "
            "Regenerate the task with generate() instead of editing its fields."
        )
    spec = build_spec(definition, level, seed)
    return graded(definition, spec, _cases(definition, spec, task, nonce), run_cases)


__all__ = [
    "FAMILY_KINDS", "FamilyRegistrationError", "GenerationError", "InvalidKindError", "InvalidLevelError",
    "InvalidSeedError", "JsonValue", "RunCases", "STAGES", "TaskMismatchError", "UnknownFamilyError", "WorldError", "WorldTask",
    "WorldVerdict", "droppable_rules", "families", "family_def", "generate", "hidden_cases", "register_family", "stage_of", "staged_parts",
    "staged_seed", "stages_for", "stages_of",
    "unregister_family", "verify",
]
