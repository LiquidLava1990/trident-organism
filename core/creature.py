"""The one creature of an install (P-46), picked once for life.

Its species (one of the five in core.creature_art) and its name (a stem and an ending, like Tensor and puff) are picked
at random with `secrets` the first time they are needed, by setup or by the first status read, and kept in
state/creature.json with the time it was born. A valid file is never rewritten. A file that is missing is a first pick;
one that is damaged or unreadable is replaced with a fresh pick and an error naming the file is logged. state/ is
outside the organism's sandbox and no tool or option touches the file, so only the core and the owner ever change it:
everyone who downloads the project hatches their own.

/api/status carries the creature (species, name, born) and its progress, the newest wake number the history holds. A
wake number only goes up, so the creature only grows (the curve is in the Home script, core.creature_page).

P-48: the lineage. The first status read at or past the adult phase (ADULT_NEED wakes, the same curve the page draws)
decides the creature's lineage once from every wake in the history (decide_lineage, the rule below) and stores it in
the same file, written whole. It never changes afterwards. A file from before P-48 has no lineage and is upgraded in
place at that read; a lineage this version does not know is logged and decided again, the creature itself kept.
/api/status carries the lineage, None before it is decided.

The rule, simple on purpose: a run of SENTINEL_RUN kept wakes in a row with no revert or failure makes a Sentinel.
Otherwise each wake counts for the families it shows (its urge: EXAM or STUDY Scholar, EXPLORE Wanderer, PRUNE, TIDY or
HEAL-REPAIR Guardian, PLAY Trickster; two or more lanes Weaver; a change under self/ Alchemist) and the family with the
most wakes wins when it holds more than a third of them (ties go to the one named first in LINEAGES). Without such a
lead, the mix is balanced and the creature is a Weaver.
"""

from __future__ import annotations

import json
import logging
import os
import secrets
import threading
import time
from collections import Counter
from collections.abc import Callable, Iterable, Iterator, Sequence
from pathlib import Path

from core.creature_art import ADULT_STEP, GROWTH, LINEAGES, SPECIES
from core.referee import JsonlLog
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

SENTINEL_RUN = 40  # kept wakes in a row, half the wakes it takes to reach the adult phase
URGE_FAMILIES = {"EXAM": "scholar", "STUDY": "scholar", "EXPLORE": "wanderer", "PRUNE": "guardian", "TIDY": "guardian",
                 "HEAL-REPAIR": "guardian", "PLAY": "trickster"}
WEAVER_LANES = 2  # a wake with this many lanes or more counts for the Weaver
HISTORY_PAGE_ROWS = 500  # rows a page while the whole history is read for the lineage
ALCHEMY_PREFIX = "self/"  # a wake whose change kinds reach under self/ changed its own workings

Chooser = Callable[[Sequence[str]], str]
HistoryReader = Callable[[], Iterable[dict[str, object]]]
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


def _known_lineage(record: dict[str, object]) -> str | None:
    lineage = record.get("lineage")
    return lineage if isinstance(lineage, str) and lineage in LINEAGES else None


def _kept_fields(creature: dict[str, object]) -> dict[str, object]:
    """The fields a valid file holds: the three picked at birth and the lineage once it is decided."""
    kept = {key: creature[key] for key in ("species", "name", "born")}
    lineage = _known_lineage(creature)
    return kept if lineage is None else kept | {"lineage": lineage}


def load_creature(paths: Paths, choose: Chooser = secrets.choice, clock: Callable[[], float] = time.time) -> dict[str, object]:
    """This install's creature, picked now when there is none yet. The same creature is returned for life."""
    with _lock:
        creature, damaged = _read(paths.creature)
        if creature is not None:
            return _kept_fields(creature)
        if damaged is not None:
            log.error("the creature file %s is damaged (%s): replacing it with a fresh pick; restore the file from a copy if you want the old creature back",
                      paths.creature, damaged)
        creature = pick_creature(choose, clock)
        _write(paths.creature, creature)
        log.info("a creature hatched: %s the %s", creature["name"], creature["species"])
        return creature


def _wake_number(row: dict[str, object]) -> int | None:
    wake = row.get("wake")
    return wake if isinstance(wake, int) and not isinstance(wake, bool) else None


