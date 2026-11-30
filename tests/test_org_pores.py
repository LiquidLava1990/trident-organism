"""Lent tools (core.pores): the URL rule, web_search, web_read, downloads, switches, missing backends and limits."""

from __future__ import annotations

import dataclasses
import io
import json
import tarfile
import unittest
import zipfile
from pathlib import Path

from org_helpers import FakeFence, temp_dir
from org_pores_helpers import FakeWeb, PoresCase, json_reply

from core.errors import ToolRefused
from core.fence import Fence
from core.lent_wall import check_url, fence_address_rule
from core.pores import WEB_HEADER, intake_marks

DASHBOARD_PORT = 8770
RESOLVED = {
    "example.com": ["93.184.215.14"], "home.test": ["127.0.0.1"], "lan.test": ["192.168.1.5"],
    "alias.test": ["10.9.9.9"], "evil.test": ["93.184.215.99"],
}


class UrlRuleTests(unittest.TestCase):
    def rule(self, allowed: frozenset[str] = frozenset()) -> object:
        fence = Fence(project_root=temp_dir(self), fenced_roots=(), fenced_patterns=(),
                      forbidden_hosts=frozenset({"evil.test", "10.9.9.9"}), allowed_hosts=allowed, resolver=lambda name: RESOLVED[name],
                      own_addresses=lambda: ())
        return fence_address_rule(fence, DASHBOARD_PORT)

    def refused(self, url: str, lan: bool = True, allowed: frozenset[str] = frozenset()) -> str:
        with self.assertRaises(ToolRefused) as caught:
            check_url(url, self.rule(allowed), lan)  # type: ignore[arg-type]
        return str(caught.exception)

    def test_only_http_and_https(self) -> None:
        for url in ("file:///x/win.ini", "ftp://example.com/x", "javascript:alert(1)", "example.com/page"):
            self.assertIn("only http and https", self.refused(url), url)

    def test_the_dashboard_is_always_refused_other_local_services_are_open(self) -> None:
        for url in (f"http://127.0.0.1:{DASHBOARD_PORT}/", f"http://home.test:{DASHBOARD_PORT}/", f"http://[::1]:{DASHBOARD_PORT}/"):
            self.assertIn("dashboard", self.refused(url), url)
        checked = check_url("http://home.test:8888/", self.rule(), True)  # type: ignore[arg-type]
        self.assertEqual(checked.addresses, ("127.0.0.1",))

    def test_forbidden_hosts_by_name_and_by_resolved_address(self) -> None:
        self.assertIn("forbidden", self.refused("https://evil.test/"))
        self.assertIn("forbidden", self.refused("https://alias.test/", lan=True))

    def test_private_addresses_follow_the_lan_switch(self) -> None:
        self.assertIn("private", self.refused("http://lan.test/", lan=False))
        checked = check_url("http://lan.test/a?b=1", self.rule(), True)  # type: ignore[arg-type]
        self.assertEqual((checked.addresses, checked.target), (("192.168.1.5",), "/a?b=1"))

    def test_a_public_address_passes(self) -> None:
        checked = check_url("https://example.com/x", self.rule(), False)  # type: ignore[arg-type]
        self.assertEqual((checked.host, checked.port, checked.addresses), ("example.com", 443, ("93.184.215.14",)))

    def test_a_fence_without_address_checks_refuses_everything(self) -> None:
        with self.assertRaises(ToolRefused):
            check_url("https://example.com/", fence_address_rule(FakeFence(), DASHBOARD_PORT), True)


def search_route(path: str, body: bytes) -> tuple[int, dict[str, str], bytes]:
    results = [{"title": f"Result {number}", "url": f"https://example.com/{number}", "content": "snippet"} for number in range(15)]
    return json_reply({"results": results, "suggestions": ["more"]})


