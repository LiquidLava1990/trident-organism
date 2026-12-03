"""P-57 step 18: 200 wakes of the exam and loop books under world.novelty_supply "dialects", with a fixed-skill stub
solver run in process: novelty sittings keep paying while supply remains, so the loops between them are not struck,
and "dialects" is the default."""

from __future__ import annotations

import json
import random
import unittest
from collections.abc import Callable, Sequence
from pathlib import Path

from org_cortex_helpers import seed_host
from org_dynamics_helpers import Project, outcome
from org_helpers import FakeResult, FakeSandbox

from core import novelty, world
from core.outcome import DRIVE_NAMES
from core.exams import ExamBook, ExamTask
from core.loops import LoopBook, world_gain
from core.outcome import FamilyGain
from core.settings import NOVELTY_DIALECTS, REWARD_WORLD, load_settings
from core.vitals import read_state
from core.world import dialects
from core.world.engine import build_spec

WAKES = 200
EXAM_EVERY = 4
SKILL = 4  # the stub solves practice tasks up to this level, every never-met family and every dialect
LOOPS = ("study", "improve", "explore")
PROJECT = Path(__file__).resolve().parent.parent


def stub_answer(task: dict[str, object]) -> Callable[[object], object]:
    """A fixed skill: the reference where it can, nothing above SKILL in practice."""
    definition = world.family_def(str(task["family"]))
    spec = build_spec(definition, int(task["level"]), int(task["seed"]))  # type: ignore[call-overload]
    dialect = task.get("dialect")
    if isinstance(dialect, list):
        spec = dialects.office_spec(definition.name, int(task["level"]), int(task["seed"]), frozenset(dialect),  # type: ignore[call-overload]
                                    int(task.get("revision") or dialects.P57))  # type: ignore[call-overload]
    elif int(task["level"]) > SKILL and task.get("practice"):  # type: ignore[call-overload]
        return lambda x: None
    return lambda x: definition.reference(spec, x)  # type: ignore[arg-type]


class InProcessSandbox(FakeSandbox):
    """Runs the exam harness's work in this process: solution.py holds the task, the stub answers it."""

    def run_python(self, script: Path, args: Sequence[str], timeout_s: float, stdin_text: str = "", **options: object) -> FakeResult:  # type: ignore[override]
        if not Path(script).name.startswith("exam_harness_"):
            return FakeResult(0, "", "", False, 0.01)
        request = json.loads(stdin_text)
        solve = stub_answer(json.loads(Path(request["solution"]).read_text(encoding="utf-8")))
        results = [solve(x) for x in request["inputs"]]
        return FakeResult(0, request["marker"] + json.dumps(results), "", False, 0.01)


class NoveltySimulation(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project(self, world={"enabled": True, "reserved_every": 4, "novelty_supply": NOVELTY_DIALECTS},
                               steer={"reward": REWARD_WORLD})
        paths = self.project.paths
        for folder in ("tmp", "world"):
            (paths.body / folder).mkdir(parents=True, exist_ok=True)
        self.exams = ExamBook(paths, self.project.current, InProcessSandbox(paths.root, paths.body), rng=random.Random(5))
        self.loops = LoopBook(paths, self.project.current, random.Random(5))
        self.loops.choose(dict.fromkeys(DRIVE_NAMES, 0.5), False, host=seed_host())  # the built-in loops are set up
        self.sittings: list[tuple[int, float]] = []  # (supply left before, gain) per novelty sitting

    def sit(self, wake: int) -> tuple[FamilyGain, ...]:
        """One exam wake: open, answer with the stub, grade; the gains it pays."""
        supply = novelty.supply_left(read_state(self.project.paths.state / "world.json"), admissible=True)
        self.exams.open_exam(wake)
        pending = self.exams.pending()
        assert pending is not None
        for raw in pending["tasks"]:  # type: ignore[union-attr]
            task = ExamTask.from_dict(raw)  # type: ignore[arg-type]
            folder = self.project.paths.body / str(pending["folder"]) / task.task_id
            (folder / "solution.py").write_text(json.dumps(task.as_dict() | {"practice": pending["kind"] == "practice"}), encoding="utf-8")
        self.exams.grade_pending()
        gains = self.exams.take_gains()
        if pending["kind"] == "reserved":
            self.sittings.append((supply, world_gain(gains)))
        return gains

    def test_two_hundred_wakes_of_novelty_keep_paying_and_keep_the_loops_live(self) -> None:
        for wake in range(1, WAKES + 1):
            if wake % EXAM_EVERY == 0:
                self.loops.record(outcome(wake, "exam", "NEUTRAL", reward=REWARD_WORLD, world=self.sit(wake)))
                continue
            loop = LOOPS[wake % len(LOOPS)]
            self.loops.record(outcome(wake, loop, "NEUTRAL", reward=REWARD_WORLD))
        self.assertGreaterEqual(len(self.sittings), 10)
        dead = [(supply, paid) for supply, paid in self.sittings if supply > 0 and paid <= 0]
        self.assertEqual(dead, [], "no novelty sitting pays nothing while supply remains")
        states = {row["name"]: row["state"] for row in self.loops.status()}
        self.assertEqual({name: states[name] for name in LOOPS}, dict.fromkeys(LOOPS, "live"),
                         "the loops between novelty sittings are paid there, not struck")


class DefaultTests(unittest.TestCase):
    def test_dialects_are_the_default_novelty_supply(self) -> None:
        settings = load_settings(PROJECT / "core" / "config.json")
        self.assertEqual(settings.world.novelty_supply, NOVELTY_DIALECTS)


if __name__ == "__main__":
    unittest.main()
