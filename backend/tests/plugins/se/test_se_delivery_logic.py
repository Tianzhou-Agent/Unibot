"""unibot.se.dlv logic without a host: the trace graph, matrix, gaps, impact, package digest, UAT and readiness."""

from __future__ import annotations

import hashlib
from typing import Any

import pytest

from unibot_plugins.se_dlv import logic
from unibot_plugins.se_dlv.models import DeliveryDoc, ManifestFile, RunbookRecord, UatSignoff
from unibot_plugins.sekit.contracts import (
    ApiSpecTrace,
    ArchitectureTrace,
    CodeTrace,
    DfxTrace,
    PlanTrace,
    ProjectCharter,
    ReleaseView,
    RequirementsDoc,
    SecurityTrace,
    VerificationTrace,
)


def _link(target: str, version: int | None = 1, relation: str = "derives_from") -> dict[str, Any]:
    return {"target": target, "stage": "", "relation": relation, "target_version": version}


def _requirement(item_id: str, version: int = 1, status: str = "approved", **extra: Any) -> dict[str, Any]:
    return {"id": item_id, "version": version, "kind": "functional", "title": f"Title {item_id}",
            "text": "The shop shall work.", "status": status, **extra}  # fmt: skip


def sources(**overrides: Any) -> logic.Sources:
    """A small project: REQ-001 and REQ-002 (REQ-003 rejected) through every stage, one gap of each kind."""
    found = logic.Sources(
        charter=ProjectCharter(project_id="shop", name="Web shop", stakeholders=["Ann"]),
        requirements=RequirementsDoc.model_validate(
            {
                "project_id": "shop",
                "requirements": [
                    _requirement("REQ-001", version=2, origin="CHG-001"),
                    _requirement("REQ-002"),
                    _requirement("REQ-003", status="rejected"),
                ],
            }  # fmt: skip
        ),
        architecture=ArchitectureTrace.model_validate(
            {
                "components": [
                    {"id": "CMP-001", "name": "Orders", "kind": "service"},
                    {"id": "CMP-002", "name": "Payments", "kind": "external"},
                    {"id": "CMP-003", "name": "Unused", "kind": "service"},
                ],  # fmt: skip
                "dependencies": [{"id": "DEP-001", "source": "CMP-001", "target": "CMP-002"}],
                "allocations": [
                    {"requirement_id": "REQ-001", "component_ids": ["CMP-001"], "trace": _link("REQ-001", 1)},
                    {"requirement_id": "REQ-009", "component_ids": ["CMP-001"], "trace": _link("REQ-009", None)},
                ],
            }
        ),
        dfx=DfxTrace.model_validate(
            {
                "requirements": [{"id": "DFX-001", "title": "Two zones", "trace": [_link("REQ-002")]}],
                "slos": [{"id": "SLO-001", "name": "Checkout", "dfx_id": "DFX-001"}],
                "failure_modes": [
                    {
                        "id": "FM-001",
                        "failure_mode": "primary lost",
                        "dfx_id": "DFX-001",
                        "rpn": 120,
                        "action_required": True,
                    }
                ],  # fmt: skip
            }
        ),
        specs={
            "api/specs/orders.json": ApiSpecTrace.model_validate(
                {
                    "name": "orders",
                    "component_id": "CMP-001",
                    "component_trace": [_link("CMP-001")],
                    "trace": {"POST /orders": [_link("REQ-001", 2)]},
                    "openapi": {
                        "paths": {
                            "/orders": {
                                "post": {"summary": "Create", "x-trace": ["REQ-001"]},
                                "get": {"summary": "List"},
                            }
                        }
                    },  # fmt: skip
                }
            )
        },
        security=SecurityTrace.model_validate(
            {
                "threats": [
                    {"id": "THR-001", "title": "Spoofing", "target_id": "orders:POST /orders", "cvss_score": 9.1}
                ],  # fmt: skip
                "mitigations": [
                    {
                        "id": "MIT-001",
                        "title": "Auth",
                        "status": "implemented",
                        "threat_ids": ["THR-001"],
                        "requirement_id": "REQ-002",
                        "trace": [_link("REQ-002")],
                    }
                ],  # fmt: skip
            }
        ),
        plan=PlanTrace.model_validate(
            {
                "tasks": [
                    {"id": "TSK-001", "title": "Build", "origin": "CMP-001", "trace": [_link("CMP-001")]},
                    {"id": "TSK-002", "title": "API", "origin": "orders:POST /orders", "depends_on": ["TSK-001"]},
                ],  # fmt: skip
                "risks": [{"id": "RSK-001", "title": "Outage", "origin": "FM-001", "trace": [_link("FM-001")]}],
            }
        ),
        code=CodeTrace.model_validate(
            {
                "artifacts": [
                    {"id": "ART-001", "path": "orders/api.py", "component_id": "CMP-001", "trace": [_link("CMP-001")]}
                ]
            }  # fmt: skip
        ),
        test=VerificationTrace.model_validate(
            {
                "cases": [
                    {"id": "TC-001", "title": "Pay", "requirement_ids": ["REQ-001"], "trace": [_link("REQ-001", 1)]},
                    {"id": "TC-002", "title": "Contract", "endpoint": "orders:POST /orders"},
                    {"id": "TC-003", "title": "Stray"},
                ],  # fmt: skip
                "defects": [{"id": "DEF-001", "title": "Bug", "status": "closed", "case_id": "TC-001"}],
            }
        ),
        releases={
            "release/REL-1.0.0.json": ReleaseView.model_validate(
                {
                    "release_id": "REL-1.0.0",
                    "version": "1.0.0",
                    "status": "approved",
                    "scope": {"requirement_ids": ["REQ-001"]},
                    "trace": [_link("REQ-001", 2, "releases")],
                }  # fmt: skip
            )
        },
    )
    for key, value in overrides.items():
        setattr(found, key, value)
    return found


