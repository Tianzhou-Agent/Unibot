---
name: traceability-audit
description: "Use when the user asks what traces to what across the project: build the requirements traceability matrix, find coverage gaps, orphans, broken and suspect links, and analyze the impact of changing an artifact."
---
# Traceability audit

Every call names the project explicitly with `project_id`. The audit reads the documents of every stage; it never
changes them. Fixes belong to the stage that owns the artifact.

1. Call `build_trace_matrix`. Each row is a requirement with the artifacts that derive from it, directly or
   through other artifacts: components (CMP), ADRs, DFX items, SLOs, API endpoints, threats (THR), mitigations
   (MIT), tasks (TSK), code artifacts (ART), test cases (TC) and releases (REL). Summarize the coverage per kind.
2. Call `audit_trace_gaps` and explain each finding with its owner:
   - uncovered requirements: not allocated to a component (`unibot.se.arch`), not planned (`unibot.se.plan`),
     without a test case (`unibot.se.test`) or in no release (`unibot.se.rel`);
   - orphans: artifacts that trace to no requirement; link them or remove them in their own stage;
   - broken links: they point at a deleted artifact; they block delivery;
   - suspect links: the upstream artifact changed since the link was made; review the downstream artifact.
3. When the user plans to change an artifact, call `analyze_change_impact` with its id (for example `REQ-001`,
   `CMP-002` or `orders:POST /orders`). Present the downstream artifacts by stage, the affected releases and the
   blast radius before the change is made.
