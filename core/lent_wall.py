"""The one wall of the lent tools (DESIGN.md section 7): the only places closed to them.

The lent tools (core.pores) run outside the membrane with the core's rights. Everything on this computer and the
whole internet is open to them except, through every tool that takes a path or a URL:
- the Trident folders and the owner's keys and tokens (the fence, state/fence.json);
- the owner's saved sign-ins: the application data folders, found at run time (core.fence.user_data_folders);
- the Windows system folders, found at run time (core.fence.system_folders);
- the organism's own referee: the project's core/, state/, cortex/ and backups/ (core.fence.REFEREE_FOLDERS), and its
  dashboard (any loopback or own address on the dashboard port);
- the owner's forbidden hosts, and local addresses while the owner's lan switch is closed.
core.fence.Fence.wall_problem and Fence.lent_addresses decide; Wall applies them to a path, a URL, a browser
target and free text. Paths inside free text (commands, scripts) are found by their shape: best effort.
"""

from __future__ import annotations

import ntpath
import os
import posixpath
import re
import urllib.parse
import urllib.request
from collections.abc import Callable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from core.discover import fixed_drives
from core.errors import SandboxError, ToolRefused

AddressRule = Callable[[str, int, bool], list[str]]  # host, port, lan open: the addresses to connect to
PathRule = Callable[[str], "str | None"]  # a path: why it is fenced, or None
PathMap = Sequence[tuple[str, str]]  # this computer's folder, then the same folder as a server in a container names it
Drives = Callable[[], Sequence[Path]]  # the root of every fixed drive of this computer (core.discover.fixed_drives)
MAX_ARGUMENT_DEPTH = 32

_SCHEME = re.compile(r"^([A-Za-z][A-Za-z0-9+.\-]*):(?!\d)")
_PATH_START = re.compile(r"(?<![A-Za-z0-9])[A-Za-z]:[\\/]|(?<!\\)\\\\(?=[^\\\s])")
_FILE_URL = re.compile(r"(?<![A-Za-z0-9+.\-])file:[^\s\"'<>]*", re.IGNORECASE)
_WEB_URL = re.compile(r"(?<![A-Za-z0-9+.\-])https?://[^\s\"'<>]+", re.IGNORECASE)
_TOKEN_END = re.compile(r"[\s\"'<>|;,()\[\]{}]")
_LINE_BREAKS = re.compile(r"[\t\r\n]")
_WORD = re.compile(r"[^\s\"'<>|;,()\[\]{}=]+")
_URL_SPAN = re.compile(r"(?<![A-Za-z0-9+.\-])(?:https?|wss?|ftp|file)://[^\s\"'<>]*", re.IGNORECASE)  # real URLs only
_NAME_PREFIX = re.compile(r"[A-Za-z_][A-Za-z0-9_+.\-]+:")  # key: before a value; one letter is a drive, not a name
_DRIVE_RELATIVE = re.compile(r"[A-Za-z]:(?![\\/])")
GUESS_HINT = (" It was read as a relative path from where the server may be working (the top of a drive, or / and "
              "every mapped folder in its container): write the full path of the file you mean.")
_VIEW_SOURCE = "view-source:"


class UnresolvedHost(ToolRefused):
    """A name that does not resolve: refused where a URL is reached, let through where it is only mentioned."""


@dataclass(frozen=True)
class CheckedUrl:
    url: str
    scheme: str
    host: str
    port: int
    target: str  # path and query, sent in the request line
    addresses: tuple[str, ...]  # connect to one of these, never to the name again


def fence_address_rule(fence: object, dashboard_port: int) -> AddressRule:
    """The real address rule: core.fence.Fence.lent_addresses on the fence as it is now."""
    lent = getattr(fence, "lent_addresses", None)

    def rule(host: str, port: int, lan: bool) -> list[str]:
        if not callable(lent):
            raise ToolRefused("this fence cannot check addresses, so no URL is reached. tell_owner if this persists.")
        try:
            return [str(address) for address in lent(host, port, lan, dashboard_port)]
        except SandboxError as error:
            kind = UnresolvedHost if "resolve" in str(error) else ToolRefused
            raise kind(f"{error}.") from error

    return rule


