"""P-45: the model selector. The owner names the model the server should run (model_name, "" for the first model the
server offers), the client sends that name and reads that entry's context window, the dashboard lists a server's
models (/api/models) and the Settings page holds one Model card for the address and the model.

Every server here is a local 127.0.0.1 test server started by the test itself.
"""

from __future__ import annotations

import dataclasses
import http.client
import json
import re
import socket
import time
import unittest
import urllib.parse
from types import SimpleNamespace

from org_helpers import ScriptedClient, fast_settings, make_project, make_runner, temp_dir
from test_org_dashboard import DashboardCase
from test_org_dashboard_journal import NODE_PAGE_STUB, page_scripts, run_page_scripts
from test_org_wakefix_session import http_response, start_server

from core.alarms import MindReach
from core.dashboard import QUICK_SERVERS, render_settings
from core.dashboard_pages import PAGE, SETTINGS_PAGE
from core.errors import ModelRequestError, OptionError
from core.llm import OpenAIChatClient, list_models
from core.referee import JsonlLog
from core.settings import OPTION_SPECS, ModelSettings, load_settings, read_options, validate_options, write_options
from core.speed import SpeedMeter
from core.tuning import Tuning, is_tunable

MODEL_IDS = ("qwen2.5-coder:32b", "hf.co/org/name-GGUF:Q4_K_M", "org/name", "")
BAD_MODEL_IDS = ("two words", "tab\there", "line\nbreak", "nul\x00byte", "line separator", "x" * 201)
THREE = ({"id": "alpha", "max_model_len": 4096}, {"id": "beta", "max_model_len": 8192}, {"id": "gamma"})
FAST_MODEL = {"backoff_initial_s": 0.05, "backoff_cap_s": 0.1, "connect_timeout_s": 2.0, "call_timeout_s": 5.0,
              "call_deadline_s": 5.0}


class ModelServer:
    """A raw OpenAI-compatible server on 127.0.0.1 offering the given /v1/models entries; it keeps every chat body."""

    def __init__(self, test: unittest.TestCase, models: tuple[dict[str, object], ...] = THREE) -> None:
        self.models = models
        self.chats: list[dict[str, object]] = []
        self.lists = 0
        self.server = start_server(test, self.respond)

    @property
    def base_url(self) -> str:
        return self.server.url + "/v1"

    def respond(self, sock: socket.socket, request: bytes) -> None:
        if request.startswith(b"GET /v1/models"):
            self.lists += 1
            sock.sendall(http_response(200, json.dumps({"object": "list", "data": list(self.models)}).encode()))
            return
        head, _, body = request.partition(b"\r\n\r\n")
        length = next(int(line.split(b":", 1)[1]) for line in head.split(b"\r\n") if line.lower().startswith(b"content-length:"))
        while len(body) < length:
            body += sock.recv(65536)
        self.chats.append(json.loads(body))
        reply = {"choices": [{"message": {"content": "hello"}}], "usage": {"prompt_tokens": 5, "completion_tokens": 1}}
        sock.sendall(http_response(200, json.dumps(reply).encode()))


def model_settings(test: unittest.TestCase, base_url: str, **model: object) -> ModelSettings:
    settings = load_settings(make_project(temp_dir(test) / "proj").config_file)
    return dataclasses.replace(settings.model, base_url=base_url, **(FAST_MODEL | model))


def client_for(test: unittest.TestCase, server: ModelServer, **model: object) -> OpenAIChatClient:
    return OpenAIChatClient(model_settings(test, server.base_url, **model), lambda: False, gauge=lambda: None)


def say_hi(client: OpenAIChatClient) -> None:
    client.complete([{"role": "user", "content": "hi"}], None)


class ModelNameOptionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.paths = make_project(temp_dir(self) / "proj")

    def test_the_default_is_the_first_model_the_server_offers(self) -> None:
        self.assertEqual(load_settings(self.paths.config_file).model.name, "")

    def test_the_default_server_is_ollama_on_this_computer(self) -> None:
        settings = load_settings(self.paths.config_file)
        self.assertEqual(settings.model.base_url, "http://127.0.0.1:11434/v1")
        self.assertEqual(settings.model.metrics_url, "http://127.0.0.1:11434/metrics")
        self.assertIn(("Ollama", settings.model.base_url), QUICK_SERVERS)

    def test_it_sits_beside_the_server_address(self) -> None:
        spec, address = OPTION_SPECS["model_name"], OPTION_SPECS["base_url"]
        self.assertEqual((spec.section, spec.key, spec.group), ("model", "name", address.group))
        self.assertFalse(spec.restart)

    def test_model_ids_as_servers_name_them_are_accepted(self) -> None:
        for name in MODEL_IDS:
            self.assertEqual(validate_options({"model_name": name})["model_name"], name)
        self.assertEqual(validate_options({"model_name": "y" * 200})["model_name"], "y" * 200)

    def test_whitespace_control_characters_and_long_names_are_refused(self) -> None:
        for bad in BAD_MODEL_IDS:
            with self.assertRaises(OptionError, msg=repr(bad)) as caught:
                validate_options({"model_name": bad})
            self.assertIn("model_name", str(caught.exception))
            self.assertIn("200 characters", str(caught.exception))

    def test_neither_the_organism_nor_the_driver_may_set_it(self) -> None:
        self.paths.state.mkdir()
        settings = fast_settings(self.paths)
        tuning = Tuning(self.paths, lambda: settings)
        self.assertFalse(is_tunable("model_name"))
        for who in ("organism", "driver"):
            message = tuning.apply("model_name", "other-model", "a bigger mind", who)
            self.assertTrue(message.startswith("REFUSED"), message)
            self.assertIn("the owner's", message)
        self.assertNotIn("model_name", read_options(self.paths.options))


class ClientModelNameTests(unittest.TestCase):
    def test_a_named_model_is_asked_for_and_its_own_window_is_read(self) -> None:
        server = ModelServer(self)
        client = client_for(self, server, name="beta")
        say_hi(client)
        self.assertEqual(server.chats[-1]["model"], "beta")
        self.assertEqual((client.discovered_model, client.context_window), ("beta", 8192))
        self.assertEqual(client.model_id(), "beta")

    def test_a_named_model_without_a_window_reports_none(self) -> None:
        client = client_for(self, ModelServer(self), name="gamma")
        say_hi(client)
        self.assertEqual((client.discovered_model, client.context_window), ("gamma", None))

    def test_no_name_takes_the_first_model_the_server_offers(self) -> None:
        server = ModelServer(self)
        client = client_for(self, server, name="")
        say_hi(client)
        self.assertEqual(server.chats[-1]["model"], "alpha")
        self.assertEqual(client.context_window, 4096)

    def test_a_name_the_server_does_not_offer_says_which_it_does(self) -> None:
        server = ModelServer(self)
        client = client_for(self, server, name="delta")
        with self.assertRaises(ModelRequestError) as caught:
            say_hi(client)
        message = str(caught.exception)
        for said in ("delta", "alpha, beta, gamma", server.base_url, "Settings"):
            self.assertIn(said, message)
        self.assertEqual(server.chats, [], "no chat goes to a model the server does not offer")

    def test_a_server_that_lists_no_model_points_to_the_model_card(self) -> None:
        server = ModelServer(self, ())
        with self.assertRaises(ModelRequestError) as caught:
            say_hi(client_for(self, server))
        message = str(caught.exception)
        for said in (server.base_url, "lists no model", "Settings, Model"):
            self.assertIn(said, message)
        self.assertNotIn("model.base_url", message)

    def test_a_long_list_of_offered_names_is_cut(self) -> None:
        many = tuple({"id": f"model-{index:02d}"} for index in range(60))
        with self.assertRaises(ModelRequestError) as caught:
            say_hi(client_for(self, ModelServer(self, many), name="delta"))
        message = str(caught.exception)
        self.assertIn("model-00", message)
        self.assertNotIn("model-59", message)
        self.assertIn("more", message)

    def test_a_changed_name_alone_reaches_the_client_before_the_next_wake(self) -> None:
        runner = make_runner(self, ScriptedClient())
        made: list[ModelSettings] = []
        runner._client_factory = lambda model, stop: made.append(model) or ScriptedClient()
        write_options(runner.paths.options, {"model_name": "beta"})
        runner.refresh_settings()
        self.assertEqual([model.name for model in made], ["beta"])
        self.assertEqual(runner.org.settings.model.name, "beta")
        runner.refresh_settings()
        self.assertEqual(len(made), 1, "an unchanged name makes no new client")


