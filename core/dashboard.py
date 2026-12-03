"""Local web dashboard: loopback only, three views (Home, Journal and Settings), no external assets, one dark theme.

Every request, whatever its method, must be addressed to the dashboard's own Host (127.0.0.1:<port> or
localhost:<port>), so a DNS-rebinding page cannot read it; POST also needs the dashboard's own Origin. Every route
also needs the owner cookie (core.owner_key), given only at /owner for a single-use ticket from `runner.py open`, so
the organism's own browser on this computer can neither read the dashboard nor act as the owner. Every owner poll
of /api/status that carries PAGE_POLL_HEADER (sent by this build's page script) is noted (core.owner_key.PageWatch) and the status names this start (board_start), so an open page
outlives a restart: it waits while nothing answers and reloads itself once the status names a new start.
Home renders everything from the body and from the model with textContent (never as markup); the Settings
page is rendered on the server with every value escaped. Every list in /api/status is capped by the counts in
config (caps). Home also shows the Driver, Drives, Loops and Speed panels and the alarm banner (core.driver).
The Journal view pages back through /api/journal?before=<cursor> (caps.journal_rows rows a page, by position in the
history file and its backup, never by wake number), and /api/outbox?name=<file> gives one listed outbox file whole,
up to OUTBOX_FULL_BYTES. /api/models?base_url=<url> lists the models one OpenAI-compatible server offers, asked once
(core.llm.list_models), for the Settings page's Model card. POST /api/find_servers runs the card's Find Servers
(core.model_hunt), one at a time, and only for the owner: it has no GET route. The status carries the install's one
creature (core.creature) for the card first on Home.
"""

from __future__ import annotations

import hmac
import html
import json
import logging
import os
import secrets
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from collections.abc import Callable
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

from core.alarms import mind_failing_since
from core.creature import creature_status, every_history_row
from core.dashboard_pages import FIRST_MODEL, JOURNAL_PAGE, OWNER_ONLY_PAGE, PAGE, PAGE_POLL_HEADER, SETTINGS_PAGE
from core.driver import organism_books, steer_status
from core.exams import world_status
from core.install import quarantine_report
from core.llm import list_models
from core.model_hunt import QUICK_SERVERS, find_servers
from core.ratings import UP, current_ratings, rating_problem, record_rating
from core.rsi_gauge import measure
from core.selfapply_view import selfapply_status
from core.errors import ConfigError, ModelRequestError, OptionError
from core.fence import FENCE_FILE
from core.owner_changes import note_owner_change
from core.owner_key import OWNER_ROUTE, PageWatch, holds_key, load_owner_key, owner_cookie, redeem_ticket
from core.settings import (
    DASHBOARD_HOSTS, GB, MB, OPTION_GROUPS, OPTION_SPECS, READ_ONLY_GROUPS, OptionSpec, Settings, current_options, is_loopback_host,
    is_read_only, load_settings, read_options, read_permissions, reset_option, write_options, write_permission,
)
from core.speed import speed_log
from core.tools import read_body_bytes, read_body_text
from core.wake import ChatResponder, ChatThread, Organism

log = logging.getLogger("organism.dashboard")

MAX_POST_BYTES = 65536
MAX_OBJECTIVE_CHARS = 20000
MAX_CHAT_CHARS = 8000
MAX_FENCE_CHARS = 20000
OUTBOX_PREVIEW_CHARS = 2000
OUTBOX_FULL_BYTES = 1 * MB  # the most of one outbox file /api/outbox sends
TOKEN_HEADER = "X-Organism-Token"
READ_ONLY_NOTE = "edit core\\config.json by hand"
SMALL_WORDS = frozenset({"a", "an", "and", "at", "by", "for", "from", "in", "of", "on", "or", "per", "the", "to", "with"})
JOURNAL_FIELDS = ("wake", "time", "urge", "verdict", "label", "reason", "did", "score_after", "model_calls", "lane_seconds", "wall_s",
                  "ended")
JOURNAL_FULL_FIELDS = JOURNAL_FIELDS + ("expect", "next")  # the Journal view shows each wake whole
UTF8_MAX_BYTES = 4  # the most bytes one character takes in UTF-8
FIND_SERVERS_WARNING = ("Looks on this computer and on the network it is connected to. Press it only on a network you "
                        "may look around on.")


def _read(path: Path) -> str:
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def _outbox_files(org: Organism) -> list[os.DirEntry[str]]:
    """The newest regular files directly inside body/outbox, at most caps.outbox_items; links and junctions are left out."""
    try:
        with os.scandir(org.paths.body / "outbox") as scan:
            files = [entry for entry in scan if entry.is_file(follow_symlinks=False) and not entry.is_junction()]
    except OSError:
        return []
    files.sort(key=lambda entry: entry.stat(follow_symlinks=False).st_mtime, reverse=True)
    return files[: org.settings.caps.outbox_items]


def _outbox_preview(body: Path, entry: os.DirEntry[str]) -> dict[str, object]:
    """One outbox file's first OUTBOX_PREVIEW_CHARS characters, and whether the file holds more. One read: a byte past
    the most those characters can take tells whether there is more."""
    text = read_body_text(body, Path(entry.path), OUTBOX_PREVIEW_CHARS * UTF8_MAX_BYTES + 1)
    return {"name": entry.name, "text": text[:OUTBOX_PREVIEW_CHARS], "cut": len(text) > OUTBOX_PREVIEW_CHARS}


