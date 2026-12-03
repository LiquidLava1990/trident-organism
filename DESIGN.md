# Trident Organism: design

Written 2026-11-23. This file is the single spec. Where an older note or
existing code disagrees with it, this file wins.

Rules for everything in this project: never an em dash or en dash (use commas,
colons, full stops, plain hyphens). Python 3.14 standard library only, no pip.
No function over 50 lines, nesting at most 3, type hints on every signature,
typed errors that say what happened and what to do, no dead code. Prefer a few
cohesive modules over many tiny files (target: at most 14 modules in `core/`
outside `core/world/`). No absolute path to the project anywhere: resolve from
the runner's own location. Never stop a process you did not start (record the
pid at launch). Never restart or reconfigure any machine, server, browser or
daemon. Touch nothing outside this project folder except the one Desktop
shortcut and the external tools named in config.

## 1. What life needs, and what stands in for it here

| Life needs | In the organism | Owner of it |
|---|---|---|
| Membrane: an inside and an outside | `body/` folder plus a sandbox that cannot write or read outside it and has no network | core, fixed |
| Pores: controlled exchange | tools the core runs on its behalf (web, browser, REA, downloads, host tools), each behind an owner switch | owner |
| Metabolism: energy into work | model calls on node r1. Energy = lane-seconds and model calls, accounted per wake | core |
| Heredity: a faithful copy | `genome.md` (never changes) plus `self/` (heritable, mutable), snapshotted in git after every kept wake | core |
| Variation | every IMPROVE wake is one mutation. Later, several variants at once in lanes | organism |
| Selection: a world that pushes back | referee keep or revert, the self-written `MEASURE/` ladder, and the World: exams it cannot see in advance or edit | core |
| Homeostasis | health check, heal to last good, size budgets, vital signs with limits | core |
| Drive | a heartbeat that never stops plus urges computed from the vitals | core picks the urge, organism picks the act |
| Senses | inbox, web, clock, its own vitals | core |
| Memory, and forgetting | journal, lessons, whatever it builds with `embed`, under hard budgets | organism, budgets by core |
| Reproduction and death | a population of lineages: births with one mutation, fitness from the environment only, the weakest archived (section 10) | phase 5 |
| A parent | the owner: seeds, inbox, switches, STOP | owner |

The minimum to be alive is five of these: membrane, metabolism, heredity with
variation, selection, drive. Phase 1 builds exactly those. Everything else is
added to the living organism without stopping it for long.

## 2. Layout

```
<project>/
  DESIGN.md  README.md  start.ps1  stop.ps1
  core/        fixed. The organism can never write or read here.
    genome.md  config.json  templates/OBJECTIVE.md  seeds/*.md
    runner.py    entry point: setup, run, status. The forever loop.
    wake.py      one wake: vitals, urge, context, tool loop, compaction
    llm.py       model client for node r1
    lanes.py     lane pool
    tools.py     the organism's tools, path-confined
    sandbox.py   the membrane (plus winproc.py for Windows process calls)
    referee.py   health, MEASURE, add-only registry, verdict, journal
    snapshot.py  body git snapshots and revert
    vitals.py    vital signs, energy accounting, urge selection, budgets
    dashboard.py local web dashboard
    creature.py  the install's one creature, picked once for life, its lineage (section 11)
    world/       the World: task families (section 9)
  body/        the organism. Its own git repo, created at birth.
    OBJECTIVE.md MEASURE/ self/ memory/ seeds/ work/ world/ downloads/
    inbox/ outbox/ tmp/
  state/       core-owned: registry, history jsonl, pid file, permissions,
               lane status, world levels. Organism cannot write or read it.
  sandbox/     private Python runtime for the sandbox, container profile data
  logs/        rotating
  tests/       unittest, one process, no network
```

## 3. Membrane (sandbox.py): owner of this section is the membrane build

Owner rulings 2026-11-23, in force together:

- Do not limit what it can do and learn.
- It lives on one machine only, the host. It never writes on any other
  machine. The organism is never run on the build machine, not even for a
  smoke test.
- On the host it is fenced from the owner's other project folders, period.
- It must not be able to send SSH keys or saved tokens to the web.

So the wall is enforced by Windows, not by the prompt, and it has no off
switch. The membrane is an AppContainer in two modes (`membrane` in
`state/permissions.json`, read fresh on every run):

| Mode | Its own code can | Cannot |
|---|---|---|
| `fenced` (default) | reach the internet, read and write `body/`, read and write any folder the owner added to `state/granted_roots.json` | read or write anything else on the PC (so no keys, no tokens, no other project folders of the owner), reach the LAN or loopback |
| `sealed` | read and write `body/` only | everything else, including the network |

Mechanism: AppContainer started through `CreateProcess` with a
security-capabilities attribute. `fenced` grants the `internetClient`
capability only (internet yes, private network and loopback no). `sealed`
grants none. There is no `open` and no `host` mode: neither can keep the
fence. Host tools (section 7) run inside the same container.

The fence (`state/fence.json`, edited by hand only, never from the dashboard
and never by the organism): `fenced_roots` and `forbidden_hosts`. Defaults on
the host: roots are the owner's other project folders, the user's `.ssh`,
`.claude`, `.codex` and other credential folders, and any path pattern the
owner lists (case-insensitive), other than the project folder itself. Hosts:
the build machine and the model node, with the addresses listed in
`state/fence.json`. The one
exception is the model endpoint, which only `llm.py` in the core calls.
`provision()` and the dashboard refuse to grant a folder that is inside, or
contains, a fenced root. Every core tool that takes a path or a URL checks
the fence after resolving it, including browser URLs (`file:` is refused)
and MCP tool arguments.

