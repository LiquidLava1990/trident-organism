"""The seed's policies moved by P-41 S7 to S11 answer through the real harness in a real `cortex` container as the
kernel read each fixture (its reference, frozen from the kernel before the move), and call_budget, asked on every
model call, answers fast enough with 16 lanes asking at once. The policies are never imported here: they are reached
only through Sandbox, as for driver_read.
"""

from __future__ import annotations

import json
import secrets
import shutil
import statistics
import threading
import time
import unittest
from pathlib import Path

from org_cortex_helpers import HARNESS, SEED
from test_sandbox import _Fixture

from core.cortex_contract import HOOKS, expectation_problems, load_fixtures
from core.cortex_host import HARNESS_NAME, PolicyHost

DETERMINISTIC = ("self_tune", "call_budget", "session_watch", "wake_note")
LANES = 16
ASKS_PER_LANE = 40
P95_LIMIT_S = 0.05
FIXTURE = _Fixture()


def seed_copy(code_root: Path) -> Path:
    """The seed tree with the harness, as setup materializes it, in the container's code_root."""
    tree = code_root / f"seed_{secrets.token_hex(4)}"
    shutil.copytree(SEED, tree, ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copyfile(HARNESS, tree / HARNESS_NAME)
    return tree


def setUpModule() -> None:
    FIXTURE.create()
    FIXTURE.sandbox.provision()


def tearDownModule() -> None:
    FIXTURE.destroy()


class SeedPolicyTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tree = seed_copy(FIXTURE.root / "cortex" / "slots")
        cls.worker = FIXTURE.sandbox.start_cortex_worker(cls.tree, HARNESS_NAME)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.worker.close()
        shutil.rmtree(cls.tree, ignore_errors=True)

    def answer(self, hook: str, hook_input: dict[str, object]) -> dict[str, object]:
        request_id = secrets.token_hex(4)
        reply = json.loads(self.worker.ask(json.dumps({"id": request_id, "hook": hook, "input": hook_input}), HOOKS[hook].deadline_s))
        self.assertEqual((reply["id"], reply["ok"]), (request_id, True), reply.get("error"))
        output, fault = HOOKS[hook].admit(reply["output"], hook_input)
        self.assertEqual(fault, "")
        return output

    def test_every_fixture_of_a_deterministic_hook_reads_as_the_kernel_read_it(self) -> None:
        for hook in DETERMINISTIC:
            for fixture in load_fixtures(hook):
                with self.subTest(hook=hook, fixture=fixture.name):
                    self.assertEqual(self.answer(hook, fixture.input), fixture.reference)

    def test_loop_choice_and_the_driver_text_meet_their_fixtures(self) -> None:
        for hook in ("loop_choice", "text"):
            for fixture in load_fixtures(hook):
                with self.subTest(hook=hook, fixture=fixture.name):
                    self.assertEqual(expectation_problems(self.answer(hook, fixture.input), fixture.expect), [])


class CallBudgetSpeedTests(unittest.TestCase):
    def test_sixteen_lanes_asking_at_once_get_answers_in_under_50_ms_at_the_95th_percentile(self) -> None:
        tree = seed_copy(FIXTURE.root / "cortex" / "slots")
        self.addCleanup(shutil.rmtree, tree, True)
        host = PolicyHost(tree, FIXTURE.sandbox.start_cortex_worker)
        self.addCleanup(host.close)
        given = load_fixtures("call_budget")[0].input
        host.call("call_budget", given)  # the worker starts once per wake: not a call's cost
        seconds: list[float] = []
        lock = threading.Lock()

        def lane() -> None:
            for _ in range(ASKS_PER_LANE):
                started = time.perf_counter()
                result = host.call("call_budget", given)
                took = time.perf_counter() - started
                with lock:
                    seconds.append(took if not result.fault else float("inf"))

        threads = [threading.Thread(target=lane) for _ in range(LANES)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        p95 = statistics.quantiles(seconds, n=20)[-1]
        print(f"\ncall_budget ask, {LANES} lanes x {ASKS_PER_LANE}: median {statistics.median(seconds) * 1000:.1f} ms, "
              f"p95 {p95 * 1000:.1f} ms, max {max(seconds) * 1000:.1f} ms")
        self.assertLess(p95, P95_LIMIT_S)


if __name__ == "__main__":
    unittest.main()