def _outbox(org: Organism) -> list[dict[str, object]]:
    """Newest outbox messages, read through the core's confined reader; links are never followed."""
    return [_outbox_preview(org.paths.body, entry) for entry in _outbox_files(org)]


def outbox_file(org: Organism, name: str) -> tuple[int, dict[str, object]]:
    """(status, answer) for one outbox file whole, up to OUTBOX_FULL_BYTES. name must be the name of a file the Outbox
    card lists: it is compared with that listing and never joined into a path."""
    if not name:
        return HTTPStatus.BAD_REQUEST, {"error": "name the file: /api/outbox?name=<a file name as the Outbox card lists it>"}
    entry = next((entry for entry in _outbox_files(org) if entry.name == name), None)
    data = None if entry is None else read_body_bytes(org.paths.body, Path(entry.path), OUTBOX_FULL_BYTES + 1)
    if data is None:
        return HTTPStatus.NOT_FOUND, {"error": f"the outbox lists no file named {name!r}: reload the page to see the files it holds"}
    text = data[:OUTBOX_FULL_BYTES].decode("utf-8", errors="replace")
    return HTTPStatus.OK, {"name": name, "text": text, "cut": len(data) > OUTBOX_FULL_BYTES}


def configured_model(org: Organism) -> str:
    """The model the owner named: the saved option (it applies from the next wake), else the one in force; "" is
    the first model the server offers."""
    return str(read_options(org.paths.options).get("model_name", org.settings.model.name))


def model_list(org: Organism, query: dict[str, list[str]]) -> tuple[int, dict[str, object]]:
    """(status, answer) for /api/models?base_url=<url>: the models the server at that address offers (the address
    in force when none is given), checked by the base_url option's own rule and asked once (core.llm.list_models)."""
    base_url = query.get("base_url", [org.settings.model.base_url])[0]
    try:
        OPTION_SPECS["base_url"].validate("base_url", base_url)
    except OptionError as error:
        return HTTPStatus.BAD_REQUEST, {"error": f"{error} Type the server's address, like {QUICK_SERVERS[0][1]}, and try again."}
    try:
        models = list_models(base_url, org.settings.model)
    except ModelRequestError as error:
        return HTTPStatus.BAD_GATEWAY, {"error": str(error)}
    return HTTPStatus.OK, {
        "base_url": base_url, "current": configured_model(org), "in_use": getattr(org.client, "discovered_model", None),
        "models": [model.as_dict() for model in models],
    }


def _journal_row(row: dict[str, object], fields: tuple[str, ...]) -> dict[str, object]:
    return {name: row.get(name) for name in fields}


def journal_page(org: Organism, before: str | None) -> dict[str, object]:
    """One page of the Journal view: the caps.journal_rows history rows before the cursor `before` (None: from the
    newest), newest first, each with its own cursor "at". Paging is by position in the history file, never by wake
    number: a wake that died before it got its number is wake 0, and numbers can repeat. One page is read per call,
    so memory follows the page. "more" is False once the history and its backup are read to their start. A cursor
    the history did not give, or one whose file was rotated away, raises ValueError; a history file that is there
    but cannot be read now raises OSError."""
    page = org.journal.history.page(before, org.settings.caps.journal_rows)
    return {"rows": [_journal_row(row, JOURNAL_FULL_FIELDS) | {"at": at} for at, row in page.rows], "more": page.more}


def _wake_seconds(live: dict[str, object]) -> int | None:
    """How long the wake in progress has run, or None between wakes. Uptime is the runner's, not the wake's."""
    started = live.get("wake_started")
    if live.get("state") != "waking" or not isinstance(started, (int, float)):
        return None
    return max(0, round(time.time() - started))


def build_status(org: Organism, thread: ChatThread) -> dict[str, object]:
    """Everything the Home view shows. Every list is bounded by settings.caps whatever the history length."""
    caps = org.settings.caps
    history = org.journal.history.tail(caps.chart_points)
    vitals = org.vitals_log.tail(caps.vitals_rows)
    live = org.live.snapshot()
    status = {
        "live": live, "paused": org.paths.stop_flag.exists(),
        "uptime_s": round(time.time() - float(live.get("started", time.time()))),
        "wake_s": _wake_seconds(live),
        "lanes": org.pool.status(), "lane_cap": org.pool.cap,
        "vitals": vitals[-1] if vitals else None,
        "score_series": [{"wake": row.get("wake"), "score": row.get("score_after"), "verdict": row.get("verdict")} for row in history],
        "size_series": [{"time": row.get("time"), "size": row.get("size_bytes"), "ram": row.get("ram")} for row in vitals],
        "journal": [_journal_row(row, JOURNAL_FIELDS) for row in history[-caps.journal_rows:]][::-1],
        "outbox": _outbox(org),
        "objective": _read(org.paths.objective_canonical)[:MAX_OBJECTIVE_CHARS],
        "chat": thread.recent(org.settings.chat.thread_entries),
        "permissions": read_permissions(org.paths.permissions),
        "quarantine": _guarded_panel(lambda: quarantine_report(org.repo)),
        "world": _guarded_panel(lambda: {"enabled": org.settings.world.enabled}
                                     | world_status(org.paths, admissible=org.settings.world.admissible_dialects)),
        "ratings": current_ratings(org.paths),
        "selfapply": _guarded_panel(lambda: selfapply_status(org.paths, org.settings.storage.jsonl_max_bytes)),
        "rsi": _guarded_panel(lambda: measure(org.paths, org.settings).as_dict()),
        "mind": {"base_url": org.settings.model.base_url, "failing_since": mind_failing_since(org.paths)},
        "creature": _guarded_panel(lambda: creature_status(org.paths, history, lambda: every_history_row(org.journal.history))),
    } | steer_status(org.paths, org.settings, speed_log(org.paths, org.settings.storage.jsonl_max_bytes), organism_books(org))
    status["driver"] = _driver_schedule(status.get("driver"), org.settings.steer.driver_every)
    return status