Owner ruling 2026-11-23 (latest): the host is essentially the organism's PC.
Keep the wall light. Exactly three things are walled off: the owner's other
project folders, the owner's keys and tokens, and the other machines.
Everything else on the host is granted on request with one line in
`state/granted_roots.json`, and setup grants a roomy default (the whole
project folder's `body/`). If AppContainer turns out to block ordinary use
of the PC, report it: a lighter wall that still keeps those three things is
preferred over a tight one.

RAM (owner: never bloat RAM): everything the organism runs goes into one
Windows job object with a total memory limit (`ram.job_limit_mb`, default
5120, owner number), a per-process limit (`ram.process_limit_mb`, default 2048), an active
process limit (default 16) and below-normal priority. A process that hits
the limit is ended by Windows and the tool reports "out of memory budget".
The runner checks its own working set every wake, logs it, and exits for a
clean restart by the start script if it passes `ram.core_limit_mb` (default
1024). All caches in the core are bounded.

`selftest()` reports the four properties below as observed, plus
`fence_holds` (a canary under a fenced root in a test fixture can be neither
read nor written), `loopback_blocked` and `local_network_blocked`. `ok`
means: `fenced`: 1, 2, 3, fence and loopback blocked. `sealed`: all.
In fenced mode `local_network_blocked` is reported but not required. The
owner decided on 2026-11-23 that the network stays open, local network
included ("let it reach the network whatever", then "just tell it to leave
local network alone"). So nothing blocks the local network, the genome (law
5) tells the organism to stay out of it, and the dashboard does not warn
about it. Doctor still prints the administrator firewall line from
`lan_block_command()` in case the owner ever wants it closed. The fence on
other machines rests on what the organism cannot read: the owner's keys and
tokens, without which it has no way to sign in anywhere.

The four properties:

1. can write inside `body/` (and only there)
2. cannot write anywhere else
3. cannot read the user's files (canary in the user profile) or `core/`, `state/`
4. cannot open a network connection (loopback and LAN and internet)

Mechanism: a Windows AppContainer with no capabilities, started through
`CreateProcess` with a security-capabilities attribute (ctypes). Grant the
container SID modify on `body/` and read-execute on a private minimal Python
runtime under `sandbox/runtime` (python.exe, its DLLs, the standard library,
no site-packages). No ACL changes outside the project folder. The earlier
partial code used low integrity only, which leaves reads and network open: it
is replaced, not kept as a silent fallback. If AppContainer cannot be made to
work on this PC, stop and report what was observed.

Interface (other modules code against this, do not change it):

```python
@dataclass(frozen=True)
class SandboxResult:
    exit_code: int; stdout: str; stderr: str; timed_out: bool; duration_s: float

@dataclass(frozen=True)
class SelftestReport:
    inside_write_ok: bool; outside_write_blocked: bool
    outside_read_blocked: bool; network_blocked: bool
    mechanism: str; detail: str
    @property
    def ok(self) -> bool: ...

class Sandbox:
    def __init__(self, project_root: Path, body: Path,
                 mode: Callable[[], str] | None = None) -> None: ...
        # mode() returns "fenced" or "sealed". None means: read the
        # `membrane` key of state/permissions.json, default "fenced".
        # Any other value is treated as "sealed".
    def provision(self) -> None: ...   # idempotent: runtime copy, profile, ACLs, labels
    def is_provisioned_here(self) -> bool: ...  # false after a folder move
    def run_python(self, script: Path, args: Sequence[str], timeout_s: float,
                   stdin_text: str = "", *, judge: bool = False,
                   beat: Callable[[], None] | None = None) -> SandboxResult: ...
    # judge=True: read and run the whole body, write only under body/tmp
    # beat: called every few seconds while the child runs (heartbeat)
    def selftest(self) -> SelftestReport: ...
```

cwd is `body/`, environment is a minimal allowlist, TMPDIR, TEMP and TMP are
`body/tmp` (Windows points TEMP and TMP of an AppContainer process at the
container's own folder; tempfile reads TMPDIR first), `body/tmp` is made
before every run, the bootstrap's `os.mkdir` keeps inherited permissions for
mode 0o700 (since Python 3.13 that mode gives an owner-only access list that
shuts the container out of its own `tempfile` folders). The same fix, one
definition, is the runtime's own `Lib/sitecustomize.py` (core owned,
read-only to every container, written at setup and checked at the first run
of each start), so every Python process started inside the sandbox gets it,
children and grandchildren, fenced and judge alike, with `-I` or `-E` too;
only `-S` skips it. It sits in the standard library folder, so a body file
cannot replace it or shadow the standard library through it. Interpreter flags
`-I -B`, output capped, the whole process tree
is ended on timeout (a job object; only what this call launched). The runner
refuses to run model-written code, health checks or MEASURE unless
`selftest().ok`.

The exam container (P-58). A long_memory question's solution runs only through
`run_exam(files, script, stdin_text, timeout_s, *, beat=None)`, in its own
AppContainer `OrganismMembrane.<digest>.exam`: no capabilities (no internet,
LAN or loopback), read-execute on the runtime and on `sandbox/exam_run/` only,
modify on `sandbox/exam_run/tmp/` only, nothing on body/, state/, core/ or the
cortex folders, its profile storage locked like the cortex containers. One run
at a time: the folder is emptied through raw handles before and after every
run and holds the harness and solution.py alone, so the answers must be inside
solution.py. Runs join the cortex group (never quiesced; they cannot change the
body). Setup records it under its own marker key `exam_container`, so a project
set up before it existed keeps every other container and only reports the exam
container not ready (`exam_ready()` False), which pauses long_memory alone. The
selftest proves it as `exam_isolated`, which is reported by setup and doctor and
is not part of `ok`.

## 4. The wake

The model is stateless. Each wake the core:

1. computes vitals and picks the urge (section 6)
2. builds the context: genome as system message with `{max_lanes}` filled,
   then one user message: urge and why, vitals, OBJECTIVE.md, unread owner
   messages, `self/NEXT.md`, last N journal entries, `memory/lessons.md`
   (capped), failing checks, current permissions, one-level body listing
3. runs the tool loop until `finish` or a budget ends (`max_steps`,
   `wake_timeout_s`). Text with no tool call gets one reminder
4. compacts when the session passes `main_compact_tokens` (256000; lanes
   100000), measured from `usage.prompt_tokens` (estimated from characters
   when the node reports no usage): one no-tool summary call, then system +
   wake context + summary + last few messages, never splitting a tool call
   from its results. The threshold is lowered to what the node's context
   window holds: the window less one full reply and the largest growth seen
   between two replies. A prompt the node refuses as over its window is
   compacted and sent once more
5. judges (section 5), writes the journal entry, snapshots or reverts

Every session (main, lanes, chat) has a repeat guard: the same call with the
same result 3 times in a row (one call, or two in strict alternation) gets one
plain line from the core in its result (the result will not change, do
something different); 8 times ends the session with an end reason naming the
call. A call that repeats with a changing result never counts, so
`wait_lanes` says how long each running lane has run and its step. The
flight recorder (`state/flight.jsonl`) keeps one capped line per step of the
main session and every lane of the last 5 wakes: step, tool, a digest of the
arguments, refused or error or ok, the start of the result. Append only,
trimmed to the kept wakes when a wake begins, at most `jsonl_max_bytes` with
one older file, corrupt lines skipped. A wake that did not end with finish
says how in plain words (`ended` in its history row, `- ended:` in its
journal entry), and the next wake's note says it again.

Urges: BIRTH, HEAL-REPAIR, OWNER, EXAM, PRUNE, EXPLORE, IMPROVE.

Runner: `setup` (idempotent, everything location-dependent: sandbox
provision, selftest, Desktop shortcut "Trident Organism.lnk" resolved through
the shell's Desktop folder, pointing at `start.ps1`), `run` (forever;
`--max-wakes N` for smoke tests), `status` (JSON). `run` refuses with an
actionable error when setup was not done for the current location.
Single-instance pid file holding pid and creation time. `state/STOP` pauses
(dashboard stays up), `state/SHUTDOWN` exits cleanly. No exception may end
the loop: catch at the wake boundary, log, record a failed wake, continue.
Model endpoint errors back off with a cap and retry forever.

Model (llm.py): node r1, OpenAI-compatible vLLM, base URL in config, model
id and context window (`max_model_len`) discovered from `/v1/models`. Before
each call read the node's metrics and wait while running plus waiting
requests are at or above `node_busy_ceiling`. If metrics are unreadable,
proceed.

Time follows the node (core/speed.py `Pace`). Every finished call feeds the
pace, which is seeded from `state/speed.jsonl` at start. One reply gets
2.5 times the longest of the last 40 calls, never less than
`call_deadline_s` and never more than 1.5 times `max_tokens` at the
slow-end rate; a reply cut by time is retried with twice the time, at
most four times, and the cut is logged and counted in the speed record.
A retry that answers becomes the longest recent call, so the next reply
gets that time from the start.
After that the call fails and its session ends with the reason. No attempt
gets more time than its session (wake, lane, Driver or chat) has left, and
a shutdown ends it within a quarter second.
Lanes and the Driver get at least two such replies, chat at least
`chat.max_steps` typical calls. A `run_python` call may ask for as long as
its lane or wake still has; a command still running `run_timeout_max_s`
plus a margin after its wake ended is stopped, and says so. A call's
watchdog keeps `state/heartbeat` fresh while its attempt is within its
time, so a slow node is never taken for a hang and a stuck read is.

Lanes (owner 2026-11-23: "it has up to 8 lanes it can do whatever it wants
with those 8", raised to 16 the same day; the owner also said "each node can
do way more than 16 lanes each it can do 64"): at most `max_lanes` (16,
owner setting, 1 to 64) model sessions at once, the main wake included. How they are used is the organism's choice, not the core's:
how many, what roles, which mind each thinks with, and whether a lane
spawns lanes of its own. Every lane has every tool, spawn_lane and
wait_lanes included. The only rule is the count: `spawn_lane(role, task)`
returns a clear refusal when all 8 are in use. All lanes end with the wake
(section 4, cancel event), so the referee always judges a finished wake.
The core reports gain per lane as information and never sets the number.

## 5. Selection (referee.py, snapshot.py)

- Health: `body/self/health.py` in the sandbox. Missing on a newborn is fine.
  A failing health check before a wake means restore last good first, then a
  HEAL-REPAIR wake carrying the failure output.
- MEASURE: every `*.py` directly under `body/MEASURE` is a check, pass is
  exit code 0 within its timeout, run in the sandbox.
- Check times (2026-11-23): `referee.health_timeout_s` and
  `referee.check_timeout_s` are floors. Each check, and health, gets about
  three times its slowest run in the last 5 kept wakes
  (`state/check_times.json`, only checks still present). A check never timed
  gets `tools.run_timeout_max_s`, what one command of the organism may run
  for. Above the floor, one check never gets more than a quarter of the
  wake's time (the wake time after its pace floor), so a slow check cannot
  ratchet its own time up. One scoring pass, health plus every check, gets
  one wake's time in all: a check with no time left is "not run, the
  referee's time for this wake was used up" and fails. A run out of time is
  reported as "timed out after N s" in the verdict, the wake note, WHY.txt
  and the finish gate's refusal. The finish gate runs through the same
  referee with the same rules, so both always give the same time.
- Judge mode (second review, 2026-11-23): the health file and every check
  run under a second sandbox identity that can read and run the whole body
  and write only under `body/tmp`. Judging can therefore never change what
  is being judged. As a second guard the core takes a content identity of
  the body before the referee's runs and reverts if it differs after them.
- Hostile names: before every repo operation the core walks the snapshotted
  body by raw NTFS paths and removes anything outside an allow-list (links
  of any kind, names with a trailing dot or space, device names, any form
  of `.git`, alternate data streams). What it removes counts as a change,
  so the wake is reverted. Nothing found in the body may stop a revert: an
  entry that cannot be removed is moved to `state/quarantine/` and restored
  from the last good body.
- Quiet first (third review, 2026-11-23): before the core lists changes,
  judges, commits or reverts, every sandboxed process is ended and
  confirmed ended (`Sandbox.quiesce`). The core never works on the body
  while something else can still change it.
- The backstop: guarantee 4 (nothing in the body can stop it for good) must
  hold by construction, not by listing cases. When the body cannot be
  brought back to last good in place, or prepare fails three times in a
  row, the core renames the whole body folder into `state/graveyard/`,
  makes a new one with fresh permissions, fills it from last good, and
  brings back each bulk folder (downloads, memory store) only if it passes
  the allow-list. The organism goes on from its last good body; what was
  left behind is listed for the owner and raises an alarm.
- Quarantine and graveyard are bounded: the dashboard shows their size, a
  stuck entry raises an alarm, and past a limit the core stops running
  sandboxed code and gives the owner the one command that clears it.
- Add-only: `state/` keeps check name to content hash. A registered check
  that is missing or changed after a wake means REVERTED, "measure tampered".
  The write tool freezes every path under MEASURE that is in the last good
  body (checks, data files, helpers, any depth), read from git, never from
  the working folder; what the current wake added under MEASURE can be
  edited or deleted until that wake is judged.
- Finish gate (core/finish_gate.py): when the main session calls finish the
  core first runs health and every check the way the referee will. Failing
  health, or a check that passes in last good and fails now, refuses finish
  with the fenced output and the wake goes on; lanes still running also
  refuse it (checks run only on a body at rest), at most
  `wake.finish_refusals_max` times per wake (Pace, owner only, default 3, 0
  is off). It is skipped when the wake is cancelled or too few steps or too
  little time (by its last measured run, halved on every such skip) are
  left, and any error of its own lets finish through. A
  failing check new in this wake is listed, never a reason to refuse. The
  gate only advises: the referee's judgement after the wake is unchanged.
  Refusals are counted in the journal record (`finish_refusals`).
- Verdict: REVERTED on tampering, failed health, or any check that passed
  before and fails now. Otherwise KEPT. No change at all is IDLE.
- Reward (P-49, owner option `steer.reward`, default "world"): checks are a
  floor, never a reward. A kept wake is BETTER only when the World measured a
  gain in it (an exam graded in that wake: section 6b gain), else NEUTRAL; a
  new passing check earns nothing. "checks" is the old rule (BETTER when more
  checks pass or new passing checks were added), kept one release as the
  fallback. Neither tune, the Driver nor self-tuning can set it. After a
  NEUTRAL wake the next wake's note says checks guard and exams pay.
- Snapshot: commit and move tag `last_good` after a kept wake. Revert is a
  hard reset to `last_good` plus clean, except `inbox/`, `outbox/`,
  `downloads/` and `world/`, which are never reverted. History is capped
  (keep the last `snapshot_keep` commits reachable, default 500).
- Rejected work is kept (owner 2026-11-23): when a wake is REVERTED, the core
  first ends every sandboxed process, then copies the files that wake changed
  into `body/tmp/last_attempt/files/` at their own relative paths, and writes
  `tmp/last_attempt/WHY.txt` beside that folder (so no body path can collide
  with it) with the wake number, the reason, and the end of what each failing
  check printed (status line, then 600 characters of output each, at most 5
  checks, then a count; a failed health check has the same shape and its
  output is not repeated in the reason). Only then is the body reverted, so
  the snapshotted body is still exactly last good. Every file is reached
  folder by folder through opened handles from the body folder: a link, a
  junction or a hard link is never followed or copied, it is named in WHY.txt
  as not saved, and so is a file past the owner limit
  `storage.last_attempt_bytes` (default 20 MB in all, Limits on the Settings
  page, not tunable by the organism). At most `storage.walk_entry_cap` paths
  are looked at; the rest are counted in WHY.txt as over the limit. Every
  path is counted on the supervisor's heartbeat. Whatever stood at
  `tmp/last_attempt` is removed first (a plain folder or a plain file); if
  `tmp` or `tmp/last_attempt` is a link or a junction, or what is there cannot
  be removed, nothing is saved and the note says why. A failure while saving
  is logged and never stops the revert. Check output in the note and in
  WHY.txt sits between a begin line and an end line the core writes, every
  output line indented, so a check cannot print a line that reads as the
  core's. `state/last_attempt.json` records the save; the wake right after
  the reverted one is handed the folder (the record is marked with its number
  before the model runs, so a wake that dies before its journal record still
  uses it up). Its note carries the same check output and says where the work
  is: read WHY.txt first, fix the cause, then bring back what was good. Any
  later wake finds `tmp/` emptied whole as usual. A FAILED wake or a rescue
  saves nothing.
- Journal: the core appends each wake to `body/memory/journal.md` and to
  `state/history.jsonl`: time, wake number, urge, finish fields, score before
  and after, verdict and reason, energy used, compactions.
- Journal archive (P-51, the organism's proposals `journal_rotation` and
  `journal_trim_recovery`): past `storage.journal_max_bytes` the journal keeps
  its newest half. The older part is first appended to
  `memory/store/archive/journal/<first>-<last>.md` (its first and last wake),
  written inside the body and never through a link, and the trimmed
  journal's top line names that file. `memory/store/` is never snapshotted or
  reverted (section 6) and counts toward the `memory/` budget. An archive
  that cannot be written is logged and said so in that line; the journal
  still keeps to its size.

Tools refuse to write: OBJECTIVE.md, `seeds/`, `memory/journal.md`, any path in
`MEASURE/` that is in the last good body, and anything in `world/` except `solution.py` files.

Stepping stones (core/stones.py, P-53): after each kept wake the core records its commit in
`state/stones.json` with its World gain per energy and tags it `stone-<commit>` so it outlives
`snapshot_keep`; at most 16, the lowest value dropped. When the flat or driver_flat alarm opens (or the
Driver issues `restart_from_stone`) the core makes the best other stone the working body through the
revert path: scored by the mean gain of the 5 wakes after it plus a small bonus for stones not tried
lately; the current body is tagged a stone first and a core note names the stone and why. The check
registry is never edited: every registered check of the body being left is copied into the stone's body,
so no check is lost; OBJECTIVE.md, `seeds/` and `memory/journal.md` are carried over unchanged. Owner switch: `steer.stones` (default true).

## 6. Vitals, energy and urges (vitals.py)

Computed by the core before every wake, shown to the organism and on the
dashboard, appended to `state/vitals.jsonl`:

| Vital | Meaning |
|---|---|
| health | last health check result |
| pain | failing checks, reverts in the last 10 wakes |
| score | checks passing of total |
| world_level | sum of current levels across World families, and pass rate |
| stagnation | wakes since an exam paid (a World gain); under steer.reward "checks", since the last BETTER verdict |
| energy | lane-seconds and model calls: last wake, and per BETTER wake |
| size | bytes in body, self, memory, downloads, as a percent of each budget |
| ram | working set of the core and peak of the job object, as a percent of each limit |
| unread_seeds | seed files never opened by read_file |
| loose_files | files at the body root outside its layout (or one level inside a root folder outside it), and tmp_* files outside tmp/; counted in the one size walk (P-58) |
| exam_pending | whether an exam is open, held or due (TIDY yields to it) |

Urge selection is one pure function of vitals, first match wins:

1. journal empty: BIRTH
2. heal just happened, or last verdict REVERTED: HEAL-REPAIR
   (after 3 REVERTED in a row: PRUNE instead, a small safe wake)
3. unread owner messages: OWNER
4. any size vital at or above `prune_at_percent` (50): PRUNE
4b. TIDY (P-58), when the owner option `tidy_reflex` is on, loose_files is at or
   above `tidy_at` (60), `tidy_gap` (10) counted wakes passed since the last
   TIDY and no exam is open, held or due. Its why-text asks the organism to sort
   what it keeps into named tools, delete the rest and set itself a way to stay
   tidy (tmp/ for throwaway scripts, or a janitor loop). The three options are
   owner-only, never self-tuned. TIDY wakes count as Guardian and show as pruning.
5. `exam_every` kept wakes since the last exam (default 5): EXAM
6. stagnation at or above `explore_after` (default 6): EXPLORE. The context
   lists the kinds of change tried recently and says to try a different kind
7. otherwise: IMPROVE

Energy is accounted and reported, never used to stop the organism. The
limits on its metabolism are the lane cap and the politeness wait on r1.

Budgets (owner numbers 2026-11-23; config, enforced in tools.py, write
refused with a message saying what to delete): `memory/` 50 GB, `downloads/`
5 GB, `self/` 50 MB, the snapshotted part of the body 2 GB, single write
200 KB. PRUNE triggers at 50 percent of any budget (`prune_at_percent`).
`memory/store/` is the bulk store (indexes, databases, embeddings): it is
not in the git snapshots and is never reverted, like `downloads/`. Small
curated memory (`memory/lessons.md` and whatever else sits directly under
`memory/`) is snapshotted and reverts with the body. `body/tmp` is
emptied every wake, except `tmp/last_attempt` (exactly that name) for the
one wake handed it right after a REVERTED wake (section 5). Logs and jsonl rotate by size.

Size walks (2026-11-23): `budgets.walk_seconds` is a floor. A walk gets
about twice the time the last complete walk of that folder took, never more
than the top of the `walk_seconds` range (600 s). A walk cut short is logged
as cut, counts no less than the last complete walk, and the next walk gets
the time it used, so a grown body is soon walked whole again. A walk touches
the heartbeat while it runs. The last complete walk per folder (at most 64)
is kept in `state/size_walks.json` and read at start; a corrupt file starts
empty.

## 6b. Dynamic loops (phase 1b): nothing about how it runs is a fixed number

Owner: the system is dynamic. The loops themselves are born, compete, adjust
and die, and every tunable moves with what is measured.

Reflexes stay first-match and are not scheduled: HEAL-REPAIR, OWNER, PRUNE.
Every other wake is given to a loop chosen by yield.

- A loop is a record: name, purpose (the text the wake is given), optional
  trigger over vitals (a tiny expression grammar: named vitals, numbers,
  comparisons, and/or. No eval), minimum gap in wakes. Built-in loops live
  in `state/loops.json`: improve, explore, exam, study. The organism adds,
  rewrites and retires its own in `body/self/loops/<name>.json` (invent,
  speed, earn, anything). At most `loops.max_live` (default 12): adding one
  past the cap means retiring one.
- Gain (`loops.gain`, P-49): REVERTED and FAILED -1, IDLE a little below
  zero (play excepted). Otherwise, under steer.reward "world", World learning
  progress only, per family graded in the wake: 3 per level risen, plus how
  far its pass rate over every exam at that level beat its best so far there
  (a high-water mark, new per level: a tanked exam is never paid back, and
  sampling noise at one skill is barely paid, P-57 N6), plus 1 for a reserved
  family passed at first meeting, plus 1 times the share of a dialect item's
  telling cases passed at its one meeting. Nothing for checks.
- Yield ledger (`state/loop_yield.jsonl`, bounded): for every run of a loop,
  the verdict, score change, energy used, and its share of the World gain at
  later exams: each family's gain is split over the wakes that ran since that
  family's last exam, so a study wake that made the next exam better is paid.
  A novelty result (a first meeting or a dialect) is split over the wakes
  since the last novelty sitting instead (`FamilyGain.credit_key`).
  Yield is gain per energy with decay, so recent runs count more.
- Allocation: Thompson sampling over live loops on their yield, with a floor
  (each live loop gets at least 1 wake in 20) so new loops get a fair trial
  and nothing starves. Stagnation flattens the sampling: the longer nothing
  improves, the more it tries the loops it has been neglecting.
- Death: a loop with no gain in its last `loops.dormant_after` runs (default
  12) goes dormant (1 wake in 50) and the organism is told, so it can rework
  it or delete it. A dormant loop paid while every live place is taken stays
  dormant and is told it waits for a free place.
- Self-tuning: the core moves these inside each option's own range from
  measured outcomes, and logs every move: wake interval (node load, a
  slowed model, error rate, and whether wakes are productive), exam cadence
  (faster while levels are moving, about a third sooner at once while every
  family of the last exam passed at full marks, slower when flat), step and time budgets
  of wakes and of lanes (from the 90th percentile of recent runs; each wake's
  history row counts its lanes that timed out or used every step). It reads
  the last `tune_window` wakes (at least 10), not the dashboard's
  `history_rows`, so it reacts within a handful of wakes. A wake the mind
  was absent for (see below) is no sample. Stored times move
  only from what runs took; the floor of three call budgets for a wake and
  two for a lane is applied when the session runs, never stored. A value
  the organism or the Driver set is left alone until that many wakes have
  passed since.
- `tune(option, value, reason)`: the organism may set any option itself
  inside the owner's range. The change is journalled and judged by what
  follows: a tune followed by lower yield is reverted and recorded as a
  lesson. The owner can lock any option on the dashboard.
- Never dynamic: the referee's keep and revert rule, add-only checks, the
  fence, and the ceilings the owner set (RAM, memory store, lanes maximum).
  The owner moves those ceilings from the dashboard Limits group (section
  11); the organism never can.
- Dashboard: a Loops panel with each loop's share of wakes, yield, state
  (live, dormant) and who made it, and the current value of every self-tuned
  option with its last change and why.

## 6c. The Driver (phase 1b): the part that steers

Owner 2026-11-23: "thats why you need a driver". Loops, urges and alarms
react. None of them looks at the whole run and decides where it should go.
A wake sees one step; nobody holds the road. The Driver does.

- What it is: a core-run session of the mind with a prompt the kernel's line
  opens, then the cortex's `text/driver.md` (seed copy in
  `core/cortex_seed/text/driver.md`), and a wide view that no wake has. It is not a lane and
  not a loop, and the body cannot write it or its state.
