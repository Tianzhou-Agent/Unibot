"""The Solution Delivery Manager's tools (unibot.se.dlv), called through the host exactly as the agent calls them,
against real Documents written by the other SE AINAs."""

from __future__ import annotations

import hashlib
import json
from typing import Any

import pytest

from tests.plugins.se.support import ARCH, DLV, REL, REQ, TEST, SeHost
from tianzhou_agent_platform.aina.document.service import DocumentService
from tianzhou_agent_platform.core.errors import PlatformError

P = "se/shop"
CHECKOUT_AC = [{"given": "a cart with items", "when": "the user pays", "then": "an order is created"}]


def fails(se: SeHost, aina_id: str, tool: str, **arguments: Any) -> PlatformError:
    with pytest.raises(PlatformError) as caught:
        se.call(aina_id, tool, **arguments)
    return caught.value


def project(se: SeHost) -> str:
    """REQ-001 designed, verified by derived cases and released; REQ-002 only written down. Returns CMP-001."""
    se.call(REQ, "init_project", project_id="shop", name="Web shop", stakeholders=["Ann (product owner)"])
    se.call(REQ, "add_requirement", project_id="shop", kind="functional", title="Checkout", status="approved",
            text="When the user pays, the shop shall create an order.", acceptance_criteria=CHECKOUT_AC)  # fmt: skip
    se.call(REQ, "add_requirement", project_id="shop", kind="functional", title="Order history", status="approved",
            text="When the user asks, the shop shall list the orders.")  # fmt: skip
    component = se.call(ARCH, "add_component", project_id="shop", name="Orders", kind="service")["component_id"]
    se.call(ARCH, "allocate_requirements", project_id="shop",
            allocations=[{"requirement_id": "REQ-001", "component_ids": [component]}])  # fmt: skip
    se.call(TEST, "derive_gwt_cases", project_id="shop")
    se.call(REL, "create_release", project_id="shop", version="1.0.0", requirement_ids=["REQ-001"])
    return str(component)


def _delete(se: SeHost, name: str) -> None:
    documents: DocumentService = se.app.state.document_service
    se.run(documents.delete_document, name, **se._actor)  # noqa: SLF001


# --- Shared rules ---------------------------------------------------------------------------------------------------


def test_delivery_needs_the_project_and_an_archived_project_refuses_its_writes(se: SeHost) -> None:
    missing = [
        fails(se, DLV, "build_trace_matrix", project_id="shop"),
        fails(se, DLV, "record_uat_signoff", project_id="shop", stakeholder="Ann", role="PO", verdict="approved"),
        fails(se, DLV, "add_lesson_learned", project_id="shop", stage="req", category="improve", summary="More"),
    ]
    project(se)
    se.put_document(f"{P}/delivery/closure.json", json.dumps({"status": "archived"}))

    assert all("create it with unibot.se.req init_project" in error.message for error in missing)
    for tool, arguments in [
        ("assemble_delivery_package", {}),
        ("record_uat_signoff", {"stakeholder": "Ann", "role": "PO", "verdict": "approved"}),
        ("generate_handover_runbook", {}),
        ("add_lesson_learned", {"stage": "req", "category": "went_well", "summary": "Clear criteria"}),
        ("raise_change_request", {"title": "Export", "description": "Export orders"}),
        ("archive_project", {"archived_by": "Dee", "force": True, "notes": "Already archived, archive again"}),
    ]:
        assert "is archived" in fails(se, DLV, tool, project_id="shop", **arguments).message, tool
    assert se.call(DLV, "build_trace_matrix", project_id="shop")["requirement_ids"] == ["REQ-001", "REQ-002"]
    assert se.call(DLV, "get_delivery_status", project_id="shop")["status"] == "archived"
    assert not any(name.startswith((f"{P}/delivery/delivery", f"{P}/feedback/")) for name in se.document_names())


# --- Traceability ---------------------------------------------------------------------------------------------------


