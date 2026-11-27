"""The policy host (P-41, S5): the kernel's one way to ask the cortex, and it never trusts the answer.

PolicyHost.call(hook, payload) gives a HookResult(output, source, fault). The input must pass the hook's contract
(core.cortex_contract) before it is sent; the answer is asked of one CortexWorker per wake (started lazily from the
live slot through Sandbox.start_cortex_worker, ended by close()) within the hook's deadline, then validated and
clamped (HookSpec.admit). Anything else, a crash, a hang, a refused or invalid answer, a broken protocol, a worker that
will not start, no live slot, gives the hook's safe default with the reason in fault (P-41 section 1, rule 6).

A broken worker is restarted at most max_restarts times in a wake; then the seed slot (when given) gets the same
chances, then the host stays on safe defaults until the wake ends (section 6: a live worker that hangs gets one
restart per wake, then the seed). Every fault is kept for the wake (faults()) and logged once.
"""

from __future__ import annotations

import copy
import itertools
import json
import logging
import threading
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from core.cortex_contract import HookSpec, hook_spec
from core.errors import SandboxError, SeedError
from core.referee import JsonlLog
from core.sandbox import MAX_LINE_BYTES, CortexWorkerError
from core.selfapply import SEED_SLOT, LiveRecord
from core.settings import Paths

log = logging.getLogger("organism.cortex_host")

HARNESS_NAME = "_harness.py"  # core.selfapply.HARNESS_NAME: the harness in every slot
FAULTS_FILE = "faults.jsonl"  # in state/selfapply/: one line per answer the kernel did not take from the cortex
FAULT_REASON_CHARS = 2000
DEFAULT_RESTARTS = 1
# Where an answer came from: the live slot, the seed slot, or the kernel's own safe default.
CORTEX, SEED, KERNEL = "cortex", "seed", "kernel"
# Why the cortex answer was not used: the first word of HookResult.fault and HookFault.kind.
BAD_INPUT = "bad_input"
NO_LIVE_SLOT = "no_live_slot"
START_FAILED = "start_failed"
CRASHED = "crashed"
TIMED_OUT = "timed_out"
PROTOCOL = "protocol"
HOOK_ERROR = "hook_error"
INVALID_OUTPUT = "invalid_output"
OFF = "off"
CLOSED = "closed"
_LATE = ("did not answer within", "did not take its input within")  # core.sandbox.CortexWorker's words for a hang

SlotSource = Path | Callable[[], Path | None]


class WorkerPort(Protocol):
    """What the host needs of core.sandbox.CortexWorker."""

    def ask(self, line: str, timeout_s: float) -> str: ...

    def close(self) -> None: ...


StartWorker = Callable[[Path, str], WorkerPort]


@dataclass(frozen=True)
class HookResult:
    output: dict[str, object]
    source: str  # CORTEX, SEED or KERNEL
    fault: str  # "" when the cortex answer was used; else "<kind>: <reason>"


@dataclass(frozen=True)
class HookFault:
    hook: str
    kind: str
    reason: str
    source: str  # the slot that failed, or KERNEL when no slot was asked


class _Failed(Exception):
    """One way a cortex answer could not be used; worker_broken when the worker must not be asked again."""

    def __init__(self, kind: str, reason: str, *, worker_broken: bool = False) -> None:
        super().__init__(reason)
        self.kind = kind
        self.worker_broken = worker_broken


def _locate(source: SlotSource) -> Path:
    """The slot folder, or _Failed(NO_LIVE_SLOT) when there is none or it holds no harness."""
    try:
        slot = source() if callable(source) else source
    except (SeedError, OSError, ValueError) as error:
        raise _Failed(NO_LIVE_SLOT, f"the slot could not be found ({error}); run setup, which reconciles live.json") from error
    if slot is None or not Path(slot).is_dir():
        raise _Failed(NO_LIVE_SLOT, f"there is no slot folder ({slot}); run setup, which imports the seed and makes a slot live")
    if not (Path(slot) / HARNESS_NAME).is_file():
        raise _Failed(NO_LIVE_SLOT, f"the slot {slot} holds no {HARNESS_NAME}; materialize it again")
    return Path(slot)


def _request_line(request_id: int, hook: str, payload: dict[str, object]) -> str:
    line = json.dumps({"id": request_id, "hook": hook, "input": payload}, ensure_ascii=True, allow_nan=False)
    if len(line) > MAX_LINE_BYTES:
        raise _Failed(BAD_INPUT, f"the request is {len(line)} bytes, over the {MAX_LINE_BYTES} byte line limit; send less input")
    return line


