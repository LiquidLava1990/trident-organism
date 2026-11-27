"""The core's own network plumbing, shared by the lent tools (core.pores), the MCP client and the doctor (core.install).

- LOOPBACK and NO_WINDOW: the one copy of the address the local services listen on and the flag that keeps a
  child process from opening a console window;
- tcp_connect, tcp_open and port_list: the pinned connection, the doctor's port probe and its port list option;
- chunks_within and lines_within: reading an HTTP answer against a wall-clock deadline. A server that sends one
  byte at a time can keep a plain read() or readline() waiting far past any timeout, because every byte resets
  the socket timeout. These readers take at most one receive per step (read1) and shrink the socket timeout to
  the time left before each one, so no read can block past the deadline.
"""

from __future__ import annotations

import http.client
import socket
import subprocess
import time
from collections.abc import Iterator

LOOPBACK = "127.0.0.1"  # the local services listen here; the organism's own URLs never may
NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
CHUNK_BYTES = 65536


class DeadlinePassed(TimeoutError):
    """An answer was still arriving when its deadline passed."""


def tcp_connect(address: str, port: int, timeout_s: float | None) -> socket.socket:
    """A TCP connection to address and port (an address already vetted, never a name to resolve again)."""
    return socket.create_connection((address, port), timeout=timeout_s)


def tcp_open(host: str, port: int, timeout_s: float) -> bool:
    """Whether something accepts a TCP connection at host and port within timeout_s."""
    try:
        with tcp_connect(host, port, timeout_s):
            return True
    except OSError:
        return False


def port_list(text: str) -> list[int]:
    """The ports of a comma separated option like "7337,8888"; blank entries are skipped."""
    return [int(port) for port in text.split(",") if port.strip()]


def _shrink_timeout(sock: socket.socket | None, deadline: float) -> None:
    left = deadline - time.monotonic()
    if left <= 0:
        raise DeadlinePassed("the answer did not finish before its deadline")
    if sock is not None:
        sock.settimeout(left)


def chunks_within(response: http.client.HTTPResponse, sock: socket.socket | None, deadline: float,
                  chunk_bytes: int = CHUNK_BYTES) -> Iterator[bytes]:
    """The body of response in chunks until its end. Raises DeadlinePassed once deadline (time.monotonic) passes,
    including while a receive is waiting: each receive is bounded by the time left."""
    while True:
        _shrink_timeout(sock, deadline)
        try:
            chunk = response.read1(chunk_bytes)
        except TimeoutError as error:
            raise DeadlinePassed("the answer did not finish before its deadline") from error
        if not chunk:
            return
        yield chunk


def read_within(response: http.client.HTTPResponse, sock: socket.socket | None, deadline: float, max_bytes: int) -> bytes:
    """The whole body of response, at most max_bytes + 1 bytes (so the caller can tell an oversize answer)."""
    data = bytearray()
    for chunk in chunks_within(response, sock, deadline):
        data += chunk
        if len(data) > max_bytes:
            break
    return bytes(data[:max_bytes + 1])


def lines_within(response: http.client.HTTPResponse, sock: socket.socket | None, deadline: float, max_bytes: int) -> Iterator[bytes]:
    """The lines of response (each with its newline), the whole answer bounded to max_bytes. Raises OverflowError
    past max_bytes and DeadlinePassed past the deadline."""
    pending, total = b"", 0
    for chunk in chunks_within(response, sock, deadline):
        total += len(chunk)
        if total > max_bytes:
            raise OverflowError(f"the answer is over {max_bytes} bytes")
        pending += chunk
        *complete, pending = pending.split(b"\n")
        yield from (line + b"\n" for line in complete)
    if pending:
        yield pending
