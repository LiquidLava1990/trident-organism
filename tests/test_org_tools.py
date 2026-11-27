"""Tools: path confinement, the fence, protected paths, size budgets, run_python gates, queue_work."""

from __future__ import annotations

import _winapi
import dataclasses
import json
import unittest
from pathlib import Path

from org_helpers import FakeFence, FakeSandbox, fast_settings, make_project, temp_dir

from core.install import birth
from core.runner import ProjectFence
from core.snapshot import BodyRepo, resolve_git
from core.tools import ToolContext, Toolbox
from core.vitals import SizeLedger


class ToolTestBase(unittest.TestCase):
    def build(self, fence: FakeFence | None = None, sandbox_ok: bool = True, **sections: dict[str, object]) -> Toolbox:
        self.root = temp_dir(self) / "proj"
        self.paths = make_project(self.root)
        self.paths.state.mkdir()
        self.repo = BodyRepo(resolve_git("git"), self.paths.body_git, self.paths.body)
        birth(self.paths, self.repo)
        settings = fast_settings(self.paths, **sections)
        self.body = self.paths.body
        self.sizes = SizeLedger(self.body)
        context = ToolContext(self.paths, settings, FakeSandbox(self.root, self.body), sandbox_ok, fence or FakeFence(), self.sizes,
                              frozen_measure=lambda: self.repo.good_paths_under("MEASURE"))
        return Toolbox(context, "main")

    def call(self, box: Toolbox, name: str, **arguments: object) -> str:
        return box.call(name, json.dumps(arguments))


class ConfinementTests(ToolTestBase):
    def test_dot_dot_is_refused(self) -> None:
        box = self.build()
        for path in ("../core/genome.md", "self/../../state/x", "..\\core\\config.json"):
            self.assertTrue(self.call(box, "read_file", path=path).startswith("REFUSED"), path)
            self.assertTrue(self.call(box, "write_file", path=path, content="x").startswith("REFUSED"), path)

    def test_absolute_paths_are_refused(self) -> None:
        box = self.build()
        for path in ("C:\\Windows\\win.ini", str(self.paths.core / "genome.md"), "/etc/passwd", "\\\\server\\share\\x", "c:x"):
            self.assertTrue(self.call(box, "read_file", path=path).startswith("REFUSED"), path)

    def test_junction_out_of_the_body_is_refused(self) -> None:
        box = self.build()
        outside = self.root.parent / "outside"
        outside.mkdir()
        (outside / "secret.txt").write_text("secret", encoding="utf-8")
        _winapi.CreateJunction(str(outside), str(self.body / "work" / "door"))
        self.assertTrue(self.call(box, "read_file", path="work/door/secret.txt").startswith("REFUSED"))
        self.assertTrue(self.call(box, "write_file", path="work/door/new.txt", content="x").startswith("REFUSED"))
        self.assertTrue(self.call(box, "list_dir", path="work/door").startswith("REFUSED"))
        self.assertFalse((outside / "new.txt").exists())

    def test_inside_paths_work(self) -> None:
        box = self.build()
        self.assertIn("wrote", self.call(box, "write_file", path="self/notes.md", content="hello"))
        self.assertEqual(self.call(box, "read_file", path="self/notes.md"), "hello")
        self.assertIn("notes.md", self.call(box, "list_dir", path="self"))

    def test_fenced_path_is_refused_even_inside_the_body(self) -> None:
        fence = FakeFence()
        box = self.build(fence=fence)
        (self.body / "work" / "fenced").mkdir()
        fence.fenced = [(self.body / "work" / "fenced").resolve()]
        self.assertIn("fence", self.call(box, "write_file", path="work/fenced/x.txt", content="x"))
        self.assertIn("fence", self.call(box, "list_dir", path="work/fenced"))


