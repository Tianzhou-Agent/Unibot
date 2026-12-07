"""unibot.se.dfx: the DFX Design Assistant's MCP server.

It writes ``se/<project>/dfx/dfx.json`` (DFX requirements, SLOs, failure modes, checklist assessments and the DFX
gate) and ``se/<project>/dfx/dfx-report.md``, and reads the requirements of unibot.se.req. Every calculation is
deterministic.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel, ConfigDict, Field

from unibot_plugins.se_dfx import logic
from unibot_plugins.se_dfx.models import (
    GATE,
    Assessment,
    ComponentType,
    DfxDoc,
    DfxRequirement,
    Dimension,
    FailureMode,
    FmeaScore,
)
from unibot_plugins.sekit import (
    DESTRUCTIVE,
    READ,
    WRITE,
    ProjectId,
    ProjectStore,
    SeError,
    artifact_id,
    document_lock,
    make_link,
    require_artifact_id,
    result,
    suspect_links,
)
from unibot_plugins.sekit.contracts import DFX, DFX_REPORT, REQUIREMENTS, RequirementsDoc, Slo, SloWindow

AINA_ID = "unibot.se.dfx"
VERSION = "0.1.0"
PACKAGE_DIR = Path(__file__).parent / "package"

mcp = MCPServer(AINA_ID, version=VERSION)

NfrId = Annotated[str, Field(pattern=r"^REQ-\d{3,6}$", description="The non-functional requirement, e.g. 'REQ-003'.")]
ComponentId = Annotated[str, Field(pattern=r"^CMP-\d{3,6}$", description="An architecture component, e.g. 'CMP-001'.")]
Score = Annotated[int, Field(ge=1, le=10)]
Availability = Annotated[float, Field(gt=0, le=1, description="Availability as a fraction, e.g. 0.999.")]
TargetPercent = Annotated[float, Field(gt=0, lt=100, description="SLO target in percent, e.g. 99.9.")]


def _store(ctx: Context, project_id: str) -> ProjectStore:
    return ProjectStore.for_call(ctx, project_id, owner=AINA_ID)


async def _doc(store: ProjectStore) -> DfxDoc:
    found = await store.read(DFX, DfxDoc)
    return found if found is not None else DfxDoc(project_id=store.project_id)


@asynccontextmanager
async def _editing(store: ProjectStore) -> AsyncIterator[DfxDoc]:
    """Change dfx.json; the DFX gate is recomputed with every saved change."""
    await store.charter()
    async with store.edit(DFX, DfxDoc, create=lambda: DfxDoc(project_id=store.project_id)) as doc:
        yield doc
        doc.gates[GATE] = logic.gate_signal(logic.scorecard(doc))


async def _requirement_versions(store: ProjectStore) -> tuple[RequirementsDoc | None, dict[str, int]]:
    requirements = await store.read(REQUIREMENTS, RequirementsDoc)
    return requirements, (requirements.versions() if requirements is not None else {})


async def _link_nfr(store: ProjectStore, nfr_id: str | None, warnings: list[str]) -> list[Any]:
    """A trace link to an NFR, soft-validated against the requirements of unibot.se.req."""
    if nfr_id is None:
        return []
    requirements, versions = await _requirement_versions(store)
    found = requirements.find(nfr_id) if requirements is not None else None
    if found is None:
        warnings.append(
            f"{nfr_id} does not exist in {store.name(REQUIREMENTS)}; the link is kept and reported as suspect"
        )
    elif found.kind != "non_functional":
        warnings.append(f"{nfr_id} is a functional requirement; DFX items usually derive from non-functional ones")
    return [make_link(nfr_id, stage="req", versions=versions)]


def _find(items: list[Any], item_id: str, label: str) -> Any:
    found = next((item for item in items if item.id == item_id), None)
    if found is None:
        raise SeError(f"{label} {item_id} does not exist")
    return found


def _dump(item: BaseModel) -> dict[str, Any]:
    return item.model_dump(mode="json", exclude_none=True)


# --- DFX requirements ---------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def add_dfx_requirement(
    project_id: ProjectId,
    dimension: Dimension,
    title: Annotated[str, Field(min_length=1, max_length=200)],
    ctx: Context,
    description: Annotated[str, Field(max_length=2000)] = "",
    target: Annotated[str, Field(max_length=300, description="Measurable design target.")] = "",
    nfr_id: NfrId | None = None,
    component_id: ComponentId | None = None,
) -> dict[str, Any]:
    """Add a DFX design requirement (DFX-001, ...) for one dimension: reliability, availability, performance,
    scalability, observability, maintainability, testability or deployability. Link it to the non-functional
    requirement it derives from (nfr_id, checked against unibot.se.req; a missing one is a warning) and optionally a
    component (CMP-001)."""
    store = _store(ctx, project_id)
    warnings: list[str] = []
    trace = await _link_nfr(store, nfr_id, warnings)
    async with _editing(store) as doc:
        item = DfxRequirement(
            id=artifact_id("DFX", doc.next_dfx),
            dimension=dimension,
            title=title,
            description=description,
            target=target,
            nfr_id=nfr_id,
            component_id=component_id,
            trace=trace,
        )
        doc.next_dfx += 1
        doc.requirements.append(item)
    return result(store, doc.revision, dfx_id=item.id, dfx_requirement=_dump(item), warnings=warnings)


@mcp.tool(annotations=READ)
async def list_dfx_items(
    project_id: ProjectId,
    ctx: Context,
    kind: Literal["requirement", "slo", "failure_mode"] | None = None,
    dimension: Dimension | None = None,
) -> dict[str, Any]:
    """List the project's DFX requirements, SLOs and failure modes (filter by kind, or by dimension for DFX
    requirements). Reports suspect trace links: linked requirements that changed or disappeared since linking."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    _, versions = await _requirement_versions(store)
    requirements = [item for item in doc.requirements if dimension is None or item.dimension == dimension]
    traced = [(item.id, item.trace) for item in doc.requirements] + [(item.id, item.trace) for item in doc.slos]
    suspects = [
        suspect.model_dump() for item_id, trace in traced for suspect in suspect_links(item_id, trace, versions)
    ]
    return result(
        store,
        doc.revision,
        dfx_requirements=[_dump(item) for item in requirements] if kind in (None, "requirement") else [],
        slos=[_dump(item) for item in doc.slos] if kind in (None, "slo") else [],
        failure_modes=[_dump(item) for item in doc.failure_modes] if kind in (None, "failure_mode") else [],
        suspect_links=suspects,
    )


