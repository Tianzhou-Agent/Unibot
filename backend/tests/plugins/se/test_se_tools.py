"""Each pilot SE AINA's tools, called through the host exactly as the agent calls them, against real Documents."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.plugins.se.support import DFX, REL, REQ, SeHost
from tianzhou_agent_platform.core.errors import PlatformError

P = "se/shop"
CRITERIA = [{"given": "a cart", "when": "the user pays", "then": "an order exists"}]


def fails(se: SeHost, aina_id: str, tool: str, **arguments: Any) -> PlatformError:
    with pytest.raises(PlatformError) as caught:
        se.call(aina_id, tool, **arguments)
    return caught.value


def project(se: SeHost) -> None:
    se.call(REQ, "init_project", project_id="shop", name="Shop", goals=["Sell online"], stakeholders=["Ops (on call)"])


def requirement(se: SeHost, **arguments: Any) -> dict[str, Any]:
    values = {
        "project_id": "shop",
        "kind": "functional",
        "title": "Checkout",
        "text": "When the user pays, the checkout service shall create an order.",
        "acceptance_criteria": CRITERIA,
    }
    return se.call(REQ, "add_requirement", **{**values, **arguments})


# --- Shared document rules ------------------------------------------------------------------------------------------


def test_project_ids_are_checked_before_any_path_is_built(se: SeHost) -> None:
    uppercase = fails(se, REQ, "init_project", project_id="Shop", name="x")
    traversal = fails(se, REQ, "init_project", project_id="a..b", name="x")

    assert uppercase.code == "INVALID_REQUEST"  # the host's schema check: the server is never called
    assert [name for name, _ in se.mcp.calls] == ["init_project"]  # only the '..' call reached the server
    assert traversal.code == "TOOL_ERROR" and "without '..'" in traversal.message
    assert se.document_names() == []


def test_every_result_names_the_project_and_revision_and_revisions_grow(se: SeHost) -> None:
    project(se)
    first = requirement(se)
    second = requirement(se, title="Refund")
    stored = se.document_json(f"{P}/req/requirements.json")

    assert (first["project_id"], first["revision"], first["requirement_id"]) == ("shop", 1, "REQ-001")
    assert (second["revision"], second["requirement_id"]) == (2, "REQ-002")
    assert stored["revision"] == 2 and [item["id"] for item in stored["requirements"]] == ["REQ-001", "REQ-002"]


def test_user_edited_documents_are_validated(se: SeHost) -> None:
    project(se)
    requirement(se)
    se.put_document(f"{P}/req/requirements.json", "{not json")
    broken = fails(se, REQ, "list_requirements", project_id="shop")
    stored = se.document_json(f"{P}/project.json")
    se.put_document(
        f"{P}/req/requirements.json", json.dumps({"project_id": "shop", "requirements": [{"id": "REQ-001"}]})
    )
    invalid = fails(se, REQ, "list_requirements", project_id="shop")
    se.put_document(f"{P}/project.json", json.dumps({**stored, "colour": "red"}))
    extra = fails(se, REQ, "get_project", project_id="shop")

    assert "se/shop/req/requirements.json is not valid JSON" in broken.message
    assert "se/shop/req/requirements.json is not valid: requirements.0.kind: Field required" in invalid.message
    assert "colour: Extra inputs are not permitted" in extra.message


def test_an_archived_project_refuses_every_write_but_stays_readable(se: SeHost) -> None:
    project(se)
    requirement(se)
    se.put_document(f"{P}/delivery/closure.json", json.dumps({"status": "archived", "archived_by": "delivery"}))

    for aina_id, tool, arguments in [
        (REQ, "add_requirement", {"project_id": "shop", "kind": "functional", "title": "x", "text": "The a shall b."}),
        (
            DFX,
            "add_failure_mode",
            {
                "project_id": "shop",
                "component": "db",
                "failure_mode": "down",
                "effect": "x",
                "severity": 5,
                "occurrence": 2,
                "detection": 2,
            },
        ),
        (REL, "create_release", {"project_id": "shop", "version": "1.0.0"}),
    ]:
        assert "is archived" in fails(se, aina_id, tool, **arguments).message
    assert se.call(REQ, "list_requirements", project_id="shop")["requirement_ids"] == ["REQ-001"]
    assert not any(name.startswith(f"{P}/dfx/") or name.startswith(f"{P}/release/") for name in se.document_names())


def test_stage_tools_need_the_project_first(se: SeHost) -> None:
    assert (
        "create it with unibot.se.req init_project"
        in fails(se, DFX, "define_slo", project_id="shop", name="a", sli="b", target_percent=99.9).message
    )
    assert (
        "create it with unibot.se.req init_project"
        in fails(se, REL, "create_release", project_id="shop", version="1.0.0").message
    )


# --- REQ ------------------------------------------------------------------------------------------------------------


def test_project_charter(se: SeHost) -> None:
    project(se)
    again = fails(se, REQ, "init_project", project_id="shop", name="Other")
    summary = se.call(REQ, "get_project", project_id="shop")

    assert "already exists" in again.message
    assert summary["charter"]["goals"] == ["Sell online"] and summary["closure_status"] == "open"
    assert summary["stages"] == {"project": ["project.json"]} and summary["dfx_gate"] is None


def test_update_bumps_the_version_and_lint_classify_duplicates(se: SeHost) -> None:
    project(se)
    requirement(se)
    requirement(se, title="Checkout again", text="When the user pays, the checkout service shall create one order.")
    requirement(
        se,
        kind="non_functional",
        title="Fast checkout",
        text="The checkout API should respond quickly.",
        acceptance_criteria=None,
    )
    updated = se.call(
        REQ,
        "update_requirement",
        project_id="shop",
        requirement_id="REQ-003",
        target_metric="p95 latency <= 300 ms",
        nfr_category="performance_efficiency",
    )
    unchanged = fails(
        se,
        REQ,
        "update_requirement",
        project_id="shop",
        requirement_id="REQ-003",
        nfr_category="performance_efficiency",
    )
    nothing = fails(se, REQ, "update_requirement", project_id="shop", requirement_id="REQ-003")
    lint = se.call(REQ, "lint_requirements", project_id="shop")
    duplicates = se.call(REQ, "find_duplicate_requirements", project_id="shop", threshold=0.6)
    nfrs = se.call(REQ, "classify_nfrs", project_id="shop")
    listed = se.call(REQ, "list_requirements", project_id="shop", kind="non_functional", search="QUICKLY")

    assert updated["changed_fields"] == ["nfr_category", "target_metric"] and updated["requirement"]["version"] == 2
    assert "nothing changed" in unchanged.message and "Nothing to update" in nothing.message
    assert {(item["requirement_id"], item["rule_id"]) for item in lint["findings"]} == {
        ("REQ-003", "AMB-001"),
        ("REQ-003", "AC-001"),
        ("REQ-003", "EARS-001"),
    }
    assert lint["ears_patterns"] == {"REQ-001": "event_driven", "REQ-002": "event_driven", "REQ-003": "unclassified"}
    assert [(pair["first"], pair["second"]) for pair in duplicates["pairs"]] == [("REQ-001", "REQ-002")]
    assert nfrs["nfrs"][0]["category"] == "performance_efficiency" and nfrs["unmeasurable"] == []
    assert nfrs["nfrs"][0]["dfx_dimensions"] == ["performance", "scalability"]
    assert listed["requirement_ids"] == ["REQ-003"]


def test_prioritize_baseline_and_diff(se: SeHost) -> None:
    project(se)
    for title in ("A", "B", "C", "D"):
        requirement(se, title=title)
    scores = [
        {"requirement_id": "REQ-001", "business_value": 8, "time_criticality": 8, "risk_reduction": 8, "size": 2},
        {"requirement_id": "REQ-002", "business_value": 5, "time_criticality": 5, "risk_reduction": 5, "size": 5},
        {"requirement_id": "REQ-003", "business_value": 13, "time_criticality": 13, "risk_reduction": 13, "size": 8},
        {"requirement_id": "REQ-004", "business_value": 3, "time_criticality": 3, "risk_reduction": 3, "size": 5},
    ]
    prioritized = se.call(REQ, "prioritize_requirements", project_id="shop", scores=scores)
    twice = fails(se, REQ, "prioritize_requirements", project_id="shop", scores=[scores[0], scores[0]])
    baseline = se.call(REQ, "baseline_requirements", project_id="shop", tag="v1")
    reused = fails(se, REQ, "baseline_requirements", project_id="shop", tag="v1")
    se.call(REQ, "update_requirement", project_id="shop", requirement_id="REQ-002", status="approved")
    requirement(se, title="E")
    se.call(REQ, "delete_requirement", project_id="shop", requirement_id="REQ-004")
    se.call(REQ, "baseline_requirements", project_id="shop", tag="v2")
    diff = se.call(REQ, "diff_baselines", project_id="shop", from_tag="v1", to_tag="v2")
    current = se.call(REQ, "diff_baselines", project_id="shop", from_tag="v2")

    assert [(item["requirement_id"], item["moscow"]) for item in prioritized["priorities"]] == [
        ("REQ-001", "must"),
        ("REQ-003", "must"),
        ("REQ-002", "should"),
        ("REQ-004", "could"),
    ]
    assert prioritized["budget"]["must_effort_percent"] == 50.0 and prioritized["budget"]["budget_ok"]
    assert "scored twice" in twice.message
    assert baseline["path"] == f"{P}/req/baselines/v1.json" and baseline["revision"] == 1
    assert "immutable" in reused.message
    assert diff["summary"] == {"added": 1, "removed": 1, "modified": 1}
    assert diff["modified"][0]["id"] == "REQ-002" and diff["modified"][0]["fields"] == ["status"]
    assert current["summary"] == {"added": 0, "removed": 0, "modified": 0}
    assert se.document_json(f"{P}/req/baselines/v1.json")["requirements"][3]["id"] == "REQ-004"  # frozen


def test_change_requests_are_found_by_name_not_by_search(se: SeHost) -> None:
    """22 change requests: a Host API search would stop at 20 and also match other documents' content."""
    project(se)
    requirement(se)
    for number in range(1, 23):
        se.put_document(
            f"{P}/feedback/CHG-{number:03d}.json",
            json.dumps(
                {
                    "title": f"Gift wrap option {number}",
                    "description": "The checkout service shall offer gift wrapping.",
                    "status": "pending",
                }
            ),
        )
    se.put_document(
        f"{P}/feedback/CHG-023.json",
        json.dumps({"title": "Drop fax", "change": "remove", "target": "REQ-001", "status": "open"}),
    )
    se.put_document(f"{P}/feedback/CHG-024.json", json.dumps({"title": "Old", "status": "rejected"}))
    se.put_document(f"{P}/feedback/CHG-025.json", "{broken")
    se.put_document(
        f"{P}/feedback/CHG-026.json", json.dumps({"title": "Ghost", "change": "modify", "target": "REQ-099"})
    )
    se.put_document(f"{P}/feedback/notes.md", "CHG-001 was discussed")
    se.put_document("elsewhere/CHG-027.json", json.dumps({"title": "Other project"}))

    first = se.call(REQ, "import_change_requests", project_id="shop")
    again = se.call(REQ, "import_change_requests", project_id="shop")
    proposed = se.call(REQ, "list_requirements", project_id="shop", status="proposed")

    assert len(first["proposal_ids"]) == 24 and first["proposal_ids"][0] == "CP-001"
    assert {item["change_request"]: item["reason"][:20] for item in first["skipped"]} == {
        "CHG-024": "status is 'rejected'",
        "CHG-025": "Document se/shop/fee",
    }
    assert first["warnings"] == ["CHG-026 targets REQ-099, which does not exist"]
    remove = next(item for item in first["imported"] if item["change_request"] == "CHG-023")
    assert remove["target_requirement"] == "REQ-001" and "requirement_id" not in remove
    assert again["proposal_ids"] == [] and len(again["skipped"]) == 26
    assert len(proposed["requirement_ids"]) == 22 and proposed["requirements"][0]["origin"] == "CHG-001"


