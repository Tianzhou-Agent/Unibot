"""unibot.se.code: the Code Quality Reviewer AINA's MCP server.

It writes ``se/<project>/code/code.json`` (reviewed artifacts with their source digest and metrics, redacted
findings, thresholds and the quality gate that unibot.se.rel reads) and ``code/review-report.md``. Source comes
inline (``content``), from a document (``document_path``) or from a file the user attached (``file_ref``); it is
analyzed in memory and never stored. Every analysis is deterministic (Python AST and fixed rules).
"""

from __future__ import annotations

import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated, Any

from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel, Field

from unibot_plugins.se_code import logic
from unibot_plugins.se_code.models import (
    GATE,
    SEVERITIES,
    Artifact,
    Category,
    CodeDoc,
    Finding,
    FindingStatus,
    Severity,
    StatusChange,
)
from unibot_plugins.sekit import (
    DESTRUCTIVE,
    READ,
    WRITE,
    ProjectId,
    ProjectStore,
    SeError,
    TraceLink,
    document_lock,
    make_link,
    result,
    suspect_links,
)
from unibot_plugins.sekit import artifact_id as next_id
from unibot_plugins.sekit.contracts import (
    ARCH,
    CODE,
    REQUIREMENTS,
    REVIEW_REPORT,
    ArchitectureEvidence,
    LayerRulesView,
    RequirementsDoc,
)

AINA_ID = "unibot.se.code"
VERSION = "0.1.0"
PACKAGE_DIR = Path(__file__).parent / "package"
MAX_SOURCE_BYTES = 2 * 1024 * 1024

mcp = MCPServer(AINA_ID, version=VERSION)

ArtifactId = Annotated[str, Field(pattern=r"^ART-\d{3,6}$", description="A code artifact, e.g. 'ART-001'.")]
FindingId = Annotated[str, Field(pattern=r"^FND-\d{3,6}$", description="A finding, e.g. 'FND-001'.")]
ComponentId = Annotated[str, Field(pattern=r"^CMP-\d{3,6}$", description="An architecture component, e.g. 'CMP-001'.")]
RequirementId = Annotated[str, Field(pattern=r"^REQ-\d{3,6}$", description="A requirement, e.g. 'REQ-001'.")]
SourcePath = Annotated[
    str,
    Field(pattern=r"^[A-Za-z0-9_][A-Za-z0-9_./-]{0,299}$", description="Repository path, e.g. 'src/orders/api.py'."),
]
Content = Annotated[str, Field(min_length=1, max_length=500_000, description="The exact source text.")]
DocumentPath = Annotated[
    str, Field(min_length=1, max_length=512, description="A document holding the source, e.g. 'code/orders/api.py'.")
]
FileRef = Annotated[str, Field(pattern=r"^file_[0-9a-f]{32}$", description="An attached file's file_ref.")]
ModuleName = Annotated[str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)*$", max_length=200)]
# The first fenced code block of a Markdown document, with its last line break.
_FENCE = re.compile(r"^```[A-Za-z0-9_+-]*[ \t]*\n(.*?)^```", re.S | re.M)


def _store(ctx: Context, project_id: str) -> ProjectStore:
    return ProjectStore.for_call(ctx, project_id, owner=AINA_ID)


async def _doc(store: ProjectStore) -> CodeDoc:
    found = await store.read(CODE, CodeDoc)
    return found if found is not None else CodeDoc(project_id=store.project_id)


@asynccontextmanager
async def _editing(store: ProjectStore) -> AsyncIterator[CodeDoc]:
    """Change code.json; the quality gate is recomputed with every saved change."""
    await store.charter()
    async with store.edit(CODE, CodeDoc, create=lambda: CodeDoc(project_id=store.project_id)) as doc:
        yield doc
        doc.gates[GATE] = logic.gate_signal(logic.quality_card(doc))


def _find(items: list[Any], item_id: str, label: str) -> Any:
    found = next((item for item in items if item.id == item_id), None)
    if found is None:
        raise SeError(f"{label} {item_id} does not exist")
    return found


def _dump(item: BaseModel) -> dict[str, Any]:
    return item.model_dump(mode="json", exclude_none=True)


