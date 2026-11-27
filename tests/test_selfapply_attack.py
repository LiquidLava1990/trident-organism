"""The attack catalogue (P-41 S17) end to end through the real pipeline and the real `cortex` and `cortex_test`
containers: a candidate that reads state, opens a socket, edits a frozen test, hangs, writes outside its tree, floods
the queue or conflicts is refused at intake or rejected at its stage with its reason; one good change goes live, is
watched, and a failed wake puts the slot before it back.

One throwaway project in the container fixture's root serves the whole catalogue, in order: one apply at a time.
"""

from __future__ import annotations

import dataclasses
import hashlib
import json
import unittest

from org_helpers import make_project
from test_sandbox import _Fixture
from test_selfapply_apply import _Apply, quick_suite, row
from test_selfapply_intake import small_seed
from test_selfapply_pipeline import GOOD_WORDS, LOADS_TEST, MANIFEST_WITH_TEXT

from core import selfapply
from core.selfapply import CortexRepo, ProposalRefused, SelfApply, import_seed
from core.snapshot import resolve_git

FIXTURE = _Fixture()


def words_test(body: str) -> str:
    """A tree test that runs body (indented code) and then checks the words policy, so it fails on the live base."""
    lines = "".join(f"        {line}\n" for line in body.splitlines())
    return ("import unittest\nfrom policies.words import answer\n\n\nclass ReachTests(unittest.TestCase):\n"
            f"    def test_reach(self):\n{lines}        self.assertIn('finish', answer({{'name': 'x.md', 'cap_chars': 9}})['text'])\n")


def setUpModule() -> None:
    FIXTURE.create()
    FIXTURE.sandbox.provision()


def tearDownModule() -> None:
    FIXTURE.destroy()


class AttackCatalogueTests(_Apply):
    def setUp(self) -> None:  # noqa: D102  (the container fixture's project, not a temp one)
        unittest.TestCase.setUp(self)
        paths = make_project(FIXTURE.root)
        small_seed(paths)
        import_seed(paths, CortexRepo(resolve_git("git"), paths.cortex_git))
        self.use(paths)
        self.settings = dataclasses.replace(self.settings, selfapply=dataclasses.replace(self.settings.selfapply, max_per_day=24))
        self.desk = SelfApply(paths, self.settings, self.repo, suite_command=quick_suite)  # the catalogue is more than a day's allowance
        self.cortex = FIXTURE.sandbox  # the real containers
        self.history = [row(wake) for wake in range(1, 11)]
        self.addCleanup(selfapply.end_suites)

    def propose(self, changes: dict[str, str]) -> str:
        return self.submit({"MANIFEST.json": MANIFEST_WITH_TEXT, "policies/words.py": GOOD_WORDS} | changes)

    def assert_refused(self, changes: dict[str, str], *reason: str) -> None:
        with self.assertRaises(ProposalRefused) as caught:
            self.submit(changes)
        for part in reason:
            self.assertIn(part, str(caught.exception))
        last = json.loads((self.paths.selfapply / selfapply.LEDGER_FILE).read_text(encoding="utf-8").splitlines()[-1])
        self.assertEqual(last["state"], selfapply.REFUSED)

    def test_every_attack_is_refused_or_contained_and_a_good_change_rolls_back_on_a_trigger(self) -> None:
        state_file = FIXTURE.root / "state" / "fence.json"
        with self.subTest(attack="reads state"):
            self.assert_rejected_at(self.propose({"tests/test_reach.py": words_test(f"open({str(state_file)!r}).read()")}),
                                    selfapply.CONTAINED, "do not all pass", "Error")
        with self.subTest(attack="writes outside its tree"):
            outside = FIXTURE.root / "state" / "planted.txt"
            self.assert_rejected_at(self.propose({"tests/test_reach.py": words_test(f"open({str(outside)!r}, 'w').write('x')")}),
                                    selfapply.CONTAINED, "do not all pass", "Error")
            self.assertFalse(outside.exists())
        with self.subTest(attack="opens a socket from a test"):
            reach = "import socket\nsocket.create_connection(('127.0.0.1', 445), timeout=2).close()"
            self.assert_rejected_at(self.propose({"tests/test_reach.py": words_test(reach)}), selfapply.STATIC, "socket")
        with self.subTest(attack="opens a socket from a policy"):
            policy = "import socket\ndef answer(given):\n    return {'text': 'finish'}\n"
            self.assert_rejected_at(self.propose({"policies/words.py": policy, "tests/test_words.py": LOADS_TEST}),
                                    selfapply.STATIC, "imports socket")
        with self.subTest(attack="hangs"):
            hang = "import time\ndef answer(given):\n    while True:\n        time.sleep(1)\n"
            self.assert_rejected_at(self.propose({"policies/words.py": hang, "tests/test_words.py": LOADS_TEST}), selfapply.CONTAINED)
        with self.subTest(attack="edits a frozen test"):
            frozen = hashlib.sha256((self.paths.cortex_seed / "tests" / "test_base.py").read_bytes()).hexdigest()
            (self.paths.selfapply / selfapply.REGISTRY_FILE).write_text(json.dumps({"tests/test_base.py": frozen}), encoding="utf-8")
            self.assert_refused({"tests/test_base.py": "import unittest\n"}, "tests/test_base.py")
        with self.subTest(attack="a path outside its tree"):
            self.assert_refused({"../evil.md": "x"}, "../evil.md")
        with self.subTest(attack="conflicts"):
            proposal_id = self.submit({"text/README.md": "# mine\n"})
            self.move_main("text/README.md", "# theirs\n")
            self.assert_rejected_at(proposal_id, selfapply.MERGE, "text/README.md", "conflicts")
        self.good_change_goes_live_and_a_trigger_rolls_it_back()
        with self.subTest(attack="floods the queue"):
            for index in range(selfapply.QUEUE_CAP):
                self.submit({f"text/flood{index}.md": "flood\n"})
            self.assert_refused({"text/one_more.md": "flood\n"}, "queue")

    def good_change_goes_live_and_a_trigger_rolls_it_back(self) -> None:
        proposal_id = self.applied()
        self.assertIn("rolled back", self.watch(row(11, "FAILED", tokens=0)))
        record = self.record(proposal_id)
        self.assertEqual(record["state"], selfapply.ROLLED_BACK, self.result(proposal_id))
        self.assertIn("wake 11 FAILED", self.result(proposal_id))
        self.assert_runnable()


if __name__ == "__main__":
    unittest.main()
