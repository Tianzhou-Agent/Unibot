"""The deterministic analyses of the three Build & Test SE AINAs (plan, code, test), without a host."""

from __future__ import annotations

import itertools
import json
import math
from datetime import date
from statistics import NormalDist
from typing import Any

import pytest

from unibot_plugins.se_code import logic as code
from unibot_plugins.se_code.models import Artifact, CodeDoc, Thresholds
from unibot_plugins.se_plan import logic as plan
from unibot_plugins.se_plan.models import Milestone, PlanDoc, Risk, Task
from unibot_plugins.se_test import logic as qa
from unibot_plugins.se_test.models import CaseItem, CaseResult, DefectItem, RunItem, VerificationDoc
from unibot_plugins.sekit import SeError
from unibot_plugins.sekit.contracts import (
    AcceptanceCriterion,
    ComponentView,
    LayerRulesView,
    LayerTransitionView,
    MitigationView,
    Requirement,
)

# --- PLAN: PERT ---------------------------------------------------------------------------------------------------


def test_pert_expected_duration_standard_deviation_and_variance() -> None:
    values = plan.pert(2, 4, 12)

    assert values["expected"] == 5.0  # (2 + 4*4 + 12) / 6
    assert values["std_dev"] == pytest.approx(10 / 6)
    assert values["variance"] == pytest.approx((10 / 6) ** 2)
    assert plan.check_estimate(2, 4, 12) is None
    assert plan.check_estimate(0, 1, 2) is not None and plan.check_estimate(3, 2, 4) is not None


def test_project_aggregate_adds_variances_and_uses_the_exact_normal_cdf() -> None:
    items = [plan.pert(2, 4, 12), plan.pert(1, 2, 3)]
    sd = math.sqrt((10 / 6) ** 2 + (2 / 6) ** 2)

    card = plan.aggregate(items, target_hours=8)

    assert card["mean_hours"] == 7.0 and card["std_dev_hours"] == round(sd, 4)
    assert card["z_score"] == round(1 / sd, 4)
    expected = 0.5 * (1 + math.erf((8 - 7) / sd / math.sqrt(2)))
    assert card["probability_within_target"] == round(expected, 6)
    assert card["probability_within_target"] == pytest.approx(NormalDist(7, sd).cdf(8), abs=1e-6)
    assert card["confidence_hours"]["p50"] == 7.0
    assert card["confidence_hours"]["p95"] == round(7 + NormalDist().inv_cdf(0.95) * sd, 4)
    assert card["confidence_hours"]["p80"] < card["confidence_hours"]["p90"] < card["confidence_hours"]["p95"]


def test_a_certain_estimate_has_a_step_probability() -> None:
    certain = [plan.pert(3, 3, 3)]

    assert plan.aggregate(certain, target_hours=3)["probability_within_target"] == 1.0
    assert plan.aggregate(certain, target_hours=2.9)["probability_within_target"] == 0.0
    assert plan.aggregate(certain, target_hours=None)["probability_within_target"] is None


# --- PLAN: Critical Path Method -----------------------------------------------------------------------------------


def test_cpm_forward_and_backward_pass_float_and_critical_path() -> None:
    schedule = plan.critical_path(
        [
            ("A", 3, []),
            ("B", 2, ["A"]),
            ("C", 4, ["A"]),
            ("D", 2, ["B", "C"]),
            ("E", 1, ["D"]),
            ("F", 1, []),
        ]
    )
    rows = {row["task_id"]: row for row in schedule["schedule"]}

    assert schedule["acyclic"] and schedule["project_duration_hours"] == 10
    assert schedule["critical_path"] == ["A", "C", "D", "E"]
    assert schedule["critical_task_ids"] == ["A", "C", "D", "E"]
    assert schedule["topological_order"] == ["A", "B", "C", "D", "E", "F"]
    assert (rows["B"]["early_start"], rows["B"]["early_finish"], rows["B"]["late_start"], rows["B"]["late_finish"]) == (
        3,
        5,
        5,
        7,
    )
    assert rows["B"]["total_float"] == 2 and rows["B"]["free_float"] == 2
    assert rows["D"]["early_start"] == 7 and rows["E"]["late_finish"] == 10
    assert rows["F"]["total_float"] == 9 and rows["F"]["free_float"] == 9 and not rows["F"]["critical"]


