"""The one wall of the lent tools (core.pores with core.fence.Fence.wall_problem and lent_addresses).

Closed to every tool that takes a path or a URL: the organism's own referee (core/, state/, cortex/ and its dashboard),
the Windows system folders, the owner's saved sign-ins (application data), the fence (the Trident folders, the owner's
keys and tokens) and the forbidden hosts.
Each test tries one of them through one tool; a path or a URL outside the wall goes through.
"""

from __future__ import annotations

import dataclasses
import json
import secrets
import shutil
import socket
from pathlib import Path

from org_pores_helpers import FakeWeb, PoresCase, json_reply

from core import fence
from core.errors import ToolRefused
from core.lent_wall import Wall, fence_path_rule
from core.mcp_client import ServerSpec
from core.pores import WEB_HEADER, Pores, recent_browser_actions

DASHBOARD_PORT = 8770
NAMES = {"example.com": ["93.184.215.14"], "localhost": ["127.0.0.1"], "own.example": ["192.168.7.7"],
         "fenced.local": ["10.9.9.9"], "inner.example": ["10.1.2.3"]}


class WallCase(PoresCase):
    """Pores over a real Fence: its own project folder, an owner key folder, a fenced pattern, Windows system
    folders under a stand-in drive, a forbidden host and the dashboard on DASHBOARD_PORT."""

    def setUp(self) -> None:
        super().setUp()
        self.drive = self.root.parent / f"drive {secrets.token_hex(4)}"
        self.drive.mkdir()
        self.addCleanup(shutil.rmtree, self.drive, True)
        environ = {"SystemRoot": str(self.drive / "Windows"), "ProgramFiles": str(self.drive / "Program Files")}
        self.app_data = self.drive / "Owner" / "AppData"
        user_data = {"APPDATA": str(self.app_data / "Roaming"), "LOCALAPPDATA": str(self.app_data / "Local")}
        self.real_fence = fence.Fence(
            self.paths.root, (self.drive / "Owner" / ".ssh",), ("zzfenced",), frozenset({"fenced.local"}),
            resolver=lambda name: NAMES[name], system_roots=fence.system_folders(environ, drives=lambda: [self.drive]),
            own_addresses=lambda: ["192.168.7.7"], user_data_roots=fence.user_data_folders(user_data))
        self.settings = dataclasses.replace(self.settings, dashboard=dataclasses.replace(self.settings.dashboard, port=DASHBOARD_PORT))
        (self.drive / "Owner" / "Documents").mkdir(parents=True)
        (self.drive / "Owner" / "Documents" / "notes.txt").write_text("open", encoding="utf-8")
        self.walled = {
            "referee core": self.paths.root / "core" / "config.json",
            "referee state": self.paths.state / "fence.json",
            "referee cortex": self.paths.root / "cortex" / "slots" / "A" / "policies" / "driver_read.py",
            "system folder": self.drive / "Windows" / "System32" / "drivers" / "etc" / "hosts",
            "program files": self.drive / "Program Files" / "App" / "app.exe",
            "drive top": self.drive / "$Recycle.Bin" / "x",
            "owner keys": self.drive / "Owner" / ".ssh" / "id_ed25519",
            "trident folder": self.drive / "Old ZZFENCED" / "notes.txt",
        }
        self.open_path = self.drive / "Owner" / "Documents" / "notes.txt"

    def walled_pores(self) -> Pores:
        """Pores over the real fence; its fixed drives are the stand-in drive and the folder holding the project."""
        made = Pores(self.paths, self.settings, self.real_fence, self.sizes, drives=lambda: [self.drive, self.root.parent])  # type: ignore[arg-type]
        self.opened.append(made)
        return made


