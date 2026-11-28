"""P-42: a model node that restarts or stops answering voids the wake instead of carrying it on.

The node's process start time (its Prometheus metrics) changing between two reads is a restart, however short. A
node that answers nothing past a grace from the measured pace has stopped answering; a blip shorter than that, a 429
and a wait on a busy node are not disruptions. A disrupted wake ends at once, is voided (no score, body back to its
start, its exam held), the runner waits for the node and starts a fresh wake told why. A runner stopped mid-wake
is handled the same way at its next start.

Every server here is a local 127.0.0.1 test server started by the test itself.
"""

from __future__ import annotations

import dataclasses
import json
import socket
import threading
import time
import unittest
from collections.abc import Callable
from types import SimpleNamespace
from unittest import mock

from org_cortex_helpers import seed_host
from org_dynamics_helpers import Project
from org_helpers import (
    FakeFence, FakeSandbox, ScriptedClient, fast_settings, finish, make_project, make_runner, remove_tree, temp_dir, tool,
)
from test_org_integrity_helpers import make_junction
from test_org_driver_fakes import books_for, make_org
from test_org_wakefix_session import http_response, start_server

from core import llm
from core.dashboard_pages import PAGE
from core.driver import STATUS_FILE, Driver
from core.install import birth
from core.alarms import VOIDS, open_alarms
from core.exams import VOID_HOLDS_MAX
from core.llm import CallCancelled, ModelReply, OpenAIChatClient, SessionTimeUp, cancel_scope, watch_scope
from core.node_watch import NODE_DOWN, NODE_RESTARTED, NODE_UP, RESTARTED, WAITING_FOR_NODE, NodeWatch, await_node
from core.referee import JsonlLog, Verdict
from core.runner import Runner
from core.settings import REWARD_WORLD, load_settings, read_options
from core.speed import Pace, SpeedMeter, speed_log
from core.tuning import Tuning
from core.vitals import VOIDED, summarize_history, write_state
from core.wake import LANE_PREAMBLE, WAKE_OPEN_FILE, void_interrupted_wake

FIRST_START = 1_700_000_000.0
STATUS = "__status__"  # a script answer carrying this key is sent as that HTTP status instead
FAST_MODEL = {"backoff_initial_s": 0.05, "backoff_cap_s": 0.1, "connect_timeout_s": 2.0, "metrics_timeout_s": 2.0,
              "call_timeout_s": 10.0, "call_deadline_s": 10.0, "busy_poll_s": 0.05}


class Clock:
    """A clock the test moves by hand."""

    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def text_reply(content: str) -> dict[str, object]:
    return {"choices": [{"message": {"content": content}}], "usage": {"prompt_tokens": 5, "completion_tokens": 3}}


def calls_reply(*calls: tuple[str, dict[str, object]]) -> dict[str, object]:
    tool_calls = [{"id": f"c{index}-{time.monotonic_ns()}", "type": "function", "function": {"name": name, "arguments": json.dumps(args)}}
                  for index, (name, args) in enumerate(calls)]
    return {"choices": [{"message": {"content": None, "tool_calls": tool_calls}}], "usage": {"prompt_tokens": 50, "completion_tokens": 10}}


FINISH = ("finish", {"did": "started over", "expect": "score stays", "next": "keep going"})


class RestartingNode:
    """A raw model node that reports its process start time in its metrics. restart() changes that time, drops every
    request it holds and answers nothing for down_s; script(body) gives each chat answer, or None to hold the request
    until the next restart. too_busy answers that many chat requests with 429 first."""

    def __init__(self, test: unittest.TestCase, script: Callable[[dict[str, object]], dict[str, object] | None]) -> None:
        self.script = script
        self.started = FIRST_START
        self.down_until = 0.0
        self.too_busy = 0
        self.dropped = threading.Event()
        self.lock = threading.Lock()
        self.server = start_server(test, self.respond)
        test.addCleanup(self.dropped.set)

    @property
    def base_url(self) -> str:
        return self.server.url + "/v1"

    def restart(self, down_s: float) -> None:
        with self.lock:
            self.started += 1000.0
            self.down_until = time.monotonic() + down_s
            held, self.dropped = self.dropped, threading.Event()
        held.set()

    def down_for(self, seconds: float) -> None:
        self.down_until = time.monotonic() + seconds

    def respond(self, sock: socket.socket, request: bytes) -> None:
        if time.monotonic() < self.down_until:
            sock.close()
            return
        if request.startswith(b"GET /metrics"):
            text = f"vllm:num_requests_running 0\nvllm:num_requests_waiting 0\nprocess_start_time_seconds {self.started}\n"
            sock.sendall(http_response(200, text.encode()))
        elif request.startswith(b"GET"):
            sock.sendall(http_response(200, b'{"data": [{"id": "restarting-model"}]}'))
        else:
            self._chat(sock, request)

    def _chat(self, sock: socket.socket, request: bytes) -> None:
        if self.too_busy > 0:
            self.too_busy -= 1
            sock.sendall(http_response(429, b"busy"))
            return
        answer = self.script(json.loads(_body(sock, request)))
        if answer is None:
            self.dropped.wait(30)
            sock.close()
            return
        if STATUS in answer:
            sock.sendall(http_response(int(answer[STATUS]), b"the node failed on this request"))  # type: ignore[call-overload]
            return
        sock.sendall(http_response(200, json.dumps(answer).encode()))


