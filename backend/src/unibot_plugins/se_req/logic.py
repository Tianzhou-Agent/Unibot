"""Deterministic requirements analysis: EARS classification, lint rules, duplicates, NFR classes and WSJF."""

from __future__ import annotations

import re
from collections.abc import Iterable
from itertools import combinations
from typing import Any, Literal

from pydantic import BaseModel

from unibot_plugins.sekit.contracts import Moscow, NfrCategory, Requirement

EarsPattern = Literal[
    "ubiquitous", "event_driven", "state_driven", "optional_feature", "unwanted_behaviour", "complex", "unclassified"
]
Severity = Literal["error", "warning", "info"]

_EARS_KEYWORDS = {
    "when": "event_driven",
    "while": "state_driven",
    "where": "optional_feature",
    "if": "unwanted_behaviour",
}

# Words that make a requirement vague or unverifiable (rule AMB-001).
WEAK_PHRASES = (
    "as soon as possible",
    "and so on",
    "if possible",
    "where possible",
    "as needed",
    "as appropriate",
    "state-of-the-art",
    "high performance",
    "user-friendly",
    "user friendly",
    "approximately",
    "appropriate",
    "appropriately",
    "seamless",
    "seamlessly",
    "intuitive",
    "flexible",
    "robust",
    "efficient",
    "efficiently",
    "adequate",
    "sufficient",
    "reasonable",
    "normally",
    "usually",
    "typically",
    "generally",
    "minimal",
    "minimize",
    "maximize",
    "optimal",
    "optimize",
    "scalable",
    "quickly",
    "quick",
    "fast",
    "easy",
    "easily",
    "simple",
    "several",
    "some",
    "many",
    "few",
    "etc",
    "asap",
    "should",
    "might",
    "could",
)
_WEAK = re.compile(r"(?<![\w-])(" + "|".join(re.escape(phrase) for phrase in WEAK_PHRASES) + r")(?![\w-])", re.I)

RULES: dict[str, tuple[Severity, str]] = {
    "EARS-001": (
        "warning",
        "Not in an EARS pattern; write 'The <system> shall <response>' or start with When/While/Where/If ... then",
    ),
    "AMB-001": ("warning", "Vague or unverifiable wording"),
    "AMB-002": ("warning", "'and/or' is ambiguous; state whether both or either apply"),
    "ATOM-001": ("warning", "More than one 'shall': split it into atomic requirements"),
    "NFR-001": ("error", "Non-functional requirement without a measurable target (no target_metric and no number)"),
    "NFR-002": ("info", "Non-functional requirement without an ISO 25010 category"),
    "AC-001": ("warning", "No acceptance criteria (Given/When/Then)"),
}


class Finding(BaseModel):
    rule_id: str
    severity: Severity
    requirement_id: str
    message: str


def ears_pattern(text: str) -> EarsPattern:
    lowered = " ".join(text.lower().split())
    shall = re.search(r"\bshall\b", lowered)
    if shall is None:
        return "unclassified"
    lead = lowered[: shall.start()]
    clauses = {_EARS_KEYWORDS[word] for word in re.findall(r"(?:^|,\s*|\band\s+)(when|while|where|if)\b", lead)}
    if len(clauses) > 1:
        return "complex"
    if clauses:
        (pattern,) = clauses
        if pattern == "unwanted_behaviour" and not re.search(r"\bthen\b", lead):
            return "unclassified"  # EARS: "If <trigger>, then the <system> shall <response>"
        return pattern  # type: ignore[return-value]
    if re.match(r"the\s+\S+", lead):
        return "ubiquitous"
    return "unclassified"


def measurable(requirement: Requirement) -> bool:
    return bool(requirement.target_metric and requirement.target_metric.strip()) or bool(
        re.search(r"\d", requirement.text)
    )


def lint(requirement: Requirement) -> list[Finding]:
    findings: list[Finding] = []

    def add(rule_id: str, detail: str = "") -> None:
        severity, message = RULES[rule_id]
        findings.append(
            Finding(
                rule_id=rule_id,
                severity=severity,
                requirement_id=requirement.id,
                message=f"{message}{': ' + detail if detail else ''}",
            )
        )

    if ears_pattern(requirement.text) == "unclassified":
        add("EARS-001")
    weak = sorted({match.group(1).lower() for match in _WEAK.finditer(requirement.text)})
    if weak:
        add("AMB-001", ", ".join(weak))
    if re.search(r"\band\s*/\s*or\b", requirement.text, re.I):
        add("AMB-002")
    if len(re.findall(r"\bshall\b", requirement.text, re.I)) > 1:
        add("ATOM-001")
    if requirement.kind == "non_functional":
        if not measurable(requirement):
            add("NFR-001")
        if requirement.nfr_category is None:
            add("NFR-002")
    if not requirement.acceptance_criteria:
        add("AC-001")
    return findings


# --- Duplicates ---------------------------------------------------------------------------------------------------

_STOPWORDS = frozenset(
    "a an and are as at be by can for from has have if in into is it its may must not of on or shall should "
    "that the their then there these this to when where which while will with within system".split()
)


def tokens(text: str) -> frozenset[str]:
    return frozenset(word for word in re.findall(r"[a-z0-9]+", text.lower()) if word not in _STOPWORDS)


def jaccard(left: frozenset[str], right: frozenset[str]) -> float:
    union = left | right
    return len(left & right) / len(union) if union else 0.0


