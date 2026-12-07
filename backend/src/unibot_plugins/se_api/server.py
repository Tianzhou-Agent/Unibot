"""unibot.se.api: the API Contract Designer AINA's MCP server.

It writes OpenAPI 3.1.0 contracts as ``se/<project>/api/specs/<name>.json`` and their immutable version snapshots as
``se/<project>/api/snapshots/<name>@<version>.json``. It reads the requirements of unibot.se.req, the DFX items of
unibot.se.dfx and the components of unibot.se.arch for trace links. Every analysis is deterministic.
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from pydantic import BaseModel, ConfigDict, Field

from unibot_plugins.se_api import logic
from unibot_plugins.se_api.models import ApiSnapshot, ApiSpecDoc
from unibot_plugins.sekit import (
    DESTRUCTIVE,
    READ,
    SEGMENT_PATTERN,
    WRITE,
    ProjectId,
    ProjectStore,
    SeError,
    TraceLink,
    make_link,
    result,
    safe_segment,
    suspect_links,
)
from unibot_plugins.sekit.contracts import (
    API_SNAPSHOTS,
    API_SPECS,
    ARCH,
    HTTP_METHODS,
    DFX,
    REQUIREMENTS,
    ArchitectureEvidence,
    DfxEvidence,
    RequirementsDoc,
    api_operations,
    api_spec_path,
    endpoint_key,
    endpoint_ref,
    is_public,
    operation_security,
)

AINA_ID = "unibot.se.api"
VERSION = "0.1.0"
PACKAGE_DIR = Path(__file__).parent / "package"

mcp = MCPServer(AINA_ID, version=VERSION)

SpecName = Annotated[str, Field(pattern=SEGMENT_PATTERN, description="The spec name (slug), e.g. 'orders'.")]
SemVer = Annotated[str, Field(pattern=logic.SEMVER_PATTERN, description="Semantic version, e.g. '1.0.0'.")]
Method = Literal["get", "put", "post", "delete", "options", "head", "patch"]
ApiPath = Annotated[
    str, Field(pattern=r"^/[A-Za-z0-9._~{}/-]{0,199}$", description="Path template, e.g. '/orders/{orderId}'.")
]
ComponentId = Annotated[str, Field(pattern=r"^CMP-\d{3,6}$", description="An architecture component, e.g. 'CMP-001'.")]
RequirementId = Annotated[str, Field(pattern=r"^REQ-\d{3,6}$", description="A requirement, e.g. 'REQ-001'.")]
DfxId = Annotated[str, Field(pattern=r"^DFX-\d{3,6}$", description="A DFX requirement, e.g. 'DFX-001'.")]
SchemaName = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,63}$", description="e.g. 'Order'.")]
JsonSchema = Annotated[dict[str, Any], Field(description="A JSON Schema 2020-12 object (OpenAPI 3.1 dialect).")]
_SPEC_FILE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,63}\.json$")
_SNAPSHOT_FILE = re.compile(r"^([a-z0-9][a-z0-9._-]{0,63})@([a-z0-9][a-z0-9._-]{0,63})\.json$")


def _store(ctx: Context, project_id: str) -> ProjectStore:
    return ProjectStore.for_call(ctx, project_id, owner=AINA_ID)


def _spec_path(spec_name: str) -> str:
    return api_spec_path(safe_segment(spec_name, label="spec_name"))


def _snapshot_path(spec_name: str, version: str) -> str:
    return f"{API_SNAPSHOTS}{safe_segment(spec_name, label='spec_name')}@{safe_segment(version, label='version')}.json"


def _missing(spec_name: str) -> str:
    return f"API spec {spec_name!r} does not exist; create it with init_api_spec"


async def _spec(store: ProjectStore, spec_name: str) -> ApiSpecDoc:
    return await store.require(_spec_path(spec_name), ApiSpecDoc, missing=_missing(spec_name))


def _editing(store: ProjectStore, spec_name: str) -> Any:
    return store.edit(_spec_path(spec_name), ApiSpecDoc, missing=_missing(spec_name))


async def _specs(store: ProjectStore, spec_name: str | None = None) -> list[ApiSpecDoc]:
    if spec_name is not None:
        return [await _spec(store, spec_name)]
    found = []
    for path in await store.list_paths(API_SPECS):
        if _SPEC_FILE.fullmatch(path.removeprefix(API_SPECS)):
            spec = await store.read(path, ApiSpecDoc)
            if spec is not None:
                found.append(spec)
    return sorted(found, key=lambda spec: spec.name)


async def _snapshot_versions(store: ProjectStore) -> dict[str, list[str]]:
    """Frozen versions by spec name, oldest first."""
    versions: dict[str, list[str]] = {}
    for path in await store.list_paths(API_SNAPSHOTS):
        match = _SNAPSHOT_FILE.fullmatch(path.removeprefix(API_SNAPSHOTS))
        if match is not None:
            versions.setdefault(match[1], []).append(match[2])
    for name, items in versions.items():
        valid = [item for item in items if re.fullmatch(logic.SEMVER_PATTERN, item)]
        versions[name] = sorted(valid, key=logic.version_key)
    return versions


async def _snapshot(store: ProjectStore, spec_name: str, version: str) -> ApiSnapshot:
    return await store.require(
        _snapshot_path(spec_name, version),
        ApiSnapshot,
        missing=f"Snapshot {spec_name}@{version} does not exist; freeze it with snapshot_api_version",
    )


async def _versions(store: ProjectStore) -> tuple[RequirementsDoc | None, dict[str, int]]:
    """The requirements and the current versions of every requirement and DFX item."""
    requirements = await store.read(REQUIREMENTS, RequirementsDoc)
    versions = requirements.versions() if requirements is not None else {}
    try:
        dfx = await store.read(DFX, DfxEvidence)
    except SeError:
        dfx = None
    return requirements, {**versions, **(dfx.versions() if dfx is not None else {})}


def _operation(spec: ApiSpecDoc, method: str, path: str) -> dict[str, Any]:
    operation = (spec.openapi.get("paths") or {}).get(path, {}).get(method)
    if not isinstance(operation, dict):
        raise SeError(f"{endpoint_key(method, path)} does not exist in spec {spec.name!r}")
    return operation


def _schema(schema_ref: str | None, json_schema: dict[str, Any] | None, label: str) -> dict[str, Any] | None:
    if schema_ref is not None and json_schema is not None:
        raise SeError(f"{label}: give schema_ref or json_schema, not both")
    if schema_ref is not None:
        return {"$ref": f"#/components/schemas/{schema_ref}"}
    if json_schema is not None:
        problem = logic.check_schema(json_schema)
        if problem is not None:
            raise SeError(f"{label}: invalid JSON Schema ({problem})")
        return dict(json_schema)
    return None


def _endpoint_rows(spec: ApiSpecDoc) -> list[dict[str, Any]]:
    rows = []
    for method, path, operation in api_operations(spec.openapi):
        rows.append(
            {
                "spec": spec.name,
                "endpoint": endpoint_key(method, path),
                "method": method.upper(),
                "path": path,
                "operation_id": operation.get("operationId"),
                "summary": operation.get("summary", ""),
                "tags": operation.get("tags", []),
                "public": is_public(spec.openapi, operation),
                "security": operation_security(spec.openapi, operation),
                "x_trace": operation.get("x-trace", []),
                "deprecated": operation.get("deprecated") is True,
                "sunset": operation.get("x-sunset"),
                "replacement": operation.get("x-replacement"),
            }
        )
    return rows


def _suspects(spec: ApiSpecDoc, versions: dict[str, int]) -> list[dict[str, Any]]:
    return [
        suspect.model_dump()
        for key, links in sorted(spec.trace.items())
        for suspect in suspect_links(endpoint_ref(spec.name, *key.split(" ", 1)), links, versions)
    ]


# --- Specs --------------------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def init_api_spec(
    project_id: ProjectId,
    spec_name: SpecName,
    title: Annotated[str, Field(min_length=1, max_length=200)],
    version: SemVer,
    ctx: Context,
    description: Annotated[str, Field(max_length=2000)] = "",
    servers: Annotated[
        list[Annotated[str, Field(pattern=r"^(https?://\S+|/\S*)$", max_length=300)]], Field(max_length=10)
    ]
    | None = None,
    auth: Literal["bearer", "api_key", "oauth2", "none"] = "bearer",
    component_id: ComponentId | None = None,
) -> dict[str, Any]:
    """Create an OpenAPI 3.1.0 contract as se/<project>/api/specs/<spec_name>.json: title, version, servers (base
    path like '/api/v1' or URLs; default '/'), the default security scheme (bearer JWT, API key header, OAuth2
    client credentials, or none) and the component it belongs to (CMP- of unibot.se.arch, traced with its
    version). Fails if the spec exists."""
    store = _store(ctx, project_id)
    await store.charter()
    path = _spec_path(spec_name)
    warnings: list[str] = []
    component_trace: list[TraceLink] = []
    if component_id is not None:
        architecture = await store.read(ARCH, ArchitectureEvidence)
        versions = architecture.versions() if architecture is not None else {}
        if component_id not in versions:
            warnings.append(f"{component_id} does not exist in {store.name(ARCH)}; the link is reported as suspect")
        component_trace = [make_link(component_id, stage="arch", versions=versions, relation="specifies")]
    created = ApiSpecDoc(
        project_id=project_id,
        name=spec_name,
        component_id=component_id,
        component_trace=component_trace,
        openapi=logic.new_openapi(
            title=title, version=version, description=description, servers=list(servers or ["/"]), auth=auth
        ),
    )
    async with store.edit(path, ApiSpecDoc, create=lambda: created) as spec:
        if spec.revision > 0:
            raise SeError(f"API spec {spec_name!r} already exists; change it with add_endpoint and define_schema")
    return result(
        store, spec.revision, spec_name=spec_name, path=store.name(path), openapi=spec.openapi, warnings=warnings
    )


class ParameterInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=100)
    location: Literal["path", "query", "header", "cookie"]
    required: bool = False
    description: str = Field(default="", max_length=500)
    json_schema: dict[str, Any] = Field(default_factory=lambda: {"type": "string"})
    example: Any = None


class _ContentInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    schema_ref: SchemaName | None = Field(default=None, description="A components.schemas name.")
    json_schema: dict[str, Any] | None = Field(default=None, description="An inline JSON Schema.")
    content_type: str = Field(default="application/json", pattern=r"^[a-z]+/[A-Za-z0-9.+-]+$")
    example: Any = None


class BodyInput(_ContentInput):
    required: bool = True
    description: str = Field(default="", max_length=500)


class ResponseInput(_ContentInput):
    status: str = Field(pattern=r"^([1-5]\d\d|[1-5]XX|default)$", description="e.g. '200', '404', '4XX', 'default'.")
    description: str = Field(min_length=1, max_length=500)


def _content(body: _ContentInput, label: str) -> dict[str, Any] | None:
    schema = _schema(body.schema_ref, body.json_schema, label)
    if schema is None and body.example is None:
        return None
    media: dict[str, Any] = {}
    if schema is not None:
        media["schema"] = schema
    if body.example is not None:
        media["example"] = body.example
    return {body.content_type: media}


@mcp.tool(annotations=WRITE)
async def add_endpoint(
    project_id: ProjectId,
    spec_name: SpecName,
    method: Method,
    path: ApiPath,
    operation_id: Annotated[str, Field(pattern=r"^[a-z][A-Za-z0-9]{0,79}$", description="lowerCamelCase id.")],
    summary: Annotated[str, Field(min_length=1, max_length=200)],
    responses: Annotated[list[ResponseInput], Field(min_length=1, max_length=30)],
    ctx: Context,
    description: Annotated[str, Field(max_length=2000)] = "",
    tags: Annotated[list[Annotated[str, Field(min_length=1, max_length=50)]], Field(max_length=10)] | None = None,
    parameters: Annotated[list[ParameterInput], Field(max_length=30)] | None = None,
    request_body: BodyInput | None = None,
    public: Annotated[bool, Field(description="True: no authentication (security: []).")] = False,
    requirement_ids: Annotated[list[RequirementId], Field(max_length=20)] | None = None,
    dfx_ids: Annotated[list[DfxId], Field(max_length=20)] | None = None,
) -> dict[str, Any]:
    """Add or replace one operation (method + path) of a spec: operationId, summary, tags, parameters (path, query,
    header, cookie), request body and responses (schema_ref to a components schema, or an inline json_schema,
    with an optional example), public (no authentication) or the spec's default security, and x-trace links to
    requirements (REQ-) and DFX items (DFX-), recorded with their versions. Returns the operation's lint findings."""
    store = _store(ctx, project_id)
    key = endpoint_key(method, path)
    _, versions = await _versions(store)
    warnings = [
        f"{item} does not exist in {store.name(DFX if item.startswith('DFX-') else REQUIREMENTS)}"
        for item in dict.fromkeys([*(requirement_ids or []), *(dfx_ids or [])])
        if item not in versions
    ]
    trace_ids = list(dict.fromkeys([*(requirement_ids or []), *(dfx_ids or [])]))
    operation: dict[str, Any] = {"operationId": operation_id, "summary": summary}
    if description:
        operation["description"] = description
    if tags:
        operation["tags"] = list(dict.fromkeys(tags))
    built_parameters = []
    for item in parameters or []:
        schema = _schema(None, item.json_schema, f"parameter {item.name}")
        parameter: dict[str, Any] = {
            "name": item.name,
            "in": item.location,
            "required": item.required or item.location == "path",
        }
        if item.description:
            parameter["description"] = item.description
        parameter["schema"] = schema
        if item.example is not None:
            parameter["example"] = item.example
        built_parameters.append(parameter)
    if built_parameters:
        operation["parameters"] = built_parameters
    if request_body is not None:
        content = _content(request_body, "request_body")
        if content is None:
            raise SeError("request_body needs a schema_ref, json_schema or example")
        body: dict[str, Any] = {"required": request_body.required, "content": content}
        if request_body.description:
            body["description"] = request_body.description
        operation["requestBody"] = body
    built_responses: dict[str, Any] = {}
    for response in responses:
        if response.status in built_responses:
            raise SeError(f"Response {response.status} is given twice")
        entry: dict[str, Any] = {"description": response.description}
        content = _content(response, f"response {response.status}")
        if content is not None:
            entry["content"] = content
        built_responses[response.status] = entry
    operation["responses"] = built_responses
    if public:
        operation["security"] = []
    if trace_ids:
        operation["x-trace"] = trace_ids
    async with _editing(store, spec_name) as spec:
        paths = spec.openapi.setdefault("paths", {})
        for other_method, other_path, other in api_operations(spec.openapi):
            if other.get("operationId") == operation_id and (other_method, other_path) != (method, path):
                raise SeError(
                    f"operationId {operation_id!r} is already used by {endpoint_key(other_method, other_path)}"
                )
        previous = paths.get(path, {}).get(method)
        if isinstance(previous, dict):
            operation.update(
                {name: previous[name] for name in ("deprecated", "x-sunset", "x-replacement") if name in previous}
            )
        paths.setdefault(path, {})[method] = operation
        links = [
            make_link(
                item, stage="dfx" if item.startswith("DFX-") else "req", versions=versions, relation="specified_by"
            )
            for item in trace_ids
        ]
        if links:
            spec.trace[key] = links
        else:
            spec.trace.pop(key, None)
    # The operation's own findings and those of its path (naming rules have no endpoint).
    path_location = logic.pointer("paths", path)
    findings = [
        item
        for item in logic.lint(spec.openapi)
        if item.get("endpoint") == key or (item["location"] == path_location and "endpoint" not in item)
    ]
    return result(
        store,
        spec.revision,
        spec_name=spec_name,
        endpoint=key,
        replaced=isinstance(previous, dict),
        operation=operation,
        findings=findings,
        warnings=warnings,
    )


