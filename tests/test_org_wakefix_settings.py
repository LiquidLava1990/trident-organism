"""Owner options: the Limits group (owner 2026-11-23), every config value as a validated option,
reset to default, and the limits reaching the budget checks and the sandbox from the next wake."""

from __future__ import annotations

import dataclasses
import json
import unittest

from org_helpers import ScriptedClient, fast_settings, make_project, make_runner, temp_dir, tool

from core.errors import OptionError
from core.install import SandboxLimitSource
from core.settings import (
    OPTION_GROUPS, OPTION_SPECS, Settings, apply_options, current_options, load_settings, read_options, reset_option,
    validate_options, write_options,
)
from core.wake import wake_once

LIMITS = {
    "job_limit_mb": (1024, 24576, 5120),
    "process_limit_mb": (512, 24576, 2048),
    "memory_gb": (5, 400, 50),
    "downloads_gb": (1, 100, 5),
    "prune_at_percent": (20, 90, 50),
    "selfapply_max_per_day": (1, 24, 6),  # P-41 D3: the owner's limits on the organism changing its own cortex
    "selfapply_watch_wakes": (3, 20, 5),
    "selfapply_suite_ram_mb": (512, 24576, 2048),
}


def config_fields(settings: Settings) -> set[tuple[str, str]]:
    return {(section.name, field.name) for section in dataclasses.fields(settings)
            for field in dataclasses.fields(getattr(settings, section.name))}


class LimitsOptionTests(unittest.TestCase):
    def test_limit_ranges_and_defaults(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        defaults = current_options(load_settings(paths.config_file))
        for name, (low, high, default) in LIMITS.items():
            self.assertEqual(defaults[name], default, name)
            self.assertEqual(validate_options({name: low})[name], low)
            for bad in (low - 1, high + 1, "10", True):
                with self.assertRaises(OptionError, msg=f"{name}={bad!r}"):
                    validate_options({name: bad})

    def test_gigabytes_reach_the_byte_budgets(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        settings = apply_options(load_settings(paths.config_file), {"memory_gb": 7, "downloads_gb": 2, "job_limit_mb": 4096})
        self.assertEqual(settings.budgets.memory_bytes, 7_000_000_000)
        self.assertEqual(settings.budgets.downloads_bytes, 2_000_000_000)
        self.assertEqual(settings.ram.job_limit_mb, 4096)

    def test_process_limit_cannot_pass_the_total(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        paths.state.mkdir()
        base = load_settings(paths.config_file)
        with self.assertRaises(OptionError) as caught:
            write_options(paths.options, {"process_limit_mb": 6000}, base)
        self.assertIn("total", str(caught.exception))
        write_options(paths.options, {"job_limit_mb": 8192, "process_limit_mb": 6000}, base)
        with self.assertRaises(OptionError):
            write_options(paths.options, {"job_limit_mb": 4096}, base)

    def test_reset_returns_an_option_to_its_default(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        paths.state.mkdir()
        write_options(paths.options, {"memory_gb": 9, "max_lanes": 3})
        self.assertEqual(reset_option(paths.options, "memory_gb"), {"max_lanes": 3})
        self.assertEqual(read_options(paths.options), {"max_lanes": 3})
        with self.assertRaises(OptionError):
            reset_option(paths.options, "nonsense")


class RegistryCoverageTests(unittest.TestCase):
    def test_every_config_value_is_an_option_in_a_group(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        settings = load_settings(paths.config_file)
        covered = {(spec.section, spec.key) for spec in OPTION_SPECS.values()}
        self.assertEqual(config_fields(settings) - covered, set())
        for name, spec in OPTION_SPECS.items():
            self.assertIn(spec.group, OPTION_GROUPS, name)
            self.assertTrue(spec.meaning and spec.label, name)

    def test_every_default_is_valid_for_its_own_option(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        defaults = current_options(load_settings(paths.config_file))
        self.assertEqual(validate_options(defaults), defaults)

    def test_dashboard_host_must_be_loopback(self) -> None:
        for bad in ("0.0.0.0", "10.0.0.5", "example.com", ""):
            with self.assertRaises(OptionError, msg=bad):
                validate_options({"dashboard_host": bad})
        self.assertEqual(validate_options({"dashboard_host": "127.0.0.1"})["dashboard_host"], "127.0.0.1")


class LimitsApplyNextWakeTests(unittest.TestCase):
    def test_a_lower_memory_budget_refuses_writes_from_the_next_wake(self) -> None:
        client = ScriptedClient([tool("write_file", path="memory/store/big.bin", content="x" * 150_000), tool("finish", did="d", expect="e", next="n")])
        runner = make_runner(self, client, settings_sections={"budgets": {"memory_bytes": 100_000}})
        runner._base = dataclasses.replace(runner._base, budgets=dataclasses.replace(runner._base.budgets, memory_bytes=10**12))
        write_options(runner.paths.options, {"memory_gb": 5})
        runner.refresh_settings()
        self.assertEqual(runner.org.settings.budgets.memory_bytes, 5_000_000_000)
        wake_once(runner.org, 1)
        self.assertTrue((runner.paths.body / "memory" / "store" / "big.bin").is_file())

    def test_sandbox_limits_follow_the_options_after_refresh(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        paths.state.mkdir()
        source = SandboxLimitSource(fast_settings(paths))
        self.assertEqual(source().job_limit_mb, 5120)
        source.settings = apply_options(fast_settings(paths), {"job_limit_mb": 3072, "process_limit_mb": 1024})
        limits = source()
        self.assertEqual((limits.job_limit_mb, limits.process_limit_mb), (3072, 1024))

    def test_runner_refresh_moves_the_sandbox_limits(self) -> None:
        paths_holder = make_runner(self, ScriptedClient())
        source = SandboxLimitSource(paths_holder.org.settings)
        paths_holder.limit_source = source
        write_options(paths_holder.paths.options, {"job_limit_mb": 2048, "process_limit_mb": 1024})
        paths_holder.refresh_settings()
        self.assertEqual(source().job_limit_mb, 2048)
        self.assertEqual(json.loads(paths_holder.paths.options.read_text(encoding="utf-8"))["job_limit_mb"], 2048)


if __name__ == "__main__":
    unittest.main()
