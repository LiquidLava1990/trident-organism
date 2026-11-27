# 08 Multi-agent organisation: when parallel copies of you help

## The idea

You can start up to 8 copies of yourself. Splitting work helps when the work divides into
independent pieces that mostly read, search or check. It hurts when the pieces must agree,
share context, or write to the same thing. Coordination has a price in tokens and errors.

## How it works

Patterns reported to work:
- Orchestrator and workers: a lead agent plans and delegates to workers that run in
  parallel and return results (Anthropic's research system).
- Generator and verifier with clean context: a reviewing agent that shares no earlier
  context with the writer (Cognition, April 2026).
- Escalation: a small primary model asks a stronger model for help, which works when both
  are strong (same source).
- Read-only helpers: search and code-search sub-agents that return findings; closer to tool
  calls than collaboration.
- Manager splits a big task among children, with heavy context engineering.
Roles that recur: planner, worker, critic, verifier.

Principles from Cognition's 2025 essay: share full context, and remember that every action
carries implicit decisions, so agents acting in parallel can contradict each other. The
simplest safe design is a single-threaded agent. Their 2026 follow-up keeps writes
single-threaded and adds agents that contribute thinking.

## What was measured

- Anthropic: a multi-agent system with a lead model and sub-agents beat a single agent by
  90.2% on an internal research eval; multi-agent runs used about 15 times the tokens of
  chat, agents about 4 times; token use alone explained about 80% of variance in performance
  on their internal research eval (engineering post).
- Google and MIT, 180 configurations (arXiv 2512.08296): on sequential reasoning every
  multi-agent variant lost 39 to 70% of performance; centralised coordination gained about
  80.8% on a parallelisable finance task; independent agents amplified errors about 17.2
  times (Google blog, 28 January 2026); a predictor chose the best strategy in 87% of
  held-out configurations.
- MAST (Berkeley, arXiv 2503.13657): 14 failure modes in three groups (specification,
  inter-agent misalignment, task verification), from over 200 tasks across seven
  frameworks, with 1600-plus labelled traces; annotator agreement kappa 0.88. One framework
  scored 33.33% correct on their program-development benchmark.
- Cognition (22 April 2026, single source): a clean-context review agent finds on
  average 2 bugs per agent-written pull request, about 58% severe.

## What went wrong

- Gains often disappear once you compare with equal token budgets; Anthropic's own
  variance finding says spend explains much of the win.
- Errors cascade across agents on sequential tasks.
- Common failures per MAST: breaking role instructions, losing history, derailing from the
  task, quitting early, wrong verification.
- Parallel writers conflict; Cognition reports swarms of parallel writers have not seen
  meaningful adoption (single source).
- Coordination text eats context and time.

## What you can try

1. Decide per task: can it split into at least three pieces that do not depend on each
   other's output? If not, do it alone.
2. Fan out reads, not writes: 8 copies each research one question and write findings to
   `shared/findings_<n>.md`; one copy merges and decides.
3. Give every worker a one-page brief: goal, inputs, output file, check, budget. Test
   whether a stranger could carry it out without asking questions.
4. Add a verifier copy with a clean context that gets only the claim and the evidence
   files, never the writer's reasoning.
5. Run the same task three ways (one copy, planner with workers, writer plus verifier) at
   equal token budgets and record quality, cost and wall time in `org_experiments.csv`.
6. Make one copy the only writer of the shared folder; others hand over proposals.
7. Log coordination cost per run: tokens spent on briefs and merging against tokens on work.
8. Review failures against MAST's categories and keep a `team_failures.md` with fixes.

## Sources

- https://www.anthropic.com/engineering/multi-agent-research-system
- https://arxiv.org/abs/2512.08296 and https://research.google/blog/towards-a-science-of-scaling-agent-systems-when-and-why-agent-systems-work/
- https://arxiv.org/abs/2503.13657 (Why Do Multi-Agent LLM Systems Fail?)
- https://cognition.ai/blog/dont-build-multi-agents (June 2025)
- https://cognition.com/blog/multi-agents-working (April 2026, single source)