def test_matrix_and_audit_follow_real_links_and_report_gaps_orphans_broken_and_suspect_links(se: SeHost) -> None:
    component = project(se)
    matrix = se.call(DLV, "build_trace_matrix", project_id="shop")
    rows = {row["requirement_id"]: row for row in matrix["rows"]}

    assert rows["REQ-001"]["forward"]["CMP"] == [component]
    assert rows["REQ-001"]["forward"]["TC"] == ["TC-001", "TC-002"]
    assert rows["REQ-001"]["forward"]["REL"] == ["REL-1.0.0"] and rows["REQ-001"]["missing"] == ["TSK"]
    assert rows["REQ-002"]["missing"] == ["CMP", "TSK", "TC", "REL"]
    assert matrix["coverage"]["TC"] == {"covered": 1, "total": 2, "percent": 50.0}
    only = se.call(DLV, "build_trace_matrix", project_id="shop", requirement_ids=["REQ-002"])
    assert only["requirement_ids"] == ["REQ-002"]

    # REQ-001 changes (version 2); REQ-002 is allocated, then deleted; one component serves nothing.
    se.call(REQ, "update_requirement", project_id="shop", requirement_id="REQ-001",
            text="When the user pays, the shop shall create exactly one order.")  # fmt: skip
    se.call(ARCH, "allocate_requirements", project_id="shop",
            allocations=[{"requirement_id": "REQ-002", "component_ids": [component]}])  # fmt: skip
    se.call(REQ, "delete_requirement", project_id="shop", requirement_id="REQ-002")
    spare = se.call(ARCH, "add_component", project_id="shop", name="Spare", kind="worker")["component_id"]
    se.call(ARCH, "add_component", project_id="shop", name="Payment provider", kind="external")
    gaps = se.call(DLV, "audit_trace_gaps", project_id="shop")

    assert gaps["uncovered"] == {"CMP": [], "TSK": ["REQ-001"], "TC": [], "REL": []}
    assert [item["id"] for item in gaps["orphans"]] == [spare]
    assert [(item["source"], item["target"], item["reason"]) for item in gaps["broken_links"]] == [
        (component, "REQ-002", "missing")
    ]
    assert [(item["source"], item["target"], item["linked_version"], item["current_version"])
            for item in gaps["suspect_links"]] == [
        (component, "REQ-001", 1, 2), ("TC-001", "REQ-001", 1, 2), ("TC-002", "REQ-001", 1, 2),
        ("REL-1.0.0", "REQ-001", 1, 2),
    ]  # fmt: skip
    test_only = se.call(DLV, "audit_trace_gaps", project_id="shop", stage="test")
    assert {item["source"] for item in test_only["suspect_links"]} == {"TC-001", "TC-002"}
    assert test_only["broken_links"] == [] and test_only["orphans"] == []

    # A document a user broke is reported; the rest of the audit still works.
    se.put_document(f"{P}/dfx/dfx.json", "{not json")
    audited = se.call(DLV, "audit_trace_gaps", project_id="shop")
    assert list(audited["unreadable"]) == ["dfx/dfx.json"] and audited["summary"]["broken_links"] == 1


def test_change_impact_runs_both_ways_and_names_the_affected_releases(se: SeHost) -> None:
    component = project(se)

    requirement = se.call(DLV, "analyze_change_impact", project_id="shop", artifact_id="REQ-001")
    assert requirement["upstream"] == {}
    assert requirement["downstream"] == {"arch": [component], "test": ["TC-001", "TC-002"], "rel": ["REL-1.0.0"]}
    assert requirement["affected_releases"] == [{"release_id": "REL-1.0.0", "version": "1.0.0",
                                                 "status": "candidate"}]  # fmt: skip
    assert requirement["blast_radius"] == {"artifacts": 4, "stages": ["arch", "test", "rel"], "level": "medium"}
    case = se.call(DLV, "analyze_change_impact", project_id="shop", artifact_id="TC-001")
    assert case["upstream"] == {"req": ["REQ-001"]} and case["downstream"] == {}
    assert case["affected_releases"][0]["release_id"] == "REL-1.0.0" and case["blast_radius"]["level"] == "none"
    release = se.call(DLV, "analyze_change_impact", project_id="shop", artifact_id="REL-1.0.0")
    assert release["upstream"] == {"req": ["REQ-001"]} and release["affected_releases"] == []

    unknown = fails(se, DLV, "analyze_change_impact", project_id="shop", artifact_id="orders:GET /nothing")
    invalid = fails(se, DLV, "analyze_change_impact", project_id="shop", artifact_id="not an id")
    assert "neither an artifact" in unknown.message
    assert invalid.code == "INVALID_REQUEST"  # the host's argument check: the call never reaches the server


# --- The delivery package -------------------------------------------------------------------------------------------


