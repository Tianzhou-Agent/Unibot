"""unibot.se.dlv: the Solution Delivery Manager AINA's MCP server.

It writes ``se/<project>/delivery/`` (``delivery.json``, ``manifest.json``, ``handover-runbook.md`` and
``closure.json``) and new change requests ``se/<project>/feedback/CHG-NNN.json`` for unibot.se.req, and reads the
documents of every other stage to audit traceability, assemble the delivery package and close the project. Once
``closure.json`` is archived, no SE AINA accepts changes to the project; reads keep working.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Annotated, Any, Literal, TypeVar

from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel, Field

from unibot_plugins.se_dlv import logic
from unibot_plugins.se_dlv.models import (
    ClosureDoc,
    DeliveryDoc,
    Lesson,
    LessonCategory,
    LessonStage,
    ManifestDoc,
    ManifestFile,
    RaisedChange,
    ReleaseSnapshot,
    RunbookRecord,
    UatSignoff,
    UatVerdict,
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
    result,
    utc_now,
)
from unibot_plugins.sekit.contracts import (
    ADRS,
    API_SPECS,
    ARCH,
    CLOSURE,
    CODE,
    DELIVERY,
    DFX,
    FEEDBACK,
    MANIFEST,
    PLAN,
    RELEASES,
    REQUIREMENTS,
    RUNBOOK,
    SEC,
    STAGE_GATES,
    TEST,
    AdrView,
    ApiSpecTrace,
    ArchitectureTrace,
    Closure,
    CodeTrace,
    DfxTrace,
    Moscow,
    PlanTrace,
    ReleaseView,
    RequirementKind,
    RequirementsDoc,
    SecurityTrace,
    StageGates,
    VerificationTrace,
)

AINA_ID = "unibot.se.dlv"
VERSION = "0.1.0"
PACKAGE_DIR = Path(__file__).parent / "package"

mcp = MCPServer(AINA_ID, version=VERSION)

M = TypeVar("M", bound=BaseModel)
Version = Annotated[
    str,
    Field(
        pattern=r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9a-z][0-9a-z.-]*)?$",
        max_length=64,
        description="Semantic version of a release, e.g. '1.0.0'.",
    ),
]
Person = Annotated[str, Field(min_length=1, max_length=200)]
Text = Annotated[str, Field(max_length=2000)]
Items = Annotated[list[Annotated[str, Field(min_length=1, max_length=300)]], Field(max_length=50)]
RequirementId = Annotated[str, Field(pattern=r"^REQ-\d{3,6}$")]
ArtifactRef = Annotated[
    str,
    Field(
        pattern=r"^(?:[A-Z]{2,4}-\d{3,6}|REL-[0-9a-z][0-9a-z.-]{0,63}|[a-z0-9][a-z0-9._-]{0,63}:[A-Z]{3,7} /\S{0,300})$",
        description="REQ-001, CMP-001, ADR-001, DFX-001, SLO-001, FM-001, THR-001, MIT-001, TSK-001, ART-001, "
        "TC-001, DEF-001, REL-1.0.0 or an endpoint like 'orders:POST /orders'.",
    ),
]
Stage = Literal["req", "arch", "dfx", "api", "sec", "plan", "code", "test", "rel"]
_CHG_FILE = re.compile(r"^CHG-(\d{3,6})\.json$")
_RELEASE_FILE = re.compile(r"^REL-.+\.json$")
_ADR_FILE = re.compile(r"^ADR-\d{3,6}\.json$")
# The files the package seals but does not hash: the manifest itself and the closure record that cites its digest.
_UNHASHED = (MANIFEST, CLOSURE)


def _store(ctx: Context, project_id: str) -> ProjectStore:
    return ProjectStore.for_call(ctx, project_id, owner=AINA_ID)


def _new_delivery(store: ProjectStore) -> DeliveryDoc:
    return DeliveryDoc(project_id=store.project_id)


def _editing(store: ProjectStore) -> Any:
    return store.edit(DELIVERY, DeliveryDoc, create=lambda: _new_delivery(store))


def _dump(item: BaseModel) -> dict[str, Any]:
    return item.model_dump(mode="json", exclude_none=True)


async def _sources(store: ProjectStore) -> logic.Sources:
    """Every stage's documents, read leniently; an unreadable one is reported and treated as missing."""
    sources = logic.Sources(charter=await store.charter())

    async def read(path: str, model: type[M]) -> M | None:
        try:
            return await store.read(path, model)
        except SeError as exc:
            sources.unreadable[path] = str(exc)
            return None

    sources.requirements = await read(REQUIREMENTS, RequirementsDoc)
    sources.architecture = await read(ARCH, ArchitectureTrace)
    sources.dfx = await read(DFX, DfxTrace)
    sources.security = await read(SEC, SecurityTrace)
    sources.plan = await read(PLAN, PlanTrace)
    sources.code = await read(CODE, CodeTrace)
    sources.test = await read(TEST, VerificationTrace)
    for path in await store.list_paths(""):
        name = path.rsplit("/", 1)[-1]
        if path.startswith(ADRS) and _ADR_FILE.fullmatch(name):
            if (adr := await read(path, AdrView)) is not None:
                sources.adrs[path] = adr
        elif path.startswith(API_SPECS) and "/" not in path.removeprefix(API_SPECS) and name.endswith(".json"):
            if (spec := await read(path, ApiSpecTrace)) is not None:
                sources.specs[path] = spec
        elif path.startswith(RELEASES) and "/" not in path.removeprefix(RELEASES) and _RELEASE_FILE.fullmatch(name):
            if (release := await read(path, ReleaseView)) is not None:
                sources.releases[path] = release
    return sources