def test_the_graph_has_every_stage_and_links_point_from_downstream_to_upstream() -> None:
    graph = logic.build_graph(sources())

    assert logic.sorted_ids(graph.nodes) == [
        "REQ-001", "REQ-002", "REQ-003", "CMP-001", "CMP-002", "CMP-003", "DEP-001", "DFX-001", "FM-001", "SLO-001",
        "orders:GET /orders", "orders:POST /orders", "MIT-001", "THR-001", "RSK-001", "TSK-001", "TSK-002", "ART-001",
        "DEF-001", "TC-001", "TC-002", "TC-003", "REL-1.0.0",
    ]  # fmt: skip
    edges = {(edge.source, edge.target, edge.relation, edge.tracked) for edge in graph.edges}
    assert ("CMP-001", "REQ-001", "derives_from", True) in edges  # the allocation's stored link
    assert ("orders:POST /orders", "REQ-001", "derives_from", True) in edges  # x-trace already linked: no duplicate
    assert ("orders:POST /orders", "REQ-001", "specified_by", False) not in edges
    assert ("TSK-002", "orders:POST /orders", "derives_from", False) in edges  # the task's origin
    assert ("TSK-002", "TSK-001", "depends_on", False) in edges
    assert ("THR-001", "orders:POST /orders", "threatens", False) in edges
    assert graph.upstream("TC-002") == {"orders:POST /orders", "REQ-001", "CMP-001", "REQ-009"}
    assert {"TSK-002", "TC-002", "THR-001", "MIT-001"} <= graph.downstream("orders:POST /orders")


