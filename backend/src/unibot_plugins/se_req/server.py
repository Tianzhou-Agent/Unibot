"""unibot.se.req: the Requirements Analyst AINA's MCP server.

It writes the project charter (``se/<project>/project.json``), the requirements (``se/<project>/req/requirements.json``)
and immutable baselines (``se/<project>/req/baselines/<tag>.json``). Every analysis is deterministic.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from unibot_plugins.se_req import logic
from unibot_plugins.sekit import (
    DESTRUCTIVE,
    READ,
    SEGMENT_PATTERN,
    WRITE,
    ProjectId,
    ProjectStore,
    SeError,
    artifact_id,
    require_artifact_id,
    result,
    safe_segment,
)
from unibot_plugins.sekit.contracts import (
    BASELINES,
    CHARTER,
    CLOSURE,
    DFX,
    FEEDBACK,
    REQUIREMENTS,
    AcceptanceCriterion,
    Baseline,
    ChangeProposal,
    Moscow,
    NfrCategory,
    ProjectCharter,
    Requirement,
    RequirementKind,
    RequirementsDoc,
    RequirementStatus,
    StageGates,
    WsjfScore,
    Closure,
    diff_requirements,
)

AINA_ID = "unibot.se.req"
VERSION = "0.1.0"
PACKAGE_DIR = Path(__file__).parent / "package"

mcp = MCPServer(AINA_ID, version=VERSION)

RequirementId = Annotated[str, Field(description="A requirement id, e.g. 'REQ-001'.", pattern=r"^REQ-\d{3,6}$")]
Tag = Annotated[str, Field(description="Baseline tag, e.g. 'v1' or 'sprint-3'.", pattern=SEGMENT_PATTERN)]
Text = Annotated[str, Field(min_length=1, max_length=2000)]
ShortList = Annotated[list[Annotated[str, Field(min_length=1, max_length=300)]], Field(max_length=50)]


def _store(ctx: Context, project_id: str) -> ProjectStore:
    return ProjectStore.for_call(ctx, project_id, owner=AINA_ID)


def _missing_project(store: ProjectStore) -> str:
    return f"Project {store.project_id!r} has no requirements yet; add one with add_requirement"


async def _requirements(store: ProjectStore) -> RequirementsDoc:
    found = await store.read(REQUIREMENTS, RequirementsDoc)
    return found if found is not None else RequirementsDoc(project_id=store.project_id)


def _require(document: RequirementsDoc, requirement_id: str) -> Requirement:
    found = document.find(requirement_id)
    if found is None:
        raise SeError(f"Requirement {requirement_id} does not exist in project {document.project_id!r}")
    return found


def _dump(requirement: Requirement) -> dict[str, Any]:
    return requirement.model_dump(mode="json", exclude_none=True)


def _findings(requirements: list[Requirement]) -> list[dict[str, Any]]:
    return [finding.model_dump() for item in requirements for finding in logic.lint(item)]


# --- Project ------------------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def init_project(
    project_id: ProjectId,
    name: Annotated[str, Field(min_length=1, max_length=200)],
    ctx: Context,
    description: Annotated[str, Field(max_length=2000)] = "",
    goals: ShortList | None = None,
    stakeholders: ShortList | None = None,
    constraints: ShortList | None = None,
) -> dict[str, Any]:
    """Create a software project's charter (project id slug, name, goals, stakeholders, constraints). Every other
    SE tool (requirements, DFX, release) works inside a project created here. Fails if the project exists."""
    store = _store(ctx, project_id)
    created = ProjectCharter(
        project_id=project_id,
        name=name,
        description=description,
        goals=list(goals or []),
        stakeholders=list(stakeholders or []),
        constraints=list(constraints or []),
    )
    async with store.edit(CHARTER, ProjectCharter, create=lambda: created) as charter:
        if charter.revision > 0:
            raise SeError(f"Project {project_id!r} already exists; read it with get_project")
    return result(store, charter.revision, charter=charter.model_dump(mode="json"))


@mcp.tool(annotations=READ)
async def get_project(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Read a project's charter and a summary of its artifacts across all SE stages: requirement counts by kind,
    status and priority, baselines, the documents each stage keeps, the DFX gate verdict and closure status."""
    store = _store(ctx, project_id)
    charter = await store.charter()
    requirements = await _requirements(store)
    paths = await store.list_paths("")
    stages: dict[str, list[str]] = {}
    for path in paths:
        stage = path.split("/", 1)[0] if "/" in path else "project"
        stages.setdefault(stage, []).append(path)
    counts: dict[str, dict[str, int]] = {"kind": {}, "status": {}, "priority": {}}
    for item in requirements.requirements:
        for field, value in (("kind", item.kind), ("status", item.status), ("priority", item.priority)):
            counts[field][value] = counts[field].get(value, 0) + 1
    dfx = await store.read(DFX, StageGates) if DFX in paths else None
    closure = await store.read(CLOSURE, Closure) if CLOSURE in paths else None
    return result(
        store,
        charter.revision,
        charter=charter.model_dump(mode="json"),
        requirements={
            "revision": requirements.revision,
            "total": len(requirements.requirements),
            **counts,
            "open_change_proposals": sum(1 for item in requirements.change_proposals if item.status == "proposed"),
        },
        baselines=[path.removeprefix(BASELINES).removesuffix(".json") for path in paths if path.startswith(BASELINES)],
        stages=stages,
        dfx_gate=(dfx.gates["dfx_scorecard"].model_dump() if dfx and "dfx_scorecard" in dfx.gates else None),
        closure_status=closure.status if closure is not None else "open",
    )


