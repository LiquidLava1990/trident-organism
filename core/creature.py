"""The one creature of an install (P-46), picked once for life.

Its species (one of the five in core.creature_art) and its name (a stem and an ending, like Tensor and puff) are picked
at random with `secrets` the first time they are needed, by setup or by the first status read, and kept in
state/creature.json with the time it was born. A valid file is never rewritten. A file that is missing is a first pick;
one that is damaged or unreadable is replaced with a fresh pick and an error naming the file is logged. state/ is
outside the organism's sandbox and no tool or option touches the file, so only the core and the owner ever change it:
everyone who downloads the project hatches their own.

/api/status carries the creature (species, name, born) and its progress, the newest wake number the history holds. A
wake number only goes up, so the creature only grows (the curve is in the Home script, core.creature_page).
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from collections.abc import Callable, Sequence
from pathlib import Path

from core.creature_art import SPECIES
from core.settings import Paths

log = logging.getLogger("organism.creature")

STEMS = (
    "Logit", "Tensor", "Qubit", "Epoch", "Gradi", "Vexel", "Synap", "Token", "Kernel", "Latent",
    "Vector", "Prompt", "Neuron", "Bayes", "Crawl", "Delta", "Fluxel", "Quanta",
)
ENDINGS = (
    "ling", "puff", "zoid", "mox", "bit", "ara", "tron", "oo", "ix", "umb",
    "kin", "wump", "let", "nub", "bot", "oid",
)
MAX_NAME_CHARS = 32

Chooser = Callable[[Sequence[str]], str]
_lock = threading.Lock()  # the dashboard answers on several threads: the first pick must be made once


def pick_creature(choose: Chooser = secrets.choice, clock: Callable[[], float] = time.time) -> dict[str, object]:
    """A fresh creature: a species, a name made of a stem and an ending, and the time it was born."""
    return {"species": choose(SPECIES), "name": choose(STEMS) + choose(ENDINGS), "born": clock()}


def _number(value: object) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _problem(record: object) -> str | None:
    """Why record is no creature, or None when it is one."""
    if not isinstance(record, dict):
        return "it does not hold one object"
    if record.get("species") not in SPECIES:
        return f"its species {record.get('species')!r} is none of {', '.join(SPECIES)}"
    name = record.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > MAX_NAME_CHARS or not name.isprintable():
        return f"its name {name!r} is not 1 to {MAX_NAME_CHARS} printable characters"
    if not _number(record.get("born")):
        return f"its birth time {record.get('born')!r} is not a number"
    return None


def _read(path: Path) -> tuple[dict[str, object] | None, str | None]:
    """(the creature, None) for a valid file, (None, None) for a missing one, (None, why) for one that is damaged."""
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None, None
    except (OSError, ValueError) as error:
        return None, f"it cannot be read: {error}"
    problem = _problem(record)
    return (record, None) if problem is None else (None, problem)


def _write(path: Path, creature: dict[str, object]) -> None:
    """Whole or not at all: a temporary file beside it, then put in place."""
    temporary = path.with_name(path.name + ".new")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        temporary.write_text(json.dumps(creature, indent=1), encoding="utf-8")
        os.replace(temporary, path)
    except OSError as error:
        raise OSError(f"could not write the creature file {path}: {error}. Make sure its folder can be written to, then reload the page.") from error


def load_creature(paths: Paths, choose: Chooser = secrets.choice, clock: Callable[[], float] = time.time) -> dict[str, object]:
    """This install's creature, picked now when there is none yet. The same creature is returned for life."""
    with _lock:
        creature, damaged = _read(paths.creature)
        if creature is not None:
            return {key: creature[key] for key in ("species", "name", "born")}
        if damaged is not None:
            log.error("the creature file %s is damaged (%s): replacing it with a fresh pick; restore the file from a copy if you want the old creature back",
                      paths.creature, damaged)
        creature = pick_creature(choose, clock)
        _write(paths.creature, creature)
        log.info("a creature hatched: %s the %s", creature["name"], creature["species"])
        return creature


def lifetime_progress(history: list[dict[str, object]]) -> int:
    """The newest wake number the history rows hold; a row without a whole wake number counts for nothing."""
    wakes = [wake for row in history if isinstance(wake := row.get("wake"), int) and not isinstance(wake, bool)]
    return max(wakes, default=0)


def creature_status(paths: Paths, history: list[dict[str, object]]) -> dict[str, object]:
    """What /api/status carries: species, name, born and progress."""
    return load_creature(paths) | {"progress": lifetime_progress(history)}
