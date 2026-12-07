"""Deterministic API contract analyses: OpenAPI lint rules, example validation, breaking-change diff and semver."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterator
from typing import Any
from urllib.parse import quote

from jsonschema import Draft202012Validator  # type: ignore[import-untyped]
from jsonschema.exceptions import SchemaError  # type: ignore[import-untyped]
from referencing import Registry
from referencing.jsonschema import DRAFT202012

from unibot_plugins.sekit.contracts import (
    HTTP_METHODS,
    MUTATING_METHODS,
    OPENAPI_VERSION,
    api_operations,
    endpoint_key,
    is_public,
    operation_security,
    resolve_ref,
)

SEMVER_PATTERN = r"^(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})\.(0|[1-9]\d{0,5})(-[0-9a-z][0-9a-z.-]{0,30})?$"
_SEMVER = re.compile(SEMVER_PATTERN)
_BASE = "urn:unibot:openapi"

# --- Building -----------------------------------------------------------------------------------------------------

SECURITY_SCHEMES: dict[str, dict[str, dict[str, Any]]] = {
    "bearer": {"bearerAuth": {"type": "http", "scheme": "bearer", "bearerFormat": "JWT"}},
    "api_key": {"apiKeyAuth": {"type": "apiKey", "in": "header", "name": "X-API-Key"}},
    "oauth2": {
        "oauth2": {
            "type": "oauth2",
            "flows": {"clientCredentials": {"tokenUrl": "/oauth/token", "scopes": {}}},
        }
    },
    "none": {},
}


def new_openapi(*, title: str, version: str, description: str, servers: list[str], auth: str) -> dict[str, Any]:
    schemes = SECURITY_SCHEMES[auth]
    document: dict[str, Any] = {
        "openapi": OPENAPI_VERSION,
        "info": {"title": title, "version": version, **({"description": description} if description else {})},
        "servers": [{"url": url} for url in servers],
        "paths": {},
        "components": {"schemas": {}, "securitySchemes": schemes},
    }
    if schemes:
        document["security"] = [{name: []} for name in schemes]
    return document


def canonical(openapi: dict[str, Any]) -> dict[str, Any]:
    """The document with paths sorted and methods in their standard order (other keys sorted alphabetically)."""

    def ordered(value: Any) -> Any:
        if isinstance(value, dict):
            return {key: ordered(value[key]) for key in sorted(value)}
        if isinstance(value, list):
            return [ordered(item) for item in value]
        return value

    result = ordered({key: value for key, value in openapi.items() if key != "paths"})
    paths = openapi.get("paths") or {}
    result["paths"] = {
        path: {
            **{method: ordered(paths[path][method]) for method in HTTP_METHODS if method in paths[path]},
            **{key: ordered(value) for key, value in sorted(paths[path].items()) if key not in HTTP_METHODS},
        }
        for path in sorted(paths)
        if isinstance(paths[path], dict)
    }
    head = {key: result.pop(key) for key in ("openapi", "info", "servers", "security") if key in result}
    return {**head, "paths": result.pop("paths"), **result}


def digest(openapi: dict[str, Any]) -> str:
    text = json.dumps(openapi, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def pointer(*parts: str) -> str:
    return "#/" + "/".join(part.replace("~", "~0").replace("/", "~1") for part in parts)


def check_schema(schema: Any) -> str | None:
    """None when ``schema`` is valid JSON Schema 2020-12, else the reason."""
    try:
        Draft202012Validator.check_schema(schema)
    except SchemaError as exc:
        return str(exc.message)
    return None


# --- Semantic versions ----------------------------------------------------------------------------------------------


def parse_version(version: str) -> tuple[int, int, int, str]:
    match = _SEMVER.fullmatch(version)
    if match is None:
        raise ValueError(f"{version!r} is not a semantic version like 1.2.0")
    return int(match[1]), int(match[2]), int(match[3]), (match[4] or "").lstrip("-")


def version_key(version: str) -> tuple[int, int, int, int, str]:
    major, minor, patch, pre = parse_version(version)
    return major, minor, patch, 0 if pre else 1, pre


def bump(version: str, level: str) -> str:
    major, minor, patch, _ = parse_version(version)
    if level == "major":
        return f"{major + 1}.0.0"
    if level == "minor":
        return f"{major}.{minor + 1}.0"
    if level == "patch":
        return f"{major}.{minor}.{patch + 1}"
    return version


def bump_level(old: str, new: str) -> str:
    """The level by which ``new`` advances ``old``: major, minor, patch or none (also when it goes back)."""
    a, b = parse_version(old)[:3], parse_version(new)[:3]
    if b <= a:
        return "none"
    return "major" if b[0] > a[0] else ("minor" if b[1] > a[1] else "patch")


_LEVELS = {"none": 0, "patch": 1, "minor": 2, "major": 3}


def covers(actual: str, required: str) -> bool:
    return _LEVELS[actual] >= _LEVELS[required]


# --- Lint ---------------------------------------------------------------------------------------------------------

RULES: dict[str, tuple[str, str]] = {
    "OAS-001": ("error", "The document must be OpenAPI 3.1.0 with info.title and info.version"),
    "OAS-002": ("error", "Every $ref must resolve inside the document"),
    "OAS-003": ("error", "Every operation needs an operationId that is unique in the document"),
    "OAS-004": ("warning", "operationId should be lowerCamelCase"),
    "SRV-001": ("warning", "Declare at least one server (base path or URL)"),
    "PATH-001": ("warning", "Path segments should be kebab-case and parameters camelCase"),
    "PATH-002": ("warning", "Paths should not end with a slash"),
    "PATH-003": ("warning", "Paths name resources, not actions: no verbs in path segments"),
    "PATH-004": ("info", "A collection segment followed by an id parameter should be a plural noun"),
    "PATH-005": ("error", "Every path template parameter needs a required 'in: path' parameter, and vice versa"),
    "OP-001": ("warning", "Operations need a summary or description"),
    "OP-002": ("info", "Operations should have at least one tag"),
    "BODY-001": ("warning", "GET, HEAD and DELETE operations should not have a request body"),
    "BODY-002": ("warning", "POST, PUT and PATCH operations should define a request body"),
    "RSP-001": ("error", "Operations need a success (2xx or 3xx) response"),
    "RSP-002": ("warning", "Operations should declare client error (4xx) responses"),
    "RSP-003": ("info", "Operations should declare a server error (5xx) or default response"),
    "RSP-004": ("warning", "Error responses should have a JSON body schema (e.g. Problem Details)"),
    "RSP-005": ("warning", "Success responses other than 204 should describe their body with a schema"),
    "PAG-001": ("warning", "Collection GET operations should be paginated (limit/offset, page or cursor parameter)"),
    "SEC-001": ("error", "Non-public operations need a security requirement (operation or document level)"),
    "SEC-002": ("error", "Security requirements must name a declared security scheme"),
    "SEC-003": ("warning", "Public operations should not change state (POST, PUT, PATCH, DELETE)"),
    "SCH-001": ("warning", "Component schema names should be PascalCase"),
    "SCH-002": ("error", "Schemas must be valid JSON Schema 2020-12"),
    "DOC-001": ("info", "Component schemas should have a description"),
    "TRC-001": ("warning", "Operations should trace to requirements (x-trace with REQ- ids)"),
    "DEP-001": ("warning", "Deprecated operations need a sunset date (x-sunset) or a replacement (x-replacement)"),
}
_SEVERITY_ORDER = {"error": 0, "warning": 1, "info": 2}
_KEBAB = re.compile(r"^[a-z0-9]+(-[a-z0-9]+)*$")
_PARAM_SEGMENT = re.compile(r"^\{[a-z][A-Za-z0-9]*\}$")
_TEMPLATE = re.compile(r"\{([^{}]+)\}")
_CAMEL = re.compile(r"^[a-z][A-Za-z0-9]*$")
# The words of a path segment: kebab-case, snake_case and camelCase parts.
_WORDS = re.compile(r"[A-Z]?[a-z0-9]+|[A-Z]+(?![a-z])")
_PASCAL = re.compile(r"^[A-Z][A-Za-z0-9]*$")
VERBS = frozenset(
    "get create update delete remove add list fetch set make do execute run save retrieve modify insert "
    "put post patch edit change process submit".split()
)
_PLURAL_EXCEPTIONS = frozenset({"people", "children", "data", "media", "criteria", "series", "news", "feedback"})
PAGINATION_PARAMS = frozenset(
    {"limit", "offset", "page", "pagesize", "perpage", "cursor", "pagetoken", "after", "before", "size", "top", "skip"}
)


def _finding(rule_id: str, location: str, detail: str, endpoint: str | None = None) -> dict[str, Any]:
    severity, message = RULES[rule_id]
    found = {"rule_id": rule_id, "severity": severity, "location": location, "message": f"{message}: {detail}"}
    if endpoint is not None:
        found["endpoint"] = endpoint
    return found


def _refs(value: Any, where: str = "#") -> Iterator[tuple[str, str]]:
    if isinstance(value, dict):
        if isinstance(value.get("$ref"), str):
            yield where, value["$ref"]
        for key, child in value.items():
            yield from _refs(child, f"{where}/{key.replace('~', '~0').replace('/', '~1')}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _refs(child, f"{where}/{index}")


def json_schema_of(openapi: dict[str, Any], holder: Any) -> Any:
    """The schema of the JSON media type of a request body or response, if any."""
    holder = resolve_ref(openapi, holder)
    content = holder.get("content") if isinstance(holder, dict) else None
    if not isinstance(content, dict):
        return None
    for media_type in sorted(content):
        if media_type == "application/json" or media_type.endswith("+json"):
            media = content[media_type]
            if isinstance(media, dict) and "schema" in media:
                return media["schema"]
    return None


def _parameters(openapi: dict[str, Any], path_item: dict[str, Any], operation: dict[str, Any]) -> list[dict[str, Any]]:
    """The operation's parameters with the path item's, resolved; the operation's win on (in, name)."""
    found: dict[tuple[str, str], dict[str, Any]] = {}
    for raw in [*(path_item.get("parameters") or []), *(operation.get("parameters") or [])]:
        item = resolve_ref(openapi, raw)
        if isinstance(item, dict) and "name" in item and "in" in item:
            found[(str(item["in"]), str(item["name"]))] = item
    return [found[key] for key in sorted(found)]