def _body(sock: socket.socket, request: bytes) -> bytes:
    head, _, body = request.partition(b"\r\n\r\n")
    length = next((int(line.split(b":", 1)[1]) for line in head.split(b"\r\n") if line.lower().startswith(b"content-length:")), 0)
    while len(body) < length:
        body += sock.recv(65536)
    return body


def pong(body: dict[str, object]) -> dict[str, object]:
    return text_reply("pong")


def dead_url() -> str:
    """The address of a port nothing listens on."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}/v1"


def node_client(test: unittest.TestCase, base_url: str, gauge: Callable[[], int | None] | None = None, **model: object) -> OpenAIChatClient:
    settings = load_settings(make_project(temp_dir(test) / "proj").config_file)
    return OpenAIChatClient(dataclasses.replace(settings.model, base_url=base_url, **(FAST_MODEL | model)), lambda: False, gauge=gauge)


def chat(client: OpenAIChatClient) -> ModelReply:
    return client.complete([{"role": "user", "content": "hi"}], [{"type": "function", "function": {"name": "x"}}])


def node_runner(test: unittest.TestCase, base_url: str, **model: object) -> Runner:
    """A born body whose runner talks to a real client on base_url, model settings changed by model."""
    paths = make_project(temp_dir(test) / "proj")
    settings = fast_settings(paths, model=FAST_MODEL | {"base_url": base_url} | model)
    paths.state.mkdir(parents=True, exist_ok=True)
    runner = Runner(paths, settings, FakeSandbox(paths.root, paths.body), FakeFence(),
                    client_factory=lambda model, stop: OpenAIChatClient(model, stop))
    birth(paths, runner.org.repo)
    runner.org.sandbox_ok = True
    return runner


def hold_an_exam(runner: Runner) -> None:
    """An exam held open (P-40) and waiting for the next wake, so that wake reopens it."""
    exams = runner.org.exams()
    exams.open_exam(0)
    exams.grade_pending(answered=False)


def graded_exams(runner: Runner) -> list[dict[str, object]]:
    return JsonlLog(runner.paths.state / "world.jsonl", 1_000_000).tail(50)


# ---------------------------------------------------------------- the detector


class FakeProbe:
    """The core's own probe of the node, answering a fixed verdict and recording what was already seen."""

    def __init__(self, verdict: str = NODE_DOWN) -> None:
        self.verdict = verdict
        self.seen: list[frozenset[float]] = []

    def __call__(self, seen: frozenset[float]) -> str:
        self.seen.append(seen)
        return self.verdict


def watch_with(probe: Callable[[frozenset[float]], str], grace: float = 10.0, clock: Callable[[], float] | None = None) -> NodeWatch:
    """A watch whose probe runs at once in the calling thread; its clock stands still unless one is given."""
    return NodeWatch(lambda: grace, probe, clock or Clock(), start_probe=lambda job: job())


