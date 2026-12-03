"""Installing and inspecting the organism on this machine: setup and birth, the sign-in shortcut, the single
instance pid file, and the doctor and status reports. Split out of core.runner, which keeps the loop."""

from __future__ import annotations

import ctypes
import dataclasses
import json
import os
import shutil
import subprocess
import time
import uuid
from collections.abc import Callable, Sequence
from ctypes import wintypes
from pathlib import Path
from typing import Protocol

from core import discover, fence, winproc
from core.creature import load_creature
from core.pores import discover_pores, doctor_report
from core.errors import InstanceError, SandboxError, SetupError
from core.exams import world_status
from core.llm import probe_url
from core.netio import LOOPBACK, port_list, tcp_open
from core.referee import JsonlLog
from core.sandbox import Sandbox, SandboxLimits
from core.selfapply import cortex_repo, import_seed
from core.settings import BODY_FOLDERS, Paths, Settings, ensure_permissions, find_python, find_tool
from core.snapshot import BodyRepo, resolve_git
from core.tools import RunOutcome

SHORTCUT_NAME = "Trident Organism.lnk"
FOLDERID_DESKTOP = "{B4BFCC3A-DB2C-424C-B029-7FE99A87C641}"
FOLDERID_STARTUP = "{B97D20BB-F46A-4C97-BA10-5E3608430854}"


class FullSandbox(Protocol):
    """DESIGN.md section 3 interface."""

    def provision(self) -> None: ...

    def is_provisioned_here(self) -> bool: ...

    def run_python(
        self, script: Path, args: Sequence[str], timeout_s: float, stdin_text: str = "", *,
        judge: bool = False, beat: Callable[[], None] | None = None,
    ) -> RunOutcome: ...

    def selftest(self) -> object: ...


# ---------------------------------------------------------------- wiring to the membrane

class SandboxLimitSource:
    """The membrane's RAM limits, read on every run from the settings the runner refreshes each wake,
    so a Limits change on the dashboard applies from the next wake."""

    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def __call__(self) -> SandboxLimits:
        ram = self.settings.ram
        return SandboxLimits(job_limit_mb=ram.job_limit_mb, process_limit_mb=ram.process_limit_mb, max_processes=ram.max_processes)


def make_sandbox(paths: Paths, settings: Settings, limits: SandboxLimitSource | None = None) -> FullSandbox:
    """core.sandbox.Sandbox for this folder; RAM limits from limits (or fixed from settings); mode read from permissions."""
    return Sandbox(paths.root, paths.body, None, limits or SandboxLimitSource(settings))


def selftest_dict(report: object) -> dict[str, object]:
    data = dataclasses.asdict(report) if dataclasses.is_dataclass(report) and not isinstance(report, type) else {"detail": str(report)}
    return data | {"ok": bool(getattr(report, "ok", False))}


# ---------------------------------------------------------------- birth and setup

def birth(paths: Paths, repo: BodyRepo) -> None:
    """Create the body (idempotent): folders, objective, seeds, empty journal, its own history."""
    body = paths.body
    for folder in BODY_FOLDERS:
        (body / folder).mkdir(parents=True, exist_ok=True)
    if not (body / "OBJECTIVE.md").is_file():
        shutil.copyfile(paths.objective_template, body / "OBJECTIVE.md")
    if not paths.objective_canonical.is_file():
        shutil.copyfile(body / "OBJECTIVE.md", paths.objective_canonical)
    for seed in sorted(paths.core_seeds.glob("*.md")):
        if not (body / "seeds" / seed.name).is_file():
            shutil.copyfile(seed, body / "seeds" / seed.name)
    journal = body / "memory" / "journal.md"
    if not journal.is_file():
        journal.write_text("# Journal\n", encoding="utf-8")
    if not repo.exists():
        repo.init()
        repo.commit_all("birth")
        repo.mark_good()
    repo.write_excludes()


class _Guid(ctypes.Structure):
    _fields_ = [("data", ctypes.c_ubyte * 16)]


def known_folder(folder_id: str) -> Path:
    """A shell known folder (Desktop, Startup) resolved through SHGetKnownFolderPath, never a typed-in user path."""
    guid = _Guid()
    guid.data[:] = uuid.UUID(folder_id).bytes_le
    found = ctypes.c_void_p()
    shell32, ole32 = ctypes.WinDLL("shell32"), ctypes.WinDLL("ole32")
    shell32.SHGetKnownFolderPath.argtypes = [ctypes.POINTER(_Guid), wintypes.DWORD, wintypes.HANDLE, ctypes.POINTER(ctypes.c_void_p)]
    shell32.SHGetKnownFolderPath.restype = ctypes.c_long
    ole32.CoTaskMemFree.argtypes = [ctypes.c_void_p]
    result = shell32.SHGetKnownFolderPath(ctypes.byref(guid), 0, None, ctypes.byref(found))
    try:
        if result != 0:
            raise SetupError(f"Windows could not name the known folder {folder_id} (HRESULT {result & 0xFFFFFFFF:#x}). Create the shortcut by hand.")
        return Path(ctypes.wstring_at(found.value))
    finally:
        ole32.CoTaskMemFree(found)