def _is_collection(openapi: dict[str, Any], operation: dict[str, Any]) -> bool:
    responses = operation.get("responses") or {}
    for code in sorted(responses):
        if not str(code).startswith("2"):
            continue
        schema = resolve_ref(openapi, json_schema_of(openapi, responses[code]))
        if not isinstance(schema, dict):
            continue
        if schema.get("type") == "array":
            return True
        properties = schema.get("properties") or {}
        for name in ("items", "data", "results", "content"):
            child = resolve_ref(openapi, properties.get(name))
            if isinstance(child, dict) and child.get("type") == "array":
                return True
    return False


def _inline_schemas(openapi: dict[str, Any]) -> Iterator[tuple[str, Any]]:
    schemas = (openapi.get("components") or {}).get("schemas") or {}
    for name in sorted(schemas):
        yield pointer("components", "schemas", name), schemas[name]
    for method, path, operation in api_operations(openapi):
        base = ("paths", path, method)
        for index, parameter in enumerate(operation.get("parameters") or []):
            if isinstance(parameter, dict) and "schema" in parameter:
                yield pointer(*base, "parameters", str(index), "schema"), parameter["schema"]
        body = operation.get("requestBody")
        if isinstance(body, dict):
            for media_type, media in sorted((body.get("content") or {}).items()):
                if isinstance(media, dict) and "schema" in media:
                    yield pointer(*base, "requestBody", "content", media_type, "schema"), media["schema"]
        for code, response in sorted((operation.get("responses") or {}).items()):
            if isinstance(response, dict):
                for media_type, media in sorted((response.get("content") or {}).items()):
                    if isinstance(media, dict) and "schema" in media:
                        yield pointer(*base, "responses", str(code), "content", media_type, "schema"), media["schema"]


