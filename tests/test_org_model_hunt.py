"""P-45 Find Servers: the Model card looks for OpenAI-compatible model servers on this computer and on the IPv4 networks
it is connected to (core.model_hunt), only when the owner presses the button.

No test here sends anything beyond 127.0.0.1: the subnet maths runs on given addresses, every hunt gets its own
address list, and the route tests that would hunt look at this computer only.
"""

from __future__ import annotations

import dataclasses
import http.client
import ipaddress
import json
import socket
import threading
import time
import unittest
from unittest import mock

from org_helpers import ScriptedClient, fast_settings, make_project, make_runner, temp_dir
from test_org_dashboard import DashboardCase
from test_org_dashboard_journal import NODE_PAGE_STUB, page_scripts, run_page_scripts
from test_org_model_selector import AnsweringServer, ModelServer, dead_url

from core import model_hunt, winproc
from core.dashboard import FIND_SERVERS_WARNING, render_settings
from core.dashboard_pages import SETTINGS_PAGE
from core.model_hunt import QUICK_SERVERS, HuntPlan, hunt, hunt_ports, networks_to_search, plan_hunt, read_addresses
from core.settings import OPTION_SPECS, Settings, load_settings
from core.tools import SCHEMAS
from core.tuning import Tuning, is_tunable

FIND_OPTIONS = ("find_extra_ports", "find_connect_ms", "find_workers", "find_deadline_s")
QUICK_PORTS = (11434, 1234, 8080, 8000)


def interfaces(*texts: str) -> list[ipaddress.IPv4Interface]:
    return [ipaddress.IPv4Interface(text) for text in texts]


def settings_for(test: unittest.TestCase, **find: object) -> Settings:
    settings = load_settings(make_project(temp_dir(test) / "proj").config_file)
    return dataclasses.replace(settings, find=dataclasses.replace(settings.find, **find))


def port_of(url: str) -> int:
    return int(url.rsplit(":", 1)[1].split("/", 1)[0])


class SubnetTests(unittest.TestCase):
    def test_this_computer_comes_first_then_every_host_of_its_subnet(self) -> None:
        plan = plan_hunt("", interfaces("192.168.1.20/24"))
        self.assertEqual(plan.hosts[0], "127.0.0.1")
        self.assertEqual(plan.hosts[1:3], ("192.168.1.1", "192.168.1.2"))
        self.assertEqual(len(plan.hosts), 1 + 254)
        self.assertNotIn("192.168.1.0", plan.hosts)
        self.assertNotIn("192.168.1.255", plan.hosts)
        self.assertEqual((plan.subnets, plan.notes), (("192.168.1.0/24",), ()))

    def test_a_subnet_wider_than_a_22_is_narrowed_to_the_22_holding_this_computer_and_says_so(self) -> None:
        plan = plan_hunt("", interfaces("10.5.6.7/16"))
        self.assertEqual(plan.subnets, ("10.5.4.0/22",))
        self.assertEqual(len(plan.hosts), 1 + 1022)
        self.assertIn("10.5.6.7", plan.hosts)
        self.assertNotIn("10.5.8.1", plan.hosts)
        self.assertEqual(len(plan.notes), 1)
        for said in ("10.5.0.0/16", "/22", "10.5.4.0/22", "10.5.6.7"):
            self.assertIn(said, plan.notes[0])

    def test_a_22_or_narrower_is_looked_at_whole(self) -> None:
        networks, notes = networks_to_search(interfaces("172.20.113.5/22", "100.100.16.128/32"))
        self.assertEqual([str(network) for network in networks], ["172.20.112.0/22", "100.100.16.128/32"])
        self.assertEqual(notes, [])
        self.assertIn("100.100.16.128", plan_hunt("", interfaces("100.100.16.128/32")).hosts)

    def test_loopback_and_link_local_interfaces_are_skipped(self) -> None:
        plan = plan_hunt("", interfaces("127.0.0.1/8", "169.254.3.4/16"))
        self.assertEqual((plan.hosts, plan.subnets), (("127.0.0.1",), ()))

    def test_two_addresses_on_one_subnet_look_at_it_once(self) -> None:
        plan = plan_hunt("", interfaces("192.168.1.20/24", "192.168.1.30/24"))
        self.assertEqual(plan.subnets, ("192.168.1.0/24",))
        self.assertEqual(len(plan.hosts), len(set(plan.hosts)))

    def test_the_ports_are_the_usual_servers_then_the_owners_each_once(self) -> None:
        self.assertEqual(tuple(port_of(url) for _, url in QUICK_SERVERS), QUICK_PORTS)
        self.assertEqual(hunt_ports(""), QUICK_PORTS)
        self.assertEqual(hunt_ports("9000,8080,70000,0,9000"), (*QUICK_PORTS, 9000))

    def test_this_computers_addresses_are_read_from_windows_now(self) -> None:
        found = read_addresses()
        self.assertTrue(all(isinstance(address, ipaddress.IPv4Interface) for address in found), found)
        self.assertIn(ipaddress.IPv4Interface("127.0.0.1/8"), winproc.ipv4_interfaces())

    def test_without_the_windows_list_the_names_addresses_are_taken_as_24s(self) -> None:
        def fails() -> list[ipaddress.IPv4Interface]:
            raise OSError("Windows could not list them")
        answer = [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("192.168.7.9", 0))]
        with mock.patch.object(model_hunt.socket, "getaddrinfo", return_value=answer), self.assertLogs("organism.model_hunt", "WARNING"):
            self.assertEqual(read_addresses(fails), interfaces("192.168.7.9/24"))
        with mock.patch.object(model_hunt.socket, "getaddrinfo", side_effect=OSError("no name")), self.assertLogs("organism.model_hunt", "WARNING"):
            self.assertEqual(read_addresses(fails), [])