class NodeWatchTests(unittest.TestCase):
    def test_a_newer_start_time_confirmed_by_the_probe_is_a_restart(self) -> None:
        probe, wake_cancel = FakeProbe(NODE_RESTARTED), threading.Event()
        watch = watch_with(probe)
        watch.bind(wake_cancel)
        watch.saw_start(FIRST_START)
        watch.saw_start(FIRST_START)
        self.assertEqual(probe.seen, [])
        watch.saw_start(FIRST_START + 3.0)
        self.assertEqual(probe.seen, [frozenset({FIRST_START})])
        self.assertEqual(watch.disruption, RESTARTED)
        self.assertTrue(watch.tripped.is_set())
        self.assertTrue(wake_cancel.is_set(), "every session of the wake ends")

    def test_start_times_of_several_processes_are_no_restart(self) -> None:
        probe = FakeProbe(NODE_UP)
        watch = watch_with(probe)
        for started in (FIRST_START, FIRST_START - 5.0, FIRST_START):
            watch.saw_start(started)
        self.assertEqual(probe.seen, [], "an older start time is another process, not a restart")
        watch.saw_start(FIRST_START + 5.0)
        self.assertEqual(len(probe.seen), 1, "a newer one is only a suspicion")
        for started in (FIRST_START + 5.0, FIRST_START, FIRST_START - 5.0):
            watch.saw_start(started)
        self.assertEqual((len(probe.seen), watch.disruption), (1, ""), "the probe answered: every time seen is known now")

    def test_a_blip_shorter_than_the_grace_is_absorbed_and_a_longer_silence_is_probed(self) -> None:
        clock, probe = Clock(), FakeProbe(NODE_DOWN)
        watch = watch_with(probe, 10.0, clock)
        for now in (0.0, 5.0):
            clock.now = now
            watch.failed(0.1)
        clock.now = 6.0
        watch.answered()
        for now in (12.0, 20.0):
            clock.now = now
            watch.failed(0.1)
        self.assertEqual((probe.seen, watch.disruption), ([], ""), "8 s without an answer is under the 10 s grace")
        clock.now = 23.0
        watch.failed(0.1)
        self.assertEqual(watch.disruption, "the model node stopped answering for 11 s")

    def test_signals_the_probe_answers_void_nothing(self) -> None:
        clock, probe = Clock(), FakeProbe(NODE_UP)
        watch = watch_with(probe, 10.0, clock)
        for now in (0.0, 11.0):
            clock.now = now
            watch.failed(0.1)
        watch.cut()
        watch.silent()
        self.assertEqual((len(probe.seen), watch.disruption), (3, ""))
        clock.now = 12.0
        watch.failed(0.1)
        self.assertEqual(len(probe.seen), 3, "after an answering probe the silence counts from zero again")

    def test_a_full_budget_cut_or_a_silent_call_is_probed_at_once_and_a_late_bound_event_is_set(self) -> None:
        clock = Clock()
        watch = watch_with(FakeProbe(NODE_DOWN), 10.0, clock)
        clock.now = 4.0
        watch.cut()
        self.assertEqual(watch.disruption, "the model node stopped answering for 0 s")
        late = threading.Event()
        watch.bind(late)
        self.assertTrue(late.is_set())
        silent = watch_with(FakeProbe(NODE_DOWN))
        silent.silent()
        self.assertTrue(silent.disruption.startswith("the model node stopped answering"))

    def test_the_grace_is_the_typical_call_never_under_the_least_silence_time(self) -> None:
        model = dataclasses.replace(load_settings(make_project(temp_dir(self) / "p").config_file).model, call_timeout_s=60.0)
        pace = Pace(lambda: model, host=seed_host)
        self.assertEqual(pace.silence_grace_s(), 60.0, "unmeasured: the owner's least silence time")
        for _ in range(20):
            pace.record(300.0, 2000)
        self.assertEqual(pace.silence_grace_s(), 300.0, "measured: the typical call")

    def test_the_probe_time_follows_the_measured_time_to_first_answer(self) -> None:
        model = dataclasses.replace(load_settings(make_project(temp_dir(self) / "p").config_file).model, call_timeout_s=10.0)
        pace = Pace(lambda: model, host=seed_host)
        self.assertEqual(pace.probe_time_s(), 10.0, "unmeasured: the owner's least silence time")
        for _ in range(10):
            pace.record(10.0, 1000)  # 100 tokens a second, answered at once
        for _ in range(2):
            pace.record(60.0, 1000)  # the same reply after 50 s in the node's queue
        self.assertAlmostEqual(pace.first_answer_s(), 50.0)  # type: ignore[arg-type]
        self.assertAlmostEqual(pace.probe_time_s(), 2.5 * 50.0)


# ---------------------------------------------------------------- what the client feeds it


def probing_watch(client: OpenAIChatClient, grace: float = 10.0) -> NodeWatch:
    """A watch whose probe is the client's own, in its own thread."""
    return NodeWatch(lambda: grace, lambda seen: client.probe(seen, 2.0))