def _releases(sources: logic.Sources) -> list[ReleaseView]:
    return sorted(sources.releases.values(), key=lambda item: logic.version_key(item.version))


def _release(sources: logic.Sources, version: str | None) -> ReleaseView | None:
    """The named release, else the newest approved one, else the newest one that is not cancelled."""
    releases = _releases(sources)
    if version is not None:
        found = next((item for item in releases if item.version == version), None)
        if found is None:
            raise SeError(f"Release REL-{version} does not exist; list the releases with unibot.se.rel list_releases")
        return found
    approved = [item for item in releases if item.status == "approved"]
    active = [item for item in releases if item.status != "cancelled"]
    candidates = approved or active
    return candidates[-1] if candidates else None


def _stage_revisions(sources: logic.Sources) -> dict[str, int | None]:
    """The current revision of every stage document the release gate reads."""
    documents: dict[str, StageGates | None] = {
        DFX: sources.dfx,
        TEST: sources.test,
        SEC: sources.security,
        CODE: sources.code,
        PLAN: sources.plan,
    }
    return {path: (document.revision if document is not None else None) for path, document in documents.items()}


async def _current_files(store: ProjectStore) -> list[ManifestFile]:
    files = []
    for path in await store.list_paths(""):
        if path in _UNHASHED:
            continue
        text = await store.read_text(path)
        if text is not None:
            files.append(logic.file_entry(path, text))
    return files


async def _integrity(store: ProjectStore) -> tuple[ManifestDoc | None, dict[str, Any] | None]:
    manifest = await store.read(MANIFEST, ManifestDoc)
    if manifest is None:
        return None, None
    current = await _current_files(store)
    differences = logic.compare_files(manifest.files, current)
    consistent = logic.package_digest(manifest.files) == manifest.digest
    return manifest, {
        "package_id": manifest.package_id,
        "release_version": manifest.release_version,
        "digest": manifest.digest,
        "file_count": manifest.file_count,
        "valid": consistent and not any(differences.values()),
        "manifest_consistent": consistent,
        **differences,
        "checked_files": len(current),
    }


