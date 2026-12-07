---
name: solution-delivery
description: "Use when the user wants to hand a release over: record UAT sign-offs, raise change requests from UAT feedback, generate the operational handover runbook, and assemble and verify the delivery package."
---
# Solution delivery

Every call names the project explicitly with `project_id`. The release to deliver is normally the newest approved
one; name `release_version` when the user means another. Releases, gates and go/no-go decisions belong to the
Release Manager (`unibot.se.rel`): if no release is approved, send the user there first.

1. Call `get_delivery_status` to see what is already recorded.
2. UAT: for every stakeholder who accepted or refused the release, call `record_uat_signoff` with their name,
   role and verdict. A rejection needs the reason in `notes`; a conditional approval needs its `conditions`.
   Never record a sign-off the user did not report, and never invent a stakeholder.
3. For each change the stakeholders asked for, call `raise_change_request` (link the `uat_id`). It writes a
   pending `feedback/CHG-NNN.json`; tell the user to import it with the Requirements Analyst (`unibot.se.req`
   `import_change_requests`). A rejection is resolved only by a new approval of the same stakeholder.
4. Call `generate_handover_runbook`, with the on-call `contacts` the user names. Show the user the `gaps` it
   reports (for example no SLO or no rollback plan) and who can fill them.
5. Last, after every other change: call `assemble_delivery_package` (bind it to the release with
   `release_version`), then `verify_package_integrity`. Any later change to a project document makes the package
   invalid; assemble it again. Continue with the project-closure workflow to close the project.