class ClientFeedTests(unittest.TestCase):
    def test_a_restart_between_two_calls_is_confirmed_by_the_probe_and_ends_the_next_call(self) -> None:
        node = RestartingNode(self, pong)
        client = node_client(self, node.base_url)
        watch = probing_watch(client)
        with cancel_scope(watch.tripped), watch_scope(watch):
            self.assertEqual(chat(client).content, "pong")
            node.restart(0.0)
            try:
                chat(client)  # the call that sees the new start time; the probe it starts may end it already
            except CallCancelled:
                pass
            watch.wait_for_probe(lambda: None)
            self.assertEqual(watch.disruption, RESTARTED)
            with self.assertRaises(CallCancelled):
                chat(client)

    def test_a_blip_shorter_than_the_grace_is_never_probed(self) -> None:
        node = RestartingNode(self, pong)
        client = node_client(self, node.base_url)
        watch = probing_watch(client, 5.0)
        node.down_for(0.3)
        with cancel_scope(watch.tripped), watch_scope(watch):
            self.assertEqual(chat(client).content, "pong")
        self.assertEqual((watch.probes, watch.disruption), (0, ""))

    def test_429_and_busy_waits_are_no_disruption_even_with_a_tiny_grace(self) -> None:
        node = RestartingNode(self, pong)
        node.too_busy = 4
        loads = iter([99, 99, 99, 99])
        client = node_client(self, node.base_url, gauge=lambda: next(loads, 0), node_busy_ceiling=4, busy_floor_lanes=0)
        watch = probing_watch(client, 0.01)
        with cancel_scope(watch.tripped), watch_scope(watch):
            self.assertEqual(chat(client).content, "pong")
        self.assertEqual((watch.probes, watch.disruption), (0, ""))

    def test_a_real_outage_is_confirmed_by_the_probe_and_ends_the_call(self) -> None:
        client = node_client(self, dead_url(), connect_timeout_s=0.5, metrics_timeout_s=0.5)
        watch = probing_watch(client, 0.3)
        started = time.monotonic()
        with cancel_scope(watch.tripped), watch_scope(watch), self.assertRaises(CallCancelled):
            chat(client)
        self.assertLess(time.monotonic() - started, 15.0)
        self.assertTrue(watch.disruption.startswith("the model node stopped answering for"), watch.disruption)

    def test_a_deadline_cut_is_no_signal(self) -> None:
        node = RestartingNode(self, lambda body: None)  # holds every chat until the test ends
        client, probe = node_client(self, node.base_url), FakeProbe(NODE_DOWN)
        watch = watch_with(probe, 0.01, time.monotonic)
        with watch_scope(watch), llm.deadline_scope(time.monotonic() + 0.4), self.assertRaises(SessionTimeUp):
            chat(client)
        watch.failed(0.1)  # one real failure after it: the cut made no streak for it to join
        self.assertEqual((probe.seen, watch.disruption), ([], ""))

    def test_two_lanes_cut_at_wake_end_are_no_signal(self) -> None:
        node = RestartingNode(self, lambda body: None)
        client, probe = node_client(self, node.base_url), FakeProbe(NODE_DOWN)
        watch = watch_with(probe, 0.01, time.monotonic)
        ended: list[BaseException] = []

        def lane() -> None:
            with watch_scope(watch), llm.deadline_scope(time.monotonic() + 0.4):
                try:
                    chat(client)
                except CallCancelled as error:
                    ended.append(error)

        lanes = [threading.Thread(target=lane) for _ in range(2)]
        for thread in lanes:
            thread.start()
        for thread in lanes:
            thread.join(10)
        self.assertEqual(len(ended), 2)
        self.assertEqual((probe.seen, watch.disruption), ([], ""), "the organism's own deadlines never void its wake")

    def test_a_payload_the_node_refuses_with_5xx_voids_nothing_while_the_probe_answers(self) -> None:
        node = RestartingNode(self, lambda body: {STATUS: 500} if "POISON" in json.dumps(body) else text_reply("pong"))
        client = node_client(self, node.base_url)
        watch, stop = probing_watch(client, 0.2), threading.Event()
        ended: list[BaseException] = []

        def poisoned() -> None:
            with cancel_scope(stop), watch_scope(watch):
                try:
                    client.complete([{"role": "user", "content": "POISON"}], None)
                except CallCancelled as error:
                    ended.append(error)

        worker = threading.Thread(target=poisoned)
        worker.start()
        time.sleep(2.0)
        watch.wait_for_probe(lambda: None)
        stop.set()
        worker.join(10)
        self.assertGreaterEqual(watch.probes, 1, "the 5xx run past the grace made the core look")
        self.assertEqual(watch.disruption, "", "the node answered the core's own probe")
        self.assertEqual(len(ended), 1)

    def test_the_node_answers_only_with_its_model_list_and_a_tiny_chat(self) -> None:
        bodies: list[dict[str, object]] = []
        node = RestartingNode(self, lambda body: bodies.append(body) or text_reply("pong"))  # type: ignore[func-returns-value]
        client = node_client(self, node.base_url)
        self.assertTrue(client.answers())
        self.assertEqual(client.discovered_model, "restarting-model")
        self.assertEqual(bodies[0]["max_tokens"], 1)
        node.down_for(30.0)
        self.assertFalse(client.answers())

    def test_the_probe_says_up_down_or_restarted(self) -> None:
        node = RestartingNode(self, pong)
        client = node_client(self, node.base_url)
        self.assertEqual(client.probe(frozenset({FIRST_START}), 2.0), NODE_UP)
        self.assertEqual(client.probe(frozenset({FIRST_START - 9.0}), 2.0), NODE_RESTARTED)
        node.down_for(30.0)
        self.assertEqual(client.probe(frozenset({FIRST_START}), 2.0), NODE_DOWN)


# ---------------------------------------------------------------- the wait for the node


class AwaitNodeTests(unittest.TestCase):
    def test_the_wait_backs_off_until_the_node_answers(self) -> None:
        answers, slept = iter([False, False, True]), []
        ok = await_node(lambda: next(answers), lambda attempt: 2.0 ** attempt, lambda: False, slept.append, 0.5)
        self.assertTrue(ok)
        self.assertEqual(sum(slept), 1.0 + 2.0, "the client's backoff between tries, slept in short ticks")
        self.assertLessEqual(max(slept), 0.5)

    def test_a_shutdown_ends_the_wait_at_once(self) -> None:
        stops = iter([False, True])
        self.assertFalse(await_node(lambda: False, lambda attempt: 60.0, lambda: next(stops, True), lambda seconds: None, 0.5))