def autostart_state(startup_folder: Path | None = None) -> dict[str, object]:
    """Whether the sign-in shortcut exists, and where it is (or would be)."""
    try:
        link = (startup_folder or known_folder(FOLDERID_STARTUP)) / SHORTCUT_NAME
    except SetupError as error:
        return {"on": False, "shortcut": f"unknown: {error}"}
    return {"on": link.is_file(), "shortcut": str(link)}


def set_autostart(paths: Paths, enabled: bool, startup_folder: Path | None = None) -> dict[str, object]:
    """Add (enabled) or remove the Startup-folder shortcut to start.ps1, so the organism starts at sign-in."""
    folder = startup_folder or known_folder(FOLDERID_STARTUP)
    if enabled:
        create_shortcut(paths, folder)
    else:
        (folder / SHORTCUT_NAME).unlink(missing_ok=True)
    return autostart_state(folder)


def create_shortcut(paths: Paths, folder: Path | None = None) -> str:
    """Shortcut to start.ps1 in folder (default: the shell's Desktop folder). Paths go in by environment."""
    target_folder = folder or known_folder(FOLDERID_DESKTOP)
    target_folder.mkdir(parents=True, exist_ok=True)
    script = (
        "$link = Join-Path $env:ORG_FOLDER $env:ORG_LINK_NAME; "
        "$shell = New-Object -ComObject WScript.Shell; $lnk = $shell.CreateShortcut($link); "
        "$lnk.TargetPath = $env:ORG_POWERSHELL; "
        "$lnk.Arguments = '-NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File \"' + $env:ORG_START + '\"'; "
        "$lnk.WorkingDirectory = $env:ORG_ROOT; $lnk.Description = 'Start Trident Organism and open its dashboard'; "
        "$lnk.Save(); Write-Output $link"
    )
    powershell = shutil.which("powershell") or "powershell.exe"
    env = os.environ | {
        "ORG_LINK_NAME": SHORTCUT_NAME, "ORG_POWERSHELL": powershell,
        "ORG_START": str(paths.start_script), "ORG_ROOT": str(paths.root), "ORG_FOLDER": str(target_folder),
    }
    completed = subprocess.run([powershell, "-NoProfile", "-Command", script], capture_output=True, text=True, env=env)
    if completed.returncode != 0:
        raise SetupError(f"could not write the shortcut in {target_folder}: {completed.stderr.strip()}. Create it by hand pointing at {paths.start_script}.")
    return completed.stdout.strip()


def setup(
    paths: Paths, settings: Settings, sandbox: FullSandbox, *, shortcut: Callable[[Paths], str] = create_shortcut,
    autostart: bool | None = None, startup_folder: Path | None = None,
) -> dict[str, object]:
    """Everything location-dependent. Works on a copy that has no state/, logs/, sandbox/ or body/.

    autostart True adds the sign-in shortcut, False removes it, None leaves it as it is.
    """
    for folder in (paths.state, paths.logs, paths.root / "sandbox"):
        folder.mkdir(parents=True, exist_ok=True)
    ensure_permissions(paths.permissions)
    load_creature(paths)  # this install's one creature is picked here, once, and kept for life
    birth(paths, BodyRepo(resolve_git(settings.external.git_exe), paths.body_git, paths.body))
    sandbox.provision()
    cortex = import_seed(paths, cortex_repo(paths, settings))
    report = selftest_dict(sandbox.selftest())
    marker = {"root": str(paths.root), "time": time.strftime("%Y-%m-%d %H:%M:%S"), "selftest": report, "cortex": cortex}
    paths.setup_marker.write_text(json.dumps(marker, indent=1), encoding="utf-8")
    start_at_sign_in = autostart_state(startup_folder) if autostart is None else set_autostart(paths, autostart, startup_folder)
    lent = discover_pores(paths, settings)
    return marker | _state_report(paths, settings, sandbox) | {"shortcut": shortcut(paths), "autostart": start_at_sign_in, "lent_tools": lent,
                                                               "system_folders": system_folder_list(), "user_data_folders": user_data_folder_list()}


