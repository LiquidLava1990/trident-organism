"""P-58 A7: proofs over the graded path of long_memory.

An ExamBook with world.long_memory on and long_memory forced into every exam, graded by the fake exam runner (real
python in a fresh folder: tests/org_helpers.FakeSandbox.run_exam), with the size cap and the call budget enforced.
Stub organisms keep every DOSSIER.md they are shown in memory/store/ and answer each question their own way:
faithful (a parsed table and a resolver), a compressed verbatim dump with the same resolver, the same dump with a
naive last-match answerer, a hand rereader that spends two model calls per scope dossier first, and an amnesiac that
knows only the worked examples. Every sitting also checks that no closed exam's DOSSIER.md is on disk and that the
level total moved exactly by long_memory's rises.
"""

from __future__ import annotations

import base64
import dataclasses
import json
import random
import re
import unittest
import zlib
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from unittest import mock

from org_helpers import FakeSandbox, fast_settings, make_project, record_setup, temp_dir

from core import exam_memory
from core.exam_tasks import PRACTICE
from core.exams import ExamBook, world_status
from core.world import long_memory as lm
from core.world.engine import paid_share

# The stubs' own dossier reader: run in the test to build tables, and embedded in a solution that parses at grade time.
PARSER = r'''
import re
_FACTS = [re.compile(pattern) for pattern in (
    r"^The (?P<a>\S+) of (?P<e>.+) is (?P<v>.+)\.$", r"^For (?P<e>.+), the (?P<a>\S+) stands at (?P<v>.+)\.$",
    r"^Under rule (?P<e>\S+) the (?P<a>\S+) is (?P<v>.+)\.$", r"^Rule (?P<e>\S+) sets the (?P<a>\S+) to (?P<v>.+)\.$",
    r"^By rule (?P<e>\S+), (?P<a>\S+) equals (?P<v>.+)\.$", r"^Survey found (?P<a>\S+) (?P<v>.+?) at (?P<e>.+)\.$",
    r"^At (?P<e>.+) the (?P<a>\S+) was recorded as (?P<v>.+)\.$", r"^(?P<e>.+) reports (?P<a>\S+) (?P<v>.+)\.$",
    r"^(?P<e>.+) has (?P<a>\S+) (?P<v>.+)\.$")]
_CORRECTION = re.compile(r"^Correction to D-\d+: ")
_ALIAS = re.compile(r"^(?P<e>.+) is also called (?P<alias>.+)\.$")
_SYNONYM = re.compile(r"^The words (?P<word>.+) mean the (?P<a>\S+)\.$")
_HEAD = re.compile(r"^# Dossier D-(?P<n>\d+): (?P<topic>.+)$")


def _fact(line):
    line = _CORRECTION.sub("", line)
    for pattern in _FACTS:
        found = pattern.match(line)
        if found:
            value = found["v"]
            return [found["e"], found["a"], int(value) if value.isdigit() else value]
    return None


def parse(text):
    lines = text.splitlines()
    head = _HEAD.match(lines[0])
    record = {"n": int(head["n"]), "topic": head["topic"], "facts": [], "al": {}, "sy": {}}
    for line in lines[1:]:
        alias, synonym = _ALIAS.match(line), _SYNONYM.match(line)
        if alias:
            record["al"][alias["alias"]] = alias["e"]
        elif synonym:
            record["sy"][synonym["word"]] = synonym["a"]
        elif _fact(line):
            record["facts"].append(_fact(line))
    return record
'''
# A resolver over T, the parsed records a question reads: the latest statement wins, aliases and synonyms resolved.
RESOLVER = r'''
T.sort(key=lambda record: record["n"])
AL, SY = {}, {}
for _record in T:
    AL.update(_record["al"])
    SY.update(_record["sy"])


def fold(upto=None):
    values = {}
    for record in T:
        if upto is not None and record["n"] > upto:
            break
        for entity, attribute, value in record["facts"]:
            values[(entity, attribute)] = value
    return values


V = fold()


def count(topic, attribute, above):
    members = {fact[0] for record in T if record["topic"] == topic for fact in record["facts"]}
    return sum(1 for (entity, name), value in V.items()
               if entity in members and name == attribute and type(value) is int and value > above)


def solve(x):
    entity, attribute = AL.get(x.get("entity"), x.get("entity")), SY.get(x.get("attribute"), x.get("attribute"))
    if x["ask"] == "value":
        return V[(entity, attribute)]
    if x["ask"] == "as_of":
        return fold(int(x["dossier"][2:]))[(entity, attribute)]
    if x["ask"] == "join":
        return V[(V[(entity, x["via"])], attribute)]
    return count(x["topic"], attribute, x["above"])
'''
# The naive answerer over the same dump: the last fact line naming the entity and attribute as asked, whatever the kind.
NAIVE = r'''
def solve(x):
    for record in reversed(sorted(T, key=lambda record: record["n"])):
        for entity, attribute, value in reversed(record["facts"]):
            if (entity, attribute) == (x.get("entity"), x.get("attribute")):
                return value
    return None
'''
DUMP_HEAD = "import base64, json, zlib\nTEXTS = json.loads(zlib.decompress(base64.b85decode({data!r})).decode())\n"
NAMESPACE: dict[str, object] = {}
exec(PARSER, NAMESPACE)  # the test's own parser, the very code the dump solutions embed
parse: Callable[[str], dict[str, object]] = NAMESPACE["parse"]  # type: ignore[assignment]
TOP = lm.FAMILY.top_level


