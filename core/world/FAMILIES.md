# World exam families

25 families. `families(kind="practice")` returns the 9 practice families; the
16 reserved ones are kept out of practice until their first meeting at a
novelty sitting, so that passing them then shows novelty, not memory. A met
reserved family is released into practice at level 1 (P-57 F2, core/exams.py
`released`); staged_build keeps its own chain. Breadth fields are the ones listed under **Breadth** in
`core/templates/OBJECTIVE.md`: code, writing, research, analysis, maths,
planning, design, operating software and the web, dealing with people in text.

Every answer is checked by program on hidden cases drawn fresh for each
verification nonce. No human or model grades anything.

The structural measure counts parts of the rules, never length alone. For
every family it never drops and rises at least every 3 levels from 1 to 30
(`tests/world/test_world_levels.py`), and above 30 up to the family's own top
level (below). For the 12 breadth families (the last 12
rows) it is `structure()`: active
mechanisms plus one counted part that grows every 3 levels, and a solver that
knows every mechanism of level N fails level N+3
(`tests/world/test_world_families.py`).

## Top levels

Each family carries its top level (`FamilyDef.top_level`); an exam never
raises a family past it. A top is proven, not chosen (P-56): the highest level
at which the structural measure still never drops and rises at least every 3
levels, the family's reference grades a whole hidden set in under a tenth of
the task's time limit, and the generator never fails to draw a task. P-56
checked every level up to 120 (`PROBED_TO` in `core/world/engine.py`) with 4
seeds a level, and generation with 15 to 140 seeds at sampled levels;
`tests/world/test_world_tops.py` keeps the proof by sampling 4-level windows
above 30 and the window ending at each top. Levels up to 30 generate exactly
the tasks they did before P-56, so a level already saved stays valid. A family
that proves no higher top keeps 30 (`PROVEN_TOP`): the reserved families are
met at level 1 only, so only staged_build among them was probed.

| Family | Top | What limits it |
|---|---|---|
| codec | 120 | the probe ceiling; the reference uses under 0.1 percent of the limit |
| graph_search | 80 | past 30 one more terrain kind joins every 3 levels; the 16 extra symbols run out at 78, so from 81 the rule set grows only every 7 levels |
| long_spec | 120 | the probe ceiling |
| record_parsing | 120 | the probe ceiling (statements reach about 135,000 characters there) |
| stack_lang | 120 | the probe ceiling; the operations run out at 30, so past 30 one more defined word (a word running a fixed list of words) joins every 3 levels |
| state_machine | 120 | the probe ceiling |
| step_simulation | 120 | the probe ceiling; past 30 the grid gains a row and a column every 8 levels so every rule still fires (with the old fixed grid, drawing failed from 66) |
| table_queries | 120 | the probe ceiling |
| text_transforms | 69 | drawing: with 48-character inputs a spec whose every rule fires gets rarer as rules grow; 140 seeds all draw at 69 (the slowest in about 12 s), 1 of 40 failed at 72, and longer inputs made it worse |
| staged_build | 120 | the probe ceiling |
| long_memory | 30 | not probed past `PROVEN_TOP` (P-58): it is ledger only, so `generate` alone cannot draw its real tasks |

| Family | Kind | Ability tested | Breadth field | Structural measure |
|---|---|---|---|---|
| codec | practice | Implement both directions of an invented reversible encoding | code | Encoding steps, plus corruption handling |
| graph_search | practice | Cheapest path under invented movement rules | planning | Grid twists, terrain kinds, keys, pads, break limit |
| long_spec | practice | Apply a long pricing specification with interacting rules | analysis | Pricing rules, sales, coupons |
| record_parsing | practice | Parse records in an invented grammar | code | Grammar features and fields |
| stack_lang | practice | Write an interpreter for an invented stack language | code | Words, nesting depth, modulus |
| state_machine | practice | Run a state machine described only in prose | operating software and the web | Rules, guards, variables, timeout |
| step_simulation | practice | Simulate an invented cellular automaton | analysis | States, rules, exceptions, mechanisms |
| table_queries | practice | Answer prose queries over tables | analysis | Predicates, clauses (join, group, having and others), order keys |
| text_transforms | practice | Apply composed string rules | code | Operations, conditions, exceptions, switches, compositions |
| program_repair | reserved | Repair someone else's faulty program against its intent | code | Stages, faults, fault kinds, interaction |
| rule_induction | reserved | Infer a hidden list transformation from examples | research | Transformation steps |
| scheduling | reserved | Find an optimal single-machine schedule under constraints | planning | Jobs, features, windows, precedence edges |
| constrained_writing | reserved | Write a text that meets every stated constraint | writing | Constraint kinds plus required words |
| data_analysis | reserved | Exact answers to analysis questions over a sales table | analysis | Question kinds plus row filters |
| diagnosis | reserved | Cheapest set of faulty parts that explains every observation | research | Mechanisms plus parts per system |
| estimation_and_units | reserved | Bound a derived quantity from uncertain readings in mixed units | maths | Mechanisms plus product factors |
| logic_grid | reserved | Solve a grid puzzle from clues | analysis | Clue kinds plus attributes |
| long_reading | reserved | Read a long staff log closely and report where people stand | writing | Entry kinds plus people |
| negotiation_and_allocation | reserved | Split items between agents fairly and with enough welfare | dealing with people in text | Rules plus items |
| operate_program | reserved | Run a register-machine program by hand | operating software and the web | Instruction kinds plus program blocks |
| planning | reserved | Reach a goal in a generated domain of facts and actions | planning | Mechanisms plus actions |
| probability | reserved | Exact probability of a generated dice-and-urn game | maths | Rules plus urn colours |
| spec_from_examples_and_text | reserved | Recover a price rule from its text and priced examples | design | Rule parts plus order kinds |
| word_maths | reserved | Story problems with exact fraction answers | maths | Mechanisms plus story steps |
| long_memory | practice, ledger only (P-58) | Recall facts from dossiers shown in earlier exams, never shown again | research | Facts the answers read (F(L) per dossier over the referenced dossiers) |
| staged_build | reserved | Extend one list pipeline over sittings, 3 parts at levels 1 to 3 and one more every 3 levels (at most 64); part N is graded on parts 1 to N | code | Rules in the full pipeline |

