"""unibot.se.rel: the Release Manager AINA's MCP server.

It writes the release records ``se/<project>/release/REL-<version>.json`` and ``se/<project>/release/CHANGELOG.md``
and reads the evidence of the other stages (``contracts.STAGE_GATES``). Missing evidence is ``unknown``, never a
pass. Rollout and rollback plans are plans: nothing is deployed.
"""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path
from typing import Annotated, Any, Literal

from mcp.server.mcpserver import Context, MCPServer
from pydantic import Field

from unibot_plugins.se_rel import logic
from unibot_plugins.se_rel.models import (
    CheckId,
    Decision,
    GateSnapshot,
    Migration,
    ReleaseDoc,
    ReleaseScope,
    RollbackPlan,
    RolloutPlan,
    Stage,
    Waiver,
)
from unibot_plugins.sekit import (
    DESTRUCTIVE,
    READ,
    SEGMENT_PATTERN,
    WRITE,
    ProjectId,
    ProjectStore,
    SeError,
    artifact_id,
    document_lock,
    make_link,
    result,
    safe_segment,
    suspect_links,
    utc_now,
)
from unibot_plugins.sekit.contracts import (
    BASELINES,
    CHANGELOG,
    DFX,
    RELEASES,
    REQUIREMENTS,
    STAGE_GATES,
    TEST,
    Baseline,
    DfxEvidence,
    Requirement,
    RequirementsDoc,
    StageGates,
    TestEvidence,
    diff_requirements,
)

AINA_ID = "unibot.se.rel"
VERSION = "0.1.0"
PACKAGE_DIR = Path(__file__).parent / "package"

mcp = MCPServer(AINA_ID, version=VERSION)

Version = Annotated[
    str, Field(pattern=logic.SEMVER_PATTERN, max_length=64, description="Semantic version, e.g. '1.4.0'.")
]
TagParam = Annotated[str, Field(pattern=SEGMENT_PATTERN, description="A requirements baseline tag, e.g. 'v1'.")]
Items = Annotated[list[Annotated[str, Field(min_length=1, max_length=300)]], Field(max_length=200)]
Person = Annotated[str, Field(min_length=1, max_length=200)]
_RELEASE_FILE = re.compile(r"^REL-(.+)\.json$")
_CLOSED = {"closed", "fixed", "resolved", "verified", "done"}
ALL_STAGES: tuple[Stage, ...] = ("dfx", "test", "sec", "code", "plan")


def _store(ctx: Context, project_id: str) -> ProjectStore:
    return ProjectStore.for_call(ctx, project_id, owner=AINA_ID)


def _path(version: str) -> str:
    logic.parse_version(version)
    return f"{RELEASES}REL-{safe_segment(version, label='version')}.json"


async def _release(store: ProjectStore, version: str) -> ReleaseDoc:
    return await store.require(
        _path(version), ReleaseDoc, missing=f"Release REL-{version} does not exist; create it with create_release"
    )


def _editing(store: ProjectStore, version: str) -> Any:
    return store.edit(_path(version), ReleaseDoc, missing=f"Release REL-{version} does not exist")


def _require_active(release: ReleaseDoc) -> None:
    if release.status == "cancelled":
        raise SeError(f"{release.release_id} is cancelled ({release.cancel_reason}); create a new release instead")


async def _evidence(store: ProjectStore) -> dict[str, tuple[StageGates | None, str | None]]:
    evidence: dict[str, tuple[StageGates | None, str | None]] = {}
    for stage, (path, _gate) in STAGE_GATES.items():
        try:
            evidence[stage] = (await store.read(path, StageGates), None)
        except SeError as exc:
            evidence[stage] = (None, str(exc))
    return evidence


async def _evaluate(store: ProjectStore, release: ReleaseDoc, required_gates: list[Stage] | None) -> dict[str, Any]:
    required: set[str] = set(ALL_STAGES if required_gates is None else required_gates)
    return logic.evaluate_gate(release, await _evidence(store), required)


