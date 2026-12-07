"""The static catalog benchmark (``benchmarks/``): measurement primitives, tier invariants, determinism, the synthetic
catalog generator, scaling fits, the CLI and diff, and the workflow trial runner against the current ``create_app``."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from benchmarks.__main__ import main
from benchmarks.cases import ACTOR, CASES
from benchmarks.catalog.synthetic import EXCLUDED_STATES, STATES, _package, state_plan, synthetic_catalog
from benchmarks.catalog.tiers import SE_AINAS, TIERS, selected_tiers
from benchmarks.counting import CountingRepository, measuring
from benchmarks.report import render_markdown
from benchmarks.runner import run_trial
from benchmarks.scaling import linear_fit, scaling
from benchmarks.static import run_static, strip_timing, tier_catalog
from benchmarks.wire import FUNCTION_NAME, call_metrics, function_kind
from tests.support.fake_llm import ScriptedLLM, assistant, call_first_tool
from tianzhou_agent_platform.aina.memory.models import MemoryCreate
from tianzhou_agent_platform.config import AgentSettings


def test_call_metrics_flag_invalid_and_duplicate_function_names() -> None:
    tool = {"type": "function", "function": {"name": "aina_x_1234abcd", "description": "d", "parameters": {}}}
    bad = {"type": "function", "function": {"name": "has.dot", "description": "d", "parameters": {}}}
    body = {"messages": [{"role": "system", "content": "You are Superbot."}], "tools": [tool, tool, bad]}

    metrics = call_metrics(123, body)

    assert metrics["tool_count"] == 3
    assert not metrics["names_unique"] and not metrics["names_valid"]
    assert metrics["system_prompt_tokens"] > 0 and metrics["request_bytes"] == 123
    assert [function_kind(name) for name in ("load_skill_a_1", "mcp_a_1", "canvas_a_1", "aina_a_1")] == [
        "skill",
        "mcp",
        "canvas",
        "aina",
    ]


async def test_counting_repository_counts_only_outermost_calls_inside_a_measurement() -> None:
    repository = CountingRepository()
    await repository.create_memory(MemoryCreate(content="not measured", **ACTOR))

    with measuring() as outer:
        await repository.list_memories()
        with measuring() as inner:
            await repository.list_ainas()

    assert dict(inner.repository) == {"list_ainas": 1}
    assert dict(outer.repository) == {"list_memories": 1, "list_ainas": 1}


@pytest.fixture(scope="module")
async def report() -> dict[str, Any]:
    # Each tier runs twice in memory and twice on SQLite inside run_static, which raises if any run differs.
    return await run_static(selected_tiers("as-shipped,R0,R1,S30"), label="test")


async def test_every_tier_holds_every_invariant(report: dict[str, Any]) -> None:
    for tier in report["tiers"].values():
        invariants = tier["invariants"]
        assert invariants["function_names_valid_and_unique"]
        assert invariants["app_only_aina_absent_from_entry"]
        assert invariants["scheduler_not_routable"]
        assert invariants["uninstalled_ainas_absent_from_entry"]
        assert invariants["inactive_installation_ainas_absent_from_entry"]
        assert invariants["deterministic_across_two_runs"]
        assert invariants["app_only_names_advertised_anywhere"] == []
        assert invariants["uninstalled_names_advertised_anywhere"] == []
        assert invariants["inactive_names_advertised_anywhere"] == []
        assert invariants["scheduler_entry_advertised_anywhere"] is False
        assert "unibot-scheduler" not in invariants["routable_ainas"]
        for turn in tier["turns"].values():
            assert all(call["names_valid"] and call["names_unique"] for call in turn["wire"])
        assert tier["turns"]["resume"]["statuses"] == ["approval_required", "completed"]
        assert tier["summary"]["resume_advertised_tool_count"] == invariants["resume"]["advertised_tool_count"]
        assert tier["sql"]["turns"]["entry"]["sql_statements"] > 0
        assert tier["host_api"]["routes_to_app"][0] == "default"


async def test_as_shipped_and_r0_register_no_bundled_aina(report: dict[str, Any]) -> None:
    shipped, r0 = report["tiers"]["as-shipped"], report["tiers"]["R0"]

    # The pre-SE catalog: the bundled_ainas setting defaults to "all", so these tiers pass "none" explicitly.
    assert (shipped["bundled_ainas"], r0["bundled_ainas"]) == ("none", "none")
    assert (shipped["summary"]["registered_ainas"], shipped["summary"]["routable_ainas"]) == (3, 2)
    assert (r0["summary"]["registered_ainas"], r0["summary"]["routable_ainas"]) == (9, 7)
    assert shipped["summary"]["registered_by_category"] == {"built-in": 3}
    assert r0["summary"]["registered_by_category"] == {"built-in": 3, "example": 6}
    for tier in (shipped, r0):
        assert not any(item.startswith("unibot.se.") for item in tier["invariants"]["routable_ainas"])
    assert shipped["installed"] == []
    assert sorted(r0["installed"]) == [
        "com.example.expenses",
        "com.example.whiteboard",
        "local.excalidraw",
        "local.pptist",
        "unibot.code-runner",
        "unibot.image-recognition",
    ]
    # The image recognition package is installed but only its UI uses its tools.
    assert "unibot.image-recognition" not in r0["invariants"]["routable_ainas"]
    excalidraw = next(item for item in r0["registered"]["ainas"] if item["id"] == "local.excalidraw")
    assert excalidraw["model_visible_tools"] == 25
    assert r0["summary"]["scoped"]["local.excalidraw"]["tool_count"] > r0["summary"]["entry"]["tool_count"]
    # Each package adds its own entry; the entry surface otherwise stays the same.
    added = len(r0["invariants"]["routable_ainas"]) - len(shipped["invariants"]["routable_ainas"])
    assert r0["summary"]["entry"]["tool_count"] == shipped["summary"]["entry"]["tool_count"] + added


async def test_r1_adds_the_ten_bundled_se_ainas(report: dict[str, Any]) -> None:
    r0, r1 = report["tiers"]["R0"], report["tiers"]["R1"]
    summary = r1["summary"]

    assert r1["bundled_ainas"] == "all"
    assert (summary["registered_ainas"], summary["routable_ainas"]) == (19, 17)
    assert summary["registered_by_category"] == {"built-in": 3, "bundled": 10, "example": 6}
    assert summary["registered_package_tools"] == 169
    assert (summary["registered_model_visible_tools"], summary["registered_app_only_tools"]) == (163, 6)
    assert (summary["registered_canvas_tools"], summary["registered_skills"]) == (20, 28)
    assert set(SE_AINAS) <= set(r1["invariants"]["routable_ainas"])
    se = [item for item in r1["registered"]["ainas"] if item["category"] == "bundled"]
    assert sorted(item["id"] for item in se) == sorted(SE_AINAS)
    assert all(item["installation"] == "implicit" for item in se)
    assert sum(item["mcp_tools"] for item in se) == 128 and sum(item["skills"] for item in se) == 23
    assert summary["entry"]["tool_count"] == r0["summary"]["entry"]["tool_count"] + 10
    assert summary["scoped"]["unibot.se.dfx"]["tool_count"] > summary["entry"]["tool_count"]
    # The destructive call ran on the bundled SE server, whose Host API calls reached this app in process.
    assert r1["host_api"]["default_api_base"] == "http://unibot/aina-host/v1"
    destructive = r1["turns"]["resume"]["wire"][2]
    assert destructive["message_roles"][-2:] == ["assistant", "tool"]


async def test_s30_excludes_every_inactive_synthetic_package(report: dict[str, Any]) -> None:
    s30 = report["tiers"]["S30"]
    synthetic = s30["synthetic"]
    by_id = {item["id"]: item for item in s30["registered"]["ainas"]}
    routable = set(s30["invariants"]["routable_ainas"])

    assert s30["summary"]["registered_ainas"] == 30
    assert synthetic["count"] == 11 and all(synthetic["by_state"][state] >= 1 for state in STATES)
    for package in synthetic["packages"]:
        record = by_id[package["id"]]
        assert record["category"] == f"synthetic-{package['state']}"
        assert (package["id"] in routable) is (package["state"] == "installed")
    states = {package["id"]: package["state"] for package in synthetic["packages"]}
    expected = {
        "installed": ("registered", "active"),
        "uninstalled": ("registered", "-"),
        "suspended": ("registered", "consent_required"),
        "disabled": ("registered", "disabled"),
        "revoked": ("disabled", "active"),
        "app_only": ("registered", "active"),
    }
    for aina_id, state in states.items():
        assert (by_id[aina_id]["status"], by_id[aina_id]["installation"]) == expected[state]
    # None of an excluded package's functions (entry, skills loader, MCP tools) is ever advertised.
    advertised = {tool["name"] for turn in s30["turns"].values() for call in turn["wire"] for tool in call["tools"]}
    catalog = tier_catalog(TIERS["S30"])
    for names in catalog.excluded_function_names().values():
        assert not advertised & names
    assert s30["summary"]["routable_ainas"] == 17 + synthetic["by_state"]["installed"]


async def test_scaling_fits_the_entry_surface(report: dict[str, Any]) -> None:
    fits = report["scaling"]["fits"]

    assert list(report["scaling"]["tiers"]) == ["as-shipped", "R0", "R1", "S30"]
    assert fits["entry.tool_count"]["r2"] > 0.99 and fits["entry.tools_tokens"]["r2"] > 0.99
    # One entry function per routable AINA.
    assert fits["entry.tool_count"]["b"] == pytest.approx(1.0)
    assert fits["entry.repository_calls"]["x"] == "registered_ainas"
    markdown = render_markdown(report)
    assert "## Cross-tier scaling (entry turn)" in markdown and "`entry.tools_tokens`" in markdown


def test_linear_fit_is_ordinary_least_squares() -> None:
    assert linear_fit([1, 2, 3], [5, 7, 9]) == {"a": 3.0, "b": 2.0, "r2": 1.0}
    fit = linear_fit([0, 1, 2, 3], [1, 3, 2, 5])
    assert (fit["a"], fit["b"]) == (1.1, 1.1)
    assert fit["r2"] == pytest.approx(1 - 2.7 / 8.75)
    assert linear_fit([1, 2, 3], [4, 4, 4])["r2"] == 1.0
    with pytest.raises(ValueError):
        linear_fit([2, 2, 2], [1, 2, 3])
    assert scaling({}) is None


@pytest.mark.parametrize(("tier", "synthetic"), [("S30", 11), ("S100", 81), ("S300", 281)])
def test_synthetic_tiers_are_seeded_and_hold_every_lifecycle_state(tier: str, synthetic: int) -> None:
    catalog = tier_catalog(TIERS[tier])
    packages = catalog.packages

    assert len(packages) == synthetic and 19 + synthetic == int(tier[1:])
    assert [item.state for item in packages] == state_plan(synthetic)
    assert all(catalog.by_state(state) for state in STATES)
    assert len(catalog.by_state("installed")) > synthetic / 2
    assert len({item.aina_id for item in packages}) == synthetic
    assert len({item.mcp_url for item in packages}) == synthetic
    # Every function the host could advertise for any synthetic package is a valid, unique OpenAI function name.
    names = [name for item in packages for name in item.function_names()]
    assert len(names) == len(set(names)) and all(FUNCTION_NAME.fullmatch(name) for name in names)
    assert set().union(*catalog.excluded_function_names().values()) <= set(names)
    assert set(catalog.excluded_function_names()) == set(EXCLUDED_STATES)
    for item in packages:
        assert 10 <= len(item.tools) <= 14
        assert 2 <= len(item.skills) <= 3 or (item.state == "app_only" and not item.skills)
        assert (item.upgrade is not None) is (item.state == "suspended")
        assert any(len(tool["inputSchema"]["properties"]) >= 2 for tool in item.tools)


def test_synthetic_packages_are_pure_functions_of_seed_and_index() -> None:
    small, large = synthetic_catalog(11), synthetic_catalog(281)

    for item in (*small.packages, *large.packages[:24]):
        again = _package(item.index, item.state)
        assert (again.archive, again.tools, again.upgrade) == (item.archive, item.tools, item.upgrade)
    # The same package keeps its content across tiers; only its lifecycle state depends on the tier.
    for left, right in zip(small.packages, large.packages, strict=False):
        assert left.aina_id == right.aina_id
        if left.state == right.state:
            assert left.archive == right.archive


async def test_a_repeated_tier_measures_the_same_numbers(report: dict[str, Any]) -> None:
    again = await run_static(selected_tiers("as-shipped"), label="test")

    assert strip_timing(again["tiers"]["as-shipped"]) == strip_timing(report["tiers"]["as-shipped"])


def test_cli_writes_the_report_and_diffs_it(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    out = tmp_path / "B"
    assert main(["static", "--tiers", "as-shipped", "--label", "cli", "--out", str(out)]) == 0
    written = json.loads((out / "static.json").read_text("utf-8"))
    assert written["label"] == "cli" and set(written["tiers"]) == {"as-shipped"}
    assert "## Tier `as-shipped`" in (out / "static.md").read_text("utf-8")
    capsys.readouterr()

    assert main(["diff", str(out), str(out / "static.json")]) == 0
    assert "No measured differences." in capsys.readouterr().out

    changed = json.loads(json.dumps(written))
    changed["label"] = "changed"
    changed["tiers"]["as-shipped"]["summary"]["entry"]["tool_count"] += 2
    (tmp_path / "changed.json").write_text(json.dumps(changed), encoding="utf-8")
    assert main(["diff", str(out), str(tmp_path / "changed.json")]) == 0
    output = capsys.readouterr().out
    assert "1 measured values differ." in output
    assert "`as-shipped.summary.entry.tool_count`" in output and "+2" in output


def _settings() -> AgentSettings:
    return AgentSettings(
        _env_file=None,
        llm_base_url="https://model.invalid/v1",
        llm_api_key="test-key",
        llm_model="test-model",
        dev_auth_bypass=False,
    )


@pytest.mark.parametrize(
    ("case_id", "responses"),
    [
        ("structured-extraction", [assistant(json.dumps({"city": "上海", "date": "2026-10-05", "seats": 6}))]),
        (
            "approval-confirm",
            [
                call_first_tool(
                    prefix="tool_benchmark_ledger_flag",
                    arguments=json.dumps({"invoice_id": "INV-104", "reason": "missing purchase order"}),
                ),
                assistant("Flagged INV-104."),
            ],
        ),
    ],
)
async def test_trial_runner_runs_against_the_current_app(case_id: str, responses: list[Any], tmp_path: Path) -> None:
    case = next(item for item in CASES if item.id == case_id)

    record = await run_trial(case, _settings(), 1, tmp_path, llm=ScriptedLLM(responses))

    assert record["error"] is None
    assert record["passed"], record["checks"]