class WebTests(PoresCase):
    def test_web_search_happy_path(self) -> None:
        web = FakeWeb(self, {"/search": search_route})
        self.backends(search=web.base)
        pores = self.pores()
        text = pores.call("web_search", {"query": "python zip slip"})
        self.assertTrue(text.startswith(WEB_HEADER), text)
        self.assertIn("1. Result 0", text)
        self.assertNotIn("Result 10", text, "bounded to ten results")
        self.assertIn("q=python+zip+slip", web.requests[0][1])
        self.assertIn("format=json", web.requests[0][1])

    def scrape(self, answer: dict[str, object]) -> tuple[FakeWeb, str]:
        """One loopback server as both the site (files.test, page /a) and the scrape API, which answers with
        answer and, unless answer says otherwise, the URL it was sent as its final URL."""
        def crawl(path: str, body: bytes) -> tuple[int, dict[str, str], bytes]:
            sent = json.loads(body)["url"]
            return json_reply({"success": True, "url": sent, "final_url": sent} | answer)

        web = FakeWeb(self, {"/crawl": crawl, "/a": lambda path, body: (200, {"Content-Type": "text/html"}, b"page")})
        self.rule.names["files.test"] = ["127.0.0.1"]
        self.backends(scrape=web.base)
        return web, f"http://files.test:{web.port}/a"

    def test_web_read_happy_path_and_cut(self) -> None:
        web, url = self.scrape({"title": "T", "markdown": "word " * 10000})
        text = self.pores().call("web_read", {"url": url})
        self.assertTrue(text.startswith(WEB_HEADER), text)
        self.assertIn("# T", text)
        self.assertIn("more characters were not shown", text, "an oversize page is cut to read_cap_chars")
        self.assertLess(len(text), self.settings.tools.read_cap_chars + 1000)
        crawled = [json.loads(body) for method, path, body in web.requests if path == "/crawl"]
        self.assertEqual(crawled[0]["url"], url)

    def test_a_web_read_is_intake_and_a_file_written_into_downloads_is_not(self) -> None:
        """P-57 F8: intake is matter the pores brought in from outside, kept by the core in state/intake.json; a file
        the organism wrote itself into downloads/ never feeds hunger or earns digestion credit."""
        _, url = self.scrape({"title": "T", "markdown": "words"})
        (self.body / "downloads").mkdir(exist_ok=True)
        (self.body / "downloads" / "self_written.md").write_text("mine", encoding="utf-8")
        self.assertEqual(intake_marks(self.paths), frozenset())
        self.assertTrue(self.pores().call("web_read", {"url": url}).startswith(WEB_HEADER))
        self.assertEqual(intake_marks(self.paths), frozenset({f"web:{url}"}))

    def test_web_read_refuses_bad_urls_before_any_request(self) -> None:
        web = FakeWeb(self, {})
        self.backends(scrape=web.base)
        pores = self.pores()
        for url in ("file:///C:/x", "http://intranet.test/"):
            self.assertTrue(pores.call("web_read", {"url": url}).startswith("REFUSED"), url)
        self.assertEqual(web.requests, [])

    def test_a_pdf_without_text_points_at_web_download(self) -> None:
        _, url = self.scrape({"content_type": "application/pdf"})
        self.assertIn("web_download", self.pores().call("web_read", {"url": url}))

    def test_switch_off_hides_and_refuses(self) -> None:
        web = FakeWeb(self, {"/search": search_route})
        self.backends(search=web.base)
        self.switch("web_search", "off")
        pores = self.pores()
        self.assertNotIn("web_search", pores.live())
        self.assertNotIn("web_search", [schema["function"]["name"] for schema in pores.schemas()])  # type: ignore[index]
        self.assertIn("switched off", pores.call("web_search", {"query": "x"}))
        self.assertEqual(web.requests, [])

    def test_backend_missing_is_not_offered(self) -> None:
        pores = self.pores()
        self.assertNotIn("web_read", pores.live())
        self.assertIn("not found on this computer", pores.call("web_read", {"url": "https://example.com/"}))
        self.assertIn("web_read: unavailable, not found", pores.reach_text())

    def test_a_backend_that_stops_answering_is_unavailable_for_the_wake(self) -> None:
        web = FakeWeb(self, {"/search": search_route})
        self.backends(search=web.base)
        pores = self.pores()
        web.server.shutdown()
        web.server.server_close()
        first = pores.call("web_search", {"query": "x"})
        self.assertTrue(first.startswith("ERROR") and "unavailable for the rest of this wake" in first, first)
        self.assertNotIn("web_search", pores.live())

    def test_a_backend_down_when_the_wake_begins_is_not_offered(self) -> None:
        web = FakeWeb(self, {})
        self.backends(search=web.base)
        web.server.shutdown()
        web.server.server_close()
        self.assertIn("not answering this wake", self.pores().call("web_search", {"query": "x"}))

    def test_a_backend_error_is_text_not_an_exception(self) -> None:
        web = FakeWeb(self, {"/search": lambda path, body: (500, {}, b"boom")})
        self.backends(search=web.base)
        pores = self.pores()
        self.assertTrue(pores.call("web_search", {"query": "x"}).startswith("ERROR"))
        self.assertIn("web_search", pores.live(), "an error answer is not a dead backend")