def test_the_matrix_traces_each_active_requirement_forward_and_backward() -> None:
    matrix = logic.trace_matrix(logic.build_graph(sources()))
    rows = {row["requirement_id"]: row for row in matrix["rows"]}

    assert list(rows) == ["REQ-001", "REQ-002"]  # REQ-003 is rejected
    first = rows["REQ-001"]
    assert first["forward"]["CMP"] == ["CMP-001"] and first["forward"]["REL"] == ["REL-1.0.0"]
    assert first["forward"]["TC"] == ["TC-001", "TC-002"] and first["forward"]["THR"] == ["THR-001"]
    assert first["forward"]["TSK"] == ["TSK-001", "TSK-002"] and first["forward"]["ART"] == ["ART-001"]
    assert first["direct"] == ["CMP-001", "orders:POST /orders", "TC-001", "REL-1.0.0"]
    assert first["backward"] == {"origin": "CHG-001", "source": None} and first["missing"] == []
    second = rows["REQ-002"]
    assert second["forward"]["DFX"] == ["DFX-001"] and second["forward"]["SLO"] == ["SLO-001"]
    assert second["forward"]["MIT"] == ["MIT-001"] and second["missing"] == ["CMP", "TSK", "TC", "REL"]
    assert matrix["coverage"]["CMP"] == {"covered": 1, "total": 2, "percent": 50.0}
    assert matrix["coverage"]["ADR"] == {"covered": 0, "total": 2, "percent": 0.0}
    assert matrix["stage_counts"] == {"req": 3, "arch": 4, "dfx": 3, "api": 2, "sec": 2, "plan": 3, "code": 1,
                                      "test": 4, "rel": 1}  # fmt: skip
    assert [row["requirement_id"] for row in logic.trace_matrix(logic.build_graph(sources()),
                                                                 include_inactive=True)["rows"]] == [
        "REQ-001", "REQ-002", "REQ-003"]  # fmt: skip


def test_gaps_report_uncovered_requirements_orphans_broken_and_suspect_links() -> None:
    gaps = logic.trace_gaps(logic.build_graph(sources()))

    assert gaps["uncovered"] == {"CMP": ["REQ-002"], "TSK": ["REQ-002"], "TC": ["REQ-002"], "REL": ["REQ-002"]}
    # The external component is outside the system; the GET endpoint traces up through its spec's component.
    assert [item["id"] for item in gaps["orphans"]] == ["CMP-003", "TC-003"]
    assert [(item["source"], item["target"], item["reason"]) for item in gaps["broken_links"]] == [
        ("CMP-001", "REQ-009", "missing")
    ]
    assert [(item["source"], item["target"], item["linked_version"], item["current_version"])
            for item in gaps["suspect_links"]] == [("CMP-001", "REQ-001", 1, 2), ("TC-001", "REQ-001", 1, 2)]  # fmt: skip
    assert gaps["summary"] == {"requirements": 2, "uncovered": 4, "orphans": 2, "broken_links": 1,
                               "suspect_links": 2}  # fmt: skip


def test_impact_reaches_downstream_artifacts_and_the_releases_of_their_requirements() -> None:
    graph = logic.build_graph(sources())

    component = logic.impact(graph, "CMP-001")
    assert component["upstream"] == {"req": ["REQ-001", "REQ-009"]}
    assert component["downstream"] == {
        "arch": ["DEP-001"], "api": ["orders:GET /orders", "orders:POST /orders"], "sec": ["MIT-001", "THR-001"],
        "plan": ["TSK-001", "TSK-002"], "code": ["ART-001"], "test": ["TC-002"],
    }  # fmt: skip
    assert component["affected_releases"] == [{"release_id": "REL-1.0.0", "version": "1.0.0", "status": "approved"}]
    assert component["blast_radius"] == {"artifacts": 9, "stages": ["arch", "api", "sec", "plan", "code", "test"],
                                         "level": "medium"}  # fmt: skip
    leaf = logic.impact(graph, "TC-003")
    assert leaf["blast_radius"] == {"artifacts": 0, "stages": [], "level": "none"} and leaf["affected_releases"] == []
    assert logic.impact(graph, "DFX-001")["blast_radius"] == {"artifacts": 3, "stages": ["dfx", "plan"], "level": "low"}
    assert logic.impact(graph, "REQ-002")["blast_radius"]["level"] == "medium"
    gone = logic.impact(graph, "REQ-009")
    assert gone["artifact"] == {"id": "REQ-009", "stage": "req", "missing": True}
    assert gone["direct_dependents"] == ["CMP-001"]