def lint(openapi: dict[str, Any]) -> list[dict[str, Any]]:
    """Every finding of the rules in ``RULES``, ordered by severity, location and rule."""
    findings: list[dict[str, Any]] = []
    info: dict[str, Any] = openapi["info"] if isinstance(openapi.get("info"), dict) else {}
    if openapi.get("openapi") != OPENAPI_VERSION or not info.get("title") or not info.get("version"):
        findings.append(_finding("OAS-001", "#", f"openapi is {openapi.get('openapi')!r}"))
    for where, ref in _refs(openapi):
        target = resolve_ref(openapi, {"$ref": ref})
        if not ref.startswith("#/") or (isinstance(target, dict) and target.get("$ref") == ref):
            findings.append(_finding("OAS-002", where, f"{ref} does not resolve"))
    if not openapi.get("servers"):
        findings.append(_finding("SRV-001", "#/servers", "no servers"))
    schemes = (openapi.get("components") or {}).get("securitySchemes") or {}
    for index, requirement in enumerate(openapi.get("security") or []):
        for name in sorted(requirement or {}):
            if name not in schemes:
                findings.append(_finding("SEC-002", f"#/security/{index}", f"{name!r} is not declared"))
    seen_ids: dict[str, str] = {}
    paths = openapi.get("paths") or {}
    for path in sorted(paths):
        segments = [segment for segment in path.strip("/").split("/") if segment]
        location = pointer("paths", path)
        if path != "/" and path.endswith("/"):
            findings.append(_finding("PATH-002", location, path))
        for index, segment in enumerate(segments):
            if segment.startswith("{"):
                if not _PARAM_SEGMENT.fullmatch(segment):
                    findings.append(_finding("PATH-001", location, f"parameter segment {segment!r}"))
                continue
            if not _KEBAB.fullmatch(segment):
                findings.append(_finding("PATH-001", location, f"segment {segment!r}"))
            words = [word.lower() for word in _WORDS.findall(segment)] or [segment.lower()]
            if words[0] in VERBS:
                findings.append(
                    _finding("PATH-003", location, f"segment {segment!r} starts with the verb {words[0]!r}")
                )
            following = segments[index + 1] if index + 1 < len(segments) else ""
            word = words[-1]
            if following.startswith("{") and not (
                (word.endswith("s") and not word.endswith("ss")) or word in _PLURAL_EXCEPTIONS
            ):
                findings.append(_finding("PATH-004", location, f"segment {segment!r} before {following}"))
    for method, path, operation in api_operations(openapi):
        key = endpoint_key(method, path)
        where = pointer("paths", path, method)
        path_item = paths[path]
        operation_id = operation.get("operationId")
        if not operation_id:
            findings.append(_finding("OAS-003", where, "missing operationId", key))
        elif operation_id in seen_ids:
            findings.append(
                _finding("OAS-003", where, f"{operation_id!r} is also used by {seen_ids[operation_id]}", key)
            )
        else:
            seen_ids[operation_id] = key
            if not _CAMEL.fullmatch(str(operation_id)):
                findings.append(_finding("OAS-004", where, repr(operation_id), key))
        parameters = _parameters(openapi, path_item, operation)
        template = set(_TEMPLATE.findall(path))
        declared = {str(item["name"]) for item in parameters if item.get("in") == "path"}
        for name in sorted(template - declared):
            findings.append(_finding("PATH-005", where, f"{{{name}}} has no path parameter", key))
        for name in sorted(declared - template):
            findings.append(_finding("PATH-005", where, f"path parameter {name!r} is not in the path", key))
        for item in parameters:
            if item.get("in") == "path" and item.get("required") is not True and item["name"] in template:
                findings.append(_finding("PATH-005", where, f"path parameter {item['name']!r} must be required", key))
        if not operation.get("summary") and not operation.get("description"):
            findings.append(_finding("OP-001", where, "no summary or description", key))
        if not operation.get("tags"):
            findings.append(_finding("OP-002", where, "no tags", key))
        has_body = "requestBody" in operation
        if method in ("get", "head", "delete") and has_body:
            findings.append(_finding("BODY-001", where, f"{method.upper()} has a request body", key))
        if method in ("post", "put", "patch") and not has_body:
            findings.append(_finding("BODY-002", where, f"{method.upper()} has no request body", key))
        responses = {str(code): value for code, value in (operation.get("responses") or {}).items()}
        success = [code for code in responses if code[0] in "23"]
        if not success:
            findings.append(_finding("RSP-001", where, "no 2xx or 3xx response", key))
        if not any(code.startswith("4") for code in responses):
            findings.append(_finding("RSP-002", where, "no 4xx response", key))
        if not any(code.startswith("5") or code == "default" for code in responses):
            findings.append(_finding("RSP-003", where, "no 5xx or default response", key))
        for code in sorted(responses):
            if (code[0] in "45" or code == "default") and json_schema_of(openapi, responses[code]) is None:
                findings.append(_finding("RSP-004", f"{where}/responses/{code}", f"{code} has no JSON schema", key))
            if code.startswith("2") and code != "204" and method != "head":
                if json_schema_of(openapi, responses[code]) is None:
                    findings.append(_finding("RSP-005", f"{where}/responses/{code}", f"{code} has no body schema", key))
        last = path.rstrip("/").split("/")[-1]
        if method == "get" and not last.startswith("{") and _is_collection(openapi, operation):
            names = {re.sub(r"[_-]", "", str(item["name"]).lower()) for item in parameters if item.get("in") == "query"}
            if not names & PAGINATION_PARAMS:
                findings.append(_finding("PAG-001", where, "a collection without pagination parameters", key))
        public = is_public(openapi, operation)
        security = operation_security(openapi, operation)
        if "security" not in operation and not openapi.get("security"):
            findings.append(_finding("SEC-001", where, "no security requirement and not marked public", key))
        for requirement in operation.get("security") or []:
            for name in sorted(requirement or {}):
                if name not in schemes:
                    findings.append(_finding("SEC-002", f"{where}/security", f"{name!r} is not declared", key))
        if public and security == [] and method in MUTATING_METHODS and "security" in operation:
            findings.append(_finding("SEC-003", where, f"public {method.upper()}", key))
        trace = operation.get("x-trace")
        if not isinstance(trace, list) or not any(str(item).startswith("REQ-") for item in trace):
            findings.append(_finding("TRC-001", where, "no REQ- id in x-trace", key))
        if operation.get("deprecated") is True and not operation.get("x-sunset") and not operation.get("x-replacement"):
            findings.append(_finding("DEP-001", where, "deprecated without x-sunset or x-replacement", key))
    schemas = (openapi.get("components") or {}).get("schemas") or {}
    for name in sorted(schemas):
        where = pointer("components", "schemas", name)
        if not _PASCAL.fullmatch(name):
            findings.append(_finding("SCH-001", where, repr(name)))
        if isinstance(schemas[name], dict) and not schemas[name].get("description"):
            findings.append(_finding("DOC-001", where, f"{name} has no description"))
    for where, schema in _inline_schemas(openapi):
        problem = check_schema(schema)
        if problem is not None:
            findings.append(_finding("SCH-002", where, problem))
    return sorted(findings, key=lambda item: (_SEVERITY_ORDER[item["severity"]], item["location"], item["rule_id"]))


