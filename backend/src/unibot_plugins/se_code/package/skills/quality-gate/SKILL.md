---
name: quality-gate
description: "Use when the user wants to pass the code quality gate for a release: set thresholds, resolve or accept findings with a rationale, re-analyze fixed code, check the gate verdict and export the review report."
---
# Quality gate

Every call names the project explicitly with `project_id`.

1. Agree the thresholds with the user and call `set_quality_thresholds` when they differ from the defaults (max
   complexity 10, max nesting 4, min Maintainability Index 20, no open high findings, secrets and layer violations
   fail the gate). Threshold findings are re-derived from the stored metrics.
2. Call `evaluate_quality_gate`. The Release Manager (`unibot.se.rel`) reads this verdict as `code.quality_gate`. It
   is incomplete until the code is analyzed and fails on open secrets, critical findings, layer violations,
   threshold breaches or too many open high findings.
3. For each blocker, the fix belongs in the code. After the user changes it, run the same analysis again
   (`analyze_python_complexity`, `scan_secrets`, ...) on the new source: findings that are gone are closed
   automatically and the digest records which source was reviewed.
4. Use `resolve_finding` for decisions, not for fixes: `false_positive` or `wont_fix` only when the user decides so,
   with a rationale that names who decided; `fixed` for a manual finding the user fixed. Never accept a hard-coded
   secret: it must be removed and rotated.
5. Call `evaluate_quality_gate` again, then `export_review_report` and give the user the document path.
   `list_findings` shows what is left.
