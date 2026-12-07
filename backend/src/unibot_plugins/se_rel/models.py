"""A release record ``se/<project>/release/REL-<version>.json``: scope, gate snapshots, waivers, plans, decisions."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field

from unibot_plugins.sekit import SeDocument, SeModel, TraceLink, utc_now

CheckStatus = Literal["pass", "fail", "unknown", "waived"]
GateVerdict = Literal["blocked", "pass", "pass_with_unknowns"]
ReleaseStatus = Literal["candidate", "approved", "rejected", "cancelled"]
Stage = Literal["dfx", "test", "sec", "code", "plan"]
CheckId = Literal[
    "dfx.dfx_scorecard", "test.exit_criteria", "sec.mitigation_coverage", "code.quality_gate", "plan.milestones"
]


class ReleaseScope(SeModel):
    requirement_ids: list[str] = Field(default_factory=list)
    baseline_tag: str | None = None
    apis: list[str] = Field(default_factory=list)
    build_digest: str | None = None


class Waiver(SeModel):
    check_id: str
    justification: str
    approver: str
    waived_at: str = Field(default_factory=utc_now)


class GateCheck(SeModel):
    check_id: str
    stage: str
    status: CheckStatus
    required: bool
    blocking: bool
    detail: str
    evidence: dict[str, Any] | None = None
    waiver: Waiver | None = None


class GateSnapshot(SeModel):
    id: str
    verdict: GateVerdict
    checks: list[GateCheck]
    blockers: list[str]
    required_gates: list[str]
    input_revisions: dict[str, int | None]
    release_revision: int
    recorded_at: str = Field(default_factory=utc_now)


class RolloutStage(SeModel):
    stage: int
    traffic_percent: float
    bake_minutes: int
    abort_criteria: list[str]


class RolloutPlan(SeModel):
    kind: Literal["plan"] = "plan"
    note: str = "A rollout plan for people and pipelines to follow; Superbot does not execute it."
    stages: list[RolloutStage]
    slo_ids: list[str]
    derivation: str
    dfx_revision: int | None
    created_at: str = Field(default_factory=utc_now)


class Migration(SeModel):
    id: str = Field(min_length=1, max_length=100)
    description: str = Field(min_length=1, max_length=500)
    kind: Literal["schema", "data", "config"] = "schema"
    reversible: bool


class RollbackPlan(SeModel):
    previous_version: str | None
    triggers: list[str]
    steps: list[str]
    migrations: list[Migration]
    irreversible_migrations: list[str]
    feature_flags: list[str]
    created_at: str = Field(default_factory=utc_now)


class Decision(SeModel):
    decision: Literal["go", "no_go"]
    approvers: list[str]
    rationale: str
    gate_verdict: GateVerdict
    unwaived_blockers: list[str]
    warnings: list[str]
    decided_at: str = Field(default_factory=utc_now)


class ReleaseDoc(SeDocument):
    release_id: str
    version: str
    status: ReleaseStatus = "candidate"
    scope: ReleaseScope = Field(default_factory=ReleaseScope)
    notes: str = ""
    trace: list[TraceLink] = Field(default_factory=list)
    next_gate: int = 1
    gate_results: list[GateSnapshot] = Field(default_factory=list)
    waivers: list[Waiver] = Field(default_factory=list)
    rollout_plan: RolloutPlan | None = None
    rollback_plan: RollbackPlan | None = None
    decisions: list[Decision] = Field(default_factory=list)
    changelog_generated_at: str | None = None
    cancel_reason: str | None = None
    created_at: str = Field(default_factory=utc_now)
