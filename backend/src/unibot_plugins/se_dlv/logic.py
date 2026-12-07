"""Deterministic delivery logic: the cross-stage trace graph, its audit and impact analysis, the delivery package
digest, the closure checklist and the handover runbook.

The trace graph has one node per artifact of every stage and one edge per link from a downstream artifact to the
upstream artifact it derives from (``CMP-001 -> REQ-001``). *Tracked* edges come from stored trace links and carry
the target's version at link time; *structural* edges come from plain reference fields (a threat's target, a test
case's endpoint, ...). Upstream means following edges, downstream means following them backwards.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from typing import Any

from unibot_plugins.se_dlv.models import DeliveryDoc, ManifestFile, UatSignoff
from unibot_plugins.sekit.contracts import (
    INACTIVE_STATUSES,
    AdrView,
    ApiSpecTrace,
    ArchitectureTrace,
    CodeTrace,
    DfxTrace,
    LinkView,
    PlanTrace,
    ProjectCharter,
    ReleaseView,
    RequirementsDoc,
    SecurityEvidence,
    SecurityTrace,
    VerificationTrace,
    api_operations,
    endpoint_ref,
)

# Artifact kind (id prefix) -> the stage that owns it. Endpoints ('orders:POST /orders') are kind API.
KIND_STAGE: dict[str, str] = {
    "REQ": "req",
    "CMP": "arch",
    "DEP": "arch",
    "ADR": "arch",
    "DFX": "dfx",
    "SLO": "dfx",
    "FM": "dfx",
    "API": "api",
    "THR": "sec",
    "MIT": "sec",
    "TSK": "plan",
    "RSK": "plan",
    "ART": "code",
    "TC": "test",
    "DEF": "test",
    "REL": "rel",
}
STAGES = ("req", "arch", "dfx", "api", "sec", "plan", "code", "test", "rel")
# The columns of the traceability matrix, in lifecycle order.
MATRIX_KINDS = ("CMP", "ADR", "DFX", "SLO", "API", "THR", "MIT", "TSK", "ART", "TC", "REL")
# What every active requirement should reach by delivery: designed, planned, verified and released.
EXPECTED_KINDS = ("CMP", "TSK", "TC", "REL")
# Artifacts that should trace back to at least one requirement (external components are outside the system).
ORPHAN_KINDS = ("CMP", "ADR", "DFX", "SLO", "API", "MIT", "TSK", "ART", "TC", "REL")
_ID = re.compile(r"^([A-Z]{2,4})-(\d+)$")
_SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(?:-([0-9a-z][0-9a-z.-]*))?$")


def kind_of(artifact_id: str) -> str:
    if ":" in artifact_id:
        return "API"
    return artifact_id.split("-", 1)[0]


def stage_of(artifact_id: str) -> str:
    return KIND_STAGE.get(kind_of(artifact_id), "unknown")


def order(artifact_id: str) -> tuple[int, str, int, str]:
    """Sort key: lifecycle stage, then prefix and number ('REQ-2' before 'REQ-10'), then the id."""
    stage = stage_of(artifact_id)
    rank = STAGES.index(stage) if stage in STAGES else len(STAGES)
    match = _ID.fullmatch(artifact_id)
    return (rank, match[1], int(match[2]), "") if match else (rank, kind_of(artifact_id), 0, artifact_id)


def sorted_ids(ids: Iterable[str]) -> list[str]:
    return sorted(set(ids), key=order)


def version_key(version: str) -> tuple[int, int, int, int, str]:
    """Semantic version order; a pre-release sorts before its release, an unparsable version first."""
    match = _SEMVER.fullmatch(version)
    if match is None:
        return (-1, -1, -1, 0, version)
    return int(match[1]), int(match[2]), int(match[3]), 0 if match[4] else 1, match[4] or ""


# --- The trace graph ------------------------------------------------------------------------------------------------


@dataclass
class Node:
    id: str
    kind: str
    stage: str
    path: str
    title: str = ""
    version: int | None = None
    status: str = ""
    # Requirements: their change request origin and source; components: their kind.
    extra: dict[str, Any] = field(default_factory=dict)

    @property
    def active(self) -> bool:
        return self.status not in INACTIVE_STATUSES

    def view(self) -> dict[str, Any]:
        found: dict[str, Any] = {"id": self.id, "kind": self.kind, "stage": self.stage, "title": self.title}
        if self.version is not None:
            found["version"] = self.version
        if self.status:
            found["status"] = self.status
        found["path"] = self.path
        return found


@dataclass(frozen=True)
class Edge:
    source: str
    target: str
    relation: str
    path: str
    # A stored trace link: the target's version when it was made (None when the target did not exist then).
    tracked: bool = False
    linked_version: int | None = None


@dataclass
class Sources:
    """The parsed documents of every stage; a missing or unreadable document is None (``unreadable`` says why)."""

    charter: ProjectCharter | None = None
    requirements: RequirementsDoc | None = None
    architecture: ArchitectureTrace | None = None
    adrs: dict[str, AdrView] = field(default_factory=dict)
    dfx: DfxTrace | None = None
    specs: dict[str, ApiSpecTrace] = field(default_factory=dict)
    security: SecurityTrace | None = None
    plan: PlanTrace | None = None
    code: CodeTrace | None = None
    test: VerificationTrace | None = None
    releases: dict[str, ReleaseView] = field(default_factory=dict)
    unreadable: dict[str, str] = field(default_factory=dict)


class TraceGraph:
    def __init__(self) -> None:
        self.nodes: dict[str, Node] = {}
        self.edges: list[Edge] = []
        self._seen: set[tuple[str, str, str]] = set()

    def add(
        self,
        node: Node,
        links: Iterable[LinkView] = (),
        refs: Iterable[tuple[str | None, str]] = (),
    ) -> None:
        """Add a node with its stored trace links and its plain references (target, relation) not linked already."""
        self.nodes.setdefault(node.id, node)
        linked: set[str] = set()
        for link in links:
            linked.add(link.target)
            self._edge(
                Edge(node.id, link.target, link.relation or "derives_from", node.path, True, link.target_version)
            )
        for target, relation in refs:
            if target and target not in linked:
                self._edge(Edge(node.id, target, relation, node.path))

    def _edge(self, edge: Edge) -> None:
        key = (edge.source, edge.target, edge.relation)
        if key not in self._seen and edge.source != edge.target:
            self._seen.add(key)
            self.edges.append(edge)

    def _walk(self, start: str, *, down: bool) -> set[str]:
        neighbours: dict[str, set[str]] = {}
        for edge in self.edges:
            source, target = (edge.target, edge.source) if down else (edge.source, edge.target)
            neighbours.setdefault(source, set()).add(target)
        found: set[str] = set()
        pending = [start]
        while pending:
            for item in neighbours.get(pending.pop(), ()):
                if item not in found and item != start:
                    found.add(item)
                    pending.append(item)
        return found

    def upstream(self, artifact_id: str) -> set[str]:
        return self._walk(artifact_id, down=False)

    def downstream(self, artifact_id: str) -> set[str]:
        return self._walk(artifact_id, down=True)

    def of_kind(self, kind: str) -> list[Node]:
        return [self.nodes[key] for key in sorted_ids(key for key, node in self.nodes.items() if node.kind == kind)]

    def versions(self) -> dict[str, int]:
        return {key: node.version for key, node in self.nodes.items() if node.version is not None}


def build_graph(sources: Sources) -> TraceGraph:
    graph = TraceGraph()
    if sources.requirements is not None:
        for requirement in sources.requirements.requirements:
            graph.add(
                Node(
                    requirement.id,
                    "REQ",
                    "req",
                    "req/requirements.json",
                    requirement.title,
                    requirement.version,
                    requirement.status,
                    {"origin": requirement.origin, "source": requirement.source, "kind": requirement.kind},
                )  # fmt: skip
            )
    if sources.architecture is not None:
        arch = sources.architecture
        path = "arch/architecture.json"
        for component in arch.components:
            graph.add(Node(component.id, "CMP", "arch", path, component.name, component.version,
                           extra={"kind": component.kind}))  # fmt: skip
        for dependency in arch.dependencies:
            graph.add(
                Node(
                    dependency.id,
                    "DEP",
                    "arch",
                    path,
                    f"{dependency.source} -> {dependency.target}",
                    dependency.version,
                ),  # fmt: skip
                refs=[(dependency.source, "connects"), (dependency.target, "connects")],
            )
        for allocation in arch.allocations:
            for component_id in allocation.component_ids:
                node = graph.nodes.get(component_id) or Node(component_id, "CMP", "arch", path)
                links = [allocation.trace] if allocation.trace is not None else []
                graph.add(node, links, [(allocation.requirement_id, "allocated_to")])
    for adr_path, adr in sources.adrs.items():
        graph.add(
            Node(adr.adr_id, "ADR", "arch", adr_path, adr.title, status=adr.status),
            adr.trace,
            [
                *((item, "decided_for") for item in adr.requirement_ids),
                *((item, "decides") for item in adr.component_ids),
            ],
        )
    if sources.dfx is not None:
        path = "dfx/dfx.json"
        for item in sources.dfx.requirements:
            graph.add(Node(item.id, "DFX", "dfx", path, item.title, item.version, item.status), item.trace,
                      [(item.component_id, "applies_to")])  # fmt: skip
        for slo in sources.dfx.slos:
            graph.add(Node(slo.id, "SLO", "dfx", path, slo.name, slo.version), slo.trace, [(slo.dfx_id, "measures")])
        for mode in sources.dfx.failure_modes:
            graph.add(
                Node(mode.id, "FM", "dfx", path, mode.failure_mode, mode.version), refs=[(mode.dfx_id, "analyzes")]
            )
    for spec_path, spec in sources.specs.items():
        for method, api_path, operation in api_operations(spec.openapi):
            ref = endpoint_ref(spec.name, method, api_path)
            key = f"{method.upper()} {api_path}"
            title = str(operation.get("summary") or operation.get("operationId") or key)
            raw = operation.get("x-trace")
            declared = [str(item) for item in raw] if isinstance(raw, list) else []
            graph.add(
                Node(ref, "API", "api", spec_path, title, status="deprecated" if operation.get("deprecated") else ""),
                [*spec.component_trace, *spec.trace.get(key, [])],
                [(spec.component_id, "part_of"), *((item, "specified_by") for item in declared)],
            )
    if sources.security is not None:
        path = "sec/sec.json"
        for threat in sources.security.threats:
            graph.add(Node(threat.id, "THR", "sec", path, threat.title, threat.version, threat.severity),
                      refs=[(threat.target_id, "threatens")])  # fmt: skip
        for mitigation in sources.security.mitigations:
            graph.add(
                Node(mitigation.id, "MIT", "sec", path, mitigation.title, mitigation.version, mitigation.status),
                mitigation.trace,
                [*((item, "mitigates") for item in mitigation.threat_ids), (mitigation.requirement_id, "implements")],
            )
    if sources.plan is not None:
        path = "plan/plan.json"
        for task in sources.plan.tasks:
            graph.add(
                Node(task.id, "TSK", "plan", path, task.title, task.version, task.status),
                task.trace,
                [(task.origin, "derives_from"), *((item, "depends_on") for item in task.depends_on)],
            )
        for risk in sources.plan.risks:
            graph.add(Node(risk.id, "RSK", "plan", path, risk.title, risk.version, risk.status), risk.trace,
                      [(risk.origin, "derives_from")])  # fmt: skip
    if sources.code is not None:
        for artifact in sources.code.artifacts:
            graph.add(Node(artifact.id, "ART", "code", "code/code.json", artifact.path, artifact.version),
                      artifact.trace, [(artifact.component_id, "implements")])  # fmt: skip
    if sources.test is not None:
        path = "test/test.json"
        for case in sources.test.cases:
            graph.add(
                Node(case.id, "TC", "test", path, case.title, case.version, case.status),
                case.trace,
                [
                    *((item, "verifies") for item in [*case.requirement_ids, *case.dfx_ids, *case.mitigation_ids]),
                    (case.endpoint, "verifies"),
                ],
            )
        for defect in sources.test.defects:
            graph.add(Node(defect.id, "DEF", "test", path, defect.title, defect.version, defect.status),
                      defect.trace, [(defect.case_id, "found_by"), (defect.requirement_id, "concerns")])  # fmt: skip
    for release_path, release in sources.releases.items():
        graph.add(
            Node(release.release_id, "REL", "rel", release_path, release.version, status=release.status),
            release.trace,
            [(item, "releases") for item in release.scope.requirement_ids],
        )
    return graph


def _by_kind(ids: Iterable[str], kinds: Iterable[str]) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {kind: [] for kind in kinds}
    for item in sorted_ids(ids):
        if kind_of(item) in grouped:
            grouped[kind_of(item)].append(item)
    return grouped


def _by_stage(ids: Iterable[str]) -> dict[str, list[str]]:
    grouped: dict[str, list[str]] = {}
    for item in sorted_ids(ids):
        grouped.setdefault(stage_of(item), []).append(item)
    return grouped


def _percent(part: int, whole: int) -> float:
    return round(100.0 * part / whole, 1) if whole else 100.0


def trace_matrix(graph: TraceGraph, *, include_inactive: bool = False) -> dict[str, Any]:
    """One row per requirement: the artifacts of every later stage that derive from it (directly or through other
    artifacts: ``forward``), the artifacts that link to it themselves (``direct``) and where it came from
    (``backward``); plus coverage per artifact kind over the active requirements and the artifact count per stage."""
    rows = []
    active = [node for node in graph.of_kind("REQ") if node.active]
    covered: dict[str, int] = dict.fromkeys(MATRIX_KINDS, 0)
    for node in graph.of_kind("REQ"):
        if not include_inactive and not node.active:
            continue
        forward = _by_kind(graph.downstream(node.id), MATRIX_KINDS)
        if node.active:
            for kind, ids in forward.items():
                covered[kind] += bool(ids)
        rows.append(
            {
                "requirement_id": node.id,
                "title": node.title,
                "status": node.status,
                "version": node.version,
                "forward": forward,
                "direct": sorted_ids(edge.source for edge in graph.edges if edge.target == node.id),
                "backward": {key: node.extra.get(key) or None for key in ("origin", "source")},
                "missing": [kind for kind in EXPECTED_KINDS if not forward[kind]],
            }
        )
    counts = {stage: 0 for stage in STAGES}
    for found in graph.nodes.values():
        if found.stage in counts:
            counts[found.stage] += 1
    return {
        "rows": rows,
        "coverage": {
            kind: {"covered": covered[kind], "total": len(active), "percent": _percent(covered[kind], len(active))}
            for kind in MATRIX_KINDS
        },
        "stage_counts": counts,
        "expected": list(EXPECTED_KINDS),
    }


def link_problems(graph: TraceGraph) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """(broken, suspect): links to artifacts that no longer exist, and stored links whose target changed since."""
    versions = graph.versions()
    broken: list[dict[str, Any]] = []
    suspect: list[dict[str, Any]] = []
    for edge in sorted(graph.edges, key=lambda item: (order(item.source), order(item.target), item.relation)):
        row = {
            "source": edge.source,
            "source_stage": stage_of(edge.source),
            "target": edge.target,
            "target_stage": stage_of(edge.target),
            "relation": edge.relation,
            "path": edge.path,
        }
        if edge.target not in graph.nodes:
            broken.append({**row, "reason": "missing"})
        elif edge.tracked and edge.target in versions:
            current = versions[edge.target]
            if edge.linked_version is None or current > edge.linked_version:
                suspect.append({**row, "reason": "changed", "linked_version": edge.linked_version,
                                "current_version": current})  # fmt: skip
    return broken, suspect


def trace_gaps(graph: TraceGraph) -> dict[str, Any]:
    """Uncovered active requirements per expected kind, orphan artifacts, broken and suspect links."""
    active = [node for node in graph.of_kind("REQ") if node.active]
    forward = {node.id: {kind_of(item) for item in graph.downstream(node.id)} for node in active}
    uncovered = {kind: [node.id for node in active if kind not in forward[node.id]] for kind in EXPECTED_KINDS}
    orphans = []
    for kind in ORPHAN_KINDS:
        for node in graph.of_kind(kind):
            if kind == "CMP" and node.extra.get("kind") == "external":
                continue
            if node.status in {"cancelled", "superseded", "deprecated"}:
                continue
            if not any(kind_of(item) == "REQ" for item in graph.upstream(node.id)):
                orphans.append(node.view())
    broken, suspect = link_problems(graph)
    return {
        "uncovered": uncovered,
        "orphans": orphans,
        "broken_links": broken,
        "suspect_links": suspect,
        "summary": {
            "requirements": len(active),
            "uncovered": sum(len(ids) for ids in uncovered.values()),
            "orphans": len(orphans),
            "broken_links": len(broken),
            "suspect_links": len(suspect),
        },
    }


def impact(graph: TraceGraph, artifact_id: str) -> dict[str, Any]:
    """What ``artifact_id`` depends on (upstream) and what a change to it reaches (downstream), by stage."""
    node = graph.nodes.get(artifact_id)
    upstream = graph.upstream(artifact_id)
    downstream = graph.downstream(artifact_id)
    direct = sorted_ids(edge.source for edge in graph.edges if edge.target == artifact_id)
    requirements = {item for item in {artifact_id, *upstream, *downstream} if kind_of(item) == "REQ"}
    releases = {item for item in downstream if kind_of(item) == "REL"}
    releases |= {edge.source for edge in graph.edges if kind_of(edge.source) == "REL" and edge.target in requirements}
    releases.discard(artifact_id)
    stages = sorted({stage_of(item) for item in downstream}, key=lambda stage: (STAGES + ("unknown",)).index(stage))
    size = len(downstream)
    level = "none" if size == 0 else "low" if size <= 3 else "medium" if size <= 10 else "high"
    return {
        "artifact": node.view()
        if node is not None
        else {"id": artifact_id, "stage": stage_of(artifact_id), "missing": True},  # fmt: skip
        "upstream": _by_stage(upstream),
        "downstream": _by_stage(downstream),
        "direct_dependents": direct,
        "affected_releases": [
            {"release_id": item, "version": graph.nodes[item].title, "status": graph.nodes[item].status}
            for item in sorted(releases, key=lambda key: version_key(graph.nodes[key].title))
            if item in graph.nodes
        ],
        "blast_radius": {"artifacts": size, "stages": stages, "level": level},
    }


# --- The delivery package -------------------------------------------------------------------------------------------


def file_entry(path: str, text: str) -> ManifestFile:
    data = text.encode("utf-8")
    return ManifestFile(path=path, sha256=hashlib.sha256(data).hexdigest(), bytes=len(data))


def package_digest(files: Iterable[ManifestFile]) -> str:
    """One SHA-256 over the sorted ``<sha256>  <path>`` lines (the sha256sum format) of every file."""
    lines = "".join(f"{item.sha256}  {item.path}\n" for item in sorted(files, key=lambda item: item.path))
    return "sha256:" + hashlib.sha256(lines.encode("utf-8")).hexdigest()


def compare_files(recorded: list[ManifestFile], current: list[ManifestFile]) -> dict[str, list[str]]:
    before = {item.path: item for item in recorded}
    after = {item.path: item for item in current}
    return {
        "modified": sorted(key for key in before.keys() & after.keys() if before[key].sha256 != after[key].sha256),
        "missing": sorted(before.keys() - after.keys()),
        "extra": sorted(after.keys() - before.keys()),
    }


# --- UAT and readiness ----------------------------------------------------------------------------------------------


def uat_standing(signoffs: list[UatSignoff], release_version: str | None) -> dict[str, Any]:
    """Each stakeholder's latest verdict on the release: approvals, unresolved rejections and open conditions."""
    latest: dict[str, UatSignoff] = {}
    for item in signoffs:
        if release_version is None or item.release_version == release_version:
            latest[item.stakeholder] = item
    return {
        "approved": sorted(key for key, item in latest.items() if item.verdict == "approved"),
        "rejected": sorted(key for key, item in latest.items() if item.verdict == "rejected"),
        "conditional": sorted(key for key, item in latest.items() if item.verdict == "conditional"),
        "signoffs": [item.id for item in latest.values()],
    }


