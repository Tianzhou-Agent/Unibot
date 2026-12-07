---
name: reliability-review
description: "Use when the user wants to review a design's reliability or availability: failure modes and FMEA, composite availability, SLOs and error budgets."
---
# Reliability review

Every stateful call names the project explicitly with `project_id`; the project and its non-functional
requirements come from the Requirements Analyst (`unibot.se.req`).

1. Call `list_dfx_items` to see the existing DFX requirements, SLOs and failure modes, and any suspect links
   (requirements that changed since they were linked). Review suspect items with the user first.
2. Availability: model the request path. Hard dependencies in a chain are `series`; redundant replicas are
   `parallel` or `k_of_n` (at least k of n up); a component known by MTBF and MTTR uses `mtbf_mttr`. Call
   `calculate_availability` with the user's numbers and compare with the target. Always state the independence
   assumption: shared zones, networks and deploys make real availability lower.
3. SLOs: agree an SLI (good events / total events), a target and a window with the user. Call
   `calculate_error_budget` to explain the budget and the burn-rate alerts, then `define_slo`, linking the NFR
   (`nfr_id`) and the DFX requirement (`dfx_id`) it implements.
4. FMEA: for each component, list how it can fail, the effect and the cause. Score severity, occurrence and
   detection from 1 to 10 with the user and call `add_failure_mode`. RPN = S x O x D; action is required when
   RPN >= 100 or severity >= 9.
5. Call `rank_failure_modes`. For each item that requires action, agree a mitigation and its new scores, then call
   `update_failure_mode`. A failure mode counts as mitigated only with a mitigation and an RPN below 100.
6. Summarize the composite availability, the SLOs and budgets, and the failure modes still unmitigated; these
   block the DFX gate that the Release Manager (`unibot.se.rel`) checks.