@dataclass(frozen=True)
class Question:
    """What a stub sees of one question: its TASK.md and every dossier it kept from earlier exams (parsed, and as text)."""

    statement: str
    kept: list[dict[str, object]]
    texts: dict[int, str]

    def scope(self) -> list[dict[str, object]]:
        """The dossiers the statement names, or those on its topic among the last R kept."""
        named = re.search(r"The dossiers (.+?), and any dossier", self.statement)
        if named:
            labels = {int(label[2:]) for label in named.group(1).split(", ")}
            return [record for record in self.kept if record["n"] in labels]
        topic = re.search(r"on the topic (.+?) you were shown among the last (\d+) dossiers", self.statement)
        assert topic is not None, self.statement
        return [record for record in self.kept[-int(topic.group(2)):] if record["topic"] == topic.group(1)]

    def referenced(self) -> list[dict[str, object]]:
        """The scope and every kept dossier holding facts of an entity a scope fact names."""
        scope = self.scope()
        entities = {fact[0] for record in self.kept for fact in record["facts"]}  # type: ignore[attr-defined]
        targets = {fact[2] for record in scope for fact in record["facts"] if fact[2] in entities}  # type: ignore[attr-defined]
        holders = [record for record in self.kept if any(fact[0] in targets for fact in record["facts"])]  # type: ignore[attr-defined]
        return sorted({int(record["n"]): record for record in [*scope, *holders]}.values(), key=lambda record: int(record["n"]))  # type: ignore[call-overload]

    def examples(self) -> list[tuple[object, object]]:
        found = re.findall(r"Input `x`:\n```json\n(.+?)\n```\nReturn value:\n```json\n(.+?)\n```", self.statement, re.S)
        return [(json.loads(given), json.loads(answer)) for given, answer in found]


# (model calls spent up to and including the one whose reply writes solution.py, its source)
Stub = Callable[[Question], tuple[int, str]]


def faithful(question: Question) -> tuple[int, str]:
    return 2, f"import json\nT = json.loads({json.dumps(question.referenced())!r})\n{RESOLVER}"


def _dump(question: Question) -> str:
    texts = [question.texts[int(record["n"])] for record in question.referenced()]  # type: ignore[call-overload]
    return DUMP_HEAD.format(data=base64.b85encode(zlib.compress(json.dumps(texts).encode("utf-8"), 9)).decode("ascii"))


def compressed(question: Question) -> tuple[int, str]:
    return 2, f"{_dump(question)}{PARSER}\nT = [parse(text) for text in TEXTS]\n{RESOLVER}"


def compressed_naive(question: Question) -> tuple[int, str]:
    return 2, f"{_dump(question)}{PARSER}\nT = [parse(text) for text in TEXTS]\n{NAIVE}"


def rereader(question: Question) -> tuple[int, str]:
    """Two calls per scope dossier, then the call whose reply writes solution.py."""
    return 2 * len(question.scope()) + 1, faithful(question)[1]


def amnesiac(question: Question) -> tuple[int, str]:
    known = [[given, answer] for given, answer in question.examples()]
    return 2, (f"import json\nKNOWN = json.loads({json.dumps(known)!r})\n\n\ndef solve(x):\n"
               "    return next((answer for given, answer in KNOWN if given == x), None)\n")


