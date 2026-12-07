"""The Design-phase SE AINAs' tools (architecture, API contracts, security), called through the host exactly as the
agent calls them, against real Documents."""

from __future__ import annotations

import json
from typing import Any

import pytest

from tests.plugins.se.support import API, ARCH, REQ, SEC, SeHost
from tianzhou_agent_platform.core.errors import PlatformError

P = "se/shop"
PROBLEM = {"status": "400", "description": "Invalid request", "schema_ref": "Problem"}


def fails(se: SeHost, aina_id: str, tool: str, **arguments: Any) -> PlatformError:
    with pytest.raises(PlatformError) as caught:
        se.call(aina_id, tool, **arguments)
    return caught.value


def project(se: SeHost, *requirements: str) -> None:
    se.call(REQ, "init_project", project_id="shop", name="Web shop")
    for title in requirements:
        se.call(
            REQ,
            "add_requirement",
            project_id="shop",
            kind="functional",
            title=title,
            text=f"When the user asks, the shop shall handle {title.lower()}.",
        )


def component(se: SeHost, name: str, kind: str, **extra: Any) -> str:
    return se.call(ARCH, "add_component", project_id="shop", name=name, kind=kind, **extra)["component_id"]


def dependency(se: SeHost, source: str, target: str, **extra: Any) -> str:
    return se.call(ARCH, "add_dependency", project_id="shop", source=source, target=target, **extra)["dependency_id"]


# --- Shared rules ---------------------------------------------------------------------------------------------------


def test_design_stages_need_the_project_and_refuse_writes_once_archived(se: SeHost) -> None:
    missing = fails(se, ARCH, "add_component", project_id="shop", name="Orders", kind="service")
    project(se)
    component(se, "Orders", "service")
    se.put_document(f"{P}/delivery/closure.json", json.dumps({"status": "archived"}))

    assert "create it with unibot.se.req init_project" in missing.message
    for aina_id, tool, arguments in [
        (ARCH, "add_component", {"name": "Billing", "kind": "service"}),
        (API, "init_api_spec", {"spec_name": "orders", "title": "Orders", "version": "1.0.0"}),
        (SEC, "import_dfd_from_arch", {}),
    ]:
        assert "is archived" in fails(se, aina_id, tool, project_id="shop", **arguments).message
    assert se.call(ARCH, "list_architecture", project_id="shop")["component_ids"] == ["CMP-001"]
    assert not any(name.startswith((f"{P}/api/", f"{P}/sec/")) for name in se.document_names())


# --- ARCH -----------------------------------------------------------------------------------------------------------


def test_components_dependencies_graph_and_layers(se: SeHost) -> None:
    project(se)
    web = component(se, "Web", "ui", layer="presentation")
    orders = component(se, "Orders", "service", layer="application", tech_stack=["Python"], responsibilities=["orders"])
    model = component(se, "Domain model", "service", layer="domain")
    db = component(se, "Orders DB", "datastore", layer="infrastructure")
    duplicate = fails(se, ARCH, "add_component", project_id="shop", name="orders", kind="worker")
    dependency(se, web, orders, protocol="https")
    dependency(se, orders, db, protocol="sql", data_classification="confidential")
    dependency(se, model, orders)  # upward
    dependency(se, orders, model)  # cycle with the line above
    itself = fails(se, ARCH, "add_dependency", project_id="shop", source=web, target=web)
    unknown = fails(se, ARCH, "add_dependency", project_id="shop", source=web, target="CMP-099")
    again = fails(se, ARCH, "add_dependency", project_id="shop", source=web, target=orders, protocol="HTTPS")

    analysis = se.call(ARCH, "analyze_dependencies", project_id="shop", god_degree=None)
    default = se.call(ARCH, "check_layer_rules", project_id="shop", rules=None)
    supplied = se.call(
        ARCH,
        "check_layer_rules",
        project_id="shop",
        rules={"layers": ["presentation", "application", "infrastructure"], "mode": "strict"},
    )
    listed = se.call(ARCH, "list_architecture", project_id="shop", kind="service", layer=None)

    assert "already exists" in duplicate.message
    assert "cannot depend on itself" in itself.message and "CMP-099 does not exist" in unknown.message
    assert "DEP-001 already connects CMP-001 to CMP-002" in again.message
    assert [cycle["component_ids"] for cycle in analysis["cycles"]] == [["CMP-002", "CMP-003"]]
    assert analysis["topological_order"] is None and analysis["revision"] == 8
    assert default["rules_source"] == "default"
    assert [item["dependency_id"] for item in default["violations"]] == ["DEP-003"]
    assert supplied["rules_source"] == "supplied" and supplied["unlayered_components"] == ["CMP-003"]
    assert supplied["violations"] == [] and supplied["unchecked_dependencies"] == ["DEP-003", "DEP-004"]
    assert listed["component_ids"] == ["CMP-002", "CMP-003"] and len(listed["dependencies"]) == 4
    assert listed["layer_rules_source"] == "default"