def fence_path_rule(fence: object) -> PathRule:
    """The real path rule: core.fence.Fence.wall_problem on the fence as it is now."""
    wall = getattr(fence, "wall_problem", None)

    def rule(path: str) -> str | None:
        if not callable(wall):
            return f"{path}: this fence cannot check paths, so no path outside your body is reached. tell_owner if this persists"
        problem = wall(path)
        return None if problem is None else str(problem)

    return rule


def check_url(url: object, rule: AddressRule, lan: bool) -> CheckedUrl:
    """url when it passes the rule: http or https, a host, and every address it resolves to allowed."""
    if not isinstance(url, str) or not url.strip():
        raise ToolRefused("url must be text like https://example.com/page.")
    text = url.strip()
    if any(ord(char) < 33 for char in text):
        raise ToolRefused("the url holds spaces or control characters: percent-encode them.")
    parts = urllib.parse.urlsplit(text)
    scheme = parts.scheme.lower()
    if scheme not in ("http", "https"):
        raise ToolRefused(f"{scheme or 'a missing'} scheme: this tool reaches only http and https URLs (a local file: read it "
                          "with your own code, or open it in the browser).")
    try:
        host, port = parts.hostname, parts.port or (443 if scheme == "https" else 80)
    except ValueError as error:
        raise ToolRefused(f"the url's port is not valid ({error}).") from error
    if not host:
        raise ToolRefused("the url names no host.")
    if "@" in parts.netloc or "\\" in parts.netloc:
        raise ToolRefused("the url carries a user name, a password or a backslash before its host (user@host): leave them "
                          "out, as programs disagree on which host such a URL names.")
    target = urllib.parse.urlunsplit(("", "", parts.path or "/", parts.query, ""))
    return CheckedUrl(text, scheme, host, port, target, tuple(rule(host, port, lan)))


def file_url_path(url: str) -> str:
    """The path a file: URL names on this computer (file://server/share and file:////server/share as
    \\\\server\\share, file:////?/... as the device path \\\\?\\..., as browsers read them)."""
    parts = urllib.parse.urlsplit(url)
    if not parts.netloc and parts.path.startswith("//"):
        return "\\\\" + urllib.parse.unquote(parts.path[2:]).replace("/", "\\")
    path = urllib.request.url2pathname(parts.path)
    host = parts.netloc
    return f"\\\\{host}{path}" if host and host.lower() != "localhost" else path


def host_form(path: str, path_map: PathMap) -> str | None:
    """path as this computer names it, when it is in a folder a container server sees under another name."""
    for host, server in path_map:
        base = server.rstrip("/")
        if path == base or path.startswith(base + "/"):
            return host.rstrip("\\/") + "\\" + path[len(base) + 1:].replace("/", "\\")
    return None


def _token(text: str) -> str:
    end = _TOKEN_END.search(text)
    return text[:end.start()] if end else text


def _spans(line: str, at: int) -> Iterator[str]:
    """From a path starting at index at: to the end of the line (the wall is a prefix test, so a path with spaces is
    caught), to the end of its token (so its links can be resolved) and, after an opening quote, to the closing one."""
    rest = line[at:]
    yield from (rest, _token(rest))
    quote = line[at - 1] if at else ""
    if quote in ("'", '"') and rest.find(quote) > 0:
        yield rest[:rest.index(quote)]


def _host_normal(path: str) -> str:
    return ntpath.normpath(path)


def _container_normal(path: str) -> str:
    return "/" + posixpath.normpath(path.rstrip()).lstrip("/")


def _climbs(word: str) -> bool:
    """A relative path (no drive, no root) that still leaves its starting folder once normalised."""
    if word.startswith(("/", "\\")) or _DRIVE_RELATIVE.match(word):
        return False
    return ".." in ntpath.normpath(word).split("\\")


