"""The test helpers leave nothing behind in the test temp root, read-only files (git objects) included."""

from __future__ import annotations

import os
import stat
import unittest

from org_helpers import remove_tree, temp_dir


class TempDirCleanupTests(unittest.TestCase):
    def test_a_temp_dir_holding_a_read_only_file_is_really_removed(self) -> None:
        holder = unittest.TestCase()
        path = temp_dir(holder)
        self.addCleanup(remove_tree, path)  # never leaves the folder behind even when the assertion fails
        locked = path / "objects" / "ab" / "cdef"
        locked.parent.mkdir(parents=True)
        locked.write_bytes(b"git object")
        os.chmod(locked, stat.S_IREAD)
        holder.doCleanups()
        self.assertFalse(path.exists(), "temp_dir left a folder holding a read-only file in the test temp root")


if __name__ == "__main__":
    unittest.main()