class HuntTests(unittest.TestCase):
    def test_two_model_servers_are_found_and_a_port_that_is_no_model_server_is_left_out(self) -> None:
        first, second = ModelServer(self), ModelServer(self, ({"id": "solo"},))
        web_page = AnsweringServer(self, 404, b"<html>Not Found</html>")
        ports = (port_of(first.base_url), port_of(web_page.base_url), port_of(dead_url()), port_of(second.base_url))
        result = hunt(HuntPlan(("127.0.0.1",), ports), settings_for(self))
        self.assertEqual(result["servers"], [
            {"base_url": first.base_url, "models": ["alpha", "beta", "gamma"]},
            {"base_url": second.base_url, "models": ["solo"]},
        ])
        self.assertEqual(len(web_page.requests), 1, "the web page was asked for a model list once")
        self.assertTrue(result["complete"])
        self.assertEqual(result["scanned"], {"hosts": 1, "ports": list(ports), "probes": 4, "finished": 4})

    def test_each_probe_gets_the_owners_connect_time_and_the_workers_are_bounded(self) -> None:
        seen: list[float] = []
        running, most, lock = [0], [0], threading.Lock()

        def prober(host: str, port: int, timeout_s: float) -> bool:
            with lock:
                seen.append(timeout_s)
                running[0] += 1
                most[0] = max(most[0], running[0])
            time.sleep(0.02)
            with lock:
                running[0] -= 1
            return False
        plan = HuntPlan(tuple(f"10.0.0.{index}" for index in range(1, 41)), (1,))
        result = hunt(plan, settings_for(self, connect_ms=250, workers=4), prober=prober)
        self.assertEqual(set(seen), {0.25})
        self.assertLessEqual(most[0], 4)
        self.assertEqual((result["servers"], result["complete"]), ([], True))

    def test_the_deadline_ends_the_hunt_with_what_was_found_and_complete_false(self) -> None:
        release = threading.Event()
        self.addCleanup(release.set)
        server = ModelServer(self)
        port = port_of(server.base_url)

        def prober(host: str, port_asked: int, timeout_s: float) -> bool:
            if host == "127.0.0.1":
                return True
            release.wait(30)
            return False
        plan = HuntPlan(("127.0.0.1", "10.0.0.1", "10.0.0.2"), (port,))
        started = time.monotonic()
        result = hunt(plan, settings_for(self, deadline_s=1.0, workers=3), prober=prober)
        self.assertLess(time.monotonic() - started, 5)
        self.assertFalse(result["complete"])
        self.assertEqual(result["servers"], [{"base_url": server.base_url, "models": ["alpha", "beta", "gamma"]}])
        self.assertEqual(result["scanned"]["finished"], 1)