@mcp.tool(annotations=WRITE)
async def define_schema(
    project_id: ProjectId,
    spec_name: SpecName,
    name: SchemaName,
    json_schema: JsonSchema,
    ctx: Context,
    description: Annotated[str, Field(max_length=1000)] = "",
    example: Annotated[Any, Field(description="An example instance; it is validated against the schema.")] = None,
) -> dict[str, Any]:
    """Add or replace a reusable schema under components.schemas.<name> (JSON Schema 2020-12: type, properties,
    required, enum, formats, $ref '#/components/schemas/Other'), with a description and an example. An example
    that does not match the schema is saved and reported as a warning with its exact JSON path errors."""
    store = _store(ctx, project_id)
    schema = _schema(None, json_schema, f"schema {name}") or {}
    if description:
        schema["description"] = description
    if example is not None:
        schema["examples"] = [example]
    async with _editing(store, spec_name) as spec:
        schemas = spec.openapi.setdefault("components", {}).setdefault("schemas", {})
        replaced = name in schemas
        schemas[name] = schema
    warnings = []
    if example is not None:
        try:
            errors = logic.validate_value(spec.openapi, logic.pointer("components", "schemas", name), example)
        except Exception as exc:  # noqa: BLE001 - e.g. a $ref to a schema that is not defined yet
            errors = [{"path": "$", "message": f"not checked: {exc}", "keyword": "schema"}]
        warnings = [f"example {error['path']}: {error['message']}" for error in errors]
    return result(
        store, spec.revision, spec_name=spec_name, schema_name=name, replaced=replaced, schema=schema, warnings=warnings
    )