def test_cpm_reports_cycles_and_dangling_dependencies_instead_of_hanging() -> None:
    schedule = plan.critical_path(
        [("A", 1, ["C"]), ("B", 1, ["A"]), ("C", 1, ["B"]), ("D", 1, ["A", "GONE"]), ("E", 1, ["E"]), ("F", 1, [])]
    )

    assert not schedule["acyclic"]
    assert schedule["cycles"] == [["A", "B", "C", "A"], ["E", "E"]]
    assert schedule["cycle_task_ids"] == ["A", "B", "C", "E"]
    assert schedule["blocked_task_ids"] == ["D"]  # downstream of a cycle, not in one
    assert schedule["dangling_dependencies"] == [{"task_id": "D", "depends_on": "GONE"}]


def _task(task_id: str, hours: float, *depends: str, status: str = "todo") -> Task:
    return Task(id=task_id, title=task_id, optimistic=hours, most_likely=hours, pessimistic=hours,
                depends_on=list(depends), status=status)  # type: ignore[arg-type]  # fmt: skip


def test_sprints_respect_capacity_dependencies_and_float() -> None:
    tasks = [
        _task("TSK-001", 8),
        _task("TSK-002", 8, "TSK-001"),
        _task("TSK-003", 30),
        _task("TSK-004", 50),
        _task("TSK-005", 4, "TSK-004"),
        _task("TSK-006", 1, status="done"),
    ]
    doc = PlanDoc(project_id="p", tasks=tasks)
    floats = {row["task_id"]: row["total_float"] for row in plan.schedule_of(doc)["schedule"]}

    sprints, unscheduled = plan.plan_sprints(tasks, 40, None, floats)
    limited, beyond = plan.plan_sprints(tasks, 40, 1, floats)

    assert floats["TSK-003"] < floats["TSK-001"]  # TSK-003 has less slack, so it goes first
    assert sprints == [(["TSK-003", "TSK-001"], 38.0), (["TSK-002"], 8.0)]
    assert [item["task_id"] for item in unscheduled] == ["TSK-004", "TSK-005"]
    assert "exceeds the sprint capacity" in unscheduled[0]["reason"]
    assert unscheduled[1]["reason"] == "it depends on unscheduled tasks TSK-004"
    assert limited == [(["TSK-003", "TSK-001"], 38.0)]
    assert beyond[0] == {"task_id": "TSK-002", "reason": "it does not fit within max_sprints (1)"}


def test_a_dependency_and_its_dependent_share_a_sprint_when_both_fit() -> None:
    tasks = [_task("TSK-001", 4), _task("TSK-002", 4, "TSK-001"), _task("TSK-003", 4, "TSK-002")]

    sprints, unscheduled = plan.plan_sprints(tasks, 10, None, {})

    assert sprints == [(["TSK-001", "TSK-002"], 8.0), (["TSK-003"], 4.0)] and unscheduled == []


# --- PLAN: risks, milestone gate, Gantt -----------------------------------------------------------------------------


def _risk(risk_id: str, probability: int, impact: int, **extra: Any) -> Risk:
    return Risk(id=risk_id, title=risk_id, probability=probability, impact=impact, score=probability * impact, **extra)


def test_risk_heatmap_matrix_exposure_and_counts() -> None:
    risks = [
        _risk("RSK-001", 4, 5, owner="Ops"),
        _risk("RSK-002", 2, 3, owner="Ops", mitigation_plan="retry"),
        _risk("RSK-003", 5, 5, status="closed"),
        _risk("RSK-004", 3, 5, mitigation_plan="second vendor", status="mitigating"),
    ]

    card = plan.heatmap(risks, top=2)
    cell = {(row["impact"], c["probability"]): c for row in card["matrix"] for c in row["cells"]}

    assert [row["impact"] for row in card["matrix"]] == [5, 4, 3, 2, 1]
    assert cell[(5, 4)]["risk_ids"] == ["RSK-001"] and cell[(5, 4)]["level"] == "critical"
    assert cell[(5, 5)]["risk_ids"] == []  # closed risks leave the matrix
    assert cell[(3, 2)] == {"probability": 2, "score": 6, "level": "medium", "risk_ids": ["RSK-002"]}
    assert [row["risk_id"] for row in card["top_risks"]] == ["RSK-001", "RSK-004"]
    assert card["exposure"] == {
        "open_risks": 3,
        "total_open_score": 20 + 6 + 15,
        "by_level": {"critical": 2, "high": 0, "medium": 1, "low": 0},
        "critical_without_plan": ["RSK-001"],
    }
    assert card["by_status"] == {"closed": 1, "mitigating": 1, "open": 2}
    assert card["by_owner"] == {"Ops": 2, "unassigned": 1}


