"""deploy/deploy_remote.sh finds its ssh target at run time (P-45): ORGANISM_HOST, else the first line of the
untracked deploy/host.local. No machine's name is written in the script, and without a target it reaches nothing."""
from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from test_deploy_between_wakes import BASH

PROJECT = Path(__file__).resolve().parent.parent
# Stands in for ssh: records its arguments and fails, so the script reaches no machine at all.
FAKE_SSH = '#!/bin/sh\necho "$*" >> "$FAKE_CALLS"\nexit 1\n'


@unittest.skipUnless(BASH, "needs bash (Git for Windows, or bash on PATH)")
class DeployHostTests(unittest.TestCase):
    def setUp(self) -> None:
        self.base = Path(tempfile.mkdtemp(prefix="deploy_host_"))
        self.addCleanup(shutil.rmtree, self.base, ignore_errors=True)
        (self.base / "deploy").mkdir()
        (self.base / "fakes").mkdir()
        shutil.copy2(PROJECT / "deploy" / "deploy_remote.sh", self.base / "deploy" / "deploy_remote.sh")
        (self.base / "fakes" / "ssh").write_text(FAKE_SSH, encoding="utf-8", newline="\n")
        self.calls = self.base / "calls.txt"

    def status(self, host: str | None) -> subprocess.CompletedProcess[str]:
        return self.run_command(host, "status")

    def run_command(self, host: str | None, command: str) -> subprocess.CompletedProcess[str]:
        """Runs `deploy_remote.sh <command>` with the fakes first on PATH; host is ORGANISM_HOST, None for unset."""
        environment = {name: value for name, value in os.environ.items() if name not in ("ORGANISM_HOST", "ORGANISM_TARGET")}
        environment |= {"FAKE_BIN": (self.base / "fakes").as_posix(), "FAKE_CALLS": str(self.calls)}
        if host is not None:
            environment["ORGANISM_HOST"] = host
        to_unix = '$(cygpath -u "$FAKE_BIN")' if os.name == "nt" else "$FAKE_BIN"  # Git Bash wants /c/..., not C:/...
        script = f'PATH="{to_unix}:$PATH"; exec bash deploy/deploy_remote.sh {command}'
        return subprocess.run([BASH, "--noprofile", "--norc", "-c", script], cwd=self.base, env=environment,
                              capture_output=True, text=True, timeout=120)

    def called(self) -> str:
        return self.calls.read_text(encoding="utf-8") if self.calls.is_file() else ""

    def test_without_a_target_it_reaches_nothing_and_says_how_to_name_one(self) -> None:
        done = self.status(None)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.called(), "")
        self.assertIn("ORGANISM_HOST", done.stderr)
        self.assertIn("deploy/host.local", done.stderr)

    def test_the_target_comes_from_the_local_file(self) -> None:
        (self.base / "deploy" / "host.local").write_text("# the machine the organism runs on\n\nbox-one.invalid\n", encoding="utf-8")
        self.status(None)
        self.assertIn(" box-one.invalid ", self.called())

    def test_the_environment_wins_over_the_local_file(self) -> None:
        (self.base / "deploy" / "host.local").write_text("box-one.invalid\n", encoding="utf-8")
        self.status("box-two.invalid")
        self.assertIn(" box-two.invalid ", self.called())
        self.assertNotIn("box-one.invalid", self.called())

    def test_an_empty_local_file_is_no_target(self) -> None:
        (self.base / "deploy" / "host.local").write_text("\n# nothing yet\n", encoding="utf-8")
        done = self.status(None)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.called(), "")

    def test_a_name_that_ssh_would_read_as_an_option_is_refused(self) -> None:
        for host in ("-oProxyCommand=calc", "-v"):
            with self.subTest(host=host):
                done = self.status(host)
                self.assertNotEqual(done.returncode, 0)
                self.assertEqual(self.called(), "")
                self.assertIn("starts with -", done.stderr)
        (self.base / "deploy" / "host.local").write_text("-oProxyCommand=calc\n", encoding="utf-8")
        done = self.status(None)
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.called(), "")

    def test_push_copies_to_the_named_machine(self) -> None:
        """The name is found inside $(...) subshells too, so the copy (outside them) must still know it."""
        answering_ssh = '#!/bin/sh\necho "ssh $*" >> "$FAKE_CALLS"\necho "C:\\\\Org"\n'
        (self.base / "fakes" / "ssh").write_text(answering_ssh, encoding="utf-8", newline="\n")
        (self.base / "fakes" / "scp").write_text('#!/bin/sh\necho "scp $*" >> "$FAKE_CALLS"\n', encoding="utf-8", newline="\n")
        (self.base / "deploy" / "host.local").write_text("box-one.invalid\n", encoding="utf-8")
        identity = ("-c", "user.name=test", "-c", "user.email=test@example.invalid")
        for args in (("init", "-q"), ("add", "-A"), ("commit", "-q", "-m", "state")):
            subprocess.run(["git", *identity, *args], cwd=self.base, check=True, capture_output=True)
        self.run_command(None, "push")
        copies = [line for line in self.called().splitlines() if line.startswith("scp ")]
        self.assertEqual(len(copies), 1, self.called())
        self.assertIn(" box-one.invalid:C:/Org/_deploy.zip", copies[0])

    def test_the_local_file_is_never_committed(self) -> None:
        ignored = (PROJECT / ".gitignore").read_text(encoding="utf-8").split()
        self.assertIn("deploy/host.local", ignored)


if __name__ == "__main__":
    unittest.main()
