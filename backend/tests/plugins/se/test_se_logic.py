"""The deterministic analyses of the three pilot SE AINAs, without a host."""

from __future__ import annotations

from collections import Counter

import pytest

from unibot_plugins.se_dfx import logic as dfx
from unibot_plugins.se_dfx.models import Assessment, DfxDoc, DfxRequirement, FailureMode
from unibot_plugins.se_rel import logic as rel
from unibot_plugins.se_rel.models import Migration, ReleaseDoc, Waiver
from unibot_plugins.se_req import logic as req
from unibot_plugins.sekit import SeError
from unibot_plugins.sekit.contracts import (
    AcceptanceCriterion,
    GateSignal,
    Requirement,
    RequirementDiff,
    RequirementRef,
    Slo,
    StageGates,
    WsjfScore,
)


def _req(text: str, *, kind: str = "functional", item_id: str = "REQ-001", **extra: object) -> Requirement:
    return Requirement(id=item_id, kind=kind, title=extra.pop("title", "T"), text=text, **extra)  # type: ignore[arg-type]


# --- REQ ------------------------------------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "pattern"),
    [
        ("The payment service shall store every order.", "ubiquitous"),
        ("When the user submits the cart, the checkout service shall create an order.", "event_driven"),
        ("While the system is in maintenance mode, the API shall return 503.", "state_driven"),
        ("Where SSO is enabled, the portal shall redirect to the identity provider.", "optional_feature"),
        ("If the card is declined, then the checkout service shall show the reason.", "unwanted_behaviour"),
        ("If the card is declined the service shall retry.", "unclassified"),
        ("While degraded, when a request arrives, the gateway shall shed load.", "complex"),
        ("Users can pay with cards.", "unclassified"),
    ],
)
def test_ears_patterns(text: str, pattern: str) -> None:
    assert req.ears_pattern(text) == pattern


def test_lint_reports_each_rule_with_its_id() -> None:
    vague = _req("The UI should be fast and user-friendly and/or simple, and it shall log and shall alert.")
    nfr = _req("The API shall respond quickly.", kind="non_functional", item_id="REQ-002")
    good = _req(
        "The API shall respond within 200 ms at p95.",
        kind="non_functional",
        item_id="REQ-003",
        nfr_category="performance_efficiency",
        acceptance_criteria=[AcceptanceCriterion(given="normal load", when="a request arrives", then="p95 <= 200 ms")],
    )

    rules = {item.id: sorted(finding.rule_id for finding in req.lint(item)) for item in (vague, nfr, good)}
    weak = next(finding for finding in req.lint(vague) if finding.rule_id == "AMB-001")

    assert rules == {
        "REQ-001": ["AC-001", "AMB-001", "AMB-002", "ATOM-001"],
        "REQ-002": ["AC-001", "AMB-001", "NFR-001", "NFR-002"],
        "REQ-003": [],
    }
    assert weak.message.endswith("fast, should, simple, user-friendly")
    assert req.lint(_req("Users pay."))[0].rule_id == "EARS-001"


def test_duplicates_by_token_jaccard() -> None:
    items = [
        _req("The shop shall send an order confirmation email to the customer.", item_id="REQ-001"),
        _req("The shop shall email the customer an order confirmation.", item_id="REQ-002"),
        _req("The warehouse shall reserve stock for each order line.", item_id="REQ-003"),
    ]

    pairs = req.duplicate_pairs(items, 0.5)

    assert [(pair["first"], pair["second"]) for pair in pairs] == [("REQ-001", "REQ-002")]
    # {t, shop, order, confirmation, email, customer} shared; "send" only in REQ-001 (stopwords dropped).
    assert pairs[0]["similarity"] == pytest.approx(6 / 7, abs=1e-3)
    assert req.jaccard(frozenset(), frozenset()) == 0.0


def test_nfr_classification_by_keywords() -> None:
    latency = _req("The API shall answer within 200 ms at p95 under peak load.", kind="non_functional")
    uptime = _req("The service shall have 99.95% availability with automatic failover.", kind="non_functional")
    nothing = _req("The thing shall be nice.", kind="non_functional")

    assert req.infer_category(latency)[0] == "performance_efficiency"
    assert req.infer_category(uptime)[0] == "reliability"
    assert req.infer_category(nothing) == (None, {})
    assert req.DFX_DIMENSIONS["reliability"] == ["reliability", "availability"]


