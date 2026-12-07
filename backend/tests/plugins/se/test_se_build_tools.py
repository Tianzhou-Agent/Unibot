"""The Build & Test SE AINAs' tools (delivery plan, code quality, tests), called through the host exactly as the
agent calls them, against real Documents."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.plugins.se.support import API, ARCH, CODE, DFX, PLAN, REQ, SEC, TEST, SeHost
from tianzhou_agent_platform.core.errors import PlatformError

P = "se/shop"
CHECKOUT_AC = [{"given": "a cart with items", "when": "the user pays", "then": "an order is created"}]


def fails(se: SeHost, aina_id: str, tool: str, **arguments: Any) -> PlatformError:
    with pytest.raises(PlatformError) as caught:
        se.call(aina_id, tool, **arguments)
    return caught.value


def design(se: SeHost) -> dict[str, str]:
    """A project with requirements, architecture, an API, a DFX item with a failure mode and a threat model."""
    se.call(REQ, "init_project", project_id="shop", name="Web shop")
    se.call(REQ, "add_requirement", project_id="shop", kind="functional", title="Checkout",
            text="When the user pays, the shop shall create an order.", priority="must",
            acceptance_criteria=CHECKOUT_AC)  # fmt: skip
    se.call(REQ, "add_requirement", project_id="shop", kind="functional", title="Order history",
            text="When the user asks, the shop shall list the orders.")  # fmt: skip

    def component(name: str, kind: str, layer: str | None) -> str:
        return se.call(ARCH, "add_component", project_id="shop", name=name, kind=kind, layer=layer)["component_id"]

    ids = {
        "web": component("Web", "ui", "presentation"),
        "orders": component("Orders", "service", "application"),
        "model": component("Order model", "service", "domain"),
        "db": component("Orders DB", "datastore", "infrastructure"),
        "pay": component("Payment provider", "external", None),
    }
    for source, target in (("web", "orders"), ("orders", "model"), ("orders", "db"), ("orders", "pay")):
        se.call(ARCH, "add_dependency", project_id="shop", source=ids[source], target=ids[target], protocol="https")
    se.call(API, "init_api_spec", project_id="shop", spec_name="orders", title="Orders", version="1.0.0",
            component_id=ids["orders"])  # fmt: skip
    se.call(API, "add_endpoint", project_id="shop", spec_name="orders", method="post", path="/orders",
            operation_id="createOrder", summary="Create an order", requirement_ids=["REQ-001"],
            request_body={"json_schema": {"type": "object"}},
            responses=[{"status": "201", "description": "Created"}, {"status": "400", "description": "Invalid"}])  # fmt: skip
    se.call(API, "add_endpoint", project_id="shop", spec_name="orders", method="get", path="/orders/{orderId}",
            operation_id="getOrder", summary="Read an order", requirement_ids=["REQ-002"],
            parameters=[{"name": "orderId", "location": "path"}],
            responses=[{"status": "200", "description": "The order"}, {"status": "404", "description": "Missing"}])  # fmt: skip
    se.call(DFX, "add_dfx_requirement", project_id="shop", dimension="availability", title="Two zones",
            component_id=ids["orders"])  # fmt: skip
    se.call(DFX, "add_failure_mode", project_id="shop", component="Orders DB", failure_mode="primary lost",
            effect="checkout fails", severity=9, occurrence=4, detection=3)  # fmt: skip
    se.call(SEC, "import_dfd_from_arch", project_id="shop")
    se.call(SEC, "generate_stride_threats", project_id="shop")
    return ids


# --- Shared rules ---------------------------------------------------------------------------------------------------


def test_build_stages_need_the_project_and_refuse_writes_once_archived(se: SeHost) -> None:
    missing = [
        fails(se, PLAN, "add_task", project_id="shop", title="Setup"),
        fails(se, CODE, "register_artifact", project_id="shop", path="src/app.py"),
        fails(se, TEST, "add_test_case", project_id="shop", title="Smoke", kind="e2e", expected_result="ok"),
    ]
    se.call(REQ, "init_project", project_id="shop", name="Web shop")
    se.call(PLAN, "add_task", project_id="shop", title="Setup")
    se.put_document(f"{P}/delivery/closure.json", json.dumps({"status": "archived"}))

    assert all("create it with unibot.se.req init_project" in error.message for error in missing)
    for aina_id, tool, arguments in [
        (PLAN, "add_task", {"title": "More"}),
        (PLAN, "render_gantt", {}),
        (CODE, "register_artifact", {"path": "src/app.py"}),
        (CODE, "export_review_report", {}),
        (TEST, "add_test_case", {"title": "Smoke", "kind": "e2e", "expected_result": "ok"}),
        (TEST, "export_test_report", {}),
    ]:
        assert "is archived" in fails(se, aina_id, tool, project_id="shop", **arguments).message, tool
    assert se.call(PLAN, "list_plan", project_id="shop")["task_ids"] == ["TSK-001"]
    assert not any(name.startswith((f"{P}/code/", f"{P}/test/")) for name in se.document_names())


# --- PLAN -----------------------------------------------------------------------------------------------------------


def test_wbs_estimates_critical_path_sprints_milestones_and_gantt(se: SeHost) -> None:
    ids = design(se)
    wbs = se.call(PLAN, "generate_wbs", project_id="shop")
    again = se.call(PLAN, "generate_wbs", project_id="shop")

    assert [(item["task_id"], item["origin"], item["depends_on"]) for item in wbs["tasks"]] == [
        ("TSK-001", ids["web"], []),
        ("TSK-002", ids["orders"], []),
        ("TSK-003", ids["model"], []),
        ("TSK-004", ids["db"], []),
        ("TSK-005", "orders:POST /orders", ["TSK-002"]),
        ("TSK-006", "orders:GET /orders/{orderId}", ["TSK-002"]),
        ("TSK-007", "DFX-001", ["TSK-002"]),
    ]
    assert wbs["excluded_external_components"] == [ids["pay"]] and wbs["warnings"] == []
    assert again["task_ids"] == [] and len(again["already_derived"]) == 7
    listed = se.call(PLAN, "list_plan", project_id="shop")["tasks"]
    assert [link["target"] for link in listed[4]["trace"]] == [ids["orders"], "REQ-001"]

    for task_id, estimate in {
        "TSK-001": (4, 6, 14), "TSK-002": (8, 12, 22), "TSK-003": (2, 4, 6), "TSK-004": (3, 4, 5),
        "TSK-005": (4, 8, 12), "TSK-006": (2, 3, 4), "TSK-007": (6, 8, 16),
    }.items():  # fmt: skip
        se.call(PLAN, "add_task", project_id="shop", task_id=task_id, optimistic=estimate[0],
                most_likely=estimate[1], pessimistic=estimate[2])  # fmt: skip
    se.call(PLAN, "add_task", project_id="shop", task_id="TSK-005", depends_on=["TSK-002", "TSK-003"])
    bad_estimate = fails(se, PLAN, "add_task", project_id="shop", task_id="TSK-001", optimistic=9, most_likely=4,
                         pessimistic=14)  # fmt: skip
    partial = fails(se, PLAN, "add_task", project_id="shop", title="Docs", optimistic=1)
    cycle = fails(se, PLAN, "add_task", project_id="shop", task_id="TSK-002", depends_on=["TSK-007"])
    cpm = se.call(PLAN, "compute_critical_path", project_id="shop")
    pert = se.call(PLAN, "estimate_pert", project_id="shop", target_hours=30)
    sprints = se.call(PLAN, "plan_sprints", project_id="shop", sprint_capacity_hours=24)

    assert "needs 0 < optimistic <= most_likely <= pessimistic" in bad_estimate.message
    assert "whole three-point estimate" in partial.message
    assert "dependency cycle: TSK-002 -> TSK-007 -> TSK-002" in cycle.message
    # TSK-002 E = (8 + 48 + 22) / 6 = 13; TSK-007 E = (6 + 32 + 16) / 6 = 9
    assert cpm["critical_path"] == ["TSK-002", "TSK-007"] and cpm["project_duration_hours"] == 22.0
    rows = {row["task_id"]: row for row in cpm["schedule"]}
    assert rows["TSK-005"]["early_start"] == 13.0 and rows["TSK-005"]["total_float"] == 1.0
    assert pert["basis"] == "critical_path" and pert["project"]["mean_hours"] == 22.0
    assert pert["project"]["std_dev_hours"] == round(((14 / 6) ** 2 + (10 / 6) ** 2) ** 0.5, 4)
    assert 0.5 < pert["project"]["probability_within_target"] < 1
    assert pert["total_effort_hours"] == round(sum(row["expected"] for row in pert["tasks"]), 4)
    assert sprints["sprint_ids"] == ["SPR-001", "SPR-002", "SPR-003"] and sprints["unscheduled"] == []
    assert sprints["sprints"][0]["task_ids"][0] == "TSK-002"  # critical work first
    assert all(item["planned_hours"] <= 24 for item in sprints["sprints"])

    beta = se.call(PLAN, "define_milestone", project_id="shop", name="Beta", target_date="2027-01-15",
                   task_ids=["TSK-002", "TSK-005", "TSK-007"])  # fmt: skip
    early = fails(se, PLAN, "define_milestone", project_id="shop", milestone_id="MS-001", status="achieved")
    se.call(PLAN, "add_task", project_id="shop", task_id="TSK-006", milestone_id="MS-001", status="blocked")
    gate = se.call(PLAN, "evaluate_milestones", project_id="shop")
    chart = se.call(PLAN, "render_gantt", project_id="shop", start_date="2027-01-04", hours_per_day=8)
    document = se.read_document(f"{P}/plan/gantt.md")
    deleted = se.call(PLAN, "delete_task", project_id="shop", task_id="TSK-007")
    after = se.call(PLAN, "list_plan", project_id="shop", milestone_id="MS-001")

    assert beta["milestone"]["tasks"] == 3 and beta["gate"]["verdict"] == "fail"
    assert "cannot be achieved while tasks are not done: TSK-002, TSK-005, TSK-007" in early.message
    assert gate["verdict"] == "fail" and gate["blockers"] == [
        "MS-001 Beta is not achieved: 4 required task(s) not done (TSK-002, TSK-005, TSK-007, TSK-006); "
        "blocked: TSK-006"
    ]
    assert chart["path"] == f"{P}/plan/gantt.md" and chart["mermaid"].startswith("gantt\n")
    assert "    TSK-002 Build Orders :crit, tsk002, 2027-01-04 00:00, 2027-01-05 15:00" in chart["mermaid"]
    assert "    MS-001 Beta :milestone, ms001, 2027-01-15 00:00, 0d" in chart["mermaid"]
    assert document.startswith("# Delivery plan of Web shop") and f"```mermaid\n{chart['mermaid']}```" in document
    assert deleted["removed_from_milestones"] == ["MS-001"] and deleted["removed_from_sprints"]
    assert after["task_ids"] == ["TSK-002", "TSK-005", "TSK-006"]


def test_upstream_risks_heatmap_and_the_milestone_gate(se: SeHost) -> None:
    design(se)
    threats = se.call(SEC, "list_threats", project_id="shop", unmitigated_only=True)["threats"]
    high = [row for row in threats if (row.get("cvss_score") or 0) >= 7.0]
    imported = se.call(PLAN, "import_upstream_risks", project_id="shop")
    again = se.call(PLAN, "import_upstream_risks", project_id="shop")
    manual = se.call(PLAN, "add_risk", project_id="shop", title="Key engineer leaves", probability=3, impact=5,
                     owner="Lead", category="staffing")  # fmt: skip
    se.call(PLAN, "add_task", project_id="shop", title="Ship")
    se.call(PLAN, "define_milestone", project_id="shop", name="GA", task_ids=["TSK-001"])
    heatmap = se.call(PLAN, "risk_heatmap", project_id="shop", top=3)
    gate = se.call(PLAN, "evaluate_milestones", project_id="shop")

    assert gate["verdict"] == "fail"
    fm = imported["risks"][0]
    assert fm["origin"] == "FM-001" and fm["score"] == 2 * 5  # occurrence 4 -> 2, severity 9 -> 5
    assert [item["origin"] for item in imported["risks"][1:]] == [row["id"] for row in high]
    critical = [row["id"] for row in high if row["cvss_score"] >= 9.0]
    assert all(item["score"] == (20 if item["origin"] in critical else 12) for item in imported["risks"][1:])
    assert again["risk_ids"] == [] and len(again["already_imported"]) == len(imported["risk_ids"])
    assert manual["risk"]["score"] == 15 and manual["warnings"]
    assert manual["gate"]["verdict"] == "incomplete"  # no milestone yet
    assert heatmap["exposure"]["critical_without_plan"][-1] == manual["risk_id"]
    assert [row["impact"] for row in heatmap["matrix"]][0] == 5 and len(heatmap["top_risks"]) == 3
    assert (
        f"{manual['risk_id']} critical risk (score 15) has no mitigation plan: Key engineer leaves" in gate["blockers"]
    )

    se.call(DFX, "update_failure_mode", project_id="shop", fm_id="FM-001", mitigation="standby replica",
            occurrence=2, detection=2)  # fmt: skip
    resynced = se.call(PLAN, "import_upstream_risks", project_id="shop")
    planned = se.call(PLAN, "add_risk", project_id="shop", risk_id=fm["risk_id"], status="mitigated",
                      mitigation_plan="standby replica (FM-001)")  # fmt: skip
    plan_doc = se.document_json(f"{P}/plan/plan.json")

    assert resynced["upstream_resolved"] == [{"risk_id": fm["risk_id"], "origin": "FM-001", "status": "open"}]
    assert planned["risk"]["status"] == "mitigated" and planned["risk"]["version"] == 2
    assert plan_doc["gates"]["milestones"]["verdict"] == "fail" and plan_doc["risks"][0]["trace"][0]["stage"] == "dfx"


# --- CODE -----------------------------------------------------------------------------------------------------------

SERVICE = """import json


