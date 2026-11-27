"""start.ps1 reads the owner's options (Get-OwnerOption: a valid value in state/options.json wins) and opens the
dashboard through `runner.py open`, never at its bare address (core.owner_key)."""

from __future__ import annotations

import json
import shutil
import subprocess
import unittest
from pathlib import Path

from test_org_integrity_helpers import PROJECT, clean_temp_dir

POWERSHELL = shutil.which("powershell") or "powershell.exe"
CONFIG_PORT = 18777
CONFIG_MINUTES = 20
OWNER_PORT = f"Get-OwnerOption -Root {{root}} -Name 'dashboard_port' -Default {CONFIG_PORT} -Minimum 1024 -Maximum 65535"
STALE_MINUTES = "Get-StaleMinutes -Root {root} -Config $config"


def _quote(value: object) -> str:
    return "'" + str(value).replace("'", "''") + "'"


class OwnerOptionTests(unittest.TestCase):
    def port(self, options: object | None, call: str = OWNER_PORT) -> str:
        """call's answer (default: the owner's dashboard_port, read as start.ps1 reads every option) for a project
        whose state/options.json holds options (a str is written as it is)."""
        root = clean_temp_dir(self, "start_")
        (root / "state").mkdir()
        if options is not None:
            text = options if isinstance(options, str) else json.dumps(options)
            (root / "state" / "options.json").write_text(text, encoding="utf-8")
        script = (
            f". {_quote(PROJECT / 'start.ps1')}; $config = '{{\"dashboard\": {{\"port\": {CONFIG_PORT}}}, \"wake\": {{\"watchdog_stale_minutes\": {CONFIG_MINUTES}}}}}' | ConvertFrom-Json; "
            + call.format(root=_quote(root))
        )
        completed = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                                   capture_output=True, text=True, cwd=root, timeout=120)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return completed.stdout.strip()

    def test_the_owner_option_wins(self) -> None:
        self.assertEqual(self.port({"dashboard_port": 8123}), "8123")

    def test_config_port_without_options(self) -> None:
        self.assertEqual(self.port(None), str(CONFIG_PORT))
        self.assertEqual(self.port({"other": 1}), str(CONFIG_PORT))

    def test_an_invalid_option_falls_back_to_config(self) -> None:
        for bad in (80, 70000, "8123", True):
            with self.subTest(bad=bad):
                self.assertEqual(self.port({"dashboard_port": bad}), str(CONFIG_PORT))

    def test_a_corrupt_options_file_falls_back_to_config(self) -> None:
        self.assertEqual(self.port("{not json"), str(CONFIG_PORT))

    def test_the_watchdog_option_shares_the_same_reader(self) -> None:
        self.assertEqual(self.port({"watchdog_stale_minutes": 30}, call=STALE_MINUTES), "30")
        self.assertEqual(self.port({"watchdog_stale_minutes": 500}, call=STALE_MINUTES), str(CONFIG_MINUTES))

    def test_the_automatic_open_waits_for_no_page_and_a_running_organism_opens_one(self) -> None:
        text = Path(PROJECT / "start.ps1").read_text(encoding="utf-8")
        opener = next(line for line in text.splitlines() if line.startswith("$openDashboard"))
        self.assertIn("Open-Dashboard", opener)
        self.assertIn("-IfNone", opener)
        running = next(line for line in text.splitlines() if line.startswith("if (Test-RunnerRunning"))
        self.assertIn("Open-Dashboard", running)
        self.assertNotIn("-IfNone", running)
        self.assertNotIn("http://", text)
        self.assertNotIn("Get-DashboardPort", text)

    def test_open_dashboard_runs_the_runner_open_command(self) -> None:
        script = (f". {_quote(PROJECT / 'start.ps1')}; function Start-Process {{ param($FilePath, $ArgumentList) "
                  "Write-Output ($ArgumentList -join ' ') }; Open-Dashboard -Python 'py' -Runner 'r.py' -Root '.' -IfNone; "
                  "Open-Dashboard -Python 'py' -Runner 'r.py' -Root '.'")
        completed = subprocess.run([POWERSHELL, "-NoProfile", "-ExecutionPolicy", "Bypass", "-Command", script],
                                   capture_output=True, text=True, timeout=120)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(completed.stdout.splitlines()[:2], ['"r.py" open --if-none', '"r.py" open'])


if __name__ == "__main__":
    unittest.main()
