"""Review fixes in the tools: the wake gate (B4), object arguments (R5) and handle-verified body I/O (SECURITY 3)."""

from __future__ import annotations

import json
import shutil
import subprocess
import threading
import time
import unittest
from collections.abc import Callable
from pathlib import Path
from unittest import mock

from org_helpers import FakeFence, FakeSandbox, fast_settings, make_project, temp_dir

import core.tools as tools_module
from core.install import birth
from core.snapshot import BodyRepo, resolve_git
from core.tools import ToolContext, Toolbox, WakeGate, read_body_text
from core.vitals import SizeLedger


def mklink_junction(link: Path, target: Path) -> None:
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], check=True, capture_output=True)


class WakefixToolBase(unittest.TestCase):
    def build(self, gate: WakeGate | None = None) -> Toolbox:
        self.root = temp_dir(self) / "proj"
        self.paths = make_project(self.root)
        self.paths.state.mkdir()
        birth(self.paths, BodyRepo(resolve_git("git"), self.paths.body_git, self.paths.body))
        self.body = self.paths.body
        context = ToolContext(self.paths, fast_settings(self.paths), FakeSandbox(self.root, self.body), True, FakeFence(), SizeLedger(self.body))
        return Toolbox(context, "main", gate=gate)


class GateTests(WakefixToolBase):
    def test_closed_gate_refuses_every_tool(self) -> None:
        gate = WakeGate()
        box = self.build(gate)
        self.assertIn("wrote", box.call("write_file", json.dumps({"path": "self/a.md", "content": "a"})))
        self.assertTrue(gate.close(1.0))
        answer = box.call("write_file", json.dumps({"path": "self/b.md", "content": "b"}))
        self.assertTrue(answer.startswith("REFUSED"), answer)
        self.assertFalse((self.body / "self" / "b.md").exists())

    def test_close_waits_for_a_running_call(self) -> None:
        gate = WakeGate()
        self.assertTrue(gate.enter())
        released: list[float] = []

        def leave_later() -> None:
            time.sleep(0.3)
            released.append(time.monotonic())
            gate.leave()

        threading.Thread(target=leave_later).start()
        self.assertTrue(gate.close(5.0))
        self.assertTrue(released, "close returned before the running call left")
        self.assertFalse(gate.enter())

    def test_close_reports_a_call_that_never_ends(self) -> None:
        gate = WakeGate()
        gate.enter()
        self.assertFalse(gate.close(0.2))


class ObjectArgumentTests(WakefixToolBase):
    def test_arguments_may_arrive_as_an_object(self) -> None:
        box = self.build()
        self.assertIn("wrote", box.call("write_file", {"path": "self/o.md", "content": "object"}))  # type: ignore[arg-type]
        self.assertEqual((self.body / "self" / "o.md").read_text(encoding="utf-8"), "object")

    def test_any_other_argument_shape_is_an_error_message(self) -> None:
        box = self.build()
        for bad in (7, None, ["a"], "[1]", "{broken"):
            answer = box.call("read_file", bad)  # type: ignore[arg-type]
            self.assertTrue(answer.startswith("ERROR"), (bad, answer))


class SwapRaceTests(WakefixToolBase):
    """A lane swaps a body folder for a junction to outside between the confine check and the open."""

    def setUp(self) -> None:
        self.box = self.build()
        self.outside = self.root.parent / "outside"
        self.outside.mkdir()
        (self.outside / "secret.txt").write_text("secret outside", encoding="utf-8")
        self.door = self.body / "work" / "door"
        self.door.mkdir(parents=True)
        (self.door / "secret.txt").write_text("inside", encoding="utf-8")

    def swap(self) -> None:
        shutil.rmtree(self.door)
        mklink_junction(self.door, self.outside)

    def confine_then_swap(self, after_calls: int) -> Callable[..., Path]:
        real = tools_module.confine
        count = [0]

        def patched(body: Path, fence: object, relative: object) -> Path:
            result = real(body, fence, relative)  # type: ignore[arg-type]
            count[0] += 1
            if count[0] == after_calls:
                self.swap()
            return result

        return patched

    def test_read_after_a_swap_is_refused(self) -> None:
        with mock.patch.object(tools_module, "confine", self.confine_then_swap(1)):
            answer = self.box.call("read_file", json.dumps({"path": "work/door/secret.txt"}))
        self.assertNotIn("secret outside", answer)
        self.assertTrue(answer.startswith("REFUSED"), answer)

    def test_write_after_a_swap_leaves_nothing_outside(self) -> None:
        with mock.patch.object(tools_module, "confine", self.confine_then_swap(2)):
            answer = self.box.call("write_file", json.dumps({"path": "work/door/new.txt", "content": "escaped"}))
        self.assertTrue(answer.startswith("REFUSED"), answer)
        self.assertFalse((self.outside / "new.txt").exists())

    def test_overwrite_after_a_swap_does_not_touch_the_outside_file(self) -> None:
        with mock.patch.object(tools_module, "confine", self.confine_then_swap(2)):
            answer = self.box.call("write_file", json.dumps({"path": "work/door/secret.txt", "content": "clobbered"}))
        self.assertTrue(answer.startswith("REFUSED"), answer)
        self.assertEqual((self.outside / "secret.txt").read_text(encoding="utf-8"), "secret outside")

    def test_list_after_a_swap_is_refused(self) -> None:
        with mock.patch.object(tools_module, "confine", self.confine_then_swap(1)):
            answer = self.box.call("list_dir", json.dumps({"path": "work/door"}))
        self.assertNotIn("secret.txt", answer)


class CoreReadTests(WakefixToolBase):
    """SECURITY 1: the core's own reads of body paths never follow a junction out of the body."""

    def test_core_read_refuses_a_junctioned_folder(self) -> None:
        self.build()
        outside = self.root.parent / "outside_inbox"
        outside.mkdir()
        (outside / "msg.md").write_text("host secret", encoding="utf-8")
        shutil.rmtree(self.body / "inbox")
        mklink_junction(self.body / "inbox", outside)
        self.assertEqual(read_body_text(self.body, self.body / "inbox" / "msg.md"), "")

    def test_core_read_of_a_plain_file_works_and_is_capped(self) -> None:
        self.build()
        (self.body / "self" / "NEXT.md").write_text("plan " * 100, encoding="utf-8")
        self.assertEqual(read_body_text(self.body, self.body / "self" / "NEXT.md", max_bytes=10), "plan plan ")
        self.assertEqual(read_body_text(self.body, self.body / "self" / "missing.md"), "")


if __name__ == "__main__":
    unittest.main()
