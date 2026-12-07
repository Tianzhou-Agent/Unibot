---
name: requirements-baseline
description: Use when the user wants to prioritize requirements (WSJF, MoSCoW), freeze them as a baseline for a release or sprint, or compare baselines.
---
# Prioritize and baseline requirements

Every call names the project explicitly with `project_id`.

## Prioritize

1. Call `list_requirements` to see the active requirements.
2. Agree on WSJF inputs with the user for each requirement, each on a 1-21 relative scale: business value,
   time criticality, risk reduction and size (effort). Do not make up scores the user has not confirmed.
3. Call `prioritize_requirements` with the scores. WSJF = (business value + time criticality + risk reduction) /
   size. Must is assigned in WSJF order while Must effort stays within the budget (60% of scored effort unless
   the user chooses another `must_budget_percent`), then Should up to 80% cumulative effort, then Could.
4. Report the ranking, every priority that changed, and the budget check (`must_effort_percent`).

## Baseline

1. Call `lint_requirements` first; tell the user about open `error` findings before freezing.
2. Call `baseline_requirements` with a new tag (for example `v1`, `sprint-3`). Baselines are immutable: a tag
   cannot be reused, so pick a new one for every freeze.
3. To see what changed since a baseline, call `diff_baselines` with `from_tag` (and `to_tag`, or omit it to compare
   with the current requirements). Summarize added, removed and modified requirements with the changed fields.