def _safe_path(path: str) -> str:
    if ".." in path.split("/"):
        raise SeError(f"Path {path!r} is invalid: no '..' segments")
    return path


async def _source(
    store: ProjectStore, content: str | None, document_path: str | None, file_ref: str | None, path: str | None
) -> tuple[str, str]:
    """(source text, artifact path) from exactly one of content, document_path or file_ref."""
    given = [name for name, value in (("content", content), ("document_path", document_path),
                                      ("file_ref", file_ref)) if value is not None]  # fmt: skip
    if len(given) != 1:
        raise SeError("Give the source as exactly one of content, document_path or file_ref")
    if content is not None:
        if path is None:
            raise SeError("Give the artifact path (e.g. 'src/orders/api.py') with inline content")
        return content, _safe_path(path)
    if document_path is not None:
        text = await store.read_user_document(document_path)
        if text is None:
            raise SeError(f"Document {document_path!r} does not exist")
        if document_path.endswith(".md"):
            fenced = _FENCE.search(text)
            text = fenced.group(1) if fenced else text
        return text, _safe_path(path or document_path)
    passed = await store.passed_file(file_ref)  # type: ignore[arg-type]
    if passed is None:
        raise SeError(f"File {file_ref} was not passed to this call or does not exist; attach it and pass its file_ref")
    if len(passed.data) > MAX_SOURCE_BYTES:
        raise SeError(f"File {passed.name!r} is larger than {MAX_SOURCE_BYTES // (1024 * 1024)} MiB")
    try:
        text = passed.data.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise SeError(f"File {passed.name!r} is not UTF-8 text") from exc
    name = re.sub(r"[^A-Za-z0-9_./-]", "_", passed.name).lstrip("./") or "attachment"
    return text, _safe_path(path or name)


async def _arch(store: ProjectStore) -> ArchitectureEvidence | None:
    try:
        return await store.read(ARCH, ArchitectureEvidence)
    except SeError:
        return None


def _component_link(component_id: str, architecture: ArchitectureEvidence | None, warnings: list[str]) -> TraceLink:
    versions = architecture.versions() if architecture is not None else {}
    if component_id not in versions:
        warnings.append(f"{component_id} does not exist in the architecture; the link is reported as suspect")
    return make_link(component_id, stage="arch", versions=versions, relation="implements")


def _upsert(
    doc: CodeDoc,
    path: str,
    text: str | None,
    *,
    artifact: str | None = None,
    component_id: str | None = None,
    link: TraceLink | None = None,
    language: str | None = None,
    digest: str | None = None,
    lines_of_code: int | None = None,
) -> Artifact:
    """The artifact for ``path`` (or ``artifact``), created when new, with the digest and size of ``text``."""
    if artifact is not None:
        found: Artifact = _find(doc.artifacts, artifact, "Artifact")
    else:
        found = next((item for item in doc.artifacts if item.path == path), None)  # type: ignore[assignment]
    if found is None:
        found = Artifact(id=next_id("ART", doc.next_artifact), path=path,
                         language=language or ("python" if path.endswith(".py") else "other"))  # fmt: skip
        doc.next_artifact += 1
        doc.artifacts.append(found)
        changed = False
    else:
        changed = found.path != path
    found.path = path
    if language is not None and found.language != language:
        found.language, changed = language, True
    if text is not None:
        digest = logic.source_digest(text)
        found.total_lines, lines_of_code = logic.line_counts(text)
    if digest is not None and found.source_digest != digest:
        found.source_digest, changed = digest, True
    if lines_of_code is not None:
        found.lines_of_code = lines_of_code
    if component_id is not None and found.component_id != component_id:
        found.component_id, changed = component_id, True
        found.trace = [link] if link is not None else []
    if changed:
        found.touch()
    return found


def _artifact_view(artifact: Artifact) -> dict[str, Any]:
    return _dump(artifact.model_copy(update={"functions": []})) | {"functions": len(artifact.functions)}


def _finding_rows(doc: CodeDoc, ids: list[str]) -> list[dict[str, Any]]:
    wanted = set(ids)
    return [_dump(item) for item in doc.findings if item.id in wanted]


