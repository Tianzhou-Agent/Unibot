"""The nine-AINA release vertical in one project, sharing nothing but documents under se/<project>/:

REQ -> ARCH -> DFX -> API -> SEC -> PLAN -> CODE -> TEST -> REL. Every release gate check (dfx.dfx_scorecard,
sec.mitigation_coverage, plan.milestones, code.quality_gate, test.exit_criteria) starts at fail or unknown and turns
to pass through the work of its own stage, with zero waivers; the release then picks up the test stage's closed
defects in its version bump and changelog on its own.
"""

from __future__ import annotations

from typing import Any

from tests.plugins.se.support import API, ARCH, CODE, DFX, PLAN, REL, REQ, SEC, TEST, SeHost

P = "se/shop"
BUILD_1, BUILD_2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64
CONTRACT = "sha256:" + "c" * 64
ERRORS = [
    {"status": "400", "description": "Invalid request"},
    {"status": "401", "description": "Unauthenticated"},
]
LEAKY_API = """from shop.gateway import routes
from shop.db import session

AWS_ACCESS_KEY_ID = "AKIAZ7QW3RTY5UIO2PLK"


def create_order(cart, user):
    if not cart:
        raise ValueError("empty cart")
    return session.add(cart, user)
"""
CLEAN_API = (
    LEAKY_API.replace("from shop.gateway import routes\n", "")
    .replace('"AKIAZ7QW3RTY5UIO2PLK"', 'os.environ["AWS_ACCESS_KEY_ID"]')
    .replace("from shop.db import session\n", "import os\n\nfrom shop.db import session\n")
)
CHECKS = ("dfx.dfx_scorecard", "test.exit_criteria", "sec.mitigation_coverage", "code.quality_gate", "plan.milestones")


def _checks(gate: dict[str, Any]) -> dict[str, str]:
    return {check["check_id"]: check["status"] for check in gate["checks"]}


def _design(se: SeHost) -> dict[str, str]:
    se.call(REQ, "init_project", project_id="shop", name="Web shop", goals=["Sell online"])
    for kind, title, text, extra in (
        ("functional", "Checkout", "When the user pays, the order service shall create an order.",
         {"priority": "must", "acceptance_criteria": [
             {"given": "a cart with items", "when": "the user pays", "then": "an order is created"}]}),
        ("functional", "Order history", "When the user asks, the order service shall show an order.",
         {"acceptance_criteria": [{"given": "an existing order", "when": "the user opens it", "then": "it is shown"}]}),
        ("non_functional", "Protect customer data", "The shop shall protect customer data in transit and at rest.",
         {"nfr_category": "security", "target_metric": "0 critical findings",
          "acceptance_criteria": [{"given": "a request without a token", "when": "it reads an order",
                                   "then": "it is rejected"}]}),
    ):  # fmt: skip
        se.call(REQ, "add_requirement", project_id="shop", kind=kind, title=title, text=text, status="approved",
                **extra)  # fmt: skip

    def component(name: str, kind: str, layer: str | None = None) -> str:
        return se.call(ARCH, "add_component", project_id="shop", name=name, kind=kind, layer=layer)["component_id"]

    ids = {
        "browser": component("Browser", "external"),
        "gateway": component("API gateway", "gateway", "presentation"),
        "orders": component("Order service", "service", "application"),
        "db": component("Orders DB", "datastore", "infrastructure"),
    }
    for source, target, protocol, classification in (
        ("browser", "gateway", "https", "confidential"),
        ("gateway", "orders", "https", "internal"),
        ("orders", "db", "sql", "restricted"),
    ):
        se.call(ARCH, "add_dependency", project_id="shop", source=ids[source], target=ids[target], protocol=protocol,
                data_classification=classification)  # fmt: skip
    se.call(ARCH, "allocate_requirements", project_id="shop", allocations=[
        {"requirement_id": "REQ-001", "component_ids": [ids["gateway"], ids["orders"]]},
        {"requirement_id": "REQ-002", "component_ids": [ids["orders"]]},
        {"requirement_id": "REQ-003", "component_ids": [ids["gateway"], ids["db"]]},
    ])  # fmt: skip
    return ids


def test_nine_ainas_reach_a_zero_waiver_release(se: SeHost) -> None:
    release_vertical(se)


