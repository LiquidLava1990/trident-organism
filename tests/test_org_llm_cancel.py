"""Cancelling a wake aborts a model call already in flight, so a cancelled lane never holds the node."""

from __future__ import annotations

import socket
import threading
import time
import unittest

from core.llm import CallCancelled, _request, cancel_scope


class SilentNode:
    """Accepts connections and never answers, like a node busy generating a long reply."""

    def __init__(self) -> None:
        self.server = socket.create_server(("127.0.0.1", 0))
        self.port = self.server.getsockname()[1]
        self.held: list[socket.socket] = []
        threading.Thread(target=self._accept, daemon=True).start()

    def _accept(self) -> None:
        try:
            while True:
                self.held.append(self.server.accept()[0])
        except OSError:
            return

    def close(self) -> None:
        self.server.close()
        for connection in self.held:
            connection.close()


class InFlightCancelTests(unittest.TestCase):
    def test_setting_the_cancel_event_ends_a_call_waiting_on_the_node(self) -> None:
        node = SilentNode()
        self.addCleanup(node.close)
        cancel = threading.Event()
        threading.Timer(0.3, cancel.set).start()
        started = time.monotonic()
        with cancel_scope(cancel), self.assertRaises(CallCancelled):
            _request("POST", f"http://127.0.0.1:{node.port}/v1/chat/completions", b"{}",
                     connect_timeout_s=5, read_timeout_s=120, deadline_s=120)
        self.assertLess(time.monotonic() - started, 5, "the call outlived its cancelled wake")

    def test_a_call_without_a_cancel_still_ends_at_its_deadline(self) -> None:
        node = SilentNode()
        self.addCleanup(node.close)
        started = time.monotonic()
        with self.assertRaises(Exception) as caught:
            _request("GET", f"http://127.0.0.1:{node.port}/v1/models", None, connect_timeout_s=5, read_timeout_s=120, deadline_s=0.5)
        self.assertNotIsInstance(caught.exception, CallCancelled)
        self.assertLess(time.monotonic() - started, 5)


if __name__ == "__main__":
    unittest.main()
