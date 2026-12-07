"""Shared document contracts: where each stage keeps its documents, and the models other AINAs read them with.

Every path is relative to the project folder ``se/<project_id>/``. Exactly one AINA writes each document (see
``OWNERS``); any AINA may read it. A stage publishes its verdict for the release gate as a ``GateSignal`` under
``gates.<name>`` of its main document (``STAGE_GATES``); a stage without that document is *unknown*, never a pass.
"""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from unibot_plugins.sekit.models import SeDocument, SeModel, TrackedItem
from unibot_plugins.sekit.trace import TraceLink

# --- Paths -----------------------------------------------------------------------------------------------------

CHARTER = "project.json"
CLOSURE = "delivery/closure.json"
REQUIREMENTS = "req/requirements.json"
BASELINES = "req/baselines/"
FEEDBACK = "feedback/"
DFX = "dfx/dfx.json"
DFX_REPORT = "dfx/dfx-report.md"
RELEASES = "release/"
CHANGELOG = "release/CHANGELOG.md"
TEST = "test/test.json"
ARCH = "arch/architecture.json"
ADRS = "arch/adrs/"
DIAGRAMS = "arch/diagrams/"
API_SPECS = "api/specs/"
API_SNAPSHOTS = "api/snapshots/"
SEC = "sec/sec.json"
THREAT_MODEL = "sec/threat-model.md"
PLAN = "plan/plan.json"
# Documents keep Markdown: the Gantt chart is a mermaid code block (like arch/diagrams/*.md).
GANTT = "plan/gantt.md"
CODE = "code/code.json"
REVIEW_REPORT = "code/review-report.md"
TEST_REPORT = "test/test-report.md"
DELIVERY_FOLDER = "delivery/"
DELIVERY = "delivery/delivery.json"
MANIFEST = "delivery/manifest.json"
RUNBOOK = "delivery/handover-runbook.md"

# Which AINA writes which documents (single writer per file); a path is owned when it starts with a prefix.
# ``feedback/`` holds change requests (``CHG-*.json``) for unibot.se.req: users write them in Documents, and
# unibot.se.sec (security requirements) and unibot.se.dlv (post-delivery changes) add new ones. It is a
# create-only folder (``CREATE_ONLY``): the store refuses to overwrite or delete a file there, so every file keeps
# exactly one writer, the AINA (or user) that created it.
OWNERS: dict[str, tuple[str, ...]] = {
    "unibot.se.req": (CHARTER, "req/"),
    "unibot.se.dfx": ("dfx/",),
    "unibot.se.rel": ("release/",),
    "unibot.se.arch": ("arch/",),
    "unibot.se.api": ("api/",),
    "unibot.se.sec": ("sec/", FEEDBACK),
    "unibot.se.plan": ("plan/",),
    "unibot.se.code": ("code/",),
    "unibot.se.test": ("test/",),
    "unibot.se.dlv": (DELIVERY_FOLDER, FEEDBACK),
}
# Folders where an owner may only add new files, never overwrite or delete one.
CREATE_ONLY: tuple[str, ...] = (FEEDBACK,)

# Stage -> (main document, gate name) read by the release gate.
STAGE_GATES: dict[str, tuple[str, str]] = {
    "dfx": (DFX, "dfx_scorecard"),
    "test": (TEST, "exit_criteria"),
    "sec": (SEC, "mitigation_coverage"),
    "code": (CODE, "quality_gate"),
    "plan": (PLAN, "milestones"),
}


# --- Cross-stage models (lenient: they read documents another AINA writes) -------------------------------------


class _Lenient(BaseModel):
    model_config = ConfigDict(extra="ignore")


class Closure(_Lenient):
    """``delivery/closure.json``: an ``archived`` project accepts no more changes."""

    status: str = "open"


GateVerdict = Literal["pass", "fail", "incomplete"]


class GateSignal(_Lenient):
    verdict: GateVerdict
    summary: str = ""
    blockers: list[str] = Field(default_factory=list)
    computed_at: str | None = None


class StageGates(_Lenient):
    """The part of any stage's main document the release gate reads."""

    revision: int = 0
    gates: dict[str, GateSignal] = Field(default_factory=dict)


class ItemVersion(_Lenient):
    """Any tracked item of another stage, read only for its id and version (to make and check trace links)."""

    id: str
    version: int = 1