def release_vertical(se: SeHost) -> dict[str, Any]:
    """The nine-AINA vertical up to a recorded, passing release gate (also the start of the ten-AINA lifecycle)."""
    ids = _design(se)

    # --- DFX: an availability item, a severe failure mode, one assessed check: the scorecard fails ------------------
    se.call(DFX, "add_dfx_requirement", project_id="shop", dimension="availability", title="Two zones",
            target="N+1 across 2 zones", nfr_id="REQ-003", component_id=ids["orders"])  # fmt: skip
    se.call(DFX, "add_failure_mode", project_id="shop", component="Orders DB", failure_mode="primary lost",
            effect="checkout fails", cause="zone outage", severity=9, occurrence=3, detection=4, dfx_id="DFX-001")  # fmt: skip
    se.call(DFX, "assess_dfx_checklist", project_id="shop",
            assessments=[{"check_id": "AVL-01", "status": "pass", "evidence": "3 replicas in 2 zones"}])  # fmt: skip

    # --- API: the order contract, traced to the requirements -------------------------------------------------------
    se.call(API, "init_api_spec", project_id="shop", spec_name="orders", title="Orders API", version="1.0.0",
            component_id=ids["orders"])  # fmt: skip
    se.call(API, "add_endpoint", project_id="shop", spec_name="orders", method="post", path="/orders",
            operation_id="createOrder", summary="Create an order", requirement_ids=["REQ-001", "REQ-003"],
            request_body={"json_schema": {"type": "object", "required": ["items"]}},
            responses=[{"status": "201", "description": "Created"}, *ERRORS])  # fmt: skip
    se.call(API, "add_endpoint", project_id="shop", spec_name="orders", method="get", path="/orders/{orderId}",
            operation_id="getOrder", summary="Read an order", requirement_ids=["REQ-002", "REQ-003"],
            parameters=[{"name": "orderId", "location": "path"}],
            responses=[{"status": "200", "description": "The order"}, ERRORS[1],
                       {"status": "404", "description": "Not found"}])  # fmt: skip

    # --- SEC: threat model; High/Critical threats are open ---------------------------------------------------------
    se.call(SEC, "import_dfd_from_arch", project_id="shop")
    se.call(SEC, "define_trust_boundary", project_id="shop", name="DMZ", zone="dmz", element_ids=[ids["gateway"]])
    se.call(SEC, "define_trust_boundary", project_id="shop", name="Core", zone="internal",
            element_ids=[ids["orders"], ids["db"]])  # fmt: skip
    se.call(SEC, "generate_stride_threats", project_id="shop")
    security = se.call(SEC, "evaluate_security_gate", project_id="shop")
    high = [row["threat_id"] for row in security["ranking"] if row["cvss_score"] >= 7.0]
    assert security["verdict"] == "fail" and len(high) >= 3

    # --- PLAN: WBS from the design, estimates, one release milestone, risks from DFX and SEC ------------------------
    wbs = se.call(PLAN, "generate_wbs", project_id="shop")
    for task_id in wbs["task_ids"]:
        se.call(PLAN, "add_task", project_id="shop", task_id=task_id, optimistic=4, most_likely=8, pessimistic=18,
                owner="Orders team")  # fmt: skip
    se.call(PLAN, "define_milestone", project_id="shop", name="General availability", target_date="2027-02-01",
            task_ids=wbs["task_ids"])  # fmt: skip
    risks = se.call(PLAN, "import_upstream_risks", project_id="shop")
    critical_path = se.call(PLAN, "compute_critical_path", project_id="shop")
    planned = se.call(PLAN, "plan_sprints", project_id="shop", sprint_capacity_hours=32)
    gantt = se.call(PLAN, "render_gantt", project_id="shop", start_date="2027-01-04")

    assert [item["origin"] for item in wbs["tasks"]] == [
        ids["gateway"], ids["orders"], ids["db"], "orders:POST /orders", "orders:GET /orders/{orderId}", "DFX-001",
    ]  # fmt: skip
    assert [item["origin"] for item in risks["risks"]] == ["FM-001", *high]
    assert critical_path["critical_path"][0] == wbs["task_ids"][1]  # the order service gates three tasks
    assert planned["unscheduled"] == [] and gantt["path"] == f"{P}/plan/gantt.md"

    # --- CODE: the order service leaks a key and imports the gateway layer ------------------------------------------
    module_map = [{"module_prefix": "shop.gateway", "component_id": ids["gateway"]},
                  {"module_prefix": "shop.db", "component_id": ids["db"]}]  # fmt: skip
    se.call(CODE, "analyze_python_complexity", project_id="shop", path="shop/orders/api.py", content=LEAKY_API,
            component_id=ids["orders"])  # fmt: skip
    leak = se.call(CODE, "scan_secrets", project_id="shop", path="shop/orders/api.py", content=LEAKY_API)
    layers = se.call(CODE, "check_arch_layer_imports", project_id="shop", module_map=module_map,
                     sources=[{"path": "shop/orders/api.py", "content": LEAKY_API}])  # fmt: skip

    assert [row["redacted"] for row in leak["secrets"]] == ["AKIA****"]
    assert [row["rule"] for row in layers["violations"]] == ["upward_dependency"]

    # --- TEST: cases derived from the criteria and the contract; nothing has run --------------------------------------
    derived = se.call(TEST, "derive_gwt_cases", project_id="shop")
    contract = se.call(TEST, "generate_api_contract_tests", project_id="shop")
    assert len(derived["case_ids"]) == 6 and len(contract["case_ids"]) == 6
    assert contract["undocumented_responses"] == []

    # --- REL: the release gate blocks on every stage -------------------------------------------------------------
    se.call(REL, "create_release", project_id="shop", version="1.0.0", requirement_ids=["REQ-001", "REQ-002", "REQ-003"],
            apis=["orders@1.0.0"], build_digest=BUILD_2)  # fmt: skip
    blocked = se.call(REL, "evaluate_release_gate", project_id="shop", version="1.0.0")

    assert blocked["verdict"] == "blocked"
    assert _checks(blocked) == {
        "dfx.dfx_scorecard": "fail",
        "test.exit_criteria": "unknown",  # designed cases are not evidence
        "sec.mitigation_coverage": "fail",
        "code.quality_gate": "fail",
        "plan.milestones": "fail",
    }
    assert [item.split(":")[0] for item in blocked["blockers"]] == list(CHECKS)

    # --- DFX: mitigate the failure mode -------------------------------------------------------------------------
    se.call(DFX, "update_failure_mode", project_id="shop", fm_id="FM-001", mitigation="synchronous standby",
            occurrence=2, detection=2)  # fmt: skip
    assert se.call(DFX, "dfx_scorecard", project_id="shop")["verdict"] == "pass"

    # --- SEC: a control in force for every High/Critical threat ------------------------------------------------------
    mitigations = []
    for threat_id in high:
        added = se.call(SEC, "add_mitigation", project_id="shop", threat_ids=[threat_id], owner="Platform team",
                        title=f"Control for {threat_id}", status="implemented", verification="security test",
                        requirement_id="REQ-003")  # fmt: skip
        mitigations.append(added["mitigation_id"])
    assert se.call(SEC, "evaluate_security_gate", project_id="shop")["verdict"] == "pass"

    # --- PLAN: upstream risks are resolved, work is done, the milestone is achieved -----------------------------------
    resynced = se.call(PLAN, "import_upstream_risks", project_id="shop")
    assert [item["origin"] for item in resynced["upstream_resolved"]] == ["FM-001", *high]
    for item in resynced["upstream_resolved"]:
        se.call(PLAN, "add_risk", project_id="shop", risk_id=item["risk_id"], status="mitigated",
                mitigation_plan=f"Resolved upstream ({item['origin']})")  # fmt: skip
    for task_id in wbs["task_ids"]:
        se.call(PLAN, "add_task", project_id="shop", task_id=task_id, status="done")
    achieved = se.call(PLAN, "define_milestone", project_id="shop", milestone_id="MS-001", status="achieved")
    assert achieved["gate"]["verdict"] == "pass"

    # --- CODE: the secret moves to the environment and the layering is fixed; re-analysis closes the findings ---------
    rescanned = se.call(CODE, "scan_secrets", project_id="shop", path="shop/orders/api.py", content=CLEAN_API)
    relayered = se.call(CODE, "check_arch_layer_imports", project_id="shop", module_map=module_map,
                        sources=[{"path": "shop/orders/api.py", "content": CLEAN_API}])  # fmt: skip
    se.call(CODE, "analyze_python_complexity", project_id="shop", path="shop/orders/api.py", content=CLEAN_API)
    quality = se.call(CODE, "evaluate_quality_gate", project_id="shop")
    se.call(CODE, "export_review_report", project_id="shop")

    assert rescanned["auto_fixed"] and relayered["auto_fixed"] and relayered["conforms"]
    assert quality["verdict"] == "pass" and quality["blockers"] == []
    assert "AKIAZ7QW3RTY5UIO2PLK" not in se.read_document(f"{P}/code/code.json")
    assert "AKIAZ7QW3RTY5UIO2PLK" not in se.read_document(f"{P}/code/review-report.md")

    # --- TEST: a security case for the controls; a failing run, a defect through its lifecycle, a clean rerun --------
    controls = se.call(TEST, "add_test_case", project_id="shop", title="Security controls hold", kind="security",
                       expected_result="Every control blocks its attack", mitigation_ids=mitigations,
                       dfx_ids=["DFX-001"], requirement_ids=["REQ-003"])  # fmt: skip
    cases = [*derived["case_ids"], *contract["case_ids"], controls["case_id"]]
    first = se.call(TEST, "record_test_run", project_id="shop", build_digest=BUILD_1, contract_digest=CONTRACT,
                    environment="staging",
                    results=[{"case_id": case, "status": "fail" if case == "TC-002" else "pass"} for case in cases])  # fmt: skip
    defect = se.call(TEST, "report_defect", project_id="shop", title="Order created for an empty cart", severity="S2",
                     owner="Orders team", case_id="TC-002", run_id=first["run_id"], requirement_id="REQ-001")  # fmt: skip
    failing = se.call(REL, "evaluate_release_gate", project_id="shop", version="1.0.0")
    for status in ("in_progress", "resolved", "verified", "closed"):
        se.call(TEST, "transition_defect", project_id="shop", defect_id=defect["defect_id"], to_status=status,
                note=f"Fix for the empty cart check: {status}")  # fmt: skip
    rerun = se.call(TEST, "record_test_run", project_id="shop", build_digest=BUILD_2, contract_digest=CONTRACT,
                    environment="staging", results=[{"case_id": case, "status": "pass"} for case in cases])  # fmt: skip
    exit_criteria = se.call(TEST, "evaluate_exit_criteria", project_id="shop")
    coverage = se.call(TEST, "coverage_matrix", project_id="shop")
    se.call(TEST, "export_test_report", project_id="shop")

    assert first["gate"]["verdict"] == "fail" and defect["gate"]["verdict"] == "fail"
    assert _checks(failing)["test.exit_criteria"] == "fail"
    assert rerun["gate"]["verdict"] == "pass" and not exit_criteria["published_gate_stale"]
    assert exit_criteria["coverage"]["requirements"]["verified_percent"] == 100.0
    assert exit_criteria["coverage"]["mitigations"]["verified"] == len(mitigations)
    assert coverage["dfx"]["summary"]["verified_percent"] == 100.0

    # --- REL: every check passes on its own evidence; closed defects reach the version bump and changelog -------------
    released = se.call(REL, "evaluate_release_gate", project_id="shop", version="1.0.0")
    recorded = se.call(REL, "record_gate_result", project_id="shop", version="1.0.0")
    bump = se.call(REL, "compute_version_bump", project_id="shop", current_version="0.9.0")
    changelog = se.call(REL, "generate_changelog", project_id="shop", version="1.0.0", release_date="2027-02-01")
    release = se.call(REL, "get_release", project_id="shop", version="1.0.0")

    assert released["verdict"] == "pass" and released["blockers"] == [] and released["unknown_checks"] == []
    assert _checks(released) == dict.fromkeys(CHECKS, "pass")
    assert all("waiver" not in check for check in released["checks"]) and release["release"]["waivers"] == []
    assert recorded["verdict"] == "pass" and set(recorded["input_revisions"]) == {
        "dfx/dfx.json", "test/test.json", "sec/sec.json", "code/code.json", "plan/plan.json",
    }  # fmt: skip
    assert recorded["input_revisions"]["test/test.json"] == rerun["revision"]
    assert bump["bump"] == "patch" and bump["next_version"] == "0.9.1"
    assert bump["evidence"]["patch"] == ["closed defect: DEF-001 Order created for an empty cart"]
    assert changelog["sections"]["Fixed"] == ["DEF-001 Order created for an empty cart"]
    assert "- DEF-001 Order created for an empty cart" in se.read_document(f"{P}/release/CHANGELOG.md")
    assert {
        f"{P}/plan/plan.json",
        f"{P}/plan/gantt.md",
        f"{P}/code/code.json",
        f"{P}/code/review-report.md",
        f"{P}/test/test.json",
        f"{P}/test/test-report.md",
    } <= set(se.document_names())
    return {
        "components": ids,
        "high_threats": high,
        "mitigations": mitigations,
        "cases": cases,
        "tasks": wbs["task_ids"],
    }
