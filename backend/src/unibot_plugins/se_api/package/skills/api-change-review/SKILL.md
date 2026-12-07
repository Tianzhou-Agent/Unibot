---
name: api-change-review
description: "Use when the user wants to version, compare or retire an API: freeze a version snapshot, find breaking changes and the semver bump, deprecate or remove operations."
---
# API change review

Every call names the project explicitly with `project_id` and the contract with `spec_name`.

1. Call `list_api_specs` to see each contract's current version and its frozen snapshots.
2. To compare, call `diff_api_specs` from the last snapshot to the current spec (omit `to_version`) or between two
   snapshots. Explain each breaking change in client terms (what breaks for whom), then the additions. The
   recommended version follows semver: breaking changes need a major bump, additions a minor one, description or
   example changes a patch.
3. Prefer evolution to breakage: instead of removing or renaming, add the new operation or field, then call
   `deprecate_endpoint` on the old one with a sunset date and the replacement. Removing an operation with
   `delete_endpoint` is permanent and breaking; do it only after the user confirms, and report the snapshots and
   documents it lists.
4. Before freezing, call `lint_api_spec`: a contract with lint errors should not be released.
5. Call `snapshot_api_version` with the agreed version. Snapshots are immutable; a version cannot be frozen twice.
   If it warns that the version does not advance far enough for the changes, tell the user the required version.
6. `export_openapi_json` with `version` returns the frozen contract of a release, with its digest; the Release
   Manager (`unibot.se.rel`) can list it in the release scope.
