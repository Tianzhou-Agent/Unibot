"""The ten-AINA closed loop in one project, sharing nothing but documents under se/<project>/:

REQ -> ARCH -> DFX -> API -> SEC -> PLAN -> CODE -> TEST -> REL -> DLV. The nine-AINA vertical reaches a zero-waiver
release; the release is approved with rollout and rollback plans; the delivery stage audits the whole trace, notices
a gate whose inputs changed since it was recorded, records UAT (a rejection, the change request it raised and its
import into the requirements, then an approval), writes the handover runbook, assembles and verifies the delivery
package and archives the project. Afterwards every SE AINA refuses to change anything, and every read still works.
"""

from __future__ import annotations

from typing import Any

import pytest

from tests.plugins.se.support import API, ARCH, CODE, DFX, DLV, PLAN, REL, REQ, SEC, TEST, SeHost
from tests.plugins.se.test_se_build_vertical import release_vertical
from tianzhou_agent_platform.core.errors import PlatformError

P = "se/shop"


def _checks(readiness: dict[str, Any]) -> dict[str, str]:
    return {item["check_id"]: item["status"] for item in readiness["checks"]}


def _snapshot(se: SeHost) -> dict[str, str]:
    return {name: se.read_document(name) for name in se.document_names() if name.startswith(f"{P}/")}