class Defect(_Lenient):
    id: str
    title: str = ""
    status: str = ""
    severity: str = ""


class TestRunView(_Lenient):
    id: str
    build_digest: str = ""
    contract_digest: str | None = None


class TestEvidence(StageGates):
    """What other stages read from ``test/test.json``: defects, runs and the exit criteria gate."""

    defects: list[Defect] = Field(default_factory=list)
    runs: list[TestRunView] = Field(default_factory=list)


# --- Project charter (written by unibot.se.req) ------------------------------------------------------------------


class ProjectCharter(SeDocument):
    name: str
    description: str = ""
    goals: list[str] = Field(default_factory=list)
    stakeholders: list[str] = Field(default_factory=list)
    constraints: list[str] = Field(default_factory=list)


# --- Requirements (written by unibot.se.req) ---------------------------------------------------------------------

RequirementKind = Literal["functional", "non_functional"]
RequirementStatus = Literal["draft", "proposed", "approved", "implemented", "verified", "rejected", "deprecated"]
Moscow = Literal["must", "should", "could", "wont"]
# ISO/IEC 25010 product quality characteristics.
NfrCategory = Literal[
    "functional_suitability",
    "performance_efficiency",
    "compatibility",
    "usability",
    "reliability",
    "security",
    "maintainability",
    "portability",
]
INACTIVE_STATUSES = frozenset({"rejected", "deprecated"})


class AcceptanceCriterion(SeModel):
    given: str = Field(min_length=1, max_length=500)
    when: str = Field(min_length=1, max_length=500)
    then: str = Field(min_length=1, max_length=500)


class WsjfScore(SeModel):
    business_value: int = Field(ge=1, le=21)
    time_criticality: int = Field(ge=1, le=21)
    risk_reduction: int = Field(ge=1, le=21)
    size: int = Field(ge=1, le=21)
    score: float


class Requirement(TrackedItem):
    kind: RequirementKind
    title: str = Field(min_length=1, max_length=200)
    text: str = Field(min_length=1, max_length=2000)
    rationale: str = ""
    source: str = ""
    priority: Moscow = "should"
    status: RequirementStatus = "draft"
    acceptance_criteria: list[AcceptanceCriterion] = Field(default_factory=list)
    nfr_category: NfrCategory | None = None
    target_metric: str | None = None
    wsjf: WsjfScore | None = None
    # The change request this requirement came from, if any.
    origin: str | None = None

    @property
    def active(self) -> bool:
        return self.status not in INACTIVE_STATUSES


class ChangeProposal(TrackedItem):
    change_request: str
    title: str
    description: str = ""
    change: Literal["add", "modify", "remove"]
    target_requirement: str | None = None
    # The proposed requirement an ``add`` created.
    requirement_id: str | None = None
    status: Literal["proposed", "accepted", "rejected"] = "proposed"


class RequirementsDoc(SeDocument):
    next_requirement: int = 1
    next_proposal: int = 1
    requirements: list[Requirement] = Field(default_factory=list)
    change_proposals: list[ChangeProposal] = Field(default_factory=list)

    def find(self, requirement_id: str) -> Requirement | None:
        return next((item for item in self.requirements if item.id == requirement_id), None)

    def versions(self) -> dict[str, int]:
        return {item.id: item.version for item in self.requirements}


class Baseline(SeDocument):
    tag: str
    requirements_revision: int
    note: str = ""
    requirements: list[Requirement] = Field(default_factory=list)


# Bookkeeping fields that do not make a requirement "modified" between two snapshots.
_DIFF_IGNORED = {"id", "version", "created_at", "updated_at", "wsjf"}


class RequirementRef(BaseModel):
    id: str
    title: str
    kind: RequirementKind


class RequirementChange(RequirementRef):
    fields: list[str]


class RequirementDiff(BaseModel):
    added: list[RequirementRef] = Field(default_factory=list)
    removed: list[RequirementRef] = Field(default_factory=list)
    modified: list[RequirementChange] = Field(default_factory=list)