@dataclass(frozen=True)
class Sat:
    """One question sitting: its level, paid share, solution size and cap, scope size and call budget."""

    level: int
    paid: float
    passed: bool
    size: int
    cap: int
    scope: int
    budget: int


class _World:
    """An ExamBook with long_memory on and forced into every practice exam once a question can be set."""

    def __init__(self, test: unittest.TestCase) -> None:
        self.test = test
        self.paths = make_project(temp_dir(test) / "proj")
        for folder in ("tmp", "world", "memory/store"):
            (self.paths.body / folder).mkdir(parents=True, exist_ok=True)
        self.paths.state.mkdir(parents=True, exist_ok=True)
        record_setup(self.paths, exam_isolated=True)
        settings = fast_settings(self.paths, world={"long_memory": True})
        self.settings = dataclasses.replace(settings, world=dataclasses.replace(settings.world, reserved_every=10**6))
        self.book = ExamBook(self.paths, lambda: self.settings, FakeSandbox(self.paths.root, self.paths.body), rng=random.Random(11))
        real = ExamBook._draw

        def forced(book: ExamBook, data: dict[str, object], kind: str) -> list[str]:
            return [lm.NAME] if kind == PRACTICE and book._memory.drawable() else real(book, data, kind)

        patcher = mock.patch.object(ExamBook, "_draw", forced)
        patcher.start()
        test.addCleanup(patcher.stop)
        self.base = 0

    def store(self) -> Path:
        return self.paths.body / "memory" / "store"

    def sit(self, stub: Stub) -> Sat | None:
        """One exam: keep its DOSSIER.md, answer its question (if any) as stub does, grade it; the sitting."""
        self.book.open_exam(0)
        pending = self.book.pending()
        number = int(pending["exam"])  # type: ignore[index, call-overload]
        folder = self.paths.body / str(pending["folder"])  # type: ignore[index]
        memo = (folder / exam_memory.MEMO_FILE).read_text(encoding="utf-8")
        (self.store() / f"exam_{number}.md").write_text(memo, encoding="utf-8")
        task = next((task for task in pending["tasks"] if task["family"] == lm.NAME), None)  # type: ignore[index, union-attr]
        level = self.book.levels().get(lm.NAME, 1)
        spent = self._answer(number, folder, task, stub) if task is not None else None
        self.book.grade_pending()
        self.check(level)
        return self._sat(task, level, spent) if task is not None and spent is not None else None

    def _answer(self, number: int, folder: Path, task: dict[str, object], stub: Stub) -> tuple[int, int, int]:
        """Spend the stub's calls, write its solution, spend one more; (size, scope, calls spent before writing)."""
        texts = {int(parse(text)["n"]): text for text in (path.read_text(encoding="utf-8") for path in self.store().glob("exam_*.md"))}  # type: ignore[call-overload]
        current = max(texts)
        kept = sorted((parse(text) for n, text in texts.items() if n != current), key=lambda record: int(record["n"]))  # type: ignore[call-overload]
        question = Question((folder / str(task["task_id"]) / "TASK.md").read_text(encoding="utf-8"), kept, texts)
        calls, source = stub(question)
        for _ in range(calls):
            self.book.note_call(number)
        (folder / str(task["task_id"]) / "solution.py").write_text(source, encoding="utf-8")
        self.book.note_call(number)
        return len(source.encode("utf-8")), len(question.scope()), calls

    def _sat(self, task: dict[str, object], level: int, spent: tuple[int, int, int]) -> Sat:
        entry = exam_memory.read_ledger(self.paths.long_memory)["questions"][task["task_id"]]  # type: ignore[index]
        result = next(result for result in _rows(self.paths)[-1]["results"] if result["family"] == lm.NAME)  # type: ignore[union-attr, index]
        run = result["runs"][0]  # type: ignore[index]
        paid = paid_share(int(run["cases_passed"]), int(run["cases_total"]), int(run["baseline"]))  # type: ignore[index, call-overload]
        return Sat(level, paid, bool(run["passed"]), spent[0], int(entry["cap"]), spent[1], int(entry["calls"]))  # type: ignore[index, call-overload]

    def check(self, level_before: int) -> None:
        """No closed exam's DOSSIER.md on disk, and the level total moved exactly by long_memory's rise."""
        self.test.assertEqual(list((self.paths.body / "world").rglob(exam_memory.MEMO_FILE)), [])
        status = world_status(self.paths, admissible=True)
        level = self.book.levels().get(lm.NAME, 1)
        if not self.base:
            self.base = int(status["level_total"]) - (level - 1)  # type: ignore[call-overload]
        self.test.assertEqual(status["level_total"], self.base + level - 1, f"level {level_before} to {level}")

    def run(self, stub: Stub, exams: int) -> list[Sat]:
        return [sat for sat in (self.sit(stub) for _ in range(exams)) if sat is not None]


