---
name: test-execution-report
description: "Use when the user reports test results or defects: record runs against a build digest, track defects from open to closed, check the exit criteria for a release and write the test report."
---
# Test execution and report

Every call names the project explicitly with `project_id`.

1. Record results only as the user or their CI reports them. Call `record_test_run` with the `build_digest` of the
   tested build (sha256 of the artifact), the `contract_digest` when an API contract was tested, the environment
   and one result per executed case (pass, fail, skip, blocked). Never record a result that was not reported, and
   never mark designed cases as passed.
2. For each failure, call `report_defect` with a severity (S1 critical, S2 major, S3 minor, S4 trivial), the owner
   the user names and the failing case and run.
3. Track each defect with `transition_defect`: open -> in_progress -> resolved -> verified -> closed. `wont_fix`
   needs a rationale naming who decided; a defect that comes back is `reopened`. Invalid transitions are refused.
   Closed defects reach the changelog and the version bump of the Release Manager (`unibot.se.rel`).
4. After fixes, record a new run of the new build. Only results on the current build (the latest run's
   build_digest) count; re-running only the failed cases of the same build is fine.
5. Call `evaluate_exit_criteria`. `unibot.se.rel` reads it as `test.exit_criteria`: incomplete without a run or
   with cases not executed on the current build; fail on failing or blocked cases, open S1/S2 defects, or active
   requirements and security controls not verified; pass otherwise. When it says the published gate is stale,
   record the next run (or any test change) to republish it.
6. Call `export_test_report` and give the user the document path. `coverage_matrix` shows designed versus verified
   coverage.
