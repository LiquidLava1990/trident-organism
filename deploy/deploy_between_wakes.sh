#!/usr/bin/env bash
# Deploys the committed main to the organism's machine in the gap between two wakes, so no
# wake is cut short: holds the next wake with the owner's pause, waits for
# proof that the runner stands at that pause, stops it, takes its own hold
# off, pushes, runs setup and doctor, and starts it again.
#
# Why a hold. The organism tunes its own rest between wakes (wake_interval_s,
# down to 0), so a rest is not something a poll can count on seeing. And a
# "sleeping" or "paused" on the dashboard is no proof by itself: the runner
# keeps that word while it prepares the next wake. The proof is a "paused"
# the runner wrote after the hold: its held_at is later than the hold, or (a
# build that does not say held_at yet) another state was read in between.
#
# Usage (from Git Bash on the build machine):
#   deploy/deploy_between_wakes.sh [max minutes to wait for the wake to end, default 180]
#
# Nothing is stopped if the proof never comes: the script says so, takes its
# hold off and exits 1. Resume pressed on the dashboard during the wait wins:
# nothing is stopped. An owner's own pause is left on, so the new build starts
# paused. An organism that was already stopped gets the new build and stays
# stopped: whoever stopped it starts it. Exit code 0 only when every step
# succeeded.
#
# Two windows are left open, both an owner's press in the same moment as a
# step here. Resume pressed in the second between the last look and the stop
# lets a wake begin, and the stop then cuts it: the runner voids such a wake
# at its next start, so nothing false is recorded. Stop pressed in the
# milliseconds in which the deploy takes its own hold off is taken off with
# it: the dashboard then shows the organism running, and Stop works again.
#
# For tests: ORGANISM_DEPLOY_HELPER (a stand-in for deploy_remote.sh),
# ORGANISM_DEPLOY_POLL_S (seconds between two looks at the live state) and
# ORGANISM_DEPLOY_STOP_POLL_S (seconds between two looks for the stop).
set -u

max_minutes="${1:-180}"
here="$(cd "$(dirname "$0")" && pwd)"
if [ -n "${ORGANISM_DEPLOY_HELPER+set}" ] && [ -z "$ORGANISM_DEPLOY_HELPER" ]; then
  echo "ORGANISM_DEPLOY_HELPER is set but empty. Unset it, or name the stand-in script. Nothing was done."
  exit 1
fi
helper="${ORGANISM_DEPLOY_HELPER-$here/deploy_remote.sh}"
poll_s="${ORGANISM_DEPLOY_POLL_S:-15}"
stop_poll_s="${ORGANISM_DEPLOY_STOP_POLL_S:-5}"
STOP_LOOKS=60  # with the default 5 seconds between looks: 5 minutes for a runner that sleeps or stands at the pause
remote() { bash "$helper" "$@"; }
last_line() { tr -d '\r' | tail -n 1; }
later() { awk -v a="$1" -v b="$2" 'BEGIN { exit !(a + 0 > b + 0) }'; }

# One status read into: state ("stopped" for no runner, "retry" for a status
# that did not parse or names no state), wake, flag (on or off: the pause
# flag) and held_at (when the runner last stood at the pause, on its own
# clock; 0 if never said). No field is ever empty: read would shift the rest.
read_live() {
  local line
  line="$(remote status 2>/dev/null | python -I -c "
import json, sys
text = sys.stdin.read()
try:
    status = json.loads(text[text.index('{'):])
except ValueError:
    print('retry\t0\toff\t0'); sys.exit()
live = status.get('live') or {}
state = (live.get('state') or 'retry') if status.get('running') else 'stopped'
print('%s\t%s\t%s\t%s' % (state, live.get('wake'), 'on' if status.get('paused') else 'off', live.get('held_at') or 0))
")"
  IFS=$'\t' read -r state wake flag held_at <<< "$line"
  state="${state:-retry}"
}

listening() { remote where 2>/dev/null | tr -d '\r' | awk '$1 == "running" { print $2 }'; }

