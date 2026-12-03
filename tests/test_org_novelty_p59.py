"""P-59 novelty supply behind world.admissible_dialects: P59 dialect items carry their revision into state and grade
by it, every P-57 refusal gets one fresh chance under revision-keyed refusals and k bounds, nothing set is set again,
the signature is drawn uniformly among the unset ones while at least MIN_UNSET remain, a timed-out admission is
counted and retired after SEED_TRIES, and equivalent signatures count as one."""

from __future__ import annotations

import json
import random
import unittest
from collections import Counter
from collections.abc import Callable
from unittest import mock

from org_helpers import make_project, temp_dir

from core import exam_tasks, novelty, tuning, world
from core.exam_dialects import dialect_tasks
from core.exam_tasks import ExamTask
from core.settings import load_settings, validate_options
from core.world import dialects
from core.world.engine import JsonValue

P59 = dialects.P59
FAMILY = "data_analysis"
SECOND = "estimation_and_units"
LEVEL = 7  # data_analysis's least P59 dialect level: by_city, rank and change, 7 signatures
WIDE = 9  # four rules: 10 signatures of at most K_START rules
EXCLUDED = ("negotiation_and_allocation", "planning", "spec_from_examples_and_text", "diagnosis", "long_reading")
Problem = Callable[..., str | None]
EQUIVALENT_TO_RANK = f"{dialects.EQUIVALENT_SIGNATURE} rank: their offices accept each other's answers on every hidden input"


def state(levels: dict[str, int], **extra: object) -> dict[str, object]:
    """A world.json record whose practice families with dialects are exactly `levels`."""
    rows = {name: {"level": level} for name, level in levels.items()}
    return {"families": rows, "released": sorted(levels), **extra}


def admit_all(*args: object, **kwargs: object) -> str | None:
    return None


def refuse_with(text: str) -> Problem:
    return lambda *args, **kwargs: text


class Prefer:
    """A chooser that takes `wanted` whenever it is offered, else the first offered."""

    def __init__(self, wanted: frozenset[str]) -> None:
        self.wanted = wanted

    def choice(self, pool: list[frozenset[str]]) -> frozenset[str]:
        return self.wanted if self.wanted in pool else pool[0]


class First:
    def choice(self, pool: list[frozenset[str]]) -> frozenset[str]:
        return pool[0]


def pick(data: dict[str, object], *, admissible: bool, problem: Problem = admit_all, chooser: object = None,
         count: int = 1, exam: int = 5) -> list[novelty.Item]:
    with mock.patch.object(dialects, "admission_problem", side_effect=problem), \
            mock.patch.object(novelty, "_CHOOSER", chooser or First()):
        return novelty.pick(data, count, random.Random(exam), set(), exam, admissible=admissible)