# --- Artifacts and analyses ---------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def register_artifact(
    project_id: ProjectId,
    path: SourcePath,
    ctx: Context,
    language: Annotated[str, Field(pattern=r"^[a-z][a-z0-9+#-]{0,29}$")] | None = None,
    component_id: ComponentId | None = None,
    source_digest: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")] | None = None,
    lines_of_code: Annotated[int, Field(ge=0, le=10_000_000)] | None = None,
    artifact_id: ArtifactId | None = None,
) -> dict[str, Any]:
    """Register a code module or artifact (ART-001, ...) or update one (artifact_id, else matched by path): path,
    language, the architecture component it implements (CMP-, traced with its version), the sha256 digest of the
    reviewed source and its lines of code. An artifact counts for the quality gate once it is analyzed."""
    store = _store(ctx, project_id)
    warnings: list[str] = []
    link = _component_link(component_id, await _arch(store), warnings) if component_id else None
    async with _editing(store) as doc:
        artifact = _upsert(doc, _safe_path(path), None, artifact=artifact_id, component_id=component_id, link=link,
                           language=language, digest=source_digest, lines_of_code=lines_of_code)  # fmt: skip
    if not artifact.analyses:
        warnings.append(f"{artifact.id} is not analyzed yet: the quality gate stays incomplete until it is")
    return result(
        store, doc.revision, artifact_id=artifact.id, artifact=_artifact_view(artifact),
        gate=doc.gates[GATE].model_dump(), warnings=warnings,
    )  # fmt: skip


@mcp.tool(annotations=WRITE)
async def analyze_python_complexity(
    project_id: ProjectId,
    ctx: Context,
    path: SourcePath | None = None,
    content: Content | None = None,
    document_path: DocumentPath | None = None,
    file_ref: FileRef | None = None,
    component_id: ComponentId | None = None,
    artifact_id: ArtifactId | None = None,
) -> dict[str, Any]:
    """Parse Python source with the AST (exactly one of content with its path, document_path, or file_ref of an
    attached file) and compute per function the McCabe cyclomatic complexity, max nesting depth, parameters, lines,
    Halstead volume and Maintainability Index (0-100), plus module totals. Registers the artifact with the sha256
    digest of the source (never the source) and records threshold breaches as findings (FND-); re-analysis
    closes findings no longer present. Returns the metrics and the quality gate."""
    store = _store(ctx, project_id)
    text, artifact_path = await _source(store, content, document_path, file_ref, path)
    functions, module = logic.analyze_python(text)
    warnings: list[str] = []
    link = _component_link(component_id, await _arch(store), warnings) if component_id else None
    async with _editing(store) as doc:
        artifact = _upsert(doc, artifact_path, text, artifact=artifact_id, component_id=component_id, link=link,
                           language="python")  # fmt: skip
        artifact.functions, artifact.module_metrics = functions, module
        artifact.analyses["complexity"] = artifact.source_digest or ""
        changes = logic.sync_findings(doc, artifact, "complexity", logic.metric_findings(artifact, doc.thresholds))
    return result(
        store,
        doc.revision,
        artifact_id=artifact.id,
        path=artifact.path,
        source_digest=artifact.source_digest,
        lines_of_code=artifact.lines_of_code,
        module=module.model_dump(),
        functions=[item.model_dump() for item in sorted(functions, key=lambda item: (-item.complexity, item.line))],
        findings=_finding_rows(doc, changes["created"] + changes["reopened"] + changes["unchanged"]),
        **changes,
        gate=doc.gates[GATE].model_dump(),
        warnings=warnings,
    )


class SourceFile(BaseModel):
    path: SourcePath
    content: Content | None = None
    document_path: DocumentPath | None = None
    file_ref: FileRef | None = None
    component_id: ComponentId | None = None
    module: ModuleName | None = Field(default=None, description="Dotted module name; default: derived from path.")


class ModuleMapping(BaseModel):
    module_prefix: ModuleName
    component_id: ComponentId