# ---------------------------------------------------------------- the wake and the runner


class RestartScript:
    """The main session writes a file and starts a lane that waits on the node; its second call restarts the node.
    Later wakes finish at once. Records the first prompt of every main session."""

    def __init__(self) -> None:
        self.node: RestartingNode | None = None
        self.main_calls = 0
        self.first_prompts: list[str] = []
        self.at_restart: Callable[[], None] = lambda: None

    def __call__(self, body: dict[str, object]) -> dict[str, object] | None:
        messages: list[dict[str, object]] = body["messages"]  # type: ignore[assignment]
        if "tools" not in body:
            return text_reply("pong")
        if LANE_PREAMBLE.strip() in str(messages[0]["content"]):
            return None  # held until the node restarts
        self.main_calls += 1
        if len(messages) == 2:
            self.first_prompts.append(str(messages[1]["content"]))
        if self.main_calls == 1:
            return calls_reply(("write_file", {"path": "self/void_probe.md", "content": "half done"}),
                               ("spawn_lane", {"role": "helper", "task": "wait for the node"}))
        if self.main_calls == 2:
            self.node.restart(0.5)  # type: ignore[union-attr]
            threading.Timer(0.1, self.at_restart).start()  # after this reply is in, before the restart is seen
            return calls_reply(("wait_lanes", {"timeout_s": 60}))
        return calls_reply(FINISH)


def driver_status(runner: Runner) -> dict[str, object]:
    return runner.steering.driver.store.table(STATUS_FILE)


class VoidedWakeTests(unittest.TestCase):
    def test_a_restart_mid_wake_voids_it_and_a_fresh_wake_follows_once_the_node_answers(self) -> None:
        script = RestartScript()
        node = RestartingNode(self, script)
        script.node = node
        runner = node_runner(self, node.base_url)
        script.at_restart = lambda: runner.speed._record_cut(1.0, 10.0)  # a call cut while the node went down
        hold_an_exam(runner)
        before = (driver_status(runner), runner.org.dynamics().tuning.status(), runner.org.dynamics().loops.status(),
                  read_options(runner.paths.options))
        started = time.monotonic()
        self.assertEqual(runner.loop(max_wakes=1), 0)
        self.assertLess(time.monotonic() - started, 60.0, "the wake ended at once, not after its time")
        voided = runner.org.journal.history.tail(5)[-1]
        self.assertEqual((voided["wake"], voided["verdict"], voided["end_reason"]), (1, VOIDED, RESTARTED))
        self.assertIn("voided", str(voided["reason"]))
        self.assertFalse((runner.paths.body / "self" / "void_probe.md").exists(), "the body is back to its start")
        self.assertEqual(runner.org.pool.in_use(), 0, "every lane ended")
        self.assertIn(f"VOIDED: {voided['reason']}", (runner.paths.body / "memory" / "journal.md").read_text(encoding="utf-8"))
        pending = runner.org.exams().pending()
        self.assertEqual((pending["wake"], pending["held_after"], pending["holds"]), (1, 1, 1), "held, not counted as a hold")  # type: ignore[index]
        self.assertEqual(graded_exams(runner), [], "never graded from a voided wake")
        after = (driver_status(runner), runner.org.dynamics().tuning.status(), runner.org.dynamics().loops.status(),
                 read_options(runner.paths.options))
        self.assertEqual(after, before, "no Driver count or backoff, no self-tuning, no loop count")
        self.assertTrue(runner._node_ready(), "the wait for the node after a restart")
        floor = runner.org.settings.model.call_deadline_s
        self.assertEqual(runner.org.pace().call_budget_s(), floor, "a restart void carries no doubling")
        self.assertEqual(Pace.from_log(runner.speed.log, lambda: runner.org.settings.model, host=seed_host).call_budget_s(), floor)
        self.assertEqual(runner.loop(max_wakes=1), 0)
        fresh = runner.org.journal.history.tail(5)[-1]
        self.assertEqual(fresh["wake"], 2)
        self.assertNotEqual(fresh["verdict"], VOIDED)
        note = script.first_prompts[-1]
        self.assertIn("voided", note)
        self.assertIn(RESTARTED, note)
        self.assertIn("This exam is still open", note)

    def test_shutdown_during_the_wait_for_the_node_exits_promptly(self) -> None:
        runner = node_runner(self, dead_url())
        watch = watch_with(FakeProbe(NODE_RESTARTED), 1.0)
        watch.saw_start(FIRST_START)
        watch.saw_start(FIRST_START + 1.0)
        runner.org.node_watch = watch
        seen: list[object] = []

        def stop() -> None:
            seen.append(runner.org.live.snapshot().get("state"))
            runner.paths.shutdown_flag.write_text("stop", encoding="utf-8")

        threading.Timer(1.0, stop).start()
        started = time.monotonic()
        self.assertEqual(runner.loop(max_wakes=1), 0)
        self.assertLess(time.monotonic() - started, 6.0)
        self.assertEqual(seen, [WAITING_FOR_NODE])
        self.assertEqual(runner.org.journal.history.tail(5), [], "no wake ran against a node that never answered")
        self.assertTrue(runner.paths.heartbeat.is_file(), "the heartbeat was kept while waiting")


    def test_a_pause_pressed_during_the_wait_for_the_node_holds_the_next_wake(self) -> None:
        """F22: the owner paused from the dashboard while the node was down; once it answered, the runner woke anyway."""
        node = RestartingNode(self, pong)
        node.down_for(1.5)
        runner = node_runner(self, node.base_url)
        watch = watch_with(FakeProbe(NODE_RESTARTED), 1.0)
        watch.saw_start(FIRST_START)
        watch.saw_start(FIRST_START + 1.0)
        runner.org.node_watch = watch
        timers = [threading.Timer(0.5, lambda: runner.paths.stop_flag.write_text("paused from the dashboard\n", encoding="utf-8")),
                  threading.Timer(4.0, lambda: runner.paths.shutdown_flag.write_text("stop", encoding="utf-8"))]
        for timer in timers:
            self.addCleanup(timer.cancel)
            timer.start()
        self.assertEqual(runner.loop(max_wakes=1), 0)
        self.assertEqual(runner.org.journal.history.tail(5), [], "no wake ran while the owner's pause was on")
        self.assertIsNone(runner.org.node_watch, "the node was seen to answer before the pause held the wake")


