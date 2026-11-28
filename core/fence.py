"""The fence: folders and hosts the organism must never reach.

`state/fence.json` is edited by hand only (never by the dashboard or the
organism). Setup writes it once from discovery (discover_document). Keys:
- `fenced_roots`: absolute folders; everything inside them is fenced. Setup
  fences every top-level folder of every fixed drive whose name contains a
  fenced pattern (except the project folder itself), and HOME_FENCES in the
  current user's profile;
- `fenced_patterns`: case-insensitive substrings; any path containing one is
  fenced (default `trident` and `agentworktrees`);
- `forbidden_hosts`: host names or addresses no core tool may contact;
- `allowed_hosts`: local hosts or addresses the owner lets the tools reach.
Every loopback, private, link-local, unspecified, reserved, multicast and
carrier-grade NAT address is refused by rule unless it is in `allowed_hosts`;
a name is resolved and refused when any address it gives is refused or when it
does not resolve (Fence.vetted_addresses).
The project folder itself is never fenced: its own `core/`, `state/` and
`cortex/` are kept from the organism by the membrane, not by this list, and no
granted root may lie in them (Fence.grant_problem).

The wall of the lent tools (core.pores), which run outside the membrane with the
core's rights, is wider and the same for every tool that takes a path or a URL
(Fence.wall_problem, Fence.lent_addresses): the fence above (the Trident folders
and the owner's keys and tokens), the owner's application data where saved
sign-ins live (user_data_folders, found at run time), the Windows system
folders (system_folders, found at run time), the organism's own referee (the project's `core/`,
`state/`, `cortex/` and `backups/`, and its dashboard: any loopback or own address on the dashboard port)
and the forbidden hosts. Everything else on this computer and the internet is
open to them; local addresses follow the owner's lan switch.

Checks are pure over a loaded `Fence`; `is_fenced_path` and
`is_forbidden_host` at module level read the file fresh on every call.
"""

from __future__ import annotations

import ipaddress
import json
import os
import re
import socket
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from core.discover import fixed_drives, top_level_folders
from core.errors import SandboxError

PROJECT_ROOT = Path(__file__).resolve().parent.parent
FENCE_FILE = Path("state") / "fence.json"
HOME_FENCES = (".ssh", ".claude", ".codex")
DEFAULT_PATTERNS = ("trident", "agentworktrees")
LAN_NETWORKS = ("10.0.0.0/8", "172.16.0.0/12", "192.168.0.0/16", "100.64.0.0/10", "169.254.0.0/16")  # also the membrane's LAN wall
SHARED_NETWORK = ipaddress.ip_network("100.64.0.0/10")  # carrier-grade NAT: not is_private in every Python
_SCAN_LIMIT = 20000
SYSTEM_FOLDER_VARIABLES = ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432", "ProgramData")
USER_DATA_VARIABLES = ("APPDATA", "LOCALAPPDATA")
LOCAL_LOW = "LocalLow"  # beside Local; Windows names it in no environment variable
DRIVE_TOP_SYSTEM_ENTRIES = ("Recovery", "Boot", "System Volume Information", "$Recycle.Bin", "pagefile.sys", "hiberfil.sys")
CORTEX_FOLDER = "cortex"  # the cortex tree (P-41): policy code run only in its own containers (core.sandbox)
BACKUPS_FOLDER = "backups"  # the daily backups of the organism (core.runner.daily_backup): host only
REFEREE_FOLDERS = ("core", "state", CORTEX_FOLDER, BACKUPS_FOLDER)  # the organism's own referee and its backups, in the project folder
_DEVICE_PREFIXES = ("\\\\?\\UNC\\", "\\\\.\\UNC\\", "\\??\\UNC\\", "\\\\?\\", "\\\\.\\", "\\??\\")  # upper case, UNC forms first
_DRIVE_PATH = re.compile(r"[A-Za-z]:\\")
_SHORT_NAME = re.compile(r"~\d")  # an 8.3 short name component, like PROGRA~1
_IPV6_LITERAL = ".ipv6-literal.net"  # how a UNC path names an IPv6 address: dashes for colons, s for the zone

