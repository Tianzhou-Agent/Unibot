---
name: test-design
description: "Use when the user wants test cases designed: derive them from acceptance criteria and API contracts, pick input values with boundary values, equivalence classes and pairwise combinations, and cover requirements, DFX items and security controls."
---
# Test design

Every call names the project explicitly with `project_id`. Designed cases are plans, not evidence: never tell the
user a requirement is tested until a run of a build passed (test-execution-report skill).

1. Call `derive_gwt_cases`. Each Given/When/Then acceptance criterion of an active requirement of the Requirements
   Analyst (`unibot.se.req`) becomes a positive and a negative case. Requirements without criteria are reported:
   ask the user to add criteria in `unibot.se.req` rather than inventing them here.
2. Call `generate_api_contract_tests` for the contracts of the API Contract Designer (`unibot.se.api`): happy path,
   400, 401 and 404 cases per operation. Report the responses the spec does not document to the API designer.
3. For inputs with ranges or options, call `generate_boundary_values` (numeric range, string length or enum) and use
   its accept and reject values in the steps of the cases. For features with several interacting options (browser,
   locale, payment method, ...), call `generate_pairwise_matrix` and add one case per row, or one data-driven case.
4. Add cases the documents cannot derive with `add_test_case`: performance, resilience (DFX items, `dfx_ids`) and
   security cases for every control in force of the Security Analyst (`unibot.se.sec`, `mitigation_ids`).
5. Call `coverage_matrix`. Close the gaps in designed coverage (requirements, DFX items, controls without a case).
   It also lists suspect links: cases whose requirement or control changed since they were designed; review and
   update them with `add_test_case`.
6. `list_test_artifacts` filters cases by kind, result or what they verify. Delete a case with `delete_test_case`
   only after the user confirms.
