---
name: threat-modeling
description: "Use when the user wants a threat model of a system: data flow diagram from the architecture, trust boundaries, STRIDE threats, CVSS scores, and a privacy and authentication scan of the API specs."
---
# Threat modeling

Every call names the project explicitly with `project_id`. The components and dependencies come from the
Architecture Designer (`unibot.se.arch`) and the API contracts from the API Contract Designer (`unibot.se.api`).

1. Call `import_dfd_from_arch`. Components become DFD elements (processes, data stores, external entities) and
   dependencies become data flows with their protocol and data classification. Re-run it after the architecture
   changes; it reports removed items and threats left without a target (stale).
2. Ask the user where trust changes: the internet, a DMZ, internal services, restricted data. Call
   `define_trust_boundary` for each zone with the elements inside it. Flows between zones are marked as crossing.
3. Call `generate_stride_threats`. It applies 38 STRIDE-per-element rules and gives each threat a default CVSS
   v3.1 vector and a suggested control. Re-running adds only new threats.
4. Review the threats with the user (`list_threats`, filter by boundary or severity). When a default score does
   not fit the system, agree a vector, check it with `score_cvss`, and re-assess the threat with `add_threat`
   and its `threat_id`. Add threats the rules cannot know (business logic abuse, insider risks) with `add_threat`.
   Delete a false positive with `delete_threat` only after the user confirms.
5. Call `scan_api_privacy_and_auth`. For each real finding (personal data in URLs, unauthenticated writes, secrets
   in responses), record a threat on the operation with `add_threat` (`target_kind` endpoint, target like
   `orders:POST /orders`), and tell the API designer what to change.
6. Call `export_threat_model_report` and give the user the document path. Continue with the
   security-review-gate skill to mitigate the threats.