class RevisionInStateTests(unittest.TestCase):
    def test_exam_task_keeps_its_revision_and_old_records_read_zero(self) -> None:
        task = ExamTask(FAMILY, LEVEL, 3, "id", ("rank",), 2, (1, 2, 3), revision=P59)
        self.assertEqual(ExamTask.from_dict(task.as_dict()), task)
        old = {key: value for key, value in task.as_dict().items() if key != "revision"}
        self.assertEqual(ExamTask.from_dict(old).revision, dialects.P57)
        self.assertNotIn("revision", ExamTask(FAMILY, LEVEL, 3, "id", ("rank",), 2, (1,)).as_dict())

    def test_a_p59_item_regenerates_and_grades_by_its_stored_revision(self) -> None:
        data = state({FAMILY: LEVEL})
        (task, issued), = dialect_tasks(data, 1, random.Random(3), set(), 4, admissible=True)
        stored = ExamTask.from_dict(task.as_dict())
        self.assertEqual(stored.revision, P59)
        self.assertEqual(exam_tasks.generated(stored), issued)
        definition = world.family_def(FAMILY)
        office = dialects.office_spec(FAMILY, stored.level, stored.seed, frozenset(stored.dialect), P59)

        def run(inputs: list[JsonValue]) -> list[JsonValue]:
            return [definition.reference(office, x) for x in inputs]

        verdict = exam_tasks.grader(stored, issued)(run, stored.nonce(0))
        self.assertTrue(verdict.passed, verdict.feedback)

    def test_a_stored_p59_item_is_stated_and_graded_without_recomputing_its_worked_examples(self) -> None:
        data = state({FAMILY: LEVEL})
        (task, issued), = dialect_tasks(data, 1, random.Random(3), set(), 4, admissible=True)
        record = json.loads(json.dumps(task.as_dict()))
        self.assertTrue(record.get("examples"), record)
        stored = ExamTask.from_dict(record)
        definition = world.family_def(FAMILY)
        office = dialects.office_spec(FAMILY, stored.level, stored.seed, frozenset(stored.dialect), P59)
        dialects.clear_caches()
        self.addCleanup(dialects.clear_caches)
        with mock.patch.object(dialects, "_worked", side_effect=AssertionError("worked examples recomputed")):
            self.assertEqual(exam_tasks.generated(stored), issued)
            verdict = exam_tasks.grader(stored, issued)(lambda inputs: [definition.reference(office, x) for x in inputs],
                                                        stored.nonce(0))
        self.assertTrue(verdict.passed, verdict.feedback)

    def test_tampered_stored_examples_fall_back_to_recomputing_and_grade_as_a_fresh_item(self) -> None:
        (task, issued), = dialect_tasks(state({FAMILY: LEVEL}), 1, random.Random(3), set(), 4, admissible=True)
        fresh = {key: value for key, value in task.as_dict().items() if key != "examples"}
        definition = world.family_def(FAMILY)
        office = dialects.office_spec(FAMILY, task.level, task.seed, frozenset(task.dialect), P59)

        def graded(record: dict[str, object]) -> object:
            stored = ExamTask.from_dict(record)
            self.assertEqual(exam_tasks.generated(stored), issued)
            run = exam_tasks.grader(stored, issued)
            return run(lambda inputs: [definition.reference(office, x) for x in inputs], stored.nonce(0))

        expected = graded(fresh)
        for tampered in ("not a list", [object()]):
            with self.subTest(examples=type(tampered).__name__), self.assertLogs("organism.exam_tasks", "WARNING"):
                self.assertEqual(graded(fresh | {"examples": tampered}), expected)

    def test_a_p57_record_keeps_no_worked_examples(self) -> None:
        (task, _issued), = dialect_tasks(state({FAMILY: LEVEL}), 1, random.Random(3), set(), 4, admissible=False)
        self.assertNotIn("examples", task.as_dict())


class FreshChanceTests(unittest.TestCase):
    def test_a_p57_refusal_blocks_only_without_the_flag(self) -> None:
        rank = frozenset({"rank"})
        for admissible, offered in ((True, True), (False, False)):
            data = state({FAMILY: LEVEL}, novelty_unusable=[f"{FAMILY}:rank@{LEVEL}"])
            tried: list[frozenset[str]] = []

            def record(family: str, level: int, dropped: frozenset[str], *args: object, **kwargs: object) -> str:
                tried.append(dropped)
                return "only 1 of 9 hidden inputs tell"

            pick(data, admissible=admissible, problem=record, chooser=Prefer(rank))
            self.assertEqual(rank in tried, offered, admissible)

    def test_a_p59_refusal_is_keyed_by_revision_and_blocks_only_under_the_flag(self) -> None:
        data = state({FAMILY: LEVEL})
        before = novelty.supply_left(data, admissible=False)
        pick(data, admissible=True, problem=refuse_with("only 1 of 9 hidden inputs tell"))
        refused = data[novelty.NOVELTY_UNUSABLE]
        self.assertTrue(refused)
        self.assertTrue(all(key.endswith(f"@{LEVEL}#r1") for key in refused), refused)  # type: ignore[union-attr]
        self.assertEqual(novelty.supply_left(data, admissible=False), before)

    def test_a_signature_set_once_is_never_set_again_under_either_flag(self) -> None:
        rank = frozenset({"rank"})
        for admissible in (True, False):
            data = state({FAMILY: LEVEL}, novelty_seen={f"{FAMILY}:rank": 4})
            items = pick(data, admissible=admissible, chooser=Prefer(rank))
            self.assertTrue(items)
            self.assertNotEqual(items[0].dropped, rank)

    def test_excluded_families_are_never_picked_under_the_flag(self) -> None:
        names = [name for name in world.families("reserved") if world.droppable_rules(name)]
        on = pick(state({name: 9 for name in names}), admissible=True, count=len(names))
        off = pick(state({name: 9 for name in names}), admissible=False, count=len(names))
        self.assertFalse({item.family for item in on} & set(EXCLUDED))
        self.assertTrue({item.family for item in off} & set(EXCLUDED))
        self.assertTrue(all(item.revision == P59 for item in on))
        self.assertTrue(all(item.revision == dialects.P57 for item in off))

    def test_p57_k_bounds_are_not_carried_into_p59(self) -> None:
        names = [FAMILY, SECOND]
        bounds = {name: len(dialects.active_rules(name, WIDE)) for name in names}
        on = pick(state({name: WIDE for name in names}, novelty_k=dict(bounds)), admissible=True, count=2)
        off = pick(state({name: WIDE for name in names}, novelty_k=dict(bounds)), admissible=False, count=2)
        self.assertEqual({item.k for item in on}, {novelty.K_START})
        self.assertEqual({item.family: item.k for item in off}, bounds)

    def test_flipping_the_flag_writes_no_key_twice_and_reads_back_the_same_supply(self) -> None:
        data = state({FAMILY: LEVEL, SECOND: LEVEL})
        refuse = refuse_with("only 1 of 9 hidden inputs tell")
        pick(data, admissible=True, problem=refuse, count=2)
        first = novelty.supply_left(data, admissible=True)
        pick(data, admissible=False, problem=refuse, count=2)
        self.assertEqual(novelty.supply_left(data, admissible=True), first, "P-57 refusals leave the P59 supply alone")
        pick(data, admissible=True, problem=refuse, count=2)
        refused = data[novelty.NOVELTY_UNUSABLE]
        self.assertEqual(len(refused), len(set(refused)))  # type: ignore[arg-type]


