"""Where every test's throwaway data goes (owner rule R47): the harness Temporary folder, never the repo and never the
user's Temp. AI_TEST_TEMP names it when set (another harness, another machine); else it is
<SystemDrive>/AI Test/Claude Test/Temporary/seed_tests.

That folder sits under the drive root, where any local user may pre-create folders and plant files the fixtures would
run. So before a builder run uses it every level below the drive root is checked (P-58 C1): none may be a link
(junction or symlink), each must be owned by this user, and none may let anyone but this user, SYSTEM and
Administrators write, add to or delete from it (a writable level lets another user swap a child for a link between the
check and its use). A missing level is made owner-only and protected from the drive root's inheritance. AI_TEST_TEMP
gets the same checks.

The organism's own suite copy (core.selfapply.SUITE_ENV_MARK set and core.selfapply.SUITE_COPY_FILE in the copy; its
child keeps SYSTEMDRIVE but not AI_TEST_TEMP) uses SUITE_TMP inside the copy instead, made owner-only by this module and
checked from there down only: the copy is the core's, and the AI Test chain of the machine it runs on is not.

The suite copy's parent folders (the project's cortex/suite/<id>/ and above) are deliberately not checked again here.
Setup gives the project folder to the core's user, the core makes and deletes the copy itself, and a node runs one user,
so another local user swapping a folder above the copy is a low risk; checking that chain would refuse every suite on
a node whose project folder inherits ordinary permissions, which is the failure this mode exists to avoid.
"""

from __future__ import annotations

import os
import struct
from pathlib import Path

from core import winproc
from core.selfapply import SUITE_COPY_FILE, SUITE_ENV_MARK

AI_TEST_TEMP = "AI_TEST_TEMP"
SUITE_TMP = "suite_tmp"  # the test temp root inside a suite copy
PROJECT = Path(__file__).resolve().parent.parent
NO_DRIVE_TEXT = ("SYSTEMDRIVE is not set, so the test temp root cannot be found. Set AI_TEST_TEMP to the harness "
                 "Temporary folder (for example <drive>/AI Test/Claude Test/Temporary/seed_tests) and run again")
OWNER_ONLY = 0o700  # os.mkdir on Windows gives this a protected DACL: OWNER RIGHTS, SYSTEM and Administrators only
SYSTEM, ADMINISTRATORS = "S-1-5-18", "S-1-5-32-544"
# SYSTEM, Administrators, and OWNER RIGHTS and CREATOR OWNER, which both mean the owner: proven to be this user first
OWNER_SIDS = frozenset({SYSTEM, ADMINISTRATORS, "S-1-3-4", "S-1-3-0"})
# write data, append, write extended attributes, delete a child, write attributes, delete, write DAC, write owner,
# generic all and generic write
WRITE_RIGHTS = 0x2 | 0x4 | 0x10 | 0x40 | 0x100 | 0x10000 | 0x40000 | 0x80000 | 0x10000000 | 0x40000000
_ALLOW = 0x0
_DENY = 0x1
_FIX = "delete it (another user may have planted it) or set AI_TEST_TEMP to a folder you own, then run the tests again"


class UnsafeTestRoot(RuntimeError):
    """A level of the test temp root another user could control; the message names the folder and the fix."""


def test_root() -> Path:
    """The test temp root: AI_TEST_TEMP, else <SystemDrive>/AI Test/Claude Test/Temporary/seed_tests."""
    chosen = os.environ.get(AI_TEST_TEMP)
    if chosen:
        return Path(chosen)
    drive = os.environ.get("SYSTEMDRIVE")
    if not drive:
        raise RuntimeError(NO_DRIVE_TEXT)
    return Path(drive + "\\") / "AI Test" / "Claude Test" / "Temporary" / "seed_tests"


def in_suite_copy() -> bool:
    """Whether these tests run in the organism's own suite copy (core.selfapply's P4 suite child): the suite mark in
    the environment and the file only core.selfapply writes into a copy, so a builder shell that carries the mark
    still runs as a builder."""
    return os.environ.get(SUITE_ENV_MARK) == "1" and (PROJECT / SUITE_COPY_FILE).is_file()


def _sid_text(data: bytes) -> str:
    """A binary SID as S-1-... text: revision, sub-authority count, 6-byte big-endian authority, little-endian parts."""
    count, authority = data[1], int.from_bytes(data[2:8], "big")
    parts = struct.unpack_from(f"<{count}I", data, 8)
    return "-".join(("S", str(data[0]), str(authority), *map(str, parts)))


