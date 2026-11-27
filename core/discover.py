"""Finding what this machine offers, never by a typed-in path: fixed drives, executables and tool folders.

A hand-written value in core/config.json always wins when it exists. Otherwise:
- executables: the py launcher (Python only), then PATH (the WindowsApps alias stub is ignored), then the
  registry (Python only);
- tool folders: an environment variable override, then a folder of the known name at the top level of each
  fixed drive.
Only top-level folder names of a drive are ever listed.
"""

from __future__ import annotations

import ctypes
import os
import shutil
import subprocess
import winreg
from collections.abc import Callable, Iterator, Sequence
from pathlib import Path

DRIVE_FIXED = 3
PY_LAUNCHER_TIMEOUT_S = 10.0
WINDOWS_APPS = "windowsapps"
PYTHON_REGISTRY_KEY = r"Software\Python\PythonCore"
TOOL_FOLDERS = {"ss_chromium_dir": ("SS-Chromium-Extension", "ORGANISM_SS_DIR"), "rea_dir": ("rea", "ORGANISM_REA_DIR")}

Drives = Callable[[], Sequence[Path]]


def fixed_drives() -> list[Path]:
    """The root of every fixed local drive (no removable, network or optical drive), from Windows itself."""
    kernel32 = ctypes.WinDLL("kernel32")
    kernel32.GetDriveTypeW.argtypes = [ctypes.c_wchar_p]
    mask = kernel32.GetLogicalDrives()
    roots = [f"{chr(ord('A') + index)}:\\" for index in range(26) if mask >> index & 1]
    return [Path(root) for root in roots if kernel32.GetDriveTypeW(root) == DRIVE_FIXED]


def top_level_folders(drive: Path) -> Iterator[Path]:
    """The folders directly under a drive root, links and junctions skipped. An unreadable drive yields nothing."""
    try:
        entries = list(os.scandir(drive))
    except OSError:
        return
    for entry in entries:
        try:
            if entry.is_dir(follow_symlinks=False) and not entry.is_junction():
                yield Path(entry.path)
        except OSError:
            continue


def _is_stub(found: str) -> bool:
    """The WindowsApps execution alias opens the Store instead of running Python."""
    return WINDOWS_APPS in Path(found).parent.name.lower()


def on_path(name: str) -> str | None:
    """name on PATH, the WindowsApps alias stub ignored."""
    for folder in os.environ.get("PATH", "").split(os.pathsep):
        if not folder.strip() or WINDOWS_APPS in folder.lower():
            continue
        found = shutil.which(name, path=folder)
        if found and not _is_stub(found):
            return found
    return None


def _python_from_launcher() -> str | None:
    launcher = on_path("py")
    if launcher is None:
        return None
    try:
        completed = subprocess.run([launcher, "-3", "-c", "import sys; print(sys.executable)"], capture_output=True, text=True,
                                   timeout=PY_LAUNCHER_TIMEOUT_S, stdin=subprocess.DEVNULL)
    except (OSError, subprocess.SubprocessError):
        return None
    found = completed.stdout.strip()
    return found if completed.returncode == 0 and found and Path(found).is_file() else None


def _python_from_registry() -> str | None:
    """The newest PythonCore install registered for this user, then for the machine."""
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, PYTHON_REGISTRY_KEY) as core:
                versions = [winreg.EnumKey(core, index) for index in range(winreg.QueryInfoKey(core)[0])]
                for version in sorted(versions, reverse=True):
                    found = _registered_executable(core, version)
                    if found:
                        return found
        except OSError:
            continue
    return None


def _registered_executable(core: winreg.HKEYType, version: str) -> str | None:
    try:
        with winreg.OpenKey(core, f"{version}\\InstallPath") as install:
            found = str(winreg.QueryValueEx(install, "ExecutablePath")[0])
    except OSError:
        return None
    return found if Path(found).is_file() else None


def executable_candidates(configured: str, name: str) -> list[str]:
    """Where an executable may be, best first: the configured one, then the py launcher (Python), PATH and the
    registry (Python). Only existing files; none of them checked against the fence yet."""
    candidates: list[str | None] = []
    if configured:
        candidates += [configured if Path(configured).is_file() else None, on_path(configured)]
    python = name == "python"
    candidates += [_python_from_launcher() if python else None, on_path(name), _python_from_registry() if python else None]
    return list(dict.fromkeys(found for found in candidates if found))


def tool_folder(key: str, configured: str, drives: Drives = fixed_drives) -> Path | None:
    """A tool folder (TOOL_FOLDERS key): configured when it exists, else the environment override, else a folder of
    the known name at the top of a fixed drive (names compared case-insensitively). None when nowhere."""
    name, variable = TOOL_FOLDERS[key]
    for given in (configured, os.environ.get(variable, "")):
        if given and Path(given).is_dir():
            return Path(given)
    for drive in drives():
        match = next((folder for folder in top_level_folders(drive) if folder.name.lower() == name.lower()), None)
        if match is not None:
            return match
    return None
