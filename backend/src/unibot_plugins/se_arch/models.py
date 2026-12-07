"""The architecture documents: ``se/<project>/arch/architecture.json`` and ``se/<project>/arch/adrs/ADR-NNN.json``."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from unibot_plugins.sekit import SeDocument, SeModel, TrackedItem, TraceLink, utc_now
from unibot_plugins.sekit.contracts import DataClassification

ComponentKind = Literal["service", "gateway", "datastore", "queue", "cache", "worker", "external", "ui"]
Criticality = Literal["high", "medium", "low"]
Rating = Literal["H", "M", "L"]
AdrStatus = Literal["proposed", "accepted", "deprecated", "superseded"]
# The classic four layers, top (closest to the user) first; used when the project configured none.
DEFAULT_LAYERS = ("presentation", "application", "domain", "infrastructure")


class Component(TrackedItem):
    name: str = Field(min_length=1, max_length=100)
    kind: ComponentKind
    layer: str = ""
    description: str = ""
    responsibilities: list[str] = Field(default_factory=list)
    owner: str = ""
    tech_stack: list[str] = Field(default_factory=list)


class Dependency(TrackedItem):
    source: str
    target: str
    protocol: str = ""
    mode: Literal["sync", "async"] = "sync"
    data_flow: str = ""
    data_classification: DataClassification = "internal"
    criticality: Criticality = "medium"


class Allocation(SeModel):
    requirement_id: str
    component_ids: list[str] = Field(min_length=1)
    rationale: str = ""
    trace: TraceLink
    allocated_at: str = Field(default_factory=utc_now)


class LayerTransition(SeModel):
    source_layer: str = Field(min_length=1, max_length=50)
    target_layer: str = Field(min_length=1, max_length=50)


class LayerRules(SeModel):
    # Top (closest to the user) first; a layer may depend only on layers below it.
    layers: list[str] = Field(min_length=2, max_length=12)
    # strict: only on the layer directly below; relaxed: on any layer below.
    mode: Literal["strict", "relaxed"] = "relaxed"
    allow_same_layer: bool = True
    # Exceptions that are allowed although the hierarchy forbids them.
    allowed_transitions: list[LayerTransition] = Field(default_factory=list)
    # The ADR that decided these rules, if any.
    adr_id: str | None = None


class Scenario(SeModel):
    id: str
    scenario: str = Field(min_length=1, max_length=500)
    importance: Rating
    difficulty: Rating
    trace: list[TraceLink] = Field(default_factory=list)


class Refinement(SeModel):
    refinement: str = Field(min_length=1, max_length=200)
    scenarios: list[Scenario] = Field(min_length=1)


class QualityAttribute(SeModel):
    attribute: str = Field(min_length=1, max_length=100)
    refinements: list[Refinement] = Field(min_length=1)


class UtilityTree(SeModel):
    attributes: list[QualityAttribute] = Field(default_factory=list)
    created_at: str = Field(default_factory=utc_now)


class Criterion(SeModel):
    name: str = Field(min_length=1, max_length=100)
    weight: float = Field(gt=0)


class OptionScore(SeModel):
    name: str = Field(min_length=1, max_length=100)
    scores: dict[str, float]
    total: float = 0.0
    rank: int = 0


class SensitivityCase(SeModel):
    criterion: str
    change_percent: int
    winner: str
    flips: bool


class Evaluation(TrackedItem):
    title: str = Field(min_length=1, max_length=200)
    criteria: list[Criterion]
    options: list[OptionScore]
    winner: str
    margin: float
    robust: bool
    sensitivity: list[SensitivityCase] = Field(default_factory=list)
    component_ids: list[str] = Field(default_factory=list)


class AdrSummary(SeModel):
    id: str
    title: str
    status: AdrStatus
    superseded_by: str | None = None


class ArchitectureDoc(SeDocument):
    next_component: int = 1
    next_dependency: int = 1
    next_evaluation: int = 1
    next_adr: int = 1
    components: list[Component] = Field(default_factory=list)
    dependencies: list[Dependency] = Field(default_factory=list)
    allocations: list[Allocation] = Field(default_factory=list)
    layer_rules: LayerRules | None = None
    utility_tree: UtilityTree | None = None
    evaluations: list[Evaluation] = Field(default_factory=list)
    # The index of arch/adrs/ADR-NNN.json (each ADR is its own document).
    adrs: list[AdrSummary] = Field(default_factory=list)

    def component(self, component_id: str) -> Component | None:
        return next((item for item in self.components if item.id == component_id), None)

    def versions(self) -> dict[str, int]:
        return {item.id: item.version for item in [*self.components, *self.dependencies]}


class AdrDoc(SeDocument):
    """One Architecture Decision Record (Nygard format), ``arch/adrs/ADR-NNN.json``."""

    adr_id: str
    title: str = Field(min_length=1, max_length=200)
    status: AdrStatus = "proposed"
    context: str = Field(min_length=1, max_length=4000)
    decision: str = Field(min_length=1, max_length=4000)
    consequences: str = ""
    alternatives: list[str] = Field(default_factory=list)
    evaluation_id: str | None = None
    component_ids: list[str] = Field(default_factory=list)
    requirement_ids: list[str] = Field(default_factory=list)
    trace: list[TraceLink] = Field(default_factory=list)
    supersedes: list[str] = Field(default_factory=list)
    superseded_by: str | None = None
    decided_at: str = Field(default_factory=utc_now)