# --- DFX ------------------------------------------------------------------------------------------------------------


def test_dfx_links_are_soft_validated_against_the_requirements(se: SeHost) -> None:
    project(se)
    requirement(se)
    requirement(se, kind="non_functional", title="Uptime", text="The shop shall be available 99.9% of each month.")
    linked = se.call(
        DFX,
        "add_dfx_requirement",
        project_id="shop",
        dimension="availability",
        title="Two zones",
        nfr_id="REQ-002",
        component_id="CMP-001",
    )
    functional = se.call(
        DFX, "add_dfx_requirement", project_id="shop", dimension="testability", title="Contract tests", nfr_id="REQ-001"
    )
    missing = se.call(
        DFX, "add_dfx_requirement", project_id="shop", dimension="performance", title="Fast", nfr_id="REQ-042"
    )
    listed = se.call(DFX, "list_dfx_items", project_id="shop", kind="requirement", dimension="availability")

    assert linked["dfx_id"] == "DFX-001" and linked["warnings"] == []
    assert (
        linked["dfx_requirement"]["trace"][0]["target"] == "REQ-002"
        and linked["dfx_requirement"]["trace"][0]["target_version"] == 1
    )
    assert "functional requirement" in functional["warnings"][0]
    assert "REQ-042 does not exist" in missing["warnings"][0]
    assert [item["id"] for item in listed["dfx_requirements"]] == ["DFX-001"] and listed["slos"] == []
    assert [(item["target"], item["reason"]) for item in listed["suspect_links"]] == [("REQ-042", "missing")]


