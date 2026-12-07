"""unibot.se.sec: the Security and Threat Modeling AINA's MCP server.

It writes ``se/<project>/sec/sec.json`` (the data flow diagram imported from unibot.se.arch, trust boundaries, STRIDE
threats with CVSS v3.1 scores, mitigations and the mitigation coverage gate that unibot.se.rel reads),
``se/<project>/sec/threat-model.md``, and new change requests ``se/<project>/feedback/CHG-NNN.json`` for
unibot.se.req (it never overwrites one). It reads the architecture, the API specs and the requirements. Every
analysis is deterministic.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel, Field

from unibot_plugins.se_sec import logic
from unibot_plugins.se_sec.models import (
    GATE,
    GATE_THRESHOLD,
    STRIDE,
    ControlType,
    DataFlow,
    DfdElement,
    Mitigation,
    MitigationStatus,
    SecDoc,
    StatusChange,
    StrideCategory,
    TargetKind,
    Threat,
    TrustBoundary,
    Zone,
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
    result,
    suspect_links,
    utc_now,
)
from unibot_plugins.sekit.contracts import (
    API_SPECS,
    ARCH,
    CLASSIFICATION_LEVELS,
    FEEDBACK,
    REQUIREMENTS,
    SEC,
    THREAT_MODEL,
    ApiSpecEvidence,
    ArchitectureEvidence,
    RequirementsDoc,
    api_operations,
    endpoint_ref,
)

AINA_ID = "unibot.se.sec"
VERSION = "0.1.0"
PACKAGE_DIR = Path(__file__).parent / "package"

mcp = MCPServer(AINA_ID, version=VERSION)

ThreatId = Annotated[str, Field(pattern=r"^THR-\d{3,6}$", description="A threat, e.g. 'THR-001'.")]
MitigationId = Annotated[str, Field(pattern=r"^MIT-\d{3,6}$", description="A mitigation, e.g. 'MIT-001'.")]
BoundaryId = Annotated[str, Field(pattern=r"^TB-\d{3,6}$", description="A trust boundary, e.g. 'TB-001'.")]
ElementId = Annotated[str, Field(pattern=r"^CMP-\d{3,6}$", description="A DFD element (component id), e.g. 'CMP-001'.")]
RequirementId = Annotated[str, Field(pattern=r"^REQ-\d{3,6}$", description="A requirement, e.g. 'REQ-001'.")]
CvssVector = Annotated[
    str, Field(pattern=r"^CVSS:3\.1/[A-Z:/]{1,80}$", description="e.g. 'CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H'.")
]
_ENDPOINT = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}:(GET|PUT|POST|DELETE|OPTIONS|HEAD|PATCH|TRACE) /\S{0,200}$")
_SPEC_FILE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\.json$")
_CHG_FILE = re.compile(r"^CHG-(\d{3,6})\.json$")


def _store(ctx: Context, project_id: str) -> ProjectStore:
    return ProjectStore.for_call(ctx, project_id, owner=AINA_ID)


async def _doc(store: ProjectStore) -> SecDoc:
    found = await store.read(SEC, SecDoc)
    return found if found is not None else SecDoc(project_id=store.project_id)


@asynccontextmanager
async def _editing(store: ProjectStore) -> AsyncIterator[SecDoc]:
    """Change sec.json; the mitigation coverage gate is recomputed with every saved change."""
    await store.charter()
    async with store.edit(SEC, SecDoc, create=lambda: SecDoc(project_id=store.project_id)) as doc:
        yield doc
        logic.mark_crossings(doc)
        doc.gates[GATE] = logic.gate_signal(logic.coverage(doc))


def _find(items: list[Any], item_id: str, label: str) -> Any:
    found = next((item for item in items if item.id == item_id), None)
    if found is None:
        raise SeError(f"{label} {item_id} does not exist")
    return found


def _dump(item: BaseModel) -> dict[str, Any]:
    return item.model_dump(mode="json", exclude_none=True)


def _score(vector: str | None) -> tuple[str | None, float | None, Any]:
    if vector is None:
        return None, None, None
    try:
        scored = logic.score_vector(vector)
    except logic.CvssError as exc:
        raise SeError(f"Invalid CVSS vector: {exc}") from exc
    return scored["vector"], scored["base_score"], scored["severity"]


async def _architecture(store: ProjectStore) -> ArchitectureEvidence | None:
    try:
        return await store.read(ARCH, ArchitectureEvidence)
    except SeError:
        return None


async def _spec_operations(store: ProjectStore) -> dict[str, ApiSpecEvidence]:
    specs: dict[str, ApiSpecEvidence] = {}
    for path in await store.list_paths(API_SPECS):
        name = path.removeprefix(API_SPECS)
        if _SPEC_FILE.fullmatch(name):
            try:
                spec = await store.read(path, ApiSpecEvidence)
            except SeError:
                continue  # an unreadable spec is reported by unibot.se.api
            if spec is not None:
                specs[name.removesuffix(".json")] = spec
    return specs


def _target_name(doc: SecDoc, threat: Threat) -> str:
    if threat.target_kind == "element":
        element = next((item for item in doc.elements if item.id == threat.target_id), None)
        return element.name if element else threat.target_id
    if threat.target_kind == "flow":
        flow = next((item for item in doc.flows if item.id == threat.target_id), None)
        if flow is None:
            return threat.target_id
        names = {item.id: item.name for item in doc.elements}
        return f"{names.get(flow.source, flow.source)} -> {names.get(flow.target, flow.target)}"
    return threat.target_id


def _stale(doc: SecDoc) -> list[str]:
    """Threats whose DFD element or flow no longer exists."""
    known = {item.id for item in [*doc.elements, *doc.flows]}
    return [item.id for item in doc.threats if item.target_kind in ("element", "flow") and item.target_id not in known]


# --- Data flow diagram ----------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def import_dfd_from_arch(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Import the data flow diagram from the architecture of unibot.se.arch: each component becomes a DFD element
    (service, gateway, worker, ui -> process; datastore, cache, queue -> data store; external -> external entity)
    and each dependency a data flow with its protocol and data classification, traced with their versions.
    Idempotent: re-running updates changed items and removes deleted ones; threats on removed items are reported."""
    store = _store(ctx, project_id)
    architecture = await store.read(ARCH, ArchitectureEvidence)
    if architecture is None or not architecture.components:
        raise SeError("There is no architecture to import; add components with unibot.se.arch add_component")
    versions = architecture.versions()
    changes: dict[str, list[str]] = {"added": [], "updated": [], "removed": [], "unchanged": []}
    async with _editing(store) as doc:
        elements = {item.id: item for item in doc.elements}
        for component in sorted(architecture.components, key=lambda item: item.id):
            fields = {
                "name": component.name or component.id,
                "kind": logic.DFD_KINDS.get(component.kind, "process"),
                "component_kind": component.kind,
                "tech": ", ".join(component.tech_stack),
            }
            link = make_link(component.id, stage="arch", versions=versions, relation="models")
            _sync(elements, component.id, fields, link, changes, lambda **values: DfdElement(**values))
        known = {component.id for component in architecture.components}
        flows = {item.id: item for item in doc.flows}
        for dependency in sorted(architecture.dependencies, key=lambda item: item.id):
            if dependency.source not in known or dependency.target not in known:
                continue
            classification = dependency.data_classification
            fields = {
                "source": dependency.source,
                "target": dependency.target,
                "protocol": dependency.protocol,
                "mode": dependency.mode,
                "data_flow": dependency.data_flow,
                "data_classification": classification if classification in CLASSIFICATION_LEVELS else "internal",
            }
            link = make_link(dependency.id, stage="arch", versions=versions, relation="models")
            _sync(flows, dependency.id, fields, link, changes, lambda **values: DataFlow(**values))
        keep = known | {dependency.id for dependency in architecture.dependencies}
        changes["removed"] = sorted(item for item in [*elements, *flows] if item not in keep)
        doc.elements = sorted((item for key, item in elements.items() if key in keep), key=lambda item: item.id)
        doc.flows = sorted((item for key, item in flows.items() if key in keep), key=lambda item: item.id)
        for boundary in doc.boundaries:
            boundary.element_ids = [item for item in boundary.element_ids if item in known]
    stale = _stale(doc)
    return result(
        store,
        doc.revision,
        architecture_revision=architecture.revision,
        element_ids=[item.id for item in doc.elements],
        flow_ids=[item.id for item in doc.flows],
        **{key: sorted(value) for key, value in changes.items()},
        crossing_flows=[item.id for item in doc.flows if item.crosses_boundary],
        stale_threats=stale,
        warnings=[f"{item} targets a DFD item that no longer exists; delete or re-target it" for item in stale],
    )


