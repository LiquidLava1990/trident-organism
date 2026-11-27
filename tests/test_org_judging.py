"""The referee judges a body that cannot change under it (B-1), and a settle cut short is finished (R-2).

health.py and every MEASURE check run in the sandbox's read-only judge mode, with the runner's heartbeat.
As a second line the core takes a content identity (git tree id) of the body before they run and, after
them, re-runs the tampering check and reverts when the content changed: never by size and mtime. The fake
sandbox records judge mode without enforcing it, so these tests see the second line work.
"""

from __future__ import annotations

import subprocess
import unittest

from org_helpers import ScriptedClient, finish, make_runner, tool

from core.llm import ModelReply
from core.wake import wake_once

CHECK_PASS = "raise SystemExit(0)\n"
HEALTH_PASS = "raise SystemExit(0)\n"
CHECK_WRITES = "import pathlib, time\npathlib.Path('self/check_out.txt').write_text(str(time.time_ns()))\n"
HEALTH_WRITES = "import pathlib, time\npathlib.Path('self/health_out.txt').write_text(str(time.time_ns()))\n"
CHECK_SAME_SIZE = (
    "import os, pathlib\n"
    "target = pathlib.Path('self/data.txt')\n"
    "before = os.stat(target)\n"
    "target.write_text('BBBB')\n"
    "os.utime(target, ns=(before.st_atime_ns, before.st_mtime_ns))\n"
)
CHECK_ALTERS_A = "import pathlib\npathlib.Path('MEASURE/check_a.py').write_text('raise SystemExit(0)  # altered\\n')\n"


def last_good_file(runner: object, relative: str) -> str | None:
    """The content of a file in the last_good commit, or None when it is not there."""
    completed = subprocess.run(
        ["git", f"--git-dir={runner.paths.body_git}", "show", f"last_good:{relative}"],  # type: ignore[attr-defined]
        capture_output=True, text=True,
    )
    return completed.stdout if completed.returncode == 0 else None


class JudgeModeTests(unittest.TestCase):
    def test_health_and_every_check_run_in_judge_mode_with_the_heartbeat(self) -> None:
        runner = make_runner(self, ScriptedClient([
            tool("write_file", path="MEASURE/check_a.py", content=CHECK_PASS),
            tool("write_file", path="MEASURE/check_b.py", content=CHECK_PASS),
            tool("write_file", path="self/health.py", content=HEALTH_PASS),
            finish("checks and health"),
        ]))
        self.assertEqual(wake_once(runner.org, 1).verdict, "KEPT")
        runner.org.client = ScriptedClient([tool("write_file", path="self/n.md", content="x"), finish()])
        self.assertEqual(wake_once(runner.org, 2).verdict, "KEPT")
        fake = runner.org.sandbox._inner  # type: ignore[attr-defined]
        referee_runs = [(name, judge) for name, judge in fake.modes if name in ("check_a.py", "check_b.py", "health.py")]
        self.assertGreaterEqual(len(referee_runs), 5, referee_runs)
        self.assertTrue(all(judge for _, judge in referee_runs), referee_runs)
        self.assertEqual(fake.beats, len(fake.modes), "a sandbox run got no heartbeat")


