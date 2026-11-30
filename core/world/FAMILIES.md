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
| staged_build | reserved | Extend one list pipeline over sittings, 3 parts at levels 1 to 3 and one more every 3 levels (at most 64); part N is graded on parts 1 to N | code | Rules in the full pipeline |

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
