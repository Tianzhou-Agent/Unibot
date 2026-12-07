---
name: dfx-assessment
description: "Use when the user wants a DFX (design for X) review of a project: derive DFX requirements, assess the DFX checklist, and produce the scorecard, gate verdict and report."
---
# DFX assessment

Every call names the project explicitly with `project_id`.

1. Derive DFX requirements from the non-functional requirements of the Requirements Analyst (its `classify_nfrs`
   suggests the DFX dimensions per NFR). Call `add_dfx_requirement` for each, with a measurable target and the
   `nfr_id` it derives from. A warning that the NFR is missing means the link must be checked.
2. Call `generate_dfx_checklist` filtered by the dimensions in scope and the component types of the design
   (service, gateway, database, queue, cache, frontend, batch).
3. Walk through the checks with the user. Record each answer with `assess_dfx_checklist`: `pass` with evidence
   (a link, test or document), `fail` with the gap found, or `na` with the reason it does not apply. Never mark a
   check as passed without evidence from the user.
4. Call `dfx_scorecard`. Explain the maturity score per dimension, the open gaps, the unmitigated failure modes
   and the verdict:
   - `fail`: a high-severity check failed or a failure mode is unmitigated;
   - `incomplete`: nothing is assessed yet, or a dimension with DFX requirements has no assessment;
   - `pass`: neither. The Release Manager (`unibot.se.rel`) reads this verdict as release evidence.
5. Call `render_dfx_report` to write the report to Documents and give the user its path.
6. Use `delete_dfx_item` only for items created by mistake, after the user confirms.
