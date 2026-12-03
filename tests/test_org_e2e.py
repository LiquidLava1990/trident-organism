"""Part 4 proof: the REAL runner loop for 40 wakes with a fake model and a scripted fake Driver, everything on.

It shows loops chosen by drives and yield, a study wake feeding hunger, a missed prediction opening a why question,
an exam that passes and raises a level, a reserved exam recorded as novelty, a tune applied then judged, a Driver
direction at the top of the next context, an alarm opening and clearing, quarantine status and speed numbers, and
a crash in the middle of a wake after which a new runner continues from saved state. Under 3 minutes."""

from __future__ import annotations

import json
import re
import time
import unittest
from pathlib import Path

from org_cortex_helpers import seed_cortex
from org_helpers import PROJECT, FakeFence, FakeSandbox, make_runner, tool
from test_org_driver_fakes import DRIVER_MARK, answer

from core.alarms import RESTARTS, open_alarms
from core.exams import world_status
from core.install import quarantine_report
from core.llm import ModelReply
from core.referee import JsonlLog
from core.runner import Runner
from core.speed import speed_summary

WAKES = 40
CRASH_WAKE = 21
MISS_WAKE = 6
TUNE_WAKE = 12
ALARM_OPEN_WAKE, ALARM_CLEAR_WAKE = 8, 14
SEEDS = 20
CHECK = "raise SystemExit(0)\n"
DIRECTION = "DIRECTION-E2E: keep the checks small and keep studying the seeds."
TASK_LINE = re.compile(r"^- (world/exam_\d+/([^/]+))/TASK\.md \((\w+), level (\d+)\)$", re.MULTILINE)
TASK_ID = re.compile(r"^(?P<family>.+)-L(?P<level>\d+)-S(?P<seed>-?\d+)-[0-9a-f]+$")
SOLUTION = """import sys
sys.path.insert(0, {root!r})
from core import world
from core.world.engine import build_spec
_TASK = world.generate({family!r}, {level}, {seed})
_DEFINITION = world.family_def(_TASK.family)
_SPEC = build_spec(_DEFINITION, _TASK.level, _TASK.seed)


def solve(x):
    return _DEFINITION.reference(_SPEC, x)
"""


class SimulatedCrash(BaseException):
    """The process dying in the middle of a wake: nothing in the core catches it."""


class E2EClient:
    """The model: acts by the loop each wake context names, answers exams with right solutions (it asks the World's
    reference, which a real organism cannot reach), and answers the Driver with a scripted direction."""

    def __init__(self, crash_at: int | None = None) -> None:
        self.contexts: list[str] = []
        self.loops: list[str] = []
        self.driver_runs: list[int] = []
        self.crash_at = crash_at
        self.queue: list[ModelReply] = []
        self.seed = 0

    def complete(self, messages: list[dict[str, object]], tools: list[dict[str, object]] | None) -> ModelReply:
        if DRIVER_MARK in str(messages[0].get("content", ""))[:1000]:  # after the kernel's line (core.cortex_host.KERNEL_LINE)
            self.driver_runs.append(len(self.contexts))
            return ModelReply(json.dumps(answer(direction={"text": DIRECTION, "expires_after_wakes": 5})), [], 100, 60, 1.5)
        if tools is None:
            return ModelReply("summary", [], 10, 5, 0.1)
        if len(messages) == 2:
            self.queue = self._plan(str(messages[1]["content"]))
        reply = self.queue.pop(0)
        if self._crash_now():
            raise SimulatedCrash("the runner process died mid-wake")
        return reply

    def _crash_now(self) -> bool:
        """Die in the middle of the first non-exam wake from crash_at on, after its tools ran (a dirty body)."""
        return (self.crash_at is not None and len(self.contexts) >= self.crash_at and len(self.queue) == 1
                and "## Your exam" not in self.contexts[-1])

    def _plan(self, context: str) -> list[ModelReply]:
        self.contexts.append(context)
        wake = len(self.contexts)
        found = re.search(r"## This wake's loop: (\w+)", context)
        loop = found.group(1) if found else "reflex"
        self.loops.append(loop)
        steps, prediction = self._act(loop, context, wake)
        if wake == TUNE_WAKE:
            steps.append(tool("tune", option="journal_entries", value=3, reason="a shorter journal in my context"))
        if wake == MISS_WAKE:
            prediction = "score down"
        return [*steps, tool("finish", did=f"{loop} wake", expect="see prediction", next="go on", prediction=prediction)]

    def _act(self, loop: str, context: str, wake: int) -> tuple[list[ModelReply], str]:
        if loop == "study":  # first, so a study wake that meets an open exam still feeds hunger
            self.seed += 1
            return [tool("read_file", path=f"seeds/{self.seed:02d}_extra.md"),
                    tool("write_file", path="memory/lessons.md", content=f"- lesson {self.seed}\n", append=True)], "score same"
        if "## Your exam" in context:
            return list(self._solutions(context)), "score same"
        if loop in ("improve", "reflex") and wake < TUNE_WAKE:
            return [tool("write_file", path=f"MEASURE/check_{wake:03d}.py", content=CHECK)], "score up"
        return [tool("write_file", path=f"work/{loop}_{wake:03d}.md", content=loop)], "score same"

    @staticmethod
    def _solutions(context: str) -> tuple[ModelReply, ModelReply]:
        """One run_python call that writes every solution.py (a script, so it is a single tool call)."""
        files = {}
        for folder, task_id, _, _ in TASK_LINE.findall(context):
            parts = TASK_ID.match(task_id)
            assert parts is not None, task_id
            files[f"{folder}/solution.py"] = SOLUTION.format(root=str(PROJECT), family=parts["family"], level=parts["level"], seed=parts["seed"])
        script = f"import json, pathlib\nfor path, text in json.loads({json.dumps(json.dumps(files))}).items():\n    pathlib.Path(path).write_text(text)\n"
        return tool("write_file", path="tmp/solve_exam.py", content=script), tool("run_python", path="tmp/solve_exam.py")


