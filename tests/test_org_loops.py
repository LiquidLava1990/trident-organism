"""Dynamic loops (DESIGN.md 6b): gain, Thompson selection by yield and appetite, floor, dormancy, triggers,
body-written loops, the live cap, steering by the Driver, and state on disk."""

from __future__ import annotations

import dataclasses
import json
import random
import unittest

from org_cortex_helpers import seed_host
from org_dynamics_helpers import Project, outcome

from core.loops import LoopBook, LoopError, gain, parse_trigger, trigger_holds
from core.settings import WorldSettings

DRIVES = {"hunger": 0.5, "curiosity": 0.5, "mastery": 0.5, "boredom": 0.5, "purpose": 0.5}
WORLD_OFF = {"enabled": False}  # the shipped config turns the World on; these tests are about the other loops
INVENT = {"name": "invent", "purpose": "invent new tools", "instruction": "Invent one new tool and prove it.", "feeds": "curiosity"}


def run(book: LoopBook, wakes: int, verdicts: dict[str, str], start: int = 1, drives: dict[str, float] | None = None) -> list[str]:
    """Choose and record `wakes` loop wakes; each loop's verdict is fixed by verdicts (default NEUTRAL)."""
    chosen = []
    for wake in range(start, start + wakes):
        choice = book.choose(drives or DRIVES, False, host=seed_host())
        chosen.append(choice.name)
        book.record(outcome(wake, choice.name, verdicts.get(choice.name, "NEUTRAL")))
    return chosen


class GainTests(unittest.TestCase):
    def test_the_one_gain_source(self) -> None:
        self.assertEqual(gain(outcome(1, verdict="BETTER")), 1.0)
        self.assertEqual(gain(outcome(1, verdict="NEUTRAL")), 0.0)
        self.assertEqual(gain(outcome(1, verdict="IDLE")), -0.25)
        self.assertEqual(gain(outcome(1, "play", verdict="IDLE")), 0.0)
        self.assertEqual(gain(outcome(1, verdict="REVERTED")), -1.0)
        self.assertEqual(gain(outcome(1, verdict="FAILED")), -1.0)
        self.assertEqual(gain(outcome(1, "exam", verdict="NEUTRAL", world_level_before=3, world_level_after=5)), 6.0)


