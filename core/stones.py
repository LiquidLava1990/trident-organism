"""The archive of stepping stones (P-53 step one, DESIGN.md section 5).

Every kept wake's commit is a stone, valued by World gain per energy and tagged so it survives the history cap.
At most MAX_STONES stay, the lowest value dropped. After a flat stretch the core (or the Driver, through
restart_from_stone) makes one stone the working body: chosen by the gains of the wakes that followed it, with a
small bonus for stones not tried lately. The add-only check registry is never edited: every registered check of the
body being left is copied into the stone's body, so a restart can never delete one.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from core.errors import SeedError, ToolRefused
from core.outcome import WakeOutcome
from core.confine import is_inside_body
from core.snapshot import BodyRepo, protected_digests
from core.tools import read_body_bytes, write_inside

if TYPE_CHECKING:
    from core.wake import Organism

MAX_STONES = 16
LOG_ROWS = 200  # wake gains kept to judge a stone by its descendants
DESCENDANTS = 5  # the wakes after a stone whose mean gain is its score
NOVELTY = 0.1  # the most a stone not tried for NOVELTY_WAKES wakes gains
NOVELTY_WAKES = 50
COOLDOWN_WAKES = 10  # no restart this soon after the last one
CARRIED_OVER = ("memory/lessons.md",)  # kept wakes' lessons, paid for by hunger and digestion: they outlive a restart (P-57 F6)


class StoneError(SeedError):
    """No stone could be used. The message says what to do."""


def energy_of(outcome: WakeOutcome) -> float:
    return max(1.0, outcome.model_calls + outcome.lane_seconds / 60.0)


def stones_of(org: Organism) -> Stones:
    return Stones(org.repo, org.paths.state / "stones.json", org.paths.body, org.paths.registry, revert=org.revert, note=org.journal.note,
                  rescore=lambda: org.referee.store_score(org.referee.score()), quiet=org.quiet)


class Stones:
    def __init__(self, repo: BodyRepo, path: Path, body: Path, registry: Path, *,
                 revert: Callable[[], None], note: Callable[[str], None], rescore: Callable[[], None], quiet: Callable[[], None]) -> None:
        self._repo, self._path, self._body, self._registry = repo, path, body, registry
        self._revert, self._note, self._rescore, self._quiet = revert, note, rescore, quiet

    def _load(self) -> dict[str, list[dict[str, object]]]:
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            data = {}
        return {key: list(data.get(key, [])) for key in ("stones", "log", "restarts")}

    def _save(self, data: dict[str, list[dict[str, object]]]) -> None:
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._path.write_text(json.dumps(data, indent=1), encoding="utf-8")

    def record(self, wake: int, kept: bool, gain: float, energy: float) -> None:
        """After a wake: its gain per energy joins the log; a kept wake's commit becomes a stone."""
        data, value = self._load(), gain / max(energy, 1.0)
        data["log"] = [*data["log"], {"wake": wake, "value": value}][-LOG_ROWS:]
        if kept:
            self._add(data, self._repo.head(), wake, value, keep="")
        self._save(data)

    def _add(self, data: dict[str, list[dict[str, object]]], commit: str, wake: int, value: float, keep: str) -> None:
        if any(row["commit"] == commit for row in data["stones"]):
            return
        self._repo.tag_stone(commit)
        data["stones"].append({"commit": commit, "wake": wake, "value": value, "tried": 0})
        while len(data["stones"]) > MAX_STONES:
            lowest = min((row for row in data["stones"] if row["commit"] != keep), key=lambda row: row["value"])  # type: ignore[arg-type,return-value]
            data["stones"].remove(lowest)
            self._repo.drop_stone(str(lowest["commit"]))

    def _score(self, data: dict[str, list[dict[str, object]]], stone: dict[str, object], now: int) -> float:
        first = int(stone["wake"])  # type: ignore[call-overload]
        after = [float(row["value"]) for row in data["log"] if first < int(row["wake"]) <= first + DESCENDANTS]  # type: ignore[arg-type]
        base = sum(after) / len(after) if after else float(stone["value"])  # type: ignore[arg-type]
        idle = now - max(int(stone["tried"]), first)  # type: ignore[call-overload]
        return base + NOVELTY * min(1.0, idle / NOVELTY_WAKES)

    def restart(self, wake: int, reason: str) -> str:
        """Make the best other stone the working body; returns the one-line note it wrote in the journal."""
        data, head = self._load(), self._repo.head()
        last = max((int(row["wake"]) for row in data["restarts"]), default=-COOLDOWN_WAKES)  # type: ignore[call-overload]
        if wake - last < COOLDOWN_WAKES:
            raise StoneError(f"the last restart was at wake {last}; wait until wake {last + COOLDOWN_WAKES} before another")
        pool = [row for row in data["stones"] if row["commit"] != head]
        if not pool:
            raise StoneError("no other stone is archived yet; wait for more kept wakes, or leave the body as it is")
        chosen = max(pool, key=lambda row: self._score(data, row, wake))
        commit = str(chosen["commit"])
        self._start_from(commit, wake, reason)
        self._add(data, head, wake, 0.0, keep=commit)
        chosen["tried"] = wake
        data["restarts"] = [{"wake": wake}]
        self._save(data)
        return f"stone {commit[:12]} from wake {chosen['wake']} became the body ({reason})"

    def _start_from(self, commit: str, wake: int, reason: str) -> None:
        self._quiet()  # no sandboxed process may swap a body entry for a link while the core reads and writes it
        checks, protected = self._registered_checks(), self._protected_files()
        previous = self._repo.good_commit()
        self._repo.point_good_at(commit)
        self._revert()
        failed = [self._write(self._body / "MEASURE" / name, content) for name, content in checks.items()]
        failed += self._put_back_protected(protected)
        if any(failed):
            self._give_up(previous, [problem for problem in failed if problem])
        self._note(f"after wake {wake} the core started you from an earlier kept body, stone {commit[:12]} ({reason}); "
                   "every registered check was kept.")
        self._repo.commit_all(f"stone restart at wake {wake}")
        self._repo.mark_good()
        self._rescore()

    def _give_up(self, previous: str, problems: list[str]) -> None:
        """Fail closed: last_good and the body go back to what they were, one core note names what failed."""
        text = "; ".join(problems)[:500]
        self._repo.point_good_at(previous)
        self._revert()
        self._note(f"the core could not start you from a stone and kept your body: {text}.")
        raise StoneError(f"a stone restart was undone because it could not carry everything over: {text}. "
                         "Check that no registered check or protected file is a link; the next flat alarm tries again")

    def _protected_files(self) -> dict[str, bytes]:
        """Every protected file (snapshot.PROTECTED_FILES and _FOLDERS) and every CARRIED_OVER file of the body being
        left, by relative path."""
        found = ((name, self._read(self._body / name)) for name in (*protected_digests(self._body), *CARRIED_OVER))
        return {name: content for name, content in found if content is not None}

    def _put_back_protected(self, protected: dict[str, bytes]) -> list[str | None]:
        """The owner's objective, seeds, the journal and the lessons outlive a restart: the stone's own copies are
        replaced by the leaving body's. One problem text per failure, None per success."""
        failed = [self._remove(name) for name in protected_digests(self._body).keys() - protected.keys()]
        return failed + [self._write(self._body / name, content) for name, content in protected.items()]

    def _remove(self, name: str) -> str | None:
        path = self._body / name
        if not is_inside_body(path, self._body):
            return f"{name} is a link and cannot be replaced"
        try:
            path.unlink(missing_ok=True)
        except OSError as error:
            return f"{name} could not be removed ({error})"
        return None

    def _registered_checks(self) -> dict[str, bytes]:
        try:
            names = list(json.loads(self._registry.read_text(encoding="utf-8")))
        except (OSError, ValueError):
            return {}
        found = ((name, self._read(self._body / "MEASURE" / Path(name).name)) for name in names)
        return {Path(name).name: content for name, content in found if content is not None}

    def _read(self, path: Path) -> bytes | None:
        """The bytes of a regular file inside the body; None for a link, a folder or anything outside."""
        return read_body_bytes(self._body, path)

    def _write(self, path: Path, content: bytes) -> str | None:
        if self._read(path) == content:
            return None
        try:
            write_inside(self._body, None, path, content, False)
        except (OSError, ToolRefused) as error:
            return f"{path.name} could not be written ({error})"
        return None
