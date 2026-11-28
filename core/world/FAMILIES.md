# World exam families

25 families. `families(kind="practice")` returns the 9 practice families; the
16 reserved ones are kept out of practice so that passing them shows novelty,
not memory. Breadth fields are the ones listed under **Breadth** in
`core/templates/OBJECTIVE.md`: code, writing, research, analysis, maths,
planning, design, operating software and the web, dealing with people in text.

Every answer is checked by program on hidden cases drawn fresh for each
verification nonce. No human or model grades anything.

The structural measure counts parts of the rules, never length alone. For
every family it never drops and rises at least every 3 levels from 1 to 30
(`tests/world/test_world_levels.py`). For the 12 breadth families (the last 12
rows) it is `structure()`: active
mechanisms plus one counted part that grows every 3 levels, and a solver that
knows every mechanism of level N fails level N+3
(`tests/world/test_world_families.py`).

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
| staged_build | reserved | Extend one list pipeline over 3 sittings; part N is graded on parts 1 to N | code | Rules in the full pipeline |