def _gate_view(evaluation: dict[str, Any]) -> dict[str, Any]:
    return {
        **evaluation,
        "checks": [check.model_dump(mode="json", exclude_none=True) for check in evaluation["checks"]],
    }


async def _baseline(store: ProjectStore, tag: str) -> Baseline:
    safe_segment(tag, label="baseline tag")
    return await store.require(f"{BASELINES}{tag}.json", Baseline, missing=f"Baseline {tag!r} does not exist")


async def _requirements_at(store: ProjectStore, tag: str | None) -> tuple[list[Requirement], str]:
    if tag is not None:
        return (await _baseline(store, tag)).requirements, f"baseline {tag}"
    current = await store.read(REQUIREMENTS, RequirementsDoc)
    return (current.requirements if current is not None else []), "current requirements"


async def _closed_defects(store: ProjectStore) -> list[str]:
    """Closed defects recorded by the test stage, when it has any."""
    try:
        test = await store.read(TEST, TestEvidence)
    except SeError:
        return []
    if test is None:
        return []
    return [f"{item.id} {item.title}".strip() for item in test.defects if item.status.lower() in _CLOSED]


def _summary(release: ReleaseDoc) -> dict[str, Any]:
    last = release.gate_results[-1] if release.gate_results else None
    return {
        "release_id": release.release_id,
        "version": release.version,
        "status": release.status,
        "revision": release.revision,
        "last_gate": {"id": last.id, "verdict": last.verdict} if last else None,
        "decision": release.decisions[-1].decision if release.decisions else None,
    }


# --- Releases -----------------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def create_release(
    project_id: ProjectId,
    version: Version,
    ctx: Context,
    requirement_ids: Annotated[list[Annotated[str, Field(pattern=r"^REQ-\d{3,6}$")]], Field(max_length=1000)]
    | None = None,
    baseline_tag: TagParam | None = None,
    apis: Items | None = None,
    build_digest: Annotated[str, Field(pattern=r"^sha256:[0-9a-f]{64}$")] | None = None,
    notes: Annotated[str, Field(max_length=2000)] = "",
) -> dict[str, Any]:
    """Create release candidate REL-<version> with its scope: requirement ids (default: the active requirements of
    baseline_tag), the requirements baseline, APIs and the build digest (sha256:...). Status starts as 'candidate'.
    Unknown requirement ids are warnings."""
    store = _store(ctx, project_id)
    await store.charter()
    path = _path(version)
    warnings: list[str] = []
    current = await store.read(REQUIREMENTS, RequirementsDoc)
    versions = current.versions() if current is not None else {}
    if baseline_tag is not None:
        baseline = await _baseline(store, baseline_tag)
        if requirement_ids is None:
            requirement_ids = [item.id for item in baseline.requirements if item.active]
    ids = list(dict.fromkeys(requirement_ids or []))
    if not ids:
        warnings.append("The release scope names no requirements")
    warnings += [f"{item} does not exist in the current requirements" for item in ids if item not in versions]
    release = ReleaseDoc(
        project_id=project_id,
        release_id=f"REL-{version}",
        version=version,
        scope=ReleaseScope(requirement_ids=ids, baseline_tag=baseline_tag, apis=apis or [], build_digest=build_digest),
        notes=notes,
        trace=[make_link(item, stage="req", versions=versions, relation="releases") for item in ids],
    )
    async with store.edit(path, ReleaseDoc, create=lambda: release) as saved:
        if saved.revision > 0:
            raise SeError(f"Release REL-{version} already exists; read it with get_release")
    return result(
        store,
        saved.revision,
        release_id=saved.release_id,
        release=_summary(saved),
        scope=saved.scope.model_dump(),
        warnings=warnings,
    )