def test_the_package_hashes_every_document_and_verification_finds_every_change(se: SeHost) -> None:
    project(se)
    before = fails(se, DLV, "verify_package_integrity", project_id="shop")
    unbound = fails(se, DLV, "assemble_delivery_package", project_id="shop", release_version="9.9.9")
    package = se.call(DLV, "assemble_delivery_package", project_id="shop", release_version="1.0.0")

    assert "call assemble_delivery_package first" in before.message and "REL-9.9.9 does not exist" in unbound.message
    assert package["package_id"] == "PKG-001" and package["release_version"] == "1.0.0"
    files = {item["path"]: item for item in package["files"]}
    assert set(files) == {"project.json", "req/requirements.json", "arch/architecture.json", "test/test.json",
                          "release/REL-1.0.0.json"}  # fmt: skip
    charter = se.read_document(f"{P}/project.json").encode("utf-8")
    assert files["project.json"] == {"path": "project.json", "sha256": hashlib.sha256(charter).hexdigest(),
                                     "bytes": len(charter)}  # fmt: skip
    assert package["file_count"] == 5 and package["total_bytes"] == sum(item["bytes"] for item in files.values())
    assert package["releases"] == [{"release_id": "REL-1.0.0", "version": "1.0.0", "status": "candidate"}]
    assert package["gates"] == {"dfx": "unknown", "test": "incomplete", "sec": "unknown", "code": "unknown",
                                "plan": "unknown"}  # fmt: skip
    manifest = se.document_json(f"{P}/delivery/manifest.json")
    assert manifest["digest"] == package["digest"] and manifest["package_id"] == "PKG-001"

    intact = se.call(DLV, "verify_package_integrity", project_id="shop")
    assert intact["valid"] and intact["modified"] == intact["missing"] == intact["extra"] == []

    se.put_document(f"{P}/project.json", se.read_document(f"{P}/project.json").replace("Web shop", "Web shop 2"))
    _delete(se, f"{P}/test/test.json")
    se.put_document(f"{P}/notes/handover.md", "# Notes")
    tampered = se.call(DLV, "verify_package_integrity", project_id="shop")
    assert not tampered["valid"] and tampered["manifest_consistent"]
    assert (tampered["modified"], tampered["missing"], tampered["extra"]) == (
        ["project.json"], ["test/test.json"], ["notes/handover.md"])  # fmt: skip

    again = se.call(DLV, "assemble_delivery_package", project_id="shop")
    assert again["package_id"] == "PKG-002" and again["release_version"] is None
    assert se.call(DLV, "verify_package_integrity", project_id="shop")["valid"]

    edited = {**se.document_json(f"{P}/delivery/manifest.json"), "digest": "sha256:" + "0" * 64}
    se.put_document(f"{P}/delivery/manifest.json", json.dumps(edited))
    forged = se.call(DLV, "verify_package_integrity", project_id="shop")
    assert not forged["valid"] and not forged["manifest_consistent"] and forged["modified"] == []


# --- UAT, runbook, lessons and change requests ----------------------------------------------------------------------


def test_uat_signoffs_need_a_release_and_the_latest_verdict_of_each_stakeholder_counts(se: SeHost) -> None:
    se.call(REQ, "init_project", project_id="shop", name="Web shop")
    no_release = fails(se, DLV, "record_uat_signoff", project_id="shop", stakeholder="Ann", role="PO",
                       verdict="approved")  # fmt: skip
    se.call(REL, "create_release", project_id="shop", version="1.0.0")
    conditional = fails(se, DLV, "record_uat_signoff", project_id="shop", stakeholder="Bob", role="Ops",
                        verdict="conditional")  # fmt: skip
    silent = fails(se, DLV, "record_uat_signoff", project_id="shop", stakeholder="Ann", role="PO", verdict="rejected")
    rejected = se.call(DLV, "record_uat_signoff", project_id="shop", stakeholder="Ann", role="Product owner",
                       verdict="rejected", notes="Checkout misses the CSV export")  # fmt: skip
    se.call(DLV, "record_uat_signoff", project_id="shop", stakeholder="Bob", role="Operations", verdict="conditional",
            conditions=["Dashboards before go-live"])  # fmt: skip
    approved = se.call(DLV, "record_uat_signoff", project_id="shop", stakeholder="Ann", role="Product owner",
                       verdict="approved", release_version="1.0.0")  # fmt: skip

    assert "no release to accept" in no_release.message
    assert "needs its conditions" in conditional.message and "needs notes" in silent.message
    assert rejected["uat_id"] == "UAT-001" and rejected["standing"]["rejected"] == ["Ann"]
    assert rejected["warnings"] == ["REL-1.0.0 is candidate, not approved"]
    assert approved["uat_id"] == "UAT-003" and approved["release_id"] == "REL-1.0.0"
    assert approved["standing"] == {"approved": ["Ann"], "rejected": [], "conditional": ["Bob"],
                                    "signoffs": ["UAT-003", "UAT-002"]}  # fmt: skip
    status = se.call(DLV, "get_delivery_status", project_id="shop")
    assert status["status"] == "in_delivery" and [item["id"] for item in status["uat_signoffs"]] == [
        "UAT-001", "UAT-002", "UAT-003"]  # fmt: skip


