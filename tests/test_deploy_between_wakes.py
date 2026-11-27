"""deploy/deploy_between_wakes.sh run against a stand-in for deploy_remote.sh (F30).

The organism tunes its own rest between wakes (wake_interval_s, down to 0), so a deploy that waits to see it asleep
can miss every gap. The deploy holds the next wake with the owner's pause instead, stops the runner only on proof that
it stands at that pause, and takes its own hold off again.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

SCRIPT = Path(__file__).resolve().parent.parent / "deploy" / "deploy_between_wakes.sh"
GIT_ROOT_DEPTH = 3  # git.exe sits at most this many folders under the Git install that also holds bin/bash.exe
HELD_SINCE = 100.0  # the stand-in's clock at the hold
UNREACHABLE_HOST = "deploy-test.invalid"  # were a test ever to fall through to the real helper, it reaches nothing

STAND_IN = r'''#!/usr/bin/env bash
# Stand-in for deploy_remote.sh: logs each command and answers from the files next to it.
here="$(cd "$(dirname "$0")" && pwd)"
echo "$1" >> "$here/calls.log"
case "$1" in
  status)
    asked="$(grep -c '^status$' "$here/calls.log")"
    lines="$(wc -l < "$here/states.txt")"
    [ "$asked" -gt "$lines" ] && asked="$lines"
    answer="$(sed -n "${asked}p" "$here/states.txt")"
    case "$answer" in *'"running": false'*) echo False > "$here/listening.txt" ;; esac
    echo "$answer" ;;
  where) echo "running $(cat "$here/listening.txt")" ;;
  stop) [ -e "$here/stop_ignored" ] || echo False > "$here/listening.txt" ;;
  hold) cat "$here/hold_answer.txt" ;;
  release) cat "$here/release_answer.txt" ;;
esac
[ -e "$here/fail_$1" ] && exit 1
exit 0
'''

Live = dict[str, object] | str | None  # one status the stand-in gives: None is "no runner", text is given as it is


def find_bash() -> str | None:
    """Git's own bash on Windows (a bare 'bash' there may be the WSL launcher), else bash on PATH."""
    if os.name != "nt":
        return shutil.which("bash")
    git = shutil.which("git")
    if not git:
        return None
    for root in list(Path(git).resolve().parents)[:GIT_ROOT_DEPTH]:
        candidate = root / "bin" / "bash.exe"
        if candidate.is_file():
            return str(candidate)
    return None


def live(state: str, flag: bool = True, held_at: float | None = None) -> Live:
    """A running organism's status: its live state, whether the pause flag is on, and when it last stood at the pause
    (None for a build that does not say)."""
    shown: dict[str, object] = {"state": state, "wake": 98}
    if held_at is not None:
        shown["held_at"] = held_at
    return {"running": True, "paused": flag, "live": shown}


def status_line(state: Live) -> str:
    if isinstance(state, str):
        return state
    return json.dumps(state or {"running": False})


WAKING = live("waking")
HELD = live("paused", held_at=HELD_SINCE + 50)  # a "paused" the runner wrote after the hold
BASH = find_bash()


@unittest.skipUnless(BASH, "needs bash (Git for Windows, or bash on PATH)")
class DeployCase(unittest.TestCase):
    """A folder holding the stand-in and its answers; deploy() runs the real script against it."""

    def setUp(self) -> None:
        self.folder = Path(tempfile.mkdtemp(prefix="deploy_between_wakes_"))
        self.addCleanup(shutil.rmtree, self.folder, ignore_errors=True)
        self.put("remote.sh", STAND_IN)
        self.put("hold_answer.txt", f"held {HELD_SINCE}\n")
        self.put("release_answer.txt", "released\n")

    def put(self, name: str, text: str = "") -> None:
        (self.folder / name).write_text(text, encoding="utf-8", newline="\n")

    def environment(self) -> dict[str, str]:
        environment = dict(os.environ)
        environment["PATH"] = str(Path(sys.executable).parent) + os.pathsep + environment.get("PATH", "")
        environment["ORGANISM_HOST"] = UNREACHABLE_HOST
        environment["ORGANISM_DEPLOY_HELPER"] = (self.folder / "remote.sh").as_posix()
        environment["ORGANISM_DEPLOY_POLL_S"] = "0"
        environment["ORGANISM_DEPLOY_STOP_POLL_S"] = "0"
        return environment

    def deploy(self, states: list[Live], minutes: int = 1, **changed: str) -> tuple[int, list[str], str]:
        """Runs the deploy over the given statuses (the last one repeats). Returns its exit code, the commands it gave
        the stand-in (without the 'where' reads) and what it printed. changed overrides environment variables."""
        self.put("states.txt", "".join(status_line(state) + "\n" for state in states))
        self.put("listening.txt", "True\n")
        done = subprocess.run([BASH, SCRIPT.as_posix(), str(minutes)], env=self.environment() | changed,
                              capture_output=True, text=True, timeout=300)
        log = self.folder / "calls.log"
        calls = [call for call in log.read_text(encoding="utf-8").split() if call != "where"] if log.is_file() else []
        return done.returncode, calls, done.stdout + done.stderr