def diff_requirements(old: list[Requirement], new: list[Requirement]) -> RequirementDiff:
    before = {item.id: item for item in old}
    after = {item.id: item for item in new}

    def ref(item: Requirement) -> RequirementRef:
        return RequirementRef(id=item.id, title=item.title, kind=item.kind)

    diff = RequirementDiff(
        added=[ref(after[key]) for key in sorted(after.keys() - before.keys())],
        removed=[ref(before[key]) for key in sorted(before.keys() - after.keys())],
    )
    for key in sorted(before.keys() & after.keys()):
        old_fields: dict[str, Any] = before[key].model_dump(exclude=_DIFF_IGNORED)
        new_fields: dict[str, Any] = after[key].model_dump(exclude=_DIFF_IGNORED)
        changed = sorted(name for name in new_fields if old_fields.get(name) != new_fields[name])
        if changed:
            item = after[key]
            diff.modified.append(RequirementChange(id=item.id, title=item.title, kind=item.kind, fields=changed))
    return diff


# --- Service level objectives (written by unibot.se.dfx, read by unibot.se.rel) ----------------------------------

SloWindow = Literal["28d", "30d", "365d"]
WINDOW_MINUTES: dict[str, int] = {"28d": 28 * 1440, "30d": 30 * 1440, "365d": 365 * 1440}


class Slo(TrackedItem):
    name: str = Field(min_length=1, max_length=200)
    journey: str = ""
    sli: str = Field(min_length=1, max_length=500)
    target_percent: float = Field(gt=0, lt=100)
    window: SloWindow = "30d"
    error_budget_minutes: float
    dfx_id: str | None = None
    trace: list[TraceLink] = Field(default_factory=list)


# Mirrors unibot.se.dfx: a failure mode needs action at RPN >= 100 or severity >= 9, and stays unmitigated until a
# mitigation brings its RPN under 100.
FMEA_RPN_THRESHOLD = 100


class DfxItemView(ItemVersion):
    """A DFX requirement (DFX-001, ...)."""

    dimension: str = ""
    title: str = ""
    status: str = ""
    component_id: str | None = None


class FailureModeView(ItemVersion):
    """An FMEA failure mode (FM-001, ...)."""

    component: str = ""
    failure_mode: str = ""
    effect: str = ""
    severity: int = 1
    occurrence: int = 1
    detection: int = 1
    rpn: int = 1
    action_required: bool = False
    mitigation: str = ""
    dfx_id: str | None = None

    @property
    def unmitigated(self) -> bool:
        return self.action_required and (not self.mitigation.strip() or self.rpn >= FMEA_RPN_THRESHOLD)


class DfxEvidence(StageGates):
    """What other stages read from ``dfx/dfx.json``."""

    slos: list[Slo] = Field(default_factory=list)
    requirements: list[DfxItemView] = Field(default_factory=list)
    failure_modes: list[FailureModeView] = Field(default_factory=list)

    def versions(self) -> dict[str, int]:
        return {
            **{item.id: item.version for item in self.requirements},
            **{item.id: item.version for item in self.slos},
            **{item.id: item.version for item in self.failure_modes},
        }


# --- Architecture (written by unibot.se.arch) --------------------------------------------------------------------

# Ordered from least to most sensitive; trace and threat rules compare these levels.
DataClassification = Literal["public", "internal", "confidential", "restricted"]
CLASSIFICATION_LEVELS: dict[str, int] = {"public": 0, "internal": 1, "confidential": 2, "restricted": 3}


class ComponentView(_Lenient):
    id: str
    name: str = ""
    kind: str = ""
    layer: str = ""
    description: str = ""
    tech_stack: list[str] = Field(default_factory=list)
    version: int = 1


class DependencyView(_Lenient):
    id: str
    source: str
    target: str
    protocol: str = ""
    mode: str = "sync"
    data_flow: str = ""
    data_classification: str = "internal"
    criticality: str = "medium"
    version: int = 1


class AllocationView(_Lenient):
    requirement_id: str
    component_ids: list[str] = Field(default_factory=list)


# The classic four layers, top (closest to the user) first; unibot.se.arch uses them when none are configured.
DEFAULT_LAYERS = ("presentation", "application", "domain", "infrastructure")


class LayerTransitionView(_Lenient):
    source_layer: str
    target_layer: str


class LayerRulesView(_Lenient):
    """The layer rules of the architecture (set by an ADR): top layer first, a layer depends only on lower ones."""

    layers: list[str] = Field(default_factory=lambda: list(DEFAULT_LAYERS))
    mode: str = "relaxed"
    allow_same_layer: bool = True
    allowed_transitions: list[LayerTransitionView] = Field(default_factory=list)
    adr_id: str | None = None