def test_checklist_assessments_failure_modes_and_gate(se: SeHost) -> None:
    project(se)
    checklist = se.call(
        DFX, "generate_dfx_checklist", project_id="shop", dimensions=["availability"], component_types=["database"]
    )
    unknown = fails(
        se,
        DFX,
        "assess_dfx_checklist",
        project_id="shop",
        assessments=[{"check_id": "XYZ-01", "status": "pass", "evidence": "e"}],
    )
    assessed = se.call(
        DFX,
        "assess_dfx_checklist",
        project_id="shop",
        assessments=[
            {"check_id": "AVL-01", "status": "fail", "evidence": "single zone"},
            {"check_id": "AVL-03", "status": "pass", "evidence": "managed failover tested 2026-11"},
        ],
    )
    added = se.call(
        DFX,
        "add_failure_mode",
        project_id="shop",
        component="orders-db",
        failure_mode="primary lost",
        effect="no orders",
        severity=9,
        occurrence=3,
        detection=4,
    )
    ranked = se.call(DFX, "rank_failure_modes", project_id="shop")
    rescored = se.call(
        DFX,
        "update_failure_mode",
        project_id="shop",
        fm_id="FM-001",
        mitigation="hot standby",
        occurrence=2,
        detection=2,
    )
    fixed = se.call(
        DFX,
        "assess_dfx_checklist",
        project_id="shop",
        assessments=[{"check_id": "AVL-01", "status": "pass", "evidence": "3 zones since 2026-11"}],
    )
    card = se.call(DFX, "dfx_scorecard", project_id="shop")
    stored = se.document_json(f"{P}/dfx/dfx.json")

    assert (
        checklist["check_ids"] == ["AVL-01", "AVL-03", "AVL-05"] and checklist["unassessed"] == checklist["check_ids"]
    )
    assert "Unknown checklist ids: XYZ-01" in unknown.message
    assert [gap["check_id"] for gap in assessed["open_gaps"]] == ["AVL-01"] and assessed["gate"]["verdict"] == "fail"
    assert added["failure_mode"]["rpn"] == 108 and added["failure_mode"]["action_required"]
    assert ranked["unmitigated"] == ["FM-001"]
    assert (
        rescored["rpn_change"] == {"from": 108, "to": 36}
        and rescored["mitigated"]
        and rescored["failure_mode"]["action_required"]
    )
    assert fixed["gate"]["verdict"] == "pass" and fixed["open_gaps"] == []
    assert card["verdict"] == "pass" and card["published_gate"]["verdict"] == "pass"
    assert stored["gates"]["dfx_scorecard"]["verdict"] == "pass" and stored["revision"] == card["revision"] == 4
    assert stored["failure_modes"][0]["history"][0]["rpn"] == 108