def test_allocations_become_suspect_when_a_requirement_changes(se: SeHost) -> None:
    project(se, "Checkout", "Refunds")
    orders = component(se, "Orders", "service")
    payments = component(se, "Payments", "service")
    allocated = se.call(
        ARCH,
        "allocate_requirements",
        project_id="shop",
        allocations=[
            {"requirement_id": "REQ-001", "component_ids": [orders, payments], "rationale": "checkout spans both"},
            {"requirement_id": "REQ-009", "component_ids": [orders]},
        ],
    )
    twice = fails(
        se,
        ARCH,
        "allocate_requirements",
        project_id="shop",
        allocations=[{"requirement_id": "REQ-002", "component_ids": [orders]}] * 2,
    )
    changed = se.call(
        REQ, "update_requirement", project_id="shop", requirement_id="REQ-001", text="The shop shall check out."
    )
    suspect = se.call(ARCH, "list_architecture", project_id="shop")
    se.call(
        ARCH,
        "allocate_requirements",
        project_id="shop",
        allocations=[{"requirement_id": "REQ-001", "component_ids": [orders]}],
    )
    reviewed = se.call(ARCH, "list_architecture", project_id="shop")

    assert allocated["unallocated_requirements"] == ["REQ-002"]
    assert allocated["warnings"] == ["REQ-009 does not exist in se/shop/req/requirements.json"]
    assert allocated["allocations"][0]["trace"]["target_version"] == 1
    assert "allocated twice" in twice.message
    assert changed["downstream_references"] == ["arch/architecture.json"]
    assert [(item["source"], item["reason"]) for item in suspect["suspect_links"]] == [
        ("allocation:REQ-001", "changed"),
        ("allocation:REQ-009", "missing"),
    ]
    assert [item["source"] for item in reviewed["suspect_links"]] == ["allocation:REQ-009"]


