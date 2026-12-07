"""The Design-phase closed loop across six AINAs, in one project, sharing nothing but documents under se/<project>/:

REQ -> ARCH -> API -> SEC -> propose_security_requirements -> feedback/CHG-*.json -> REQ import_change_requests, and
SEC gates.mitigation_coverage -> REL evaluate_release_gate: fail while High/Critical threats are open, pass once
they are mitigated, without any waiver.
"""

from __future__ import annotations

import json
from typing import Any

from tests.plugins.se.support import API, ARCH, REL, REQ, SEC, SeHost

P = "se/shop"
PROBLEM = {"status": "400", "description": "Invalid request", "schema_ref": "Problem"}
ERROR = {"status": "default", "description": "Unexpected error", "schema_ref": "Problem"}


def _requirements(se: SeHost) -> None:
    se.call(REQ, "init_project", project_id="shop", name="Web shop", goals=["Sell online"])
    for kind, title, text, extra in (
        ("functional", "Checkout", "When the user pays, the order service shall create an order.", {}),
        (
            "functional",
            "Order history",
            "When the user opens the history, the order service shall list the orders.",
            {},
        ),
        (
            "non_functional",
            "Protect customer data",
            "The shop shall protect customer data in transit and at rest.",
            {"nfr_category": "security", "target_metric": "0 critical findings in the pen test"},
        ),
    ):
        se.call(REQ, "add_requirement", project_id="shop", kind=kind, title=title, text=text, **extra)


def _architecture(se: SeHost) -> dict[str, str]:
    def component(name: str, kind: str, layer: str | None = None, **extra: Any) -> str:
        return se.call(ARCH, "add_component", project_id="shop", name=name, kind=kind, layer=layer, **extra)[
            "component_id"
        ]

    ids = {
        "browser": component("Browser", "external", description="Customers"),
        "gateway": component("API gateway", "gateway", "presentation", tech_stack=["Envoy"]),
        "orders": component("Order service", "service", "application", tech_stack=["Python", "FastAPI"]),
        "db": component("Orders DB", "datastore", "infrastructure", tech_stack=["PostgreSQL"]),
        "payments": component("Payment provider", "external"),
    }
    for source, target, protocol, classification in (
        ("browser", "gateway", "https", "confidential"),
        ("gateway", "orders", "https", "internal"),
        ("orders", "db", "sql", "restricted"),
        ("orders", "payments", "https", "confidential"),
    ):
        se.call(ARCH, "add_dependency", project_id="shop", source=ids[source], target=ids[target], protocol=protocol,
                data_classification=classification)  # fmt: skip
    return ids