def total(items, discount):
    result = 0
    for item in items:
        if item.get("price"):
            if discount and item.get("eligible"):
                result += item["price"] * (1 - discount)
            else:
                result += item["price"]
    return json.dumps(result)
"""


def test_source_comes_inline_from_a_document_or_an_attachment_and_is_never_stored(se: SeHost) -> None:
    se.call(REQ, "init_project", project_id="shop", name="Web shop")
    se.put_document("code/orders/service.py", SERVICE)
    se.put_document("code/orders/service-notes.md", f"# Service\n\n```python\n{SERVICE}```\n")
    conversation_id, file_ref = se.attach("service.py", SERVICE.encode())

    inline = se.call(CODE, "analyze_python_complexity", project_id="shop", path="src/orders/service.py",
                     content=SERVICE)  # fmt: skip
    document = se.call(CODE, "analyze_python_complexity", project_id="shop", document_path="code/orders/service.py")
    markdown = se.call(CODE, "analyze_python_complexity", project_id="shop",
                       document_path="code/orders/service-notes.md", path="src/orders/notes.py")  # fmt: skip
    attached = se.call(CODE, "analyze_python_complexity", project_id="shop", file_ref=file_ref,
                       conversation_id=conversation_id)  # fmt: skip
    not_passed = fails(se, CODE, "scan_secrets", project_id="shop", file_ref=file_ref)
    both = fails(se, CODE, "scan_secrets", project_id="shop", path="a.py", content="x = 1", document_path="a.py")
    no_path = fails(se, CODE, "scan_secrets", project_id="shop", content="x = 1")
    missing = fails(se, CODE, "scan_secrets", project_id="shop", document_path="code/nothing.py")
    stored = se.read_document(f"{P}/code/code.json")

    digests = {item["source_digest"] for item in (inline, document, markdown, attached)}
    assert len(digests) == 1 and digests.pop().startswith("sha256:")
    assert [item["path"] for item in (inline, document, markdown, attached)] == [
        "src/orders/service.py", "code/orders/service.py", "src/orders/notes.py", "service.py",
    ]  # fmt: skip
    assert inline["functions"][0] == {
        "name": "total", "line": 4, "complexity": 5, "max_nesting": 3, "parameters": 2, "lines": 9,
        "halstead_volume": inline["functions"][0]["halstead_volume"],
        "maintainability_index": inline["functions"][0]["maintainability_index"],
    }  # fmt: skip
    assert inline["lines_of_code"] == 10 and inline["gate"]["verdict"] == "pass"
    assert "was not passed to this call" in not_passed.message
    assert "exactly one of content, document_path or file_ref" in both.message
    assert "Give the artifact path" in no_path.message and "does not exist" in missing.message
    assert "result += item" not in stored and "def total" not in stored  # metrics only, never source


SECRETS = """import os

