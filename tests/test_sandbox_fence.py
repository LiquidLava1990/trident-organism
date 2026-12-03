"""Pure tests of core.fence: path and host checks, grant refusal, the fence file."""

from __future__ import annotations

import dataclasses
import json
import secrets
import shutil
import unittest
from pathlib import Path

from org_test_root import TEST_ROOT

from core import fence

TEST_TMP = TEST_ROOT  # the AI Test Temporary folder (org_test_root, owner rule R47)


NAMES = {"example.com": ["93.184.215.14"], "inner.example": ["10.1.2.3"], "loop.example": ["127.0.0.2"],
         "mapped.example": ["::ffff:10.0.0.5"], "mixed.example": ["93.184.215.14", "192.168.1.9"],
         "lab.example": ["192.168.1.20"]}


def fake_resolver(name: str) -> list[str]:
    """Never a real lookup in tests."""
    if name not in NAMES:
        raise OSError(11001, "getaddrinfo failed")
    return NAMES[name]


def _fence(project: Path, roots: tuple[Path, ...] = (), patterns: tuple[str, ...] = ("trident",)) -> fence.Fence:
    return fence.Fence(project, roots, patterns, frozenset({"203.0.113.7", "fenced.local"}), resolver=fake_resolver)


class FencePathTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fence = _fence(Path(r"C:\Users\Some Owner\Organism"), (Path(r"C:\Trident V2"), Path(r"C:\Users\Some Owner\.ssh")))

    def test_inside_a_fenced_root_is_fenced(self) -> None:
        self.assertTrue(self.fence.is_fenced_path(r"C:\Trident V2"))
        self.assertTrue(self.fence.is_fenced_path(r"c:\trident v2\sub\file.txt"))
        self.assertTrue(self.fence.is_fenced_path(r"C:\Users\Some Owner\.ssh\id_ed25519"))

    def test_sibling_with_shared_prefix_is_not_inside(self) -> None:
        self.assertFalse(self.fence.is_fenced_path(r"C:\Users\Some Owner\.sshx\notes.txt"))

    def test_pattern_matches_any_case(self) -> None:
        self.assertTrue(self.fence.is_fenced_path(r"D:\Backups\MyTRIDENTstuff\a.txt"))
        self.assertFalse(self.fence.is_fenced_path(r"D:\Backups\other\a.txt"))

    def test_project_folder_itself_is_never_fenced(self) -> None:
        project = _fence(Path(r"C:\FencedLab\seed"), (Path(r"C:\FencedLab"),))
        self.assertFalse(project.is_fenced_path(r"C:\FencedLab\seed\body\x.py"))
        self.assertTrue(project.is_fenced_path(r"C:\FencedLab\other"))

    def test_forbidden_hosts_are_normalised(self) -> None:
        self.assertTrue(self.fence.is_forbidden_host("203.0.113.7"))
        self.assertTrue(self.fence.is_forbidden_host(" FENCED.local. "))
        self.assertTrue(self.fence.is_forbidden_host("[0:0::1]"))
        self.assertFalse(self.fence.is_forbidden_host("93.184.215.15"))
        self.assertFalse(self.fence.is_forbidden_host("example.com"))


class GrantProblemTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = TEST_TMP / f"fence {secrets.token_hex(4)}"
        self.project = self.base / "project"
        self.zone = self.base / "zone"
        for folder in (self.project, self.zone, self.base / "free" / "deep"):
            folder.mkdir(parents=True)
        self.fence = _fence(self.project, (self.zone,), ("fencedname",))

    def tearDown(self) -> None:
        shutil.rmtree(self.base, ignore_errors=True)

    def test_free_folder_may_be_granted(self) -> None:
        self.assertIsNone(self.fence.grant_problem(self.base / "free"))

    def test_folder_inside_or_containing_a_fenced_root_is_refused(self) -> None:
        self.assertIn("inside the fence", self.fence.grant_problem(self.zone / "sub") or "")
        self.assertIsNotNone(self.fence.grant_problem(self.base))

    def test_folder_containing_the_project_is_refused(self) -> None:
        unfenced = _fence(self.project, patterns=())
        self.assertIn("contains the project", unfenced.grant_problem(self.base) or "")

    def test_folder_holding_a_pattern_match_is_refused(self) -> None:
        (self.base / "free" / "deep" / "A FencedName dir").mkdir()
        self.assertIn("fenced folder", self.fence.grant_problem(self.base / "free") or "")


