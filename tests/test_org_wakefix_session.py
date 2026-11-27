"""Review fixes in the session loop and the model client: R5 malformed tool calls, R7 bounded calls,
B4 cancellation inside the client, and compaction that always makes progress.

Every server here is a local 127.0.0.1 test server started by the test itself.
"""

from __future__ import annotations

import dataclasses
import json
import socket
import socketserver
import threading
import time
import unittest
from collections.abc import Callable

from org_helpers import ScriptedClient, finish, make_project, temp_dir, tool

from core.lanes import Session, SessionLimits
from core.llm import CallCancelled, ModelCallLimit, ModelReply, OpenAIChatClient, ToolCall, _parse_reply, _request, cancel_scope
from core.settings import load_settings
from core.tools import FinishReport
from core.vitals import EnergyMeter


class RecordingTools:
    def __init__(self) -> None:
        self.finished: FinishReport | None = None
        self.calls: list[tuple[str, object]] = []

    def schemas(self) -> list[dict[str, object]]:
        return [{"type": "function", "function": {"name": "noop"}}]

    def call(self, name: str, arguments: object) -> str:
        self.calls.append((name, arguments))
        if name == "finish":
            self.finished = FinishReport("done", "", "")
        return "ok"


class RawServer(socketserver.ThreadingTCPServer):
    """A 127.0.0.1 server whose handler writes whatever `respond` wants to the raw socket."""

    daemon_threads = True
    allow_reuse_address = False

    def __init__(self, respond: Callable[[socket.socket, bytes], None]) -> None:
        self.respond = respond
        self.stopping = threading.Event()
        super().__init__(("127.0.0.1", 0), _RawHandler)
        threading.Thread(target=self.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"

    def close(self) -> None:
        self.stopping.set()
        self.shutdown()
        self.server_close()


class _RawHandler(socketserver.BaseRequestHandler):
    def handle(self) -> None:
        self.request.settimeout(5)
        data = b""
        while b"\r\n\r\n" not in data:
            chunk = self.request.recv(65536)
            if not chunk:
                return
            data += chunk
        try:
            self.server.respond(self.request, data)  # type: ignore[attr-defined]
        except OSError:
            return


def http_response(status: int, body: bytes) -> bytes:
    return f"HTTP/1.1 {status} X\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n".encode() + body


def start_server(test: unittest.TestCase, respond: Callable[[socket.socket, bytes], None]) -> RawServer:
    server = RawServer(respond)
    test.addCleanup(server.close)
    return server


class MalformedToolCallTests(unittest.TestCase):
    """R5: nothing a model can emit may raise out of the session loop."""

    def raw(self, *calls: object) -> dict[str, object]:
        return {"choices": [{"message": {"content": None, "tool_calls": list(calls)}}], "usage": {"prompt_tokens": 5}}

    def test_parse_accepts_object_arguments_and_flags_broken_calls(self) -> None:
        reply = _parse_reply(self.raw(
            {"id": "a", "function": {"name": "noop", "arguments": {"x": 1}}},
            {"id": "b"},
            {"id": "c", "function": {"arguments": "{}"}},
            {"id": "d", "function": {"name": "noop", "arguments": 7}},
            "not even an object",
        ))
        first = reply.tool_calls[0]
        self.assertEqual((first.name, json.loads(first.arguments), first.problem), ("noop", {"x": 1}, ""))
        for call in reply.tool_calls[1:]:
            self.assertTrue(call.problem, call)
        json.dumps(reply.as_message())

    def test_odd_usage_and_content_never_raise(self) -> None:
        reply = _parse_reply({"choices": [{"message": {"content": ["x"], "tool_calls": {"id": "z"}}}], "usage": "lots"})
        self.assertIsNone(reply.prompt_tokens)
        self.assertIsInstance(reply.content, str)
        self.assertTrue(reply.tool_calls and reply.tool_calls[0].problem)

    def test_session_tells_the_model_what_was_wrong_and_continues(self) -> None:
        broken = ModelReply(None, [ToolCall("bad1", "invalid_tool_call", "{}", "the tool call has no function object")], 10)
        client = ScriptedClient([broken, finish()])
        tools = RecordingTools()
        messages: list[dict[str, object]] = [{"role": "system", "content": "g"}, {"role": "user", "content": "c"}]
        outcome = Session(client, tools, messages, SessionLimits(10, 60, 10**6, 3), energy=EnergyMeter()).run()
        self.assertEqual(outcome.end_reason, "finish")
        answer = next(message for message in messages if message.get("tool_call_id") == "bad1")
        self.assertIn("malformed", str(answer["content"]))
        self.assertNotIn("invalid_tool_call", [name for name, _ in tools.calls])

    def test_a_raising_tool_runner_does_not_end_the_session(self) -> None:
        class Exploding(RecordingTools):
            def call(self, name: str, arguments: object) -> str:
                if name == "noop":
                    raise TypeError("boom")
                return super().call(name, arguments)

        client = ScriptedClient([tool("noop"), finish()])
        outcome = Session(client, Exploding(), [], SessionLimits(10, 60, 10**6, 3), energy=EnergyMeter()).run()
        self.assertEqual(outcome.end_reason, "finish")


class BoundedCallTests(unittest.TestCase):
    """R7: a total deadline and a response size cap per call, both retryable."""

    def test_oversized_response_is_refused(self) -> None:
        server = start_server(self, lambda sock, _: sock.sendall(http_response(200, b"x" * 300000)))
        with self.assertRaises(ModelCallLimit) as caught:
            _request("GET", server.url + "/v1/models", None, connect_timeout_s=2, read_timeout_s=2, deadline_s=10, max_bytes=100000)
        self.assertIn("100000", str(caught.exception))

    def test_slow_dribble_ends_at_the_total_deadline(self) -> None:
        def dribble(sock: socket.socket, _: bytes) -> None:
            sock.sendall(b"HTTP/1.1 200 OK\r\nContent-Length: 100000\r\n\r\n")
            while not server.stopping.is_set():
                sock.sendall(b"x")
                time.sleep(0.1)

        server = start_server(self, dribble)
        started = time.monotonic()
        with self.assertRaises(ModelCallLimit) as caught:
            _request("GET", server.url + "/v1/models", None, connect_timeout_s=2, read_timeout_s=5, deadline_s=1.0, max_bytes=10**6)
        self.assertLess(time.monotonic() - started, 4.0)
        self.assertIn("deadline", str(caught.exception))


class ClientTestBase(unittest.TestCase):
    def client(self, url: str, **model: object) -> OpenAIChatClient:
        paths = make_project(temp_dir(self) / "proj")
        settings = load_settings(paths.config_file).model
        fast = {"base_url": url + "/v1", "busy_poll_s": 0.05, "backoff_initial_s": 0.05, "backoff_cap_s": 0.1,
                "connect_timeout_s": 2.0, "call_timeout_s": 2.0, "metrics_timeout_s": 2.0}
        return OpenAIChatClient(dataclasses.replace(settings, **(fast | model)), should_stop=lambda: False)

    def cancel_after(self, seconds: float) -> threading.Event:
        event = threading.Event()
        timer = threading.Timer(seconds, event.set)
        timer.daemon = True
        timer.start()
        self.addCleanup(timer.cancel)
        return event


class CancelInsideTheClientTests(ClientTestBase):
    """B4: the node wait and the retry loop end when the wake is cancelled."""

    def test_node_wait_ends_on_cancel(self) -> None:
        metrics = b"vllm:num_requests_running 100\nvllm:num_requests_waiting 100\n"
        server = start_server(self, lambda sock, _: sock.sendall(http_response(200, metrics)))
        client = self.client(server.url)
        started = time.monotonic()
        with cancel_scope(self.cancel_after(0.3)), self.assertRaises(CallCancelled):
            client.complete([{"role": "user", "content": "hi"}], None)
        self.assertLess(time.monotonic() - started, 5.0)

    def test_retry_loop_ends_on_cancel(self) -> None:
        server = start_server(self, lambda sock, _: sock.sendall(http_response(503, b"busy")))
        client = self.client(server.url)
        with cancel_scope(self.cancel_after(0.3)), self.assertRaises(CallCancelled):
            client.complete([{"role": "user", "content": "hi"}], None)

    def test_retry_backoff_has_jitter(self) -> None:
        client = self.client("http://127.0.0.1:9", backoff_initial_s=4.0, backoff_cap_s=300.0)
        delays = [client.backoff_delay(3) for _ in range(30)]
        self.assertTrue(all(16.0 <= delay <= 32.0 for delay in delays), delays)
        self.assertGreater(len(set(delays)), 5)


class CompactionProgressTests(unittest.TestCase):
    """NIT: a kept tail that alone is over the threshold must not compact on every step."""

    def test_compaction_stops_repeating_when_it_cannot_shrink(self) -> None:
        """Each call differs (its "n"), so the repeat guard (test_org_flight) never ends this session early."""
        heavy = [ModelReply(None, [ToolCall(f"h{n}", "noop", f'{{"n": {n}}}')], 10**6) for n in range(12)]
        client = ScriptedClient([*heavy, finish()])
        messages: list[dict[str, object]] = [{"role": "system", "content": "g"}, {"role": "user", "content": "c"}]
        outcome = Session(client, RecordingTools(), messages, SessionLimits(50, 60, 1000, 4), energy=EnergyMeter()).run()
        self.assertEqual(outcome.end_reason, "finish")
        self.assertLessEqual(outcome.compactions, 4)

    def test_compaction_fires_again_after_room_was_made(self) -> None:
        replies = [ModelReply(None, [ToolCall("a", "noop", "{}")], 5000), ModelReply(None, [ToolCall("b", "noop", "{}")], 10),
                   ModelReply(None, [ToolCall("c", "noop", "{}")], 5000), finish()]
        client = ScriptedClient(replies)
        outcome = Session(client, RecordingTools(), [], SessionLimits(50, 60, 1000, 3), energy=EnergyMeter()).run()
        self.assertEqual(outcome.compactions, 2)


if __name__ == "__main__":
    unittest.main()