def _driver_schedule(driver: object, every: int) -> object:
    """The Driver panel plus its cadence, read only: it runs every `every` wakes, so the next run follows
    wake last_run_wake + every (wake `every` before its first run). A panel that could not be read is left as it is."""
    if not isinstance(driver, dict) or "error" in driver:
        return driver
    last = driver.get("last_run_wake")
    start = last if isinstance(last, int) and not isinstance(last, bool) else 0
    return driver | {"driver_every": every, "next_run_wake": start + every}


def _guarded_panel(read: Callable[[], dict[str, object]]) -> dict[str, object]:
    """A Home panel; one that cannot be read says why instead of breaking the page."""
    try:
        return read()
    except Exception as error:  # the page must render whatever one panel does
        log.exception("a Home panel could not be read")
        return {"error": f"{type(error).__name__}: {error}"}


# ---------------------------------------------------------------- the Settings view

def config_defaults(org: Organism) -> Settings | None:
    """The settings as core/config.json gives them (the defaults), or None when it cannot be read."""
    try:
        return load_settings(org.paths.config_file)
    except ConfigError as error:
        log.warning("Settings page shows no defaults: %s", error)
        return None


def _number(value: object) -> float:
    return float(value) if isinstance(value, (int, float)) and not isinstance(value, bool) else 0.0


def live_use(org: Organism) -> dict[str, str]:
    """What is in use now beside each limit, from the last vitals reading."""
    rows = org.vitals_log.tail(1)
    vitals = rows[0] if rows and isinstance(rows[0], dict) else {}
    sizes = vitals.get("size_bytes") if isinstance(vitals.get("size_bytes"), dict) else {}
    ram = vitals.get("ram") if isinstance(vitals.get("ram"), dict) else {}
    percents = vitals.get("size_percent") if isinstance(vitals.get("size_percent"), dict) else {}
    fullest = max((_number(value) for value in percents.values()), default=0.0)  # type: ignore[union-attr]
    job_peak = f"{_number(ram.get('job_peak_mb')):g} MB"  # type: ignore[union-attr]
    return {
        "job_limit_mb": job_peak, "process_limit_mb": f"{job_peak} for all processes together",
        "core_limit_mb": f"{_number(ram.get('core_mb')):g} MB",  # type: ignore[union-attr]
        "memory_gb": f"{_number(sizes.get('memory')) / GB:.1f} GB", "downloads_gb": f"{_number(sizes.get('downloads')) / GB:.1f} GB",  # type: ignore[union-attr]
        "self_mb": f"{_number(sizes.get('self')) / MB:.1f} MB", "body_gb": f"{_number(sizes.get('body')) / GB:.1f} GB",  # type: ignore[union-attr]
        "prune_at_percent": f"fullest budget {fullest:g}%",
        "tidy_at": f"{_number(vitals.get('loose_files')):g} loose files now",
    }


def _escape(value: object) -> str:
    return html.escape(json.dumps(value) if isinstance(value, bool) else str(value), quote=True)


def _shown(value: object) -> str:
    """A value as the owner reads it: switches as On or Off, a missing value in plain words."""
    if isinstance(value, bool):
        return "On" if value else "Off"
    return "Not set" if value is None else str(value)


def _title_case(text: str) -> str:
    """An owner-facing label in Title Case; a trailing note in brackets, like a unit, keeps its own case."""
    words, _, note = str(text).replace("_", " ").partition("(")
    titled = " ".join(
        word if index and word.lower() in SMALL_WORDS else word[:1].upper() + word[1:]
        for index, word in enumerate(words.split())
    )
    return f"{titled} ({note}" if note else titled


def _cell(caption: str, content: str, kind: str) -> str:
    return f'<div class="cell {kind}"><span class="cell-cap">{caption}</span>{content}</div>'


def _value(value: object) -> str:
    return f'<span class="mono">{_escape(_shown(value))}</span>'


def _name_cell(label: str, description: str, extra: str = "") -> str:
    """The first cell of a Settings row: the label, what it means and any notes."""
    meaning = f'<p class="opt-desc">{_escape(description)}</p>' if description else ""
    return f'<div class="cell opt-name"><span class="opt-label">{_escape(_title_case(label))}</span>{meaning}{extra}</div>'


def _input(name: str, spec: OptionSpec, value: object) -> str:
    label = _escape(f"New value for {spec.label}")
    attributes = f'data-opt="{_escape(name)}" data-group="{_escape(spec.group)}" aria-label="{label}"'
    if spec.kind is bool:
        options = "".join(
            f'<option value="{choice}"{" selected" if choice == json.dumps(value) else ""}>{shown}</option>'
            for choice, shown in (("true", "On"), ("false", "Off"))
        )
        return f'<select {attributes} data-kind="bool">{options}</select>'
    if spec.choices:
        options = "".join(f'<option{" selected" if choice == str(value) else ""}>{_escape(choice)}</option>' for choice in spec.choices)
        return f'<select {attributes} data-kind="text">{options}</select>'
    kind = "text" if spec.kind is str else "number"
    return f'<input {attributes} data-kind="{kind}" value="{_escape(value)}">'


