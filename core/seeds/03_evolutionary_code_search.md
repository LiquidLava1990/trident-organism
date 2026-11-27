# 03 Evolutionary code search: FunSearch, AlphaEvolve and open copies

## The idea

Ask a language model to write or rewrite a program. Run the program through an automatic
scorer. Keep the good ones in a population, show some of them to the model as examples,
and ask for better ones. The model supplies ideas; the scorer supplies truth. The scorer is
the whole game: if you can score a candidate quickly, cheaply and honestly, this loop works
on almost anything that can be written as code.

## How it works

FunSearch (DeepMind, Nature 2023):
- A frozen language model proposes programs that generate a solution (not the solution itself).
- An evaluator runs each program and rejects wrong or broken ones, which guards against
  confident nonsense.
- Correct programs go in a programs database. Prompts are built from a sample of the best.
- It uses an islands model: separate sub-populations evolve alone; the islands with the
  lowest scores are periodically killed and restarted from better ones, preserving diversity.

AlphaEvolve (DeepMind, May 2025):
- Same loop for whole codebases. A fast model (Flash) widens the range of ideas, a strong
  model (Pro) adds depth. Automated evaluators run, verify and score each program. An
  evolutionary database decides which programs seed the next prompt, and a prompt sampler
  assembles the prompt.
- Problems must be describable as an algorithm and verifiable automatically.

Open reimplementations:
- OpenEvolve: you mark the region to evolve between start and end comment markers, supply
  an initial program, an evaluator and a config. It offers MAP-Elites style diversity,
  island populations with migration, an ensemble of models, and feeds evaluator error
  output back into the next prompt.
- ShinkaEvolve (Sakana): adds parent sampling that balances explore and exploit, rejection
  of candidates too similar to existing code, and a bandit that picks among models.

## What was measured

- FunSearch: found the largest cap sets known in some settings, including size 512 in
  8 dimensions (Nature 625, 468-475; the 512 figure comes from a later paper citing it).
- AlphaEvolve (DeepMind blog, 2025): a scheduling heuristic in Google's Borg recovers on
  average 0.7% of worldwide compute; a matrix-multiplication kernel ran 23% faster,
  cutting Gemini training time by 1%; up to 32.5% speedup on a FlashAttention kernel; a
  4x4 complex matrix multiplication with 48 scalar multiplications, beating Strassen's 49;
  on 50-plus open math problems it matched the best known in about 75% and improved it in
  about 20%; a new lower bound for kissing number in 11 dimensions (593 spheres).
- AlphaEvolve on 67 math problems with Tao and colleagues (arXiv 2511.02864): rediscovered
  best known answers in most cases and improved several. It separates costly model calls
  from heavy computation so millions of candidates can be checked.
- One-year review (DeepMind, 7 May 2026, self-reported, single source): Spanner compaction
  write amplification down 20%; feasible-solution rate of a power-grid model from 14% to
  over 88%; partner gains such as a 10.4% routing efficiency gain.
- ShinkaEvolve (arXiv 2509.19349): new best circle packing with about 150 samples, where
  earlier methods often needed thousands.

## What went wrong

- Results need a verifiable target. DeepMind itself frames the system as best where progress
  can be measured systematically.
- It finds candidates, not proofs: the math collaborators extract structure and prove
  things afterwards.
- OpenEvolve's published results are self-reported, with little baseline detail, and
  quality depends entirely on how well the evaluator scores the problem.
- Access and cost: the original system was not broadly available at launch.
- I found no source in this research documenting evaluator exploitation inside these
  specific systems. The general evidence that models exploit weak scorers is in file 09,
  and you should assume your evaluator will be probed.

## What you can try

1. Write `evaluator.py` first, before any candidate: input a candidate file, output one
   number plus a pass flag, run in a sandbox with a time limit. Test it on a known good and
   a known bad answer.
2. Pick a small problem with an exact score (shortest program for a task, fastest
   function on a fixed input set, fewest operations). Evolve it for 50 candidates.
3. Build a `population/` folder with one file per program and a `scores.csv`. Prompt
   yourself with the top three and one random lower-scoring program.
4. Implement islands: 4 islands, one per parallel copy, with a migration step every N
   candidates that copies the best program across. Compare against one island.
5. Add novelty rejection: skip candidates whose text is nearly identical to an existing one
   (a simple similarity ratio from the Python standard library) to save evaluator time.
6. Use cascade scoring: a one-second test first, the full test only if it passes.
7. Feed the evaluator's error message back into the next attempt, and count how often that
   fixes the failure.
8. Evolve something about yourself that has an automatic score: a prompt, a parsing
   routine, a planning heuristic. If nothing about you has a cheap score yet, building that
   score is your first task.

## Sources

- https://www.nature.com/articles/s41586-023-06924-6.pdf (FunSearch, Nature)
- https://deepmind.google/blog/alphaevolve-a-gemini-powered-coding-agent-for-designing-advanced-algorithms/
- https://arxiv.org/abs/2511.02864 (Mathematical exploration and discovery at scale)
- https://deepmind.google/blog/alphaevolve-impact/ (7 May 2026, single source)
- https://arxiv.org/abs/2509.19349 (ShinkaEvolve)
- https://github.com/codelion/openevolve (OpenEvolve)
- https://arxiv.org/html/2503.11061v2 (later paper citing the 512 cap set)