@mcp.tool(annotations=WRITE)
async def check_arch_layer_imports(
    project_id: ProjectId,
    sources: Annotated[list[SourceFile], Field(min_length=1, max_length=100)],
    ctx: Context,
    module_map: Annotated[list[ModuleMapping], Field(max_length=200)] | None = None,
) -> dict[str, Any]:
    """Extract the import edges of Python sources with the AST and check them against the architecture of
    unibot.se.arch: each source's component (component_id, or its registered artifact's) and module_map (module
    prefix -> CMP-) place both ends of an import; the layer rules (set by an ADR, else presentation > application >
    domain > infrastructure) forbid upward, skipping (strict) or same-layer imports. Records layer violations (high)
    and imports with no declared dependency (medium) as findings and recomputes the quality gate."""
    store = _store(ctx, project_id)
    architecture = await store.read(ARCH, ArchitectureEvidence)
    if architecture is None or not architecture.components:
        raise SeError("There is no architecture to check against; add components with unibot.se.arch add_component")
    loaded = [(item, *await _source(store, item.content, item.document_path, item.file_ref, item.path))
              for item in sources]  # fmt: skip
    components = {item.id: item for item in architecture.components}
    rules = architecture.layer_rules or LayerRulesView()
    declared = {(item.source, item.target) for item in architecture.dependencies}
    warnings: list[str] = []
    async with _editing(store) as doc:
        mapping = {item.module_prefix: item.component_id for item in module_map or []}
        for artifact in doc.artifacts:
            if artifact.component_id and artifact.path.endswith(".py"):
                mapping.setdefault(logic.module_name(artifact.path), artifact.component_id)
        placed = []
        for item, text, path in loaded:
            existing = next((other for other in doc.artifacts if other.path == path), None)
            component = item.component_id or (existing.component_id if existing else None)
            link = _component_link(item.component_id, architecture, warnings) if item.component_id else None
            artifact = _upsert(doc, path, text, component_id=item.component_id, link=link, language="python")
            module = item.module or logic.module_name(path)
            if component is not None:
                mapping[module] = component
            placed.append((artifact, text, module, component))
        unknown = sorted({value for value in mapping.values() if value not in components})
        warnings += [f"{item} is not a component of the architecture" for item in unknown]
        report: dict[str, Any] = {"checked_edges": 0, "external_imports": 0, "violations": [], "undeclared": [],
                                  "unlayered_components": set()}  # fmt: skip
        changes: dict[str, list[str]] = {"created": [], "reopened": [], "auto_fixed": [], "unchanged": []}
        for artifact, text, module, component in placed:
            if component is None:
                warnings.append(f"{artifact.path} has no component: give component_id or register it with one")
                continue
            edges = [(artifact.path, line, component, imported)
                     for line, imported in logic.import_edges(text, module, is_package=artifact.path.endswith("__init__.py"))]  # fmt: skip
            checked = logic.check_imports(edges, mapping, components, rules, declared)
            for key in ("checked_edges", "external_imports"):
                report[key] += checked[key]
            report["violations"] += checked["violations"]
            report["undeclared"] += checked["undeclared"]
            report["unlayered_components"] |= set(checked["unlayered_components"])
            candidates = [
                {"rule_id": "LAYER-001", "category": "layer_violation", "severity": "high", "line": row["line"],
                 "fingerprint": f"LAYER-001:{artifact.path}:{row['imported']}",
                 "message": f"{row['rule'].replace('_', ' ')}: {row['source_component']} ({row['source_layer']}) "
                            f"imports {row['imported']} of {row['target_component']} ({row['target_layer']})"}
                for row in checked["violations"]
            ]  # fmt: skip
            candidates += [
                {"rule_id": "ARCH-001", "category": "undeclared_dependency", "severity": "medium", "line": row["line"],
                 "fingerprint": f"ARCH-001:{artifact.path}:{row['imported']}",
                 "message": f"{row['source_component']} imports {row['imported']} of {row['target_component']} but "
                            "the architecture declares no such dependency"}
                for row in checked["undeclared"]
            ]  # fmt: skip
            artifact.analyses["layers"] = artifact.source_digest or ""
            for key, ids in logic.sync_findings(doc, artifact, "layers", candidates).items():
                changes[key] += ids
    return result(
        store,
        doc.revision,
        layer_rules=rules.model_dump(exclude_none=True),
        layer_rules_source="configured" if architecture.layer_rules is not None else "default",
        artifact_ids=[artifact.id for artifact, *_ in placed],
        module_map=dict(sorted(mapping.items())),
        checked_edges=report["checked_edges"],
        external_imports=report["external_imports"],
        violations=report["violations"],
        undeclared_dependencies=report["undeclared"],
        unlayered_components=sorted(report["unlayered_components"]),
        conforms=not report["violations"],
        **changes,
        gate=doc.gates[GATE].model_dump(),
        warnings=sorted(set(warnings)),
    )


