"""Deterministic test design and evaluation: Given/When/Then case derivation, boundary value analysis and
equivalence partitioning, IPOG pairwise combinations, API contract cases, coverage and the exit criteria gate."""

from __future__ import annotations

import re
from collections.abc import Sequence
from decimal import ROUND_FLOOR, Decimal
from typing import Any

from unibot_plugins.se_test.models import (
    BLOCKING_SEVERITIES,
    MITIGATION_COVERAGE_TARGET,
    REQUIREMENT_COVERAGE_TARGET,
    UNRESOLVED_STATUSES,
    CaseItem,
    RunItem,
    VerificationDoc,
)
from unibot_plugins.sekit import SeError, utc_now
from unibot_plugins.sekit.contracts import (
    DfxItemView,
    GateSignal,
    MitigationView,
    Requirement,
    api_operations,
    endpoint_key,
    endpoint_ref,
    is_public,
    resolve_ref,
)

# --- Given/When/Then derivation -----------------------------------------------------------------------------------

_KINDS = {"security": "security", "performance_efficiency": "performance"}
_PRIORITIES = {"must": "high", "should": "medium", "could": "low", "wont": "low"}


def _phrase(text: str, keyword: str) -> str:
    return re.sub(rf"^\s*{keyword}\b[\s,:]*", "", text.strip(), flags=re.IGNORECASE) or text.strip()


def gwt_cases(requirement: Requirement) -> list[dict[str, Any]]:
    """A positive and a negative case per acceptance criterion of a requirement."""
    kind = "e2e" if requirement.kind == "functional" else _KINDS.get(requirement.nfr_category or "", "integration")
    cases = []
    for index, criterion in enumerate(requirement.acceptance_criteria, start=1):
        given = _phrase(criterion.given, "given")
        when = _phrase(criterion.when, "when")
        then = _phrase(criterion.then, "then")
        common = {"kind": kind, "priority": _PRIORITIES[requirement.priority], "requirement_ids": [requirement.id]}
        cases.append(
            {
                **common,
                "origin": f"gwt:{requirement.id}:{index}:positive",
                "title": f"{requirement.id} AC{index}: {then}"[:300],
                "preconditions": [f"Given {given}"],
                "steps": [f"When {when}"],
                "expected_result": f"Then {then}"[:2000],
            }
        )
        cases.append(
            {
                **common,
                "origin": f"gwt:{requirement.id}:{index}:negative",
                "title": f"{requirement.id} AC{index} negative: {when} when the precondition does not hold"[:300],
                "preconditions": [f"Not given: {given}"],
                "steps": [f"When {when}"],
                "expected_result": (
                    f"The outcome '{then}' does not happen; the system rejects the request or reports the unmet "
                    "precondition without side effects"
                )[:2000],
            }
        )
    return cases


# --- Boundary value analysis and equivalence partitioning -------------------------------------------------------


def _decimal(value: float | int) -> Decimal:
    return Decimal(str(value))