# --- Checklist ----------------------------------------------------------------------------------------------------


@mcp.tool(annotations=READ)
async def generate_dfx_checklist(
    project_id: ProjectId,
    ctx: Context,
    dimensions: Annotated[list[Dimension], Field(max_length=8)] | None = None,
    component_types: Annotated[list[ComponentType], Field(max_length=7)] | None = None,
) -> dict[str, Any]:
    """Return the DFX design checks that apply, from a fixed catalog of 48 checks over reliability, availability,
    performance, scalability, observability, maintainability, testability and deployability, filtered by
    dimensions and component types (service, gateway, database, queue, cache, frontend, batch), with each check's
    current assessment."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    checks = logic.select_checks(dimensions, component_types)
    rows = [
        {**item.model_dump(), "assessment": _dump(doc.assessments[item.id]) if item.id in doc.assessments else None}
        for item in checks
    ]
    return result(
        store,
        doc.revision,
        check_ids=[item.id for item in checks],
        checks=rows,
        unassessed=[item.id for item in checks if item.id not in doc.assessments],
    )


class AssessmentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    check_id: str = Field(pattern=r"^[A-Z]{3}-\d{2}$", description="Checklist id, e.g. 'RLB-01'.")
    status: Literal["pass", "fail", "na"]
    evidence: str = Field(min_length=1, max_length=1000, description="Why: a link, test result or the gap found.")


@mcp.tool(annotations=WRITE)
async def assess_dfx_checklist(
    project_id: ProjectId,
    assessments: Annotated[list[AssessmentInput], Field(min_length=1, max_length=100)],
    ctx: Context,
) -> dict[str, Any]:
    """Record pass, fail or na (not applicable) assessments of DFX checklist items (ids from
    generate_dfx_checklist), each with evidence. Returns the open gaps (failed checks) and the updated DFX gate."""
    store = _store(ctx, project_id)
    known = logic.checks_by_id()
    unknown = sorted({item.check_id for item in assessments} - known.keys())
    if unknown:
        raise SeError(f"Unknown checklist ids: {', '.join(unknown)}; list them with generate_dfx_checklist")
    async with _editing(store) as doc:
        for item in assessments:
            doc.assessments[item.check_id] = Assessment(status=item.status, evidence=item.evidence)
    card = logic.scorecard(doc)
    return result(
        store,
        doc.revision,
        check_ids=[item.check_id for item in assessments],
        open_gaps=card["open_gaps"],
        gate=doc.gates[GATE].model_dump(),
    )


# --- Calculators (stateless) --------------------------------------------------------------------------------------


@mcp.tool(annotations=READ)
async def calculate_availability(
    mode: Literal["series", "parallel", "k_of_n", "mtbf_mttr"],
    availabilities: Annotated[list[Availability], Field(min_length=1, max_length=100)] | None = None,
    k: Annotated[int, Field(ge=1, le=1000)] | None = None,
    n: Annotated[int, Field(ge=1, le=1000)] | None = None,
    mtbf_hours: Annotated[float, Field(gt=0)] | None = None,
    mttr_hours: Annotated[float, Field(gt=0)] | None = None,
    target_percent: TargetPercent | None = None,
) -> dict[str, Any]:
    """Composite availability: series (all needed, product of A), parallel (any one suffices, 1 - product of
    (1 - A)), k_of_n (at least k of n identical replicas; give one availability), or mtbf_mttr
    (A = MTBF / (MTBF + MTTR)). Returns availability, nines, downtime minutes per month and year, whether it meets
    target_percent, and the independence assumption."""
    if mode in ("series", "parallel"):
        if not availabilities:
            raise SeError(f"{mode} needs availabilities")
        value = logic.series(availabilities) if mode == "series" else logic.parallel(availabilities)
        inputs: dict[str, Any] = {"availabilities": availabilities}
    elif mode == "k_of_n":
        if not availabilities or len(availabilities) != 1 or k is None or n is None:
            raise SeError("k_of_n needs exactly one availability (per replica), k and n")
        if k > n:
            raise SeError("k cannot exceed n")
        value = logic.k_of_n(availabilities[0], k, n)
        inputs = {"availability": availabilities[0], "k": k, "n": n}
    else:
        if mtbf_hours is None or mttr_hours is None:
            raise SeError("mtbf_mttr needs mtbf_hours and mttr_hours")
        value = logic.from_mtbf(mtbf_hours, mttr_hours)
        inputs = {"mtbf_hours": mtbf_hours, "mttr_hours": mttr_hours}
    summary = logic.availability_summary(value)
    return {
        "mode": mode,
        "inputs": inputs,
        **summary,
        "target_percent": target_percent,
        "meets_target": None if target_percent is None else summary["availability_percent"] >= target_percent,
        "assumption": logic.INDEPENDENCE_NOTE,
    }


@mcp.tool(annotations=READ)
async def plan_capacity(
    qps: Annotated[float, Field(gt=0, description="Peak requests per second.")],
    latency_ms: Annotated[float, Field(gt=0, description="Mean service time per request in milliseconds.")],
    concurrency_per_instance: Annotated[int, Field(ge=1, le=100000)],
    target_utilization: Annotated[float, Field(gt=0, le=1)] = 0.7,
    headroom_instances: Annotated[int, Field(ge=0, le=100, description="Spare instances (N+1 is 1).")] = 1,
    growth_rate_per_period: Annotated[float, Field(ge=0, le=10, description="Compound growth, 0.1 = 10%.")] = 0.0,
    horizon_periods: Annotated[int, Field(ge=0, le=60)] = 4,
) -> dict[str, Any]:
    """Size instances with Little's law: instances = ceil(qps * latency_sec / (concurrency_per_instance *
    target_utilization)), plus N+1 headroom, and project compound qps growth over horizon_periods."""
    return logic.capacity_plan(
        qps=qps,
        latency_ms=latency_ms,
        concurrency_per_instance=concurrency_per_instance,
        target_utilization=target_utilization,
        headroom_instances=headroom_instances,
        growth_rate_per_period=growth_rate_per_period,
        horizon_periods=horizon_periods,
    )


@mcp.tool(annotations=READ)
async def calculate_error_budget(target_percent: TargetPercent, window: SloWindow = "30d") -> dict[str, Any]:
    """Error budget of an SLO (minutes of full outage allowed per 28d, 30d or 365d window) and the multi-window
    burn-rate alerts: 14.4x over 1h and 6x over 6h (page), 3x over 24h and 1x over 72h (ticket), with error-rate
    thresholds and budget consumed."""
    return logic.error_budget(target_percent, window)


# --- SLOs ---------------------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def define_slo(
    project_id: ProjectId,
    name: Annotated[str, Field(min_length=1, max_length=200)],
    sli: Annotated[str, Field(min_length=1, max_length=500, description="What is measured, as good/total events.")],
    target_percent: TargetPercent,
    ctx: Context,
    window: SloWindow = "30d",
    journey: Annotated[str, Field(max_length=200, description="User journey or API.")] = "",
    dfx_id: Annotated[str, Field(pattern=r"^DFX-\d{3,6}$")] | None = None,
    nfr_id: NfrId | None = None,
) -> dict[str, Any]:
    """Record a service level objective (SLO-001, ...) for a user journey or API: SLI, target percent and window,
    with its computed error budget and burn-rate alerts. Optionally link the DFX requirement and the NFR it
    implements. unibot.se.rel derives rollout abort criteria from these SLOs."""
    store = _store(ctx, project_id)
    warnings: list[str] = []
    trace = await _link_nfr(store, nfr_id, warnings)
    budget = logic.error_budget(target_percent, window)
    async with _editing(store) as doc:
        if dfx_id is not None:
            _find(doc.requirements, dfx_id, "DFX requirement")
        slo = Slo(
            id=artifact_id("SLO", doc.next_slo),
            name=name,
            journey=journey,
            sli=sli,
            target_percent=target_percent,
            window=window,
            error_budget_minutes=budget["error_budget_minutes"],
            dfx_id=dfx_id,
            trace=trace,
        )
        doc.next_slo += 1
        doc.slos.append(slo)
    return result(store, doc.revision, slo_id=slo.id, slo=_dump(slo), error_budget=budget, warnings=warnings)


# --- Failure modes ------------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def add_failure_mode(
    project_id: ProjectId,
    component: Annotated[str, Field(min_length=1, max_length=200)],
    failure_mode: Annotated[str, Field(min_length=1, max_length=500)],
    effect: Annotated[str, Field(min_length=1, max_length=500)],
    severity: Score,
    occurrence: Score,
    detection: Score,
    ctx: Context,
    cause: Annotated[str, Field(max_length=500)] = "",
    current_controls: Annotated[str, Field(max_length=500)] = "",
    function: Annotated[str, Field(max_length=200)] = "",
    dfx_id: Annotated[str, Field(pattern=r"^DFX-\d{3,6}$")] | None = None,
) -> dict[str, Any]:
    """Add an FMEA failure mode (FM-001, ...) scored 1-10 for severity, occurrence and detection (10 = hardest to
    detect). Computes RPN = S * O * D and action_required = RPN >= 100 or severity >= 9."""
    store = _store(ctx, project_id)
    risk = logic.rpn(severity, occurrence, detection)
    async with _editing(store) as doc:
        if dfx_id is not None:
            _find(doc.requirements, dfx_id, "DFX requirement")
        item = FailureMode(
            id=artifact_id("FM", doc.next_fm),
            component=component,
            function=function,
            failure_mode=failure_mode,
            effect=effect,
            cause=cause,
            current_controls=current_controls,
            severity=severity,
            occurrence=occurrence,
            detection=detection,
            rpn=risk,
            action_required=logic.action_required(severity, risk),
            dfx_id=dfx_id,
        )
        doc.next_fm += 1
        doc.failure_modes.append(item)
    return result(store, doc.revision, fm_id=item.id, failure_mode=_dump(item), gate=doc.gates[GATE].model_dump())


@mcp.tool(annotations=WRITE)
async def update_failure_mode(
    project_id: ProjectId,
    fm_id: Annotated[str, Field(pattern=r"^FM-\d{3,6}$")],
    ctx: Context,
    mitigation: Annotated[str, Field(min_length=1, max_length=1000)] | None = None,
    severity: Score | None = None,
    occurrence: Score | None = None,
    detection: Score | None = None,
) -> dict[str, Any]:
    """Record the mitigation of a failure mode and re-score severity, occurrence and detection after it; RPN and
    action_required are recomputed and the previous score is kept in history. A failure mode counts as mitigated
    when it has a mitigation and its RPN is below 100."""
    if mitigation is None and severity is None and occurrence is None and detection is None:
        raise SeError("Nothing to update: give a mitigation or a new score")
    store = _store(ctx, project_id)
    async with _editing(store) as doc:
        item: FailureMode = _find(doc.failure_modes, fm_id, "Failure mode")
        item.history.append(
            FmeaScore(
                severity=item.severity,
                occurrence=item.occurrence,
                detection=item.detection,
                rpn=item.rpn,
                mitigation=item.mitigation,
            )
        )
        item.severity = severity or item.severity
        item.occurrence = occurrence or item.occurrence
        item.detection = detection or item.detection
        item.mitigation = mitigation or item.mitigation
        item.rpn = logic.rpn(item.severity, item.occurrence, item.detection)
        item.action_required = logic.action_required(item.severity, item.rpn)
        item.touch()
    previous = item.history[-1]
    return result(
        store,
        doc.revision,
        fm_id=fm_id,
        failure_mode=_dump(item),
        rpn_change={"from": previous.rpn, "to": item.rpn},
        mitigated=not logic.unmitigated(item),
        gate=doc.gates[GATE].model_dump(),
    )


@mcp.tool(annotations=READ)
async def rank_failure_modes(
    project_id: ProjectId, ctx: Context, top: Annotated[int, Field(ge=1, le=500)] | None = None
) -> dict[str, Any]:
    """Rank the project's failure modes by RPN (highest first; ties by severity), and list those that require
    action and those still unmitigated."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    ranked = sorted(doc.failure_modes, key=lambda item: (-item.rpn, -item.severity, item.id))
    return result(
        store,
        doc.revision,
        fm_ids=[item.id for item in ranked[:top]],
        ranking=[
            {
                "fm_id": item.id,
                "component": item.component,
                "failure_mode": item.failure_mode,
                "severity": item.severity,
                "occurrence": item.occurrence,
                "detection": item.detection,
                "rpn": item.rpn,
                "action_required": item.action_required,
                "mitigated": not logic.unmitigated(item),
            }
            for item in ranked[:top]
        ],
        action_required=[item.id for item in ranked if item.action_required],
        unmitigated=[item.id for item in ranked if logic.unmitigated(item)],
    )