def test_wsjf_and_moscow_within_the_must_budget() -> None:
    def scored(item_id: str, value: int, size: int) -> Requirement:
        score = req.wsjf(value, value, value, size)
        return _req("x", item_id=item_id).model_copy(
            update={
                "wsjf": WsjfScore(
                    business_value=value, time_criticality=value, risk_reduction=value, size=size, score=score
                )
            }
        )

    items = [scored("REQ-001", 8, 2), scored("REQ-002", 5, 5), scored("REQ-003", 13, 8), scored("REQ-004", 3, 5)]
    assigned, summary = req.assign_moscow(items, 60)

    assert req.wsjf(8, 5, 3, 4) == 4.0
    # WSJF: REQ-001 12.0, REQ-003 4.875, REQ-002 3.0, REQ-004 1.8; total effort 20, Must budget 12.
    assert summary["ranking"] == ["REQ-001", "REQ-003", "REQ-002", "REQ-004"]
    assert assigned == {"REQ-001": "must", "REQ-003": "must", "REQ-002": "should", "REQ-004": "could"}
    assert summary["must_effort"] == 10 and summary["must_effort_percent"] == 50.0 and summary["budget_ok"]


# --- DFX ------------------------------------------------------------------------------------------------------------


def test_checklist_has_48_checks_six_per_dimension() -> None:
    checks = dfx.checklist()

    assert len(checks) == 48 and len({item.id for item in checks}) == 48
    assert Counter(item.dimension for item in checks) == {dimension: 6 for dimension in dfx.DIMENSIONS}
    databases = dfx.select_checks(["availability"], ["database"])
    assert [item.id for item in databases] == ["AVL-01", "AVL-03", "AVL-05"]


def test_availability_formulas() -> None:
    assert dfx.series([0.999, 0.999]) == pytest.approx(0.998001)
    assert dfx.parallel([0.99, 0.99]) == pytest.approx(0.9999)
    assert dfx.k_of_n(0.99, 2, 3) == pytest.approx(0.999702)
    assert dfx.k_of_n(0.9, 1, 1) == pytest.approx(0.9)
    assert dfx.from_mtbf(999, 1) == pytest.approx(0.999)
    summary = dfx.availability_summary(0.999)
    assert summary["downtime_minutes_per_month"] == 43.2
    assert summary["downtime_minutes_per_year"] == 525.6
    assert summary["nines"] == 3.0
    assert dfx.availability_summary(1.0)["nines"] is None


def test_capacity_by_littles_law_with_headroom_and_growth() -> None:
    plan = dfx.capacity_plan(
        qps=1000,
        latency_ms=200,
        concurrency_per_instance=50,
        target_utilization=0.8,
        headroom_instances=1,
        growth_rate_per_period=0.1,
        horizon_periods=2,
    )

    assert plan["in_flight_requests"] == 200 and plan["instances"] == 5 and plan["instances_with_headroom"] == 6
    assert [row["instances"] for row in plan["projection"]] == [5, 6, 7]  # 200/40, 220/40, 242/40
    assert plan["peak_instances_with_headroom"] == 8


def test_error_budget_and_burn_rate_alerts() -> None:
    budget = dfx.error_budget(99.9, "30d")
    alerts = budget["burn_rate_alerts"]

    assert budget["error_budget_minutes"] == 43.2
    assert dfx.error_budget(99.9, "28d")["error_budget_minutes"] == 40.32
    assert dfx.error_budget(99.9, "365d")["error_budget_minutes"] == 525.6
    assert [(item["burn_rate"], item["long_window_minutes"], item["severity"]) for item in alerts] == [
        (14.4, 60, "page"),
        (6.0, 360, "page"),
        (3.0, 1440, "ticket"),
        (1.0, 4320, "ticket"),
    ]
    assert [item["budget_consumed_percent"] for item in alerts] == [2.0, 5.0, 10.0, 10.0]
    assert [item["error_rate_threshold"] for item in alerts] == pytest.approx([0.0144, 0.006, 0.003, 0.001])


@pytest.mark.parametrize(
    ("scores", "risk", "action"),
    [((9, 1, 1), 9, True), ((5, 5, 4), 100, True), ((5, 4, 4), 80, False), ((10, 10, 10), 1000, True)],
)
def test_fmea_risk(scores: tuple[int, int, int], risk: int, action: bool) -> None:
    assert dfx.rpn(*scores) == risk
    assert dfx.action_required(scores[0], risk) is action


def _fm(severity: int, occurrence: int, detection: int, mitigation: str = "") -> FailureMode:
    risk = dfx.rpn(severity, occurrence, detection)
    return FailureMode(
        id="FM-001",
        component="db",
        failure_mode="primary down",
        effect="orders fail",
        severity=severity,
        occurrence=occurrence,
        detection=detection,
        rpn=risk,
        action_required=dfx.action_required(severity, risk),
        mitigation=mitigation,
    )