class SelectionTests(unittest.TestCase):
    def book(self, **loops: object) -> tuple[Project, LoopBook]:
        project = Project(self, loops=loops, world=WORLD_OFF) if loops else Project(self, world=WORLD_OFF)
        return project, LoopBook(project.paths, project.current, random.Random(11))

    def test_shares_shift_toward_the_loop_that_gains(self) -> None:
        _, book = self.book(dormant_after=200)
        chosen = run(book, 150, {"improve": "BETTER"})
        self.assertGreater(chosen[75:].count("improve"), 50, chosen)
        shares = {row["name"]: row["share"] for row in book.status()}
        self.assertEqual(max(shares, key=shares.get), "improve")  # type: ignore[arg-type]

    def test_appetite_multiplies_yield(self) -> None:
        _, book = self.book(dormant_after=200)
        hungry = {"hunger": 1.0, "curiosity": 0.0, "mastery": 0.0, "boredom": 0.0, "purpose": 0.3}
        chosen = run(book, 40, {}, drives=hungry)
        self.assertGreater(chosen.count("study"), 20, chosen)

    def test_floor_gives_every_live_loop_a_wake(self) -> None:
        _, book = self.book(floor_every=6, dormant_after=200)
        chosen = run(book, 60, {"improve": "BETTER"})
        for window in range(0, 54, 6):
            for loop in ("improve", "explore", "study"):
                self.assertIn(loop, chosen[window:window + 12], (loop, window, chosen))

    def test_a_gainless_loop_goes_dormant_is_told_and_is_still_tried(self) -> None:
        _, book = self.book(dormant_after=3, dormant_every=10, floor_every=4)
        chosen = run(book, 40, {"improve": "BETTER", "study": "BETTER"})
        states = {row["name"]: row["state"] for row in book.status()}
        self.assertEqual(states["explore"], "dormant")
        self.assertTrue(any("explore went dormant" in notice for notice in book.take_notices()))
        self.assertEqual(book.take_notices(), [])  # news is shown once
        first_dormant = [index for index, name in enumerate(chosen) if name == "explore"][2]
        self.assertIn("explore", chosen[first_dormant + 1:], "a dormant loop still gets its trial")

    def test_a_dormant_loop_that_gains_on_its_trial_is_live_again(self) -> None:
        _, book = self.book(dormant_after=2)
        book.set_state("explore", "dormant", "test", "driver")
        book.record(outcome(1, "explore", "BETTER"))
        self.assertEqual({row["name"]: row["state"] for row in book.status()}["explore"], "live")

    def test_stagnation_spreads_wakes_to_the_neglected(self) -> None:
        _, book = self.book(stagnant_spread=1.0, dormant_after=200)
        run(book, 20, {"improve": "BETTER"})
        picks = [book.choose(DRIVES, True, host=seed_host()).name for _ in range(3)]
        self.assertEqual(len(set(picks)), 3, picks)

    def test_play_only_when_every_drive_is_low(self) -> None:
        _, book = self.book()
        quiet = dict.fromkeys(DRIVES, 0.1)
        self.assertEqual(book.choose(quiet, False, host=seed_host()).name, "play")
        self.assertNotEqual(book.choose(DRIVES, False, host=seed_host()).name, "play")

    def test_exam_runs_on_its_trigger_only_with_the_world_on(self) -> None:
        project, book = self.book()
        signals = {"kept_since_exam": 5, "exam_every": 5}
        self.assertNotEqual(book.choose(DRIVES, False, signals, host=seed_host()).name, "exam")
        project.settings = dataclasses.replace(project.settings, world=WorldSettings(enabled=True, reserved_every=4))
        self.assertEqual(book.choose(DRIVES, False, signals, host=seed_host()).name, "exam")
        self.assertNotEqual(book.choose(DRIVES, False, {"kept_since_exam": 1, "exam_every": 5}, host=seed_host()).name, "exam")

    def test_state_survives_a_new_book(self) -> None:
        project, book = self.book()
        run(book, 10, {"improve": "BETTER"})
        again = LoopBook(project.paths, project.current, random.Random(1))
        self.assertEqual(again.status(), book.status())
        ledger = (project.paths.state / "loop_yield.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual(sum('"gain"' in line for line in ledger), 10)


class CreditTests(unittest.TestCase):
    def test_world_rise_is_split_across_the_loops_since_the_last_exam(self) -> None:
        project = Project(self)
        book = LoopBook(project.paths, project.current, random.Random(3))
        book.choose(DRIVES, False, host=seed_host())
        for wake, loop in enumerate(("improve", "study"), start=1):
            book.record(outcome(wake, loop))
        book.record(outcome(3, "exam", world_level_before=2, world_level_after=3))
        credit = [json.loads(line) for line in (project.paths.state / "loop_yield.jsonl").read_text(encoding="utf-8").splitlines() if "credit" in line]
        self.assertEqual(credit[0]["loops"], ["improve", "study"])
        self.assertEqual(credit[0]["amount"], 1.5)

    def test_a_later_gain_credits_the_loop_whose_intake_fed_it(self) -> None:
        project = Project(self)
        book = LoopBook(project.paths, project.current, random.Random(3))
        book.choose(DRIVES, False, host=seed_host())
        book.record(outcome(1, "study", intake=("seeds/02.md",), kinds=("memory/lessons.md",)))
        book.record(outcome(2, "improve", "BETTER"))
        ledger = (project.paths.state / "loop_yield.jsonl").read_text(encoding="utf-8")
        self.assertIn('"loops": ["study"]', ledger)


class BodyLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project(self, loops={"floor_every": 5})
        self.folder = self.project.paths.body / "self" / "loops"
        self.book = LoopBook(self.project.paths, self.project.current, random.Random(5))

    def write(self, name: str, content: object) -> None:
        text = content if isinstance(content, str) else json.dumps(content)
        (self.folder / f"{name}.json").write_text(text, encoding="utf-8")

    def test_a_self_written_loop_gets_its_trial(self) -> None:
        self.write("invent", INVENT)
        chosen = run(self.book, 8, {"improve": "BETTER"})
        self.assertIn("invent", chosen)
        row = next(row for row in self.book.status() if row["name"] == "invent")
        self.assertEqual((row["made_by"], row["feeds"]), ("organism", "curiosity"))

    def test_malformed_files_are_reported_never_a_crash(self) -> None:
        bad = {
            "broken": "{not json", "wrongname": INVENT, "nofeed": {**INVENT, "name": "nofeed", "feeds": "money"},
            "extra": {**INVENT, "name": "extra", "run": "rm"}, "improve": {**INVENT, "name": "improve"},
            "evil": {**INVENT, "name": "evil", "trigger": "__import__('os').system('x')"},
            "huge": {**INVENT, "name": "huge", "instruction": "x" * 5000},
        }
        for name, content in bad.items():
            self.write(name, content)
        self.book.choose(DRIVES, False, host=seed_host())
        notices = "\n".join(self.book.take_notices())
        for name in bad:
            self.assertIn(f"self/loops/{name}.json", notices)
        self.assertNotIn("evil", [row["name"] for row in self.book.status()])

    def test_the_live_cap_refuses_one_more_and_says_retire(self) -> None:
        self.project.settings = Project(self, loops={"max_live": 5}).settings
        self.write("invent", INVENT)
        self.write("speed", {**INVENT, "name": "speed", "feeds": "mastery"})
        self.book.choose(DRIVES, False, host=seed_host())
        names = [row["name"] for row in self.book.status()]
        self.assertIn("invent", names)
        self.assertNotIn("speed", names)
        self.assertTrue(any("speed.json was refused" in notice and "Retire one" in notice for notice in self.book.take_notices()))
        (self.folder / "invent.json").unlink()
        self.book.choose(DRIVES, False, host=seed_host())
        names = [row["name"] for row in self.book.status()]
        self.assertNotIn("invent", names)
        self.assertIn("speed", names)

    def test_triggers_are_a_tiny_grammar_never_code(self) -> None:
        trigger = parse_trigger("stagnation >= 6 and unread_seeds > 0 or failing_checks == 2")
        self.assertTrue(trigger_holds(trigger, {"stagnation": 7, "unread_seeds": 1, "failing_checks": 0}))
        self.assertTrue(trigger_holds(trigger, {"stagnation": 0, "unread_seeds": 0, "failing_checks": 2}))
        self.assertFalse(trigger_holds(trigger, {"stagnation": 7, "unread_seeds": 0, "failing_checks": 0}))
        for bad in ("stagnation + 1 > 2", "open('x')", "a >= b >= c", ""):
            with self.assertRaises(ValueError, msg=bad):
                parse_trigger(bad)


class SteeringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = Project(self, loops={"dormant_after": 200}, world=WORLD_OFF)
        self.book = LoopBook(self.project.paths, self.project.current, random.Random(9))

    def test_force_next_is_used_once(self) -> None:
        self.book.force_next("explore", "try something else", "driver")
        choice = self.book.choose(DRIVES, False, host=seed_host())
        self.assertEqual(choice.name, "explore")
        self.assertIn("forced by the driver", choice.reason)
        self.book.force_next("PRUNE", "too big", "driver")
        self.assertEqual(self.book.choose(DRIVES, False, host=seed_host()).name, "prune")

    def test_impossible_requests_raise_with_what_to_do(self) -> None:
        with self.assertRaisesRegex(LoopError, "switched off"):
            self.book.force_next("EXAM", "test", "driver")
        with self.assertRaisesRegex(LoopError, "EXPLORE, EXAM, PRUNE, PLAY"):
            self.book.force_next("SLEEP", "test", "driver")
        with self.assertRaisesRegex(LoopError, "no loop named"):
            self.book.set_share("nothing", 2.0, "test", "driver")
        with self.assertRaisesRegex(LoopError, "from 0.1 to 10"):
            self.book.set_share("improve", 50, "test", "driver")
        with self.assertRaisesRegex(LoopError, "'live' or 'dormant'"):
            self.book.set_state("improve", "dead", "test", "driver")

    def test_a_lowered_share_is_chosen_less(self) -> None:
        for name in ("explore", "study"):
            self.book.set_share(name, 0.1, "focus", "driver")
        chosen = run(self.book, 30, {})
        self.assertGreater(chosen.count("improve"), 15, chosen)


if __name__ == "__main__":
    unittest.main()
