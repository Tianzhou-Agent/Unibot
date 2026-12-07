"""SE tool calls through the agent: activation, approvals and the pre-execution argument validator (unibot_agent)."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from tests.plugins.se.support import API, ARCH, CODE, DLV, PLAN, REQ, SEC, SERVERS, TEST, model_function, se_host
from tests.support.fake_llm import ScriptedLLM, assistant, call_first_tool
from tianzhou_agent_platform.aina.package.service import validate_arguments
from tianzhou_agent_platform.core.errors import PlatformError
from tianzhou_agent_platform.services.agent_integration.capabilities import function_name
from unibot_agent.errors import AgentError
from unibot_agent.schema import validate_schema, validate_value

LIST = model_function(REQ, "list_requirements")


def _tool_results(llm: ScriptedLLM) -> dict[str, Any]:
    return {
        message["tool_call_id"]: message["content"]
        for message in llm.calls[-1]["messages"]
        if message.get("role") == "tool"
    }


def test_the_agent_validates_se_tool_arguments_before_any_call_reaches_the_server(tmp_path: Path) -> None:
    llm = ScriptedLLM(
        [
            call_first_tool(prefix=function_name("aina", REQ), call_id="activate"),
            call_first_tool(
                prefix=model_function(REQ, "init_project"),
                arguments='{"project_id": "shop", "name": "Web shop", "goals": null, "stakeholders": null}',
                call_id="init",
            ),
            call_first_tool(
                prefix=LIST,
                arguments='{"project_id": "shop", "kind": null, "status": null, "priority": null, "search": null}',
                call_id="nulls",
            ),
            call_first_tool(prefix=LIST, arguments="{}", call_id="missing"),
            call_first_tool(prefix=LIST, arguments='{"project_id": "Web Shop"}', call_id="pattern"),
            call_first_tool(prefix=LIST, arguments='{"project_id": "shop", "kind": 5}', call_id="kind"),
            assistant("The project is ready and has no requirements yet."),
        ]
    )
    with se_host(tmp_path, llm) as se:
        first = se.client.post("/chat", json={"message": "Start a project called Web shop"}).json()
        confirmed = se.client.post(f"/approvals/{first['approval']['id']}/confirm", json={}).json()
        reached = [name for name, _ in se.mcp.calls]
        charter = se.document_json("se/shop/project.json")

    results = _tool_results(llm)
    assert first["status"] == "approval_required"  # a write tool asks once per conversation
    assert confirmed["status"] == "completed", confirmed
    assert json.loads(results["nulls"])["structuredContent"]["requirement_ids"] == []
    for call_id, message in (
        ("missing", "missing required fields: project_id"),
        ("pattern", "does not match the required pattern"),
        ("kind", "kind"),
    ):
        error = json.loads(results[call_id])["error"]
        assert error["code"] == "INVALID_REQUEST" and message in json.dumps(error), (call_id, error)
    assert reached == ["init_project", "list_requirements"]  # invalid arguments never reach the MCP server
    assert charter["name"] == "Web shop" and charter["goals"] == []


def _nullable_types(schema: dict[str, Any]) -> list[str] | None:
    """The non-null types of an ``anyOf`` that allows null (how the MCP SDK writes ``X | None``)."""
    options = schema.get("anyOf")
    if not isinstance(options, list) or {"type": "null"} not in options:
        return None
    types = [option.get("type") for option in options if option != {"type": "null"}]
    return types if all(isinstance(item, str) for item in types) else None


_SAMPLES: dict[str, Any] = {"string": "x", "integer": 1, "number": 0.5, "boolean": True, "array": [], "object": {}}
_WRONG: dict[str, Any] = {"string": 1, "integer": "1", "number": "1", "boolean": "yes", "array": "x", "object": "x"}


@pytest.mark.parametrize("aina_id", list(SERVERS))
def test_every_se_tool_schema_is_accepted_and_its_nullable_parameters_validate(tmp_path: Path, aina_id: str) -> None:
    """Each registered SE tool schema works with the agent validator, with nulls and with ``type`` lists.

    The MCP SDK writes ``str | None`` as ``anyOf``; other generators write ``"type": ["string", "null"]``. Both forms
    of every nullable SE parameter accept null and its type, and the list form rejects a wrong type.
    """
    with se_host(tmp_path) as se:
        tools = se.record(aina_id).manifest.runtime.tools

    checked = 0
    assert {tool.name for tool in tools} == set(
        json.loads((SERVERS[aina_id].PACKAGE_DIR / "aina.json").read_text("utf-8"))["tools"]["expose"]
    )
    for tool in tools:
        schema = tool.input_schema
        validate_schema(schema, label=tool.name)
        nulls = [name for name, child in schema.get("properties", {}).items() if _nullable_types(child)]
        for name in nulls:
            types = _nullable_types(schema["properties"][name])
            assert types is not None
            validate_value(None, schema["properties"][name], label=name)  # the schema as registered
            listed = {"type": [*types, "null"]}
            validate_value(None, listed, label=name)
            validate_value(_SAMPLES[types[0]], listed, label=name)
            with pytest.raises(AgentError, match=f"{name} must be of type {' or '.join(types)} or null"):
                validate_value(_WRONG[types[0]], listed, label=name)
            checked += 1
    assert checked >= 10


# Valid values of every required parameter of the Stage 3 tools, by parameter name.
_REQUIRED: dict[str, Any] = {
    "project_id": "shop",
    "name": "Orders",
    "kind": "service",
    "source": "CMP-001",
    "target": "CMP-002",
    "allocations": [{"requirement_id": "REQ-001", "component_ids": ["CMP-001"]}],
    "attributes": [
        {
            "attribute": "performance",
            "refinements": [
                {"refinement": "latency", "scenarios": [{"scenario": "s", "importance": "H", "difficulty": "M"}]}
            ],
        }
    ],
    "title": "Title",
    "criteria": [{"name": "cost", "weight": 1}],
    "options": [{"name": "A", "scores": {"cost": 1}}, {"name": "B", "scores": {"cost": 2}}],
    "context": "Context",
    "decision": "Decision",
    "adr_id": "ADR-001",
    "component_id": "CMP-001",
    "spec_name": "orders",
    "version": "1.0.0",
    "method": "get",
    "path": "/orders",
    "operation_id": "listOrders",
    "summary": "List orders",
    "responses": [{"status": "200", "description": "ok"}],
    "json_schema": {"type": "object"},
    "from_version": "1.0.0",
    "zone": "dmz",
    "element_ids": ["CMP-001"],
    "stride": "spoofing",
    "target_kind": "element",
    "target_id": "CMP-001",
    "threat_ids": ["THR-001"],
    "owner": "Platform team",
    "mitigation_id": "MIT-001",
    "status": "implemented",
    "note": "Deployed",
    "threat_id": "THR-001",
}


@pytest.mark.parametrize("aina_id", [ARCH, API, SEC])
def test_the_host_accepts_explicit_nulls_for_every_optional_stage_3_parameter(tmp_path: Path, aina_id: str) -> None:
    """Every Stage 3 tool, as registered, accepts its required values with null for every optional parameter, and
    rejects a wrong type in a nullable parameter (the host's full JSON Schema check before the MCP call)."""
    with se_host(tmp_path) as se:
        tools = se.record(aina_id).manifest.runtime.tools

    nullable = 0
    for tool in tools:
        properties = tool.input_schema.get("properties", {})
        required = set(tool.input_schema.get("required", []))
        arguments = {name: _REQUIRED[name] for name in required}
        nulls = [name for name, child in properties.items() if name not in required and _nullable_types(child)]
        validate_arguments(tool, {**arguments, **{name: None for name in nulls}})
        for name in nulls:
            wrong = _WRONG[_nullable_types(properties[name])[0]]  # type: ignore[index]
            with pytest.raises(PlatformError, match=name):
                validate_arguments(tool, {**arguments, name: wrong})
        nullable += len(nulls)
    assert len(tools) == 13 and nullable >= 15


def test_stage_3_tools_take_explicit_nulls_over_live_mcp_calls(tmp_path: Path) -> None:
    """The agent calls Stage 3 read tools with nulls; an invalid enum value never reaches the MCP server."""
    score = model_function(SEC, "score_cvss")
    llm = ScriptedLLM(
        [
            call_first_tool(prefix=function_name("aina", SEC), call_id="activate"),
            call_first_tool(
                prefix=score,
                arguments=json.dumps(
                    {
                        "vector": "CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H",
                        "attack_vector": None,
                        "attack_complexity": None,
                        "privileges_required": None,
                        "user_interaction": None,
                        "scope": None,
                        "confidentiality": None,
                        "integrity": None,
                        "availability": None,
                    }
                ),
                call_id="nulls",
            ),
            call_first_tool(prefix=score, arguments='{"attack_vector": "X"}', call_id="enum"),
            call_first_tool(prefix=score, arguments='{"vector": "CVSS:2.0/AV:N"}', call_id="pattern"),
            assistant("The vector scores 9.8 (critical)."),
        ]
    )
    with se_host(tmp_path, llm) as se:
        reply = se.client.post("/chat", json={"message": "Score this CVSS vector"}).json()
        se.call(REQ, "init_project", project_id="shop", name="Shop")
        architecture = se.call(ARCH, "list_architecture", project_id="shop", kind=None, layer=None)
        adrs = se.call(ARCH, "list_adrs", project_id="shop", status=None, component_id=None, requirement_id=None)
        endpoints = se.call(API, "list_endpoints", project_id="shop", spec_name=None, tag=None, deprecated=None)
        threats = se.call(
            SEC, "list_threats", project_id="shop", stride=None, severity=None, state=None, boundary_id=None
        )
        reached = [name for name, _ in se.mcp.calls]

    results = _tool_results(llm)
    assert reply["status"] == "completed", reply
    assert json.loads(results["nulls"])["structuredContent"]["base_score"] == 9.8
    for call_id in ("enum", "pattern"):
        assert json.loads(results[call_id])["error"]["code"] == "INVALID_REQUEST", call_id
    assert reached == ["score_cvss", "init_project", "list_architecture", "list_adrs", "list_endpoints", "list_threats"]
    assert architecture["component_ids"] == [] and adrs["adr_ids"] == []
    assert endpoints["endpoints"] == [] and threats["threat_ids"] == []


# Valid values of every required parameter of the Stage 4 tools, per AINA and parameter name.
_REQUIRED_STAGE_4: dict[str, dict[str, Any]] = {
    PLAN: {"project_id": "shop", "sprint_capacity_hours": 40, "task_id": "TSK-001"},
    CODE: {
        "project_id": "shop",
        "path": "src/orders/api.py",
        "sources": [{"path": "src/orders/api.py", "content": "import os"}],
        "message": "Validate the order total",
        "severity": "high",
        "category": "correctness",
        "finding_id": "FND-001",
        "status": "fixed",
    },
    TEST: {
        "project_id": "shop",
        "kind": "integer",
        "parameters": [{"name": "browser", "values": ["firefox"]}, {"name": "os", "values": ["linux"]}],
        "build_digest": "sha256:" + "a" * 64,
        "results": [{"case_id": "TC-001", "status": "pass"}],
        "title": "Checkout fails",
        "severity": "S2",
        "owner": "QA",
        "defect_id": "DEF-001",
        "to_status": "in_progress",
        "note": "Started",
        "case_id": "TC-001",
    },
}
_STAGE_4_TOOLS = {PLAN: 13, CODE: 12, TEST: 13}


@pytest.mark.parametrize("aina_id", [PLAN, CODE, TEST])
def test_the_host_accepts_explicit_nulls_for_every_optional_stage_4_parameter(tmp_path: Path, aina_id: str) -> None:
    """Every Stage 4 tool, as registered, accepts its required values with null for every optional parameter, and
    rejects a wrong type in a nullable parameter (the host's full JSON Schema check before the MCP call)."""
    with se_host(tmp_path) as se:
        tools = se.record(aina_id).manifest.runtime.tools

    nullable = 0
    for tool in tools:
        properties = tool.input_schema.get("properties", {})
        required = set(tool.input_schema.get("required", []))
        arguments = {name: _REQUIRED_STAGE_4[aina_id][name] for name in required}
        nulls = [name for name, child in properties.items() if name not in required and _nullable_types(child)]
        validate_arguments(tool, {**arguments, **{name: None for name in nulls}})
        for name in nulls:
            wrong = _WRONG[_nullable_types(properties[name])[0]]  # type: ignore[index]
            with pytest.raises(PlatformError, match=name):
                validate_arguments(tool, {**arguments, name: wrong})
        nullable += len(nulls)
    assert len(tools) == _STAGE_4_TOOLS[aina_id] and nullable >= 15


def test_stage_4_tools_take_explicit_nulls_over_live_mcp_calls(tmp_path: Path) -> None:
    """The agent calls Stage 4 read tools with nulls; an invalid enum value never reaches the MCP server."""
    boundaries = model_function(TEST, "generate_boundary_values")
    llm = ScriptedLLM(
        [
            call_first_tool(prefix=function_name("aina", TEST), call_id="activate"),
            call_first_tool(
                prefix=boundaries,
                arguments=json.dumps(
                    {
                        "kind": "integer",
                        "min_value": 1,
                        "max_value": 100,
                        "step": None,
                        "min_length": None,
                        "max_length": None,
                        "values": None,
                    }
                ),
                call_id="nulls",
            ),
            call_first_tool(prefix=boundaries, arguments='{"kind": "matrix"}', call_id="enum"),
            call_first_tool(prefix=boundaries, arguments='{"kind": "integer", "step": -1}', call_id="minimum"),
            assistant("The boundaries are 1, 2, 99 and 100."),
        ]
    )
    with se_host(tmp_path, llm) as se:
        reply = se.client.post("/chat", json={"message": "Boundary values for 1..100"}).json()
        se.call(REQ, "init_project", project_id="shop", name="Shop")
        plan = se.call(PLAN, "list_plan", project_id="shop", status=None, owner=None, milestone_id=None)
        pert = se.call(PLAN, "estimate_pert", project_id=None, target_hours=None,
                       estimates=[{"name": "build", "optimistic": 2, "most_likely": 4, "pessimistic": 12}])  # fmt: skip
        findings = se.call(CODE, "list_findings", project_id="shop", severity=None, status=None, category=None,
                           artifact_id=None)  # fmt: skip
        tests = se.call(TEST, "list_test_artifacts", project_id="shop", kind=None, result_status=None, status=None,
                        severity=None, trace_id=None)  # fmt: skip
        reached = [name for name, _ in se.mcp.calls]

    results = _tool_results(llm)
    assert reply["status"] == "completed", reply
    assert json.loads(results["nulls"])["structuredContent"]["valid_boundaries"] == [1, 2, 99, 100]
    for call_id in ("enum", "minimum"):
        assert json.loads(results[call_id])["error"]["code"] == "INVALID_REQUEST", call_id
    assert reached == [
        "generate_boundary_values",
        "init_project",
        "list_plan",
        "estimate_pert",
        "list_findings",
        "list_test_artifacts",
    ]
    assert plan["task_ids"] == [] and plan["gate"]["verdict"] == "incomplete"
    assert pert["project"]["mean_hours"] == 5.0 and pert["project"]["std_dev_hours"] == round(10 / 6, 4)
    assert findings["finding_ids"] == [] and tests["case_ids"] == [] and tests["current_build"] is None


# Valid values of every required parameter of the Stage 5 tools (unibot.se.dlv).
_REQUIRED_STAGE_5: dict[str, Any] = {
    "project_id": "shop",
    "artifact_id": "REQ-001",
    "stakeholder": "Ann",
    "role": "Product owner",
    "verdict": "approved",
    "stage": "req",
    "category": "went_well",
    "summary": "Clear acceptance criteria",
    "title": "Export orders",
    "description": "Users export their orders as CSV",
    "archived_by": "Dee",
}


def test_the_host_accepts_explicit_nulls_for_every_optional_stage_5_parameter(tmp_path: Path) -> None:
    """Every delivery tool, as registered, accepts its required values with null for every optional parameter, and
    rejects a wrong type in a nullable parameter (the host's full JSON Schema check before the MCP call)."""
    with se_host(tmp_path) as se:
        tools = se.record(DLV).manifest.runtime.tools

    nullable = 0
    for tool in tools:
        properties = tool.input_schema.get("properties", {})
        required = set(tool.input_schema.get("required", []))
        arguments = {name: _REQUIRED_STAGE_5[name] for name in required}
        nulls = [name for name, child in properties.items() if name not in required and _nullable_types(child)]
        validate_arguments(tool, {**arguments, **{name: None for name in nulls}})
        for name in nulls:
            wrong = _WRONG[_nullable_types(properties[name])[0]]  # type: ignore[index]
            with pytest.raises(PlatformError, match=name):
                validate_arguments(tool, {**arguments, name: wrong})
        nullable += len(nulls)
    assert len(tools) == 12 and nullable >= 10


def test_stage_5_tools_take_explicit_nulls_over_live_mcp_calls(tmp_path: Path) -> None:
    """The agent calls delivery read tools with nulls; an invalid enum or id never reaches the MCP server."""
    audit = model_function(DLV, "audit_trace_gaps")
    impact = model_function(DLV, "analyze_change_impact")
    llm = ScriptedLLM(
        [
            call_first_tool(prefix=function_name("aina", DLV), call_id="activate"),
            call_first_tool(prefix=audit, arguments='{"project_id": "shop", "stage": null}', call_id="nulls"),
            call_first_tool(prefix=audit, arguments='{"project_id": "shop", "stage": "ops"}', call_id="enum"),
            call_first_tool(prefix=impact, arguments='{"project_id": "shop", "artifact_id": "../x"}', call_id="id"),
            assistant("No gaps were found."),
        ]
    )
    with se_host(tmp_path, llm) as se:
        se.call(REQ, "init_project", project_id="shop", name="Shop")
        reply = se.client.post("/chat", json={"message": "Audit the trace of the shop project"}).json()
        matrix = se.call(DLV, "build_trace_matrix", project_id="shop", requirement_ids=None)
        readiness = se.call(DLV, "evaluate_delivery_readiness", project_id="shop", release_version=None)
        status = se.call(DLV, "get_delivery_status", project_id="shop")
        reached = [name for name, _ in se.mcp.calls]

    results = _tool_results(llm)
    assert reply["status"] == "completed", reply
    assert json.loads(results["nulls"])["structuredContent"]["summary"]["broken_links"] == 0
    for call_id in ("enum", "id"):
        assert json.loads(results[call_id])["error"]["code"] == "INVALID_REQUEST", call_id
    assert reached == ["init_project", "audit_trace_gaps", "build_trace_matrix", "evaluate_delivery_readiness",
                       "get_delivery_status"]  # fmt: skip
    assert matrix["rows"] == [] and readiness["ready"] is False and readiness["release_id"] is None
    assert status["status"] == "not_started"