step() {
  echo "== $1"
  remote "$1" 2>&1 | tail -n "${2:-6}"
  local code="${PIPESTATUS[0]}"
  echo "$1 exit $code"
  return "$code"
}

# Takes the deploy's own hold off, once. Fails when its pause may still be on.
held=no
release_hold() {
  [ "$held" = yes ] || return 0
  held=no
  local answer
  answer="$(remote release 2>&1 | last_line)"
  case "$answer" in
    released) return 0 ;;
    'paused by its owner'*) echo "the owner paused it meanwhile: that pause is left on."; return 0 ;;
  esac
  echo "the deploy's hold was not taken off ($answer). The organism stays paused until Resume is pressed on its dashboard, or: deploy/deploy_remote.sh release"
  return 1
}
trap release_hold EXIT

# Sets held (whether the pause is the deploy's own) and held_since (the
# target's clock at the hold). held is set before the call: a hold whose
# answer is lost on the way is still taken off at exit.
hold_next_wake() {
  local answer
  held=yes
  answer="$(remote hold 2>&1 | last_line)"
  case "$answer" in
    'held '*) ;;
    'already paused '*) held=no; echo "the owner's pause is on: it is left on, so the new build starts paused." ;;
    *) echo "could not hold the next wake ($answer). Nothing was stopped."; return 1 ;;
  esac
  held_since="${answer##* }"
}

# Returns 0 once the runner provably stands at the pause, or is gone.
wait_for_held_runner() {
  local deadline moved=no
  hold_next_wake || return 1
  deadline=$(( $(date +%s) + max_minutes * 60 ))
  while :; do
    read_live
    [ "$state" = stopped ] && return 0
    if [ "$state" != retry ] && [ "$flag" = off ]; then
      echo "the pause was taken off on the dashboard while the deploy waited, and Resume wins. Nothing was stopped."
      return 1
    fi
    case "$state" in
      paused*) { later "$held_at" "$held_since" || [ "$moved" = yes ]; } && return 0 ;;
      retry) ;;
      *) moved=yes ;;
    esac
    if [ "$(date +%s)" -ge "$deadline" ]; then
      echo "no wake-free moment could be proven in $max_minutes minutes (last state: $state $wake). Nothing was stopped."
      return 1
    fi
    sleep "$poll_s"
  done
}

stop_runner() {
  remote stop 2>&1 | tail -n 2
  for _ in $(seq 1 "$STOP_LOOKS"); do
    [ "$(listening)" = "False" ] && return 0
    sleep "$stop_poll_s"
  done
  echo "the organism did not stop after $STOP_LOOKS looks, $stop_poll_s seconds apart. Nothing was pushed; it is still running the old build."
  return 1
}

read_live
left_stopped=''
if [ "$state" = stopped ]; then
  left_stopped="it was already stopped before this deploy, so it is left stopped."
else
  wait_for_held_runner || exit 1
  if [ "$state" = stopped ]; then
    left_stopped="it stopped by itself while the deploy waited, so it is left stopped. Its logs say why."
  else
    echo "state at stop: $state $wake $(date '+%Y-%m-%d %H:%M:%S %Z')"
    stop_runner || exit 1
  fi
fi
[ "$(listening)" = "False" ] || { echo "the dashboard still answers though no runner is reported. Nothing was pushed."; exit 1; }
failed=0
release_hold || failed=1

start_again() {
  if [ -n "$left_stopped" ]; then
    echo "$left_stopped Start it with: deploy/deploy_remote.sh start"
    return 0
  fi
  step start 4
}

if ! step push 2; then
  echo "push failed, so the build on the organism's machine is the old one."
  start_again
  exit 1
fi
step setup 4 || failed=1
step doctor 4 || failed=1
[ "$failed" = 0 ] || echo "a step failed (see above). The runner checks its own setup at start and says so on the dashboard."
start_again || failed=1
remote where 2>&1 | tail -n 4
date '+%Y-%m-%d %H:%M:%S %Z'
exit "$failed"