Drives = Callable[[], Sequence[Path]]
Resolver = Callable[[str], list[str]]
Address = ipaddress.IPv4Address | ipaddress.IPv6Address


def system_resolver(name: str) -> list[str]:
    """Every address the system resolver gives for name. Raises OSError when it does not resolve."""
    return list(dict.fromkeys(str(info[4][0]) for info in socket.getaddrinfo(name, None)))


def machine_addresses() -> frozenset[str]:
    """Every address of this machine's own interfaces, asked now: Windows resolves its own host name to the
    addresses of all its adapters (the network card, Wi-Fi, VPN and the virtual switches Docker and WSL use).
    Empty when Windows cannot answer; loopback is still known by rule then."""
    try:
        found = socket.getaddrinfo(socket.gethostname(), None)
    except OSError:
        return frozenset()
    return frozenset(_bare_address(str(info[4][0])) for info in found)


def system_folders(environ: Mapping[str, str] | None = None, drives: Drives | None = None) -> tuple[Path, ...]:
    """The Windows system folders, found now: the folders the system names in its environment (SystemRoot, the
    program folders, ProgramData) and the system entries at the top of every fixed drive (recovery, boot,
    System Volume Information, the recycle bin, the page and hibernation files)."""
    values = environ if environ is not None else os.environ
    named = [Path(values[name]) for name in SYSTEM_FOLDER_VARIABLES if values.get(name, "").strip()]
    tops = [drive / entry for drive in (drives or fixed_drives)() for entry in DRIVE_TOP_SYSTEM_ENTRIES]
    return tuple(dict.fromkeys([*named, *tops]))


def user_data_folders(environ: Mapping[str, str] | None = None) -> tuple[Path, ...]:
    """The current user's application data folders, found now from the environment: APPDATA (Roaming),
    LOCALAPPDATA (Local) and LocalLow beside Local. Browsers keep cookies and saved sign-ins there."""
    values = environ if environ is not None else os.environ
    roaming, local = (values.get(name, "").strip() for name in USER_DATA_VARIABLES)
    found = [Path(roaming)] if roaming else []
    if local:
        found += [Path(local), Path(local).parent / LOCAL_LOW]
    return tuple(dict.fromkeys(found))


def _written_form(path: Path | str) -> tuple[str, str]:
    """(path as written with backslashes and its device prefix taken off, \\\\?\\UNC\\ back to \\\\; what follows a
    device prefix when that is neither a drive path nor UNC, else "")."""
    text = str(path).strip().strip('"').replace("/", "\\")
    prefix = next((item for item in _DEVICE_PREFIXES if text.upper().startswith(item)), "")
    rest = text[len(prefix):]
    if prefix.endswith("UNC\\"):
        return "\\\\" + rest, ""
    return rest, rest if prefix and not _DRIVE_PATH.match(rest) else ""


def _unc_host(text: str) -> str | None:
    """The host a \\\\host\\share path names, or None for any other path."""
    parts = text.split("\\")
    return parts[2] if text.startswith("\\\\") and len(parts) > 2 and parts[2] else None


def _administrative_drive(text: str) -> str | None:
    """The drive path an administrative share names (\\\\host\\X$\\rest is rest at the top of drive X), or None."""
    parts = text.split("\\")
    if _unc_host(text) is not None and len(parts) > 3 and len(parts[3]) == 2 and parts[3].endswith("$"):
        return parts[3][0] + ":\\" + "\\".join(parts[4:])
    return None


def _path_forms(path: Path | str) -> list[str]:
    """The comparable forms of path: as written (device prefixes and administrative shares like \\\\host\\C$
    taken back to the drive) and with every link and junction resolved."""
    text, _ = _written_form(path)
    text = _administrative_drive(text) or text
    forms = [_key(text)]
    try:
        forms.append(_key(os.path.realpath(text)))
    except (OSError, ValueError):
        pass
    return list(dict.fromkeys(forms))