@mcp.tool(annotations=WRITE)
async def scan_secrets(
    project_id: ProjectId,
    ctx: Context,
    path: SourcePath | None = None,
    content: Content | None = None,
    document_path: DocumentPath | None = None,
    file_ref: FileRef | None = None,
    component_id: ComponentId | None = None,
    artifact_id: ArtifactId | None = None,
) -> dict[str, Any]:
    """Scan source (exactly one of content with its path, document_path, or file_ref) for hard-coded secrets with
    deterministic rules: AWS access keys, GitHub, GitLab and Slack tokens, private key blocks, database URLs with
    credentials, password/token/api key assignments and high-entropy literals (Shannon entropy). Every match is
    redacted (e.g. AKIA****) before it is returned or saved as a critical finding; raw values are never stored.
    Re-scanning closes findings no longer present. Recomputes the quality gate."""
    store = _store(ctx, project_id)
    text, artifact_path = await _source(store, content, document_path, file_ref, path)
    found = logic.scan_secrets(text)
    warnings: list[str] = []
    link = _component_link(component_id, await _arch(store), warnings) if component_id else None
    async with _editing(store) as doc:
        artifact = _upsert(doc, artifact_path, text, artifact=artifact_id, component_id=component_id, link=link)
        candidates = [
            {"rule_id": row["rule_id"], "category": "secret", "severity": "critical", "line": row["line"],
             "fingerprint": f"{row['rule_id']}:{artifact.path}:{row['line']}:{row['column']}",
             "message": f"{row['title']} hard-coded at line {row['line']}: {row['excerpt']}"}
            for row in found
        ]  # fmt: skip
        artifact.analyses["secrets"] = artifact.source_digest or ""
        changes = logic.sync_findings(doc, artifact, "secrets", candidates)
    return result(
        store,
        doc.revision,
        artifact_id=artifact.id,
        path=artifact.path,
        source_digest=artifact.source_digest,
        secrets=found,
        findings=_finding_rows(doc, changes["created"] + changes["reopened"] + changes["unchanged"]),
        **changes,
        gate=doc.gates[GATE].model_dump(),
        warnings=warnings,
        next_step="Remove each secret from the source, rotate it, load it from a secret store, then re-scan"
        if found
        else "",
    )


@mcp.tool(annotations=WRITE)
async def scan_tech_debt(
    project_id: ProjectId,
    ctx: Context,
    path: SourcePath | None = None,
    content: Content | None = None,
    document_path: DocumentPath | None = None,
    file_ref: FileRef | None = None,
    artifact_id: ArtifactId | None = None,
    max_line_length: Annotated[int, Field(ge=40, le=1000)] = 120,
    max_file_lines: Annotated[int, Field(ge=50, le=100_000)] = 1000,
) -> dict[str, Any]:
    """Scan source (exactly one of content with its path, document_path, or file_ref) for technical debt: TODO,
    FIXME, HACK and XXX markers, noqa and type: ignore suppressions, bare or broad except clauses (Python AST),
    lines longer than max_line_length and files longer than max_file_lines. Records categorized findings; re-scanning
    closes those no longer present. Recomputes the quality gate."""
    store = _store(ctx, project_id)
    text, artifact_path = await _source(store, content, document_path, file_ref, path)
    async with _editing(store) as doc:
        artifact = _upsert(doc, artifact_path, text, artifact=artifact_id)
        found = logic.scan_tech_debt(text, max_line_length=max_line_length, max_file_lines=max_file_lines,
                                     python=artifact.path.endswith(".py") or artifact.language == "python")  # fmt: skip
        candidates = [{**row, "fingerprint": f"{row['rule_id']}:{artifact.path}:{row.pop('key')}"} for row in found]
        artifact.analyses["tech_debt"] = artifact.source_digest or ""
        changes = logic.sync_findings(doc, artifact, "tech_debt", candidates)
    by_rule: dict[str, int] = {}
    for row in candidates:
        by_rule[row["rule_id"]] = by_rule.get(row["rule_id"], 0) + 1
    return result(
        store,
        doc.revision,
        artifact_id=artifact.id,
        path=artifact.path,
        source_digest=artifact.source_digest,
        by_rule=dict(sorted(by_rule.items())),
        findings=_finding_rows(doc, changes["created"] + changes["reopened"] + changes["unchanged"]),
        **changes,
        gate=doc.gates[GATE].model_dump(),
    )