@mcp.tool(annotations=READ)
async def list_endpoints(
    project_id: ProjectId,
    ctx: Context,
    spec_name: SpecName | None = None,
    tag: Annotated[str, Field(max_length=50)] | None = None,
    deprecated: bool | None = None,
) -> dict[str, Any]:
    """List the operations of one spec (or of every spec in the project): method, path, operationId, summary,
    tags, public or the security in force, x-trace ids and deprecation (sunset, replacement). Reports suspect
    links: traced requirements or DFX items that changed or disappeared since the operation was written."""
    store = _store(ctx, project_id)
    specs = await _specs(store, spec_name)
    _, versions = await _versions(store)
    rows = [
        row
        for spec in specs
        for row in _endpoint_rows(spec)
        if (tag is None or tag in row["tags"]) and (deprecated is None or row["deprecated"] == deprecated)
    ]
    return result(
        store,
        max((spec.revision for spec in specs), default=0),
        endpoints=[f"{row['spec']}:{row['endpoint']}" for row in rows],
        operations=rows,
        suspect_links=[suspect for spec in specs for suspect in _suspects(spec, versions)],
    )


@mcp.tool(annotations=READ)
async def lint_api_spec(
    project_id: ProjectId,
    spec_name: SpecName,
    ctx: Context,
    severity: Literal["error", "warning", "info"] | None = None,
) -> dict[str, Any]:
    """Lint a spec with 28 deterministic rules: OpenAPI 3.1.0 structure, $ref resolution, unique lowerCamelCase
    operationIds, kebab-case plural resource paths without verbs, path parameters, summaries and tags, request
    bodies, 2xx/4xx/5xx responses with JSON error schemas, pagination of collection GETs, security on non-public
    and state-changing operations, schema names, descriptions and validity, x-trace links and deprecation notes."""
    store = _store(ctx, project_id)
    spec = await _spec(store, spec_name)
    findings = logic.lint(spec.openapi)
    summary = logic.lint_summary(findings)
    return result(
        store,
        spec.revision,
        spec_name=spec_name,
        findings=[item for item in findings if severity is None or item["severity"] == severity],
        summary=summary,
        valid=summary["error"] == 0,
        rules={rule: {"severity": level, "message": message} for rule, (level, message) in logic.RULES.items()},
    )


