"""The dashboard's owner key (DESIGN.md section 11): only the owner's browser may use the dashboard.

The organism's lent browser runs on this computer, so it can land on the dashboard like any local visitor. Every
dashboard route therefore needs a cookie holding the owner key: 32 random bytes as hex, kept in state/ protected
with Windows DPAPI for the current user (never as plain text on disk), or held in memory for one run when DPAPI
fails. The cookie is given only in exchange for a single-use ticket that `runner.py open` makes: the ticket file
holds its SHA-256 and an expiry 60 seconds ahead, never the ticket, and is used up by the first attempt.

An owner page that polls the status is noted (PageWatch, state/dashboard_page.json), so `runner.py open --if-none`,
which start.ps1 runs after every start, opens no second window while a page of the owner's is still open: that page
waits through the restart and reloads itself.
"""

from __future__ import annotations

import hashlib
import hmac
import http.cookies
import json
import logging
import os
import re
import secrets
import threading
import time
import urllib.parse
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from core import winproc
from core.netio import LOOPBACK, tcp_open
from core.settings import DASHBOARD_HOSTS

log = logging.getLogger("organism.owner_key")

OWNER_COOKIE = "organism_owner"
OWNER_ROUTE = "/owner"
TICKET_LIFETIME_S = 60.0
COOKIE_MAX_AGE_S = 31536000
KEY_BYTES = 32
_KEY_SHAPE = re.compile(r"[0-9a-f]{64}")
PAGE_NOTE_EVERY_S = 5.0  # a polling page is written down at most this often
PAGE_POLL_WAIT_S = 10.0  # `open --if-none` waits this long for a page to poll (pages poll every 3 or 5 seconds)
DASHBOARD_LISTEN_WAIT_S = 120.0  # and first this long for the dashboard to listen (the runner checks the membrane first)
PAGE_CHECK_EVERY_S = 0.5


def _write_atomically(path: Path, data: bytes) -> None:
    """data in path through a fresh file and one rename, so no reader sees half of it."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fresh = path.with_name(f"{path.name}.{secrets.token_hex(8)}.new")
    try:
        fresh.write_bytes(data)
        os.replace(fresh, path)
    finally:
        fresh.unlink(missing_ok=True)


def _read_key(path: Path) -> str:
    """The key stored in path. Raises FileNotFoundError when there is none, OSError or ValueError when unreadable."""
    key = winproc.unprotect_for_user(path.read_bytes()).decode("ascii")
    if not _KEY_SHAPE.fullmatch(key):
        raise ValueError("it does not hold an owner key")
    return key


def load_owner_key(path: Path) -> str:
    """The owner key: read from path, else made and stored there with DPAPI. When DPAPI cannot store it, the key is
    held in memory for this run only, so the dashboard must be opened again from the Desktop icon after a restart."""
    try:
        return _read_key(path)
    except FileNotFoundError:
        pass
    except (OSError, ValueError) as error:
        log.warning("the dashboard owner key in %s cannot be read (%s): a new key replaces it, so open the dashboard "
                    "again from the Trident Organism icon on the Desktop", path, error)
    key = secrets.token_hex(KEY_BYTES)
    try:
        _write_atomically(path, winproc.protect_for_user(key.encode("ascii")))
    except OSError as error:
        log.warning("the dashboard owner key cannot be stored with Windows DPAPI (%s): this run holds it in memory only, "
                    "so open the dashboard again from the Trident Organism icon on the Desktop after every start", error)
    return key


def holds_key(cookie_header: str, key: str) -> bool:
    """True when the request's Cookie header carries the owner cookie with exactly key."""
    jar: http.cookies.SimpleCookie = http.cookies.SimpleCookie()
    try:
        jar.load(cookie_header)
    except http.cookies.CookieError:
        return False
    given = jar.get(OWNER_COOKIE)
    return given is not None and hmac.compare_digest(given.value.encode("utf-8"), key.encode("utf-8"))


def owner_cookie(key: str) -> str:
    """The Set-Cookie value that gives the owner's browser the key for a year, out of every script's reach."""
    return f"{OWNER_COOKIE}={key}; HttpOnly; SameSite=Strict; Path=/; Max-Age={COOKIE_MAX_AGE_S}"


def _digest(ticket: str) -> str:
    return hashlib.sha256(ticket.encode("utf-8")).hexdigest()


def issue_ticket(path: Path, clock: Callable[[], float] = time.time) -> str:
    """A new single-use ticket, replacing any earlier one. Only its SHA-256 and its expiry are written to path."""
    ticket = secrets.token_urlsafe(32)
    _write_atomically(path, json.dumps({"sha256": _digest(ticket), "expires": clock() + TICKET_LIFETIME_S}).encode("utf-8"))
    return ticket


