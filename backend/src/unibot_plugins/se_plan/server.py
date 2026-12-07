"""unibot.se.plan: the Delivery Planner AINA's MCP server.

It writes ``se/<project>/plan/plan.json`` (the WBS tasks derived from the architecture, API specs and DFX items, with
three-point estimates and dependencies, the sprint plan, the risk register fed by unibot.se.dfx failure modes and
unibot.se.sec threats, the milestones and the milestone gate that unibot.se.rel reads) and ``plan/gantt.md``. Every
estimate and schedule is deterministic: PERT, the Critical Path Method and a greedy capacity-constrained scheduler.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel, Field

from unibot_plugins.se_plan import logic
from unibot_plugins.se_plan.models import (
    GATE,
    Milestone,
    MilestoneStatus,
    PlanDoc,
    Risk,
    RiskStatus,
    Sprint,
    Task,
    TaskStatus,
)
from unibot_plugins.sekit import (
    DESTRUCTIVE,
    READ,
    WRITE,
    ProjectId,
    ProjectStore,
    SeError,
    TraceLink,
    artifact_id,
    document_lock,
    make_link,
    result,
    suspect_links,
)
from unibot_plugins.sekit.contracts import (
    API_SPECS,
    ARCH,
    DFX,
    GANTT,
    PLAN,
    REQUIREMENTS,
    SEC,
    ApiSpecEvidence,
    ArchitectureEvidence,
    DfxEvidence,
    RequirementsDoc,
    SecurityEvidence,
    api_operations,
    endpoint_key,
    endpoint_ref,
)

AINA_ID = "unibot.se.plan"
VERSION = "0.1.0"
PACKAGE_DIR = Path(__file__).parent / "package"

mcp = MCPServer(AINA_ID, version=VERSION)

TaskId = Annotated[str, Field(pattern=r"^TSK-\d{3,6}$", description="A task, e.g. 'TSK-001'.")]
RiskId = Annotated[str, Field(pattern=r"^RSK-\d{3,6}$", description="A risk, e.g. 'RSK-001'.")]
MilestoneId = Annotated[str, Field(pattern=r"^MS-\d{3,6}$", description="A milestone, e.g. 'MS-001'.")]
TraceId = Annotated[
    str, Field(pattern=r"^(REQ|CMP|DFX|MIT)-\d{3,6}$", description="A requirement, component, DFX item or mitigation.")
]
Hours = Annotated[float, Field(gt=0, le=100000, description="Hours of effort.")]
Level = Annotated[int, Field(ge=1, le=5)]
IsoDate = Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="A date, e.g. '2026-12-31'.")]
_SPEC_FILE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\.json$")
# Which stage owns an upstream id, by prefix.
_STAGES = {"REQ": "req", "CMP": "arch", "DEP": "arch", "DFX": "dfx", "SLO": "dfx", "FM": "dfx", "THR": "sec",
           "MIT": "sec"}  # fmt: skip


def _store(ctx: Context, project_id: str) -> ProjectStore:
    return ProjectStore.for_call(ctx, project_id, owner=AINA_ID)


async def _doc(store: ProjectStore) -> PlanDoc:
    found = await store.read(PLAN, PlanDoc)
    return found if found is not None else PlanDoc(project_id=store.project_id)


@asynccontextmanager
async def _editing(store: ProjectStore) -> AsyncIterator[PlanDoc]:
    """Change plan.json; the milestone gate is recomputed with every saved change."""
    await store.charter()
    async with store.edit(PLAN, PlanDoc, create=lambda: PlanDoc(project_id=store.project_id)) as doc:
        yield doc
        doc.gates[GATE] = logic.gate_signal(logic.milestone_card(doc))


def _find(items: list[Any], item_id: str, label: str) -> Any:
    found = next((item for item in items if item.id == item_id), None)
    if found is None:
        raise SeError(f"{label} {item_id} does not exist")
    return found


def _dump(item: BaseModel) -> dict[str, Any]:
    return item.model_dump(mode="json", exclude_none=True)


async def _lenient(store: ProjectStore, path: str, model: type[Any]) -> Any:
    try:
        return await store.read(path, model)
    except SeError:
        return None  # an unreadable upstream document is reported by its owner


async def _upstream_versions(store: ProjectStore) -> dict[str, int]:
    """Current versions of every requirement, component, dependency, DFX item, failure mode, threat and mitigation."""
    versions: dict[str, int] = {}
    requirements = await _lenient(store, REQUIREMENTS, RequirementsDoc)
    for document in (
        requirements,
        await _lenient(store, ARCH, ArchitectureEvidence),
        await _lenient(store, DFX, DfxEvidence),
        await _lenient(store, SEC, SecurityEvidence),
    ):
        if document is not None:
            versions.update(document.versions())
    return versions


def _links(ids: list[str], versions: dict[str, int], warnings: list[str], relation: str) -> list[TraceLink]:
    links = []
    for item in dict.fromkeys(ids):
        stage = _STAGES[item.split("-")[0]]
        if item not in versions:
            warnings.append(f"{item} does not exist in the {stage} stage; the link is reported as suspect")
        links.append(make_link(item, stage=stage, versions=versions, relation=relation))
    return links


def _milestones_of(doc: PlanDoc, task_id: str) -> list[str]:
    return [item.id for item in doc.milestones if task_id in item.task_ids]


def _task_row(doc: PlanDoc, task: Task, schedule: dict[str, dict[str, Any]]) -> dict[str, Any]:
    row = {**_dump(task), "expected_hours": logic._round(logic.expected_hours(task)), "estimated": task.estimated}
    row["milestone_ids"] = _milestones_of(doc, task.id)
    row["sprint_id"] = next((item.id for item in doc.sprints if task.id in item.task_ids), None)
    if task.id in schedule:
        row["schedule"] = schedule[task.id]
    return row


# --- WBS ----------------------------------------------------------------------------------------------------------


async def _specs(store: ProjectStore) -> list[ApiSpecEvidence]:
    found = []
    for path in await store.list_paths(API_SPECS):
        if _SPEC_FILE.fullmatch(path.removeprefix(API_SPECS)):
            spec = await _lenient(store, path, ApiSpecEvidence)
            if spec is not None:
                found.append(spec)
    return sorted(found, key=lambda spec: spec.name)


@mcp.tool(annotations=WRITE)
async def generate_wbs(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Derive the work breakdown structure (TSK-001, ...) from upstream design: one build task per architecture
    component of unibot.se.arch (external systems excluded), one implementation task per API operation of
    unibot.se.api (depending on its component's task) and one design task per DFX item of unibot.se.dfx, each traced
    with the upstream versions. Idempotent: items already derived are skipped. Tasks start unestimated."""
    store = _store(ctx, project_id)
    architecture = await _lenient(store, ARCH, ArchitectureEvidence)
    specs = await _specs(store)
    dfx = await _lenient(store, DFX, DfxEvidence)
    versions = await _upstream_versions(store)
    components = sorted(architecture.components if architecture else [], key=lambda item: item.id)
    dfx_items = sorted(dfx.requirements if dfx else [], key=lambda item: item.id)
    if not components and not any(api_operations(spec.openapi) for spec in specs) and not dfx_items:
        raise SeError(
            "Nothing to derive: add components (unibot.se.arch), API operations (unibot.se.api) or DFX items "
            "(unibot.se.dfx), or add tasks by hand with add_task"
        )
    created: list[Task] = []
    skipped: list[str] = []
    excluded: list[str] = []
    warnings: list[str] = []
    async with _editing(store) as doc:
        by_origin = {task.origin: task for task in doc.tasks if task.origin}

        def add(origin: str, title: str, trace: list[TraceLink], depends_on: list[str]) -> None:
            if origin in by_origin:
                skipped.append(origin)
                return
            task = Task(id=artifact_id("TSK", doc.next_task), title=title[:200], origin=origin, trace=trace,
                        depends_on=depends_on)  # fmt: skip
            doc.next_task += 1
            doc.tasks.append(task)
            by_origin[origin] = task
            created.append(task)

        for component in components:
            if component.kind == "external":
                excluded.append(component.id)
                continue
            add(component.id, f"Build {component.name or component.id}",
                [make_link(component.id, stage="arch", versions=versions, relation="implements")], [])  # fmt: skip

        def component_task(component_id: str | None) -> list[str]:
            task = by_origin.get(component_id) if component_id else None
            return [task.id] if task is not None else []

        for spec in specs:
            for method, path, operation in api_operations(spec.openapi):
                ids = [item for item in operation.get("x-trace") or [] if re.fullmatch(r"(REQ|DFX)-\d{3,6}", str(item))]
                trace = _links(ids, versions, warnings, "implements")
                if spec.component_id:
                    trace.insert(0, make_link(spec.component_id, stage="arch", versions=versions, relation="part_of"))
                add(endpoint_ref(spec.name, method, path), f"Implement {endpoint_key(method, path)} ({spec.name} API)",
                    trace, component_task(spec.component_id))  # fmt: skip
        for item in dfx_items:
            add(item.id, f"DFX {item.dimension or 'design'}: {item.title or item.id}",
                [make_link(item.id, stage="dfx", versions=versions, relation="implements")],
                component_task(item.component_id))  # fmt: skip
    unestimated = [task.id for task in doc.tasks if not task.estimated]
    return result(
        store,
        doc.revision,
        task_ids=[task.id for task in created],
        tasks=[
            {"task_id": task.id, "title": task.title, "origin": task.origin, "depends_on": task.depends_on}
            for task in created
        ],  # fmt: skip
        already_derived=sorted(skipped),
        excluded_external_components=excluded,
        unestimated_task_ids=unestimated,
        next_step="Estimate each task with add_task (optimistic, most_likely, pessimistic hours)"
        if unestimated
        else "",
        warnings=sorted(set(warnings)),
    )