# --- Findings -----------------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def add_review_finding(
    project_id: ProjectId,
    message: Annotated[str, Field(min_length=1, max_length=2000)],
    severity: Severity,
    category: Category,
    ctx: Context,
    artifact_id: ArtifactId | None = None,
    path: SourcePath | None = None,
    line: Annotated[int, Field(ge=1, le=10_000_000)] | None = None,
    requirement_id: RequirementId | None = None,
    component_id: ComponentId | None = None,
) -> dict[str, Any]:
    """Add a code review finding (FND-001, ...) by hand: the artifact (artifact_id, or path to register it), line,
    category, severity (critical, high, medium, low, info), message and an optional trace link to the requirement
    (REQ-) or component (CMP-) it concerns. Secret-like text in the message is redacted. Recomputes the gate."""
    store = _store(ctx, project_id)
    if artifact_id is None and path is None:
        raise SeError("Give the artifact_id or the path of the code the finding is about")
    warnings: list[str] = []
    trace: list[TraceLink] = []
    if requirement_id is not None:
        requirements = None
        try:
            requirements = await store.read(REQUIREMENTS, RequirementsDoc)
        except SeError:
            pass
        versions = requirements.versions() if requirements is not None else {}
        if requirement_id not in versions:
            warnings.append(f"{requirement_id} does not exist in {store.name(REQUIREMENTS)}")
        trace.append(make_link(requirement_id, stage="req", versions=versions, relation="concerns"))
    if component_id is not None:
        trace.append(_component_link(component_id, await _arch(store), warnings))
    redacted = logic.scrub(message)
    if redacted != message:
        warnings.append("Secret-like text in the message was redacted")
    async with _editing(store) as doc:
        if artifact_id is not None:
            artifact: Artifact = _find(doc.artifacts, artifact_id, "Artifact")
        else:
            artifact = _upsert(doc, _safe_path(path or ""), None)
        finding = Finding.model_validate(
            {"id": next_id("FND", doc.next_finding), "artifact_id": artifact.id, "path": artifact.path, "line": line,
             "category": category, "rule_id": "REVIEW", "severity": severity, "message": redacted, "trace": trace}
        )  # fmt: skip
        doc.next_finding += 1
        doc.findings.append(finding)
    return result(
        store, doc.revision, finding_id=finding.id, finding=_dump(finding), gate=doc.gates[GATE].model_dump(),
        warnings=warnings,
    )  # fmt: skip


@mcp.tool(annotations=WRITE)
async def resolve_finding(
    project_id: ProjectId,
    finding_id: FindingId,
    status: FindingStatus,
    ctx: Context,
    rationale: Annotated[str, Field(max_length=1000, description="Why; required for wont_fix and false_positive.")]
    | None = None,
) -> dict[str, Any]:
    """Change a finding's status: open -> fixed (the code was changed; re-analysis confirms it), wont_fix or
    false_positive (both need a rationale naming who decided), or back to open. The change is kept in the finding's
    history and the quality gate is recomputed."""
    store = _store(ctx, project_id)
    if status in ("wont_fix", "false_positive") and not (rationale or "").strip():
        raise SeError(f"{status} needs a rationale: why the finding is accepted and who decided")
    async with _editing(store) as doc:
        finding: Finding = _find(doc.findings, finding_id, "Finding")
        if finding.status == status:
            raise SeError(f"{finding_id} is already {status}")
        note = logic.scrub(rationale.strip()) if rationale else f"Marked {status}"
        finding.history.append(StatusChange(from_status=finding.status, to_status=status, note=note))
        finding.status = status
        finding.rationale = note if status in ("wont_fix", "false_positive") else finding.rationale
        finding.touch()
    return result(store, doc.revision, finding_id=finding_id, finding=_dump(finding), gate=doc.gates[GATE].model_dump())