def check(check_id: str, passed: bool, detail: str) -> dict[str, Any]:
    return {"check_id": check_id, "status": "pass" if passed else "fail", "detail": detail}


def release_checks(release: ReleaseView | None, current_revisions: dict[str, int | None]) -> list[dict[str, Any]]:
    if release is None:
        return [
            check("release.approved", False, "No release: create one with unibot.se.rel and record a 'go' decision"),
            check("release.gate", False, "No release gate result"),
        ]
    approved = check(
        "release.approved",
        release.status == "approved",
        f"{release.release_id} is {release.status or 'unknown'}"
        + ("" if release.status == "approved" else "; record a 'go' decision with unibot.se.rel record_go_no_go"),
    )
    last = release.gate_results[-1] if release.gate_results else None
    if last is None:
        gate = check("release.gate", False, f"{release.release_id} has no recorded gate result (record_gate_result)")
    elif last.verdict != "pass":
        gate = check("release.gate", False, f"{last.id} verdict is {last.verdict}: {'; '.join(last.blockers)}")
    else:
        stale = sorted(
            path
            for path, revision in last.input_revisions.items()
            if path in current_revisions and current_revisions[path] != revision
        )
        gate = check(
            "release.gate",
            not stale,
            f"{last.id} passed"
            + (
                f", but {', '.join(stale)} changed since; record the gate again with record_gate_result"
                if stale
                else ""
            ),
        )
    return [approved, gate]