@mcp.tool(annotations=READ)
async def validate_examples(
    project_id: ProjectId,
    spec_name: SpecName,
    ctx: Context,
    method: Method | None = None,
    path: ApiPath | None = None,
) -> dict[str, Any]:
    """Validate every example of a spec (components schema examples, parameter, request and response examples,
    named examples) against its JSON Schema with jsonschema (2020-12, formats checked, $refs resolved). Filter to
    one operation with method and path. Returns pass or fail per example with exact JSON path errors."""
    store = _store(ctx, project_id)
    if (method is None) != (path is None):
        raise SeError("Give both method and path, or neither")
    spec = await _spec(store, spec_name)
    endpoint = endpoint_key(method, path) if method is not None and path is not None else None
    if endpoint is not None:
        _operation(spec, method or "", path or "")
    results = logic.validate_examples(spec.openapi, endpoint)
    return result(
        store,
        spec.revision,
        spec_name=spec_name,
        examples=results,
        summary={
            "checked": len(results),
            "passed": sum(1 for item in results if item["valid"]),
            "failed": sum(1 for item in results if not item["valid"]),
        },
    )


# --- Versions -----------------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def snapshot_api_version(
    project_id: ProjectId, spec_name: SpecName, ctx: Context, version: SemVer | None = None
) -> dict[str, Any]:
    """Freeze the spec as an immutable snapshot se/<project>/api/snapshots/<spec_name>@<version>.json (default:
    info.version). A version cannot be frozen twice. Compares with the latest earlier snapshot and warns when the
    version does not advance as far as the breaking-change diff requires."""
    store = _store(ctx, project_id)
    spec = await _spec(store, spec_name)
    version = version or str((spec.openapi.get("info") or {}).get("version", ""))
    try:
        logic.parse_version(version)
    except ValueError as exc:
        raise SeError(f"info.version {exc}; pass version explicitly") from exc
    path = _snapshot_path(spec_name, version)
    earlier = (await _snapshot_versions(store)).get(spec_name, [])
    frozen = logic.canonical(spec.openapi)
    frozen["info"] = {**frozen.get("info", {}), "version": version}
    created = ApiSnapshot(
        project_id=project_id,
        name=spec_name,
        version=version,
        spec_revision=spec.revision,
        digest=logic.digest(frozen),
        openapi=frozen,
    )
    async with store.edit(path, ApiSnapshot, create=lambda: created) as snapshot:
        if snapshot.revision > 0:
            raise SeError(f"Snapshot {spec_name}@{version} already exists and is immutable; choose a new version")
    warnings: list[str] = []
    comparison = None
    previous = [item for item in earlier if logic.version_key(item) < logic.version_key(version)]
    if previous:
        before = await _snapshot(store, spec_name, previous[-1])
        diff = logic.diff_specs(before.openapi, frozen)
        actual = logic.bump_level(previous[-1], version)
        comparison = {
            "from_version": previous[-1],
            "required_bump": diff["bump"],
            "actual_bump": actual,
            "breaking": len(diff["breaking"]),
            "additions": len(diff["additions"]),
        }
        if not logic.covers(actual, diff["bump"]):
            warnings.append(
                f"{previous[-1]} -> {version} is a {actual} bump, but the changes need a {diff['bump']} bump "
                f"(next version {logic.bump(previous[-1], diff['bump'])})"
            )
    findings = logic.lint(frozen)
    return result(
        store,
        snapshot.revision,
        spec_name=spec_name,
        version=version,
        path=store.name(path),
        digest=snapshot.digest,
        spec_revision=spec.revision,
        lint_summary=logic.lint_summary(findings),
        previous=comparison,
        warnings=warnings,
    )


