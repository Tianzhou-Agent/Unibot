---
name: release-readiness
description: "Use when the user asks whether a release is ready to ship: evaluate the release gate from the stages' evidence, handle blockers and waivers, and record the go/no-go decision."
---
# Release readiness

Every call names the project explicitly with `project_id` and the release by its semantic `version`.

1. Call `list_releases` (or `get_release`) to find the release candidate. A cancelled release cannot be gated.
2. Call `evaluate_release_gate`. It reads the evidence each stage publishes:
   - `dfx.dfx_scorecard` from the DFX Design Assistant (`unibot.se.dfx`),
   - `test.exit_criteria`, `sec.mitigation_coverage`, `code.quality_gate` and `plan.milestones` from the test,
     security, code and planning stages.
   A check is `pass`, `fail`, `unknown` (no usable evidence) or `waived`. Missing evidence is never a pass.
   By default every stage is required, so an unknown check blocks; pass `required_gates` only when the user
   explicitly scopes the gate to fewer stages, and say which checks stay unknown.
3. Explain every blocker in plain words and who can fix it (for example: mitigate a failure mode or fix a
   checklist gap in the DFX Design Assistant, then evaluate again).
4. Waivers: only when the user explicitly asks to accept a risk. Call `override_gate` for one check at a time,
   with the approver's name and a written justification. It never clears other blockers. Never invent an
   approver.
5. Call `record_gate_result` to save the evidence snapshot (GATE-001, ...) with the input revisions.
6. Record the decision with `record_go_no_go`: `go` or `no_go`, the approvers the user names, and the rationale.
   If blockers remain, recommend `no_go`; a `go` with unwaived blockers is recorded with a warning.