def lint_summary(findings: list[dict[str, Any]]) -> dict[str, int]:
    summary = {"error": 0, "warning": 0, "info": 0}
    for finding in findings:
        summary[finding["severity"]] += 1
    return summary


# --- Examples -----------------------------------------------------------------------------------------------------


def _media_examples(
    openapi: dict[str, Any], media: Any, schema_pointer: str, location: str
) -> Iterator[tuple[str, str, Any]]:
    """(location, schema pointer, example value) of a media type or parameter object."""
    if not isinstance(media, dict):
        return
    if "example" in media:
        yield f"{location}/example", schema_pointer, media["example"]
    for name, example in sorted((media.get("examples") or {}).items()):
        resolved = resolve_ref(openapi, example)
        if isinstance(resolved, dict) and "value" in resolved:
            yield f"{location}/examples/{name}", schema_pointer, resolved["value"]


def example_cases(openapi: dict[str, Any], endpoint: str | None = None) -> list[dict[str, Any]]:
    """Every example of the document with the pointer of the schema it must satisfy."""
    cases: list[dict[str, Any]] = []
    if endpoint is None:
        schemas = (openapi.get("components") or {}).get("schemas") or {}
        for name in sorted(schemas):
            schema = schemas[name]
            if not isinstance(schema, dict):
                continue
            target = pointer("components", "schemas", name)
            for index, value in enumerate(schema.get("examples") or []):
                cases.append(
                    {"location": f"{target}/examples/{index}", "kind": "schema", "schema": target, "value": value}
                )
            if "example" in schema:
                cases.append(
                    {"location": f"{target}/example", "kind": "schema", "schema": target, "value": schema["example"]}
                )
    for method, path, operation in api_operations(openapi):
        key = endpoint_key(method, path)
        if endpoint is not None and key != endpoint:
            continue
        base = ("paths", path, method)
        for index, raw in enumerate(operation.get("parameters") or []):
            if isinstance(raw, dict) and "schema" in raw:
                where = pointer(*base, "parameters", str(index))
                for location, target, value in _media_examples(openapi, raw, f"{where}/schema", where):
                    cases.append(
                        {"location": location, "kind": "parameter", "endpoint": key, "schema": target, "value": value}
                    )
        holders: list[tuple[str, str, Any]] = [("request", pointer(*base, "requestBody"), operation.get("requestBody"))]
        holders += [
            (f"response {code}", pointer(*base, "responses", str(code)), response)
            for code, response in sorted((operation.get("responses") or {}).items())
        ]
        for kind, where, holder in holders:
            if isinstance(holder, dict) and isinstance(holder.get("$ref"), str):
                where = holder["$ref"]
                holder = resolve_ref(openapi, holder)
            if not isinstance(holder, dict):
                continue
            for media_type, media in sorted((holder.get("content") or {}).items()):
                media_where = f"{where}/content/{media_type.replace('/', '~1')}"
                for location, target, value in _media_examples(openapi, media, f"{media_where}/schema", media_where):
                    if isinstance(media, dict) and "schema" in media:
                        cases.append(
                            {"location": location, "kind": kind, "endpoint": key, "schema": target, "value": value}
                        )
    return cases


