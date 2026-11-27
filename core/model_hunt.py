"""Find Servers (P-45): look for OpenAI-compatible model servers on this computer and on the IPv4 networks it is
connected to, for the owner's Model card. Only the dashboard's owner POST route calls it, and only when the owner
presses the button: the organism has no tool, no option it may tune and no GET route to it.

- Where: 127.0.0.1 first, then every host address of each IPv4 subnet this computer is on, read at call time
  (core.winproc.ipv4_interfaces; else the addresses of this computer's own name, each taken as a /24). Loopback and
  link-local interfaces are skipped. A subnet wider than /22 is narrowed to the /22 holding this computer's own
  address, and the result says so.
- Which ports: those of QUICK_SERVERS, the usual local servers at their default addresses, and the owner's
  find_extra_ports.
- How: one TCP connect per address and port within find_connect_ms, find_workers at once. Each port that accepts
  is asked for its model list once (core.llm.list_models); only one that answers with a model list is kept.
  find_deadline_s ends the hunt: what was found by then is returned with complete false.
"""

from __future__ import annotations

import concurrent.futures
import dataclasses
import ipaddress
import logging
import socket
import time
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from urllib.parse import urlsplit

from core import winproc
from core.errors import ModelRequestError
from core.llm import ServedModel, list_models
from core.netio import LOOPBACK, port_list, tcp_open
from core.settings import ModelSettings, Settings

log = logging.getLogger("organism.model_hunt")

# The usual local model servers at their own default addresses: the Settings page fills the address in with one press,
# and Find Servers looks at their ports.
QUICK_SERVERS = (("Ollama", "http://127.0.0.1:11434/v1"), ("LM Studio", "http://127.0.0.1:1234/v1"),
                 ("llama.cpp", "http://127.0.0.1:8080/v1"), ("vLLM", "http://127.0.0.1:8000/v1"))
WIDEST_PREFIX = 22  # a wider subnet is narrowed to the /22 holding this computer's own address
ASSUMED_PREFIX = 24  # the prefix taken for an address found only through this computer's name
HIGHEST_PORT = 65535

Prober = Callable[[str, int, float], bool]  # address, port, seconds: whether it accepts a TCP connection
Lister = Callable[[str, ModelSettings], list[ServedModel]]  # core.llm.list_models
AddressReader = Callable[[], list[ipaddress.IPv4Interface]]


@dataclass(frozen=True)
class HuntPlan:
    """What one hunt looks at: the addresses in order (127.0.0.1 first), the ports, the subnets and why any was
    narrowed."""

    hosts: tuple[str, ...]
    ports: tuple[int, ...]
    subnets: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()


def hunt_ports(extra_ports: str) -> tuple[int, ...]:
    """The ports of QUICK_SERVERS, then the owner's extra ports, each once; a port above HIGHEST_PORT or 0 is left
    out."""
    quick = [urlsplit(url).port for _, url in QUICK_SERVERS]
    ports = [port for port in [*quick, *port_list(extra_ports)] if port and 0 < port <= HIGHEST_PORT]
    return tuple(dict.fromkeys(ports))


def _named_addresses() -> list[ipaddress.IPv4Interface]:
    """The IPv4 addresses this computer's own name resolves to, each taken as a /ASSUMED_PREFIX."""
    try:
        found = socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET)
    except OSError as error:
        log.warning("this computer's name does not resolve to an address (%s): Find Servers looks at 127.0.0.1 only", error)
        return []
    return [ipaddress.IPv4Interface(f"{entry[4][0]}/{ASSUMED_PREFIX}") for entry in found]


def read_addresses(reader: AddressReader = winproc.ipv4_interfaces) -> list[ipaddress.IPv4Interface]:
    """This computer's IPv4 addresses with their prefix lengths, read now; when Windows cannot list them, the
    addresses of this computer's own name with an assumed /24."""
    try:
        return reader()
    except OSError as error:
        log.warning("%s Find Servers uses the addresses of this computer's name instead, each as a /%d",
                    error, ASSUMED_PREFIX)
        return _named_addresses()