def boundary_values(
    kind: str,
    *,
    min_value: float | None = None,
    max_value: float | None = None,
    step: float | None = None,
    min_length: int | None = None,
    max_length: int | None = None,
    values: Sequence[str | int | float | bool] | None = None,
) -> dict[str, Any]:
    """Valid boundaries, nominal and invalid out-of-bound values with their equivalence partitions."""
    if kind in ("integer", "number"):
        if min_value is None or max_value is None:
            raise SeError(f"A {kind} range needs min_value and max_value")
        if min_value > max_value:
            raise SeError(f"min_value {min_value} is greater than max_value {max_value}")
        if kind == "integer" and not (float(min_value).is_integer() and float(max_value).is_integer()):
            raise SeError("An integer range needs whole min_value and max_value")
        size = _decimal(step if step is not None else (1 if kind == "integer" else 0.01))
        if size <= 0 or (kind == "integer" and size != size.to_integral_value()):
            raise SeError("step must be positive (and whole for an integer range)")
        low, high = _decimal(min_value), _decimal(max_value)

        def out(value: Decimal) -> int | float:
            return int(value) if kind == "integer" else float(value)

        nominal = low + ((high - low) / 2 / size).to_integral_value(rounding=ROUND_FLOOR) * size
        valid = sorted({item for item in (low, low + size, high - size, high) if low <= item <= high})
        invalid = [low - size, high + size]
        partitions = [
            {"partition": "below_minimum", "range": f"< {out(low)}", "valid": False, "representative": out(low - size)},
            {"partition": "in_range", "range": f"[{out(low)}, {out(high)}]", "valid": True, "representative": out(nominal)},
            {"partition": "above_maximum", "range": f"> {out(high)}", "valid": False, "representative": out(high + size)},
        ]  # fmt: skip
        valid_values: list[Any] = [out(item) for item in valid]
        nominal_values: list[Any] = [out(nominal)]
        invalid_values: list[Any] = [out(item) for item in invalid]
        details: dict[str, Any] = {"min_value": out(low), "max_value": out(high), "step": out(size)}
    elif kind == "string":
        if max_length is None:
            raise SeError("A string needs max_length (and optionally min_length, default 0)")
        low_length = min_length or 0
        if low_length > max_length:
            raise SeError(f"min_length {low_length} is greater than max_length {max_length}")
        lengths = sorted(
            {n for n in (low_length, low_length + 1, max_length - 1, max_length) if low_length <= n <= max_length}
        )
        bad = [n for n in (low_length - 1, max_length + 1) if n >= 0]

        def sample(length: int) -> dict[str, Any]:
            return {"length": length, "sample": "a" * length if length <= 64 else None}

        valid_values = [sample(n) for n in lengths]
        nominal_values = [sample((low_length + max_length) // 2)]
        invalid_values = [sample(n) for n in bad]
        partitions = (
            [{"partition": "too_short", "range": f"length < {low_length}", "valid": False}] if low_length else []
        )
        partitions += [{"partition": "valid_length", "range": f"{low_length} <= length <= {max_length}", "valid": True},
                       {"partition": "too_long", "range": f"length > {max_length}", "valid": False}]  # fmt: skip
        details = {"min_length": low_length, "max_length": max_length}
    elif kind == "enum":
        if not values:
            raise SeError("An enum needs its values")
        if len({repr(item) for item in values}) != len(values):
            raise SeError("Enum values must be unique")
        valid_values = list(values)
        nominal_values = [values[0]]
        invalid_values = [None]
        first_text = next((item for item in values if isinstance(item, str)), None)
        for candidate in ("", first_text.swapcase() if first_text else None, "__invalid__"):
            if candidate is not None and candidate not in values and candidate not in invalid_values:
                invalid_values.append(candidate)
        partitions = [{"partition": f"value={item!r}", "valid": True, "representative": item} for item in values]
        partitions.append({"partition": "not_a_member", "valid": False, "representative": "__invalid__"})
        details = {"values": list(values)}
    else:
        raise SeError(f"Unknown kind {kind!r}")
    test_values = [{"value": item, "expected": "accept", "technique": "BVA"} for item in valid_values]
    test_values += [{"value": item, "expected": "accept", "technique": "EP"} for item in nominal_values]
    test_values += [{"value": item, "expected": "reject", "technique": "BVA"} for item in invalid_values]
    return {
        "kind": kind,
        **details,
        "valid_boundaries": valid_values,
        "nominal": nominal_values,
        "invalid": invalid_values,
        "partitions": partitions,
        "test_values": test_values,
    }


# --- Pairwise (IPOG) ----------------------------------------------------------------------------------------------


def all_pairs(sizes: Sequence[int]) -> set[tuple[int, int, int, int]]:
    """Every (parameter i, value a, parameter j, value b) with i < j."""
    return {
        (i, a, j, b)
        for i in range(len(sizes))
        for j in range(i + 1, len(sizes))
        for a in range(sizes[i])
        for b in range(sizes[j])
    }


def covered_pairs(rows: Sequence[Sequence[int]]) -> set[tuple[int, int, int, int]]:
    return {(i, row[i], j, row[j]) for row in rows for i in range(len(row)) for j in range(i + 1, len(row))}


def ipog(sizes: Sequence[int]) -> list[list[int]]:
    """A pairwise covering array (value indexes per parameter) by IPOG: start with all pairs of the two largest
    parameters, then add one parameter at a time, first growing rows horizontally (the value covering the most new
    pairs, lowest index on a tie) and then vertically (filling a free slot or adding a row) for uncovered pairs.
    Free slots left at the end take the first value. Fully deterministic."""
    order = sorted(range(len(sizes)), key=lambda index: (-sizes[index], index))
    first, second = order[0], order[1]
    rows: list[dict[int, int | None]] = [
        {first: a, second: b} for a in range(sizes[first]) for b in range(sizes[second])
    ]
    done = [first, second]
    for parameter in order[2:]:
        uncovered = {(other, a, b) for other in done for a in range(sizes[other]) for b in range(sizes[parameter])}
        for row in rows:
            best, best_gain = 0, -1
            for value in range(sizes[parameter]):
                gain = sum(
                    1 for other in done if row.get(other) is not None and (other, row[other], value) in uncovered
                )
                if gain > best_gain:
                    best, best_gain = value, gain
            row[parameter] = best
            uncovered -= {(other, row[other], best) for other in done if row.get(other) is not None}
        for other, a, b in sorted(uncovered):
            if any(row.get(other) == a and row.get(parameter) == b for row in rows):
                continue
            slot = next((row for row in rows if row.get(parameter) == b and row.get(other) is None), None)
            if slot is not None:
                slot[other] = a
            else:
                rows.append({other: a, parameter: b})
        done.append(parameter)
    return [[row.get(index) or 0 for index in range(len(sizes))] for row in rows]


def pairwise(parameters: Sequence[tuple[str, Sequence[Any]]]) -> dict[str, Any]:
    names = [name for name, _ in parameters]
    if len(parameters) < 2:
        raise SeError("Pairwise testing needs at least two parameters")
    if len(set(names)) != len(names):
        raise SeError("Parameter names must be unique")
    for name, values in parameters:
        if not values:
            raise SeError(f"Parameter {name!r} has no values")
        if len({repr(item) for item in values}) != len(values):
            raise SeError(f"Parameter {name!r} has duplicate values")
    sizes = [len(values) for _, values in parameters]
    indexes = ipog(sizes)
    expected = all_pairs(sizes)
    covered = covered_pairs(indexes) & expected
    exhaustive = 1
    for size in sizes:
        exhaustive *= size
    return {
        "parameters": names,
        "rows": [{name: parameters[i][1][row[i]] for i, name in enumerate(names)} for row in indexes],
        "stats": {
            "row_count": len(indexes),
            "exhaustive_combinations": exhaustive,
            "total_pairs": len(expected),
            "covered_pairs": len(covered),
            "pair_coverage_percent": round(100 * len(covered) / len(expected), 2) if expected else 100.0,
            "reduction_percent": round(100 * (1 - len(indexes) / exhaustive), 2),
        },
    }


# --- API contract cases ---------------------------------------------------------------------------------------------


def contract_cases(spec_name: str, openapi: dict[str, Any]) -> list[dict[str, Any]]:
    """Per operation: happy path, invalid payload (400) when it takes a body, unauthenticated (401) when protected
    and not found (404) when it has path parameters; each notes whether the spec documents that response."""
    cases = []
    for method, path, operation in api_operations(openapi):
        ref = endpoint_ref(spec_name, method, path)
        key = endpoint_key(method, path)
        responses = {str(code) for code in operation.get("responses") or {}}
        success = min((code for code in responses if code.startswith("2")), default="2xx")
        ids = [str(item) for item in operation.get("x-trace") or []]
        parameters = [resolve_ref(openapi, item) for item in operation.get("parameters") or []]
        path_parameters = [
            str(item.get("name")) for item in parameters if isinstance(item, dict) and item.get("in") == "path"
        ]
        if not path_parameters:
            path_parameters = re.findall(r"\{([^}]+)\}", path)
        common = {
            "kind": "contract",
            "endpoint": ref,
            "requirement_ids": [item for item in ids if item.startswith("REQ-")],
            "dfx_ids": [item for item in ids if item.startswith("DFX-")],
        }
        variants = [
            ("happy", "high", success, f"{key} succeeds with valid input",
             ["Send a request that satisfies the documented schema" + (" with valid credentials" if not is_public(openapi, operation) else "")],
             f"Status {success}; the response body matches the documented schema"),
        ]  # fmt: skip
        if "requestBody" in operation:
            variants.append(("invalid_payload", "medium", "400", f"{key} rejects an invalid payload",
                             ["Send a body that violates the request schema (missing required field, wrong type)"],
                             "Status 400 with a problem description; nothing is changed"))  # fmt: skip
        if not is_public(openapi, operation):
            variants.append(("unauthenticated", "high", "401", f"{key} rejects a request without credentials",
                             ["Send the request without the Authorization credentials"],
                             "Status 401; no data is returned or changed"))  # fmt: skip
        if path_parameters:
            variants.append(("not_found", "medium", "404", f"{key} reports an unknown resource",
                             [f"Send the request with a {', '.join(path_parameters)} that does not exist"],
                             "Status 404 with a problem description"))  # fmt: skip
        for variant, priority, status, title, steps, expected in variants:
            cases.append(
                {
                    **common,
                    "origin": f"contract:{ref}:{variant}",
                    "title": f"{title} ({spec_name} API)"[:300],
                    "priority": priority,
                    "preconditions": [f"The {spec_name} API is deployed"],
                    "steps": steps,
                    "expected_result": expected,
                    "status": status,
                    "documented": status == "2xx" or status in responses,
                }
            )
    return cases


# --- Results, coverage and the exit criteria ----------------------------------------------------------------------


def current_results(doc: VerificationDoc) -> tuple[RunItem | None, dict[str, tuple[str, str]]]:
    """The latest run, and per case its latest result (status, run id) on the latest run's build: results of
    other builds never count."""
    if not doc.runs:
        return None, {}
    latest = doc.runs[-1]
    found: dict[str, tuple[str, str]] = {}
    for run in reversed(doc.runs):
        if run.build_digest != latest.build_digest:
            continue
        for item in run.results:
            found.setdefault(item.case_id, (item.status, run.id))
    return latest, found


def coverage_rows(
    cases: Sequence[CaseItem], targets: Sequence[tuple[str, str]], field: str, results: dict[str, tuple[str, str]]
) -> list[dict[str, Any]]:
    """Designed coverage (linked cases) and verified coverage (a linked case passed on the current build and none
    failed or is blocked) of (id, title) targets."""
    rows = []
    for target_id, title in targets:
        designed = sorted(case.id for case in cases if target_id in getattr(case, field))
        statuses = {case_id: results.get(case_id, ("not_run", ""))[0] for case_id in designed}
        passed = sorted(case_id for case_id, status in statuses.items() if status == "pass")
        broken = any(status in ("fail", "blocked") for status in statuses.values())
        verified = bool(passed) and not broken
        rows.append(
            {
                "id": target_id,
                "title": title,
                "designed_cases": designed,
                "passed_cases": passed,
                "status": "verified" if verified else ("designed" if designed else "uncovered"),
            }
        )
    return rows


def _summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    designed = sum(1 for row in rows if row["designed_cases"])
    verified = sum(1 for row in rows if row["status"] == "verified")
    return {
        "total": len(rows),
        "designed": designed,
        "verified": verified,
        "designed_percent": round(100 * designed / len(rows), 1) if rows else None,
        "verified_percent": round(100 * verified / len(rows), 1) if rows else None,
    }


def coverage(
    doc: VerificationDoc,
    requirements: Sequence[Requirement],
    dfx_items: Sequence[DfxItemView],
    mitigations: Sequence[MitigationView],
    results: dict[str, tuple[str, str]],
) -> dict[str, Any]:
    stages = {
        "requirements": coverage_rows(doc.cases, [(item.id, item.title) for item in requirements], "requirement_ids",
                                      results),
        "dfx": coverage_rows(doc.cases, [(item.id, item.title) for item in dfx_items], "dfx_ids", results),
        "mitigations": coverage_rows(doc.cases, [(item.id, item.title) for item in mitigations], "mitigation_ids",
                                     results),
    }  # fmt: skip
    return {name: {"summary": _summary(rows), "rows": rows} for name, rows in stages.items()}


def exit_card(
    doc: VerificationDoc,
    requirements: Sequence[Requirement],
    dfx_items: Sequence[DfxItemView],
    mitigations: Sequence[MitigationView],
) -> dict[str, Any]:
    latest, results = current_results(doc)
    counts = {"pass": 0, "fail": 0, "skip": 0, "blocked": 0, "not_run": 0}
    for case in doc.cases:
        counts[results.get(case.id, ("not_run", ""))[0]] += 1
    failing = [
        (case, results[case.id]) for case in doc.cases if results.get(case.id, ("", ""))[0] in ("fail", "blocked")
    ]
    blocking = [
        item for item in doc.defects if item.severity in BLOCKING_SEVERITIES and item.status in UNRESOLVED_STATUSES
    ]
    covered = coverage(doc, requirements, dfx_items, mitigations, results)
    unexecuted = [case.id for case in doc.cases if case.id not in results]
    blockers: list[str] = []
    if latest is None:
        verdict = "incomplete"
        summary = (
            f"No test run recorded: {len(doc.cases)} designed case(s) are not evidence until a run of a build passes"
            if doc.cases
            else "No test cases yet: derive them with derive_gwt_cases or generate_api_contract_tests"
        )
    else:
        blockers += [f"{case.id} {status} in {run_id}: {case.title}" for case, (status, run_id) in failing]
        blockers += [f"{item.id} {item.severity} defect is {item.status}: {item.title}" for item in blocking]
        for name, label, target in (
            ("requirements", "active requirements", REQUIREMENT_COVERAGE_TARGET),
            ("mitigations", "security controls in force", MITIGATION_COVERAGE_TARGET),
        ):
            stage = covered[name]
            percent = stage["summary"]["verified_percent"]
            if percent is not None and percent < target:
                missing = [row["id"] for row in stage["rows"] if row["status"] != "verified"]
                blockers.append(
                    f"Verified coverage of {label} is {percent}% (target {target}%): not verified {', '.join(missing)}"
                )
        short = latest.build_digest[:19]
        if blockers:
            verdict, summary = (
                "fail",
                f"{len(blockers)} blocker(s) on build {short}: failing or blocked cases, open S1/S2 defects or unverified coverage",
            )
        elif unexecuted:
            verdict, summary = "incomplete", f"{len(unexecuted)} case(s) not executed on build {short}"
        else:
            verdict, summary = (
                "pass",
                f"All {len(doc.cases)} case(s) executed on build {short}: no failure, no open S1/S2 defect, coverage met",
            )
    return {
        "verdict": verdict,
        "summary": summary,
        "blockers": blockers,
        "current_build": latest.build_digest if latest else None,
        "latest_run": latest.id if latest else None,
        "cases": len(doc.cases),
        "results": counts,
        "unexecuted_cases": unexecuted,
        "blocking_defects": [item.id for item in blocking],
        "coverage": {name: stage["summary"] for name, stage in covered.items()},
        "targets": {
            "requirements_percent": REQUIREMENT_COVERAGE_TARGET,
            "mitigations_percent": MITIGATION_COVERAGE_TARGET,
        },
    }


def gate_signal(card: dict[str, Any]) -> GateSignal:
    return GateSignal(
        verdict=card["verdict"], summary=card["summary"], blockers=card["blockers"], computed_at=utc_now()
    )