class ReaTests(WallCase):
    def setUp(self) -> None:
        super().setUp()
        self.servers(rea="rea_live")
        self.lent = self.walled_pores()

    def rea(self, tool: str, arguments: dict[str, object]) -> str:
        return self.lent.call("rea", {"tool": tool, "arguments": arguments})

    def test_every_advertised_tool_is_lent_but_the_settings_tool(self) -> None:
        for tool in ("execute_rizin_command", "inspect_web_page", "list_adb_devices", "inspect_mystery", "free_form"):
            self.assertTrue(self.rea(tool, {}).startswith(WEB_HEADER), tool)
        text = self.rea("update_analysis_settings", {"expected_revision": 1})
        self.assertTrue(text.startswith("REFUSED") and "not one of your REA tools" in text, text)
        self.assertNotIn("update_analysis_settings", [call["tool"] for call in self.mcp_calls()])

    def test_every_wall_class_is_refused_in_a_path_argument(self) -> None:
        for name, path in self.walled.items():
            text = self.rea("analyze_binary", {"path": str(path)})
            self.assertTrue(text.startswith("REFUSED") and "fenced" in text, (name, text))
        self.assertEqual(self.mcp_calls(), [])

    def test_nested_values_and_paths_inside_free_text_are_refused(self) -> None:
        system = self.walled["system folder"]
        for arguments in ({"view": {"names": ["ok", str(system)]}},
                          {"command": f"iz; o {system} ; px 16"},
                          {"command": f'open "{self.walled["program files"]}" now'},
                          {"command": f"cat {self.walled['program files']} --flag"},
                          {"script": f"x = open(r'{self.walled['owner keys']}')"},
                          {"url": system.as_uri()}):
            text = self.rea("free_form", arguments)
            self.assertTrue(text.startswith("REFUSED") and "fenced" in text, (arguments, text))
        self.assertEqual(self.mcp_calls(), [])

    def test_a_path_outside_the_wall_and_a_body_path_go_through(self) -> None:
        text = self.rea("execute_rizin_command", {"path": str(self.open_path), "command": f"o {self.open_path}"})
        self.assertTrue(text.startswith(WEB_HEADER), text)
        body_file = self.body / "downloads" / "app.exe"
        body_file.write_bytes(b"MZ")
        self.assertTrue(self.rea("analyze_binary", {"path": str(body_file)}).startswith(WEB_HEADER))
        self.assertEqual(self.mcp_calls()[0]["arguments"]["path"], str(self.open_path))

    def test_the_container_form_is_mapped_both_ways(self) -> None:
        host_root = str(self.drive)
        self.lent._servers["rea"] = dataclasses.replace(self.lent._servers["rea"], path_map=((host_root, "/mnt/host"),))
        container = "/mnt/host/Windows/System32/drivers"
        for arguments in ({"path": container}, {"command": f"o {container}/x.sys"}):
            text = self.rea("free_form", arguments)
            self.assertTrue(text.startswith("REFUSED") and "fenced" in text, (arguments, text))
        text = self.rea("analyze_binary", {"path": str(self.open_path)})
        self.assertTrue(text.startswith(WEB_HEADER), text)
        self.assertEqual(self.mcp_calls()[-1]["arguments"]["path"], "/mnt/host/Owner/Documents/notes.txt",
                         "a host path is sent as the server names it")

    def test_the_dashboard_is_refused_in_a_url_argument(self) -> None:
        text = self.rea("fetch_source_maps", {"url": f"http://localhost:{DASHBOARD_PORT}/api/state"})
        self.assertTrue(text.startswith("REFUSED") and "dashboard" in text, text)
        text = self.rea("fetch_source_maps", {"url": "http://127.0.0.1:7337/health"})
        self.assertTrue(text.startswith(WEB_HEADER), "other local services are open")

    def test_too_deep_arguments_are_refused(self) -> None:
        nested: object = "x"
        for _ in range(200):
            nested = [nested]
        self.assertIn("nested", self.rea("free_form", {"deep": nested}))


class ReaFormCase(WallCase):
    """A REA server over the real fence, unmapped until map_container, and each value tried in three argument shapes."""

    def setUp(self) -> None:
        super().setUp()
        self.servers(rea="rea_live")
        self.lent = self.walled_pores()
        self.letter, self.below = self.drive.drive, str(self.drive)[len(self.drive.anchor):]
        self.project_below = str(self.paths.root)[len(self.paths.root.anchor):]

    def map_container(self) -> None:
        self.lent._servers["rea"] = dataclasses.replace(
            self.lent._servers["rea"], path_map=((str(self.drive), "/mnt/host"), (str(self.paths.root), "/srv/organism")))

    def answers(self, value: str) -> list[tuple[object, str]]:
        """The answer to value as a whole argument, nested two levels deep, and inside a command."""
        shapes = ({"path": value}, {"view": {"names": ["ok", [value]]}}, {"command": f"o {value} ; px 16"})
        return [(arguments, self.lent.call("rea", {"tool": "free_form", "arguments": arguments})) for arguments in shapes]

    def assert_refused(self, values: list[str], mark: str = "fenced") -> None:
        for value in values:
            for arguments, text in self.answers(value):
                self.assertTrue(text.startswith("REFUSED") and mark in text, (arguments, text))
        self.assertEqual(self.mcp_calls(), [])

    def assert_allowed(self, values: list[str]) -> None:
        for value in values:
            for arguments, text in self.answers(value):
                self.assertTrue(text.startswith(WEB_HEADER), (arguments, text))