@mcp.tool(annotations=READ)
async def compute_version_bump(
    project_id: ProjectId,
    current_version: Version,
    ctx: Context,
    from_baseline: TagParam | None = None,
    to_baseline: TagParam | None = None,
    breaking_api_changes: Items | None = None,
    api_additions: Items | None = None,
    bug_fixes: Items | None = None,
) -> dict[str, Any]:
    """Recommend the next semantic version from evidence: breaking API changes or removed functional requirements
    give major; API additions or added/changed functional requirements (requirements diff from_baseline ->
    to_baseline or current) give minor; bug fixes, closed defects or NFR-only changes give patch. Returns the
    evidence behind the level."""
    store = _store(ctx, project_id)
    await store.charter()
    current = await store.read(REQUIREMENTS, RequirementsDoc)
    evidence: dict[str, list[str]] = {"major": [], "minor": [], "patch": []}
    evidence["major"] += [f"breaking API change: {item}" for item in breaking_api_changes or []]
    evidence["minor"] += [f"API addition: {item}" for item in api_additions or []]
    diff_summary = None
    if from_baseline is not None:
        old = (await _baseline(store, from_baseline)).requirements
        new, target = await _requirements_at(store, to_baseline)
        diff = diff_requirements(old, new)
        diff_summary = {"from": from_baseline, "to": target, **diff.model_dump()}
        for item in diff.removed:
            level = "major" if item.kind == "functional" else "patch"
            evidence[level].append(f"removed {item.kind} requirement {item.id} {item.title}")
        for item in diff.added:
            level = "minor" if item.kind == "functional" else "patch"
            evidence[level].append(f"added {item.kind} requirement {item.id} {item.title}")
        for change in diff.modified:
            level = "minor" if change.kind == "functional" else "patch"
            evidence[level].append(f"changed {change.kind} requirement {change.id} ({', '.join(change.fields)})")
    evidence["patch"] += [f"bug fix: {item}" for item in bug_fixes or []]
    evidence["patch"] += [f"closed defect: {item}" for item in await _closed_defects(store)]
    level = next((name for name in ("major", "minor", "patch") if evidence[name]), "none")
    major = logic.parse_version(current_version)[0]
    notes = []
    if level == "major" and major == 0:
        notes.append("In 0.y.z initial development a major bump releases 1.0.0 and declares the public API stable")
    if level == "none":
        notes.append("No evidence of change was found; there is nothing to release")
    return result(
        store,
        current.revision if current is not None else 0,
        current_version=current_version,
        bump=level,
        next_version=logic.bump(current_version, level),
        evidence=evidence,
        requirements_diff=diff_summary,
        notes=notes,
    )


@mcp.tool(annotations=WRITE)
async def generate_changelog(
    project_id: ProjectId,
    version: Version,
    ctx: Context,
    from_baseline: TagParam | None = None,
    to_baseline: TagParam | None = None,
    release_date: Annotated[str, Field(pattern=r"^\d{4}-\d{2}-\d{2}$")] | None = None,
    api_additions: Items | None = None,
    breaking_api_changes: Items | None = None,
    bug_fixes: Items | None = None,
) -> dict[str, Any]:
    """Write the Keep a Changelog entry of release REL-<version> into se/<project>/release/CHANGELOG.md (replacing
    an earlier entry of the same version): requirements added, changed, deprecated and removed between
    from_baseline and to_baseline (default: the release's baseline, else current), API changes, bug fixes and
    closed defects of the test stage, and security changes."""
    store = _store(ctx, project_id)
    release = await _release(store, version)
    _require_active(release)
    old = (await _baseline(store, from_baseline)).requirements if from_baseline is not None else []
    new, target = await _requirements_at(store, to_baseline or release.scope.baseline_tag)
    diff = diff_requirements(old, new)
    deprecated = {item.id for item in new if item.status == "deprecated"}
    security = {item.id for item in new if item.nfr_category == "security"}
    fixes = [*(bug_fixes or []), *await _closed_defects(store)]
    entry, sections = logic.changelog_entry(
        version,
        release_date or date.today().isoformat(),
        diff,
        deprecated=deprecated,
        security=security,
        api_additions=api_additions or [],
        breaking_api_changes=breaking_api_changes or [],
        fixes=fixes,
    )
    async with document_lock(store.project_id, CHANGELOG):
        await store.require_open()
        changelog = logic.merge_changelog(await store.read_text(CHANGELOG), version, entry)
        await store.write_text(CHANGELOG, changelog)
    async with _editing(store, version) as saved:
        _require_active(saved)
        saved.changelog_generated_at = utc_now()
    return result(
        store,
        saved.revision,
        release_id=saved.release_id,
        path=store.name(CHANGELOG),
        compared=f"{from_baseline or 'nothing'} -> {target}",
        sections=sections,
        entry=entry,
    )


