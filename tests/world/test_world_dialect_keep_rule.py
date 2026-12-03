"""Rule U on a real exact-answer family (P-59 review): the keep rule's answer count path (a family without a check,
where an answer passes exactly the candidates that give it) decides every draw as the votes path does, and each
answer's count is its votes."""

from __future__ import annotations

import unittest
from collections import Counter

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

from core.world import dialects  # noqa: E402
from core.world.engine import JsonValue, canonical, rng_for  # noqa: E402

world = support.world
P59 = dialects.P59
# Exact answers (no check) and, unlike data_analysis, candidate answers that coincide, so counts above 1 are compared.
FAMILY = "probability"
LEVEL = 30
SEED = 1
DRAWS = 200


def _votes_by_answer(judge: dialects._Judge, x: JsonValue) -> dict[str, int]:  # noqa: SLF001
    """How many candidates' checks each distinct candidate answer passes, through votes."""
    answers = {canonical(judge.answer(signature, x)): judge.answer(signature, x) for signature in judge.candidates}
    return {key: judge.votes(x, got) for key, got in answers.items()}


def _by_votes(judge: dialects._Judge, x: JsonValue, votes: dict[str, int]) -> bool:  # noqa: SLF001
    """Rule U through votes only: every candidate consistent with x and no candidate answer passing more than
    `separation` candidates' checks."""
    manual = judge.definition.reference(judge.base, x)
    if not all(judge.consistent(signature, x, manual) for signature in judge.candidates):
        return False
    return max(votes.values()) <= judge.separation


class CountPathTests(unittest.TestCase):
    def test_the_answer_count_path_equals_the_votes_path_at_every_rule(self) -> None:
        self.assertIsNone(world.family_def(FAMILY).check)
        rules = dialects.active_rules(FAMILY, LEVEL, revision=P59)
        item = dialects._item(FAMILY, LEVEL, frozenset(sorted(rules)[:1]), SEED, len(rules), revision=P59)  # noqa: SLF001
        judge = dialects._Judge(item)  # noqa: SLF001
        self.assertEqual(len(judge.candidates), 2 ** len(rules) - 1)
        rng = rng_for(FAMILY, LEVEL, SEED, "keep-rule-paths")
        kept, shared = 0, 0
        for draw in range(DRAWS):
            x = dialects._draw(item, rng)  # noqa: SLF001
            votes = _votes_by_answer(judge, x)
            counts = Counter(canonical(judge.answer(signature, x)) for signature in judge.candidates)
            self.assertEqual(dict(counts), votes, f"draw {draw}: {x!r}")
            self.assertEqual(judge.keeps(x), _by_votes(judge, x, votes), f"draw {draw}: {x!r}")
            kept += judge.keeps(x)
            shared += max(counts.values()) > 1
        self.assertGreater(kept, 0, "no draw was kept, so the paths were never compared where it matters")
        self.assertGreater(shared, 0, "no two candidates ever answered alike, so no count above 1 was compared")


if __name__ == "__main__":
    unittest.main()
