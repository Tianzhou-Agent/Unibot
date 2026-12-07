---
name: project-closure
description: "Use when the user wants to close or archive a delivered project: evaluate delivery readiness, capture lessons learned, and archive the project so no SE AINA changes it any more."
---
# Project closure

Every call names the project explicitly with `project_id`. Archiving is permanent: afterwards no SE AINA accepts a
change to the project, and only reads keep working.

1. Call `get_delivery_status`, then `evaluate_delivery_readiness`. The checklist: an approved release with a
   passing recorded gate whose inputs did not change since, an assembled and intact delivery package, at least
   one approved UAT sign-off and no unresolved rejection, a handover runbook, and no broken trace link. Explain
   each blocker and the workflow that fixes it (solution-delivery, or the owning stage). Mention suspect links and
   coverage gaps from the warnings.
2. Run a short retrospective with the user and record each lesson with `add_lesson_learned`: what went well,
   what to improve, and action items with an owner and a recommendation.
3. If the package changed since it was assembled, assemble it again (solution-delivery), then check
   `verify_package_integrity`.
4. Only when the user explicitly confirms, call `archive_project` with their name as `archived_by`. If blockers
   remain and the user still wants to archive, pass `force` with their justification in `notes`; it is recorded
   with the accepted blockers. Never force an archive on your own.