class StartAfterCutsTests(unittest.TestCase):
    def test_a_runner_starts_when_its_speed_log_ends_with_cut_calls(self) -> None:
        """F23: a node outage left cut calls in state/speed.jsonl; every start then crashed in Runner.__init__,
        because replaying a cut read the model settings through self.org before the organism existed."""
        first = make_runner(self, object())
        floor = first.org.settings.model.call_deadline_s
        first.speed._record_cut(floor, floor)  # a call cut at the floor while the node was down, as the log holds it
        again = Runner(first.paths, first.org.settings, FakeSandbox(first.paths.root, first.paths.body), FakeFence(),
                       client_factory=lambda model, stop: object())  # type: ignore[arg-type,return-value]
        self.assertGreater(again.org.pace().call_budget_s(), floor, "the replayed cut still carries its doubling")


class SlowNodeTests(unittest.TestCase):
    def test_a_slow_node_that_answers_voids_nothing(self) -> None:
        """Every chat call needs three times the least call time: its cuts make the core probe, the node answers the
        probe at once, so nothing is voided and the doubled call gets its answer."""

        def slow(body: dict[str, object]) -> dict[str, object]:
            if "tools" in body:
                time.sleep(1.2)
                return calls_reply(FINISH)
            return text_reply("pong")

        node = RestartingNode(self, slow)
        runner = node_runner(self, node.base_url, call_timeout_s=0.4, call_deadline_s=0.4)
        self.assertEqual(runner.loop(max_wakes=2), 0)
        verdicts = [row["verdict"] for row in runner.org.journal.history.tail(5)]
        self.assertEqual(len(verdicts), 2)
        self.assertNotIn(VOIDED, verdicts)
        self.assertGreater(runner.org.pace().call_budget_s(), 1.2, "the pace learnt the answer")


class CarriedCutTests(unittest.TestCase):
    def pace(self) -> tuple[Pace, SpeedMeter, Callable[[], object]]:
        model = dataclasses.replace(load_settings(make_project(temp_dir(self) / "p").config_file).model, call_deadline_s=10.0)
        log = JsonlLog(temp_dir(self) / "speed.jsonl", 1_000_000)
        pace = Pace.from_log(log, lambda: model, host=seed_host)
        return pace, SpeedMeter(ScriptedClient(), log, pace=pace), lambda: Pace.from_log(log, lambda: model, host=seed_host)

    def test_a_cut_carries_twice_its_time_across_wakes_until_an_answer(self) -> None:
        pace, meter, reloaded = self.pace()
        meter._record_cut(10.0, 10.0)
        self.assertEqual(pace.call_budget_s(), 20.0)
        self.assertEqual(reloaded().call_budget_s(), 20.0, "kept with the speed state")
        for budget in (20.0, 40.0, 80.0, 160.0, 320.0):
            meter._record_cut(budget, budget)
        self.assertEqual(pace.call_budget_s(), 10.0 * 2 ** llm.MAX_TIME_DOUBLINGS, "never past the doublings")
        pace.record(30.0, 100)
        self.assertEqual(pace.call_budget_s(), 2.5 * 30.0, "the answer clears it and the pace learns from it")

    def test_forgetting_the_cuts_is_kept_too(self) -> None:
        pace, meter, reloaded = self.pace()
        meter._record_cut(10.0, 10.0)
        pace.forget_cuts()
        self.assertEqual((pace.call_budget_s(), reloaded().call_budget_s()), (10.0, 10.0))