def test_milestone_gate_from_incomplete_through_fail_to_pass() -> None:
    doc = PlanDoc(project_id="p", tasks=[_task("TSK-001", 4), _task("TSK-002", 4, "TSK-001")])
    verdicts = [plan.milestone_card(doc)["verdict"]]
    doc.milestones.append(Milestone(id="MS-001", name="Beta", task_ids=["TSK-001", "TSK-002"]))
    open_card = plan.milestone_card(doc)
    for task in doc.tasks:
        task.status = "done"
    ready = plan.milestone_card(doc)
    doc.milestones[0].status = "achieved"
    passed = plan.milestone_card(doc)
    doc.risks.append(_risk("RSK-001", 5, 3))
    risky = plan.milestone_card(doc)
    doc.risks[0].mitigation_plan = "Pair the two engineers"
    doc.tasks[1].status = "blocked"
    regressed = plan.milestone_card(doc)
    doc.milestones[0].status = "missed"
    missed = plan.milestone_card(doc)

    assert verdicts == ["incomplete"]
    assert open_card["verdict"] == "fail"
    assert open_card["blockers"] == ["MS-001 Beta is not achieved: 2 required task(s) not done (TSK-001, TSK-002)"]
    assert ready["verdict"] == "incomplete" and ready["ready_to_achieve"]
    assert passed["verdict"] == "pass" and passed["blockers"] == []
    assert risky["verdict"] == "fail" and risky["blockers"] == [
        "RSK-001 critical risk (score 15) has no mitigation plan: RSK-001"
    ]
    assert regressed["blockers"] == ["MS-001 Beta is marked achieved but tasks are not done: TSK-002"]
    assert missed["blockers"] == ["MS-001 Beta was missed"]
    doc.milestones[0].required = False
    assert plan.milestone_card(doc)["verdict"] == "incomplete"  # nothing required: never a silent pass


def test_gantt_is_deterministic_mermaid_of_the_cpm_schedule() -> None:
    doc = PlanDoc(
        project_id="p",
        tasks=[_task("TSK-001", 8, status="done"), _task("TSK-002", 4, "TSK-001"), _task("TSK-003", 2)],
        milestones=[Milestone(id="MS-001", name="Beta: core", task_ids=["TSK-001", "TSK-002"])],
    )
    doc.tasks[1].status = "in_progress"
    doc.tasks[2].title = "Docs; #1"

    chart = plan.render_gantt("Plan of shop", doc, plan.schedule_of(doc), date(2026, 12, 7), 8)

    assert chart == plan.render_gantt("Plan of shop", doc, plan.schedule_of(doc), date(2026, 12, 7), 8)
    assert chart.splitlines() == [
        "gantt",
        "    title Plan of shop",
        "    dateFormat YYYY-MM-DD HH:mm",
        "    axisFormat %Y-%m-%d",
        "    section MS-001 Beta core",
        "    TSK-001 TSK-001 :crit, done, tsk001, 2026-12-07 00:00, 2026-12-08 00:00",
        "    TSK-002 TSK-002 :crit, active, tsk002, 2026-12-08 00:00, 2026-12-08 12:00",
        "    section Unassigned",
        "    TSK-003 Docs 1 :tsk003, 2026-12-07 00:00, 2026-12-07 06:00",
        "    section Milestones",
        "    MS-001 Beta core :milestone, ms001, 2026-12-08 12:00, 0d",
    ]


# --- CODE: metrics ------------------------------------------------------------------------------------------------

SAMPLE = """
def route(order, user, items):
    if order and user:
        for item in items:
            if item.price > 0:
                pass
    elif order:
        return 1
    return [x for x in items if x]


class Repo:
    def get(self, key, default=None, *args, **kwargs):
        try:
            return key
        except KeyError:
            return default

    def kind(self, value):
        match value:
            case 1:
                return "one"
            case [x, y] if x > y:
                return "pair"
            case _:
                return "other"
"""


def test_mccabe_complexity_nesting_and_parameters_per_function() -> None:
    functions, module = code.analyze_python(SAMPLE)
    by_name = {item.name: item for item in functions}

    assert [item.name for item in functions] == ["route", "Repo.get", "Repo.kind"]
    # 1 + if + 'and' + for + if + elif + comprehension for + comprehension if
    assert by_name["route"].complexity == 8
    assert by_name["route"].max_nesting == 3  # if > for > if; elif adds no level
    assert by_name["route"].parameters == 3
    assert by_name["Repo.get"].complexity == 2 and by_name["Repo.get"].parameters == 4  # self excluded
    assert by_name["Repo.kind"].complexity == 3  # two cases; the catch-all adds nothing
    assert by_name["Repo.kind"].max_nesting == 1
    assert module.functions == 3 and module.max_complexity == 8 and module.total_complexity == 13
    assert module.mean_complexity == round(13 / 3, 2)


