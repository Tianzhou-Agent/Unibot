"""Deterministic security analyses: CVSS v3.1 base scores, the STRIDE-per-element rule engine, trust boundary
crossings, mitigation coverage (the security gate) and the API privacy and authentication scan."""

from __future__ import annotations

import json
import math
import re
from collections.abc import Iterator, Mapping
from functools import cache
from importlib import resources
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict

from unibot_plugins.se_sec.models import (
    GATE_THRESHOLD,
    DataFlow,
    DfdElement,
    DfdKind,
    Mitigation,
    SecDoc,
    StrideCategory,
    Threat,
)
from unibot_plugins.sekit import utc_now
from unibot_plugins.sekit.contracts import (
    CLASSIFICATION_LEVELS,
    MUTATING_METHODS,
    DataClassification,
    GateSignal,
    api_operations,
    endpoint_ref,
    is_public,
    resolve_ref,
)

# --- CVSS v3.1 (FIRST specification, section 7 and appendix A) ----------------------------------------------------

CVSS_PREFIX = "CVSS:3.1/"
METRIC_ORDER = ("AV", "AC", "PR", "UI", "S", "C", "I", "A")
_WEIGHTS: dict[str, dict[str, float]] = {
    "AV": {"N": 0.85, "A": 0.62, "L": 0.55, "P": 0.2},
    "AC": {"L": 0.77, "H": 0.44},
    "PR": {"N": 0.85, "L": 0.62, "H": 0.27},
    "UI": {"N": 0.85, "R": 0.62},
    "S": {"U": 0.0, "C": 0.0},
    "C": {"H": 0.56, "L": 0.22, "N": 0.0},
    "I": {"H": 0.56, "L": 0.22, "N": 0.0},
    "A": {"H": 0.56, "L": 0.22, "N": 0.0},
}
# Privileges Required weighs more when the scope changes.
_PR_SCOPE_CHANGED = {"N": 0.85, "L": 0.68, "H": 0.5}


class CvssError(ValueError):
    pass


def roundup(value: float) -> float:
    """The smallest number with one decimal that is >= value (CVSS v3.1 Appendix A, free of float artefacts)."""
    integer = math.floor(value * 100_000 + 0.5)
    if integer % 10_000 == 0:
        return integer / 100_000
    return (math.floor(integer / 10_000) + 1) / 10


def parse_vector(vector: str) -> dict[str, str]:
    if not vector.startswith(CVSS_PREFIX):
        raise CvssError(f"{vector!r} must start with {CVSS_PREFIX}")
    metrics: dict[str, str] = {}
    for part in vector[len(CVSS_PREFIX) :].split("/"):
        name, _, value = part.partition(":")
        if name not in _WEIGHTS:
            raise CvssError(f"unknown base metric {name!r} in {vector!r}")
        if name in metrics:
            raise CvssError(f"metric {name} appears twice in {vector!r}")
        if value not in _WEIGHTS[name]:
            raise CvssError(f"{name}:{value} is not a valid value in {vector!r}")
        metrics[name] = value
    missing = [name for name in METRIC_ORDER if name not in metrics]
    if missing:
        raise CvssError(f"{vector!r} lacks the base metrics {', '.join(missing)}")
    return metrics


def vector_string(metrics: dict[str, str]) -> str:
    return CVSS_PREFIX + "/".join(f"{name}:{metrics[name]}" for name in METRIC_ORDER)


def severity(score: float) -> Literal["none", "low", "medium", "high", "critical"]:
    if score == 0:
        return "none"
    if score < 4.0:
        return "low"
    if score < 7.0:
        return "medium"
    if score < 9.0:
        return "high"
    return "critical"