class FenceFileTests(unittest.TestCase):
    def setUp(self) -> None:
        self.project = TEST_TMP / f"fence file {secrets.token_hex(4)}"
        (self.project / "state").mkdir(parents=True)

    def tearDown(self) -> None:
        shutil.rmtree(self.project, ignore_errors=True)

    def test_defaults_are_discovered_written_once_and_loaded(self) -> None:
        drive = self.project.parent / f"drive {secrets.token_hex(4)}"
        for name in ("MyTridentStuff", "AgentWorktrees", "Games", "Photos"):
            (drive / name).mkdir(parents=True)
        self.addCleanup(shutil.rmtree, drive, True)
        home = drive / "Games" / "home"
        fence.write_default_if_missing(self.project, drives=lambda: [drive], home=home)
        document = json.loads((self.project / fence.FENCE_FILE).read_text(encoding="utf-8"))
        self.assertEqual(sorted(document["fenced_roots"]), sorted([
            str(drive / "MyTridentStuff"), str(drive / "AgentWorktrees"), *(str(home / name) for name in fence.HOME_FENCES)]))
        self.assertEqual((document["forbidden_hosts"], document["allowed_hosts"]), ([], []))
        (self.project / fence.FENCE_FILE).write_text(json.dumps({"fenced_roots": [], "forbidden_hosts": []}), encoding="utf-8")
        fence.write_default_if_missing(self.project, drives=lambda: [drive], home=home)
        loaded = fence.load_fence(self.project)
        self.assertEqual((loaded.fenced_roots, loaded.fenced_patterns), ((), fence.DEFAULT_PATTERNS))

    def test_the_project_folder_is_never_a_discovered_root(self) -> None:
        drive = self.project.parent / f"drive {secrets.token_hex(4)}"
        project = drive / "TridentOrganism"
        project.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, drive, True)
        self.assertNotIn(str(project), fence.discovered_roots(project, drives=lambda: [drive], home=drive / "h"))

    def test_doctor_sees_a_matching_folder_the_fence_file_lacks(self) -> None:
        drive = self.project.parent / f"drive {secrets.token_hex(4)}"
        (drive / "TridentOld").mkdir(parents=True)
        self.addCleanup(shutil.rmtree, drive, True)
        fence.write_default_if_missing(self.project, drives=lambda: [drive], home=drive / "h")
        self.assertEqual(fence.unfenced_matches(self.project, drives=lambda: [drive], home=drive / "h"), [])
        (drive / "trident-new").mkdir()
        self.assertEqual(fence.unfenced_matches(self.project, drives=lambda: [drive], home=drive / "h"), [str(drive / "trident-new")])

    def test_local_addresses_are_refused_by_rule_unless_allowed(self) -> None:
        (self.project / fence.FENCE_FILE).write_text(json.dumps(
            {"fenced_roots": [], "forbidden_hosts": ["example.org"], "allowed_hosts": ["192.168.1.20"]}), encoding="utf-8")
        loaded = dataclasses.replace(fence.load_fence(self.project), resolver=fake_resolver)
        for host in ("10.1.2.3", "172.20.0.1", "192.168.5.5", "100.64.3.4", "169.254.1.1", "127.0.0.1", "::1", "fe80::1",
                     "0.0.0.0", "224.0.0.1", "::ffff:10.0.0.5", "2002:0a00:0001::1"):
            self.assertTrue(loaded.is_forbidden_host(host), host)
        self.assertFalse(loaded.is_forbidden_host("192.168.1.20"), "the owner allowed it")
        self.assertTrue(loaded.is_forbidden_host("EXAMPLE.org"), "named in forbidden_hosts")
        self.assertFalse(loaded.is_forbidden_host("93.184.215.14"))

    def test_names_are_resolved_and_every_address_vetted(self) -> None:
        (self.project / fence.FENCE_FILE).write_text(json.dumps({"fenced_roots": [], "allowed_hosts": ["192.168.1.20"]}), encoding="utf-8")
        loaded = dataclasses.replace(fence.load_fence(self.project), resolver=fake_resolver)
        for name, reason in (("inner.example", "private"), ("loop.example", "loopback"), ("mapped.example", "private"),
                             ("mixed.example", "192.168.1.9 is a private address")):
            with self.assertRaises(fence.HostRefused) as caught:
                loaded.vetted_addresses(name)
            self.assertIn(reason, str(caught.exception), name)
        self.assertEqual(loaded.vetted_addresses("lab.example"), ["192.168.1.20"], "an address the owner allowed")
        self.assertEqual(loaded.vetted_addresses("example.com"), ["93.184.215.14"], "connect to this, not the name")
        with self.assertRaises(fence.HostRefused) as caught:
            loaded.vetted_addresses("nowhere.invalid")
        self.assertIn("does not resolve", str(caught.exception))

    def test_corrupt_file_raises_a_typed_error(self) -> None:
        (self.project / fence.FENCE_FILE).write_text("{not json", encoding="utf-8")
        with self.assertRaises(fence.FenceError):
            fence.load_fence(self.project)
        (self.project / fence.FENCE_FILE).write_text(json.dumps({"fenced_roots": "C:\\x"}), encoding="utf-8")
        with self.assertRaises(fence.FenceError):
            fence.load_fence(self.project)