@mcp.tool(annotations=WRITE)
async def set_quality_thresholds(
    project_id: ProjectId,
    ctx: Context,
    max_complexity: Annotated[int, Field(ge=1, le=100)] | None = None,
    max_nesting: Annotated[int, Field(ge=1, le=20)] | None = None,
    min_maintainability: Annotated[float, Field(ge=0, le=100)] | None = None,
    max_high_findings: Annotated[int, Field(ge=0, le=1000)] | None = None,
    fail_on_secrets: bool | None = None,
    fail_on_layer_violations: bool | None = None,
) -> dict[str, Any]:
    """Configure the quality gate thresholds (only the ones given change): max cyclomatic complexity per function
    (default 10), max nesting depth (4), min module Maintainability Index (20), max open high findings (0), and
    whether open secrets and layer violations fail the gate (both true). Threshold findings of analyzed artifacts
    are re-derived from their stored metrics and the gate is recomputed."""
    store = _store(ctx, project_id)
    given = {
        "max_complexity": max_complexity,
        "max_nesting": max_nesting,
        "min_maintainability": min_maintainability,
        "max_high_findings": max_high_findings,
        "fail_on_secrets": fail_on_secrets,
        "fail_on_layer_violations": fail_on_layer_violations,
    }
    changes: dict[str, list[str]] = {"created": [], "reopened": [], "auto_fixed": [], "unchanged": []}
    async with _editing(store) as doc:
        before = doc.thresholds.model_dump()
        doc.thresholds = doc.thresholds.model_copy(
            update={key: value for key, value in given.items() if value is not None}
        )
        for artifact in doc.artifacts:
            if "complexity" in artifact.analyses:
                for key, ids in logic.sync_findings(doc, artifact, "complexity",
                                                    logic.metric_findings(artifact, doc.thresholds)).items():  # fmt: skip
                    changes[key] += ids
    after = doc.thresholds.model_dump()
    return result(
        store,
        doc.revision,
        thresholds=after,
        changed={key: {"from": before[key], "to": after[key]} for key in after if before[key] != after[key]},
        **changes,
        gate=doc.gates[GATE].model_dump(),
    )