async def _readiness(store: ProjectStore, version: str | None) -> dict[str, Any]:
    sources = await _sources(store)
    release = _release(sources, version)
    gaps = logic.trace_gaps(logic.build_graph(sources))
    delivery = await store.read(DELIVERY, DeliveryDoc)
    warnings: list[str] = []
    try:
        manifest, integrity = await _integrity(store)
    except SeError as exc:
        manifest, integrity = None, None
        warnings.append(str(exc))
    checks = logic.release_checks(release, _stage_revisions(sources))
    more, raised = logic.delivery_checks(
        delivery,
        release.version if release is not None else version,
        await store.read_text(RUNBOOK) is not None,
        integrity,
        manifest.release_version if manifest is not None else None,
        len(gaps["broken_links"]),
    )
    checks += more
    summary = gaps["summary"]
    warnings += raised
    if summary["suspect_links"]:
        warnings.append(f"{summary['suspect_links']} suspect link(s): their upstream artifact changed since linking")
    if summary["uncovered"]:
        warnings.append(f"{summary['uncovered']} coverage gap(s) of active requirements (audit_trace_gaps)")
    if summary["orphans"]:
        warnings.append(f"{summary['orphans']} artifact(s) trace to no requirement (audit_trace_gaps)")
    warnings += [f"{path} is unreadable: {error}" for path, error in sources.unreadable.items()]
    blockers = [f"{item['check_id']}: {item['detail']}" for item in checks if item["status"] == "fail"]
    return {
        "ready": not blockers,
        "release_id": release.release_id if release is not None else None,
        "release_version": release.version if release is not None else version,
        "checks": checks,
        "blockers": blockers,
        "warnings": warnings,
        "trace": summary,
        "package": {"package_id": manifest.package_id, "digest": manifest.digest} if manifest is not None else None,
    }


# --- Traceability ---------------------------------------------------------------------------------------------------


@mcp.tool(annotations=READ)
async def build_trace_matrix(
    project_id: ProjectId,
    ctx: Context,
    requirement_ids: Annotated[list[RequirementId], Field(max_length=500)] | None = None,
    include_inactive: bool = False,
) -> dict[str, Any]:
    """Build the cross-stage traceability matrix of the project: one row per requirement with the artifacts of every
    later stage that derive from it, directly or through other artifacts (forward: CMP, ADR, DFX, SLO, API endpoints,
    THR, MIT, TSK, ART, TC, REL), the artifacts linking to it directly, and its origin (backward: change request,
    source). Also coverage per artifact kind over the active requirements and the artifact count per stage.
    Rejected and deprecated requirements are skipped unless include_inactive."""
    store = _store(ctx, project_id)
    sources = await _sources(store)
    matrix = logic.trace_matrix(logic.build_graph(sources), include_inactive=include_inactive)
    if requirement_ids is not None:
        wanted = set(requirement_ids)
        matrix["rows"] = [row for row in matrix["rows"] if row["requirement_id"] in wanted]
    return result(
        store,
        sources.requirements.revision if sources.requirements is not None else 0,
        requirement_ids=[row["requirement_id"] for row in matrix["rows"]],
        **matrix,
        unreadable=sources.unreadable,
    )


@mcp.tool(annotations=READ)
async def audit_trace_gaps(project_id: ProjectId, ctx: Context, stage: Stage | None = None) -> dict[str, Any]:
    """Audit the project's traceability across all stages: active requirements not yet designed (CMP), planned
    (TSK), verified (TC) or released (REL); orphan artifacts that trace to no requirement (external components
    excepted); broken links to artifacts that no longer exist; and suspect links whose upstream artifact changed
    (its version grew) since the link was made. stage limits orphans and links to artifacts of that stage."""
    store = _store(ctx, project_id)
    sources = await _sources(store)
    gaps = logic.trace_gaps(logic.build_graph(sources))
    if stage is not None:
        gaps["orphans"] = [item for item in gaps["orphans"] if item["stage"] == stage]
        for key in ("broken_links", "suspect_links"):
            gaps[key] = [item for item in gaps[key] if item["source_stage"] == stage]
    return result(
        store,
        sources.requirements.revision if sources.requirements is not None else 0,
        **gaps,
        unreadable=sources.unreadable,
    )


