"""P1 to P3 of a core change proposal (P-41 S13), run between wakes.

P1 merges the proposal onto the live history (a conflict names the files), P2 checks it without running it, P3 runs it
as the cortex_test container: its tests must fail on the live cortex and pass on the candidate, and every hook must
answer every kernel fixture validly, in time and (when deterministic) the same way twice. Every stage leaves RESULT.md
with its output and a ledger line. Here the container is stood in for by the host Python running the real harness in
cortex/candidate/; test_sandbox_cortex proves the container itself.
"""

from __future__ import annotations

import json
import queue
import shutil
import subprocess
import sys
import threading
import unittest
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

from org_cortex_helpers import refuse_on_host
from org_helpers import FakeFence, FakeSandbox, ScriptedClient, fast_settings, make_project, temp_dir
from test_selfapply_intake import small_seed

from core import selfapply, winproc
from core.errors import SandboxError
from core.install import birth
from core.runner import Runner
from core.selfapply import CortexRepo, ProposalRequest, SelfApply, import_seed
from core.snapshot import resolve_git

MANIFEST_WITH_TEXT = json.dumps({"hooks": {"text": {"module": "policies.words", "function": "answer", "interface": 1}}})
GOOD_WORDS = "def answer(given):\n    return {'text': 'finish the wake and grow \"direction\": {\"text\": \"...\", \"expires_after_wakes\": 5}'}\n"
WORDS_TEST = ("import unittest\nfrom policies.words import answer\n\n\nclass WordsTests(unittest.TestCase):\n"
              "    def test_names_finish(self):\n        self.assertIn('finish', answer({'name': 'tools/finish.md', 'cap_chars': 100})['text'])\n")
LOADS_TEST = ("import unittest\nfrom policies.words import answer\n\n\nclass WordsTests(unittest.TestCase):\n"
              "    def test_loads(self):\n        self.assertTrue(callable(answer))\n")
PLAIN_TEST = "import unittest\n\n\nclass PlainTests(unittest.TestCase):\n    def test_plain(self):\n        self.assertTrue(True)\n"
SLEEPING_SUITE = [sys.executable, "-I", "-c", "import time; time.sleep(120)"]  # stands in for the kernel suite: never the real one here


def sleeping_suite(proposal_id: str) -> list[str]:
    return list(SLEEPING_SUITE)


@dataclass
class _Run:
    exit_code: int
    stdout: str
    stderr: str
    timed_out: bool


class _LocalWorker:
    """The host Python serving the harness, one line in and one out, like core.sandbox.CortexWorker. The trees are the
    tests' own (small_seed), never the candidate of a suite copy (refuse_on_host)."""

    def __init__(self, tree: Path, script: str) -> None:
        refuse_on_host(tree)
        self._process = subprocess.Popen([sys.executable, "-I", "-B", str(tree / script), "serve"], cwd=tree, stdin=subprocess.PIPE,
                                         stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True, encoding="utf-8")
        self._lines: queue.Queue[str] = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self._process.stdout is not None
        for line in self._process.stdout:
            self._lines.put(line.rstrip("\n"))

    def ask(self, line: str, timeout_s: float) -> str:
        assert self._process.stdin is not None
        self._process.stdin.write(line + "\n")
        self._process.stdin.flush()
        try:
            return self._lines.get(timeout=timeout_s)
        except queue.Empty:
            self.close()
            raise SandboxError(f"no answer within {timeout_s} s; the worker was ended") from None

    def close(self) -> None:
        if self._process.poll() is None:
            self._process.kill()
        self._process.wait(10)
        for stream in (self._process.stdin, self._process.stdout):
            if stream is not None:
                stream.close()