# --- Gate ---------------------------------------------------------------------------------------------------------

RequiredGates = Annotated[
    list[Stage],
    Field(max_length=5, description="Stages whose missing evidence blocks the release; default: all five."),
]


@mcp.tool(annotations=READ)
async def evaluate_release_gate(
    project_id: ProjectId, version: Version, ctx: Context, required_gates: RequiredGates | None = None
) -> dict[str, Any]:
    """Evaluate the release gate of REL-<version> from the stages' evidence: DFX scorecard (dfx), test exit
    criteria (test), security mitigation coverage (sec), code quality gate (code) and plan milestones (plan). Each
    check is pass, fail, unknown (evidence missing: never treated as a pass) or waived. Fails always block; unknowns
    block when their stage is in required_gates. Verdict: blocked, pass or pass_with_unknowns."""
    store = _store(ctx, project_id)
    release = await _release(store, version)
    evaluation = await _evaluate(store, release, required_gates)
    return result(store, release.revision, release_id=release.release_id, **_gate_view(evaluation))


@mcp.tool(annotations=WRITE)
async def record_gate_result(
    project_id: ProjectId, version: Version, ctx: Context, required_gates: RequiredGates | None = None
) -> dict[str, Any]:
    """Evaluate the release gate of REL-<version> now and save the result as an evidence snapshot (GATE-001, ...)
    in the release record, with the revision of every input document it used."""
    store = _store(ctx, project_id)
    async with _editing(store, version) as release:
        _require_active(release)
        evaluation = await _evaluate(store, release, required_gates)
        snapshot = GateSnapshot(
            id=artifact_id("GATE", release.next_gate),
            verdict=evaluation["verdict"],
            checks=evaluation["checks"],
            blockers=evaluation["blockers"],
            required_gates=evaluation["required_gates"],
            input_revisions=evaluation["input_revisions"],
            release_revision=release.revision + 1,
        )
        release.next_gate += 1
        release.gate_results.append(snapshot)
    return result(
        store,
        release.revision,
        release_id=release.release_id,
        gate_id=snapshot.id,
        verdict=snapshot.verdict,
        blockers=snapshot.blockers,
        input_revisions=snapshot.input_revisions,
    )


@mcp.tool(annotations=DESTRUCTIVE)
async def override_gate(
    project_id: ProjectId,
    version: Version,
    check_id: CheckId,
    justification: Annotated[str, Field(min_length=20, max_length=1000)],
    approver: Person,
    ctx: Context,
) -> dict[str, Any]:
    """Waive exactly one failing or unknown release gate check of REL-<version> (e.g. 'sec.mitigation_coverage'),
    with a mandatory justification and the approver's name. Every other blocker stays in force. A passing check
    cannot be waived."""
    store = _store(ctx, project_id)
    async with _editing(store, version) as release:
        _require_active(release)
        evaluation = await _evaluate(store, release, None)
        check = next(item for item in evaluation["checks"] if item.check_id == check_id)
        if check.status == "pass":
            raise SeError(f"{check_id} passes; there is nothing to waive")
        release.waivers = [item for item in release.waivers if item.check_id != check_id]
        release.waivers.append(Waiver(check_id=check_id, justification=justification, approver=approver))
    after = await _evaluate(store, release, None)
    return result(
        store,
        release.revision,
        release_id=release.release_id,
        waived=check_id,
        previous_status=check.status,
        remaining_blockers=after["blockers"],
        verdict=after["verdict"],
    )


# --- Plans and decisions ------------------------------------------------------------------------------------------


