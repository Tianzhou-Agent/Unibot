"""The test document ``se/<project>/test/test.json``: test cases, execution runs bound to a build digest, defects
and the exit criteria gate.

Evidence rule: a designed or generated case is never evidence. Only a recorded run of a build (``build_digest``)
verifies anything, and only for that build. ``defects`` stay compatible with ``contracts.TestEvidence``
(``id``, ``title``, ``status``), which unibot.se.rel reads for the changelog and the version bump.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from unibot_plugins.sekit import SeDocument, SeModel, TrackedItem, TraceLink, utc_now
from unibot_plugins.sekit.contracts import GateSignal

CaseKind = Literal["unit", "integration", "contract", "e2e", "security", "performance"]
Priority = Literal["high", "medium", "low"]
ResultStatus = Literal["pass", "fail", "skip", "blocked"]
DefectSeverity = Literal["S1", "S2", "S3", "S4"]
DefectStatus = Literal["open", "in_progress", "resolved", "verified", "closed", "wont_fix", "reopened"]
GATE = "exit_criteria"
DIGEST_PATTERN = r"^sha256:[0-9a-f]{64}$"
# The defect lifecycle: allowed transitions from each status.
TRANSITIONS: dict[str, tuple[str, ...]] = {
    "open": ("in_progress",),
    "in_progress": ("resolved", "wont_fix"),
    "resolved": ("verified", "wont_fix", "reopened"),
    "verified": ("closed", "reopened"),
    "closed": ("reopened",),
    "reopened": ("in_progress",),
    "wont_fix": (),
}
# S1/S2 defects in these statuses block the exit criteria.
BLOCKING_SEVERITIES = frozenset({"S1", "S2"})
UNRESOLVED_STATUSES = frozenset({"open", "in_progress", "reopened"})
# Verified coverage the exit criteria require of active requirements and of security controls in force.
REQUIREMENT_COVERAGE_TARGET = 100.0
MITIGATION_COVERAGE_TARGET = 100.0


class CaseItem(TrackedItem):
    title: str = Field(min_length=1, max_length=300)
    kind: CaseKind
    priority: Priority = "medium"
    preconditions: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    expected_result: str = Field(min_length=1, max_length=2000)
    requirement_ids: list[str] = Field(default_factory=list)
    dfx_ids: list[str] = Field(default_factory=list)
    mitigation_ids: list[str] = Field(default_factory=list)
    # An API operation, e.g. 'orders:POST /orders'.
    endpoint: str | None = None
    # What generated it (e.g. 'gwt:REQ-001:1:positive', 'contract:orders:POST /orders:happy'); None by hand.
    origin: str | None = None
    trace: list[TraceLink] = Field(default_factory=list)


class CaseResult(SeModel):
    case_id: str
    status: ResultStatus
    duration_ms: int | None = None
    notes: str = ""


class RunItem(TrackedItem):
    build_digest: str = Field(pattern=DIGEST_PATTERN)
    contract_digest: str | None = Field(default=None, pattern=DIGEST_PATTERN)
    environment: str = ""
    results: list[CaseResult] = Field(default_factory=list)
    executed_at: str = Field(default_factory=utc_now)


class DefectChange(SeModel):
    from_status: DefectStatus
    to_status: DefectStatus
    note: str
    changed_at: str = Field(default_factory=utc_now)


class DefectItem(TrackedItem):
    title: str = Field(min_length=1, max_length=300)
    severity: DefectSeverity
    status: DefectStatus = "open"
    owner: str = Field(min_length=1, max_length=200)
    description: str = ""
    case_id: str | None = None
    run_id: str | None = None
    requirement_id: str | None = None
    trace: list[TraceLink] = Field(default_factory=list)
    rationale: str = ""
    history: list[DefectChange] = Field(default_factory=list)


class VerificationDoc(SeDocument):
    next_case: int = 1
    next_run: int = 1
    next_defect: int = 1
    cases: list[CaseItem] = Field(default_factory=list)
    runs: list[RunItem] = Field(default_factory=list)
    defects: list[DefectItem] = Field(default_factory=list)
    # The exit criteria gate the release gate reads (contracts.STAGE_GATES), recomputed on every write.
    gates: dict[str, GateSignal] = Field(default_factory=dict)