class LocalCortex:
    """Stands in for Sandbox.run_cortex and start_cortex_worker (-B: like the containers, which cannot write a slot, it
    leaves no __pycache__ behind); records every tree it was asked to run (relative to
    root: cortex/candidate/ for the test container, cortex/ to reach the live slots too) and how."""

    def __init__(self, root: Path) -> None:
        self._root = root
        self.calls: list[tuple[str, bool]] = []

    def _check(self, tree: Path, test: bool) -> None:
        self.calls.append((Path(tree).resolve().relative_to(self._root.resolve()).as_posix(), test))  # raises outside candidate/

    def run_cortex(self, tree: Path, script_rel: str, args: list[str], timeout_s: float, stdin_text: str = "", *, test: bool) -> _Run:
        self._check(tree, test)
        refuse_on_host(Path(tree))
        try:
            done = subprocess.run([sys.executable, "-I", "-B", str(Path(tree) / script_rel), *args], cwd=tree, input=stdin_text,
                                  capture_output=True, text=True, encoding="utf-8", timeout=timeout_s)
        except subprocess.TimeoutExpired as expired:
            return _Run(-1, str(expired.stdout or ""), str(expired.stderr or ""), True)
        return _Run(done.returncode, done.stdout, done.stderr, False)

    def start_cortex_worker(self, tree: Path, script_rel: str, *, test: bool = False) -> _LocalWorker:
        self._check(tree, test)
        return _LocalWorker(Path(tree), script_rel)