def test_utility_tree_evaluation_and_decision_records(se: SeHost) -> None:
    project(se, "Checkout")
    orders = component(se, "Orders", "service", layer="application")
    tree = se.call(
        ARCH,
        "create_utility_tree",
        project_id="shop",
        attributes=[
            {
                "attribute": "performance",
                "refinements": [
                    {
                        "refinement": "latency",
                        "scenarios": [
                            {"scenario": "p95 under 300 ms at peak", "importance": "H", "difficulty": "M",
                             "requirement_ids": ["REQ-001"], "dfx_ids": ["DFX-001"]},
                            {"scenario": "Batch report in 1 h", "importance": "L", "difficulty": "L"},
                        ],
                    }
                ],
            }
        ],
    )  # fmt: skip
    evaluation = se.call(
        ARCH,
        "evaluate_options",
        project_id="shop",
        title="Message broker",
        criteria=[{"name": "cost", "weight": 1}, {"name": "throughput", "weight": 1}],
        options=[
            {"name": "Kafka", "scores": {"cost": 8, "throughput": 5}},
            {"name": "RabbitMQ", "scores": {"cost": 5, "throughput": 7.9}},
        ],
        component_ids=[orders],
    )
    unscored = fails(
        se,
        ARCH,
        "evaluate_options",
        project_id="shop",
        title="x",
        criteria=[{"name": "cost", "weight": 1}],
        options=[{"name": "A", "scores": {"cost": 1}}, {"name": "B", "scores": {"speed": 1}}],
    )
    first = se.call(
        ARCH,
        "create_adr",
        project_id="shop",
        title="Use Kafka for order events",
        context="Order events must be replayable.",
        decision="We will use Kafka.",
        status="accepted",
        alternatives=["RabbitMQ"],
        evaluation_id=evaluation["evaluation_id"],
        component_ids=[orders],
        requirement_ids=["REQ-001"],
        layer_rules={"layers": ["presentation", "application", "domain"], "mode": "strict"},
    )
    no_eval = fails(
        se, ARCH, "create_adr", project_id="shop", title="x", context="c", decision="d", evaluation_id="EVAL-009"
    )
    configured = se.call(ARCH, "check_layer_rules", project_id="shop")
    replaced = se.call(
        ARCH,
        "supersede_adr",
        project_id="shop",
        adr_id="ADR-001",
        title="Use RabbitMQ for order events",
        context="Kafka operations cost too much.",
        decision="We will use RabbitMQ.",
    )
    again = fails(se, ARCH, "supersede_adr", project_id="shop", adr_id="ADR-001", superseded_by="ADR-002")
    third = se.call(ARCH, "create_adr", project_id="shop", title="Outbox", context="c", decision="d")
    by_existing = se.call(ARCH, "supersede_adr", project_id="shop", adr_id="ADR-002", superseded_by="ADR-003")
    by_superseded = fails(se, ARCH, "supersede_adr", project_id="shop", adr_id="ADR-003", superseded_by="ADR-001")
    se.call(REQ, "update_requirement", project_id="shop", requirement_id="REQ-001", priority="must")
    adrs = se.call(ARCH, "list_adrs", project_id="shop", status=None, component_id=orders, requirement_id=None)
    superseded = se.call(ARCH, "list_adrs", project_id="shop", status="superseded")
    listed = se.call(ARCH, "list_architecture", project_id="shop")
    stored = se.document_json(f"{P}/arch/adrs/ADR-001.json")

    assert tree["scenario_ids"] == ["QAS-001", "QAS-002"] and tree["drivers"] == ["QAS-001"]
    assert tree["warnings"] == [
        "DFX-001 does not exist in se/shop/dfx/dfx.json; the link is kept and reported as suspect"
    ]
    assert evaluation["evaluation_id"] == "EVAL-001" and evaluation["winner"] == "Kafka"
    assert evaluation["robust"] is False and [
        (flip["criterion"], flip["change_percent"]) for flip in evaluation["flips"]
    ] == [
        ("cost", -10),
        ("throughput", 10),
    ]
    assert "must score exactly the criteria" in unscored.message
    assert first["path"] == f"{P}/arch/adrs/ADR-001.json" and first["layer_rules"]["adr_id"] == "ADR-001"
    assert "EVAL-009 does not exist" in no_eval.message
    assert configured["rules_source"] == "configured" and configured["rules"]["mode"] == "strict"
    assert replaced["superseded_by"] == "ADR-002" and replaced["successor"]["supersedes"] == ["ADR-001"]
    assert replaced["successor"]["status"] == "accepted" and replaced["successor"]["component_ids"] == [orders]
    assert "set new ones with create_adr layer_rules" in replaced["warnings"][0]
    assert "already superseded by ADR-002" in again.message
    assert third["adr_id"] == "ADR-003" and "still proposed" in by_existing["warnings"][0]
    assert "ADR-001 is superseded" in by_superseded.message
    assert stored["status"] == "superseded" and stored["superseded_by"] == "ADR-002"
    assert adrs["adr_ids"] == ["ADR-001", "ADR-002"]
    assert [(item["source"], item["reason"]) for item in adrs["suspect_links"]] == [
        ("ADR-001", "changed"),
        ("ADR-002", "changed"),
    ]
    assert superseded["adr_ids"] == ["ADR-001", "ADR-002"]
    assert [(item["id"], item["status"], item.get("superseded_by")) for item in listed["adrs"]] == [
        ("ADR-001", "superseded", "ADR-002"),
        ("ADR-002", "superseded", "ADR-003"),
        ("ADR-003", "proposed", None),
    ]
    assert [item["source"] for item in listed["suspect_links"]] == ["QAS-001", "QAS-001"]  # REQ changed, DFX missing


def test_diagrams_and_component_removal(se: SeHost) -> None:
    project(se, "Checkout")
    empty = fails(se, ARCH, "render_c4_diagram", project_id="shop")
    web = component(se, "Web", "ui")
    orders = component(se, "Orders", "service")
    db = component(se, "Orders DB", "datastore")
    dependency(se, web, orders, protocol="https")
    dependency(se, orders, db, protocol="sql")
    se.call(
        ARCH,
        "allocate_requirements",
        project_id="shop",
        allocations=[{"requirement_id": "REQ-001", "component_ids": [db]}],
    )
    se.call(ARCH, "create_adr", project_id="shop", title="Postgres", context="c", decision="d", component_ids=[db])
    container = se.call(ARCH, "render_c4_diagram", project_id="shop")
    context = se.call(
        ARCH, "render_c4_diagram", project_id="shop", view="context", notation="flowchart", name="overview"
    )
    se.put_document(f"{P}/test/test.json", json.dumps({"cases": [{"id": "TC-1", "component": db}]}))
    removed = se.call(ARCH, "remove_component", project_id="shop", component_id=db)
    after = se.call(ARCH, "list_architecture", project_id="shop")

    assert "no components to draw" in empty.message
    assert container["path"] == f"{P}/arch/diagrams/container.md" and container["mermaid"].startswith("C4Container")
    saved = se.read_document(f"{P}/arch/diagrams/container.md")
    assert saved.startswith("# Container view of Web shop\n") and f"```mermaid\n{container['mermaid']}```\n" in saved
    assert 'ContainerDb(CMP_003, "Orders DB", "datastore", "")' in container["mermaid"]
    assert (
        context["path"] == f"{P}/arch/diagrams/overview.md"
        and context["mermaid"] == 'flowchart LR\n    system["Web shop"]\n'
    )
    assert removed["removed_dependencies"] == ["DEP-002"] and removed["removed_allocations"] == ["REQ-001"]
    assert removed["adr_references"] == ["arch/adrs/ADR-001.json"]
    assert removed["downstream_references"] == {"test/test.json": ["$.cases[0].component"]}
    assert after["component_ids"] == [web, orders] and after["allocations"] == []