def _sync(
    items: dict[str, Any], item_id: str, fields: dict[str, Any], link: Any, changes: dict[str, list[str]], create: Any
) -> None:
    existing = items.get(item_id)
    if existing is None:
        items[item_id] = create(id=item_id, trace=[link], **fields)
        changes["added"].append(item_id)
        return
    current = {name: getattr(existing, name) for name in fields}
    linked = existing.trace[0].target_version if existing.trace else None
    if current == fields and linked == link.target_version:
        changes["unchanged"].append(item_id)
        return
    for name, value in fields.items():
        setattr(existing, name, value)
    existing.trace = [link]
    existing.touch()
    changes["updated"].append(item_id)


@mcp.tool(annotations=WRITE)
async def define_trust_boundary(
    project_id: ProjectId,
    name: Annotated[str, Field(min_length=1, max_length=100)],
    zone: Zone,
    element_ids: Annotated[list[ElementId], Field(min_length=1, max_length=200)],
    ctx: Context,
    boundary_id: BoundaryId | None = None,
) -> dict[str, Any]:
    """Define a trust boundary (TB-001, ...) around DFD elements: its name and zone (untrusted, dmz, internal,
    restricted). An element sits in at most one boundary, so listing it here moves it. Give boundary_id to redefine
    an existing boundary. Data flows whose ends are in different boundaries are marked as crossing."""
    store = _store(ctx, project_id)
    async with _editing(store) as doc:
        known = {item.id for item in doc.elements}
        unknown = sorted(set(element_ids) - known)
        if unknown:
            raise SeError(f"Unknown DFD elements {', '.join(unknown)}; run import_dfd_from_arch first")
        if boundary_id is not None:
            boundary = _find(doc.boundaries, boundary_id, "Trust boundary")
            boundary.name, boundary.zone = name, zone
            boundary.touch()
        else:
            boundary = TrustBoundary(id=artifact_id("TB", doc.next_boundary), name=name, zone=zone)
            doc.next_boundary += 1
            doc.boundaries.append(boundary)
        moved = []
        for other in doc.boundaries:
            if other.id != boundary.id and set(other.element_ids) & set(element_ids):
                moved += [f"{item} moved from {other.id}" for item in other.element_ids if item in element_ids]
                other.element_ids = [item for item in other.element_ids if item not in element_ids]
        boundary.element_ids = sorted(set(element_ids))
    return result(
        store,
        doc.revision,
        boundary_id=boundary.id,
        boundary=_dump(boundary),
        crossing_flows=[
            {"flow_id": item.id, "source": item.source, "target": item.target, "boundaries": item.boundaries}
            for item in doc.flows
            if item.crosses_boundary
        ],
        warnings=sorted(moved),
    )