@mcp.tool(annotations=READ)
async def analyze_change_impact(project_id: ProjectId, artifact_id: ArtifactRef, ctx: Context) -> dict[str, Any]:
    """Analyze the impact of changing one artifact (REQ-, CMP-, ADR-, DFX-, SLO-, FM-, THR-, MIT-, TSK-, ART-, TC-,
    DEF-, REL-<version> or an endpoint like 'orders:POST /orders'): its upstream dependencies and the downstream
    artifacts it reaches transitively, grouped by stage, the artifacts linking to it directly, the releases whose
    scope it touches, and the blast radius (none, low <= 3, medium <= 10, high)."""
    store = _store(ctx, project_id)
    sources = await _sources(store)
    graph = logic.build_graph(sources)
    if artifact_id not in graph.nodes and not any(edge.target == artifact_id for edge in graph.edges):
        raise SeError(f"{artifact_id} is neither an artifact of project {project_id!r} nor referenced by one")
    found = logic.impact(graph, artifact_id)
    warnings = [] if artifact_id in graph.nodes else [f"{artifact_id} no longer exists; links to it are broken"]
    return result(
        store,
        sources.requirements.revision if sources.requirements is not None else 0,
        artifact_id=artifact_id,
        **found,
        warnings=warnings,
    )


# --- The delivery package -------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def assemble_delivery_package(
    project_id: ProjectId, ctx: Context, release_version: Version | None = None
) -> dict[str, Any]:
    """Assemble the delivery package: hash every document under se/<project>/ (SHA-256 and byte size; the manifest
    and the closure record excepted), snapshot the releases and the stage gate verdicts, and write
    se/<project>/delivery/manifest.json as package PKG-NNN with one digest over all files. With release_version
    the package is bound to that release. Assemble again after any later change."""
    store = _store(ctx, project_id)
    sources = await _sources(store)
    if release_version is not None:
        _release(sources, release_version)
    releases = [
        ReleaseSnapshot(
            release_id=item.release_id,
            version=item.version,
            status=item.status,
            last_gate=item.gate_results[-1].verdict if item.gate_results else None,
            decision=item.decisions[-1].decision if item.decisions else None,
        )
        for item in _releases(sources)
    ]
    gates: dict[str, str] = {}
    for stage, (path, gate) in STAGE_GATES.items():
        document = {DFX: sources.dfx, TEST: sources.test, SEC: sources.security, CODE: sources.code,
                    PLAN: sources.plan}[path]  # fmt: skip
        signal = document.gates.get(gate) if document is not None else None
        gates[stage] = signal.verdict if signal is not None else "unknown"
    async with document_lock(store.project_id, MANIFEST):
        await store.require_open()
        previous = await store.read(MANIFEST, ManifestDoc)
        files = await _current_files(store)
        sequence = previous.sequence + 1 if previous is not None else 1
        manifest = ManifestDoc(
            project_id=store.project_id,
            revision=previous.revision if previous is not None else 0,
            package_id=artifact_id("PKG", sequence),
            sequence=sequence,
            release_version=release_version,
            digest=logic.package_digest(files),
            file_count=len(files),
            total_bytes=sum(item.bytes for item in files),
            files=files,
            releases=releases,
            gates=gates,
        )
        await store.write(MANIFEST, manifest)
    return result(
        store,
        manifest.revision,
        package_id=manifest.package_id,
        path=store.name(MANIFEST),
        release_version=release_version,
        digest=manifest.digest,
        file_count=manifest.file_count,
        total_bytes=manifest.total_bytes,
        files=[_dump(item) for item in files],
        releases=[_dump(item) for item in releases],
        gates=gates,
        warnings=[f"{path} is unreadable: {error}" for path, error in sources.unreadable.items()],
    )


