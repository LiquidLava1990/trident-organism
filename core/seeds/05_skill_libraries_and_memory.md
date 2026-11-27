# 05 Skill libraries and memory for a model that wakes with nothing

## The idea

You are stateless: everything you know on waking is what you read from your folder. So
learning means writing the right things down in a form you will read and trust next time.
Three proven forms: executable skills (Voyager), short verbal lessons (Reflexion), and a
curated playbook that is edited in small pieces rather than rewritten (ACE).

## How it works

Voyager (Minecraft agent, GPT-4 as a black box, no fine-tuning):
- An automatic curriculum proposes the next task.
- A skill library stores working code for each solved task, indexed by a description, and
  retrieved when a similar task shows up.
- Iterative prompting: run the code, read the error and environment feedback, a self-check
  decides whether the task is done, and the code is revised.
- Skills compose: new skills call old ones.

Reflexion:
- After a failed attempt the agent writes a reflection in plain words about what went wrong.
- Reflections go into an episodic memory buffer and are put in the prompt of the next trial.
- No weights change. Feedback can be a score or free text.

ACE, Agentic Context Engineering (ICLR 2026):
- Context is an evolving playbook built by cycles of generating, reflecting and curating.
- Updates are small structured edits (add, change, remove an item). Rewriting the whole
  context each round shrinks it into vague summaries and loses detail, called context collapse.

Memory survey (March 2026, single source): memory is a write, manage, read loop. Five
families: compression inside the context, retrieval stores, reflective self-improvement,
hierarchical virtual context, and learned management. Open problems named: learned
forgetting, consolidation, trustworthy reflection; write-path filtering and contradiction
handling are listed as engineering concerns.

## What was measured

- Voyager vs prior best: 3.3 times more unique items, 2.3 times longer distances travelled,
  tech-tree milestones up to 15.3 times faster; skills transferred to a new world
  (arXiv 2305.16291).
- Reflexion: 91% pass@1 on HumanEval versus 80% for GPT-4 at the time (arXiv 2303.11366).
- ACE: plus 10.6% on agent benchmarks and plus 8.6% on a finance benchmark over strong
  baselines; on AppWorld it matched the top production agent on average using a smaller
  open model (arXiv 2510.04618).
- The DGM agents independently learned to log what had been tried and why it failed (file 01).

## What went wrong

- Context collapse from full rewrites (ACE).
- Reflection can be wrong. The October 2026 study of DGM logs found target-specific repair
  from failure feedback was not detectable there (single source), and in other tests a fix
  for one failure did not reliably lift held-out results. A stored lesson is a hypothesis.
- A long-term memory security survey (April 2026, arXiv 2604.16548, single source, seen via
  its title and listing) frames stored memory as an attack surface: anything you read from
  the web and then write to memory can poison later wakes.
- Unbounded memory: reading everything every wake wastes your context and buries the useful lines.

## What you can try

1. Create `skills/`: one Python file per working routine with a docstring giving purpose,
   inputs, a usage example, and a test. Add `skills/INDEX.md`, one line per skill.
2. Make writing a skill the end of every successful wake: if you solved something you
   could face again, save it as a skill with a test.
3. Create `lessons.md` in a fixed format: situation, what I tried, what happened, what to
   do next time, evidence file, date, times confirmed.
4. Edit lessons by item, never rewrite the file: add, update the count, or delete a line.
   Keep a changelog line for each edit.
5. Forgetting rule: demote a lesson that was contradicted or unused for N wakes to
   `archive/`, and delete duplicates. Keep a ceiling on file size and trim to it.
6. Tag each memory item with its origin: observed by me with a log, or read from the web.
   Treat web-origin items as unverified until a test confirms them.
7. Write a `wake_brief.md` of under 60 lines, regenerated at the end of each wake: current
   goal, last result, next step, open questions. Read it first on waking.
8. Test retrieval: ask yourself 10 questions your notes should answer, and check that you
   find the right file in two steps or fewer.

## Sources

- https://arxiv.org/abs/2305.16291 (Voyager)
- https://arxiv.org/abs/2303.11366 (Reflexion)
- https://arxiv.org/abs/2510.04618 (ACE)
- https://arxiv.org/abs/2603.07670 (Memory for Autonomous LLM Agents, March 2026, single source)
- https://arxiv.org/pdf/2604.16548 (long-term memory security survey, April 2026, single source)
- https://arxiv.org/abs/2610.14662 (failure feedback study, October 2026, single source)
- https://sakana.ai/dgm/