# --- Threats ------------------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def generate_stride_threats(
    project_id: ProjectId,
    ctx: Context,
    categories: Annotated[list[StrideCategory], Field(max_length=6)] | None = None,
) -> dict[str, Any]:
    """Generate candidate threats (THR-001, ...) with a fixed catalog of 38 STRIDE-per-element rules: processes
    (spoofing, tampering, repudiation, information disclosure, denial of service, elevation of privilege), data
    stores, external entities and data flows, matched on element kind, boundary crossings, protocol, sync/async
    and data classification. Each threat gets the rule's CVSS v3.1 vector and score and a suggested control.
    Deduplicated: a rule creates at most one threat per DFD item, so re-running only adds new ones."""
    store = _store(ctx, project_id)
    async with _editing(store) as doc:
        if not doc.elements:
            raise SeError("The DFD is empty; run import_dfd_from_arch first")
        logic.mark_crossings(doc)
        existing = {(item.rule_id, item.target_id) for item in doc.threats if item.rule_id}
        created: list[Threat] = []
        skipped = 0
        names = {item.id: item.name for item in doc.elements}
        for rule, kind, target in logic.candidate_threats(doc, set(categories) if categories else None):
            if (rule.id, target.id) in existing:
                skipped += 1
                continue
            vector, score, level = _score(rule.cvss_vector)
            label = (
                target.name
                if isinstance(target, DfdElement)
                else f"{names.get(target.source, target.source)} -> {names.get(target.target, target.target)}"
            )
            threat = Threat(
                id=artifact_id("THR", doc.next_threat),
                title=f"{rule.title}: {label}",
                stride=rule.stride,
                target_kind=kind,
                target_id=target.id,
                description=rule.description,
                rule_id=rule.id,
                cvss_vector=vector,
                cvss_score=score,
                severity=level,
                suggested_control=rule.control,
            )
            doc.next_threat += 1
            doc.threats.append(threat)
            created.append(threat)
    by_stride = {category: sum(1 for item in created if item.stride == category) for category in STRIDE}
    by_severity: dict[str, int] = {}
    for item in created:
        by_severity[item.severity or "unassessed"] = by_severity.get(item.severity or "unassessed", 0) + 1
    return result(
        store,
        doc.revision,
        threat_ids=[item.id for item in created],
        threats=[
            {"threat_id": item.id, "title": item.title, "rule_id": item.rule_id, "cvss_score": item.cvss_score}
            for item in created
        ],
        already_present=skipped,
        by_stride={key: value for key, value in by_stride.items() if value},
        by_severity=dict(sorted(by_severity.items())),
        gate=doc.gates[GATE].model_dump(),
    )