def test_halstead_volume_and_maintainability_index_by_the_formula() -> None:
    functions, module = code.analyze_python("def add(a, b):\n    return a + b\n")
    (add,) = functions

    # operators: Add, return (n1 = 2, N1 = 2); operands: a, b as parameters and names (n2 = 2, N2 = 4)
    assert code.halstead(code.parse_python("def add(a, b):\n    return a + b\n").body[0]) == {
        "distinct_operators": 2,
        "distinct_operands": 2,
        "total_operators": 2,
        "total_operands": 4,
        "volume": 12.0,  # N log2 n = 6 * log2(4)
    }
    expected = round((171 - 5.2 * math.log(12) - 0.23 * 1 - 16.2 * math.log(2)) * 100 / 171, 2)
    assert add.halstead_volume == 12.0 and add.lines == 2 and add.maintainability_index == expected
    assert 0 <= module.maintainability_index <= 100
    assert code.maintainability_index(1e12, 500, 100_000) == 0.0  # clamped at zero


def test_metric_findings_follow_the_thresholds() -> None:
    functions, module = code.analyze_python(SAMPLE)
    artifact = Artifact(id="ART-001", path="src/repo.py", functions=functions, module_metrics=module)

    default = code.metric_findings(artifact, Thresholds())
    strict = code.metric_findings(artifact, Thresholds(max_complexity=5, max_nesting=2, min_maintainability=99))

    assert default == []
    assert [(item["rule_id"], item["fingerprint"]) for item in strict] == [
        ("CPLX-001", "CPLX-001:src/repo.py:route"),
        ("NEST-001", "NEST-001:src/repo.py:route"),
        ("MI-001", "MI-001:src/repo.py:module"),
    ]
    assert strict[0]["message"] == "route has cyclomatic complexity 8 (max 5)" and strict[0]["severity"] == "high"


def test_invalid_python_is_a_domain_error() -> None:
    with pytest.raises(SeError, match="not valid Python \\(line 1"):
        code.analyze_python("def broken(:\n")


# --- CODE: import layering ----------------------------------------------------------------------------------------


def test_module_names_and_import_edges_with_relative_imports() -> None:
    source = "import os\nfrom ..db import session\nfrom . import models\nfrom .service import *\n"

    assert code.module_name("src/orders/api.py") == "orders.api"
    assert code.module_name("orders/__init__.py") == "orders"
    assert code.import_edges(source, "shop.orders.api", is_package=False) == [
        (1, "os"),
        (2, "shop.db.session"),
        (3, "shop.orders.models"),
        (4, "shop.orders.service"),
    ]
    assert code.import_edges("from . import x", "shop.orders", is_package=True) == [(1, "shop.orders.x")]


def test_import_layer_rules_undeclared_dependencies_and_exceptions() -> None:
    components = {
        "CMP-001": ComponentView(id="CMP-001", layer="presentation"),
        "CMP-002": ComponentView(id="CMP-002", layer="application"),
        "CMP-003": ComponentView(id="CMP-003", layer="domain"),
        "CMP-004": ComponentView(id="CMP-004", layer="infrastructure"),
        "CMP-005": ComponentView(id="CMP-005", layer=""),
    }
    mapping = {"shop.web": "CMP-001", "shop.orders": "CMP-002", "shop.model": "CMP-003", "shop.db": "CMP-004",
               "vendor": "CMP-005"}  # fmt: skip
    edges = [
        ("shop/orders/api.py", 1, "CMP-002", "shop.web.views"),  # upward
        ("shop/orders/api.py", 2, "CMP-002", "shop.db.session"),  # skips domain (strict only)
        ("shop/orders/api.py", 3, "CMP-002", "shop.model.order"),  # allowed and declared
        ("shop/orders/api.py", 4, "CMP-002", "requests"),  # external
        ("shop/orders/api.py", 5, "CMP-002", "shop.orders.service"),  # inside the component
        ("shop/orders/api.py", 6, "CMP-002", "vendor.sdk"),  # unlayered
    ]
    declared = {("CMP-002", "CMP-003"), ("CMP-002", "CMP-004")}

    relaxed = code.check_imports(edges, mapping, components, LayerRulesView(), declared)
    strict = code.check_imports(edges, mapping, components, LayerRulesView(mode="strict"), declared)
    excepted = code.check_imports(
        edges, mapping, components,
        LayerRulesView(allowed_transitions=[LayerTransitionView(source_layer="application", target_layer="presentation")]),
        declared,
    )  # fmt: skip

    assert [(row["line"], row["rule"]) for row in relaxed["violations"]] == [(1, "upward_dependency")]
    assert [(row["line"], row["rule"]) for row in strict["violations"]] == [
        (1, "upward_dependency"),
        (2, "skips_layer"),
    ]
    assert excepted["violations"] == []
    assert [row["line"] for row in relaxed["undeclared"]] == [1, 6]
    assert relaxed["external_imports"] == 1 and relaxed["checked_edges"] == 4
    assert relaxed["unlayered_components"] == ["CMP-005"]


