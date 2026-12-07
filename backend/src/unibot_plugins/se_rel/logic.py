"""Deterministic release logic: semantic versions, the release gate, changelog entries, rollout and rollback plans."""

from __future__ import annotations

import math
import re
from typing import Any

from unibot_plugins.se_rel.models import GateCheck, Migration, ReleaseDoc, RolloutStage, Waiver
from unibot_plugins.sekit import SeError
from unibot_plugins.sekit.contracts import STAGE_GATES, RequirementDiff, Slo, StageGates

# Path-safe semantic versions: no build metadata, lowercase pre-release.
SEMVER_PATTERN = r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)(-[0-9a-z][0-9a-z.-]*)?$"
_SEMVER = re.compile(SEMVER_PATTERN)
CHECK_IDS = tuple(f"{stage}.{gate}" for stage, (_path, gate) in STAGE_GATES.items())


def parse_version(version: str) -> tuple[int, int, int, str]:
    match = _SEMVER.fullmatch(version)
    if match is None:
        raise SeError(f"Version {version!r} is not a semantic version like 1.4.0 or 2.0.0-rc.1")
    return int(match[1]), int(match[2]), int(match[3]), (match[4] or "")[1:]


def version_key(version: str) -> tuple[int, int, int, int, str]:
    major, minor, patch, pre = parse_version(version)
    return major, minor, patch, 0 if pre else 1, pre  # a pre-release sorts before its release


def bump(version: str, level: str) -> str:
    major, minor, patch, pre = parse_version(version)
    if level == "major":
        return f"{major + 1}.0.0"
    if level == "minor":
        return f"{major}.{minor + 1}.0"
    if level == "patch":
        return f"{major}.{minor}.{patch}" if pre else f"{major}.{minor}.{patch + 1}"
    return version


# --- Release gate -------------------------------------------------------------------------------------------------


def evaluate_gate(
    release: ReleaseDoc,
    evidence: dict[str, tuple[StageGates | None, str | None]],
    required: set[str],
) -> dict[str, Any]:
    """Every stage's check: ``pass``, ``fail``, ``unknown`` (no usable evidence: never a pass) or ``waived``.

    ``evidence`` maps a stage to its parsed main document (None when missing) and a parse error. A failed check
    always blocks; an unknown one blocks when its stage is required. A waiver clears exactly one check.
    """
    waivers: dict[str, Waiver] = {item.check_id: item for item in release.waivers}
    checks: list[GateCheck] = []
    for stage, (path, gate_name) in STAGE_GATES.items():
        check_id = f"{stage}.{gate_name}"
        document, error = evidence.get(stage, (None, None))
        details: dict[str, Any] | None = None
        if error is not None:
            status, detail = "unknown", f"{path} is unreadable: {error}"
        elif document is None:
            status, detail = "unknown", f"No evidence: {path} does not exist"
        elif gate_name not in document.gates:
            status, detail = "unknown", f"{path} has no gates.{gate_name}"
            details = {"path": path, "revision": document.revision}
        else:
            signal = document.gates[gate_name]
            status = {"pass": "pass", "fail": "fail", "incomplete": "unknown"}[signal.verdict]
            detail = signal.summary or signal.verdict
            details = {"path": path, "revision": document.revision, **signal.model_dump()}
        waiver = waivers.get(check_id)
        if waiver is not None and status != "pass":
            status, detail = "waived", f"{detail} (waived by {waiver.approver}: {waiver.justification})"
        is_required = stage in required
        blocking = status == "fail" or (status == "unknown" and is_required)
        checks.append(
            GateCheck(
                check_id=check_id,
                stage=stage,
                status=status,  # type: ignore[arg-type]
                required=is_required,
                blocking=blocking,
                detail=detail,
                evidence=details,
                waiver=waiver if status == "waived" else None,
            )
        )
    blockers = [f"{check.check_id}: {check.status} - {check.detail}" for check in checks if check.blocking]
    unknown = [check.check_id for check in checks if check.status == "unknown"]
    verdict = "blocked" if blockers else ("pass_with_unknowns" if unknown else "pass")
    return {
        "verdict": verdict,
        "checks": checks,
        "blockers": blockers,
        "unknown_checks": unknown,
        "required_gates": sorted(required),
        "input_revisions": {
            STAGE_GATES[stage][0]: (document.revision if document is not None else None)
            for stage, (document, _error) in evidence.items()
        },
    }


# --- Changelog ----------------------------------------------------------------------------------------------------

CHANGELOG_HEADER = (
    "# Changelog\n\n"
    "All notable changes to this project will be documented in this file.\n\n"
    "The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),\n"
    "and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).\n"
)
SECTIONS = ("Added", "Changed", "Deprecated", "Removed", "Fixed", "Security")


def changelog_entry(
    version: str,
    day: str,
    diff: RequirementDiff,
    *,
    deprecated: set[str],
    security: set[str],
    api_additions: list[str],
    breaking_api_changes: list[str],
    fixes: list[str],
) -> tuple[str, dict[str, list[str]]]:
    sections: dict[str, list[str]] = {name: [] for name in SECTIONS}
    for item in diff.added:
        sections["Security" if item.id in security else "Added"].append(f"{item.id} {item.title}")
    for item in diff.modified:
        if item.id in deprecated:
            sections["Deprecated"].append(f"{item.id} {item.title}")
        else:
            target = "Security" if item.id in security else "Changed"
            sections[target].append(f"{item.id} {item.title} ({', '.join(item.fields)})")
    sections["Removed"] += [f"{item.id} {item.title}" for item in diff.removed]
    sections["Added"] += [f"API: {item}" for item in api_additions]
    sections["Changed"] += [f"**BREAKING** API: {item}" for item in breaking_api_changes]
    sections["Fixed"] += fixes
    lines = [f"## [{version}] - {day}"]
    for name in SECTIONS:
        if sections[name]:
            lines += ["", f"### {name}", "", *(f"- {entry}" for entry in sections[name])]
    if not any(sections.values()):
        lines += ["", "No notable changes."]
    return "\n".join(lines) + "\n", {name: entries for name, entries in sections.items() if entries}