@mcp.tool(annotations=READ)
async def evaluate_quality_gate(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """The code quality gate that unibot.se.rel reads as code.quality_gate: incomplete while no artifact is analyzed
    (or registered artifacts are not); fail on any open hard-coded secret or critical finding, open layer violations
    (when enabled), complexity, nesting or Maintainability Index threshold breaches, or more open high findings than
    allowed; pass otherwise. Returns blockers, thresholds and finding counts."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    card = logic.quality_card(doc)
    return result(store, doc.revision, **card, published_gate=_dump(doc.gates[GATE]) if GATE in doc.gates else None)


@mcp.tool(annotations=READ)
async def list_findings(
    project_id: ProjectId,
    ctx: Context,
    severity: Severity | None = None,
    status: FindingStatus | None = None,
    category: Category | None = None,
    artifact_id: ArtifactId | None = None,
) -> dict[str, Any]:
    """List findings (filtered by severity, status, category or artifact), most severe first, and the artifacts
    with their digest and module metrics. Also lists suspect links: artifacts and findings whose component or
    requirement changed or disappeared since they were linked."""
    store = _store(ctx, project_id)
    doc = await _doc(store)
    order = {level: index for index, level in enumerate(SEVERITIES)}
    rows = [
        _dump(item)
        for item in sorted(doc.findings, key=lambda item: (order[item.severity], item.id))
        if (severity is None or item.severity == severity)
        and (status is None or item.status == status)
        and (category is None or item.category == category)
        and (artifact_id is None or item.artifact_id == artifact_id)
    ]
    architecture = await _arch(store)
    try:
        requirements = await store.read(REQUIREMENTS, RequirementsDoc)
    except SeError:
        requirements = None
    versions = {
        **(architecture.versions() if architecture is not None else {}),
        **(requirements.versions() if requirements is not None else {}),
    }
    suspects = [s.model_dump() for item in doc.artifacts for s in suspect_links(item.id, item.trace, versions)]
    suspects += [s.model_dump() for item in doc.findings for s in suspect_links(item.id, item.trace, versions)]
    return result(
        store,
        doc.revision,
        finding_ids=[row["id"] for row in rows],
        findings=rows,
        artifacts=[_artifact_view(item) for item in doc.artifacts],
        suspect_links=suspects,
    )


def _report(store: ProjectStore, doc: CodeDoc, card: dict[str, Any]) -> str:
    lines = [
        f"# Code review: {store.project_id}",
        "",
        f"Source: code.json revision {doc.revision}. Quality gate: **{card['verdict']}** - {card['summary']}.",
        "",
        "## Thresholds",
        "",
        *(f"- {key}: {value}" for key, value in card["thresholds"].items()),
        "",
        "## Artifacts",
        "",
        "| Artifact | Path | Component | LOC | Max CC | Max nesting | MI | Analyses | Digest |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for item in doc.artifacts:
        module = item.module_metrics
        lines.append(
            f"| {item.id} | {item.path} | {item.component_id or '-'} | {item.lines_of_code if item.lines_of_code is not None else '-'} | "
            f"{module.max_complexity if module else '-'} | {module.max_nesting if module else '-'} | "
            f"{module.maintainability_index if module else '-'} | {', '.join(sorted(item.analyses)) or '-'} | "
            f"{(item.source_digest or '-')[:19]} |"
        )
    order = {level: index for index, level in enumerate(SEVERITIES)}
    lines += ["", "## Findings", "", "| Finding | Severity | Status | Category | Location | Message |"]
    lines.append("| --- | --- | --- | --- | --- | --- |")
    for finding in sorted(doc.findings, key=lambda item: (item.status != "open", order[item.severity], item.id)):
        where = f"{finding.path}:{finding.line}" if finding.line else finding.path
        lines.append(
            f"| {finding.id} | {finding.severity} | {finding.status} | {finding.category} | {where} | {finding.message.replace('|', '/')} |"
        )
    lines += ["", "## Gate blockers", ""] + ([f"- {item}" for item in card["blockers"]] or ["- None"])
    return logic.scrub("\n".join(lines) + "\n")


@mcp.tool(annotations=WRITE)
async def export_review_report(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """Write the code review and quality gate report as Markdown to se/<project>/code/review-report.md: thresholds,
    artifacts with digests and metrics, findings by status and severity, and the gate blockers. The report is
    redacted like the findings: it never contains source code or secret values."""
    store = _store(ctx, project_id)
    await store.charter()
    async with document_lock(store.project_id, REVIEW_REPORT):
        await store.require_open()
        doc = await _doc(store)
        card = logic.quality_card(doc)
        await store.write_text(REVIEW_REPORT, _report(store, doc, card))
    return result(store, doc.revision, path=store.name(REVIEW_REPORT), verdict=card["verdict"])


@mcp.tool(annotations=DESTRUCTIVE)
async def delete_finding(project_id: ProjectId, finding_id: FindingId, ctx: Context) -> dict[str, Any]:
    """Permanently delete a finding (e.g. one recorded by mistake) and recompute the quality gate. Prefer
    resolve_finding (false_positive with a rationale) to keep the review history. Reports other documents that
    still reference it."""
    store = _store(ctx, project_id)
    async with _editing(store) as doc:
        finding = _find(doc.findings, finding_id, "Finding")
        doc.findings.remove(finding)
    references = await store.references(finding_id, skip=(CODE,))
    return result(
        store,
        doc.revision,
        finding_id=finding_id,
        deleted=_dump(finding),
        downstream_references=dict(sorted(references.items())),
        gate=doc.gates[GATE].model_dump(),
        warnings=[f"{path} still references {finding_id}" for path in sorted(references)],
    )
