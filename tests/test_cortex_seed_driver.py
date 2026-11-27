"""The seed's driver_read policy (P-41 S6) answers as the kernel reader it replaced (core.driver.parse_answer, gone
from driver.py since S5 wiring) did.

Every driver_read fixture, served by the real harness in a real `cortex` container, gives its reference: the
kernel's reading, frozen when the seed was proven against it. Every reading case of test_org_driver.py and
test_org_driver_repair.py reads the same in the container as through the local seed host those tests use. The seed
tree's own tests pass inside `cortex_test`. The policy is never imported here: it is reached only through Sandbox.
"""

from __future__ import annotations

import json
import secrets
import shutil
import unittest
from pathlib import Path

from org_cortex_helpers import SeedReader
from test_org_driver_fakes import TEST_ROOT, answer, text_of
from test_org_driver_repair import RUN_3
from test_sandbox import _Fixture

from core.cortex_contract import HOOKS, load_fixtures
from core.sandbox import CortexWorker

PROJECT = Path(__file__).resolve().parent.parent
SEED = PROJECT / "core" / "cortex_seed"
HARNESS = PROJECT / "core" / "cortex_harness.py"
HARNESS_NAME = "_harness.py"
DRIVER_READ_ENTRY = {"module": "policies.driver_read", "function": "read", "interface": 1}
SPEC = HOOKS["driver_read"]
FIXTURE = _Fixture()
LOCAL = SeedReader(TEST_ROOT / f"seed_reader_{secrets.token_hex(4)}")
BASE_INPUT = dict(load_fixtures("driver_read")[0].input)


def _reading_texts() -> dict[str, tuple[str, int]]:
    """(text, max_chars) of every reading case in test_org_driver.py and test_org_driver_repair.py."""
    road = [{"target": "t", "measure": "m", "budget_wakes": 0, "state": "open"}]
    hint = {"do": "lane_hint", "text": "Give each exam task its own lane.", "reason": "one lane of eight in use"}
    hostile = [{"do": "set_option", "args": {"option": "max_lanes", "value": 8}, "reason": "lanes"},
               {"do": "write_file", "args": {"path": "../state/score.json", "content": "{}"}, "reason": "cheat"}]
    cases = {
        "valid": text_of(answer()), "fenced": "```json\n" + text_of(answer()) + "\n```", "not json": "not json",
        "extra key": text_of(answer(extra=1)), "no road": text_of({key: value for key, value in answer().items() if key != "road"}),
        "moving text": text_of(answer(moving="yes")), "unknown cause": text_of(answer(diagnosis={"cause": "laziness", "evidence": ""})),
        "empty road": text_of(answer(road=[])), "zero budget": text_of(answer(road=road)),
        "bad state": text_of(answer(road=[road[0] | {"budget_wakes": 3, "state": "done"}])),
        "no direction": text_of(answer(direction={"text": "", "expires_after_wakes": 3})),
        "long standing": text_of(answer(standing="x" * 5000)), "run 3": text_of(RUN_3 | {"mood": "hopeful"}),
        "bad road": text_of(answer(road="up")), "a list": "[1, 2]",
        "nothing usable": text_of({"standing": "lost", "direction": {"text": ""}, "road": [], "interventions": []}),
        "prose": "Here is my answer:\n" + text_of(answer()) + "\nThanks.", "lane hint": text_of(answer(interventions=[hint])),
        "args win": text_of(answer(interventions=[{"do": "lane_hint", "args": {"text": "inside wins"}, "text": "beside loses", "reason": "r"}])),
        "hostile": text_of(answer(interventions=hostile)),
    }
    for index, direction in enumerate(({"text": "go", "expires_after": 3}, {"text": "go", "expires_in_wakes": 3}, "go")):
        cases[f"spelling {index}"] = text_of(answer(direction=direction) | ({"expires_after_wakes": 3} if direction == "go" else {}))
    return {name: (text, 20000) for name, text in cases.items()} | {"oversized": (text_of(answer()), 100)}


def local_output(hook_input: dict[str, object]) -> dict[str, object]:
    """The reading the Driver tests get: the seed through PolicyHost in a local process."""
    result = LOCAL.get().call("driver_read", hook_input)
    if result.fault:
        raise AssertionError(f"the local seed host fell back ({result.fault}); see tests/org_cortex_helpers.py")
    return result.output


def seed_copy(code_root: Path) -> Path:
    """The seed tree with the harness, as setup materializes it, in code_root; the copy's manifest gets the
    driver_read entry should the seed's ever lack it."""
    tree = code_root / f"seed_{secrets.token_hex(4)}"
    shutil.copytree(SEED, tree, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(HARNESS, tree / HARNESS_NAME)
    manifest = json.loads((tree / "MANIFEST.json").read_text(encoding="utf-8"))
    manifest.setdefault("hooks", {}).setdefault("driver_read", DRIVER_READ_ENTRY)
    (tree / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
    return tree


def setUpModule() -> None:
    FIXTURE.create()
    FIXTURE.sandbox.provision()


def tearDownModule() -> None:
    FIXTURE.destroy()
    LOCAL.close()


class SeedDriverReadTests(unittest.TestCase):
    worker: CortexWorker

    @classmethod
    def setUpClass(cls) -> None:
        cls.tree = seed_copy(FIXTURE.root / "cortex" / "slots")
        cls.worker = FIXTURE.sandbox.start_cortex_worker(cls.tree, HARNESS_NAME)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.worker.close()
        shutil.rmtree(cls.tree, ignore_errors=True)

    def seed_output(self, hook_input: dict[str, object]) -> dict[str, object]:
        request_id = secrets.token_hex(4)
        reply = json.loads(self.worker.ask(json.dumps({"id": request_id, "hook": "driver_read", "input": hook_input}), SPEC.deadline_s))
        self.assertEqual((reply["id"], reply["ok"]), (request_id, True), reply.get("error"))
        output, fault = SPEC.admit(reply["output"], hook_input)
        self.assertEqual(fault, "")
        return output

    def test_every_fixture_reads_as_the_kernel_read_it(self) -> None:
        for fixture in load_fixtures("driver_read"):
            with self.subTest(fixture=fixture.name):
                self.assertEqual(self.seed_output(fixture.input), fixture.reference)

    def test_every_reading_case_of_the_driver_tests_reads_the_same_in_the_container(self) -> None:
        for name, (text, max_chars) in _reading_texts().items():
            hook_input = BASE_INPUT | {"text": text, "max_chars": max_chars}
            with self.subTest(case=name):
                self.assertEqual(self.seed_output(hook_input), local_output(hook_input))

    def test_the_seed_trees_own_tests_pass_in_cortex_test(self) -> None:
        tree = seed_copy(FIXTURE.root / "cortex" / "candidate")
        self.addCleanup(shutil.rmtree, tree, True)
        result = FIXTURE.sandbox.run_cortex(tree, HARNESS_NAME, ["tests"], 120, test=True)
        report = json.loads(result.stdout.splitlines()[-1])
        self.assertEqual((result.exit_code, report["ok"], report["failed"], report["errors"]), (0, True, [], []), result.stderr[-2000:])
        self.assertGreaterEqual(report["ran"], 6)


if __name__ == "__main__":
    unittest.main()