def validator_for(openapi: dict[str, Any], schema_pointer: str) -> Draft202012Validator:
    """A JSON Schema 2020-12 validator (with format checks) of the schema at ``schema_pointer`` in the document."""
    registry: Registry[Any] = Registry().with_resource(_BASE, DRAFT202012.create_resource(openapi))
    fragment = quote(schema_pointer.removeprefix("#"), safe="/~")
    return Draft202012Validator(
        {"$ref": f"{_BASE}#{fragment}"}, registry=registry, format_checker=Draft202012Validator.FORMAT_CHECKER
    )


def validate_value(openapi: dict[str, Any], schema_pointer: str, value: Any) -> list[dict[str, str]]:
    errors = validator_for(openapi, schema_pointer).iter_errors(value)
    return sorted(
        ({"path": error.json_path, "message": error.message, "keyword": str(error.validator)} for error in errors),
        key=lambda item: (item["path"], item["keyword"], item["message"]),
    )


def validate_examples(openapi: dict[str, Any], endpoint: str | None = None) -> list[dict[str, Any]]:
    results = []
    for case in example_cases(openapi, endpoint):
        try:
            errors = validate_value(openapi, case["schema"], case["value"])
        except Exception as exc:  # noqa: BLE001 - an unresolvable or invalid schema is that example's failure
            errors = [{"path": "$", "message": f"the schema cannot be used: {exc}", "keyword": "schema"}]
        row = {key: value for key, value in case.items() if key != "value"}
        results.append({**row, "valid": not errors, "errors": errors})
    return results


