"""The deterministic analyses of the three Design-phase SE AINAs (architecture, API contracts, security), without a host."""

from __future__ import annotations

import copy
from typing import Any

import pytest

from unibot_plugins.se_api import logic as api
from unibot_plugins.se_arch import logic as arch
from unibot_plugins.se_arch.models import (
    Component,
    Criterion,
    Dependency,
    LayerRules,
    LayerTransition,
    OptionScore,
    QualityAttribute,
    Refinement,
    Scenario,
)
from unibot_plugins.se_sec import logic as sec
from unibot_plugins.se_sec.models import (
    DataFlow,
    DfdElement,
    Mitigation,
    SecDoc,
    Threat,
    TrustBoundary,
)

# --- Architecture -------------------------------------------------------------------------------------------------


def _components(*specs: tuple[str, str] | tuple[str, str, str]) -> list[Component]:
    return [
        Component(id=f"CMP-{index:03d}", name=spec[0], kind=spec[1], layer=spec[2] if len(spec) > 2 else "")  # type: ignore[arg-type]
        for index, spec in enumerate(specs, start=1)
    ]


def _deps(*edges: tuple[int, int], mode: str = "sync") -> list[Dependency]:
    return [
        Dependency(id=f"DEP-{index:03d}", source=f"CMP-{source:03d}", target=f"CMP-{target:03d}", mode=mode)  # type: ignore[arg-type]
        for index, (source, target) in enumerate(edges, start=1)
    ]


def test_tarjan_finds_every_cycle_and_no_topological_order() -> None:
    components = _components(*((name, "service") for name in "ABCDEF"))
    # A -> B -> C -> A is one cycle; D <-> E another; C -> D joins them; F stands alone.
    dependencies = _deps((1, 2), (2, 3), (3, 1), (3, 4), (4, 5), (5, 4))

    analysis = arch.analyze(components, dependencies)
    sccs = arch.strongly_connected({"x": {"y"}, "y": {"x"}, "z": {"z"}, "w": set()})

    assert [cycle["component_ids"] for cycle in analysis["cycles"]] == [
        ["CMP-001", "CMP-002", "CMP-003"],
        ["CMP-004", "CMP-005"],
    ]
    assert analysis["cycles"][0]["names"] == ["A", "B", "C"]
    assert analysis["acyclic"] is False and analysis["topological_order"] is None
    assert analysis["orphans"] == ["CMP-006"]
    assert sorted(sccs) == [["w"], ["x", "y"], ["z"]]  # a self-loop is its own strongly connected component


def test_instability_stable_dependencies_and_topological_order() -> None:
    # P -> X, Q -> X, X -> Y, R -> Y, Y -> Z1, Y -> Z2: X (I = 1/3) depends on the less stable Y (I = 2/3).
    components = _components(("P", "ui"), ("Q", "ui"), ("X", "service"), ("Y", "service"), ("Z1", "datastore"),
                             ("Z2", "queue"), ("R", "worker"))  # fmt: skip
    dependencies = _deps((1, 3), (2, 3), (3, 4), (7, 4), (4, 5), (4, 6))

    analysis = arch.analyze(components, dependencies, god_degree=4)
    metrics = {row["component_id"]: (row["fan_in"], row["fan_out"], row["instability"]) for row in analysis["metrics"]}

    assert metrics == {
        "CMP-001": (0, 1, 1.0),
        "CMP-002": (0, 1, 1.0),
        "CMP-003": (2, 1, 0.333),
        "CMP-004": (2, 2, 0.5),
        "CMP-005": (1, 0, 0.0),
        "CMP-006": (1, 0, 0.0),
        "CMP-007": (0, 1, 1.0),
    }
    assert [
        (row["dependency_id"], row["source_instability"], row["target_instability"])
        for row in analysis["sdp_violations"]
    ] == [("DEP-003", 0.333, 0.5)]
    assert analysis["acyclic"] and analysis["topological_order"] == [
        "CMP-001", "CMP-002", "CMP-003", "CMP-007", "CMP-004", "CMP-005", "CMP-006",
    ]  # fmt: skip
    assert analysis["build_order"][0] == "CMP-006"
    assert analysis["god_components"] == ["CMP-004"]  # 4 neighbours at god_degree=4
    assert arch.instability(0, 0) is None and arch.instability(1, 3) == 0.75


