"""P-53 the archive of stepping stones: kept bodies ranked by gain per energy, survive the history cap, restart from one."""

from __future__ import annotations

import json
import subprocess
import unittest
from unittest import mock

from test_org_driver_fakes import fake_settings, make_org
from test_org_integrity_helpers import clean_temp_dir, make_junction

from core import snapshot
from core.driver import INTERVENTIONS, Books, Intervention, Interventions
from core.errors import ToolRefused
from core.referee import HealthResult, Score, judge
from core.settings import OPTION_SPECS
from core.snapshot import BodyRepo, protected_digests, resolve_git
from core.stones import MAX_STONES, StoneError, Stones


class StoneTests(unittest.TestCase):
    def setUp(self) -> None:
        root = clean_temp_dir(self)
        self.body = root / "body"
        self.body.mkdir()
        self.git = root / "state" / "body.git"
        self.repo = BodyRepo(resolve_git("git"), self.git, self.body)
        self.repo.init()
        self.registry = root / "state" / "registry.json"
        self.notes: list[str] = []
        self.baseline = Score()
        self.quiets: list[int] = []
        self.stones = Stones(self.repo, root / "state" / "stones.json", self.body, self.registry,
                             revert=self.repo.revert_to_good, note=self.notes.append,
                             rescore=self.rescore, quiet=lambda: self.quiets.append(1))

    def rescore(self) -> None:
        carried = (self.body / "MEASURE" / "a.py").is_file()
        self.baseline = Score({"a.py": False} if carried else {})

    def keep(self, wake: int, text: str, value: float = 1.0) -> str:
        (self.body / "f.txt").write_text(text, encoding="utf-8")
        self.repo.commit_all(f"wake {wake}")
        self.repo.mark_good()
        self.stones.record(wake, True, value, 1.0)
        return self.repo.head()

    def test_stones_survive_the_history_cap(self) -> None:
        old = self.keep(1, "one")
        for wake in range(2, 8):
            self.keep(wake, f"v{wake}")
        original, snapshot.PRUNE_SLACK = snapshot.PRUNE_SLACK, 0
        self.addCleanup(setattr, snapshot, "PRUNE_SLACK", original)
        self.assertTrue(self.repo.prune_history(2))
        subprocess.run([resolve_git("git"), "--git-dir", str(self.git), "cat-file", "-e", old], check=True)

    def test_at_most_sixteen_the_lowest_dropped(self) -> None:
        for wake in range(1, MAX_STONES + 3):
            self.keep(wake, f"v{wake}", value=float(wake))
        rows = json.loads((self.git.parent / "stones.json").read_text(encoding="utf-8"))["stones"]
        self.assertEqual(len(rows), MAX_STONES)
        self.assertEqual(min(row["wake"] for row in rows), 3)

    def test_restart_makes_the_stone_the_body_and_keeps_every_check(self) -> None:
        stone = self.keep(1, "stone")
        self.keep(2, "later", 9.0)
        self.stones.record(3, False, 0.0, 1.0)
        (self.body / "MEASURE").mkdir()
        (self.body / "MEASURE" / "a.py").write_text("print(1)", encoding="utf-8")
        (self.body / "memory").mkdir()
        (self.body / "memory" / "journal.md").write_text("entries", encoding="utf-8")
        self.repo.commit_all("checks")
        self.repo.mark_good()
        (self.body / "inbox").mkdir()
        (self.body / "inbox" / "m.txt").write_text("mail", encoding="utf-8")
        self.registry.write_text(json.dumps({"a.py": "x"}), encoding="utf-8")
        said = self.stones.restart(5, "flat")
        self.assertEqual((self.body / "f.txt").read_text(encoding="utf-8"), "stone")
        self.assertTrue((self.body / "MEASURE" / "a.py").is_file())
        self.assertEqual((self.body / "memory" / "journal.md").read_text(encoding="utf-8"), "entries")
        self.assertTrue((self.body / "inbox" / "m.txt").is_file())
        self.assertIn(stone[:12], said)
        self.assertEqual(len(self.notes), 1)
        self.assertEqual(self.repo.head(), self.repo.good_commit())

    def test_lessons_written_after_the_stone_survive_a_restart(self) -> None:
        """P-57 F6: hunger was fed and digestion credited for every lesson a kept wake wrote; a restart keeps them."""
        (self.body / "memory").mkdir()
        (self.body / "memory" / "lessons.md").write_text("- old lesson\n", encoding="utf-8")
        self.keep(1, "stone")
        (self.body / "memory" / "lessons.md").write_text("- old lesson\n- learned after the stone\n", encoding="utf-8")
        self.keep(2, "later", 9.0)
        self.stones.restart(5, "flat")
        self.assertEqual((self.body / "f.txt").read_text(encoding="utf-8"), "stone")
        self.assertEqual((self.body / "memory" / "lessons.md").read_text(encoding="utf-8"),
                         "- old lesson\n- learned after the stone\n")

    def test_the_stone_with_the_best_descendants_wins_and_none_is_an_error(self) -> None:
        first = self.keep(1, "a", 0.1)
        with self.assertRaises(StoneError):
            self.stones.restart(1, "flat")
        self.keep(2, "b", 3.0)
        self.keep(3, "c", 0.1)
        self.keep(4, "d", 0.0)
        self.assertIn(first[:12], self.stones.restart(7, "flat"))

    def test_a_restart_waits_ten_wakes_after_the_last_one(self) -> None:
        self.keep(1, "a")
        self.keep(2, "b")
        self.stones.restart(5, "flat")
        with self.assertRaises(StoneError):
            self.stones.restart(14, "driver")
        self.assertIn("became the body", self.stones.restart(15, "driver"))

    def test_a_carried_check_failing_in_the_stone_is_no_regression(self) -> None:
        self.keep(1, "a")
        self.keep(2, "b")
        (self.body / "MEASURE").mkdir()
        (self.body / "MEASURE" / "a.py").write_text("needs a file", encoding="utf-8")
        self.repo.commit_all("check")
        self.repo.mark_good()
        self.registry.write_text(json.dumps({"a.py": "x"}), encoding="utf-8")
        self.stones.restart(5, "flat")
        self.assertEqual(self.baseline.failing(), ["a.py"])
        verdict = judge(self.baseline, Score({"a.py": False}), [], HealthResult(True, ""), changed=True)
        self.assertNotEqual(verdict.outcome, "REVERTED")

    def test_owner_edits_to_objective_and_seeds_survive_a_restart(self) -> None:
        (self.body / "seeds").mkdir()
        (self.body / "seeds" / "old.md").write_text("old", encoding="utf-8")
        (self.body / "OBJECTIVE.md").write_text("first", encoding="utf-8")
        self.keep(1, "a")
        self.keep(2, "b", 9.0)
        (self.body / "seeds" / "old.md").unlink()
        (self.body / "seeds" / "new.md").write_text("new", encoding="utf-8")
        (self.body / "OBJECTIVE.md").write_text("edited by the owner", encoding="utf-8")
        self.repo.commit_all("owner")
        self.repo.mark_good()
        before = protected_digests(self.body)
        self.stones.restart(5, "flat")
        self.assertEqual(protected_digests(self.body), before)
        self.assertEqual((self.body / "OBJECTIVE.md").read_text(encoding="utf-8"), "edited by the owner")

    def test_links_out_of_the_body_are_not_followed(self) -> None:
        self.keep(1, "a")
        self.keep(2, "b", 9.0)
        outside = self.body.parent / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("key", encoding="utf-8")
        (outside / "a.py").write_text("print(1)", encoding="utf-8")
        make_junction(self.body / "seeds", outside)
        make_junction(self.body / "MEASURE", outside)
        self.registry.write_text(json.dumps({"a.py": "x"}), encoding="utf-8")
        self.stones.restart(5, "flat")
        self.assertEqual(sorted(path.name for path in outside.iterdir()), ["a.py", "secret.txt"])
        self.assertEqual((outside / "secret.txt").read_text(encoding="utf-8"), "key")
        self.assertFalse((self.body / "MEASURE" / "a.py").exists())
        self.assertFalse((self.body / "seeds" / "secret.txt").exists())
        self.assertTrue(self.quiets)

    def test_a_refused_write_leaves_the_body_and_last_good_as_they_were(self) -> None:
        self.keep(1, "a")
        self.keep(2, "b", 9.0)
        (self.body / "MEASURE").mkdir()
        (self.body / "MEASURE" / "a.py").write_text("print(1)", encoding="utf-8")
        self.repo.commit_all("check")
        self.repo.mark_good()
        self.registry.write_text(json.dumps({"a.py": "x"}), encoding="utf-8")
        before = self.repo.good_commit()
        with mock.patch("core.stones.write_inside", side_effect=ToolRefused("no")):
            with self.assertRaises(StoneError):
                self.stones.restart(5, "flat")
        self.assertEqual((self.repo.good_commit(), self.repo.head()), (before, before))
        self.assertEqual((self.body / "f.txt").read_text(encoding="utf-8"), "b")
        self.assertTrue((self.body / "MEASURE" / "a.py").is_file())
        self.assertEqual(len(self.notes), 1)
        self.assertIn("a.py", self.notes[0])


class WiringTests(unittest.TestCase):
    def test_the_intervention_and_the_owner_switch(self) -> None:
        self.assertIn("restart_from_stone", INTERVENTIONS)
        self.assertIs(OPTION_SPECS["stones"].kind, bool)
        org = make_org(self, None)
        calls: list[str] = []

        class Port:
            def restart(self, wake: int, why: str) -> str:
                calls.append(why)
                return "started"

        item = Intervention("restart_from_stone", {}, "why")
        on = Interventions(Books(), org.paths, org.settings, {}, 1, stones=lambda: Port())  # type: ignore[arg-type]
        self.assertTrue(on.run(item).executed)
        off = Interventions(Books(), org.paths, fake_settings(org.paths, stones=False), {}, 1, stones=lambda: Port())  # type: ignore[arg-type]
        self.assertFalse(off.run(item).executed)
        self.assertEqual(calls, ["why"])


if __name__ == "__main__":
    unittest.main()
