"""Cross-tier scaling of the entry turn: per-tier points and ordinary least-squares fits ``y = a + b * N``.

The advertised surface grows with the AINAs the entry scope routes to (``N = routable_ainas``); storage work can
also grow with AINAs that are registered but never routed to (uninstalled, suspended, revoked), so repository calls
and SQL statements are fitted against ``N = registered_ainas``.
"""

from __future__ import annotations

from typing import Any

# metric -> (x, where the value is read from a tier's report)
METRICS: dict[str, str] = {
    "entry.tool_count": "routable_ainas",
    "entry.tools_tokens": "routable_ainas",
    "entry.request_tokens": "routable_ainas",
    "entry.repository_calls": "registered_ainas",
    "entry.sql_statements": "registered_ainas",
    "open_scope.repository_calls": "registered_ainas",
}
MIN_TIERS = 3


def tier_point(tier: dict[str, Any]) -> dict[str, int]:
    """The scaling inputs of one tier's report."""
    summary = tier["summary"]
    return {
        "registered_ainas": summary["registered_ainas"],
        "routable_ainas": summary["routable_ainas"],
        "entry.tool_count": summary["entry"]["tool_count"],
        "entry.tools_tokens": summary["entry"]["tools_tokens"],
        "entry.request_tokens": summary["entry"]["request_tokens"],
        "entry.repository_calls": tier["turns"]["entry"]["repository_calls"],
        "entry.sql_statements": tier["sql"]["turns"]["entry"]["sql_statements"],
        "open_scope.repository_calls": summary["open_scope_repository_calls"],
    }


def linear_fit(xs: list[float], ys: list[float]) -> dict[str, float]:
    """Ordinary least squares ``y = a + b * x`` and its coefficient of determination ``r2``.

    A fit with no spread in ``y`` is exact (``r2 = 1``) when every residual is zero.
    """
    if len(xs) != len(ys) or len(set(xs)) < 2:
        raise ValueError("A linear fit needs at least two distinct x values")
    count = len(xs)
    mean_x, mean_y = sum(xs) / count, sum(ys) / count
    sxx = sum((x - mean_x) ** 2 for x in xs)
    sxy = sum((x - mean_x) * (y - mean_y) for x, y in zip(xs, ys, strict=True))
    b = sxy / sxx
    a = mean_y - b * mean_x
    residual = sum((y - (a + b * x)) ** 2 for x, y in zip(xs, ys, strict=True))
    total = sum((y - mean_y) ** 2 for y in ys)
    r2 = 1 - residual / total if total else (1.0 if residual < 1e-9 else 0.0)
    return {"a": round(a, 4), "b": round(b, 4), "r2": round(r2, 6)}


def scaling(tiers: dict[str, dict[str, Any]]) -> dict[str, Any] | None:
    """Per-tier points and a fit per metric, or ``None`` with fewer than three tiers or no spread in ``N``."""
    points = {name: tier_point(tier) for name, tier in tiers.items()}
    if len(points) < MIN_TIERS or len({point["routable_ainas"] for point in points.values()}) < 2:
        return None
    fits = {}
    for metric, x in METRICS.items():
        xs = [float(point[x]) for point in points.values()]
        ys = [float(point[metric]) for point in points.values()]
        fits[metric] = {"x": x, **linear_fit(xs, ys)}
    return {"tiers": points, "fits": fits}