# --- API ------------------------------------------------------------------------------------------------------------


def orders_spec(se: SeHost) -> None:
    project(se, "List orders", "Read an order")
    orders = component(se, "Orders", "service")
    se.call(API, "init_api_spec", project_id="shop", spec_name="orders", title="Orders API", version="1.0.0",
            servers=["/api/v1"], auth="bearer", component_id=orders)  # fmt: skip
    se.call(API, "define_schema", project_id="shop", spec_name="orders", name="Problem",
            json_schema={"type": "object", "properties": {"title": {"type": "string"}}}, description="RFC 9457")  # fmt: skip
    se.call(API, "define_schema", project_id="shop", spec_name="orders", name="Order",
            json_schema={"type": "object", "required": ["id", "total"],
                         "properties": {"id": {"type": "string"}, "total": {"type": "number", "minimum": 0}}},
            description="An order", example={"id": "o-1", "total": 3})  # fmt: skip
    se.call(API, "add_endpoint", project_id="shop", spec_name="orders", method="get", path="/orders/{orderId}",
            operation_id="getOrder", summary="Read an order", tags=["orders"],
            parameters=[{"name": "orderId", "location": "path", "json_schema": {"type": "string"}}],
            responses=[{"status": "200", "description": "The order", "schema_ref": "Order"}, PROBLEM,
                       {"status": "default", "description": "Error", "schema_ref": "Problem"}],
            requirement_ids=["REQ-002"])  # fmt: skip


def test_spec_schemas_endpoints_and_lint(se: SeHost) -> None:
    orders_spec(se)
    exists = fails(se, API, "init_api_spec", project_id="shop", spec_name="orders", title="x", version="1.0.0")
    bad_example = se.call(API, "define_schema", project_id="shop", spec_name="orders", name="Money",
                          json_schema={"type": "number", "minimum": 0}, example=-1)  # fmt: skip
    invalid = fails(
        se, API, "define_schema", project_id="shop", spec_name="orders", name="Broken", json_schema={"type": 5}
    )
    added = se.call(API, "add_endpoint", project_id="shop", spec_name="orders", method="get", path="/getOrders",
                    operation_id="listOrders", summary="List", responses=[{"status": "200", "description": "ok"}],
                    public=True, requirement_ids=["REQ-001"], dfx_ids=["DFX-004"])  # fmt: skip
    clash = fails(se, API, "add_endpoint", project_id="shop", spec_name="orders", method="post", path="/orders",
                  operation_id="listOrders", summary="x", responses=[{"status": "201", "description": "ok"}])  # fmt: skip
    endpoints = se.call(API, "list_endpoints", project_id="shop", spec_name=None, tag=None, deprecated=None)
    lint = se.call(API, "lint_api_spec", project_id="shop", spec_name="orders")
    errors = se.call(API, "lint_api_spec", project_id="shop", spec_name="orders", severity="error")
    missing = fails(se, API, "lint_api_spec", project_id="shop", spec_name="billing")
    spec = se.document_json(f"{P}/api/specs/orders.json")

    assert "already exists" in exists.message
    assert bad_example["warnings"] == ["example $: -1 is less than the minimum of 0"]
    assert "invalid JSON Schema" in invalid.message
    assert added["warnings"] == ["DFX-004 does not exist in se/shop/dfx/dfx.json"] and added["replaced"] is False
    assert {item["rule_id"] for item in added["findings"]} == {
        "PATH-001",
        "PATH-003",
        "RSP-002",
        "RSP-003",
        "RSP-005",
        "OP-002",
    }
    assert "already used by GET /getOrders" in clash.message
    assert endpoints["endpoints"] == ["orders:GET /getOrders", "orders:GET /orders/{orderId}"]
    assert [row["public"] for row in endpoints["operations"]] == [True, False]
    assert endpoints["operations"][1]["security"] == [{"bearerAuth": []}]
    assert [(item["source"], item["target"]) for item in endpoints["suspect_links"]] == [
        ("orders:GET /getOrders", "DFX-004")
    ]
    assert lint["summary"]["error"] == 0 and lint["valid"] and len(lint["rules"]) == 28
    assert errors["findings"] == []
    assert "API spec 'billing' does not exist" in missing.message
    assert spec["openapi"]["openapi"] == "3.1.0" and spec["component_trace"][0]["target"] == "CMP-001"
    assert spec["openapi"]["paths"]["/orders/{orderId}"]["get"]["parameters"][0]["required"] is True
    assert spec["trace"]["GET /orders/{orderId}"][0]["target_version"] == 1


