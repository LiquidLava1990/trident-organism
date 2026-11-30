"""Release (P-57 F2): a reserved family met at a novelty sitting joins practice at level 1 (split from core.exams).

data["released"] in state/world.json names the released families; staged_build keeps its own chain and is never
released."""

from __future__ import annotations

import logging

from core import world
from core.exam_tasks import RESERVED
from core.novelty import practice_names

log = logging.getLogger("organism.exams")


def release(data: dict[str, object]) -> bool:
    """Every met reserved family not yet released joins practice at level 1 (P-57 F2): a met family no longer measures
    novelty, and in practice it is one more ladder that pays. True when one was, with one log line naming them."""
    released: list[str] = data.setdefault("released", [])  # type: ignore[assignment]
    newly = [name for name in practice_names(data) if name in world.families(RESERVED) and name not in released]
    if newly:
        released.extend(newly)
        log.info("released into practice at level 1, met at a novelty sitting: %s", ", ".join(newly))
    return bool(newly)


def unreleased(data: dict[str, object]) -> list[str]:
    """The reserved families a novelty sitting draws from: those not released into practice (staged_build always)."""
    released = set(data.get("released", []))  # type: ignore[call-overload]
    return [name for name in world.families(RESERVED) if name not in released]


def unrelease(data: dict[str, object], family: str) -> None:
    """A family whose only meeting was voided goes back to wait for one, unless it practised since its release:
    then its practice ladder is its own and it stays."""
    rows: dict[str, dict[str, object]] = data["families"]  # type: ignore[assignment]
    row = rows.get(family)
    if row is not None and (int(row["attempts"]) or int(row["last_exam"]) >= 0 or int(row["level"]) > 1):  # type: ignore[call-overload]
        return
    data["released"] = [name for name in data.get("released", []) if name != family]  # type: ignore[union-attr]
    rows.pop(family, None)
    log.info("%s goes back to wait for a first meeting: its only meeting was voided before it practised", family)