# --- Requirements -------------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def add_requirement(
    project_id: ProjectId,
    kind: RequirementKind,
    title: Annotated[str, Field(min_length=1, max_length=200)],
    text: Text,
    ctx: Context,
    rationale: Annotated[str, Field(max_length=2000)] = "",
    source: Annotated[str, Field(max_length=300)] = "",
    priority: Moscow = "should",
    status: RequirementStatus = "draft",
    acceptance_criteria: Annotated[list[AcceptanceCriterion], Field(max_length=20)] | None = None,
    nfr_category: NfrCategory | None = None,
    target_metric: Annotated[str, Field(max_length=300)] | None = None,
) -> dict[str, Any]:
    """Add a functional or non-functional requirement (id REQ-001, REQ-002, ...) with rationale, source, MoSCoW
    priority and Given/When/Then acceptance criteria. For a non-functional one give its ISO 25010 category and a
    measurable target_metric (e.g. 'p95 latency <= 200 ms'). Write text in EARS form: 'The <system> shall ...'.
    Returns the requirement and its lint findings."""
    store = _store(ctx, project_id)
    await store.charter()
    async with store.edit(REQUIREMENTS, RequirementsDoc, create=lambda: RequirementsDoc(project_id=project_id)) as doc:
        requirement = Requirement(
            id=artifact_id("REQ", doc.next_requirement),
            kind=kind,
            title=title,
            text=text,
            rationale=rationale,
            source=source,
            priority=priority,
            status=status,
            acceptance_criteria=acceptance_criteria or [],
            nfr_category=nfr_category,
            target_metric=target_metric,
        )
        doc.next_requirement += 1
        doc.requirements.append(requirement)
    return result(
        store,
        doc.revision,
        requirement_id=requirement.id,
        requirement=_dump(requirement),
        findings=_findings([requirement]),
    )


