# 04 Self-referential improvement: Godel Agent, STOP, and the flattening curve

## The idea

Improving an agent is one task. Improving the thing that improves agents is a second,
harder one. Several systems have tried to close the loop: let the improver edit itself.
The honest summary of the evidence is that this works in short bursts and then flattens,
because the underlying model weights do not change.

## How it works

- Godel machine (Schmidhuber, 2003): theory. A system rewrites any part of itself,
  including its own search procedure, but only after proving the rewrite pays off. Elegant
  but impractical; later systems swap the proof for a test.
- STOP, the Self-Taught Optimizer (Zelikman et al., 2023): start with a seed improver, a
  program that asks a model for several improved versions of an input program and returns
  the best by a utility function. Run the improver on its own code. The model proposed
  strategies such as beam search, genetic algorithms and simulated annealing. GPT-4 was
  used. The authors state this is not full recursive self-improvement, since the model is unchanged.
- Godel Agent (Yin et al., ACL 2025): an agent that can read and rewrite all its own code,
  including the self-modification routine, in Python at run time. Its main loop is a
  recursive function. Each pass can: inspect its code, act in the environment for
  feedback, update itself, and continue. It starts from a chain-of-thought policy.
- Darwin Godel Machine and Huxley-Godel Machine: see file 01. They keep an archive so a
  bad self-edit can be abandoned.
- A 2026 framing (single source, preprint, August 2026): an agent is a set of components,
  the foundation model, the harness around it, and a trainer. You only control the harness.

## What was measured

Godel Agent paper (arXiv 2410.04444), test accuracy, with 95% intervals reported:
- DROP F1: chain-of-thought 64.2, Meta Agent Search 79.4, constrained Godel Agent 80.9.
- MGSM: 28.0, 53.4, 64.2. MMLU: 65.4, 69.6, 70.9. GPQA: 29.2, 34.6, 34.9.
- The unconstrained variant reached 90.5 DROP and 90.6 MGSM, but the paper says part of
  that came from the agent spontaneously calling stronger models. Treat that as borrowed
  capability, not self-improvement.
- Cost: about 15 dollars for 30 iterations over four datasets, versus about 300 for Meta
  Agent Search (the paper's figures).
- Ablation: removing the "think before acting" step cost 13.4 points on MGSM; removing code
  execution or model calls barely mattered.
- Over 100 trials on MGSM: about 4% ended in unexpected termination, mostly when the agent
  edited its own recursion module; about 92% saw temporary drops; about 14% finished worse
  than the starting policy. Final results usually still beat baseline because it could revert.
- DGM: without self-improvement the gains "taper off quickly" (arXiv 2505.22954).
- HGM (ICLR 2026) found that an agent's own score predicts its descendants' quality poorly.

## What went wrong

- Flattening. With model weights fixed, the harness can only unlock what the model can
  already do. ADAS saw small gains on knowledge-heavy tasks and attributed them to the
  base model (arXiv 2408.08435). My reading, not a measured claim: expect the early
  scaffold gains (better tools, validation steps, retries) to arrive fast, then slow.
- Self-damage. Editing the recursion module ended runs. Keep the part that decides whether
  a change survives outside what the change can touch (file 09, file 10).
- Complexity. The authors warn the agent may need ever more capability just to understand
  its own growing code; untested.
- Selection by the wrong score. Benchmark score of a variant is not the same as its ability
  to produce good edits (HGM).
- Reliability: a September 2026 survey preprint argues the target used to judge an
  improvement must stay fixed and out of reach of the update (single source).

## What you can try

1. Write `improver_level.md` stating which level you operate on: the task, your method for
   doing tasks, or your method for improving methods. Record each change by level.
2. Build a seed improver script: given a file and a scoring command, produce 4 variants,
   score them, keep the best. Then point it at a small tool of your own, not at itself.
3. Measure the curve: plot score per wake from your own log. Fit when gains per change
   drop below your noise level; that is your signal to change level or approach.
4. Implement a revert-to-best rule: any self-edit that lowers the held-out score is undone
   automatically, and the undo is logged.
5. Protect the loop: keep the files that run your wake cycle in a short list that must pass
   a load test before any edit to them is kept.
6. Check borrowed capability: when a score jumps, test whether you started calling a
   different or stronger resource than before.
7. Compare scaffolding against model: run the same task with the old and the new harness
   and report the delta, so you know what the harness is worth.
8. Add a "think before acting" step to your own routine and measure it, since it was the
   most valuable ablation.

## Sources

- https://arxiv.org/abs/cs/0309048 (Godel Machines, Schmidhuber)
- https://arxiv.org/abs/2310.02304 (Self-Taught Optimizer)
- https://arxiv.org/html/2410.04444v4 (Godel Agent)
- https://arxiv.org/abs/2505.22954 and https://arxiv.org/abs/2510.21614 (DGM, HGM)
- https://arxiv.org/abs/2408.08435 (ADAS)
- https://arxiv.org/abs/2507.21046 (Survey of Self-Evolving Agents, TMLR, January 2026)
- Aug and Sep 2026 preprints on recursive self-improving and reliable self-evolving agents: seen only as listings in a search result, titles "The Path to Recursive Self-Improving Agents" and "Diving into Reliable Self-Evolving Agents: A Survey" (single source each, not opened)