def test_examples_snapshots_diffs_and_coverage(se: SeHost) -> None:
    orders_spec(se)
    passing = se.call(API, "validate_examples", project_id="shop", spec_name="orders")
    first = se.call(API, "snapshot_api_version", project_id="shop", spec_name="orders")
    immutable = fails(se, API, "snapshot_api_version", project_id="shop", spec_name="orders", version="1.0.0")
    se.call(API, "add_endpoint", project_id="shop", spec_name="orders", method="get", path="/orders/{orderId}",
            operation_id="getOrder", summary="Read an order", tags=["orders"],
            parameters=[{"name": "orderId", "location": "path"},
                        {"name": "expand", "location": "query", "required": True}],
            responses=[{"status": "200", "description": "The order", "schema_ref": "Order",
                        "example": {"id": 5, "total": -2}}, PROBLEM],
            requirement_ids=["REQ-002"])  # fmt: skip
    failing = se.call(
        API, "validate_examples", project_id="shop", spec_name="orders", method="get", path="/orders/{orderId}"
    )
    diff = se.call(API, "diff_api_specs", project_id="shop", spec_name="orders", from_version="1.0.0")
    too_small = se.call(API, "snapshot_api_version", project_id="shop", spec_name="orders", version="1.1.0")
    between = se.call(
        API, "diff_api_specs", project_id="shop", spec_name="orders", from_version="1.0.0", to_version="1.1.0"
    )
    coverage = se.call(API, "check_requirement_coverage", project_id="shop")
    se.call(REQ, "update_requirement", project_id="shop", requirement_id="REQ-002", status="rejected")
    inactive = se.call(API, "check_requirement_coverage", project_id="shop", kind="all")
    exported = se.call(API, "export_openapi_json", project_id="shop", spec_name="orders", version="1.0.0")
    specs = se.call(API, "list_api_specs", project_id="shop")

    assert passing["summary"] == {"checked": 1, "passed": 1, "failed": 0}
    assert first["path"] == f"{P}/api/snapshots/orders@1.0.0.json" and first["previous"] is None
    assert first["digest"].startswith("sha256:") and first["lint_summary"]["error"] == 0
    assert "immutable" in immutable.message
    assert failing["summary"]["failed"] == 1 and [error["path"] for error in failing["examples"][0]["errors"]] == [
        "$.id",
        "$.total",
    ]
    assert [item["change"] for item in diff["breaking"]] == ["required_parameter_added"]
    assert [item["change"] for item in diff["patches"]] == ["error_response_removed"]
    assert diff["bump"] == "major" and diff["recommended_version"] == "2.0.0" and diff["to"] == "current"
    assert too_small["previous"]["required_bump"] == "major" and too_small["previous"]["actual_bump"] == "minor"
    assert (
        "1.0.0 -> 1.1.0 is a minor bump, but the changes need a major bump (next version 2.0.0)"
        in too_small["warnings"]
    )
    assert between["breaking"] == diff["breaking"] and between["to"] == "1.1.0"
    assert coverage["covered"] == {"REQ-002": ["orders:GET /orders/{orderId}"]} and coverage["uncovered"] == ["REQ-001"]
    assert coverage["coverage_percent"] == 50.0
    assert inactive["inactive_links"] == [
        {"endpoint": "orders:GET /orders/{orderId}", "requirement_id": "REQ-002", "status": "rejected"}
    ]
    assert inactive["covered"] == {} and [item["target"] for item in inactive["suspect_links"]] == ["REQ-002"]
    assert exported["digest"] == first["digest"] and list(exported["openapi"])[:3] == ["openapi", "info", "servers"]
    assert specs["specs"][0]["snapshots"] == ["1.0.0", "1.1.0"] and specs["specs"][0]["operations"] == 1