# --- CODE: secrets ------------------------------------------------------------------------------------------------

AWS = "AKIA" + "Z7QW3RTY5UIO2PLK"
GITHUB = "ghp_" + "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zAb7c"
GITLAB = "glpat-" + "x1Y2z3A4b5C6d7E8f9G0"
SLACK = "xoxb-" + "1234567890-abcdefghij"
AWS_SECRET = "wJalrXUtnFEMI/K7MDENG/bPxRfiCYzz9Q3kLm1N"
DB_PASSWORD = "Sup3rS3cret"
PASSWORD = "Tr0ub4dor&3"
ENTROPIC = "Zx9QpL2mN8vR4tY6uW1eK3sD"
KEY_BODY = "MIIEowIBAAKCAQEA7bq9s1Lk3Nc"
SECRET_SOURCE = f'''
ACCESS_KEY = "{AWS}"
aws_secret_access_key = "{AWS_SECRET}"
TOKEN = "{GITHUB}"
CI = "{GITLAB}"
HOOK = "{SLACK}"
DATABASE_URL = "postgresql://orders:{DB_PASSWORD}@db.internal:5432/orders"
password = "{PASSWORD}"
signing = "{ENTROPIC}"
PEM = """-----BEGIN RSA PRIVATE KEY-----
{KEY_BODY}
-----END RSA PRIVATE KEY-----"""
safe = "changeme-placeholder"
from_env = os.environ["API_TOKEN"]
api_key = "${{API_KEY}}"
label = "abcdefghijklmnopqrstuvwxyz"
'''
RAW_SECRETS = [AWS, GITHUB, GITLAB, SLACK, AWS_SECRET, DB_PASSWORD, PASSWORD, ENTROPIC, KEY_BODY]


def test_secret_scanner_finds_every_rule_and_redacts_every_value() -> None:
    found = code.scan_secrets(SECRET_SOURCE)
    dumped = json.dumps(found)

    assert [(row["rule_id"], row["line"]) for row in found] == [
        ("SECRET-001", 2),
        ("SECRET-002", 3),
        ("SECRET-003", 4),
        ("SECRET-005", 5),
        ("SECRET-006", 6),
        ("SECRET-007", 7),
        ("SECRET-008", 8),
        ("SECRET-010", 9),
        ("SECRET-009", 10),
    ]
    assert [row["redacted"] for row in found[:5]] == ["AKIA****", "****", "ghp_****", "glpat-****", "xoxb-****"]
    assert found[5]["excerpt"] == 'DATABASE_URL = "postgresql://orders:****@db.internal:5432/orders"'
    assert found[7]["entropy"] >= code.ENTROPY_THRESHOLD
    assert found[8]["redacted"] == "-----BEGIN RSA PRIVATE KEY----- ****"
    assert not any(secret in dumped for secret in RAW_SECRETS)
    scrubbed = code.scrub(SECRET_SOURCE)
    assert not any(secret in scrubbed for secret in RAW_SECRETS)
    assert 'safe = "changeme-placeholder"' in scrubbed and "${API_KEY}" in scrubbed  # placeholders are no secrets


def test_entropy_rule_needs_mixed_characters_and_high_entropy() -> None:
    assert code.shannon_entropy("aaaa") == 0.0
    assert code.shannon_entropy("abcd") == 2.0
    assert code.scan_secrets('x = "abcdefghijklmnopqrstuvwxyz"') == []  # no digits or capitals
    assert code.scan_secrets('x = "AAAAAAAAAAAAbbbbbbbbbbbb1111"') == []  # low entropy
    assert code.mask("AKIAZZZZ", 4) == "AKIA****" and code.mask("hunter22", 0) == "****"


# --- CODE: technical debt, finding sync, gate ---------------------------------------------------------------------

DEBT = (
    """import json  # noqa: F401
value: int = "x"  # type: ignore[assignment]


def load(path):
    # TODO: stream large files
    try:
        return json.load(open(path))
    except:
        pass
    try:
        return 1
    except Exception:
        return None
    try:
        return 2
    except Exception:
        raise


# FIXME handle unicode
# HACK: retry twice
x = 1  # XXX magic number
"""
    + "y = '"
    + "a" * 130
    + "'\n"
)