@mcp.tool(annotations=WRITE)
async def add_threat(
    project_id: ProjectId,
    title: Annotated[str, Field(min_length=1, max_length=300)],
    stride: StrideCategory,
    target_kind: TargetKind,
    target_id: Annotated[str, Field(min_length=1, max_length=280, description="CMP-, DEP- id or 'spec:GET /path'.")],
    ctx: Context,
    description: Annotated[str, Field(max_length=2000)] = "",
    cvss_vector: CvssVector | None = None,
    threat_id: ThreatId | None = None,
) -> dict[str, Any]:
    """Add a custom threat (THR-001, ...) on a DFD element (CMP-), a data flow (DEP-) or an API operation
    ('orders:POST /orders'), with its STRIDE category, description and optional CVSS v3.1 vector (scored
    exactly; a threat without one is unassessed and blocks the gate). Give threat_id to redefine or re-assess an
    existing threat, e.g. a generated one whose default vector does not fit."""
    store = _store(ctx, project_id)
    vector, score, level = _score(cvss_vector)
    warnings: list[str] = []
    if target_kind == "endpoint":
        if not _ENDPOINT.fullmatch(target_id):
            raise SeError("An endpoint target looks like 'orders:POST /orders' (spec name, method, path)")
        specs = await _spec_operations(store)
        refs = {endpoint_ref(name, m, p) for name, spec in specs.items() for m, p, _ in api_operations(spec.openapi)}
        if target_id not in refs:
            warnings.append(f"{target_id} is not an operation of the project's API specs")
    async with _editing(store) as doc:
        if target_kind == "element":
            _find(doc.elements, target_id, "DFD element")
        elif target_kind == "flow":
            _find(doc.flows, target_id, "Data flow")
        if threat_id is not None:
            threat = _find(doc.threats, threat_id, "Threat")
            threat.title, threat.stride, threat.description = title, stride, description
            threat.target_kind, threat.target_id = target_kind, target_id
            threat.cvss_vector, threat.cvss_score, threat.severity = vector, score, level
            threat.touch()
        else:
            threat = Threat(
                id=artifact_id("THR", doc.next_threat),
                title=title,
                stride=stride,
                target_kind=target_kind,
                target_id=target_id,
                description=description,
                cvss_vector=vector,
                cvss_score=score,
                severity=level,
            )
            doc.next_threat += 1
            doc.threats.append(threat)
    if score is None:
        warnings.append(f"{threat.id} has no CVSS vector: it is unassessed and blocks the security gate")
    return result(
        store,
        doc.revision,
        threat_id=threat.id,
        threat=_dump(threat),
        gate=doc.gates[GATE].model_dump(),
        warnings=warnings,
    )


@mcp.tool(annotations=READ)
async def score_cvss(
    vector: CvssVector | None = None,
    attack_vector: Literal["N", "A", "L", "P"] | None = None,
    attack_complexity: Literal["L", "H"] | None = None,
    privileges_required: Literal["N", "L", "H"] | None = None,
    user_interaction: Literal["N", "R"] | None = None,
    scope: Literal["U", "C"] | None = None,
    confidentiality: Literal["N", "L", "H"] | None = None,
    integrity: Literal["N", "L", "H"] | None = None,
    availability: Literal["N", "L", "H"] | None = None,
) -> dict[str, Any]:
    """Compute the exact CVSS v3.1 base score with the FIRST formula (Roundup, scope-dependent Privileges
    Required): give a vector string 'CVSS:3.1/AV:N/AC:L/PR:N/UI:N/S:U/C:H/I:H/A:H' or all eight base metrics.
    Returns the score 0.0-10.0, the severity (none, low, medium, high, critical), the normalized vector and the
    impact and exploitability subscores."""
    metrics = {
        "AV": attack_vector,
        "AC": attack_complexity,
        "PR": privileges_required,
        "UI": user_interaction,
        "S": scope,
        "C": confidentiality,
        "I": integrity,
        "A": availability,
    }
    given = {name: value for name, value in metrics.items() if value is not None}
    try:
        if vector is not None:
            if given:
                raise SeError("Give a vector or the metrics, not both")
            return logic.score_vector(vector)
        if len(given) != len(metrics):
            missing = [name for name, value in metrics.items() if value is None]
            raise SeError(f"Give a vector or all eight base metrics (missing {', '.join(missing)})")
        return logic.base_score(given)  # type: ignore[arg-type]
    except logic.CvssError as exc:
        raise SeError(f"Invalid CVSS vector: {exc}") from exc


