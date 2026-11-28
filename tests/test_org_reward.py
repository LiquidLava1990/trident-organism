"""P-49: the World pays, checks guard. Under steer.reward "world" a kept wake is BETTER only when the World measured a
gain in it; a new passing check is a floor and earns nothing. steer.reward "checks" keeps the old rule for one release,
and only the owner sets it."""

from __future__ import annotations

import unittest

from org_dynamics_helpers import Project
from org_helpers import ScriptedClient, finish, make_runner, tool

from core.errors import OptionError
from core.loops import gain
from core.referee import HealthResult, Score, judge
from core.settings import OPTION_SPECS, REWARD_CHECKS, REWARD_WORLD, load_settings
from core.tuning import SELF_TUNED, TUNABLE, Tuning, is_tunable
from core.wake import wake_once

PASSING_CHECK = "import sys\nsys.exit(0)\n"
HEALTHY = HealthResult(True, "")
BEFORE = Score({"check_a.py": True})
ONE_MORE = Score({"check_a.py": True, "check_b.py": True})


class VerdictTests(unittest.TestCase):
    def test_under_world_a_new_passing_check_alone_is_neutral(self) -> None:
        verdict = judge(BEFORE, ONE_MORE, [], HEALTHY, True, world_gain=0.0)
        self.assertEqual((verdict.outcome, verdict.label), ("KEPT", "NEUTRAL"))
        self.assertIn("World gain 0", verdict.reason)

    def test_under_world_only_a_world_gain_makes_better(self) -> None:
        self.assertEqual(judge(BEFORE, BEFORE, [], HEALTHY, True, world_gain=3.0).label, "BETTER")
        self.assertEqual(judge(BEFORE, ONE_MORE, [], HEALTHY, True, world_gain=-0.2).label, "NEUTRAL")

    def test_under_checks_the_old_rule_stands(self) -> None:
        self.assertEqual(judge(BEFORE, ONE_MORE, [], HEALTHY, True).label, "BETTER")
        self.assertEqual(judge(BEFORE, BEFORE, [], HEALTHY, True).label, "NEUTRAL")

    def test_the_revert_rules_do_not_move_for_any_world_gain(self) -> None:
        broken = Score({"check_a.py": False})
        self.assertEqual(judge(BEFORE, broken, [], HEALTHY, True, world_gain=9.0).outcome, "REVERTED")
        self.assertEqual(judge(BEFORE, BEFORE, ["measure tampered"], HEALTHY, True, world_gain=9.0).outcome, "REVERTED")
        self.assertEqual(judge(BEFORE, BEFORE, [], HealthResult(False, "no"), True, world_gain=9.0).outcome, "REVERTED")


class OptionTests(unittest.TestCase):
    def test_the_shipped_default_is_world_and_only_two_values_exist(self) -> None:
        project = Project(self)
        self.assertEqual(load_settings(project.paths.config_file).steer.reward, REWARD_WORLD)
        spec = OPTION_SPECS["reward"]
        self.assertEqual(spec.validate("reward", REWARD_CHECKS), REWARD_CHECKS)
        with self.assertRaises(OptionError):
            spec.validate("reward", "score")

    def test_the_reward_rule_is_the_owners_alone(self) -> None:
        self.assertFalse(is_tunable("reward"))
        self.assertNotIn("reward", TUNABLE)
        self.assertNotIn("reward", SELF_TUNED)
        project = Project(self)
        tuning = Tuning(project.paths, project.current)
        for who in ("organism", "driver", "cortex"):
            self.assertTrue(tuning.apply("reward", REWARD_CHECKS, "checks are easier", who).startswith("REFUSED"), who)
        self.assertFalse(project.paths.options.exists() and "reward" in project.paths.options.read_text(encoding="utf-8"))


def check_only_wake() -> ScriptedClient:
    return ScriptedClient([tool("write_file", path="MEASURE/check_new.py", content=PASSING_CHECK), finish("added a check")])


class WakeTests(unittest.TestCase):
    def test_a_wake_that_only_adds_a_passing_check_is_neutral_and_gains_nothing(self) -> None:
        org = make_runner(self, check_only_wake()).org
        record = wake_once(org, 1)
        self.assertEqual((record.verdict, record.label), ("KEPT", "NEUTRAL"), record.reason)
        self.assertEqual(record.world_gain, 0.0)
        self.assertIn("check_new.py", org.referee.registry(), "the check is still a floor: registered and frozen")
        self.assertEqual(gain(org.finished), 0.0)  # type: ignore[arg-type]

    def test_under_checks_the_same_wake_is_better_as_before(self) -> None:
        org = make_runner(self, check_only_wake(), settings_sections={"steer": {"reward": REWARD_CHECKS}}).org
        record = wake_once(org, 1)
        self.assertEqual((record.verdict, record.label), ("KEPT", "BETTER"), record.reason)
        self.assertEqual(gain(org.finished), 1.0)  # type: ignore[arg-type]

    def test_the_next_wake_is_told_plainly_that_checks_earn_nothing(self) -> None:
        org = make_runner(self, check_only_wake()).org
        wake_once(org, 1)
        org.client = ScriptedClient([finish("looked around")])
        wake_once(org, 2)
        context = str(org.client.last_messages[1]["content"])  # type: ignore[attr-defined]
        self.assertIn("writing a new check earns nothing", context)
        self.assertIn("exams pay you", context)


if __name__ == "__main__":
    unittest.main()
