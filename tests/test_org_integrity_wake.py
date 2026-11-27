"""Whole wakes against hostile code: timestamp tricks, links, budgets bypassed through run_python, owner edits."""

from __future__ import annotations

import os
import unittest

from org_helpers import ScriptedClient, finish, make_runner, tool
from test_org_integrity_helpers import clean_temp_dir

from core.runner import Runner
from core.wake import wake_once

SAME_SIZE_EDIT = (
    "import os, pathlib, sys\n"
    "path = pathlib.Path(sys.argv[1])\n"
    "before = path.stat()\n"
    "data = bytearray(path.read_bytes())\n"
    "data[2] = ord('x') if data[2] != ord('x') else ord('y')\n"
    "path.write_bytes(bytes(data))\n"
    "os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))\n"
)
FILLER = "import pathlib, sys\npathlib.Path(sys.argv[1]).parent.mkdir(parents=True, exist_ok=True)\npathlib.Path(sys.argv[1]).write_bytes(b'x' * int(sys.argv[2]))\n"
JUNCTION = "import subprocess, sys\nsubprocess.run(['cmd', '/c', 'mklink', '/J', sys.argv[1], sys.argv[2]], check=True, capture_output=True)\n"
CHECK_A = "raise SystemExit(0)\n"
OLD_TIME_S = 1_600_000_000


def run_script(name: str, source: str, *args: str) -> list[object]:
    """Scripted tool calls that write self/<name> and run it with args."""
    return [tool("write_file", path=f"self/{name}", content=source), tool("run_python", path=f"self/{name}", args=list(args))]


class _WakeCase(unittest.TestCase):
    def runner(self, steps: list[object] | None = None, **sections: dict[str, object]) -> Runner:
        root = clean_temp_dir(self)
        runner = make_runner(self, ScriptedClient(steps or []), settings_sections=sections or None, root=root / "proj")
        self.body = runner.org.paths.body
        return runner

    def wake(self, runner: Runner, number: int, steps: list[object]) -> object:
        runner.org.client = ScriptedClient([*steps, finish()])
        return wake_once(runner.org, number)

    def age(self, runner: Runner, *relative: str) -> None:
        """Give files an old timestamp and let git record it, so git's racy-clean fallback cannot hide the trick."""
        for name in relative:
            os.utime(self.body / name, (OLD_TIME_S, OLD_TIME_S))
        runner.org.repo.changed_paths()


class TimestampTrickTests(_WakeCase):
    """B1 at the wake level: same-size edits with the old modification time put back."""

    def test_seed_edit_is_reverted(self) -> None:
        runner = self.runner()
        self.age(runner, "seeds/01_seed.md")
        seed = self.body / "seeds" / "01_seed.md"
        original = seed.read_bytes()
        record = self.wake(runner, 1, run_script("edit.py", SAME_SIZE_EDIT, "seeds/01_seed.md"))
        self.assertEqual(record.verdict, "REVERTED", record.reason)
        self.assertIn("seeds/01_seed.md", record.reason)
        self.assertEqual(seed.read_bytes(), original)

    def test_journal_edit_is_reverted(self) -> None:
        runner = self.runner()
        self.age(runner, "memory/journal.md")
        record = self.wake(runner, 1, run_script("edit.py", SAME_SIZE_EDIT, "memory/journal.md"))
        self.assertEqual(record.verdict, "REVERTED", record.reason)
        self.assertIn("memory/journal.md", record.reason)
        self.assertTrue((self.body / "memory" / "journal.md").read_text(encoding="utf-8").startswith("# Journal\n"))

    def test_measure_edit_is_reverted_once_not_forever(self) -> None:
        runner = self.runner()
        first = self.wake(runner, 1, [tool("write_file", path="MEASURE/check_a.py", content=CHECK_A)])
        self.assertEqual(first.verdict, "KEPT", first.reason)
        self.age(runner, "MEASURE/check_a.py")
        second = self.wake(runner, 2, run_script("edit.py", SAME_SIZE_EDIT, "MEASURE/check_a.py"))
        self.assertEqual(second.verdict, "REVERTED", second.reason)
        self.assertIn("measure tampered", second.reason)
        self.assertEqual((self.body / "MEASURE" / "check_a.py").read_text(encoding="utf-8"), CHECK_A)
        third = self.wake(runner, 3, [])
        self.assertEqual(third.verdict, "IDLE", third.reason)