class FenceError(SandboxError):
    """A folder overlaps the fence, or state/fence.json is unreadable."""


def _key(path: Path | str) -> str:
    """Comparable form of a path: absolute, normalised, case-folded, no trailing separator."""
    return os.path.normcase(os.path.abspath(os.path.normpath(str(path)))).rstrip("\\/")


def _inside(child: str, parent: str) -> bool:
    return child == parent or child.startswith(parent + os.sep)


def _bare_address(text: str) -> str:
    """An address without its IPv6 zone, the IPv4 address inside a mapped IPv6 one; any other text as it is."""
    try:
        return str(_unwrapped(ipaddress.ip_address(text.strip().strip("[]").split("%")[0])))
    except ValueError:
        return text


def _host_key(host: str) -> str:
    text = host.strip().strip("[]").rstrip(".").lower()
    try:
        return str(ipaddress.ip_address(text))
    except ValueError:
        return text


def _unwrapped(address: Address) -> Address:
    """The IPv4 address inside an IPv4-mapped, 6to4 or Teredo IPv6 address; any other address as it is."""
    if isinstance(address, ipaddress.IPv6Address):
        inner = address.ipv4_mapped or address.sixtofour or (address.teredo[1] if address.teredo else None)
        if inner is not None:
            return inner
    return address


LAN_KINDS = frozenset({"private", "link-local", "carrier-grade NAT"})  # what the owner's lan switch may open


def local_address_kind(text: str) -> str | None:
    """The kind of local address text is (loopback, private, link-local, unspecified, reserved, multicast,
    carrier-grade NAT), or None when it is public. Raises ValueError when text is not an address."""
    address = _unwrapped(ipaddress.ip_address(text))
    kinds = [("loopback", address.is_loopback), ("private", address.is_private), ("link-local", address.is_link_local),
             ("unspecified", address.is_unspecified), ("reserved", address.is_reserved), ("multicast", address.is_multicast),
             ("carrier-grade NAT", address.version == 4 and address in SHARED_NETWORK)]
    return next((name for name, hit in kinds if hit), None)


def _is_this_computer(address: str) -> bool:
    """A loopback or unspecified address (both reach this computer's own services)."""
    try:
        parsed = _unwrapped(ipaddress.ip_address(_bare_address(address)))
    except ValueError:
        return False
    return parsed.is_loopback or parsed.is_unspecified or (parsed.version == 4 and int(parsed) >> 24 == 0)


def _is_address(text: str) -> bool:
    try:
        ipaddress.ip_address(text)
    except ValueError:
        return False
    return True


class HostRefused(SandboxError):
    """A host the organism's tools may not contact: what it is and how the owner can allow it."""


