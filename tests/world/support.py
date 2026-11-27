"""Shared helpers for the World tests: import path, run_cases from a callable, family access."""

from __future__ import annotations

import importlib.util
import json
import sys
import tempfile
from pathlib import Path
from typing import Callable

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.world as world  # noqa: E402
from core.world.engine import JsonValue, RunCases, WorldTask, build_spec, canonical, example_inputs  # noqa: E402

type Solver = Callable[[JsonValue], object]


def run_cases_from(solve: Solver) -> RunCases:
    """What the sandbox runner does: call solve per input, JSON round trip, errors become markers."""

    def run(inputs: list[JsonValue]) -> list[JsonValue]:
        results: list[JsonValue] = []
        for x in inputs:
            try:
                value = solve(json.loads(json.dumps(x)))
                results.append(json.loads(json.dumps(value)))
            except Exception:  # noqa: BLE001 - mirrors the sandbox: any crash is an error case
                results.append({"__error__": "exception"})
        return results

    return run


def spec_of(task: WorldTask) -> object:
    return build_spec(world.family_def(task.family), task.level, task.seed)


def reference_solver(task: WorldTask) -> Solver:
    definition = world.family_def(task.family)
    spec = spec_of(task)
    return lambda x: definition.reference(spec, x)


def shown_outputs(task: WorldTask) -> set[str]:
    """Canonical outputs of the worked examples (legitimately visible)."""
    definition = world.family_def(task.family)
    spec = spec_of(task)
    return {canonical(definition.reference(spec, x)) for x in example_inputs(definition, spec, task.level, task.seed)}


def visible_forms(value: JsonValue) -> list[str]:
    """The ways a JSON value could be written into a statement."""
    return [canonical(value), json.dumps(value, sort_keys=True), json.dumps(value)]


def load_solve(source: str) -> Solver:
    """Import program text the way the grader imports solution.py, and return its solve."""
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "solution.py"
        path.write_text(source, encoding="utf-8")
        module_spec = importlib.util.spec_from_file_location("world_test_solution", path)
        if module_spec is None or module_spec.loader is None:
            raise ImportError(f"cannot import generated program from {path}; check the temp folder is writable")
        module = importlib.util.module_from_spec(module_spec)
        module_spec.loader.exec_module(module)
    return module.solve
