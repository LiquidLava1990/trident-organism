"""The cortex harness (P-41): the one script that runs INSIDE the cortex containers, copied into each tree as _harness.py.

    python _harness.py serve   one JSON line in, one JSON line out, until the input ends (also with no argument:
                               Sandbox.start_cortex_worker starts it so)
    python _harness.py tests   run the tree's own tests/ and print one JSON line with the result

serve reads lines {"id", "hook", "input"} and answers {"id", "ok": true, "output"} or {"id", "ok": false, "error"}.
The hook is found in the tree's MANIFEST.json ({"hooks": {name: {"module": "policies.x", "function": "f",
"interface": 1}}}) and called with the input. A bad line (not UTF-8, not JSON, not an object, no id, unknown hook, no
input, over MAX_LINE_BYTES) is refused with the reason and the loop goes on; a hook that raises, exits, prints or
returns something that is not JSON gives an error answer, never a crash. What a hook prints goes to stderr, so it can
never break the one-line protocol. The kernel validates and clamps every answer (core/cortex_contract.py): the
harness only carries it.

It imports only the standard library and nothing from core/: the containers cannot read core/, and the organism's
copy of it in its checkout must run the same way.
"""

from __future__ import annotations

import contextlib
import importlib
import json
import os
import sys
import traceback
import unittest
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import BinaryIO

MAX_LINE_BYTES = 256 * 1024  # core.sandbox.MAX_LINE_BYTES: one line, either way, in bytes of UTF-8
MANIFEST_FILE = "MANIFEST.json"
POLICY_PACKAGE = "policies"
TESTS_DIR = "tests"
TEXTS_DIR = "text"
TEXT_HOOK = "text"  # answered from TEXTS_DIR by the harness itself while MANIFEST.json names no policy for it
ERROR_CHARS = 2000  # the end of a hook's traceback carried in an error answer
TESTS_REPORT_CHARS = 90_000  # the tests result line stays inside what core.sandbox keeps of a run's output
REPORT_LIST_CUT = 50  # entries kept per list of an oversized tests result, which then says so in "cut_to"
DRAIN_CHUNK = 65536
USAGE = "usage: python _harness.py [serve] | tests  (serve, the default, answers JSON lines; tests runs the tree's tests/)"


class Refused(Exception):
    """A request or a manifest entry the harness will not carry; the message is the reason the answer gives."""


def _tree() -> Path:
    """The tree this copy of the harness was started in: its own folder."""
    return Path(os.path.abspath(__file__)).parent


def _importable(tree: Path) -> None:
    """The tree's modules import from the end of sys.path, after the standard library (a policy file named json.py
    never replaces json)."""
    known = {os.path.normcase(os.path.abspath(entry)) for entry in sys.path if entry}
    if os.path.normcase(str(tree)) not in known:
        sys.path.append(str(tree))


# ---------------------------------------------------------------- the policies of the tree


class Policies:
    """The hooks MANIFEST.json names, each imported on first use. A missing or broken manifest is reported in every
    answer instead of ending the loop. The text hook needs no policy: unless one is named, the texts are the tree's own
    text/ files (a policy may not open files)."""

    def __init__(self, tree: Path) -> None:
        self._tree = tree
        self._functions: dict[str, Callable[[object], object]] = {}
        self.hooks: dict[str, dict[str, object]] = {}
        self.problem = ""
        try:
            manifest = json.loads((tree / MANIFEST_FILE).read_text(encoding="utf-8"))
        except (OSError, ValueError) as error:
            self.problem = f"{MANIFEST_FILE} of the tree cannot be read ({error}); put a valid one at the tree's top"
            return
        hooks = manifest.get("hooks") if isinstance(manifest, dict) else None
        if not isinstance(hooks, dict):
            self.problem = f'{MANIFEST_FILE} must be a JSON object with a "hooks" object'
            return
        self.hooks = hooks

    def function(self, hook: str) -> Callable[[object], object]:
        if self.problem:
            raise Refused(self.problem)
        if hook == TEXT_HOOK and hook not in self.hooks:
            return self._text
        if hook not in self.hooks:
            raise Refused(f"{hook!r} is not a hook of this tree; its {MANIFEST_FILE} names: {', '.join(sorted(self.hooks)) or 'none'}")
        if hook not in self._functions:
            self._functions[hook] = _load(hook, self.hooks[hook])
        return self._functions[hook]


    def _text(self, payload: object) -> dict[str, object]:
        """{"text": text/<name> of the tree cut to cap_chars}; "" for a name that is no .md file inside text/."""
        if not isinstance(payload, dict) or not isinstance(payload.get("name"), str) or not isinstance(payload.get("cap_chars"), int):
            raise Refused('the text hook needs {"name": "<path under text/>.md", "cap_chars": <whole number>}')
        name, folder = payload["name"], (self._tree / TEXTS_DIR).resolve()
        path = (folder / name).resolve()
        if not name.endswith(".md") or folder not in path.parents or not path.is_file():
            return {"text": ""}
        return {"text": path.read_text(encoding="utf-8", errors="replace")[:max(0, payload["cap_chars"])]}