def test_deprecation_and_endpoint_deletion(se: SeHost) -> None:
    orders_spec(se)
    se.call(API, "snapshot_api_version", project_id="shop", spec_name="orders")
    nothing = fails(
        se, API, "deprecate_endpoint", project_id="shop", spec_name="orders", method="get", path="/orders/{orderId}"
    )
    deprecated = se.call(API, "deprecate_endpoint", project_id="shop", spec_name="orders", method="get",
                         path="/orders/{orderId}", sunset="2027-06-30", replacement="GET /v2/orders/{orderId}")  # fmt: skip
    listed = se.call(API, "list_endpoints", project_id="shop", spec_name="orders", deprecated=True)
    se.put_document(f"{P}/sec/sec.json", json.dumps({"threats": [{"target_id": "orders:GET /orders/{orderId}"}]}))
    removed = se.call(
        API, "delete_endpoint", project_id="shop", spec_name="orders", method="get", path="/orders/{orderId}"
    )
    gone = fails(
        se, API, "delete_endpoint", project_id="shop", spec_name="orders", method="get", path="/orders/{orderId}"
    )

    assert "Give a sunset date, a replacement, or both" in nothing.message
    assert deprecated["operation"]["deprecated"] is True and deprecated["operation"]["x-sunset"] == "2027-06-30"
    assert deprecated["operation"]["description"] == "Deprecated: sunset 2027-06-30; use GET /v2/orders/{orderId}."
    assert listed["operations"][0]["replacement"] == "GET /v2/orders/{orderId}"
    assert removed["in_snapshots"] == ["1.0.0"]
    assert removed["warnings"] == [
        "Breaking change: snapshot orders@1.0.0 contains GET /orders/{orderId}; clients of that version lose it",
        "sec/sec.json still references GET /orders/{orderId}",
    ]
    assert removed["downstream_references"] == {"sec/sec.json": ["$.threats[0].target_id"]}
    assert "/orders/{orderId}" not in se.document_json(f"{P}/api/specs/orders.json")["openapi"]["paths"]
    assert "does not exist in spec 'orders'" in gone.message


# --- SEC ------------------------------------------------------------------------------------------------------------


def shop_architecture(se: SeHost) -> dict[str, str]:
    project(se, "Checkout")
    ids = {
        "browser": component(se, "Browser", "external"),
        "gateway": component(se, "Gateway", "gateway"),
        "orders": component(se, "Orders", "service"),
        "db": component(se, "Orders DB", "datastore"),
    }
    dependency(se, ids["browser"], ids["gateway"], protocol="https", data_classification="confidential")
    dependency(se, ids["gateway"], ids["orders"], protocol="http")
    dependency(se, ids["orders"], ids["db"], protocol="sql", data_classification="restricted")
    return ids


def test_dfd_import_boundaries_and_stride_generation(se: SeHost) -> None:
    empty = fails(se, SEC, "import_dfd_from_arch", project_id="shop")
    ids = shop_architecture(se)
    imported = se.call(SEC, "import_dfd_from_arch", project_id="shop")
    again = se.call(SEC, "import_dfd_from_arch", project_id="shop")
    unknown = fails(se, SEC, "define_trust_boundary", project_id="shop", name="x", zone="dmz", element_ids=["CMP-042"])
    dmz = se.call(SEC, "define_trust_boundary", project_id="shop", name="DMZ", zone="dmz", element_ids=[ids["gateway"]])
    core = se.call(SEC, "define_trust_boundary", project_id="shop", name="Core", zone="internal",
                   element_ids=[ids["orders"], ids["db"], ids["gateway"]])  # fmt: skip
    se.call(SEC, "define_trust_boundary", project_id="shop", name="DMZ", zone="dmz", element_ids=[ids["gateway"]],
            boundary_id="TB-001")  # fmt: skip
    generated = se.call(SEC, "generate_stride_threats", project_id="shop", categories=None)
    rerun = se.call(SEC, "generate_stride_threats", project_id="shop")
    spoofing = se.call(
        SEC, "list_threats", project_id="shop", stride="spoofing", severity=None, state=None, boundary_id=None
    )
    dmz_threats = se.call(SEC, "list_threats", project_id="shop", boundary_id="TB-001")
    stored = se.document_json(f"{P}/sec/sec.json")

    assert "no architecture to import" in empty.message
    assert imported["added"] == ["CMP-001", "CMP-002", "CMP-003", "CMP-004", "DEP-001", "DEP-002", "DEP-003"]
    assert again["added"] == [] and len(again["unchanged"]) == 7
    assert "Unknown DFD elements CMP-042" in unknown.message
    assert dmz["crossing_flows"] == [
        {"flow_id": "DEP-001", "source": "CMP-001", "target": "CMP-002", "boundaries": ["TB-001"]},
        {"flow_id": "DEP-002", "source": "CMP-002", "target": "CMP-003", "boundaries": ["TB-001"]},
    ]
    assert core["warnings"] == ["CMP-002 moved from TB-001"]
    assert {item["flow_id"] for item in core["crossing_flows"]} == {"DEP-001"}
    assert len(generated["threat_ids"]) > 20 and generated["threat_ids"][0] == "THR-001"
    assert (
        generated["gate"]["verdict"] == "fail"
        and rerun["threat_ids"] == []
        and rerun["already_present"] == len(generated["threat_ids"])
    )
    assert set(generated["by_stride"]) == {
        "spoofing", "tampering", "repudiation", "information_disclosure", "denial_of_service", "elevation_of_privilege",
    }  # fmt: skip
    assert {item["stride"] for item in spoofing["threats"]} == {"spoofing"}
    assert all(item["target_id"] in {ids["gateway"], "DEP-001", "DEP-002"} for item in dmz_threats["threats"])
    assert {(item["rule_id"], item["target_id"]) for item in stored["threats"]} >= {
        ("PRC-01", ids["gateway"]),
        ("FLW-01", "DEP-002"),
        ("EXT-02", ids["browser"]),
        ("DST-05", ids["db"]),
    }
    assert stored["gates"]["mitigation_coverage"]["verdict"] == "fail"

    # The architecture changes: a renamed component, a removed one; threats on it become stale.
    se.call(ARCH, "remove_component", project_id="shop", component_id=ids["db"])
    se.call(ARCH, "add_component", project_id="shop", name="Cache", kind="cache")
    synced = se.call(SEC, "import_dfd_from_arch", project_id="shop")
    listed = se.call(SEC, "list_threats", project_id="shop")

    assert synced["removed"] == ["CMP-004", "DEP-003"] and synced["added"] == ["CMP-005"]
    assert synced["stale_threats"] and set(synced["stale_threats"]) == set(listed["stale_threats"])
    assert all(item.startswith("THR-") for item in synced["stale_threats"])