def test_layer_rules_report_the_exact_violating_edges() -> None:
    components = _components(
        ("Web", "ui", "presentation"),
        ("Orders", "service", "application"),
        ("Model", "service", "domain"),
        ("Repo", "datastore", "infrastructure"),
        ("Legacy", "external"),
        ("Pricing", "service", "domain"),
    )
    dependencies = _deps((1, 2), (2, 4), (3, 2), (2, 5), (1, 4), (3, 6))
    relaxed = arch.check_layers(components, dependencies, arch.default_rules())
    strict = arch.check_layers(
        components,
        dependencies,
        LayerRules(
            layers=["presentation", "application", "domain", "infrastructure"],
            mode="strict",
            allow_same_layer=False,
            allowed_transitions=[LayerTransition(source_layer="presentation", target_layer="infrastructure")],
        ),
    )

    assert [(item["dependency_id"], item["rule"]) for item in relaxed["violations"]] == [
        ("DEP-003", "upward_dependency")
    ]
    assert relaxed["violations"][0]["message"] == (
        "DEP-003 Model -> Orders: domain may not depend on the higher layer application"
    )
    assert relaxed["unchecked_dependencies"] == ["DEP-004"] and relaxed["unlayered_components"] == ["CMP-005"]
    assert relaxed["checked"] == 5 and relaxed["conforms"] is False
    # DEP-002 skips the domain layer; DEP-005 skips too but is an allowed exception; DEP-006 stays inside domain.
    assert [(item["dependency_id"], item["rule"]) for item in strict["violations"]] == [
        ("DEP-002", "skips_layer"),
        ("DEP-003", "upward_dependency"),
        ("DEP-006", "same_layer"),
    ]


def test_decision_matrix_weights_and_sensitivity_flip() -> None:
    criteria = [Criterion(name="cost", weight=1), Criterion(name="performance", weight=1)]
    close = arch.decision_matrix(
        criteria,
        [OptionScore(name="Kafka", scores={"cost": 8, "performance": 5}),
         OptionScore(name="RabbitMQ", scores={"cost": 5, "performance": 7.9})],
    )  # fmt: skip
    clear = arch.decision_matrix(
        [Criterion(name="cost", weight=3), Criterion(name="performance", weight=1)],
        [OptionScore(name="A", scores={"cost": 9, "performance": 9}),
         OptionScore(name="B", scores={"cost": 5, "performance": 5})],
    )  # fmt: skip

    assert [(option.name, option.total, option.rank) for option in close["options"]] == [
        ("Kafka", 6.5, 1),
        ("RabbitMQ", 6.45, 2),
    ]
    assert close["winner"] == "Kafka" and close["margin"] == 0.05
    # -10% on cost: weights 0.4737 / 0.5263 -> Kafka 6.4211, RabbitMQ 6.5263: the winner flips.
    assert [(case.criterion, case.change_percent, case.winner, case.flips) for case in close["sensitivity"]] == [
        ("cost", -10, "RabbitMQ", True),
        ("cost", 10, "Kafka", False),
        ("performance", -10, "Kafka", False),
        ("performance", 10, "RabbitMQ", True),
    ]
    assert close["robust"] is False
    assert clear["robust"] is True and clear["normalized_weights"] == {"cost": 0.75, "performance": 0.25}
    assert clear["margin"] == 4.0


def test_utility_tree_ranks_scenarios_and_marks_drivers() -> None:
    def scenario(item_id: str, importance: str, difficulty: str) -> Scenario:
        return Scenario(id=item_id, scenario=item_id, importance=importance, difficulty=difficulty)  # type: ignore[arg-type]

    tree = [
        QualityAttribute(
            attribute="performance",
            refinements=[Refinement(refinement="latency", scenarios=[scenario("QAS-001", "M", "M"), scenario("QAS-002", "H", "M")])],
        ),
        QualityAttribute(
            attribute="availability",
            refinements=[Refinement(refinement="failover", scenarios=[scenario("QAS-003", "H", "H"), scenario("QAS-004", "M", "H"), scenario("QAS-005", "L", "H")])],
        ),
    ]  # fmt: skip

    ranked = arch.ranked_scenarios(tree)

    assert [(row["scenario_id"], row["priority"], row["driver"]) for row in ranked] == [
        ("QAS-003", "(H,H)", True),
        ("QAS-002", "(H,M)", True),
        ("QAS-004", "(M,H)", True),
        ("QAS-001", "(M,M)", False),
        ("QAS-005", "(L,H)", False),
    ]


