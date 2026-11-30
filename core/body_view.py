"""A long body file shown from its end in the wake prompt (P-57 F12).

The prompt shows only the newest part of a file like memory/lessons.md. A fair view is the judge's duty: one marker
before the part shown says how many characters and lines come before it and how to read them with read_file. It is a
view only; the organism reads the rest with its own tools when it chooses to.
"""

from __future__ import annotations

from pathlib import Path

from core.tools import read_body_bytes

COUNT_CAP_BYTES = 8 * 1024 * 1024  # a file up to this size is read whole to count what is cut; past it the marker says so


def tail_view(body: Path, path: Path, chars: int, bytes_per_char: int) -> str:
    """The last `chars` characters of a body file, behind one marker naming what is not shown and how to read it; the
    whole file when it fits; "" for a file the core's confined reader refuses or that is not there."""
    data = read_body_bytes(body, path, COUNT_CAP_BYTES + 1)
    if data is None:
        return ""
    relative = path.relative_to(body).as_posix()
    if len(data) <= COUNT_CAP_BYTES:
        text = data.decode("utf-8", errors="replace")
        if len(text) <= chars:
            return text
        cut = text[:len(text) - chars]
        return (f"[{len(cut)} characters ({cut.count(chr(10))} lines) come before this and are not shown: read them with "
                f"read_file path={relative} offset=0; what is shown starts at offset={len(cut)}]\n{text[-chars:]}")
    tail = read_body_bytes(body, path, chars * bytes_per_char, from_end=True) or b""
    return (f"[more than {COUNT_CAP_BYTES // (1024 * 1024)} MB come before this and are not shown: read them with "
            f"read_file path={relative} offset=0]\n{tail.decode('utf-8', errors='replace')[-chars:]}")