class PathFormTests(ReaFormCase):
    """REA argument paths that reach the wall only once normalised (.. and .) or anchored (root-relative and
    drive-relative on a server of this computer); a relative path that climbs out of anywhere is refused."""

    UP = "\\Owner\\Documents\\..\\.."  # from the stand-in drive's top, down two folders and back up

    def test_host_paths_with_dots_are_normalised_before_the_wall(self) -> None:
        root = self.paths.root
        self.assert_refused([f"{self.drive}{self.UP}\\Windows\\System32\\x.dll", f"{self.drive}{self.UP}\\Owner\\.\\.ssh\\id_ed25519",
                             f"{root}\\body\\..\\core\\config.json", f"{root}\\body\\work\\..\\..\\state\\fence.json"])
        self.assert_allowed([f"{self.drive}{self.UP}\\Owner\\Documents\\notes.txt"])

    def test_root_relative_paths_are_anchored_on_every_fixed_drive(self) -> None:
        name = self.paths.root.name
        self.assert_refused(["\\Windows\\System32\\x.dll", "/Program Files/App/app.exe", "/Owner/.ssh/id_ed25519",
                             f"\\{name}\\core\\config.json", f"/{name}/state/fence.json", "/Owner/Documents/../../Windows/x.dll"])
        self.assert_allowed(["\\Owner\\Documents\\notes.txt", "/Owner/Documents/notes.txt"])

    def test_drive_relative_paths_are_anchored_on_their_drive(self) -> None:
        drive, project = f"{self.letter}{self.below}", f"{self.letter}{self.project_below}"
        self.assert_refused([f"{drive}\\Windows\\System32\\x.dll", f"{drive}\\Owner\\.ssh\\id_ed25519",
                             f"{project}\\core\\config.json", f"{project}\\body\\..\\state\\fence.json"])
        self.assert_allowed([f"{drive}\\Owner\\Documents\\notes.txt"])

    def test_a_relative_path_that_climbs_is_refused_and_asks_for_the_full_path(self) -> None:
        self.assert_refused(["..\\..\\Windows\\System32\\x.dll", "work/../../../Owner/.ssh/id_ed25519", ".."], mark="full path")
        self.assert_allowed(["work/../notes.txt", "sub\\file.txt", "https://example.com/a/../../b"])

    def test_a_mapped_server_normalises_container_paths_before_the_map(self) -> None:
        self.map_container()
        self.assert_refused(["/mnt/host/Owner/Documents/../../Windows/System32/x.dll", "/mnt/./host/Owner/.ssh/id_ed25519",
                             "/srv/organism/body/../core/config.json", "/srv/organism/body/work/../../state/fence.json",
                             "/tmp/../mnt/host/Windows/System32/x.dll", "//mnt/host/Program Files/App/app.exe"])
        self.assert_allowed(["/mnt/host/Owner/Documents/x/../notes.txt"])

    def test_a_mapped_server_keeps_its_own_container_paths(self) -> None:
        self.map_container()
        self.assert_refused(["work/../../etc/passwd"], mark="full path")
        self.assert_allowed(["/etc/passwd", "/Windows/System32/x.dll", "/mnt/host/../../Windows/System32/x.dll"])