def test_scorecard_verdicts() -> None:
    passed = {"AVL-01": Assessment(status="pass", evidence="3 zones")}
    empty = DfxDoc(project_id="p")
    gap = DfxDoc(project_id="p", assessments={"AVL-01": Assessment(status="fail", evidence="single zone")})
    risky = DfxDoc(project_id="p", assessments=passed, failure_modes=[_fm(9, 3, 4)])
    mitigated = DfxDoc(project_id="p", assessments=passed, failure_modes=[_fm(9, 2, 3, "standby replica")])
    unassessed = DfxDoc(
        project_id="p",
        assessments=passed,
        requirements=[DfxRequirement(id="DFX-001", dimension="observability", title="Tracing")],
    )

    cards = {
        name: dfx.scorecard(doc)
        for name, doc in [
            ("empty", empty),
            ("gap", gap),
            ("risky", risky),
            ("mitigated", mitigated),
            ("unassessed", unassessed),
        ]
    }

    assert {name: card["verdict"] for name, card in cards.items()} == {
        "empty": "incomplete",
        "gap": "fail",
        "risky": "fail",
        "mitigated": "pass",
        "unassessed": "incomplete",
    }
    assert cards["gap"]["blockers"] == ["AVL-01 failed: No single point of failure"]
    assert cards["risky"]["blockers"] == ["FM-001 unmitigated (RPN 108, severity 9)"]
    availability = next(row for row in cards["mitigated"]["dimensions"] if row["dimension"] == "availability")
    assert (availability["score"], availability["maturity_level"]) == (100.0, 5)


# --- REL ------------------------------------------------------------------------------------------------------------


def test_semantic_versions() -> None:
    assert rel.bump("1.4.2", "major") == "2.0.0"
    assert rel.bump("1.4.2", "minor") == "1.5.0"
    assert rel.bump("1.4.2", "patch") == "1.4.3"
    assert rel.bump("2.0.0-rc.1", "patch") == "2.0.0"
    assert rel.bump("1.4.2", "none") == "1.4.2"
    assert sorted(["1.10.0", "1.2.0", "1.10.0-rc.1"], key=rel.version_key) == ["1.2.0", "1.10.0-rc.1", "1.10.0"]
    for bad in ("1.2", "v1.2.3", "1.2.3+build", "01.2.3", "1.2.3-RC"):
        with pytest.raises(SeError):
            rel.parse_version(bad)


def _evidence(**verdicts: str | None) -> dict[str, tuple[StageGates | None, str | None]]:
    names = {
        "dfx": "dfx_scorecard",
        "test": "exit_criteria",
        "sec": "mitigation_coverage",
        "code": "quality_gate",
        "plan": "milestones",
    }
    evidence: dict[str, tuple[StageGates | None, str | None]] = {}
    for stage, verdict in verdicts.items():
        if verdict == "error":
            evidence[stage] = (None, "not valid JSON")
        elif verdict == "nogate":
            evidence[stage] = (StageGates(revision=2), None)
        elif verdict is not None:
            evidence[stage] = (
                StageGates(revision=3, gates={names[stage]: GateSignal(verdict=verdict, summary=verdict)}),
                None,
            )  # type: ignore[arg-type]
    return evidence


def test_missing_evidence_is_unknown_and_blocks_only_when_required() -> None:
    release = ReleaseDoc(project_id="p", release_id="REL-1.0.0", version="1.0.0")
    evidence = _evidence(dfx="pass", test="incomplete", sec="error", code="nogate")

    strict = rel.evaluate_gate(release, evidence, {"dfx", "test", "sec", "code", "plan"})
    relaxed = rel.evaluate_gate(release, evidence, {"dfx"})

    assert {check.check_id: check.status for check in strict["checks"]} == {
        "dfx.dfx_scorecard": "pass",
        "test.exit_criteria": "unknown",
        "sec.mitigation_coverage": "unknown",
        "code.quality_gate": "unknown",
        "plan.milestones": "unknown",
    }
    assert strict["verdict"] == "blocked" and len(strict["blockers"]) == 4
    assert relaxed["verdict"] == "pass_with_unknowns" and relaxed["blockers"] == []
    assert relaxed["unknown_checks"] == [
        "test.exit_criteria",
        "sec.mitigation_coverage",
        "code.quality_gate",
        "plan.milestones",
    ]
    assert strict["input_revisions"] == {
        "dfx/dfx.json": 3,
        "test/test.json": 3,
        "sec/sec.json": None,
        "code/code.json": 2,
    }


def test_a_failed_check_always_blocks_and_a_waiver_clears_only_its_check() -> None:
    evidence = _evidence(dfx="fail", test="pass", sec="fail", code="pass", plan="pass")
    release = ReleaseDoc(project_id="p", release_id="REL-1.0.0", version="1.0.0")
    waived = release.model_copy(
        update={"waivers": [Waiver(check_id="sec.mitigation_coverage", justification="j" * 20, approver="CTO")]}
    )

    before = rel.evaluate_gate(release, evidence, set())
    after = rel.evaluate_gate(waived, evidence, set())

    assert [check.check_id for check in before["checks"] if check.blocking] == [
        "dfx.dfx_scorecard",
        "sec.mitigation_coverage",
    ]
    assert [check.check_id for check in after["checks"] if check.blocking] == ["dfx.dfx_scorecard"]
    sec = next(check for check in after["checks"] if check.check_id == "sec.mitigation_coverage")
    assert sec.status == "waived" and sec.waiver is not None and "CTO" in sec.detail


