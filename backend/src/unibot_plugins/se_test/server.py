"""unibot.se.test: the Test Engineer AINA's MCP server.

It writes ``se/<project>/test/test.json`` (test cases derived from acceptance criteria and API contracts or added by
hand, execution runs bound to a build digest, defects with their lifecycle, and the exit criteria gate that
unibot.se.rel reads, together with closed defects for the changelog) and ``test/test-report.md``. A designed or
generated case is never evidence: only a recorded run of a build verifies anything.
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel, Field

from unibot_plugins.se_test import logic
from unibot_plugins.se_test.models import (
    DIGEST_PATTERN,
    GATE,
    TRANSITIONS,
    CaseItem,
    CaseKind,
    CaseResult,
    DefectChange,
    DefectItem,
    DefectSeverity,
    DefectStatus,
    Priority,
    ResultStatus,
    RunItem,
    VerificationDoc,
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
    DFX,
    REQUIREMENTS,
    SEC,
    TEST,
    TEST_REPORT,
    ApiSpecEvidence,
    DfxEvidence,
    DfxItemView,
    MitigationView,
    Requirement,
    RequirementsDoc,
    SecurityEvidence,
)

AINA_ID = "unibot.se.test"
VERSION = "0.1.0"
PACKAGE_DIR = Path(__file__).parent / "package"

mcp = MCPServer(AINA_ID, version=VERSION)

CaseId = Annotated[str, Field(pattern=r"^TC-\d{3,6}$", description="A test case, e.g. 'TC-001'.")]
RunId = Annotated[str, Field(pattern=r"^RUN-\d{3,6}$", description="A test run, e.g. 'RUN-001'.")]
DefectId = Annotated[str, Field(pattern=r"^DEF-\d{3,6}$", description="A defect, e.g. 'DEF-001'.")]
RequirementId = Annotated[str, Field(pattern=r"^REQ-\d{3,6}$", description="A requirement, e.g. 'REQ-001'.")]
DfxId = Annotated[str, Field(pattern=r"^DFX-\d{3,6}$", description="A DFX item, e.g. 'DFX-001'.")]
MitigationId = Annotated[str, Field(pattern=r"^MIT-\d{3,6}$", description="A security mitigation, e.g. 'MIT-001'.")]
Digest = Annotated[str, Field(pattern=DIGEST_PATTERN, description="'sha256:' and 64 lowercase hex digits.")]
Endpoint = Annotated[
    str,
    Field(
        pattern=r"^[a-z0-9][a-z0-9._-]{0,63}:(GET|PUT|POST|DELETE|OPTIONS|HEAD|PATCH|TRACE) /\S{0,200}$",
        description="An API operation, e.g. 'orders:POST /orders'.",
    ),
]
TraceTarget = Annotated[str, Field(min_length=1, max_length=280, description="REQ-, DFX-, MIT- id or an endpoint.")]
Lines = Annotated[list[Annotated[str, Field(min_length=1, max_length=1000)]], Field(max_length=50)]
_SPEC_FILE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\.json$")


def _store(ctx: Context, project_id: str) -> ProjectStore:
    return ProjectStore.for_call(ctx, project_id, owner=AINA_ID)


async def _doc(store: ProjectStore) -> VerificationDoc:
    found = await store.read(TEST, VerificationDoc)
    return found if found is not None else VerificationDoc(project_id=store.project_id)


async def _lenient(store: ProjectStore, path: str, model: type[Any]) -> Any:
    try:
        return await store.read(path, model)
    except SeError:
        return None  # an unreadable upstream document is reported by its owner


@dataclass
class Upstream:
    """What the exit criteria and the trace links read from the other stages."""

    requirements: list[Requirement]
    dfx_items: list[DfxItemView]
    controls: list[MitigationView]
    versions: dict[str, int]


async def _upstream(store: ProjectStore) -> Upstream:
    requirements = await _lenient(store, REQUIREMENTS, RequirementsDoc)
    dfx = await _lenient(store, DFX, DfxEvidence)
    sec = await _lenient(store, SEC, SecurityEvidence)
    versions: dict[str, int] = {}
    for document in (requirements, dfx, sec):
        if document is not None:
            versions.update(document.versions())
    return Upstream(
        requirements=[item for item in requirements.requirements if item.active] if requirements else [],
        dfx_items=sorted(dfx.requirements, key=lambda item: item.id) if dfx else [],
        controls=sec.controls_in_force() if sec else [],
        versions=versions,
    )


def _card(doc: VerificationDoc, upstream: Upstream) -> dict[str, Any]:
    return logic.exit_card(doc, upstream.requirements, upstream.dfx_items, upstream.controls)


@asynccontextmanager
async def _editing(store: ProjectStore) -> AsyncIterator[tuple[VerificationDoc, Upstream]]:
    """Change test.json; the exit criteria are recomputed with every saved change, against the requirements and
    security controls as they are now."""
    await store.charter()
    upstream = await _upstream(store)
    async with store.edit(TEST, VerificationDoc, create=lambda: VerificationDoc(project_id=store.project_id)) as doc:
        yield doc, upstream
        doc.gates[GATE] = logic.gate_signal(_card(doc, upstream))


def _find(items: list[Any], item_id: str, label: str) -> Any:
    found = next((item for item in items if item.id == item_id), None)
    if found is None:
        raise SeError(f"{label} {item_id} does not exist")
    return found


def _dump(item: BaseModel) -> dict[str, Any]:
    return item.model_dump(mode="json", exclude_none=True)


_STAGE_OF = {"REQ": "req", "DFX": "dfx", "MIT": "sec"}


def _trace(ids: list[str], versions: dict[str, int], warnings: list[str]) -> list[TraceLink]:
    links = []
    for item in dict.fromkeys(ids):
        stage = _STAGE_OF[item.split("-")[0]]
        if item not in versions:
            warnings.append(f"{item} does not exist in the {stage} stage; the link is reported as suspect")
        links.append(make_link(item, stage=stage, versions=versions, relation="verifies"))
    return links


def _new_case(doc: VerificationDoc, fields: dict[str, Any], versions: dict[str, int], warnings: list[str]) -> CaseItem:
    ids = [*fields.get("requirement_ids", []), *fields.get("dfx_ids", []), *fields.get("mitigation_ids", [])]
    case = CaseItem.model_validate(
        {
            **{key: value for key, value in fields.items() if key in CaseItem.model_fields},
            "id": artifact_id("TC", doc.next_case),
            "trace": _trace(ids, versions, warnings),
        }
    )
    doc.next_case += 1
    doc.cases.append(case)
    return case


def _gate(doc: VerificationDoc) -> dict[str, Any]:
    return doc.gates[GATE].model_dump()


# --- Test design ----------------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def derive_gwt_cases(
    project_id: ProjectId,
    ctx: Context,
    requirement_ids: Annotated[list[RequirementId], Field(max_length=200)] | None = None,
) -> dict[str, Any]:
    """Derive test cases (TC-001, ...) from the Given/When/Then acceptance criteria of the active requirements of
    unibot.se.req (all, or requirement_ids): per criterion a positive case and a negative case (precondition not
    met), with kind from the requirement (functional -> e2e, security, performance), priority from MoSCoW and a
    trace link with the requirement's version. Idempotent: criteria already derived are skipped. Designed cases are
    not evidence: the exit criteria stay incomplete until a run is recorded."""
    store = _store(ctx, project_id)
    created: list[CaseItem] = []
    skipped: list[str] = []
    without: list[str] = []
    warnings: list[str] = []
    async with _editing(store) as (doc, upstream):
        requirements = upstream.requirements
        if requirement_ids is not None:
            active = {item.id for item in requirements}
            unknown = sorted(set(requirement_ids) - active)
            if unknown:
                raise SeError(f"Not active requirements of the project: {', '.join(unknown)}")
            requirements = [item for item in requirements if item.id in set(requirement_ids)]
        if not requirements:
            raise SeError("There are no active requirements; add them with unibot.se.req add_requirement")
        origins = {item.origin for item in doc.cases if item.origin}
        for requirement in requirements:
            cases = logic.gwt_cases(requirement)
            if not cases:
                without.append(requirement.id)
            for fields in cases:
                if fields["origin"] in origins:
                    skipped.append(fields["origin"])
                    continue
                created.append(_new_case(doc, fields, upstream.versions, warnings))
    return result(
        store,
        doc.revision,
        case_ids=[item.id for item in created],
        cases=[{"case_id": item.id, "title": item.title, "kind": item.kind, "origin": item.origin} for item in created],
        already_derived=skipped,
        requirements_without_criteria=without,
        gate=_gate(doc),
        warnings=warnings
        + [f"{item} has no acceptance criteria; add Given/When/Then criteria in unibot.se.req" for item in without],
    )


@mcp.tool(annotations=WRITE)
async def add_test_case(
    project_id: ProjectId,
    ctx: Context,
    title: Annotated[str, Field(min_length=1, max_length=300)] | None = None,
    kind: CaseKind | None = None,
    priority: Priority | None = None,
    preconditions: Lines | None = None,
    steps: Lines | None = None,
    expected_result: Annotated[str, Field(min_length=1, max_length=2000)] | None = None,
    requirement_ids: Annotated[list[RequirementId], Field(max_length=50)] | None = None,
    dfx_ids: Annotated[list[DfxId], Field(max_length=50)] | None = None,
    mitigation_ids: Annotated[list[MitigationId], Field(max_length=50)] | None = None,
    endpoint: Endpoint | None = None,
    case_id: CaseId | None = None,
) -> dict[str, Any]:
    """Add a test case (TC-001, ...) or update one (case_id; only the fields given change): title, kind (unit,
    integration, contract, e2e, security, performance), priority, preconditions, steps, expected result and what it
    verifies: requirements (REQ-), DFX items (DFX-), security mitigations (MIT-), traced with their versions, and an
    API operation ('orders:POST /orders'). A new case needs title, kind and expected_result."""
    store = _store(ctx, project_id)
    warnings: list[str] = []
    given = {
        "title": title,
        "kind": kind,
        "priority": priority,
        "preconditions": preconditions,
        "steps": steps,
        "expected_result": expected_result,
        "requirement_ids": sorted(set(requirement_ids)) if requirement_ids is not None else None,
        "dfx_ids": sorted(set(dfx_ids)) if dfx_ids is not None else None,
        "mitigation_ids": sorted(set(mitigation_ids)) if mitigation_ids is not None else None,
        "endpoint": endpoint,
    }
    changes = {key: value for key, value in given.items() if value is not None}
    async with _editing(store) as (doc, upstream):
        if case_id is None:
            if title is None or kind is None or expected_result is None:
                raise SeError("A new test case needs a title, kind and expected_result")
            case = _new_case(doc, changes, upstream.versions, warnings)
            changed = sorted(changes)
        else:
            case = _find(doc.cases, case_id, "Test case")
            changed = sorted(key for key, value in changes.items() if getattr(case, key) != value)
            for key in changed:
                setattr(case, key, changes[key])
            if {"requirement_ids", "dfx_ids", "mitigation_ids"} & set(changed):
                case.trace = _trace([*case.requirement_ids, *case.dfx_ids, *case.mitigation_ids], upstream.versions,
                                    warnings)  # fmt: skip
            if changed:
                case.touch()
    return result(store, doc.revision, case_id=case.id, changed=changed, case=_dump(case), gate=_gate(doc),
                  warnings=warnings)  # fmt: skip


@mcp.tool(annotations=READ)
async def generate_boundary_values(
    kind: Literal["integer", "number", "string", "enum"],
    min_value: float | None = None,
    max_value: float | None = None,
    step: Annotated[float, Field(gt=0)] | None = None,
    min_length: Annotated[int, Field(ge=0, le=1_000_000)] | None = None,
    max_length: Annotated[int, Field(ge=0, le=1_000_000)] | None = None,
    values: Annotated[list[str | int | float | bool], Field(min_length=1, max_length=100)] | None = None,
) -> dict[str, Any]:
    """Boundary value analysis and equivalence partitioning for one input: a numeric range (integer or number with
    min_value, max_value and step, default 1 or 0.01), a string length range (min_length, max_length) or an enum
    (values). Returns the valid boundaries (min, min+step, max-step, max), a nominal value, invalid values just
    outside the range (or null, empty and unknown members), the partitions and a flat list of test values with
    the expected accept or reject. Exact decimal arithmetic; nothing is saved."""
    return logic.boundary_values(
        kind,
        min_value=min_value,
        max_value=max_value,
        step=step,
        min_length=min_length,
        max_length=max_length,
        values=values,
    )


class ParameterInput(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    values: list[str | int | float | bool] = Field(min_length=1, max_length=50)


@mcp.tool(annotations=READ)
async def generate_pairwise_matrix(
    parameters: Annotated[list[ParameterInput], Field(min_length=2, max_length=30)],
) -> dict[str, Any]:
    """Generate a pairwise (2-way) combinatorial test matrix with the IPOG algorithm: every pair of values of any
    two parameters appears in at least one row, with far fewer rows than all combinations. Deterministic: the same
    parameters always give the same rows. Returns the rows (parameter -> value) and the pair coverage statistics
    (total and covered pairs, always 100%, rows versus exhaustive combinations). Nothing is saved."""
    return logic.pairwise([(item.name, item.values) for item in parameters])


async def _specs(store: ProjectStore, spec_name: str | None) -> list[ApiSpecEvidence]:
    found = []
    for path in await store.list_paths(API_SPECS):
        name = path.removeprefix(API_SPECS)
        if _SPEC_FILE.fullmatch(name) and (spec_name is None or name == f"{spec_name}.json"):
            spec = await _lenient(store, path, ApiSpecEvidence)
            if spec is not None:
                found.append(spec.model_copy(update={"name": spec.name or name.removesuffix(".json")}))
    return sorted(found, key=lambda spec: spec.name)


@mcp.tool(annotations=WRITE)
async def generate_api_contract_tests(
    project_id: ProjectId,
    ctx: Context,
    spec_name: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")] | None = None,
) -> dict[str, Any]:
    """Derive contract test cases (TC-001, ...) from the OpenAPI specs of unibot.se.api (all, or spec_name): per
    operation a happy path, an invalid payload case (400) when it takes a request body, an unauthenticated case
    (401) when it is protected and a not-found case (404) when it has path parameters, linked to the operation and
    its x-trace requirements and DFX items. Reports responses the spec does not document. Idempotent."""
    store = _store(ctx, project_id)
    specs = await _specs(store, spec_name)
    if not specs:
        raise SeError(
            f"API spec {spec_name!r} does not exist"
            if spec_name
            else "There are no API specs; design them with unibot.se.api"
        )
    created: list[CaseItem] = []
    skipped: list[str] = []
    undocumented: list[dict[str, str]] = []
    warnings: list[str] = []
    async with _editing(store) as (doc, upstream):
        origins = {item.origin for item in doc.cases if item.origin}
        for spec in specs:
            for fields in logic.contract_cases(spec.name, spec.openapi):
                if not fields["documented"]:
                    undocumented.append({"endpoint": fields["endpoint"], "status": fields["status"]})
                if fields["origin"] in origins:
                    skipped.append(fields["origin"])
                    continue
                created.append(_new_case(doc, fields, upstream.versions, warnings))
    return result(
        store,
        doc.revision,
        specs=[spec.name for spec in specs],
        case_ids=[item.id for item in created],
        cases=[
            {"case_id": item.id, "title": item.title, "endpoint": item.endpoint, "origin": item.origin}
            for item in created
        ],  # fmt: skip
        already_derived=skipped,
        undocumented_responses=undocumented,
        gate=_gate(doc),
        warnings=sorted(set(warnings))
        + [f"{item['endpoint']} does not document a {item['status']} response" for item in undocumented],
    )


@mcp.tool(annotations=READ)
async def coverage_matrix(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Cross-stage coverage of the active requirements (REQ-), DFX items (DFX-) and security controls in force
    (implemented or verified MIT-): designed coverage (linked test cases) versus verified coverage (a linked case
    passed on the current build, the latest run's build_digest, and none failed). Also lists suspect links: cases
    whose requirement, DFX item or mitigation changed or disappeared since they were linked."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    upstream = await _upstream(store)
    latest, results = logic.current_results(doc)
    matrix = logic.coverage(doc, upstream.requirements, upstream.dfx_items, upstream.controls, results)
    suspects = [s.model_dump() for item in doc.cases for s in suspect_links(item.id, item.trace, upstream.versions)]
    return result(
        store,
        doc.revision,
        current_build=latest.build_digest if latest else None,
        latest_run=latest.id if latest else None,
        **matrix,
        suspect_links=suspects,
    )


# --- Execution and defects ------------------------------------------------------------------------------------------


class ResultInput(BaseModel):
    case_id: CaseId
    status: ResultStatus
    duration_ms: int | None = Field(default=None, ge=0, le=86_400_000)
    notes: str = Field(default="", max_length=1000)


@mcp.tool(annotations=WRITE)
async def record_test_run(
    project_id: ProjectId,
    build_digest: Digest,
    results: Annotated[list[ResultInput], Field(min_length=1, max_length=5000)],
    ctx: Context,
    contract_digest: Digest | None = None,
    environment: Annotated[str, Field(max_length=200)] = "",
) -> dict[str, Any]:
    """Record a test execution run (RUN-001, ...) of one build: its build_digest (sha256 of the tested artifact),
    optional contract_digest (the API contract it was tested against), environment and per-case results (pass,
    fail, skip, blocked, duration_ms, notes). Only recorded runs are evidence: a case verifies on the latest run's
    build, and results of other builds never count. Recomputes the exit criteria."""
    store = _store(ctx, project_id)
    seen: set[str] = set()
    for item in results:
        if item.case_id in seen:
            raise SeError(f"{item.case_id} appears twice in the run")
        seen.add(item.case_id)
    async with _editing(store) as (doc, _upstream_items):
        unknown = sorted(seen - {case.id for case in doc.cases})
        if unknown:
            raise SeError(f"Unknown test cases: {', '.join(unknown)}")
        run = RunItem(
            id=artifact_id("RUN", doc.next_run),
            build_digest=build_digest,
            contract_digest=contract_digest,
            environment=environment,
            results=[CaseResult(**item.model_dump()) for item in results],
        )
        doc.next_run += 1
        doc.runs.append(run)
    counts = {
        status: sum(1 for item in run.results if item.status == status)
        for status in ("pass", "fail", "skip", "blocked")
    }
    previous = [item.id for item in doc.runs[:-1] if item.build_digest != build_digest]
    return result(
        store,
        doc.revision,
        run_id=run.id,
        build_digest=build_digest,
        summary=counts,
        not_executed=[case.id for case in doc.cases if case.id not in seen],
        gate=_gate(doc),
        warnings=[f"Results of earlier builds ({', '.join(previous)}) no longer count"] if previous else [],
    )


@mcp.tool(annotations=WRITE)
async def report_defect(
    project_id: ProjectId,
    title: Annotated[str, Field(min_length=1, max_length=300)],
    severity: DefectSeverity,
    owner: Annotated[str, Field(min_length=1, max_length=200)],
    ctx: Context,
    description: Annotated[str, Field(max_length=4000)] = "",
    case_id: CaseId | None = None,
    run_id: RunId | None = None,
    requirement_id: RequirementId | None = None,
) -> dict[str, Any]:
    """Report a defect (DEF-001, ...) in status open: title, severity (S1 critical, S2 major, S3 minor, S4
    trivial), owner, description and where it was found (test case, run, requirement traced with its version).
    Open, in progress or reopened S1/S2 defects fail the exit criteria."""
    store = _store(ctx, project_id)
    warnings: list[str] = []
    async with _editing(store) as (doc, upstream):
        if case_id is not None:
            _find(doc.cases, case_id, "Test case")
        if run_id is not None:
            _find(doc.runs, run_id, "Test run")
        defect = DefectItem(
            id=artifact_id("DEF", doc.next_defect),
            title=title,
            severity=severity,
            owner=owner,
            description=description,
            case_id=case_id,
            run_id=run_id,
            requirement_id=requirement_id,
            trace=_trace([requirement_id], upstream.versions, warnings) if requirement_id else [],
        )
        doc.next_defect += 1
        doc.defects.append(defect)
    return result(store, doc.revision, defect_id=defect.id, defect=_dump(defect), gate=_gate(doc), warnings=warnings)


@mcp.tool(annotations=WRITE)
async def transition_defect(
    project_id: ProjectId,
    defect_id: DefectId,
    to_status: DefectStatus,
    note: Annotated[str, Field(min_length=1, max_length=1000, description="What changed and why.")],
    ctx: Context,
    rationale: Annotated[str, Field(max_length=1000)] | None = None,
) -> dict[str, Any]:
    """Move a defect through its lifecycle: open -> in_progress -> resolved -> verified -> closed; in_progress or
    resolved -> wont_fix (needs a rationale); resolved, verified or closed -> reopened -> in_progress. Any other
    transition is refused. The note is kept in the defect's history; closed defects reach the changelog of
    unibot.se.rel. Recomputes the exit criteria."""
    store = _store(ctx, project_id)
    if to_status == "wont_fix" and not (rationale or "").strip():
        raise SeError("wont_fix needs a rationale: why the defect will not be fixed and who decided")
    async with _editing(store) as (doc, _upstream_items):
        defect: DefectItem = _find(doc.defects, defect_id, "Defect")
        allowed = TRANSITIONS[defect.status]
        if to_status not in allowed:
            raise SeError(
                f"{defect_id} cannot move from {defect.status} to {to_status}; allowed: {', '.join(allowed) or 'none'}"
            )
        defect.history.append(DefectChange(from_status=defect.status, to_status=to_status, note=note))
        defect.status = to_status
        if rationale:
            defect.rationale = rationale
        defect.touch()
    return result(
        store, doc.revision, defect_id=defect_id, defect=_dump(defect), allowed_next=list(TRANSITIONS[to_status]),
        gate=_gate(doc),
    )  # fmt: skip


@mcp.tool(annotations=READ)
async def evaluate_exit_criteria(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """The test exit criteria that unibot.se.rel reads as test.exit_criteria: incomplete without a recorded run (or
    with cases not executed on the current build); fail when a case fails or is blocked on the current build, an
    S1/S2 defect is open, in progress or reopened, or verified coverage of active requirements or security controls
    in force is below 100%; pass otherwise. Also tells whether the published gate is stale against upstream."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    card = _card(doc, await _upstream(store))
    published = doc.gates.get(GATE)
    stale = published is not None and (published.verdict, published.blockers) != (card["verdict"], card["blockers"])
    return result(
        store,
        doc.revision,
        **card,
        published_gate=_dump(published) if published else None,
        published_gate_stale=stale,
        next_step="Record a run or any test change to republish the gate" if stale else "",
    )