class HoldAndProofTests(DeployCase):
    def test_a_running_wake_is_waited_out_under_a_hold_and_the_hold_is_taken_off(self) -> None:
        code, calls, said = self.deploy([WAKING, WAKING, WAKING, HELD])
        self.assertEqual(calls, ["status", "hold", "status", "status", "status", "stop", "release", "push", "setup", "doctor", "start"], said)
        self.assertEqual(code, 0, said)

    def test_a_rest_is_not_a_gap_even_after_the_hold(self) -> None:
        """The runner still says "sleeping" while it prepares the next wake, so the word proves nothing."""
        code, calls, said = self.deploy([WAKING, live("sleeping"), live("sleeping"), HELD])
        self.assertEqual(calls[:6], ["status", "hold", "status", "status", "status", "stop"], said)
        self.assertEqual(code, 0, said)

    def test_a_paused_older_than_the_hold_is_not_proof(self) -> None:
        """Resume pressed a moment before the deploy: the runner is on its way into a wake and still says "paused"."""
        stale = live("paused", held_at=HELD_SINCE - 1)
        code, calls, said = self.deploy([stale, stale, stale, HELD])
        self.assertEqual(calls[:6], ["status", "hold", "status", "status", "status", "stop"], said)
        self.assertEqual(code, 0, said)

    def test_a_build_that_does_not_say_held_at_is_proven_by_a_state_read_in_between(self) -> None:
        code, calls, said = self.deploy([WAKING, WAKING, live("paused")])
        self.assertEqual(calls[:5], ["status", "hold", "status", "status", "stop"], said)
        self.assertEqual(code, 0, said)

    def test_a_build_that_does_not_say_held_at_and_only_ever_says_paused_is_never_stopped(self) -> None:
        code, calls, said = self.deploy([live("paused")], minutes=0)
        self.assertEqual(calls, ["status", "hold", "status", "release"], said)
        self.assertEqual(code, 1, said)
        self.assertIn("Nothing was stopped", said)

    def test_a_state_read_before_the_hold_proves_nothing_for_a_build_that_does_not_say_held_at(self) -> None:
        code, calls, said = self.deploy([WAKING, live("paused")], minutes=0)
        self.assertEqual(calls, ["status", "hold", "status", "release"], said)
        self.assertEqual(code, 1, said)

    def test_a_held_at_on_a_state_that_is_not_paused_is_not_proof(self) -> None:
        code, calls, said = self.deploy([WAKING, live("waking", held_at=HELD_SINCE + 50), HELD])
        self.assertEqual(calls[:5], ["status", "hold", "status", "status", "stop"], said)
        self.assertEqual(code, 0, said)

    def test_a_status_that_does_not_parse_is_read_again(self) -> None:
        code, calls, said = self.deploy([WAKING, "ssh: connection reset", HELD])
        self.assertEqual(calls[:5], ["status", "hold", "status", "status", "stop"], said)
        self.assertEqual(code, 0, said)

    def test_a_status_without_a_state_is_no_state_read_in_between(self) -> None:
        """An empty or missing state must not shift the fields after it, nor count as the runner having moved on."""
        nameless: Live = {"running": True, "paused": True, "live": {"wake": 98}}
        for unnamed in (live(""), nameless):
            with self.subTest(status=unnamed):
                (self.folder / "calls.log").unlink(missing_ok=True)
                code, calls, said = self.deploy([WAKING, unnamed, live("paused"), None])
                self.assertNotIn("stop", calls, said)
                self.assertIn("stopped by itself", said)

    def test_a_quarantine_pause_is_a_pause(self) -> None:
        code, calls, said = self.deploy([WAKING, live("paused: quarantine over its limit", held_at=HELD_SINCE + 5)])
        self.assertEqual(calls[:4], ["status", "hold", "status", "stop"], said)
        self.assertEqual(code, 0, said)

    def test_a_wake_that_never_ends_stops_nothing_and_the_hold_is_taken_off(self) -> None:
        code, calls, said = self.deploy([WAKING], minutes=0)
        self.assertEqual(calls, ["status", "hold", "status", "release"], said)
        self.assertEqual(code, 1, said)
        self.assertIn("Nothing was stopped", said)


