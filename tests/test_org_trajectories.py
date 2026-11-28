"""P-51: each wake's full exchange and judgement saved in state/trajectories/, capped; the live install had none."""

from __future__ import annotations

import gzip
import json
import unittest
from pathlib import Path
from unittest import mock

from org_helpers import PROJECT, ScriptedClient, finish, make_runner, temp_dir, tool
from test_org_lanes import FakeTools
from test_org_wakefix_lanes import ByTaskClient

from core.lanes import TRAJECTORY_FOLDER, Session, SessionLimits, TrajectoryRecorder
from core.llm import ModelReply, ToolCall
from core.settings import GB, OPTION_SPECS, load_settings
from core.tuning import is_tunable
from core.vitals import EnergyMeter
from core.wake import wake_once

SEED_14 = PROJECT / "core" / "seeds" / "14_what_was_left_for_you.md"


def read_rows(path: Path) -> list[dict[str, object]]:
    with gzip.open(path, "rt", encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def saved_files(state: Path) -> list[Path]:
    return sorted((state / TRAJECTORY_FOLDER).glob("*.jsonl.gz"))


class WakeTrajectoryTests(unittest.TestCase):
    def test_a_wake_saves_its_full_exchange_with_how_it_was_judged(self) -> None:
        runner = make_runner(self, ScriptedClient([tool("write_file", path="self/a.md", content="alpha"), finish()]))
        record = wake_once(runner.org, 1)
        files = saved_files(runner.paths.state)
        self.assertEqual(len(files), 1, files)
        rows = read_rows(files[0])
        head = rows[0]
        self.assertEqual((head["kind"], head["wake"]), ("wake", 1))
        self.assertEqual(head["record"]["verdict"], record.verdict)  # type: ignore[index]
        self.assertEqual(head["record"]["label"], record.label)  # type: ignore[index]
        self.assertEqual(head["record"]["score_after"], record.score_after)  # type: ignore[index]
        self.assertEqual(head["record"]["model_calls"], record.model_calls)  # type: ignore[index]
        self.assertIn("world_level_after", head["outcome"])  # type: ignore[operator]
        self.assertIn("world", head)
        messages = [row for row in rows[1:] if row["kind"] == "message"]
        self.assertTrue(all(row["session"] == "main" for row in messages))
        roles = [row["message"]["role"] for row in messages]  # type: ignore[index]
        self.assertEqual(roles[:2], ["system", "user"])
        self.assertIn("tool", roles)
        self.assertIn("self/a.md", json.dumps(messages))

    def test_a_lanes_exchange_is_saved_too(self) -> None:
        client = ByTaskClient({
            "main": [tool("spawn_lane", role="helper", task="child"), tool("wait_lanes", timeout_s=30), finish("main")],
            "child": [tool("write_file", path="self/lane.md", content="from the lane"), finish("child wrote")],
        })
        runner = make_runner(self, client)
        wake_once(runner.org, 1)
        rows = read_rows(saved_files(runner.paths.state)[0])
        lane_rows = [row for row in rows if row["kind"] == "message" and row["session"] != "main"]
        self.assertTrue(lane_rows, "the lane's messages are in the trajectory")
        self.assertIn("self/lane.md", json.dumps(lane_rows))

    def test_a_failure_to_save_is_logged_and_never_stops_the_wake(self) -> None:
        runner = make_runner(self, ScriptedClient([tool("write_file", path="self/a.md", content="alpha"), finish()]))
        with mock.patch.object(TrajectoryRecorder, "save", side_effect=OSError("the disk is full")):
            with self.assertLogs("organism.wake", level="ERROR") as logged:
                record = wake_once(runner.org, 1)
        self.assertEqual(record.verdict, "KEPT", record.reason)
        self.assertEqual(runner.org.journal.history.tail(1)[0]["wake"], 1)
        self.assertIn("trajector", "\n".join(logged.output))
        self.assertEqual(saved_files(runner.paths.state), [])


class SessionTranscriptTests(unittest.TestCase):
    def test_compacted_messages_are_handed_over_once_with_the_summary(self) -> None:
        def big(call_id: str) -> ModelReply:
            return ModelReply(None, [ToolCall(call_id, "noop", '{"n": 5}'), ToolCall(call_id + "x", "noop", '{"n": 6}')], 1000)

        replies = [ModelReply(None, [ToolCall(f"s{n}", "noop", f'{{"n": {n}}}')], 100) for n in range(5)]
        replies += [big("t1"), ModelReply(None, [ToolCall("s9", "noop", '{"n": 9}')], 200), finish()]
        handed: list[dict[str, object]] = []
        messages: list[dict[str, object]] = [{"role": "system", "content": "genome"}, {"role": "user", "content": "context"}]
        session = Session(ScriptedClient(replies), FakeTools(), messages, SessionLimits(50, 60, 1000, 3),  # type: ignore[arg-type]
                          energy=EnergyMeter(), transcript=handed.extend)
        outcome = session.run()
        self.assertEqual(outcome.compactions, 1)
        self.assertNotIn("s0", json.dumps(session.messages), "compacted away from the session")
        text = json.dumps(handed)
        self.assertIn('"s0"', text, "but kept in the transcript")
        self.assertIn("Summary of this session", text)
        ids = [call["id"] for message in handed for call in message.get("tool_calls", []) or []]  # type: ignore[union-attr]
        self.assertEqual(len(ids), len(set(ids)), "no message handed twice")
        self.assertEqual(sum(1 for message in handed if message.get("content") == "genome"), 1)


class CapTests(unittest.TestCase):
    def setUp(self) -> None:
        self.folder = temp_dir(self) / TRAJECTORY_FOLDER

    def save_wake(self, recorder: TrajectoryRecorder, wake: int, cap: int) -> Path | None:
        recorder.begin_wake(wake)
        recorder.session("main")([{"role": "user", "content": f"wake {wake} " + "x" * 4000 + str(wake) * 2000}])
        return recorder.save({"record": {"wake": wake}}, cap)

    def test_messages_reach_disk_before_the_wake_ends(self) -> None:
        recorder = TrajectoryRecorder(self.folder)
        recorder.begin_wake(1)
        recorder.session("main")([{"role": "user", "content": "early words"}])
        self.assertIn("early words", "".join(path.read_text(encoding="utf-8") for path in self.folder.glob("*.jsonl")))

    def test_a_wake_cut_by_a_crash_is_compressed_at_the_next_start(self) -> None:
        crashed = TrajectoryRecorder(self.folder)
        crashed.begin_wake(1)
        crashed.session("main")([{"role": "user", "content": "before the crash"}])
        TrajectoryRecorder(self.folder).begin_wake(2)
        self.assertEqual(list(self.folder.glob("wake-000001*.jsonl")), [])
        rows = read_rows(saved_files(self.folder.parent)[0])
        self.assertEqual((rows[0]["wake"], rows[0]["interrupted"]), (1, True))
        self.assertIn("before the crash", json.dumps(rows))

    def test_the_oldest_are_dropped_past_the_cap_and_the_newest_always_stays(self) -> None:
        recorder = TrajectoryRecorder(self.folder)
        first = self.save_wake(recorder, 1, 10**9)
        assert first is not None
        one = first.stat().st_size
        for wake in (2, 3, 4):
            self.save_wake(recorder, wake, one * 2 + one // 2)
        names = [path.name for path in sorted(self.folder.glob("*.jsonl.gz"))]
        self.assertEqual(len(names), 2, names)
        self.assertTrue(names[0].endswith("wake-000003.jsonl.gz") and names[1].endswith("wake-000004.jsonl.gz"), names)
        self.save_wake(recorder, 5, 1)
        names = [path.name for path in sorted(self.folder.glob("*.jsonl.gz"))]
        self.assertEqual(len(names), 1)
        self.assertTrue(names[0].endswith("wake-000005.jsonl.gz"), names)


class OptionTests(unittest.TestCase):
    def test_the_cap_is_an_owner_only_limits_option_of_5_gb(self) -> None:
        spec = OPTION_SPECS["trajectories_gb"]
        self.assertEqual((spec.group, spec.section, spec.key), ("Limits", "storage", "trajectories_bytes"))
        self.assertFalse(is_tunable("trajectories_gb"), "the organism cannot tune its own record")
        settings = load_settings(PROJECT / "core" / "config.json")
        self.assertEqual(settings.storage.trajectories_bytes, 5 * GB)

    def test_the_seed_tells_the_truth_about_saving(self) -> None:
        text = SEED_14.read_text(encoding="utf-8")
        self.assertNotIn("already being saved", text)
        self.assertIn("state/trajectories", text)


if __name__ == "__main__":
    unittest.main()