class UniformChoiceTests(unittest.TestCase):
    def test_the_signature_is_uniform_over_the_unset_ones(self) -> None:
        chooser = random.Random(59)
        counts: Counter[frozenset[str]] = Counter()
        draws = 1000
        for _ in range(draws):
            counts[pick(state({FAMILY: WIDE}), admissible=True, chooser=chooser)[0].dropped] += 1
        pool = dialects.signatures(FAMILY, WIDE, novelty.K_START, revision=P59)
        self.assertEqual(set(counts), set(pool))
        expected = draws / len(pool)
        chi_square = sum((counts[signature] - expected) ** 2 / expected for signature in pool)
        self.assertLess(chi_square, 27.9, counts)  # the 99.9th percentile at 9 degrees of freedom
        self.assertTrue(any(len(signature) > 1 for signature in counts), "not smallest first")

    def test_a_family_level_with_fewer_than_min_unset_signatures_sets_nothing(self) -> None:
        every = dialects.signatures(FAMILY, LEVEL, 3, revision=P59)
        seen = {novelty.signature_key(FAMILY, signature): 1 for signature in every[:len(every) - dialects.MIN_UNSET + 1]}
        self.assertEqual(pick(state({FAMILY: LEVEL}, novelty_seen=seen), admissible=True), [])
        self.assertEqual(novelty.supply_left(state({FAMILY: LEVEL}, novelty_seen=seen), admissible=True), 0)
        fewer = dict(list(seen.items())[:-1])
        self.assertEqual(len(pick(state({FAMILY: LEVEL}, novelty_seen=fewer), admissible=True)), 1)

    def test_a_signature_equivalent_at_every_seed_collapses_apart_from_seen_and_the_next_is_tried(self) -> None:
        answers = iter([EQUIVALENT_TO_RANK] * novelty.SEED_TRIES + [None])
        data = state({FAMILY: LEVEL})
        before = novelty.supply_left(data, admissible=True)
        items = pick(data, admissible=True, problem=lambda *args, **kwargs: next(answers))
        first = dialects.signatures(FAMILY, LEVEL, novelty.K_START, revision=P59)[0]
        self.assertEqual(len(items), 1)
        self.assertNotEqual(items[0].dropped, first)
        self.assertEqual(list(data[novelty.NOVELTY_SEEN]), [novelty.signature_key(FAMILY, items[0].dropped)])  # type: ignore[arg-type]
        self.assertEqual(data[novelty.NOVELTY_COLLAPSED], [f"{novelty.signature_key(FAMILY, first)}@{LEVEL}#r1"])
        self.assertFalse(data.get(novelty.NOVELTY_UNUSABLE))
        self.assertEqual(novelty.supply_left(data, admissible=True), before - 2)

    def test_a_signature_equivalent_at_one_seed_only_is_admitted_at_the_next(self) -> None:
        answers = iter([EQUIVALENT_TO_RANK, None])
        data = state({FAMILY: LEVEL})
        items = pick(data, admissible=True, problem=lambda *args, **kwargs: next(answers))
        first = dialects.signatures(FAMILY, LEVEL, novelty.K_START, revision=P59)[0]
        self.assertEqual([item.dropped for item in items], [first])
        self.assertNotIn(novelty.NOVELTY_COLLAPSED, data)

    def test_a_signature_equivalent_to_a_retired_one_is_retired_not_collapsed(self) -> None:
        data = state({FAMILY: LEVEL}, novelty_unusable=[f"{FAMILY}:rank@{LEVEL}#r1"])
        answers = iter([EQUIVALENT_TO_RANK] * novelty.SEED_TRIES + [None])
        pick(data, admissible=True, problem=lambda *args, **kwargs: next(answers))
        first = dialects.signatures(FAMILY, LEVEL, novelty.K_START, revision=P59)[0]
        self.assertNotIn(novelty.NOVELTY_COLLAPSED, data)
        self.assertIn(f"{novelty.signature_key(FAMILY, first)}@{LEVEL}#r1", data[novelty.NOVELTY_UNUSABLE])  # type: ignore[operator]