@mcp.tool(annotations=WRITE)
async def plan_rollout(
    project_id: ProjectId,
    version: Version,
    ctx: Context,
    traffic_percents: Annotated[list[Annotated[float, Field(gt=0, le=100)]], Field(min_length=1, max_length=10)]
    | None = None,
    min_bake_minutes: Annotated[int, Field(ge=5, le=1440)] = 30,
    max_bake_minutes: Annotated[int, Field(ge=5, le=10080)] = 240,
    stage_budget_percent: Annotated[float, Field(gt=0, le=100)] = 10.0,
) -> dict[str, Any]:
    """Plan a canary rollout of REL-<version> (default stages 5%, 25%, 50%, 100%) with bake times and abort criteria
    derived from the SLOs and error budgets of unibot.se.dfx (14.4x and 6x burn-rate thresholds). A plan for people
    and pipelines to follow; nothing is deployed."""
    store = _store(ctx, project_id)
    if min_bake_minutes > max_bake_minutes:
        raise SeError("min_bake_minutes cannot exceed max_bake_minutes")
    dfx = await store.read(DFX, DfxEvidence)
    slos = dfx.slos if dfx is not None else []
    stages, derivation, warnings = logic.rollout_stages(
        traffic_percents or [5, 25, 50, 100],
        slos,
        min_bake_minutes=min_bake_minutes,
        max_bake_minutes=max_bake_minutes,
        stage_budget_percent=stage_budget_percent,
    )
    plan = RolloutPlan(
        stages=stages,
        slo_ids=[item.id for item in slos],
        derivation=derivation,
        dfx_revision=dfx.revision if dfx is not None else None,
    )
    async with _editing(store, version) as release:
        _require_active(release)
        release.rollout_plan = plan
    return result(
        store, release.revision, release_id=release.release_id, rollout_plan=plan.model_dump(), warnings=warnings
    )


@mcp.tool(annotations=WRITE)
async def create_rollback_plan(
    project_id: ProjectId,
    version: Version,
    ctx: Context,
    previous_version: Version | None = None,
    migrations: Annotated[list[Migration], Field(max_length=50)] | None = None,
    feature_flags: Items | None = None,
) -> dict[str, Any]:
    """Create the rollback plan of REL-<version>: triggers (from the rollout abort criteria), ordered steps back to
    previous_version (default: the newest earlier approved release), down migrations in reverse order, and a flag on
    every irreversible schema or data migration that needs a forward fix or a restore instead."""
    store = _store(ctx, project_id)
    warnings: list[str] = []
    others = await _releases(store)
    if previous_version is None:
        candidates = [
            item
            for item in others
            if item.status == "approved" and logic.version_key(item.version) < logic.version_key(version)
        ]
        previous = max(candidates, key=lambda item: logic.version_key(item.version)) if candidates else None
        previous_version = previous.version if previous else None
    else:
        previous = next((item for item in others if item.version == previous_version), None)
    if previous_version is None:
        warnings.append("No earlier approved release is known: name previous_version explicitly")
    items = migrations or []
    irreversible = [item.id for item in items if not item.reversible]
    if irreversible:
        warnings.append(
            f"Irreversible migrations {', '.join(irreversible)}: a rollback cannot restore their state; "
            "verify backups and prefer a forward fix"
        )
    async with _editing(store, version) as release:
        _require_active(release)
        triggers = (
            list(release.rollout_plan.stages[0].abort_criteria)
            if release.rollout_plan is not None
            else ["Any SLO burns its error budget at 14.4x or more over 1 hour"]
        )
        triggers.append("A critical defect is found in production")
        plan = RollbackPlan(
            previous_version=previous_version,
            triggers=triggers,
            steps=logic.rollback_steps(
                version,
                previous_version,
                previous.scope.build_digest if previous is not None else None,
                items,
                feature_flags or [],
            ),
            migrations=items,
            irreversible_migrations=irreversible,
            feature_flags=feature_flags or [],
        )
        release.rollback_plan = plan
    return result(
        store,
        release.revision,
        release_id=release.release_id,
        rollback_plan=plan.model_dump(),
        irreversible_migrations=irreversible,
        warnings=warnings,
    )


