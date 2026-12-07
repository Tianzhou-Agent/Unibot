"""The ten SE AINAs follow the AINA 2.0 package rules and the SE suite's manifest conventions."""

from __future__ import annotations

import ast
import asyncio
import sys
import xml.etree.ElementTree as ElementTree
from pathlib import Path
from typing import Any

import pytest
import yaml  # type: ignore[import-untyped]
from fastapi.testclient import TestClient

from tests.plugins.se.support import (
    API,
    ARCH,
    CODE,
    DFX,
    DLV,
    PLAN,
    REL,
    REQ,
    SEC,
    SERVERS,
    TEST,
    manifest,
    model_function,
    package,
)
from tests.support.fake_llm import ScriptedLLM
from tests.test_aina_package import _settings
from tianzhou_agent_platform.aina.package.mcp_client import McpToolClient
from tianzhou_agent_platform.aina.package.service import check_mcp_tool_description, resolve_effect
from tianzhou_agent_platform.aina.package.validation import validate_package_files
from tianzhou_agent_platform.aina.project import build_project_archive
from tianzhou_agent_platform.main import create_app

SRC = Path(__file__).resolve().parents[3] / "src"

TOOLS: dict[str, dict[str, str]] = {
    REQ: {
        "init_project": "write",
        "get_project": "read",
        "add_requirement": "write",
        "update_requirement": "write",
        "list_requirements": "read",
        "lint_requirements": "read",
        "find_duplicate_requirements": "read",
        "classify_nfrs": "read",
        "prioritize_requirements": "write",
        "baseline_requirements": "write",
        "diff_baselines": "read",
        "import_change_requests": "write",
        "delete_requirement": "destructive",
    },
    DFX: {
        "add_dfx_requirement": "write",
        "list_dfx_items": "read",
        "generate_dfx_checklist": "read",
        "assess_dfx_checklist": "write",
        "calculate_availability": "read",
        "plan_capacity": "read",
        "calculate_error_budget": "read",
        "define_slo": "write",
        "add_failure_mode": "write",
        "update_failure_mode": "write",
        "rank_failure_modes": "read",
        "dfx_scorecard": "read",
        "render_dfx_report": "write",
        "delete_dfx_item": "destructive",
    },
    REL: {
        "create_release": "write",
        "compute_version_bump": "read",
        "generate_changelog": "write",
        "evaluate_release_gate": "read",
        "record_gate_result": "write",
        "plan_rollout": "write",
        "create_rollback_plan": "write",
        "record_go_no_go": "write",
        "list_releases": "read",
        "get_release": "read",
        "override_gate": "destructive",
        "cancel_release": "destructive",
    },
    ARCH: {
        "add_component": "write",
        "add_dependency": "write",
        "analyze_dependencies": "read",
        "check_layer_rules": "read",
        "allocate_requirements": "write",
        "list_architecture": "read",
        "create_utility_tree": "write",
        "evaluate_options": "write",
        "create_adr": "write",
        "supersede_adr": "write",
        "list_adrs": "read",
        "render_c4_diagram": "write",
        "remove_component": "destructive",
    },
    API: {
        "init_api_spec": "write",
        "add_endpoint": "write",
        "define_schema": "write",
        "list_endpoints": "read",
        "lint_api_spec": "read",
        "validate_examples": "read",
        "snapshot_api_version": "write",
        "diff_api_specs": "read",
        "check_requirement_coverage": "read",
        "deprecate_endpoint": "write",
        "export_openapi_json": "read",
        "list_api_specs": "read",
        "delete_endpoint": "destructive",
    },
    SEC: {
        "import_dfd_from_arch": "write",
        "define_trust_boundary": "write",
        "generate_stride_threats": "write",
        "add_threat": "write",
        "score_cvss": "read",
        "add_mitigation": "write",
        "update_mitigation_status": "write",
        "evaluate_security_gate": "read",
        "scan_api_privacy_and_auth": "read",
        "list_threats": "read",
        "propose_security_requirements": "write",
        "export_threat_model_report": "write",
        "delete_threat": "destructive",
    },
    PLAN: {
        "generate_wbs": "write",
        "add_task": "write",
        "estimate_pert": "read",
        "compute_critical_path": "read",
        "plan_sprints": "write",
        "import_upstream_risks": "write",
        "add_risk": "write",
        "risk_heatmap": "read",
        "define_milestone": "write",
        "evaluate_milestones": "read",
        "list_plan": "read",
        "render_gantt": "write",
        "delete_task": "destructive",
    },
    CODE: {
        "register_artifact": "write",
        "analyze_python_complexity": "write",
        "check_arch_layer_imports": "write",
        "scan_secrets": "write",
        "scan_tech_debt": "write",
        "add_review_finding": "write",
        "resolve_finding": "write",
        "set_quality_thresholds": "write",
        "evaluate_quality_gate": "read",
        "list_findings": "read",
        "export_review_report": "write",
        "delete_finding": "destructive",
    },
    TEST: {
        "derive_gwt_cases": "write",
        "add_test_case": "write",
        "generate_boundary_values": "read",
        "generate_pairwise_matrix": "read",
        "generate_api_contract_tests": "write",
        "coverage_matrix": "read",
        "record_test_run": "write",
        "report_defect": "write",
        "transition_defect": "write",
        "evaluate_exit_criteria": "read",
        "list_test_artifacts": "read",
        "export_test_report": "write",
        "delete_test_case": "destructive",
    },
    DLV: {
        "build_trace_matrix": "read",
        "audit_trace_gaps": "read",
        "analyze_change_impact": "read",
        "assemble_delivery_package": "write",
        "verify_package_integrity": "read",
        "record_uat_signoff": "write",
        "generate_handover_runbook": "write",
        "add_lesson_learned": "write",
        "evaluate_delivery_readiness": "read",
        "get_delivery_status": "read",
        "raise_change_request": "write",
        "archive_project": "destructive",
    },
}
SKILLS = {
    REQ: {"elicit-requirements", "requirements-baseline", "change-request-intake"},
    DFX: {"reliability-review", "capacity-planning", "dfx-assessment"},
    REL: {"release-readiness", "cut-release"},
    ARCH: {"design-architecture", "decision-records"},
    API: {"design-api-contract", "api-change-review"},
    SEC: {"threat-modeling", "security-review-gate"},
    PLAN: {"delivery-planning", "risk-management"},
    CODE: {"code-review", "quality-gate"},
    TEST: {"test-design", "test-execution-report"},
    DLV: {"solution-delivery", "traceability-audit", "project-closure"},
}
# (read, write, destructive) per the per-tool effects of the Stage 2, 3, 4 and 5 specifications.
EFFECT_COUNTS = {
    REQ: (6, 6, 1),
    DFX: (7, 6, 1),
    REL: (4, 6, 2),
    ARCH: (4, 8, 1),
    API: (7, 5, 1),
    SEC: (4, 8, 1),
    PLAN: (5, 7, 1),
    CODE: (2, 9, 1),
    TEST: (5, 7, 1),
    DLV: (6, 5, 1),
}
ZH_NAMES = {
    REQ: "需求分析助手",
    DFX: "DFX设计助手",
    REL: "发布管理助手",
    ARCH: "架构设计助手",
    API: "接口契约设计助手",
    SEC: "安全分析助手",
    PLAN: "研发计划助手",
    CODE: "代码质量评审助手",
    TEST: "测试设计助手",
    DLV: "方案交付助手",
}
# The neighbours each AINA's description sends the model to ("Not for ... use <id>"), including later stages.
NEIGHBOURS = {
    REQ: [DFX, REL],
    DFX: [REQ, REL],
    REL: [REQ, DFX],
    ARCH: [REQ, DFX, API, SEC, "unibot.se.code"],
    API: [ARCH, SEC, "unibot.se.test", "unibot.se.code", REL],
    SEC: [DFX, ARCH, API, CODE, TEST],
    PLAN: [REQ, ARCH, DFX, SEC, REL],
    CODE: [ARCH, SEC, TEST, REL],
    TEST: [REQ, API, CODE, SEC, REL],
    DLV: [REQ, REL, TEST, PLAN],
}
EXECUTABLE_SUFFIXES = {".py", ".sh", ".js", ".ts", ".ps1", ".bat", ".cmd", ".exe", ".mjs", ".cjs"}
AINAS = list(SERVERS)
# The exact tool counts of the Stage 3, 4 and 5 specifications.
TOOL_COUNTS = {ARCH: 13, API: 13, SEC: 13, PLAN: 13, CODE: 12, TEST: 13, DLV: 12}