def test_package_digest_is_order_independent_and_compare_finds_every_change() -> None:
    files = [logic.file_entry("b.json", "{}"), logic.file_entry("a.md", "# A\n")]
    same = [logic.file_entry("a.md", "# A\n"), logic.file_entry("b.json", "{}")]
    changed = [logic.file_entry("a.md", "# A!\n"), logic.file_entry("c.json", "[]")]

    assert files[1] == ManifestFile(path="a.md", sha256=hashlib.sha256(b"# A\n").hexdigest(), bytes=4)
    assert logic.package_digest(files) == logic.package_digest(same)
    assert logic.package_digest(files) != logic.package_digest(changed)
    assert logic.package_digest(files).startswith("sha256:") and len(logic.package_digest(files)) == 71
    assert logic.compare_files(files, changed) == {"modified": ["a.md"], "missing": ["b.json"], "extra": ["c.json"]}
    assert logic.file_entry("x", "é").bytes == 2  # UTF-8 bytes, not characters


def _signoff(number: int, who: str, verdict: str, version: str = "1.0.0") -> UatSignoff:
    return UatSignoff(id=f"UAT-{number:03d}", stakeholder=who, role="r", release_version=version,
                      verdict=verdict)  # type: ignore[arg-type]  # fmt: skip


def test_a_stakeholders_latest_signoff_counts() -> None:
    signoffs = [_signoff(1, "Ann", "rejected"), _signoff(2, "Bob", "conditional"), _signoff(3, "Ann", "approved"),
                _signoff(4, "Cy", "rejected", "0.9.0")]  # fmt: skip

    assert logic.uat_standing(signoffs, "1.0.0") == {
        "approved": ["Ann"], "rejected": [], "conditional": ["Bob"], "signoffs": ["UAT-003", "UAT-002"]
    }  # fmt: skip
    assert logic.uat_standing(signoffs, None)["rejected"] == ["Cy"]


def _release(**fields: Any) -> ReleaseView:
    return ReleaseView.model_validate({"release_id": "REL-1.0.0", "version": "1.0.0", **fields})


def test_release_checks_need_an_approved_release_with_a_current_passing_gate() -> None:
    gate = {"id": "GATE-001", "verdict": "pass", "input_revisions": {"test/test.json": 4, "dfx/dfx.json": 2}}

    def statuses(release: ReleaseView | None, revisions: dict[str, int | None]) -> list[str]:
        return [item["status"] for item in logic.release_checks(release, revisions)]

    assert statuses(None, {}) == ["fail", "fail"]
    assert statuses(_release(status="candidate"), {}) == ["fail", "fail"]
    assert statuses(_release(status="approved", gate_results=[gate]), {"test/test.json": 4, "dfx/dfx.json": 2}) == [
        "pass", "pass"]  # fmt: skip
    stale = logic.release_checks(_release(status="approved", gate_results=[gate]), {"test/test.json": 5})
    assert stale[1]["status"] == "fail" and "test/test.json changed since" in stale[1]["detail"]
    blocked = {"id": "GATE-002", "verdict": "blocked", "blockers": ["sec: fail"]}
    assert "GATE-002 verdict is blocked: sec: fail" in logic.release_checks(
        _release(status="approved", gate_results=[gate, blocked]), {})[1]["detail"]  # fmt: skip