def test_cvss_scoring_tool_and_custom_threats(se: SeHost) -> None:
    ids = shop_architecture(se)
    se.call(SEC, "import_dfd_from_arch", project_id="shop")
    by_vector = se.call(SEC, "score_cvss", vector="CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N")
    by_metrics = se.call(SEC, "score_cvss", attack_vector="N", attack_complexity="L", privileges_required="L",
                         user_interaction="N", scope="C", confidentiality="H", integrity="H", availability="H",
                         vector=None)  # fmt: skip
    partial = fails(se, SEC, "score_cvss", attack_vector="N")
    both = fails(se, SEC, "score_cvss", vector="CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", scope="U")
    bad = fails(se, SEC, "score_cvss", vector="CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H")
    enum = fails(se, SEC, "score_cvss", attack_vector="X")
    manual = se.call(SEC, "add_threat", project_id="shop", title="Coupon abuse", stride="tampering",
                     target_kind="element", target_id=ids["orders"], cvss_vector=None)  # fmt: skip
    endpoint = se.call(SEC, "add_threat", project_id="shop", title="Order enumeration", stride="information_disclosure",
                       target_kind="endpoint", target_id="orders:GET /orders/{orderId}",
                       cvss_vector="CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:U/C:H/I:N/A:N")  # fmt: skip
    malformed = fails(se, SEC, "add_threat", project_id="shop", title="x", stride="spoofing", target_kind="endpoint",
                      target_id="GET /orders")  # fmt: skip
    no_flow = fails(se, SEC, "add_threat", project_id="shop", title="x", stride="spoofing", target_kind="flow",
                    target_id="DEP-042")  # fmt: skip
    reassessed = se.call(SEC, "add_threat", project_id="shop", title="Coupon abuse", stride="tampering",
                         target_kind="element", target_id=ids["orders"], threat_id=manual["threat_id"],
                         cvss_vector="CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:U/C:N/I:H/A:N")  # fmt: skip

    assert (by_vector["base_score"], by_vector["severity"]) == (6.1, "medium")
    assert by_metrics["base_score"] == 9.9 and by_metrics["vector"] == "CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:C/C:H/I:H/A:H"
    assert "missing AC, PR, UI, S, C, I, A" in partial.message and "not both" in both.message
    assert "lacks the base metrics A" in bad.message
    assert enum.code == "INVALID_REQUEST"  # the host rejects the value before the server sees it
    assert manual["threat_id"] == "THR-001" and manual["gate"]["verdict"] == "fail"
    assert "unassessed and blocks the security gate" in manual["warnings"][0]
    assert endpoint["threat"]["cvss_score"] == 6.5 and endpoint["warnings"] == [
        "orders:GET /orders/{orderId} is not an operation of the project's API specs"
    ]
    assert (
        "looks like 'orders:POST /orders'" in malformed.message
        and "Data flow DEP-042 does not exist" in no_flow.message
    )
    assert reassessed["threat"]["cvss_score"] == 6.5 and reassessed["threat"]["version"] == 2
    assert reassessed["gate"]["verdict"] == "pass"  # nothing unassessed, nothing High or Critical