@mcp.tool(annotations=WRITE)
async def add_task(
    project_id: ProjectId,
    ctx: Context,
    title: Annotated[str, Field(min_length=1, max_length=200)] | None = None,
    optimistic: Hours | None = None,
    most_likely: Hours | None = None,
    pessimistic: Hours | None = None,
    depends_on: Annotated[list[TaskId], Field(max_length=50)] | None = None,
    owner: Annotated[str, Field(max_length=200)] | None = None,
    status: TaskStatus | None = None,
    milestone_id: MilestoneId | None = None,
    trace_ids: Annotated[list[TraceId], Field(max_length=20)] | None = None,
    task_id: TaskId | None = None,
) -> dict[str, Any]:
    """Add a WBS task (TSK-001, ...) or update one (task_id; only the fields given change): title, three-point
    estimate in hours (0 < optimistic <= most_likely <= pessimistic), depends_on (tasks that must finish first;
    cycles are refused), owner, status (todo, in_progress, blocked, done), the milestone that requires it, and
    trace links to requirements, components, DFX items or mitigations (REQ-, CMP-, DFX-, MIT-, with versions).
    Returns the task and the milestone gate."""
    store = _store(ctx, project_id)
    warnings: list[str] = []
    trace = _links(trace_ids, await _upstream_versions(store), warnings, "implements") if trace_ids else None
    async with _editing(store) as doc:
        if task_id is None:
            if title is None:
                raise SeError("A new task needs a title")
            task = Task(id=artifact_id("TSK", doc.next_task), title=title)
            doc.next_task += 1
            doc.tasks.append(task)
            created = True
        else:
            task = _find(doc.tasks, task_id, "Task")
            created = False
        estimate = [
            given if given is not None else current
            for given, current in ((optimistic, task.optimistic), (most_likely, task.most_likely),
                                   (pessimistic, task.pessimistic))
        ]  # fmt: skip
        if any(value is not None for value in (optimistic, most_likely, pessimistic)):
            if any(value is None for value in estimate):
                raise SeError("Give the whole three-point estimate: optimistic, most_likely and pessimistic hours")
            problem = logic.check_estimate(*estimate)  # type: ignore[arg-type]
            if problem is not None:
                raise SeError(f"Invalid estimate for {task.id}: {problem}")
        if depends_on is not None:
            known = {item.id for item in doc.tasks}
            unknown = sorted(set(depends_on) - known)
            if unknown:
                raise SeError(f"Unknown tasks in depends_on: {', '.join(unknown)}")
            if task.id in depends_on:
                raise SeError(f"{task.id} cannot depend on itself")
        changes = {
            "title": title,
            "optimistic": estimate[0],
            "most_likely": estimate[1],
            "pessimistic": estimate[2],
            "depends_on": sorted(set(depends_on)) if depends_on is not None else None,
            "owner": owner,
            "status": status,
            "trace": trace,
        }
        changed = [name for name, value in changes.items() if value is not None and getattr(task, name) != value]
        for name in changed:
            setattr(task, name, changes[name])
        if milestone_id is not None:
            milestone = _find(doc.milestones, milestone_id, "Milestone")
            if task.id not in milestone.task_ids:
                milestone.task_ids.append(task.id)
                milestone.touch()
        if changed and not created:
            task.touch()
        schedule = logic.schedule_of(doc)
        if not schedule["acyclic"] and task.id in schedule["cycle_task_ids"]:
            cycle = next(cycle for cycle in schedule["cycles"] if task.id in cycle)
            raise SeError(f"depends_on would create a dependency cycle: {' -> '.join(cycle)}")
    if not task.estimated:
        warnings.append(f"{task.id} has no estimate: it counts as 0 hours in schedules")
    rows = {row["task_id"]: row for row in schedule.get("schedule", [])}
    return result(
        store,
        doc.revision,
        task_id=task.id,
        created=created,
        changed=changed,
        task=_task_row(doc, task, rows),
        gate=doc.gates[GATE].model_dump(),
        warnings=warnings,
    )