@mcp.tool(annotations=READ)
async def diff_api_specs(
    project_id: ProjectId,
    spec_name: SpecName,
    from_version: SemVer,
    ctx: Context,
    to_version: Annotated[
        str, Field(pattern=logic.SEMVER_PATTERN, description="Omit to compare with the current spec.")
    ]
    | None = None,
) -> dict[str, Any]:
    """Compare a frozen snapshot with a later snapshot or the current spec. Breaking (major): removed operations,
    parameters, response fields or success status codes, newly required request fields or parameters, narrowed
    request enums or types, widened response enums, new authentication. Additions (minor): new operations,
    optional fields and parameters, response fields, deprecations. Patch: descriptions and examples. Returns the
    lists and the recommended semver bump."""
    store = _store(ctx, project_id)
    old = await _snapshot(store, spec_name, from_version)
    if to_version is None:
        spec = await _spec(store, spec_name)
        new_doc, target, revision = spec.openapi, "current", spec.revision
    else:
        snapshot = await _snapshot(store, spec_name, to_version)
        new_doc, target, revision = snapshot.openapi, to_version, snapshot.revision
    diff = logic.diff_specs(old.openapi, new_doc)
    notes = []
    if diff["bump"] == "major" and logic.parse_version(from_version)[0] == 0:
        notes.append("In 0.y.z initial development anything may change; a major bump releases 1.0.0")
    return result(
        store,
        revision,
        spec_name=spec_name,
        from_version=from_version,
        to=target,
        **diff,
        recommended_version=logic.bump(from_version, diff["bump"]),
        summary={name: len(diff[name]) for name in ("breaking", "additions", "patches")},
        notes=notes,
    )