def _load(hook: str, entry: object) -> Callable[[object], object]:
    """The function a manifest entry names, from a module under policies/."""
    if not isinstance(entry, dict) or not all(isinstance(entry.get(key), str) for key in ("module", "function")):
        raise Refused(f'the {MANIFEST_FILE} entry of {hook} must be an object with text "module" and "function"')
    module_name, function_name = str(entry["module"]), str(entry["function"])
    if not module_name.startswith(POLICY_PACKAGE + ".") or not all(part.isidentifier() for part in module_name.split(".")):
        raise Refused(f"the module of {hook} must be a module under {POLICY_PACKAGE}/ (like {POLICY_PACKAGE}.{hook}), got {module_name!r}")
    with contextlib.redirect_stdout(sys.stderr):
        module = importlib.import_module(module_name)
    function = getattr(module, function_name, None)
    if not callable(function):
        raise Refused(f"{module_name} has no function {function_name!r}; name the function that answers {hook}")
    return function


# ---------------------------------------------------------------- serve


def _lines(stream: BinaryIO) -> Iterator[bytes | None]:
    """Each line of stream without its line break; None for a line over MAX_LINE_BYTES (read past, never kept)."""
    while line := stream.readline(MAX_LINE_BYTES + 2):
        ended = line.endswith(b"\n")
        body = line[:-1] if ended else line
        body = body[:-1] if body.endswith(b"\r") else body
        if len(body) <= MAX_LINE_BYTES:
            yield body
            continue
        while not ended and (rest := stream.readline(DRAIN_CHUNK)):
            ended = rest.endswith(b"\n")
        yield None


def _request(raw: bytes | None) -> tuple[object, str, object]:
    """(id, hook, input) of one line; Refused with the reason (and the id once it is known) otherwise."""
    if raw is None:
        raise Refused(f"the line is over {MAX_LINE_BYTES} bytes; send one line of at most {MAX_LINE_BYTES} bytes")
    try:
        data = json.loads(raw.decode("utf-8"), parse_constant=_no_constant)
    except (UnicodeDecodeError, ValueError) as error:
        raise Refused(f"the line is not one JSON object in UTF-8 ({error}); send {{\"id\", \"hook\", \"input\"}}") from error
    if not isinstance(data, dict):
        raise Refused(f"the line must be a JSON object {{\"id\", \"hook\", \"input\"}}, got a JSON {type(data).__name__}")
    request_id = data.get("id")
    if isinstance(request_id, bool) or not isinstance(request_id, (str, int)):
        raise Refused('the line has no "id" (text or a whole number); every request needs one')
    if not isinstance(data.get("hook"), str) or "input" not in data:
        raise _Identified(request_id, 'the line needs a text "hook" and an "input"')
    return request_id, data["hook"], data["input"]


def _no_constant(name: str) -> object:
    raise ValueError(f"{name} is not JSON")


class _Identified(Refused):
    """A refusal of a request whose id is known, so the answer can carry it."""

    def __init__(self, request_id: object, reason: str) -> None:
        super().__init__(reason)
        self.request_id = request_id


def _call(policies: Policies, hook: str, payload: object) -> object:
    """The hook's output, as JSON text; an exception, an exit or an output that is not JSON becomes Refused."""
    try:
        function = policies.function(hook)
        with contextlib.redirect_stdout(sys.stderr):
            output = function(payload)
        return json.loads(json.dumps(output, allow_nan=False))
    except Refused:
        raise
    except (Exception, SystemExit) as error:
        tail = "".join(traceback.format_exception(error))[-ERROR_CHARS:]
        raise Refused(f"the hook {hook} failed: {type(error).__name__}: {error}\n{tail}") from error


