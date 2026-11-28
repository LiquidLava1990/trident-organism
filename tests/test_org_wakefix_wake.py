"""Review fixes in the wake: lanes cannot outlive it (B4), commit before registry and score (B5),
a FAILED wake undoes partial writes, and the prompt never carries a file reached through a junction (SECURITY 1)."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import unittest
from unittest import mock

from org_helpers import ScriptedClient, finish, make_runner, tool

import core.wake as wake_module
from core.errors import SnapshotError
from core.llm import ModelReply
from core.wake import wake_once

CHECK_A = "raise SystemExit(0)\n"


class LaneThreadClient:
    """Main thread follows main_steps; lane threads wait for `release`, then follow lane_steps."""

    def __init__(self, main_steps: list[ModelReply], lane_steps: list[ModelReply]) -> None:
        self.main = ScriptedClient(main_steps)
        self.lane = ScriptedClient(lane_steps)
        self.release = threading.Event()

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        if threading.current_thread().name.startswith("lane-"):
            self.release.wait(30)
            return self.lane.complete(messages, tools)
        return self.main.complete(messages, tools)


def lane_threads() -> list[threading.Thread]:
    return [thread for thread in threading.enumerate() if thread.name.startswith("lane-")]


class LanesEndWithTheWakeTests(unittest.TestCase):
    def test_a_lane_still_running_at_wake_end_cannot_write_and_frees_its_slot(self) -> None:
        client = LaneThreadClient(
            [tool("spawn_lane", role="helper", task="write late"), finish("main done")],
            [tool("write_file", path="self/late.txt", content="too late"), finish("lane done")],
        )
        runner = make_runner(self, client, settings_sections={"lanes": {"lane_timeout_s": 1.0}, "model": {"call_timeout_s": 1.0}})
        before = set(lane_threads())
        record = wake_once(runner.org, 1)
        self.assertNotEqual(record.verdict, "FAILED", record.reason)
        self.assertEqual(runner.org.pool.in_use(), 0, "a lane slot leaked past the wake")
        client.release.set()
        for thread in set(lane_threads()) - before:
            thread.join(10)
        self.assertFalse((runner.paths.body / "self" / "late.txt").exists())
        self.assertEqual(runner.org.repo.changed_paths(), [])

    def test_a_write_after_judging_is_never_committed_as_good(self) -> None:
        runner = make_runner(self, ScriptedClient([tool("write_file", path="self/ok.txt", content="fine"), finish()]))
        body = runner.paths.body
        real_judge = wake_module._judge_changes

        def judge_then_straggler(org: object, before: object, *rest: object) -> object:
            judged = real_judge(org, before, *rest)  # type: ignore[arg-type]
            (body / "self" / "late.txt").write_text("unjudged", encoding="utf-8")
            return judged

        with mock.patch.object(wake_module, "_judge_changes", judge_then_straggler):
            record = wake_once(runner.org, 1)
        self.assertEqual(record.verdict, "REVERTED", record.reason)
        self.assertFalse((body / "self" / "late.txt").exists())
        tracked = subprocess.run(
            ["git", f"--git-dir={runner.paths.body_git}", "ls-tree", "-r", "--name-only", "last_good"],
            capture_output=True, text=True, check=True,
        ).stdout
        self.assertNotIn("self/late.txt", tracked)


class CommitBeforeRegistryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = make_runner(self, ScriptedClient([tool("write_file", path="MEASURE/check_a.py", content=CHECK_A), finish("added a check")]))
        self.org = self.runner.org

    def test_a_failed_commit_leaves_no_registry_entry_and_the_next_wake_is_judged_cleanly(self) -> None:
        real_commit = self.org.repo.commit_all

        def failing(message: str) -> bool:
            raise SnapshotError("index.lock exists (simulated)")

        self.org.repo.commit_all = failing  # type: ignore[method-assign]
        with self.assertRaises(SnapshotError):
            wake_once(self.org, 1)
        self.org.repo.commit_all = real_commit  # type: ignore[method-assign]
        self.assertNotIn("check_a.py", self.org.referee.registry())
        self.org.client = ScriptedClient([tool("write_file", path="self/notes.md", content="hello"), finish()])
        record = wake_once(self.org, 2)
        self.assertEqual(record.verdict, "KEPT", record.reason)

    def test_a_crash_after_the_commit_is_finished_by_the_next_prepare(self) -> None:
        real_register = self.org.referee.register_checks
        calls = [0]

        def crash_once() -> None:
            calls[0] += 1
            if calls[0] == 1:
                raise OSError("disk full (simulated)")
            real_register()

        self.org.referee.register_checks = crash_once  # type: ignore[method-assign]
        with self.assertRaises(OSError):
            wake_once(self.org, 1)
        self.org.client = ScriptedClient([finish("nothing")])
        wake_once(self.org, 2)
        self.assertIn("check_a.py", self.org.referee.registry())
        self.assertEqual(self.org.referee.stored_score().text(), "1/1")  # type: ignore[union-attr]


class FailedWakeTests(unittest.TestCase):
    def test_a_failed_wake_undoes_its_partial_writes(self) -> None:
        def explode(messages: object, tools: object) -> ModelReply:
            raise RuntimeError("model went away mid-wake")

        runner = make_runner(self, ScriptedClient([tool("write_file", path="self/partial.txt", content="half"), explode]))
        record = wake_once(runner.org, 1)
        self.assertEqual(record.verdict, "FAILED")
        self.assertFalse((runner.paths.body / "self" / "partial.txt").exists())
        self.assertEqual(runner.org.repo.changed_paths(), [])


class JunctionReadTests(unittest.TestCase):
    def test_an_inbox_junction_never_reaches_the_prompt(self) -> None:
        client = ScriptedClient([finish()])
        runner = make_runner(self, client)
        outside = runner.paths.root.parent / "outside_inbox"
        outside.mkdir()
        (outside / "secret.md").write_text("HOST SECRET 4417", encoding="utf-8")
        shutil.rmtree(runner.paths.body / "inbox")
        subprocess.run(["cmd", "/c", "mklink", "/J", str(runner.paths.body / "inbox"), str(outside)], check=True, capture_output=True)
        seen: list[str] = []
        real = client.complete

        def recording(messages: list[dict[str, object]], tools: object) -> ModelReply:
            seen.append(json.dumps(messages))
            return real(messages, tools)  # type: ignore[arg-type]

        client.complete = recording  # type: ignore[method-assign]
        try:
            wake_once(runner.org, 1)
        except Exception:  # whatever the core does with the junction, the secret must not be in a prompt
            pass
        self.assertTrue(seen, "the wake never asked the model")
        self.assertNotIn("HOST SECRET 4417", "".join(seen))
        self.assertTrue((outside / "secret.md").is_file(), "the core deleted a file outside the body")


if __name__ == "__main__":
    unittest.main()