@mcp.tool(annotations=READ)
async def verify_package_integrity(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Verify the delivery package: re-hash every file listed in se/<project>/delivery/manifest.json and scan the
    project for files added since. Returns valid (true only when nothing changed and the manifest's own digest
    matches its file list) with the modified, missing and extra files."""
    store = _store(ctx, project_id)
    await store.charter()
    manifest, integrity = await _integrity(store)
    if manifest is None or integrity is None:
        raise SeError(f"Project {project_id!r} has no delivery package; call assemble_delivery_package first")
    return result(store, manifest.revision, **integrity)


# --- UAT, runbook and lessons ---------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def record_uat_signoff(
    project_id: ProjectId,
    stakeholder: Person,
    role: Person,
    verdict: UatVerdict,
    ctx: Context,
    release_version: Version | None = None,
    conditions: Items | None = None,
    notes: Text = "",
) -> dict[str, Any]:
    """Record a stakeholder's user acceptance test sign-off (UAT-NNN) of a release (default: the newest approved
    one): verdict approved, rejected (notes must say why) or conditional (conditions required). A stakeholder's
    latest sign-off counts: a new approval resolves their earlier rejection."""
    store = _store(ctx, project_id)
    sources = await _sources(store)
    release = _release(sources, release_version)
    if release is None:
        raise SeError("The project has no release to accept; name release_version or create one with unibot.se.rel")
    if verdict == "conditional" and not conditions:
        raise SeError("A conditional sign-off needs its conditions")
    if verdict == "rejected" and not notes.strip():
        raise SeError("A rejection needs notes that say why")
    warnings = [] if release.status == "approved" else [f"{release.release_id} is {release.status}, not approved"]
    async with _editing(store) as doc:
        signoff = UatSignoff(
            id=artifact_id("UAT", doc.next_uat),
            stakeholder=stakeholder,
            role=role,
            release_version=release.version,
            verdict=verdict,
            conditions=conditions or [],
            notes=notes,
        )
        doc.next_uat += 1
        doc.uat_signoffs.append(signoff)
        standing = logic.uat_standing(doc.uat_signoffs, release.version)
    return result(
        store,
        doc.revision,
        uat_id=signoff.id,
        signoff=_dump(signoff),
        release_id=release.release_id,
        standing=standing,
        warnings=warnings,
    )


@mcp.tool(annotations=WRITE)
async def generate_handover_runbook(
    project_id: ProjectId,
    ctx: Context,
    release_version: Version | None = None,
    contacts: Items | None = None,
) -> dict[str, Any]:
    """Synthesize the operational handover runbook of a release (default: the newest approved one) into
    se/<project>/delivery/handover-runbook.md: service overview, release, architecture, SLOs, failure modes and
    responses, security controls, rollout, rollback, UAT sign-offs, contacts and open items, from the documents of
    every stage. Deterministic: the same documents give the same runbook. Returns the Markdown and the gaps."""
    store = _store(ctx, project_id)
    sources = await _sources(store)
    release = _release(sources, release_version)
    revisions = {
        "project.json": sources.charter.revision if sources.charter is not None else None,
        ARCH: sources.architecture.revision if sources.architecture is not None else None,
        **{path: revision for path, revision in _stage_revisions(sources).items() if path in (DFX, SEC)},
    }
    if release is not None:
        revisions[f"{RELEASES}REL-{release.version}.json"] = release.revision
    async with _editing(store) as doc:
        markdown, gaps = logic.render_runbook(sources, release, doc, contacts or [])
        await store.write_text(RUNBOOK, markdown)
        doc.runbook = RunbookRecord(
            path=RUNBOOK,
            digest="sha256:" + hashlib.sha256(markdown.encode("utf-8")).hexdigest(),
            release_version=release.version if release is not None else None,
            sources={**revisions, DELIVERY: doc.revision + 1},
        )
    return result(
        store,
        doc.revision,
        path=store.name(RUNBOOK),
        digest=doc.runbook.digest,
        release_id=release.release_id if release is not None else None,
        gaps=gaps,
        markdown=markdown,
    )


@mcp.tool(annotations=WRITE)
async def add_lesson_learned(
    project_id: ProjectId,
    stage: LessonStage,
    category: LessonCategory,
    summary: Annotated[str, Field(min_length=1, max_length=500)],
    ctx: Context,
    root_cause: Text = "",
    recommendation: Text = "",
    owner: Annotated[str, Field(max_length=200)] = "",
) -> dict[str, Any]:
    """Record a retrospective lesson (LSN-NNN) about one stage (req, arch, dfx, api, sec, plan, code, test, rel,
    dlv or general): category went_well, improve or action_item (an action item needs a recommendation and an
    owner), with the summary, root cause and recommendation."""
    store = _store(ctx, project_id)
    await store.charter()
    if category == "action_item" and not (recommendation.strip() and owner.strip()):
        raise SeError("An action item needs a recommendation and an owner")
    async with _editing(store) as doc:
        lesson = Lesson(
            id=artifact_id("LSN", doc.next_lesson),
            stage=stage,
            category=category,
            summary=summary,
            root_cause=root_cause,
            recommendation=recommendation,
            owner=owner,
        )
        doc.next_lesson += 1
        doc.lessons.append(lesson)
        counts = {name: sum(item.category == name for item in doc.lessons) for name in ("went_well", "improve",
                                                                                        "action_item")}  # fmt: skip
    return result(store, doc.revision, lesson_id=lesson.id, lesson=_dump(lesson), counts=counts)


# --- Readiness and status -------------------------------------------------------------------------------------------


@mcp.tool(annotations=READ)
async def evaluate_delivery_readiness(
    project_id: ProjectId, ctx: Context, release_version: Version | None = None
) -> dict[str, Any]:
    """Evaluate the closure checklist of a release (default: the newest approved one): release approved with a
    passing recorded release gate whose inputs did not change since, delivery package assembled and intact, at least
    one approved UAT sign-off and no unresolved rejection, handover runbook generated, and no broken trace link.
    Suspect links, coverage gaps and orphans are reported as warnings. Returns ready, the checks and the blockers."""
    store = _store(ctx, project_id)
    readiness = await _readiness(store, release_version)
    delivery = await store.read(DELIVERY, DeliveryDoc)
    return result(store, delivery.revision if delivery is not None else 0, **readiness)


@mcp.tool(annotations=READ)
async def get_delivery_status(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Read the delivery state of the project: overall status (not_started, in_delivery or archived), the closure
    record, the package summary, UAT sign-offs and each stakeholder's standing, lessons learned by category, the
    runbook record and the change requests raised after delivery."""
    store = _store(ctx, project_id)
    await store.charter()
    delivery = await store.read(DELIVERY, DeliveryDoc)
    try:
        closure: dict[str, Any] | None = await store.read_json(CLOSURE)
    except SeError:
        closure = None
    manifest = await store.read(MANIFEST, ManifestDoc)
    archived = closure is not None and Closure.model_validate(closure).status == "archived"
    status = (
        "archived" if archived else "in_delivery" if delivery is not None or manifest is not None else "not_started"
    )
    lessons = delivery.lessons if delivery is not None else []
    return result(
        store,
        delivery.revision if delivery is not None else 0,
        status=status,
        closure=closure,
        package=(
            {
                key: getattr(manifest, key)
                for key in ("package_id", "release_version", "digest", "file_count", "total_bytes", "assembled_at")
            }  # fmt: skip
            if manifest is not None
            else None
        ),
        uat_signoffs=[_dump(item) for item in (delivery.uat_signoffs if delivery is not None else [])],
        uat_standing=logic.uat_standing(delivery.uat_signoffs if delivery is not None else [], None),
        lessons={
            name: [_dump(item) for item in lessons if item.category == name]
            for name in ("went_well", "improve", "action_item")
        },  # fmt: skip
        lesson_count=len(lessons),
        runbook=_dump(delivery.runbook) if delivery is not None and delivery.runbook is not None else None,
        change_requests=[_dump(item) for item in (delivery.change_requests if delivery is not None else [])],
    )