def answer_line(policies: Policies, raw: bytes | None) -> bytes:
    """The one answer line (without its break) for one request line."""
    request_id: object = None
    try:
        request_id, hook, payload = _request(raw)
        answer: dict[str, object] = {"id": request_id, "ok": True, "output": _call(policies, hook, payload)}
    except _Identified as refused:
        answer = {"id": refused.request_id, "ok": False, "error": str(refused)}
    except Refused as refused:
        answer = {"id": request_id, "ok": False, "error": str(refused)}
    line = json.dumps(answer, ensure_ascii=True).encode("ascii")
    if len(line) <= MAX_LINE_BYTES:
        return line
    reason = f"the answer is {len(line)} bytes, over the {MAX_LINE_BYTES} byte line limit; the hook must answer shorter"
    return json.dumps({"id": request_id, "ok": False, "error": reason}).encode("ascii")


def serve(tree: Path, stdin: BinaryIO, stdout: BinaryIO) -> int:
    """Answer every line of stdin until it ends."""
    policies = Policies(tree)
    for raw in _lines(stdin):
        stdout.write(answer_line(policies, raw) + b"\n")
        stdout.flush()
    return 0


# ---------------------------------------------------------------- tests


def _test_ids(suite: unittest.TestSuite) -> list[str]:
    ids: list[str] = []
    for item in suite:
        ids.extend(_test_ids(item) if isinstance(item, unittest.TestSuite) else [item.id()])
    return ids


def _outcomes(result: unittest.TestResult, tail: int) -> dict[str, object]:
    failed = [{"id": test.id(), "output": text[-tail:]} for test, text in result.failures]
    failed += [{"id": test.id(), "output": "unexpected success: the test is marked to fail"} for test in result.unexpectedSuccesses]
    return {"failed": failed, "errors": [{"id": test.id(), "output": text[-tail:]} for test, text in result.errors],
            "skipped": [test.id() for test, _ in result.skipped]}


def _report(ids: list[str], result: unittest.TestResult) -> str:
    """The result as one JSON line inside TESTS_REPORT_CHARS: tracebacks are shortened first, then the passed ids."""
    tail, report = ERROR_CHARS, {}
    while True:
        outcomes = _outcomes(result, tail)
        not_passed = {entry["id"] for key in ("failed", "errors") for entry in outcomes[key]} | set(outcomes["skipped"])
        passed = [test_id for test_id in ids if test_id not in not_passed]
        report = {"mode": "tests", "ok": result.testsRun > 0 and not outcomes["failed"] and not outcomes["errors"],
                  "ran": result.testsRun, "passed": passed, **outcomes}
        line = json.dumps(report, ensure_ascii=True)
        if len(line) <= TESTS_REPORT_CHARS:
            return line
        if tail <= REPORT_LIST_CUT:
            cut = {key: report[key][:REPORT_LIST_CUT] for key in ("passed", "failed", "errors", "skipped")}
            return json.dumps(report | cut | {"cut_to": REPORT_LIST_CUT}, ensure_ascii=True)
        tail //= 4


def run_tests(tree: Path, stdout: BinaryIO) -> int:
    """Run tests/test_*.py of the tree (tests/ is their top level, the tree's modules import as for serve) and print
    the result line last. 0 when at least one test ran and none failed."""
    folder = tree / TESTS_DIR
    with contextlib.redirect_stdout(sys.stderr):
        suite = unittest.TestLoader().discover(str(folder), top_level_dir=str(folder)) if folder.is_dir() else unittest.TestSuite()
        ids = _test_ids(suite)  # before the run: a suite lets go of each test once it ran
        result = unittest.TextTestRunner(stream=sys.stderr, verbosity=1).run(suite)
    report = _report(ids, result)
    stdout.write(report.encode("ascii") + b"\n")
    stdout.flush()
    return 0 if json.loads(report)["ok"] else 1


def main(argv: list[str]) -> int:
    mode = argv[1] if len(argv) == 2 else "serve" if len(argv) == 1 else ""
    tree = _tree()
    _importable(tree)
    if mode == "serve":
        return serve(tree, sys.stdin.buffer, sys.stdout.buffer)
    if mode == "tests":
        return run_tests(tree, sys.stdout.buffer)
    sys.stderr.write(f"{USAGE}; got {argv[1:]}\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv))