def granted(security: winproc.Security) -> list[tuple[str, int]]:
    """(SID, rights) of every allow entry of a folder's DACL. Raises UnsafeTestRoot for a missing DACL (which lets
    everyone in) or an entry kind this check cannot read."""
    aces = security.aces()
    if aces is None:
        raise UnsafeTestRoot(f"the test temp folder has no permission list, so everyone may write it: {_FIX}")
    grants = []
    for ace in aces:
        if ace[0] == _DENY:
            continue
        if ace[0] != _ALLOW:
            raise UnsafeTestRoot(f"the test temp folder holds a permission entry of kind {ace[0]} this check cannot read: {_FIX}")
        grants.append((_sid_text(ace[8:]), struct.unpack_from("<I", ace, 4)[0]))
    return grants


def _owner(level: Path, security: winproc.Security) -> str:
    """The owner SID of one level (a seam: the tests stand in another user here)."""
    return security.owner


def _levels(root: Path, top: Path | None) -> list[Path]:
    """Every folder from top (just below the drive root when None) down to root, top first."""
    root = Path(os.path.abspath(root))
    levels = [*reversed(root.parents), root][1:]
    if top is None:
        return levels
    top = Path(os.path.abspath(top))
    return [level for level in levels if level == top or level.is_relative_to(top)]


def _owner_only_command(level: Path, foreign: str, user: str) -> str:
    """The icacls command that leaves level (and what inherits from it) to this user, SYSTEM and Administrators."""
    grants = " ".join(f"*{sid}:(OI)(CI)F" for sid in (user, SYSTEM, ADMINISTRATORS))
    return f'icacls "{level}" /inheritance:r /remove:g *{foreign} /grant:r {grants}'


def _checked_level(level: Path, user: str) -> None:
    """Make level owner-only when missing, then refuse it as a link, a file, another user's folder or one others may
    write."""
    if not os.path.lexists(level):
        try:
            os.mkdir(level, OWNER_ONLY)
        except FileExistsError:
            pass  # made between the look and the make: checked below like any folder found
    try:
        with winproc.open_folder("\\\\?\\" + str(level)) as entry:
            security = winproc.Security.of(entry)
    except winproc.NotAFolder as error:
        kind = "a link (junction or symlink)" if error.is_link else "a file"
        raise UnsafeTestRoot(f"the test temp folder {level} is {kind}, not a plain folder: {_FIX}") from error
    owner = _owner(level, security)
    if owner != user:
        raise UnsafeTestRoot(f"the test temp folder {level} is owned by {owner}, not by you ({user}): {_FIX}")
    _refuse_writers(level, security, user)


def _refuse_writers(level: Path, security: winproc.Security, user: str) -> None:
    """Refuse a level anyone but this user, SYSTEM and Administrators may write, add to or delete from: they could
    swap a child for a link between the check and its use."""
    for sid, rights in granted(security):
        if rights & WRITE_RIGHTS and sid not in OWNER_SIDS | {user}:
            raise UnsafeTestRoot(f"the test temp folder {level} lets {sid} write (rights {rights:#x}). Make it owner-only "
                                 f"(or delete it so the tests remake it owner-only), then run the tests again; to make it "
                                 f"owner-only run: {_owner_only_command(level, sid, user)}")


def secure_root(root: Path, top: Path | None = None) -> Path:
    """root after checking (and making) every level from top down (from just below the drive root when top is None).
    Raises UnsafeTestRoot naming the folder and the fix."""
    user = winproc.current_user_sid()
    for level in _levels(root, top):
        _checked_level(level, user)
    return root


def _root_and_top() -> tuple[Path, Path | None]:
    """The test temp root and where its checks start: in a suite copy SUITE_TMP inside the copy, checked alone; in a
    builder run test_root(), checked from just below the drive root."""
    if in_suite_copy():
        return PROJECT / SUITE_TMP, PROJECT / SUITE_TMP
    return test_root(), None


def prepared_root() -> Path:
    """The test temp root, checked and made (secure_root over _root_and_top)."""
    root, top = _root_and_top()
    return secure_root(root, top)


TEST_ROOT = prepared_root()
_TOP = _root_and_top()[1]


def ensure_test_root() -> Path:
    """TEST_ROOT checked again and remade if it was removed: every helper calls this before writing there."""
    return secure_root(TEST_ROOT, _TOP)
