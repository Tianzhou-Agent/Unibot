---
name: elicit-requirements
description: Use when the user wants to start a software project or capture, refine or check its functional and non-functional requirements and acceptance criteria.
---
# Elicit requirements

Every call names the project explicitly with `project_id` (a lowercase slug such as `payments`).

1. If the project is new, call `init_project` with its name, goals, stakeholders and constraints. Otherwise call
   `get_project` first to see what exists; never create a second project for the same product.
2. Capture one requirement per `add_requirement` call:
   - Write the text in an EARS pattern: `The <system> shall <response>`, `When <trigger>, the <system> shall ...`,
     `While <state>, ...`, `Where <feature>, ...` or `If <condition>, then the <system> shall ...`.
   - Use `functional` for behaviour and `non_functional` for qualities. A non-functional requirement needs an
     ISO 25010 `nfr_category` and a measurable `target_metric` (for example `p95 latency <= 200 ms`).
   - Add Given/When/Then acceptance criteria. Ask the user for missing numbers; do not invent targets.
3. After adding several requirements, call `lint_requirements` and fix every `error` finding (and the warnings
   the user agrees with) with `update_requirement`. Explain each rule id in plain words.
4. Call `find_duplicate_requirements` and ask the user whether to merge or keep each reported pair.
5. Call `classify_nfrs` and point out non-functional requirements that are not measurable. Its DFX dimensions are
   the input for the DFX Design Assistant (`unibot.se.dfx`); suggest it for reliability, capacity and SLO work.
6. Summarize: counts by kind and status, open lint errors, and the next step (prioritize and baseline).
