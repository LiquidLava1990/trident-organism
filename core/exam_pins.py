"""Pruning old exam folders (P-51, split from core.exams): body/world keeps the last EXAMS_KEPT exam folders plus up
to EXAMS_PINNED_MAX older ones holding KEEP_FILE. Folders are opened as plain folders, never through a link."""

from __future__ import annotations

import logging
import re
from pathlib import Path

from core import winproc
from core.snapshot import raw_path
from core.tools import EXAM_PIN

log = logging.getLogger("organism.exams")

EXAMS_KEPT = 20
EXAMS_PINNED_MAX = 10  # pinned exam folders kept past EXAMS_KEPT; no owner number was given, 10 chosen in P-51
KEEP_FILE = EXAM_PIN  # directly in an exam folder, any case, it pins the folder
PRUNED_PINS_TEXT = ("Pinned exam folders deleted at the last prune: {folders}. Only the oldest {cap} folders with {keep} are "
                    "kept; copy what you need out of an exam folder before pinning more.")
_EXAM_FOLDER = re.compile(r"^exam_(\d+)$")


def prune(body: Path) -> list[str]:
    """Keep the last EXAMS_KEPT exam folders in body/world and the pinned ones (_prunable); older ones are deleted
    inside world/ opened as a plain folder, so a link swapped in for world/ is never followed. Returns the pinned
    folders deleted past the cap ([] when world/ could not be listed, logged)."""
    try:
        with winproc.open_folder(raw_path(body / "world")) as handle:
            names = [entry.name for entry in winproc.iter_children(handle) if _EXAM_FOLDER.match(entry.name)]
            doomed, over_cap = _prunable(handle, sorted(names, key=_number))
            _delete_old_exams(handle, doomed)
    except OSError as error:
        log.warning("world/ could not be listed to prune old exams (%s); it is tried again at the next exam", error)
        return []
    return over_cap


def merged_pins(noted: list[str], names: list[str]) -> list[str]:
    """The pinned folders deleted past the cap still to be named, with names added, oldest first."""
    return sorted({*noted, *names}, key=_number)


def pruned_pins_text(pruned: list[str]) -> str:
    """The wake note line naming the pinned folders the last prune deleted past EXAMS_PINNED_MAX."""
    folders = ", ".join(f"world/{name}" for name in pruned)
    return PRUNED_PINS_TEXT.format(folders=folders, cap=EXAMS_PINNED_MAX, keep=KEEP_FILE)


def _number(name: str) -> int:
    match = _EXAM_FOLDER.match(name)
    return int(match.group(1)) if match else -1


def _prunable(world_folder: winproc.RawHandle, names: list[str]) -> tuple[list[str], list[str]]:
    """names (oldest first) to delete: all but the last EXAMS_KEPT and the oldest EXAMS_PINNED_MAX pinned ones; and
    the pinned ones among them, deleted past the cap."""
    pinned = [name for name in names if _is_pinned(world_folder, name)]
    if len(pinned) > EXAMS_PINNED_MAX:
        log.warning("%d exam folders hold %s; only the oldest %d are kept from pruning: %s", len(pinned), KEEP_FILE,
                    EXAMS_PINNED_MAX, ", ".join(pinned[EXAMS_PINNED_MAX:]))
    kept = set(pinned[:EXAMS_PINNED_MAX])
    doomed = [name for name in names[:-EXAMS_KEPT] if name not in kept]
    return doomed, [name for name in pinned if name in doomed]


def _is_pinned(world_folder: winproc.RawHandle, name: str) -> bool:
    """Whether exam folder name (opened as a plain folder) holds a plain file KEEP_FILE."""
    try:
        with winproc.open_folder(name, parent=world_folder) as folder:
            return any(entry.name.casefold() == KEEP_FILE.casefold() and not entry.is_folder and not entry.is_link
                       for entry in winproc.iter_children(folder))
    except OSError:  # a link or an unreadable folder pins nothing
        return False


def _delete_old_exams(world_folder: winproc.RawHandle, names: list[str]) -> None:
    """Delete each named exam folder inside the open world/ folder; one that cannot go is tried again next time."""
    for name in names:
        try:
            winproc.delete_tree(name, parent=world_folder)
        except OSError as error:
            log.warning("the old exam folder world/%s could not be deleted (%s); tried again at the next exam", name, error)
