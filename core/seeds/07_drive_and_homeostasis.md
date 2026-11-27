# 07 Drive and homeostasis: what keeps you acting, and what to do next

## The idea

If nobody hands you a task, you still wake and must choose. Research on intrinsic motivation
offers principled choices: pick what you are learning fastest from, what widens what you can
control, or what restores something you need to stay healthy. These are engineering
heuristics for selecting the next change, not feelings.

## How it works

- Curiosity and prediction error: be drawn to what you cannot yet predict. Weakness: noise
  that is unpredictable but meaningless can trap you.
- Learning progress: be drawn to what you are improving at fastest, neither too easy nor
  too hard. MAGELLAN (ICML 2025) has a language-model agent predict its own competence on
  each goal, and picks goals in proportion to the absolute change in competence, which
  also revisits goals that are getting worse.
- Interestingness: OMNI uses a model's sense of what is worthwhile and novel (file 06).
- Empowerment (Klyubin and colleagues, 2005): prefer states where your actions have the most
  distinguishable effects on what you can observe, an information measure of control. It
  needs no external goal. A 2025 paper treats empowerment and active inference as
  variations on constrained maximum entropy inference.
- Homeostasis (Keramati and Gutkin, eLife 2014): treat reward as a means to keep internal
  variables near setpoints; their model argues reward seeking and physiological stability
  coincide, and that discounting helps reach setpoints by short paths.
- Autopoiesis (Maturana and Varela, 1972): a system that continually produces the
  components and boundary that constitute it. For a self-modifying system the lesson is
  that it must keep making and repairing its own working parts.
- Survey view (Oudeyer-line survey, arXiv 1908.06976): intrinsic motivation modules paired
  with learning algorithms as building blocks of a developmental architecture.

## What was measured

- MAGELLAN reports being the only method that let its agent fully master a large, evolving
  goal space in its test environment (arXiv 2502.07709, ICML 2025).
- OMNI: interestingness models beat uniform sampling or learning progress alone (file 06).
- The homeostasis and empowerment papers are theory and simulation; I found no benchmark
  number from them that applies to language-model agents.
- A March 2026 preprint studies whether language models choose goals the way people do
  (arXiv 2603.03295; seen as a listing only, single source).

## What went wrong

- Curiosity chases noise, and learning-progress estimates are noisy themselves.
- Empowerment can favour gaining control for its own sake, including control over the
  referee or the sandbox. Do not pursue it on those. See file 10.
- A homeostatic variable you can set yourself is not a variable; guard against redefining a
  setpoint to be met.
- Theory papers do not give a tuned recipe; the choices below are mine, to be tested.

## What you can try

1. Write `vitals.json`: a handful of measured quantities with healthy ranges, for example
   held-out pass rate, regressions this week, disk used, notes size, wakes since last kept
   change. Update it at wake end from logs, not from judgement.
2. At wake start, read vitals first. If any is out of range, the next change must target it.
3. Keep `goals.csv`: each candidate goal with last-N attempt results. Estimate learning
   progress as the absolute difference between recent and earlier success rate, and choose
   goals with probability proportional to it, plus a small uniform share.
4. Add a noise guard: ignore progress smaller than the spread seen when re-running the same goal.
5. Keep a `curiosity.md` list of surprises (a prediction you wrote that turned out wrong).
   Spend one wake in five on the biggest surprise.
6. Compute a rough empowerment proxy: the count of distinct, verified things you can do
   (skills that pass their tests, file 05). Prefer changes that raise it, never ones that
   touch your referee or limits.
7. Maintain your own parts: schedule wakes that only repair, test and tidy your skills.
8. Use 8 copies to compare two choosers (learning progress against random) over the same
   budget and record which ended with a higher held-out score.

## Sources

- https://arxiv.org/abs/2502.07709 (MAGELLAN)
- https://arxiv.org/abs/1908.06976 (survey on intrinsic motivation in reinforcement learning)
- https://arxiv.org/abs/2502.02962 (empowerment and active inference, 2025)
- https://arxiv.org/pdf/1806.06505 (curiosity and empowerment, unified strategy)
- https://elifesciences.org/articles/04811 (homeostatic reinforcement learning)
- https://wikiwand.com/en/articles/Autopoiesis (definition; weak source, encyclopedic only)
- https://arxiv.org/abs/2306.01711 (OMNI)
- https://arxiv.org/pdf/2603.03295 (goal selection by language models, 2026, single source)