def base_score(metrics: dict[str, str]) -> dict[str, Any]:
    changed = metrics["S"] == "C"
    iss = 1 - (1 - _WEIGHTS["C"][metrics["C"]]) * (1 - _WEIGHTS["I"][metrics["I"]]) * (1 - _WEIGHTS["A"][metrics["A"]])
    impact = 7.52 * (iss - 0.029) - 3.25 * (iss - 0.02) ** 15 if changed else 6.42 * iss
    privileges = (_PR_SCOPE_CHANGED if changed else _WEIGHTS["PR"])[metrics["PR"]]
    exploitability = (
        8.22
        * _WEIGHTS["AV"][metrics["AV"]]
        * _WEIGHTS["AC"][metrics["AC"]]
        * privileges
        * _WEIGHTS["UI"][metrics["UI"]]
    )
    if impact <= 0:
        score = 0.0
    elif changed:
        score = roundup(min(1.08 * (impact + exploitability), 10))
    else:
        score = roundup(min(impact + exploitability, 10))
    return {
        "vector": vector_string(metrics),
        "base_score": score,
        "severity": severity(score),
        "impact_subscore": round(impact, 4),
        "exploitability_subscore": round(exploitability, 4),
        "iss": round(iss, 4),
    }


def score_vector(vector: str) -> dict[str, Any]:
    return base_score(parse_vector(vector))


# --- DFD and trust boundaries -------------------------------------------------------------------------------------

DFD_KINDS: dict[str, DfdKind] = {
    "service": "process",
    "gateway": "process",
    "worker": "process",
    "ui": "process",
    "datastore": "data_store",
    "cache": "data_store",
    "queue": "data_store",
    "external": "external_entity",
}


def mark_crossings(doc: SecDoc) -> list[str]:
    """Mark the flows whose ends sit in different trust boundaries (or one inside, one outside any); returns them."""
    zone: dict[str, str] = {}
    for boundary in sorted(doc.boundaries, key=lambda item: item.id):
        for element_id in boundary.element_ids:
            zone[element_id] = boundary.id
    crossing = []
    for flow in doc.flows:
        source, target = zone.get(flow.source), zone.get(flow.target)
        flow.crosses_boundary = bool(doc.boundaries) and source != target
        flow.boundaries = sorted({item for item in (source, target) if item}) if flow.crosses_boundary else []
        if flow.crosses_boundary:
            crossing.append(flow.id)
    return sorted(crossing)


# --- STRIDE rules -------------------------------------------------------------------------------------------------