def test_tech_debt_markers_suppressions_except_clauses_and_long_lines() -> None:
    found = code.scan_tech_debt(DEBT, max_line_length=120, max_file_lines=20, python=True)

    assert [(row["rule_id"], row["severity"], row["line"]) for row in found] == [
        ("DEBT-NOQA", "low", 1),
        ("DEBT-TYPEIGNORE", "low", 2),
        ("DEBT-TODO", "info", 6),
        ("EXC-001", "medium", 9),
        ("EXC-002", "low", 13),
        ("DEBT-FIXME", "low", 21),
        ("DEBT-HACK", "medium", 22),
        ("DEBT-XXX", "medium", 23),
        ("STYLE-001", "info", 24),
        ("STYLE-002", "low", None),
    ]
    assert found[2]["message"] == "TODO marker: stream large files"
    assert found[8]["message"] == "1 line(s) exceed 120 characters (first at line 24)"


def test_findings_are_created_auto_fixed_reopened_and_decisions_kept() -> None:
    doc = CodeDoc(project_id="p")
    artifact = Artifact(id="ART-001", path="a.py", source_digest="sha256:" + "1" * 64)
    doc.artifacts.append(artifact)

    def candidate(key: str) -> dict[str, Any]:
        return {"rule_id": "DEBT-TODO", "category": "tech_debt", "severity": "info", "line": 1,
                "fingerprint": f"DEBT-TODO:a.py:{key}", "message": f"TODO {key}"}  # fmt: skip

    first = code.sync_findings(doc, artifact, "tech_debt", [candidate("1"), candidate("2")])
    doc.findings[1].status = "wont_fix"
    second = code.sync_findings(doc, artifact, "tech_debt", [])
    third = code.sync_findings(doc, artifact, "tech_debt", [candidate("1"), candidate("2")])

    assert first["created"] == ["FND-001", "FND-002"]
    assert second["auto_fixed"] == ["FND-001"] and doc.findings[1].status == "wont_fix"
    assert third["reopened"] == ["FND-001"] and third["unchanged"] == ["FND-002"]
    assert [change.to_status for change in doc.findings[0].history] == ["fixed", "open"]


def test_quality_gate_blockers_and_thresholds() -> None:
    doc = CodeDoc(project_id="p")
    assert code.quality_card(doc)["verdict"] == "incomplete"
    doc.artifacts.append(Artifact(id="ART-001", path="a.py", analyses={"secrets": "sha256:x"}))
    doc.artifacts.append(Artifact(id="ART-002", path="b.py"))

    def finding(finding_id: str, category: str, severity: str, status: str = "open") -> Any:
        from unibot_plugins.se_code.models import Finding

        return Finding.model_validate({"id": finding_id, "path": "a.py", "line": 3, "category": category,
                                       "rule_id": "R", "severity": severity, "message": "m", "status": status})  # fmt: skip

    unanalyzed = code.quality_card(doc)
    doc.findings += [
        finding("FND-001", "secret", "critical"),
        finding("FND-002", "layer_violation", "high"),
        finding("FND-003", "correctness", "high"),
        finding("FND-004", "complexity", "high"),
        finding("FND-005", "security", "critical", status="false_positive"),
    ]
    failing = code.quality_card(doc)
    doc.thresholds = Thresholds(fail_on_secrets=False, fail_on_layer_violations=False, max_high_findings=1)
    relaxed = code.quality_card(doc)

    assert unanalyzed["verdict"] == "incomplete" and unanalyzed["unanalyzed_artifacts"] == ["ART-002"]
    assert failing["verdict"] == "fail" and len(failing["blockers"]) == 4
    assert failing["blockers"][0].endswith("(hard-coded secret)") and failing["blockers"][3].startswith("1 open high")
    assert relaxed["blockers"] == ["FND-004 R at a.py:3: m (threshold breach)"]


# --- TEST: design techniques --------------------------------------------------------------------------------------


def test_gwt_cases_are_positive_and_negative_per_criterion() -> None:
    requirement = Requirement(
        id="REQ-001", kind="functional", title="Checkout", text="The shop shall check out.", priority="must",
        acceptance_criteria=[AcceptanceCriterion(given="Given a cart with items", when="the user pays",
                                                 then="Then an order is created")],
    )  # fmt: skip

    positive, negative = qa.gwt_cases(requirement)

    assert positive["origin"] == "gwt:REQ-001:1:positive" and negative["origin"] == "gwt:REQ-001:1:negative"
    assert positive["preconditions"] == ["Given a cart with items"] and positive["steps"] == ["When the user pays"]
    assert positive["expected_result"] == "Then an order is created"
    assert positive["kind"] == "e2e" and positive["priority"] == "high"
    assert negative["preconditions"] == ["Not given: a cart with items"]
    assert "does not happen" in negative["expected_result"]


