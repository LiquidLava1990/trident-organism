"""Confinement of core reads and writes to the body: no path may lead out through a link.

Code in the sandbox can turn any folder of the body into a junction or a
symbolic link. A core read that follows one leaves the body with the core's
own rights, so every core access to a body path asks is_inside_body first.
"""

from __future__ import annotations

import os
import stat
from pathlib import Path

# os.path.ALLOW_MISSING (Python 3.14 and the security releases before it): resolve strictly, but let the
# final, not yet existing components through so a path about to be written can be checked too.
_ALLOW_MISSING = getattr(os.path, "ALLOW_MISSING", False)


def is_reparse_point(path: Path) -> bool:
    """True for a junction, a symbolic link or any other reparse point. Never follows it."""
    try:
        attributes = os.lstat(path).st_file_attributes
    except OSError:
        return False
    return bool(attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _components_are_plain(body: Path, relative: Path) -> bool:
    """No existing component below body is a reparse point. Missing components cannot redirect anything."""
    current = body
    for part in relative.parts:
        current = current / part
        try:
            attributes = os.lstat(current).st_file_attributes
        except FileNotFoundError:
            return True
        except OSError:
            return False
        if attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            return False
    return True


def is_inside_body(path: Path, body: Path) -> bool:
    """True only when path (relative paths are taken from body) really lies inside body.

    Refuses `..` escapes, any reparse point below body (even one that points back inside),
    and anything whose real final path is not under the real body. A missing body is never a home.
    """
    try:
        real_body = Path(os.path.realpath(body, strict=True))
    except OSError:
        return False
    lexical_body = Path(os.path.abspath(body))
    candidate = Path(os.path.abspath(path if Path(path).is_absolute() else lexical_body / path))
    try:
        relative = candidate.relative_to(lexical_body)
    except ValueError:
        return False
    if not _components_are_plain(lexical_body, relative):
        return False
    try:
        real = Path(os.path.realpath(candidate, strict=_ALLOW_MISSING))
    except OSError:
        return False
    return os.path.normcase(real) == os.path.normcase(real_body) or os.path.normcase(real).startswith(os.path.normcase(real_body) + os.sep)