class EndToEndTests(unittest.TestCase):
    def test_forty_wakes_of_the_real_runner_loop(self) -> None:
        started = time.monotonic()
        client = E2EClient(crash_at=CRASH_WAKE)
        sections = {"urges": {"exam_every": 2}, "world": {"reserved_every": 3}, "loops": {"tune_window": 3, "selftune_every": 10},
                    "steer": {"driver_every": 5}}
        runner = make_runner(self, client, settings_sections=sections)
        seed_cortex(runner.org)  # the Driver reads its answers through the cortex, as on the deployed body
        self._add_seeds(runner)
        self._run_until_crash(runner, client)
        again = Runner(runner.paths, runner._base, FakeSandbox(runner.paths.root, runner.paths.body), FakeFence(),  # type: ignore[attr-defined]
                       client_factory=lambda model, stop: client)
        again.org.sandbox_ok = True
        seed_cortex(again.org)
        client.crash_at = None
        self._alarm_window(again, client, WAKES)
        self.assertEqual(again.next_wake_number(), WAKES + 1, "numbering went on from saved state after the restart")
        self._check(again, client)
        # Measured on the build PC 2026-11-23: about 50 s with the finish gate off and 51 to 55 s with it on, so 180 s
        # keeps more than three times headroom for a slower or busier machine.
        self.assertLess(time.monotonic() - started, 180, "the whole proof runs in under 3 minutes")

    @staticmethod
    def _add_seeds(runner: Runner) -> None:
        for number in range(1, SEEDS + 1):
            (runner.paths.body / "seeds" / f"{number:02d}_extra.md").write_text(f"# seed {number}\n", encoding="utf-8")
        runner.org.repo.commit_all("more seeds")
        runner.org.repo.mark_good()

    def _run_until_crash(self, runner: Runner, client: E2EClient) -> None:
        with self.assertRaises(SimulatedCrash):
            self._alarm_window(runner, client, WAKES)
        self.assertGreaterEqual(len(client.contexts), CRASH_WAKE)
        self.assertTrue((runner.paths.body / "work").exists())

    @staticmethod
    def _alarm_window(runner: Runner, client: E2EClient, until: int) -> None:
        """Drive the real loop one wake at a time, so the alarm condition can be set and cleared between wakes."""
        start_log = runner.paths.logs / "start.log"
        while runner.next_wake_number() <= until:
            number = runner.next_wake_number()
            if number == ALARM_OPEN_WAKE:
                start_log.parent.mkdir(parents=True, exist_ok=True)
                now = time.strftime("%Y-%m-%d %H:%M:%S")
                start_log.write_text("".join(f"{now} runner ended with exit code 1; restarting in 5 s\n" for _ in range(5)), encoding="utf-8")
            if number == ALARM_CLEAR_WAKE:
                start_log.write_text("", encoding="utf-8")
            runner.loop(1)

    def _check(self, runner: Runner, client: E2EClient) -> None:
        paths, org = runner.paths, runner.org
        history = JsonlLog(paths.history, 10_000_000).tail(200)
        self.trace = [(row["wake"], row["loop"] or row["urge"], row["verdict"], str(row["reason"])[:80], row["prediction"]) for row in history]
        self.assertEqual([row["wake"] for row in history][-WAKES:], list(range(1, WAKES + 1)))
        self._loops(client, org)
        self._hunger(paths)
        self._why(org)
        self._world(paths, history)
        self._tune(paths)
        self._driver(client)
        self._alarm(paths)
        self._numbers(paths, org)

    def _loops(self, client: E2EClient, org: object) -> None:
        chosen = set(client.loops)
        self.assertTrue({"improve", "study", "exam"} <= chosen, client.loops)
        runs = {row["name"]: row["runs"] for row in org.dynamics().loops.status()}  # type: ignore[attr-defined]
        self.assertGreater(sum(int(value) for value in runs.values()), 20, runs)

    def _hunger(self, paths: object) -> None:
        drives = json.loads((paths.state / "drives.json").read_text(encoding="utf-8"))  # type: ignore[attr-defined]
        self.assertIn("study", str(drives["fed"].get("hunger", {}).get("by", "")), drives["fed"])

    def _why(self, org: object) -> None:
        records = org.dynamics().drives.ledger.records()  # type: ignore[attr-defined]
        why = [row for row in records if row["by"] == "core" and row["kind"] == "why" and "score down" in str(row["question"])]
        self.assertEqual(len(why), 1, self.trace)

    def _world(self, paths: object, history: list[dict[str, object]]) -> None:
        status = world_status(paths, admissible=True)  # type: ignore[arg-type]
        self.assertTrue(any(row["level"] > 1 for row in status["families"].values()), status)  # type: ignore[union-attr, index, operator]
        self.assertGreaterEqual(status["novelty"]["meetings"], 1, status)  # type: ignore[index]
        self.assertEqual(status["novelty"]["first_meeting_pass_rate"], 1.0)  # type: ignore[index]
        self.assertTrue(any("rose to level" in str(row.get("exam", "")) for row in history), "a passed family rises (by 2 at full marks, P-50)")

    def _tune(self, paths: object) -> None:
        lines = [json.loads(line) for line in (paths.state / "tuning.jsonl").read_text(encoding="utf-8").splitlines()]  # type: ignore[attr-defined]
        changes = [row for row in lines if row.get("option") == "journal_entries"]
        # P-57 F7: under steer.reward "world" a tune is judged over graded exams, and a journal length moves no exam
        # result, so the exam-counted window keeps it (the wake-counted one undid it on the exam phase alone)
        self.assertEqual([row.get("who") or row.get("judged") for row in changes][:2], ["organism", "kept"], changes)

    def _driver(self, client: E2EClient) -> None:
        self.assertTrue(client.driver_runs, "the Driver ran")
        after = [client.contexts[index] for index in client.driver_runs if index < len(client.contexts)]
        self.assertTrue(after and all(context.startswith(f"## Direction from the Driver\n{DIRECTION}") for context in after))

    def _alarm(self, paths: object) -> None:
        closed = json.loads((paths.state / "alarms.json").read_text(encoding="utf-8"))["closed"]  # type: ignore[attr-defined]
        self.assertIn(RESTARTS, [row["name"] for row in closed])
        self.assertNotIn(RESTARTS, [row["name"] for row in open_alarms(paths)])  # type: ignore[arg-type]

    def _numbers(self, paths: object, org: object) -> None:
        status = quarantine_report(org.repo)  # type: ignore[attr-defined]
        self.assertEqual((status["over_limit"], status["stuck"]), (False, 0))
        summary = speed_summary(JsonlLog(paths.state / "speed.jsonl", 10_000_000), 200)  # type: ignore[attr-defined]
        self.assertGreater(summary["wakes_measured"], 30)
        self.assertIsNotNone(summary["tokens_per_second"])


if __name__ == "__main__":
    unittest.main()