def duplicate_pairs(requirements: list[Requirement], threshold: float) -> list[dict[str, Any]]:
    words = {item.id: tokens(f"{item.title} {item.text}") for item in requirements}
    pairs = []
    for left, right in combinations(requirements, 2):
        similarity = jaccard(words[left.id], words[right.id])
        if similarity >= threshold:
            pairs.append(
                {
                    "first": left.id,
                    "second": right.id,
                    "similarity": round(similarity, 3),
                    "shared_terms": sorted(words[left.id] & words[right.id]),
                }
            )
    return sorted(pairs, key=lambda pair: (-pair["similarity"], pair["first"], pair["second"]))


# --- NFR classification (ISO/IEC 25010) ---------------------------------------------------------------------------

NFR_KEYWORDS: dict[NfrCategory, tuple[str, ...]] = {
    "performance_efficiency": (
        "latency",
        "response time",
        "throughput",
        "p95",
        "p99",
        "millisecond",
        "ms",
        "qps",
        "rps",
        "requests per second",
        "cpu",
        "memory",
        "capacity",
        "load",
        "concurrent",
        "utilization",
    ),
    "reliability": (
        "availability",
        "available",
        "uptime",
        "failover",
        "recover",
        "recovery",
        "rto",
        "rpo",
        "mtbf",
        "mttr",
        "fault",
        "redundant",
        "redundancy",
        "backup",
        "durability",
        "durable",
        "outage",
    ),
    "security": (
        "encrypt",
        "encrypted",
        "encryption",
        "authentication",
        "authenticate",
        "authorization",
        "authorize",
        "password",
        "token",
        "tls",
        "access control",
        "audit",
        "vulnerability",
        "privacy",
        "pii",
        "gdpr",
    ),
    "usability": ("accessible", "accessibility", "wcag", "usability", "learnability", "screen reader", "keyboard"),
    "maintainability": (
        "maintainability",
        "modular",
        "coverage",
        "testable",
        "testability",
        "refactor",
        "logging",
        "logs",
        "monitoring",
        "metrics",
        "tracing",
        "observability",
        "analysable",
        "static analysis",
    ),
    "portability": (
        "portable",
        "portability",
        "deploy",
        "deployment",
        "install",
        "container",
        "kubernetes",
        "platform",
        "browser",
        "cloud",
        "migrate",
        "migration",
    ),
    "compatibility": (
        "interoperable",
        "interoperability",
        "compatible",
        "compatibility",
        "backward",
        "api version",
        "integrate",
        "integration",
        "protocol",
        "coexist",
    ),
    "functional_suitability": ("correct", "correctness", "accuracy", "accurate", "completeness", "precision"),
}

# DFX dimensions that verify each quality characteristic (security is unibot.se.sec's, usability the UX team's).
DFX_DIMENSIONS: dict[NfrCategory, list[str]] = {
    "performance_efficiency": ["performance", "scalability"],
    "reliability": ["reliability", "availability"],
    "maintainability": ["maintainability", "observability", "testability"],
    "portability": ["deployability"],
    "compatibility": ["maintainability"],
    "functional_suitability": ["testability"],
    "security": [],
    "usability": [],
}


def infer_category(requirement: Requirement) -> tuple[NfrCategory | None, dict[str, int]]:
    """The category with the most keyword hits in the title, text and metric (ties: the first in NFR_KEYWORDS)."""
    text = f"{requirement.title} {requirement.text} {requirement.target_metric or ''}".lower()
    hits: dict[str, int] = {}
    for category, keywords in NFR_KEYWORDS.items():
        count = sum(1 for keyword in keywords if re.search(rf"\b{re.escape(keyword)}\b", text))
        if count:
            hits[category] = count
    if not hits:
        return None, hits
    best = max(hits.values())
    category = next(name for name in NFR_KEYWORDS if hits.get(name) == best)
    return category, hits


# --- WSJF and MoSCoW ----------------------------------------------------------------------------------------------

# Should is assigned while the cumulative effort stays within this share of the total; the rest is Could.
SHOULD_CEILING_PERCENT = 80.0


def wsjf(business_value: int, time_criticality: int, risk_reduction: int, size: int) -> float:
    """Weighted Shortest Job First: cost of delay / job size."""
    return round((business_value + time_criticality + risk_reduction) / size, 3)


def assign_moscow(
    scored: Iterable[Requirement], must_budget_percent: float
) -> tuple[dict[str, Moscow], dict[str, Any]]:
    """MoSCoW by WSJF rank: Must while the Must effort fits the budget, then Should, then Could (never Won't)."""
    scores = sorted(
        ((item.id, item.wsjf) for item in scored if item.wsjf is not None),
        key=lambda pair: (-pair[1].score, pair[1].size, pair[0]),
    )
    total = sum(score.size for _, score in scores)
    budget = total * must_budget_percent / 100
    should_ceiling = total * SHOULD_CEILING_PERCENT / 100
    assigned: dict[str, Moscow] = {}
    must_effort = cumulative = 0
    for requirement_id, score in scores:
        if must_effort + score.size <= budget:
            assigned[requirement_id] = "must"
            must_effort += score.size
        elif cumulative + score.size <= should_ceiling:
            assigned[requirement_id] = "should"
        else:
            assigned[requirement_id] = "could"
        cumulative += score.size
    must_percent = round(100 * must_effort / total, 1) if total else 0.0
    summary = {
        "ranking": [requirement_id for requirement_id, _ in scores],
        "total_effort": total,
        "must_effort": must_effort,
        "must_effort_percent": must_percent,
        "must_budget_percent": must_budget_percent,
        "budget_ok": must_percent <= must_budget_percent,
    }
    return assigned, summary
