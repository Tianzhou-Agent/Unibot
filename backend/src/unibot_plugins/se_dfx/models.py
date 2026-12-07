"""The DFX document ``se/<project>/dfx/dfx.json``: DFX requirements, SLOs, failure modes and checklist assessments."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from unibot_plugins.sekit import SeDocument, SeModel, TrackedItem, TraceLink, utc_now
from unibot_plugins.sekit.contracts import GateSignal, Slo

Dimension = Literal[
    "reliability",
    "availability",
    "performance",
    "scalability",
    "observability",
    "maintainability",
    "testability",
    "deployability",
]
DIMENSIONS: tuple[Dimension, ...] = (
    "reliability",
    "availability",
    "performance",
    "scalability",
    "observability",
    "maintainability",
    "testability",
    "deployability",
)
ComponentType = Literal["service", "gateway", "database", "queue", "cache", "frontend", "batch"]
GATE = "dfx_scorecard"


class DfxRequirement(TrackedItem):
    dimension: Dimension
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    target: str = ""
    nfr_id: str | None = None
    component_id: str | None = None
    status: Literal["open", "designed", "verified"] = "open"
    trace: list[TraceLink] = Field(default_factory=list)


class FmeaScore(SeModel):
    severity: int = Field(ge=1, le=10)
    occurrence: int = Field(ge=1, le=10)
    detection: int = Field(ge=1, le=10)
    rpn: int
    mitigation: str = ""
    recorded_at: str = Field(default_factory=utc_now)


class FailureMode(TrackedItem):
    component: str = Field(min_length=1, max_length=200)
    function: str = ""
    failure_mode: str = Field(min_length=1, max_length=500)
    effect: str = Field(min_length=1, max_length=500)
    cause: str = ""
    current_controls: str = ""
    severity: int = Field(ge=1, le=10)
    occurrence: int = Field(ge=1, le=10)
    detection: int = Field(ge=1, le=10)
    rpn: int
    action_required: bool
    mitigation: str = ""
    dfx_id: str | None = None
    # Earlier scores, oldest first.
    history: list[FmeaScore] = Field(default_factory=list)


class Assessment(SeModel):
    status: Literal["pass", "fail", "na"]
    evidence: str = Field(min_length=1, max_length=1000)
    assessed_at: str = Field(default_factory=utc_now)


class DfxDoc(SeDocument):
    next_dfx: int = 1
    next_slo: int = 1
    next_fm: int = 1
    requirements: list[DfxRequirement] = Field(default_factory=list)
    slos: list[Slo] = Field(default_factory=list)
    failure_modes: list[FailureMode] = Field(default_factory=list)
    # By checklist id (rules/dfx_checklist.json).
    assessments: dict[str, Assessment] = Field(default_factory=dict)
    # The DFX gate the release gate reads (contracts.STAGE_GATES), recomputed on every write.
    gates: dict[str, GateSignal] = Field(default_factory=dict)