def test_mermaid_diagrams_are_deterministic() -> None:
    components = _components(
        ("Web app", "ui"), ("Orders", "service"), ("Orders DB", "datastore"), ("Payments", "external")
    )
    components[1].tech_stack = ["Python", "FastAPI"]
    components[1].layer = "application"
    dependencies = _deps((1, 2), (2, 3), (2, 4))
    dependencies[0].protocol, dependencies[1].protocol = "https", "sql"
    dependencies[1].data_flow = "orders"
    dependencies[2].mode = "async"

    container = arch.render_mermaid(components, dependencies, view="container", notation="c4", system_name='Web "shop"')
    flowchart = arch.render_mermaid(
        components, dependencies, view="container", notation="flowchart", system_name="Shop"
    )
    context = arch.render_mermaid(components, dependencies, view="context", notation="c4", system_name="Shop")

    assert container == (
        "C4Container\n"
        "    title Container view of Web 'shop'\n"
        "    System_Boundary(system, \"Web 'shop'\") {\n"
        '        Container(CMP_001, "Web app", "ui", "")\n'
        '        Container(CMP_002, "Orders", "Python, FastAPI", "")\n'
        '        ContainerDb(CMP_003, "Orders DB", "datastore", "")\n'
        "    }\n"
        '    System_Ext(CMP_004, "Payments", "")\n'
        '    Rel(CMP_001, CMP_002, "https", "https")\n'
        '    Rel(CMP_002, CMP_003, "orders", "sql")\n'
        '    Rel(CMP_002, CMP_004, "async", "async")\n'
    )
    assert flowchart == (
        "flowchart LR\n"
        '    CMP_001(["Web app"])\n'
        '    CMP_003[("Orders DB")]\n'
        '    CMP_004{{"Payments"}}\n'
        '    subgraph layer_application["application"]\n'
        '        CMP_002["Orders"]\n'
        "    end\n"
        '    CMP_001 -->|"https"| CMP_002\n'
        '    CMP_002 -->|"orders"| CMP_003\n'
        '    CMP_002 -.->|"async"| CMP_004\n'
    )
    assert context == (
        "C4Context\n"
        "    title System context of Shop\n"
        '    System(system, "Shop", "3 internal component(s)")\n'
        '    System_Ext(CMP_004, "Payments", "")\n'
        '    Rel(system, CMP_004, "async")\n'
    )
    assert (
        arch.render_mermaid(components, dependencies, view="container", notation="c4", system_name='Web "shop"')
        == container
    )


# --- API contracts ------------------------------------------------------------------------------------------------

PROBLEM = {
    "description": "error",
    "content": {"application/problem+json": {"schema": {"$ref": "#/components/schemas/Problem"}}},
}