def _listed(aina_id: str) -> dict[str, Any]:
    return {tool.name: tool for tool in asyncio.run(SERVERS[aina_id].mcp.list_tools())}


@pytest.mark.parametrize("aina_id", AINAS)
def test_package_validates_with_no_errors_and_no_warnings(aina_id: str) -> None:
    report = validate_package_files(package(aina_id))

    assert report.errors == []
    assert report.warnings == []
    assert {skill.id for skill in report.skills} == SKILLS[aina_id]


@pytest.mark.parametrize("aina_id", AINAS)
def test_identity_endpoint_and_permissions(aina_id: str) -> None:
    data = manifest(aina_id)

    assert data["protocol_version"] == "2.0"
    assert data["aina"]["id"] == aina_id
    assert data["tools"]["mcp"] == {"url": f"https://bundled.unibot.invalid/{aina_id}/mcp", "auth": {"type": "none"}}
    assert [item["scope"] for item in data["permissions"]] == ["documents.read", "documents.write"]
    assert all(item.get("reason") for item in data["permissions"])
    assert "canvas" not in data and "widgets" not in data  # headless


@pytest.mark.parametrize("aina_id", AINAS)
def test_exposed_tools_have_explicit_model_visibility_and_effects(aina_id: str) -> None:
    expose = manifest(aina_id)["tools"]["expose"]
    effects = [item["effect"] for item in expose.values()]

    assert {name: item["effect"] for name, item in expose.items()} == TOOLS[aina_id]
    assert all(item["visibility"] == ["model"] for item in expose.values())
    assert len(expose) >= 10 and len(expose) == TOOL_COUNTS.get(aina_id, len(expose))
    assert (effects.count("read"), effects.count("write"), effects.count("destructive")) == EFFECT_COUNTS[aina_id]