class Killed(BaseException):
    """The runner process dying mid-wake: nothing after it runs."""


class RunnerStoppedTests(unittest.TestCase):
    def test_a_runner_stopped_mid_wake_starts_fresh_with_the_body_restored(self) -> None:
        def die(messages: list[dict[str, object]], tools: object) -> ModelReply:
            raise Killed()

        runner = make_runner(self, ScriptedClient())
        hold_an_exam(runner)
        exam = runner.paths.body / "world" / "exam_1"
        issued = {path.relative_to(exam).as_posix(): path.read_bytes() for path in exam.rglob("*") if path.is_file()}
        solution = f"world/exam_1/{runner.org.exams().pending()['tasks'][0]['task_id']}/solution.py"  # type: ignore[index]
        (runner.paths.body / "world" / "keep.md").write_text("other world content", encoding="utf-8")
        runner.speed.inner = ScriptedClient([tool("write_file", path="self/half.md", content="half"),
                                             tool("write_file", path=solution, content="def solve(x):\n    return x\n"),
                                             tool("write_file", path="world/exam_1/notes.md", content="half way"), die])
        with self.assertRaises(Killed):
            runner.loop(max_wakes=1)
        self.assertTrue((runner.paths.body / "self" / "half.md").exists())
        self.assertEqual(runner.org.journal.history.tail(5), [])
        prompts: list[str] = []

        def first(messages: list[dict[str, object]], tools: object) -> ModelReply:
            prompts.append(str(messages[1]["content"]))
            left = {path.relative_to(exam).as_posix(): path.read_bytes() for path in exam.rglob("*") if path.is_file()}
            self.assertEqual(left, issued, "the next wake starts the exam as the core issued it")
            return finish()

        again = Runner(runner.paths, fast_settings(runner.paths), FakeSandbox(runner.paths.root, runner.paths.body), FakeFence(),
                       client_factory=lambda model, stop: ScriptedClient([first]))
        again.org.sandbox_ok = True
        self.assertEqual(again.loop(max_wakes=1), 0)
        rows = again.org.journal.history.tail(5)
        self.assertEqual([(row["wake"], row["verdict"]) for row in rows][0], (1, VOIDED))
        self.assertEqual(rows[0]["end_reason"], "the runner stopped mid-wake")
        self.assertEqual(rows[1]["wake"], 2)
        self.assertFalse((again.paths.body / "self" / "half.md").exists())
        self.assertIn("the runner stopped mid-wake", prompts[0])
        self.assertIn("This exam is still open", prompts[0])
        self.assertEqual([row["wake"] for row in graded_exams(again)], [2], "graded after the fresh wake, never from the voided one")
        self.assertEqual(len(prompts), 1)
        self.assertEqual((again.paths.body / "world" / "keep.md").read_text(encoding="utf-8"), "other world content")
        self.assertFalse((again.paths.body / solution).exists(), "graded on what the next wake wrote: nothing")


# ---------------------------------------------------------------- a voided wake is no evidence


class EvidenceTests(unittest.TestCase):
    def test_a_voided_verdict_is_not_kept(self) -> None:
        self.assertFalse(Verdict(VOIDED, "", "node").kept)

    def test_the_history_summary_skips_voided_wakes_but_counts_their_numbers(self) -> None:
        rows = [{"wake": 1, "verdict": "KEPT"}, {"wake": 2, "verdict": "REVERTED"}, {"wake": 3, "verdict": VOIDED, "urge": "EXAM"}]
        summary = summarize_history(rows, 10, REWARD_WORLD)
        self.assertEqual((summary.last_verdict, summary.reverts_in_row, summary.kept_since_exam, summary.wakes), ("REVERTED", 1, 1, 3))

    def test_self_tuning_takes_no_sample_from_a_voided_wake(self) -> None:
        project = Project(self)
        live = [{"steps": 10, "end_reason": "finish", "wall_s": 1000.0, "tokens_out": 5000} for _ in range(10)]
        voided = [{"verdict": VOIDED, "steps": 30, "end_reason": RESTARTED, "wall_s": 9000.0, "tokens_out": 900} for _ in range(5)]
        Tuning(project.paths, project.current).self_tune(live + voided, None, None, host=seed_host())
        self.assertEqual(read_options(project.paths.options)["wake_timeout_s"], 2800.0, "only the live wakes count")

    def test_a_driver_run_cut_by_a_disruption_is_no_failed_run(self) -> None:
        watch = watch_with(FakeProbe(NODE_RESTARTED))
        seen: list[object] = []

        class Disrupted:
            def complete(self, messages: list[dict[str, object]], tools: object) -> ModelReply:
                seen.append(getattr(llm._scope, "watch", None))
                watch.saw_start(FIRST_START)
                watch.saw_start(FIRST_START + 1.0)
                raise CallCancelled("the node restarted")

        org = make_org(self, Disrupted())
        org.node_watch = watch  # type: ignore[attr-defined]
        driver = Driver(org, speed_log(org.paths, 1_000_000), lambda: books_for(org)[0])  # type: ignore[arg-type]
        driver.store.write(STATUS_FILE, {"wakes_since_run": 7, "failures": 0})
        self.assertTrue(driver.run("count", 7).startswith("skipped"))
        self.assertEqual(seen, [watch], "the Driver's calls feed the wake's watch")
        status = driver.store.table(STATUS_FILE)
        self.assertEqual((status.get("failures"), status.get("retry"), status.get("wakes_since_run")), (0, None, 7))


