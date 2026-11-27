"""B-4: a folder the tools create, swapped for a junction before the core reopens it, never makes the core
delete anything outside the body; the write is refused."""

from __future__ import annotations

import os
import shutil
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from org_helpers import ScriptedClient, make_runner, temp_dir

from core.tools import Toolbox

REAL_MKDIR = Path.mkdir


class FolderSwapTests(unittest.TestCase):
    def test_a_new_folder_swapped_for_a_junction_is_refused_and_nothing_outside_is_deleted(self) -> None:
        runner = make_runner(self, ScriptedClient())
        outside = temp_dir(self) / "owner_folder"
        outside.mkdir()

        def mkdir_then_swap(path: Path, *args: object, **kwargs: object) -> None:
            REAL_MKDIR(path, *args, **kwargs)  # type: ignore[arg-type]
            if path.name == "swapme":  # a racing lane replaces the new folder with a junction out of the body
                os.rmdir(path)
                subprocess.run(["cmd", "/c", "mklink", "/J", str(path), str(outside)], check=True, capture_output=True)

        toolbox = Toolbox(runner.org.tool_context(), "main")
        with mock.patch.object(Path, "mkdir", mkdir_then_swap):
            result = toolbox.call("write_file", {"path": "self/swapme/x.txt", "content": "hi"})
        self.assertTrue(result.startswith("REFUSED"), result)
        self.assertTrue(outside.is_dir(), "the core deleted a folder outside the body")
        self.assertEqual(list(outside.iterdir()), [])
        junction = runner.paths.body / "self" / "swapme"
        if os.path.lexists(junction):
            os.rmdir(junction)  # the link only, never its target

    def test_ordinary_nested_folders_are_still_created(self) -> None:
        runner = make_runner(self, ScriptedClient())
        toolbox = Toolbox(runner.org.tool_context(), "main")
        result = toolbox.call("write_file", {"path": "work/a/b/c.txt", "content": "deep"})
        self.assertTrue(result.startswith("wrote"), result)
        self.assertEqual((runner.paths.body / "work" / "a" / "b" / "c.txt").read_text(encoding="utf-8"), "deep")
        shutil.rmtree(runner.paths.body / "work" / "a")


if __name__ == "__main__":
    unittest.main()
