"""The policy host of P-41 (S5): the kernel's one way to ask the cortex, never trusting the answer.

Fake workers (no container) cover every way a cortex answer can fail: a crash, a hang, a timeout, an invalid or
refused answer, a broken protocol, a worker that will not start, no live slot. Each falls back to the hook's safe
default with the right fault, and a broken worker is restarted at most a few times in a wake. One test runs a real
round trip through the S3 harness in a real `cortex` container.
"""

from __future__ import annotations

import json
import secrets
import shutil
import unittest
from collections.abc import Callable
from pathlib import Path

from org_test_root import TEST_ROOT, ensure_test_root
from test_sandbox import _Fixture

from core.cortex_contract import HOOKS, load_fixtures
from core.cortex_host import (
    BAD_INPUT, CLOSED, CORTEX, CRASHED, HOOK_ERROR, INVALID_OUTPUT, KERNEL, NO_LIVE_SLOT, OFF, PROTOCOL, SEED, START_FAILED,
    TIMED_OUT, PolicyHost,
)
from core.errors import SandboxError
from core.sandbox import MAX_LINE_BYTES, CortexWorkerError

PROJECT = Path(__file__).resolve().parent.parent
HARNESS = PROJECT / "core" / "cortex_harness.py"
LOCAL_TMP = TEST_ROOT  # the AI Test Temporary folder (org_test_root, owner rule R47)
FIXTURE = _Fixture()
BUDGET_INPUT = next(fixture.input for fixture in load_fixtures("call_budget") if fixture.input["slow_rate"] is not None)
Behaviour = Callable[[dict[str, object]], str]


def answering(output: object) -> Behaviour:
    return lambda request: json.dumps({"id": request["id"], "ok": True, "output": output})


def raising(message: str) -> Behaviour:
    def behave(request: dict[str, object]) -> str:
        raise CortexWorkerError(message)
    return behave


HANG = raising("the cortex worker x did not answer within 1 s, so it was ended with everything it started.")
CRASH = raising("the cortex worker x ended before it answered (exit code 3), so it was ended with everything it started.")


class FakeWorker:
    """Answers each line with behaviour(request); counts asks and closes."""

    def __init__(self, behaviour: Behaviour) -> None:
        self.behaviour = behaviour
        self.asked: list[tuple[str, float]] = []
        self.closed = 0

    def ask(self, line: str, timeout_s: float) -> str:
        self.asked.append((line, timeout_s))
        return self.behaviour(json.loads(line))

    def close(self) -> None:
        self.closed += 1


class FakeStarter:
    """Starts a FakeWorker per behaviour in turn (the last one repeats); a behaviour of None fails the start."""

    def __init__(self, *behaviours: Behaviour | None) -> None:
        self.behaviours = list(behaviours)
        self.started: list[tuple[Path, str]] = []
        self.workers: list[FakeWorker] = []

    def __call__(self, tree: Path, script_rel: str) -> FakeWorker:
        self.started.append((tree, script_rel))
        behaviour = self.behaviours[min(len(self.started), len(self.behaviours)) - 1]
        if behaviour is None:
            raise SandboxError("the membrane is not ready: setup was not done. Run setup.")
        worker = FakeWorker(behaviour)
        self.workers.append(worker)
        return worker


class _HostCase(unittest.TestCase):
    def slot(self) -> Path:
        ensure_test_root()
        slot = LOCAL_TMP / f"slot_{secrets.token_hex(4)}"
        slot.mkdir()
        (slot / "_harness.py").write_text("", encoding="utf-8")
        self.addCleanup(shutil.rmtree, slot, True)
        return slot

    def host(self, starter: FakeStarter, **options: object) -> PolicyHost:
        host = PolicyHost(options.pop("live_slot", self.slot()), starter, **options)
        self.addCleanup(host.close)
        return host

    def assert_fallback(self, result: object, kind: str) -> None:
        self.assertEqual(result.output, HOOKS["call_budget"].fallback(BUDGET_INPUT))
        self.assertEqual(result.source, KERNEL)
        self.assertTrue(result.fault.startswith(kind), result.fault)