@pytest.mark.parametrize("aina_id", AINAS)
def test_mcp_annotations_match_the_declared_effects(aina_id: str) -> None:
    listed = _listed(aina_id)
    expose = manifest(aina_id)["tools"]["expose"]

    assert set(listed) == set(expose)  # the server lists nothing the package does not expose
    for name, item in expose.items():
        annotations = listed[name].annotations.model_dump(by_alias=True, exclude_none=True)
        expected = {
            "read": {"readOnlyHint": True, "destructiveHint": False},
            "write": {"readOnlyHint": False, "destructiveHint": False},
            "destructive": {"readOnlyHint": False, "destructiveHint": True},
        }[item["effect"]]
        assert {key: annotations[key] for key in expected} == expected, name
        assert resolve_effect(None, annotations) == item["effect"], name


@pytest.mark.parametrize("aina_id", AINAS)
def test_tool_names_fit_and_descriptions_are_short_english(aina_id: str) -> None:
    for name, tool in _listed(aina_id).items():
        qualified = f"{aina_id}.{name}"
        errors, warnings = check_mcp_tool_description(name, tool.description or "")
        assert len(qualified) <= 51, qualified
        # The model's function name keeps the whole qualified name (it is cut beyond 51 characters).
        assert model_function(aina_id, name).startswith("mcp_" + qualified.replace(".", "_") + "_")
        assert tool.description and len(tool.description) <= 1000 and tool.description.isascii()
        assert (errors, warnings) == ([], [])


@pytest.mark.parametrize("aina_id", AINAS)
def test_description_states_scope_and_the_neighbours_and_chinese_stays_in_locales(aina_id: str) -> None:
    data = manifest(aina_id)
    description = data["aina"]["description"]
    neighbours = NEIGHBOURS[aina_id]
    locale = data["aina"]["locales"]["zh-CN"]
    without_locales = {**data, "aina": {key: value for key, value in data["aina"].items() if key != "locales"}}

    assert "Not for" in description and all(f"use {other})" in description for other in neighbours)
    assert description.isascii() and len(description) <= 1000
    assert locale["name"] == ZH_NAMES[aina_id] and not locale["description"].isascii()
    assert str(without_locales).isascii()