def test_ten_ainas_deliver_and_archive_a_project_in_a_closed_loop(se: SeHost) -> None:
    vertical = release_vertical(se)

    # --- REL: rollout, rollback and the go decision ----------------------------------------------------------------
    se.call(REL, "plan_rollout", project_id="shop", version="1.0.0")
    se.call(REL, "create_rollback_plan", project_id="shop", version="1.0.0", feature_flags=["new-checkout"],
            migrations=[{"id": "M1", "description": "Add orders.total", "kind": "schema", "reversible": True}])  # fmt: skip
    decided = se.call(REL, "record_go_no_go", project_id="shop", version="1.0.0", decision="go",
                      approvers=["Release board"], rationale="Every gate passes without a waiver")  # fmt: skip
    assert decided["status"] == "approved" and decided["unwaived_blockers"] == []

    # --- DLV: the full trace across all ten stages -------------------------------------------------------------------
    matrix = se.call(DLV, "build_trace_matrix", project_id="shop")
    assert matrix["requirement_ids"] == ["REQ-001", "REQ-002", "REQ-003"]
    assert all(row["missing"] == [] for row in matrix["rows"])
    for kind in ("CMP", "DFX", "API", "THR", "MIT", "TSK", "TC", "REL"):
        assert matrix["coverage"][kind]["percent"] == 100.0, kind
    rows = {row["requirement_id"]: row for row in matrix["rows"]}
    assert set(vertical["mitigations"]) <= set(rows["REQ-003"]["forward"]["MIT"])
    assert set(vertical["cases"]) <= {case for row in matrix["rows"] for case in row["forward"]["TC"]}
    assert set(vertical["tasks"]) <= {task for row in matrix["rows"] for task in row["forward"]["TSK"]}
    assert all(count > 0 for count in matrix["stage_counts"].values())

    audit = se.call(DLV, "audit_trace_gaps", project_id="shop")
    assert audit["broken_links"] == [] and audit["orphans"] == [] and audit["unreadable"] == {}
    assert audit["uncovered"] == {"CMP": [], "TSK": [], "TC": [], "REL": []}
    # The plan's risk was imported from the failure mode before DFX re-scored it: a real suspect link.
    assert [(item["source"], item["target"], item["reason"]) for item in audit["suspect_links"]] == [
        ("RSK-001", "FM-001", "changed")
    ]

    impact = se.call(DLV, "analyze_change_impact", project_id="shop", artifact_id="REQ-003")
    assert impact["affected_releases"] == [{"release_id": "REL-1.0.0", "version": "1.0.0", "status": "approved"}]
    assert impact["blast_radius"]["level"] == "high"
    assert {"arch", "dfx", "api", "sec", "plan", "test", "rel"} <= set(impact["downstream"])
    endpoint = se.call(DLV, "analyze_change_impact", project_id="shop", artifact_id="orders:POST /orders")
    assert {"REQ-001", "REQ-003"} <= set(endpoint["upstream"]["req"])
    assert endpoint["downstream"]["plan"] and endpoint["downstream"]["test"]

    # --- DLV: readiness before delivery work; a gate whose inputs changed is stale -----------------------------------
    before = se.call(DLV, "evaluate_delivery_readiness", project_id="shop")
    assert not before["ready"] and before["release_id"] == "REL-1.0.0"
    assert [item.split(":")[0] for item in before["blockers"]] == [
        "package.assembled", "package.integrity", "uat.approved", "runbook.generated"]  # fmt: skip

    se.call(DFX, "define_slo", project_id="shop", name="Checkout availability", sli="good checkouts / all checkouts",
            target_percent=99.9, dfx_id="DFX-001")  # fmt: skip
    stale = se.call(DLV, "evaluate_delivery_readiness", project_id="shop")
    assert _checks(stale)["release.gate"] == "fail"
    assert "dfx/dfx.json changed since" in next(item for item in stale["blockers"] if item.startswith("release.gate"))
    regated = se.call(REL, "record_gate_result", project_id="shop", version="1.0.0")
    assert regated["gate_id"] == "GATE-002" and regated["verdict"] == "pass"
    assert _checks(se.call(DLV, "evaluate_delivery_readiness", project_id="shop"))["release.gate"] == "pass"

    # --- DLV: UAT, the change request it raises, and its import by the requirements stage -----------------------------
    rejected = se.call(DLV, "record_uat_signoff", project_id="shop", stakeholder="Ann", role="Product owner",
                       verdict="rejected", notes="Customers need to export their orders")  # fmt: skip
    blocked = se.call(DLV, "evaluate_delivery_readiness", project_id="shop")
    assert _checks(blocked)["uat.no_rejection"] == "fail"
    change = se.call(DLV, "raise_change_request", project_id="shop", title="Export orders as CSV",
                     description="When the user asks, the shop shall export the user's orders as CSV.",
                     uat_id=rejected["uat_id"])  # fmt: skip
    imported = se.call(REQ, "import_change_requests", project_id="shop")
    assert change["change_request"] == "CHG-001"
    assert [(item["change_request"], item["requirement_id"]) for item in imported["imported"]] == [
        ("CHG-001", "REQ-004")]  # fmt: skip
    new_row = se.call(DLV, "build_trace_matrix", project_id="shop", requirement_ids=["REQ-004"])["rows"][0]
    assert new_row["backward"]["origin"] == "CHG-001" and new_row["missing"] == ["CMP", "TSK", "TC", "REL"]
    se.call(DLV, "record_uat_signoff", project_id="shop", stakeholder="Ann", role="Product owner",
            verdict="approved", notes="Accepted; the export follows in the next release")  # fmt: skip
    se.call(DLV, "record_uat_signoff", project_id="shop", stakeholder="Bob", role="Operations lead",
            verdict="conditional", conditions=["Checkout dashboards before go-live"])  # fmt: skip

    # --- DLV: the handover runbook and the retrospective -------------------------------------------------------------
    runbook = se.call(DLV, "generate_handover_runbook", project_id="shop", contacts=["orders-oncall@example.com"])
    markdown = runbook["markdown"]
    assert runbook["gaps"] == [] and runbook["release_id"] == "REL-1.0.0"
    for expected in ("| SLO-001 | Checkout availability |", "| FM-001 | Orders DB |", "| GATE-002 pass |",
                     "Run the down migration of M1", "**Feature flags:** new-checkout", "| UAT-002 | Ann |",
                     "| UAT-003 | Bob | Operations lead | 1.0.0 | conditional | Checkout dashboards before go-live |",
                     "- Contact: orders-oncall@example.com", "## 11. Open items\n\nNone."):  # fmt: skip
        assert expected in markdown, expected
    assert f"| {vertical['mitigations'][0]} |" in markdown
    se.call(DLV, "add_lesson_learned", project_id="shop", stage="sec", category="went_well",
            summary="Generated STRIDE threats found every High risk before coding")  # fmt: skip
    se.call(DLV, "add_lesson_learned", project_id="shop", stage="code", category="action_item",
            summary="A cloud key reached the repository", root_cause="No pre-commit secret scan",
            recommendation="Run scan_secrets in the pre-commit hook", owner="Orders team")  # fmt: skip

    # --- DLV: the package, last; then the closure checklist and the archive ------------------------------------------
    package = se.call(DLV, "assemble_delivery_package", project_id="shop", release_version="1.0.0")
    paths = {item["path"] for item in package["files"]}
    assert {"project.json", "req/requirements.json", "arch/architecture.json", "dfx/dfx.json", "api/specs/orders.json",
            "sec/sec.json", "plan/plan.json", "plan/gantt.md", "code/code.json", "code/review-report.md",
            "test/test.json", "test/test-report.md", "release/REL-1.0.0.json", "release/CHANGELOG.md",
            "feedback/CHG-001.json", "delivery/delivery.json", "delivery/handover-runbook.md"} == paths  # fmt: skip
    assert package["gates"] == dict.fromkeys(("dfx", "test", "sec", "code", "plan"), "pass")
    assert package["releases"] == [{"release_id": "REL-1.0.0", "version": "1.0.0", "status": "approved",
                                    "last_gate": "pass", "decision": "go"}]  # fmt: skip
    assert se.call(DLV, "verify_package_integrity", project_id="shop")["valid"]

    ready = se.call(DLV, "evaluate_delivery_readiness", project_id="shop")
    assert ready["ready"] and ready["blockers"] == [] and set(_checks(ready).values()) == {"pass"}
    assert ready["package"] == {"package_id": "PKG-001", "digest": package["digest"]}
    assert "Conditional UAT approval by Bob: track the conditions" in ready["warnings"]
    assert "1 suspect link(s): their upstream artifact changed since linking" in ready["warnings"]

    archived = se.call(DLV, "archive_project", project_id="shop", archived_by="Dee (delivery manager)",
                       notes="Delivered and accepted")  # fmt: skip
    closure = archived["closure"]
    assert archived["status"] == "archived" and archived["warnings"] == []
    assert (closure["forced"], closure["release_version"], closure["package_id"], closure["manifest_digest"]) == (
        False, "1.0.0", "PKG-001", package["digest"])  # fmt: skip

    # --- Afterwards: every SE AINA refuses to write, and nothing changes ----------------------------------------------
    sealed = _snapshot(se)
    writes: list[tuple[str, str, dict[str, Any]]] = [
        (REQ, "add_requirement", {"kind": "functional", "title": "Late", "text": "The shop shall change late."}),
        (REQ, "import_change_requests", {}),
        (REQ, "delete_requirement", {"requirement_id": "REQ-004"}),
        (DFX, "add_dfx_requirement", {"dimension": "performance", "title": "p99 under 300 ms"}),
        (DFX, "delete_dfx_item", {"item_id": "SLO-001"}),
        (REL, "create_release", {"version": "1.1.0"}),
        (REL, "record_gate_result", {"version": "1.0.0"}),
        (REL, "cancel_release", {"version": "1.0.0", "reason": "Too late"}),
        (ARCH, "add_component", {"name": "Exporter", "kind": "worker"}),
        (ARCH, "remove_component", {"component_id": "CMP-004"}),
        (API, "init_api_spec", {"spec_name": "exports", "title": "Exports", "version": "1.0.0"}),
        (API, "delete_endpoint", {"spec_name": "orders", "method": "post", "path": "/orders"}),
        (SEC, "import_dfd_from_arch", {}),
        (SEC, "delete_threat", {"threat_id": vertical["high_threats"][0]}),
        (PLAN, "add_task", {"title": "Export orders"}),
        (PLAN, "delete_task", {"task_id": vertical["tasks"][0]}),
        (CODE, "register_artifact", {"path": "shop/exports/csv.py"}),
        (CODE, "delete_finding", {"finding_id": "FND-001"}),
        (TEST, "add_test_case", {"title": "Export", "kind": "e2e", "expected_result": "A CSV file"}),
        (TEST, "delete_test_case", {"case_id": vertical["cases"][0]}),
        (DLV, "record_uat_signoff", {"stakeholder": "Cy", "role": "Support", "verdict": "approved"}),
        (DLV, "raise_change_request", {"title": "More", "description": "Another change"}),
        (DLV, "assemble_delivery_package", {}),
        (DLV, "archive_project", {"archived_by": "Dee"}),
    ]
    for aina_id, tool, arguments in writes:
        with pytest.raises(PlatformError) as refused:
            se.call(aina_id, tool, project_id="shop", **arguments)
        assert "is archived" in refused.value.message, (aina_id, tool, refused.value.message)
    assert {aina_id for aina_id, _, _ in writes} == {REQ, DFX, REL, ARCH, API, SEC, PLAN, CODE, TEST, DLV}
    assert _snapshot(se) == sealed

    assert len(se.call(REQ, "list_requirements", project_id="shop")["requirement_ids"]) == 4
    assert se.call(DFX, "dfx_scorecard", project_id="shop")["verdict"] == "pass"
    assert se.call(REL, "get_release", project_id="shop", version="1.0.0")["release"]["status"] == "approved"
    assert len(se.call(ARCH, "list_architecture", project_id="shop")["component_ids"]) == 4
    assert len(se.call(API, "list_endpoints", project_id="shop")["endpoints"]) == 2
    assert se.call(SEC, "evaluate_security_gate", project_id="shop")["verdict"] == "pass"
    assert se.call(PLAN, "list_plan", project_id="shop")["task_ids"] == vertical["tasks"]
    assert se.call(CODE, "evaluate_quality_gate", project_id="shop")["verdict"] == "pass"
    # Read live, the exit criteria now include REQ-004 from the UAT change request; the published gate is unchanged.
    exit_criteria = se.call(TEST, "evaluate_exit_criteria", project_id="shop")
    assert exit_criteria["verdict"] == "fail" and exit_criteria["published_gate"]["verdict"] == "pass"
    assert se.call(DLV, "verify_package_integrity", project_id="shop")["valid"]  # the closure record is not hashed
    status = se.call(DLV, "get_delivery_status", project_id="shop")
    assert status["status"] == "archived" and status["lesson_count"] == 2
    assert status["closure"]["manifest_digest"] == package["digest"]