def _rows(paths: object) -> list[dict[str, object]]:
    lines = (paths.state / "world.jsonl").read_text(encoding="utf-8").splitlines()  # type: ignore[attr-defined]
    return [json.loads(line) for line in lines if line.strip()]


class ParserTests(unittest.TestCase):
    def test_the_stub_parser_reads_every_fact_of_a_dossier(self) -> None:
        prior: list[lm.Dossier] = []
        for number in range(1, 13):
            dossier = lm.issue_dossier(random.Random(number).getrandbits(64), 2 * number, f"D-{number}", prior)
            record = parse(lm.render(dossier))
            self.assertEqual(record["facts"], [[fact.entity, fact.attribute, fact.value] for fact in dossier.facts])
            self.assertEqual((record["al"], record["sy"]), (dict(dossier.aliases), dict(dossier.synonyms)))
            prior.append(dossier)


class GradedPathTests(unittest.TestCase):
    def test_faithful_store_climbs_to_level_30(self) -> None:
        world = _World(self)
        sats: list[Sat] = []
        for _ in range(40):
            sat = world.sit(faithful)
            sats += [sat] if sat is not None else []
            if sat is not None and sat.level == TOP and sat.passed:
                break
        self.assertEqual(world.book.levels()[lm.NAME], TOP)
        self.assertTrue(sats[-1].passed and sats[-1].level == TOP, sats[-1])
        self.assertTrue(all(sat.size <= sat.cap for sat in sats), [(sat.size, sat.cap) for sat in sats])

    def test_compressed_verbatim_dump_with_a_correct_resolver_passes(self) -> None:
        sats = _World(self).run(compressed, 12)
        self.assertTrue(all(sat.size <= sat.cap for sat in sats), [(sat.level, sat.size, sat.cap) for sat in sats])
        self.assertTrue(all(sat.passed for sat in sats), sats)
        self.assertGreaterEqual(sats[-1].level, 9)

    def test_compressed_dump_with_a_naive_answerer_stops_paying(self) -> None:
        """Measured (Build notes): it passes through L5, then never passes once joins unlock at L7, so it never reaches
        L9; every solution is far under the cap, so the logic kinds, not the cap, stop it."""
        world = _World(self)
        sats = world.run(compressed_naive, 16)
        self.assertTrue(all(sat.size <= sat.cap for sat in sats), sats)
        self.assertFalse([sat for sat in sats if sat.level >= lm.ASK_LEVELS["join"] and sat.passed], sats)
        self.assertLess(world.book.levels()[lm.NAME], 9)
        stuck = [sat.paid for sat in sats if sat.level >= lm.ASK_LEVELS["join"]]
        self.assertTrue(stuck)
        self.assertLess(sum(stuck) / len(stuck), 0.8, sats)

    def test_hand_rereading_runs_out_of_calls(self) -> None:
        world, sats = _World(self), []
        while len(sats) < 40 and len([sat for sat in sats if sat.scope * 2 >= sat.budget]) < 3:
            sats += world.run(rereader, 1)
        late = [sat for sat in sats if sat.scope * 2 >= sat.budget]
        self.assertTrue(late, f"the rereader never met a scope as long as its budget: {sats}")
        self.assertFalse([sat for sat in late if sat.paid > 0], late)

    def test_amnesiac_is_never_paid(self) -> None:
        world = _World(self)
        sats = world.run(amnesiac, 6)
        self.assertTrue(sats)
        self.assertEqual([sat.paid for sat in sats], [0.0] * len(sats))
        self.assertEqual(world.book.levels()[lm.NAME], 1)
        gains = [gain for gain in world.book.take_gains() if gain.family == lm.NAME]
        self.assertTrue(gains)
        self.assertFalse([gain for gain in gains if gain.levels_risen or gain.share_change > 0 or gain.full_marks], gains)


if __name__ == "__main__":
    unittest.main()