@dataclass(frozen=True)
class Fence:
    """A loaded fence. All checks are pure."""

    project_root: Path
    fenced_roots: tuple[Path, ...]
    fenced_patterns: tuple[str, ...]
    forbidden_hosts: frozenset[str]
    allowed_hosts: frozenset[str] = field(default_factory=frozenset)
    resolver: Resolver = field(default=system_resolver, compare=False, repr=False)
    system_roots: tuple[Path, ...] = ()
    own_addresses: Callable[[], Iterable[str]] = field(default=machine_addresses, compare=False, repr=False)
    user_data_roots: tuple[Path, ...] = ()

    def is_fenced_path(self, path: Path | str) -> bool:
        """True when path (resolved by the caller) lies in a fenced root or matches a fenced pattern."""
        return self._fenced_by(_key(path)) is not None

    def _fenced_by(self, key: str) -> str | None:
        """The fenced root or pattern key falls under, or None (the project folder is never fenced here)."""
        if _inside(key, _key(self.project_root)):
            return None
        root = next((root for root in self.fenced_roots if _inside(key, _key(root))), None)
        if root is not None:
            return str(root)
        pattern = next((pattern for pattern in self.fenced_patterns if pattern.lower() in key), None)
        return f"every folder whose name holds {pattern!r}" if pattern is not None else None

    def wall_problem(self, path: Path | str) -> str | None:
        """Why no lent tool may touch path, or None: the one wall of the lent tools, on the path as written and
        with its links resolved. Closed: the organism's own referee (the project's core/, state/, cortex/ and backups/), the Windows
        system folders, the owner's application data (saved sign-ins) and the fence (the Trident folders, the
        owner's keys and tokens). The rest of the project folder stays open wherever it lies. A spelling that can
        name a folder without its drive letter is refused as written (spelling_problem)."""
        spelling = self.spelling_problem(path)
        if spelling is not None:
            return spelling
        for key in _path_forms(path):
            problem = self._wall_problem_of(key)
            if problem is not None:
                return f"{path} is fenced: it lies in {problem}. Lent tools may use any other folder on this computer."
        return None

    def spelling_problem(self, path: Path | str) -> str | None:
        """Why path, as written, could reach a folder the wall cannot see, or None: a device path that is neither a
        drive path nor UNC (a volume GUID, GLOBALROOT, a device), a share on this computer (any share, since a share
        can stand for any folder), or a short 8.3 name that does not exist yet. Nothing is opened to decide."""
        text, device = _written_form(path)
        if device:
            return (f"{path} is a device path ({device.split(chr(92))[0]}) that names a place without its drive letter. "
                    "Write the path with its drive letter")
        host = _unc_host(text)
        if host is not None and self._is_own_host(host):
            drive = _administrative_drive(text)
            named = f" for {drive}" if drive else ""
            return f"{path} is a share on this computer{named}. Write the path with its drive letter instead"
        if _SHORT_NAME.search(text) and not os.path.lexists(text):
            return (f"{path} holds a short (8.3) name, like PROGRA~1, for something that does not exist yet, so where it "
                    "lands cannot be known. Write the long name")
        return None

    def _is_own_host(self, host: str) -> bool:
        """A UNC host that is this computer: a loopback or unspecified address, localhost, its own name from the
        environment, or one of its own addresses."""
        key = _host_key(host)
        if key.endswith(_IPV6_LITERAL):
            key = _host_key(key[:-len(_IPV6_LITERAL)].replace("-", ":").replace("s", "%"))
        names = {name.lower() for name in ("localhost", os.environ.get("COMPUTERNAME", ""), socket.gethostname()) if name}
        if key in names or key.partition(".")[0] in names:
            return True
        own = {_bare_address(address) for address in self.own_addresses()} if _is_address(_bare_address(key)) else set()
        return _is_this_computer(key) or _bare_address(key) in own

    def _referee_folder(self, key: str) -> Path | None:
        """The project's referee folder (core/, state/, cortex/) key lies in, or None."""
        name = next((name for name in REFEREE_FOLDERS if _inside(key, _key(self.project_root / name))), None)
        return self.project_root / name if name else None

    def _wall_problem_of(self, key: str) -> str | None:
        if _inside(key, _key(self.project_root)):
            folder = self._referee_folder(key)
            return f"{folder}, the organism's own referee" if folder else None
        system = next((root for root in self.system_roots if _inside(key, _key(root))), None)
        if system is not None:
            return f"{system}, a Windows system folder"
        user_data = next((root for root in self.user_data_roots if _inside(key, _key(root))), None)
        if user_data is not None:
            return f"{user_data}, the owner's application data, where browsers and programs keep saved sign-ins, cookies and tokens"
        fenced = self._fenced_by(key)
        return f"{fenced} (state/fence.json: the Trident folders and the owner's keys and tokens)" if fenced else None

    def lent_addresses(self, host: str, port: int, lan: bool, dashboard_port: int) -> list[str]:
        """The addresses a lent tool may reach for host and port. Always refused: the forbidden hosts and the
        organism's own dashboard (a loopback, unspecified or own address on dashboard_port; 0 means none). With
        the owner's lan switch closed, every local address too (vetted_addresses); open, everything else."""
        addresses = self.vetted_addresses(host, False) if not lan else self._listed_addresses(host)
        if dashboard_port and port == dashboard_port:
            own = {_bare_address(address) for address in self.own_addresses()}
            for address in addresses:
                if _is_this_computer(address) or _bare_address(address) in own:
                    raise HostRefused(f"{host}:{port} is the organism's own dashboard ({address} is this computer), which "
                                      "no lent tool may reach: it is part of the referee")
        return addresses

    def _listed_addresses(self, host: str) -> list[str]:
        """host's addresses, refused only when the name or an address is on the owner's forbidden list."""
        key = _host_key(host)
        if key in self.forbidden_hosts:
            raise HostRefused(f"{host} is on the owner's forbidden list (forbidden_hosts in state/fence.json)")
        addresses = [key] if _is_address(key) else self._resolved(host, key)
        listed = next((address for address in addresses if _host_key(address) in self.forbidden_hosts), None)
        if listed is not None:
            raise HostRefused(f"{host} resolves to {listed}, which is on the owner's forbidden list (forbidden_hosts in state/fence.json)")
        return addresses

    def is_forbidden_host(self, host: str) -> bool:
        """True when vetted_addresses refuses host."""
        try:
            self.vetted_addresses(host)
        except HostRefused:
            return True
        return False

    def vetted_addresses(self, host: str, lan: bool = False) -> list[str]:
        """The addresses a tool may connect to for host, every one checked. Connect to one of these, never to the
        name again, so a name that changes its answer between the check and the use cannot slip through. A caller
        that follows redirects must call this again for every hop. Raises HostRefused when host, or any address it
        resolves to, is on the owner's forbidden list, when it does not resolve, or when it gives any local address
        (local_address_kind) the owner did not list in allowed_hosts. lan True (the owner's lan switch) lets
        private, link-local and carrier-grade NAT addresses through; loopback and the rest stay refused."""
        addresses = self._listed_addresses(host)
        if _host_key(host) in self.allowed_hosts:
            return addresses
        for address in addresses:
            kind = None if _host_key(address) in self.allowed_hosts else local_address_kind(_host_key(address))
            if kind is not None and not (lan and kind in LAN_KINDS):
                raise HostRefused(f"{host} is refused: {address} is a {kind} address. Only the owner can allow it, "
                                  "in allowed_hosts in state/fence.json")
        return addresses

    def _resolved(self, host: str, key: str) -> list[str]:
        try:
            addresses = self.resolver(key)
        except OSError as error:
            raise HostRefused(f"{host} does not resolve ({error}), so it cannot be checked and is refused. Check the name") from error
        if not addresses:
            raise HostRefused(f"{host} resolved to no address, so it cannot be checked and is refused. Check the name")
        return addresses

    def grant_problem(self, folder: Path) -> str | None:
        """Why folder must not be granted to the organism, or None when it may be."""
        key = _key(folder)
        if self.is_fenced_path(folder):
            return f"{folder} is inside the fence"
        referee = next(filter(None, map(self._referee_folder, _path_forms(folder))), None)
        if referee is not None:
            return f"{folder} lies in {referee}, the organism's own referee"
        if _inside(_key(self.project_root), key):
            return f"{folder} contains the project itself, including core/ and state/"
        inner = next((root for root in self.fenced_roots if _inside(_key(root), key)), None)
        if inner is not None:
            return f"{folder} contains the fenced root {inner}"
        return self._pattern_problem(folder)

    def _pattern_problem(self, folder: Path) -> str | None:
        if not self.fenced_patterns:
            return None
        for count, current in enumerate(_walk_folders(folder)):
            if count >= _SCAN_LIMIT:
                return f"{folder} holds more than {_SCAN_LIMIT} folders, too many to prove none is fenced"
            if self.is_fenced_path(current):
                return f"{folder} contains the fenced folder {current}"
        return None