class VoidHoldTests(unittest.TestCase):
    def test_an_exam_held_through_voids_is_graded_as_it_stands_after_the_cap(self) -> None:
        exams = make_runner(self, ScriptedClient()).org.exams()
        exams.open_exam(1)
        for wake in range(1, VOID_HOLDS_MAX + 1):
            exams.reopen(wake)
            self.assertIn("stays open", exams.hold_voided(wake))
        exams.reopen(VOID_HOLDS_MAX + 1)
        line = exams.hold_voided(VOID_HOLDS_MAX + 1)
        self.assertTrue(line.startswith("exam 1 (practice):"), line)
        self.assertIsNone(exams.pending(), "graded and closed")

    def test_a_world_junction_is_never_followed(self) -> None:
        runner = make_runner(self, ScriptedClient())
        exams = runner.org.exams()
        exams.open_exam(1)
        exams.reopen(1)
        canary = temp_dir(self) / "canary"
        for number in range(1, 23):
            (canary / f"exam_{number}").mkdir(parents=True)
            (canary / f"exam_{number}" / "keep.txt").write_text("canary", encoding="utf-8")
        world = runner.paths.body / "world"
        remove_tree(world)
        make_junction(world, canary)
        exams.hold_voided(1)
        exams._prune()
        kept = sorted(path.parent.name for path in canary.rglob("keep.txt"))
        self.assertEqual(len(kept), 22, "nothing behind the junction was deleted")

    def test_a_broken_reissue_still_voids_the_wake_and_restores_the_body(self) -> None:
        runner = make_runner(self, ScriptedClient())
        hold_an_exam(runner)
        runner.org.exams().reopen(1)
        write_state(runner.paths.state / WAKE_OPEN_FILE, {"wake": 1, "urge": "IMPROVE"})
        (runner.paths.body / "self" / "half.md").write_text("half", encoding="utf-8")
        with mock.patch("core.exams.world.generate", side_effect=TypeError("generate broke")):
            self.assertEqual(void_interrupted_wake(runner.org), 1)
        row = runner.org.journal.history.tail(1)[0]
        self.assertEqual((row["wake"], row["verdict"]), (1, VOIDED))
        self.assertFalse((runner.paths.body / "self" / "half.md").exists())
        self.assertEqual(runner.org.exams().pending()["held_after"], 1)  # type: ignore[index]


class VoidAlarmTests(unittest.TestCase):
    def test_three_voided_wakes_in_a_row_open_an_alarm_and_a_judged_wake_closes_it(self) -> None:
        runner = make_runner(self, ScriptedClient())
        for wake in (1, 2, 3):
            runner.org.journal.history.append({"wake": wake, "verdict": VOIDED})
            runner._steer(wake, SimpleNamespace(verdict=VOIDED), 1.0)
            opened = [entry.get("name") for entry in open_alarms(runner.paths)]
            self.assertEqual(VOIDS in opened, wake == 3, opened)
        self.assertEqual(runner.loop(max_wakes=1), 0)
        self.assertNotIn(VOIDS, [entry.get("name") for entry in open_alarms(runner.paths)])


class RestartCarryTests(unittest.TestCase):
    def test_the_wait_after_a_restart_drops_the_carried_doubling(self) -> None:
        runner = make_runner(self, ScriptedClient())
        watch = watch_with(FakeProbe(NODE_RESTARTED))
        watch.saw_start(FIRST_START)
        watch.saw_start(FIRST_START + 1.0)
        runner.org.node_watch = watch
        runner.org.pace().record_cut(50.0)
        self.assertIsNotNone(runner.org.pace().carried_s())
        self.assertTrue(runner._node_ready())
        self.assertIsNone(runner.org.pace().carried_s())


class DashboardTests(unittest.TestCase):
    def test_a_voided_wake_has_its_own_tone(self) -> None:
        self.assertIn("VOIDED: 'voided'", PAGE)
        self.assertIn(".chip.voided", PAGE)
        self.assertIn(".entry.voided", PAGE)


if __name__ == "__main__":
    unittest.main()