AWS_ACCESS_KEY_ID = "AKIAZ7QW3RTY5UIO2PLK"
DATABASE_URL = "postgresql://orders:Sup3rS3cret@db.internal:5432/orders"
password = "Tr0ub4dor&3"
TOKEN = os.environ["TOKEN"]
"""
RAW = ["AKIAZ7QW3RTY5UIO2PLK", "Sup3rS3cret", "Tr0ub4dor&3"]


def test_secrets_are_redacted_in_results_documents_and_reports(se: SeHost) -> None:
    se.call(REQ, "init_project", project_id="shop", name="Web shop")
    scanned = se.call(CODE, "scan_secrets", project_id="shop", path="src/orders/settings.py", content=SECRETS)
    manual = se.call(CODE, "add_review_finding", project_id="shop", path="src/orders/settings.py", line=4,
                     severity="high", category="security",
                     message="Rotate postgresql://orders:Sup3rS3cret@db.internal:5432/orders now")  # fmt: skip
    report = se.call(CODE, "export_review_report", project_id="shop")
    failing = se.call(CODE, "evaluate_quality_gate", project_id="shop")
    texts = [json.dumps(scanned), json.dumps(manual), se.read_document(f"{P}/code/code.json"),
             se.read_document(f"{P}/code/review-report.md"), json.dumps(failing)]  # fmt: skip

    assert [row["rule_id"] for row in scanned["secrets"]] == ["SECRET-001", "SECRET-007", "SECRET-008"]
    assert [row["redacted"] for row in scanned["secrets"]] == ["AKIA****", "****", "****"]
    assert scanned["created"] == ["FND-001", "FND-002", "FND-003"] and scanned["gate"]["verdict"] == "fail"
    assert all(item["severity"] == "critical" and item["category"] == "secret" for item in scanned["findings"])
    assert manual["warnings"] == ["Secret-like text in the message was redacted"]
    assert manual["finding"]["message"] == "Rotate postgresql://orders:****@db.internal:5432/orders now"
    assert report["path"] == f"{P}/code/review-report.md" and report["verdict"] == "fail"
    assert len(failing["blockers"]) == 4  # three secrets and the open high finding
    for text in texts:
        assert not any(secret in text for secret in RAW)

    clean = SECRETS.replace('"AKIAZ7QW3RTY5UIO2PLK"', 'os.environ["AWS_ACCESS_KEY_ID"]')
    clean = clean.replace('"postgresql://orders:Sup3rS3cret@db.internal:5432/orders"', 'os.environ["DATABASE_URL"]')
    clean = clean.replace('"Tr0ub4dor&3"', 'os.environ["PASSWORD"]')
    rescanned = se.call(CODE, "scan_secrets", project_id="shop", path="src/orders/settings.py", content=clean)
    no_rationale = fails(se, CODE, "resolve_finding", project_id="shop", finding_id="FND-004", status="wont_fix")
    fixed = se.call(CODE, "resolve_finding", project_id="shop", finding_id="FND-004", status="fixed")
    passed = se.call(CODE, "evaluate_quality_gate", project_id="shop")

    assert rescanned["secrets"] == [] and rescanned["auto_fixed"] == ["FND-001", "FND-002", "FND-003"]
    assert rescanned["source_digest"] != scanned["source_digest"]
    assert "wont_fix needs a rationale" in no_rationale.message
    assert fixed["finding"]["history"][0]["to_status"] == "fixed"
    assert passed["verdict"] == "pass" and passed["by_status"] == {"fixed": 4}


def test_layer_imports_tech_debt_thresholds_and_finding_lifecycle(se: SeHost) -> None:
    ids = design(se)
    layered = se.call(
        CODE,
        "check_arch_layer_imports",
        project_id="shop",
        sources=[
            {"path": "shop/orders/api.py", "component_id": ids["orders"],
             "content": "from shop.web import views\nfrom shop.model import order\nfrom ..db import session\nimport os\n"},
            {"path": "shop/model/order.py", "component_id": ids["model"], "content": "from shop.db import session\n"},
        ],
        module_map=[{"module_prefix": "shop.web", "component_id": ids["web"]},
                    {"module_prefix": "shop.db", "component_id": ids["db"]}],
    )  # fmt: skip
    debt = se.call(CODE, "scan_tech_debt", project_id="shop", path="shop/orders/api.py",
                   content="def f():\n    try:\n        return 1\n    except:\n        pass  # TODO: log\n")  # fmt: skip
    strict = se.call(CODE, "set_quality_thresholds", project_id="shop", max_complexity=1)
    se.call(CODE, "analyze_python_complexity", project_id="shop", path="shop/model/order.py",
            content="def f(x):\n    if x:\n        return 1\n    return 2\n")  # fmt: skip
    complex_gate = se.call(CODE, "evaluate_quality_gate", project_id="shop")
    strict_again = se.call(CODE, "set_quality_thresholds", project_id="shop", max_complexity=2)
    violations = se.call(CODE, "list_findings", project_id="shop", category="layer_violation")
    undeclared = se.call(CODE, "list_findings", project_id="shop", category="undeclared_dependency")
    accepted = se.call(CODE, "resolve_finding", project_id="shop", finding_id=violations["finding_ids"][0],
                       status="false_positive", rationale="Views import is a typing-only stub; approved by the architect")  # fmt: skip
    deleted = se.call(CODE, "delete_finding", project_id="shop", finding_id=undeclared["finding_ids"][1])
    gate = se.call(CODE, "evaluate_quality_gate", project_id="shop")

    assert layered["layer_rules_source"] == "default" and not layered["conforms"]
    # domain -> infrastructure points down and is allowed; application -> presentation points up
    assert [(row["path"], row["line"], row["rule"]) for row in layered["violations"]] == [
        ("shop/orders/api.py", 1, "upward_dependency")
    ]
    assert [(row["path"], row["imported"]) for row in layered["undeclared_dependencies"]] == [
        ("shop/orders/api.py", "shop.web.views"),
        ("shop/model/order.py", "shop.db.session"),  # Order model -> Orders DB is not declared
    ]
    assert layered["external_imports"] == 1 and layered["checked_edges"] == 4  # os; '..db' resolves to shop.db
    assert layered["gate"]["verdict"] == "fail" and layered["created"] == ["FND-001", "FND-002", "FND-003"]
    assert [row["rule_id"] for row in debt["findings"]] == ["EXC-001", "DEBT-TODO"]
    assert strict["created"] == [] and strict["changed"] == {"max_complexity": {"from": 10, "to": 1}}
    assert any("cyclomatic complexity 2 (max 1)" in item for item in complex_gate["blockers"])
    assert strict_again["auto_fixed"] and strict_again["thresholds"]["max_complexity"] == 2
    assert violations["finding_ids"] == ["FND-001"] and undeclared["finding_ids"] == ["FND-002", "FND-003"]
    assert accepted["finding"]["status"] == "false_positive" and accepted["finding"]["rationale"].startswith("Views")
    assert deleted["deleted"]["category"] == "undeclared_dependency"
    assert gate["verdict"] == "pass" and gate["blockers"] == []  # medium and info findings stay open, not blocking


# --- TEST -----------------------------------------------------------------------------------------------------------

BUILD_1, BUILD_2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64


def test_gwt_and_contract_cases_are_derived_once_and_traced(se: SeHost) -> None:
    design(se)
    derived = se.call(TEST, "derive_gwt_cases", project_id="shop")
    contract = se.call(TEST, "generate_api_contract_tests", project_id="shop")
    again = (se.call(TEST, "derive_gwt_cases", project_id="shop"),
             se.call(TEST, "generate_api_contract_tests", project_id="shop"))  # fmt: skip
    unknown = fails(se, TEST, "derive_gwt_cases", project_id="shop", requirement_ids=["REQ-099"])
    security = se.call(TEST, "add_test_case", project_id="shop", title="Availability drill", kind="performance",
                       expected_result="Failover within 30 s", dfx_ids=["DFX-001"], mitigation_ids=["MIT-099"])  # fmt: skip
    matrix = se.call(TEST, "coverage_matrix", project_id="shop")
    by_req = se.call(TEST, "list_test_artifacts", project_id="shop", trace_id="REQ-001")
    by_endpoint = se.call(TEST, "list_test_artifacts", project_id="shop", trace_id="orders:POST /orders")

    assert derived["case_ids"] == ["TC-001", "TC-002"] and derived["requirements_without_criteria"] == ["REQ-002"]
    assert derived["gate"]["verdict"] == "incomplete"
    assert [item["origin"].rsplit(":", 1)[1] for item in contract["cases"]] == [
        "happy", "invalid_payload", "unauthenticated", "happy", "unauthenticated", "not_found",
    ]  # fmt: skip
    assert contract["undocumented_responses"] == [
        {"endpoint": "orders:POST /orders", "status": "401"},
        {"endpoint": "orders:GET /orders/{orderId}", "status": "401"},
    ]
    assert again[0]["case_ids"] == [] and again[1]["case_ids"] == [] and len(again[1]["already_derived"]) == 6
    assert "Not active requirements of the project: REQ-099" in unknown.message
    assert security["warnings"] == ["MIT-099 does not exist in the sec stage; the link is reported as suspect"]
    assert matrix["requirements"]["summary"] == {"total": 2, "designed": 2, "verified": 0, "designed_percent": 100.0,
                                                 "verified_percent": 0.0}  # fmt: skip
    assert matrix["dfx"]["rows"][0]["designed_cases"] == [security["case_id"]]
    assert [(item["source"], item["target"], item["reason"]) for item in matrix["suspect_links"]] == [
        (security["case_id"], "MIT-099", "missing")
    ]
    assert by_req["case_ids"] == ["TC-001", "TC-002", "TC-003", "TC-004", "TC-005"]
    assert by_endpoint["case_ids"] == ["TC-003", "TC-004", "TC-005"]


def test_runs_bound_to_builds_defect_lifecycle_and_the_exit_criteria(se: SeHost) -> None:
    se.call(REQ, "init_project", project_id="shop", name="Web shop")
    se.call(REQ, "add_requirement", project_id="shop", kind="functional", title="Checkout",
            text="When the user pays, the shop shall create an order.", acceptance_criteria=CHECKOUT_AC)  # fmt: skip
    se.call(TEST, "derive_gwt_cases", project_id="shop")
    designed = se.call(TEST, "evaluate_exit_criteria", project_id="shop")
    bad_digest = fails(se, TEST, "record_test_run", project_id="shop", build_digest="sha1:abc",
                       results=[{"case_id": "TC-001", "status": "pass"}])  # fmt: skip
    unknown = fails(se, TEST, "record_test_run", project_id="shop", build_digest=BUILD_1,
                    results=[{"case_id": "TC-009", "status": "pass"}])  # fmt: skip
    twice = fails(se, TEST, "record_test_run", project_id="shop", build_digest=BUILD_1,
                  results=[{"case_id": "TC-001", "status": "pass"}, {"case_id": "TC-001", "status": "fail"}])  # fmt: skip
    run = se.call(TEST, "record_test_run", project_id="shop", build_digest=BUILD_1, environment="staging",
                  contract_digest=BUILD_2,
                  results=[{"case_id": "TC-001", "status": "pass", "duration_ms": 120},
                           {"case_id": "TC-002", "status": "fail", "notes": "order created anyway"}])  # fmt: skip
    defect = se.call(TEST, "report_defect", project_id="shop", title="Order created without a cart", severity="S2",
                     owner="Orders team", case_id="TC-002", run_id=run["run_id"], requirement_id="REQ-001")  # fmt: skip
    failing = se.call(TEST, "evaluate_exit_criteria", project_id="shop")

    assert designed["verdict"] == "incomplete" and designed["latest_run"] is None
    assert bad_digest.code == "INVALID_REQUEST"  # the host refuses it before the MCP call
    assert "Unknown test cases: TC-009" in unknown.message and "appears twice" in twice.message
    assert run["run_id"] == "RUN-001" and run["summary"] == {"pass": 1, "fail": 1, "skip": 0, "blocked": 0}
    assert run["gate"]["verdict"] == "fail" and defect["defect"]["status"] == "open"
    assert failing["blockers"] == [
        "TC-002 fail in RUN-001: REQ-001 AC1 negative: the user pays when the precondition does not hold",
        "DEF-001 S2 defect is open: Order created without a cart",
        "Verified coverage of active requirements is 0.0% (target 100.0%): not verified REQ-001",
    ]

    invalid = [
        fails(se, TEST, "transition_defect", project_id="shop", defect_id="DEF-001", to_status=status, note="n")
        for status in ("resolved", "closed", "verified", "reopened")
    ]
    no_rationale = fails(se, TEST, "transition_defect", project_id="shop", defect_id="DEF-001", to_status="wont_fix",
                         note="n")  # fmt: skip
    path = []
    for status in ("in_progress", "resolved", "reopened", "in_progress", "resolved", "verified", "closed"):
        moved = se.call(TEST, "transition_defect", project_id="shop", defect_id="DEF-001", to_status=status,
                        note=f"to {status}")  # fmt: skip
        path.append((moved["defect"]["status"], moved["allowed_next"]))
    stale_run = se.call(TEST, "evaluate_exit_criteria", project_id="shop")
    rerun = se.call(TEST, "record_test_run", project_id="shop", build_digest=BUILD_2,
                    results=[{"case_id": "TC-001", "status": "pass"}, {"case_id": "TC-002", "status": "pass"}])  # fmt: skip
    partial = se.call(TEST, "add_test_case", project_id="shop", title="Load", kind="performance", expected_result="ok")
    report = se.call(TEST, "export_test_report", project_id="shop")
    deleted = se.call(TEST, "delete_test_case", project_id="shop", case_id=partial["case_id"])
    listed = se.call(TEST, "list_test_artifacts", project_id="shop", result_status="pass", status="closed")
    test_doc = se.document_json(f"{P}/test/test.json")

    assert all("cannot move from open" in error.message for error in invalid)
    assert "wont_fix needs a rationale" in no_rationale.message
    assert path == [
        ("in_progress", ["resolved", "wont_fix"]),
        ("resolved", ["verified", "wont_fix", "reopened"]),
        ("reopened", ["in_progress"]),
        ("in_progress", ["resolved", "wont_fix"]),
        ("resolved", ["verified", "wont_fix", "reopened"]),
        ("verified", ["closed", "reopened"]),
        ("closed", ["reopened"]),
    ]
    assert stale_run["verdict"] == "fail" and stale_run["blockers"][0].startswith("TC-002 fail in RUN-001")
    assert rerun["gate"]["verdict"] == "pass" and rerun["warnings"] == [
        "Results of earlier builds (RUN-001) no longer count"
    ]
    assert partial["gate"]["verdict"] == "incomplete"  # a new case not executed on the current build
    assert report["verdict"] == "incomplete" and "## Coverage" in se.read_document(f"{P}/test/test-report.md")
    assert deleted["affected_runs"] == [] and deleted["gate"]["verdict"] == "pass"
    assert listed["case_ids"] == ["TC-001", "TC-002"] and listed["defect_ids"] == ["DEF-001"]
    assert test_doc["gates"]["exit_criteria"]["verdict"] == "pass"
    assert test_doc["defects"][0]["id"] == "DEF-001" and test_doc["defects"][0]["status"] == "closed"
    assert [item["build_digest"] for item in test_doc["runs"]] == [BUILD_1, BUILD_2]


def test_layer_rules_decided_by_an_adr_are_enforced_on_imports(se: SeHost) -> None:
    ids = design(se)
    se.call(ARCH, "create_adr", project_id="shop", title="Strict layering", context="Layers leak.",
            decision="Each layer depends only on the next layer down.", status="accepted",
            layer_rules={"layers": ["presentation", "application", "domain", "infrastructure"], "mode": "strict"})  # fmt: skip
    checked = se.call(
        CODE,
        "check_arch_layer_imports",
        project_id="shop",
        sources=[
            {"path": "shop/orders/repo.py", "component_id": ids["orders"], "content": "from shop.db import session\n"}
        ],
        module_map=[{"module_prefix": "shop.db", "component_id": ids["db"]}],
    )

    assert checked["layer_rules_source"] == "configured" and checked["layer_rules"]["adr_id"] == "ADR-001"
    assert [(row["rule"], row["imported"]) for row in checked["violations"]] == [("skips_layer", "shop.db.session")]
    assert checked["undeclared_dependencies"] == []  # Orders -> Orders DB is a declared dependency
