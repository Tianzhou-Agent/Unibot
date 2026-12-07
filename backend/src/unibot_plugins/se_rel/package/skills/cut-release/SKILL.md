---
name: cut-release
description: "Use when the user wants to prepare a new release: choose the version, create the release candidate, write the changelog, and plan the rollout and rollback."
---
# Cut a release

Every call names the project explicitly with `project_id`.

1. Version: call `compute_version_bump` with the current version and the evidence: `from_baseline` (the last
   released requirements baseline) and `to_baseline` (or current), breaking API changes, API additions and bug
   fixes. Breaking changes or removed functional requirements mean major; new or changed functional requirements
   or API additions mean minor; fixes only mean patch. Show the evidence and let the user confirm the version.
2. Call `create_release` with the version, the requirements baseline (freeze one first with the Requirements
   Analyst, `unibot.se.req`, if none exists), the APIs in scope and the build digest when known.
3. Call `generate_changelog` with the same `from_baseline` to write the Keep a Changelog entry into
   `se/<project>/release/CHANGELOG.md`. Show the user the entry.
4. Call `plan_rollout`. The bake times and abort criteria come from the SLOs of the DFX Design Assistant
   (`unibot.se.dfx`); if it warns that no SLO exists, suggest defining them first. Make clear this is a plan:
   nothing is deployed.
5. Ask the user about database or data migrations and feature flags, then call `create_rollback_plan`. Point out
   every irreversible migration: a rollback cannot undo it, so backups and a forward fix are needed.
6. Continue with the release-readiness workflow to gate the release. If the user abandons the candidate, call
   `cancel_release` with the reason after they confirm.