@mcp.tool(annotations=READ)
async def check_requirement_coverage(
    project_id: ProjectId,
    ctx: Context,
    kind: Literal["functional", "non_functional", "all"] = "functional",
) -> dict[str, Any]:
    """Cross-check the x-trace links of every spec in the project against the active requirements of
    unibot.se.req: requirements covered by which operations, active requirements no operation covers, links to
    unknown or inactive (rejected, deprecated) requirements, coverage percent, and suspect links (requirements that
    changed since the operation was written)."""
    store = _store(ctx, project_id)
    requirements, versions = await _versions(store)
    specs = await _specs(store)
    items = requirements.requirements if requirements is not None else []
    known = {item.id: item for item in items}
    in_scope = [item.id for item in items if item.active and (kind == "all" or item.kind == kind)]
    covered: dict[str, list[str]] = {}
    unknown: list[dict[str, str]] = []
    inactive: list[dict[str, str]] = []
    for spec in specs:
        for method, path, operation in api_operations(spec.openapi):
            ref = endpoint_ref(spec.name, method, path)
            for target in operation.get("x-trace") or []:
                if not str(target).startswith("REQ-"):
                    continue
                requirement = known.get(str(target))
                if requirement is None:
                    unknown.append({"endpoint": ref, "requirement_id": str(target)})
                elif not requirement.active:
                    inactive.append({"endpoint": ref, "requirement_id": requirement.id, "status": requirement.status})
                else:
                    covered.setdefault(requirement.id, []).append(ref)
    uncovered = [item for item in in_scope if item not in covered]
    return result(
        store,
        requirements.revision if requirements is not None else 0,
        kind=kind,
        covered={key: covered[key] for key in sorted(covered) if key in in_scope},
        uncovered=uncovered,
        unknown_links=unknown,
        inactive_links=inactive,
        coverage_percent=round(100 * (len(in_scope) - len(uncovered)) / len(in_scope), 1) if in_scope else None,
        suspect_links=[suspect for spec in specs for suspect in _suspects(spec, versions)],
    )