def _anchored(line: str, at: int, roots: Sequence[str]) -> Iterator[str]:
    """A root-relative path on the top of every fixed drive, a drive-relative one (X:name) on the top of its drive."""
    for span in _spans(line, at):
        if _DRIVE_RELATIVE.match(span):
            yield _host_normal(f"{span[:2]}\\{span[2:]}")
        else:
            yield from (_host_normal(ntpath.join(root, span.lstrip("\\/"))) for root in roots)


class GuessedPath(str):
    """A path the wall placed itself: a relative path put where the server's working folder may be. Refusing one
    asks for the full path (GUESS_HINT)."""


def _is_relative_path(word: str) -> bool:
    """A relative path: no root, no drive, and at least one separator (a bare word is never read as a path)."""
    plain = not word.startswith(("/", "\\")) and not _DRIVE_RELATIVE.match(word)
    return plain and ("/" in word or "\\" in word)


def _relative_candidates(line: str, at: int, path_map: PathMap, roots: Sequence[str]) -> Iterator[GuessedPath]:
    """A relative path under every place the server's working folder may be: / and every mapped folder (mapped back
    to this computer's form) for a server in a container, the top of every fixed drive for one on this computer."""
    anchors = ["/", *(server for _, server in path_map)]
    for span in _spans(line, at):
        if not path_map:
            yield from (GuessedPath(_host_normal(ntpath.join(root, span))) for root in roots)
            continue
        placed = (host_form(_container_normal(f"{anchor.rstrip('/')}/{span}"), path_map) for anchor in anchors)
        yield from (GuessedPath(mapped) for mapped in placed if mapped)


def _word_candidates(line: str, at: int, word: str, path_map: PathMap, roots: Sequence[str]) -> Iterator[str]:
    """The paths a word not read as a whole host path names. With a path map, a container-absolute word mapped back
    (one outside every mapped folder is the container's own); without one, a UNC word with forward slashes as it is,
    and a root-relative or drive-relative word anchored. A relative word with a separator is placed under every
    anchor (_relative_candidates), the part after X: of a drive-relative word too. A relative word that climbs with
    .. is refused."""
    if _climbs(word):
        raise ToolRefused(f"{word!r} is a relative path that climbs with '..', so where it lands cannot be known: "
                          "write the full path instead.")
    if path_map:
        if word.startswith("/"):
            yield from (mapped for span in _spans(line, at) if (mapped := host_form(_container_normal(span), path_map)))
    elif word.startswith("//"):
        yield from (_host_normal(span) for span in _spans(line, at))
    elif word.startswith(("/", "\\")) or _DRIVE_RELATIVE.match(word):
        yield from _anchored(line, at, roots)
    if not path_map and _DRIVE_RELATIVE.match(word):
        word, at = word[2:], at + 2
    if _is_relative_path(word):
        yield from _relative_candidates(line, at, path_map, roots)


def _words(line: str) -> Iterator[tuple[int, str]]:
    """(index, word) for every word of line outside real URLs, a name: prefix taken off (the value after it is a word
    of its own). Whole host paths are left out: they are read where they start (_PATH_START)."""
    blanked = _URL_SPAN.sub(lambda match: " " * len(match.group()), line)
    for match in _WORD.finditer(blanked):
        at, word = match.start(), match.group()
        while (prefix := _NAME_PREFIX.match(word)) is not None:
            at, word = at + prefix.end(), word[prefix.end():]
        if word and not _PATH_START.match(word):
            yield at, word


def _line_candidates(line: str, path_map: PathMap, roots: Sequence[str]) -> Iterator[str]:
    """Every path one line of text names, normalised: whole host paths, file: URLs, container folders of the path
    map, and every other word that is a path (_word_candidates). Words inside URLs are not read as paths."""
    for start in _PATH_START.finditer(line):
        yield from (_host_normal(span) for span in _spans(line, start.start()))
    for match in _FILE_URL.finditer(line):
        yield _host_normal(file_url_path(match.group()))
    for _, server in path_map:
        for rest in _occurrences(line, server.rstrip("/")):
            yield from (mapped for candidate in (rest, _token(rest)) if (mapped := host_form(_container_normal(candidate), path_map)))
    for at, word in _words(line):
        yield from _word_candidates(line, at, word, path_map, roots)