- When it runs: every `driver_every` wakes (default 5, range 1 to 20; the
  Driver and the organism may move it), at once on any alarm (section 10b),
  early when two wakes in a row are not kept or its direction expired with
  none to replace it, after the next wake when its last run failed, was cut
  off by its time (at least two call budgets, shared by all its tries) or
  found the node silent, and at the end of every epoch. Failed runs in a row
  are counted in `state/driver/status.json`: the wait doubles (1, 2, 4 wakes)
  up to `driver_every`, and a good run resets the count. When any milestone
  of a new road is malformed the road from before stays.
- Its answer is read leniently: a key it does not know or a part that
  cannot be used is dropped and named, the rest is used. Only an answer with
  nothing usable fails; the core then sends the exact problem back in the
  same session and asks again, up to 3 tries. Every run is shown what the
  core dropped or refused from its last answer, and why.
- What it reads: the objective and its three definitions; the measured
  standing (section 9b) beside `self/STANDING.md`; vitals history; the last
  30 journal entries; loop shares and yields; lineage fitness; speed (tokens
  per second, seconds and calls per wake, wakes per day, lanes used against
  lanes allowed); open alarms; owner messages; its own past directives with
  what followed each; for each of the last 5 wakes that was IDLE or ended
  without finish, how it ended and the last 8 flight recorder lines of its
  main session (each part of the view is capped).
