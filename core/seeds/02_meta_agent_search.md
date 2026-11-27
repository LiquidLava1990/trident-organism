# 02 Meta Agent Search: an agent that writes new agents in code

## The idea

Define an agent as a program. Then a "meta agent" can invent agents by writing programs,
test them, and learn from an ever-growing archive of what it already built. The ADAS paper
(Automated Design of Agentic Systems) argues that code is the right search space because a
programming language can express prompts, tool use and control flow alike.

## How it works

1. A small framework gives the meta agent building blocks: call a model, run a chain of
   thought, collect answers, and so on. A new agent is a function in that framework.
2. The meta agent reads the archive (each earlier agent's code and its measured score).
3. It writes the code of a new agent, usually combining or extending earlier ones.
4. The new agent runs on a validation set. Code that crashes is fed back for a repair attempt.
5. Score and code go into the archive. Repeat for a fixed number of iterations (25 for the
   ARC experiments).
6. The best archived agents are run on a held-out test set and, to test generality, on
   other domains and with other underlying models.

Budget trick used in the paper: the meta agent ran on a strong model (GPT-4) while the
discovered agents were evaluated on a cheaper one (GPT-3.5).

Building blocks that kept reappearing: sample several reasoning chains then refine and
ensemble them, feedback from diverse expert-style critics, simulated human-like feedback,
role-playing, and memory plus refinement loops. Later designs combined earlier ones, which
the authors describe as stepping stones.

## What was measured

All from Hu, Lu and Clune (arXiv 2408.08435), test sets, best baseline versus best found:
- Reading comprehension (DROP, F1): 65.8 to 79.4.
- Math (MGSM): 39.0 to 53.4.
- Multi-task (MMLU): 67.6 to 69.6. Science (GPQA): 32.9 to 34.6. The authors attribute the
  small gains to limits in the base model's knowledge that agent design cannot fix.
- Transfer inside math: agents searched on MGSM scored 69.5 on GSM8K (best baseline 43.6)
  and 31.2 on GSM-Hard (baseline 18.0).
- Transfer to other models on ARC: with GPT-4 the best baseline got 23.0 and the best
  discovered agent 37.0; with Claude-Sonnet 39.3 versus 48.3.
- Cost comparison from the later Godel Agent paper: about 300 dollars for a Meta Agent
  Search run versus about 15 dollars for 30 Godel Agent iterations (their figures).

## What went wrong

- Transfer is not guaranteed. One discovered agent scored 5.0 on Claude-Haiku, below the
  6.3 baseline. On MMLU one discovered agent (62.4) fell below the 65.9 baseline.
- The ARC experiments used only easy tasks (grids up to 5 by 5), with 20 validation and 60
  test questions, so the paper's own confidence intervals are roughly plus or minus 3 to 5
  points. Small gains are noise.
- Only accuracy was optimised, not cost, latency or safety.
- The meta agent itself was fixed. Making the meta agent improve itself was left as future work.
- Only single-step question answering was searched, not long tool-using tasks.
- Safety handling in the paper: generated code ran in containers and was inspected by hand.

## What you can try

1. Make a `designs/` folder of alternative versions of your own wake procedure, each a
   short script or prompt template with a header: parent, idea, measured score.
2. Write a `meta_propose.md` instruction you follow each wake: read the three best designs
   and one failed design, then write a new design that combines two of them.
3. Wrap every design in a standard interface (input task, output answer) so any two can be
   scored by the same harness and compared fairly.
4. Reproduce the budget trick: let a cheap setting (shorter reasoning, smaller sample) score
   candidates, and re-score only the top few under full settings.
5. Re-evaluate your best design on a task type it was not tuned for before trusting it.
   Record the gap in a `transfer_log.md`.
6. Add a cost column (tokens or seconds) to every score line so a design that is slightly
   better but ten times dearer is visible.
7. Use parallel copies: each copy writes a different design from the same archive; keep a
   table of which combination moves produced gains (for example critic plus ensemble).
8. Keep your noise estimate: re-run the best design three times and write down the spread
   before declaring any difference smaller than that spread a win.

## Sources

- https://arxiv.org/abs/2408.08435 (Automated Design of Agentic Systems; abstract page)
- https://arxiv.org/html/2408.08435v2 (full text: tables, transfer, limitations, safety)
- https://arxiv.org/html/2410.04444v4 (Godel Agent paper, for the cost comparison)
- https://iclr.cc/virtual/2025/poster/28073 (ICLR 2025 listing)