def setup_problem(paths: Paths, sandbox: FullSandbox) -> str | None:
    """None when setup matches this location, else what is wrong and what to do."""
    fix = "Run `python core\\runner.py setup` once in this folder."
    try:
        recorded = json.loads(paths.setup_marker.read_text(encoding="utf-8")).get("root")
    except (OSError, ValueError, AttributeError):
        return f"Setup has not been done here. {fix}"
    if recorded != str(paths.root):
        return f"This copy was set up at {recorded}, not {paths.root} (the folder moved). {fix}"
    if not (paths.body / "OBJECTIVE.md").is_file() or not (paths.body_git / "HEAD").is_file():
        return f"The body or its history is missing. {fix}"
    if not sandbox.is_provisioned_here():
        return f"The sandbox is not provisioned for this folder. {fix}"
    return None


# ---------------------------------------------------------------- single instance

def process_creation_time(pid: int) -> int | None:
    """Creation time of a live process (FILETIME ticks), or None when it does not exist or cannot be read."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.restype = wintypes.HANDLE
    handle = kernel32.OpenProcess(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not handle:
        return None
    try:
        times = [wintypes.FILETIME() for _ in range(4)]
        if not kernel32.GetProcessTimes(handle, *(ctypes.byref(item) for item in times)):
            return None
        return times[0].dwHighDateTime * 4294967296 + times[0].dwLowDateTime
    finally:
        kernel32.CloseHandle(handle)


class PidFile:
    """state/runner.pid holds pid and creation time, so a reused pid is never mistaken for the runner."""

    def __init__(self, path: Path) -> None:
        self._path = path

    def holder(self) -> dict[str, int] | None:
        """The recorded runner when it is still alive, else None."""
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            pid, created = int(data["pid"]), int(data["created"])
        except (OSError, ValueError, KeyError, TypeError):
            return None
        return {"pid": pid, "created": created} if process_creation_time(pid) == created else None

    def acquire(self) -> None:
        holder = self.holder()
        if holder and holder["pid"] != os.getpid():
            raise InstanceError(
                f"a runner is already running here as pid {holder['pid']}. Use the dashboard or stop.ps1; never start a second one."
            )
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps({"pid": os.getpid(), "created": process_creation_time(os.getpid()) or 0}), encoding="utf-8")

    def release(self) -> None:
        holder = self.holder()
        if holder and holder["pid"] == os.getpid():
            self._path.unlink(missing_ok=True)


# ---------------------------------------------------------------- doctor and status

def system_folder_list() -> list[str]:
    """The Windows system folders the lent tools may never touch, as found now (core.fence.system_folders)."""
    return [str(folder) for folder in fence.system_folders()]


def user_data_folder_list() -> list[str]:
    """The owner's application data folders (saved sign-ins) the lent tools may never touch (core.fence.user_data_folders)."""
    return [str(folder) for folder in fence.user_data_folders()]


def user_data_warnings(project_root: Path) -> list[str]:
    """One line when the project itself lies inside the owner's application data: its body stays open to the lent
    tools there, but the folder around it is closed, so it belongs elsewhere."""
    inside = next((folder for folder in fence.user_data_folders() if project_root.resolve().is_relative_to(folder.resolve())), None)
    if inside is None:
        return []
    return [f"the project lies inside {inside}, the owner's application data: the lent tools reach its body but nothing "
            "else in that folder. Move the project out of it and run setup again"]


NOT_CHECKED = "not checked: the membrane offers no way to start an arbitrary executable in the container"
EXAM_NOTE = ("the exam container runs long_memory solutions alone; not isolated pauses only long_memory. Fix: run setup again "
             "(deploy_remote.sh setup) so the exam container exists, then check the selftest")


def _recorded_selftest(paths: Paths) -> dict[str, object]:
    try:
        selftest = json.loads(paths.setup_marker.read_text(encoding="utf-8")).get("selftest")
    except (OSError, ValueError, AttributeError):
        return {"note": "setup has not been run in this folder"}
    return selftest if isinstance(selftest, dict) else {"note": "setup recorded no selftest"}


def sandbox_findings(paths: Paths, settings: Settings) -> dict[str, object]:
    """What setup's selftest saw inside the container, and the LAN wall command when the LAN is open."""
    selftest = _recorded_selftest(paths)
    findings: dict[str, object] = {
        "selftest_recorded_at_setup": selftest,
        "starts_in_sandbox": {"python": selftest.get("inside_write_ok"), "git": NOT_CHECKED, "node": NOT_CHECKED},
        "cortex": {"isolated_at_setup": selftest.get("cortex_isolated"), "containers": cortex_identities(make_sandbox(paths, settings))},
        "exam": {"isolated_at_setup": selftest.get("exam_isolated"), "note": EXAM_NOTE},
    }
    if selftest.get("local_network_blocked") is False:
        command = getattr(make_sandbox(paths, settings), "lan_block_command", None)
        findings["lan_wall_command"] = command() if callable(command) else "the membrane does not offer lan_block_command yet"
    return findings