# --- Estimates and schedule ---------------------------------------------------------------------------------------


class EstimateInput(BaseModel):
    name: str = Field(default="", max_length=200)
    optimistic: float = Field(gt=0)
    most_likely: float = Field(gt=0)
    pessimistic: float = Field(gt=0)


@mcp.tool(annotations=READ)
async def estimate_pert(
    ctx: Context,
    project_id: ProjectId | None = None,
    estimates: Annotated[list[EstimateInput], Field(min_length=1, max_length=500)] | None = None,
    target_hours: Annotated[float, Field(gt=0)] | None = None,
) -> dict[str, Any]:
    """PERT three-point estimation: per item expected E = (O + 4M + P) / 6, standard deviation SD = (P - O) / 6 and
    variance SD^2. With project_id it uses the project's estimated tasks and aggregates along the critical path
    (variances add); with estimates it aggregates the given items in sequence. Returns the project mean and SD, the
    exact normal-CDF probability (erf) of finishing within target_hours and the P50/P80/P90/P95 estimates."""
    if (project_id is None) == (estimates is None):
        raise SeError("Give project_id (the project's tasks) or estimates (three-point estimates), not both")
    if estimates is not None:
        items, values = [], []
        for index, item in enumerate(estimates, start=1):
            problem = logic.check_estimate(item.optimistic, item.most_likely, item.pessimistic)
            if problem is not None:
                raise SeError(f"Estimate {index} ({item.name or 'unnamed'}): {problem}")
            values.append(logic.pert(item.optimistic, item.most_likely, item.pessimistic))
            rounded = {key: logic._round(value) for key, value in values[-1].items()}
            items.append({"name": item.name or f"item {index}", **item.model_dump(exclude={"name"}), **rounded})
        return {"basis": "sequence", "items": items, "project": logic.aggregate(values, target_hours)}
    store = _store(ctx, project_id)  # type: ignore[arg-type]
    doc = await _doc(store)
    if not doc.tasks:
        raise SeError("The plan has no tasks; derive them with generate_wbs or add them with add_task")
    schedule = logic.schedule_of(doc)
    if not schedule["acyclic"]:
        raise SeError(f"The task dependencies have cycles: {'; '.join(' -> '.join(c) for c in schedule['cycles'])}")
    critical = set(schedule["critical_path"])
    rows, raw = [], []
    for task in doc.tasks:
        if not task.estimated:
            continue
        estimate = logic.pert(task.optimistic, task.most_likely, task.pessimistic)  # type: ignore[arg-type]
        rows.append({"task_id": task.id, "title": task.title, "optimistic": task.optimistic,
                     "most_likely": task.most_likely, "pessimistic": task.pessimistic,
                     **{key: logic._round(value) for key, value in estimate.items()},
                     "on_critical_path": task.id in critical})  # fmt: skip
        if task.id in critical:
            raw.append(estimate)
    return result(
        store,
        doc.revision,
        basis="critical_path",
        tasks=rows,
        critical_path=schedule["critical_path"],
        project=logic.aggregate(raw, target_hours),
        total_effort_hours=logic._round(sum(logic.expected_hours(task) for task in doc.tasks)),
        unestimated_task_ids=[task.id for task in doc.tasks if not task.estimated],
    )