class StrideRule(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    stride: StrideCategory
    applies_to: Literal["process", "data_store", "external_entity", "flow"]
    title: str
    description: str
    cvss_vector: str
    control: str
    # Conditions on elements (all given ones must hold).
    component_kinds: list[str] | None = None
    has_inbound: bool | None = None
    inbound_crossing: bool | None = None
    inbound_mode: Literal["sync", "async"] | None = None
    has_outbound: bool | None = None
    outbound_mode: Literal["sync", "async"] | None = None
    outbound_to: list[DfdKind] | None = None
    # Conditions on flows, or (min_classification) on the most sensitive flow touching an element.
    min_classification: DataClassification | None = None
    crosses_boundary: bool | None = None
    protocols: list[str] | None = None
    mode: Literal["sync", "async"] | None = None
    source_kinds: list[DfdKind] | None = None
    target_kinds: list[DfdKind] | None = None


@cache
def stride_rules() -> tuple[StrideRule, ...]:
    text = resources.files("unibot_plugins.se_sec").joinpath("rules/stride_rules.json").read_text("utf-8")
    return tuple(StrideRule.model_validate(item) for item in json.loads(text)["rules"])


def _level(flows: list[DataFlow]) -> int:
    return max((CLASSIFICATION_LEVELS[flow.data_classification] for flow in flows), default=-1)


def _element_matches(rule: StrideRule, element: DfdElement, flows: list[DataFlow], kinds: Mapping[str, str]) -> bool:
    if rule.applies_to != element.kind:
        return False
    inbound = [flow for flow in flows if flow.target == element.id]
    outbound = [flow for flow in flows if flow.source == element.id]
    checks = [
        rule.component_kinds is None or element.component_kind in rule.component_kinds,
        rule.has_inbound is None or bool(inbound) == rule.has_inbound,
        rule.inbound_crossing is None or any(flow.crosses_boundary for flow in inbound) == rule.inbound_crossing,
        rule.inbound_mode is None or any(flow.mode == rule.inbound_mode for flow in inbound),
        rule.has_outbound is None or bool(outbound) == rule.has_outbound,
        rule.outbound_mode is None or any(flow.mode == rule.outbound_mode for flow in outbound),
        rule.outbound_to is None or any(kinds.get(flow.target) in rule.outbound_to for flow in outbound),
        rule.min_classification is None or _level(inbound + outbound) >= CLASSIFICATION_LEVELS[rule.min_classification],
    ]
    return all(checks)


def _flow_matches(rule: StrideRule, flow: DataFlow, kinds: Mapping[str, str]) -> bool:
    if rule.applies_to != "flow":
        return False
    checks = [
        rule.crosses_boundary is None or flow.crosses_boundary == rule.crosses_boundary,
        rule.protocols is None or flow.protocol.strip().lower() in rule.protocols,
        rule.mode is None or flow.mode == rule.mode,
        rule.source_kinds is None or kinds.get(flow.source) in rule.source_kinds,
        rule.target_kinds is None or kinds.get(flow.target) in rule.target_kinds,
        rule.min_classification is None
        or CLASSIFICATION_LEVELS[flow.data_classification] >= CLASSIFICATION_LEVELS[rule.min_classification],
    ]
    return all(checks)


def candidate_threats(
    doc: SecDoc, categories: set[str] | None = None
) -> Iterator[tuple[StrideRule, Literal["element", "flow"], DfdElement | DataFlow]]:
    """(rule, target kind, target) for every rule that applies, by target id then rule id."""
    kinds = {element.id: element.kind for element in doc.elements}
    rules = [rule for rule in stride_rules() if categories is None or rule.stride in categories]
    for element in sorted(doc.elements, key=lambda item: item.id):
        for rule in rules:
            if _element_matches(rule, element, doc.flows, kinds):
                yield rule, "element", element
    for flow in sorted(doc.flows, key=lambda item: item.id):
        for rule in rules:
            if _flow_matches(rule, flow, kinds):
                yield rule, "flow", flow


# --- Mitigation coverage (the security gate) ----------------------------------------------------------------------

IN_FORCE = frozenset({"implemented", "verified"})


def threat_state(threat: Threat, mitigations: list[Mitigation]) -> str:
    """unassessed, mitigated (a control is implemented or verified), accepted_risk, planned or unmitigated."""
    linked = [item for item in mitigations if threat.id in item.threat_ids]
    if any(item.status in IN_FORCE for item in linked):
        return "mitigated"
    if any(item.status == "accepted_risk" and item.rationale.strip() for item in linked):
        return "accepted_risk"
    if threat.cvss_score is None:
        return "unassessed"
    return "planned" if linked else "unmitigated"


def coverage(doc: SecDoc) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for threat in sorted(doc.threats, key=lambda item: (-(item.cvss_score or 0), item.id)):
        rows.append(
            {
                "threat_id": threat.id,
                "title": threat.title,
                "stride": threat.stride,
                "cvss_score": threat.cvss_score,
                "severity": threat.severity,
                "state": threat_state(threat, doc.mitigations),
                "mitigation_ids": [item.id for item in doc.mitigations if threat.id in item.threat_ids],
            }
        )
    high = [row for row in rows if row["cvss_score"] is not None and row["cvss_score"] >= GATE_THRESHOLD]
    handled = [row for row in high if row["state"] in ("mitigated", "accepted_risk")]
    unassessed = [row for row in rows if row["state"] == "unassessed"]
    blockers = [f"{row['threat_id']} is not assessed (no CVSS score): {row['title']}" for row in unassessed]
    blockers += [
        f"{row['threat_id']} ({row['severity']} {row['cvss_score']}) has no implemented mitigation: {row['title']}"
        for row in high
        if row["state"] not in ("mitigated", "accepted_risk")
    ]
    if not doc.threats:
        verdict = "incomplete"
        summary = (
            "No threat model yet: import the DFD with import_dfd_from_arch"
            if not doc.elements
            else "No threats identified yet: run generate_stride_threats"
        )
    elif blockers:
        verdict, summary = (
            "fail",
            f"{len(blockers)} blocker(s): unassessed threats or High/Critical threats without an implemented mitigation",
        )
    else:
        verdict, summary = "pass", f"All {len(high)} High/Critical threat(s) are mitigated or accepted"
    by_state: dict[str, int] = {}
    for row in rows:
        by_state[row["state"]] = by_state.get(row["state"], 0) + 1
    return {
        "verdict": verdict,
        "summary": summary,
        "blockers": blockers,
        "threshold": GATE_THRESHOLD,
        "threats": len(rows),
        "high_or_critical": len(high),
        "handled_high_or_critical": len(handled),
        "coverage_percent": round(100 * len(handled) / len(high), 1) if high else None,
        "by_state": dict(sorted(by_state.items())),
        "ranking": rows,
    }


def gate_signal(card: dict[str, Any]) -> GateSignal:
    return GateSignal(
        verdict=card["verdict"], summary=card["summary"], blockers=card["blockers"], computed_at=utc_now()
    )


# --- API privacy and authentication scan --------------------------------------------------------------------------

_SECRET_EXACT = frozenset(
    {"password", "passwd", "pwd", "secret", "token", "apikey", "accesstoken", "refreshtoken", "idtoken",
     "privatekey", "clientsecret", "cvv", "cvc", "pin", "otp", "sessionid"}
)  # fmt: skip
_SECRET_PARTS = ("password", "secret", "privatekey", "apikey", "accesstoken", "refreshtoken")
_PII_EXACT = frozenset(
    {"email", "phone", "mobile", "ssn", "dob", "dateofbirth", "birthdate", "address", "postcode", "zipcode",
     "passport", "nationalid", "taxid", "iban", "cardnumber", "creditcard", "pan", "firstname", "lastname",
     "fullname", "ipaddress", "geolocation"}
)  # fmt: skip
_PII_PARTS = (
    "email",
    "phone",
    "ssn",
    "passport",
    "iban",
    "cardnumber",
    "creditcard",
    "birth",
    "nationalid",
    "taxid",
    "address",
)
_AUTH_PATH = re.compile(r"(login|logout|signin|sign-in|token|auth|password|otp|session)", re.IGNORECASE)

SCAN_RULES: dict[str, tuple[str, str]] = {
    "PII-001": ("high", "Secret sent in a query parameter (URLs are logged and cached)"),
    "PII-002": ("medium", "Personal data sent in a query parameter (URLs are logged and cached)"),
    "PII-003": ("high", "Public operation returns personal data"),
    "PII-004": ("high", "Response exposes a secret field"),
    "AUTH-001": ("high", "State-changing operation without authentication"),
    "AUTH-002": ("high", "Public operation accepts personal data or secrets"),
    "AUTH-003": ("medium", "The spec declares no security scheme"),
    "AUTH-004": ("medium", "API key passed in the query string"),
    "AUTH-005": ("medium", "HTTP Basic authentication sends reusable credentials with every request"),
    "RATE-001": ("low", "Public operation declares no rate limiting (429 response)"),
    "RATE-002": ("medium", "Authentication operation declares no rate limiting (429 response): brute force"),
    "TLS-001": ("medium", "Server URL uses plain http"),
}


def classify_field(name: str) -> Literal["secret", "pii"] | None:
    normalized = re.sub(r"[^a-z0-9]", "", name.lower())
    if normalized in _SECRET_EXACT or any(part in normalized for part in _SECRET_PARTS):
        return "secret"
    if normalized in _PII_EXACT or any(part in normalized for part in _PII_PARTS):
        return "pii"
    return None


def sensitive_fields(openapi: dict[str, Any], schema: Any, where: str = "$", depth: int = 0) -> list[tuple[str, str]]:
    """(JSON path, class) of every secret or personal-data property in a schema, refs followed."""
    schema = resolve_ref(openapi, schema)
    if not isinstance(schema, dict) or depth > 10:
        return []
    found: list[tuple[str, str]] = []
    for name, child in sorted((schema.get("properties") or {}).items()):
        kind = classify_field(name)
        if kind is not None:
            found.append((f"{where}.{name}", kind))
        found += sensitive_fields(openapi, child, f"{where}.{name}", depth + 1)
    if "items" in schema:
        found += sensitive_fields(openapi, schema["items"], f"{where}[]", depth + 1)
    for keyword in ("allOf", "anyOf", "oneOf"):
        for part in schema.get(keyword) or []:
            found += sensitive_fields(openapi, part, where, depth + 1)
    return sorted(set(found))


def _schema_of(openapi: dict[str, Any], holder: Any) -> list[Any]:
    holder = resolve_ref(openapi, holder)
    content = holder.get("content") if isinstance(holder, dict) else None
    if not isinstance(content, dict):
        return []
    return [media["schema"] for _, media in sorted(content.items()) if isinstance(media, dict) and "schema" in media]


def scan_api(spec_name: str, openapi: dict[str, Any]) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """(findings, inventory of sensitive fields) of one OpenAPI document."""
    findings: list[dict[str, Any]] = []
    inventory: list[dict[str, str]] = []

    def finding(rule_id: str, endpoint: str | None, detail: str) -> None:
        level, message = SCAN_RULES[rule_id]
        row = {"rule_id": rule_id, "severity": level, "spec": spec_name, "message": f"{message}: {detail}"}
        if endpoint is not None:
            row["endpoint"] = endpoint
        findings.append(row)

    schemes = (openapi.get("components") or {}).get("securitySchemes") or {}
    if not schemes:
        finding("AUTH-003", None, "components.securitySchemes is empty")
    for name, scheme in sorted(schemes.items()):
        if isinstance(scheme, dict) and scheme.get("type") == "apiKey" and scheme.get("in") == "query":
            finding("AUTH-004", None, f"scheme {name!r}")
        if (
            isinstance(scheme, dict)
            and scheme.get("type") == "http"
            and str(scheme.get("scheme", "")).lower() == "basic"
        ):
            finding("AUTH-005", None, f"scheme {name!r}")
    for server in openapi.get("servers") or []:
        url = str(server.get("url", "")) if isinstance(server, dict) else ""
        if url.startswith("http://") and not re.match(r"^http://(localhost|127\.0\.0\.1)([:/]|$)", url):
            finding("TLS-001", None, url)
    for method, path, operation in api_operations(openapi):
        ref = endpoint_ref(spec_name, method, path)
        public = is_public(openapi, operation)
        responses = {str(code): value for code, value in (operation.get("responses") or {}).items()}
        for raw in operation.get("parameters") or []:
            parameter = resolve_ref(openapi, raw)
            if not isinstance(parameter, dict):
                continue
            parameter_class = classify_field(str(parameter.get("name", "")))
            if parameter_class is None:
                continue
            location = str(parameter.get("in", ""))
            inventory.append(
                {
                    "endpoint": ref,
                    "location": f"{location} parameter",
                    "field": str(parameter["name"]),
                    "class": parameter_class,
                }
            )
            if location == "query":
                finding(
                    "PII-001" if parameter_class == "secret" else "PII-002",
                    ref,
                    f"query parameter {parameter['name']!r}",
                )
        request_fields = [
            field
            for schema in _schema_of(openapi, operation.get("requestBody"))
            for field in sensitive_fields(openapi, schema)
        ]
        for field, field_class in request_fields:
            inventory.append({"endpoint": ref, "location": "request body", "field": field, "class": field_class})
        if public and request_fields:
            finding("AUTH-002", ref, ", ".join(sorted({field for field, _ in request_fields})))
        for code in sorted(responses):
            if not code.startswith("2"):
                continue
            response_fields = [
                field for schema in _schema_of(openapi, responses[code]) for field in sensitive_fields(openapi, schema)
            ]
            for field, field_class in response_fields:
                inventory.append(
                    {"endpoint": ref, "location": f"response {code}", "field": field, "class": field_class}
                )
            secrets = sorted({field for field, field_class in response_fields if field_class == "secret"})
            personal = sorted({field for field, field_class in response_fields if field_class == "pii"})
            if secrets:
                finding("PII-004", ref, f"response {code}: {', '.join(secrets)}")
            if public and personal:
                finding("PII-003", ref, f"response {code}: {', '.join(personal)}")
        if public and method in MUTATING_METHODS:
            finding("AUTH-001", ref, f"public {method.upper()}")
        if "429" not in responses:
            if _AUTH_PATH.search(path):
                finding("RATE-002", ref, path)
            elif public:
                finding("RATE-001", ref, path)
    order = {"high": 0, "medium": 1, "low": 2}
    findings.sort(key=lambda row: (order[row["severity"]], row.get("endpoint", ""), row["rule_id"], row["message"]))
    return findings, inventory