# --- Scorecard and report -----------------------------------------------------------------------------------------


@mcp.tool(annotations=READ)
async def dfx_scorecard(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """The DFX gate: per-dimension maturity score (passed / assessed, level 1-5), open checklist gaps, unmitigated
    high-risk failure modes and the verdict pass, fail or incomplete that unibot.se.rel uses as release evidence."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    card = logic.scorecard(doc)
    return result(store, doc.revision, **card, published_gate=_dump(doc.gates[GATE]) if GATE in doc.gates else None)


def _report(store: ProjectStore, doc: DfxDoc, card: dict[str, Any]) -> str:
    lines = [
        f"# DFX report: {store.project_id}",
        "",
        f"Source: dfx.json revision {doc.revision}. Gate verdict: **{card['verdict']}** - {card['summary']}.",
        "",
        "## Scorecard",
        "",
        "| Dimension | Assessed | Passed | Failed | Score | Level |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for row in card["dimensions"]:
        score = "-" if row["score"] is None else f"{row['score']}%"
        level = "-" if row["maturity_level"] is None else str(row["maturity_level"])
        lines.append(
            f"| {row['dimension']} | {row['assessed']}/{row['checks']} | {row['passed']} | {row['failed']} | {score} | {level} |"
        )
    lines += ["", "## Blockers", ""] + ([f"- {item}" for item in card["blockers"]] or ["- None"])
    lines += ["", "## DFX requirements", ""]
    lines += [
        f"- {item.id} [{item.dimension}] {item.title}" + (f" (from {item.nfr_id})" if item.nfr_id else "")
        for item in doc.requirements
    ] or ["- None"]
    lines += ["", "## SLOs", ""]
    lines += [
        f"- {item.id} {item.name}: {item.target_percent}% over {item.window}, budget {item.error_budget_minutes} min"
        for item in doc.slos
    ] or ["- None"]
    lines += ["", "## Failure modes (by RPN)", "", "| FM | Component | Failure mode | S | O | D | RPN | Mitigated |"]
    lines.append("| --- | --- | --- | --- | --- | --- | --- | --- |")
    for item in sorted(doc.failure_modes, key=lambda fm: (-fm.rpn, fm.id)):
        mitigated = "yes" if not logic.unmitigated(item) else "no"
        lines.append(
            f"| {item.id} | {item.component} | {item.failure_mode} | {item.severity} | {item.occurrence} | "
            f"{item.detection} | {item.rpn} | {mitigated} |"
        )
    lines += ["", "## Open checklist gaps", ""]
    lines += [
        f"- {gap['check_id']} ({gap['severity']}) {gap['title']}: {gap['evidence']}" for gap in card["open_gaps"]
    ] or ["- None"]
    return "\n".join(lines) + "\n"


@mcp.tool(annotations=WRITE)
async def render_dfx_report(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Write the DFX report as Markdown to se/<project>/dfx/dfx-report.md: scorecard, blockers, DFX requirements,
    SLOs, failure modes by RPN and open checklist gaps. The user can open it in Documents."""
    store = _store(ctx, project_id)
    await store.charter()
    async with document_lock(store.project_id, DFX_REPORT):
        await store.require_open()
        doc = await _doc(store)
        card = logic.scorecard(doc)
        await store.write_text(DFX_REPORT, _report(store, doc, card))
    return result(
        store, doc.revision, path=store.name(DFX_REPORT), verdict=card["verdict"], source_revision=doc.revision
    )


@mcp.tool(annotations=DESTRUCTIVE)
async def delete_dfx_item(
    project_id: ProjectId,
    item_id: Annotated[str, Field(pattern=r"^(DFX|SLO|FM)-\d{3,6}$", description="A DFX-, SLO- or FM- id.")],
    ctx: Context,
) -> dict[str, Any]:
    """Permanently delete a DFX requirement, SLO or failure mode. Reports items and other stages' documents (such
    as releases) that still reference it."""
    store = _store(ctx, project_id)
    require_artifact_id(item_id, ["DFX", "SLO", "FM"], label="item_id")
    async with _editing(store) as doc:
        collections: dict[str, list[Any]] = {"DFX": doc.requirements, "SLO": doc.slos, "FM": doc.failure_modes}
        collection = collections[item_id.split("-")[0]]
        item = _find(collection, item_id, "Item")
        collection.remove(item)
        internal = [other.id for other in [*doc.slos, *doc.failure_modes] if getattr(other, "dfx_id", None) == item_id]
    external = await store.references(item_id, skip=(DFX,))
    warnings = [f"{other} still names {item_id} as its DFX requirement" for other in internal]
    warnings += [f"{path} still references {item_id}" for path in sorted(external)]
    return result(
        store, doc.revision, item_id=item_id, deleted=_dump(item), warnings=warnings, gate=doc.gates[GATE].model_dump()
    )
