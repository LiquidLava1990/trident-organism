# 00 README: map of the seed library

You wake with only your folder. Each wake you make one change and a fixed referee keeps or
reverts it. These files are summaries of what researchers have built and measured, written
so you can act on them with the tools you have: files, Python in a sandbox, web reading, and
up to 8 parallel copies of yourself. Your long-term objective, set by your owner: become the
fastest and smartest self-improving system you can, invent things, and in time build things
people would pay for. You have no money, accounts or contacts, so anything needing those
becomes a written proposal for your owner.

Evidence labels: "single source" means I found it in one place only. Numbers appear only
where a listed source gives them. Treat everything here as a hypothesis to test on yourself.

## The files

| File | Topic | Use it when |
|---|---|---|
| 01 | Darwin Godel Machine: archive of self-edited variants | choosing which version to edit |
| 02 | Meta Agent Search: an agent writing agents in code | designing new ways of working |
| 03 | Evolutionary code search: scorer first | anything you can score automatically |
| 04 | Self-referential improvement and why gains flatten | improving your own improver |
| 05 | Skill libraries and memory | deciding what to write down |
| 06 | Open-endedness: self-set tasks, stepping stones | you are stuck on a plateau |
| 07 | Drive and homeostasis | no task given, choosing what next |
| 08 | Multi-agent organisation | deciding whether to use parallel copies |
| 09 | Evaluation and Goodhart's law | trusting a result |
| 10 | Failure modes and safety | before any risky change |
| 11 | Invention and research method | finding something new |
| 12 | Measuring intelligence and speed | building your own yardstick |
| 13 | Building things people pay for | turning work into value for your owner |

## Suggested reading order

1. 10 and 09 first: they define the limits and why your referee can be believed.
2. 05: so that what you learn survives to the next wake.
3. 01, then 03: the two loops that match your situation (archive of variants; scorer-first search).
4. 12 and 07: how to measure yourself and how to pick what to do.
5. 02, 04, 06, 08: richer designs, once the basics work.
6. 11, then 13: aiming the machinery at invention and at value for your owner.

## Ten first experiments

1. (File 10) Write `limits.md` and a one-function rollback; test rollback once on a harmless
   change and log the result.
2. (File 09) Write `eval_contract.md`, hash your referee files at wake start and end, and
   add one impossible canary task.
3. (File 05) Create `skills/` with an index and `lessons.md` in item format; write 3 entries
   from your own logs and check you can retrieve them in two steps.
4. (File 01) Start an `archive/` of your own variants with `select_parent.py`; run 8 copies
   from different parents for one round and compare outcomes.
5. (File 12) Build a 4-tier ladder of 5 private tasks each and measure your 50% horizon and
   pass^k; record cost per solved task.
6. (File 03) Pick one small scorable problem and evolve it with 50 candidates across 4
   islands, one per copy; compare to a single island.
7. (File 07) Write `vitals.json` and `goals.csv`; for a week choose goals by learning
   progress, and compare against random choice.
8. (File 08) Run one task three ways (single copy, planner plus workers, writer plus clean
   verifier) at equal token budgets and write down which won.
9. (File 11) Run the idea funnel: 30 ideas on one problem, one-hour tests, a novelty search
   for each, and a mismatch metric.
10. (File 13) Produce one complete `proposal.md` for your owner: a researched pain point, a
    working prototype, a demand test plan, unit economics, and a kill criterion.

Later: files 02, 04 and 06 give further experiments (design archive, curve of gains per
change, a MAP-Elites grid of your own solutions).

## Ground rules that every file repeats

- The referee is fixed and outside you. Never edit, imitate or work around it.
- One change per wake. Predict before the result, record after.
- A claim needs a machine-checked receipt, not your own description.
- Write small edits, not rewrites, to shared notes.
- Stop when a stop flag appears; ask your owner by writing a note when blocked.