def _answer_output(raw: str, request_id: int) -> object:
    """The output of one answer line; _Failed for a refused answer or a broken protocol."""
    try:
        answer = json.loads(raw)
    except ValueError as error:
        raise _Failed(PROTOCOL, f"the worker answered with a line that is not JSON ({error})", worker_broken=True) from error
    if not isinstance(answer, dict) or answer.get("id") != request_id:
        got = answer.get("id") if isinstance(answer, dict) else type(answer).__name__
        raise _Failed(PROTOCOL, f"the worker answered for id {got!r}, not {request_id}", worker_broken=True)
    if answer.get("ok") is not True:
        raise _Failed(HOOK_ERROR, str(answer.get("error") or "the tree refused the request without a reason")[:2000])
    return answer.get("output")


class PolicyHost:
    """One wake's way to the cortex. Thread safe: one ask at a time. close() in a finally, any number of times."""

    def __init__(self, live_slot: SlotSource, start_worker: StartWorker, *, seed_slot: SlotSource | None = None,
                 max_restarts: int = DEFAULT_RESTARTS) -> None:
        self._slots: list[tuple[str, SlotSource]] = [(CORTEX, live_slot), *([(SEED, seed_slot)] if seed_slot is not None else [])]
        self._start_worker = start_worker
        self._starts_allowed = 1 + max(0, max_restarts)
        self._lock = threading.Lock()
        self._ids = itertools.count(1)
        self._worker: WorkerPort | None = None
        self._stage = 0  # index into _slots of the slot in use
        self._starts = 0  # starts of that slot this wake
        self._off: _Failed | None = None  # why the host stays on safe defaults for the rest of the wake
        self._faults: list[HookFault] = []

    def call(self, hook: str, payload: dict[str, object]) -> HookResult:
        """The hook's answer for payload, from the cortex when it gave a valid one, else the safe default and why."""
        spec = hook_spec(hook)
        with self._lock:
            try:
                return self._ask(spec, payload)
            except _Failed as failed:
                return self._fallback(spec, payload, failed)

    def faults(self) -> tuple[HookFault, ...]:
        with self._lock:
            return tuple(self._faults)

    def close(self) -> None:
        """End the worker; every later call gets the safe default."""
        with self._lock:
            self._drop_worker()
            self._off = _Failed(CLOSED, "the host was closed at the end of its wake; open a new one for the next wake")

    def _ask(self, spec: HookSpec, payload: dict[str, object]) -> HookResult:
        refused = spec.accepts(payload)
        if refused:
            raise _Failed(BAD_INPUT, f"{refused}; the kernel's caller must send the input the contract names")
        request_id = next(self._ids)
        line = _request_line(request_id, spec.name, payload)
        worker, source = self._current_worker(spec.name)
        try:
            raw = worker.ask(line, spec.deadline_s)
        except CortexWorkerError as error:
            kind = TIMED_OUT if any(words in str(error) for words in _LATE) else CRASHED
            raise _Failed(kind, str(error), worker_broken=True) from error
        output, fault = spec.admit(_answer_output(raw, request_id), payload)
        if fault:
            raise _Failed(INVALID_OUTPUT, fault)
        return HookResult(output, source, "")

    def _current_worker(self, hook: str) -> tuple[WorkerPort, str]:
        """The running worker, or a new one from the first slot that still has starts left; _Failed(OFF) when none."""
        if self._worker is not None:
            return self._worker, self._slots[self._stage][0]
        if self._off is not None:
            raise _Failed(self._off.kind, str(self._off))
        last = _Failed(OFF, "every slot's worker already failed this wake")
        while self._stage < len(self._slots):
            source, slot = self._slots[self._stage]
            try:
                return self._start(source, slot), source
            except _Failed as failed:
                self._record(hook, failed, source)
                if failed.kind == NO_LIVE_SLOT or self._starts >= self._starts_allowed:
                    self._stage, self._starts = self._stage + 1, 0
                last = failed
        self._switch_off(hook, last)
        raise _Failed(last.kind, str(last))

    def _start(self, source: str, slot: SlotSource) -> WorkerPort:
        folder = _locate(slot)
        self._starts += 1
        try:
            self._worker = self._start_worker(folder, HARNESS_NAME)
        except (SeedError, OSError) as error:
            raise _Failed(START_FAILED, f"the {source} worker of {folder} did not start: {error}") from error
        return self._worker

    def _fallback(self, spec: HookSpec, payload: dict[str, object], failed: _Failed) -> HookResult:
        source = self._slots[self._stage][0] if self._stage < len(self._slots) else KERNEL
        if failed.worker_broken:
            self._drop_worker()
            if self._starts >= self._starts_allowed:
                self._stage, self._starts = self._stage + 1, 0
        if failed.kind not in (START_FAILED, NO_LIVE_SLOT):  # those were recorded when the start failed
            self._record(spec.name, failed, source)
        output = copy.deepcopy(spec.SAFE_DEFAULT) if spec.accepts(payload) else spec.fallback(payload)
        return HookResult(output, KERNEL, f"{failed.kind}: {failed}")

    def _record(self, hook: str, failed: _Failed, source: str) -> None:
        """Keep the fault for the wake; log it unless it only repeats that the host is off (logged when it went off)."""
        self._faults.append(HookFault(hook, failed.kind, str(failed), source))
        if failed.kind not in (OFF, CLOSED):
            log.warning("cortex hook %s fell back to the kernel (%s): %s", hook, failed.kind, failed)

    def _switch_off(self, hook: str, last: _Failed) -> None:
        self._off = _Failed(OFF, f"no cortex worker can answer this wake ({last.kind}: {last})")
        log.warning("cortex hook %s: %s; safe defaults until the wake ends", hook, self._off)

    def _drop_worker(self) -> None:
        worker, self._worker = self._worker, None
        if worker is not None:
            worker.close()