class CallTests(_HostCase):
    def test_a_good_answer_is_clamped_and_comes_from_the_cortex(self) -> None:
        starter = FakeStarter(answering({"budget_s": 10 ** 9}))
        result = self.host(starter).call("call_budget", BUDGET_INPUT)
        self.assertEqual((result.output, result.source, result.fault), (HOOKS["call_budget"].clamp({"budget_s": 10 ** 9}, BUDGET_INPUT), CORTEX, ""))
        line, timeout_s = starter.workers[0].asked[0]
        self.assertEqual(json.loads(line)["hook"], "call_budget")
        self.assertEqual(timeout_s, HOOKS["call_budget"].deadline_s, "each ask gets its hook's deadline")

    def test_one_worker_serves_the_whole_wake_and_close_ends_it_once_or_twice(self) -> None:
        starter = FakeStarter(answering({"budget_s": 1000.0}))
        host = self.host(starter)
        for _ in range(3):
            self.assertEqual(host.call("call_budget", BUDGET_INPUT).source, CORTEX)
        self.assertEqual(len(starter.started), 1)
        host.close()
        host.close()
        self.assertEqual(starter.workers[0].closed, 1)
        self.assert_fallback(host.call("call_budget", BUDGET_INPUT), CLOSED)
        self.assertEqual(len(starter.started), 1, "a closed host starts nothing")

    def test_the_worker_starts_lazily_from_the_live_slot_given_as_a_callable(self) -> None:
        slot, starter = self.slot(), FakeStarter(answering({"budget_s": 1000.0}))
        host = self.host(starter, live_slot=lambda: slot)
        self.assertEqual(starter.started, [])
        host.call("call_budget", BUDGET_INPUT)
        self.assertEqual(starter.started, [(slot, "_harness.py")])

    def test_an_invalid_answer_falls_back_with_the_reason_and_keeps_the_worker(self) -> None:
        starter = FakeStarter(answering({"budget_s": "soon"}))
        host = self.host(starter)
        self.assert_fallback(host.call("call_budget", BUDGET_INPUT), INVALID_OUTPUT)
        self.assertIn("budget_s", host.call("call_budget", BUDGET_INPUT).fault)
        self.assertEqual(len(starter.started), 1)

    def test_a_hook_that_raised_in_the_tree_falls_back_and_keeps_the_worker(self) -> None:
        def refused(request: dict[str, object]) -> str:
            return json.dumps({"id": request["id"], "ok": False, "error": "the hook failed: ValueError"})
        starter = FakeStarter(refused)
        host = self.host(starter)
        result = host.call("call_budget", BUDGET_INPUT)
        self.assert_fallback(result, HOOK_ERROR)
        self.assertIn("ValueError", result.fault)
        host.call("call_budget", BUDGET_INPUT)
        self.assertEqual(len(starter.started), 1)

    def test_a_bad_input_never_reaches_the_cortex(self) -> None:
        starter = FakeStarter(answering({"budget_s": 1.0}))
        host = self.host(starter)
        result = host.call("call_budget", {"calls": []})
        self.assertEqual((result.source, result.fault.startswith(BAD_INPUT)), (KERNEL, True))
        huge = BUDGET_INPUT | {"calls": [{"seconds": 1.0, "tokens": 1.0}] * (MAX_LINE_BYTES // 20)}
        self.assertIn("byte", host.call("call_budget", huge).fault)
        self.assertEqual(starter.started, [], "nothing was asked")


class WorkerFaultTests(_HostCase):
    def test_a_crash_and_a_hang_fall_back_with_their_kind(self) -> None:
        for behaviour, kind in ((CRASH, CRASHED), (HANG, TIMED_OUT)):
            with self.subTest(kind=kind):
                self.assert_fallback(self.host(FakeStarter(behaviour)).call("call_budget", BUDGET_INPUT), kind)

    def test_a_broken_protocol_falls_back_and_the_worker_is_ended(self) -> None:
        for raw, why in (("not json", "not JSON"), (json.dumps({"id": 999, "ok": True, "output": {}}), "id")):
            with self.subTest(why=why):
                starter = FakeStarter(lambda request, raw=raw: raw)
                result = self.host(starter).call("call_budget", BUDGET_INPUT)
                self.assert_fallback(result, PROTOCOL)
                self.assertIn(why, result.fault)
                self.assertEqual(starter.workers[0].closed, 1)

    def test_a_broken_worker_is_restarted_once_then_the_wake_stays_on_safe_defaults(self) -> None:
        starter = FakeStarter(CRASH)
        host = self.host(starter)
        kinds = [host.call("call_budget", BUDGET_INPUT).fault.split(":")[0] for _ in range(5)]
        self.assertEqual(kinds, [CRASHED, CRASHED, OFF, OFF, OFF])
        self.assertEqual(len(starter.started), 2, "one start and one restart, never more in a wake")

    def test_a_restarted_worker_that_answers_is_used(self) -> None:
        starter = FakeStarter(HANG, answering({"budget_s": 1000.0}))
        host = self.host(starter)
        self.assert_fallback(host.call("call_budget", BUDGET_INPUT), TIMED_OUT)
        self.assertEqual(host.call("call_budget", BUDGET_INPUT).source, CORTEX)

    def test_a_worker_that_will_not_start_falls_back(self) -> None:
        starter = FakeStarter(None)
        host = self.host(starter)
        result = host.call("call_budget", BUDGET_INPUT)
        self.assert_fallback(result, START_FAILED)
        self.assertIn("setup was not done", result.fault)
        self.assertEqual(host.call("call_budget", BUDGET_INPUT).fault.split(":")[0], OFF)
        self.assertEqual(len(starter.started), 2)

    def test_no_live_slot_falls_back_without_starting_anything(self) -> None:
        for live_slot in (lambda: None, LOCAL_TMP / "no_such_slot", self.raising_locator()):
            with self.subTest(live_slot=live_slot):
                starter = FakeStarter(answering({"budget_s": 1.0}))
                self.assert_fallback(self.host(starter, live_slot=live_slot).call("call_budget", BUDGET_INPUT), NO_LIVE_SLOT)
                self.assertEqual(starter.started, [])

    def test_a_slot_without_the_harness_is_no_live_slot(self) -> None:
        slot = self.slot()
        (slot / "_harness.py").unlink()
        self.assert_fallback(self.host(FakeStarter(answering({})), live_slot=slot).call("call_budget", BUDGET_INPUT), NO_LIVE_SLOT)

    @staticmethod
    def raising_locator() -> Callable[[], Path]:
        def locate() -> Path:
            raise ValueError("live.json is damaged")
        return locate

    def test_the_seed_slot_answers_when_the_live_slot_is_spent(self) -> None:
        live, seed = self.slot(), self.slot()
        starter = FakeStarter(CRASH, CRASH, answering({"budget_s": 1000.0}))
        host = self.host(starter, live_slot=live, seed_slot=seed)
        self.assertEqual([host.call("call_budget", BUDGET_INPUT).source for _ in range(3)], [KERNEL, KERNEL, SEED])
        self.assertEqual([tree for tree, _ in starter.started], [live, live, seed])


class FaultRecordTests(_HostCase):
    def test_every_fault_is_kept_for_the_wake_and_logged_once(self) -> None:
        host = self.host(FakeStarter(CRASH))
        with self.assertLogs("organism.cortex_host", "WARNING") as logged:
            for _ in range(4):
                host.call("call_budget", BUDGET_INPUT)
        self.assertEqual([fault.kind for fault in host.faults()], [CRASHED, CRASHED, OFF, OFF])
        self.assertTrue(all(fault.hook == "call_budget" and fault.reason for fault in host.faults()))
        self.assertEqual(len(logged.output), 3, "two crashes and the switch to safe defaults; each later call is not logged again")
        self.assertIn("call_budget", logged.output[0])

    def test_faults_cannot_be_changed_from_outside(self) -> None:
        host = self.host(FakeStarter(CRASH))
        host.call("call_budget", BUDGET_INPUT)
        self.assertIsInstance(host.faults(), tuple)
        self.assertEqual(len(host.faults()), 1)


# ---------------------------------------------------------------- one real round trip


POLICY = "def budget(payload):\n    return {'budget_s': 10 ** 9}\n"


def setUpModule() -> None:
    FIXTURE.create()
    FIXTURE.sandbox.provision()


def tearDownModule() -> None:
    FIXTURE.destroy()


class ContainerTests(unittest.TestCase):
    def test_a_real_worker_answers_through_the_harness_and_the_kernel_clamps_it(self) -> None:
        tree = FIXTURE.root / "cortex" / "slots" / f"t_{secrets.token_hex(4)}"
        (tree / "policies").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, tree, True)
        (tree / "policies" / "budget.py").write_text(POLICY, encoding="utf-8")
        manifest = {"hooks": {"call_budget": {"module": "policies.budget", "function": "budget", "interface": 1}}}
        (tree / "MANIFEST.json").write_text(json.dumps(manifest), encoding="utf-8")
        shutil.copyfile(HARNESS, tree / "_harness.py")
        host = PolicyHost(tree, FIXTURE.sandbox.start_cortex_worker)
        try:
            first = host.call("call_budget", BUDGET_INPUT)
            second = host.call("text", {"name": "driver.md", "cap_chars": 10})
            third = host.call("wake_note", load_fixtures("wake_note")[0].input)
        finally:
            host.close()
        self.assertEqual((first.source, first.fault), (CORTEX, ""))
        self.assertEqual(first.output, HOOKS["call_budget"].clamp({"budget_s": 10 ** 9}, BUDGET_INPUT))
        self.assertEqual((second.source, second.output, second.fault), (CORTEX, {"text": ""}, ""))  # the harness serves text/
        self.assertEqual(third.source, KERNEL)
        self.assertIn("not a hook of this tree", third.fault)


if __name__ == "__main__":
    unittest.main()
