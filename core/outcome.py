"""What one finished wake amounted to, and the prediction it made about itself.

WakeOutcome is built by core.wake after the referee judged and the wake settled.
The loop book, the drives, the tuning judge and the Driver all read it.
verdict is one of BETTER, NEUTRAL, IDLE, REVERTED, FAILED (a kept wake carries
its label). reward is the steer.reward rule in force and world what the exams
graded in the wake moved, one FamilyGain per family (core.exams writes them,
core.loops weighs them). The prediction grammar is the one the finish tool
accepts: the core scores it itself from data the organism cannot write.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

NOVELTY_CREDIT = "novelty"  # FamilyGain.credit_key of a novelty sitting's results
PREDICTION_HELP = (
    "a prediction the core can score: 'score up', 'score same', 'score down' or 'score 7' (checks passing), "
    "'level up' or 'level same' (your World level after an exam), or 'time 600' (seconds this wake takes)"
)
HIT_TOLERANCE = 0.2  # a numeric prediction within 20 percent counts as a hit
ALMOST_BAND = (0.3, 0.8)  # a family's pass rate at its level here is almost mastered (the mastery drive, P-50)
DRIVE_NAMES = ("hunger", "curiosity", "mastery", "boredom", "purpose")  # DESIGN.md 6d; loops name the drive they feed
_DIRECTIONS = {
    "up": "up", "rises": "up", "rise": "up", "higher": "up", "improves": "up",
    "same": "same", "stays": "same", "stay": "same", "unchanged": "same", "flat": "same",
    "down": "down", "falls": "down", "fall": "down", "lower": "down", "drops": "down",
}
_PATTERN = re.compile(
    r"\b(score|level|time)\s+(?:will\s+)?(?:go\s+|be\s+)?(" + "|".join(_DIRECTIONS) + r"|\d+(?:\.\d+)?)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True)
class FamilyGain:
    """What one graded exam result moved for its World family: the facts core.loops weighs into gain (P-49)."""

    family: str
    levels_risen: int = 0
    share_change: float = 0.0  # how far the hidden cases passed share beat the best share at this level
    first_pass: bool = False  # a reserved family passed at its first meeting
    full_marks: bool = False  # every hidden case of the first run passed
    novel_share: float = 0.0  # a dialect item's share of discriminating hidden cases passed at its one meeting
    credit_key: str = ""  # NOVELTY_CREDIT for a result of a novelty sitting (it moves no practice level), else ""


@dataclass(frozen=True)
class WakeOutcome:
    wake_number: int
    loop: str
    urge: str
    verdict: str
    reason: str
    score_before: int
    score_after: int
    world_level_before: int | None
    world_level_after: int | None
    model_calls: int
    tokens_out: int
    lane_seconds: float
    seconds: float
    lanes_peak: int
    lanes_allowed: int
    intake: tuple[str, ...]
    prediction: str
    prediction_hit: bool | None
    kinds: tuple[str, ...]
    reward: str  # core.settings.REWARD_WORLD or REWARD_CHECKS: the rule this wake was judged and is paid by
    world: tuple[FamilyGain, ...]  # what the exams graded in this wake moved, () when none was graded

    @property
    def kept(self) -> bool:
        return self.verdict not in ("REVERTED", "FAILED")


@dataclass(frozen=True)
class Prediction:
    """subject is score, level or time (also the curiosity area); direction or number is set."""

    subject: str
    direction: str
    number: float | None


@dataclass(frozen=True)
class Observed:
    """What actually happened, in the terms a prediction speaks."""

    score_before: int
    score_after: int
    level_before: int | None
    level_after: int | None
    seconds: float


def parse_prediction(text: str) -> Prediction | None:
    """The first scorable clause in text, or None. 'time' needs a number of seconds."""
    match = _PATTERN.search(text or "")
    if match is None:
        return None
    subject, word = match.group(1).lower(), match.group(2).lower()
    if word in _DIRECTIONS:
        return None if subject == "time" else Prediction(subject, _DIRECTIONS[word], None)
    return Prediction(subject, "", float(word))


def _direction(before: float, after: float) -> str:
    return "up" if after > before else "down" if after < before else "same"


def _numeric_error(expected: float, actual: float) -> float:
    return min(1.0, abs(expected - actual) / max(1.0, abs(expected), abs(actual)))


def _subject_values(prediction: Prediction, observed: Observed) -> tuple[float, float] | None:
    """(before, after) for the predicted subject, or None when it cannot be observed (no World yet)."""
    if prediction.subject == "score":
        return float(observed.score_before), float(observed.score_after)
    if prediction.subject == "level":
        if observed.level_before is None or observed.level_after is None:
            return None
        return float(observed.level_before), float(observed.level_after)
    return observed.seconds, observed.seconds


def prediction_error(prediction: Prediction, observed: Observed) -> float | None:
    """0 for a perfect prediction, 1 for a complete miss, None when the subject cannot be scored."""
    values = _subject_values(prediction, observed)
    if values is None:
        return None
    before, after = values
    if prediction.number is not None:
        return _numeric_error(prediction.number, after)
    return 0.0 if _direction(before, after) == prediction.direction else 1.0


def is_hit(error: float) -> bool:
    return error <= HIT_TOLERANCE


def describe_actual(subject: str, observed: Observed) -> str:
    """What happened, in words, for the why question the core writes after a miss."""
    if subject == "score":
        return f"the score went from {observed.score_before} to {observed.score_after} checks passing"
    if subject == "level":
        return f"the World level went from {observed.level_before} to {observed.level_after}"
    return f"the wake took {observed.seconds:.0f} s"


def score_text(text: str, observed: Observed) -> tuple[Prediction, float] | None:
    """The parsed prediction and its error, or None when the text holds nothing scorable now."""
    prediction = parse_prediction(text)
    if prediction is None:
        return None
    error = prediction_error(prediction, observed)
    return None if error is None else (prediction, error)