def test_calculators_slos_report_and_delete(se: SeHost) -> None:
    project(se)
    availability = se.call(
        DFX, "calculate_availability", mode="k_of_n", availabilities=[0.99], k=2, n=3, target_percent=99.99
    )
    bad = fails(se, DFX, "calculate_availability", mode="k_of_n", availabilities=[0.99], k=4, n=3)
    capacity = se.call(
        DFX, "plan_capacity", qps=1000, latency_ms=200, concurrency_per_instance=50, target_utilization=0.8
    )
    budget = se.call(DFX, "calculate_error_budget", target_percent=99.95, window="28d")
    dfx_item = se.call(DFX, "add_dfx_requirement", project_id="shop", dimension="availability", title="HA")
    slo = se.call(
        DFX,
        "define_slo",
        project_id="shop",
        name="Checkout",
        sli="successful checkouts / all",
        target_percent=99.9,
        dfx_id="DFX-001",
    )
    no_dfx = fails(se, DFX, "define_slo", project_id="shop", name="x", sli="y", target_percent=99.0, dfx_id="DFX-009")
    report = se.call(DFX, "render_dfx_report", project_id="shop")
    deleted = se.call(DFX, "delete_dfx_item", project_id="shop", item_id=dfx_item["dfx_id"])

    assert availability["availability"] == pytest.approx(0.999702) and availability["meets_target"] is False
    assert "independently" in availability["assumption"]
    assert "k cannot exceed n" in bad.message
    assert capacity["instances_with_headroom"] == 6
    assert budget["error_budget_minutes"] == 20.16
    assert slo["slo_id"] == "SLO-001" and slo["slo"]["error_budget_minutes"] == 43.2
    assert "DFX requirement DFX-009 does not exist" in no_dfx.message
    assert report["path"] == f"{P}/dfx/dfx-report.md" and report["verdict"] == "incomplete"
    assert "| availability | 0/6 |" in se.read_document(f"{P}/dfx/dfx-report.md")
    assert deleted["warnings"] == ["SLO-001 still names DFX-001 as its DFX requirement"]