def test_the_runbook_is_written_deterministically_and_lessons_are_recorded(se: SeHost) -> None:
    project(se)
    first = se.call(DLV, "generate_handover_runbook", project_id="shop", contacts=["orders-oncall@example.com"])
    second = se.call(DLV, "generate_handover_runbook", project_id="shop", contacts=["orders-oncall@example.com"])

    assert first["path"] == f"{P}/delivery/handover-runbook.md" and first["release_id"] == "REL-1.0.0"
    assert first["digest"] == second["digest"] and first["markdown"] == second["markdown"]
    assert se.read_document(f"{P}/delivery/handover-runbook.md") == first["markdown"]
    assert first["digest"] == "sha256:" + hashlib.sha256(first["markdown"].encode("utf-8")).hexdigest()
    assert first["markdown"].startswith("# Operational handover runbook: Web shop")
    assert "- Contact: orders-oncall@example.com" in first["markdown"]
    assert "- Stakeholder: Ann (product owner)" in first["markdown"]
    assert first["gaps"] == ["slos", "failure_modes", "security", "rollout", "rollback", "uat"]
    record = se.call(DLV, "get_delivery_status", project_id="shop")["runbook"]
    assert record["digest"] == first["digest"] and record["release_version"] == "1.0.0"
    assert record["sources"]["project.json"] == 1 and record["sources"]["dfx/dfx.json"] is None

    owner_missing = fails(se, DLV, "add_lesson_learned", project_id="shop", stage="test", category="action_item",
                          summary="Contract tests came late", recommendation="Generate them with the API")  # fmt: skip
    se.call(DLV, "add_lesson_learned", project_id="shop", stage="req", category="went_well",
            summary="Acceptance criteria were testable")  # fmt: skip
    lesson = se.call(DLV, "add_lesson_learned", project_id="shop", stage="test", category="action_item",
                     summary="Contract tests came late", root_cause="The spec changed after test design",
                     recommendation="Generate contract tests when the API is baselined", owner="QA lead")  # fmt: skip

    assert "needs a recommendation and an owner" in owner_missing.message
    assert lesson["lesson_id"] == "LSN-002" and lesson["counts"] == {"went_well": 1, "improve": 0, "action_item": 1}
    status = se.call(DLV, "get_delivery_status", project_id="shop")
    assert status["lesson_count"] == 2 and [item["id"] for item in status["lessons"]["action_item"]] == ["LSN-002"]


def test_change_requests_take_the_next_free_number_and_feed_the_requirements_stage(se: SeHost) -> None:
    project(se)
    user_request = {"title": "Dark mode", "description": "A dark theme", "status": "pending"}
    se.put_document(f"{P}/feedback/CHG-001.json", json.dumps(user_request))
    se.put_document(f"{P}/feedback/CHG-004.json", json.dumps({**user_request, "status": "rejected"}))
    se.call(DLV, "record_uat_signoff", project_id="shop", stakeholder="Ann", role="PO", verdict="rejected",
            notes="Needs a CSV export")  # fmt: skip

    no_target = fails(se, DLV, "raise_change_request", project_id="shop", title="Drop history", change="remove",
                      description="Order history is not needed")  # fmt: skip
    no_uat = fails(se, DLV, "raise_change_request", project_id="shop", title="Export", description="CSV export",
                   uat_id="UAT-009")  # fmt: skip
    added = se.call(DLV, "raise_change_request", project_id="shop", title="Export orders as CSV", uat_id="UAT-001",
                    description="Users can export their orders as CSV", priority="must")  # fmt: skip
    modified = se.call(DLV, "raise_change_request", project_id="shop", title="Faster checkout", change="modify",
                       target="REQ-077", description="Checkout completes in under 2 s")  # fmt: skip

    assert "needs its target requirement" in no_target.message and "UAT-009 does not exist" in no_uat.message
    assert added["change_request"] == "CHG-005" and added["path"] == f"{P}/feedback/CHG-005.json"
    assert modified["change_request"] == "CHG-006" and modified["warnings"] == [
        f"REQ-077 does not exist in {P}/req/requirements.json"]  # fmt: skip
    assert json.loads(se.read_document(f"{P}/feedback/CHG-001.json")) == user_request  # never overwritten
    written = se.document_json(f"{P}/feedback/CHG-005.json")
    assert {key: written[key] for key in ("title", "change", "target", "status", "kind", "priority", "source_stage",
                                          "uat_id")} == {
        "title": "Export orders as CSV", "change": "add", "target": None, "status": "pending", "kind": "functional",
        "priority": "must", "source_stage": "delivery", "uat_id": "UAT-001",
    }  # fmt: skip

    imported = se.call(REQ, "import_change_requests", project_id="shop")
    assert [(item["change_request"], item.get("requirement_id")) for item in imported["imported"]] == [
        ("CHG-001", "REQ-003"), ("CHG-005", "REQ-004"), ("CHG-006", None)]  # fmt: skip
    assert [item["change_request"] for item in imported["skipped"]] == ["CHG-004"]
    requirement = se.call(REQ, "list_requirements", project_id="shop")["requirements"][-1]
    assert (requirement["id"], requirement["status"], requirement["priority"], requirement["origin"]) == (
        "REQ-004", "proposed", "must", "CHG-005")  # fmt: skip
    status = se.call(DLV, "get_delivery_status", project_id="shop")
    assert [item["change_request"] for item in status["change_requests"]] == ["CHG-005", "CHG-006"]
    # The new requirement's origin is its backward trace.
    row = se.call(DLV, "build_trace_matrix", project_id="shop", requirement_ids=["REQ-004"])["rows"][0]
    assert row["backward"] == {"origin": "CHG-005", "source": "change request CHG-005"}


