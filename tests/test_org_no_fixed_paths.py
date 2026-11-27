"""Owner rule: dynamic paths, never hardcoded. No literal Windows absolute path or user folder in the core or the
start and stop scripts: project paths come from the project root, profile paths from the environment, Desktop
and Startup from the shell, drives and tools from discovery (core.discover)."""

from __future__ import annotations

import re
import unittest
from pathlib import Path

PROJECT = Path(__file__).resolve().parent.parent
DRIVE_PATH = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:(\\|/)")
USER_FOLDER = re.compile(r"Users(\\\\|\\|/)(?!\{|\$|%|\*|<)[A-Za-z0-9]", re.IGNORECASE)
ALLOWED = (
    re.compile(r"\\\\\?\\"),  # the raw path prefix \\?\ (and \\?\UNC), followed by computed paths
    re.compile(r"[a-z][a-z0-9+.\-]*://", re.IGNORECASE),  # URL schemes
    re.compile(r'chr\(ord\("A"\) \+ index\)\}:\\\\'),  # building drive roots from the drive mask
    re.compile(r"\{chr\(ord\('A'\) \+ index\)\}:\\\\"),
)


def _scanned() -> list[Path]:
    core = PROJECT / "core"
    files = [path for pattern in ("*.py", "*.json", "*.ps1") for path in core.rglob(pattern)]
    return sorted([*files, *(PROJECT / name for name in ("start.ps1", "stop.ps1") if (PROJECT / name).is_file())])


def _offences(text: str) -> list[str]:
    found = []
    for line in text.splitlines():
        cleaned = line
        for allowed in ALLOWED:
            cleaned = allowed.sub(" ", cleaned)
        if DRIVE_PATH.search(cleaned) or USER_FOLDER.search(cleaned):
            found.append(line.strip()[:160])
    return found


class NoFixedPathTests(unittest.TestCase):
    def test_no_literal_absolute_path_or_user_folder(self) -> None:
        offences = {str(path.relative_to(PROJECT)): lines for path in _scanned()
                    if (lines := _offences(path.read_text(encoding="utf-8", errors="replace")))}
        self.assertEqual(offences, {}, "replace each with discovery, the project root, the environment or the shell")

    def test_the_check_itself_catches_what_it_must(self) -> None:
        self.assertTrue(_offences('ROOT = r"C:\\Trident V2"'))
        self.assertTrue(_offences('home = "D:/Data/x"'))
        self.assertTrue(_offences('profile = "Users\\\\someone\\\\.ssh"'))
        self.assertFalse(_offences('raw = "\\\\\\\\?\\\\" + path'))
        self.assertFalse(_offences('url = "http://127.0.0.1:8080/v1"'))
        self.assertFalse(_offences("ratio = a:b"))


if __name__ == "__main__":
    unittest.main()