class ProtectedPathTests(ToolTestBase):
    def test_protected_paths_are_refused(self) -> None:
        box = self.build()
        (self.body / "MEASURE" / "check_one.py").write_text("raise SystemExit(0)\n", encoding="utf-8")
        self.repo.commit_all("a kept wake with a check")
        self.repo.mark_good()
        for path in ("OBJECTIVE.md", "objective.MD", "seeds/01_seed.md", "Seeds/new.md", "memory/journal.md",
                     "MEASURE/check_one.py", "measure/CHECK_ONE.py", "world/notes.txt", "world/exam_1/t1/TASK.md"):
            self.assertTrue(self.call(box, "write_file", path=path, content="x").startswith("REFUSED"), path)

    def test_without_a_record_of_last_good_every_measure_write_is_refused(self) -> None:
        box = self.build()
        refusing = Toolbox(dataclasses.replace(box._context, frozen_measure=None), "main")
        result = self.call(refusing, "write_file", path="MEASURE/check_new.py", content="x")
        self.assertTrue(result.startswith("REFUSED"), result)
        self.assertFalse((self.body / "MEASURE" / "check_new.py").exists())

    def test_allowed_writes(self) -> None:
        box = self.build()
        for path in ("MEASURE/check_new.py", "world/exam_1/t1/solution.py", "memory/lessons.md"):
            self.assertIn("wrote", self.call(box, "write_file", path=path, content="x"), path)


class BudgetTests(ToolTestBase):
    def test_area_budget_refusal_names_what_to_delete(self) -> None:
        box = self.build(budgets={"self_bytes": 1000})
        (self.body / "self" / "big_old_file.txt").write_text("y" * 900, encoding="utf-8")
        self.sizes.remeasure(5)  # the core measures once at wake start
        self.assertIn("wrote", self.call(box, "write_file", path="self/fits.txt", content="z" * 50))
        result = self.call(box, "write_file", path="self/more.txt", content="z" * 200)
        self.assertTrue(result.startswith("REFUSED"))
        self.assertIn("Delete", result)
        self.assertIn("self/big_old_file.txt", result)
        self.assertFalse((self.body / "self" / "more.txt").exists())

    def test_ledger_tracks_tool_writes_without_walking(self) -> None:
        box = self.build(budgets={"self_bytes": 1000})
        self.sizes.remeasure(5)
        self.call(box, "write_file", path="self/a.txt", content="a" * 600)
        self.assertEqual(self.sizes.sizes()["self"], 600)
        self.assertTrue(self.call(box, "write_file", path="self/b.txt", content="b" * 600).startswith("REFUSED"))

    def test_memory_store_counts_toward_memory_only(self) -> None:
        box = self.build(budgets={"memory_bytes": 1000, "body_bytes": 100})
        self.assertIn("wrote", self.call(box, "write_file", path="memory/store/index.txt", content="i" * 500))
        self.assertTrue(self.call(box, "write_file", path="memory/store/more.txt", content="m" * 600).startswith("REFUSED"))

    def test_single_write_cap(self) -> None:
        box = self.build(tools={"write_cap_bytes": 10})
        result = self.call(box, "write_file", path="work/x.txt", content="a" * 11)
        self.assertIn("split", result)

    def test_body_budget_ignores_downloads(self) -> None:
        box = self.build(budgets={"body_bytes": 5000})
        (self.body / "downloads" / "repo.bin").write_bytes(b"d" * 10000)
        self.assertIn("wrote", self.call(box, "write_file", path="work/ok.txt", content="small"))


class RunPythonGateTests(ToolTestBase):
    def test_refused_without_a_proven_membrane(self) -> None:
        box = self.build(sandbox_ok=False)
        (self.body / "self" / "hello.py").write_text("print('hi')\n", encoding="utf-8")
        self.assertIn("membrane", self.call(box, "run_python", path="self/hello.py"))

    def test_runs_inside_the_body(self) -> None:
        box = self.build()
        (self.body / "self" / "hello.py").write_text("print('hi')\n", encoding="utf-8")
        result = self.call(box, "run_python", path="self/hello.py")
        self.assertIn("exit code 0", result)
        self.assertIn("hi", result)

    def test_downloads_follow_the_owner_switch(self) -> None:
        box = self.build()
        (self.body / "downloads" / "tool.py").write_text("print('x')\n", encoding="utf-8")
        self.assertIn("exit code 0", self.call(box, "run_python", path="downloads/tool.py"))
        self.paths.permissions.write_text(json.dumps({"run_downloads": "off"}), encoding="utf-8")
        self.assertIn("switched off", self.call(box, "run_python", path="downloads/tool.py"))