class TimeoutTests(unittest.TestCase):
    def test_a_timed_out_admission_sets_nothing_and_retires_nothing_at_once(self) -> None:
        data = state({FAMILY: LEVEL})
        self.assertEqual(pick(data, admissible=True, problem=refuse_with(dialects.ADMISSION_TIMEOUT)), [])
        self.assertFalse(data.get(novelty.NOVELTY_UNUSABLE))
        self.assertEqual(list(data[novelty.NOVELTY_TIMEOUTS].values()), [1])  # type: ignore[union-attr]

    def test_each_admission_has_its_own_slice_of_the_sitting(self) -> None:
        deadlines: list[float] = []

        def record(*args: object, deadline: float | None = None, **kwargs: object) -> None:
            deadlines.append(float(deadline or 0))

        with mock.patch.object(novelty.time, "monotonic", return_value=1000.0):
            pick(state({FAMILY: LEVEL}), admissible=True, problem=record)
        self.assertEqual(deadlines, [1000.0 + novelty.SITTING_SECONDS / novelty.ADMISSIONS_PER_SITTING_SLICES])

    def test_no_admission_starts_with_less_than_a_full_slice_left(self) -> None:
        clock = iter([1000.0])  # the sitting starts at 1000 s; every later reading is 2 s before its end

        def now() -> float:
            return next(clock, 1000.0 + novelty.SITTING_SECONDS - 2)

        data, tried = state({FAMILY: LEVEL}), []
        with mock.patch.object(novelty.time, "monotonic", side_effect=now):
            pick(data, admissible=True, problem=lambda *args, **kwargs: tried.append(args) or dialects.ADMISSION_TIMEOUT)
        self.assertEqual(tried, [])
        self.assertNotIn(novelty.NOVELTY_TIMEOUTS, data)

    def test_a_timeout_in_a_slice_clipped_by_the_sittings_end_is_not_counted(self) -> None:
        clock = iter([1000.0])

        def now() -> float:
            return next(clock, 1000.0 + novelty.SITTING_SECONDS - 2)

        data, deadlines = state({FAMILY: LEVEL}), []

        def late(*args: object, deadline: float | None = None, **kwargs: object) -> str:
            deadlines.append(deadline)
            return f"{dialects.ADMISSION_TIMEOUT} while drawing"

        with mock.patch.object(novelty.time, "monotonic", side_effect=now), \
                mock.patch.object(novelty._Sitting, "full_slice_left", return_value=True, create=True):  # noqa: SLF001
            pick(data, admissible=True, problem=late)
        self.assertEqual(deadlines, [1000.0 + novelty.SITTING_SECONDS])  # the started admission's slice was clipped
        self.assertNotIn(novelty.NOVELTY_TIMEOUTS, data)
        self.assertFalse(data.get(novelty.NOVELTY_UNUSABLE))

    def test_a_family_that_always_times_out_never_blocks_another_and_retires_after_seed_tries(self) -> None:
        def slow_first(family: str, *args: object, **kwargs: object) -> str | None:
            return f"{dialects.ADMISSION_TIMEOUT} while drawing" if family == FAMILY else None

        data = state({FAMILY: LEVEL, SECOND: LEVEL})
        for exam in range(novelty.SEED_TRIES):
            items = pick(data, admissible=True, problem=slow_first, count=2, exam=exam + 2)
            self.assertEqual([item.family for item in items], [SECOND], exam)
        first = dialects.signatures(FAMILY, LEVEL, novelty.K_START, revision=P59)[0]
        self.assertEqual(data[novelty.NOVELTY_UNUSABLE], [f"{novelty.signature_key(FAMILY, first)}@{LEVEL}#r1"])


class SettingTests(unittest.TestCase):
    def test_admissible_dialects_defaults_on_accepts_off_and_is_owner_only(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        self.assertTrue(load_settings(paths.config_file).world.admissible_dialects)
        self.assertEqual(validate_options({"world_admissible_dialects": False}), {"world_admissible_dialects": False})
        self.assertFalse(tuning.is_tunable("world_admissible_dialects"))


if __name__ == "__main__":
    unittest.main()