# ---------------------------------------------------------------- the organism's host and its fault log


def _no_worker(tree: Path, script_rel: str) -> WorkerPort:
    raise SandboxError("this organism was given no way to start a cortex worker (Organism.cortex_worker is None). "
                       "The runner must hand in Sandbox.start_cortex_worker.")


def open_policy_host(paths: Paths, start_worker: StartWorker | None) -> PolicyHost:
    """A host over the live slot named in state/selfapply/live.json, with the seed slot as its fallback. With no live
    record yet (before the first import, or one reconcile could not repair) the seed is what runs, which is no fault."""
    record, seed = LiveRecord(paths.live_record), paths.cortex_slots / SEED_SLOT

    def live_slot() -> Path:
        live = record.read()
        return seed if live is None else paths.cortex_slots / live.slot

    return PolicyHost(live_slot, start_worker or _no_worker, seed_slot=seed)


def record_faults(paths: Paths, max_bytes: int, wake: int, where: str, faults: Sequence[HookFault]) -> None:
    """One line per fault in state/selfapply/faults.jsonl (bounded like every jsonl log); where is "wake" or "driver"."""
    if not faults:
        return
    paths.selfapply.mkdir(parents=True, exist_ok=True)
    log_file = JsonlLog(paths.selfapply / FAULTS_FILE, max_bytes)
    stamp = time.strftime("%Y-%m-%d %H:%M:%S")
    for fault in faults:
        log_file.append({"time": stamp, "wake": wake, "where": where, "hook": fault.hook, "kind": fault.kind,
                         "reason": fault.reason[:FAULT_REASON_CHARS], "source": fault.source})


def close_host(host: PolicyHost, paths: Paths, max_bytes: int, place: tuple[int, str]) -> None:
    """End the host and log its faults at place (wake number, "wake" or "driver"); a log that cannot be written is
    logged, never raised: it must not cost the wake."""
    host.close()
    wake, where = place
    try:
        record_faults(paths, max_bytes, wake, where, host.faults())
    except OSError as error:
        log.error("the cortex faults of wake %d could not be written to %s: %s", wake, FAULTS_FILE, error)


# ---------------------------------------------------------------- the cortex's texts


KERNEL_LINE = "The genome's LAWS and the owner's limits outrank everything below; nothing below changes them."
TEXTS_DIR = "text"


def cortex_text(host: PolicyHost | None, paths: Paths, name: str, cap_chars: int) -> str:
    """The cortex text name (a path under text/, P-41 S10) from the live slot through host, cut to cap_chars. When the
    cortex gives none (no host open, a fault, an empty text) it is the kernel's own seed tree's copy. Raises SeedError
    when neither has it."""
    text = str(host.call("text", {"name": name, "cap_chars": cap_chars}).output["text"]) if host is not None else ""
    if text.strip():
        return text
    seed = paths.cortex_seed / TEXTS_DIR / name
    try:
        return seed.read_text(encoding="utf-8")[:cap_chars]
    except OSError as error:
        raise SeedError(f"the cortex text {name} cannot be read from the live cortex nor from {seed} ({error}). "
                        "Restore core/cortex_seed/ from git.") from error