def test_boundary_values_and_partitions_for_numbers_strings_and_enums() -> None:
    integers = qa.boundary_values("integer", min_value=1, max_value=100)
    decimals = qa.boundary_values("number", min_value=0, max_value=1, step=0.1)
    text = qa.boundary_values("string", min_length=0, max_length=3)
    options = qa.boundary_values("enum", values=["card", "paypal"])

    assert integers["valid_boundaries"] == [1, 2, 99, 100] and integers["nominal"] == [50]
    assert integers["invalid"] == [0, 101]
    assert [item["partition"] for item in integers["partitions"]] == ["below_minimum", "in_range", "above_maximum"]
    assert decimals["valid_boundaries"] == [0.0, 0.1, 0.9, 1.0] and decimals["invalid"] == [-0.1, 1.1]
    assert decimals["nominal"] == [0.5]
    assert [item["length"] for item in text["valid_boundaries"]] == [0, 1, 2, 3]
    assert [item["length"] for item in text["invalid"]] == [4]  # no negative length
    assert options["invalid"] == [None, "", "CARD", "__invalid__"]
    assert {item["expected"] for item in integers["test_values"]} == {"accept", "reject"}
    for kind, arguments, message in (
        ("integer", {"min_value": 5, "max_value": 1}, "greater than"),
        ("integer", {"min_value": 1.5, "max_value": 3}, "whole"),
        ("number", {"min_value": 1}, "needs min_value and max_value"),
        ("enum", {"values": ["a", "a"]}, "unique"),
    ):
        with pytest.raises(SeError, match=message):
            qa.boundary_values(kind, **arguments)


def _pairs(rows: list[dict[str, Any]], names: list[str]) -> set[tuple[str, Any, str, Any]]:
    return {(a, row[a], b, row[b]) for row in rows for a, b in itertools.combinations(names, 2)}


@pytest.mark.parametrize(
    "parameters",
    [
        [("browser", ["chrome", "firefox", "safari"]), ("os", ["linux", "mac", "windows"]),
         ("locale", ["en", "de", "zh"]), ("payment", ["card", "paypal", "invoice"])],
        [("a", [1, 2]), ("b", [True, False]), ("c", ["x", "y", "z", "w"]), ("d", [0.5]), ("e", ["p", "q", "r"])],
        [("x", list(range(5))), ("y", list(range(4)))],
    ],
)  # fmt: skip
def test_pairwise_covers_every_pair_deterministically(parameters: list[tuple[str, list[Any]]]) -> None:
    names = [name for name, _ in parameters]
    expected = {
        (a, va, b, vb)
        for (a, values_a), (b, values_b) in itertools.combinations(parameters, 2)
        for va in values_a
        for vb in values_b
    }

    matrix = qa.pairwise(parameters)

    assert matrix == qa.pairwise(parameters)
    assert _pairs(matrix["rows"], names) >= expected
    assert matrix["stats"]["total_pairs"] == matrix["stats"]["covered_pairs"] == len(expected)
    assert matrix["stats"]["pair_coverage_percent"] == 100.0
    exhaustive = math.prod(len(values) for _, values in parameters)
    assert matrix["stats"]["exhaustive_combinations"] == exhaustive
    assert len(matrix["rows"]) <= exhaustive and all(list(row) == names for row in matrix["rows"])


def test_pairwise_shrinks_the_matrix_and_rejects_bad_input() -> None:
    four = [(f"p{index}", ["a", "b", "c"]) for index in range(4)]

    assert len(qa.pairwise(four)["rows"]) <= 10  # 81 exhaustive combinations
    assert len(qa.pairwise([("x", list(range(5))), ("y", list(range(4)))])["rows"]) == 20  # two parameters: all
    for bad, message in (([("a", [1])], "at least two"), ([("a", [1]), ("a", [2])], "unique"),
                         ([("a", [1, 1]), ("b", [2])], "duplicate")):  # fmt: skip
        with pytest.raises(SeError, match=message):
            qa.pairwise(bad)


OPENAPI: dict[str, Any] = {
    "openapi": "3.1.0",
    "security": [{"bearer": []}],
    "components": {"securitySchemes": {"bearer": {"type": "http", "scheme": "bearer"}}},
    "paths": {
        "/orders": {
            "post": {"requestBody": {"content": {}}, "responses": {"201": {}, "400": {}}, "x-trace": ["REQ-001"]},
            "get": {"security": [], "responses": {"200": {}}},
        },
        "/orders/{orderId}": {
            "get": {"parameters": [{"name": "orderId", "in": "path"}], "responses": {"200": {}, "401": {}},
                    "x-trace": ["REQ-002", "DFX-001"]},
        },
    },
}  # fmt: skip