class _Pipeline(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_project(temp_dir(self) / "proj")
        self.paths.state.mkdir(exist_ok=True)
        self.paths.body.mkdir(exist_ok=True)
        small_seed(self.paths)
        self.settings = fast_settings(self.paths)
        self.repo = CortexRepo(resolve_git("git"), self.paths.cortex_git)
        import_seed(self.paths, self.repo)
        self.desk = SelfApply(self.paths, self.settings, self.repo, suite_command=sleeping_suite)
        self.cortex = LocalCortex(self.paths.cortex_candidate)
        self.addCleanup(selfapply.end_suites)

    def submit(self, changes: dict[str, str]) -> str:
        files = dict(self.desk.checkout(wake=1).files)
        files.update({path: text.encode("utf-8") for path, text in changes.items()})
        return self.desk.propose(files, [], ProposalRequest("a change", "it was wrong", "it is right"), wake=1)

    def advance(self, **options: object) -> list[str]:
        return self.desk.advance(self.cortex, beat=lambda: None, stop=lambda: False, **options)  # type: ignore[arg-type]

    def record(self, proposal_id: str) -> dict[str, object]:
        return json.loads((self.paths.selfapply / "proposals" / proposal_id / selfapply.PROPOSAL_FILE).read_text(encoding="utf-8"))

    def result(self, proposal_id: str) -> str:
        return (self.paths.selfapply / "proposals" / proposal_id / selfapply.RESULT_FILE).read_text(encoding="utf-8")

    def assert_rejected_at(self, proposal_id: str, stage: str, *shown: str) -> str:
        self.advance()
        record, text = self.record(proposal_id), self.result(proposal_id)
        self.assertEqual((record["state"], record["verdict"]), (selfapply.REJECTED, "REJECTED"), text)
        self.assertEqual(record["history"][-1]["stage"], stage, text)
        for part in shown:
            self.assertIn(part, text)
        outbox = self.paths.body / "outbox" / "core_proposals" / proposal_id / selfapply.RESULT_FILE
        self.assertEqual(outbox.read_text(encoding="utf-8"), text)
        ledger = [json.loads(line) for line in (self.paths.selfapply / selfapply.LEDGER_FILE).read_text(encoding="utf-8").splitlines()]
        self.assertEqual([(row["id"], row["stage"], row["verdict"]) for row in ledger][-1], (proposal_id, stage, "REJECTED"))
        self.assertIsNone(json.loads((self.paths.selfapply / selfapply.PIPELINE_FILE).read_text(encoding="utf-8"))["active"])
        return text

    def move_main(self, relative: str, text: str) -> None:
        """An applied change on main since the checkout: the seed with one file changed."""
        folder = temp_dir(self) / "applied"
        shutil.copytree(self.paths.cortex_seed, folder)
        (folder / relative).write_text(text, encoding="utf-8")
        self.repo.commit_tree(folder, selfapply.MAIN, "an applied change")


class GoodProposalTests(_Pipeline):
    def test_a_good_change_reaches_the_suite_through_every_stage(self) -> None:
        proposal_id = self.submit({"policies/words.py": GOOD_WORDS, "tests/test_words.py": WORDS_TEST, "MANIFEST.json": MANIFEST_WITH_TEXT})
        lines = self.advance()
        record = self.record(proposal_id)
        self.assertEqual((record["state"], record["verdict"]), (selfapply.SUITE, "PASSED"), self.result(proposal_id))
        self.assertIn(f"{proposal_id} suite: waiting (the kernel suite started", lines[-1])
        self.assertEqual([row["stage"] for row in record["history"]], ["intake", "merge", "static", "contained"])
        self.assertIn("red on base", record["reason"])
        self.assertIn("text answer every fixture", record["reason"])
        self.assertEqual(set(self.cortex.calls), {("base", True), ("tree", True)})
        self.assertFalse((self.paths.cortex_candidate / "base").exists(), "the red-on-base tree was left behind")
        self.assertTrue((self.paths.selfapply / "proposals" / proposal_id / selfapply.CONTAINED_LOG).is_file())
        self.assertTrue(json.loads((self.paths.selfapply / "proposals" / proposal_id / selfapply.STATIC_FILE).read_text(encoding="utf-8"))["ok"])
        self.assertEqual(self.repo.head(f"candidate/{proposal_id}"), record["candidate"])
        ledger = (self.paths.selfapply / selfapply.LEDGER_FILE).read_text(encoding="utf-8")
        self.assertEqual(ledger.count(proposal_id), 4)
        last = json.loads(ledger.splitlines()[-1])
        self.assertEqual((last["state"], last["title"], last["stage"]), (selfapply.SUITE, "a change", selfapply.CONTAINED))
        pipeline = json.loads((self.paths.selfapply / selfapply.PIPELINE_FILE).read_text(encoding="utf-8"))
        self.assertEqual(pipeline["active"], {"id": proposal_id, "stage": selfapply.SUITE})
        [waiting] = self.advance()
        self.assertIn("suite: waiting (the kernel suite runs", waiting, "the proposal in flight waits for its suite; nothing else runs")

    def test_a_change_merges_cleanly_onto_a_main_that_moved_elsewhere(self) -> None:
        proposal_id = self.submit({"text/other.md": "# other\n"})
        self.move_main("text/README.md", "# applied meanwhile\n")
        self.advance()
        record = self.record(proposal_id)
        self.assertEqual(record["state"], selfapply.SUITE, self.result(proposal_id))
        self.assertIn("merges cleanly", record["history"][1]["reason"])
        self.assertIn("waived", record["reason"])
        self.assertEqual((self.paths.cortex_candidate / "tree" / "text" / "README.md").read_text(encoding="utf-8"), "# applied meanwhile\n")

    def test_the_queue_is_taken_one_at_a_time(self) -> None:
        first = self.submit({"text/a.md": "a\n"})
        second = self.submit({"policies/words.py": "def answer(given):\n    return {'text': 5}\n", "tests/test_words.py": LOADS_TEST,
                              "MANIFEST.json": MANIFEST_WITH_TEXT})
        self.advance()
        self.assertEqual(self.record(first)["state"], selfapply.SUITE)
        self.assertEqual(self.record(second)["state"], selfapply.MERGE)


class RejectionTests(_Pipeline):
    def test_a_conflict_is_rejected_naming_the_files(self) -> None:
        proposal_id = self.submit({"text/README.md": "# mine\n"})
        self.move_main("text/README.md", "# theirs\n")
        text = self.assert_rejected_at(proposal_id, selfapply.MERGE, "text/README.md", "conflicts", "CONFLICT")
        self.assertIn("cortex_checkout(replace=true)", text)

    def test_static_problems_are_rejected_with_each_one(self) -> None:
        proposal_id = self.submit({"policies/words.py": "import socket\ndef answer(given):\n    return {'text': 'x'}\n",
                                   "policies/broken.py": "def broken(:\n", "tests/test_words.py": LOADS_TEST})
        self.assert_rejected_at(proposal_id, selfapply.STATIC, "policies/words.py imports socket", "policies/broken.py does not compile")

    def test_tests_that_pass_on_the_live_cortex_fail_red_on_base(self) -> None:
        proposal_id = self.submit({"policies/words.py": GOOD_WORDS, "tests/test_plain.py": PLAIN_TEST})
        self.assert_rejected_at(proposal_id, selfapply.CONTAINED, "red on base failed", "test_plain.PlainTests.test_plain", "Output")

    def test_a_failing_candidate_test_is_rejected_with_its_output(self) -> None:
        proposal_id = self.submit({"policies/words.py": "def answer(given):\n    return {'text': 'nothing'}\n", "tests/test_words.py": WORDS_TEST})
        self.assert_rejected_at(proposal_id, selfapply.CONTAINED, "do not all pass", "AssertionError", "'finish' not found")


SEED = Path(__file__).resolve().parent.parent / "core" / "cortex_seed"
# Each way a policy could reach past its JSON input without an import statement, and what P2 names it by.
POLICY_REACHES = {
    "open": ("LIVE = open('state/selfapply/live.json').read()\n", "open"),
    "exec": ("exec('x = 1')\n", "exec"),
    "eval": ("X = eval('1')\n", "eval"),
    "compile": ("C = compile('1', 'x', 'eval')\n", "compile"),
    "__import__ held": ("loader = __import__\n", "__import__"),
    "globals": ("G = globals()\n", "globals"),
    "vars": ("V = vars()\n", "vars"),
    "getattr on the builtins": ("loader = getattr(__builtins__, '__imp' + 'ort__')\n", "__builtins__"),
    "getattr by a computed name": ("join = getattr(str, 'jo' + 'in')\n", "getattr"),
    "getattr of a dunder": ("kind = getattr((), '__class__')\n", "__class__"),
    "setattr": ("setattr(str, 'x', 1)\n", "setattr"),
    "a dunder attribute": ("base = ().__class__.__base__\n", "__class__"),
    "a dunder name": ("where = __file__\n", "__file__"),
    "a module outside the allowlist": ("import operator\nGET = operator.attrgetter('x')\n", "operator"),
    "string formatting reach": ("import string\nF = string.Formatter()\n", "string"),
    "a match class reaching a dunder": ("match 1:\n    case int(__class__=kind):\n        pass\n", "__class__"),
    "a dunder in a string": ("TEXT = '{0.__class__}'.format(1)\n", "__class__"),
    "format with a built dunder": ("TEXT = ('{0._' + '_class__}').format(1)\n", "format"),
    "format_map": ("TEXT = '{x}'.format_map({'x': 1})\n", "format_map"),
    "getattr for format": ("F = getattr('{0}', 'format')\n", "getattr"),
    "getattr held under another name": ("reach = getattr\nF = reach('{0}', 'for' + 'mat')\n", "getattr"),
    "getattr with a plain name": ("J = getattr(str, 'join')\n", "getattr"),
    "typing, which evaluates strings": ("import typing\nH = typing.get_type_hints\n", "typing"),
    "dataclasses, which builds code with exec": ("import dataclasses\n", "dataclasses"),
}


class PolicyReachTests(unittest.TestCase):
    """P2's defence in depth: a policy is a pure function of its JSON input, so it may not name the builtins that reach
    files, code or namespaces, get or set an attribute by a computed name, or reach a dunder (but __name__)."""

    def problems_of(self, relative: str, source: str) -> list[str]:
        folder = temp_dir(self) / "tree"
        (folder / relative).parent.mkdir(parents=True)
        (folder / relative).write_text(source, encoding="utf-8")
        return [problem for problem in selfapply.static_problems(folder, [], {}, []) if problem.startswith(relative)]

    def test_each_way_past_the_input_is_refused_in_a_policy(self) -> None:
        for case, (source, named) in POLICY_REACHES.items():
            with self.subTest(case=case):
                problems = self.problems_of("policies/reach.py", source)
                self.assertTrue(problems, "P2 let it through")
                self.assertTrue(any(named in problem for problem in problems), problems)

    def test_a_cortex_test_may_open_files_and_the_seed_passes(self) -> None:
        self.assertEqual(self.problems_of("tests/test_reach.py", POLICY_REACHES["open"][0]), [])
        self.assertEqual(self.problems_of("policies/fine.py", "import re\nP = re.compile('x')\nN = type(1).__name__\n"), [])
        allowed = "".join(f"import {name}\n" for name in sorted(selfapply.POLICY_MODULES_ALLOWED))
        self.assertEqual(self.problems_of("policies/plain.py", allowed + "T = 'a__b and _x_'\n"), [])
        seed = [problem for problem in selfapply.static_problems(SEED, [], {}, []) if problem.startswith("policies/")]
        self.assertEqual(seed, [], "the seed's own policies must pass P2")


class ContractRejectionTests(_Pipeline):
    def propose_words(self, body: str) -> str:
        return self.submit({"policies/words.py": body, "tests/test_words.py": LOADS_TEST, "MANIFEST.json": MANIFEST_WITH_TEXT})

    def test_an_invalid_answer_is_rejected(self) -> None:
        proposal_id = self.propose_words("def answer(given):\n    return {'text': 5}\n")
        self.assert_rejected_at(proposal_id, selfapply.CONTAINED, "text on the fixture", "answer was refused", "core/cortex_fixtures")

    def test_an_answer_missing_the_fixture_expectation_is_rejected(self) -> None:
        proposal_id = self.propose_words("def answer(given):\n    return {'text': 'something else'}\n")
        self.assert_rejected_at(proposal_id, selfapply.CONTAINED, "misses what the fixture expects", "expected, found")

    def test_an_answer_past_the_deadline_is_rejected(self) -> None:
        proposal_id = self.propose_words("import time\n" + GOOD_WORDS.replace("    return", "    time.sleep(2.6)\n    return"))
        self.assert_rejected_at(proposal_id, selfapply.CONTAINED, "within 2 s, its deadline")

    def test_a_non_deterministic_answer_is_rejected(self) -> None:
        proposal_id = self.propose_words("import random\n" + GOOD_WORDS.replace("'}\n", "' + str(random.random())}\n"))
        self.assert_rejected_at(proposal_id, selfapply.CONTAINED, "differently twice", "must be deterministic")


class TimeAndShutdownTests(_Pipeline):
    def test_a_stopping_runner_runs_no_stage(self) -> None:
        proposal_id = self.submit({"text/a.md": "a\n"})
        self.assertEqual(self.desk.advance(self.cortex, beat=lambda: None, stop=lambda: True), [])
        self.assertEqual(self.record(proposal_id)["state"], selfapply.MERGE)

    def test_a_stage_that_does_not_fit_the_time_left_waits_for_the_next_gap(self) -> None:
        proposal_id = self.submit({"text/a.md": "a\n"})
        beats: list[int] = []
        self.desk.advance(self.cortex, beat=lambda: beats.append(1), stop=lambda: False, budget_s=selfapply.DEFAULT_STAGE_S[selfapply.MERGE] * 2.5)
        self.assertEqual(self.record(proposal_id)["state"], selfapply.CONTAINED)
        self.assertGreaterEqual(len(beats), 4, "the heartbeat is touched around every stage")
        timings = json.loads((self.paths.selfapply / selfapply.PIPELINE_FILE).read_text(encoding="utf-8"))["seconds"]
        self.assertEqual(set(timings), {selfapply.MERGE, selfapply.STATIC})
        self.advance()
        self.assertEqual(self.record(proposal_id)["state"], selfapply.SUITE)

    def test_a_stage_that_cannot_run_is_tried_again_then_rejected(self) -> None:
        proposal_id = self.submit({"policies/words.py": GOOD_WORDS, "tests/test_words.py": WORDS_TEST})
        self.advance(budget_s=25.0)
        with mock.patch.object(self.cortex, "run_cortex", side_effect=SandboxError("the membrane is not ready")):
            self.assertIn("cut short", self.advance()[0])
            self.assertEqual(self.record(proposal_id)["state"], selfapply.CONTAINED)
            self.advance()
        record = self.record(proposal_id)
        self.assertEqual(record["state"], selfapply.REJECTED)
        self.assertIn("not your change's", record["reason"])


class SuiteEndTests(unittest.TestCase):
    ENDINGS = 5  # Windows ends a job's processes asynchronously, so a close that does not wait loses this race now and then

    def test_an_ended_suite_child_is_gone_and_holds_no_file(self) -> None:
        folder = temp_dir(self)
        for attempt in range(self.ENDINGS):
            log_path = folder / f"suite_{attempt}.log"
            run = selfapply.start_suite(list(SLEEPING_SUITE), folder, log_path, ram_mb=256, timeout_s=60.0)
            pid = run.pid
            run.end()
            self.assertIsNone(winproc.process_creation_time(pid), f"ending {attempt + 1}: the child still runs after end()")
            log_path.unlink()  # raises PermissionError while any process of the tree still holds the log


class _CortexSandbox(FakeSandbox):
    """The fake membrane plus the cortex runs of LocalCortex."""

    def __init__(self, root: Path, body: Path, cortex: LocalCortex) -> None:
        super().__init__(root, body)
        self.run_cortex = cortex.run_cortex
        self.start_cortex_worker = cortex.start_cortex_worker


class RunnerTests(unittest.TestCase):
    def build(self, cortex_sandbox: bool) -> Runner:
        paths = make_project(temp_dir(self) / "proj")
        paths.state.mkdir(parents=True, exist_ok=True)
        small_seed(paths)
        sandbox = _CortexSandbox(paths.root, paths.body, LocalCortex(paths.cortex_candidate)) if cortex_sandbox else FakeSandbox(paths.root, paths.body)
        runner = Runner(paths, fast_settings(paths), sandbox, FakeFence(), client_factory=lambda model, stop: ScriptedClient())  # type: ignore[arg-type]
        birth(paths, runner.org.repo)
        runner.org.sandbox_ok = True
        return runner

    def test_proposals_advance_after_a_wake_never_during_one(self) -> None:
        runner = self.build(cortex_sandbox=True)
        seen: list[int] = []

        def advance(desk: SelfApply, cortex: object, *, beat: object, stop: object, budget_s: float = 0.0) -> list[str]:
            seen.append(len(runner.org.journal.history.tail(5)))
            self.assertFalse(stop())  # type: ignore[operator]
            runner.paths.shutdown_flag.write_text("stop", encoding="utf-8")
            self.assertTrue(stop())  # type: ignore[operator]
            return []

        with mock.patch.object(SelfApply, "has_work", return_value=True), mock.patch.object(SelfApply, "advance", advance):
            runner.loop(max_wakes=2)
        self.assertEqual(seen, [1], "advance ran once, after the first wake; the shutdown it saw ended the loop")

    def test_a_membrane_that_cannot_run_cortex_code_leaves_proposals_waiting(self) -> None:
        runner = self.build(cortex_sandbox=False)
        with mock.patch.object(SelfApply, "has_work", return_value=True), mock.patch.object(SelfApply, "advance") as advance:
            self.assertEqual(runner.loop(max_wakes=1), 0)
        advance.assert_not_called()

    def test_a_real_proposal_reaches_the_suite_between_wakes_and_the_stopping_runner_ends_it(self) -> None:
        runner = self.build(cortex_sandbox=True)
        desk = SelfApply(runner.paths, runner.org.settings, CortexRepo(resolve_git("git"), runner.paths.cortex_git))
        import_seed(runner.paths, desk.repo)
        files = dict(desk.checkout(wake=1).files) | {"text/a.md": b"a\n"}
        proposal_id = desk.propose(files, [], ProposalRequest("t", "w", "e"), wake=1)
        with mock.patch.object(SelfApply, "_runner_suite_command", lambda desk, proposal: sleeping_suite(proposal)):
            runner.loop(max_wakes=1)
        record = json.loads((runner.paths.selfapply / "proposals" / proposal_id / selfapply.PROPOSAL_FILE).read_text(encoding="utf-8"))
        self.assertEqual(record["state"], selfapply.SUITE)
        self.assertIn("suite_started", record)
        self.assertEqual(selfapply.end_suites(), 0, "the runner ended its suite child when its loop ended")


if __name__ == "__main__":
    unittest.main()