# --- Feedback and closure -------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def raise_change_request(
    project_id: ProjectId,
    title: Annotated[str, Field(min_length=1, max_length=200)],
    description: Annotated[str, Field(min_length=1, max_length=2000)],
    ctx: Context,
    change: Literal["add", "modify", "remove"] = "add",
    target: RequirementId | None = None,
    kind: RequirementKind = "functional",
    priority: Moscow = "should",
    uat_id: Annotated[str, Field(pattern=r"^UAT-\d{3,6}$")] | None = None,
) -> dict[str, Any]:
    """Raise a post-delivery or UAT change request as a new pending file se/<project>/feedback/CHG-NNN.json (next
    free number, never overwriting a file) for unibot.se.req import_change_requests: add a requirement, or modify
    or remove the target requirement. uat_id links the UAT sign-off it came from."""
    store = _store(ctx, project_id)
    await store.charter()
    if change != "add" and target is None:
        raise SeError(f"A '{change}' change request needs its target requirement")
    requirements = await store.read(REQUIREMENTS, RequirementsDoc)
    warnings = (
        [f"{target} does not exist in {store.name(REQUIREMENTS)}"]
        if target is not None and (requirements is None or requirements.find(target) is None)
        else []
    )
    async with _editing(store) as doc, document_lock(store.project_id, FEEDBACK):
        if uat_id is not None and not any(item.id == uat_id for item in doc.uat_signoffs):
            raise SeError(f"UAT sign-off {uat_id} does not exist")
        numbers = [
            int(match[1])
            for path in await store.list_paths(FEEDBACK)
            if (match := _CHG_FILE.fullmatch(path.removeprefix(FEEDBACK)))
        ]
        number = max(numbers, default=0)
        while True:
            number += 1
            chg_id = f"CHG-{number:03d}"
            path = f"{FEEDBACK}{chg_id}.json"
            if await store.read_text(path) is None:
                break
        request = {
            "title": title,
            "description": description,
            "change": change,
            "target": target,
            "status": "pending",
            "kind": kind,
            "priority": priority,
            "source_stage": "delivery",
            "source": AINA_ID,
            "uat_id": uat_id,
            "created_at": utc_now(),
        }
        await store.write_text(path, json.dumps(request, indent=2, ensure_ascii=False))
        doc.change_requests.append(RaisedChange(change_request=chg_id, title=title, change=change, target=target,
                                                uat_id=uat_id))  # fmt: skip
    return result(
        store,
        doc.revision,
        change_request=chg_id,
        path=store.name(path),
        request=request,
        warnings=warnings,
        next_step="Call unibot.se.req import_change_requests to turn it into a change proposal",
    )