class OwnerToolTests(ToolTestBase):
    def test_queue_work_creates_an_inbox_file(self) -> None:
        context = self.build()._context
        box = Toolbox(context, "chat", chat_reply=lambda text: None)
        result = self.call(box, "queue_work", request="write a poem into work/")
        files = list((self.body / "inbox").iterdir())
        self.assertEqual(len(files), 1, result)
        self.assertIn("write a poem", files[0].read_text(encoding="utf-8"))

    def test_finish_writes_next(self) -> None:
        box = self.build()
        self.call(box, "finish", did="a", expect="b", next="study seed 2", prediction="score up")
        self.assertEqual((self.body / "self" / "NEXT.md").read_text(encoding="utf-8").strip(), "study seed 2")
        self.assertEqual(box.finished.prediction, "score up")

    def test_main_finish_needs_a_scorable_prediction(self) -> None:
        box = self.build()
        result = self.call(box, "finish", did="a", expect="it will be fine", next="n", prediction="who knows")
        self.assertTrue(result.startswith("REFUSED"), result)
        self.assertIn("score up", result)
        self.assertIsNone(box.finished)
        self.assertIn("finish recorded", self.call(box, "finish", did="a", expect="the score stays", next="n"))
        self.assertEqual(box.finished.prediction, "the score stays")

    def test_a_lane_finish_needs_no_prediction(self) -> None:
        lane = Toolbox(self.build()._context, "lane")
        self.assertIn("finish recorded", self.call(lane, "finish", did="a", expect="b", next="c"))

    def test_questions_file_is_written_only_through_ask_and_answer(self) -> None:
        box = self.build()
        result = self.call(box, "write_file", path="self/questions.jsonl", content="{}")
        self.assertTrue(result.startswith("REFUSED"), result)
        self.assertIn("ask and answer", result)

    def test_tune_ask_and_answer_refuse_outside_a_wake(self) -> None:
        box = self.build()
        for name, arguments in (("tune", {"option": "temperature", "value": 0.2, "reason": "r"}),
                                ("ask", {"kind": "why", "question": "q"}), ("answer", {"id": "q1", "answer": "a", "evidence": "self"})):
            self.assertIn("only inside a wake", self.call(box, name, **arguments), name)

    def test_role_tool_sets(self) -> None:
        context = self.build()._context
        lane = Toolbox(context, "lane")
        names = {schema["function"]["name"] for schema in lane.schemas()}
        self.assertIn("spawn_lane", names)  # owner 2026-11-23: every lane has every tool
        self.assertIn("wait_lanes", names)
        self.assertTrue(lane.call("spawn_lane", '{"role": "r", "task": "t"}').startswith("REFUSED"))  # no lane runner given
        chat = Toolbox(context, "chat")
        self.assertTrue(chat.call("spawn_lane", "{}").startswith("ERROR"))


class ProjectFenceTests(unittest.TestCase):
    def test_defaults_and_fresh_reads(self) -> None:
        project = temp_dir(self) / "proj"
        (project / "state").mkdir(parents=True)
        fence = ProjectFence(project)
        self.assertTrue(fence.is_fenced_path(Path(r"C:\Trident V2\data\x.txt")))
        self.assertTrue(fence.is_fenced_path(Path.home() / ".ssh" / "id_ed25519"))
        self.assertFalse(fence.is_fenced_path(project / "body" / "self" / "x.py"))
        self.assertTrue(fence.is_forbidden_host("10.0.0.77"))
        (project / "state" / "fence.json").write_text(
            json.dumps({"fenced_roots": [r"D:\Private"], "forbidden_hosts": ["10.9.9.9"]}), encoding="utf-8")
        self.assertTrue(fence.is_fenced_path(Path(r"D:\Private\a.txt")))
        self.assertTrue(fence.is_forbidden_host("10.9.9.9"))

    def test_corrupt_fence_file_refuses_everything(self) -> None:
        project = temp_dir(self) / "proj"
        (project / "state").mkdir(parents=True)
        (project / "state" / "fence.json").write_text("{not json", encoding="utf-8")
        fence = ProjectFence(project)
        self.assertTrue(fence.is_fenced_path(project.parent / "anything.txt"))
        self.assertTrue(fence.is_forbidden_host("example.com"))


if __name__ == "__main__":
    unittest.main()