# --- Breaking-change diff -----------------------------------------------------------------------------------------


class _Changes:
    def __init__(self) -> None:
        self.breaking: list[dict[str, str]] = []
        self.additions: list[dict[str, str]] = []
        self.patches: list[dict[str, str]] = []

    def add(self, kind: str, change: str, endpoint: str, where: str, message: str) -> None:
        bucket = {"breaking": self.breaking, "addition": self.additions, "patch": self.patches}[kind]
        bucket.append({"change": change, "endpoint": endpoint, "location": where, "message": message})


def _types(schema: dict[str, Any]) -> set[str]:
    value = schema.get("type")
    if isinstance(value, str):
        return {value}
    if isinstance(value, list):
        return {str(item) for item in value}
    return set()


def _compare_schema(
    old_doc: dict[str, Any],
    new_doc: dict[str, Any],
    old: Any,
    new: Any,
    *,
    direction: str,
    endpoint: str,
    where: str,
    out: _Changes,
    depth: int = 0,
) -> None:
    """Compare two schemas of a request (what clients send) or a response (what clients read)."""
    old, new = resolve_ref(old_doc, old), resolve_ref(new_doc, new)
    if not isinstance(old, dict) or not isinstance(new, dict) or depth > 12:
        return
    request = direction == "request"
    old_types, new_types = _types(old), _types(new)
    if old_types != new_types and (old_types or new_types):
        widened = bool(old_types) and (not new_types or old_types < new_types)
        narrowed = bool(new_types) and (not old_types or new_types < old_types)
        safe = widened if request else narrowed
        label = f"type {sorted(old_types) or 'any'} -> {sorted(new_types) or 'any'}"
        out.add(
            "addition" if safe and request else ("patch" if safe else "breaking"),
            "type_changed",
            endpoint,
            where,
            label,
        )
        return
    if "enum" in old or "enum" in new:
        old_enum = {json.dumps(item, sort_keys=True) for item in old.get("enum") or []} if "enum" in old else None
        new_enum = {json.dumps(item, sort_keys=True) for item in new.get("enum") or []} if "enum" in new else None
        removed = sorted(old_enum - new_enum) if old_enum is not None and new_enum is not None else []
        added = sorted(new_enum - old_enum) if old_enum is not None and new_enum is not None else []
        if old_enum is None and new_enum is not None:
            out.add(
                "breaking" if request else "patch",
                "enum_narrowed",
                endpoint,
                where,
                f"now limited to {sorted(new_enum)}",
            )
        elif old_enum is not None and new_enum is None:
            out.add("addition" if request else "breaking", "enum_widened", endpoint, where, "enum restriction removed")
        if removed:
            out.add("breaking" if request else "patch", "enum_narrowed", endpoint, where, f"values removed {removed}")
        if added:
            out.add("addition" if request else "breaking", "enum_widened", endpoint, where, f"values added {added}")
    for field in ("description", "title"):
        if old.get(field) != new.get(field):
            out.add("patch", "description_changed", endpoint, where, f"{field} changed")
    if old.get("examples") != new.get("examples") or old.get("example") != new.get("example"):
        out.add("patch", "example_changed", endpoint, where, "examples changed")
    old_props: dict[str, Any] = old["properties"] if isinstance(old.get("properties"), dict) else {}
    new_props: dict[str, Any] = new["properties"] if isinstance(new.get("properties"), dict) else {}
    old_required = set(old.get("required") or [])
    new_required = set(new.get("required") or [])
    for name in sorted(old_props.keys() - new_props.keys()):
        change = "request_field_removed" if request else "response_field_removed"
        out.add("breaking", change, endpoint, f"{where}.{name}", f"field {name!r} removed")
    for name in sorted(new_props.keys() - old_props.keys()):
        if request:
            required = name in new_required
            out.add(
                "breaking" if required else "addition",
                "required_request_field_added" if required else "optional_request_field_added",
                endpoint,
                f"{where}.{name}",
                f"{'required' if required else 'optional'} field {name!r} added",
            )
        else:
            out.add("addition", "response_field_added", endpoint, f"{where}.{name}", f"field {name!r} added")
    for name in sorted(old_props.keys() & new_props.keys()):
        place = f"{where}.{name}"
        if request and name in new_required - old_required:
            out.add("breaking", "request_field_became_required", endpoint, place, f"field {name!r} is now required")
        elif request and name in old_required - new_required:
            out.add("addition", "request_field_became_optional", endpoint, place, f"field {name!r} is now optional")
        elif not request and name in old_required - new_required:
            out.add("breaking", "response_field_became_optional", endpoint, place, f"field {name!r} may be absent now")
        elif not request and name in new_required - old_required:
            out.add("patch", "response_field_became_required", endpoint, place, f"field {name!r} is always present now")
        _compare_schema(
            old_doc, new_doc, old_props[name], new_props[name],
            direction=direction, endpoint=endpoint, where=place, out=out, depth=depth + 1,
        )  # fmt: skip
    if "items" in old or "items" in new:
        _compare_schema(
            old_doc, new_doc, old.get("items"), new.get("items"),
            direction=direction, endpoint=endpoint, where=f"{where}[]", out=out, depth=depth + 1,
        )  # fmt: skip