def delivery_checks(
    delivery: DeliveryDoc | None,
    release_version: str | None,
    runbook_exists: bool,
    integrity: dict[str, Any] | None,
    manifest_release: str | None,
    broken_links: int,
) -> tuple[list[dict[str, Any]], list[str]]:
    """The package, UAT, runbook and trace checks of the closure checklist, and the warnings they raise."""
    warnings: list[str] = []
    checks = []
    if integrity is None:
        checks.append(check("package.assembled", False, "No delivery package: call assemble_delivery_package"))
        checks.append(check("package.integrity", False, "Nothing to verify"))
    else:
        bound = manifest_release is None or release_version is None or manifest_release == release_version
        checks.append(
            check(
                "package.assembled",
                bound,
                f"{integrity['package_id']} ({integrity['file_count']} files)"
                + ("" if bound else f" is bound to release {manifest_release}, not {release_version}"),
            )
        )
        problems = [f"{key}: {', '.join(integrity[key])}" for key in ("modified", "missing", "extra") if integrity[key]]
        if not integrity["manifest_consistent"]:
            problems.insert(0, "the manifest's digest does not match its file list")
        checks.append(
            check(
                "package.integrity",
                integrity["valid"],
                "Every file matches the manifest"
                if integrity["valid"]
                else "; ".join(problems) + " (assemble the package again after the last change)",
            )
        )
    standing = uat_standing(delivery.uat_signoffs if delivery is not None else [], release_version)
    checks.append(
        check(
            "uat.approved",
            bool(standing["approved"]),
            f"Approved by {', '.join(standing['approved'])}"
            if standing["approved"]
            else "No stakeholder approved the release in UAT (record_uat_signoff)",
        )
    )
    checks.append(
        check(
            "uat.no_rejection",
            not standing["rejected"],
            f"Unresolved rejection by {', '.join(standing['rejected'])}: a new approval of theirs resolves it"
            if standing["rejected"]
            else "No unresolved rejection",
        )
    )
    if standing["conditional"]:
        warnings.append(f"Conditional UAT approval by {', '.join(standing['conditional'])}: track the conditions")
    runbook = delivery.runbook if delivery is not None else None
    checks.append(
        check(
            "runbook.generated",
            runbook is not None and runbook_exists,
            f"{runbook.path} ({runbook.digest})"
            if runbook is not None and runbook_exists
            else "No handover runbook: call generate_handover_runbook",
        )
    )
    checks.append(
        check(
            "trace.no_broken_links",
            broken_links == 0,
            "No link points at a missing artifact"
            if broken_links == 0
            else f"{broken_links} link(s) point at missing artifacts (audit_trace_gaps)",
        )
    )
    return checks, warnings


