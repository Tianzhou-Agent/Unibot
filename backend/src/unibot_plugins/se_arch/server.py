"""unibot.se.arch: the Architecture Designer AINA's MCP server.

It writes ``se/<project>/arch/architecture.json`` (components, dependencies, requirement allocations, layer rules,
the ATAM utility tree, option evaluations and the ADR index), one ``se/<project>/arch/adrs/ADR-NNN.json`` per
decision and Mermaid diagrams under ``se/<project>/arch/diagrams/``. It reads the requirements of unibot.se.req and
the DFX items of unibot.se.dfx. Every analysis is deterministic.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel, ConfigDict, Field

from unibot_plugins.se_arch import logic
from unibot_plugins.se_arch.models import (
    AdrDoc,
    AdrSummary,
    Allocation,
    ArchitectureDoc,
    Component,
    ComponentKind,
    Criterion,
    Criticality,
    Dependency,
    Evaluation,
    LayerRules,
    LayerTransition,
    OptionScore,
    QualityAttribute,
    Rating,
    Refinement,
    Scenario,
    UtilityTree,
)
from unibot_plugins.sekit import (
    DESTRUCTIVE,
    READ,
    SEGMENT_PATTERN,
    WRITE,
    ProjectId,
    ProjectStore,
    SeError,
    TraceLink,
    artifact_id,
    document_lock,
    make_link,
    result,
    safe_segment,
    suspect_links,
)
from unibot_plugins.sekit.contracts import (
    ADRS,
    ARCH,
    DFX,
    DIAGRAMS,
    REQUIREMENTS,
    DataClassification,
    DfxEvidence,
    RequirementsDoc,
)

AINA_ID = "unibot.se.arch"
VERSION = "0.1.0"
PACKAGE_DIR = Path(__file__).parent / "package"

mcp = MCPServer(AINA_ID, version=VERSION)

ComponentId = Annotated[str, Field(pattern=r"^CMP-\d{3,6}$", description="A component, e.g. 'CMP-001'.")]
RequirementId = Annotated[str, Field(pattern=r"^REQ-\d{3,6}$", description="A requirement, e.g. 'REQ-001'.")]
DfxId = Annotated[str, Field(pattern=r"^DFX-\d{3,6}$", description="A DFX requirement, e.g. 'DFX-001'.")]
AdrId = Annotated[str, Field(pattern=r"^ADR-\d{3,6}$", description="An architecture decision, e.g. 'ADR-001'.")]
EvaluationId = Annotated[str, Field(pattern=r"^EVAL-\d{3,6}$", description="An option evaluation, e.g. 'EVAL-001'.")]
Layer = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_-]{0,49}$", description="A layer name, e.g. 'domain'.")]
Words = Annotated[list[Annotated[str, Field(min_length=1, max_length=300)]], Field(max_length=30)]
_ADR_FILE = re.compile(r"^ADR-\d{3,6}\.json$")


def _store(ctx: Context, project_id: str) -> ProjectStore:
    return ProjectStore.for_call(ctx, project_id, owner=AINA_ID)


async def _doc(store: ProjectStore) -> ArchitectureDoc:
    found = await store.read(ARCH, ArchitectureDoc)
    return found if found is not None else ArchitectureDoc(project_id=store.project_id)


@asynccontextmanager
async def _editing(store: ProjectStore) -> AsyncIterator[ArchitectureDoc]:
    await store.charter()
    async with store.edit(ARCH, ArchitectureDoc, create=lambda: ArchitectureDoc(project_id=store.project_id)) as doc:
        yield doc


async def _versions(store: ProjectStore) -> tuple[RequirementsDoc | None, dict[str, int]]:
    """The requirements and the current versions of every requirement and DFX item."""
    requirements = await store.read(REQUIREMENTS, RequirementsDoc)
    versions = requirements.versions() if requirements is not None else {}
    try:
        dfx = await store.read(DFX, DfxEvidence)
    except SeError:
        dfx = None  # an unreadable DFX document is reported by unibot.se.dfx, not here
    return requirements, {**versions, **(dfx.versions() if dfx is not None else {})}


async def _links(
    store: ProjectStore, ids: list[str], warnings: list[str], *, relation: str = "derives_from"
) -> list[TraceLink]:
    """Trace links to requirements (REQ-) and DFX items (DFX-), soft-validated: a missing target is a warning."""
    _, versions = await _versions(store)
    links = []
    for target in dict.fromkeys(ids):
        stage = "dfx" if target.startswith("DFX-") else "req"
        if target not in versions:
            source = DFX if stage == "dfx" else REQUIREMENTS
            warnings.append(
                f"{target} does not exist in {store.name(source)}; the link is kept and reported as suspect"
            )
        links.append(make_link(target, stage=stage, versions=versions, relation=relation))
    return links


def _component(doc: ArchitectureDoc, component_id: str) -> Component:
    found = doc.component(component_id)
    if found is None:
        raise SeError(f"Component {component_id} does not exist; add it with add_component")
    return found


def _dump(item: BaseModel) -> dict[str, Any]:
    return item.model_dump(mode="json", exclude_none=True)


def _adr_path(adr_id: str) -> str:
    return f"{ADRS}{adr_id}.json"


def _index(adr: AdrDoc) -> AdrSummary:
    return AdrSummary(id=adr.adr_id, title=adr.title, status=adr.status, superseded_by=adr.superseded_by)


def _set_index(doc: ArchitectureDoc, adr: AdrDoc) -> None:
    doc.adrs = sorted([item for item in doc.adrs if item.id != adr.adr_id] + [_index(adr)], key=lambda item: item.id)


# --- Components and dependencies ----------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def add_component(
    project_id: ProjectId,
    name: Annotated[str, Field(min_length=1, max_length=100)],
    kind: ComponentKind,
    ctx: Context,
    layer: Layer | None = None,
    description: Annotated[str, Field(max_length=1000)] = "",
    responsibilities: Words | None = None,
    owner: Annotated[str, Field(max_length=200)] = "",
    tech_stack: Words | None = None,
) -> dict[str, Any]:
    """Register an architecture component (CMP-001, ...): name, kind (service, gateway, datastore, queue, cache,
    worker, external, ui), layer (e.g. presentation, application, domain, infrastructure), responsibilities, owner
    and tech stack. Names are unique in a project."""
    store = _store(ctx, project_id)
    async with _editing(store) as doc:
        if any(item.name.casefold() == name.casefold() for item in doc.components):
            raise SeError(f"A component named {name!r} already exists")
        component = Component(
            id=artifact_id("CMP", doc.next_component),
            name=name,
            kind=kind,
            layer=layer or "",
            description=description,
            responsibilities=list(responsibilities or []),
            owner=owner,
            tech_stack=list(tech_stack or []),
        )
        doc.next_component += 1
        doc.components.append(component)
    return result(store, doc.revision, component_id=component.id, component=_dump(component))


@mcp.tool(annotations=WRITE)
async def add_dependency(
    project_id: ProjectId,
    source: ComponentId,
    target: ComponentId,
    ctx: Context,
    protocol: Annotated[str, Field(max_length=50, description="e.g. https, grpc, sql, amqp.")] = "",
    mode: Literal["sync", "async"] = "sync",
    data_flow: Annotated[str, Field(max_length=300, description="What flows, e.g. 'order events'.")] = "",
    data_classification: DataClassification = "internal",
    criticality: Criticality = "medium",
) -> dict[str, Any]:
    """Register a directed dependency (DEP-001, ...) from source to target component: protocol, sync or async,
    what data flows, its classification (public, internal, confidential, restricted) and criticality. The
    security stage (unibot.se.sec) imports these as data flows."""
    store = _store(ctx, project_id)
    if source == target:
        raise SeError("A component cannot depend on itself")
    async with _editing(store) as doc:
        _component(doc, source)
        _component(doc, target)
        duplicate = next(
            (
                item
                for item in doc.dependencies
                if (item.source, item.target, item.protocol.casefold()) == (source, target, protocol.casefold())
            ),
            None,
        )
        if duplicate is not None:
            raise SeError(f"{duplicate.id} already connects {source} to {target} over {protocol or 'this protocol'}")
        dependency = Dependency(
            id=artifact_id("DEP", doc.next_dependency),
            source=source,
            target=target,
            protocol=protocol,
            mode=mode,
            data_flow=data_flow,
            data_classification=data_classification,
            criticality=criticality,
        )
        doc.next_dependency += 1
        doc.dependencies.append(dependency)
    return result(store, doc.revision, dependency_id=dependency.id, dependency=_dump(dependency))


@mcp.tool(annotations=READ)
async def analyze_dependencies(
    project_id: ProjectId,
    ctx: Context,
    god_degree: Annotated[int, Field(ge=2, le=100, description="Neighbours that flag a god component.")] | None = None,
) -> dict[str, Any]:
    """Analyze the component dependency graph deterministically: cycles (Tarjan's strongly connected components),
    fan-in (Ca), fan-out (Ce), instability I = Ce / (Ca + Ce), stable-dependencies violations (depending on a less
    stable component), orphans, god-component candidates (many neighbours or responsibilities) and a topological
    order when the graph is acyclic."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    analysis = logic.analyze(doc.components, doc.dependencies, god_degree or logic.GOD_DEGREE)
    return result(store, doc.revision, **analysis)


class LayerRulesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    layers: list[Layer] = Field(min_length=2, max_length=12, description="Layers from the top (UI side) down.")
    mode: Literal["strict", "relaxed"] = Field(
        default="relaxed", description="strict: only on the next layer down; relaxed: on any layer below."
    )
    allow_same_layer: bool = True
    allowed_transitions: list[LayerTransition] = Field(default_factory=list, max_length=50)


def _rules(supplied: LayerRulesInput, adr_id: str | None = None) -> LayerRules:
    if len(set(supplied.layers)) != len(supplied.layers):
        raise SeError("Each layer may appear only once")
    return LayerRules(**supplied.model_dump(), adr_id=adr_id)


@mcp.tool(annotations=READ)
async def check_layer_rules(
    project_id: ProjectId, ctx: Context, rules: LayerRulesInput | None = None
) -> dict[str, Any]:
    """Check every component dependency against a layer hierarchy and report the exact violating DEP- edges
    (upward dependencies, skipped layers in strict mode, same-layer edges when forbidden). Uses the supplied rules,
    else the rules set by an ADR (create_adr layer_rules), else presentation > application > domain >
    infrastructure. Components outside the layers are listed as unlayered."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    if rules is not None:
        chosen, source = _rules(rules), "supplied"
    elif doc.layer_rules is not None:
        chosen, source = doc.layer_rules, "configured"
    else:
        chosen, source = logic.default_rules(), "default"
    return result(
        store, doc.revision, rules_source=source, **logic.check_layers(doc.components, doc.dependencies, chosen)
    )


# --- Requirements ---------------------------------------------------------------------------------------------------


class AllocationInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement_id: RequirementId
    component_ids: list[ComponentId] = Field(min_length=1, max_length=50)
    rationale: str = Field(default="", max_length=500)


@mcp.tool(annotations=WRITE)
async def allocate_requirements(
    project_id: ProjectId,
    allocations: Annotated[list[AllocationInput], Field(min_length=1, max_length=200)],
    ctx: Context,
) -> dict[str, Any]:
    """Allocate requirements (REQ-001) to the components that realize them, recording a trace link with the
    requirement's current version. Re-allocating a requirement replaces its allocation and refreshes the link
    (this is how a suspect link is reviewed). Returns the active requirements still unallocated."""
    store = _store(ctx, project_id)
    requirements, versions = await _versions(store)
    warnings: list[str] = []
    async with _editing(store) as doc:
        seen: set[str] = set()
        for item in allocations:
            if item.requirement_id in seen:
                raise SeError(f"{item.requirement_id} is allocated twice in one call")
            seen.add(item.requirement_id)
            for component_id in item.component_ids:
                _component(doc, component_id)
            if item.requirement_id not in versions:
                warnings.append(f"{item.requirement_id} does not exist in {store.name(REQUIREMENTS)}")
            doc.allocations = [other for other in doc.allocations if other.requirement_id != item.requirement_id]
            doc.allocations.append(
                Allocation(
                    requirement_id=item.requirement_id,
                    component_ids=list(dict.fromkeys(item.component_ids)),
                    rationale=item.rationale,
                    trace=make_link(item.requirement_id, stage="req", versions=versions, relation="allocated_to"),
                )
            )
        doc.allocations.sort(key=lambda allocation: allocation.requirement_id)
    allocated = {item.requirement_id for item in doc.allocations}
    active = [item.id for item in requirements.requirements if item.active] if requirements is not None else []
    return result(
        store,
        doc.revision,
        requirement_ids=[item.requirement_id for item in allocations],
        allocations=[_dump(item) for item in doc.allocations if item.requirement_id in seen],
        unallocated_requirements=[item for item in active if item not in allocated],
        warnings=warnings,
    )


@mcp.tool(annotations=READ)
async def list_architecture(
    project_id: ProjectId,
    ctx: Context,
    kind: ComponentKind | None = None,
    layer: Layer | None = None,
) -> dict[str, Any]:
    """List the architecture: components (filter by kind or layer), dependencies, requirement allocations, the
    effective layer rules, the utility tree, option evaluations and the ADR index. Reports suspect links:
    allocated requirements and traced DFX items that changed or disappeared since they were linked."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    _, versions = await _versions(store)
    components = [
        item
        for item in doc.components
        if (kind is None or item.kind == kind) and (layer is None or item.layer == layer)
    ]
    suspects = [
        suspect.model_dump()
        for allocation in doc.allocations
        for suspect in suspect_links(f"allocation:{allocation.requirement_id}", [allocation.trace], versions)
    ]
    scenarios = [
        scenario
        for attribute in (doc.utility_tree.attributes if doc.utility_tree else [])
        for refinement in attribute.refinements
        for scenario in refinement.scenarios
    ]
    suspects += [
        suspect.model_dump()
        for scenario in scenarios
        for suspect in suspect_links(scenario.id, scenario.trace, versions)
    ]
    return result(
        store,
        doc.revision,
        component_ids=[item.id for item in components],
        components=[_dump(item) for item in components],
        dependencies=[_dump(item) for item in doc.dependencies],
        allocations=[_dump(item) for item in doc.allocations],
        layer_rules=_dump(doc.layer_rules or logic.default_rules()),
        layer_rules_source="configured" if doc.layer_rules is not None else "default",
        utility_tree=logic.ranked_scenarios(doc.utility_tree.attributes) if doc.utility_tree else [],
        evaluations=[
            {"evaluation_id": item.id, "title": item.title, "winner": item.winner, "robust": item.robust}
            for item in doc.evaluations
        ],
        adrs=[_dump(item) for item in doc.adrs],
        suspect_links=suspects,
    )


# --- Quality attributes and decisions -----------------------------------------------------------------------------


class ScenarioInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scenario: str = Field(min_length=1, max_length=500, description="Stimulus, environment and measurable response.")
    importance: Rating
    difficulty: Rating
    requirement_ids: list[RequirementId] = Field(default_factory=list, max_length=20)
    dfx_ids: list[DfxId] = Field(default_factory=list, max_length=20)


class RefinementInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    refinement: str = Field(min_length=1, max_length=200)
    scenarios: list[ScenarioInput] = Field(min_length=1, max_length=20)


class AttributeInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attribute: str = Field(min_length=1, max_length=100, description="Quality attribute, e.g. 'performance'.")
    refinements: list[RefinementInput] = Field(min_length=1, max_length=20)


@mcp.tool(annotations=WRITE)
async def create_utility_tree(
    project_id: ProjectId,
    attributes: Annotated[list[AttributeInput], Field(min_length=1, max_length=20)],
    ctx: Context,
) -> dict[str, Any]:
    """Record the ATAM quality attribute utility tree (it replaces the previous one): quality attribute ->
    refinement -> concrete scenarios rated H/M/L for importance and difficulty, each optionally traced to
    requirements (REQ-) and DFX items (DFX-). Scenarios get ids QAS-001...; returns them ranked, with the
    architecture drivers (H,H), (H,M) and (M,H)."""
    store = _store(ctx, project_id)
    warnings: list[str] = []
    tree: list[QualityAttribute] = []
    sequence = 0
    for attribute in attributes:
        refinements = []
        for refinement in attribute.refinements:
            scenarios = []
            for scenario in refinement.scenarios:
                sequence += 1
                scenarios.append(
                    Scenario(
                        id=artifact_id("QAS", sequence),
                        scenario=scenario.scenario,
                        importance=scenario.importance,
                        difficulty=scenario.difficulty,
                        trace=await _links(store, [*scenario.requirement_ids, *scenario.dfx_ids], warnings),
                    )
                )
            refinements.append(Refinement(refinement=refinement.refinement, scenarios=scenarios))
        tree.append(QualityAttribute(attribute=attribute.attribute, refinements=refinements))
    async with _editing(store) as doc:
        doc.utility_tree = UtilityTree(attributes=tree)
    ranked = logic.ranked_scenarios(tree)
    return result(
        store,
        doc.revision,
        scenario_ids=[row["scenario_id"] for row in ranked],
        scenarios=ranked,
        drivers=[row["scenario_id"] for row in ranked if row["driver"]],
        warnings=warnings,
    )


class CriterionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    weight: float = Field(gt=0, le=1000, description="Relative weight; weights are normalized to sum to 1.")


class OptionInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    scores: dict[str, Annotated[float, Field(ge=0, le=10)]] = Field(description="Score 0-10 per criterion name.")


@mcp.tool(annotations=WRITE)
async def evaluate_options(
    project_id: ProjectId,
    title: Annotated[str, Field(min_length=1, max_length=200, description="The decision, e.g. 'Message broker'.")],
    criteria: Annotated[list[CriterionInput], Field(min_length=1, max_length=20)],
    options: Annotated[list[OptionInput], Field(min_length=2, max_length=20)],
    ctx: Context,
    component_ids: Annotated[list[ComponentId], Field(max_length=50)] | None = None,
) -> dict[str, Any]:
    """Score candidate options with a weighted decision matrix (EVAL-001, ...): every option scores 0-10 on every
    criterion; total = sum of normalized weight x score. A sensitivity analysis moves each criterion's weight by
    -10% and +10% and reports whether the winner flips (robust = no flip). Link the result from an ADR."""
    store = _store(ctx, project_id)
    names = [item.name for item in criteria]
    if len(set(names)) != len(names):
        raise SeError("Criterion names must be unique")
    if len({item.name for item in options}) != len(options):
        raise SeError("Option names must be unique")
    for option in options:
        if set(option.scores) != set(names):
            missing = sorted(set(names) - set(option.scores))
            extra = sorted(set(option.scores) - set(names))
            raise SeError(
                f"Option {option.name!r} must score exactly the criteria (missing {missing}, unknown {extra})"
            )
    matrix = logic.decision_matrix(
        [Criterion(name=item.name, weight=item.weight) for item in criteria],
        [OptionScore(name=item.name, scores=item.scores) for item in options],
    )
    async with _editing(store) as doc:
        for component_id in component_ids or []:
            _component(doc, component_id)
        evaluation = Evaluation(
            id=artifact_id("EVAL", doc.next_evaluation),
            title=title,
            criteria=[Criterion(name=item.name, weight=item.weight) for item in criteria],
            options=matrix["options"],
            winner=matrix["winner"],
            margin=matrix["margin"],
            robust=matrix["robust"],
            sensitivity=matrix["sensitivity"],
            component_ids=list(component_ids or []),
        )
        doc.next_evaluation += 1
        doc.evaluations.append(evaluation)
    flips = [_dump(case) for case in evaluation.sensitivity if case.flips]
    return result(
        store,
        doc.revision,
        evaluation_id=evaluation.id,
        ranking=[_dump(option) for option in evaluation.options],
        winner=evaluation.winner,
        margin=evaluation.margin,
        normalized_weights=matrix["normalized_weights"],
        robust=evaluation.robust,
        flips=flips,
        sensitivity=[_dump(case) for case in evaluation.sensitivity],
    )


def _check_adr_links(doc: ArchitectureDoc, evaluation_id: str | None, component_ids: list[str]) -> None:
    if evaluation_id is not None and not any(item.id == evaluation_id for item in doc.evaluations):
        raise SeError(f"Evaluation {evaluation_id} does not exist; create it with evaluate_options")
    for component_id in component_ids:
        _component(doc, component_id)


async def _new_adr(
    store: ProjectStore,
    doc: ArchitectureDoc,
    *,
    title: str,
    context: str,
    decision: str,
    consequences: str,
    status: str,
    alternatives: list[str],
    evaluation_id: str | None,
    component_ids: list[str],
    requirement_ids: list[str],
    trace: list[TraceLink],
    supersedes: list[str] | None = None,
) -> AdrDoc:
    adr_id = artifact_id("ADR", doc.next_adr)
    adr = AdrDoc(
        project_id=store.project_id,
        adr_id=adr_id,
        title=title,
        status=status,  # type: ignore[arg-type]
        context=context,
        decision=decision,
        consequences=consequences,
        alternatives=alternatives,
        evaluation_id=evaluation_id,
        component_ids=component_ids,
        requirement_ids=requirement_ids,
        trace=trace,
        supersedes=supersedes or [],
    )
    async with store.edit(_adr_path(adr_id), AdrDoc, create=lambda: adr) as saved:
        if saved.revision > 0:
            raise SeError(f"{store.name(_adr_path(adr_id))} already exists; fix next_adr in {store.name(ARCH)}")
    doc.next_adr += 1
    _set_index(doc, saved)
    return saved


@mcp.tool(annotations=WRITE)
async def create_adr(
    project_id: ProjectId,
    title: Annotated[str, Field(min_length=1, max_length=200)],
    context: Annotated[str, Field(min_length=1, max_length=4000, description="The forces and the problem.")],
    decision: Annotated[str, Field(min_length=1, max_length=4000, description="What is decided, in active voice.")],
    ctx: Context,
    consequences: Annotated[str, Field(max_length=4000)] = "",
    status: Literal["proposed", "accepted", "deprecated"] = "proposed",
    alternatives: Words | None = None,
    evaluation_id: EvaluationId | None = None,
    component_ids: Annotated[list[ComponentId], Field(max_length=50)] | None = None,
    requirement_ids: Annotated[list[RequirementId], Field(max_length=50)] | None = None,
    layer_rules: LayerRulesInput | None = None,
) -> dict[str, Any]:
    """Record an Architecture Decision Record (ADR-001, ...) as se/<project>/arch/adrs/ADR-NNN.json: title, status
    (proposed, accepted, deprecated), context, decision, consequences, rejected alternatives, and links to an
    option evaluation (EVAL-), components and requirements (traced with their versions). When the decision sets
    the layering style, give layer_rules: they become the rules check_layer_rules enforces."""
    store = _store(ctx, project_id)
    warnings: list[str] = []
    trace = await _links(store, list(requirement_ids or []), warnings, relation="decides_for")
    async with _editing(store) as doc:
        _check_adr_links(doc, evaluation_id, list(component_ids or []))
        rules = _rules(layer_rules) if layer_rules is not None else None
        adr = await _new_adr(
            store,
            doc,
            title=title,
            context=context,
            decision=decision,
            consequences=consequences,
            status=status,
            alternatives=list(alternatives or []),
            evaluation_id=evaluation_id,
            component_ids=list(dict.fromkeys(component_ids or [])),
            requirement_ids=list(dict.fromkeys(requirement_ids or [])),
            trace=trace,
        )
        if rules is not None:
            rules.adr_id = adr.adr_id
            doc.layer_rules = rules
    return result(
        store,
        doc.revision,
        adr_id=adr.adr_id,
        path=store.name(_adr_path(adr.adr_id)),
        adr=_dump(adr),
        layer_rules=_dump(doc.layer_rules) if rules is not None and doc.layer_rules else None,
        warnings=warnings,
    )


@mcp.tool(annotations=WRITE)
async def supersede_adr(
    project_id: ProjectId,
    adr_id: AdrId,
    ctx: Context,
    superseded_by: AdrId | None = None,
    title: Annotated[str, Field(min_length=1, max_length=200)] | None = None,
    context: Annotated[str, Field(min_length=1, max_length=4000)] | None = None,
    decision: Annotated[str, Field(min_length=1, max_length=4000)] | None = None,
    consequences: Annotated[str, Field(max_length=4000)] = "",
) -> dict[str, Any]:
    """Mark ADR adr_id as superseded, either by an existing ADR (superseded_by) or by a new accepted ADR created
    here from title, context and decision. Both records link each other (superseded_by / supersedes). A
    superseded ADR cannot be superseded again, and nothing is superseded by a superseded or deprecated ADR."""
    store = _store(ctx, project_id)
    if superseded_by is None and (title is None or context is None or decision is None):
        raise SeError("Give superseded_by (an existing ADR) or title, context and decision for the new ADR")
    if superseded_by == adr_id:
        raise SeError("An ADR cannot supersede itself")
    warnings: list[str] = []
    async with _editing(store) as doc:
        async with store.edit(_adr_path(adr_id), AdrDoc, missing=f"ADR {adr_id} does not exist") as old:
            if old.status == "superseded":
                raise SeError(f"{adr_id} is already superseded by {old.superseded_by}")
            if superseded_by is not None:
                async with store.edit(
                    _adr_path(superseded_by), AdrDoc, missing=f"ADR {superseded_by} does not exist"
                ) as new:
                    if new.status in ("superseded", "deprecated"):
                        raise SeError(f"{superseded_by} is {new.status}; it cannot supersede another decision")
                    if new.status != "accepted":
                        warnings.append(
                            f"{superseded_by} is still {new.status}; accept it to make the change effective"
                        )
                    new.supersedes = sorted({*new.supersedes, adr_id})
            else:
                new = await _new_adr(
                    store,
                    doc,
                    title=title or "",
                    context=context or "",
                    decision=decision or "",
                    consequences=consequences,
                    status="accepted",
                    alternatives=[],
                    evaluation_id=None,
                    component_ids=list(old.component_ids),
                    requirement_ids=list(old.requirement_ids),
                    trace=await _links(store, list(old.requirement_ids), warnings, relation="decides_for"),
                    supersedes=[adr_id],
                )
            old.status = "superseded"
            old.superseded_by = new.adr_id
        _set_index(doc, old)
        _set_index(doc, new)
        if doc.layer_rules is not None and doc.layer_rules.adr_id == adr_id:
            warnings.append(f"The layer rules were set by {adr_id}; set new ones with create_adr layer_rules")
    return result(
        store,
        doc.revision,
        adr_id=adr_id,
        superseded_by=new.adr_id,
        superseded=_dump(old),
        successor=_dump(new),
        warnings=warnings,
    )


@mcp.tool(annotations=READ)
async def list_adrs(
    project_id: ProjectId,
    ctx: Context,
    status: Literal["proposed", "accepted", "deprecated", "superseded"] | None = None,
    component_id: ComponentId | None = None,
    requirement_id: RequirementId | None = None,
) -> dict[str, Any]:
    """List the project's ADRs (read from se/<project>/arch/adrs/), filtered by status, component or requirement,
    with the supersede chain and suspect links: requirements that changed or disappeared since the decision."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    _, versions = await _versions(store)
    adrs: list[AdrDoc] = []
    for path in await store.list_paths(ADRS):
        if _ADR_FILE.fullmatch(path.removeprefix(ADRS)):
            found = await store.read(path, AdrDoc)
            if found is not None:
                adrs.append(found)
    selected = [
        adr
        for adr in sorted(adrs, key=lambda item: item.adr_id)
        if (status is None or adr.status == status)
        and (component_id is None or component_id in adr.component_ids)
        and (requirement_id is None or requirement_id in adr.requirement_ids)
    ]
    return result(
        store,
        doc.revision,
        adr_ids=[adr.adr_id for adr in selected],
        adrs=[_dump(adr) for adr in selected],
        suspect_links=[
            suspect.model_dump() for adr in selected for suspect in suspect_links(adr.adr_id, adr.trace, versions)
        ],
    )


# --- Diagrams -----------------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def render_c4_diagram(
    project_id: ProjectId,
    ctx: Context,
    view: Literal["context", "container"] = "container",
    notation: Literal["c4", "flowchart"] = "c4",
    name: Annotated[str, Field(pattern=SEGMENT_PATTERN, description="File name without .md.")] | None = None,
) -> dict[str, Any]:
    """Generate a deterministic Mermaid diagram from the components and dependencies and save it as a Markdown
    document with a mermaid code block, se/<project>/arch/diagrams/<name>.md: the C4 context view (the system and
    its external systems) or container view (every component, datastores and queues marked), in C4 or flowchart
    notation (async edges dashed). Returns the Mermaid text."""
    store = _store(ctx, project_id)
    charter = await store.charter()
    file_name = safe_segment(name or (view if notation == "c4" else f"{view}-flowchart"), label="name")
    # Documents keep Markdown, not .mmd files: the diagram is a mermaid code block that Markdown viewers render.
    path = f"{DIAGRAMS}{file_name}.md"
    async with document_lock(store.project_id, path):
        await store.require_open()
        doc = await _doc(store)
        if not doc.components:
            raise SeError("There are no components to draw; add them with add_component")
        mermaid = logic.render_mermaid(
            doc.components, doc.dependencies, view=view, notation=notation, system_name=charter.name
        )
        title = f"# {view.capitalize()} view of {charter.name}"
        source = f"Generated from architecture.json revision {doc.revision} by unibot.se.arch; do not edit by hand."
        await store.write_text(path, f"{title}\n\n{source}\n\n```mermaid\n{mermaid}```\n")
    return result(store, doc.revision, path=store.name(path), view=view, notation=notation, mermaid=mermaid)


# --- Removal --------------------------------------------------------------------------------------------------------


@mcp.tool(annotations=DESTRUCTIVE)
async def remove_component(project_id: ProjectId, component_id: ComponentId, ctx: Context) -> dict[str, Any]:
    """Permanently remove a component with its dependencies; it is also dropped from requirement allocations
    (an allocation left without components is removed) and option evaluations. Reports the ADRs and the other
    stages' documents (threat model, API specs, ...) that still reference it."""
    store = _store(ctx, project_id)
    async with _editing(store) as doc:
        component = _component(doc, component_id)
        doc.components.remove(component)
        removed_dependencies = [dep.id for dep in doc.dependencies if component_id in (dep.source, dep.target)]
        doc.dependencies = [dep for dep in doc.dependencies if dep.id not in removed_dependencies]
        changed_allocations: list[str] = []
        removed_allocations: list[str] = []
        for allocation in doc.allocations:
            if component_id in allocation.component_ids:
                allocation.component_ids.remove(component_id)
                (changed_allocations if allocation.component_ids else removed_allocations).append(
                    allocation.requirement_id
                )
        doc.allocations = [item for item in doc.allocations if item.component_ids]
        for evaluation in doc.evaluations:
            if component_id in evaluation.component_ids:
                evaluation.component_ids.remove(component_id)
    references = await store.references(component_id, skip=(ARCH,))
    for dep_id in removed_dependencies:
        for path, places in (await store.references(dep_id, skip=(ARCH,))).items():
            references.setdefault(path, []).extend(places)
    adr_references = sorted(path for path in references if path.startswith(ADRS))
    downstream = {path: places for path, places in sorted(references.items()) if not path.startswith(ADRS)}
    warnings = [f"{path} still references {component_id} or its dependencies" for path in downstream]
    warnings += [
        f"{path} names {component_id}; supersede the ADR if the decision no longer holds" for path in adr_references
    ]
    return result(
        store,
        doc.revision,
        component_id=component_id,
        removed=_dump(component),
        removed_dependencies=removed_dependencies,
        changed_allocations=changed_allocations,
        removed_allocations=removed_allocations,
        adr_references=adr_references,
        downstream_references=downstream,
        warnings=warnings,
    )
