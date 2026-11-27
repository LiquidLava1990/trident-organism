"""The MCP client: stdio and streamable HTTP, bounded messages, timeouts, crashes and a clean shutdown."""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest

from org_helpers import temp_dir
from org_pores_helpers import FAKE_MCP, FakeWeb, drip_server, json_reply

from core.mcp_client import HttpTransport, McpCallError, McpClient, McpError, ServerSpec, read_servers, result_text, write_servers


class StdioTests(unittest.TestCase):
    def start(self, mode: str, max_bytes: int = 1_000_000) -> McpClient:
        self.log = temp_dir(self) / "calls.jsonl"
        client = McpClient.start(ServerSpec(mode, sys.executable, (str(FAKE_MCP), mode, str(self.log))), 20.0, max_bytes)
        self.addCleanup(client.close)
        return client

    def test_initialize_list_and_call(self) -> None:
        client = self.start("rea")
        self.assertEqual(client.server_info.get("name"), "fake-rea")
        self.assertEqual([tool["name"] for tool in client.list_tools()], ["inspect_web_page", "analyze_binary"])
        result = client.call_tool("inspect_web_page", {"url": "https://example.com/"})
        self.assertFalse(result.is_error)
        self.assertEqual(json.loads(result.text), {"url": "https://example.com/"})

    def test_a_tool_error_is_flagged_not_raised(self) -> None:
        result = self.start("rea").call_tool("analyze_binary", {"path": "fail"})
        self.assertTrue(result.is_error)
        self.assertTrue(result.text.startswith("could not open it"), result.text)

    def test_a_refused_request_is_a_call_error(self) -> None:
        client = self.start("rea")
        with self.assertRaises(McpCallError):
            client._request("no/such/method", {})

    def test_a_crashing_server_raises_and_stays_failed(self) -> None:
        client = self.start("ss")
        with self.assertRaises(McpError) as caught:
            client.call_tool("browser", {"commands": "CRASH", "session_key": "k"})
        self.assertNotIsInstance(caught.exception, McpCallError)
        self.assertIn("ended", str(caught.exception))
        with self.assertRaises(McpError):
            client.list_tools()

    def test_an_oversize_message_is_refused(self) -> None:
        client = self.start("ss", max_bytes=100_000)
        with self.assertRaises(McpError) as caught:
            client.call_tool("browser", {"commands": "HUGE", "session_key": "k"})
        self.assertIn("over 100000 bytes", str(caught.exception))

    def test_a_deeply_nested_message_fails_the_call_at_once_and_keeps_the_client_answering_errors(self) -> None:
        client = McpClient.start(ServerSpec("ss", sys.executable, (str(FAKE_MCP), "ss", str(temp_dir(self) / "c.jsonl"))), 30.0, 1_000_000)
        self.addCleanup(client.close)
        started = time.monotonic()
        with self.assertRaises(McpError) as caught:
            client.call_tool("browser", {"commands": "DEEP", "session_key": "k"})
        self.assertLess(time.monotonic() - started, 10, "pending requests fail at once, not at the timeout")
        self.assertIn("nested", str(caught.exception))
        started = time.monotonic()
        with self.assertRaises(McpError):
            client.list_tools()
        self.assertLess(time.monotonic() - started, 5)

    def test_a_server_that_dies_at_start_is_an_error(self) -> None:
        with self.assertRaises(McpError):
            McpClient.start(ServerSpec("die", sys.executable, (str(FAKE_MCP), "die", "unused")), 10.0, 1000)

    def test_close_ends_the_child(self) -> None:
        client = self.start("rea")
        process = client.transport._process  # type: ignore[attr-defined]
        client.close()
        self.assertIsNotNone(process.poll())

    def test_a_missing_command_is_an_error(self) -> None:
        with self.assertRaises(McpError) as caught:
            McpClient.start(ServerSpec("x", str(temp_dir(self) / "missing.exe")), 5.0, 1000)
        self.assertIn("setup", str(caught.exception))


class HttpTests(unittest.TestCase):
    def serve(self, events: bool) -> FakeWeb:
        def mcp(path: str, body: bytes) -> tuple[int, dict[str, str], bytes]:
            if not body:  # the DELETE that ends the session
                return 200, {}, b""
            message = json.loads(body)
            if "id" not in message:
                return 202, {}, b""
            result = {"serverInfo": {"name": "rea"}, "protocolVersion": "2025-06-18"} if message["method"] == "initialize" \
                else {"tools": [{"name": "inspect_web_page"}]}
            data = json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result})
            if not events:
                return json_reply(json.loads(data))
            stream = f"event: message\ndata: {data}\n\n".encode("utf-8")
            return 200, {"Content-Type": "text/event-stream", "Mcp-Session-Id": "s1"}, stream

        return FakeWeb(self, {"/mcp": mcp})

    def test_json_answers(self) -> None:
        web = self.serve(events=False)
        client = McpClient.start(ServerSpec("rea", url=web.base + "/mcp"), 10.0, 100_000)
        self.assertEqual(client.server_info["name"], "rea")
        self.assertEqual(client.list_tools()[0]["name"], "inspect_web_page")
        client.close()

    def test_event_stream_answers_and_session_end(self) -> None:
        web = self.serve(events=True)
        client = McpClient.start(ServerSpec("rea", url=web.base + "/mcp"), 10.0, 100_000)
        self.assertEqual(client.list_tools()[0]["name"], "inspect_web_page")
        client.close()
        self.assertEqual(web.requests[-1][0], "DELETE", "the session is ended, the server keeps running")

    def test_an_event_stream_that_drips_stops_at_the_request_deadline(self) -> None:
        port = drip_server(self, b"HTTP/1.1 200 OK\r\nContent-Type: text/event-stream\r\n\r\ndata: {", 0.05)
        transport = HttpTransport(f"http://127.0.0.1:{port}/mcp", 1_000_000)
        failure: list[BaseException] = []

        def ask() -> None:
            try:
                transport.request({"jsonrpc": "2.0", "id": 1, "method": "tools/list", "params": {}}, 2.0)
            except McpError as error:
                failure.append(error)

        worker = threading.Thread(target=ask, daemon=True)
        worker.start()
        worker.join(8.0)
        self.assertFalse(worker.is_alive(), "a dripping stream held the read past the request deadline")
        self.assertIn("did not finish", str(failure[0]))

    def test_no_server_is_an_error(self) -> None:
        web = self.serve(events=False)
        url = web.base + "/mcp"
        web.server.shutdown()
        web.server.server_close()
        with self.assertRaises(McpError):
            McpClient.start(ServerSpec("rea", url=url), 2.0, 1000)


class RegistryTests(unittest.TestCase):
    def test_round_trip_and_bad_entries_skipped(self) -> None:
        path = temp_dir(self) / "mcp_servers.json"
        specs = [ServerSpec("a", "node", ("server.mjs",)), ServerSpec("b", url="http://127.0.0.1:1/mcp", path_map=(("X", "/mnt/x"),))]
        write_servers(path, specs)
        self.assertEqual(read_servers(path), {"a": specs[0], "b": specs[1]})
        path.write_text(json.dumps({"servers": [{"name": "c"}, {"name": "d", "command": "x", "url": "y"}, "junk"]}), encoding="utf-8")
        self.assertEqual(read_servers(path), {})

    def test_result_text_names_what_it_does_not_show(self) -> None:
        text = result_text({"content": [{"type": "text", "text": "a"}, {"type": "image", "data": "zz"}]})
        self.assertEqual(text, "a\n[image content not shown]")


if __name__ == "__main__":
    unittest.main()