def _compare_operation(old_doc: dict[str, Any], new_doc: dict[str, Any], method: str, path: str, out: _Changes) -> None:
    key = endpoint_key(method, path)
    old_item, new_item = old_doc["paths"][path], new_doc["paths"][path]
    old, new = old_item[method], new_item[method]
    if is_public(old_doc, old) and not is_public(new_doc, new):
        out.add("breaking", "security_added", key, key, "the operation now requires authentication")
    elif not is_public(old_doc, old) and is_public(new_doc, new):
        out.add("patch", "security_removed", key, key, "the operation no longer requires authentication")
    if new.get("deprecated") is True and old.get("deprecated") is not True:
        out.add("addition", "operation_deprecated", key, key, "the operation is deprecated")
    for field in ("summary", "description"):
        if old.get(field) != new.get(field):
            out.add("patch", "description_changed", key, key, f"{field} changed")
    old_params = {(item["in"], item["name"]): item for item in _parameters(old_doc, old_item, old)}
    new_params = {(item["in"], item["name"]): item for item in _parameters(new_doc, new_item, new)}
    for place, name in sorted(old_params.keys() - new_params.keys()):
        out.add("breaking", "parameter_removed", key, f"{key} {place} {name}", f"{place} parameter {name!r} removed")
    for place, name in sorted(new_params.keys() - old_params.keys()):
        required = new_params[(place, name)].get("required") is True
        out.add(
            "breaking" if required else "addition",
            "required_parameter_added" if required else "optional_parameter_added",
            key,
            f"{key} {place} {name}",
            f"{'required' if required else 'optional'} {place} parameter {name!r} added",
        )
    for place, name in sorted(old_params.keys() & new_params.keys()):
        before, after = old_params[(place, name)], new_params[(place, name)]
        where = f"{key} {place} {name}"
        if after.get("required") is True and before.get("required") is not True:
            out.add("breaking", "parameter_became_required", key, where, f"parameter {name!r} is now required")
        elif before.get("required") is True and after.get("required") is not True:
            out.add("addition", "parameter_became_optional", key, where, f"parameter {name!r} is now optional")
        _compare_schema(
            old_doc, new_doc, before.get("schema"), after.get("schema"),
            direction="request", endpoint=key, where=where, out=out,
        )  # fmt: skip
    old_body = resolve_ref(old_doc, old.get("requestBody"))
    new_body = resolve_ref(new_doc, new.get("requestBody"))
    where = f"{key} request body"
    if isinstance(old_body, dict) and not isinstance(new_body, dict):
        out.add("breaking", "request_body_removed", key, where, "the request body was removed")
    elif isinstance(new_body, dict) and not isinstance(old_body, dict):
        required = new_body.get("required") is True
        out.add(
            "breaking" if required else "addition",
            "request_body_required" if required else "request_body_added",
            key,
            where,
            f"{'a required' if required else 'an optional'} request body was added",
        )
    elif isinstance(old_body, dict) and isinstance(new_body, dict):
        if new_body.get("required") is True and old_body.get("required") is not True:
            out.add("breaking", "request_body_required", key, where, "the request body is now required")
        old_types = set(old_body.get("content") or {})
        new_types = set(new_body.get("content") or {})
        for media_type in sorted(old_types - new_types):
            out.add("breaking", "request_media_type_removed", key, where, f"{media_type} no longer accepted")
        for media_type in sorted(new_types - old_types):
            out.add("addition", "request_media_type_added", key, where, f"{media_type} now accepted")
        _compare_schema(
            old_doc, new_doc, json_schema_of(old_doc, old_body), json_schema_of(new_doc, new_body),
            direction="request", endpoint=key, where=where, out=out,
        )  # fmt: skip
    old_responses = {str(code): value for code, value in (old.get("responses") or {}).items()}
    new_responses = {str(code): value for code, value in (new.get("responses") or {}).items()}
    for code in sorted(old_responses.keys() - new_responses.keys()):
        success = code[0] in "23"
        out.add(
            "breaking" if success else "patch",
            "response_status_removed" if success else "error_response_removed",
            key,
            f"{key} response {code}",
            f"response {code} removed",
        )
    for code in sorted(new_responses.keys() - old_responses.keys()):
        out.add("addition", "response_status_added", key, f"{key} response {code}", f"response {code} added")
    for code in sorted(old_responses.keys() & new_responses.keys()):
        _compare_schema(
            old_doc, new_doc, json_schema_of(old_doc, old_responses[code]), json_schema_of(new_doc, new_responses[code]),
            direction="response", endpoint=key, where=f"{key} response {code} body", out=out,
        )  # fmt: skip


