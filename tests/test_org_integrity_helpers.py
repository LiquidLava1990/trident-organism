"""Shared fixtures for the integrity tests: temp folders that really get deleted, and directory junctions.

Git writes its object files read-only, so a plain shutil.rmtree(..., ignore_errors=True) leaves the
whole folder behind. remove_tree clears the read-only bit and retries. No tests live here.
"""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
from collections.abc import Callable
from pathlib import Path

from org_test_root import TEST_ROOT, ensure_test_root

PROJECT = Path(__file__).resolve().parent.parent


def _writable_retry(function: Callable[[str], object], target: str, _error: BaseException) -> None:
    os.chmod(target, stat.S_IWRITE)
    function(target)


def remove_tree(path: Path) -> None:
    """Delete path and everything under it, read-only files included. Junctions are unlinked, never followed.

    Works on the \\\\?\\ form, so names Win32 cannot open (x., nul) left by a failed hostile test go too.
    """
    if path.exists() or os.path.lexists(path):
        shutil.rmtree("\\\\?\\" + str(path.resolve()), onexc=_writable_retry)


def clean_temp_dir(test: object, prefix: str = "integrity_") -> Path:
    """A fresh folder under the test temp root (org_test_root) that the test case deletes in its cleanup."""
    ensure_test_root()
    path = Path(tempfile.mkdtemp(prefix=prefix, dir=TEST_ROOT))
    test.addCleanup(remove_tree, path)  # type: ignore[attr-defined]
    return path


def make_junction(link: Path, target: Path) -> None:
    """A real directory junction made by cmd's mklink /J (needs no privilege)."""
    completed = subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, text=True)
    if completed.returncode != 0 or not os.path.isjunction(link):
        raise AssertionError(f"mklink /J {link} {target} failed: {completed.stdout} {completed.stderr}")


def write_same_size_keep_mtime(path: Path, text: str) -> None:
    """The timestamp trick: new bytes of the same length, then the old modification time put back."""
    before = path.stat()
    data = text.encode("utf-8")
    if len(data) != before.st_size:
        raise AssertionError(f"replacement for {path} must be {before.st_size} bytes, got {len(data)}")
    path.write_bytes(data)
    os.utime(path, ns=(before.st_atime_ns, before.st_mtime_ns))