class RelativeTokenTests(ReaFormCase):
    """A relative path with a separator is checked under every place the server's working folder may be: the top of
    every fixed drive (a server on this computer) or / and every mapped folder (a container). A bare word never is."""

    GUESS = "write the full path of the file you mean"
    OPEN = ["Owner/Documents/notes.txt", "sub/dir/file.txt", ".ssh", "Windows", "zzfenced", "AppData",
            "https://example.com/Owner/.ssh/id_ed25519", "https://example.com/Windows/System32/x.dll"]

    def test_an_unmapped_server_anchors_relative_paths_on_every_fixed_drive(self) -> None:
        self.assert_refused(["Owner\\.ssh\\id_ed25519", "Owner/.ssh/id_ed25519", "Windows\\System32\\x.dll",
                             "Owner\\AppData\\Local\\Browser\\Cookies", f"{self.paths.root.name}\\state\\fence.json",
                             f"{self.letter}Owner\\.ssh\\id_ed25519"], mark=self.GUESS)
        self.assert_allowed(self.OPEN)

    def test_a_mapped_server_anchors_relative_paths_under_root_and_every_mapped_folder(self) -> None:
        self.map_container()
        self.assert_refused(["mnt/host/Owner/.ssh/id_ed25519", "Owner/.ssh/id_ed25519", "Windows/System32/x.dll",
                             "Owner/AppData/Roaming/x", "state/fence.json", "srv/organism/state/fence.json"], mark=self.GUESS)
        self.assert_allowed(self.OPEN)

    def test_a_path_after_a_name_prefix_is_read(self) -> None:
        self.assert_refused(["key:\\Windows\\System32\\x.dll", "path:Owner\\.ssh\\id_ed25519"])
        self.map_container()
        self.assert_refused(["key:/mnt/./host/Owner/.ssh/id_ed25519", "key:/mnt/host/Windows/System32/x.dll"])


class SavedSignInTests(WallCase):
    """The owner's application data (Roaming, Local, LocalLow), where browsers keep cookies and saved sign-ins."""

    FOLDERS = ("Roaming", "Local", "LocalLow")

    def setUp(self) -> None:
        super().setUp()
        self.servers(rea="rea_live", ss_chromium="ss")
        self.lent = self.walled_pores()

    def cookie_file(self, folder: str) -> Path:
        return self.app_data / folder / "Browser" / "User Data" / "Default" / "Cookies"

    def refused(self, tool: str, arguments: dict[str, object]) -> None:
        text = self.lent.call(tool, arguments)
        self.assertTrue(text.startswith("REFUSED") and "saved sign-ins" in text, (arguments, text))

    def test_each_folder_is_refused_as_a_path_a_file_url_and_a_nested_argument(self) -> None:
        for folder in self.FOLDERS:
            cookies = self.cookie_file(folder)
            self.refused("rea", {"tool": "free_form", "arguments": {"path": str(cookies)}})
            self.refused("rea", {"tool": "free_form", "arguments": {"url": cookies.as_uri()}})
            self.refused("rea", {"tool": "free_form", "arguments": {"view": {"names": ["ok", [f"o {cookies} ; px 16"]]}}})
            self.refused("browser", {"action": "open", "url": cookies.as_uri()})
        self.assertEqual(self.mcp_calls(), [])

    def test_each_folder_is_refused_in_its_container_form(self) -> None:
        self.lent._servers["rea"] = dataclasses.replace(self.lent._servers["rea"], path_map=((str(self.drive), "/mnt/host"),))
        for folder in self.FOLDERS:
            container = "/mnt/host/" + self.cookie_file(folder).relative_to(self.drive).as_posix()
            self.refused("rea", {"tool": "free_form", "arguments": {"path": container}})
            self.refused("rea", {"tool": "free_form", "arguments": {"deep": [{"command": f"cat {container}"}]}})
        self.assertEqual(self.mcp_calls(), [])

    def test_the_rest_of_the_profile_stays_open(self) -> None:
        text = self.lent.call("rea", {"tool": "free_form", "arguments": {"path": str(self.open_path)}})
        self.assertTrue(text.startswith(WEB_HEADER), text)
        text = self.lent.call("browser", {"action": "open", "url": self.open_path.as_uri()})
        self.assertTrue(text.startswith(WEB_HEADER), text)