def _take(path: Path) -> object:
    """The ticket record in path, removed by one rename first so two attempts can never both use it. None when absent."""
    taken = path.with_name(f"{path.name}.{secrets.token_hex(8)}.taken")
    try:
        os.replace(path, taken)
    except OSError:
        return None
    try:
        return json.loads(taken.read_bytes())
    except (OSError, ValueError):
        return None
    finally:
        taken.unlink(missing_ok=True)


def redeem_ticket(path: Path, ticket: str, clock: Callable[[], float] = time.time) -> bool:
    """True when ticket is the one issued and has not expired. The ticket file is used up whatever the answer."""
    record = _take(path)
    if not isinstance(record, dict):
        return False
    digest, expires = record.get("sha256"), record.get("expires")
    if not isinstance(digest, str) or not isinstance(expires, (int, float)) or clock() > expires:
        return False
    return hmac.compare_digest(digest.encode("ascii", "replace"), _digest(ticket).encode("ascii"))


def owner_url(port: int, ticket: str) -> str:
    """The address that trades ticket for the owner cookie on the dashboard at port."""
    return f"http://{DASHBOARD_HOSTS[0]}:{port}{OWNER_ROUTE}?ticket={urllib.parse.quote(ticket, safe='')}"


# ---------------------------------------------------------------- is an owner page open

class PageWatch:
    """When this run's dashboard started listening and when an owner page last polled it: in memory and in a small
    state file that `runner.py open --if-none` reads from another process. Written at most every PAGE_NOTE_EVERY_S."""

    def __init__(self, path: Path, clock: Callable[[], float] = time.time) -> None:
        self._path, self._clock = path, clock
        self._lock = threading.Lock()
        self.started = clock()
        self.polled: float | None = None
        self._noted: float | None = None  # when a poll was last written down
        self._write()  # before the socket listens, so no reader pairs a new listener with the last run's record

    def polled_now(self) -> None:
        """An owner page (it carried the owner cookie) read the status."""
        with self._lock:
            self.polled = self._clock()
            if self._noted is None or self.polled - self._noted >= PAGE_NOTE_EVERY_S:
                self._noted = self.polled
                self._write()

    def _write(self) -> None:
        record = {"started": self.started, "polled": self.polled}
        try:
            _write_atomically(self._path, json.dumps(record).encode("utf-8"))
        except OSError as error:
            log.warning("could not note the dashboard page in %s (%s): `open --if-none` may open a second window", self._path, error)


def read_page_record(path: Path) -> dict[str, float | None]:
    """{"started", "polled"} as the dashboard last wrote them; None for each that is missing or unreadable."""
    try:
        record = json.loads(path.read_bytes())
    except (OSError, ValueError):
        record = {}
    record = record if isinstance(record, dict) else {}
    return {name: float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else None
            for name, value in ((name, record.get(name)) for name in ("started", "polled"))}


def _page_polled_since_start(path: Path) -> bool:
    record = read_page_record(path)
    started, polled = record["started"], record["polled"]
    return started is not None and polled is not None and polled >= started


@dataclass(frozen=True)
class PageWait:
    """How long `open --if-none` waits, on which clock: injected by tests so they never sleep."""

    listen_s: float = DASHBOARD_LISTEN_WAIT_S
    poll_s: float = PAGE_POLL_WAIT_S
    clock: Callable[[], float] = time.monotonic
    sleep: Callable[[float], None] = time.sleep
    listening: Callable[[int], bool] = lambda port: tcp_open(LOOPBACK, port, 1.0)

    def until(self, seconds: float, done: Callable[[], bool]) -> bool:
        """True as soon as done() is, False once seconds have passed on the clock."""
        deadline = self.clock() + seconds
        while not done():
            if self.clock() >= deadline:
                return False
            self.sleep(PAGE_CHECK_EVERY_S)
        return True


def page_already_open(path: Path, port: int, wait: PageWait) -> tuple[bool, str]:
    """(open nothing, line for the owner) for `open --if-none`. Opens nothing only when a page of this run's dashboard
    polled. A dashboard that does not listen within the wait still gets its window (the browser's own "cannot connect"
    page beats no window at all) and a line that says why; otherwise the line is empty."""
    if not wait.until(wait.listen_s, lambda: wait.listening(port)):
        return False, (f"The dashboard did not answer on port {port} within {wait.listen_s:g} seconds, so its window "
                       "opened anyway and may say it cannot connect. Check logs/start.log and logs/organism.log. Then "
                       "reload that window, or open the dashboard from the Trident Organism icon on the Desktop.")
    if wait.until(wait.poll_s, lambda: _page_polled_since_start(path)):
        return True, "A dashboard page is already open: it carries on by itself, so no new window was opened."
    return False, ""