def _walk_folders(folder: Path) -> Iterable[Path]:
    """Every folder below folder, not following links or junctions."""
    pending = [folder]
    while pending:
        current = pending.pop()
        try:
            entries = sorted(os.scandir(current), key=lambda entry: entry.name)
        except OSError:
            continue
        for entry in entries:
            if entry.is_dir(follow_symlinks=False) and not entry.is_junction():
                pending.append(Path(entry.path))
                yield Path(entry.path)


def discovered_roots(project_root: Path, patterns: Sequence[str] = DEFAULT_PATTERNS, drives: Drives = fixed_drives,
                     home: Path | None = None) -> list[str]:
    """Every top-level folder of every fixed drive whose name contains a pattern (case-insensitive), except the
    project folder itself, then HOME_FENCES in the user's profile (from the environment)."""
    project = _key(project_root)
    found = [str(folder) for drive in drives() for folder in top_level_folders(drive)
             if any(pattern.lower() in folder.name.lower() for pattern in patterns) and _key(folder) != project]
    profile = home or Path.home()
    return [*found, *(str(profile / name) for name in HOME_FENCES)]


def discover_document(project_root: Path, drives: Drives = fixed_drives, home: Path | None = None) -> dict[str, list[str]]:
    """The fence setup writes when state/fence.json is missing."""
    return {"fenced_roots": discovered_roots(project_root, DEFAULT_PATTERNS, drives, home), "fenced_patterns": list(DEFAULT_PATTERNS),
            "forbidden_hosts": [], "allowed_hosts": []}


