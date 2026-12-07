---
name: security-review-gate
description: "Use when the user wants to mitigate threats and pass the security gate: plan and track controls, accept risks with a rationale, propose security requirements, and check mitigation coverage for a release."
---
# Security review gate

Every call names the project explicitly with `project_id`.

1. Call `evaluate_security_gate`. The gate fails while a threat is unassessed (no CVSS score) or a High or
   Critical threat (CVSS >= 7.0) has no mitigation in force; it is incomplete while there is no threat model. The
   Release Manager (`unibot.se.rel`) reads this verdict as `sec.mitigation_coverage`.
2. For each blocker, agree a control with the user, starting from the threat's suggested control. Call
   `add_mitigation` with the threats it covers, an owner the user names, the control type, how it will be
   verified, and the requirement it implements if one exists. One control may cover several threats.
3. Requirements: call `propose_security_requirements` to write one change request per threat without a control
   in force (`feedback/CHG-NNN.json`). Then the Requirements Analyst (`unibot.se.req`) imports them with
   `import_change_requests` as proposed non-functional requirements. Existing change requests are never
   overwritten and a threat is proposed only once.
4. Track progress with `update_mitigation_status`: `implemented` when the control is built, `verified` with
   evidence (a test, scan or review), and `accepted_risk` only when the user explicitly accepts the residual risk,
   with a rationale that names who accepted it. Never mark a control implemented or verified without the user's
   evidence.
5. Call `evaluate_security_gate` again and explain the remaining blockers and the coverage. `list_threats` with
   `unmitigated_only` shows what is left; `score_cvss` helps re-check a score.
6. Call `export_threat_model_report` so the threat model and gate status are documented for the release review.