@mcp.tool(annotations=READ)
async def compute_critical_path(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Critical Path Method over the task dependency graph with PERT expected durations: forward pass (early start
    and finish), backward pass (late start and finish), total and free float (slack) per task, the critical tasks
    (zero float), one critical path from start to finish and the project duration in hours. Dependency cycles are
    reported with the tasks in them instead of scheduled; dependencies on deleted tasks are listed."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    schedule = logic.schedule_of(doc)
    titles = {task.id: task.title for task in doc.tasks}
    for row in schedule.get("schedule", []):
        row["title"] = titles[row["task_id"]]
    return result(
        store,
        doc.revision,
        **schedule,
        unestimated_task_ids=[task.id for task in doc.tasks if not task.estimated],
    )


@mcp.tool(annotations=WRITE)
async def plan_sprints(
    project_id: ProjectId,
    sprint_capacity_hours: Annotated[float, Field(gt=0, le=100000, description="Team capacity per sprint.")],
    ctx: Context,
    max_sprints: Annotated[int, Field(ge=1, le=200)] | None = None,
) -> dict[str, Any]:
    """Plan sprints (SPR-001, ...) for the unfinished tasks with a greedy capacity-constrained topological
    scheduler: each sprint takes eligible tasks (all dependencies done or scheduled earlier or in the same sprint),
    least total float first, while they fit sprint_capacity_hours (PERT expected hours). Replaces the previous sprint
    plan and reports tasks left unscheduled (too large, cyclic, waiting on them, beyond max_sprints)."""
    store = _store(ctx, project_id)
    async with _editing(store) as doc:
        schedule = logic.schedule_of(doc)
        floats = {row["task_id"]: row["total_float"] for row in schedule.get("schedule", [])}
        planned, unscheduled = logic.plan_sprints(doc.tasks, sprint_capacity_hours, max_sprints, floats)
        doc.sprints = [
            Sprint(id=artifact_id("SPR", index), capacity_hours=sprint_capacity_hours, planned_hours=hours,
                   task_ids=task_ids)
            for index, (task_ids, hours) in enumerate(planned, start=1)
        ]  # fmt: skip
        doc.sprint_capacity_hours = sprint_capacity_hours
    warnings = [f"{task.id} has no estimate and counts as 0 hours" for task in doc.tasks
                if not task.estimated and task.status != "done"]  # fmt: skip
    return result(
        store,
        doc.revision,
        sprint_ids=[item.id for item in doc.sprints],
        sprints=[
            {**_dump(item), "utilization_percent": round(100 * item.planned_hours / item.capacity_hours, 1)}
            for item in doc.sprints
        ],
        unscheduled=unscheduled,
        done_task_ids=[task.id for task in doc.tasks if task.status == "done"],
        warnings=warnings,
    )


# --- Risks --------------------------------------------------------------------------------------------------------


def _ceil_half(value: int) -> int:
    """A 1-10 FMEA rating on the 1-5 risk scale."""
    return max(1, min(5, (value + 1) // 2))


@mcp.tool(annotations=WRITE)
async def import_upstream_risks(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Import delivery risks (RSK-001, ...) from upstream evidence: every unmitigated failure mode of unibot.se.dfx
    (action required, RPN not brought under 100; probability and impact from occurrence and severity halved) and
    every open High/Critical threat of unibot.se.sec (CVSS >= 7.0 without a control in force; Critical scores 4x5,
    High 3x4; planned mitigations become the plan), traced with versions. Deduplicated by origin; also reports
    imported risks whose upstream item is now resolved."""
    store = _store(ctx, project_id)
    dfx = await _lenient(store, DFX, DfxEvidence)
    sec = await _lenient(store, SEC, SecurityEvidence)
    if dfx is None and sec is None:
        raise SeError("There is no DFX analysis (unibot.se.dfx) or threat model (unibot.se.sec) to import from")
    versions = await _upstream_versions(store)
    candidates: list[dict[str, Any]] = []
    for mode in sorted(dfx.failure_modes if dfx else [], key=lambda item: item.id):
        if mode.unmitigated:
            candidates.append(
                {
                    "origin": mode.id,
                    "stage": "dfx",
                    "title": f"{mode.component}: {mode.failure_mode} ({mode.effect})",
                    "probability": _ceil_half(mode.occurrence),
                    "impact": _ceil_half(mode.severity),
                    "category": "reliability",
                    "mitigation_plan": mode.mitigation,
                }
            )
    for threat in sec.open_high_threats() if sec else []:
        critical = (threat.cvss_score or 0) >= 9.0
        planned = [item.title for item in sec.mitigations if threat.id in item.threat_ids]  # type: ignore[union-attr]
        candidates.append(
            {
                "origin": threat.id,
                "stage": "sec",
                "title": f"{threat.title} (CVSS {threat.cvss_score})",
                "probability": 4 if critical else 3,
                "impact": 5 if critical else 4,
                "category": "security",
                "mitigation_plan": "; ".join(planned),
            }
        )
    created: list[Risk] = []
    skipped: list[str] = []
    async with _editing(store) as doc:
        origins = {item.origin for item in doc.risks if item.origin}
        for candidate in candidates:
            if candidate["origin"] in origins:
                skipped.append(candidate["origin"])
                continue
            risk = Risk(
                id=artifact_id("RSK", doc.next_risk),
                title=candidate["title"][:300],
                probability=candidate["probability"],
                impact=candidate["impact"],
                score=candidate["probability"] * candidate["impact"],
                category=candidate["category"],
                mitigation_plan=candidate["mitigation_plan"][:2000],
                origin=candidate["origin"],
                trace=[
                    make_link(candidate["origin"], stage=candidate["stage"], versions=versions, relation="derives_from")
                ],  # fmt: skip
            )
            doc.next_risk += 1
            doc.risks.append(risk)
            created.append(risk)
        still_open = {candidate["origin"] for candidate in candidates}
        resolved = [
            {"risk_id": item.id, "origin": item.origin, "status": item.status}
            for item in doc.risks
            if item.origin and item.origin not in still_open and item.status in ("open", "mitigating")
        ]
    return result(
        store,
        doc.revision,
        risk_ids=[item.id for item in created],
        risks=[
            {
                "risk_id": item.id,
                "origin": item.origin,
                "score": item.score,
                "title": item.title,
                "level": logic.risk_level(item.score),
            }
            for item in created
        ],  # fmt: skip
        already_imported=sorted(skipped),
        upstream_resolved=resolved,
        gate=doc.gates[GATE].model_dump(),
        warnings=[
            f"{item['risk_id']} ({item['origin']}) is resolved upstream; set it to mitigated or closed"
            for item in resolved
        ],  # fmt: skip
    )


@mcp.tool(annotations=WRITE)
async def add_risk(
    project_id: ProjectId,
    ctx: Context,
    title: Annotated[str, Field(min_length=1, max_length=300)] | None = None,
    probability: Level | None = None,
    impact: Level | None = None,
    category: Annotated[str, Field(max_length=100)] | None = None,
    owner: Annotated[str, Field(max_length=200)] | None = None,
    mitigation_plan: Annotated[str, Field(max_length=2000)] | None = None,
    status: RiskStatus | None = None,
    trace_ids: Annotated[list[TraceId], Field(max_length=20)] | None = None,
    risk_id: RiskId | None = None,
) -> dict[str, Any]:
    """Add a delivery risk (RSK-001, ...) or update one (risk_id; only the fields given change): title,
    probability and impact on 1-5 (score = probability x impact; 15 or more is critical), category, owner,
    mitigation plan, status (open, mitigating, mitigated, accepted, closed) and trace links. An open critical risk
    without a mitigation plan fails the milestone gate."""
    store = _store(ctx, project_id)
    warnings: list[str] = []
    trace = _links(trace_ids, await _upstream_versions(store), warnings, "relates_to") if trace_ids else None
    async with _editing(store) as doc:
        if risk_id is None:
            if title is None or probability is None or impact is None:
                raise SeError("A new risk needs a title, probability and impact")
            risk = Risk(id=artifact_id("RSK", doc.next_risk), title=title, probability=probability, impact=impact,
                        score=probability * impact)  # fmt: skip
            doc.next_risk += 1
            doc.risks.append(risk)
            created = True
        else:
            risk = _find(doc.risks, risk_id, "Risk")
            created = False
        changes = {
            "title": title,
            "probability": probability,
            "impact": impact,
            "category": category,
            "owner": owner,
            "mitigation_plan": mitigation_plan,
            "status": status,
            "trace": trace,
        }
        changed = [name for name, value in changes.items() if value is not None and getattr(risk, name) != value]
        for name in changed:
            setattr(risk, name, changes[name])
        risk.score = risk.probability * risk.impact
        if changed and not created:
            risk.touch()
    if risk in logic.unplanned_critical(doc.risks):
        warnings.append(f"{risk.id} is critical (score {risk.score}) without a mitigation plan: it fails the gate")
    return result(
        store,
        doc.revision,
        risk_id=risk.id,
        created=created,
        risk={**_dump(risk), "level": logic.risk_level(risk.score)},
        gate=doc.gates[GATE].model_dump(),
        warnings=warnings,
    )


@mcp.tool(annotations=READ)
async def risk_heatmap(
    project_id: ProjectId, ctx: Context, top: Annotated[int, Field(ge=1, le=100)] = 10
) -> dict[str, Any]:
    """The risk register as a 5x5 probability x impact matrix (impact 5 on the first row; levels: critical >= 15,
    high >= 10, medium >= 5, low) of the risks that are not closed, the top risks by score, the exposure of open
    risks (total score, counts by level, critical risks without a plan) and counts by status and owner."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    return result(store, doc.revision, risks=len(doc.risks), **logic.heatmap(doc.risks, top))


# --- Milestones ---------------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def define_milestone(
    project_id: ProjectId,
    ctx: Context,
    name: Annotated[str, Field(min_length=1, max_length=200)] | None = None,
    target_date: IsoDate | None = None,
    task_ids: Annotated[list[TaskId], Field(max_length=500)] | None = None,
    required: bool | None = None,
    status: MilestoneStatus | None = None,
    milestone_id: MilestoneId | None = None,
) -> dict[str, Any]:
    """Create a delivery milestone (MS-001, ...) or update one (milestone_id; only the fields given change): name,
    target date, the tasks it requires, whether the release needs it (required, default true) and status (planned,
    at_risk, achieved, missed). A milestone is achieved only when all its tasks are done. Recomputes the milestone
    gate that unibot.se.rel reads as plan.milestones."""
    store = _store(ctx, project_id)
    async with _editing(store) as doc:
        if task_ids is not None:
            unknown = sorted(set(task_ids) - {task.id for task in doc.tasks})
            if unknown:
                raise SeError(f"Unknown tasks: {', '.join(unknown)}")
        if milestone_id is None:
            if name is None:
                raise SeError("A new milestone needs a name")
            milestone = Milestone(id=artifact_id("MS", doc.next_milestone), name=name)
            doc.next_milestone += 1
            doc.milestones.append(milestone)
            created = True
        else:
            milestone = _find(doc.milestones, milestone_id, "Milestone")
            created = False
        changes = {
            "name": name,
            "target_date": target_date,
            "task_ids": list(dict.fromkeys(task_ids)) if task_ids is not None else None,
            "required": required,
            "status": status,
        }
        changed = [key for key, value in changes.items() if value is not None and getattr(milestone, key) != value]
        for key in changed:
            setattr(milestone, key, changes[key])
        if milestone.status == "achieved" and "status" in changed:
            tasks = {task.id: task for task in doc.tasks}
            open_tasks = [item for item in milestone.task_ids if item not in tasks or tasks[item].status != "done"]
            if open_tasks:
                raise SeError(f"{milestone.id} cannot be achieved while tasks are not done: {', '.join(open_tasks)}")
        if changed and not created:
            milestone.touch()
    card = logic.milestone_card(doc)
    return result(
        store,
        doc.revision,
        milestone_id=milestone.id,
        created=created,
        milestone=next(row for row in card["milestones"] if row["milestone_id"] == milestone.id),
        gate=doc.gates[GATE].model_dump(),
    )


@mcp.tool(annotations=READ)
async def evaluate_milestones(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """The milestone gate that unibot.se.rel reads as plan.milestones: incomplete without milestones; fail when a
    required milestone is missed, is not achieved while its tasks are open or blocked, or is marked achieved with
    open tasks, or when an open critical risk (score >= 15) has no mitigation plan; pass when every required
    milestone is achieved with all its tasks done. Returns blockers and progress per milestone."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    card = logic.milestone_card(doc)
    return result(store, doc.revision, **card, published_gate=_dump(doc.gates[GATE]) if GATE in doc.gates else None)


@mcp.tool(annotations=READ)
async def list_plan(
    project_id: ProjectId,
    ctx: Context,
    status: TaskStatus | None = None,
    owner: Annotated[str, Field(max_length=200)] | None = None,
    milestone_id: MilestoneId | None = None,
) -> dict[str, Any]:
    """List the plan: tasks (filtered by status, owner or milestone) with PERT expected hours, CPM schedule,
    sprint and milestones; the sprints, milestones with progress, risks, the milestone gate, and suspect links:
    tasks and risks whose upstream requirement, component, DFX item, failure mode, threat or mitigation changed or
    disappeared since they were linked."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    schedule = logic.schedule_of(doc)
    rows = {row["task_id"]: row for row in schedule.get("schedule", [])}
    required_by = set(_find(doc.milestones, milestone_id, "Milestone").task_ids) if milestone_id else None
    tasks = [
        _task_row(doc, task, rows)
        for task in doc.tasks
        if (status is None or task.status == status)
        and (owner is None or task.owner == owner)
        and (required_by is None or task.id in required_by)
    ]
    versions = await _upstream_versions(store)
    suspects = [s.model_dump() for item in doc.tasks for s in suspect_links(item.id, item.trace, versions)]
    suspects += [s.model_dump() for item in doc.risks for s in suspect_links(item.id, item.trace, versions)]
    card = logic.milestone_card(doc)
    return result(
        store,
        doc.revision,
        task_ids=[row["id"] for row in tasks],
        tasks=tasks,
        sprints=[_dump(item) for item in doc.sprints],
        milestones=card["milestones"],
        risks=[{**_dump(item), "level": logic.risk_level(item.score)} for item in doc.risks],
        gate={key: card[key] for key in ("verdict", "summary", "blockers")},
        acyclic=schedule["acyclic"],
        cycles=schedule.get("cycles", []),
        suspect_links=suspects,
    )


@mcp.tool(annotations=WRITE)
async def render_gantt(
    project_id: ProjectId,
    ctx: Context,
    start_date: IsoDate | None = None,
    hours_per_day: Annotated[float, Field(gt=0, le=24)] = 8,
) -> dict[str, Any]:
    """Render the plan as a deterministic Mermaid Gantt chart and save it as Markdown with a mermaid code block,
    se/<project>/plan/gantt.md: tasks at their CPM early start and finish (hours_per_day working hours per
    calendar day from start_date, default today), one section per milestone, critical tasks marked crit, done and
    active tasks marked, and the milestones. Returns the raw Mermaid text and the path."""
    store = _store(ctx, project_id)
    charter = await store.charter()
    start = date.fromisoformat(start_date) if start_date else date.today()
    async with document_lock(store.project_id, GANTT):
        await store.require_open()
        doc = await _doc(store)
        if not doc.tasks:
            raise SeError("The plan has no tasks to draw; derive them with generate_wbs or add them with add_task")
        schedule = logic.schedule_of(doc)
        if not schedule["acyclic"]:
            raise SeError(f"The task dependencies have cycles: {'; '.join(' -> '.join(c) for c in schedule['cycles'])}")
        mermaid = logic.render_gantt(f"Delivery plan of {charter.name}", doc, schedule, start, hours_per_day)
        source = f"Generated from plan.json revision {doc.revision} by unibot.se.plan; do not edit by hand."
        await store.write_text(GANTT, f"# Delivery plan of {charter.name}\n\n{source}\n\n```mermaid\n{mermaid}```\n")
    return result(
        store,
        doc.revision,
        path=store.name(GANTT),
        mermaid=mermaid,
        start_date=start.isoformat(),
        project_duration_hours=schedule["project_duration_hours"],
        critical_path=schedule["critical_path"],
    )


@mcp.tool(annotations=DESTRUCTIVE)
async def delete_task(project_id: ProjectId, task_id: TaskId, ctx: Context) -> dict[str, Any]:
    """Permanently delete a task. It is removed from the depends_on of other tasks, from milestones and from the
    sprint plan (each reported), and the milestone gate is recomputed. Reports other documents that still
    reference it."""
    store = _store(ctx, project_id)
    async with _editing(store) as doc:
        task = _find(doc.tasks, task_id, "Task")
        doc.tasks.remove(task)
        dependents = []
        for other in doc.tasks:
            if task_id in other.depends_on:
                other.depends_on.remove(task_id)
                other.touch()
                dependents.append(other.id)
        milestones = []
        for milestone in doc.milestones:
            if task_id in milestone.task_ids:
                milestone.task_ids.remove(task_id)
                milestone.touch()
                milestones.append(milestone.id)
        sprints = []
        for sprint in doc.sprints:
            if task_id in sprint.task_ids:
                sprint.task_ids.remove(task_id)
                sprint.planned_hours = logic._round(max(0.0, sprint.planned_hours - logic.expected_hours(task)))
                sprints.append(sprint.id)
    references = await store.references(task_id, skip=(PLAN,))
    warnings = [f"{item} no longer depends on {task_id}; check its order" for item in dependents]
    warnings += [f"{path} still references {task_id}" for path in sorted(references)]
    return result(
        store,
        doc.revision,
        task_id=task_id,
        deleted=_dump(task),
        cleaned_dependencies=dependents,
        removed_from_milestones=milestones,
        removed_from_sprints=sprints,
        downstream_references=dict(sorted(references.items())),
        gate=doc.gates[GATE].model_dump(),
        warnings=warnings,
    )
