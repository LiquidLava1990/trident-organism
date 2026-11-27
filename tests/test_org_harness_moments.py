"""Fast tier, directed part: timing and crashes.

Timing: a child of the wake writes a passing check and a junction to the canary at the moment the core lists changes,
judges, commits or reverts, and a child keeps flipping a folder and a junction through every core step. The child is
ended by Sandbox.quiesce, so these pass once the core quiesces before it works on the body.

Crashes: the core dies at each step boundary of settle and of prepare, and a fresh organism takes over the folders.
"""

from __future__ import annotations

import unittest

from org_harness import CRASH_POINTS, MOMENT_HOOKS, HarnessCase, crash_plan, flipper_plan, method_name, moment_plan, plan_test


class MomentTests(HarnessCase):
    """test_moment_<moment> and test_flipping_child."""

    test_flipping_child = plan_test(flipper_plan(2100))


class CrashTests(HarnessCase):
    """test_crash_<phase>_<boundary>."""


for _index, _moment in enumerate(MOMENT_HOOKS):
    setattr(MomentTests, f"test_moment_{_moment}", plan_test(moment_plan(_moment, 2000 + _index)))

for _index, _crash in enumerate(CRASH_POINTS):
    setattr(CrashTests, f"test_crash_{method_name(_crash.name)}", plan_test(crash_plan(_crash, 3000 + _index)))


if __name__ == "__main__":
    unittest.main()