class DownloadTests(PoresCase):
    def setUp(self) -> None:
        super().setUp()
        self.web = FakeWeb(self, {
            "/file.bin": lambda path, body: (200, {"Content-Type": "application/octet-stream"}, b"x" * 5000),
            "/moved": lambda path, body: (302, {"Location": "/file.bin"}, b""),
            "/away": lambda path, body: (302, {"Location": "http://intranet.test/file.bin"}, b""),
        })
        self.rule.names["files.test"] = ["127.0.0.1"]

    def url(self, path: str) -> str:
        return f"http://files.test:{self.web.port}{path}"

    def test_download_lands_in_downloads_and_counts(self) -> None:
        text = self.pores().call("web_download", {"url": self.url("/moved"), "name": "got.bin"})
        self.assertIn("saved 5000 bytes", text)
        self.assertEqual(intake_marks(self.paths), frozenset({"downloads/got.bin"}), "a download is intake")
        self.assertEqual((self.body / "downloads" / "got.bin").read_bytes(), b"x" * 5000)
        self.assertEqual(self.sizes.sizes()["downloads"], 5000)

    def test_every_redirect_is_checked(self) -> None:
        text = self.pores().call("web_download", {"url": self.url("/away"), "name": "got.bin"})
        self.assertTrue(text.startswith("REFUSED"), text)
        self.assertFalse((self.body / "downloads" / "got.bin").exists())

    def test_over_budget_keeps_nothing(self) -> None:
        tight = dataclasses.replace(self.settings, budgets=dataclasses.replace(self.settings.budgets, downloads_bytes=1000))
        text = self.pores(tight).call("web_download", {"url": self.url("/file.bin"), "name": "big.bin"})
        self.assertTrue(text.startswith("REFUSED") and "downloads budget" in text, text)
        self.assertFalse((self.body / "downloads" / "big.bin").exists())

    def test_names_are_confined(self) -> None:
        pores = self.pores()
        for name in ("../escape.bin", "..", "C:x", "a/b", "self\\x", ""):
            self.assertTrue(pores.call("web_download", {"url": self.url("/file.bin"), "name": name}).startswith("REFUSED"), name)

    def test_downloads_switch_off(self) -> None:
        self.switch("downloads", "off")
        pores = self.pores()
        self.assertFalse({"web_download", "repo_clone", "extract"} & set(pores.live()))