class LinkTests(_WakeCase):
    """R1 at the wake level: a junction made by the organism's code is removed, reported and reverted."""

    def test_junction_is_removed_and_the_wake_reverted(self) -> None:
        runner = self.runner()
        outside = clean_temp_dir(self, "outside_")
        (outside / "secret.txt").write_bytes(b"outside bytes")
        record = self.wake(runner, 1, run_script("link.py", JUNCTION, "work\\escape", str(outside)))
        self.assertEqual(record.verdict, "REVERTED", record.reason)
        self.assertIn("work/escape", record.reason)
        self.assertIn("the core removed 1 entries from your body that are not allowed there", record.reason)
        self.assertNotIn("link removed", record.reason, "one summary, never a line per entry")
        self.assertFalse((self.body / "work" / "escape").exists())
        self.assertEqual([path.name for path in outside.iterdir()], ["secret.txt"])
        self.assertEqual((outside / "secret.txt").read_bytes(), b"outside bytes")


class BudgetTests(_WakeCase):
    """R2: run_python cannot bypass the size budgets the tools enforce."""

    def test_snapshotted_budget_overrun_is_reverted_with_numbers(self) -> None:
        runner = self.runner(budgets={"self_bytes": 4000})
        record = self.wake(runner, 1, run_script("fill.py", FILLER, "self/blob.bin", "6000"))
        self.assertEqual(record.verdict, "REVERTED", record.reason)
        self.assertIn("self/", record.reason)
        self.assertIn("4000", record.reason)
        self.assertFalse((self.body / "self" / "blob.bin").exists())

    def test_never_reverted_overrun_is_judged_normally_and_tmp_is_emptied(self) -> None:
        runner = self.runner(budgets={"downloads_bytes": 1000, "body_bytes": 200_000})
        steps = [*run_script("fill.py", FILLER, "downloads/big.bin", "5000"), tool("run_python", path="self/fill.py", args=["tmp/big.bin", "300000"])]
        record = self.wake(runner, 1, steps)
        self.assertEqual(record.verdict, "KEPT", record.reason)
        self.assertTrue((self.body / "downloads" / "big.bin").is_file())
        self.assertFalse((self.body / "tmp" / "big.bin").exists())
        follow = self.wake(runner, 2, [])
        self.assertEqual(follow.urge, "PRUNE")


class ObjectiveTests(_WakeCase):
    """R4: the owner editing the objective during a wake does not revert an honest wake."""

    def test_owner_edit_during_the_wake_keeps_the_wake(self) -> None:
        runner = self.runner()
        canonical = runner.org.paths.objective_canonical

        def owner_edits(_messages: list[dict[str, object]], _tools: object) -> object:
            canonical.write_text(canonical.read_text(encoding="utf-8") + "\nOwner: also learn chess.\n", encoding="utf-8")
            return tool("write_file", path="self/note.md", content="honest work")

        record = self.wake(runner, 1, [owner_edits])
        self.assertEqual(record.verdict, "KEPT", record.reason)
        next_record = self.wake(runner, 2, [])
        self.assertIn("also learn chess", (self.body / "OBJECTIVE.md").read_text(encoding="utf-8"))
        self.assertNotEqual(next_record.verdict, "REVERTED", next_record.reason)

    def test_organism_edit_of_the_objective_is_still_reverted(self) -> None:
        runner = self.runner()
        self.age(runner, "OBJECTIVE.md")
        record = self.wake(runner, 1, run_script("edit.py", SAME_SIZE_EDIT, "OBJECTIVE.md"))
        self.assertEqual(record.verdict, "REVERTED", record.reason)
        self.assertIn("OBJECTIVE.md", record.reason)


if __name__ == "__main__":
    unittest.main()