# --- REL ------------------------------------------------------------------------------------------------------------


def test_release_records_versions_and_changelog(se: SeHost) -> None:
    project(se)
    requirement(se)
    se.call(REQ, "baseline_requirements", project_id="shop", tag="v1")
    requirement(se, title="Refunds", text="When a refund is approved, the payment service shall return the money.")
    se.call(REQ, "baseline_requirements", project_id="shop", tag="v2")
    created = se.call(
        REL, "create_release", project_id="shop", version="1.1.0", baseline_tag="v2", build_digest="sha256:" + "b" * 64
    )
    duplicate = fails(se, REL, "create_release", project_id="shop", version="1.1.0")
    no_baseline = fails(se, REL, "create_release", project_id="shop", version="1.2.0", baseline_tag="v9")
    unknown = se.call(REL, "create_release", project_id="shop", version="1.0.0", requirement_ids=["REQ-001", "REQ-077"])
    bump = se.call(
        REL,
        "compute_version_bump",
        project_id="shop",
        current_version="1.0.0",
        from_baseline="v1",
        to_baseline="v2",
        bug_fixes=["DEF-1 rounding"],
    )
    breaking = se.call(
        REL,
        "compute_version_bump",
        project_id="shop",
        current_version="0.9.0",
        breaking_api_changes=["remove /v1/cart"],
    )
    changelog = se.call(
        REL, "generate_changelog", project_id="shop", version="1.1.0", from_baseline="v1", release_date="2026-12-01"
    )
    regenerated = se.call(
        REL, "generate_changelog", project_id="shop", version="1.1.0", from_baseline="v1", release_date="2026-12-02"
    )
    se.put_document(f"{P}/release/notes.md", "REL-9.9.9 draft notes")
    listed = se.call(REL, "list_releases", project_id="shop")
    text = se.read_document(f"{P}/release/CHANGELOG.md")

    assert created["release_id"] == "REL-1.1.0" and created["scope"]["requirement_ids"] == ["REQ-001", "REQ-002"]
    assert "already exists" in duplicate.message and "Baseline 'v9' does not exist" in no_baseline.message
    assert unknown["warnings"] == ["REQ-077 does not exist in the current requirements"]
    assert bump["bump"] == "minor" and bump["next_version"] == "1.1.0"
    assert bump["evidence"]["minor"] == ["added functional requirement REQ-002 Refunds"]
    assert bump["evidence"]["patch"] == ["bug fix: DEF-1 rounding"]
    assert breaking["next_version"] == "1.0.0" and "declares the public API stable" in breaking["notes"][0]
    assert changelog["sections"] == {"Added": ["REQ-002 Refunds"]} and changelog["revision"] == 2
    assert regenerated["revision"] == 3
    assert text.count("## [1.1.0]") == 1 and "## [1.1.0] - 2026-12-02" in text
    assert listed["release_ids"] == ["REL-1.0.0", "REL-1.1.0"]