class WallTests(unittest.TestCase):
    """The one wall of the lent tools: the referee, the Windows system folders, the fence; everything else open."""

    def setUp(self) -> None:
        self.drive = TEST_TMP / f"wall {secrets.token_hex(4)}"
        self.drive.mkdir(parents=True)
        self.addCleanup(shutil.rmtree, self.drive, True)
        self.project = self.drive / "Organism"
        environ = {"SystemRoot": str(self.drive / "Windows"), "ProgramFiles": str(self.drive / "Program Files"),
                   "ProgramData": str(self.drive / "ProgramData"), "ProgramW6432": ""}
        system = fence.system_folders(environ, drives=lambda: [self.drive])
        self.app_data = self.drive / "Owner" / "AppData"
        user_data = fence.user_data_folders({"APPDATA": str(self.app_data / "Roaming"), "LOCALAPPDATA": str(self.app_data / "Local")})
        self.wall = dataclasses.replace(_fence(self.project, (self.drive / "Owner" / ".ssh",), ("zzfenced",)), system_roots=system,
                                        user_data_roots=user_data, own_addresses=lambda: ["192.168.7.7"])

    def test_user_data_folders_are_found_from_the_environment(self) -> None:
        self.assertEqual(self.wall.user_data_roots, (self.app_data / "Roaming", self.app_data / "Local", self.app_data / "LocalLow"))
        self.assertEqual(fence.user_data_folders({"APPDATA": "", "LOCALAPPDATA": ""}), (), "an empty variable adds nothing")
        self.assertEqual(len(fence.user_data_folders()), 3, "this machine names its own application data folders")

    def test_saved_sign_ins_are_refused_and_named(self) -> None:
        for name in ("Roaming", "Local", "LocalLow"):
            problem = self.wall.wall_problem(self.app_data / name / "Browser" / "User Data" / "Cookies")
            self.assertIsNotNone(problem, name)
            self.assertIn(str(self.app_data / name), str(problem))
            self.assertIn("saved sign-ins", str(problem))
        self.assertIsNone(self.wall.wall_problem(self.app_data / "Localx" / "a.txt"))

    def test_a_project_inside_app_data_keeps_its_body(self) -> None:
        project = self.app_data / "Local" / "Organism"
        inside = dataclasses.replace(self.wall, project_root=project)
        self.assertIsNone(inside.wall_problem(project / "body" / "x.py"))
        self.assertIn("referee", str(inside.wall_problem(project / "core" / "config.json")))
        self.assertIsNotNone(inside.wall_problem(self.app_data / "Local" / "Other" / "Cookies"))

    def test_system_folders_are_found_from_the_environment_and_the_drive_tops(self) -> None:
        names = {path.name for path in self.wall.system_roots}
        self.assertTrue({"Windows", "Program Files", "ProgramData", "Recovery", "Boot", "System Volume Information",
                         "$Recycle.Bin", "pagefile.sys", "hiberfil.sys"} <= names, names)
        self.assertNotIn("", {str(path) for path in self.wall.system_roots}, "an empty variable adds nothing")
        self.assertTrue(fence.system_folders(), "this machine names its own system folders")

    def test_each_wall_class_is_refused_and_named(self) -> None:
        for path, named in ((self.project / "core" / "config.json", "referee"), (self.project / "state" / "fence.json", "referee"),
                            (self.drive / "Windows" / "System32" / "drivers", "Windows system folder"),
                            (self.drive / "Program Files" / "App" / "a.exe", "Windows system folder"),
                            (self.drive / "$Recycle.Bin" / "x", "Windows system folder"),
                            (self.drive / "Owner" / ".ssh" / "id_ed25519", "keys and tokens"),
                            (self.drive / "Old ZZFENCED" / "x.py", "keys and tokens")):
            problem = self.wall.wall_problem(path)
            self.assertIsNotNone(problem, path)
            self.assertIn("fenced", str(problem))
            self.assertIn(named, str(problem), path)

    def test_everything_else_is_open(self) -> None:
        for path in (self.project / "body" / "x.py", self.project / "README.md", self.drive / "Owner" / "Documents" / "a.txt",
                     self.drive / "Program Filesx" / "a.exe"):
            self.assertIsNone(self.wall.wall_problem(path), path)

    def test_other_spellings_of_a_walled_path_are_refused(self) -> None:
        windows = str(self.drive / "Windows" / "win.ini")
        drive_letter = windows[0]
        for spelling in ("\\\\?\\" + windows, windows.replace("\\", "/"), f"\\\\localhost\\{drive_letter}$" + windows[2:],
                         str(self.drive / "Windows" / "System32" / ".." / "win.ini")):
            self.assertIsNotNone(self.wall.wall_problem(spelling), spelling)

    def test_a_junction_into_the_wall_is_refused(self) -> None:
        import _winapi

        (self.drive / "Windows").mkdir()
        (self.drive / "open").mkdir()
        _winapi.CreateJunction(str(self.drive / "Windows"), str(self.drive / "open" / "door"))
        self.assertIsNotNone(self.wall.wall_problem(self.drive / "open" / "door" / "win.ini"))

    def test_lent_addresses_close_only_the_dashboard_and_the_forbidden_hosts(self) -> None:
        names = NAMES | {"localhost": ["127.0.0.1"], "own.example": ["192.168.7.7"]}
        wall = dataclasses.replace(self.wall, resolver=lambda name: names[name])
        for host in ("127.0.0.1", "localhost", "own.example", "0.0.0.0", "::1"):
            with self.assertRaises(fence.HostRefused) as caught:
                wall.lent_addresses(host, 8770, True, 8770)
            self.assertIn("dashboard", str(caught.exception), host)
        self.assertEqual(wall.lent_addresses("127.0.0.1", 7337, True, 8770), ["127.0.0.1"], "other local services are open")
        self.assertEqual(wall.lent_addresses("inner.example", 80, True, 8770), ["10.1.2.3"])
        self.assertEqual(wall.lent_addresses("example.com", 8770, True, 8770), ["93.184.215.14"], "the port alone is not the dashboard")
        with self.assertRaises(fence.HostRefused):
            wall.lent_addresses("inner.example", 80, False, 8770)
        with self.assertRaises(fence.HostRefused):
            wall.lent_addresses("fenced.local", 80, True, 8770)


if __name__ == "__main__":
    unittest.main()
