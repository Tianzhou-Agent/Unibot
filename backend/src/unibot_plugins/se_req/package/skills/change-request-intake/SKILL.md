---
name: change-request-intake
description: Use when the user wants to bring change requests or feedback into the requirements, review their impact on a baseline, or retire requirements.
---
# Change request intake

Every call names the project explicitly with `project_id`.

1. Change requests are documents named `se/<project>/feedback/CHG-001.json` (title, description, change: add,
   modify or remove, target requirement, status). Call `import_change_requests` to turn the pending ones into
   change proposals. An `add` request creates a requirement with status `proposed`.
2. Report the imported proposals, the skipped files and why (already imported, not pending, invalid), and any
   proposal whose target requirement does not exist.
3. Review each proposal with the user:
   - accept an added requirement with `update_requirement` (status `approved`), after fixing its text and
     acceptance criteria; reject it with status `rejected`;
   - apply a `modify` proposal to its target with `update_requirement`;
   - for a `remove` proposal prefer status `deprecated`. Use `delete_requirement` only when the requirement was
     never released, and only after the user confirms.
4. `update_requirement` and `delete_requirement` list downstream artifacts (DFX items, SLOs, releases) that
   reference the requirement. Tell the user those are now suspect and need a review in their own assistants.
5. Run `lint_requirements` on the changed requirements, then `diff_baselines` against the last baseline to show
   the impact of the change set.