# --- Mitigations and the gate -------------------------------------------------------------------------------------


def _check_status(status: str, rationale: str | None, evidence: str | None) -> None:
    if status == "accepted_risk" and not (rationale or "").strip():
        raise SeError("accepted_risk needs a rationale: why the residual risk is acceptable and who accepted it")
    if status == "verified" and not (evidence or "").strip():
        raise SeError("verified needs evidence: the test, scan or review that proves the control works")


@mcp.tool(annotations=WRITE)
async def add_mitigation(
    project_id: ProjectId,
    threat_ids: Annotated[list[ThreatId], Field(min_length=1, max_length=100)],
    title: Annotated[str, Field(min_length=1, max_length=200)],
    owner: Annotated[str, Field(min_length=1, max_length=200)],
    ctx: Context,
    status: MitigationStatus = "planned",
    control_type: ControlType = "preventive",
    verification: Annotated[str, Field(max_length=500, description="How the control will be verified.")] = "",
    description: Annotated[str, Field(max_length=2000)] = "",
    requirement_id: RequirementId | None = None,
    evidence: Annotated[str, Field(max_length=1000)] | None = None,
    rationale: Annotated[str, Field(max_length=1000)] | None = None,
) -> dict[str, Any]:
    """Add a security control (MIT-001, ...) that mitigates one or more threats: owner, status (planned,
    implemented, verified, accepted_risk), control type (preventive, detective, corrective, compensating), how it
    is verified, and the requirement it implements (REQ-, traced with its version). accepted_risk needs a
    rationale; verified needs evidence. Returns the updated mitigation coverage gate."""
    store = _store(ctx, project_id)
    _check_status(status, rationale, evidence)
    warnings: list[str] = []
    trace = []
    if requirement_id is not None:
        requirements = await store.read(REQUIREMENTS, RequirementsDoc)
        versions = requirements.versions() if requirements is not None else {}
        if requirement_id not in versions:
            warnings.append(f"{requirement_id} does not exist in {store.name(REQUIREMENTS)}")
        trace = [make_link(requirement_id, stage="req", versions=versions, relation="implements")]
    async with _editing(store) as doc:
        for threat_id in threat_ids:
            _find(doc.threats, threat_id, "Threat")
        mitigation = Mitigation(
            id=artifact_id("MIT", doc.next_mitigation),
            title=title,
            description=description,
            threat_ids=sorted(set(threat_ids)),
            owner=owner,
            status=status,
            control_type=control_type,
            verification=verification,
            requirement_id=requirement_id,
            trace=trace,
            evidence=evidence or "",
            rationale=rationale or "",
        )
        doc.next_mitigation += 1
        doc.mitigations.append(mitigation)
    return result(
        store,
        doc.revision,
        mitigation_id=mitigation.id,
        mitigation=_dump(mitigation),
        gate=doc.gates[GATE].model_dump(),
        warnings=warnings,
    )


@mcp.tool(annotations=WRITE)
async def update_mitigation_status(
    project_id: ProjectId,
    mitigation_id: MitigationId,
    status: MitigationStatus,
    note: Annotated[str, Field(min_length=1, max_length=1000, description="What changed and why.")],
    ctx: Context,
    evidence: Annotated[str, Field(max_length=1000)] | None = None,
    rationale: Annotated[str, Field(max_length=1000)] | None = None,
) -> dict[str, Any]:
    """Move a mitigation to planned, implemented, verified (needs evidence) or accepted_risk (needs a rationale),
    with a note kept in its history, and recompute the mitigation coverage gate."""
    store = _store(ctx, project_id)
    async with _editing(store) as doc:
        mitigation: Mitigation = _find(doc.mitigations, mitigation_id, "Mitigation")
        _check_status(status, rationale or mitigation.rationale, evidence or mitigation.evidence)
        if status == mitigation.status and evidence is None and rationale is None:
            raise SeError(f"{mitigation_id} is already {status}; give evidence or a rationale to record")
        mitigation.history.append(StatusChange(from_status=mitigation.status, to_status=status, note=note))
        mitigation.status = status
        mitigation.evidence = evidence if evidence is not None else mitigation.evidence
        mitigation.rationale = rationale if rationale is not None else mitigation.rationale
        mitigation.touch()
    card = logic.coverage(doc)
    return result(
        store,
        doc.revision,
        mitigation_id=mitigation_id,
        mitigation=_dump(mitigation),
        threat_states={
            row["threat_id"]: row["state"] for row in card["ranking"] if row["threat_id"] in mitigation.threat_ids
        },
        gate=doc.gates[GATE].model_dump(),
    )


