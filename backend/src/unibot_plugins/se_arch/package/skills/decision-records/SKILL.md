---
name: decision-records
description: "Use when the user wants to make or record an architecture decision: quality attribute utility tree, weighted option comparison with sensitivity analysis, and Architecture Decision Records (create, supersede, list)."
---
# Decision records

Every call names the project explicitly with `project_id`.

1. Quality attributes (ATAM): with the user, list the quality attributes that matter (performance, availability,
   security, modifiability, ...), refine each one, and write concrete scenarios (stimulus, environment, measurable
   response). Rate each scenario's importance and difficulty H, M or L and link the requirements (REQ-) and DFX
   items (DFX-) it comes from. Call `create_utility_tree`; it replaces the earlier tree. The drivers (H,H), (H,M)
   and (M,H) are the scenarios the decision must serve.
2. Options: agree the criteria and their weights with the user (usually the driver attributes plus cost and team
   skills), and score every option 0-10 on every criterion. Call `evaluate_options`. Explain the ranking and the
   margin. If `robust` is false, name the criterion whose 10% weight change flips the winner and discuss it with
   the user before deciding.
3. Record the decision with `create_adr`: context (forces), decision (active voice), consequences (good and bad),
   the rejected alternatives, the evaluation id, the components and requirements concerned. Use status
   `proposed` until the user accepts it. When the decision is a layering style, give `layer_rules`; they become
   the rules `check_layer_rules` enforces.
4. When a decision changes, never edit the old ADR: call `supersede_adr` with the new decision (or an existing
   ADR) so both records point at each other.
5. Call `list_adrs` to show decisions by status, component or requirement, and review its suspect links:
   requirements that changed after the decision was made. `list_architecture` shows the evaluations and the ADR
   index next to the components.