def _searched(interface: ipaddress.IPv4Interface) -> tuple[ipaddress.IPv4Network, str]:
    """The subnet to look at for one address, and a note when it had to be narrowed to WIDEST_PREFIX."""
    if interface.network.prefixlen >= WIDEST_PREFIX:
        return interface.network, ""
    narrowed = ipaddress.IPv4Interface(f"{interface.ip}/{WIDEST_PREFIX}").network
    return narrowed, (f"{interface.network} is wider than /{WIDEST_PREFIX}, so only {narrowed}, the part holding "
                      f"this computer's address {interface.ip}, was looked at")


def networks_to_search(interfaces: Iterable[ipaddress.IPv4Interface]) -> tuple[list[ipaddress.IPv4Network], list[str]]:
    """The subnets to look at, each once, loopback and link-local ones left out, and a note for each one narrowed."""
    networks: list[ipaddress.IPv4Network] = []
    notes: list[str] = []
    for interface in interfaces:
        if interface.ip.is_loopback or interface.ip.is_link_local:
            continue
        network, note = _searched(interface)
        if network not in networks:
            networks.append(network)
            notes += [note] if note else []
    return networks, notes


def plan_hunt(extra_ports: str, interfaces: Iterable[ipaddress.IPv4Interface]) -> HuntPlan:
    """127.0.0.1, then every host address of each subnet to look at, each once, on the hunt's ports."""
    networks, notes = networks_to_search(interfaces)
    hosts = [LOOPBACK, *(str(host) for network in networks for host in network.hosts())]
    return HuntPlan(tuple(dict.fromkeys(hosts)), hunt_ports(extra_ports), tuple(map(str, networks)), tuple(notes))


@dataclass(frozen=True)
class _Looker:
    """How one hunt looks at an address and port: the connect time, the model settings its list request uses, and
    the prober and lister (injectable for tests)."""

    connect_s: float
    model: ModelSettings
    prober: Prober
    lister: Lister

    def look(self, host: str, port: int) -> dict[str, object] | None:
        """The model server at host and port with the ids it offers, or None: nothing accepts there, or what
        accepts does not answer with a model list."""
        if not self.prober(host, port, self.connect_s):
            return None
        base_url = f"http://{host}:{port}/v1"
        try:
            models = self.lister(base_url, self.model)
        except (ModelRequestError, OSError):
            return None
        return {"base_url": base_url, "models": [served.id for served in models]}


def hunt(plan: HuntPlan, settings: Settings, *, prober: Prober = tcp_open, lister: Lister = list_models) -> dict[str, object]:
    """Look at every address and port of plan within the owner's find settings. servers lists, in plan order, each
    that answered with a model list; complete is false when find_deadline_s ended the hunt first."""
    find = settings.find
    probes = [(host, port) for host in plan.hosts for port in plan.ports]
    model = dataclasses.replace(settings.model, connect_timeout_s=min(settings.model.connect_timeout_s, find.deadline_s))
    looker = _Looker(find.connect_ms / 1000, model, prober, lister)
    pool = concurrent.futures.ThreadPoolExecutor(max_workers=find.workers, thread_name_prefix="find-servers")
    try:
        futures = [pool.submit(looker.look, host, port) for host, port in probes]
        done, _ = concurrent.futures.wait(futures, timeout=find.deadline_s)
    finally:
        pool.shutdown(wait=False, cancel_futures=True)
    servers = [result for future in futures if future in done and (result := future.result()) is not None]
    return {
        "servers": servers, "complete": len(done) == len(futures), "subnets": list(plan.subnets), "notes": list(plan.notes),
        "scanned": {"hosts": len(plan.hosts), "ports": list(plan.ports), "probes": len(probes), "finished": len(done)},
    }


def find_servers(settings: Settings) -> dict[str, object]:
    """The hunt the owner's Find Servers button runs: this computer's addresses read now, then hunt."""
    started = time.monotonic()
    result = hunt(plan_hunt(settings.find.extra_ports, read_addresses()), settings)
    log.info("Find Servers looked at %s in %.1f s and found %d model servers", result["scanned"],
             time.monotonic() - started, len(result["servers"]))  # type: ignore[arg-type]
    return result
