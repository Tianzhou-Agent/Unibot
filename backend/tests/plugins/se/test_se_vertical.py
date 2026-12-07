"""The vertical slice: requirements -> DFX -> release gate blocked -> mitigated and waived -> pass, in one project.

The three AINAs share nothing but documents under se/<project>/. The test stage does not exist yet, so its evidence
is written the way the user (or a later AINA) would write it.
"""

from __future__ import annotations

import json
from typing import Any

from tests.plugins.se.support import DFX, REL, REQ, SeHost

P = "se/shop"


def _criteria(then: str) -> list[dict[str, str]]:
    return [{"given": "normal traffic", "when": "the journey runs", "then": then}]


def _requirements(se: SeHost) -> None:
    se.call(REQ, "init_project", project_id="shop", name="Web shop", goals=["Sell online"], constraints=["EU hosting"])
    for arguments in (
        {
            "kind": "functional",
            "title": "Checkout",
            "text": "When the user pays, the checkout service shall create an order.",
        },
        {
            "kind": "functional",
            "title": "Refunds",
            "text": "When a refund is approved, the payment service shall return the money.",
        },
        {
            "kind": "non_functional",
            "title": "Checkout availability",
            "text": "The checkout service shall be available 99.9% of each 30-day window.",
            "nfr_category": "reliability",
            "target_metric": "availability >= 99.9% per 30 days",
        },
        {
            "kind": "non_functional",
            "title": "Checkout latency",
            "text": "The checkout API shall respond within 300 ms at p95.",
            "nfr_category": "performance_efficiency",
            "target_metric": "p95 latency <= 300 ms",
        },
    ):
        se.call(
            REQ, "add_requirement", project_id="shop", acceptance_criteria=_criteria("the target holds"), **arguments
        )