## long_memory levels (P-58)

long_memory is drawn only through the exam book's ledger (state/long_memory.json): each exam issues one dossier at
the family's level, and a question asks about dossiers issued earlier and never shown again. Its knobs, one function
each in `core/world/long_memory.py`:

| Symbol | Rule | L1 | L5 | L10 | L20 | L30 |
|---|---|---|---|---|---|---|
| F(L) facts per dossier | min(120, 6 + 3L) | 9 | 21 | 36 | 66 | 96 |
| R(L) reach, dossiers back | min(64, L + L*L // 8) | 1 | 8 | 22 | 64 | 64 |
| A(L) dossiers asked (below L7) | min(R, 1 + (L - 1) // 2) | 1 | 3 | topic | topic | topic |
| S(L) model calls before solution.py is taken | max(6, 30 - L) | 29 | 25 | 20 | 10 | 6 |
| hidden cases | min(10 + L, 30) | 11 | 15 | 20 | 30 | 30 |

Features join by level: distractors at 3, aliases at 4, corrections at 5, references (join questions) at 7, silent
updates at 9; question kinds value at 1, join at 7, as_of at 9, count at 11. From L7 a question's scope is a topic
instead of named dossiers. The solution cap is 4096 bytes plus 6 times the compact record of the referenced set; a
larger solution.py is graded as no solution.

## Dialects

A family module's `DROPPABLE` names the stated rules a dialect item may
ignore (`core/world/dialects.py`, P-57 Part 3); `droppable_rules(name)`
returns them, for a family added through `register_family` too. A dialect is
set at the family's practice level, raised to the least level with 2 of them
active. Admission refuses an item the program cannot prove fair, so a family
whose checker accepts any answer that meets its rules gets none: ignoring a
rule there only relaxes the rules and the manual's answer still passes
(constrained_writing). `tests/world/test_world_dialects.py` keeps the proof
for each family with droppable rules: the same item every time, the practice
solver scores 0, the deviant reference scores all, and nothing before the
worked examples names the ignored rules.

### P59: one hidden distribution for every signature (P-59)

The P-57 revision leaks: it keeps a hidden input only where the manual is wrong for the ignored set D, so x alone says
which rules bind. A solver of x alone, with no worked example read, passed 15 of 15 data_analysis by_city cases, 14 of
14 negotiation bonus, 15 of 15 constrained_writing numbers, 23 of 23 word_maths rate and 10 of 10 operate_program
branch at admitted P-57 items. `world.admissible_dialects` (default on) sets revision P59 items instead; off keeps
P-57 byte for byte (`tests/world/test_world_pins.py`).

- Keep rule U, which never looks at D: for the candidates C (every set of 1 to k dialect rules) an input is hidden
  only when every candidate's office answers it soundly, the manual's answer fails every candidate's check, and no one
  candidate answer passes more than half the candidates' checks. The hidden inputs at a nonce are the same for every
  signature, so x says nothing about D: the x-only solver is a test (`x_only_scores`), never a gate.
- The novelty supply draws D uniformly (secrets) among the unset signatures at the family level, and sets an item only
  while at least `MIN_UNSET` = 4 are unset there, so an x-only solver can only guess among the unset signatures, 1 in
  4 at worst at the last item. A P59 dialect level has at least 4 signatures (3 rules).
- `MIN_UNSET` counts unset signatures (neither set, refused, timed out to retirement nor collapsed), not admissible
  ones: whether an unset signature would pass admission is only known once it is tried. So 1 in 4 holds against a
  solver that cannot run admission; one that could predict which unset signatures admission will refuse guesses
  among fewer, down to the one admissible signature left when the others will all be refused.
- Two signatures whose offices accept each other's answers on every kept input of every admission nonce are one: the
  larger is refused, but only while the smaller is itself admitted at that seed and those nonces. When every one of
  `SEED_TRIES` seeds refuses it so, and the smaller is not retired, the larger counts as set (`novelty_collapsed`,
  kept apart from `novelty_seen` so family staleness is untouched); else it is retired like any refusal
  (constrained_writing {required} and {required, order}).
- Each admission has its own slice of the sitting (`SITTING_SECONDS / 6`), and none starts with less than a slice
  left; past it the refusal starts with `ADMISSION_TIMEOUT` and is counted unless the sitting's end clipped the slice,
  retiring the signature after `SEED_TRIES` counted timeouts. Every stage of admission checks the deadline, the
  equivalence and untold signature checks too.
- A P59 item's worked example inputs are stored with its task in state at issue (`examples`), so stating and grading
  it in a later process never recomputes them; P57 records carry none.
- Readings (`DialectHooks.deviate`): a validator family cannot have dialects by ignoring rules, so the
  constrained_writing office reads rules its own way, each reading in conflict with the manual's: no word of
  `required`; every letter of `banned` used; the acrostic's letters after the first reversed; the required words in
  reverse order; some sentence longer than `max_sentence_words`; numerals adding up to twice `digit_total`; some word
  used exactly `max_repeat` plus 1 times. `sentences` stays a manual rule. The note lists every active rule's reading
  whatever D is.

| family | P59 dialects | why |
|---|---|---|
| data_analysis, estimation_and_units, probability, word_maths | yes, plain draws | admitted at every change level to 30 |
| constrained_writing | yes, readings | admitted at every change level, 7 to 30 |
| operate_program | yes, to level 13 | `dialect_input` zeroes the first input on half the draws (the branch rule binds); at L15 rule pairs cancel on every input (branch with call) or bind on disjoint inputs, so U keeps 0 of 300 draws at seeds 1 to 3 |
| logic_grid | yes, level 5 only | a rule binds only where the first solution found without its clues is not the true one (20 to 40 percent of draws), so U keeps 2 to 5 percent at L7 and none from L9; held or trimmed puzzles keep no more |
| negotiation_and_allocation | excluded | the bound in x is solved by the manual: ignored rules only relax; solved by the office, x would name D |
| planning | excluded | the goal and bound in x are solved by the manual: the same |
| spec_from_examples_and_text | excluded | x holds its own priced examples: priced by the manual the office has no answer, by the office x names D |
| diagnosis | excluded | observations simulated by the manual's physics: readers of other gate kinds cannot explain them (0 kept) |
| long_reading | excluded | signatures give one shared answer on every input that tells them all (0 kept at L3, 9, 30) |

`tests/world/test_world_dialect_coverage.py` proves it at k = 2, seeds 1 to 3: every non-excluded family admits a
signature at every change level from its P59 dialect level to its top, where the practice solver scores 0, the office
passes all, the x-only solver passes at most half the candidates per input, a second signature gives the same task id
and text, and the all-readings solver earns at most the constant baseline.

Worst-case admission at each family's P59 top with k = all its active rules (P-59 step 11, seed 1, no deadline, measured
on a loaded PC beside a full test run; the last column is the same admission with a deadline 5 s ahead):

| family | level, k, signatures | admission | one verify | with deadline now + 5 |
|---|---|---|---|---|
| constrained_writing | 30, 7, 127 | 23.3 s | 7.6 s | 5.2 s |
| data_analysis | 30, 7, 127 | 2.1 s | 0.6 s | 2.1 s |
| estimation_and_units | 30, 7, 127 | 177.7 s | 63.1 s | 6.7 s |
| logic_grid | 5, 3, 7 | 0.5 s | 0.1 s | 0.5 s |
| operate_program | 13, 6, 63 | 0.2 s | 0.1 s | 0.2 s |
| probability | 30, 7, 127 | 1.4 s | 0.4 s | 1.4 s |
| word_maths | 30, 3, 7 | 0.1 s | 0.0 s | 0.1 s |

A checker family pays for rule U's separation test pairwise (every candidate answer against every candidate check), so
its largest k is slow: such an admission runs past its slice (`SITTING_SECONDS / 6`, 15 s), is counted and is retired
after `SEED_TRIES` timeouts, so it is never set and never graded. An item admitted within its slice verifies a nonce
in about a third of its admission time (the worked examples are cached).