@mcp.tool(annotations=WRITE)
async def deprecate_endpoint(
    project_id: ProjectId,
    spec_name: SpecName,
    method: Method,
    path: ApiPath,
    ctx: Context,
    sunset: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$", description="Removal date, YYYY-MM-DD.")]
    | None = None,
    replacement: Annotated[str, Field(min_length=1, max_length=300, description="e.g. 'GET /v2/orders'.")]
    | None = None,
    note: Annotated[str, Field(max_length=1000)] = "",
) -> dict[str, Any]:
    """Mark an operation deprecated (deprecated: true) with a sunset date (x-sunset) and/or a replacement
    (x-replacement) and a note appended to its description. Clients keep working until the sunset; removing it
    later with delete_endpoint is a breaking change."""
    if sunset is None and replacement is None:
        raise SeError("Give a sunset date, a replacement, or both")
    store = _store(ctx, project_id)
    async with _editing(store, spec_name) as spec:
        operation = _operation(spec, method, path)
        operation["deprecated"] = True
        if sunset is not None:
            operation["x-sunset"] = sunset
        if replacement is not None:
            operation["x-replacement"] = replacement
        parts = [
            part
            for part in (f"sunset {sunset}" if sunset else "", f"use {replacement}" if replacement else "", note)
            if part
        ]
        operation["description"] = (operation.get("description", "") + f"\n\nDeprecated: {'; '.join(parts)}.").strip()
    return result(store, spec.revision, spec_name=spec_name, endpoint=endpoint_key(method, path), operation=operation)


