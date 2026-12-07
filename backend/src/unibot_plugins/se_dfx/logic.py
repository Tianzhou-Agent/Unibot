"""Deterministic DFX calculations: availability, capacity, error budgets, FMEA risk and the DFX scorecard."""

from __future__ import annotations

import json
import math
from functools import cache
from importlib import resources
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from unibot_plugins.se_dfx.models import DIMENSIONS, ComponentType, DfxDoc, Dimension, FailureMode
from unibot_plugins.sekit import utc_now
from unibot_plugins.sekit.contracts import WINDOW_MINUTES, GateSignal

MONTH_MINUTES = 30 * 1440
YEAR_MINUTES = 365 * 1440
INDEPENDENCE_NOTE = (
    "Assumes components fail independently; shared dependencies (zone, network, database, deploys) correlate "
    "failures and make the real availability lower."
)
# FMEA: a failure mode needs action at this risk priority number or at severity 9-10 (hazardous).
RPN_THRESHOLD = 100
SEVERITY_THRESHOLD = 9


# --- Checklist ----------------------------------------------------------------------------------------------------


class Check(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    dimension: Dimension
    severity: Literal["high", "medium", "low"]
    component_types: list[str]
    title: str
    check: str

    def applies_to(self, component_types: set[str]) -> bool:
        return not component_types or "any" in self.component_types or bool(component_types & set(self.component_types))


@cache
def checklist() -> tuple[Check, ...]:
    text = resources.files("unibot_plugins.se_dfx").joinpath("rules/dfx_checklist.json").read_text("utf-8")
    return tuple(Check.model_validate(item) for item in json.loads(text)["checks"])


def checks_by_id() -> dict[str, Check]:
    return {item.id: item for item in checklist()}


def select_checks(dimensions: list[Dimension] | None, component_types: list[ComponentType] | None) -> list[Check]:
    wanted: set[str] = set(component_types or [])
    return [
        item for item in checklist() if (not dimensions or item.dimension in dimensions) and item.applies_to(wanted)
    ]


# --- Availability -------------------------------------------------------------------------------------------------


def series(availabilities: list[float]) -> float:
    return math.prod(availabilities)


def parallel(availabilities: list[float]) -> float:
    return 1 - math.prod(1 - item for item in availabilities)


def k_of_n(availability: float, k: int, n: int) -> float:
    """At least ``k`` of ``n`` identical, independent replicas up (binomial)."""
    return sum(math.comb(n, i) * availability**i * (1 - availability) ** (n - i) for i in range(k, n + 1))


def from_mtbf(mtbf_hours: float, mttr_hours: float) -> float:
    return mtbf_hours / (mtbf_hours + mttr_hours)


def availability_summary(availability: float) -> dict[str, Any]:
    unavailable = max(0.0, 1 - availability)
    return {
        "availability": round(availability, 9),
        "availability_percent": round(availability * 100, 6),
        "nines": round(-math.log10(unavailable), 2) if unavailable > 0 else None,
        "downtime_minutes_per_month": round(unavailable * MONTH_MINUTES, 2),
        "downtime_minutes_per_year": round(unavailable * YEAR_MINUTES, 2),
    }


# --- Capacity -----------------------------------------------------------------------------------------------------


def _ceil(value: float) -> int:
    return math.ceil(round(value, 9))  # 200.00000000000003 instances is 200


def instances_needed(qps: float, latency_ms: float, concurrency: int, utilization: float) -> tuple[float, int]:
    """(requests in flight by Little's law, instances to serve them at the target utilization)."""
    in_flight = qps * latency_ms / 1000
    return in_flight, max(1, _ceil(in_flight / (concurrency * utilization)))


def capacity_plan(
    *,
    qps: float,
    latency_ms: float,
    concurrency_per_instance: int,
    target_utilization: float,
    headroom_instances: int,
    growth_rate_per_period: float,
    horizon_periods: int,
) -> dict[str, Any]:
    in_flight, base = instances_needed(qps, latency_ms, concurrency_per_instance, target_utilization)
    projection = []
    for period in range(horizon_periods + 1):
        period_qps = qps * (1 + growth_rate_per_period) ** period
        period_in_flight, period_instances = instances_needed(
            period_qps, latency_ms, concurrency_per_instance, target_utilization
        )
        projection.append(
            {
                "period": period,
                "qps": round(period_qps, 3),
                "in_flight": round(period_in_flight, 3),
                "instances": period_instances,
                "instances_with_headroom": period_instances + headroom_instances,
            }
        )
    return {
        "formula": "instances = ceil(qps * latency_sec / (concurrency_per_instance * target_utilization))",
        "in_flight_requests": round(in_flight, 3),
        "instances": base,
        "headroom_instances": headroom_instances,
        "instances_with_headroom": base + headroom_instances,
        "projection": projection,
        "peak_instances_with_headroom": projection[-1]["instances_with_headroom"],
    }


# --- Error budgets ------------------------------------------------------------------------------------------------

# (burn rate, long window minutes, short window minutes, severity): the multi-window alerts of the SRE workbook.
BURN_RATE_ALERTS: tuple[tuple[float, int, int, str], ...] = (
    (14.4, 60, 5, "page"),
    (6.0, 360, 30, "page"),
    (3.0, 1440, 120, "ticket"),
    (1.0, 4320, 360, "ticket"),
)


def error_budget(target_percent: float, window: str) -> dict[str, Any]:
    budget_fraction = 1 - target_percent / 100
    window_minutes = WINDOW_MINUTES[window]
    return {
        "target_percent": target_percent,
        "window": window,
        "window_minutes": window_minutes,
        "error_budget_fraction": round(budget_fraction, 9),
        "error_budget_minutes": round(budget_fraction * window_minutes, 2),
        "burn_rate_alerts": [
            {
                "severity": severity,
                "burn_rate": burn,
                "long_window_minutes": long_window,
                "short_window_minutes": short_window,
                "error_rate_threshold": round(burn * budget_fraction, 9),
                "budget_consumed_percent": round(100 * burn * long_window / window_minutes, 2),
                "rule": (
                    f"alert when error rate > {round(burn * budget_fraction * 100, 6)}% over both the last "
                    f"{long_window} min and the last {short_window} min"
                ),
            }
            for burn, long_window, short_window, severity in BURN_RATE_ALERTS
        ],
    }


# --- FMEA ---------------------------------------------------------------------------------------------------------


def rpn(severity: int, occurrence: int, detection: int) -> int:
    return severity * occurrence * detection


def action_required(severity: int, risk_priority: int) -> bool:
    return risk_priority >= RPN_THRESHOLD or severity >= SEVERITY_THRESHOLD


def unmitigated(item: FailureMode) -> bool:
    """Needs action and has none that brought its RPN under the threshold."""
    return item.action_required and (not item.mitigation.strip() or item.rpn >= RPN_THRESHOLD)


# --- Scorecard ----------------------------------------------------------------------------------------------------


def _level(score: float | None) -> int | None:
    if score is None:
        return None
    for level, floor in ((5, 95), (4, 80), (3, 60), (2, 40)):
        if score >= floor:
            return level
    return 1


def scorecard(doc: DfxDoc) -> dict[str, Any]:
    known = checks_by_id()
    dimensions = []
    for dimension in DIMENSIONS:
        checks = [item for item in checklist() if item.dimension == dimension]
        statuses: list[str] = [doc.assessments[item.id].status for item in checks if item.id in doc.assessments]
        passed, failed, not_applicable = (statuses.count(status) for status in ("pass", "fail", "na"))
        applicable = passed + failed
        score = round(100 * passed / applicable, 1) if applicable else None
        dimensions.append(
            {
                "dimension": dimension,
                "checks": len(checks),
                "assessed": len(statuses),
                "passed": passed,
                "failed": failed,
                "not_applicable": not_applicable,
                "score": score,
                "maturity_level": _level(score),
                "dfx_requirements": sum(1 for item in doc.requirements if item.dimension == dimension),
            }
        )
    gaps = [
        {
            "check_id": check_id,
            "dimension": known[check_id].dimension,
            "severity": known[check_id].severity,
            "title": known[check_id].title,
            "evidence": assessment.evidence,
        }
        for check_id, assessment in sorted(doc.assessments.items())
        if assessment.status == "fail" and check_id in known
    ]
    risks = [
        {"fm_id": item.id, "rpn": item.rpn, "severity": item.severity, "failure_mode": item.failure_mode}
        for item in sorted(doc.failure_modes, key=lambda fm: (-fm.rpn, fm.id))
        if unmitigated(item)
    ]
    unassessed = sorted(
        {item.dimension for item in doc.requirements} - {row["dimension"] for row in dimensions if row["assessed"]}
    )
    blockers = [f"{gap['check_id']} failed: {gap['title']}" for gap in gaps if gap["severity"] == "high"]
    blockers += [f"{risk['fm_id']} unmitigated (RPN {risk['rpn']}, severity {risk['severity']})" for risk in risks]
    if not doc.assessments:
        verdict, summary = "incomplete", "No DFX checklist item is assessed yet"
    elif blockers:
        verdict, summary = (
            "fail",
            f"{len(blockers)} blocker(s): high-severity checklist gaps or unmitigated failure modes",
        )
    elif unassessed:
        verdict, summary = "incomplete", f"DFX requirements in unassessed dimensions: {', '.join(unassessed)}"
    else:
        verdict, summary = "pass", "No high-severity gap and no unmitigated failure mode"
    return {
        "verdict": verdict,
        "summary": summary,
        "blockers": blockers,
        "dimensions": dimensions,
        "open_gaps": gaps,
        "unmitigated_failure_modes": risks,
        "unassessed_dimensions": unassessed,
    }


def gate_signal(card: dict[str, Any]) -> GateSignal:
    return GateSignal(
        verdict=card["verdict"], summary=card["summary"], blockers=card["blockers"], computed_at=utc_now()
    )