class OwnerTests(DeployCase):
    def test_the_owners_own_pause_is_left_on(self) -> None:
        self.put("hold_answer.txt", f"already paused {HELD_SINCE}\n")
        code, calls, said = self.deploy([live("paused", held_at=HELD_SINCE - 1), HELD])
        self.assertEqual(calls, ["status", "hold", "status", "stop", "push", "setup", "doctor", "start"], said)
        self.assertEqual(code, 0, said)

    def test_resume_pressed_during_the_wait_wins_and_nothing_is_stopped(self) -> None:
        code, calls, said = self.deploy([WAKING, WAKING, live("waking", flag=False)])
        self.assertEqual(calls, ["status", "hold", "status", "status", "release"], said)
        self.assertEqual(code, 1, said)
        self.assertIn("Resume wins", said)

    def test_a_pause_the_owner_set_over_the_hold_is_left_on_and_is_no_failure(self) -> None:
        self.put("release_answer.txt", "paused by its owner: left on\n")
        code, calls, said = self.deploy([WAKING, HELD])
        self.assertEqual(calls, ["status", "hold", "status", "stop", "release", "push", "setup", "doctor", "start"], said)
        self.assertEqual(code, 0, said)


class FailureTests(DeployCase):
    def test_a_hold_whose_answer_was_lost_is_still_taken_off(self) -> None:
        """The flag may have been written before the connection dropped: the deploy must not leave it behind."""
        self.put("hold_answer.txt", "ssh: connection reset\n")
        code, calls, said = self.deploy([WAKING])
        self.assertEqual(calls, ["status", "hold", "release"], said)
        self.assertEqual(code, 1, said)
        self.assertIn("Nothing was stopped", said)

    def test_a_hold_that_could_not_be_taken_off_fails_the_deploy_and_says_how_to_lift_it(self) -> None:
        self.put("release_answer.txt", "ssh: connection reset\n")
        code, calls, said = self.deploy([WAKING, HELD])
        self.assertEqual(calls, ["status", "hold", "status", "stop", "release", "push", "setup", "doctor", "start"], said)
        self.assertEqual(code, 1, said)
        self.assertIn("deploy_remote.sh release", said)

    def test_a_runner_that_does_not_stop_gets_no_push_and_the_hold_is_taken_off(self) -> None:
        self.put("stop_ignored")
        code, calls, said = self.deploy([WAKING, HELD])
        self.assertEqual(calls, ["status", "hold", "status", "stop", "release"], said)
        self.assertEqual(code, 1, said)
        self.assertIn("Nothing was pushed", said)

    def test_a_failed_push_starts_the_old_build_again(self) -> None:
        self.put("fail_push")
        code, calls, said = self.deploy([WAKING, HELD])
        self.assertEqual(calls, ["status", "hold", "status", "stop", "release", "push", "start"], said)
        self.assertEqual(code, 1, said)

    def test_a_failed_setup_still_starts_the_organism_and_fails_the_deploy(self) -> None:
        self.put("fail_setup")
        code, calls, said = self.deploy([WAKING, HELD])
        self.assertEqual(calls[-4:], ["push", "setup", "doctor", "start"], said)
        self.assertEqual(code, 1, said)

    def test_an_empty_stand_in_name_never_falls_through_to_the_real_machine(self) -> None:
        code, calls, said = self.deploy([WAKING], ORGANISM_DEPLOY_HELPER="")
        self.assertEqual(calls, [], said)
        self.assertEqual(code, 1, said)
        self.assertIn("Nothing was done", said)


class StoppedTests(DeployCase):
    def test_an_organism_that_was_already_stopped_is_updated_and_left_stopped(self) -> None:
        code, calls, said = self.deploy([None])
        self.assertEqual(calls, ["status", "push", "setup", "doctor"], said)
        self.assertEqual(code, 0, said)
        self.assertIn("already stopped before this deploy", said)

    def test_an_organism_that_stops_by_itself_during_the_wait_is_updated_and_left_stopped(self) -> None:
        code, calls, said = self.deploy([WAKING, WAKING, None])
        self.assertEqual(calls, ["status", "hold", "status", "status", "release", "push", "setup", "doctor"], said)
        self.assertEqual(code, 0, said)
        self.assertIn("stopped by itself", said)


if __name__ == "__main__":
    unittest.main()