def test_mitigations_gate_scan_report_and_deletion(se: SeHost) -> None:
    ids = shop_architecture(se)
    se.call(API, "init_api_spec", project_id="shop", spec_name="orders", title="Orders", version="1.0.0", auth="none",
            servers=["http://shop.example"])  # fmt: skip
    se.call(API, "add_endpoint", project_id="shop", spec_name="orders", method="post", path="/orders",
            operation_id="createOrder", summary="Create",
            request_body={"json_schema": {"type": "object", "properties": {"email": {"type": "string"}}}},
            responses=[{"status": "201", "description": "ok"}], public=True)  # fmt: skip
    se.call(SEC, "import_dfd_from_arch", project_id="shop")
    se.call(SEC, "add_threat", project_id="shop", title="Gateway spoofing", stride="spoofing", target_kind="element",
            target_id=ids["gateway"], cvss_vector="CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:N")  # fmt: skip
    se.call(SEC, "add_threat", project_id="shop", title="DB flood", stride="denial_of_service", target_kind="element",
            target_id=ids["db"], cvss_vector="CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:H")  # fmt: skip
    se.call(SEC, "add_threat", project_id="shop", title="Verbose errors", stride="information_disclosure",
            target_kind="element", target_id=ids["orders"], cvss_vector="CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:L/I:N/A:N")  # fmt: skip
    blocked = se.call(SEC, "evaluate_security_gate", project_id="shop")
    no_rationale = fails(se, SEC, "add_mitigation", project_id="shop", threat_ids=["THR-002"], title="Accept",
                         owner="CISO", status="accepted_risk")  # fmt: skip
    no_threat = fails(se, SEC, "add_mitigation", project_id="shop", threat_ids=["THR-009"], title="x", owner="y")
    mtls = se.call(SEC, "add_mitigation", project_id="shop", threat_ids=["THR-001"], title="mTLS at the gateway",
                   owner="Platform team", verification="pen test", requirement_id="REQ-001")  # fmt: skip
    still = se.call(SEC, "evaluate_security_gate", project_id="shop")
    no_evidence = fails(se, SEC, "update_mitigation_status", project_id="shop", mitigation_id="MIT-001", status="verified",
                        note="done")  # fmt: skip
    implemented = se.call(SEC, "update_mitigation_status", project_id="shop", mitigation_id="MIT-001",
                          status="implemented", note="Deployed 2026-12-01", evidence=None, rationale=None)  # fmt: skip
    accepted = se.call(SEC, "add_mitigation", project_id="shop", threat_ids=["THR-002"], title="CDN DDoS shield",
                       owner="CISO", status="accepted_risk", rationale="Covered by the CDN; accepted by the CISO")  # fmt: skip
    unmitigated = se.call(SEC, "list_threats", project_id="shop", unmitigated_only=True)
    scan = se.call(SEC, "scan_api_privacy_and_auth", project_id="shop", spec_name=None)
    no_spec = fails(se, SEC, "scan_api_privacy_and_auth", project_id="shop", spec_name="billing")
    report = se.call(SEC, "export_threat_model_report", project_id="shop")
    text = se.read_document(f"{P}/sec/threat-model.md")
    deleted = se.call(SEC, "delete_threat", project_id="shop", threat_id="THR-001")
    final = se.call(SEC, "evaluate_security_gate", project_id="shop")

    assert blocked["verdict"] == "fail" and [item.split(" ")[0] for item in blocked["blockers"]] == [
        "THR-001",
        "THR-002",
    ]
    assert blocked["published_gate"]["verdict"] == "fail"
    assert (
        "accepted_risk needs a rationale" in no_rationale.message
        and "Threat THR-009 does not exist" in no_threat.message
    )
    assert mtls["mitigation"]["trace"][0]["target"] == "REQ-001" and mtls["gate"]["verdict"] == "fail"
    assert still["by_state"]["planned"] == 1 and still["coverage_percent"] == 0.0
    assert "verified needs evidence" in no_evidence.message
    assert implemented["threat_states"] == {"THR-001": "mitigated"}
    assert implemented["mitigation"]["history"][0]["from_status"] == "planned"
    assert accepted["gate"]["verdict"] == "pass" and accepted["gate"]["blockers"] == []
    assert unmitigated["threat_ids"] == ["THR-003"]
    assert {item["rule_id"] for item in scan["findings"]} == {"AUTH-001", "AUTH-002", "AUTH-003", "RATE-001", "TLS-001"}
    assert scan["specs"] == ["orders"] and scan["sensitive_fields"][0]["field"] == "$.email"
    assert "API spec 'billing' does not exist" in no_spec.message
    assert report["path"] == f"{P}/sec/threat-model.md" and report["verdict"] == "pass"
    assert "| THR-001 Gateway spoofing | spoofing | Gateway | 9.1 | critical | mitigated |" in text
    assert "Coverage of High/Critical threats: 100.0%" in text
    assert deleted["unlinked_mitigations"] == ["MIT-001"] and deleted["orphaned_mitigations"] == ["MIT-001"]
    assert final["verdict"] == "pass" and final["threats"] == 2