def lifetime_progress(history: list[dict[str, object]]) -> int:
    """The newest wake number the history rows hold; a row without a whole wake number counts for nothing."""
    return max((wake for row in history if (wake := _wake_number(row)) is not None), default=0)


def _growth_curve(step: int, ratio: float) -> float:
    return GROWTH["first_need"] * (ratio ** (step - 1) - 1) / (ratio - 1)


def growth_need(step: int) -> float:
    """The progress that reaches a step: the Home script's growthThreshold, solved the same way (core.creature_page)."""
    low, high = 1 + 1e-9, 2.0
    for _ in range(80):
        middle = (low + high) / 2
        low, high = (middle, high) if _growth_curve(GROWTH["steps"], middle) <= GROWTH["last_need"] else (low, middle)
    return _growth_curve(step, low)


ADULT_NEED = growth_need(ADULT_STEP)  # the progress at which the page shows the adult and the core decides the lineage


def _families(row: dict[str, object]) -> set[str]:
    """The lineage families one wake counts for."""
    families = {URGE_FAMILIES[urge]} if (urge := row.get("urge")) in URGE_FAMILIES else set()
    lanes = row.get("lanes")
    if isinstance(lanes, int) and not isinstance(lanes, bool) and lanes >= WEAVER_LANES:
        families.add("weaver")
    kinds = row.get("kinds")
    if isinstance(kinds, list) and any(isinstance(kind, str) and kind.startswith(ALCHEMY_PREFIX) for kind in kinds):
        families.add("alchemist")
    return families


def decide_lineage(history: Iterable[dict[str, object]]) -> str:
    """The lineage the wakes so far point to (the rule is in the module docstring), in one pass over the rows in the
    order the history holds them, so the whole history is never held at once."""
    tally: Counter[str] = Counter()
    wakes = run = longest = 0
    for row in history:
        if _wake_number(row) is None:
            continue
        wakes += 1
        run = run + 1 if row.get("verdict") == "KEPT" else 0
        longest = max(longest, run)
        tally.update(_families(row))
    if longest >= SENTINEL_RUN:
        return "sentinel"
    leader = max(LINEAGES, key=lambda name: (tally[name], -list(LINEAGES).index(name)))
    return leader if tally[leader] * 3 > wakes else "weaver"


def _settle_lineage(paths: Paths, every_row: HistoryReader) -> dict[str, object]:
    """The creature with its lineage, deciding and storing it now when the file has none this version knows."""
    with _lock:
        creature, _ = _read(paths.creature)
        if creature is None:
            raise OSError(f"the creature file {paths.creature} went away while its lineage was decided. Reload the page.")
        if _known_lineage(creature) is not None:
            return _kept_fields(creature)
        if "lineage" in creature:
            log.error("the creature file %s names the lineage %r, which is none of %s: deciding it again from the history",
                      paths.creature, creature["lineage"], ", ".join(LINEAGES))
        upgraded = _kept_fields(creature) | {"lineage": decide_lineage(every_row())}
        _write(paths.creature, upgraded)
        log.info("%s became a %s", upgraded["name"], LINEAGES[str(upgraded["lineage"])]["label"])
        return upgraded


def creature_status(paths: Paths, history: list[dict[str, object]], every_row: HistoryReader) -> dict[str, object]:
    """What /api/status carries: species, name, born, progress and lineage (None before the adult phase).
    every_row reads the whole history; it is asked once, when the lineage is decided."""
    creature = load_creature(paths)
    progress = lifetime_progress(history)
    if "lineage" not in creature and progress >= ADULT_NEED:
        creature = _settle_lineage(paths, every_row)
    return creature | {"progress": progress, "lineage": creature.get("lineage")}


def every_history_row(log_file: JsonlLog) -> Iterator[dict[str, object]]:
    """Every record of a history log, its rotated backup included, newest first, a page at a time."""
    before: str | None = None
    while True:
        page = log_file.page(before, HISTORY_PAGE_ROWS)
        yield from (record for _, record in page.rows)
        if not page.more or not page.rows:
            return
        before = page.rows[-1][0]