def _applies(spec: OptionSpec) -> str:
    return spec.meaning + (" Applies at the next start." if spec.restart else "")


def _read_only_row(name: str, spec: OptionSpec, view: SettingsView) -> str:
    """A row the page shows but never sends: the value, and where the owner changes it."""
    value = f'<span class="mono" data-opt="{_escape(name)}" data-readonly="true">{_escape(view.current.get(name))}</span>'
    return (
        '<div class="opt-row readonly">' + _name_cell(spec.label, _applies(spec))
        + _cell("Value", value, "opt-wide") + _cell("How to Change", f'<span class="muted">Read only here: {READ_ONLY_NOTE}</span>', "opt-note")
        + "</div>"
    )


def _option_row(name: str, spec: OptionSpec, view: SettingsView, control: Callable[[object], str] | None = None) -> str:
    """One option's row; control draws the New Value control from the saved value (default: _input, sent by its
    group's Save button)."""
    if is_read_only(name):
        return _read_only_row(name, spec, view)
    current = view.current.get(name)
    stored = view.stored.get(name, current)
    draw = control or (lambda value: _input(name, spec, value))
    when = "at the next start" if spec.restart else "from the next wake"
    pending = "" if stored == current else f'<span class="pending">Saved: {_escape(_shown(stored))}, applies {when}</span>'
    use = f'<p class="opt-meta">Currently in use: {_escape(view.use[name])}</p>' if name in view.use else ""
    allowed = f'<p class="opt-meta">Allowed: {_escape(spec.range_text())}</p>'
    default = _value(view.defaults[name]) if name in view.defaults else '<span class="muted">Unknown</span>'
    reset = f'<button class="btn ghost" type="button" data-reset="{_escape(name)}" onclick="resetOption(this.dataset.reset)">Reset</button>'
    return (
        '<div class="opt-row">' + _name_cell(spec.label, _applies(spec), allowed + use)
        + _cell("Current", _value(current) + pending, "opt-now") + _cell("New Value", draw(stored), "opt-control")
        + _cell("Default", default, "opt-default") + f'<div class="cell opt-action">{reset}</div></div>'
    )


def _info_row(label: str, value: object, meaning: str) -> str:
    return '<div class="opt-row">' + _name_cell(label, meaning) + _cell("Value", _escape(value), "opt-full") + "</div>"


# ---------------------------------------------------------------- the Model card

MODEL_CARD_OPTIONS = ("base_url", "model_name")  # drawn in the Model card and saved by its own button, never by a group's


def _address_control(stored: object) -> str:
    """The server address input and one quick-fill button per usual local server."""
    quick = "".join(
        f'<button class="btn ghost" type="button" data-url="{_escape(url)}" title="{_escape(url)}" '
        f'onclick="quickFill(this.dataset.url)">{_escape(name)}</button>' for name, url in QUICK_SERVERS
    )
    return (
        f'<input id="model-base-url" data-opt="base_url" data-kind="text" aria-label="New model server address" value="{_escape(stored)}">'
        f'<div class="quick-fill"><span class="cell-cap">Quick Fill</span>{quick}</div>'
    )


def _model_control(stored: object) -> str:
    """The model select (the first model the server offers, and the saved name) and the Find Models button."""
    name = str(stored or "")
    saved = f'<option value="{_escape(name)}" selected>{_escape(name)}</option>' if name else ""
    return (
        f'<select id="model-name" data-opt="model_name" data-kind="text" aria-label="New model">'
        f'<option value="">{_escape(FIRST_MODEL)}</option>{saved}</select>'
        '<button class="btn ghost" type="button" onclick="findModels()">Find Models</button>'
    )


def _in_use(org: Organism) -> str:
    model = getattr(org.client, "discovered_model", None)
    return str(model) if model else "Not measured yet: the server is asked on the first model call"


def _model_card(view: SettingsView) -> str:
    """The server address and the model, saved together (saveModel), with what is in use now and a line for what
    Find Models found wrong."""
    rows = [_option_row(name, OPTION_SPECS[name], view, control)
            for name, control in (("base_url", _address_control), ("model_name", _model_control))]
    return (
        '<div class="model-card" id="model-card"><div class="card-head"><h3>Model</h3>'
        '<span class="caption">The server the mind runs on and the model it asks for</span></div>'
        f'<div class="rows">{"".join(rows)}</div>'
        f'<p class="opt-meta" id="model-in-use"><b>In Use Now:</b> {_escape(_in_use(view.org))}</p>'
        '<p id="model-note" class="model-note" role="status" hidden></p>'
        f'{_find_servers_block()}'
        '<div class="row-actions"><button class="btn primary" type="button" onclick="saveModel()">Save Model</button></div></div>'
    )


def _find_servers_block() -> str:
    """The Find Servers button, the line saying where it looks, and the box its results are drawn in (findServers)."""
    return (
        '<div class="find-servers"><button class="btn ghost" type="button" id="find-servers" onclick="findServers()">'
        f'Find Servers</button><p class="opt-meta">{_escape(FIND_SERVERS_WARNING)}</p>'
        '<p id="servers-note" class="model-note" role="status" hidden></p><div id="servers-found" class="servers-found"></div></div>'
    )