# --- Readiness and closure ------------------------------------------------------------------------------------------


def test_archive_needs_readiness_or_a_justified_force_and_then_locks_the_project(se: SeHost) -> None:
    project(se)
    readiness = se.call(DLV, "evaluate_delivery_readiness", project_id="shop")

    assert not readiness["ready"] and readiness["release_id"] == "REL-1.0.0"
    assert {item["check_id"]: item["status"] for item in readiness["checks"]} == {
        "release.approved": "fail", "release.gate": "fail", "package.assembled": "fail", "package.integrity": "fail",
        "uat.approved": "fail", "uat.no_rejection": "pass", "runbook.generated": "fail",
        "trace.no_broken_links": "pass",
    }  # fmt: skip
    assert readiness["trace"]["broken_links"] == 0
    assert "5 coverage gap(s) of active requirements (audit_trace_gaps)" in readiness["warnings"]

    refused = fails(se, DLV, "archive_project", project_id="shop", archived_by="Dee")
    unjustified = fails(se, DLV, "archive_project", project_id="shop", archived_by="Dee", force=True, notes="ok")
    assert "is not ready for closure: release.approved" in refused.message and "force=true" in refused.message
    assert "justification of at least 20 characters" in unjustified.message
    assert f"{P}/delivery/closure.json" not in se.document_names()

    archived = se.call(DLV, "archive_project", project_id="shop", archived_by="Dee", force=True,
                       notes="Pilot ends here; the customer accepted it informally")  # fmt: skip
    closure = se.document_json(f"{P}/delivery/closure.json")
    assert archived["status"] == "archived" and closure["status"] == "archived" and closure["forced"] is True
    assert closure["archived_by"] == "Dee" and closure["release_version"] == "1.0.0"
    assert closure["readiness_blockers"] == readiness["blockers"] and archived["warnings"] == [
        "Archived with 6 accepted blocker(s)"]  # fmt: skip
    assert "is archived" in fails(se, DLV, "archive_project", project_id="shop", archived_by="Dee").message
    assert "is archived" in fails(se, REQ, "add_requirement", project_id="shop", kind="functional", title="Late",
                                  text="The shop shall accept late changes.").message  # fmt: skip
    status = se.call(DLV, "get_delivery_status", project_id="shop")
    assert status["status"] == "archived" and status["closure"]["archived_by"] == "Dee"


def test_a_project_reopened_by_hand_can_be_archived_again(se: SeHost) -> None:
    """A user may reopen a project by editing closure.json; archiving overwrites that record."""
    project(se)
    se.put_document(f"{P}/delivery/closure.json", json.dumps({"status": "open"}))
    readiness = se.call(DLV, "evaluate_delivery_readiness", project_id="shop", release_version="1.0.0")
    assert not readiness["ready"]
    archived = se.call(DLV, "archive_project", project_id="shop", archived_by="Dee", force=True,
                       notes="Reopened by hand earlier; closing it again")  # fmt: skip
    assert archived["revision"] == 1 and archived["closure"].get("package_id") is None