@mcp.tool(annotations=READ)
async def evaluate_security_gate(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """The security gate (mitigation coverage) that unibot.se.rel reads as release evidence: every threat must be
    assessed, and every High or Critical threat (CVSS >= 7.0) needs an implemented or verified mitigation or an
    accepted risk with a rationale. Returns the verdict pass, fail or incomplete, the blockers, coverage and the
    threats ranked by CVSS score with their mitigation state."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    card = logic.coverage(doc)
    return result(store, doc.revision, **card, published_gate=_dump(doc.gates[GATE]) if GATE in doc.gates else None)


@mcp.tool(annotations=READ)
async def scan_api_privacy_and_auth(
    project_id: ProjectId,
    ctx: Context,
    spec_name: Annotated[str, Field(pattern=r"^[a-z0-9][a-z0-9._-]{0,63}$")] | None = None,
) -> dict[str, Any]:
    """Scan the API specs of unibot.se.api (se/<project>/api/specs/) with deterministic privacy and
    authentication rules: secrets or personal data (email, phone, ssn, card, password, token, ...) in query
    parameters, secrets in responses, personal data returned or accepted by public operations, unauthenticated
    state-changing operations, missing or weak security schemes, plain http servers and missing 429 rate limits.
    Returns findings and an inventory of sensitive fields; record real threats with add_threat."""
    store = _store(ctx, project_id)
    specs = await _spec_operations(store)
    if spec_name is not None:
        if spec_name not in specs:
            raise SeError(f"API spec {spec_name!r} does not exist in {store.name(API_SPECS)}")
        specs = {spec_name: specs[spec_name]}
    findings: list[dict[str, Any]] = []
    inventory: list[dict[str, str]] = []
    for name, spec in sorted(specs.items()):
        found, fields = logic.scan_api(name, spec.openapi)
        findings += found
        inventory += fields
    summary = {"high": 0, "medium": 0, "low": 0}
    for finding in findings:
        summary[finding["severity"]] += 1
    doc = await _doc(store)
    return result(
        store,
        doc.revision,
        specs=sorted(specs),
        findings=findings,
        summary=summary,
        sensitive_fields=inventory,
        rules={rule: {"severity": level, "message": message} for rule, (level, message) in logic.SCAN_RULES.items()},
    )


@mcp.tool(annotations=READ)
async def list_threats(
    project_id: ProjectId,
    ctx: Context,
    stride: StrideCategory | None = None,
    severity: Literal["none", "low", "medium", "high", "critical"] | None = None,
    state: Literal["unassessed", "unmitigated", "planned", "mitigated", "accepted_risk"] | None = None,
    boundary_id: BoundaryId | None = None,
    unmitigated_only: bool = False,
) -> dict[str, Any]:
    """List threats with their mitigation state (unassessed, unmitigated, planned, mitigated, accepted_risk) and
    mitigations, filtered by STRIDE category, severity, state, trust boundary (threats on its elements or on flows
    crossing it) or unmitigated_only. Also lists the DFD, boundaries, stale threats and suspect links: architecture
    items or requirements that changed or disappeared since they were imported or linked."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    architecture = await _architecture(store)
    requirements = await store.read(REQUIREMENTS, RequirementsDoc)
    arch_versions = architecture.versions() if architecture is not None else {}
    req_versions = requirements.versions() if requirements is not None else {}
    inside: set[str] = set()
    if boundary_id is not None:
        boundary = _find(doc.boundaries, boundary_id, "Trust boundary")
        inside = set(boundary.element_ids) | {item.id for item in doc.flows if boundary_id in item.boundaries}
    rows = []
    for threat in sorted(doc.threats, key=lambda item: (-(item.cvss_score or 0), item.id)):
        current = logic.threat_state(threat, doc.mitigations)
        if (
            (stride is not None and threat.stride != stride)
            or (severity is not None and threat.severity != severity)
            or (state is not None and current != state)
            or (boundary_id is not None and threat.target_id not in inside)
            or (unmitigated_only and current in ("mitigated", "accepted_risk"))
        ):
            continue
        rows.append({**_dump(threat), "state": current, "target_name": _target_name(doc, threat)})
    suspects = [
        suspect.model_dump() for item in doc.elements for suspect in suspect_links(item.id, item.trace, arch_versions)
    ]
    suspects += [
        suspect.model_dump() for item in doc.flows for suspect in suspect_links(item.id, item.trace, arch_versions)
    ]
    suspects += [
        suspect.model_dump() for item in doc.mitigations for suspect in suspect_links(item.id, item.trace, req_versions)
    ]
    return result(
        store,
        doc.revision,
        threat_ids=[row["id"] for row in rows],
        threats=rows,
        mitigations=[_dump(item) for item in doc.mitigations],
        elements=[_dump(item) for item in doc.elements],
        flows=[_dump(item) for item in doc.flows],
        boundaries=[_dump(item) for item in doc.boundaries],
        stale_threats=_stale(doc),
        suspect_links=suspects,
    )


# --- Requirements feedback and report -------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def propose_security_requirements(
    project_id: ProjectId,
    ctx: Context,
    threat_ids: Annotated[list[ThreatId], Field(min_length=1, max_length=100)] | None = None,
    min_score: Annotated[float, Field(ge=0, le=10)] = GATE_THRESHOLD,
) -> dict[str, Any]:
    """Write one pending change request se/<project>/feedback/CHG-NNN.json per threat that has no mitigation in
    force (default: every threat scored >= min_score, 7.0 = High/Critical; or the given threat_ids), proposing a
    non-functional security requirement with the suggested control. unibot.se.req import_change_requests turns
    them into proposed requirements. Uses the next free CHG number, never overwrites a file, and skips threats
    already proposed."""
    store = _store(ctx, project_id)
    created: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    async with _editing(store) as doc, document_lock(store.project_id, FEEDBACK):
        if threat_ids is not None:
            candidates = [_find(doc.threats, item, "Threat") for item in dict.fromkeys(threat_ids)]
        else:
            candidates = [item for item in doc.threats if item.cvss_score is not None and item.cvss_score >= min_score]
        numbers = [
            int(match[1])
            for path in await store.list_paths(FEEDBACK)
            if (match := _CHG_FILE.fullmatch(path.removeprefix(FEEDBACK)))
        ]
        number = max(numbers, default=0)
        for threat in sorted(candidates, key=lambda item: (-(item.cvss_score or 0), item.id)):
            current = logic.threat_state(threat, doc.mitigations)
            if threat.change_request is not None:
                skipped.append({"threat_id": threat.id, "reason": f"already proposed as {threat.change_request}"})
                continue
            if current in ("mitigated", "accepted_risk"):
                skipped.append({"threat_id": threat.id, "reason": f"already {current}"})
                continue
            while True:
                number += 1
                chg_id = f"CHG-{number:03d}"
                path = f"{FEEDBACK}{chg_id}.json"
                if await store.read_text(path) is None:
                    break
            planned = [item.title for item in doc.mitigations if threat.id in item.threat_ids]
            control = threat.suggested_control or "Define and implement a control that mitigates this threat."
            description = (
                f"{threat.title} ({threat.id}, {threat.stride.replace('_', ' ')}, "
                f"CVSS {threat.cvss_score if threat.cvss_score is not None else 'unassessed'}"
                f"{' ' + threat.severity if threat.severity else ''}) on {_target_name(doc, threat)}. "
                f"The system shall apply this control: {control}"
                + (f" Planned mitigations: {'; '.join(planned)}." if planned else "")
            )
            request = {
                "title": f"Security: {threat.title}"[:200],
                "description": description[:2000],
                "change": "add",
                "target": None,
                "status": "pending",
                "kind": "non_functional",
                "priority": "must" if (threat.cvss_score or 0) >= GATE_THRESHOLD else "should",
                "nfr_category": "security",
                "source": AINA_ID,
                "threat_ids": [threat.id],
                "created_at": utc_now(),
            }
            await store.write_text(path, json.dumps(request, indent=2, ensure_ascii=False))
            threat.change_request = chg_id
            created.append({"change_request": chg_id, "threat_id": threat.id, "path": store.name(path)})
    return result(
        store,
        doc.revision,
        change_requests=[item["change_request"] for item in created],
        created=created,
        skipped=skipped,
        next_step="Call unibot.se.req import_change_requests to turn them into proposed requirements"
        if created
        else "",
    )