@mcp.tool(annotations=WRITE)
async def record_go_no_go(
    project_id: ProjectId,
    version: Version,
    decision: Literal["go", "no_go"],
    approvers: Annotated[list[Person], Field(min_length=1, max_length=20)],
    rationale: Annotated[str, Field(min_length=1, max_length=2000)],
    ctx: Context,
) -> dict[str, Any]:
    """Record the go or no-go decision on REL-<version> with the approvers' names and the rationale. The gate is
    re-evaluated: a 'go' with unwaived blockers is recorded with a warning. Status becomes 'approved' (go) or
    'rejected' (no_go)."""
    store = _store(ctx, project_id)
    async with _editing(store, version) as release:
        _require_active(release)
        evaluation = await _evaluate(store, release, None)
        warnings = (
            [
                f"Decided 'go' with {len(evaluation['blockers'])} unwaived blocker(s): {'; '.join(evaluation['blockers'])}"
            ]
            if decision == "go" and evaluation["blockers"]
            else []
        )
        release.decisions.append(
            Decision(
                decision=decision,
                approvers=approvers,
                rationale=rationale,
                gate_verdict=evaluation["verdict"],
                unwaived_blockers=evaluation["blockers"],
                warnings=warnings,
            )
        )
        release.status = "approved" if decision == "go" else "rejected"
    return result(
        store,
        release.revision,
        release_id=release.release_id,
        status=release.status,
        gate_verdict=evaluation["verdict"],
        unwaived_blockers=evaluation["blockers"],
        warnings=warnings,
    )


@mcp.tool(annotations=DESTRUCTIVE)
async def cancel_release(
    project_id: ProjectId,
    version: Version,
    reason: Annotated[str, Field(min_length=1, max_length=1000)],
    ctx: Context,
) -> dict[str, Any]:
    """Cancel release candidate REL-<version> with a reason. A cancelled release accepts no further gate results,
    plans or decisions; its record is kept."""
    store = _store(ctx, project_id)
    async with _editing(store, version) as release:
        _require_active(release)
        release.status = "cancelled"
        release.cancel_reason = reason
    return result(store, release.revision, release_id=release.release_id, status=release.status, reason=reason)


# --- Reads --------------------------------------------------------------------------------------------------------


async def _releases(store: ProjectStore) -> list[ReleaseDoc]:
    releases = []
    for path in await store.list_paths(RELEASES):
        if _RELEASE_FILE.fullmatch(path.removeprefix(RELEASES)):
            found = await store.read(path, ReleaseDoc)
            if found is not None:
                releases.append(found)
    return sorted(releases, key=lambda item: logic.version_key(item.version))


@mcp.tool(annotations=READ)
async def list_releases(project_id: ProjectId, ctx: Context) -> dict[str, Any]:
    """List the project's releases (REL-*), oldest version first, with status, last gate verdict and decision."""
    store = _store(ctx, project_id)
    releases = await _releases(store)
    return result(
        store,
        max((item.revision for item in releases), default=0),
        release_ids=[item.release_id for item in releases],
        releases=[_summary(item) for item in releases],
    )


@mcp.tool(annotations=READ)
async def get_release(project_id: ProjectId, version: Version, ctx: Context) -> dict[str, Any]:
    """Read release REL-<version>: scope, gate snapshots, waivers, rollout and rollback plans, decisions, and the
    scoped requirements that changed since the release was created (suspect links)."""
    store = _store(ctx, project_id)
    release = await _release(store, version)
    current = await store.read(REQUIREMENTS, RequirementsDoc)
    versions = current.versions() if current is not None else {}
    suspects = [item.model_dump() for item in suspect_links(release.release_id, release.trace, versions)]
    return result(
        store,
        release.revision,
        release_id=release.release_id,
        release=release.model_dump(mode="json", exclude_none=True),
        suspect_links=suspects,
    )