def write_default_if_missing(project_root: Path, drives: Drives = fixed_drives, home: Path | None = None) -> None:
    """Create state/fence.json from discovery unless the owner already has one."""
    target = project_root / FENCE_FILE
    if target.exists():
        return
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(discover_document(project_root, drives, home), indent=2) + "\n", encoding="utf-8")


def unfenced_matches(project_root: Path, drives: Drives = fixed_drives, home: Path | None = None) -> list[str]:
    """For doctor: discovered folders that state/fence.json does not list (made after setup, say)."""
    current = load_fence(project_root)
    listed = {_key(root) for root in current.fenced_roots}
    found = discovered_roots(project_root, current.fenced_patterns or DEFAULT_PATTERNS, drives, home)
    return [root for root in found if _key(root) not in listed]


def _string_list(document: dict[str, object], key: str, source: Path, default: Iterable[str] = ()) -> list[str]:
    value = document.get(key, list(default))
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise FenceError(f"{source}: `{key}` must be a list of strings. Fix the file by hand.")
    return value


def _missing_document() -> dict[str, object]:
    """Before setup wrote the file: the patterns (they cover every discovered root) and the profile folders."""
    return {"fenced_roots": [str(Path.home() / name) for name in HOME_FENCES], "fenced_patterns": list(DEFAULT_PATTERNS)}


def load_fence(project_root: Path = PROJECT_ROOT) -> Fence:
    """Read state/fence.json; the patterns and profile folders when it is missing. A corrupt file raises FenceError."""
    source = project_root / FENCE_FILE
    try:
        document = json.loads(source.read_text(encoding="utf-8")) if source.exists() else _missing_document()
    except (OSError, ValueError) as error:
        raise FenceError(f"cannot read {source}: {error}. Fix or delete the file (deleting restores the defaults).") from error
    if not isinstance(document, dict):
        raise FenceError(f"{source} must hold a JSON object. Fix or delete the file.")
    return Fence(
        project_root=project_root,
        fenced_roots=tuple(Path(root) for root in _string_list(document, "fenced_roots", source)),
        fenced_patterns=tuple(_string_list(document, "fenced_patterns", source, DEFAULT_PATTERNS)),
        forbidden_hosts=frozenset(_host_key(host) for host in _string_list(document, "forbidden_hosts", source)),
        allowed_hosts=frozenset(_host_key(host) for host in _string_list(document, "allowed_hosts", source)),
        system_roots=system_folders(),
        user_data_roots=user_data_folders(),
    )


def is_fenced_path(path: Path | str) -> bool:
    """True when the resolved path is fenced, by this project's state/fence.json."""
    return load_fence().is_fenced_path(path)


def is_forbidden_host(host: str) -> bool:
    """True when host is forbidden, by this project's state/fence.json."""
    return load_fence().is_forbidden_host(host)