def _report(store: ProjectStore, doc: SecDoc, card: dict[str, Any]) -> str:
    names = {item.id: item.name for item in doc.elements}
    lines = [
        f"# Threat model: {store.project_id}",
        "",
        f"Source: sec.json revision {doc.revision}. Gate verdict: **{card['verdict']}** - {card['summary']}.",
        "",
        "## Data flow diagram",
        "",
        "| Element | Name | Kind | Component kind | Boundary |",
        "| --- | --- | --- | --- | --- |",
    ]
    boundary_of = {element: item.id for item in doc.boundaries for element in item.element_ids}
    lines += [
        f"| {item.id} | {item.name} | {item.kind} | {item.component_kind} | {boundary_of.get(item.id, '-')} |"
        for item in doc.elements
    ]
    lines += ["", "| Flow | From | To | Protocol | Mode | Classification | Crosses boundary |"]
    lines.append("| --- | --- | --- | --- | --- | --- | --- |")
    lines += [
        f"| {item.id} | {names.get(item.source, item.source)} | {names.get(item.target, item.target)} | "
        f"{item.protocol or '-'} | {item.mode} | {item.data_classification} | {'yes' if item.crosses_boundary else 'no'} |"
        for item in doc.flows
    ]
    lines += ["", "## Trust boundaries", ""]
    lines += [
        f"- {item.id} {item.name} ({item.zone}): {', '.join(names.get(element, element) for element in item.element_ids)}"
        for item in doc.boundaries
    ] or ["- None"]
    lines += ["", "## Threats (by CVSS score)", "", "| Threat | STRIDE | Target | CVSS | Severity | State |"]
    lines.append("| --- | --- | --- | --- | --- | --- |")
    by_id = {item.id: item for item in doc.threats}
    for row in card["ranking"]:
        threat = by_id[row["threat_id"]]
        score = "-" if threat.cvss_score is None else f"{threat.cvss_score}"
        lines.append(
            f"| {threat.id} {threat.title} | {threat.stride} | {_target_name(doc, threat)} | {score} | "
            f"{threat.severity or 'unassessed'} | {row['state']} |"
        )
    lines += ["", "## Mitigations", "", "| Mitigation | Threats | Owner | Status | Control | Verification |"]
    lines.append("| --- | --- | --- | --- | --- | --- |")
    lines += [
        f"| {item.id} {item.title} | {', '.join(item.threat_ids)} | {item.owner} | {item.status} | "
        f"{item.control_type} | {item.verification or '-'} |"
        for item in doc.mitigations
    ]
    lines += [
        "",
        "## Gate",
        "",
        f"Coverage of High/Critical threats: {card['coverage_percent']}%"
        if card["coverage_percent"] is not None
        else "No High/Critical threats.",
    ]
    lines += ["", "### Blockers", ""] + ([f"- {item}" for item in card["blockers"]] or ["- None"])
    return "\n".join(lines) + "\n"


