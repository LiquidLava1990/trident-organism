"""Owner ratings: thumbs up or down on a chat answer or an outbox item, from the dashboard.

state/ratings.jsonl keeps one line per rating (time, kind, item id, rating, a short preview of what was rated).
The drives read it (purpose: what the owner valued) and the Driver sees it in its view.
"""

from __future__ import annotations

import time

from core.referee import JsonlLog
from core.settings import Paths

RATINGS_FILE = "ratings.jsonl"
KINDS = ("chat", "outbox")
UP, DOWN = 1, -1
PREVIEW_CHARS = 200
ID_CHARS = 200
SCAN_ROWS = 500


def _log(paths: Paths, max_bytes: int) -> JsonlLog:
    return JsonlLog(paths.state / RATINGS_FILE, max_bytes)


def rating_problem(kind: object, item: object, rating: object) -> str | None:
    """Why a rating request is malformed, or None."""
    if kind not in KINDS:
        return f"kind must be one of {', '.join(KINDS)}"
    if not isinstance(item, str) or not item.strip() or len(item) > ID_CHARS:
        return f"id must be the rated item's id, 1 to {ID_CHARS} characters"
    if rating not in (UP, DOWN) or isinstance(rating, bool):
        return "rating must be 1 (thumbs up) or -1 (thumbs down)"
    return None


def record_rating(paths: Paths, max_bytes: int, *, kind: str, item: str, rating: int, preview: str) -> dict[str, object]:
    """Append one owner rating to state/ratings.jsonl; call rating_problem first to refuse malformed requests."""
    entry = {"time": time.time(), "kind": kind, "id": item, "rating": rating, "preview": preview[:PREVIEW_CHARS]}
    _log(paths, max_bytes).append(entry)
    return entry


def ratings_since(paths: Paths, since: float) -> list[dict[str, object]]:
    """Ratings newer than since (seconds since the epoch), oldest first."""
    rows = _log(paths, 1).tail(SCAN_ROWS)
    return [row for row in rows if isinstance(row.get("time"), (int, float)) and float(row["time"]) > since]  # type: ignore[arg-type]


def current_ratings(paths: Paths) -> dict[str, int]:
    """The latest rating per item, keyed "kind:id", for the dashboard's thumbs."""
    return {f"{row.get('kind')}:{row.get('id')}": int(row.get("rating", 0)) for row in _log(paths, 1).tail(SCAN_ROWS)}  # type: ignore[call-overload]


def ratings_text(paths: Paths, rows: int = 20) -> str:
    """The latest ratings in words, for the Driver's view."""
    lines = [f"- {'up' if row.get('rating') == UP else 'down'} on {row.get('kind')} {row.get('id')}: {row.get('preview')}"
             for row in _log(paths, 1).tail(rows)]
    return "\n".join(lines) or "(the owner has rated nothing yet)"