def test_waivers_cancellation_and_rollback(se: SeHost) -> None:
    project(se)
    se.call(REL, "create_release", project_id="shop", version="1.0.0")
    se.call(
        REL,
        "record_go_no_go",
        project_id="shop",
        version="1.0.0",
        decision="go",
        approvers=["Ana"],
        rationale="first launch",
    )
    se.call(REL, "create_release", project_id="shop", version="1.1.0")
    se.put_document(
        f"{P}/test/test.json",
        json.dumps({"revision": 4, "gates": {"exit_criteria": {"verdict": "pass", "summary": "all green"}}}),
    )
    passing = fails(
        se,
        REL,
        "override_gate",
        project_id="shop",
        version="1.1.0",
        check_id="test.exit_criteria",
        justification="x" * 25,
        approver="Ana",
    )
    short = fails(
        se,
        REL,
        "override_gate",
        project_id="shop",
        version="1.1.0",
        check_id="sec.mitigation_coverage",
        justification="too short",
        approver="Ana",
    )
    waived = se.call(
        REL,
        "override_gate",
        project_id="shop",
        version="1.1.0",
        check_id="sec.mitigation_coverage",
        justification="Pen test booked for next sprint",
        approver="CISO",
    )
    rollback = se.call(
        REL,
        "create_rollback_plan",
        project_id="shop",
        version="1.1.0",
        migrations=[
            {"id": "M1", "description": "add column", "reversible": True},
            {"id": "M2", "description": "rewrite prices", "kind": "data", "reversible": False},
        ],
        feature_flags=["new-cart"],
    )
    go = se.call(
        REL, "record_go_no_go", project_id="shop", version="1.1.0", decision="go", approvers=["Ana"], rationale="needed"
    )
    cancelled = se.call(REL, "cancel_release", project_id="shop", version="1.1.0", reason="superseded")
    after = fails(se, REL, "record_gate_result", project_id="shop", version="1.1.0")
    release = se.call(REL, "get_release", project_id="shop", version="1.1.0")["release"]

    assert "nothing to waive" in passing.message
    assert short.code == "INVALID_REQUEST"  # the justification is mandatory and must say something
    assert waived["waived"] == "sec.mitigation_coverage" and waived["previous_status"] == "unknown"
    assert [item.split(":")[0] for item in waived["remaining_blockers"]] == [
        "dfx.dfx_scorecard",
        "code.quality_gate",
        "plan.milestones",
    ]
    assert rollback["rollback_plan"]["previous_version"] == "1.0.0" and rollback["irreversible_migrations"] == ["M2"]
    assert "Irreversible migrations M2" in rollback["warnings"][0]
    assert go["status"] == "approved" and "3 unwaived blocker(s)" in go["warnings"][0]
    assert cancelled["status"] == "cancelled" and "is cancelled (superseded)" in after.message
    assert release["status"] == "cancelled" and release["waivers"][0]["approver"] == "CISO"