def test_requirements_to_dfx_to_a_gated_release(se: SeHost) -> None:
    # --- REQ: capture, check, prioritize and freeze -------------------------------------------------------------
    _requirements(se)
    lint = se.call(REQ, "lint_requirements", project_id="shop")
    nfrs = se.call(REQ, "classify_nfrs", project_id="shop")
    se.call(
        REQ,
        "prioritize_requirements",
        project_id="shop",
        scores=[
            {
                "requirement_id": f"REQ-00{index}",
                "business_value": value,
                "time_criticality": 5,
                "risk_reduction": 3,
                "size": size,
            }
            for index, value, size in ((1, 13, 5), (2, 5, 3), (3, 8, 3), (4, 5, 2))
        ],
    )
    baseline = se.call(REQ, "baseline_requirements", project_id="shop", tag="v1")

    assert lint["findings"] == []
    assert {row["requirement_id"]: row["dfx_dimensions"] for row in nfrs["nfrs"]} == {
        "REQ-003": ["reliability", "availability"],
        "REQ-004": ["performance", "scalability"],
    }
    assert baseline["requirement_ids"] == ["REQ-001", "REQ-002", "REQ-003", "REQ-004"]

    # --- DFX: derive, size, assess; the DFX gate fails -----------------------------------------------------------
    se.call(
        DFX,
        "add_dfx_requirement",
        project_id="shop",
        dimension="availability",
        title="Two zones",
        target="N+1 across 2 zones",
        nfr_id="REQ-003",
    )
    se.call(
        DFX,
        "add_dfx_requirement",
        project_id="shop",
        dimension="performance",
        title="Latency budget",
        target="p95 <= 300 ms",
        nfr_id="REQ-004",
    )
    slo = se.call(
        DFX,
        "define_slo",
        project_id="shop",
        name="Checkout success",
        sli="successful checkouts / checkouts",
        target_percent=99.9,
        dfx_id="DFX-001",
        nfr_id="REQ-003",
    )
    composite = se.call(
        DFX, "calculate_availability", mode="series", availabilities=[0.9995, 0.9999], target_percent=99.9
    )
    capacity = se.call(
        DFX,
        "plan_capacity",
        qps=400,
        latency_ms=150,
        concurrency_per_instance=20,
        growth_rate_per_period=0.2,
        horizon_periods=3,
    )
    se.call(
        DFX,
        "add_failure_mode",
        project_id="shop",
        component="orders-db",
        failure_mode="primary lost",
        effect="checkout fails",
        cause="zone outage",
        severity=9,
        occurrence=3,
        detection=4,
        dfx_id="DFX-001",
    )
    checks = se.call(
        DFX,
        "generate_dfx_checklist",
        project_id="shop",
        dimensions=["availability", "performance"],
        component_types=["service", "database"],
    )
    se.call(
        DFX,
        "assess_dfx_checklist",
        project_id="shop",
        assessments=[
            {"check_id": "AVL-01", "status": "pass", "evidence": "3 replicas in 2 zones"},
            {"check_id": "PRF-01", "status": "pass", "evidence": "latency budget in design doc"},
            {"check_id": "PRF-02", "status": "fail", "evidence": "no load test yet"},
        ],
    )
    failing = se.call(DFX, "dfx_scorecard", project_id="shop")

    assert slo["error_budget"]["error_budget_minutes"] == 43.2
    assert composite["meets_target"] is True and capacity["instances"] == 5  # ceil(400 * 0.15 / (20 * 0.7))
    assert {"AVL-01", "PRF-01", "PRF-02"} <= set(checks["check_ids"])
    assert failing["verdict"] == "fail"
    assert failing["blockers"] == ["PRF-02 failed: Load tested at peak", "FM-001 unmitigated (RPN 108, severity 9)"]

    # --- REL: cut the release; the gate blocks -------------------------------------------------------------------
    se.call(
        REL, "create_release", project_id="shop", version="1.0.0", baseline_tag="v1", build_digest="sha256:" + "c" * 64
    )
    changelog = se.call(REL, "generate_changelog", project_id="shop", version="1.0.0", release_date="2026-12-04")
    blocked = se.call(REL, "evaluate_release_gate", project_id="shop", version="1.0.0")
    first_gate = se.call(REL, "record_gate_result", project_id="shop", version="1.0.0")
    no_go = se.call(
        REL,
        "record_go_no_go",
        project_id="shop",
        version="1.0.0",
        decision="no_go",
        approvers=["Release board"],
        rationale="DFX gate fails",
    )

    assert changelog["sections"]["Added"] == [
        "REQ-001 Checkout",
        "REQ-002 Refunds",
        "REQ-003 Checkout availability",
        "REQ-004 Checkout latency",
    ]
    assert blocked["verdict"] == "blocked"
    assert {check["check_id"]: check["status"] for check in blocked["checks"]} == {
        "dfx.dfx_scorecard": "fail",
        "test.exit_criteria": "unknown",
        "sec.mitigation_coverage": "unknown",
        "code.quality_gate": "unknown",
        "plan.milestones": "unknown",
    }
    assert first_gate["gate_id"] == "GATE-001" and first_gate["verdict"] == "blocked"
    assert first_gate["input_revisions"]["dfx/dfx.json"] == failing["revision"]
    assert first_gate["input_revisions"]["test/test.json"] is None
    assert no_go["status"] == "rejected" and no_go["warnings"] == []

    # --- A changed NFR makes everything derived from it suspect ----------------------------------------------------
    changed = se.call(
        REQ,
        "update_requirement",
        project_id="shop",
        requirement_id="REQ-003",
        target_metric="availability >= 99.95% per 30 days",
    )
    dfx_items = se.call(DFX, "list_dfx_items", project_id="shop")
    release = se.call(REL, "get_release", project_id="shop", version="1.0.0")

    assert changed["downstream_references"] == ["dfx/dfx.json", "release/REL-1.0.0.json"]
    assert {(item["source"], item["target"], item["reason"]) for item in dfx_items["suspect_links"]} == {
        ("DFX-001", "REQ-003", "changed"),
        ("SLO-001", "REQ-003", "changed"),
    }
    assert [(item["target"], item["reason"]) for item in release["suspect_links"]] == [("REQ-003", "changed")]

    # --- Mitigate in DFX; the test stage reports its exit criteria -------------------------------------------------
    mitigated = se.call(
        DFX,
        "update_failure_mode",
        project_id="shop",
        fm_id="FM-001",
        mitigation="synchronous standby in a second zone",
        occurrence=2,
        detection=2,
    )
    se.call(
        DFX,
        "assess_dfx_checklist",
        project_id="shop",
        assessments=[{"check_id": "PRF-02", "status": "pass", "evidence": "k6 run 2026-12-03: 2x peak, p95 210 ms"}],
    )
    passing = se.call(DFX, "dfx_scorecard", project_id="shop")
    se.put_document(
        f"{P}/test/test.json",
        json.dumps(
            {
                "revision": 7,
                "gates": {"exit_criteria": {"verdict": "pass", "summary": "312/312 tests pass, no open S1/S2 defects"}},
                "defects": [{"id": "DEF-001", "title": "Rounding of refunds", "status": "closed"}],
            }
        ),
    )
    still_blocked = se.call(REL, "evaluate_release_gate", project_id="shop", version="1.0.0")
    scoped = se.call(REL, "evaluate_release_gate", project_id="shop", version="1.0.0", required_gates=["dfx", "test"])

    assert mitigated["mitigated"] and passing["verdict"] == "pass" and passing["blockers"] == []
    assert [check["status"] for check in still_blocked["checks"]] == ["pass", "pass", "unknown", "unknown", "unknown"]
    assert [item.split(":")[0] for item in still_blocked["blockers"]] == [
        "sec.mitigation_coverage",
        "code.quality_gate",
        "plan.milestones",
    ]
    # Unknown evidence never passes silently: without the blockers the verdict still names them.
    assert scoped["verdict"] == "pass_with_unknowns" and scoped["unknown_checks"] == [
        "sec.mitigation_coverage",
        "code.quality_gate",
        "plan.milestones",
    ]

    # --- Waive the stages that do not exist yet, one check at a time --------------------------------------------
    remaining: list[list[str]] = []
    for check_id, approver in (
        ("sec.mitigation_coverage", "CISO"),
        ("code.quality_gate", "Tech lead"),
        ("plan.milestones", "PMO"),
    ):
        waived = se.call(
            REL,
            "override_gate",
            project_id="shop",
            version="1.0.0",
            check_id=check_id,
            justification=f"{check_id} evidence is reviewed outside Superbot for 1.0.0",
            approver=approver,
        )
        remaining.append([item.split(":")[0] for item in waived["remaining_blockers"]])
    passed = se.call(REL, "evaluate_release_gate", project_id="shop", version="1.0.0")
    second_gate = se.call(REL, "record_gate_result", project_id="shop", version="1.0.0")

    assert remaining == [["code.quality_gate", "plan.milestones"], ["plan.milestones"], []]
    assert passed["verdict"] == "pass" and passed["blockers"] == []
    assert [check["status"] for check in passed["checks"]] == ["pass", "pass", "waived", "waived", "waived"]
    assert second_gate["gate_id"] == "GATE-002" and second_gate["verdict"] == "pass"
    assert second_gate["input_revisions"] == {
        "dfx/dfx.json": passing["revision"],
        "test/test.json": 7,
        "sec/sec.json": None,
        "code/code.json": None,
        "plan/plan.json": None,
    }

    # --- Plan, decide ---------------------------------------------------------------------------------------------
    rollout = se.call(REL, "plan_rollout", project_id="shop", version="1.0.0")
    rollback = se.call(
        REL,
        "create_rollback_plan",
        project_id="shop",
        version="1.0.0",
        previous_version="0.9.0",
        migrations=[{"id": "M-001", "description": "add orders.refund_id", "reversible": True}],
    )
    go = se.call(
        REL,
        "record_go_no_go",
        project_id="shop",
        version="1.0.0",
        decision="go",
        approvers=["Release board", "CISO"],
        rationale="Gate passes; waivers approved",
    )
    final: dict[str, Any] = se.call(REL, "get_release", project_id="shop", version="1.0.0")["release"]
    bump = se.call(REL, "compute_version_bump", project_id="shop", current_version="1.0.0", from_baseline="v1")

    assert rollout["rollout_plan"]["slo_ids"] == ["SLO-001"]
    assert [stage["bake_minutes"] for stage in rollout["rollout_plan"]["stages"]] == [86, 30, 30, 30]
    assert rollout["rollout_plan"]["kind"] == "plan" and "does not execute" in rollout["rollout_plan"]["note"]
    assert (
        rollback["irreversible_migrations"] == []
        and "Run the down migration of M-001" in rollback["rollback_plan"]["steps"][2]
    )
    assert go["status"] == "approved" and go["gate_verdict"] == "pass" and go["warnings"] == []
    assert [item["id"] for item in final["gate_results"]] == ["GATE-001", "GATE-002"]
    assert [item["check_id"] for item in final["waivers"]] == [
        "sec.mitigation_coverage",
        "code.quality_gate",
        "plan.milestones",
    ]
    assert [item["decision"] for item in final["decisions"]] == ["no_go", "go"]
    # Since v1 only an NFR changed and a defect closed: a patch.
    assert bump["bump"] == "patch" and bump["next_version"] == "1.0.1"
    assert bump["evidence"]["patch"] == [
        "changed non_functional requirement REQ-003 (target_metric)",
        "closed defect: DEF-001 Rounding of refunds",
    ]

    # --- The documents tell the whole story -------------------------------------------------------------------------
    deleted = se.call(REQ, "delete_requirement", project_id="shop", requirement_id="REQ-004")
    overview = se.call(REQ, "get_project", project_id="shop")
    names = se.document_names()

    assert sorted(deleted["downstream_references"]) == ["dfx/dfx.json", "release/REL-1.0.0.json"]
    assert overview["dfx_gate"]["verdict"] == "pass"
    assert set(overview["stages"]) == {"project", "req", "dfx", "release", "test"}
    assert {
        f"{P}/project.json",
        f"{P}/req/requirements.json",
        f"{P}/req/baselines/v1.json",
        f"{P}/dfx/dfx.json",
        f"{P}/release/REL-1.0.0.json",
        f"{P}/release/CHANGELOG.md",
    } <= set(names)