@mcp.tool(annotations=WRITE)
async def export_threat_model_report(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Write the threat model as Markdown to se/<project>/sec/threat-model.md: DFD elements and flows, trust
    boundaries, threats sorted by CVSS score with their state, the mitigation matrix and the gate status with its
    blockers. The user can open it in Documents."""
    store = _store(ctx, project_id)
    await store.charter()
    async with document_lock(store.project_id, THREAT_MODEL):
        await store.require_open()
        doc = await _doc(store)
        card = logic.coverage(doc)
        await store.write_text(THREAT_MODEL, _report(store, doc, card))
    return result(
        store, doc.revision, path=store.name(THREAT_MODEL), verdict=card["verdict"], source_revision=doc.revision
    )


@mcp.tool(annotations=DESTRUCTIVE)
async def delete_threat(project_id: ProjectId, threat_id: ThreatId, ctx: Context) -> dict[str, Any]:
    """Permanently delete a threat (e.g. a generated false positive). It is unlinked from its mitigations (those
    left without threats are reported) and the coverage gate is recomputed. Reports other documents (change
    requests, tests) that still reference it."""
    store = _store(ctx, project_id)
    async with _editing(store) as doc:
        threat = _find(doc.threats, threat_id, "Threat")
        doc.threats.remove(threat)
        unlinked = []
        for mitigation in doc.mitigations:
            if threat_id in mitigation.threat_ids:
                mitigation.threat_ids.remove(threat_id)
                mitigation.touch()
                unlinked.append(mitigation.id)
        orphaned = [item.id for item in doc.mitigations if not item.threat_ids]
    references = await store.references(threat_id, skip=(SEC,))
    warnings = [f"{item} mitigates no threat any more; link it again or remove it from the plan" for item in orphaned]
    warnings += [f"{path} still references {threat_id}" for path in sorted(references)]
    return result(
        store,
        doc.revision,
        threat_id=threat_id,
        deleted=_dump(threat),
        unlinked_mitigations=unlinked,
        orphaned_mitigations=orphaned,
        downstream_references=dict(sorted(references.items())),
        gate=doc.gates[GATE].model_dump(),
        warnings=warnings,
    )
