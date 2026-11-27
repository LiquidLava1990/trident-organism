"""deploy/publish.sh (P-45): the public copy is the committed tree minus export-ignore paths, and it leaves the
machine only after a scan for the author's private strings and for key-like text. Throwaway repos; nothing is pushed."""
from __future__ import annotations

import os
import shutil
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_deploy_between_wakes import BASH

PROJECT = Path(__file__).resolve().parent.parent
IDENTITY = ("-c", "user.name=test", "-c", "user.email=test@example.invalid", "-c", "core.autocrlf=false")
PUBLIC_EMAIL = "1+someone@users.noreply.github.com"


def remove_tree(path: Path) -> None:
    """git leaves its objects read-only on Windows."""
    def writable(function: object, name: str, _error: object) -> None:
        Path(name).chmod(stat.S_IWRITE)
        function(name)  # type: ignore[operator]
    shutil.rmtree(path, onexc=writable)


@unittest.skipUnless(BASH and shutil.which("git"), "needs git and bash")
class PublishTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="publish_"))
        self.addCleanup(remove_tree, self.base)
        self.source, self.public = self.base / "source", self.base / "public"
        (self.source / "deploy").mkdir(parents=True)
        (self.source / "core").mkdir()
        self.public.mkdir()
        shutil.copy2(PROJECT / "deploy" / "publish.sh", self.source / "deploy" / "publish.sh")
        self.write("core/x.py", "X = 1\n")
        self.write("README.md", "# readme\n")
        self.write("DIARY.md", "the author's diary\n")
        self.write("notes/plan.md", "a plan\n")
        self.write(".gitattributes", "*.sh text eol=lf\nDIARY.md export-ignore\nnotes export-ignore\n")
        self.write(".gitignore", "deploy/*.local\n")
        self.write("deploy/private_strings.local", "# one pattern a line\nzebra-box\n10\\.9\\.8\\.7\n")
        self.git(self.source, "init", "-q")
        self.commit_all()
        self.git(self.public, "init", "-q")
        self.git(self.public, "config", "user.name", "someone")
        self.git(self.public, "config", "user.email", PUBLIC_EMAIL)

    def write(self, name: str, text: str) -> None:
        path = self.source / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8", newline="\n")

    def git(self, folder: Path, *args: str) -> str:
        done = subprocess.run(["git", *IDENTITY, *args], cwd=folder, capture_output=True, text=True, check=True)
        return done.stdout.strip()

    def commit_all(self) -> None:
        self.git(self.source, "add", "-A")
        self.git(self.source, "commit", "-q", "-m", "state")

    def publish(self, *extra: str, env: dict[str, str] | None = None) -> subprocess.CompletedProcess[str]:
        command = [BASH, "deploy/publish.sh", self.public.as_posix(), *extra]
        environment = os.environ | env if env else None
        return subprocess.run(command, cwd=self.source, capture_output=True, text=True, timeout=300, env=environment)

    def publish_with_failing(self, program: str) -> subprocess.CompletedProcess[str]:
        """publish with a stand-in for program first on PATH that always fails."""
        fakes = self.base / "fakes"
        fakes.mkdir(exist_ok=True)
        (fakes / program).write_text("#!/bin/sh\nexit 1\n", encoding="utf-8", newline="\n")
        to_unix = '$(cygpath -u "$FAKE_BIN")' if os.name == "nt" else "$FAKE_BIN"  # Git Bash wants /c/..., not C:/...
        script = f'PATH="{to_unix}:$PATH"; exec bash deploy/publish.sh "$PUBLIC"'
        environment = os.environ | {"FAKE_BIN": fakes.as_posix(), "PUBLIC": self.public.as_posix()}
        return subprocess.run([BASH, "--noprofile", "--norc", "-c", script], cwd=self.source, env=environment,
                              capture_output=True, text=True, timeout=300)

    def assert_nothing_copied(self, done: subprocess.CompletedProcess[str], *said: str) -> None:
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        for words in said:
            self.assertIn(words, done.stdout + done.stderr)
        self.assertEqual(self.git(self.public, "rev-list", "--all", "--count"), "0")
        self.assertEqual(list(self.public.iterdir()), [self.public / ".git"])

    def published(self) -> list[str]:
        return sorted(self.git(self.public, "ls-files").split())

    def test_the_public_copy_is_the_committed_tree_without_the_export_ignored_paths(self) -> None:
        done = self.publish("first public commit")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.published(), [".gitattributes", ".gitignore", "README.md", "core/x.py", "deploy/publish.sh"])
        self.assertEqual(self.git(self.public, "log", "-1", "--format=%s|%ae"), f"first public commit|{PUBLIC_EMAIL}")
        self.assertIn("not pushed", done.stdout)

    def test_a_file_dropped_from_the_tree_leaves_the_public_copy_too(self) -> None:
        self.publish()
        self.git(self.source, "rm", "-q", "core/x.py")
        self.write("core/y.py", "Y = 2\n")
        self.commit_all()
        done = self.publish()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(self.published(), [".gitattributes", ".gitignore", "README.md", "core/y.py", "deploy/publish.sh"])

    def test_a_private_string_stops_the_copy_and_names_the_file(self) -> None:
        for leak in ("the box is called Zebra-Box\n", "model at http://10.9.8.7:1/v1\n"):
            with self.subTest(leak=leak):
                self.write("core/leak.py", "# " + leak)
                self.commit_all()
                done = self.publish()
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("core/leak.py", done.stdout + done.stderr)
                self.assertEqual(self.git(self.public, "status", "--porcelain"), "")
                self.assertEqual(self.git(self.public, "rev-list", "--all", "--count"), "0")

    def test_key_like_text_and_real_mail_addresses_stop_the_copy(self) -> None:
        # Each is put together here, so this file itself passes the scan it tests.
        leaks = ("-----BEGIN OPENSSH " + "PRIVATE KEY-----\n", "token = 'ghp_" + "a1B2" * 9 + "'\n",
                 "bot 123456789:" + "AAbbCCdd_-" * 3 + "AAbbC\n", "write to jane.roe@" + "realmail.org\n")
        for leak in leaks:
            with self.subTest(leak=leak[:24]):
                self.write("core/leak.txt", leak)
                self.commit_all()
                done = self.publish()
                self.assertNotEqual(done.returncode, 0)
                self.assertIn("core/leak.txt", done.stdout + done.stderr)

    def test_placeholder_mail_addresses_pass(self) -> None:
        self.write("core/ok.txt", "test@example.invalid, a@example.com, 5+x@users.noreply.github.com\n")
        self.commit_all()
        done = self.publish()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)

    def test_without_the_private_list_nothing_is_copied(self) -> None:
        (self.source / "deploy" / "private_strings.local").unlink()
        done = self.publish()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("private_strings.local", done.stdout + done.stderr)
        self.assertEqual(self.git(self.public, "rev-list", "--all", "--count"), "0")

    def test_a_broken_pattern_stops_the_copy_instead_of_passing_as_no_hit(self) -> None:
        (self.source / "deploy" / "private_strings.local").write_text("zebra-box\n(unclosed\n", encoding="utf-8")
        done = self.publish()
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.git(self.public, "rev-list", "--all", "--count"), "0")

    def test_a_private_string_in_a_file_name_or_the_commit_message_stops_the_copy(self) -> None:
        done = self.publish("from the Zebra-Box")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("commit message", done.stdout + done.stderr)
        self.write("core/zebra-box/notes.py", "N = 1\n")
        self.commit_all()
        done = self.publish()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("core/zebra-box", done.stdout + done.stderr)
        self.assertEqual(self.git(self.public, "rev-list", "--all", "--count"), "0")

    def test_a_file_that_is_not_plain_text_stops_the_copy(self) -> None:
        """A search cannot read it, so it cannot be called clean."""
        for name, data in (("core/blob.bin", b"zip\x00\x01\x02"), ("core/wide.txt", "zebra-box".encode("utf-16")), ("core/odd.txt", b"caf\xe9\n")):
            with self.subTest(name=name):
                (self.source / name).write_bytes(data)
                self.commit_all()
                done = self.publish()
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(name, done.stdout + done.stderr)
                self.git(self.source, "rm", "-q", name)
                self.commit_all()

    def test_a_public_checkout_with_files_of_its_own_is_refused(self) -> None:
        """Else git add would publish a file no search ever saw."""
        (self.public / "stray.txt").write_text("never searched\n", encoding="utf-8")
        done = self.publish()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("stray.txt", done.stdout + done.stderr)
        self.assertEqual(self.git(self.public, "rev-list", "--all", "--count"), "0")

    def test_a_real_mail_address_in_a_file_name_stops_the_copy(self) -> None:
        name = "core/jane.roe@" + "realmail.org.txt"
        self.write(name, "N = 1\n")
        self.commit_all()
        done = self.publish()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(name, done.stdout + done.stderr)

    def test_a_file_the_public_checkout_ignores_is_refused_too(self) -> None:
        """A later copy may drop the ignore rule, and git add would then publish the file unsearched."""
        self.assertEqual(self.publish().returncode, 0)
        (self.public / "deploy" / "old.local").write_text("never searched\n", encoding="utf-8")
        self.write("core/y.py", "Y = 2\n")
        self.commit_all()
        done = self.publish()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("old.local", done.stdout + done.stderr)
        self.assertEqual(self.git(self.public, "rev-list", "--all", "--count"), "1")

    def test_uncommitted_work_is_refused(self) -> None:
        self.write("core/x.py", "X = 2\n")
        done = self.publish()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("Commit first", done.stdout + done.stderr)

    def test_a_public_checkout_without_its_own_mail_address_is_refused(self) -> None:
        """Else the commit would carry whatever address this machine's global git settings hold."""
        self.git(self.public, "config", "--unset", "user.email")
        done = self.publish()
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("user.email", done.stdout + done.stderr)

    def test_a_public_checkout_without_its_own_name_is_refused(self) -> None:
        """Else the commit would carry whatever name this machine's global git settings hold."""
        self.git(self.public, "config", "--unset", "user.name")
        self.assert_nothing_copied(self.publish(), "user.name")

    def test_a_private_string_in_the_public_author_or_committer_stops_the_copy(self) -> None:
        self.git(self.public, "config", "user.name", "the Zebra-Box owner")
        self.assert_nothing_copied(self.publish(), "GIT_AUTHOR_IDENT")
        self.git(self.public, "config", "user.name", "someone")
        self.assert_nothing_copied(self.publish(env={"GIT_COMMITTER_NAME": "zebra-box"}), "GIT_COMMITTER_IDENT")

    def test_a_real_mail_address_in_the_public_identity_stops_the_copy(self) -> None:
        self.git(self.public, "config", "user.email", "jane.roe@" + "realmail.org")
        self.assert_nothing_copied(self.publish(), "GIT_AUTHOR_IDENT")
        self.git(self.public, "config", "user.email", PUBLIC_EMAIL)
        self.assert_nothing_copied(self.publish(env={"GIT_COMMITTER_EMAIL": "jane.roe@" + "realmail.org"}), "GIT_COMMITTER_IDENT")

    def test_a_copy_that_fails_halfway_leaves_the_public_checkout_as_it_was(self) -> None:
        self.assertEqual(self.publish().returncode, 0)
        before = self.published()
        self.write("core/y.py", "Y = 2\n")
        self.commit_all()
        done = self.publish_with_failing("cp")
        self.assertNotEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("could not copy", done.stderr)
        # Asked with this machine's own git settings, as publish.sh restored it: its line-ending rule may differ from IDENTITY's.
        status = subprocess.run(["git", "status", "--porcelain", "--untracked-files=all", "--ignored"], cwd=self.public,
                                capture_output=True, text=True, check=True).stdout
        self.assertEqual(status, "")
        self.assertEqual(self.published(), before)
        self.assertTrue((self.public / "core" / "x.py").is_file())
        self.assertEqual(self.git(self.public, "rev-list", "--all", "--count"), "1")

    def test_a_folder_that_is_no_git_checkout_is_refused_and_left_alone(self) -> None:
        other = self.base / "other"
        other.mkdir()
        (other / "keep.txt").write_text("mine\n", encoding="utf-8")
        done = subprocess.run([BASH, "deploy/publish.sh", other.as_posix()], cwd=self.source, capture_output=True, text=True, timeout=300)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual((other / "keep.txt").read_text(encoding="utf-8"), "mine\n")


if __name__ == "__main__":
    unittest.main()
