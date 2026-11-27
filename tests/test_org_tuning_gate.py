"""The tune gate is an allow-list: only options named in core.tuning.TUNABLE can be set by the organism or the
Driver. Everything else, a newly added option included, is refused as the owner's."""

from __future__ import annotations

import unittest
from unittest import mock

from org_helpers import fast_settings, make_project, temp_dir

from core import settings as settings_module
from core.settings import OPTION_SPECS, OptionSpec, read_options
from core.tuning import TUNABLE, Tuning, is_tunable

NEVER = ("base_url", "model_name", "context_tokens", "call_timeout_s", "call_deadline_s", "connect_timeout_s", "max_response_bytes", "node_busy_ceiling",
         "busy_floor_lanes", "watchdog_stale_minutes", "max_lanes", "dashboard_port", "dashboard_host", "job_limit_mb",
         "python_exe", "history_rows", "local_notes_chars", "find_extra_ports", "find_connect_ms", "find_workers",
         "find_deadline_s")  # driver_every left this list on 2026-11-23: the Driver's cadence is dynamic


class TuneGateTests(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_project(temp_dir(self) / "proj")
        self.paths.state.mkdir()
        settings = fast_settings(self.paths)
        self.tuning = Tuning(self.paths, lambda: settings)

    def test_base_url_is_refused_for_the_organism_and_the_driver(self) -> None:
        for who in ("organism", "driver"):
            message = self.tuning.apply("base_url", "http://10.9.9.9:80/v1", "point the mind elsewhere", who)
            self.assertTrue(message.startswith("REFUSED"), message)
            self.assertIn("owner", message)
        self.assertNotIn("base_url", read_options(self.paths.options))

    def test_every_owner_option_is_refused(self) -> None:
        for name in NEVER:
            self.assertFalse(is_tunable(name), name)
            message = self.tuning.apply(name, 1, "try", "organism")
            self.assertTrue(message.startswith("REFUSED"), name)
            self.assertIn("the owner's", message, name)

    def test_every_tunable_key_is_a_real_option(self) -> None:
        self.assertEqual(set(TUNABLE) - set(OPTION_SPECS), set())
        self.assertTrue(is_tunable("wake_interval_s") and is_tunable("hunger_rate") and is_tunable("temperature"))

    def test_a_new_option_is_not_tunable_until_listed(self) -> None:
        fake = OptionSpec("loops", "max_live", int, 1, 30, label="fake", group="Loops", meaning="a fake new option")
        with mock.patch.dict(settings_module.OPTION_SPECS, {"brand_new_option": fake}):
            self.assertFalse(is_tunable("brand_new_option"))
            message = self.tuning.apply("brand_new_option", 5, "try it", "driver")
        self.assertTrue(message.startswith("REFUSED"), message)
        self.assertIn("the owner's", message)

    def test_a_listed_option_is_set_inside_its_range(self) -> None:
        self.assertIn("set from", self.tuning.apply("temperature", 0.3, "steadier replies", "organism"))
        self.assertEqual(read_options(self.paths.options)["temperature"], 0.3)
        self.assertTrue(self.tuning.apply("temperature", 9, "too hot", "organism").startswith("REFUSED"))


if __name__ == "__main__":
    unittest.main()
