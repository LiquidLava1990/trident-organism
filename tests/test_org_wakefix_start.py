"""start.ps1 and stop.ps1 (B6, DESIGN.md section 10b watchdog): restart on every exit code except 0 and 3
with a capped backoff, restart a hung runner whose heartbeat went stale, and stop.ps1 leaving no stale
SHUTDOWN marker. The supervisor functions are dot-sourced; children are small python processes."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import unittest
from pathlib import Path

from org_helpers import PROJECT, temp_dir

from core.install import process_creation_time

POWERSHELL = shutil.which("powershell") or "powershell.exe"


def run_powershell(script: str, cwd: Path, timeout_s: float = 120) -> subprocess.CompletedProcess[str]:
    return subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                          capture_output=True, text=True, cwd=cwd, timeout=timeout_s)


def ps_quote(value: object) -> str:
    return "'" + str(value).replace("'", "''") + "'"


class RestartDecisionTests(unittest.TestCase):
    def decide(self, code: int, ran_s: float, previous: float) -> float:
        script = f". {ps_quote(PROJECT / 'start.ps1')}; Get-RestartDelay -ExitCode {code} -RanSeconds {ran_s} -PreviousDelay {previous}"
        completed = run_powershell(script, PROJECT)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return float(completed.stdout.strip())

    def test_clean_and_owner_exits_end_the_loop(self) -> None:
        self.assertEqual(self.decide(0, 5, 0), -1)
        self.assertEqual(self.decide(3, 5, 0), -1)

    def test_any_other_exit_restarts_with_a_capped_backoff(self) -> None:
        self.assertEqual(self.decide(1, 5, 0), 5)
        self.assertEqual(self.decide(2, 5, 5), 10)
        self.assertEqual(self.decide(75, 5, 160), 300)
        self.assertEqual(self.decide(-1, 5, 300), 300)

    def test_ten_healthy_minutes_reset_the_backoff(self) -> None:
        self.assertEqual(self.decide(1, 601, 300), 5)


class SupervisorTests(unittest.TestCase):
    """Invoke-Supervisor with fake children, a recorded sleep and an injected heartbeat file."""

    def supervise(self, codes: list[int], heartbeat_age_min: float | None = None, durations: list[float] | None = None,
                  stale_minutes: float = 5) -> tuple[list[str], list[int], str]:
        folder = temp_dir(self)
        log_file = folder / "start.log"
        heartbeat = folder / "heartbeat"
        if heartbeat_age_min is not None:
            heartbeat.write_text("x", encoding="utf-8")
            old = time.time() - heartbeat_age_min * 60
            os.utime(heartbeat, (old, old))
        queue = ",".join(str(code) for code in codes)
        seconds = ",".join(str(value) for value in (durations or [0] * len(codes)))
        script = (
            f". {ps_quote(PROJECT / 'start.ps1')}; $codes = [System.Collections.Queue]::new(@({queue})); $durations = [System.Collections.Queue]::new(@({seconds})); $slept = [System.Collections.ArrayList]::new(); "
            f"$child = {{ $code = $codes.Dequeue(); $wait = $durations.Dequeue(); Start-Process -FilePath {ps_quote(sys.executable)} "
            f"-ArgumentList @('-c', ('\"import sys, time; time.sleep(' + $wait + '); sys.exit(' + $code + ')\"')) -PassThru -WindowStyle Hidden }}; "
            f"$final = Invoke-Supervisor -StartChild $child -Sleep {{ param($s) [void]$slept.Add($s) }} -LogFile {ps_quote(log_file)} "
            f"-HeartbeatFile {ps_quote(heartbeat)} -StaleMinutes {{ {stale_minutes} }} -PollMilliseconds 200; "
            "Write-Output ('SLEPT ' + ($slept -join ',')); Write-Output ('FINAL ' + $final)"
        )
        completed = run_powershell(script, folder)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        lines = completed.stdout.splitlines()
        slept = next(line for line in lines if line.startswith("SLEPT")).removeprefix("SLEPT ").strip()
        final = int(next(line for line in lines if line.startswith("FINAL")).split()[1])
        return [item for item in slept.split(",") if item], [final], log_file.read_text(encoding="utf-8") if log_file.exists() else ""

    def test_crashes_are_restarted_with_backoff_until_a_clean_exit(self) -> None:
        slept, final, log_text = self.supervise([1, 2, 75, 0])
        self.assertEqual(slept, ["5", "10", "20"])
        self.assertEqual(final, [0])
        for code in ("exit code 1", "exit code 2", "exit code 75"):
            self.assertIn(code, log_text)

    def test_owner_shutdown_code_is_not_restarted(self) -> None:
        slept, final, _ = self.supervise([3, 0])
        self.assertEqual((slept, final), ([], [3]))

    def test_a_stale_heartbeat_ends_the_child_and_restarts_it(self) -> None:
        started = time.monotonic()
        slept, final, log_text = self.supervise([0, 0], heartbeat_age_min=30, durations=[60, 0], stale_minutes=0.02)
        self.assertLess(time.monotonic() - started, 50, "the hung child was not ended")
        self.assertEqual((slept, final), (["5"], [0]))
        self.assertIn("heartbeat", log_text)

    def test_an_old_heartbeat_from_before_the_start_gets_a_grace_period(self) -> None:
        slept, final, _ = self.supervise([0], heartbeat_age_min=30, durations=[1], stale_minutes=5)
        self.assertEqual((slept, final), ([], [0]))


class StopScriptTests(unittest.TestCase):
    def project(self) -> Path:
        root = temp_dir(self) / "proj with space"
        root.mkdir()
        shutil.copyfile(PROJECT / "stop.ps1", root / "stop.ps1")
        (root / "state").mkdir()
        return root

    def stop(self, root: Path) -> subprocess.CompletedProcess[str]:
        return subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(root / "stop.ps1")],
                              capture_output=True, text=True, timeout=60)

    def test_no_runner_means_no_marker_left_behind(self) -> None:
        root = self.project()
        (root / "state" / "SHUTDOWN").write_text("stale", encoding="utf-8")
        completed = self.stop(root)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertFalse((root / "state" / "SHUTDOWN").exists())
        self.assertIn("No runner", completed.stdout)

    def test_a_running_runner_gets_the_marker(self) -> None:
        root = self.project()
        pid = os.getpid()
        (root / "state" / "runner.pid").write_text(json.dumps({"pid": pid, "created": process_creation_time(pid)}), encoding="utf-8")
        completed = self.stop(root)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertTrue((root / "state" / "SHUTDOWN").is_file())


if __name__ == "__main__":
    unittest.main()