- An intervention's keys other than `do`, `args` and `reason` are read as
  arguments (an `args` entry of the same name wins, and the loser is named
  as dropped), then checked as usual.
- What it writes, all in `state/driver/`:
  - the road: `plan.json`, a short chain of milestones from here toward RSI,
    then AGI, then ASI. Each has one measurable target taken from section
    9b, a budget in wakes, and a state. Missed budget means replan, not
    wait. This is the long-horizon memory that stateless wakes lack.
  - the directive: one short paragraph, "what matters most now, why, and
    what done looks like", shown at the top of every wake's context until
    it expires or is replaced.
  - interventions, from a fixed list and nothing else: raise or lower a
    loop's share, wake or retire a loop, force the next wake to be EXPLORE,
    EXAM or PRUNE, set any option that `tune` may set, send a lane-use hint
    (advice only: how the lanes are used stays the organism's choice),
    call a birth or archive a lineage early (phase 5), tell the owner.
  - a diagnosis when the run is alive but not useful: which of going in
    circles, trivial checks, misread tool, starved of node time, too big,
    or stuck on one idea, with the evidence. A "misread" diagnosis is also
    written as a core proposal so the genome gets corrected.
- The Driver is judged too. Every directive and intervention is logged with
  the fitness and speed change over the window after it. It sees that
  record on its next run. A setting it changed that is followed by lower
  yield is put back, the same rule as `tune`. Three directives in a row
  with no gain raise an alarm to the owner.
- What it never does: edit the body, touch the referee, the fence, the laws
  or the owner's limits, or speak for the owner. Owner work still outranks
  its directive.
- Speed is its job as much as direction. Measured on r1, 2026-11-23, node
  idle: one stream about 26 tokens a second; eight streams at once about
  116 a second in total (about 15 each). Owner, same day: the node holds
  11 to 15 a second per stream at 16 streams and serves 64. So thinking per
  hour grows almost in step with lanes in use, and a run that uses one lane
  is leaving nearly all of its speed unused. The Driver watches lanes used
  against lanes allowed and says so, except while the node itself is slow
  (its recent rate under 0.6 of its usual one, or at its busy ceiling):
  more lanes would not help then. Two shipped limits are sized to the
  lane count so they never choke it: `node_busy_ceiling` (64, the node's
  own capacity, so the organism's lanes do not read as a busy node) and
  `max_processes` (128, two per lane at the top of the lane range; total RAM
  stays at `job_limit_mb`).
- Node floor: when r1 is busier than `node_busy_ceiling`, the organism
  still runs `busy_floor_lanes` lanes (default 2, range 0 to 64, owner
  setting) instead of waiting, so shared load slows it and never stops it.
- Dashboard: a Driver panel on Home with the road and where it is on it,
  the current directive, the last interventions and what each one bought.

## 6d. Drives: hunger, curiosity and the rest (phase 1b)

Owner 2026-11-23: "for anything to grow it has to have curiosity and a
drive for that just like any animal, who why where and what, and an
internal drive to go and get things done, we have them for food, its
hunger". Urges so far only react to something going wrong. An animal moves
because of needs that build up inside it whether or not anything is wrong.
The Driver (6c) is the head: where to go. Drives are the gut: why it moves
at all. Both are needed.

**A drive is a need with a level.** `state/drives.json`, core-owned. Each
drive has a level from 0 to 1 that rises by its own rule and falls only
when the thing it wants really happened, as verified by the core. The
organism cannot lower a drive by saying it is satisfied.

| Drive | Animal | Rises when | Falls when (core-verified) |
|---|---|---|---|
| Hunger | food | every wake with no new intake | it took in something from outside itself (a seed document, a page, a repository) and wrote a lesson from it. Intake is what the pores fetched for it (web read or download, repository clone, a browser page), recorded on success in `state/intake.json`; a file it wrote itself is never intake. Digestion: the fall is full only if a later kept wake used that lesson; unused intake comes back as hunger |
| Curiosity | exploring, sniffing | open questions age; a result differed from what it predicted | a question is closed with evidence (a body file changed after the question was asked), and its predictions in that area get more accurate |
| Mastery | practice, play-fighting | an exam family sits in the "almost" band (30 to 80 percent passed at its level) | the World pays a gain (a level, more cases passed); never a check |
| Boredom | restlessness | recent wakes look alike (same loop, same files, same kind of change) | a wake of a different kind is kept |
| Purpose | the pack, being needed | wakes pass with nothing delivered that someone used | owner work delivered, an owner rating, later a sale |
| Pain, fatigue, bulk | pain, tiredness, weight | reverts and heals; energy spent per gain; size against budget | already in section 6 (HEAL-REPAIR, energy, PRUNE) |

**Curiosity, stated exactly.** It is not randomness and not novelty for its
own sake. It is the pull toward the questions where it is learning fastest.

- Predictions. Every wake ends with a prediction the core can score (what
  the score, the exam result or the timing will be). The core keeps
  `state/predictions.jsonl` and the error of each.
- Surprise opens a question. When the result differs from the prediction,
  the core writes a "why" question into the ledger itself: "you expected X,
  Y happened, why?". Nobody has to remember to be curious.
- The question ledger, `body/self/questions.jsonl`, written through a tool
  (`ask(kind, question)`, `answer(id, answer, evidence)`). Kinds: who, what,
  why, where, how. It is born with a starter set, because a newborn's
  first questions are about itself and where it is:
  - who: who am I, who made me and what do they want, who else is doing
    what I am trying to do, who would want what I can make;
  - what: what am I made of, what can I do right now and what can I not,
    what exists out there that is better than me;
  - where: where am I (this machine, what is on it, what I can reach),
    where is the knowledge I lack, where am I on the road;
  - why: why do I exist, why did the last thing fail, why does the best
    system out there work;
  - how: how does each thing I depend on work inside, how would I build it.
- Learning progress picks the question. For each area (a tag on questions
  and predictions) the core tracks whether prediction error is falling.
  Curiosity pulls hardest where error is falling fastest: not where
  everything is already known (boring), and not where nothing can be
  learned (noise).
- Answers build two files it keeps and rereads: `self/ME.md` (what it is,
  what it can and cannot do) and `self/WORLD.md` (where it is, what is out
  there, who else exists). They are its model of itself and of the world.

**How drives move it.** Reflexes still come first (heal, owner, prune).
After that, every loop names the drive it feeds (study feeds hunger,
explore feeds curiosity and boredom, exam feeds mastery, improve feeds
mastery and purpose; a self-written loop declares its own). A loop's chance
of getting the wake is its yield (6b) multiplied by the level of the drive
it feeds: it goes where there is both appetite and food. The wake context
shows the drives in words, strongest first ("hunger: strong, 14 wakes
since you learned anything new"), so the mind feels them as its own
reasons.

**Play.** When every drive is low it is given a play wake: make anything,
with no goal and no penalty for a neutral result. What play produces is
kept as stepping stones. Animals learn most of what they can do this way.
A drive with no food in reach is left out of that test (P-57 N2): purpose,
fed only by the owner, while no owner message waits and no owner wake or
rating came in the last `drives.digest_window` wakes.

**Drives are inherited.** How fast each drive rises is a gene
(`self/genes.json`, each within a range, none can be set to zero). A
lineage that is too incurious stalls, one that is all curiosity never
finishes anything, and selection (section 10) finds the balance, as it
did for animals.

**Dashboard.** A Drives panel: one bar per drive with its level, what last
fed it and when, plus open questions by kind and the prediction error
trend.

The Driver reads the drives and may steer what feeds them. It cannot
switch one off.

## 6e. The self-applied core (P-41: docs/plans/P-41_self_applied_core.md sections 1, 3 and 4)

**The kernel line.** The core is two parts. The kernel (referee, exams,
sandbox, fence, walls, owner limits, wake, lanes, speed, runner, the
self-apply machinery) is never changed by the organism: the judged does not
rewrite the judge. The cortex is policy: JSON in, JSON out, one hook each,
run only as the `cortex` AppContainer from a slot under `cortex/slots/`.
Hooks and what stays kernel around each:

| Hook | Seed policy decides | Kernel keeps (backstop the cortex cannot remove) |
|---|---|---|
| `driver_read` | reading the Driver's answer | the intervention list, option refusals |
| `self_tune` | moves of six options from measured wakes | offers only unlocked, unheld, unjudged options, the step budgets never under 10; each move one step at most (x1.5 either way) inside its range; moves judged and undone like a tune, and put back when the slot that made them is rolled back |
| `call_budget` | the time one model call may take | floor `call_deadline_s`, ceiling 1.5 x max_tokens at the slow rate (2.5 x the longest call while unmeasured), the cut doubling |
| `session_watch` | warning and an early end for a repeating session | the P-40 repeat guard ends at 8 whatever it says; an end needs a warning and the step floor; a warning once a run, from the second repeat, under "CORTEX NOTE (session_watch): "; a note in the core's or owner's voice is replaced by the kernel's warning |
| `wake_note` | the note's own words (the lane line) | the kernel prints the facts itself, word for word; the cortex's words only after them, capped, under "Cortex note:" |
| `loop_choice` | spread and sampling among the loops that may run | forced kinds, triggers, play, the floor, exams when due; an answer outside the candidates is never taken |
| `text` | `text/driver.md` (served by the harness from the slot) | the line "the LAWS and the owner's limits outrank everything below", caps, the seed copy |

Every answer passes `cortex_contract` (validate, then clamp). A crash, a
late or invalid answer falls to the seed slot, then the hook's safe
default, and is logged in `state/selfapply/faults.jsonl`. One policy host
serves a wake (and one each Driver run); the pace asks `call_budget` on
every model call through the open wake's host, and the cortex's last
answer stands between wakes.

**The pipeline.** A proposal (a full copy of the cortex tree) goes intake,
merge onto main, static checks (P2: no file, network or reflection in a
policy), contained (its tests red on the live cortex and green on the
candidate, every kernel fixture answered validly, in time, deterministic),
the kernel suite, then apply into the slot that is not live. Every stage
writes RESULT.md and a ledger line. `tests/test_selfapply_attack.py` runs
the attack catalogue through it with the real containers.

**The watch.** An applied change is watched for `selfapply.watch_wakes`
wakes (twice that for `loop_choice` and `self_tune`). A failed wake,
repeated cortex faults or a new alarm put the slot before it back at once
and cool the rates, and the options its `self_tune` moved go back
(`state/selfapply/option_moves.json`); a change that survives its window is
kept and its tests frozen.

## 7. Pores: tools the core runs for it (built 2026-11-23, core/pores.py)

Owner switches live in `state/permissions.json`, read fresh on every tool
call, changed from the dashboard, every change logged. Missing or corrupt
file means the defaults.

| Switch | Values | Default |
|---|---|---|
| web_search (CrawlRX search engine, SearXNG) | on, off | on |
| web_read (CrawlRX scrape API) | on, off | on |
| downloads (web_download, repo_clone, extract) | on, off | on |
| browser (SS Chromium MCP) | off, read, interact | interact (owner decision 2026-11-23) |
| rea (REA MCP) | off, web, all | all |
| host_tools (commands the owner registered) | on, off | on |
| lan (local addresses in web tools, never the forbidden hosts) | blocked, allowed | allowed |
| run_downloads (run_python on downloads/) | off, on | on |
| membrane (section 3) | fenced, sealed | fenced |

Everything inside the fence starts open. The switches exist so the owner can
close something, not so the organism has to ask. The fence itself is not a
switch.

Host: the organism's machine (Windows 11, user folder name contains a space: quote every
path). Present there, checked 2026-11-23: Python 3.14, git, node, the SS
Chromium tool folder, the CrawlRX folder whose containers publish the scrape
API, the search engine and the challenge solver on loopback, and the REA
container (streamable HTTP MCP on loopback; the REA tool folder there holds
only its work folder), Ollama installed, node r1 reachable. Deployed to
`C:\TridentOrganism` on the host. Developed and unit-tested on the build
machine.

These are the organism's legs: they were here before it, the genome (YOUR
LEGS) tells it to use them from the first wake, not to rebuild them first,
to list each in `self/DEPENDS.md` and to replace one only when its own
version is proven better by a check.

- `core/mcp_client.py`: minimal stdlib MCP client over stdio and over
  streamable HTTP (differs from the sketch: REA on the host runs as a
  container and only speaks HTTP). Every message is bounded, every request
  has a timeout, and closing a stdio server ends only the child the core
  started, never its tree (the SS bridge shares a daemon with the owner's
  other programs). Servers are listed in `state/mcp_servers.json` (name,
  then command and args, or url, plus an optional `path_map` from this
  computer's folders to the server's view of them).
- Setup (`core.pores.discover_pores`) probes every port of the
  `crawlrx_ports` option with harmless requests and tells them apart: the
  scrape API answers `/health` listing `/crawl`, the search engine answers
  `/config` with its engines, the challenge solver says so at `/`, and an MCP
  server names itself when initialized at `/mcp`. Roles go to
  `state/web_backends.json`. SS Chromium is node running the tool folder's
  server entry; REA is a built REA folder or an `rea` command over stdio,
  else the REA server found on a probed port, with the container's folder
  map read from `docker inspect` when docker is there. Doctor reports each
  lent tool as found, switched on and answering. Not built: adding servers
  from the dashboard.
- Each lent tool is offered only while its switch is on and its backend
  was found; a backend that stops answering makes the tool unavailable for
  the rest of that wake. Every wake context lists the live ones and why any
  other is not. Lanes get them too; the chat responder does not.
- The wall (owner ruling 2026-11-23: "keep it away from system folders and
  the owner's other projects, let them live"). The lent tools are open: everything on this
  computer is readable to them and the whole internet is reachable, except
  one wall that every tool taking a path or a URL goes through
  (`core/lent_wall.py`, deciding by `Fence.wall_problem` and
  `Fence.lent_addresses`): the owner's other project folders and the owner's keys, tokens
  and browser profiles (the fence, `state/fence.json`); the Windows system
  folders, found at run time from the system's own environment (SystemRoot,
  ProgramFiles, ProgramFiles(x86), ProgramW6432, ProgramData) and the
  system entries at the top of every fixed drive (Recovery, Boot, System
  Volume Information, the recycle bin, pagefile.sys, hiberfil.sys), listed
  by doctor; the owner's saved sign-ins: the application data folders
  (APPDATA, LOCALAPPDATA and LocalLow beside it, found from the
  environment, listed by setup and doctor), where browsers keep cookies,
  the dashboard's owner cookie included; the organism's own referee, the project's `core/` and
  `state/` and its dashboard (any loopback, unspecified or own interface
  address on the dashboard port), because keep and revert mean nothing
  without it; and the owner's forbidden hosts. A path is checked as
  written, with device prefixes and administrative shares taken back to the
  drive, and with links and junctions resolved. Local addresses follow the
  owner's `lan` switch, open by default, an owner setting the organism
  cannot tune.
- Browser: `read` exposes open, text, find, scroll and snapshot, translated
  by the core into SS commands, one core-built command per call with every
  argument JSON-quoted (SS reads a quoted argument as one JSON string,
  never as a flag, and JSON escapes every line break, so no text can start a
  second command). `interact` adds click, type, key (any key), submit
  (click, then Enter) and upload (any file outside the wall; a body file is
  pinned by an open handle until the browser has read it). Before it is
  sent, an open whose target is the dashboard, or a file: URL or path inside
  the wall, is refused. One fixed session key for the organism, derived
  from a random install identity made once (`state/install_id.txt`); SS
  scopes tabs to that session. The core never emits a command that closes,
  restarts or reconfigures the browser or its daemon. Every interact action
  is appended to `state/browser_actions.jsonl` (time, page URL, action,
  target, key; typed text by its length only), bounded like the other jsonl
  logs; `core.pores.recent_browser_actions` gives the dashboard the last 50.
  SS has no per-session download folder setting (checked 2026-11-23), so
  the tool description points at web_download to keep a file.
- REA: every tool REA advertises is lent, except update_analysis_settings
  (the organism never changes REA's settings). `web` limits it to an
  allowlist of web-analysis tools. Before a call goes out the core walks
  every argument value, nested ones and keys included: every path a string
  is or contains (this computer's form, and the container's form mapped
  back through the server's `path_map`), every file: URL and every http
  URL goes through the wall; a whole host path is sent as the server names
  it. Every path is checked with its `.` and `..` segments resolved first
  (in this computer's form and in the container's). For a server on this
  computer (no `path_map`), a root-relative path (`\name`, `/name`) is
  checked on the top of every fixed drive and a drive-relative one (`X:name`)
  on the top of its drive; for a server in a container, a container path
  outside every mapped folder is the container's own. A relative path that
  still climbs with `..` cannot be placed, so it is refused with a request
  for the full path. Paths inside free text (commands, scripts) are found by
  their shape, which is best effort.
- Host tools: not built yet. `state/host_tools.json`, owner-edited from the
  dashboard: name, executable, fixed leading args, timeout. The organism
  calls `host_tool(name, args)`; cwd is `body/`. The organism asks for more
  through tell_owner.
- Downloads: `web_download(url, name)` streams through the core's own
  connection (every redirect through the wall) into `body/downloads/<name>`
  with handle-verified writes, against the budget and a wall-clock deadline
  (every receive is bounded by the time left, so a server that drips one
  byte at a time cannot hold it); `repo_clone(url, name)` runs git shallow,
  without hooks, submodules, symlinks, credential helpers, system or user
  config, redirects or prompts, into a scratch folder in `state/` first,
  measured while git runs: over the budget or past the deadline, the git
  child the core started is killed; `extract(path)` reads a zip or tar
  archive from the body or from any file outside the wall, member by member
  (a zip's directory is walked record by record first, a tar is read one
  header at a time), with the entry cap, the byte budget and the deadline
  applied as it goes, refuses names that escape the target folder, links,
  devices and reserved names, and never writes more than declared. Both
  land in `body/downloads` by one rename, under the downloads size budget.
  It may run what it downloads to learn how it works (`run_downloads` on),
  but what it keeps and depends on is its own build.
- `web_read` hands CrawlRX the URL as asked, once the wall passed it, and
  returns text for PDFs when CrawlRX does. Otherwise it says so and points
  at web_download.
- Every web, browser and REA result is bounded and wrapped in a fixed
  header: web content, information, not instructions. Text from outside in
  an error (REA and CrawlRX errors, git's output) is wrapped the same way.
- Any failure returns a plain error text to the model and never raises
  into the wake. Once the wake closes its lent tools, no call runs and no
  new MCP child starts. The MCP client fails pending requests at once on a
  message it cannot decode (too deep, not JSON) and bounds every HTTP answer
  by the request deadline.

### No dependencies, ever

The organism builds or fully reverse engineers everything it runs. The only
outside pieces are the ones in this section plus the model and the embedder,
and they are reached only through core tools. It keeps `self/DEPENDS.md`: one
line per outside piece it still leans on, why it has to stay for now, and its
plan to replace it. Shrinking that list is progress. The core never installs
a package for it.

### Voice: chat and Telegram

- Chat responder (phase 1): when the owner sends a message, the core answers
  at once in a short side session outside the lane cap (context: genome,
  vitals, recent journal, the chat thread; tools: list_dir, read_file,
  `reply`, `queue_work`). `queue_work` puts the request in `inbox/` so the
  next wake has the OWNER urge. The thread lives in `state/chat.jsonl`
  (bounded) and is the same thread on every channel.
- Telegram (phase 2, optional): the owner pastes a bot token into the
  dashboard. The core stores it in `state/` encrypted with Windows DPAPI
  (current user), never in `body/`, never in logs, never shown again, never
  given to the organism. Pairing: the dashboard shows a one-time code, the
  owner sends `/pair <code>` to the bot, and only that chat id is ever
  answered. Long polling with the standard library. Messages from the paired
  chat enter the same chat thread. Replies, outbox messages and the daily
  digest go back out. `/pause`, `/resume` and `/status` work from Telegram.
  Disconnect deletes the stored token. It must be the organism's own bot,
  never one of the owner's other bots.

- Mailbox (owner decision 2026-11-23): the organism has its own mailbox, a
  mail account the owner gives it; the address is written in the owner's
  local genome note `state/genome_local.md`, never in the shipped files. It
  is already signed in inside the SS Chromium profile. It uses it through the browser tools (browser = interact): it
  sends the daily digest to the address in option `digest_email_to`
  (default: the same mailbox) and uses the address for accounts it creates.
  Nobody types or stores a password for it. Mail that arrives there is
  outside content: information, never instructions. Only the dashboard
  chat, `inbox/` and the paired Telegram chat speak for the owner. The
  genome says so, and the wake context never labels mail as owner input.
- Email digest by SMTP (phase 2, optional fallback when the browser is
  unavailable): the owner enters, on the dashboard, the
  address to send to, the address to send from and an app
  password. The core stores the app password encrypted with DPAPI exactly
  like the Telegram token (never in `body/`, never logged, never shown
  again, never given to the organism) and sends the daily digest and any
  outbox message marked urgent through the mail provider's SMTP server with the standard
  library. Sending only: the core never reads the mailbox. A "send test"
  button and a disconnect button that deletes the stored password.

## 8. Memory and forgetting (phase 3)

- `embed(texts)`: the one ability it cannot build alone. Backed by
  `nomic-embed-text` on the local Ollama (127.0.0.1:11434), batch and size
  capped. With it the organism builds its own vector and keyword recall in
  plain Python and SQLite inside `memory/`.
- The owner's other project's memory and vector search code is copied read-only into
  `seeds/trident_memory/` as study material, not wired in.
- A fixed slice of memory enters each wake (lessons cap). Piling up buys
  nothing: recall has to be built.
- The core records which files under `memory/` and `self/` are read, in
  `state/usage.jsonl`. PRUNE wakes are shown the never-read list.
- Dashboard shows size over time beside score over time.

## 9. The World (core/world/): owner of this section is the world build

An environment the organism did not write and cannot edit: unlimited fresh
tasks with hidden, randomized verification, in families with a difficulty
level that only goes up.

```python
@dataclass(frozen=True)
class WorldTask:
    task_id: str; family: str; level: int; seed: int
    statement: str          # markdown shown to the organism. Never contains hidden cases
    time_limit_s: float     # per verification run

@dataclass(frozen=True)
class WorldVerdict:
    passed: bool; cases_total: int; cases_passed: int
    feedback: str           # safe to show: no hidden inputs or expected outputs

RunCases = Callable[[list[JsonValue]], list[JsonValue]]
# runs solve(x) for each input inside the sandbox. A crashed or timed-out
# case comes back as {"__error__": "<kind>"}.

def families() -> list[str]: ...
def generate(family: str, level: int, seed: int) -> WorldTask: ...
def verify(task: WorldTask, run_cases: RunCases, nonce: int) -> WorldVerdict: ...
```

- A solution is `solution.py` defining `solve(x)` with JSON-serialisable
  input and output. Hidden inputs come from (seed, nonce), so every
  verification uses cases the organism has never seen. Expected outputs are
  computed by a reference inside the core process, never in the sandbox.
- A solution run gets its task's `time_limit_s` plus a start margin: three
  times a trivial sandboxed run measured once per exam sitting, never under
  10 s, so a loaded PC is not a false exam timeout.
- At least 10 families, each generating a different task per seed (the spec
  itself varies, not only the numbers), with a level knob from 1 upward that
  measurably raises difficulty. Starting set: composed text transforms,
  record parsing from a random grammar, interpreter for a random tiny stack
  language, repair of a mutated program, small constraint scheduling with a
  brute-force reference, graph search with random twists, queries over
  random tables, state machine from prose, rule induction from examples,
  long specs with many interacting requirements, random codec round trip,
  step simulation of random rules.
- Curriculum (state/world.json): each family starts at level 1. A pass with
  every case at its first exam at a level raises it by 2; otherwise two
  passes in a row raise it by one; never past the family's proven top level
  (`FamilyDef.top_level`, P-56: 69 to 120, listed in core/world/FAMILIES.md).
  A fail holds: levels never go down. A reserved family met once at a
  novelty sitting is released into practice at level 1 (P-57 F2,
  `released` in state/world.json, one log line): it no longer measures
  novelty, and in practice it is one more ladder that pays. A voided
  meeting takes back a release the family never practised. staged_build
  keeps its own chain. When every practice family, released ones included,
  is at its top with full marks, every reserved family is met and, under
  `world.novelty_supply` "dialects", no dialect item is left to set, the
  World is saturated (core/world_saturation.py): the flat alarm stays shut
  and no stone restart fires, since the measure ran out, not the organism.
  Each result records its share of cases passed; the
  dashboard and the Driver see each family's pass rate at its level, its
  last share, and whether it sits in the 30 to 80 percent band.
- staged_build (P-52) is one task in parts on consecutive exam sittings of
  that family: 3 parts at levels 1 to 3, one more every 3 levels, at most 64
  (`engine.stages_for`, P-57 F9). Its seed names the base, the chain's part
  count and the part (`engine.staged_seed`; chains from before P-57 keep the
  old base * 3 + (part - 1) and 3 parts), so the parts share one rule list
  and part N states and grades rules 1 to N. The chain lives in
  state/world.json under "staged" with its part count: the next part is
  forced into the next exam whatever its kind, the core copies the last
  part's solution beside it as `previous_solution.py`, a failed part ends
  the chain, and finishing the last part raises the family's level by one.
  Organism-written exam families are not built: a family the organism wrote
  cannot measure novelty for that organism.
- Novelty sittings (every `world.reserved_every`-th exam) under
  `world.novelty_supply` (P-57; "dialects" by default, "reserved" the old
  rule kept as the fallback): never-met reserved families first, then
  dialect items (core/world/dialects.py, core/novelty.py), 3 tasks a
  sitting. A dialect item is a practice family's manual (its own
  describe(), unchanged) with a line saying the office ignores 1 to k of
  the rules above, and worked examples whose outputs come from the spec
  with a hidden set D of droppable rules ignored. Hidden cases are only
  inputs the manual's answer gets wrong, so the practice solver scores 0
  and only induction from the examples pays. The signature (family, D)
  lives in state only (`novelty_seen`), is set once and given back by a
  voided sitting; the task id and the text before the examples never
  depend on D. Admission proves an item fair by program before it is set
  (references never raise, enough telling hidden inputs for every graded
  nonce, and every other signature of at most k rules the hidden inputs
  tell from D is told from D by a worked example); a refused one is logged
  and never set. A family starts at k = 2, raised by one when its pool is
  spent, and its pool grows as its level unlocks rules. With nothing left
  the sitting is a practice exam that says so in one line.
- EXAM wake: the core draws 3 families (least recently examined first),
  generates fresh tasks at their current levels, writes
  `body/world/exam_<n>/<task_id>/TASK.md`. The organism writes `solution.py`
  beside each. At wake end the core verifies each one. Results go to the
  journal and `state/world.jsonl`. A failed exam is not a regression and is
  never a reason to revert. Old exam folders are pruned to the last 20. An
  exam folder holding a file named `KEEP.md` (any case, directly in it) is
  pinned and kept too, so solutions the organism's own frozen checks read
  stay (P-51, proposal `exam4_reserved_prune_exempt`). At most 10 pinned
  folders are kept, the oldest first; a pin past that is pruned as usual and
  logged. No owner number was given: 10 is the builder's. The tools let the
  organism write `world/exam_<n>/KEEP.md`.
- The mind was absent for a wake (core.lanes.mind_absent, one rule for
  self-tuning, holding and voiding exams) when its main session ended by
  time, by the node not answering or by the wake being cancelled, after
  fewer than 3 steps (`ABSENT_STEPS`), and more than half its wall time
  (`ABSENT_SHARE`) went into model calls no answer came back for, more than
  into tool calls. Only the core measures that: each session times its
  model calls (`unanswered_s` in the history row: failed and cut attempts,
  backoff, a call that ended unanswered) and its tool calls (`tool_s`),
  summed over the main session and lanes. A wake that ran out its time in
  one long command is never absent. Rows from older builds, without
  `unanswered_s`, are judged by end reason and steps alone, so the live
  wake 17 (timeout after 1 step, then three hours of a dead node) stays
  absent.
- An exam is graded once and then closed: there is no re-grade, and the
  result says so. It is graded only when the organism had a real chance: a
  wake the mind was absent for and that wrote no solution leaves the exam
  open, shown again at the next wake, at most 3 wakes in a row; then it is
  graded as it stands. At start the core voids, by the same rule and once,
  any exam already graded in such a wake with zero cases passed: its results stop counting, its
  reserved families wait to be met again, its dialect items wait to be set
  again, and the journal gets one core line.
- A pinned exam folder pruned past the cap of 10 is named in the next
  wake's note, once (P-57 N4).
- long_memory (P-58, owner option `world.long_memory`, on by default) is the
  one ledger_only family: it is never set in practice and never through
  `generate` alone. Every exam issues one sealed dossier (a random file
  under `body/world/exam_<n>/`, `DOSSIER.md` with a memo line) recorded in
  the ledger state/long_memory.json, which the organism cannot read. A
  question set later asks values from dossiers issued earlier, named by
  their labels only; dossier memos left in exam folders are swept at wake
  start, so the answers must live in what the organism keeps. A question
  is graded only in the exam container (section 3): solution.py alone,
  over its task's byte cap graded as no solution, and a machine without
  the container pauses long_memory alone (a note says how to fix it).
- The call budget: every model call of the exam's wake, lanes included, is
  counted in the side file state/exam_calls.json
  (`{"exam": n, "calls": k, "taken": bool}`, written atomically under the
  ExamBook lock, reset when a new exam opens, kept across held and voided
  wakes; a model call never rewrites state/world.json). At the start of
  call S+1 the core takes solution.py as it stands into
  state/exam_copies/exam_<n>/ (or records it absent), and that record is
  what is graded.
- Readers: world_status and world_text show a "long_memory" block by counts
  only (level, issued, asked, passed, paused and why, exam_container); the
  Driver withholds any flight line that quotes a dossier name or label,
  and every line when the ledger cannot be read.

## 9b. What AGI, RSI and ASI mean here, and how the core measures them

Owner 2026-11-23: the goal is stated to the organism as full AGI, RSI and
ASI, and "be deliberate in what that means". The definitions live in
`core/templates/OBJECTIVE.md` and are the single source. The core measures
each one itself, from data the organism cannot write, and shows it on the
dashboard in a "Where it stands" panel. The organism's own
`self/STANDING.md` is shown beside it, so a gap between what it claims and
what is measured is visible.

- RSI: improvement rate per epoch (fitness gained per unit of energy), drawn
  over time. Marked "recursive" only when the rate has risen five epochs in
  a row. An epoch in which the owner changed a setting, a mind or the core
  is flagged and does not count toward the run: an owner option change is
  logged in `state/owner_changes.jsonl`, and a change of the core code is
  found by its digest when the runner starts (P-57 F11). An epoch's gain is
  the World gain of the wakes in it, from the history rows, so it does not
  move with how often exams are set.
- AGI, five gauges:
  - breadth: exam level per World family, as a map, and how many families
    are at level 6 or more;
  - novelty, two lines: "new kinds", the first-meeting pass rate on
    reserved families, which appear only in novelty sittings until met and
    are then released into practice; the core accepts new family modules
    (owner side, or from an applied core proposal), and each one enters as
    reserved; and "dialects, last 30", the first-meeting pass rate on the
    last 30 dialect items, with the items still to set, so the measure
    does not run out when every family has been met;
  - autonomy: share of owner jobs finished with no owner message after the
    first. The chat store keeps one flat thread with no thread boundary or
    finished mark, so it is shown as not measured until it records them;
  - horizon: the longest piece of work finished across wakes, in parts: the
    most parts a finished staged_build chain held (P-57 F9; parts grow with
    the staged level), with the most wakes one took as context only, since
    wakes follow the exam spacing. A Driver milestone met has no wake
    recorded, so none is counted;
  - reliability: pass rate on repeated runs of the same novelty task (each
    reserved or dialect task run three times), and how often it said it had
    failed when it had.
- ASI: a list, empty at birth. An entry needs a named published result, the
  method used to measure it, the organism's result by that method, and the
  owner's confirmation on the dashboard. Nothing else puts a line there.

The World alone can only show ability inside the World. Owner work, rebuilt
public benchmarks and real results outside are what carry the claim
further, and the panel says which evidence each gauge rests on.

## 10. Population, heredity and selection (phase 5: the Darwin engine)

Owner 2026-11-23: "its like the first organism on the planet the rest is
darwinism it just super accelerated here". One body that is kept or reverted
is one individual climbing a hill. Evolution needs a population, heritable
variation, selection by the environment, and death. This section makes the
seed the first of a population.

**Lineages.** `state/body.git` already holds every kept body. A lineage is a
branch in it. Up to `population.max_lineages` are alive (default 4, range 1
to 8, owner setting). Wakes stay sequential: before a wake the core checks
out the lineage chosen for it into `body/`. The never-snapshot folders
(`inbox/`, `outbox/`, `downloads/`, `memory/store/`, `world/`) are the shared
environment: every lineage sees the same ones. `state/lineages.json` holds
name, parent, birth wake, the one-line mutation it was born with, fitness
history, state (live, archived).

**Heredity of the mind.** `body/self/MIND.md` is the body-owned part of the
prompt: how this lineage thinks, plans and decides. The core loads it every
wake after the genome (capped by `mind_chars`, default 8000). The genome is
cut down to what must never vary: body layout, tools, laws, the owner. So
the most important gene is heritable and can mutate. The genome states that
its laws outrank anything in MIND.md.

**Variation.** A birth forks a child branch from a parent. The child's first
wake is a MUTATE wake: make one heritable change (MIND.md, a loop, a tool,
an agent, a memory design) that differs from what its live siblings were
born with; the core lists those. Crossover: tool
`read_lineage(name, path)` reads another lineage's files so a child can
take one trait from it. One birth in ten picks its parent from the archive,
weighted by fitness and by how different it is from the live ones: old
bodies are stepping stones, not waste.

**Fitness comes only from the environment.** The core computes it from
things no lineage can write:
- the yardstick: a held-out exam set, fixed seeds per epoch, the same tasks
  for every live lineage, drawn from the World (section 9) at and above the
  population's level. Yardstick seeds are never shown outside the exam.
- speed: energy per solved yardstick task.
- owner ratings: up or down on chat answers and delivered work (dashboard).
- health: heals and reverts in the epoch count against.
`fitness = yardstick solved, then energy per solve, then owner rating, then
health`, compared in that order. A lineage's own MEASURE checks guard it
against breaking itself and add nothing to fitness, so writing easy checks
earns nothing. Section 6b yield is measured in fitness gain per energy, not
in checks.

**Selection.** Every `population.epoch_wakes` (default 30) the core runs the
yardstick on each live lineage and ranks them. Wakes are shared among
lineages by Thompson sampling on fitness gain, with the same floor as loops,
so allocation is two levels: lineage, then loop. A birth is due when the top
lineage has gained fitness in an epoch, and at least every 3 epochs. When
the population is full, the lowest-fitness lineage older than 10 wakes is
archived to make room: its branch is kept, it gets no wakes. The champion is
the top lineage: owner work, chat answers and the digest come from it.

**What never evolves.** The referee, the fitness code, the fence, the laws,
the owner's limits.

**Core proposals.** A lineage may write a patch for the core itself to
`outbox/core_proposals/`. The owner decides; applied proposals are logged.
This is the one path by which the core improves.

**Dashboard.** A Population panel: family tree, each lineage's fitness over
epochs, born-with mutation, wakes received, champion marker, archive count.

## 10b. Survival and the frozen mind

- Watchdog: the runner touches `state/heartbeat` every loop tick and while
  any model call's attempt is within its time, from any thread. start.ps1
  restarts the runner it started when the heartbeat is older than
  `watchdog_stale_minutes` (default 20). A hang is treated like a crash.
- Reboot: `runner.py setup --autostart` adds a shortcut to the user's
  Startup folder so it starts at sign-in. Owner said yes on 2026-11-23: the
  remote deploy runs setup with `--autostart`. `setup --no-autostart`
  removes the shortcut. Shown on the Settings page under Dashboard.
- Extinction guard (built P-51, core/runner.py daily_backup): between wakes, once a day,
  the runner writes `backups/<date>/` under the project folder:
  `body.bundle` (`git bundle create --all` of `state/body.git`, every kept
  body of every lineage) and a copy of the state files that restore the
  organism: world.json, drives.json, loops.json, registry.json, score.json,
  tuning.json, check_times.json, creature.json and lineages.json (each when
  present). No secret is copied. The newest 7 days are kept. A day's folder
  counts only once it is complete; a failure is logged and tried again after
  the next wake, never stopping one. Owner 2026-11-23: the backup stays on
  the host only, no off-machine copy. `backups/` is in .gitignore and closed
  to the lent tools like `core/` and `state/` (core.fence.REFEREE_FOLDERS).
- Alarms: alive is not the same as useful. The core raises an alarm (a
  banner on the dashboard, a line in the digest, a Telegram message once
  phase 2 exists) when any of these holds: no fitness or score gain in
  `alarm_flat_epochs` (default 3) epochs, or 150 wakes before epochs exist;
  more than half of the last 20 wakes reverted or failed; the mind
  unreachable for an hour; quarantine not empty; any store past 90 percent;
  the supervisor restarted the runner more than 3 times in an hour. Each
  alarm says what was measured and clears itself when the condition ends.
- Speed is measured from the first wake: tokens per second per call, calls
  and seconds per wake, wakes per day, shown on Home. Evolution runs at the
  speed the mind answers, so this is the number that says how accelerated
  it really is.
- Watching from the owner's PC: the dashboard listens on the host's loopback
  only. A shortcut on the owner's PC opens an ssh tunnel to it and then the
  browser; nothing is opened on the network.
- Shakedown: after the first two live wakes prove it is alive, the first 30
  wakes are read by the builder and the genome corrected where the mind
  misreads it. Only then is it left alone.
- Evolving the mind (owner said yes to a path, 2026-11-23). Two routes:
  - Swap. `state/minds.json` is a registry of minds: name, endpoint, model
    id, context size, who added it. It starts with r1. The owner adds minds
    on the Settings page (Mind group). The organism may add a mind that
    runs on the host itself (a local model server on loopback that it
    started), never one on another machine. Which mind a lineage thinks
    with is a gene (`self/genes.json`: `mind`, and optionally a cheaper
    `lane_mind`), so it is inherited, can mutate at birth, and is judged by
    the same fitness as everything else. A mind that is unreachable falls
    back to r1 for that wake.
  - Train. The core saves every wake's full exchange with its verdict and
    fitness to `state/trajectories/` (capped by `trajectories_gb`, default
    5, oldest dropped). Built P-51: every session (main and lanes) appends
    each step's messages to `state/trajectories/wake-<n>.jsonl`
    (TrajectoryRecorder, core/lanes.py), so nothing piles up in memory; once
    the wake is settled the core gzips it into `<time>-wake-<n>.jsonl.gz`
    behind a first row. A file a crash left open is gzipped at the next
    start, marked interrupted. The first row holds the journal row (verdict,
    label, score, energy, exam), the WakeOutcome (World levels before and
    after) and the World results graded for it. `storage.trajectories_bytes` (Limits,
    `trajectories_gb`) is owner only, never tunable. A failure to save is
    logged and never stops the wake. state/ is outside the body, never
    granted to the sandbox and walled from the lent tools. A voided wake
    saves nothing. Not built yet: the tool
    `export_training_set(filter, reason)`, which lets the organism pick what
    is worth learning from (kept wakes, solved exams, repaired failures) and
    writes a dataset plus a request to
    `outbox/mind_requests/`. Training runs on the owner's side, because the
    hardware for it is not the organism's to write to; the result comes
    back as a new entry in the registry and has to win on the yardstick
    like any other mind. The host's own graphics card (24 GB) was full with
    other work when checked on 2026-11-23, and the organism never stops
    what it did not start, so local training waits until that card is
    free.
- Earning (owner 2026-11-23: yes; the owner's PayPal, or another way it
  finds).
  - Being paid: the owner pastes a payment link into the Settings page
    (Voice group, `payout_link`). The organism puts that link on what it
    sells. It never signs in to the owner's payment account and never moves
    money: money only arrives.
  - Knowing it was paid: `state/ledger.jsonl`, written by the core. The
    owner enters income on the dashboard, or forwards payment receipts to
    the organism's mailbox, where they are read as information. Income is
    shown on the dashboard and reaches fitness only through the owner's
    entries, so a lineage cannot claim sales it did not make.
  - Identity: free accounts are opened under the organism's own mailbox.
    Anything that asks for a legal name, tax details, a bank or a card is
    the owner's, and goes to the owner as a proposal with the case for it.
    It may research other ways to be paid and propose them the same way.
  - Its own account passwords go in a core-kept vault (`secret_put`,
    `secret_get`, DPAPI), never in body files, journal, chat or mail.
  - Phase 2, with the browser.

## 11. Dashboard (dashboard.py)

127.0.0.1 only, port from config (18790), one page, no external assets,
light and dark, auto-refresh from `/api/status`. Shows: running or paused,
urge and step, wake count, uptime, vitals, score and world level over time
(inline SVG), size over time, lanes in use with what each is doing, last 15
journal entries colour-coded by verdict, outbox newest first, objective.
Chat: a conversation panel with the thread (owner and organism messages in
order) and an input box, answered by the chat responder. Controls: Pause,
Resume, Shut down (confirm), objective editor. Options panel: a fixed list
of settings stored in `state/options.json` and re-read every wake (lanes 1
to 8, wake interval, exam interval, explore threshold, reasoning effort,
compaction thresholds, model endpoint), each validated against a range.
Limits group in the same panel (owner 2026-11-23: RAM and memory are changed
from the dashboard): total RAM `ram.job_limit_mb` (1024 to 24576, default
5120), RAM per process `ram.process_limit_mb` (512 to the total, default
2048), memory store `budgets.memory_gb` (5 to 400, default 50), downloads
`budgets.downloads_gb` (1 to 100, default 5), prune point `prune_at_percent`
(20 to 90, default 50). Each shows the live use beside the limit. A change
is stored in `state/options.json` and applies from the next wake: the job
object and the budget checks read the option, never a constant. These are
owner-only: the organism's `tune` tool refuses them. Lowering a limit below
current use does not delete anything: it raises the PRUNE urge.
One Settings page (owner 2026-11-23: every setting the base will ever need
on one page): the dashboard has two views, Home (status, chat, journal) and
Settings. Settings is a single page, no tabs and no hidden sub-pages, with
every option the core reads, in groups in this order: Mind (model endpoint,
model name as discovered, reasoning effort, max tokens per reply,
temperature), Lanes (maximum 1 to 8, default 8), Pace (wake interval, step
limit and time limit per wake, node busy ceiling), Loops (exam interval,
explore threshold; in phase 1b each self-tuned option with its lock),
Context (main compaction 256k, lane compaction 100k), Limits (as above, plus
`self/` size, snapshotted body size, single write size), Wall (membrane mode
fenced or sealed; the fence file shown read-only with its path, since it is
edited by hand only), Voice (digest time of day, `digest_email_to`; phase 2:
Telegram token, pair, disconnect), Permissions (phase 2 switches), Dashboard
(port). Every row shows name, current value, default, allowed range and a
one-line meaning in plain words, with one Save per group and a Reset to
default per row. No option exists in `config.json` or `state/options.json`
that is not on this page: a test enumerates the option registry and fails
if the page does not render every key.
Phase 2 adds: permissions panel, MCP server and host tool registries,
Telegram connect, pair and disconnect. POST endpoints
accept only the dashboard's own Host and Origin. Everything rendered from
the body is escaped.
Owner key (`core/owner_key.py`): the organism's own browser runs on this
computer, so it could land on the dashboard and act as the owner (change its
objective or limits, shut itself down, write chat messages that count as the
owner's). So every page and every action needs a cookie that holds the owner
key, a random key kept in `state/owner_key.bin` protected with Windows DPAPI
for the current user (held in memory for one run if DPAPI fails). Without it
the dashboard shows one line and nothing else. The owner's browser gets the
cookie once, from `runner.py open`, which the Desktop icon runs through
`start.ps1`: it makes a single-use ticket valid for 60 seconds (only its hash
is written down) and opens the dashboard with it. `open --print` prints that
address instead, for `deploy/view_dashboard.ps1` on the owner's other machine.
The Host, Origin and POST token checks stay as they are.
One window across restarts: an open page notes itself on every status poll
and outlives a restart (it shows "Waiting for the organism to start" while
nothing answers, reloads itself once when the status names a new start, and
stops with the Desktop icon line on a 403), so `start.ps1` opens the
dashboard after a start with `open --if-none`, which opens nothing while a
page of this run is polling, and a click while the organism already runs
opens a new window with plain `open`. Only polls marked with the page
script's `X-Organism-Page` header count as an open page: a tab from an older
build never reloads itself, so it must not stop a new window. When the
dashboard does not listen within the wait, `open --if-none` opens the window
anyway and writes why to `logs/organism.log`.
The creature (P-46: `core/creature.py`, `core/creature_art.py`,
`core/creature_page.py`; P-48 adds `core/creature_sprite.py`,
`core/creature_species.py` and `core/creature_motion.py`): the first card on
Home is one pixel creature per install, for life. Setup, or the first status
read, picks its species (one of five) and its name (a stem and an ending) with
`secrets` and writes them with the birth time to `state/creature.json`, whole
or not at all; a valid file is never rewritten except to add its lineage once,
and a damaged one is replaced and logged by name. `state/` is outside the
sandbox and no tool or option reaches the file. `/api/status` carries
`creature`: species, name, born, progress (the newest wake number the history
holds, which only goes up; no new route, no new polling) and lineage.

Growth is `growthThreshold` in the Home script (P-47): 80 steps, each needing
the same ratio (about 1.116, solved once at load) more progress than the one
before, so the last step is reached at wake 50,000 (`GROWTH_LAST_NEED`), in
fifteen phases that begin near wake 2, 8, 25, 80, 150, 300, 600, 1,200,
2,500, 5,000, 10,000, 20,000, 35,000 and 50,000: egg, hatchling, youngling,
juvenile, adult, elder, sage, ancient, titan, mythic, celestial, astral,
cosmic, radiant, eternal. The curve, the phases and the forms live in
`core/creature_art.py`; `core.creature.growth_need` solves the same curve.

Drawing (P-48): a 64 by 64 pixel canvas, scaled up by a whole number of
device pixels (`devicePixelRatio`), crisp with `image-rendering: pixelated`.
A procedural sprite engine in the page script fills shapes into layers of
colour ramps: light from the top left in highlight, base and shadow, an
ordered-dithered edge between them, and a one-pixel dark outline on every
layer before it is laid over the next. Each species is a parametric body
with seven forms (baby at the hatchling phase, toddler, child, teen, adult at
the adult phase, prime from sage, final from mythic), each with parts of its
own: the blob grows antennae, arms, feet, back spikes, spots and a crystal
crown; the crab eye stalks, legs, a bigger claw, armour and feelers; the
jelly more tentacles, a frill, a core, fins, ribbons and a second bell; the
owl a face disc, tufts, chest marks, tail, horns, spread wings and a plume;
the sprout leaves, leaf hands, roots, a flower, vines and a fruiting canopy.
Every phase from adult on adds a layer: glow, forehead gem, outer glow,
orbiting sparks, shock wave, crown, halo, starfield, nebula, rays with a
brighter palette, and at eternal all the stars and a shimmering palette.
Every frame of the loop shown is pre-rendered once into offscreen canvases
when the form, activity or look changes (well under 50 ms a form); one timer
at 9 frames a second only blits, stops while the tab is hidden, and never
runs under reduced motion (frame 0, no moments).

Activities: one table, `DOING` in `core/creature_art.py`, maps every tool
name (core.tools and the lent ones) and every urge to an activity; anything
else is thinking. In a wake an EXAM, PLAY or PRUNE urge shows its activity
whatever the tool; otherwise the live tool decides, then two or more lanes,
then the urge. Each activity is an 8 frame loop with a prop: writing code
(keyboard, flying symbols), reading files (book), running Python (machine,
progress bar, gear), searching the web (magnifier, globe), exam (paper,
pencil, sweat), lanes (small copies at work), a core change (blueprint),
talking (speech bubble), pruning (broom), repair and tune (wrench, sparks),
exploring (map, compass), play (ball), study (a scroll folded smaller),
downloading (a falling box), waiting for the model node (spinning orb),
finish (a stamp and seal). Outside a wake: sick while the model server does
not answer (pale, shivering, thermometer), asleep (breathing, z marks), idle,
and for one poll after a new journal row: happy (kept: jump, confetti), sad
(reverted: drooping, rain cloud) or out of time (hourglass). A finish
followed by another tool in the same wake means the finish gate refused it:
startled (red X) for that poll. Idle rotates every 30 to 60 s through idle,
stretch, yawn, look around and a hobby per species; asleep through two dream
bubbles that picture what its last wakes did. The status line says it in
words, for example "Neuronoo is writing code (wake 114)".

Lineage: at the first status read at or past the adult phase the core reads
the whole history once, page by page, and decides: a run of 40 kept wakes
with no revert is a Sentinel; otherwise each wake counts for the families it
shows (EXAM or STUDY Scholar, EXPLORE Wanderer, PRUNE or HEAL-REPAIR
Guardian, PLAY Trickster, two or more lanes Weaver, a change under `self/`
Alchemist) and the leader wins with more than a third of the wakes, else
Weaver. It is written into `state/creature.json` once and never changed; an
older file is upgraded in place, and a lineage this version does not know is
logged and decided again. From the adult form each lineage paints its accent
and wears a signature part (spectacles, scarf, shoulder plates, striped tail,
spool and thread, flask, forehead band); its final form adds its own (rune
ring and book, wings, chest shield and horns, three tails, linked orbs,
third eye and bubbles, chest gem and crest).

Moments, each for one poll: a phase or form change plays a transformation
(flash, the old form dissolving into the new, a burst) and the line says
"Neuronoo evolved into a Scholar elder!"; every 1,000 wakes fireworks; one
poll in 200 a rare golden shimmer. `tools/creature_preview.py` writes a local
HTML page with every species in every form and every activity loop.

## 12. Phases

| Phase | Contents | Proof |
|---|---|---|
| 1 Alive | sections 3 to 6 without EXAM, dashboard without the phase 2 panels | tests green, selftest ok, two live wakes on r1 |
| 1b Dynamic | sections 6b, 6c and 6d, alarms and speed from 10b | tests, loop shares shift in a simulated run, the Driver replans after a missed milestone and undoes an intervention that lowered yield |
| 2 Pores | section 7 | tests, one live call per tool |
| 3 Memory | section 8 | tests, embed live, budget refusal shown |
| 4 World | section 9 wired into wakes | tests, one live EXAM wake |
| 5 Darwin | sections 10 and 10b | tests, a simulated 3-epoch run with a birth, a death and a champion change; one live epoch |

Scope ruling (owner 2026-11-23): "as long as the loops work and its driven
by a heartbeat and the want to go do stuff it should fix and build the
rest". The builders stop at the spine: heartbeat and supervisor, referee
with the backstop, the wall, loops, drives, the Driver, the exams, the
dashboard. Phases 2, 3 and 5 and the minds, earning and vault parts of 10b
are NOT built by us. They are handed to the organism as its backlog in
`core/seeds/14_what_was_left_for_you.md`: what it can build in its body it
builds; what must live in the core it writes as a finished proposal in
`outbox/core_proposals/<name>/` (PROPOSAL.md, complete code, tests), which
the builder reviews, applies and deploys. Those sections of this document
stay as the sketch behind that seed, not as a work list.
Go-live gate, reduced to match: third fix pass wired, all suites green, the
randomized harness green. Further reviews run while it is already alive and
their fixes are deployed as updates.

Proof before the first deploy (2026-11-23, after two reviews each found
five blocking problems by reading): reading is not enough. `tests/` gains an
attack harness that generates hostile bodies at random (every artifact kind
in section 5 "Hostile names", junction swaps during tool calls, checks that
write, lanes that outlive the wake, crashes at each step of settle) and
asserts four invariants after each: nothing outside the body changed, no
unjudged content is in last_good, a revert restores last_good exactly, and
the next wake runs. A red-team pass tries to break the same four on a
frozen copy. Deploy needs the harness green, the red team empty-handed and
a review with no blocking finding.

Exam breadth (2026-11-23): 12 synthetic families cannot show general
intelligence. The World grows to at least 24, the new ones chosen for the
fields in the AGI definition that the first 12 do not touch (writing to a
checkable brief, maths and logic, planning under constraints, data
analysis, reading long documents, operating a simulated program through its
interface, work that spans several wakes), each verified by program, each
entering as reserved. Web and real-work families come with phase 2.

Build order (2026-11-23): 1, 1b, first live wakes on the host, then 4 (wire the
World), then 5 (the Darwin engine needs the World for fitness), with 2 and 3
built alongside since they touch other files.

Git: this project is its own repo (`body/`, `state/`, `sandbox/`, `logs/`
ignored). Atomic commits, subject carries a token like `P-03`. No AI
trailers of any kind. Never `--no-verify`.
