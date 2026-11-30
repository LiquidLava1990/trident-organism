"""stack_lang past its proven top (P-57 review): the error answer stays a minority of the hidden cases, so a solver
that always answers the error word earns nothing, and levels up to PROVEN_TOP keep exactly the inputs they were
proven with."""

from __future__ import annotations

import hashlib
import unittest

try:
    from . import support
except ImportError:  # discovered as a top-level module
    import support  # type: ignore[no-redef]

from core.world.engine import PROVEN_TOP, build_spec, canonical, hidden_inputs, paid_share  # noqa: E402

world = support.world
FAMILY = "stack_lang"
SEEDS = range(8)
# sha256 of every statement and nonce-7 hidden input set at levels 1 to 30, seeds 0 to 2, taken before the cap.
PROVEN_DIGEST = "5689c5af7d9b246c46959ae1c9aa035c285bfb7bfc900205f8835a5bd5675eb5"


class StackErrorShareTests(unittest.TestCase):
    def test_the_error_answer_is_a_minority_of_every_hidden_set_past_the_proven_top(self) -> None:
        definition = world.family_def(FAMILY)
        for level in (60, 90, 120):
            for seed in SEEDS:
                spec = build_spec(definition, level, seed)
                answers = [definition.reference(spec, x) for x in hidden_inputs(definition, spec, level, seed, 1)]
                share = sum(answer == spec.error_word for answer in answers) / len(answers)
                self.assertLessEqual(share, 0.34, f"level {level} seed {seed}")

    def test_always_answering_the_error_word_earns_nothing(self) -> None:
        definition = world.family_def(FAMILY)
        for seed in SEEDS:
            task = world.generate(FAMILY, 120, seed)
            error = build_spec(definition, 120, seed).error_word
            verdict = world.verify(task, support.run_cases_from(lambda x: error), 1)
            self.assertEqual(paid_share(verdict.cases_passed, verdict.cases_total, verdict.baseline), 0.0)

    def test_levels_up_to_the_proven_top_keep_their_inputs(self) -> None:
        definition = world.family_def(FAMILY)
        digest = hashlib.sha256()
        for level in range(1, PROVEN_TOP + 1):
            for seed in range(3):
                spec = build_spec(definition, level, seed)
                digest.update(world.generate(FAMILY, level, seed).statement.encode("utf-8"))
                digest.update(canonical(hidden_inputs(definition, spec, level, seed, 7)).encode("utf-8"))
        self.assertEqual(digest.hexdigest(), PROVEN_DIGEST)


if __name__ == "__main__":
    unittest.main()