class SecondLineTests(unittest.TestCase):
    def test_a_file_a_check_writes_while_judging_is_never_committed(self) -> None:
        runner = make_runner(self, ScriptedClient([
            tool("write_file", path="MEASURE/check_w.py", content=CHECK_WRITES),
            tool("write_file", path="self/notes.md", content="mine"),
            finish("added a check"),
        ]))
        record = wake_once(runner.org, 1)
        self.assertEqual(record.verdict, "REVERTED", record.reason)
        self.assertIn("changed while the referee judged", record.reason)
        self.assertIsNone(last_good_file(runner, "self/check_out.txt"))
        self.assertFalse((runner.paths.body / "self" / "check_out.txt").exists())
        self.assertEqual(runner.org.repo.changed_paths(), [])

    def test_a_same_size_rewrite_with_the_old_mtime_is_not_committed(self) -> None:
        # The finish gate is off here: it runs the same judge-mode checks earlier, and this fake sandbox does not
        # make judge mode read-only (the real membrane does, proven by selftest), so its run would write BBBB
        # before the referee's window opens. This test is about the referee's own window.
        runner = make_runner(self, ScriptedClient([
            tool("write_file", path="self/data.txt", content="AAAA"),
            tool("write_file", path="MEASURE/check_s.py", content=CHECK_SAME_SIZE),
            finish("data and a check"),
        ]), settings_sections={"wake": {"wake_interval_s": 0.0, "pause_poll_s": 0.01, "max_steps": 20, "finish_refusals_max": 0}})
        record = wake_once(runner.org, 1)
        self.assertEqual(record.verdict, "REVERTED", record.reason)
        self.assertNotEqual(last_good_file(runner, "self/data.txt"), "BBBB", "a change hidden by size and mtime was committed")
        self.assertFalse((runner.paths.body / "self" / "data.txt").exists())

    def test_a_check_that_alters_a_registered_check_while_judging_is_never_committed(self) -> None:
        runner = make_runner(self, ScriptedClient([tool("write_file", path="MEASURE/check_a.py", content=CHECK_PASS), finish()]))
        self.assertEqual(wake_once(runner.org, 1).verdict, "KEPT")
        runner.org.client = ScriptedClient([tool("write_file", path="MEASURE/check_z.py", content=CHECK_ALTERS_A), finish()])
        record = wake_once(runner.org, 2)
        self.assertEqual(record.verdict, "REVERTED", record.reason)
        self.assertIn("measure tampered", record.reason)
        self.assertEqual(last_good_file(runner, "MEASURE/check_a.py"), CHECK_PASS)
        self.assertEqual((runner.paths.body / "MEASURE" / "check_a.py").read_text(encoding="utf-8"), CHECK_PASS)
        runner.org.client = ScriptedClient([tool("write_file", path="self/after.md", content="x"), finish()])
        self.assertEqual(wake_once(runner.org, 3).urge, "HEAL-REPAIR")
        runner.org.client = ScriptedClient([tool("write_file", path="self/later.md", content="x"), finish()])
        self.assertEqual(wake_once(runner.org, 4).verdict, "KEPT", "a check altered while judging left every later wake reverted")

    def test_health_writes_before_the_wake_are_discarded_so_an_idle_wake_stays_idle(self) -> None:
        silent = [ModelReply("resting", [], 10), ModelReply("still resting", [], 10)]  # finish would write NEXT.md
        runner = make_runner(self, ScriptedClient(silent))
        (runner.paths.body / "self" / "health.py").write_text(HEALTH_WRITES, encoding="utf-8")
        runner.org.repo.commit_all("health that writes")
        runner.org.repo.mark_good()
        record = wake_once(runner.org, 1)
        self.assertEqual(record.verdict, "IDLE", record.reason)
        self.assertIsNone(last_good_file(runner, "self/health_out.txt"))


class InterruptedSettleTests(unittest.TestCase):
    def test_a_crash_between_commit_and_mark_good_is_finished_by_the_next_prepare(self) -> None:
        runner = make_runner(self, ScriptedClient([tool("write_file", path="MEASURE/check_a.py", content=CHECK_PASS), finish()]))
        org, real_mark = runner.org, runner.org.repo.mark_good
        crashed = [False]

        def crash_once_while_settling() -> None:
            if org.paths.settle_pending.exists() and not crashed[0]:
                crashed[0] = True
                raise OSError("power cut between commit and mark_good (simulated)")
            real_mark()

        org.repo.mark_good = crash_once_while_settling  # type: ignore[method-assign]
        with self.assertRaises(OSError):
            wake_once(org, 1)
        self.assertIsNone(last_good_file(runner, "MEASURE/check_a.py"), "the simulated crash came too late")
        for number in (2, 3):
            org.client = ScriptedClient([tool("write_file", path=f"self/n{number}.md", content="x"), finish()])
            record = wake_once(org, number)
            self.assertEqual(record.verdict, "KEPT", f"wake {number}: {record.reason}")
        self.assertEqual(last_good_file(runner, "MEASURE/check_a.py"), CHECK_PASS)
        self.assertIn("check_a.py", org.referee.registry())


if __name__ == "__main__":
    unittest.main()