class ArchitectureEvidence(_Lenient):
    """What other stages read from ``arch/architecture.json``: the components, their dependencies and allocations."""

    revision: int = 0
    components: list[ComponentView] = Field(default_factory=list)
    dependencies: list[DependencyView] = Field(default_factory=list)
    allocations: list[AllocationView] = Field(default_factory=list)
    layer_rules: LayerRulesView | None = None

    def versions(self) -> dict[str, int]:
        return {
            **{item.id: item.version for item in self.components},
            **{item.id: item.version for item in self.dependencies},
        }

    def component(self, component_id: str) -> ComponentView | None:
        return next((item for item in self.components if item.id == component_id), None)


# --- API contracts (written by unibot.se.api) --------------------------------------------------------------------

OPENAPI_VERSION = "3.1.0"
# The operation keys of an OpenAPI path item, in the order every SE tool lists them.
HTTP_METHODS = ("get", "put", "post", "delete", "options", "head", "patch", "trace")
MUTATING_METHODS = frozenset({"put", "post", "delete", "patch"})


def api_spec_path(spec_name: str) -> str:
    return f"{API_SPECS}{spec_name}.json"


def endpoint_key(method: str, path: str) -> str:
    """How every SE document names one operation of a spec: ``GET /orders/{orderId}``."""
    return f"{method.upper()} {path}"


def endpoint_ref(spec_name: str, method: str, path: str) -> str:
    """An operation named across specs (e.g. in a threat): ``orders:GET /orders/{orderId}``."""
    return f"{spec_name}:{endpoint_key(method, path)}"


def api_operations(openapi: dict[str, Any]) -> list[tuple[str, str, dict[str, Any]]]:
    """(method, path, operation) of every operation of an OpenAPI document, by path then method."""
    paths = openapi.get("paths")
    found: list[tuple[str, str, dict[str, Any]]] = []
    if not isinstance(paths, dict):
        return found
    for path in sorted(paths):
        item = paths[path]
        if not isinstance(item, dict):
            continue
        found += [(method, path, item[method]) for method in HTTP_METHODS if isinstance(item.get(method), dict)]
    return found


def resolve_ref(openapi: dict[str, Any], node: Any, *, limit: int = 20) -> Any:
    """``node`` with local ``$ref`` chains (``#/components/...``) followed; an unresolvable ref stays as it is."""
    for _ in range(limit):
        if not isinstance(node, dict) or not isinstance(node.get("$ref"), str):
            return node
        ref = node["$ref"]
        if not ref.startswith("#/"):
            return node
        target: Any = openapi
        for part in ref[2:].split("/"):
            key = part.replace("~1", "/").replace("~0", "~")
            if not isinstance(target, dict) or key not in target:
                return node
            target = target[key]
        node = target
    return node


def operation_security(openapi: dict[str, Any], operation: dict[str, Any]) -> list[dict[str, Any]]:
    """The security requirements in force for an operation: its own, else the document's."""
    security = operation["security"] if "security" in operation else openapi.get("security", [])
    return [item for item in security if isinstance(item, dict)] if isinstance(security, list) else []


def is_public(openapi: dict[str, Any], operation: dict[str, Any]) -> bool:
    """No security requirement, or an empty one (``{}``: authentication optional)."""
    security = operation_security(openapi, operation)
    return not security or any(not item for item in security)


class ApiSpecEvidence(_Lenient):
    """What other stages read from ``api/specs/<name>.json``: the OpenAPI document and the component it serves."""

    revision: int = 0
    name: str = ""
    component_id: str | None = None
    openapi: dict[str, Any] = Field(default_factory=dict)


# --- Security (written by unibot.se.sec) -------------------------------------------------------------------------


class ThreatView(_Lenient):
    id: str
    title: str = ""
    stride: str = ""
    target_id: str = ""
    cvss_score: float | None = None
    severity: str = ""
    version: int = 1


class MitigationView(_Lenient):
    id: str
    title: str = ""
    status: str = ""
    threat_ids: list[str] = Field(default_factory=list)
    requirement_id: str | None = None
    owner: str = ""
    rationale: str = ""
    version: int = 1


