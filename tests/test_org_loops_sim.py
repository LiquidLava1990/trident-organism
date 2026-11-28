"""The wiring proof of DESIGN.md 6b and 6d: 60 real wakes (real body repo, fake membrane, a fake model that
acts by the loop it is given, seeded random). Shares shift toward the loop that gains, a gainless loop goes
dormant, a self-written loop gets its trial, hunger rises until a study wake feeds it, a missed prediction
opens a why question, and every bit of state survives a restart."""

from __future__ import annotations

import json
import random
import re
import unittest

from org_cortex_helpers import seed_cortex
from org_helpers import FakeFence, FakeSandbox, make_runner, tool

from core.llm import ModelReply
from core.runner import Runner
from core.wake import Dynamics, finished_outcome, wake_once

WAKES = 60
MISS_WAKE = 20
LOOP_FILE_WAKE = 10
SEEDS = 30
CHECK = "raise SystemExit(0)\n"
INVENT = {"name": "invent", "purpose": "invent a new tool", "instruction": "Invent one small tool in work/.", "feeds": "curiosity"}


class LoopActingClient:
    """Reads the wake context, acts the way its loop asks, then finishes with a prediction."""

    def __init__(self) -> None:
        self.wake = 0
        self.queue: list[ModelReply] = []
        self.loops: list[str] = []
        self.seeds_read = 0

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        if tools is None:
            return ModelReply("summary", [], 10)
        if len(messages) == 2:
            self.queue = self._plan(str(messages[1]["content"]))
        return self.queue.pop(0)

    def _plan(self, context: str) -> list[ModelReply]:
        self.wake += 1
        found = re.search(r"## This wake's loop: (\w+)", context)
        loop = found.group(1) if found else "reflex"
        self.loops.append(loop)
        steps, prediction = self._act(loop)
        if self.wake == LOOP_FILE_WAKE:
            steps.append(tool("write_file", path="self/loops/invent.json", content=json.dumps(INVENT)))
        if self.wake == MISS_WAKE:
            prediction = "score down"
        return [*steps, tool("finish", did=f"{loop} wake", expect="see prediction", next="go on", prediction=prediction)]

    def _act(self, loop: str) -> tuple[list[ModelReply], str]:
        if loop in ("improve", "reflex"):
            return [tool("write_file", path=f"MEASURE/check_{self.wake:03d}.py", content=CHECK)], "score up"
        if loop == "study":
            self.seeds_read += 1
            return [tool("read_file", path=f"seeds/{self.seeds_read:02d}_extra.md"),
                    tool("write_file", path="memory/lessons.md", content=f"- lesson {self.seeds_read}\n", append=True)], "score same"
        return [tool("write_file", path=f"work/{loop}_{self.wake:03d}.md", content=loop)], "score same"


class SimulatedRunTests(unittest.TestCase):
    def test_sixty_wakes_of_dynamic_loops_and_drives(self) -> None:
        client = LoopActingClient()
        # The fake model never solves an exam, so only the old rule ("checks") pays it: shares shift by check gains here.
        # The World rule's dynamics are proven in test_org_loops.WorldCreditTests and test_org_e2e.
        runner = make_runner(self, client, settings_sections={"loops": {"dormant_after": 4, "floor_every": 8},
                                                              "steer": {"reward": "checks"}})
        org = runner.org
        seed_cortex(org)  # self-tuning and the loop choice are cortex policies, as on the deployed body
        for number in range(1, SEEDS + 1):
            (org.paths.body / "seeds" / f"{number:02d}_extra.md").write_text(f"# seed {number}\n", encoding="utf-8")
        org.repo.commit_all("more seeds")
        org.repo.mark_good()
        org.dynamics_cache = Dynamics.build(org.paths, lambda: org.settings, random.Random(1234))
        trace = []
        for number in range(1, WAKES + 1):
            record = wake_once(org, number)
            self.assertNotIn(record.verdict, ("REVERTED", "FAILED"), (number, record.reason))
            outcome = finished_outcome(org)
            trace.append((outcome.loop, outcome.verdict, org.dynamics().drives.levels()["hunger"], outcome.intake))
        self._shares_shift(client, org.dynamics())
        self._dormant_and_trial(client, org.dynamics())
        self._hunger_cycle(trace)
        self._why_question(org)
        self._restart_keeps_state(runner, org)

    def _shares_shift(self, client: LoopActingClient, dynamics: Dynamics) -> None:
        shares = {row["name"]: row["share"] for row in dynamics.loops.status()}
        self.assertEqual(max(shares, key=shares.get), "improve", shares)  # type: ignore[arg-type]
        early, late = client.loops[1:21].count("improve"), client.loops[-20:].count("improve")
        self.assertGreater(late, early, client.loops)

    def _dormant_and_trial(self, client: LoopActingClient, dynamics: Dynamics) -> None:
        states = {row["name"]: row["state"] for row in dynamics.loops.status()}
        self.assertEqual(states["explore"], "dormant", client.loops)
        self.assertIn("invent", client.loops[LOOP_FILE_WAKE:], client.loops)
        self.assertEqual(next(row for row in dynamics.loops.status() if row["name"] == "invent")["made_by"], "organism")

    def _hunger_cycle(self, trace: list[tuple[str, str, float, tuple[str, ...]]]) -> None:
        studies = [index for index, (loop, _, _, intake) in enumerate(trace) if loop == "study" and intake]
        self.assertTrue(studies, [item[0] for item in trace])
        fed = next(index for index in studies if index >= 2 and trace[index - 1][2] > trace[index - 2][2])
        self.assertLess(trace[fed][2], trace[fed - 1][2], "the study wake fed the hunger that had been rising")

    def _why_question(self, org: object) -> None:
        records = org.dynamics().drives.ledger.records()  # type: ignore[attr-defined]
        why = [record for record in records if record["by"] == "core" and record["asked_wake"] == MISS_WAKE]
        self.assertEqual(len(why), 1, records[-3:])
        self.assertIn("You expected 'score down'", str(why[0]["question"]))
        self.assertEqual(len([record for record in records if record["asked_wake"] == 0]), 15)

    def _restart_keeps_state(self, runner: Runner, org: object) -> None:
        old = org.dynamics()  # type: ignore[attr-defined]
        again = Runner(runner.paths, org.settings, FakeSandbox(runner.paths.root, runner.paths.body), FakeFence(),  # type: ignore[attr-defined]
                       client_factory=lambda model, stop: LoopActingClient())
        fresh = again.org.dynamics()
        runner.refresh_settings()  # the old runner reads the options its self-tuning wrote, as at its next wake
        tuned = [row for row in fresh.tuning.status() if row["who"] in ("core", "cortex")]
        self.assertTrue(tuned, "self-tuning moved at least one option over 60 wakes")
        self.assertEqual(again.org.settings.wake.max_steps, org.settings.wake.max_steps)  # type: ignore[attr-defined]
        self.assertEqual(fresh.loops.status(), old.loops.status())
        self.assertEqual(fresh.drives.levels(), old.drives.levels())
        self.assertEqual(fresh.drives.questions_status(), old.drives.questions_status())
        self.assertEqual(fresh.tuning.status(), old.tuning.status())


if __name__ == "__main__":
    unittest.main()
