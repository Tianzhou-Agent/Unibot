"""The code quality document ``se/<project>/code/code.json``: reviewed artifacts with their source digest and
metrics, review findings and the quality gate thresholds.

Privacy rule: this document never holds source code or secret values. An artifact keeps its path, a SHA-256 digest
of the analyzed source and numeric metrics; findings keep a rule, a location and a redacted message.
"""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from unibot_plugins.sekit import SeDocument, SeModel, TrackedItem, TraceLink, utc_now
from unibot_plugins.sekit.contracts import GateSignal

Severity = Literal["critical", "high", "medium", "low", "info"]
SEVERITIES: tuple[Severity, ...] = ("critical", "high", "medium", "low", "info")
FindingStatus = Literal["open", "fixed", "wont_fix", "false_positive"]
Category = Literal[
    "complexity",
    "nesting",
    "maintainability",
    "parameters",
    "function_length",
    "layer_violation",
    "undeclared_dependency",
    "secret",
    "tech_debt",
    "suppression",
    "exception_handling",
    "style",
    "correctness",
    "security",
    "performance",
    "design",
    "testing",
    "documentation",
    "other",
]
Analysis = Literal["complexity", "layers", "secrets", "tech_debt"]
# Findings of these categories are threshold breaches: each open one blocks the gate.
METRIC_CATEGORIES = frozenset({"complexity", "nesting", "maintainability"})
GATE = "quality_gate"


class FunctionMetrics(SeModel):
    name: str
    line: int
    complexity: int
    max_nesting: int
    parameters: int
    lines: int
    halstead_volume: float
    maintainability_index: float


class ModuleMetrics(SeModel):
    functions: int
    max_complexity: int
    mean_complexity: float
    total_complexity: int
    max_nesting: int
    halstead_volume: float
    maintainability_index: float


class Thresholds(SeModel):
    max_complexity: int = Field(default=10, ge=1, le=100)
    max_nesting: int = Field(default=4, ge=1, le=20)
    min_maintainability: float = Field(default=20.0, ge=0, le=100)
    max_high_findings: int = Field(default=0, ge=0, le=1000)
    fail_on_secrets: bool = True
    fail_on_layer_violations: bool = True


class Artifact(TrackedItem):
    path: str = Field(min_length=1, max_length=300)
    language: str = "python"
    component_id: str | None = None
    trace: list[TraceLink] = Field(default_factory=list)
    # "sha256:<hex>" of the UTF-8 source last registered or analyzed; the source itself is never stored.
    source_digest: str | None = None
    lines_of_code: int | None = None
    total_lines: int | None = None
    # Analysis name -> the source digest it ran on.
    analyses: dict[str, str] = Field(default_factory=dict)
    functions: list[FunctionMetrics] = Field(default_factory=list)
    module_metrics: ModuleMetrics | None = None


class StatusChange(SeModel):
    from_status: FindingStatus
    to_status: FindingStatus
    note: str
    changed_at: str = Field(default_factory=utc_now)


class Finding(TrackedItem):
    artifact_id: str | None = None
    path: str = ""
    line: int | None = None
    category: Category
    rule_id: str
    severity: Severity
    # Redacted: never a secret value or a source excerpt with one.
    message: str = Field(min_length=1, max_length=2000)
    status: FindingStatus = "open"
    rationale: str = ""
    # The analysis that produced it (None: added by hand) and its stable key, so re-analysis updates it.
    analysis: Analysis | None = None
    fingerprint: str | None = None
    trace: list[TraceLink] = Field(default_factory=list)
    history: list[StatusChange] = Field(default_factory=list)


class CodeDoc(SeDocument):
    next_artifact: int = 1
    next_finding: int = 1
    artifacts: list[Artifact] = Field(default_factory=list)
    findings: list[Finding] = Field(default_factory=list)
    thresholds: Thresholds = Field(default_factory=Thresholds)
    # The quality gate the release gate reads (contracts.STAGE_GATES), recomputed on every write.
    gates: dict[str, GateSignal] = Field(default_factory=dict)
