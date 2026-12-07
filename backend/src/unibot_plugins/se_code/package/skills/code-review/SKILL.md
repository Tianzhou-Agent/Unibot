---
name: code-review
description: "Use when the user wants code reviewed: complexity and maintainability metrics, imports that break the architecture layers, hard-coded secrets, technical debt, and review findings recorded with their location and severity."
---
# Code review

Every call names the project explicitly with `project_id`. Give the source in exactly one way:

- `file_ref` of a file the user attached (preferred for real code, and always for code that may hold secrets),
- `document_path` of a document in the user's Documents (a code file, or Markdown with one fenced code block),
- `content` with the exact source text and its repository `path`.

The source is analyzed in memory: the review keeps its path, a sha256 digest, metrics and redacted findings, never
the code itself. Never repeat a secret value back to the user, even when they pasted it.

1. Call `analyze_python_complexity` for each module. Explain the functions with the highest cyclomatic complexity,
   deep nesting and a low Maintainability Index; findings are recorded when a threshold is exceeded.
2. Call `check_arch_layer_imports` with the modules and their components (`component_id` per source, or
   `module_map` prefixes for other packages). Imports must follow the layer rules of the Architecture Designer
   (`unibot.se.arch`); violations and imports without a declared dependency become findings.
3. Call `scan_secrets` on every file. Each match is redacted (e.g. `AKIA****`) before it is shown or saved. Tell the
   user to remove the secret, rotate it and load it from a secret store; a security requirement for this belongs to
   the Security Analyst (`unibot.se.sec`).
4. Call `scan_tech_debt` for TODO/FIXME/HACK markers, suppressions, bare or broad except clauses and long lines.
5. Record what the analyses cannot see (logic errors, missing validation, poor names) with `add_review_finding`,
   with the line, a category and a severity, linked to the requirement or component it concerns.
6. `list_findings` filters by severity, status, category and artifact and shows suspect links. `register_artifact`
   records modules reviewed elsewhere (with their digest). Delete a finding with `delete_finding` only after the
   user confirms; prefer marking it a false positive (quality-gate skill).
