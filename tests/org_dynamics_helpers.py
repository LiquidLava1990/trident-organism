"""Shared builders for the loops, drives and tuning tests: a project with a body folder, settings, outcomes."""

from __future__ import annotations

import dataclasses
import random

from org_helpers import fast_settings, make_project, temp_dir

from core.outcome import WakeOutcome
from core.settings import Paths, Settings


def outcome(wake: int, loop: str = "improve", verdict: str = "NEUTRAL", **changes: object) -> WakeOutcome:
    """A finished wake. reward is "checks", the old rule most of these tests were written for: a test of the World's
    rule (P-49) passes reward="world" and the World's results in world."""
    base = WakeOutcome(
        wake_number=wake, loop=loop, urge=loop.upper() or "OWNER", verdict=verdict, reason="", score_before=1, score_after=1,
        world_level_before=None, world_level_after=None, model_calls=4, tokens_out=0, lane_seconds=30.0, seconds=40.0,
        lanes_peak=1, lanes_allowed=8, intake=(), prediction="", prediction_hit=None, kinds=("self/x.md",),
        reward="checks", world=(),
    )
    return dataclasses.replace(base, **changes)


class Project:
    """A project folder with state/ and a body skeleton; settings changeable per test."""

    def __init__(self, test: object, **sections: dict[str, object]) -> None:
        self.paths: Paths = make_project(temp_dir(test) / "proj")
        self.paths.state.mkdir()
        for folder in ("self/loops", "memory", "seeds", "downloads"):
            (self.paths.body / folder).mkdir(parents=True, exist_ok=True)
        self.settings: Settings = fast_settings(self.paths, **sections)
        self.rng = random.Random(7)

    def current(self) -> Settings:
        return self.settings
