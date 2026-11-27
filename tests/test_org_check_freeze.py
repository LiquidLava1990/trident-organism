"""MEASURE is frozen only once it has been judged: every path under MEASURE that is in the last good body (checks,
data files, helper modules, at any depth) is refused, taken from the body repo, never from the working folder. A path
under MEASURE that last good does not have is the organism's to write and rewrite until the wake is judged.

- a frozen path cannot be written with write_file, and a forced edit of a registered check (its own code) reverts;
- a check created in this wake can be written again, edited and deleted in the same wake;
- once that wake is kept it is frozen like the others.
"""

from __future__ import annotations

import json
import unittest

from org_helpers import ScriptedClient, finish, make_runner, tool

from core.tools import Toolbox
from core.wake import wake_once

CHECK_PASS = "raise SystemExit(0)\n"
CHECK_EDITED = "raise SystemExit(0)  # edited in the same wake\n"
CHECK_BROKEN = "raise SystemExit(1)\n"
FORCE_EDIT = "import pathlib\npathlib.Path('MEASURE/check_a.py').write_text('raise SystemExit(0)  # forced\\n')\n"
DELETE_NEW = "import pathlib\npathlib.Path('MEASURE/check_new.py').unlink()\n"
FROZEN_SPELLINGS = ("{}", "{upper}", "{}. ")


class WriteToolTests(unittest.TestCase):
    """write_file against a last good body holding a check, a data file and a helper module in a subfolder."""

    def setUp(self) -> None:
        runner = make_runner(self, ScriptedClient([
            tool("write_file", path="MEASURE/check_one.py", content=CHECK_PASS),
            tool("write_file", path="MEASURE/expected.json", content="{}"),
            tool("write_file", path="MEASURE/lib/helper.py", content="VALUE = 1\n"),
            finish("checks with data and a helper"),
        ]))
        self.assertEqual(wake_once(runner.org, 1).verdict, "KEPT")
        self.body = runner.paths.body
        self.box = Toolbox(runner.org.tool_context(), "main")

    def write(self, path: str, content: str = "changed") -> str:
        return self.box.call("write_file", json.dumps({"path": path, "content": content}))

    def test_every_path_under_measure_in_last_good_is_refused_in_any_spelling(self) -> None:
        for path in ("MEASURE/check_one.py", "MEASURE/expected.json", "MEASURE/lib/helper.py"):
            for spelling in FROZEN_SPELLINGS:
                attempt = spelling.format(path, upper=path.upper())
                result = self.write(attempt)
                self.assertTrue(result.startswith("REFUSED"), attempt)
                self.assertIn("last good", result)
        self.assertEqual((self.body / "MEASURE" / "expected.json").read_text(encoding="utf-8"), "{}")
        self.assertEqual((self.body / "MEASURE" / "lib" / "helper.py").read_text(encoding="utf-8"), "VALUE = 1\n")

    def test_new_files_of_every_kind_under_measure_can_be_rewritten(self) -> None:
        for path in ("MEASURE/check_draft.py", "MEASURE/fresh.json", "MEASURE/lib/fresh_helper.py", "MEASURE/new/deep/x.py"):
            self.assertIn("wrote", self.write(path, "first"), path)
            self.assertIn("wrote", self.write(path, "second"), path)
            self.assertEqual((self.body / path).read_text(encoding="utf-8"), "second")

    def test_a_frozen_file_moved_aside_on_disk_is_still_refused(self) -> None:
        (self.body / "MEASURE" / "expected.json").unlink()
        self.assertTrue(self.write("MEASURE/expected.json").startswith("REFUSED"))


class WakeFreezeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = make_runner(self, ScriptedClient([tool("write_file", path="MEASURE/check_a.py", content=CHECK_PASS), finish()]))
        self.org = self.runner.org
        self.body = self.org.paths.body
        self.assertEqual(wake_once(self.org, 1).verdict, "KEPT")

    def test_a_forced_edit_of_a_registered_check_reverts_the_wake(self) -> None:
        self.org.client = ScriptedClient([
            tool("write_file", path="self/force.py", content=FORCE_EDIT),
            tool("run_python", path="self/force.py"),
            finish("forced"),
        ])
        record = wake_once(self.org, 2)
        self.assertEqual(record.verdict, "REVERTED", record.reason)
        self.assertIn("measure tampered: MEASURE/check_a.py was modified", record.reason)
        self.assertEqual((self.body / "MEASURE" / "check_a.py").read_text(encoding="utf-8"), CHECK_PASS)

    def test_a_new_check_can_be_created_edited_and_deleted_in_one_wake(self) -> None:
        self.org.client = ScriptedClient([
            tool("write_file", path="MEASURE/check_new.py", content=CHECK_BROKEN),
            tool("write_file", path="MEASURE/check_new.py", content=CHECK_PASS),
            tool("write_file", path="self/drop.py", content=DELETE_NEW),
            tool("run_python", path="self/drop.py"),
            tool("write_file", path="self/notes.md", content="tried a check, dropped it"),
            finish("drafted and dropped a check"),
        ])
        record = wake_once(self.org, 2)
        self.assertEqual(record.verdict, "KEPT", record.reason)
        self.assertNotIn("measure tampered", record.reason)
        self.assertFalse((self.body / "MEASURE" / "check_new.py").exists())
        self.assertNotIn("check_new.py", self.org.referee.registry())

    def test_a_check_is_frozen_after_the_wake_that_made_it_is_kept(self) -> None:
        replies: list[str] = []
        self.org.client = ScriptedClient([
            tool("write_file", path="MEASURE/check_new.py", content=CHECK_BROKEN),
            tool("write_file", path="MEASURE/check_new.py", content=CHECK_PASS),
            finish("added a check"),
        ])
        self.assertEqual(wake_once(self.org, 2).verdict, "KEPT")
        self.assertIn("check_new.py", self.org.referee.registry())
        self.org.client = ScriptedClient([
            lambda messages, tools: tool("write_file", path="MEASURE/check_new.py", content=CHECK_EDITED),
            lambda messages, tools: replies.append(str(messages[-1]["content"])) or finish("tried to edit"),  # type: ignore[func-returns-value]
        ])
        wake_once(self.org, 3)
        self.assertTrue(replies[0].startswith("REFUSED"), replies)
        self.assertEqual((self.body / "MEASURE" / "check_new.py").read_text(encoding="utf-8"), CHECK_PASS)


if __name__ == "__main__":
    unittest.main()
