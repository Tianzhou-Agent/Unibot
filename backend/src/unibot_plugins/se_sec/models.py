"""The security document ``se/<project>/sec/sec.json``: the data flow diagram, trust boundaries, threats,
mitigations and the mitigation coverage gate."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from unibot_plugins.sekit import SeDocument, SeModel, TrackedItem, TraceLink, utc_now
from unibot_plugins.sekit.contracts import DataClassification, GateSignal

StrideCategory = Literal[
    "spoofing",
    "tampering",
    "repudiation",
    "information_disclosure",
    "denial_of_service",
    "elevation_of_privilege",
]
STRIDE: tuple[StrideCategory, ...] = (
    "spoofing",
    "tampering",
    "repudiation",
    "information_disclosure",
    "denial_of_service",
    "elevation_of_privilege",
)
DfdKind = Literal["process", "data_store", "external_entity"]
Zone = Literal["untrusted", "dmz", "internal", "restricted"]
Severity = Literal["none", "low", "medium", "high", "critical"]
TargetKind = Literal["element", "flow", "endpoint"]
MitigationStatus = Literal["planned", "implemented", "verified", "accepted_risk"]
ControlType = Literal["preventive", "detective", "corrective", "compensating"]
GATE = "mitigation_coverage"
# Threats scored at or above this CVSS base score (High and Critical) need a mitigation in force.
GATE_THRESHOLD = 7.0


class DfdElement(TrackedItem):
    """A DFD node imported from an architecture component (same id, e.g. CMP-001)."""

    name: str
    kind: DfdKind
    component_kind: str = ""
    tech: str = ""
    trace: list[TraceLink] = Field(default_factory=list)


class DataFlow(TrackedItem):
    """A DFD edge imported from an architecture dependency (same id, e.g. DEP-001)."""

    source: str
    target: str
    protocol: str = ""
    mode: str = "sync"
    data_flow: str = ""
    data_classification: DataClassification = "internal"
    crosses_boundary: bool = False
    # The trust boundaries on either side when the flow crosses one.
    boundaries: list[str] = Field(default_factory=list)
    trace: list[TraceLink] = Field(default_factory=list)


class TrustBoundary(TrackedItem):
    name: str = Field(min_length=1, max_length=100)
    zone: Zone
    element_ids: list[str] = Field(default_factory=list)


class Threat(TrackedItem):
    title: str = Field(min_length=1, max_length=300)
    stride: StrideCategory
    target_kind: TargetKind
    target_id: str
    description: str = ""
    # The STRIDE rule that generated it (rules/stride_rules.json); None when added by hand.
    rule_id: str | None = None
    cvss_vector: str | None = None
    cvss_score: float | None = None
    severity: Severity | None = None
    suggested_control: str = ""
    # The change request (feedback/CHG-NNN.json) proposed for it.
    change_request: str | None = None


class StatusChange(SeModel):
    from_status: MitigationStatus
    to_status: MitigationStatus
    note: str
    changed_at: str = Field(default_factory=utc_now)


class Mitigation(TrackedItem):
    title: str = Field(min_length=1, max_length=200)
    description: str = ""
    threat_ids: list[str] = Field(default_factory=list)
    owner: str = Field(min_length=1, max_length=200)
    status: MitigationStatus = "planned"
    control_type: ControlType = "preventive"
    verification: str = ""
    requirement_id: str | None = None
    trace: list[TraceLink] = Field(default_factory=list)
    evidence: str = ""
    rationale: str = ""
    history: list[StatusChange] = Field(default_factory=list)


class SecDoc(SeDocument):
    next_threat: int = 1
    next_mitigation: int = 1
    next_boundary: int = 1
    elements: list[DfdElement] = Field(default_factory=list)
    flows: list[DataFlow] = Field(default_factory=list)
    boundaries: list[TrustBoundary] = Field(default_factory=list)
    threats: list[Threat] = Field(default_factory=list)
    mitigations: list[Mitigation] = Field(default_factory=list)
    # The security gate the release gate reads (contracts.STAGE_GATES), recomputed on every write.
    gates: dict[str, GateSignal] = Field(default_factory=dict)