def _good() -> dict[str, Any]:
    return {
        "openapi": "3.1.0",
        "info": {"title": "Orders", "version": "1.0.0"},
        "servers": [{"url": "/api/v1"}],
        "security": [{"bearerAuth": []}],
        "paths": {
            "/orders": {
                "get": {
                    "operationId": "listOrders",
                    "summary": "List orders",
                    "tags": ["orders"],
                    "parameters": [{"name": "limit", "in": "query", "schema": {"type": "integer"}}],
                    "responses": {
                        "200": {"description": "ok", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/OrderPage"}}}},
                        "400": PROBLEM,
                        "default": PROBLEM,
                    },
                    "x-trace": ["REQ-001"],
                },
                "post": {
                    "operationId": "createOrder",
                    "summary": "Create an order",
                    "tags": ["orders"],
                    "requestBody": {"required": True, "content": {"application/json": {"schema": {"$ref": "#/components/schemas/NewOrder"}}}},
                    "responses": {
                        "201": {"description": "created", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Order"}}}},
                        "400": PROBLEM,
                        "500": PROBLEM,
                    },
                    "x-trace": ["REQ-001"],
                },
            },
            "/orders/{orderId}": {
                "get": {
                    "operationId": "getOrder",
                    "summary": "Read an order",
                    "tags": ["orders"],
                    "parameters": [{"name": "orderId", "in": "path", "required": True, "schema": {"type": "string"}}],
                    "responses": {
                        "200": {"description": "ok", "content": {"application/json": {"schema": {"$ref": "#/components/schemas/Order"}}}},
                        "404": PROBLEM,
                        "500": PROBLEM,
                    },
                    "x-trace": ["REQ-002"],
                }
            },
        },
        "components": {
            "schemas": {
                "NewOrder": {
                    "description": "A new order",
                    "type": "object",
                    "required": ["sku", "qty"],
                    "properties": {"sku": {"type": "string"}, "qty": {"type": "integer", "minimum": 1}, "note": {"type": "string"}},
                },
                "Order": {
                    "description": "An order",
                    "type": "object",
                    "required": ["id", "status", "total"],
                    "properties": {
                        "id": {"type": "string"},
                        "status": {"type": "string", "enum": ["open", "paid"]},
                        "total": {"type": "number"},
                        "email": {"type": "string", "format": "email"},
                    },
                    "examples": [{"id": "o-1", "status": "open", "total": 9.5}],
                },
                "OrderPage": {
                    "description": "A page of orders",
                    "type": "object",
                    "properties": {"items": {"type": "array", "items": {"$ref": "#/components/schemas/Order"}}},
                },
                "Problem": {"description": "RFC 9457 problem", "type": "object", "properties": {"title": {"type": "string"}}},
            },
            "securitySchemes": {"bearerAuth": {"type": "http", "scheme": "bearer"}},
        },
    }  # fmt: skip


BAD: dict[str, Any] = {
    "openapi": "3.0.3",
    "info": {"title": "Bad", "version": "1"},
    "paths": {
        "/getOrders/": {
            "get": {
                "operationId": "List_Orders",
                "requestBody": {"content": {"application/json": {"schema": {"type": "object"}}}},
                "responses": {
                    "200": {
                        "description": "ok",
                        "content": {"application/json": {"schema": {"type": "array", "items": {"$ref": "#/components/schemas/Missing"}}}},
                    }
                },
            }
        },
        "/order/{id}": {
            "get": {
                "operationId": "getOrder",
                "summary": "Read",
                "tags": ["orders"],
                "security": [{"apiKey": []}],
                "responses": {"404": {"description": "not found"}},
                "x-trace": ["REQ-001"],
                "deprecated": True,
            },
            "post": {
                "operationId": "getOrder",
                "summary": "Duplicate id",
                "security": [],
                "responses": {"201": {"description": "created"}},
            },
        },
    },
    "components": {"schemas": {"order_item": {"type": 5}}},
}  # fmt: skip


def test_a_clean_contract_has_no_lint_findings() -> None:
    assert api.lint(_good()) == []


def test_every_lint_rule_fires_on_a_bad_contract_with_its_location() -> None:
    findings = api.lint(BAD)
    by_rule = {item["rule_id"] for item in findings}

    assert len(api.RULES) == 28
    assert by_rule == set(api.RULES)
    assert [item["severity"] for item in findings] == sorted(
        (item["severity"] for item in findings), key=["error", "warning", "info"].index
    )
    duplicate = next(item for item in findings if item["rule_id"] == "OAS-003")
    assert duplicate["endpoint"] == "POST /order/{id}" and "also used by GET /order/{id}" in duplicate["message"]
    assert next(item for item in findings if item["rule_id"] == "PATH-003")["message"].endswith("the verb 'get'")
    assert {item["location"] for item in findings if item["rule_id"] == "OAS-002"} == {
        "#/paths/~1getOrders~1/get/responses/200/content/application~1json/schema/items"
    }
    assert api.lint_summary(findings)["error"] == sum(1 for item in findings if item["severity"] == "error")


def test_examples_are_validated_with_exact_json_paths() -> None:
    document = _good()
    responses = document["paths"]["/orders/{orderId}"]["get"]["responses"]
    responses["200"]["content"]["application/json"]["examples"] = {
        "paid": {"value": {"id": "o-2", "status": "paid", "total": 12}},
        "broken": {"value": {"id": 7, "status": "lost", "email": "not-an-email"}},
    }
    document["paths"]["/orders"]["post"]["requestBody"]["content"]["application/json"]["example"] = {
        "sku": "a",
        "qty": 0,
    }
    document["paths"]["/orders"]["get"]["parameters"][0]["example"] = "ten"

    results = {item["location"]: item for item in api.validate_examples(document)}
    order = "#/paths/~1orders~1{orderId}/get/responses/200/content/application~1json"

    assert results["#/components/schemas/Order/examples/0"]["valid"] is True
    assert results[f"{order}/examples/paid"]["valid"] is True
    assert results[f"{order}/examples/broken"]["errors"] == [
        {"path": "$", "message": "'total' is a required property", "keyword": "required"},
        {"path": "$.email", "message": "'not-an-email' is not a 'email'", "keyword": "format"},
        {"path": "$.id", "message": "7 is not of type 'string'", "keyword": "type"},
        {"path": "$.status", "message": "'lost' is not one of ['open', 'paid']", "keyword": "enum"},
    ]
    assert results["#/paths/~1orders/post/requestBody/content/application~1json/example"]["errors"] == [
        {"path": "$.qty", "message": "0 is less than the minimum of 1", "keyword": "minimum"}
    ]
    assert results["#/paths/~1orders/get/parameters/0/example"]["errors"][0]["keyword"] == "type"
    assert [item["location"] for item in api.validate_examples(document, "GET /orders")] == [
        "#/paths/~1orders/get/parameters/0/example"
    ]


def test_breaking_changes_additions_and_patches() -> None:
    old = _good()
    new = copy.deepcopy(old)
    schemas = new["components"]["schemas"]
    del new["paths"]["/orders/{orderId}"]  # removed operation
    new["paths"]["/orders"]["get"]["parameters"].append(
        {"name": "region", "in": "query", "required": True, "schema": {"type": "string"}}
    )
    schemas["NewOrder"]["required"].append("note")  # optional -> required request field
    schemas["NewOrder"]["properties"]["coupon"] = {"type": "string"}  # optional request field
    del schemas["Order"]["properties"]["total"]  # response field removed
    schemas["Order"]["required"].remove("total")
    schemas["Order"]["properties"]["status"]["enum"] = ["open", "paid", "refunded"]  # widened response enum
    schemas["Order"]["properties"]["currency"] = {"type": "string"}  # response field added
    schemas["Order"]["description"] = "An order of the shop"  # patch
    post = new["paths"]["/orders"]["post"]
    post["responses"]["200"] = post["responses"].pop("201")  # status code changed
    new["paths"]["/refunds"] = {"post": copy.deepcopy(post)}  # new operation
    new["paths"]["/refunds"]["post"]["operationId"] = "createRefund"

    diff = api.diff_specs(old, new)

    assert [(item["change"], item["location"]) for item in diff["breaking"]] == [
        ("operation_removed", "GET /orders/{orderId}"),
        ("required_parameter_added", "GET /orders query region"),
        ("response_field_removed", "GET /orders response 200 body.items[].total"),
        ("enum_widened", "GET /orders response 200 body.items[].status"),
        ("request_field_became_required", "POST /orders request body.note"),
        ("response_status_removed", "POST /orders response 201"),
    ]
    assert [(item["change"], item["location"]) for item in diff["additions"]] == [
        ("operation_added", "POST /refunds"),
        ("response_field_added", "GET /orders response 200 body.items[].currency"),
        ("optional_request_field_added", "POST /orders request body.coupon"),
        ("response_status_added", "POST /orders response 200"),
    ]
    assert [item["change"] for item in diff["patches"]] == ["description_changed"]
    assert diff["bump"] == "major"


def test_compatible_changes_bump_minor_or_patch() -> None:
    old = _good()
    added = copy.deepcopy(old)
    added["components"]["schemas"]["Order"]["properties"]["currency"] = {"type": "string"}
    added["paths"]["/orders"]["get"]["parameters"].append(
        {"name": "offset", "in": "query", "schema": {"type": "integer"}}
    )
    added["paths"]["/orders"]["post"]["deprecated"] = True
    narrowed = copy.deepcopy(old)
    narrowed["components"]["schemas"]["NewOrder"]["properties"]["qty"]["type"] = [
        "integer",
        "string",
    ]  # widened request
    narrowed["components"]["schemas"]["Order"]["properties"]["status"]["enum"] = ["open"]  # narrowed response
    documented = copy.deepcopy(old)
    documented["paths"]["/orders"]["get"]["summary"] = "List the orders"

    assert api.diff_specs(old, added)["bump"] == "minor"
    # The shared Order schema gains a field in every operation that returns it.
    assert [(item["change"], item["location"]) for item in api.diff_specs(old, added)["additions"]] == [
        ("optional_parameter_added", "GET /orders query offset"),
        ("response_field_added", "GET /orders response 200 body.items[].currency"),
        ("response_field_added", "GET /orders/{orderId} response 200 body.currency"),
        ("operation_deprecated", "POST /orders"),
        ("response_field_added", "POST /orders response 201 body.currency"),
    ]
    assert api.diff_specs(old, narrowed)["breaking"] == []
    assert [item["change"] for item in api.diff_specs(old, narrowed)["additions"]] == ["type_changed"]
    assert api.diff_specs(old, documented)["bump"] == "patch"
    assert api.diff_specs(old, copy.deepcopy(old)) == {"breaking": [], "additions": [], "patches": [], "bump": "none"}


def test_semver_helpers_and_canonical_digest() -> None:
    shuffled = _good()
    shuffled["paths"] = dict(reversed(list(shuffled["paths"].items())))
    shuffled["paths"]["/orders"] = {
        "post": shuffled["paths"]["/orders"]["post"],
        "get": shuffled["paths"]["/orders"]["get"],
    }

    assert api.bump("1.4.2", "major") == "2.0.0" and api.bump("1.4.2", "minor") == "1.5.0"
    assert api.bump("1.4.2", "patch") == "1.4.3" and api.bump("1.4.2", "none") == "1.4.2"
    assert api.bump_level("1.4.2", "2.0.0") == "major" and api.bump_level("1.4.2", "1.4.3") == "patch"
    assert (
        api.bump_level("1.4.2", "1.4.2") == "none" and api.covers("major", "minor") and not api.covers("patch", "minor")
    )
    assert api.version_key("1.0.0-rc.1") < api.version_key("1.0.0")
    with pytest.raises(ValueError, match="not a semantic version"):
        api.parse_version("1.0")
    assert list(api.canonical(shuffled)["paths"]) == ["/orders", "/orders/{orderId}"]
    assert list(api.canonical(shuffled)["paths"]["/orders"]) == ["get", "post"]
    assert api.digest(api.canonical(shuffled)) == api.digest(api.canonical(_good()))


# --- Security -----------------------------------------------------------------------------------------------------

# Official CVSS v3.1 base scores (FIRST specification examples and NVD reference vectors).
CVSS_REFERENCE = [
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", 9.8, "critical"),  # CVE-2014-6271 Shellshock
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:N/A:N", 7.5, "high"),  # CVE-2014-0160 Heartbleed
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:R/S:C/C:L/I:L/A:N", 6.1, "medium"),  # CVE-2013-1937 reflected XSS
    ("CVSS:3.1/AV:L/AC:L/PR:N/UI:R/S:U/C:H/I:H/A:H", 7.8, "high"),  # CVE-2009-0658 PDF overflow
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:C/C:H/I:H/A:H", 10.0, "critical"),
    ("CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:C/C:H/I:H/A:H", 9.9, "critical"),  # PR:L weighs 0.68 with S:C
    ("CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H", 8.8, "high"),
    ("CVSS:3.1/AV:N/AC:L/PR:L/UI:N/S:C/C:L/I:L/A:N", 6.4, "medium"),  # stored XSS
    ("CVSS:3.1/AV:N/AC:H/PR:N/UI:N/S:U/C:H/I:N/A:N", 5.9, "medium"),
    ("CVSS:3.1/AV:P/AC:L/PR:N/UI:N/S:U/C:H/I:N/A:N", 4.6, "medium"),
    ("CVSS:3.1/AV:L/AC:L/PR:L/UI:N/S:U/C:H/I:H/A:H", 7.8, "high"),
    ("CVSS:3.1/AV:N/AC:H/PR:N/UI:N/S:U/C:N/I:L/A:N", 3.7, "low"),
    ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:N/I:N/A:N", 0.0, "none"),
]


@pytest.mark.parametrize(("vector", "score", "level"), CVSS_REFERENCE)
def test_cvss_base_scores_match_the_reference_vectors(vector: str, score: float, level: str) -> None:
    scored = sec.score_vector(vector)

    assert (scored["base_score"], scored["severity"], scored["vector"]) == (score, level, vector)


def test_cvss_roundup_severity_bands_and_vector_checks() -> None:
    shuffled = sec.score_vector("CVSS:3.1/S:U/AV:N/AC:L/PR:N/UI:N/C:H/I:H/A:H")

    assert sec.roundup(4.02) == 4.1 and sec.roundup(4.0) == 4.0
    assert sec.roundup(3.9999999999) == 4.0 and sec.roundup(9.3) == 9.3  # no float artefacts
    assert [sec.severity(value) for value in (0, 0.1, 3.9, 4.0, 6.9, 7.0, 8.9, 9.0, 10.0)] == [
        "none", "low", "low", "medium", "medium", "high", "high", "critical", "critical",
    ]  # fmt: skip
    assert shuffled["vector"] == "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H" and shuffled["base_score"] == 9.8
    for vector, message in (
        ("CVSS:3.0/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", "must start with CVSS:3.1/"),
        ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H", "lacks the base metrics A"),
        ("CVSS:3.1/AV:N/AV:L/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", "appears twice"),
        ("CVSS:3.1/AV:X/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H", "AV:X is not a valid value"),
        ("CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H/E:P", "unknown base metric 'E'"),
    ):
        with pytest.raises(sec.CvssError, match=message):
            sec.score_vector(vector)


def test_the_stride_catalog_follows_stride_per_element() -> None:
    rules = sec.stride_rules()
    allowed = {
        "process": {"spoofing", "tampering", "repudiation", "information_disclosure", "denial_of_service", "elevation_of_privilege"},
        "data_store": {"tampering", "repudiation", "information_disclosure", "denial_of_service"},
        "external_entity": {"spoofing", "repudiation"},
        "flow": {"tampering", "information_disclosure", "denial_of_service"},
    }  # fmt: skip

    assert len(rules) == 38 and len({rule.id for rule in rules}) == 38
    assert all(rule.stride in allowed[rule.applies_to] for rule in rules)
    assert {rule.stride for rule in rules if rule.applies_to == "process"} == allowed["process"]
    assert all(sec.score_vector(rule.cvss_vector)["base_score"] > 0 for rule in rules)
    assert all(rule.title.isascii() and rule.control.isascii() for rule in rules)


def _dfd() -> SecDoc:
    """Internet user -> gateway -> orders service -> orders DB, orders -> payment provider (http), orders -> queue."""
    elements = [
        DfdElement(id="CMP-001", name="Browser", kind="external_entity", component_kind="external"),
        DfdElement(id="CMP-002", name="Gateway", kind="process", component_kind="gateway"),
        DfdElement(id="CMP-003", name="Orders", kind="process", component_kind="service"),
        DfdElement(id="CMP-004", name="Orders DB", kind="data_store", component_kind="datastore"),
        DfdElement(id="CMP-005", name="Payments", kind="external_entity", component_kind="external"),
        DfdElement(id="CMP-006", name="Events", kind="data_store", component_kind="queue"),
    ]
    flows = [
        DataFlow(
            id="DEP-001", source="CMP-001", target="CMP-002", protocol="https", data_classification="confidential"
        ),
        DataFlow(id="DEP-002", source="CMP-002", target="CMP-003", protocol="grpc"),
        DataFlow(id="DEP-003", source="CMP-003", target="CMP-004", protocol="sql", data_classification="restricted"),
        DataFlow(id="DEP-004", source="CMP-003", target="CMP-005", protocol="http", data_classification="confidential"),
        DataFlow(id="DEP-005", source="CMP-003", target="CMP-006", protocol="amqps", mode="async"),
    ]
    boundaries = [
        TrustBoundary(id="TB-001", name="DMZ", zone="dmz", element_ids=["CMP-002"]),
        TrustBoundary(id="TB-002", name="Core", zone="internal", element_ids=["CMP-003", "CMP-004", "CMP-006"]),
    ]
    return SecDoc(project_id="shop", elements=elements, flows=flows, boundaries=boundaries)


def test_trust_boundary_crossings_and_stride_generation() -> None:
    doc = _dfd()
    crossing = sec.mark_crossings(doc)
    found = {(rule.id, target.id) for rule, _kind, target in sec.candidate_threats(doc)}
    only_spoofing = {rule.stride for rule, _kind, _target in sec.candidate_threats(doc, {"spoofing"})}

    assert crossing == ["DEP-001", "DEP-002", "DEP-004"]
    assert next(flow for flow in doc.flows if flow.id == "DEP-002").boundaries == ["TB-001", "TB-002"]
    assert next(flow for flow in doc.flows if flow.id == "DEP-004").boundaries == ["TB-002"]
    assert {
        ("PRC-01", "CMP-002"),  # the gateway is reached across a boundary
        ("PRC-04", "CMP-002"),  # gateway-only rule
        ("PRC-11", "CMP-003"),  # orders writes to a data store
        ("DST-02", "CMP-004"),  # restricted data at rest
        ("DST-05", "CMP-004"),  # restricted records
        ("DST-07", "CMP-006"),  # queue
        ("EXT-01", "CMP-005"),
        ("EXT-02", "CMP-001"),  # the browser sends requests
        ("FLW-01", "DEP-004"),  # http
        ("FLW-04", "DEP-004"),  # confidential over http
        ("FLW-03", "DEP-001"),  # confidential data crossing a boundary
        ("FLW-09", "DEP-001"),  # untrusted data from an external entity
        ("FLW-06", "DEP-005"),  # async channel
    } <= found
    assert ("EXT-02", "CMP-005") not in found  # Payments never calls in
    assert ("DST-06", "CMP-004") not in found  # the database is not reachable across a boundary
    assert ("FLW-01", "DEP-005") not in found  # amqps is encrypted
    assert ("PRC-02", "CMP-003") not in found  # its inbound flow crosses a boundary
    assert only_spoofing == {"spoofing"}
    assert sec.mark_crossings(SecDoc(project_id="shop", elements=doc.elements, flows=doc.flows)) == []


def _threat(item_id: str, score: float | None) -> Threat:
    return Threat(
        id=item_id,
        title=item_id,
        stride="tampering",
        target_kind="element",
        target_id="CMP-001",
        cvss_score=score,
        severity=None if score is None else sec.severity(score),
    )


def test_mitigation_coverage_gate() -> None:
    empty = sec.coverage(SecDoc(project_id="shop"))
    doc = _dfd()
    no_threats = sec.coverage(doc)
    doc.threats = [_threat("THR-001", 9.1), _threat("THR-002", 7.5), _threat("THR-003", 5.3), _threat("THR-004", None)]
    failing = sec.coverage(doc)
    doc.mitigations = [
        Mitigation(id="MIT-001", title="mTLS", owner="Ana", threat_ids=["THR-001"], status="planned"),
        Mitigation(id="MIT-002", title="Rate limit", owner="Bo", threat_ids=["THR-002"], status="accepted_risk"),
    ]
    planned = sec.coverage(doc)
    doc.threats[3].cvss_score, doc.threats[3].severity = 4.3, "medium"
    doc.mitigations[0].status = "implemented"
    doc.mitigations[1].rationale = "Behind the CDN's DDoS protection; accepted by the CISO"
    passing = sec.coverage(doc)

    assert (empty["verdict"], no_threats["verdict"]) == ("incomplete", "incomplete")
    assert "import_dfd_from_arch" in empty["summary"] and "generate_stride_threats" in no_threats["summary"]
    assert failing["verdict"] == "fail" and [item.split(" ")[0] for item in failing["blockers"]] == [
        "THR-004",
        "THR-001",
        "THR-002",
    ]
    assert failing["coverage_percent"] == 0.0 and failing["high_or_critical"] == 2
    # A planned control does not count; an accepted risk counts only with a rationale (until then: planned).
    assert planned["by_state"] == {"planned": 2, "unassessed": 1, "unmitigated": 1}
    assert len(planned["blockers"]) == 3
    assert passing["verdict"] == "pass" and passing["coverage_percent"] == 100.0
    assert passing["by_state"] == {"accepted_risk": 1, "mitigated": 1, "unmitigated": 2}
    assert sec.gate_signal(passing).verdict == "pass"


def test_api_privacy_and_authentication_scan() -> None:
    document = _good()
    document["servers"] = [{"url": "http://api.shop.example"}, {"url": "http://localhost:8000"}]
    document["components"]["securitySchemes"] = {
        "key": {"type": "apiKey", "in": "query", "name": "api_key"},
        "basic": {"type": "http", "scheme": "basic"},
    }
    document["security"] = [{"key": []}]
    document["paths"]["/orders/{orderId}"]["get"]["security"] = []  # public GET returning the email
    get = document["paths"]["/orders"]["get"]
    get["parameters"] += [
        {"name": "access_token", "in": "query", "schema": {"type": "string"}},
        {"name": "customerEmail", "in": "query", "schema": {"type": "string"}},
    ]
    document["components"]["schemas"]["Order"]["properties"]["password_hash"] = {"type": "string"}
    document["paths"]["/auth/login"] = {
        "post": {
            "operationId": "login",
            "security": [],
            "requestBody": {"content": {"application/json": {"schema": {"type": "object", "properties": {"password": {"type": "string"}}}}}},
            "responses": {"200": {"description": "ok"}},
        }
    }  # fmt: skip

    findings, inventory = sec.scan_api("orders", document)
    rules = {(item["rule_id"], item.get("endpoint")) for item in findings}
    _, unsecured = sec.scan_api("open", {"openapi": "3.1.0", "paths": {}})

    assert rules == {
        ("PII-001", "orders:GET /orders"),
        ("PII-002", "orders:GET /orders"),
        ("PII-003", "orders:GET /orders/{orderId}"),
        ("PII-004", "orders:GET /orders"),
        ("PII-004", "orders:POST /orders"),
        ("PII-004", "orders:GET /orders/{orderId}"),
        ("AUTH-001", "orders:POST /auth/login"),
        ("AUTH-002", "orders:POST /auth/login"),
        ("AUTH-004", None),
        ("AUTH-005", None),
        ("RATE-001", "orders:GET /orders/{orderId}"),
        ("RATE-002", "orders:POST /auth/login"),
        ("TLS-001", None),
    }
    assert [item["severity"] for item in findings][:1] == ["high"]
    assert {
        "endpoint": "orders:GET /orders",
        "location": "query parameter",
        "field": "access_token",
        "class": "secret",
    } in inventory
    assert {
        "endpoint": "orders:GET /orders/{orderId}",
        "location": "response 200",
        "field": "$.email",
        "class": "pii",
    } in inventory
    assert {item["rule_id"] for item in sec.scan_api("open", {"openapi": "3.1.0", "paths": {}})[0]} == {"AUTH-003"}
    assert unsecured == []
    assert [sec.classify_field(name) for name in ("e-mail", "phoneNumber", "api_key", "shipping", "sku")] == [
        "pii", "pii", "secret", None, None,
    ]  # fmt: skip
