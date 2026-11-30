"""P-57 N2 wiring: a wake plan leaves purpose out of the play rule while the owner is quiet (DriveBook.unfed)."""

from __future__ import annotations

import unittest

from org_helpers import ScriptedClient, make_runner

from core.vitals import read_state, write_state
from core.wake import wake_once

QUIET_DRIVES = {"hunger": 0.0, "curiosity": 0.0, "mastery": 0.0, "boredom": 0.0, "purpose": 0.95}


class PlayWiringTests(unittest.TestCase):
    def test_a_quiet_owner_and_low_other_drives_give_a_play_wake(self) -> None:
        runner = make_runner(self, ScriptedClient())
        wake_once(runner.org, 1)  # the birth reflex
        drives_file = runner.paths.state / "drives.json"
        data = read_state(drives_file)
        data.update(levels=QUIET_DRIVES, owner_quiet_wakes=50)
        write_state(drives_file, data)
        wake_once(runner.org, 2)
        row = runner.org.journal.history.tail(1)[0]
        self.assertEqual(row.get("loop"), "play", row)


if __name__ == "__main__":
    unittest.main()