# --- The handover runbook -------------------------------------------------------------------------------------------


def _cell(value: Any) -> str:
    text = "" if value is None else str(value)
    return text.replace("|", "\\|").replace("\n", " ").strip() or "-"


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    return lines + ["| " + " | ".join(_cell(value) for value in row) + " |" for row in rows]


def _missing(path: str) -> list[str]:
    return [f"_Not available: `{path}` does not exist or is unreadable._"]


def render_runbook(
    sources: Sources, release: ReleaseView | None, delivery: DeliveryDoc | None, contacts: list[str]
) -> tuple[str, list[str]]:
    """The handover runbook (Markdown) and the sections it could not fill. Deterministic: it holds no timestamps."""
    gaps: list[str] = []
    charter = sources.charter
    name = charter.name if charter is not None else "Unknown project"
    lines = [f"# Operational handover runbook: {name}", ""]
    lines += [
        "Synthesized by the Solution Delivery Manager (unibot.se.dlv) from the project's documents. "
        "Regenerate it after any change; edit the source documents, not this file.",
        "",
        "## 1. Service overview",
        "",
    ]
    if charter is None:
        gaps.append("overview")
        lines += _missing("project.json")
    else:
        lines.append(charter.description or "_No description._")
        for label, items in (("Goals", charter.goals), ("Stakeholders", charter.stakeholders),
                             ("Constraints", charter.constraints)):  # fmt: skip
            if items:
                lines += ["", f"**{label}:**", "", *(f"- {item}" for item in items)]

    lines += ["", "## 2. Release", ""]
    if release is None:
        gaps.append("release")
        lines += ["_No release: create one with unibot.se.rel._"]
    else:
        last_gate = release.gate_results[-1] if release.gate_results else None
        decision = release.decisions[-1] if release.decisions else None
        lines += _table(
            ["Field", "Value"],
            [
                ["Release", release.release_id],
                ["Status", release.status],
                ["Build", release.scope.build_digest],
                ["Requirements baseline", release.scope.baseline_tag],
                ["APIs", ", ".join(release.scope.apis)],
                ["Requirements", ", ".join(release.scope.requirement_ids)],
                ["Last gate", f"{last_gate.id} {last_gate.verdict}" if last_gate else None],
                ["Decision", f"{decision.decision} by {', '.join(decision.approvers)}" if decision else None],
            ],
        )

    lines += ["", "## 3. Architecture", ""]
    arch = sources.architecture
    if arch is None or not arch.components:
        gaps.append("architecture")
        lines += _missing("arch/architecture.json")
    else:
        lines += _table(
            ["Component", "Name", "Kind", "Layer", "Technology"],
            [
                [item.id, item.name, item.kind, item.layer, ", ".join(item.tech_stack)]
                for item in sorted(arch.components, key=lambda item: order(item.id))
            ],  # fmt: skip
        )
        if arch.dependencies:
            lines += [""] + _table(
                ["Dependency", "From", "To", "Protocol", "Data", "Criticality"],
                [
                    [item.id, item.source, item.target, item.protocol, item.data_classification, item.criticality]
                    for item in sorted(arch.dependencies, key=lambda item: order(item.id))
                ],  # fmt: skip
            )

    dfx = sources.dfx
    lines += ["", "## 4. Service level objectives", ""]
    if dfx is None or not dfx.slos:
        gaps.append("slos")
        lines += ["_No SLO is defined (unibot.se.dfx define_slo): agree on alerting thresholds before handover._"]
    else:
        lines += _table(
            ["SLO", "Name", "SLI", "Target %", "Window", "Error budget (min)"],
            [
                [item.id, item.name, item.sli, item.target_percent, item.window, item.error_budget_minutes]
                for item in sorted(dfx.slos, key=lambda item: order(item.id))
            ],  # fmt: skip
        )

    lines += ["", "## 5. Failure modes and responses", ""]
    if dfx is None or not dfx.failure_modes:
        gaps.append("failure_modes")
        lines += ["_No failure mode is analyzed (unibot.se.dfx add_failure_mode)._"]
    else:
        modes = sorted(dfx.failure_modes, key=lambda item: (-item.rpn, order(item.id)))
        lines += _table(
            ["Failure mode", "Component", "Failure", "Effect", "RPN", "Response", "State"],
            [
                [
                    item.id,
                    item.component,
                    item.failure_mode,
                    item.effect,
                    item.rpn,
                    item.mitigation or "none",
                    "unmitigated" if item.unmitigated else "handled",
                ]
                for item in modes
            ],  # fmt: skip
        )

    security = sources.security
    evidence = SecurityEvidence.model_validate(security.model_dump()) if security is not None else None
    lines += ["", "## 6. Security controls", ""]
    if evidence is None:
        gaps.append("security")
        lines += _missing("sec/sec.json")
    else:
        controls = evidence.controls_in_force()
        if controls:
            lines += _table(
                ["Control", "Title", "Status", "Threats", "Owner"],
                [[item.id, item.title, item.status, ", ".join(item.threat_ids), item.owner] for item in controls],
            )
        else:
            lines.append("_No security control is in force._")
        open_threats = evidence.open_high_threats()
        if open_threats:
            lines += ["", "**Open High/Critical threats:**", "",
                      *(f"- {item.id} {item.title} (CVSS {item.cvss_score})" for item in open_threats)]  # fmt: skip

    lines += ["", "## 7. Rollout", ""]
    if release is None or release.rollout_plan is None:
        gaps.append("rollout")
        lines += ["_No rollout plan (unibot.se.rel plan_rollout)._"]
    else:
        stages = release.rollout_plan.stages
        lines += _table(["Stage", "Traffic %", "Bake (min)"],
                        [[item.stage, item.traffic_percent, item.bake_minutes] for item in stages])  # fmt: skip
        criteria = list(dict.fromkeys(criterion for item in stages for criterion in item.abort_criteria))
        if criteria:
            lines += ["", "**Abort criteria:**", "", *(f"- {item}" for item in criteria)]

    lines += ["", "## 8. Rollback", ""]
    if release is None or release.rollback_plan is None:
        gaps.append("rollback")
        lines += ["_No rollback plan (unibot.se.rel create_rollback_plan)._"]
    else:
        plan = release.rollback_plan
        lines += [f"Previous version: {plan.previous_version or 'unknown'}", "", "**Triggers:**", ""]
        lines += [f"- {item}" for item in plan.triggers] + ["", "**Steps:**", ""]
        lines += [f"{index}. {item}" for index, item in enumerate(plan.steps, start=1)]
        if plan.irreversible_migrations:
            lines += ["", f"**Irreversible migrations:** {', '.join(plan.irreversible_migrations)}"]
        if plan.feature_flags:
            lines += ["", f"**Feature flags:** {', '.join(plan.feature_flags)}"]

    lines += ["", "## 9. User acceptance", ""]
    signoffs = [
        item
        for item in (delivery.uat_signoffs if delivery is not None else [])
        if release is None or item.release_version == release.version
    ]
    if not signoffs:
        gaps.append("uat")
        lines += ["_No UAT sign-off is recorded (record_uat_signoff)._"]
    else:
        lines += _table(
            ["Sign-off", "Stakeholder", "Role", "Release", "Verdict", "Conditions"],
            [
                [item.id, item.stakeholder, item.role, item.release_version, item.verdict, "; ".join(item.conditions)]
                for item in signoffs
            ],  # fmt: skip
        )

    lines += ["", "## 10. Contacts", ""]
    owners = sorted(
        {
            *(item.owner for item in (security.mitigations if security is not None else []) if item.owner),
            *(item.owner for item in (sources.plan.tasks if sources.plan is not None else []) if item.owner),
        }
    )
    people = [*(f"Contact: {item}" for item in contacts),
              *(f"Stakeholder: {item}" for item in (charter.stakeholders if charter is not None else [])),
              *(f"Owner: {item}" for item in owners)]  # fmt: skip
    lines += [f"- {item}" for item in people] if people else ["_No contact is known: name the on-call contacts._"]
    if not people:
        gaps.append("contacts")

    lines += ["", "## 11. Open items", ""]
    open_items = []
    if dfx is not None:
        open_items += [f"Unmitigated failure mode {item.id}: {item.failure_mode}"
                       for item in dfx.failure_modes if item.unmitigated]  # fmt: skip
    if evidence is not None:
        open_items += [f"Open threat {item.id}: {item.title}" for item in evidence.open_high_threats()]
    if sources.test is not None:
        open_items += [f"Defect {item.id} ({item.severity}, {item.status}): {item.title}"
                       for item in sources.test.defects
                       if item.status.lower() not in {"closed", "verified", "wont_fix"}]  # fmt: skip
    lines += [f"- {item}" for item in open_items] if open_items else ["None."]
    return "\n".join(lines) + "\n", gaps
