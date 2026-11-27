"""A minimal MCP client (Model Context Protocol, JSON-RPC 2.0), standard library only.

Two transports: stdio (a child process the core starts and alone ends) and streamable HTTP (a server that
already runs on this computer, reached on loopback). Both bound every message to max_bytes and every request
to a timeout; an HTTP answer is read against that deadline (core.netio), so a server that drips its answer one
byte at a time cannot hold a request past it. A message nested too deeply to parse, or any other unreadable
message, fails the waiting request at once. The servers are the ones setup found and recorded in state/mcp_servers.json (core.pores):
nothing here names a server, a path or a port.

Shutting down a stdio server ends only the child this client started, never its process tree: a server
such as the browser bridge may share a daemon with the owner's other programs, and that daemon must live on.
"""

from __future__ import annotations

import http.client
import itertools
import json
import logging
import queue
import subprocess
import threading
import time
import urllib.parse
from collections.abc import Iterator, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import BinaryIO, Protocol

from core.netio import NO_WINDOW, DeadlinePassed, lines_within, read_within

log = logging.getLogger("organism.mcp")

PROTOCOL_VERSION = "2025-06-18"
CLIENT_INFO = {"name": "trident-organism", "version": "1"}
STOP_GRACE_S = 3.0  # how long a stdio server gets to leave on its own after its input closes
MAX_TOOL_PAGES = 20  # tools/list pages read at most
_METHOD_NOT_FOUND = -32601


class McpError(Exception):
    """The server failed, ended, answered too much or too late. The text says what happened and what to do."""


class McpCallError(McpError):
    """The server is fine but refused this one request (unknown tool, bad arguments): fix the call and retry."""


@dataclass(frozen=True)
class ServerSpec:
    """One MCP server as setup recorded it: a command and args (stdio) or a url (streamable HTTP).

    path_map pairs a folder as this computer names it with the same folder as the server sees it (a server in a
    container sees this computer's folders under other names); empty when the server sees the same paths.
    """

    name: str
    command: str = ""
    args: tuple[str, ...] = ()
    url: str = ""
    path_map: tuple[tuple[str, str], ...] = ()

    def as_dict(self) -> dict[str, object]:
        record: dict[str, object] = {"name": self.name}
        record |= {"url": self.url} if self.url else {"command": self.command, "args": list(self.args)}
        return record | ({"path_map": [list(pair) for pair in self.path_map]} if self.path_map else {})

    @classmethod
    def from_dict(cls, raw: object) -> ServerSpec | None:
        """The spec in raw, or None when raw is not a well formed entry."""
        if not isinstance(raw, dict) or not isinstance(raw.get("name"), str) or not raw["name"]:
            return None
        args, pairs = raw.get("args", []), raw.get("path_map", [])
        if not isinstance(args, list) or not all(isinstance(item, str) for item in args):
            return None
        if not isinstance(pairs, list) or not all(_is_pair(pair) for pair in pairs):
            return None
        command, url = raw.get("command", ""), raw.get("url", "")
        if not isinstance(command, str) or not isinstance(url, str) or bool(command) == bool(url):
            return None
        return cls(raw["name"], command, tuple(args), url, tuple((str(pair[0]), str(pair[1])) for pair in pairs))


def _is_pair(pair: object) -> bool:
    return isinstance(pair, list) and len(pair) == 2 and all(isinstance(item, str) and item for item in pair)


def read_servers(path: Path) -> dict[str, ServerSpec]:
    """The recorded servers by name. A missing or unreadable file is no servers; a bad entry is skipped."""
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    entries = document.get("servers", []) if isinstance(document, dict) else []
    specs = [ServerSpec.from_dict(entry) for entry in entries] if isinstance(entries, list) else []
    return {spec.name: spec for spec in specs if spec is not None}