# Mirrors unibot.se.sec: High and Critical threats (CVSS >= 7.0) need a control in force (implemented or verified).
HIGH_THREAT_SCORE = 7.0
CONTROLS_IN_FORCE = frozenset({"implemented", "verified"})


class SecurityEvidence(StageGates):
    """What other stages read from ``sec/sec.json``: threats, mitigations and the mitigation coverage gate."""

    threats: list[ThreatView] = Field(default_factory=list)
    mitigations: list[MitigationView] = Field(default_factory=list)

    def versions(self) -> dict[str, int]:
        return {
            **{item.id: item.version for item in self.threats},
            **{item.id: item.version for item in self.mitigations},
        }

    def handled(self, threat_id: str) -> bool:
        """A control is in force, or the residual risk was accepted with a rationale."""
        linked = [item for item in self.mitigations if threat_id in item.threat_ids]
        return any(
            item.status in CONTROLS_IN_FORCE or (item.status == "accepted_risk" and item.rationale.strip())
            for item in linked
        )

    def open_high_threats(self) -> list[ThreatView]:
        """High and Critical threats without a control in force or an accepted risk, by score then id."""
        found = [
            item
            for item in self.threats
            if item.cvss_score is not None and item.cvss_score >= HIGH_THREAT_SCORE and not self.handled(item.id)
        ]
        return sorted(found, key=lambda item: (-(item.cvss_score or 0), item.id))

    def controls_in_force(self) -> list[MitigationView]:
        """Mitigations that are implemented or verified: the controls tests must verify."""
        return sorted((item for item in self.mitigations if item.status in CONTROLS_IN_FORCE), key=lambda m: m.id)


# --- Delivery plan (written by unibot.se.plan) -------------------------------------------------------------------


class TaskView(ItemVersion):
    title: str = ""
    status: str = ""
    owner: str = ""


class PlanEvidence(StageGates):
    """What other stages read from ``plan/plan.json``: the tasks and the milestone gate."""

    tasks: list[TaskView] = Field(default_factory=list)


# --- Code quality (written by unibot.se.code) --------------------------------------------------------------------


class ArtifactView(ItemVersion):
    path: str = ""
    component_id: str | None = None
    source_digest: str | None = None


class CodeEvidence(StageGates):
    """What other stages read from ``code/code.json``: the reviewed artifacts and the quality gate."""

    artifacts: list[ArtifactView] = Field(default_factory=list)


# --- Delivery audit (read by unibot.se.dlv) ----------------------------------------------------------------------
# Lenient views of every stage's items with their trace links, so the delivery stage can audit the whole project
# without the other AINAs' own models.


class LinkView(_Lenient):
    """A trace link as any stage stores it (``sekit.TraceLink``)."""

    target: str
    stage: str = ""
    relation: str = ""
    target_version: int | None = None


class TracedView(ItemVersion):
    """Any tracked item that keeps trace links."""

    title: str = ""
    name: str = ""
    status: str = ""
    trace: list[LinkView] = Field(default_factory=list)


class AllocationTraceView(AllocationView):
    trace: LinkView | None = None


class ArchitectureTrace(_Lenient):
    """``arch/architecture.json``: components, dependencies and the requirement allocations with their links."""

    revision: int = 0
    components: list[ComponentView] = Field(default_factory=list)
    dependencies: list[DependencyView] = Field(default_factory=list)
    allocations: list[AllocationTraceView] = Field(default_factory=list)


class AdrView(_Lenient):
    """``arch/adrs/ADR-NNN.json``."""

    revision: int = 0
    adr_id: str
    title: str = ""
    status: str = ""
    component_ids: list[str] = Field(default_factory=list)
    requirement_ids: list[str] = Field(default_factory=list)
    trace: list[LinkView] = Field(default_factory=list)


class DfxItemTrace(DfxItemView):
    target: str = ""
    trace: list[LinkView] = Field(default_factory=list)


class SloView(ItemVersion):
    name: str = ""
    journey: str = ""
    sli: str = ""
    target_percent: float | None = None
    window: str = ""
    error_budget_minutes: float | None = None
    dfx_id: str | None = None
    trace: list[LinkView] = Field(default_factory=list)


class DfxTrace(StageGates):
    """``dfx/dfx.json``: DFX items, SLOs and failure modes with their links."""

    requirements: list[DfxItemTrace] = Field(default_factory=list)
    slos: list[SloView] = Field(default_factory=list)
    failure_modes: list[FailureModeView] = Field(default_factory=list)