@mcp.tool(annotations=DESTRUCTIVE)
async def archive_project(
    project_id: ProjectId,
    archived_by: Person,
    ctx: Context,
    release_version: Version | None = None,
    notes: Text = "",
    force: bool = False,
) -> dict[str, Any]:
    """Permanently archive the project: write se/<project>/delivery/closure.json with status 'archived', who and
    when, the release and the delivery package digest. Afterwards no SE AINA accepts any change to the project
    (reads keep working). Refused when the closure checklist (evaluate_delivery_readiness) has blockers, unless
    force is true with a justification of at least 20 characters in notes; the accepted blockers are recorded."""
    store = _store(ctx, project_id)
    await store.require_open()
    readiness = await _readiness(store, release_version)
    blockers: list[str] = readiness["blockers"]
    if blockers and not force:
        raise SeError(
            f"Project {project_id!r} is not ready for closure: {'; '.join(blockers)}. Fix them, or archive anyway "
            "with force=true and the justification in notes"
        )
    if blockers and len(notes.strip()) < 20:
        raise SeError("A forced archive needs a justification of at least 20 characters in notes")
    package = readiness["package"] or {}
    async with document_lock(store.project_id, CLOSURE):
        await store.require_open()
        previous = await store.read_json(CLOSURE)
        closure = ClosureDoc(
            project_id=store.project_id,
            revision=previous.get("revision", 0) if isinstance(previous, dict) else 0,
            archived_by=archived_by,
            release_version=readiness["release_version"],
            package_id=package.get("package_id"),
            manifest_digest=package.get("digest"),
            notes=notes,
            forced=bool(blockers),
            readiness_blockers=blockers,
        )
        await store.write(CLOSURE, closure)
    return result(
        store,
        closure.revision,
        status=closure.status,
        path=store.name(CLOSURE),
        closure=_dump(closure),
        warnings=[f"Archived with {len(blockers)} accepted blocker(s)"] if blockers else [],
        note=f"Project {project_id!r} is archived: no SE AINA accepts changes to it any more; reads keep working",
    )