@mcp.tool(annotations=READ)
async def list_test_artifacts(
    project_id: ProjectId,
    ctx: Context,
    kind: CaseKind | None = None,
    result_status: Literal["pass", "fail", "skip", "blocked", "not_run"] | None = None,
    status: DefectStatus | None = None,
    severity: DefectSeverity | None = None,
    trace_id: TraceTarget | None = None,
) -> dict[str, Any]:
    """List test cases (filtered by kind, result_status on the current build, or trace_id: a REQ-, DFX-, MIT- id
    or endpoint they verify), runs with their build digest and counts, and defects (filtered by status, severity
    or trace_id). Also lists suspect links of cases and defects to changed or deleted upstream items."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    upstream = await _upstream(store)
    latest, results = logic.current_results(doc)

    def traced(case: CaseItem) -> bool:
        return trace_id is None or trace_id in (*case.requirement_ids, *case.dfx_ids, *case.mitigation_ids,
                                                case.endpoint)  # fmt: skip

    cases = []
    for case in doc.cases:
        current, run_id = results.get(case.id, ("not_run", None))
        if (kind is None or case.kind == kind) and (result_status is None or current == result_status) and traced(case):
            cases.append({**_dump(case), "result": current, "result_run": run_id})
    defects = [
        _dump(item)
        for item in doc.defects
        if (status is None or item.status == status)
        and (severity is None or item.severity == severity)
        and (trace_id is None or trace_id in (item.requirement_id, item.case_id))
    ]
    runs = [
        {"id": run.id, "build_digest": run.build_digest, "contract_digest": run.contract_digest,
         "environment": run.environment, "executed_at": run.executed_at,
         "summary": {s: sum(1 for item in run.results if item.status == s) for s in ("pass", "fail", "skip", "blocked")}}
        for run in doc.runs
    ]  # fmt: skip
    suspects = [s.model_dump() for item in doc.cases for s in suspect_links(item.id, item.trace, upstream.versions)]
    suspects += [s.model_dump() for item in doc.defects for s in suspect_links(item.id, item.trace, upstream.versions)]
    return result(
        store,
        doc.revision,
        current_build=latest.build_digest if latest else None,
        case_ids=[row["id"] for row in cases],
        cases=cases,
        runs=runs,
        defect_ids=[row["id"] for row in defects],
        defects=defects,
        suspect_links=suspects,
    )


def _report(store: ProjectStore, doc: VerificationDoc, card: dict[str, Any], upstream: Upstream) -> str:
    latest, results = logic.current_results(doc)
    matrix = logic.coverage(doc, upstream.requirements, upstream.dfx_items, upstream.controls, results)
    lines = [
        f"# Test report: {store.project_id}",
        "",
        f"Source: test.json revision {doc.revision}. Exit criteria: **{card['verdict']}** - {card['summary']}.",
        "",
        f"Current build: {latest.build_digest if latest else 'none (no run recorded)'}"
        + (f" (latest run {latest.id}, {latest.environment or 'environment not given'})" if latest else ""),
        "",
        "## Results on the current build",
        "",
        *(f"- {status}: {count}" for status, count in card["results"].items()),
        "",
        "## Test cases",
        "",
        "| Case | Kind | Priority | Verifies | Result |",
        "| --- | --- | --- | --- | --- |",
    ]
    for case in doc.cases:
        verifies = ", ".join(
            [*case.requirement_ids, *case.dfx_ids, *case.mitigation_ids, *([case.endpoint] if case.endpoint else [])]
        )
        lines.append(f"| {case.id} {case.title} | {case.kind} | {case.priority} | {verifies or '-'} | "
                     f"{results.get(case.id, ('not run', ''))[0]} |")  # fmt: skip
    lines += ["", "## Runs", "", "| Run | Build | Environment | Pass | Fail | Skip | Blocked |"]
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    for run in doc.runs:
        counts = [sum(1 for item in run.results if item.status == s) for s in ("pass", "fail", "skip", "blocked")]
        lines.append(
            f"| {run.id} | {run.build_digest[:19]} | {run.environment or '-'} | " + " | ".join(map(str, counts)) + " |"
        )
    lines += [
        "",
        "## Defects",
        "",
        "| Defect | Severity | Status | Owner | Found by |",
        "| --- | --- | --- | --- | --- |",
    ]
    lines += [
        f"| {item.id} {item.title} | {item.severity} | {item.status} | {item.owner} | {item.case_id or item.run_id or '-'} |"
        for item in doc.defects
    ]
    lines += ["", "## Coverage", "", "| Stage | Items | Designed | Verified |", "| --- | --- | --- | --- |"]
    for name, stage in matrix.items():
        summary = stage["summary"]
        lines.append(
            f"| {name} | {summary['total']} | {summary['designed_percent']}% | {summary['verified_percent']}% |"
        )
    for name, stage in matrix.items():
        gaps = [row["id"] for row in stage["rows"] if row["status"] != "verified"]
        if gaps:
            lines.append(f"\nNot verified ({name}): {', '.join(gaps)}")
    lines += ["", "## Blockers", ""] + ([f"- {item}" for item in card["blockers"]] or ["- None"])
    return "\n".join(lines) + "\n"


@mcp.tool(annotations=WRITE)
async def export_test_report(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Write the test execution and coverage report as Markdown to se/<project>/test/test-report.md: the exit
    criteria verdict, the current build and its results, every case with what it verifies and its result, the runs,
    the defects, designed versus verified coverage per stage and the blockers."""
    store = _store(ctx, project_id)
    await store.charter()
    async with document_lock(store.project_id, TEST_REPORT):
        await store.require_open()
        doc = await _doc(store)
        upstream = await _upstream(store)
        card = _card(doc, upstream)
        await store.write_text(TEST_REPORT, _report(store, doc, card, upstream))
    return result(store, doc.revision, path=store.name(TEST_REPORT), verdict=card["verdict"])


@mcp.tool(annotations=DESTRUCTIVE)
async def delete_test_case(project_id: ProjectId, case_id: CaseId, ctx: Context) -> dict[str, Any]:
    """Permanently delete a test case. Recorded runs keep their results as history (they no longer count for the
    deleted case) and are reported, as are defects found by it; the exit criteria are recomputed. Reports other
    documents that still reference it."""
    store = _store(ctx, project_id)
    async with _editing(store) as (doc, _upstream_items):
        case = _find(doc.cases, case_id, "Test case")
        doc.cases.remove(case)
        runs = [run.id for run in doc.runs if any(item.case_id == case_id for item in run.results)]
        defects = [item.id for item in doc.defects if item.case_id == case_id]
    references = await store.references(case_id, skip=(TEST,))
    warnings = [
        f"{item} was found by {case_id}; link it to another case if it still needs verification" for item in defects
    ]
    warnings += [f"{path} still references {case_id}" for path in sorted(references)]
    return result(
        store,
        doc.revision,
        case_id=case_id,
        deleted=_dump(case),
        affected_runs=runs,
        affected_defects=defects,
        downstream_references=dict(sorted(references.items())),
        gate=_gate(doc),
        warnings=warnings,
    )