def _occurrences(line: str, base: str) -> Iterator[str]:
    """line from every place a container folder base starts as a whole path (not inside a longer name)."""
    at = line.find(base) if base else -1
    while at >= 0:
        before = line[at - 1] if at else " "
        after = line[at + len(base)] if at + len(base) < len(line) else "/"
        if not (before.isalnum() or before in "_.-/") and (after == "/" or after.isspace() or after in "\"'"):
            yield line[at:]
        at = line.find(base, at + 1)


def path_candidates(text: str, path_map: PathMap = (), drives: Drives = fixed_drives) -> Iterator[str]:
    """Every path text names, in this computer's form and normalised, with environment variables also expanded:
    best effort. path_map empty means the server runs on this computer, so root-relative and drive-relative paths
    are anchored on drives. Raises ToolRefused for a relative path that climbs with .. (it cannot be anchored)."""
    expanded = os.path.expandvars(text)
    roots = () if path_map else tuple(str(root) for root in drives())
    for version in dict.fromkeys((text, expanded)):
        for line in version.splitlines() or [version]:
            yield from _line_candidates(line, path_map, roots)


class Wall:
    """The wall applied: to a path, a URL, a browser target, free text and a whole REA argument tree."""

    def __init__(self, path_rule: PathRule, address_rule: AddressRule, lan: Callable[[], bool], drives: Drives = fixed_drives) -> None:
        self._path_rule, self._address_rule, self._lan, self._drives = path_rule, address_rule, lan, drives

    def path(self, path: str, hint: str = "") -> None:
        """Refuses a path inside the wall (as written, with links resolved, with environment variables expanded);
        hint is added to the refusal."""
        for form in dict.fromkeys((path, os.path.expandvars(path))):
            problem = self._path_rule(form)
            if problem is not None:
                raise ToolRefused(f"{problem}.{hint}")

    def url(self, url: object) -> CheckedUrl:
        return check_url(url, self._address_rule, self._lan())

    def navigation(self, target: str) -> None:
        """A browser navigation target: a file: URL or a path is checked as a path, http and https as a URL;
        other schemes (chrome:, about:, data: and the like) open nothing of this computer's files and pass."""
        text = _LINE_BREAKS.sub("", target).strip()
        while text.lower().startswith(_VIEW_SOURCE):
            text = text[len(_VIEW_SOURCE):].strip()
        if _PATH_START.match(text):
            self.path(text)
            return
        scheme = _SCHEME.match(text)
        name = scheme.group(1).lower() if scheme else ""
        if name == "file":
            self.path(file_url_path(text))
        elif name in ("http", "https", ""):
            self.url(text if name else f"https://{text}")

    def text(self, text: str, path_map: PathMap = ()) -> None:
        """Every path and URL a free text names (an argument, a command, a script), checked: best effort."""
        for candidate in path_candidates(text, path_map, self._drives):
            self.path(candidate, GUESS_HINT if isinstance(candidate, GuessedPath) else "")
        for match in _WEB_URL.finditer(text):
            try:
                self.url(match.group())
            except UnresolvedHost:
                continue  # only mentioned, or the backend fails to reach it as well

    def arguments(self, value: object, check: Callable[[str], str], depth: int = 0) -> object:
        """value with every string, at any depth and in keys too, passed through check (which refuses or returns
        the string to send). Deeper than MAX_ARGUMENT_DEPTH is refused."""
        if depth > MAX_ARGUMENT_DEPTH:
            raise ToolRefused(f"the arguments are nested more than {MAX_ARGUMENT_DEPTH} levels deep. Flatten them.")
        if isinstance(value, str):
            return check(value)
        if isinstance(value, Mapping):
            for key in value:
                check(str(key))
            return {key: self.arguments(item, check, depth + 1) for key, item in value.items()}
        if isinstance(value, (list, tuple)):
            return [self.arguments(item, check, depth + 1) for item in value]
        return value