def merge_changelog(existing: str | None, version: str, entry: str) -> str:
    """``existing`` with the version's section replaced, or inserted newest-first below ``[Unreleased]``."""
    text = existing if existing and existing.strip() else CHANGELOG_HEADER
    heading = re.compile(r"^## \[(?P<version>[^\]]+)\]", re.M)
    found = list(heading.finditer(text))
    for index, match in enumerate(found):
        if match["version"] == version:
            end = found[index + 1].start() if index + 1 < len(found) else len(text)
            return text[: match.start()] + entry + ("\n" if end < len(text) else "") + text[end:]
    released = [match for match in found if match["version"].lower() != "unreleased"]
    if released:
        position = released[0].start()
        return text[:position] + entry + "\n" + text[position:]
    return text.rstrip("\n") + "\n\n" + entry


# --- Rollout ------------------------------------------------------------------------------------------------------

FAST_BURN, SLOW_BURN = 14.4, 6.0


def rollout_stages(
    traffic: list[float],
    slos: list[Slo],
    *,
    min_bake_minutes: int,
    max_bake_minutes: int,
    stage_budget_percent: float,
) -> tuple[list[RolloutStage], str, list[str]]:
    """Canary stages whose bake time fits the error budget of the strictest SLO.

    A completely broken release at traffic share p spends the error budget B (minutes) at p minutes per minute, so a
    stage may bake for at most stage_budget_percent of B / p before that risk exceeds its share. Bake times are
    clamped to [min_bake_minutes, max_bake_minutes]; the last (100%) stage bakes min_bake_minutes as a watch period.
    """
    if not traffic or traffic[-1] != 100 or any(b <= a for a, b in zip(traffic, traffic[1:], strict=False)):
        raise SeError("Stages must be increasing traffic percentages ending at 100, e.g. [5, 25, 50, 100]")
    warnings: list[str] = []
    strictest = min(slos, key=lambda item: (item.error_budget_minutes, item.id)) if slos else None
    criteria: list[str] = []
    for slo in slos:
        budget_fraction = 1 - slo.target_percent / 100
        fast = round(FAST_BURN * budget_fraction * 100, 6)
        slow = round(SLOW_BURN * budget_fraction * 100, 6)
        criteria.append(f"{slo.id} ({slo.name}): abort if the error rate exceeds {fast}% over 5 min (14.4x burn)")
        criteria.append(f"{slo.id} ({slo.name}): abort if the error rate exceeds {slow}% over the bake time (6x burn)")
    criteria.append("Abort if a post-deploy smoke test of a critical user journey fails")
    criteria.append("Abort if the new version's error rate exceeds twice the stable version's")
    stages = []
    for index, percent in enumerate(traffic, start=1):
        if strictest is None or percent == 100:
            bake = min_bake_minutes
        else:
            affordable = stage_budget_percent / 100 * strictest.error_budget_minutes / (percent / 100)
            bake = max(min_bake_minutes, min(max_bake_minutes, math.floor(affordable)))
            if affordable < min_bake_minutes:
                warnings.append(
                    f"Stage {index} ({percent}%) risks more than {stage_budget_percent}% of {strictest.id}'s error budget "
                    f"in its {min_bake_minutes} min minimum bake; consider a smaller traffic step"
                )
        stages.append(RolloutStage(stage=index, traffic_percent=percent, bake_minutes=bake, abort_criteria=criteria))
    if strictest is None:
        warnings.append("No SLO is defined in unibot.se.dfx: abort criteria are generic and bake times are the minimum")
        derivation = f"No SLOs: every stage bakes {min_bake_minutes} min"
    else:
        derivation = (
            f"Strictest SLO {strictest.id} ({strictest.target_percent}% over {strictest.window}, "
            f"{strictest.error_budget_minutes} min budget): bake = clamp({min_bake_minutes}, {max_bake_minutes}, "
            f"{stage_budget_percent}% x budget / traffic share)"
        )
    return stages, derivation, warnings


# --- Rollback -----------------------------------------------------------------------------------------------------


def rollback_steps(
    version: str,
    previous_version: str | None,
    previous_digest: str | None,
    migrations: list[Migration],
    feature_flags: list[str],
) -> list[str]:
    target = previous_version or "the previous release"
    steps = [f"Halt the rollout of {version}: stop promotion and route canary traffic back to the stable version"]
    if feature_flags:
        steps.append(f"Turn off the feature flags of {version}: {', '.join(feature_flags)}")
    steps.append(f"Redeploy {target}" + (f" (artifact {previous_digest})" if previous_digest else ""))
    for migration in reversed(migrations):
        if migration.reversible:
            steps.append(f"Run the down migration of {migration.id} ({migration.kind}): {migration.description}")
        else:
            steps.append(
                f"Do not reverse {migration.id} ({migration.kind}, irreversible): keep it in place and check that "
                f"{target} works with it, or restore the data from the pre-release backup"
            )
    steps.append("Verify: smoke tests of the critical user journeys pass and SLO error rates are back under threshold")
    steps.append("Record the rollback and its cause in the release record and inform the stakeholders")
    return steps