def zip_bytes(members: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w") as archive:
        for name, data in members.items():
            archive.writestr(name, data)
    return buffer.getvalue()


class ExtractAndCloneTests(PoresCase):
    def put(self, relative: str, data: bytes) -> None:
        target = self.body / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)

    def test_zip_happy_path(self) -> None:
        self.put("work/pkg.zip", zip_bytes({"pkg/a.txt": b"hello", "pkg/sub/b.txt": b"world"}))
        text = self.pores().call("extract", {"path": "work/pkg.zip"})
        self.assertIn("extracted 2 files", text)
        self.assertEqual((self.body / "downloads" / "pkg" / "pkg" / "sub" / "b.txt").read_bytes(), b"world")

    def test_zip_slip_is_refused_and_nothing_is_written(self) -> None:
        for name in ("../../evil.txt", "C:/evil.txt", "/abs.txt", "a/../../evil.txt"):
            self.put("work/bad.zip", zip_bytes({"ok.txt": b"fine", name: b"evil"}))
            text = self.pores().call("extract", {"path": "work/bad.zip", "name": "bad"})
            self.assertTrue(text.startswith("REFUSED"), (name, text))
            self.assertFalse((self.body / "downloads" / "bad").exists(), name)
        self.assertFalse((self.root / "evil.txt").exists())

    def test_tar_links_are_refused(self) -> None:
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            link = tarfile.TarInfo("door")
            link.type, link.linkname = tarfile.SYMTYPE, "../../.."
            archive.addfile(link)
        self.put("work/bad.tgz", buffer.getvalue())
        self.assertTrue(self.pores().call("extract", {"path": "work/bad.tgz"}).startswith("REFUSED"))

    def test_tar_happy_path(self) -> None:
        buffer = io.BytesIO()
        with tarfile.open(fileobj=buffer, mode="w:gz") as archive:
            info = tarfile.TarInfo("readme.txt")
            info.size = 3
            archive.addfile(info, io.BytesIO(b"abc"))
        self.put("work/src.tar.gz", buffer.getvalue())
        self.assertIn("extracted 1 files", self.pores().call("extract", {"path": "work/src.tar.gz"}))
        self.assertEqual((self.body / "downloads" / "src" / "readme.txt").read_bytes(), b"abc")

    def test_archive_paths_are_confined(self) -> None:
        pores = self.pores()
        for path in ("../core/config.json", "C:\\Windows\\win.ini", "work/missing.zip"):
            self.assertTrue(pores.call("extract", {"path": path}).startswith("REFUSED"), path)

    def test_repo_clone_is_hardened_and_lands_in_downloads(self) -> None:
        seen: dict[str, object] = {}

        class Done:
            returncode = 0

            def poll(self) -> int:
                return 0

            def kill(self) -> None:
                raise AssertionError("a finished git child is not killed")

            def wait(self, timeout: float | None = None) -> int:
                return 0

        def fake_git(command: list[str], **options: object) -> Done:
            seen["command"], seen["env"] = command, options["env"]
            clone = Path(command[-1])
            clone.mkdir()
            (clone / "README.md").write_text("repo", encoding="utf-8")
            return Done()

        text = self.pores(spawn=fake_git).call("repo_clone", {"url": "https://example.com/org/repo.git", "name": "repo"})
        self.assertIn("cloned", text)
        self.assertEqual((self.body / "downloads" / "repo" / "README.md").read_text(encoding="utf-8"), "repo")
        command, env = seen["command"], seen["env"]
        for flag in ("--depth", "--no-recurse-submodules", "--template=", "credential.helper=", "core.symlinks=false",
                     "http.followRedirects=false", "http.curloptResolve=example.com:443:93.184.215.14"):
            self.assertIn(flag, command, flag)  # type: ignore[operator]
        self.assertEqual((env["GIT_TERMINAL_PROMPT"], env["GIT_CONFIG_NOSYSTEM"]), ("0", "1"))  # type: ignore[index]
        self.assertFalse(list((self.paths.state / "pores_tmp").iterdir()), "the scratch folder is removed")

    def test_repo_clone_refuses_other_schemes(self) -> None:
        for url in ("file:///C:/repo", "git@example.com:org/repo.git", "ssh://example.com/repo"):
            self.assertTrue(self.pores().call("repo_clone", {"url": url, "name": "r"}).startswith("REFUSED"), url)


if __name__ == "__main__":
    unittest.main()