def dead_url() -> str:
    """The address of a port nothing listens on."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    return f"http://127.0.0.1:{port}/v1"


class AnsweringServer:
    """A raw server that answers every request with one fixed status and body, and counts the requests."""

    def __init__(self, test: unittest.TestCase, status: int, body: bytes, extra_head: bytes = b"") -> None:
        self.requests: list[bytes] = []
        self.answer = http_response(status, body).replace(b"\r\n\r\n", b"\r\n" + extra_head + b"\r\n", 1) if extra_head else http_response(status, body)
        self.server = start_server(test, self.respond)

    @property
    def base_url(self) -> str:
        return self.server.url + "/v1"

    def respond(self, sock: socket.socket, request: bytes) -> None:
        self.requests.append(request)
        sock.sendall(self.answer)


class SilentServer:
    """A raw server that takes every request and never answers, until the test ends."""

    def __init__(self, test: unittest.TestCase) -> None:
        self.server = start_server(test, lambda sock, request: self.server.stopping.wait(30))

    @property
    def base_url(self) -> str:
        return self.server.url + "/v1"


class ListModelsTests(unittest.TestCase):
    def settings(self, **model: object) -> ModelSettings:
        return model_settings(self, "http://127.0.0.1:1/v1", **model)

    def test_every_model_comes_with_its_window_or_none(self) -> None:
        server = ModelServer(self)
        found = list_models(server.base_url, self.settings())
        self.assertEqual([(model.id, model.context_window) for model in found], [("alpha", 4096), ("beta", 8192), ("gamma", None)])
        self.assertEqual(found[1].as_dict(), {"id": "beta", "context_window": 8192})

    def test_a_trailing_slash_on_the_address_is_fine(self) -> None:
        server = ModelServer(self)
        self.assertEqual(len(list_models(server.base_url + "/", self.settings())), 3)

    def test_a_dead_port_says_the_server_does_not_answer_and_what_to_do(self) -> None:
        url = dead_url()
        with self.assertRaises(ModelRequestError) as caught:
            list_models(url, self.settings())
        message = str(caught.exception)
        for said in (url, "does not answer", "running", "address"):
            self.assertIn(said, message)

    def test_a_server_that_does_not_speak_the_protocol_is_named_so(self) -> None:
        for status, body in ((404, b"<html>Not Found</html>"), (200, b"<html>a web page</html>"), (200, b'{"models": []}'),
                             (500, b"broken")):
            server = AnsweringServer(self, status, body)
            with self.assertRaises(ModelRequestError, msg=body) as caught:
                list_models(server.base_url, self.settings())
            self.assertIn("OpenAI-compatible", str(caught.exception))
            self.assertIn("/v1", str(caught.exception))
            self.assertEqual(len(server.requests), 1, "one request, no retry")

    def test_a_redirect_is_never_followed(self) -> None:
        elsewhere = ModelServer(self)
        server = AnsweringServer(self, 302, b"", b"Location: " + elsewhere.base_url.encode() + b"/models")
        with self.assertRaises(ModelRequestError) as caught:
            list_models(server.base_url, self.settings())
        self.assertIn("302", str(caught.exception))
        self.assertEqual(elsewhere.lists, 0)

    def test_a_silent_server_is_given_up_on_within_the_model_settings_times(self) -> None:
        server = SilentServer(self)
        started = time.monotonic()
        with self.assertRaises(ModelRequestError) as caught:
            list_models(server.base_url, self.settings(connect_timeout_s=0.5))
        self.assertLess(time.monotonic() - started, 3.0)
        self.assertIn("does not answer", str(caught.exception))

    def test_only_plain_http_addresses_are_asked(self) -> None:
        with self.assertRaises(ModelRequestError):
            list_models("https://127.0.0.1:1/v1", self.settings())


class ModelsRouteTests(DashboardCase):
    def models(self, query: str = "") -> tuple[int, dict[str, object]]:
        status, data = self.request("GET", "/api/models" + query)
        return status, json.loads(data)

    def test_the_owner_gets_the_servers_models_and_what_is_configured(self) -> None:
        server = ModelServer(self)
        self.org.client = SimpleNamespace(discovered_model="alpha")
        write_options(self.org.paths.options, {"model_name": "beta"})
        status, answer = self.models("?base_url=" + urllib.parse.quote(server.base_url, safe=""))
        self.assertEqual(status, 200, answer)
        self.assertEqual(answer, {
            "base_url": server.base_url, "current": "beta", "in_use": "alpha",
            "models": [{"id": "alpha", "context_window": 4096}, {"id": "beta", "context_window": 8192}, {"id": "gamma", "context_window": None}],
        })

    def test_without_an_address_the_current_setting_is_asked(self) -> None:
        server = ModelServer(self)
        self.org.settings = dataclasses.replace(self.org.settings, model=dataclasses.replace(self.org.settings.model, base_url=server.base_url))
        status, answer = self.models()
        self.assertEqual(status, 200, answer)
        self.assertEqual((answer["base_url"], answer["current"], answer["in_use"]), (server.base_url, "", None))
        self.assertEqual(len(answer["models"]), 3)
        self.assertEqual(server.lists, 1)

    def test_a_visitor_without_the_owner_cookie_is_refused_and_nothing_is_asked(self) -> None:
        server = ModelServer(self)
        connection = http.client.HTTPConnection("127.0.0.1", self.board.port, timeout=10)
        connection.request("GET", "/api/models?base_url=" + urllib.parse.quote(server.base_url, safe=""),
                           headers={"Host": f"127.0.0.1:{self.board.port}"})
        response = connection.getresponse()
        self.assertEqual(response.status, 403)
        self.assertNotIn(b"models", response.read())
        connection.close()
        self.assertEqual(server.lists, 0)

    def test_a_bad_address_is_refused_with_how_to_write_one(self) -> None:
        for bad in ("file:///c:/x", "http://127.0.0.1:1/v2", "https://127.0.0.1:1/v1", "http://user@127.0.0.1:1/v1", ""):
            status, answer = self.models("?base_url=" + urllib.parse.quote(bad, safe=""))
            self.assertEqual(status, 400, bad)
            self.assertIn("http://host:port/v1", answer["error"])
            self.assertIn("try again", answer["error"])

    def test_a_dead_port_is_a_502_that_says_what_to_do(self) -> None:
        url = dead_url()
        status, answer = self.models("?base_url=" + urllib.parse.quote(url, safe=""))
        self.assertEqual(status, 502)
        for said in (url, "does not answer", "running"):
            self.assertIn(said, answer["error"])


class ReasoningEffortOffTests(unittest.TestCase):
    def test_off_is_a_choice_and_the_default_stays(self) -> None:
        self.assertEqual(validate_options({"reasoning_effort": "off"})["reasoning_effort"], "off")
        self.assertIn("off", OPTION_SPECS["reasoning_effort"].choices)
        self.assertEqual(load_settings(make_project(temp_dir(self) / "proj").config_file).model.reasoning_effort, "high")

    def test_off_sends_no_template_field_and_the_others_still_do(self) -> None:
        server = ModelServer(self)
        say_hi(client_for(self, server, reasoning_effort="off"))
        self.assertNotIn("chat_template_kwargs", server.chats[-1])
        say_hi(client_for(self, server, reasoning_effort="max"))
        self.assertEqual(server.chats[-1]["chat_template_kwargs"], {"reasoning_effort": "max"})

    def test_whether_the_field_is_sent_at_all_stays_the_owners(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        paths.state.mkdir()
        settings = fast_settings(paths)
        tuning = Tuning(paths, lambda: settings)
        message = tuning.apply("reasoning_effort", "off", "think less", "organism")
        self.assertTrue(message.startswith("REFUSED"), message)
        self.assertIn("owner", message)
        self.assertIn("set from", tuning.apply("reasoning_effort", "max", "think harder", "driver"))
        settings = dataclasses.replace(settings, model=dataclasses.replace(settings.model, reasoning_effort="off"))
        message = tuning.apply("reasoning_effort", "high", "think again", "driver")
        self.assertTrue(message.startswith("REFUSED"), message)

    def test_off_saved_by_the_owner_and_not_yet_in_force_is_kept(self) -> None:
        paths = make_project(temp_dir(self) / "proj")
        paths.state.mkdir()
        settings = fast_settings(paths)
        self.assertEqual(settings.model.reasoning_effort, "high")
        write_options(paths.options, {"reasoning_effort": "off"})
        message = Tuning(paths, lambda: settings).apply("reasoning_effort", "max", "think harder", "driver")
        self.assertTrue(message.startswith("REFUSED"), message)
        self.assertEqual(read_options(paths.options)["reasoning_effort"], "off")


class ContextTokensTests(unittest.TestCase):
    def test_the_default_is_what_the_server_reports_and_the_range_is_generous(self) -> None:
        self.assertEqual(load_settings(make_project(temp_dir(self) / "proj").config_file).model.context_tokens, 0)
        spec = OPTION_SPECS["context_tokens"]
        self.assertEqual((spec.section, spec.key, spec.low), ("model", "context_tokens", 0))
        self.assertGreaterEqual(spec.high, 10_000_000)
        self.assertIn("vLLM", spec.meaning)
        with self.assertRaises(OptionError):
            validate_options({"context_tokens": -1})
        self.assertFalse(is_tunable("context_tokens"))

    def test_a_set_window_is_used_whatever_the_server_reports(self) -> None:
        server = ModelServer(self)
        client = client_for(self, server, context_tokens=32768)
        self.assertEqual(client.context_window, 32768, "known before the first call")
        say_hi(client)
        self.assertEqual(client.context_window, 32768)
        meter = SpeedMeter(client, JsonlLog(temp_dir(self) / "speed.jsonl", 1_000_000))
        self.assertEqual(meter.context_window, 32768, "the sessions read it through the speed meter")

    def test_zero_takes_the_servers_window_or_none(self) -> None:
        server = ModelServer(self)
        reported = client_for(self, server, context_tokens=0)
        say_hi(reported)
        self.assertEqual(reported.context_window, 4096)
        unreported = client_for(self, server, context_tokens=0, name="gamma")
        say_hi(unreported)
        self.assertIsNone(unreported.context_window)


QUICK_URLS = ("http://127.0.0.1:11434/v1", "http://127.0.0.1:1234/v1", "http://127.0.0.1:8080/v1", "http://127.0.0.1:8000/v1")


def tags_with(page: str, attribute: str) -> list[str]:
    return re.findall(r"<[^>]*" + re.escape(attribute) + r"[^>]*>", page)


class ModelCardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.runner = make_runner(self, ScriptedClient())
        self.org = self.runner.org

    def mind_card(self) -> str:
        page = render_settings(self.org)
        start = page.index("<h2>Mind</h2>")
        return page[start:page.index("</section>", start)]

    def test_the_model_card_opens_the_group_of_the_server_address(self) -> None:
        mind = self.mind_card()
        self.assertEqual(OPTION_SPECS["base_url"].group, "Mind")
        self.assertIn('id="model-card"', mind)
        self.assertLess(mind.index('id="model-card"'), mind.index('data-opt="reasoning_effort"'))
        for said in ("Find Models", "Save Model", "First Model The Server Offers", "Ollama", "LM Studio", "llama.cpp", "vLLM", *QUICK_URLS):
            self.assertIn(said, mind)

    def test_the_address_and_the_model_have_one_control_each_outside_the_group_save(self) -> None:
        page = render_settings(self.org)
        for name in ("base_url", "model_name"):
            controls = tags_with(page, f'data-opt="{name}"')
            self.assertEqual(len(controls), 1, controls)
            self.assertNotIn("data-group", controls[0], "saveGroup must not send it again")
            self.assertEqual(len(tags_with(page, f'data-reset="{name}"')), 1)
        self.assertIn('id="model-base-url"', tags_with(page, 'data-opt="base_url"')[0])
        self.assertIn('id="model-name"', tags_with(page, 'data-opt="model_name"')[0])

    def test_the_saved_model_is_selected_and_escaped(self) -> None:
        write_options(self.org.paths.options, {"model_name": "org/<x>&y", "base_url": "http://127.0.0.1:1234/v1"})
        mind = self.mind_card()
        self.assertIn('<option value="org/&lt;x&gt;&amp;y" selected>org/&lt;x&gt;&amp;y</option>', mind)
        self.assertNotIn("<x>", mind)
        self.assertIn('value="http://127.0.0.1:1234/v1"', tags_with(mind, 'id="model-base-url"')[0])

    def test_the_card_says_which_model_is_in_use_now(self) -> None:
        self.assertIn("Not measured yet", self.mind_card())
        self.org.client = SimpleNamespace(discovered_model="alpha", context_window=4096)
        mind = self.mind_card()
        self.assertIn("In Use Now", mind)
        self.assertIn("alpha", mind)


SETTINGS_CASES = r"""
async function modelCard() {
  const answers = {
    [encodeURIComponent('http://127.0.0.1:11434/v1')]: [200, {base_url: 'http://127.0.0.1:11434/v1', current: 'beta', in_use: 'alpha',
      models: [{id: 'alpha', context_window: 4096}, {id: 'beta', context_window: null}]}],
    [encodeURIComponent('http://127.0.0.1:9/v1')]: [502, {error: 'the model server at http://127.0.0.1:9/v1 does not answer. Check that it is running.'}],
  };
  const page = openPage(payload.settings, path => {
    const match = /^\/api\/models\?base_url=(.*)$/.exec(path);
    if (match) return answers[match[1]] || [400, {error: 'bad address'}];
    return [200, {}];
  });
  await settle();
  const address = page.byId('model-base-url');
  const select = page.byId('model-name');
  address.value = 'http://127.0.0.1:1234/v1';
  page.run("quickFill('http://127.0.0.1:11434/v1')");
  assert.strictEqual(address.value, 'http://127.0.0.1:11434/v1', 'a quick-fill button fills the address in');
  select.value = 'beta';
  page.run('findModels()');
  await settle();
  assert.ok(page.log.includes('/api/models?base_url=' + encodeURIComponent('http://127.0.0.1:11434/v1')), page.log.join(' '));
  assert.deepStrictEqual(select.children.map(option => option.value), ['', 'alpha', 'beta'], 'Find Models fills the select');
  assert.strictEqual(select.children[0].textContent, 'First Model The Server Offers');
  assert.ok(select.children[1].textContent.includes('4,096'), select.children[1].textContent);
  assert.strictEqual(select.children[2].textContent, 'beta', 'a window the server does not report is left out');
  assert.strictEqual(select.value, 'beta', 'the model chosen before stays chosen');
  assert.strictEqual(page.byId('model-note').hidden, true);
  page.run('saveModel()');
  await settle();
  const saved = page.sent.filter(item => item.path === '/api/options');
  assert.strictEqual(saved.length, 1);
  assert.strictEqual(saved[0].options.method, 'POST');
  assert.deepStrictEqual(JSON.parse(saved[0].options.body), {base_url: 'http://127.0.0.1:11434/v1', model_name: 'beta'}, 'Save posts both keys');
  address.value = 'http://127.0.0.1:9/v1';
  page.run('findModels()');
  await settle();
  const note = page.byId('model-note');
  assert.strictEqual(note.hidden, false);
  assert.ok(note.textContent.includes('does not answer'), note.textContent);
  assert.deepStrictEqual(select.children.map(option => option.value), ['', 'alpha', 'beta'], 'a failed lookup keeps the list');
  address.value = 'http://127.0.0.1:11434/v1';
  select.value = 'gone';
  page.run('findModels()');
  await settle();
  assert.strictEqual(select.value, '', 'a model the server no longer offers falls back to the first');
  assert.ok(page.byId('model-note').textContent.includes('gone'), page.byId('model-note').textContent);
}
(async () => { await modelCard(); console.log('ok'); })().catch(error => { console.error(error && error.stack || error); process.exit(1); });
"""


class ModelCardScriptTests(unittest.TestCase):
    """The Settings page script runs against a stubbed page in node; skips where node is not installed."""

    def test_find_models_fills_the_select_save_posts_both_and_a_failure_shows_the_error(self) -> None:
        run_page_scripts(self, NODE_PAGE_STUB + SETTINGS_CASES, {"settings": page_scripts(SETTINGS_PAGE)})


class FirstRunStatusTests(DashboardCase):
    def status(self) -> dict[str, object]:
        return json.loads(self.request("GET", "/api/status")[1])

    def test_the_status_names_the_model_server_and_since_when_it_does_not_answer(self) -> None:
        url = dead_url()
        self.org.settings = dataclasses.replace(self.org.settings, model=dataclasses.replace(self.org.settings.model, base_url=url))
        self.assertEqual(self.status()["mind"], {"base_url": url, "failing_since": None})
        reach = MindReach(self.org.paths, clock=lambda: 1_700_000_000.0)
        reach.record(False)
        self.assertEqual(self.status()["mind"], {"base_url": url, "failing_since": 1_700_000_000.0})
        reach.record(True)
        self.assertIsNone(self.status()["mind"]["failing_since"])

    def test_the_home_page_draws_the_notice_from_the_status(self) -> None:
        page = self.request("GET", "/")[1]
        self.assertIn('id="mind-notice"', page)
        self.assertIn("status.mind", page)


HOME_CASES = r"""
const textOf = node => String(node.textContent || '') + (node.children || []).map(textOf).join('');
const linksOf = node => (node.href ? [node.href] : []).concat(...(node.children || []).map(linksOf));
async function mindNotice() {
  const page = openPage(payload.home, () => [200, {}]);
  await settle();
  page.context.mind = {base_url: 'http://127.0.0.1:11434/v1', failing_since: 1700000000};
  page.run('renderMind(mind)');
  const box = page.byId('mind-notice');
  assert.strictEqual(box.hidden, false);
  const text = textOf(box);
  assert.ok(text.includes('The model server at http://127.0.0.1:11434/v1 does not answer'), text);
  assert.ok(text.includes('Settings'), text);
  assert.deepStrictEqual(linksOf(box), ['/settings']);
  page.context.mind = {base_url: 'http://127.0.0.1:11434/v1', failing_since: null};
  page.run('renderMind(mind)');
  assert.strictEqual(box.hidden, true, 'an answering server shows no notice');
  page.run('renderMind(undefined)');
  assert.strictEqual(box.hidden, true, 'an older status without it shows no notice');
}
(async () => { await mindNotice(); console.log('ok'); })().catch(error => { console.error(error && error.stack || error); process.exit(1); });
"""


class FirstRunScriptTests(unittest.TestCase):
    """The Home page script runs against a stubbed page in node; skips where node is not installed."""

    def test_a_server_that_does_not_answer_is_said_in_plain_words_with_a_way_to_settings(self) -> None:
        run_page_scripts(self, NODE_PAGE_STUB + HOME_CASES, {"home": page_scripts(PAGE)})


if __name__ == "__main__":
    unittest.main()