@mcp.tool(annotations=WRITE)
async def update_requirement(
    project_id: ProjectId,
    requirement_id: RequirementId,
    ctx: Context,
    title: Annotated[str, Field(min_length=1, max_length=200)] | None = None,
    text: Text | None = None,
    rationale: Annotated[str, Field(max_length=2000)] | None = None,
    source: Annotated[str, Field(max_length=300)] | None = None,
    priority: Moscow | None = None,
    status: RequirementStatus | None = None,
    acceptance_criteria: Annotated[list[AcceptanceCriterion], Field(max_length=20)] | None = None,
    nfr_category: NfrCategory | None = None,
    target_metric: Annotated[str, Field(max_length=300)] | None = None,
) -> dict[str, Any]:
    """Change a requirement's text, title, rationale, source, priority, status, acceptance criteria, NFR category
    or target metric; only the fields given change. Its version and updated_at advance, so artifacts derived from
    it (DFX items, SLOs, releases) show it as a suspect link until reviewed. Lists those downstream references."""
    store = _store(ctx, project_id)
    changes = {
        name: value
        for name, value in {
            "title": title,
            "text": text,
            "rationale": rationale,
            "source": source,
            "priority": priority,
            "status": status,
            "acceptance_criteria": acceptance_criteria,
            "nfr_category": nfr_category,
            "target_metric": target_metric,
        }.items()
        if value is not None
    }
    if not changes:
        raise SeError("Nothing to update: give at least one field to change")
    async with store.edit(REQUIREMENTS, RequirementsDoc, missing=_missing_project(store)) as doc:
        requirement = _require(doc, requirement_id)
        before = requirement.model_dump()
        for name, value in changes.items():
            setattr(requirement, name, value)
        changed = sorted(name for name in changes if requirement.model_dump()[name] != before[name])
        if not changed:
            raise SeError(f"{requirement_id} already has these values; nothing changed")
        try:
            Requirement.model_validate(requirement.model_dump())
        except ValidationError as exc:
            raise SeError(f"Invalid change to {requirement_id}: {exc.errors()[0]['msg']}") from exc
        requirement.touch()
    downstream = await store.references(requirement_id, skip=(REQUIREMENTS,))
    downstream = {path: places for path, places in downstream.items() if not path.startswith(BASELINES)}
    return result(
        store,
        doc.revision,
        requirement_id=requirement_id,
        changed_fields=changed,
        requirement=_dump(requirement),
        downstream_references=sorted(downstream),
        warnings=(
            [f"{requirement_id} changed: review the derived artifacts in {', '.join(sorted(downstream))}"]
            if downstream
            else []
        ),
    )


@mcp.tool(annotations=READ)
async def list_requirements(
    project_id: ProjectId,
    ctx: Context,
    kind: RequirementKind | None = None,
    status: RequirementStatus | None = None,
    priority: Moscow | None = None,
    nfr_category: NfrCategory | None = None,
    search: Annotated[str, Field(max_length=200)] | None = None,
) -> dict[str, Any]:
    """List a project's requirements, optionally filtered by kind, status, MoSCoW priority, NFR category, or a
    case-insensitive search in the id, title and text."""
    store = _store(ctx, project_id)
    doc = await _requirements(store)
    needle = (search or "").strip().lower()
    items = [
        item
        for item in doc.requirements
        if (kind is None or item.kind == kind)
        and (status is None or item.status == status)
        and (priority is None or item.priority == priority)
        and (nfr_category is None or item.nfr_category == nfr_category)
        and (not needle or needle in f"{item.id} {item.title} {item.text}".lower())
    ]
    return result(
        store,
        doc.revision,
        requirement_ids=[item.id for item in items],
        requirements=[_dump(item) for item in items],
        total=len(doc.requirements),
    )


@mcp.tool(annotations=READ)
async def lint_requirements(
    project_id: ProjectId,
    ctx: Context,
    requirement_ids: Annotated[list[RequirementId], Field(max_length=500)] | None = None,
) -> dict[str, Any]:
    """Check requirement quality with deterministic rules: EARS pattern (EARS-001), vague words (AMB-001), 'and/or'
    (AMB-002), several 'shall' (ATOM-001), NFR without a measurable target (NFR-001) or category (NFR-002), missing
    acceptance criteria (AC-001). Returns findings with rule ids and each requirement's EARS pattern."""
    store = _store(ctx, project_id)
    doc = await _requirements(store)
    selected = (
        [_require(doc, item) for item in requirement_ids]
        if requirement_ids
        else [item for item in doc.requirements if item.active]
    )
    findings = _findings(selected)
    by_severity: dict[str, int] = {}
    for finding in findings:
        by_severity[finding["severity"]] = by_severity.get(finding["severity"], 0) + 1
    return result(
        store,
        doc.revision,
        requirement_ids=[item.id for item in selected],
        ears_patterns={item.id: logic.ears_pattern(item.text) for item in selected},
        findings=findings,
        summary={"checked": len(selected), "findings": len(findings), **by_severity},
        rules={rule: {"severity": severity, "message": message} for rule, (severity, message) in logic.RULES.items()},
    )