class OwnerOnlyTests(unittest.TestCase):
    def test_the_find_options_are_the_owners_in_the_mind_group(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        paths.state.mkdir()
        settings = fast_settings(paths)
        tuning = Tuning(paths, lambda: settings)
        for name in FIND_OPTIONS:
            with self.subTest(name=name):
                self.assertEqual(OPTION_SPECS[name].group, "Mind")
                self.assertFalse(is_tunable(name))
                for who in ("organism", "driver", "cortex"):
                    self.assertTrue(tuning.apply(name, 1, "look around", who).startswith("REFUSED"))
        find = load_settings(paths.config_file).find
        self.assertEqual((find.extra_ports, find.connect_ms, find.workers), ("", 300, 128))
        for name in ("find_connect_ms", "find_workers"):
            self.assertIn("starting value", OPTION_SPECS[name].meaning)

    def test_the_organism_has_no_tool_for_it(self) -> None:
        offered = json.dumps(SCHEMAS)
        for words in ("find_servers", "model_hunt", "Find Servers"):
            self.assertNotIn(words, offered)


class FindServersRouteTests(DashboardCase):
    def raw_post(self, headers: dict[str, str]) -> tuple[int, bytes]:
        connection = http.client.HTTPConnection("127.0.0.1", self.board.port, timeout=10)
        connection.request("POST", "/api/find_servers", body=b"{}", headers={"Host": f"127.0.0.1:{self.board.port}",
                                                                             "Content-Type": "application/json", **headers})
        response = connection.getresponse()
        answer = response.status, response.read()
        connection.close()
        return answer

    def test_a_visitor_without_the_owner_cookie_gets_403_and_nothing_is_looked_for(self) -> None:
        with mock.patch.object(model_hunt, "hunt") as hunted:
            status, data = self.raw_post({"Origin": f"http://127.0.0.1:{self.board.port}", "X-Organism-Token": self.board.token})
        self.assertEqual(status, 403)
        self.assertNotIn(b"servers", data)
        hunted.assert_not_called()

    def test_the_owner_without_the_post_token_is_refused(self) -> None:
        from core.owner_key import OWNER_COOKIE
        with mock.patch.object(model_hunt, "hunt") as hunted:
            status, data = self.raw_post({"Origin": f"http://127.0.0.1:{self.board.port}",
                                          "Cookie": f"{OWNER_COOKIE}={self.board.owner_key}"})
        self.assertEqual(status, 403)
        self.assertIn(b"X-Organism-Token", data)
        hunted.assert_not_called()

    def test_a_second_press_while_one_hunt_runs_gets_409(self) -> None:
        self.assertTrue(self.board.hunting.acquire(blocking=False))
        try:
            with mock.patch.object(model_hunt, "hunt") as hunted:
                status, data = self.request("POST", "/api/find_servers", {})
        finally:
            self.board.hunting.release()
        self.assertEqual(status, 409)
        self.assertIn("already looking", json.loads(data)["error"])
        hunted.assert_not_called()

    def test_the_owner_gets_what_was_found_on_this_computer(self) -> None:
        with mock.patch.object(model_hunt, "read_addresses", return_value=[]):
            status, data = self.request("POST", "/api/find_servers", {})
        self.assertEqual(status, 200, data)
        answer = json.loads(data)
        self.assertEqual((answer["subnets"], answer["notes"], answer["complete"]), ([], [], True))
        self.assertEqual(answer["scanned"]["hosts"], 1)
        self.assertTrue(all(server["base_url"].startswith("http://127.0.0.1:") for server in answer["servers"]), answer)
        self.assertFalse(self.board.hunting.locked(), "the hunt lets go when it ends")

    def test_there_is_no_get_route(self) -> None:
        with mock.patch.object(model_hunt, "hunt") as hunted:
            status, _ = self.request("GET", "/api/find_servers")
        self.assertEqual(status, 404)
        hunted.assert_not_called()


class FindServersCardTests(unittest.TestCase):
    def test_the_model_card_holds_the_button_and_says_where_it_looks(self) -> None:
        page = render_settings(make_runner(self, ScriptedClient()).org)
        card = page[page.index('id="model-card"'):page.index("Save Model")]
        self.assertIn('onclick="findServers()">Find Servers</button>', card)
        self.assertEqual(FIND_SERVERS_WARNING, "Looks on this computer and on the network it is connected to. "
                                               "Press it only on a network you may look around on.")
        self.assertIn(FIND_SERVERS_WARNING, card)
        self.assertIn('id="servers-found"', card)

    def test_the_page_never_writes_server_text_as_markup(self) -> None:
        self.assertNotIn("innerHTML", SETTINGS_PAGE)
        self.assertNotIn("insertAdjacentHTML", SETTINGS_PAGE)


FIND_CASES = r"""
const textOf = node => String(node.textContent || '') + (node.children || []).map(textOf).join('');
async function findServersCase() {
  const found = {servers: [{base_url: 'http://127.0.0.1:11434/v1', models: ['alpha', 'beta']},
    {base_url: 'http://10.0.0.9:8000/v1', models: ['<img src=x onerror=alert(1)>']}],
    complete: false, subnets: ['10.0.0.0/22'], notes: ['10.0.0.0/16 is wider than /22, so only 10.0.0.0/22 was looked at'],
    scanned: {hosts: 1023, ports: [11434, 1234, 8080, 8000], probes: 4092, finished: 900}};
  const page = openPage(payload.settings, path => {
    if (path === '/api/find_servers') return [200, found];
    if (path.startsWith('/api/models?base_url=')) return [200, {base_url: 'http://10.0.0.9:8000/v1', current: '', in_use: null, models: [{id: 'solo', context_window: null}]}];
    return [200, {}];
  });
  await settle();
  page.run('findServers()');
  await settle();
  const posted = page.sent.filter(item => item.path === '/api/find_servers');
  assert.strictEqual(posted.length, 1);
  assert.strictEqual(posted[0].options.method, 'POST', 'it is a POST carrying the token');
  assert.ok('X-Organism-Token' in posted[0].options.headers);
  const rows = page.byId('servers-found').children;
  assert.strictEqual(rows.length, 2);
  assert.strictEqual(textOf(rows[0]), 'http://127.0.0.1:11434/v12 models');
  assert.strictEqual(textOf(rows[1]), 'http://10.0.0.9:8000/v11 model');
  const note = page.byId('servers-note');
  assert.strictEqual(note.hidden, false);
  for (const words of ['2 model servers found on 1023 addresses', 'time ran out', 'wider than /22']) assert.ok(note.textContent.includes(words), note.textContent);
  assert.strictEqual(page.byId('find-servers').disabled, false, 'the button works again after the hunt');
  rows[1].listeners.click();
  await settle();
  assert.strictEqual(page.byId('model-base-url').value, 'http://10.0.0.9:8000/v1', 'a row fills the address in');
  assert.ok(page.log.includes('/api/models?base_url=' + encodeURIComponent('http://10.0.0.9:8000/v1')), page.log.join(' '));
  assert.deepStrictEqual(page.byId('model-name').children.map(option => option.value), ['', 'solo'], 'and lists its models');
  found.servers = [];
  found.complete = true;
  found.notes = [];
  page.run('findServers()');
  await settle();
  assert.strictEqual(page.byId('servers-found').children.length, 0);
  assert.ok(note.textContent.startsWith('0 model servers found'), note.textContent);
  assert.ok(!note.textContent.includes('time ran out'), note.textContent);
}
async function busyCase() {
  const page = openPage(payload.settings, path => (path === '/api/find_servers' ? [409, {error: 'Find Servers is already looking. Wait for it to finish, then press it again.'}] : [200, {}]));
  await settle();
  page.run('findServers()');
  await settle();
  assert.ok(page.byId('servers-note').textContent.includes('already looking'), page.byId('servers-note').textContent);
  assert.strictEqual(page.byId('find-servers').disabled, false);
}
(async () => { await findServersCase(); await busyCase(); console.log('ok'); })().catch(error => { console.error(error && error.stack || error); process.exit(1); });
"""


class FindServersScriptTests(unittest.TestCase):
    """The Settings page script runs against a stubbed page in node; skips where node is not installed."""

    def test_find_servers_lists_rows_and_a_row_fills_the_address_and_lists_its_models(self) -> None:
        run_page_scripts(self, NODE_PAGE_STUB + FIND_CASES, {"settings": page_scripts(SETTINGS_PAGE)})


if __name__ == "__main__":
    unittest.main()