class SpellingTests(WallCase):
    """Windows spellings that name a folder without its drive letter: device paths other than a drive or UNC, a share
    on this computer, and a short (8.3) name that does not exist yet. Refused on the written form."""

    def setUp(self) -> None:
        super().setUp()
        self.wall = Wall(fence_path_rule(self.real_fence), lambda host, port, lan: ["93.184.215.14"], lambda: True)

    def refused(self, path: str, url: str, mark: str) -> None:
        for check, value in ((self.wall.path, path), (self.wall.navigation, url)):
            with self.assertRaises(ToolRefused, msg=value) as caught:
                check(value)
            self.assertIn(mark, str(caught.exception), value)

    def test_device_paths_other_than_a_drive_or_unc_are_refused(self) -> None:
        guid = "Volume{01234567-89ab-cdef-0123-456789abcdef}"
        self.refused(f"\\\\?\\{guid}\\Windows\\win.ini", f"file:////%3F/{guid.replace('{', '%7B').replace('}', '%7D')}/Windows/win.ini",
                     "drive letter")
        self.refused("\\\\?\\GLOBALROOT\\Device\\HarddiskVolume3\\Windows", "file:////%3F/GLOBALROOT/Device/HarddiskVolume3/Windows",
                     "drive letter")
        self.refused("\\\\.\\PhysicalDrive0", "file:////./PhysicalDrive0", "drive letter")

    def test_a_share_on_this_computer_is_refused_for_every_share(self) -> None:
        name = socket.gethostname()  # the suite child gets no COMPUTERNAME (selfapply.SUITE_ENV_KEPT)
        for host in ("localhost", "127.0.0.1", name, name.lower(), "192.168.7.7", "0--1.ipv6-literal.net"):
            self.refused(f"\\\\{host}\\share\\x", f"file:////{host}/share/x", "this computer")
        self.refused("\\\\?\\UNC\\localhost\\share\\x", "file:////localhost/share/x", "this computer")
        drive = str(self.open_path)[0]
        self.refused(f"\\\\localhost\\{drive}$\\{str(self.open_path)[3:]}", f"file:////localhost/{drive}$/x", str(self.open_path)[:3])

    def test_a_short_name_that_does_not_exist_yet_is_refused(self) -> None:
        missing = self.drive / "OLDZZF~1" / "new.txt"
        self.refused(str(missing), missing.as_uri(), "short")

    def test_drive_and_unc_device_paths_follow_the_normal_rules(self) -> None:
        self.wall.path("\\\\?\\" + str(self.open_path))
        self.wall.path("\\\\?\\UNC\\nohost.invalid\\share\\x")
        self.wall.navigation("file://nohost.invalid/share/x")
        with self.assertRaises(ToolRefused):
            self.wall.path("\\\\?\\" + str(self.walled["system folder"]))

    def test_an_existing_long_name_with_a_tilde_passes(self) -> None:
        named = self.drive / "Owner" / "Documents" / "draft~1 copy.txt"
        named.write_text("x", encoding="utf-8")
        self.wall.path(str(named))
        self.wall.navigation(named.as_uri())


class WebTests(WallCase):
    def test_the_dashboard_and_forbidden_hosts_are_refused_before_any_request(self) -> None:
        web = FakeWeb(self, {"/crawl": lambda path, body: json_reply({"success": True, "markdown": "x"})})
        self.backends(scrape=web.base)
        pores = self.walled_pores()
        for url in (f"http://localhost:{DASHBOARD_PORT}/", f"http://own.example:{DASHBOARD_PORT}/", f"http://[::1]:{DASHBOARD_PORT}/",
                    "https://fenced.local/", f"http://example.com\\@localhost:{DASHBOARD_PORT}/", f"http://me@localhost:{DASHBOARD_PORT}/"):
            for tool in ("web_read", "web_download", "repo_clone"):
                text = pores.call(tool, {"url": url, "name": "x"})
                self.assertTrue(text.startswith("REFUSED"), (tool, url, text))
        self.assertEqual(web.requests, [])

    def test_web_read_hands_crawlrx_the_url_as_asked_local_ones_included(self) -> None:
        web = FakeWeb(self, {"/crawl": lambda path, body: json_reply(
            {"success": True, "final_url": "http://elsewhere.test/", "title": "T", "markdown": "page"})})
        self.backends(scrape=web.base)
        text = self.walled_pores().call("web_read", {"url": "http://inner.example/a"})
        self.assertTrue(text.startswith(WEB_HEADER) and "page" in text, text)
        self.assertEqual(json.loads(web.requests[0][2])["url"], "http://inner.example/a")

    def test_the_lan_switch_closes_local_addresses_when_the_owner_closes_it(self) -> None:
        web = FakeWeb(self, {"/crawl": lambda path, body: json_reply({"success": True, "markdown": "x"})})
        self.backends(scrape=web.base)
        self.switch("lan", "blocked")
        self.assertTrue(self.walled_pores().call("web_read", {"url": "http://inner.example/a"}).startswith("REFUSED"))


