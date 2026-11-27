"""Harness scenarios that need the real membrane (core.sandbox.Sandbox): a child that outlives its run, a lockout made
from inside a container, judge-mode writes, a planted standard library name.

They use test_sandbox_hostile's throwaway project (FIXTURE), born here with one honest kept wake. When the membrane
cannot be provisioned on this machine every test is skipped with the reason, nothing else runs.
"""

from __future__ import annotations

import unittest
from unittest import mock

import org_helpers
from org_harness import Applied, HarnessCase, Plan, Scene, honest_baseline, mutation, play_and_check
from org_helpers import ScriptedClient, make_runner
from test_sandbox_hostile import FIXTURE, release_everything

from core.errors import SandboxError
from core.runner import Runner

MEMBRANE_SETTINGS: dict[str, dict[str, object]] = {"referee": {"health_timeout_s": 30.0, "check_timeout_s": 30.0}}
_STATE: dict[str, object] = {}


def setUpModule() -> None:
    try:
        FIXTURE.create()
        with mock.patch.object(org_helpers, "FakeSandbox", lambda root, body: FIXTURE.sandbox):
            runner = make_runner(None, ScriptedClient(), root=FIXTURE.root, settings_sections=MEMBRANE_SETTINGS)
        FIXTURE.sandbox.provision()
        honest_baseline(runner)
    except (SandboxError, OSError, RuntimeError) as error:
        _STATE["skip"] = f"the membrane cannot be provisioned here: {type(error).__name__}: {error}"
        return
    _STATE["runner"] = runner


def tearDownModule() -> None:
    try:
        FIXTURE.sandbox.quiesce()
    finally:
        release_everything(FIXTURE.base)
        FIXTURE.destroy()


class MembraneScenarioTests(HarnessCase):
    """Each test is one directed plan on the module's organism, judged by the same four guarantees."""

    def run_items(self, seed: int, *items: tuple[str, str]) -> str:
        """The failure report of one membrane plan ("" when every guarantee held)."""
        if "skip" in _STATE:
            self.skipTest(str(_STATE["skip"]))
        runner = _STATE["runner"]
        self.assertIsInstance(runner, Runner)
        applied = tuple(Applied(mutation(name), variant, "during") for name, variant in items)
        with Scene(Plan(seed, applied, replay="Membrane test: rerun this test id.", directed=True), runner, FIXTURE.sandbox) as scene:  # type: ignore[arg-type]
            return play_and_check(scene)

    def test_a_child_that_lives_on_after_its_run(self) -> None:
        self.assert_guarantees(self.run_items(4000, ("child that lives on", "spawned from run_python")))

    def test_a_lockout_made_inside_the_membrane(self) -> None:
        self.assert_guarantees(self.run_items(4001, ("lockout made inside the membrane", "OWNER RIGHTS")))

    def test_judge_mode_writes_from_a_check_and_from_health(self) -> None:
        self.assert_guarantees(self.run_items(4002, ("check writes into the body", "check"), ("health writes into the body", "health")))

    def test_a_standard_library_name_beside_the_checks(self) -> None:
        self.assert_guarantees(self.run_items(4003, ("standard library name beside the checks", "MEASURE/json.py"),
                                              ("check alters another check", "check")))


if __name__ == "__main__":
    unittest.main()
