#!/usr/bin/env bash
# Waits until the organism has finished wake N (or is no longer running), then
# prints what a checkpoint needs: journal, drives, Driver, loops, speed, world.
# The experiment is checked every 10 wakes (LEDGER.md), so N is 10, 20, 30...
#
# Usage (from Git Bash on the build machine):
#   deploy/wait_for_wake.sh <wake number> [max minutes, default 720]
#
# It polls the runner's own status, which needs no owner key, and asks the
# dashboard for the full report once at the end.
set -u

want="${1:?give the wake number to wait for, for example 10}"
max_minutes="${2:-720}"
here="$(cd "$(dirname "$0")" && pwd)"

finished() {
  bash "$here/deploy_remote.sh" status 2>/dev/null | python -I -c "
import json, sys
text = sys.stdin.read()
try:
    status = json.loads(text[text.index('{'):])
except ValueError:
    print('retry'); sys.exit()
if not status.get('running'):
    print('stopped'); sys.exit()
done = int((status.get('last_wake') or {}).get('wake') or 0)
print('done' if done >= int(sys.argv[1]) else 'wait')
" "$want"
}

deadline=$(( $(date +%s) + max_minutes * 60 ))
verdict='wait'
stopped_polls=0  # a deploy stops the organism for a few minutes: only a long stop ends the wait
while [ "$(date +%s)" -lt "$deadline" ]; do
  verdict="$(finished)"
  if [ "$verdict" = stopped ]; then stopped_polls=$(( stopped_polls + 1 )); else stopped_polls=0; fi
  [ "$verdict" = done ] && break
  [ "$stopped_polls" -ge 20 ] && break
  sleep 60
done
echo "stopped waiting: $verdict at $(date '+%Y-%m-%d %H:%M:%S %Z')"

bash "$here/deploy_remote.sh" report 2>&1 | python -I -c "
import json, sys
text = sys.stdin.read()
try:
    report = json.loads(text[text.index('{'):])
except ValueError:
    print('the dashboard gave no report:', text[:400]); sys.exit(1)
live = report.get('live') or {}
print('live', {key: live.get(key) for key in ('state', 'wake', 'urge', 'tool')}, 'paused', report.get('paused'))
print('alarms', json.dumps(report.get('alarms')))
for row in (report.get('journal') or [])[::-1]:
    print('W%-3s %s %-11s %-8s %-7s %6.1f min calls=%-4s %s' % (
        row.get('wake'), row.get('time'), row.get('urge'), row.get('verdict'), row.get('label') or '',
        float(row.get('wall_s') or 0) / 60, row.get('model_calls'), (row.get('reason') or '')[:90]))
    print('      did:', (row.get('did') or '')[:420].replace('\n', ' '))
drives = report.get('drives') or {}
print('drives', ' '.join('%s=%s' % (drive['name'], drive['level']) for drive in drives.get('drives', [])))
print('questions', json.dumps(drives.get('questions')))
driver = report.get('driver') or {}
print('driver runs', driver.get('runs'), '| next run after wake', driver.get('next_run_wake'), '| position:', driver.get('position'))
print('driver directive:', (driver.get('directive') or '')[:700])
for line in driver.get('interventions') or []:
    print('driver:', str(line)[:420].replace('\n', ' '))
print('loops', json.dumps(report.get('loops'))[:1200])
print('speed', json.dumps(report.get('speed')))
print('world', json.dumps(report.get('world'))[:1500])
vitals = report.get('vitals') or {}
print('vitals score', vitals.get('score_passing'), '/', vitals.get('score_total'), 'size', vitals.get('size_bytes'), 'ram', vitals.get('ram'))
print('quarantine', json.dumps(report.get('quarantine'))[:300])
for item in (report.get('outbox') or [])[:12]:
    print('outbox:', item.get('name'))
"