@pytest.mark.parametrize("aina_id", AINAS)
def test_skills_agree_with_their_skill_files(aina_id: str) -> None:
    files = package(aina_id)
    data = manifest(aina_id)
    exposed = set(data["tools"]["expose"])

    assert len(data["skills"]) >= 2
    for skill in data["skills"]:
        folder = skill["path"]
        members = [name for name in files if name.startswith(folder + "/")]
        entry = files[f"{folder}/SKILL.md"].decode("utf-8")
        frontmatter = yaml.safe_load(entry.split("---")[1])
        assert members == [f"{folder}/SKILL.md"]
        assert len(skill["description"]) <= 300
        assert frontmatter == {"name": skill["id"], "description": skill["description"]}
        assert skill["tools"] and set(skill["tools"]) <= exposed
        assert len(entry) <= 20_000 and entry.isascii()
    assert set().union(*(set(skill["tools"]) for skill in data["skills"])) == exposed  # every tool has a workflow


@pytest.mark.parametrize("aina_id", AINAS)
def test_packages_hold_no_executable_files(aina_id: str) -> None:
    files = package(aina_id)

    assert "aina.json" in files
    assert not [name for name in files if Path(name).suffix.lower() in EXECUTABLE_SUFFIXES]
    assert all(name == "aina.json" or name.startswith(("assets/", "skills/")) for name in files)


@pytest.mark.parametrize("aina_id", AINAS)
def test_icon_is_a_minimal_svg(aina_id: str) -> None:
    data = manifest(aina_id)
    icon = package(aina_id)[data["aina"]["icon"]]

    root = ElementTree.fromstring(icon)
    assert data["aina"]["icon"] == "assets/icon.svg"
    assert root.tag == "{http://www.w3.org/2000/svg}svg" and len(icon) < 2048


def test_shipped_packages_register_unchanged_as_bundled_and_ordinary_registration_cannot_claim_the_host() -> None:
    """Stage 5 registers the shipped packages through the bundled path; Stages 2-4 tests use a loopback URL instead."""
    servers = {manifest(aina_id)["tools"]["mcp"]["url"]: module.mcp for aina_id, module in SERVERS.items()}
    app = create_app(settings=_settings(), llm=ScriptedLLM([]), mcp_client=McpToolClient(servers=servers))
    with TestClient(app) as client:
        records = {
            aina_id: client.portal.call(  # type: ignore[union-attr]
                lambda aina_id=aina_id: app.state.aina_packages.register(
                    build_project_archive(package(aina_id)), bundled=True
                )
            )
            for aina_id in AINAS
        }
        impostor = client.post(
            "/ainas/packages",
            files={"file": ("req.aina.zip", build_project_archive(package(REQ)), "application/zip")},
        )

    for aina_id, record in records.items():
        runtime = record.manifest.runtime
        assert record.last_health["warnings"] == []
        assert runtime.bundled is True
        assert {tool.name: tool.effect for tool in runtime.tools} == TOOLS[aina_id]
        assert all(tool.visibility == ["model"] for tool in runtime.tools)
    assert impostor.status_code == 422


def _imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module and node.level == 0:
            names.add(node.module)
    return names


def test_sekit_imports_only_the_standard_library_pydantic_mcp_and_unibot_aina() -> None:
    allowed = {"pydantic", "mcp", "unibot_aina"}
    for path in (SRC / "unibot_plugins" / "sekit").rglob("*.py"):
        for name in _imports(path):
            top = name.split(".")[0]
            assert top in sys.stdlib_module_names or top in allowed or name.startswith("unibot_plugins.sekit"), (
                path.name,
                name,
            )


def test_plugins_never_import_the_host_and_only_the_bundled_registration_loads_them() -> None:
    for path in (SRC / "unibot_plugins").rglob("*.py"):
        assert not any(name.split(".")[0] == "tianzhou_agent_platform" for name in _imports(path)), path
    loaders = [
        path.relative_to(SRC).as_posix()
        for path in (SRC / "tianzhou_agent_platform").rglob("*.py")
        if "unibot_plugins" in path.read_text(encoding="utf-8")
    ]
    assert loaders == ["tianzhou_agent_platform/aina/package/bundled.py"]


def test_the_suite_has_ten_ainas_with_128_tools_and_23_skills() -> None:
    assert AINAS == [REQ, DFX, REL, ARCH, API, SEC, PLAN, CODE, TEST, DLV]
    assert sum(len(manifest(aina_id)["tools"]["expose"]) for aina_id in AINAS) == 128
    assert sum(len(manifest(aina_id)["skills"]) for aina_id in AINAS) == 23