class SettingsView:
    """Everything one render of the Settings page needs, read once."""

    def __init__(self, org: Organism) -> None:
        defaults = config_defaults(org)
        self.org = org
        self.current = current_options(org.settings)
        self.stored = self.current | read_options(org.paths.options)
        self.defaults = current_options(defaults) if defaults else {}
        self.use = live_use(org)

    def extra_rows(self, group: str) -> list[str]:
        if group == "Loops":
            return tuning_rows(self.org)
        if group == "Mind":
            window = getattr(self.org.client, "context_window", None)
            shown = f"{window} tokens" if window else "not reported yet: compaction uses the thresholds set under Context"
            return [_info_row("context window in use", shown, "The most tokens one prompt and reply may hold on the node: "
                              "the context window set above, else what /v1/models reports. Compaction starts early enough to fit it.")]
        if group == "Dashboard":
            from core.install import autostart_state  # kept lazy: shell calls only when the page asks
            state = autostart_state()
            shown = f"{'on' if state['on'] else 'off'} ({state['shortcut']})"
            return [_info_row("start at sign-in", shown, "Changed only by runner.py setup --autostart or --no-autostart.")]
        return []


def _tuning_row(row: dict[str, object]) -> str:
    option, locked = str(row.get("option", "")), row.get("locked") is True
    when = row.get("last_change")
    change = f'Wake {when}, by {row.get("who") or "unknown"}: {row.get("reason") or "no reason given"}' if when is not None else "Not moved yet"
    state = "Locked: only the owner moves it." if locked else "Moves with what is measured."
    switch = (
        f'<button class="switch" type="button" role="switch" aria-checked="{_escape(locked)}" data-lock="{_escape(option)}" '
        f'data-locked="{_escape(not locked)}" onclick="lockOption(this.dataset.lock,this.dataset.locked)">'
        f'<span class="track" aria-hidden="true"></span><span>{"Unlock" if locked else "Lock"}</span></button>'
    )
    return (
        '<div class="opt-row">' + _name_cell(option, state, '<span class="badge">Self-Tuned</span>')
        + _cell("Value", _value(row.get("value")), "opt-now") + _cell("Last Change", _escape(change), "opt-change")
        + f'<div class="cell opt-action">{switch}</div></div>'
    )


def tuning_rows(org: Organism) -> list[str]:
    """Each self-tuned option with its value, last change, who and why, and a lock toggle."""
    tuning = organism_books(org).tuning
    if tuning is None:
        return [_info_row("self-tuned options", "none yet", "Self-tuning starts when the loop book is in place.")]
    try:
        rows = tuning.status()
    except Exception as error:  # the page still renders when the tuning cannot report
        log.exception("tuning status failed")
        return [_info_row("self-tuned options", f"unavailable: {type(error).__name__}: {error}", "See logs/organism.log.")]
    return [_tuning_row(row) for row in rows if isinstance(row, dict)] or [_info_row("self-tuned options", "none moved yet", "")]


def _wall_section(org: Organism) -> str:
    membrane = read_permissions(org.paths.permissions)["membrane"]
    options = "".join(f'<option{" selected" if mode == membrane else ""}>{mode}</option>' for mode in ("fenced", "sealed"))
    fence = org.paths.root / FENCE_FILE
    text = _read(fence)[:MAX_FENCE_CHARS] or "(no fence file yet: the defaults apply)"
    control = f'<select id="membrane" aria-label="New membrane mode">{options}</select>'
    membrane_row = (
        '<div class="opt-row">'
        + _name_cell("membrane mode", "Fenced: its code reaches the internet. Sealed: no network at all.",
                     '<p class="opt-meta">Allowed: fenced, sealed</p>')
        + _cell("Current", _value(membrane), "opt-now") + _cell("New Value", control, "opt-control")
        + _cell("Default", _value("fenced"), "opt-default")
        + '<div class="cell opt-action"><button class="btn primary" type="button" onclick="saveMembrane()">Save Wall</button></div></div>'
    )
    fence_row = (
        '<div class="opt-row">' + _name_cell("fence file", "Folders and hosts its code may never reach. Read only here: edit the file by hand.")
        + _cell("File", f'<code class="path">{_escape(fence)}</code><pre class="fence">{_escape(text)}</pre>', "opt-full") + "</div>"
    )
    return _group_card("Wall", [membrane_row, fence_row])


def _group_card(title: str, rows: list[str], footer: str = "", read_only: bool = False) -> str:
    """One Settings group as a card: its title, a Read Only badge where it applies, the rows and the Save button."""
    badge = '<span class="badge">Read Only</span>' if read_only else ""
    foot = f'<div class="card-foot">{footer}</div>' if footer else ""
    classes = "card group readonly" if read_only else "card group"
    return (
        f'<section class="{classes}"><div class="card-head"><h2>{_escape(title)}</h2>{badge}</div>'
        f'<div class="rows">{"".join(rows)}</div>{foot}</section>'
    )


def _group_section(group: str, view: SettingsView) -> str:
    card = [_model_card(view)] if group == OPTION_SPECS["base_url"].group else []
    rows = card + [_option_row(name, spec, view) for name, spec in OPTION_SPECS.items()
                   if spec.group == group and name not in MODEL_CARD_OPTIONS]
    rows += view.extra_rows(group)
    read_only = group in READ_ONLY_GROUPS
    save = "" if read_only else f'<button class="save" type="button" onclick="saveGroup({_escape(json.dumps(group))})">Save {_escape(group)}</button>'
    return _group_card(group, rows, save, read_only)