def test_changelog_entry_and_merge() -> None:
    diff = RequirementDiff(
        added=[
            RequirementRef(id="REQ-003", title="Refunds", kind="functional"),
            RequirementRef(id="REQ-004", title="TLS", kind="non_functional"),
        ],
        removed=[RequirementRef(id="REQ-001", title="Fax", kind="functional")],
    )
    entry, sections = rel.changelog_entry(
        "1.1.0",
        "2026-12-01",
        diff,
        deprecated=set(),
        security={"REQ-004"},
        api_additions=["GET /refunds"],
        breaking_api_changes=[],
        fixes=["DEF-7 Rounding"],
    )
    first = rel.merge_changelog(None, "1.1.0", entry)
    second_entry, _ = rel.changelog_entry(
        "1.2.0",
        "2026-12-08",
        RequirementDiff(),
        deprecated=set(),
        security=set(),
        api_additions=[],
        breaking_api_changes=[],
        fixes=["DEF-8"],
    )
    second = rel.merge_changelog(
        first.replace("# Changelog\n", "# Changelog\n\n## [Unreleased]\n"), "1.2.0", second_entry
    )
    replaced = rel.merge_changelog(second, "1.1.0", entry.replace("Refunds", "Refunds v2"))

    assert sections == {
        "Added": ["REQ-003 Refunds", "API: GET /refunds"],
        "Removed": ["REQ-001 Fax"],
        "Fixed": ["DEF-7 Rounding"],
        "Security": ["REQ-004 TLS"],
    }
    assert (
        first.startswith(rel.CHANGELOG_HEADER) and "## [1.1.0] - 2026-12-01\n\n### Added\n\n- REQ-003 Refunds" in first
    )
    assert second.index("## [Unreleased]") < second.index("## [1.2.0]") < second.index("## [1.1.0]")
    assert replaced.count("## [1.1.0]") == 1 and "Refunds v2" in replaced and "## [1.2.0]" in replaced


def test_rollout_bake_times_follow_the_strictest_error_budget() -> None:
    slo = Slo(
        id="SLO-001", name="Checkout", sli="good/total", target_percent=99.9, window="30d", error_budget_minutes=43.2
    )

    stages, derivation, warnings = rel.rollout_stages(
        [5, 25, 50, 100], [slo], min_bake_minutes=30, max_bake_minutes=240, stage_budget_percent=10
    )
    generic, _, generic_warnings = rel.rollout_stages(
        [10, 100], [], min_bake_minutes=30, max_bake_minutes=240, stage_budget_percent=10
    )

    # 10% of 43.2 min / 5% traffic = 86.4 min; 25% and 50% cannot afford the 30 min minimum.
    assert [stage.bake_minutes for stage in stages] == [86, 30, 30, 30]
    assert len(warnings) == 2 and "SLO-001" in derivation
    assert (
        "1.44% over 5 min" in stages[0].abort_criteria[0] and "0.6% over the bake time" in stages[0].abort_criteria[1]
    )
    assert [stage.bake_minutes for stage in generic] == [30, 30] and "No SLO" in generic_warnings[0]
    for bad in ([], [50, 25, 100], [5, 50]):
        with pytest.raises(SeError):
            rel.rollout_stages(bad, [], min_bake_minutes=30, max_bake_minutes=240, stage_budget_percent=10)


def test_rollback_steps_reverse_migrations_and_flag_irreversible_ones() -> None:
    migrations = [
        Migration(id="M1", description="add column", kind="schema", reversible=True),
        Migration(id="M2", description="backfill totals", kind="data", reversible=False),
        Migration(id="M3", description="add index", kind="schema", reversible=True),
    ]

    steps = rel.rollback_steps("1.1.0", "1.0.0", "sha256:" + "a" * 64, migrations, ["new-checkout"])

    assert steps[0].startswith("Halt the rollout of 1.1.0")
    assert steps[1] == "Turn off the feature flags of 1.1.0: new-checkout"
    assert steps[2] == f"Redeploy 1.0.0 (artifact sha256:{'a' * 64})"
    assert [step.split(" ")[0:6] for step in steps[3:6]] == [
        ["Run", "the", "down", "migration", "of", "M3"],
        ["Do", "not", "reverse", "M2", "(data,", "irreversible):"],
        ["Run", "the", "down", "migration", "of", "M1"],
    ]