class BrowserTests(WallCase):
    def setUp(self) -> None:
        super().setUp()
        self.servers(ss_chromium="ss")
        self.lent = self.walled_pores()

    def commands(self) -> list[str]:
        return [str(call["arguments"]["commands"]) for call in self.mcp_calls()]  # type: ignore[index]

    def test_navigation_into_the_wall_is_refused_before_it_is_sent(self) -> None:
        for url in (f"http://localhost:{DASHBOARD_PORT}/", self.walled["system folder"].as_uri(), self.walled["owner keys"].as_uri(),
                    "view-source:" + self.walled["referee core"].as_uri(), str(self.walled["program files"])):
            text = self.lent.call("browser", {"action": "open", "url": url})
            self.assertTrue(text.startswith("REFUSED"), (url, text))
        self.assertEqual(self.mcp_calls(), [])

    def test_navigation_elsewhere_goes_through_file_urls_included(self) -> None:
        for url in (self.open_path.as_uri(), "https://example.com/", "chrome://version"):
            text = self.lent.call("browser", {"action": "open", "url": url})
            self.assertTrue(text.startswith(WEB_HEADER), (url, text))
        self.assertEqual(self.commands()[0], f"goto {json.dumps(self.open_path.as_uri())}")

    def test_any_key_is_pressed_quoted_as_one_command(self) -> None:
        for key in ("Control+s", "F12", "Enter\ntab close"):
            self.assertTrue(self.lent.call("browser", {"action": "key", "key": key}).startswith(WEB_HEADER), key)
        self.assertIn('press "Control+s"', self.commands())
        self.assertIn('press "Enter\\ntab close"', self.commands())

    def test_uploads_take_any_file_outside_the_wall(self) -> None:
        text = self.lent.call("browser", {"action": "upload", "target": "input", "path": str(self.open_path)})
        self.assertTrue(text.startswith(WEB_HEADER), text)
        for name, path in self.walled.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x", encoding="utf-8")
            text = self.lent.call("browser", {"action": "upload", "target": "input", "path": str(path)})
            self.assertTrue(text.startswith("REFUSED") and "fenced" in text, (name, text))

    def test_typed_text_is_logged_by_length_only(self) -> None:
        self.lent.call("browser", {"action": "type", "target": "#pass", "text": "hunter22"})
        entry = recent_browser_actions(self.paths, self.settings)[-1]
        self.assertEqual((entry["action"], entry["text_length"], "text" in entry), ("type", 8, False))
        self.assertNotIn("hunter22", self.paths.browser_actions.read_text(encoding="utf-8"))


class ExtractTests(WallCase):
    def test_extract_reads_archives_outside_the_body_but_never_inside_the_wall(self) -> None:
        import io
        import zipfile

        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("a.txt", b"hello")
        outside = self.drive / "Owner" / "Documents" / "pack.zip"
        outside.write_bytes(buffer.getvalue())
        pores = self.walled_pores()
        self.assertIn("extracted 1 files", pores.call("extract", {"path": str(outside), "name": "pack"}))
        for name, path in self.walled.items():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(buffer.getvalue())
            text = pores.call("extract", {"path": str(path), "name": "walled"})
            self.assertTrue(text.startswith("REFUSED") and "fenced" in text, (name, text))


class ContainerSpecTests(WallCase):
    def test_the_rea_description_names_the_body_as_the_server_sees_it(self) -> None:
        write = ServerSpec("rea", url="http://127.0.0.1:1/mcp", path_map=((str(self.paths.root), "/srv/organism"),))
        pores = self.walled_pores()
        pores._servers["rea"] = write
        self.assertIn("/srv/organism/body", pores._server_path(Path(self.body)))