def render_settings(org: Organism, token: str = "", start: str = "") -> str:
    """The one Settings page: every option, in the owner's group order, every value escaped.

    token is the dashboard's per-start POST token, embedded so the page's own Save buttons work.
    """
    view = SettingsView(org)
    sections = [_wall_section(org) if group == "Wall" else _group_section(group, view) for group in OPTION_GROUPS]
    return fill_page(SETTINGS_PAGE, token, start).replace("@@GROUPS@@", "".join(sections))


def fill_page(template: str, token: str, start: str) -> str:
    """A page template with the placeholders every page holds filled: @@TOKEN@@ (the POST token) and @@START@@."""
    return template.replace("@@TOKEN@@", _escape(token)).replace("@@START@@", _escape(start))


# ---------------------------------------------------------------- server

class Dashboard:
    def __init__(self, org: Organism, port: int | None = None) -> None:
        host = org.settings.dashboard.host
        if not is_loopback_host(host):
            raise ConfigError(f"dashboard host {host!r} is not a loopback address. Set dashboard.host to 127.0.0.1 in core/config.json.")
        self.org = org
        self.token = secrets.token_urlsafe(32)  # new every start; every POST must carry it
        self.owner_key = load_owner_key(org.paths.owner_key)  # every request must carry it in the owner cookie
        self.start_id = secrets.token_hex(8)  # an open page reloads itself when the status names another start
        self.page_watch = PageWatch(org.paths.dashboard_page)  # noted before the socket listens (core.owner_key)
        self.hunting = threading.Lock()  # held while Find Servers runs: one hunt at a time
        self.thread = ChatThread(org.paths.chat, org.settings.storage.chat_max_messages)
        self.responder = ChatResponder(org, self.thread)
        handler = type("BoundHandler", (_Handler,), {"board": self})
        self._server = ThreadingHTTPServer((host, org.settings.dashboard.port if port is None else port), handler)
        self._server.daemon_threads = True
        self.port = self._server.server_address[1]
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        self._thread = threading.Thread(target=self._server.serve_forever, name="dashboard", daemon=True)
        self._thread.start()
        log.info("dashboard on http://127.0.0.1:%d/", self.port)

    def stop(self) -> None:
        """Stop serving and free the port. Safe on a board that was never started (shutdown would wait forever)."""
        if self._thread is not None:
            self._server.shutdown()
        self._server.server_close()

    def allowed_hosts(self) -> set[str]:
        return {f"{name}:{self.port}" for name in DASHBOARD_HOSTS}

    def page(self) -> str:
        objective = html.escape(_read(self.org.paths.objective_canonical)[:MAX_OBJECTIVE_CHARS])
        return fill_page(PAGE, self.token, self.start_id).replace("@@OBJECTIVE@@", objective)

    def journal_view(self) -> str:
        return fill_page(JOURNAL_PAGE, self.token, self.start_id)

    def token_ok(self, given: str) -> bool:
        return hmac.compare_digest(given.encode("utf-8"), self.token.encode("utf-8"))

    def owner_ok(self, cookie_header: str) -> bool:
        return holds_key(cookie_header, self.owner_key)

    def redeem(self, ticket: str) -> bool:
        """True for the ticket `runner.py open` made, unexpired; the ticket is used up either way."""
        return redeem_ticket(self.org.paths.owner_ticket, ticket)

    def chat(self, text: str) -> None:
        threading.Thread(target=self.responder.respond, args=(text,), name="chat", daemon=True).start()