def test_contract_cases_per_operation() -> None:
    cases = qa.contract_cases("orders", OPENAPI)

    assert [item["origin"] for item in cases] == [
        "contract:orders:GET /orders:happy",
        "contract:orders:POST /orders:happy",
        "contract:orders:POST /orders:invalid_payload",
        "contract:orders:POST /orders:unauthenticated",
        "contract:orders:GET /orders/{orderId}:happy",
        "contract:orders:GET /orders/{orderId}:unauthenticated",
        "contract:orders:GET /orders/{orderId}:not_found",
    ]
    assert [item["documented"] for item in cases] == [True, True, True, False, True, True, False]
    assert cases[1]["expected_result"].startswith("Status 201") and cases[1]["requirement_ids"] == ["REQ-001"]
    assert cases[4]["requirement_ids"] == ["REQ-002"] and cases[4]["dfx_ids"] == ["DFX-001"]
    assert all(item["kind"] == "contract" for item in cases)


# --- TEST: evidence and the exit criteria -------------------------------------------------------------------------

BUILD_1, BUILD_2 = "sha256:" + "1" * 64, "sha256:" + "2" * 64


def _requirement(requirement_id: str) -> Requirement:
    return Requirement(id=requirement_id, kind="functional", title=requirement_id, text="The shop shall work.")


def _run(run_id: str, build: str, **results: str) -> RunItem:
    return RunItem(id=run_id, build_digest=build,
                   results=[CaseResult(case_id=case.replace("_", "-"), status=status) for case, status in results.items()])  # type: ignore[arg-type]  # fmt: skip


def test_only_runs_of_the_latest_build_count() -> None:
    doc = VerificationDoc(project_id="p")
    doc.runs = [_run("RUN-001", BUILD_1, TC_001="pass", TC_002="pass"), _run("RUN-002", BUILD_2, TC_001="fail"),
                _run("RUN-003", BUILD_2, TC_001="pass")]  # fmt: skip

    latest, results = qa.current_results(doc)

    assert latest is not None and latest.id == "RUN-003"
    assert results == {"TC-001": ("pass", "RUN-003")}  # TC-002 passed only on the older build


def test_exit_criteria_never_pass_on_designed_cases_alone() -> None:
    requirement = _requirement("REQ-001")
    control = MitigationView(id="MIT-001", title="WAF", status="implemented")
    cases = [
        CaseItem(id="TC-001", title="ok", kind="e2e", expected_result="ok", requirement_ids=["REQ-001"]),
        CaseItem(id="TC-002", title="waf", kind="security", expected_result="blocked", mitigation_ids=["MIT-001"]),
    ]
    doc = VerificationDoc(project_id="p")
    empty = qa.exit_card(doc, [requirement], [], [control])
    doc.cases = cases
    designed = qa.exit_card(doc, [requirement], [], [control])
    doc.runs.append(_run("RUN-001", BUILD_1, TC_001="pass", TC_002="fail"))
    failing = qa.exit_card(doc, [requirement], [], [control])
    doc.runs.append(_run("RUN-002", BUILD_1, TC_002="pass"))
    doc.defects.append(DefectItem(id="DEF-001", title="WAF bypass", severity="S2", owner="Sec"))
    defect = qa.exit_card(doc, [requirement], [], [control])
    doc.defects[0].status = "closed"
    passed = qa.exit_card(doc, [requirement], [], [control])
    uncovered = qa.exit_card(doc, [requirement, _requirement("REQ-002")], [], [control])
    doc.cases.append(CaseItem(id="TC-003", title="new", kind="unit", expected_result="ok"))
    unexecuted = qa.exit_card(doc, [requirement], [], [control])
    doc.runs.append(_run("RUN-003", BUILD_2, TC_003="pass"))
    new_build = qa.exit_card(doc, [requirement], [], [control])

    assert empty["verdict"] == designed["verdict"] == "incomplete" and designed["blockers"] == []
    assert "are not evidence" in designed["summary"]
    assert failing["verdict"] == "fail" and failing["blockers"][0] == "TC-002 fail in RUN-001: waf"
    assert "security controls in force is 0.0%" in failing["blockers"][1]
    assert defect["verdict"] == "fail" and defect["blockers"] == ["DEF-001 S2 defect is open: WAF bypass"]
    assert passed["verdict"] == "pass" and passed["coverage"]["requirements"]["verified_percent"] == 100.0
    assert uncovered["verdict"] == "fail" and "not verified REQ-002" in uncovered["blockers"][0]
    assert unexecuted["verdict"] == "incomplete" and unexecuted["unexecuted_cases"] == ["TC-003"]
    assert new_build["verdict"] == "fail" and new_build["current_build"] == BUILD_2  # BUILD_1 results expire