def write_servers(path: Path, specs: Sequence[ServerSpec]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    document = {"servers": [spec.as_dict() for spec in specs], "written": time.strftime("%Y-%m-%d %H:%M:%S")}
    path.write_text(json.dumps(document, indent=1), encoding="utf-8")


# ---------------------------------------------------------------- transports

class Transport(Protocol):
    def request(self, message: dict[str, object], timeout_s: float) -> dict[str, object]: ...

    def notify(self, message: dict[str, object]) -> None: ...

    def close(self) -> None: ...


def _decode(line: bytes, max_bytes: int) -> dict[str, object]:
    if len(line) > max_bytes:
        raise McpError(f"the server sent a message over {max_bytes} bytes. Ask for less (a narrower call).")
    try:
        message = json.loads(line)
    except RecursionError as error:
        raise McpError("the server sent a message nested too deeply to read. It is unavailable for this wake.") from error
    except ValueError as error:
        raise McpError(f"the server sent something that is not JSON ({error}). Its output is not MCP.") from error
    if not isinstance(message, dict):
        raise McpError("the server sent a JSON value that is not an object. Its output is not MCP.")
    return message


def _is_response(message: dict[str, object]) -> bool:
    return "method" not in message and "id" in message


class StdioTransport:
    """A server child started with command and args, spoken to by newline-delimited JSON on its stdin and stdout."""

    def __init__(self, command: str, args: Sequence[str], max_bytes: int) -> None:
        self._max_bytes = max_bytes
        self._write_lock = threading.Lock()
        self._inbox: queue.Queue[dict[str, object] | McpError] = queue.Queue()
        try:
            self._process = subprocess.Popen(
                [command, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                creationflags=NO_WINDOW,
            )
        except OSError as error:
            raise McpError(f"could not start {command} ({error}). Run setup again so it finds the server.") from error
        threading.Thread(target=self._read_loop, name="mcp-stdio-reader", daemon=True).start()

    def _read_loop(self) -> None:
        stdout = self._process.stdout
        if stdout is None:
            self._inbox.put(McpError("the server child has no output pipe. Run setup again."))
            return
        try:
            for message in self._messages(stdout):
                if _is_response(message):
                    self._inbox.put(message)
                elif "id" in message:  # a request from the server: this client offers no capabilities
                    self._write({"jsonrpc": "2.0", "id": message["id"], "error": {"code": _METHOD_NOT_FOUND, "message": "not supported"}})
        except McpError as error:
            self._inbox.put(error)
        except Exception as error:  # the reader must never die silently: a waiting request would sit out its timeout
            self._inbox.put(McpError(f"reading from the server failed ({type(error).__name__}: {error}). It is unavailable for this wake."))

    def _messages(self, stdout: BinaryIO) -> Iterator[dict[str, object]]:
        while True:
            line = stdout.readline(self._max_bytes + 1)
            if not line:
                code = self._process.poll()
                raise McpError(f"the server ended (exit code {code}). It is unavailable for this wake.")
            if line.strip():
                yield _decode(line.strip(), self._max_bytes)

    def _write(self, message: dict[str, object]) -> None:
        data = (json.dumps(message) + "\n").encode("utf-8")
        stdin = self._process.stdin
        if stdin is None:
            raise McpError("the server child has no input pipe. Run setup again.")
        try:
            with self._write_lock:
                stdin.write(data)
                stdin.flush()
        except (OSError, ValueError) as error:
            raise McpError(f"the server stopped reading ({error}). It is unavailable for this wake.") from error

    def request(self, message: dict[str, object], timeout_s: float) -> dict[str, object]:
        self._write(message)
        deadline = time.monotonic() + timeout_s
        while True:
            try:
                item = self._inbox.get(timeout=max(0.0, deadline - time.monotonic()))
            except queue.Empty:
                raise McpError(f"the server did not answer within {timeout_s:.0f} s. Try a smaller call.") from None
            if isinstance(item, McpError):
                self._inbox.put(item)  # every later request sees it too
                raise item
            if item.get("id") == message["id"]:
                return item

    def notify(self, message: dict[str, object]) -> None:
        self._write(message)

    def close(self) -> None:
        """Close its input, give it STOP_GRACE_S to leave, then end this one child (never its tree)."""
        try:
            if self._process.stdin is not None:
                self._process.stdin.close()
        except OSError:
            pass
        try:
            self._process.wait(STOP_GRACE_S)
        except subprocess.TimeoutExpired:
            self._process.kill()
            self._process.wait(STOP_GRACE_S)
        finally:
            if self._process.stdout is not None:
                self._process.stdout.close()


class HttpTransport:
    """A streamable HTTP server: each message is POSTed; the answer is JSON or a short event stream."""

    def __init__(self, url: str, max_bytes: int) -> None:
        parts = urllib.parse.urlsplit(url)
        if parts.scheme != "http" or not parts.hostname:
            raise McpError(f"{url} is not an http URL. Run setup again so it records the server.")
        self._host, self._port, self._path = parts.hostname, parts.port or 80, parts.path or "/"
        self._max_bytes = max_bytes
        self._session = ""
        self._version = ""

    def _headers(self) -> dict[str, str]:
        headers = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream"}
        headers |= {"Mcp-Session-Id": self._session} if self._session else {}
        return headers | ({"MCP-Protocol-Version": self._version} if self._version else {})

    def _post(self, message: dict[str, object], timeout_s: float) -> tuple[http.client.HTTPConnection, http.client.HTTPResponse]:
        connection = http.client.HTTPConnection(self._host, self._port, timeout=timeout_s)
        try:
            connection.request("POST", self._path, json.dumps(message).encode("utf-8"), self._headers())
            response = connection.getresponse()
        except (OSError, http.client.HTTPException) as error:
            connection.close()
            raise McpError(f"the server at {self._host}:{self._port} is not answering ({error}). It is unavailable for this wake.") from error
        self._session = response.getheader("Mcp-Session-Id") or self._session
        return connection, response

    def request(self, message: dict[str, object], timeout_s: float) -> dict[str, object]:
        deadline = time.monotonic() + timeout_s
        connection, response = self._post(message, timeout_s)
        try:
            if response.status >= 400:
                raise McpError(f"the server refused the call with HTTP {response.status}. It is unavailable for this wake.")
            return self._answer(message, response, connection, deadline)
        except DeadlinePassed as error:
            raise McpError(f"the server did not finish its answer within {timeout_s:.0f} s. Try a smaller call.") from error
        except (OSError, http.client.HTTPException) as error:
            raise McpError(f"reading the server's answer failed ({error}).") from error
        finally:
            connection.close()

    def _answer(self, message: dict[str, object], response: http.client.HTTPResponse,
                connection: http.client.HTTPConnection, deadline: float) -> dict[str, object]:
        """The response to message in this answer, read against deadline (JSON or a short event stream)."""
        if "text/event-stream" in (response.getheader("Content-Type") or "").lower():
            stream = _events(lines_within(response, connection.sock, deadline, self._max_bytes), self._max_bytes)
        else:
            stream = iter([_decode(read_within(response, connection.sock, deadline, self._max_bytes), self._max_bytes)])
        for item in stream:
            if _is_response(item) and item.get("id") == message["id"]:
                self._remember_version(item)
                return item
        raise McpError("the server closed the answer without a response. Try again in a later wake.")

    def _remember_version(self, item: dict[str, object]) -> None:
        result = item.get("result")
        if not self._version and isinstance(result, dict) and isinstance(result.get("protocolVersion"), str):
            self._version = str(result["protocolVersion"])

    def notify(self, message: dict[str, object]) -> None:
        connection, response = self._post(message, STOP_GRACE_S)
        try:
            response.read(self._max_bytes)
        finally:
            connection.close()

    def close(self) -> None:
        """End the session on the server when it gave one. The server itself keeps running."""
        if not self._session:
            return
        connection = http.client.HTTPConnection(self._host, self._port, timeout=STOP_GRACE_S)
        try:
            connection.request("DELETE", self._path, headers=self._headers())
            connection.getresponse().read(self._max_bytes)
        except (OSError, http.client.HTTPException) as error:
            log.debug("ending the MCP session at %s:%s failed: %s", self._host, self._port, error)
        finally:
            connection.close()


def _events(lines: Iterator[bytes], max_bytes: int) -> Iterator[dict[str, object]]:
    """The JSON messages of a server-sent event stream, from lines read against the request's deadline."""
    data: list[bytes] = []
    try:
        for line in lines:
            stripped = line.rstrip(b"\r\n")
            if stripped.startswith(b"data:"):
                data.append(stripped[5:].strip())
            elif not stripped and data:
                yield _decode(b"\n".join(data), max_bytes)
                data = []
    except OverflowError as error:
        raise McpError(f"the server sent over {max_bytes} bytes. Ask for less (a narrower call).") from error


# ---------------------------------------------------------------- the client

@dataclass(frozen=True)
class ToolResult:
    text: str
    is_error: bool


def result_text(result: dict[str, object]) -> str:
    """The text of a tools/call result: its text items in order; other items named, never inlined."""
    content = result.get("content", [])
    parts: list[str] = []
    for item in content if isinstance(content, list) else []:
        kind = item.get("type") if isinstance(item, dict) else None
        if kind == "text":
            parts.append(str(item.get("text", "")))
        elif kind == "resource" and isinstance(item.get("resource"), dict) and "text" in item["resource"]:
            parts.append(str(item["resource"]["text"]))
        else:
            parts.append(f"[{kind or 'unknown'} content not shown]")
    return "\n".join(parts)


@dataclass
class McpClient:
    """One initialized connection. Calls are serialized; any thread may use it."""

    transport: Transport
    timeout_s: float
    server_info: dict[str, object] = field(default_factory=dict)
    _ids: Iterator[int] = field(default_factory=lambda: itertools.count(1), repr=False)
    _lock: threading.Lock = field(default_factory=threading.Lock, repr=False)

    @classmethod
    def start(cls, spec: ServerSpec, timeout_s: float, max_bytes: int) -> McpClient:
        """Connect to (stdio: start) the server and initialize. Raises McpError; a started child is ended first."""
        transport: Transport = HttpTransport(spec.url, max_bytes) if spec.url else StdioTransport(spec.command, spec.args, max_bytes)
        client = cls(transport, timeout_s)
        try:
            client.initialize()
        except McpError:
            transport.close()
            raise
        return client

    def _request(self, method: str, params: dict[str, object], timeout_s: float | None = None) -> dict[str, object]:
        with self._lock:
            message: dict[str, object] = {"jsonrpc": "2.0", "id": next(self._ids), "method": method, "params": params}
            response = self.transport.request(message, timeout_s or self.timeout_s)
        error = response.get("error")
        if error is not None:
            text = error.get("message", error) if isinstance(error, dict) else error
            raise McpCallError(f"{method} was refused by the server: {text}. Fix the call and send it again.")
        result = response.get("result")
        if not isinstance(result, dict):
            raise McpError(f"{method} came back without a result object. The server is not speaking MCP.")
        return result

    def initialize(self) -> None:
        result = self._request("initialize", {"protocolVersion": PROTOCOL_VERSION, "capabilities": {}, "clientInfo": CLIENT_INFO})
        info = result.get("serverInfo")
        self.server_info = info if isinstance(info, dict) else {}
        self.transport.notify({"jsonrpc": "2.0", "method": "notifications/initialized"})

    def list_tools(self) -> list[dict[str, object]]:
        tools: list[dict[str, object]] = []
        cursor: object = None
        for _ in range(MAX_TOOL_PAGES):
            result = self._request("tools/list", {"cursor": cursor} if cursor else {})
            page = result.get("tools", [])
            tools += [tool for tool in page if isinstance(tool, dict) and isinstance(tool.get("name"), str)] if isinstance(page, list) else []
            cursor = result.get("nextCursor")
            if not cursor:
                break
        return tools

    def call_tool(self, name: str, arguments: dict[str, object], timeout_s: float | None = None) -> ToolResult:
        result = self._request("tools/call", {"name": name, "arguments": arguments}, timeout_s)
        return ToolResult(result_text(result), bool(result.get("isError", False)))

    def close(self) -> None:
        self.transport.close()