class _Handler(BaseHTTPRequestHandler):
    board: Dashboard

    def log_message(self, format: str, *args: object) -> None:
        log.debug("dashboard: " + format, *args)

    def parse_request(self) -> bool:
        """Refuse, for every method, a request not addressed to this dashboard's own Host (DNS rebinding)."""
        if not super().parse_request():
            return False
        if self.headers.get("Host", "") in self.board.allowed_hosts():
            return True
        self.close_connection = True
        self._json(HTTPStatus.FORBIDDEN, {"error": "this dashboard answers only requests addressed to 127.0.0.1:<port> or localhost:<port>"})
        return False

    def _send(self, status: int, body: str, content_type: str = "application/json") -> None:
        data = body.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", f"{content_type}; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "default-src 'self'; script-src 'unsafe-inline'; style-src 'unsafe-inline'; img-src 'self' data:")
        self.end_headers()
        self.wfile.write(data)

    def _json(self, status: int, payload: object) -> None:
        self._send(status, json.dumps(payload, ensure_ascii=False))

    def _owner_only(self) -> bool:
        """True for a request carrying the owner cookie; any other gets the one refusal page, which shows nothing."""
        if self.board.owner_ok(self.headers.get("Cookie", "")):
            return True
        self._refuse_visitor()
        return False

    def _refuse_visitor(self) -> None:
        self.close_connection = True
        self._send(HTTPStatus.FORBIDDEN, OWNER_ONLY_PAGE, "text/html")

    def _owner_entry(self) -> None:
        """/owner?ticket=...: the ticket `runner.py open` made buys the owner cookie once. A wrong, expired or
        missing ticket gets the same refusal as any visitor, so the route tells a prober nothing."""
        ticket = parse_qs(urlsplit(self.path).query).get("ticket", [""])[0]
        if not self.board.redeem(ticket):
            self._refuse_visitor()
            return
        log.info("the owner opened the dashboard with a ticket")
        self.send_response(HTTPStatus.SEE_OTHER)
        self.send_header("Location", "/")
        self.send_header("Set-Cookie", owner_cookie(self.board.owner_key))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        parts = urlsplit(self.path)
        if parts.path == OWNER_ROUTE:
            self._owner_entry()
            return
        if not self._owner_only():
            return
        route = _GET_ROUTES.get(parts.path)
        if route is None:
            self._json(HTTPStatus.NOT_FOUND, {"error": "no such page"})
            return
        route(self, parse_qs(parts.query, keep_blank_values=True))

    def _home(self, query: dict[str, list[str]]) -> None:
        self._send(HTTPStatus.OK, self.board.page(), "text/html")

    def _settings(self, query: dict[str, list[str]]) -> None:
        self._send(HTTPStatus.OK, render_settings(self.board.org, self.board.token, self.board.start_id), "text/html")

    def _journal_view(self, query: dict[str, list[str]]) -> None:
        self._send(HTTPStatus.OK, self.board.journal_view(), "text/html")

    def _status(self, query: dict[str, list[str]]) -> None:
        if self.headers.get(PAGE_POLL_HEADER):  # the cookie was checked; an unmarked poll is an older page that never reloads
            self.board.page_watch.polled_now()
        self._json(HTTPStatus.OK, build_status(self.board.org, self.board.thread) | {"board_start": self.board.start_id})

    def _journal(self, query: dict[str, list[str]]) -> None:
        try:
            page = journal_page(self.board.org, query.get("before", [None])[0])
        except ValueError as error:
            self._json(HTTPStatus.BAD_REQUEST, {"error": str(error)})
            return
        except OSError as error:  # a file there but held for a moment (a sharing violation, a scan) is not the first wake
            log.warning("the journal history could not be read: %s", error)
            self._json(HTTPStatus.SERVICE_UNAVAILABLE, {"error": f"the history could not be read just now ({error}): try again in a moment"})
            return
        self._json(HTTPStatus.OK, page)

    def _outbox_whole(self, query: dict[str, list[str]]) -> None:
        status, answer = outbox_file(self.board.org, query.get("name", [""])[0])
        self._json(status, answer)

    def _models(self, query: dict[str, list[str]]) -> None:
        self._json(*model_list(self.board.org, query))

    def _same_origin(self) -> bool:
        origin = self.headers.get("Origin", "")
        return origin in {f"http://{name}" for name in self.board.allowed_hosts()}

    def _body(self) -> tuple[int, dict[str, object] | None]:
        """(status, JSON object). A bad, negative or too large Content-Length is refused before reading."""
        declared = (self.headers.get("Content-Length") or "0").strip()
        if not declared.isdigit():
            return HTTPStatus.BAD_REQUEST, None
        length = int(declared)
        if length > MAX_POST_BYTES:
            self.close_connection = True
            return HTTPStatus.REQUEST_ENTITY_TOO_LARGE, None
        try:
            data = json.loads(self.rfile.read(length) or b"{}")
        except ValueError:
            return HTTPStatus.BAD_REQUEST, None
        return (HTTPStatus.OK, data) if isinstance(data, dict) else (HTTPStatus.BAD_REQUEST, None)

    def do_POST(self) -> None:
        if not self._owner_only():
            return
        if not self._same_origin():
            self._json(HTTPStatus.FORBIDDEN, {"error": "requests are accepted only from this dashboard's own page"})
            return
        if not self.board.token_ok(self.headers.get(TOKEN_HEADER, "")):
            self.close_connection = True
            self._json(HTTPStatus.FORBIDDEN, {"error": f"missing or wrong {TOKEN_HEADER}: reload the dashboard page (the token is new every start)"})
            return
        status, body = self._body()
        if body is None:
            self.close_connection = True
            self._json(status, {"error": f"send a JSON object with a valid Content-Length of at most {MAX_POST_BYTES} bytes"})
            return
        action = _ACTIONS.get(self.path)
        if action is None:
            self._json(HTTPStatus.NOT_FOUND, {"error": "no such action"})
            return
        status, payload = action(self.board, body)
        self._json(status, payload)