def body_repo(paths: Paths, settings: Settings, sandbox: FullSandbox | None = None, beat: Callable[[], None] | None = None) -> BodyRepo:
    """The body's repository with the owner's storage limits; with a sandbox, its permissions and walk token too.
    Constructing it runs no git (status and doctor read only its quarantine status)."""
    storage = settings.storage
    return BodyRepo(
        find_tool(settings.external.git_exe, "git", paths.root) or "git", paths.body_git, paths.body, beat=beat,
        entry_cap=storage.walk_entry_cap, quarantine_limit_bytes=storage.quarantine_limit_bytes,
        quarantine_limit_entries=storage.quarantine_limit_entries,
        provision=sandbox.provision if sandbox is not None else None, generation=getattr(sandbox, "body_epoch", None),
    )


def quarantine_report(repo: BodyRepo) -> dict[str, object]:
    """Quarantine and graveyard sizes and stuck entries; over the limit, the one command the owner runs."""
    report = repo.quarantine_status()
    if report.get("over_limit"):
        report["owner_command"] = repo.owner_cleanup_command()
    return report


def judge_identity(sandbox: object) -> dict[str, object]:
    """The AppContainer the judge (health, MEASURE checks, exam grading) runs as: its profile name and SID."""
    names = getattr(sandbox, "container_names", None)
    if not callable(names):
        return {"note": "this membrane does not name its containers"}
    return _container_identity(str(names().get("judge", "")))


def cortex_identities(sandbox: object) -> dict[str, object]:
    """The AppContainers cortex code runs as (`cortex` for the live slots, `cortex_test` for a candidate): name and SID."""
    names = getattr(sandbox, "cortex_container_names", None)
    if not callable(names):
        return {"note": "this membrane has no cortex containers"}
    return {kind: _container_identity(str(name)) for kind, name in names().items()}


def _container_identity(name: str) -> dict[str, object]:
    try:
        return {"container": name, "sid": winproc.container_sid(name)}
    except (OSError, SandboxError) as error:
        return {"container": name, "sid": f"unknown until setup provisions it ({error})"}


def _state_report(paths: Paths, settings: Settings, sandbox: object) -> dict[str, object]:
    """What status and doctor both report: judge identity, autostart, quarantine and the World."""
    return {
        "judge": judge_identity(sandbox), "autostart": autostart_state(),
        "quarantine": quarantine_report(body_repo(paths, settings)),
        "world": {"enabled": settings.world.enabled} | world_status(paths, admissible=settings.world.admissible_dialects),
    }


def _tool_folder(key: str, configured: str) -> dict[str, object]:
    found = discover.tool_folder(key, configured)
    return {"path": str(found) if found else None, "exists": found is not None,
            "found_by": "config.json" if configured and found == Path(configured) else "discovery"}


def doctor(paths: Paths, settings: Settings) -> dict[str, object]:
    """What this machine offers. Reads and probes only: changes nothing, and starts only short-lived MCP children
    of its own to ask whether the lent tools answer (core.pores.doctor_report)."""
    external, checks = settings.external, settings.doctor
    timeout = checks.probe_timeout_s
    ports = port_list(checks.crawlrx_ports)
    unfenced = fence.unfenced_matches(paths.root)
    return {
        "root": str(paths.root),
        "python": find_python(external.python_exe, paths.root), "git": find_tool(external.git_exe, "git", paths.root),
        "node": find_tool(external.node_exe, "node", paths.root),
        "model_endpoint": probe_url(settings.model.base_url.rstrip("/") + "/models", timeout),
        "crawlrx_ports": {port: tcp_open(LOOPBACK, port, timeout) for port in ports},
        "ss_chromium_dir": _tool_folder("ss_chromium_dir", checks.ss_chromium_dir),
        "rea_dir": _tool_folder("rea_dir", checks.rea_dir),
        "lent_tools": doctor_report(paths, settings),
        "system_folders": system_folder_list(),
        "user_data_folders": user_data_folder_list(),
        "ollama": probe_url(checks.ollama_url.rstrip("/") + "/api/version", timeout),
        "warnings": [f"{folder} matches a fenced pattern but is not in state/fence.json: add it to fenced_roots by hand"
                     for folder in unfenced] + user_data_warnings(paths.root),
    } | _state_report(paths, settings, make_sandbox(paths, settings)) | sandbox_findings(paths, settings)


def status(paths: Paths, settings: Settings) -> dict[str, object]:
    try:
        live = json.loads(paths.status_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        live = {}
    holder = PidFile(paths.pid_file).holder()
    last = JsonlLog(paths.history, 1).tail(1)
    return {
        "running": holder is not None, "pid": holder["pid"] if holder else None,
        "paused": paths.stop_flag.exists(), "live": live, "last_wake": last[0] if last else None,
    } | _state_report(paths, settings, make_sandbox(paths, settings))
