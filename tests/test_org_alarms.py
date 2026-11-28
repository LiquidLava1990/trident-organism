"""Alarms: each 10b condition opens with what was measured and clears itself when the condition ends."""

from __future__ import annotations

import json
import threading
import time
import unittest

from test_org_driver_fakes import fake_settings, project, write_history

from core.alarms import (
    DRIVER_FLAT, FLAT, QUARANTINE, RESCUE_FILE, RESCUED, RESTARTS, REVERTS, STORE_FULL, UNREACHABLE, MindReach, alarms_text,
    evaluate, open_alarms, quarantine_measure, update_alarm,
)
from core.referee import JsonlLog


class AlarmTests(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = project(self)
        self.paths.state.mkdir(parents=True)
        self.settings = fake_settings(self.paths, alarm_flat_wakes=10)
        self.wake = 0

    def wakes(self, *verdicts: str) -> None:
        rows = []
        for verdict in verdicts:
            self.wake += 1
            label = "BETTER" if verdict == "BETTER" else ""
            rows.append({"wake": self.wake, "verdict": "KEPT" if verdict == "BETTER" else verdict, "label": label, "score_after": "1/2"})
        write_history(self.paths, rows)

    def names(self) -> list[str]:
        return [str(entry["name"]) for entry in open_alarms(self.paths)]

    def test_more_than_half_of_twenty_reverted_opens_and_clears(self) -> None:
        self.settings = fake_settings(self.paths, alarm_flat_wakes=1000)
        self.wakes(*["REVERTED"] * 11, *["KEPT"] * 8)
        self.assertEqual(evaluate(self.paths, self.settings, self.wake), [], "fewer than 20 wakes are not judged")
        self.wakes("FAILED")
        self.assertEqual(evaluate(self.paths, self.settings, self.wake), [REVERTS])
        self.assertIn("12 of the last 20 wakes were reverted or failed", alarms_text(self.paths))
        self.assertEqual(evaluate(self.paths, self.settings, self.wake), [], "an open alarm does not open again")
        self.wakes(*["KEPT"] * 3)
        evaluate(self.paths, self.settings, self.wake)
        self.assertNotIn(REVERTS, self.names())

    def test_flat_run_opens_and_a_better_wake_clears(self) -> None:
        self.wakes(*["KEPT"] * 10)
        self.assertIn(FLAT, evaluate(self.paths, self.settings, self.wake))
        self.assertIn("no BETTER wake and no World level rise in the last 10 wakes", alarms_text(self.paths))
        self.wakes("BETTER")
        evaluate(self.paths, self.settings, self.wake)
        self.assertNotIn(FLAT, self.names())

    def test_a_world_gain_without_a_level_rise_is_not_flat(self) -> None:
        self.wakes(*["KEPT"] * 9)
        self.wake += 1
        write_history(self.paths, [{"wake": self.wake, "verdict": "KEPT", "label": "NEUTRAL", "world_gain": 0.5, "score_after": "1/2"}])
        self.assertNotIn(FLAT, evaluate(self.paths, self.settings, self.wake))

    def test_a_world_level_rise_is_not_flat(self) -> None:
        self.wakes(*["KEPT"] * 10)
        vitals = JsonlLog(self.paths.vitals_log, 1_000_000)
        for level in (3, 3, 4):
            vitals.append({"world_level": level, "size_percent": {}})
        self.assertNotIn(FLAT, evaluate(self.paths, self.settings, self.wake))

    def test_stuck_quarantine_and_full_store(self) -> None:
        waiting = {"entries": 3, "stuck": 0, "bytes": 0, "graveyard": {"entries": 1, "stuck": 0, "bytes": 0}, "over_limit": False}
        self.assertIsNone(quarantine_measure(waiting), "entries waiting their turn are normal")
        stuck = waiting | {"stuck": 1, "bytes": 500, "graveyard": {"stuck": 1, "bytes": 20}, "over_limit": True}
        JsonlLog(self.paths.vitals_log, 1_000_000).append({"size_percent": {"memory": 93.5, "self": 10.0}})
        opened = evaluate(self.paths, self.settings, 1, {QUARANTINE: quarantine_measure(stuck)})
        self.assertEqual(sorted(opened), [QUARANTINE, STORE_FULL])
        self.assertIn("memory at 93.5% of its budget", alarms_text(self.paths))
        self.assertIn("2 entries in quarantine or graveyard could not be deleted (520 bytes); over its limit", alarms_text(self.paths))
        JsonlLog(self.paths.vitals_log, 1_000_000).append({"size_percent": {"memory": 40.0}})
        evaluate(self.paths, self.settings, 2, {QUARANTINE: quarantine_measure(waiting)})
        self.assertEqual(self.names(), [])

    def test_a_rescue_opens_an_alarm_for_a_day_naming_what_was_left(self) -> None:
        record = {"time": time.time(), "measured": "the body was rescued; left behind: downloads (a link)"}
        (self.paths.state / RESCUE_FILE).write_text(json.dumps(record), encoding="utf-8")
        self.assertEqual(evaluate(self.paths, self.settings, 1), [RESCUED])
        self.assertIn("left behind: downloads (a link)", alarms_text(self.paths))
        (self.paths.state / RESCUE_FILE).write_text(json.dumps(record | {"time": time.time() - 2 * 86400}), encoding="utf-8")
        evaluate(self.paths, self.settings, 2)
        self.assertEqual(self.names(), [])

    def test_more_than_three_restarts_in_an_hour(self) -> None:
        log = self.paths.logs / "start.log"
        log.parent.mkdir(parents=True)
        now, old = time.strftime("%Y-%m-%d %H:%M:%S"), time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(time.time() - 7200))
        lines = [f"{old} runner ended with exit code 1 after 4 s; restarting in 5 s"] * 5
        lines += [f"{now} runner ended with exit code 1 after 4 s; restarting in 5 s"] * 3
        log.write_text("\n".join(lines) + "\n", encoding="utf-8")
        self.assertNotIn(RESTARTS, evaluate(self.paths, self.settings, 1))
        log.write_text(log.read_text(encoding="utf-8") + f"{now} runner pid 9 is hung\n{now} runner ended with exit code -1 after 9 s; restarting in 10 s\n", encoding="utf-8")
        self.assertIn(RESTARTS, evaluate(self.paths, self.settings, 2))
        self.assertIn("4 times in the last hour", alarms_text(self.paths))

    def test_unreachable_mind_opens_after_an_hour_and_clears_on_an_answer(self) -> None:
        clock = {"now": 1000.0}
        reach = MindReach(self.paths, clock=lambda: clock["now"])
        reach.record(False)
        self.assertEqual(self.names(), [])
        clock["now"] += 3601
        reach.record(False)
        self.assertEqual(self.names(), [UNREACHABLE])
        self.assertIn("has not answered for 60 minutes", alarms_text(self.paths))
        reach.record(True)
        self.assertEqual(self.names(), [])

    def test_conditions_measured_elsewhere_open_and_clear(self) -> None:
        self.assertEqual(evaluate(self.paths, self.settings, 3, {DRIVER_FLAT: "three flat directions"}), [DRIVER_FLAT])
        since = open_alarms(self.paths)[0]["since"]
        evaluate(self.paths, self.settings, 4, {DRIVER_FLAT: "three flat directions, still"})
        self.assertEqual(open_alarms(self.paths)[0]["since"], since, "a held alarm keeps the time it opened")
        evaluate(self.paths, self.settings, 5, {DRIVER_FLAT: None})
        self.assertEqual(alarms_text(self.paths), "")

    def test_alarms_written_from_many_threads_are_all_kept(self) -> None:
        """One lock guards the read-modify-write of state/alarms.json, so threads never lose each other's alarms."""
        names = [f"alarm_{index}" for index in range(24)]
        threads = [threading.Thread(target=update_alarm, args=(self.paths, name, "measured")) for name in names]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(self.names()), sorted(names))

    def test_a_corrupt_alarm_file_reads_as_no_alarms(self) -> None:
        (self.paths.state / "alarms.json").write_text("{not json", encoding="utf-8")
        self.assertEqual(open_alarms(self.paths), [])
        self.assertEqual(evaluate(self.paths, self.settings, 1, {DRIVER_FLAT: "x"}), [DRIVER_FLAT])


if __name__ == "__main__":
    unittest.main()