def _pause(board: Dashboard, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    board.org.paths.stop_flag.write_text("paused from the dashboard\n", encoding="utf-8")
    return HTTPStatus.OK, {"paused": True}


def _resume(board: Dashboard, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    board.org.paths.stop_flag.unlink(missing_ok=True)
    return HTTPStatus.OK, {"paused": False}


def _shutdown(board: Dashboard, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    if body.get("confirm") is not True:
        return HTTPStatus.BAD_REQUEST, {"error": "shutdown needs {\"confirm\": true}"}
    board.org.paths.shutdown_flag.write_text("shutdown from the dashboard\n", encoding="utf-8")
    return HTTPStatus.OK, {"shutdown": "requested: the runner exits after the current step"}


def _required_text(body: dict[str, object], limit: int) -> str | None:
    """body["text"] when it is non-empty text of at most limit characters, else None."""
    text = body.get("text")
    return text if isinstance(text, str) and text.strip() and len(text) <= limit else None


def _objective(board: Dashboard, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    text = _required_text(body, MAX_OBJECTIVE_CHARS)
    if text is None:
        return HTTPStatus.BAD_REQUEST, {"error": f"the objective must be non-empty text under {MAX_OBJECTIVE_CHARS} characters"}
    board.org.paths.objective_canonical.write_text(text, encoding="utf-8")
    log.info("objective changed from the dashboard (%d characters)", len(text))
    return HTTPStatus.OK, {"saved": "the next wake reads the new objective"}


def _options(board: Dashboard, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    def write() -> dict[str, object]:
        return write_options(board.org.paths.options, body, config_defaults(board.org))
    return _owner_options(board, "options set", write, "saved: each applies from the next wake, or at the next start where marked")


def _reset_option(board: Dashboard, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    def write() -> dict[str, object]:
        return reset_option(board.org.paths.options, str(body.get("name", "")), config_defaults(board.org))
    return _owner_options(board, "option reset", write, "back to the config.json default from the next wake")


def _owner_options(board: Dashboard, how: str, write: Callable[[], dict[str, object]], note: str) -> tuple[int, dict[str, object]]:
    """Store the owner's options by write (a refused value is a 400), log them, and log the names whose stored value
    changed as an owner change (core.owner_changes), so the RSI gauge flags the epoch."""
    before = read_options(board.org.paths.options)
    try:
        after = write()
    except OptionError as error:
        return HTTPStatus.BAD_REQUEST, {"error": str(error)}
    log.info("%s from the dashboard: %s", how, after)
    changed = sorted(name for name in before.keys() | after.keys() if before.get(name) != after.get(name))
    if changed:
        note_owner_change(board.org.paths, board.org.settings.storage.jsonl_max_bytes, f"{how}: {', '.join(changed)}")
    return HTTPStatus.OK, {"options": after, "note": note}


def _membrane(board: Dashboard, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    try:
        switches = write_permission(board.org.paths.permissions, "membrane", str(body.get("membrane", "")))
    except OptionError as error:
        return HTTPStatus.BAD_REQUEST, {"error": str(error)}
    log.info("membrane mode set to %s from the dashboard", switches["membrane"])
    return HTTPStatus.OK, {"membrane": switches["membrane"], "note": "applies to the next run of its code"}


def _lock_option(board: Dashboard, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    option, locked = body.get("option"), body.get("locked")
    if option not in OPTION_SPECS or not isinstance(locked, bool):
        return HTTPStatus.BAD_REQUEST, {"error": 'send {"option": <a known option>, "locked": true or false}'}
    tuning = organism_books(board.org).tuning
    if tuning is None:
        return HTTPStatus.CONFLICT, {"error": "self-tuning is not in place yet, so there is nothing to lock"}
    tuning.lock(str(option), locked)
    log.info("option %s %s from the dashboard", option, "locked" if locked else "unlocked")
    return HTTPStatus.OK, {"note": f"{option} {'locked: only the owner moves it now' if locked else 'unlocked: it moves with what is measured'}"}


def _rated_preview(board: Dashboard, kind: str, item: str) -> str | None:
    """The text of the chat answer or outbox item being rated, or None when there is no such item."""
    if kind == "chat":
        entries = board.thread.recent(board.org.settings.storage.chat_max_messages)
        return next((str(entry.get("text", "")) for entry in entries if entry.get("id") == item and entry.get("role") == "organism"), None)
    return next((str(entry["text"]) for entry in _outbox(board.org) if entry["name"] == item), None)


def _rate(board: Dashboard, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    kind, item, rating = body.get("kind"), body.get("id"), body.get("rating")
    problem = rating_problem(kind, item, rating)
    if problem:
        return HTTPStatus.BAD_REQUEST, {"error": f'send {{"kind": "chat" or "outbox", "id": ..., "rating": 1 or -1}}: {problem}'}
    preview = _rated_preview(board, str(kind), str(item))
    if preview is None:
        return HTTPStatus.NOT_FOUND, {"error": f"no {kind} item {item!r} to rate: reload the page"}
    record_rating(
        board.org.paths, board.org.settings.storage.jsonl_max_bytes,
        kind=str(kind), item=str(item), rating=int(rating), preview=preview,  # type: ignore[call-overload]
    )
    return HTTPStatus.OK, {"rated": f"{kind} {item}: {'up' if rating == UP else 'down'}"}


def _chat(board: Dashboard, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    text = _required_text(body, MAX_CHAT_CHARS)
    if text is None:
        return HTTPStatus.BAD_REQUEST, {"error": f"send a JSON object with non-empty text under {MAX_CHAT_CHARS} characters"}
    board.chat(text.strip())
    return HTTPStatus.ACCEPTED, {"queued": "the answer appears in the thread"}


def _find_servers(board: Dashboard, body: dict[str, object]) -> tuple[int, dict[str, object]]:
    """The owner's Find Servers (core.model_hunt), one hunt at a time: a second press while one runs gets 409."""
    if not board.hunting.acquire(blocking=False):
        return HTTPStatus.CONFLICT, {"error": "Find Servers is already looking. Wait for it to finish, then press it again."}
    try:
        return HTTPStatus.OK, find_servers(board.org.settings)
    finally:
        board.hunting.release()


_ACTIONS = {
    "/api/pause": _pause, "/api/resume": _resume, "/api/shutdown": _shutdown,
    "/api/objective": _objective, "/api/options": _options, "/api/options/reset": _reset_option,
    "/api/membrane": _membrane, "/api/chat": _chat, "/api/tuning/lock": _lock_option, "/api/rate": _rate,
    "/api/find_servers": _find_servers,
}

_GET_ROUTES: dict[str, Callable[[_Handler, dict[str, list[str]]], None]] = {  # every one behind _owner_only in do_GET
    "/": _Handler._home, "/settings": _Handler._settings, "/journal": _Handler._journal_view,
    "/api/status": _Handler._status, "/api/journal": _Handler._journal, "/api/outbox": _Handler._outbox_whole,
    "/api/models": _Handler._models,
}