def test_delivery_checks_cover_package_uat_runbook_and_broken_links() -> None:
    delivery = DeliveryDoc(project_id="shop", uat_signoffs=[_signoff(1, "Ann", "approved")],
                           runbook=RunbookRecord(path="delivery/handover-runbook.md", digest="sha256:x",
                                                 release_version="1.0.0", sources={}))  # fmt: skip
    integrity = {"package_id": "PKG-001", "file_count": 3, "valid": True, "manifest_consistent": True,
                 "modified": [], "missing": [], "extra": []}  # fmt: skip

    checks, warnings = logic.delivery_checks(delivery, "1.0.0", True, integrity, "1.0.0", 0)
    assert [item["status"] for item in checks] == ["pass"] * 6 and warnings == []

    tampered = {**integrity, "valid": False, "modified": ["req/requirements.json"], "extra": ["feedback/CHG-001.json"]}
    checks, _ = logic.delivery_checks(delivery, "1.1.0", False, tampered, "1.0.0", 2)
    assert {item["check_id"]: item["status"] for item in checks} == {
        "package.assembled": "fail", "package.integrity": "fail", "uat.approved": "fail",
        "uat.no_rejection": "pass", "runbook.generated": "fail", "trace.no_broken_links": "fail",
    }  # fmt: skip
    assert "modified: req/requirements.json; extra: feedback/CHG-001.json" in checks[1]["detail"]
    assert "bound to release 1.0.0, not 1.1.0" in checks[0]["detail"]

    rejected = delivery.model_copy(update={"uat_signoffs": [*delivery.uat_signoffs, _signoff(2, "Bob", "rejected"),
                                                            _signoff(3, "Cy", "conditional")]})  # fmt: skip
    checks, warnings = logic.delivery_checks(rejected, "1.0.0", True, None, None, 0)
    assert [item["status"] for item in checks[:4]] == ["fail", "fail", "pass", "fail"]
    assert warnings == ["Conditional UAT approval by Cy: track the conditions"]


def test_the_runbook_is_deterministic_and_reports_what_it_could_not_fill() -> None:
    full = sources()
    first, gaps = logic.render_runbook(full, full.releases["release/REL-1.0.0.json"], None, ["oncall@example.com"])
    again, _ = logic.render_runbook(full, full.releases["release/REL-1.0.0.json"], None, ["oncall@example.com"])

    assert first == again
    assert first.startswith("# Operational handover runbook: Web shop\n")
    for heading in ("1. Service overview", "2. Release", "3. Architecture", "4. Service level objectives",
                    "5. Failure modes and responses", "6. Security controls", "7. Rollout", "8. Rollback",
                    "9. User acceptance", "10. Contacts", "11. Open items"):  # fmt: skip
        assert f"\n## {heading}\n" in first
    assert "| FM-001 |" in first and "unmitigated" in first and "Unmitigated failure mode FM-001" in first
    assert "| MIT-001 | Auth | implemented | THR-001 |" in first
    assert "- Contact: oncall@example.com" in first and "- Stakeholder: Ann" in first
    assert gaps == ["rollout", "rollback", "uat"]

    empty, empty_gaps = logic.render_runbook(logic.Sources(), None, None, [])
    assert "_Not available: `project.json` does not exist or is unreadable._" in empty
    assert empty_gaps == ["overview", "release", "architecture", "slos", "failure_modes", "security", "rollout",
                          "rollback", "uat", "contacts"]  # fmt: skip


@pytest.mark.parametrize(
    ("versions", "expected"),
    [
        (["1.10.0", "1.2.0", "1.2.0-rc.1", "0.9.9"], ["0.9.9", "1.2.0-rc.1", "1.2.0", "1.10.0"]),
        (["2.0.0", "bad"], ["bad", "2.0.0"]),
    ],
)
def test_versions_sort_semantically(versions: list[str], expected: list[str]) -> None:
    assert sorted(versions, key=logic.version_key) == expected


def test_ids_sort_by_stage_then_number() -> None:
    assert logic.sorted_ids(["TC-010", "REQ-010", "REQ-002", "orders:GET /x", "CMP-001", "REL-1.0.0"]) == [
        "REQ-002", "REQ-010", "CMP-001", "orders:GET /x", "TC-010", "REL-1.0.0"]  # fmt: skip