def diff_specs(old: dict[str, Any], new: dict[str, Any]) -> dict[str, Any]:
    """Breaking changes (major), additions (minor) and other changes (patch) from ``old`` to ``new``."""
    out = _Changes()
    old_ops = {endpoint_key(method, path): (method, path) for method, path, _ in api_operations(old)}
    new_ops = {endpoint_key(method, path): (method, path) for method, path, _ in api_operations(new)}
    for key in sorted(old_ops.keys() - new_ops.keys()):
        out.add("breaking", "operation_removed", key, key, f"{key} removed")
    for key in sorted(new_ops.keys() - old_ops.keys()):
        out.add("addition", "operation_added", key, key, f"{key} added")
    for key in sorted(old_ops.keys() & new_ops.keys()):
        _compare_operation(old, new, *old_ops[key], out)
    old_info: dict[str, Any] = old["info"] if isinstance(old.get("info"), dict) else {}
    new_info: dict[str, Any] = new["info"] if isinstance(new.get("info"), dict) else {}
    for field in ("title", "description"):
        if old_info.get(field) != new_info.get(field):
            out.add("patch", "info_changed", "", f"info.{field}", f"info.{field} changed")
    level = "major" if out.breaking else ("minor" if out.additions else ("patch" if out.patches else "none"))
    return {"breaking": out.breaking, "additions": out.additions, "patches": out.patches, "bump": level}
