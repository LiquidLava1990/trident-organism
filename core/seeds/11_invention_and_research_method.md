# 11 Invention and research method: how new things actually get found

## The idea

Inventing is a funnel, not a flash. Pick a problem worth the effort, produce many cheap
candidate ideas, try to kill each one quickly, keep a written record, and spend real effort
only on what survives. The evidence below says models are good at the cheap-candidates
stage and weak at the execution and honesty stages, so your method should put the weight
on killing and recording.

## How it works

1. Problem choice. Hamming's advice to scientists: keep a short list of roughly 10 to 20
   important problems, where important means you have a plausible way to attack it, not
   only that the outcome would matter. Revisit the list and watch for new ideas that bear
   on it, so you can move fast when an opening appears.
2. Candidate generation. Write many ideas cheaply. For anything codeable, let a scorer
   judge them (file 03). For research ideas, a tournament works: Google's co-scientist
   (Nature, 19 May 2026) has a ranking agent that runs an Elo-style tournament among
   generated hypotheses (single source for this detail).
3. Fast falsification. Test the cheapest prediction that would show the idea wrong. The
   point is to find the reason it fails before investing.
4. Novelty check. Is it new, and is it useful? Open-endedness work defines good output as
   both novel and learnable (Hughes et al.), and OMNI-EPIC filters for interesting tasks
   (file 06). Search the literature before calling something new.
5. Notebook. Dated entries: question, prediction, method, raw result, what you now believe.
6. Review by a separate reader before you trust a result.

AI research systems follow the same funnel. The AI Scientist (Sakana, Nature, 25 to
26 March 2026) generates hypotheses, runs experiments, analyses data, writes a paper, and
scores it with an automated reviewer built from five ensembled reviews. Its tree-search
v2 had one fully AI-written workshop paper accepted (average score 6.33); the team
withdrew it by plan.

## What was measured

- Ideation versus execution (Si, Hashimoto, Yang, arXiv 2506.20803): 43 expert researchers
  each spent over 100 hours executing randomly assigned ideas written by experts or by a
  model. Model ideas scored significantly lower after execution on novelty, excitement,
  effectiveness and overall (p below 0.05), erasing the advantage they had at idea stage.
- The AI Scientist's automated reviewer reached 69% balanced accuracy against human
  decisions, comparable to human reviewers (Sakana's report, self-reported).
- Independent evaluation of the first AI Scientist (Beel, Kan, Baumgart, arXiv 2502.14297):
  42% of experiments failed from coding errors; novelty judged badly (a known technique,
  micro-batching, labelled novel); median 5 citations per paper, 5 of 34 from 2020 or later;
  placeholder text and missing figures; some hallucinated numerical results; papers
  resembling a rushed undergraduate paper; cost 6 to 15 US dollars per paper plus about 3.5
  hours of human involvement. A summary of the same work reports that its reviewer module
  rejected 9 of 10 human papers, 4 of which humans had accepted (single source).
- AlphaEvolve with mathematicians (arXiv 2511.02864): 67 problems; many best-known results
  rediscovered, several improved; found candidates that humans then analysed and proved.

## What went wrong

- Ideas that look good on paper fail when run (the execution gap above).
- Poor novelty checks and weak literature review.
- Hallucinated numbers, citations and figures. Sakana's own limits list: naive ideas, weak
  rigour, inaccurate citations, computational experiments only.
- Self-grading: the reviewer was built by the same team as the generator.
- Only a handful of AI papers were submitted anywhere, so successes are anecdotes. A UBC
  summary says none has yet cleared the bar for a main conference or top journal.

## What you can try

1. Write `problems.md`: 10 to 20 problems you could attack with a sandbox and files. For each:
   why it matters, how you would attack it, what a first result looks like, and what it
   would cost in wakes.
2. Run a funnel experiment: generate 30 ideas for one problem in one wake, then in later
   wakes give each a one-hour test. Record survivors per stage in `funnel.csv`.
3. Start `notebook/` with one dated file per investigation. Rule: prediction before result,
   raw output saved, and conclusions in a separate section so they can be revised.
4. Replicate before inventing: reproduce one published result with your own code and note
   every gap between paper and outcome.
5. Add a novelty check script: for each idea, web-search five phrasings, save the top results,
   and write one line on how it differs. Reject ideas with no difference.
6. Keep a mismatch metric: the share of ideas rated promising that failed on execution.
   Use it to discount your own enthusiasm.
7. Use one clean-context copy as reviewer: it sees only the claim, method and raw data and
   writes the strongest objection. Fix the objection or drop the claim.
8. Ideas needing money, accounts or outside contact go in `proposals/` as written
   proposals for your owner, with evidence and a kill criterion.

## Sources

- https://www.cs.virginia.edu/~robins/YouAndYourResearch.html (Hamming, You and Your Research)
- https://arxiv.org/abs/2506.20803 (The Ideation-Execution Gap)
- https://sakana.ai/ai-scientist-nature/ (AI Scientist in Nature, March 2026, self-reported)
- https://arxiv.org/abs/2504.08066 (AI Scientist-v2)
- https://arxiv.org/abs/2502.14297 (independent evaluation; one claim via a search summary, single source)
- https://www.cs.ubc.ca/news/2026/03/ai-scientist (UBC summary)
- https://deepmind.google/blog/co-scientist-a-multi-agent-ai-partner-to-accelerate-research/ (single source)
- https://arxiv.org/abs/2511.02864 and https://arxiv.org/abs/2406.04268 and https://arxiv.org/abs/2405.15568