class ApiSpecTrace(ApiSpecEvidence):
    """``api/specs/<name>.json`` with the links of the spec (component) and of every operation (``x-trace``)."""

    component_trace: list[LinkView] = Field(default_factory=list)
    trace: dict[str, list[LinkView]] = Field(default_factory=dict)


class ThreatTrace(ThreatView):
    target_kind: str = ""


class MitigationTrace(MitigationView):
    control_type: str = ""
    verification: str = ""
    trace: list[LinkView] = Field(default_factory=list)


class SecurityTrace(StageGates):
    """``sec/sec.json``: threats with their targets and mitigations with their links."""

    threats: list[ThreatTrace] = Field(default_factory=list)
    mitigations: list[MitigationTrace] = Field(default_factory=list)


class TaskTrace(TaskView):
    origin: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    trace: list[LinkView] = Field(default_factory=list)


class RiskTrace(TracedView):
    score: int | None = None
    owner: str = ""
    origin: str | None = None


class PlanTrace(StageGates):
    """``plan/plan.json``: tasks and risks with their links."""

    tasks: list[TaskTrace] = Field(default_factory=list)
    risks: list[RiskTrace] = Field(default_factory=list)


class ArtifactTrace(ArtifactView):
    trace: list[LinkView] = Field(default_factory=list)


class CodeTrace(StageGates):
    """``code/code.json``: reviewed artifacts with their links."""

    artifacts: list[ArtifactTrace] = Field(default_factory=list)


class CaseTrace(TracedView):
    kind: str = ""
    requirement_ids: list[str] = Field(default_factory=list)
    dfx_ids: list[str] = Field(default_factory=list)
    mitigation_ids: list[str] = Field(default_factory=list)
    endpoint: str | None = None


class DefectTrace(Defect):
    version: int = 1
    owner: str = ""
    case_id: str | None = None
    requirement_id: str | None = None
    trace: list[LinkView] = Field(default_factory=list)


class VerificationTrace(StageGates):
    """``test/test.json``: test cases and defects with their links."""

    cases: list[CaseTrace] = Field(default_factory=list)
    defects: list[DefectTrace] = Field(default_factory=list)


class ReleaseScopeView(_Lenient):
    requirement_ids: list[str] = Field(default_factory=list)
    baseline_tag: str | None = None
    apis: list[str] = Field(default_factory=list)
    build_digest: str | None = None


class GateResultView(_Lenient):
    id: str
    verdict: str = ""
    blockers: list[str] = Field(default_factory=list)
    input_revisions: dict[str, int | None] = Field(default_factory=dict)
    recorded_at: str | None = None


class DecisionView(_Lenient):
    decision: str
    approvers: list[str] = Field(default_factory=list)
    rationale: str = ""
    decided_at: str | None = None


class RolloutStageView(_Lenient):
    stage: int
    traffic_percent: float
    bake_minutes: int
    abort_criteria: list[str] = Field(default_factory=list)


class RolloutPlanView(_Lenient):
    stages: list[RolloutStageView] = Field(default_factory=list)
    derivation: str = ""


class MigrationView(_Lenient):
    id: str
    description: str = ""
    kind: str = ""
    reversible: bool = True


class RollbackPlanView(_Lenient):
    previous_version: str | None = None
    triggers: list[str] = Field(default_factory=list)
    steps: list[str] = Field(default_factory=list)
    migrations: list[MigrationView] = Field(default_factory=list)
    irreversible_migrations: list[str] = Field(default_factory=list)
    feature_flags: list[str] = Field(default_factory=list)


class ReleaseView(_Lenient):
    """``release/REL-<version>.json`` (written by unibot.se.rel)."""

    revision: int = 0
    release_id: str
    version: str
    status: str = ""
    scope: ReleaseScopeView = Field(default_factory=ReleaseScopeView)
    trace: list[LinkView] = Field(default_factory=list)
    gate_results: list[GateResultView] = Field(default_factory=list)
    waivers: list[dict[str, Any]] = Field(default_factory=list)
    rollout_plan: RolloutPlanView | None = None
    rollback_plan: RollbackPlanView | None = None
    decisions: list[DecisionView] = Field(default_factory=list)