@mcp.tool(annotations=READ)
async def find_duplicate_requirements(
    project_id: ProjectId,
    ctx: Context,
    threshold: Annotated[float, Field(ge=0.1, le=1.0, description="Minimum Jaccard similarity.")] = 0.6,
) -> dict[str, Any]:
    """Find likely duplicate requirements: pairs of active requirements whose title and text share words above a
    token Jaccard similarity threshold (default 0.6), most similar first, with the shared terms."""
    store = _store(ctx, project_id)
    doc = await _requirements(store)
    active = [item for item in doc.requirements if item.active]
    pairs = logic.duplicate_pairs(active, threshold)
    return result(store, doc.revision, threshold=threshold, pairs=pairs, checked=len(active))


@mcp.tool(annotations=READ)
async def classify_nfrs(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Map each non-functional requirement to its ISO 25010 quality characteristic (declared, or inferred from
    keywords), flag those without a quantitative metric, and suggest the DFX dimensions that verify each one
    (input for unibot.se.dfx)."""
    store = _store(ctx, project_id)
    doc = await _requirements(store)
    rows: list[dict[str, Any]] = []
    for item in doc.requirements:
        if item.kind != "non_functional" or not item.active:
            continue
        inferred, hits = logic.infer_category(item)
        category = item.nfr_category or inferred
        rows.append(
            {
                "requirement_id": item.id,
                "title": item.title,
                "category": category,
                "category_source": "declared" if item.nfr_category else ("inferred" if inferred else "unknown"),
                "keyword_hits": hits,
                "measurable": logic.measurable(item),
                "target_metric": item.target_metric,
                "dfx_dimensions": logic.DFX_DIMENSIONS[category] if category else [],
            }
        )
    by_category: dict[str, list[str]] = {}
    for row in rows:
        by_category.setdefault(row["category"] or "unknown", []).append(row["requirement_id"])
    return result(
        store,
        doc.revision,
        nfrs=rows,
        by_category=by_category,
        unmeasurable=[row["requirement_id"] for row in rows if not row["measurable"]],
        uncategorized=[row["requirement_id"] for row in rows if row["category"] is None],
    )


class WsjfInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    requirement_id: RequirementId
    business_value: int = Field(ge=1, le=21, description="Relative user/business value (1-21, Fibonacci-like).")
    time_criticality: int = Field(ge=1, le=21, description="How much value decays with delay (1-21).")
    risk_reduction: int = Field(ge=1, le=21, description="Risk reduction or opportunity enablement (1-21).")
    size: int = Field(ge=1, le=21, description="Relative effort / job size (1-21).")


@mcp.tool(annotations=WRITE)
async def prioritize_requirements(
    project_id: ProjectId,
    scores: Annotated[list[WsjfInput], Field(min_length=1, max_length=500)],
    ctx: Context,
    must_budget_percent: Annotated[float, Field(gt=0, le=100)] = 60.0,
) -> dict[str, Any]:
    """Score requirements with WSJF = (business_value + time_criticality + risk_reduction) / size and assign
    MoSCoW by WSJF rank: Must while Must effort stays within must_budget_percent (default 60%) of the scored
    effort, then Should up to 80% cumulative, then Could. Saves scores and priorities; reports the budget check."""
    store = _store(ctx, project_id)
    async with store.edit(REQUIREMENTS, RequirementsDoc, missing=_missing_project(store)) as doc:
        seen: set[str] = set()
        for score in scores:
            if score.requirement_id in seen:
                raise SeError(f"{score.requirement_id} is scored twice")
            seen.add(score.requirement_id)
            requirement = _require(doc, score.requirement_id)
            if not requirement.active:
                raise SeError(
                    f"{score.requirement_id} is {requirement.status}; only active requirements are prioritized"
                )
            requirement.wsjf = WsjfScore(
                **score.model_dump(exclude={"requirement_id"}),
                score=logic.wsjf(score.business_value, score.time_criticality, score.risk_reduction, score.size),
            )
        assigned, summary = logic.assign_moscow((item for item in doc.requirements if item.active), must_budget_percent)
        changed = []
        for item in doc.requirements:
            if item.id in assigned and (item.id in seen or item.priority != assigned[item.id]):
                if item.priority != assigned[item.id]:
                    changed.append({"requirement_id": item.id, "from": item.priority, "to": assigned[item.id]})
                item.priority = assigned[item.id]
                item.touch()
    return result(
        store,
        doc.revision,
        requirement_ids=summary["ranking"],
        priorities=[
            {"requirement_id": key, "wsjf": doc.find(key).wsjf.score, "moscow": assigned[key]}  # type: ignore[union-attr]
            for key in summary["ranking"]
        ],
        priority_changes=changed,
        budget=summary,
        unscored=[item.id for item in doc.requirements if item.active and item.wsjf is None],
    )


# --- Baselines ----------------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def baseline_requirements(
    project_id: ProjectId,
    tag: Tag,
    ctx: Context,
    note: Annotated[str, Field(max_length=1000)] = "",
) -> dict[str, Any]:
    """Freeze the current requirements as an immutable baseline snapshot named by tag (e.g. 'v1'), saved as
    se/<project>/req/baselines/<tag>.json. A tag cannot be reused. Reports lint errors present at freeze time."""
    store = _store(ctx, project_id)
    safe_segment(tag, label="tag")
    doc = await store.require(REQUIREMENTS, RequirementsDoc, missing=_missing_project(store))
    if not doc.requirements:
        raise SeError("There are no requirements to baseline")
    path = f"{BASELINES}{tag}.json"

    def create() -> Baseline:
        return Baseline(
            project_id=project_id,
            tag=tag,
            note=note,
            requirements_revision=doc.revision,
            requirements=doc.requirements,
        )

    async with store.edit(path, Baseline, create=create) as baseline:
        if baseline.revision > 0:
            raise SeError(f"Baseline {tag!r} already exists and is immutable; choose a new tag")
    errors = [item for item in _findings(doc.requirements) if item["severity"] == "error"]
    return result(
        store,
        baseline.revision,
        tag=tag,
        path=store.name(path),
        requirements_revision=doc.revision,
        requirement_ids=[item.id for item in doc.requirements],
        lint_errors=errors,
    )


@mcp.tool(annotations=READ)
async def diff_baselines(
    project_id: ProjectId,
    from_tag: Tag,
    ctx: Context,
    to_tag: Annotated[str, Field(pattern=SEGMENT_PATTERN, description="Omit to compare with the current requirements.")]
    | None = None,
) -> dict[str, Any]:
    """Compare two requirement baselines, or a baseline with the current requirements (omit to_tag): the
    requirements added, removed and modified (with the changed fields)."""
    store = _store(ctx, project_id)

    async def baseline(tag: str) -> Baseline:
        safe_segment(tag, label="tag")
        return await store.require(f"{BASELINES}{tag}.json", Baseline, missing=f"Baseline {tag!r} does not exist")

    old = await baseline(from_tag)
    if to_tag is None:
        current = await _requirements(store)
        new_items, revision, target = current.requirements, current.revision, "current"
    else:
        new = await baseline(to_tag)
        new_items, revision, target = new.requirements, new.revision, to_tag
    diff = diff_requirements(old.requirements, new_items)
    return result(
        store,
        revision,
        from_tag=from_tag,
        to=target,
        **diff.model_dump(),
        summary={"added": len(diff.added), "removed": len(diff.removed), "modified": len(diff.modified)},
    )


# --- Change requests ----------------------------------------------------------------------------------------------

_CHG_FILE = re.compile(r"^CHG-\d{3,6}\.json$")
_PENDING = {"pending", "open", "new", "submitted"}


class _ChangeRequestFile(BaseModel):
    model_config = ConfigDict(extra="ignore")

    title: str = Field(min_length=1, max_length=200)
    description: str = Field(default="", max_length=2000)
    change: Literal["add", "modify", "remove"] = "add"
    target: str | None = None
    status: str = "pending"
    kind: RequirementKind = "functional"
    priority: Moscow = "should"


@mcp.tool(annotations=WRITE)
async def import_change_requests(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Import pending change requests from se/<project>/feedback/CHG-*.json into change proposals (CP-001, ...).
    An 'add' request also creates a requirement with status 'proposed'; 'modify'/'remove' proposals point at their
    target requirement. Already imported, non-pending and invalid files are reported and skipped."""
    store = _store(ctx, project_id)
    await store.charter()
    files = [path for path in await store.list_paths(FEEDBACK) if _CHG_FILE.fullmatch(path.removeprefix(FEEDBACK))]
    imported: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    warnings: list[str] = []
    async with store.edit(REQUIREMENTS, RequirementsDoc, create=lambda: RequirementsDoc(project_id=project_id)) as doc:
        known = {item.change_request for item in doc.change_proposals}
        for path in files:
            chg_id = path.removeprefix(FEEDBACK).removesuffix(".json")
            if chg_id in known:
                skipped.append({"change_request": chg_id, "reason": "already imported"})
                continue
            try:
                request = await store.read(path, _ChangeRequestFile)
            except SeError as exc:
                skipped.append({"change_request": chg_id, "reason": str(exc)})
                continue
            assert request is not None
            if request.status.lower() not in _PENDING:
                skipped.append({"change_request": chg_id, "reason": f"status is {request.status!r}, not pending"})
                continue
            proposal = ChangeProposal(
                id=artifact_id("CP", doc.next_proposal),
                change_request=chg_id,
                title=request.title,
                description=request.description,
                change=request.change,
                target_requirement=request.target,
            )
            doc.next_proposal += 1
            if request.change == "add":
                requirement = Requirement(
                    id=artifact_id("REQ", doc.next_requirement),
                    kind=request.kind,
                    title=request.title,
                    text=request.description or request.title,
                    priority=request.priority,
                    status="proposed",
                    source=f"change request {chg_id}",
                    origin=chg_id,
                )
                doc.next_requirement += 1
                doc.requirements.append(requirement)
                proposal.requirement_id = requirement.id
            elif request.target is None or doc.find(request.target) is None:
                warnings.append(f"{chg_id} targets {request.target or 'no requirement'}, which does not exist")
            doc.change_proposals.append(proposal)
            imported.append(proposal.model_dump(mode="json", exclude_none=True))
    return result(
        store,
        doc.revision,
        proposal_ids=[item["id"] for item in imported],
        imported=imported,
        skipped=skipped,
        warnings=warnings,
    )


@mcp.tool(annotations=DESTRUCTIVE)
async def delete_requirement(project_id: ProjectId, requirement_id: RequirementId, ctx: Context) -> dict[str, Any]:
    """Permanently delete a requirement (baselines keep their frozen copy). Reports artifacts of other stages that
    still reference it (DFX items, SLOs, releases), which become suspect links. Prefer status 'deprecated' to
    retire a requirement that was released."""
    store = _store(ctx, project_id)
    require_artifact_id(requirement_id, ["REQ"], label="requirement_id")
    async with store.edit(REQUIREMENTS, RequirementsDoc, missing=_missing_project(store)) as doc:
        requirement = _require(doc, requirement_id)
        doc.requirements.remove(requirement)
    downstream = await store.references(requirement_id, skip=(REQUIREMENTS,))
    downstream = {path: places for path, places in downstream.items() if not path.startswith(BASELINES)}
    return result(
        store,
        doc.revision,
        requirement_id=requirement_id,
        deleted=_dump(requirement),
        downstream_references=downstream,
        warnings=[
            f"{path} still references {requirement_id} at {', '.join(places)}" for path, places in downstream.items()
        ],
    )