def test_requirements_architecture_api_security_and_the_release_gate(se: SeHost) -> None:
    # --- REQ -> ARCH: components, allocation, analysis, decision, diagram --------------------------------------------
    _requirements(se)
    ids = _architecture(se)
    allocated = se.call(
        ARCH,
        "allocate_requirements",
        project_id="shop",
        allocations=[
            {"requirement_id": "REQ-001", "component_ids": [ids["gateway"], ids["orders"]]},
            {"requirement_id": "REQ-002", "component_ids": [ids["orders"]]},
            {"requirement_id": "REQ-003", "component_ids": [ids["gateway"], ids["db"]]},
        ],
    )
    analysis = se.call(ARCH, "analyze_dependencies", project_id="shop")
    layers = se.call(ARCH, "check_layer_rules", project_id="shop")
    evaluation = se.call(
        ARCH,
        "evaluate_options",
        project_id="shop",
        title="Orders database",
        criteria=[{"name": "consistency", "weight": 3}, {"name": "cost", "weight": 1}],
        options=[
            {"name": "PostgreSQL", "scores": {"consistency": 9, "cost": 7}},
            {"name": "DynamoDB", "scores": {"consistency": 6, "cost": 8}},
        ],
        component_ids=[ids["db"]],
    )
    adr = se.call(
        ARCH,
        "create_adr",
        project_id="shop",
        title="PostgreSQL for orders",
        context="Orders need transactions.",
        decision="We will store orders in PostgreSQL.",
        status="accepted",
        evaluation_id=evaluation["evaluation_id"],
        component_ids=[ids["db"]],
        requirement_ids=["REQ-001"],
    )
    diagram = se.call(ARCH, "render_c4_diagram", project_id="shop")

    assert allocated["unallocated_requirements"] == [] and allocated["warnings"] == []
    assert analysis["acyclic"] and analysis["cycles"] == [] and analysis["orphans"] == []
    assert layers["conforms"] and layers["unlayered_components"] == [ids["browser"], ids["payments"]]
    assert evaluation["winner"] == "PostgreSQL" and evaluation["robust"]
    assert adr["adr_id"] == "ADR-001" and diagram["path"] == f"{P}/arch/diagrams/container.md"

    # --- ARCH -> API: the order service's contract, traced to the requirements ----------------------------------
    spec = se.call(API, "init_api_spec", project_id="shop", spec_name="orders", title="Orders API", version="1.0.0",
                   servers=["https://shop.example/api/v1"], component_id=ids["orders"])  # fmt: skip
    se.call(API, "define_schema", project_id="shop", spec_name="orders", name="Problem", description="RFC 9457 problem",
            json_schema={"type": "object", "properties": {"title": {"type": "string"}}})  # fmt: skip
    se.call(API, "define_schema", project_id="shop", spec_name="orders", name="Order", description="An order",
            json_schema={"type": "object", "required": ["id", "total"],
                         "properties": {"id": {"type": "string"}, "total": {"type": "number", "minimum": 0},
                                        "email": {"type": "string", "format": "email"}}},
            example={"id": "o-1", "total": 25.5, "email": "ana@example.com"})  # fmt: skip
    se.call(API, "define_schema", project_id="shop", spec_name="orders", name="OrderPage", description="A page",
            json_schema={"type": "object",
                         "properties": {"items": {"type": "array", "items": {"$ref": "#/components/schemas/Order"}}}})  # fmt: skip
    for method, path, operation_id, summary, extra, requirement in (
        ("get", "/orders", "listOrders", "List orders",
         {"parameters": [{"name": "limit", "location": "query", "json_schema": {"type": "integer"}}],
          "responses": [{"status": "200", "description": "A page", "schema_ref": "OrderPage"}, PROBLEM, ERROR]},
         "REQ-002"),
        ("post", "/orders", "createOrder", "Create an order",
         {"request_body": {"schema_ref": "Order", "example": {"id": "o-2", "total": 10}},
          "responses": [{"status": "201", "description": "Created", "schema_ref": "Order"}, PROBLEM, ERROR]},
         "REQ-001"),
        ("get", "/orders/{orderId}", "getOrder", "Read an order",
         {"parameters": [{"name": "orderId", "location": "path"}],
          "responses": [{"status": "200", "description": "The order", "schema_ref": "Order"},
                        {"status": "404", "description": "Not found", "schema_ref": "Problem"}, ERROR]},
         "REQ-002"),
    ):  # fmt: skip
        se.call(API, "add_endpoint", project_id="shop", spec_name="orders", method=method, path=path,
                operation_id=operation_id, summary=summary, tags=["orders"], requirement_ids=[requirement], **extra)  # fmt: skip
    lint = se.call(API, "lint_api_spec", project_id="shop", spec_name="orders")
    examples = se.call(API, "validate_examples", project_id="shop", spec_name="orders")
    coverage = se.call(API, "check_requirement_coverage", project_id="shop")
    frozen = se.call(API, "snapshot_api_version", project_id="shop", spec_name="orders")

    assert spec["warnings"] == []
    assert lint["findings"] == [] and lint["valid"]
    assert examples["summary"] == {"checked": 2, "passed": 2, "failed": 0}
    assert coverage["uncovered"] == [] and coverage["coverage_percent"] == 100.0
    assert coverage["covered"] == {
        "REQ-001": ["orders:POST /orders"],
        "REQ-002": ["orders:GET /orders", "orders:GET /orders/{orderId}"],
    }
    assert frozen["path"] == f"{P}/api/snapshots/orders@1.0.0.json" and frozen["lint_summary"]["error"] == 0

    # --- ARCH + API -> SEC: DFD, boundaries, STRIDE, API scan ----------------------------------------------------
    dfd = se.call(SEC, "import_dfd_from_arch", project_id="shop")
    se.call(SEC, "define_trust_boundary", project_id="shop", name="DMZ", zone="dmz", element_ids=[ids["gateway"]])
    core = se.call(SEC, "define_trust_boundary", project_id="shop", name="Core", zone="internal",
                   element_ids=[ids["orders"], ids["db"]])  # fmt: skip
    generated = se.call(SEC, "generate_stride_threats", project_id="shop")
    scan = se.call(SEC, "scan_api_privacy_and_auth", project_id="shop")
    idor = se.call(SEC, "add_threat", project_id="shop", title="Order enumeration (IDOR)", stride="elevation_of_privilege",
                   target_kind="endpoint", target_id="orders:GET /orders/{orderId}",
                   cvss_vector="CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:N")  # fmt: skip
    gate = se.call(SEC, "evaluate_security_gate", project_id="shop")

    assert dfd["element_ids"] == [ids[name] for name in ("browser", "gateway", "orders", "db", "payments")]
    assert dfd["flow_ids"] == ["DEP-001", "DEP-002", "DEP-003", "DEP-004"]
    assert sorted(item["flow_id"] for item in core["crossing_flows"]) == ["DEP-001", "DEP-002", "DEP-004"]
    assert scan["summary"]["high"] == 0  # authenticated, no secrets in URLs or responses
    assert {"endpoint": "orders:GET /orders/{orderId}", "location": "response 200", "field": "$.email",
            "class": "pii"} in scan["sensitive_fields"]  # fmt: skip
    assert idor["warnings"] == [] and idor["threat"]["cvss_score"] == 8.1
    assert gate["verdict"] == "fail" and gate["coverage_percent"] == 0.0
    high = [row for row in gate["ranking"] if row["cvss_score"] >= 7.0]
    assert len(high) == gate["high_or_critical"] >= 5 and len(gate["blockers"]) == len(high)
    assert len(generated["threat_ids"]) + 1 == gate["threats"]

    # --- SEC -> REL: the release gate reads the security verdict ------------------------------------------------
    se.call(REL, "create_release", project_id="shop", version="1.0.0", requirement_ids=["REQ-001", "REQ-002"],
            apis=["orders@1.0.0"])  # fmt: skip
    blocked = se.call(REL, "evaluate_release_gate", project_id="shop", version="1.0.0")
    sec_check = next(check for check in blocked["checks"] if check["check_id"] == "sec.mitigation_coverage")

    assert blocked["verdict"] == "blocked"
    assert sec_check["status"] == "fail" and sec_check["evidence"]["blockers"] == gate["blockers"]
    assert any(item.startswith("sec.mitigation_coverage: fail") for item in blocked["blockers"])

    # --- SEC -> feedback/CHG-*.json -> REQ: security requirements are proposed and imported --------------------------
    user_request = {"title": "Gift wrapping", "description": "The shop shall offer gift wrapping.", "status": "pending"}
    se.put_document(f"{P}/feedback/CHG-001.json", json.dumps(user_request))
    proposed = se.call(SEC, "propose_security_requirements", project_id="shop")
    repeated = se.call(SEC, "propose_security_requirements", project_id="shop")
    first_request = se.document_json(f"{P}/feedback/CHG-002.json")
    imported = se.call(REQ, "import_change_requests", project_id="shop")
    security_requirements = se.call(
        REQ, "list_requirements", project_id="shop", status="proposed", kind="non_functional"
    )

    assert proposed["change_requests"] == [f"CHG-{number:03d}" for number in range(2, 2 + len(high))]
    assert [item["threat_id"] for item in proposed["created"]] == [row["threat_id"] for row in high]
    assert repeated["change_requests"] == [] and all(
        "already proposed" in item["reason"] for item in repeated["skipped"]
    )
    assert json.loads(se.read_document(f"{P}/feedback/CHG-001.json")) == user_request  # never overwritten
    assert first_request["status"] == "pending" and first_request["kind"] == "non_functional"
    assert first_request["change"] == "add" and first_request["priority"] == "must"
    assert first_request["threat_ids"] == [high[0]["threat_id"]] and first_request["title"].startswith("Security: ")
    assert imported["proposal_ids"] == [f"CP-{number:03d}" for number in range(1, 2 + len(high))]
    assert imported["skipped"] == [] and imported["warnings"] == []
    assert len(security_requirements["requirement_ids"]) == len(high)
    assert {item["origin"] for item in security_requirements["requirements"]} == set(proposed["change_requests"])
    assert all(item["priority"] == "must" for item in security_requirements["requirements"])

    # --- SEC: mitigate every High/Critical threat; the release gate passes on its own --------------------------------
    origin = {item["origin"]: item["id"] for item in security_requirements["requirements"]}
    requirement_of = {item["threat_id"]: origin[item["change_request"]] for item in proposed["created"]}
    mitigations = []
    for row in high:
        added = se.call(
            SEC,
            "add_mitigation",
            project_id="shop",
            threat_ids=[row["threat_id"]],
            title=f"Control for {row['threat_id']}",
            owner="Platform team",
            verification="penetration test",
            requirement_id=requirement_of[row["threat_id"]],
        )
        assert added["warnings"] == []
        mitigations.append(added["mitigation_id"])
    planned = se.call(SEC, "evaluate_security_gate", project_id="shop")
    for mitigation_id in mitigations[:-1]:
        se.call(SEC, "update_mitigation_status", project_id="shop", mitigation_id=mitigation_id, status="implemented",
                note="Deployed to production")  # fmt: skip
    se.call(SEC, "update_mitigation_status", project_id="shop", mitigation_id=mitigations[-1], status="verified",
            note="Verified", evidence="Pen test report PT-2026-12")  # fmt: skip
    passed = se.call(SEC, "evaluate_security_gate", project_id="shop")
    released = se.call(REL, "evaluate_release_gate", project_id="shop", version="1.0.0", required_gates=["sec"])
    recorded = se.call(REL, "record_gate_result", project_id="shop", version="1.0.0", required_gates=["sec"])
    report = se.call(SEC, "export_threat_model_report", project_id="shop")
    sec_doc = se.document_json(f"{P}/sec/sec.json")

    assert planned["verdict"] == "fail" and planned["by_state"]["planned"] == len(high)
    assert passed["verdict"] == "pass" and passed["coverage_percent"] == 100.0 and passed["blockers"] == []
    assert sec_doc["gates"]["mitigation_coverage"]["verdict"] == "pass"
    checks = {check["check_id"]: check["status"] for check in released["checks"]}
    assert checks["sec.mitigation_coverage"] == "pass" and "waived" not in checks.values()
    assert released["verdict"] == "pass_with_unknowns" and released["blockers"] == []
    assert recorded["input_revisions"]["sec/sec.json"] == sec_doc["revision"] == passed["revision"]
    assert report["verdict"] == "pass"

    # --- Changes ripple as suspect links and downstream references ----------------------------------------------
    changed = se.call(REQ, "update_requirement", project_id="shop", requirement_id="REQ-001",
                      text="When the user pays, the order service shall create exactly one order.")  # fmt: skip
    architecture = se.call(ARCH, "list_architecture", project_id="shop")
    endpoints = se.call(API, "list_endpoints", project_id="shop")
    adrs = se.call(ARCH, "list_adrs", project_id="shop")
    removed = se.call(ARCH, "remove_component", project_id="shop", component_id=ids["payments"])
    resynced = se.call(SEC, "import_dfd_from_arch", project_id="shop")
    threats = se.call(SEC, "list_threats", project_id="shop")

    assert set(changed["downstream_references"]) == {
        "arch/architecture.json",
        "arch/adrs/ADR-001.json",
        "api/specs/orders.json",
        "api/snapshots/orders@1.0.0.json",
        "release/REL-1.0.0.json",
    }
    assert [item["source"] for item in architecture["suspect_links"]] == ["allocation:REQ-001"]
    assert [(item["source"], item["target"]) for item in endpoints["suspect_links"]] == [
        ("orders:POST /orders", "REQ-001")
    ]
    assert [item["source"] for item in adrs["suspect_links"]] == ["ADR-001"]
    assert removed["removed_dependencies"] == ["DEP-004"] and "sec/sec.json" in removed["downstream_references"]
    assert resynced["removed"] == [ids["payments"], "DEP-004"] and resynced["stale_threats"] == threats["stale_threats"]
    assert resynced["stale_threats"] and all(item.startswith("THR-") for item in resynced["stale_threats"])
    assert {
        f"{P}/arch/architecture.json",
        f"{P}/arch/adrs/ADR-001.json",
        f"{P}/arch/diagrams/container.md",
        f"{P}/api/specs/orders.json",
        f"{P}/api/snapshots/orders@1.0.0.json",
        f"{P}/sec/sec.json",
        f"{P}/sec/threat-model.md",
        f"{P}/release/REL-1.0.0.json",
    } <= set(se.document_names())
