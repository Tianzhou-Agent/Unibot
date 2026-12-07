---
name: design-api-contract
description: "Use when the user wants to design or write an HTTP API contract: OpenAPI spec, operations, schemas, examples, security, lint findings, and requirement traceability."
---
# Design an API contract

Every call names the project explicitly with `project_id` and the contract with `spec_name` (a slug such as
`orders`). Contracts are OpenAPI 3.1.0; schemas are JSON Schema 2020-12.

1. Call `list_api_specs`. If the contract does not exist, call `init_api_spec` with the title, the first version
   (e.g. 0.1.0), the base path or server URLs, the default authentication (bearer, api_key, oauth2 or none) and
   the component (CMP- of the Architecture Designer, `unibot.se.arch`) that serves it.
2. Define the reusable data shapes first with `define_schema` (PascalCase names, required fields, formats,
   descriptions and one realistic example). A warning means the example does not match the schema: fix one.
3. Add each operation with `add_endpoint`: resource paths in kebab-case plural nouns without verbs
   (`/orders/{orderId}`), a lowerCamelCase operationId, a summary, tags, parameters, the request body, a success
   response and the 4xx and 5xx error responses with an error schema. List queries need pagination parameters.
   Mark an operation `public` only when the user says it needs no authentication. Link the requirements
   (`requirement_ids`) and DFX items (`dfx_ids`) it implements.
4. Call `lint_api_spec` and fix every error; discuss warnings with the user. Call `validate_examples` and fix every
   failing example at the JSON path it reports.
5. Call `check_requirement_coverage` to find active requirements no operation covers and links to unknown or
   retired requirements. `list_endpoints` reports suspect links: requirements that changed after the operation
   was written; review those operations with the user.
6. `export_openapi_json` returns the canonical document for code generation, tests and the security review
   (`unibot.se.sec` reads the specs directly).