@mcp.tool(annotations=READ)
async def export_openapi_json(
    project_id: ProjectId, spec_name: SpecName, ctx: Context, version: SemVer | None = None
) -> dict[str, Any]:
    """Return the canonical OpenAPI 3.1.0 JSON document of a spec (or of a frozen snapshot version): paths sorted,
    methods in standard order, with its sha256 digest, ready for code generation, tests and security review."""
    store = _store(ctx, project_id)
    if version is None:
        spec = await _spec(store, spec_name)
        document, revision, source = logic.canonical(spec.openapi), spec.revision, _spec_path(spec_name)
    else:
        snapshot = await _snapshot(store, spec_name, version)
        document, revision, source = (
            logic.canonical(snapshot.openapi),
            snapshot.revision,
            _snapshot_path(spec_name, version),
        )
    return result(
        store, revision, spec_name=spec_name, source=store.name(source), digest=logic.digest(document), openapi=document
    )


@mcp.tool(annotations=READ)
async def list_api_specs(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """List the project's API specs with title, version, revision, component, operation and schema counts, lint
    summary (errors, warnings, info) and their frozen snapshot versions."""
    store = _store(ctx, project_id)
    specs = await _specs(store)
    snapshots = await _snapshot_versions(store)
    rows = []
    for spec in specs:
        info = spec.openapi.get("info") or {}
        rows.append(
            {
                "spec_name": spec.name,
                "path": store.name(_spec_path(spec.name)),
                "title": info.get("title"),
                "version": info.get("version"),
                "revision": spec.revision,
                "component_id": spec.component_id,
                "operations": len(api_operations(spec.openapi)),
                "schemas": len((spec.openapi.get("components") or {}).get("schemas") or {}),
                "lint_summary": logic.lint_summary(logic.lint(spec.openapi)),
                "snapshots": snapshots.get(spec.name, []),
            }
        )
    orphans = sorted(set(snapshots) - {spec.name for spec in specs})
    return result(
        store,
        max((spec.revision for spec in specs), default=0),
        spec_names=[row["spec_name"] for row in rows],
        specs=rows,
        snapshots_without_spec={name: snapshots[name] for name in orphans},
    )


@mcp.tool(annotations=DESTRUCTIVE)
async def delete_endpoint(
    project_id: ProjectId, spec_name: SpecName, method: Method, path: ApiPath, ctx: Context
) -> dict[str, Any]:
    """Permanently remove one operation (method + path) from a spec. Warns when a frozen snapshot contains it
    (a breaking change for clients of that version) and lists other documents that reference it (threats,
    tests). Prefer deprecate_endpoint for a released operation."""
    store = _store(ctx, project_id)
    key = endpoint_key(method, path)
    async with _editing(store, spec_name) as spec:
        operation = _operation(spec, method, path)
        item = spec.openapi["paths"][path]
        del item[method]
        if not any(name in item for name in HTTP_METHODS):
            del spec.openapi["paths"][path]
        spec.trace.pop(key, None)
    released = []
    for version in (await _snapshot_versions(store)).get(spec_name, []):
        snapshot = await _snapshot(store, spec_name, version)
        if isinstance((snapshot.openapi.get("paths") or {}).get(path, {}).get(method), dict):
            released.append(version)
    skip = tuple(await store.list_paths("api/"))
    references: dict[str, list[str]] = {}
    for target in (endpoint_ref(spec_name, method, path), str(operation.get("operationId") or "")):
        if target:
            for found, places in (await store.references(target, skip=skip)).items():
                references.setdefault(found, []).extend(places)
    warnings = [
        f"Breaking change: snapshot {spec_name}@{version} contains {key}; clients of that version lose it"
        for version in released
    ]
    warnings += [f"{found} still references {key}" for found in sorted(references)]
    return result(
        store,
        spec.revision,
        spec_name=spec_name,
        endpoint=key,
        deleted=operation,
        in_snapshots=released,
        downstream_references=dict(sorted(references.items())),
        warnings=warnings,
    )
