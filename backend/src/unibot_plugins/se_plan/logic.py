"""Deterministic delivery planning: PERT three-point estimates, the Critical Path Method, capacity-constrained sprint
planning, the 5x5 risk matrix, the milestone gate and the Mermaid Gantt chart."""

from __future__ import annotations

import heapq
import math
import re
from collections.abc import Iterable, Sequence
from datetime import date, datetime, time, timedelta
from statistics import NormalDist
from typing import Any

from unibot_plugins.se_plan.models import (
    CRITICAL_RISK_SCORE,
    OPEN_RISK_STATUSES,
    Milestone,
    PlanDoc,
    Risk,
    Task,
)
from unibot_plugins.sekit import utc_now
from unibot_plugins.sekit.contracts import GateSignal

EPS = 1e-9
CONFIDENCE_LEVELS = (50, 80, 90, 95)


def _round(value: float) -> float:
    return round(value, 4) + 0.0  # + 0.0 turns -0.0 into 0.0


# --- PERT ---------------------------------------------------------------------------------------------------------


def check_estimate(optimistic: float, most_likely: float, pessimistic: float) -> str | None:
    """Why a three-point estimate is invalid (``0 < O <= M <= P``), or None."""
    if not 0 < optimistic <= most_likely <= pessimistic:
        return f"needs 0 < optimistic <= most_likely <= pessimistic (got {optimistic}, {most_likely}, {pessimistic})"
    return None


def pert(optimistic: float, most_likely: float, pessimistic: float) -> dict[str, float]:
    """Beta-PERT: E = (O + 4M + P) / 6, SD = (P - O) / 6."""
    expected = (optimistic + 4 * most_likely + pessimistic) / 6
    std_dev = (pessimistic - optimistic) / 6
    return {"expected": expected, "std_dev": std_dev, "variance": std_dev**2}


def expected_hours(task: Task) -> float:
    """A task's PERT expected duration; 0 while it is not estimated."""
    if not task.estimated:
        return 0.0
    return pert(task.optimistic, task.most_likely, task.pessimistic)["expected"]  # type: ignore[arg-type]


def normal_cdf(value: float) -> float:
    return 0.5 * (1 + math.erf(value / math.sqrt(2)))


def aggregate(rows: Sequence[dict[str, float]], target_hours: float | None) -> dict[str, Any]:
    """Project mean and standard deviation of independent durations in sequence (variances add), the probability
    of finishing within ``target_hours`` (normal approximation, exact CDF via erf) and confidence estimates."""
    mean = sum(row["expected"] for row in rows)
    variance = sum(row["variance"] for row in rows)
    std_dev = math.sqrt(variance)
    probability = None
    z_score = None
    if target_hours is not None:
        if std_dev == 0:
            probability = 1.0 if target_hours >= mean else 0.0
        else:
            z_score = (target_hours - mean) / std_dev
            probability = normal_cdf(z_score)
    confidence = {
        f"p{level}": _round(mean + NormalDist().inv_cdf(level / 100) * std_dev) for level in CONFIDENCE_LEVELS
    }
    return {
        "mean_hours": _round(mean),
        "std_dev_hours": _round(std_dev),
        "variance": _round(variance),
        "target_hours": target_hours,
        "z_score": None if z_score is None else _round(z_score),
        "probability_within_target": None if probability is None else round(probability, 6),
        "confidence_hours": confidence,
    }


# --- Critical Path Method -----------------------------------------------------------------------------------------


def _reaches(start: str, edges: dict[str, list[str]], allowed: set[str]) -> set[str]:
    seen: set[str] = set()
    stack = [item for item in edges[start] if item in allowed]
    while stack:
        node = stack.pop()
        if node in seen:
            continue
        seen.add(node)
        stack += [item for item in edges[node] if item in allowed and item not in seen]
    return seen


def find_cycles(nodes: Iterable[str], successors: dict[str, list[str]]) -> list[list[str]]:
    """One concrete cycle (first node repeated at the end) per strongly connected component that has one."""
    pool = set(nodes)
    reach = {node: _reaches(node, successors, pool) for node in sorted(pool)}
    cycles: list[list[str]] = []
    assigned: set[str] = set()
    for node in sorted(pool):
        if node in assigned or node not in reach[node]:
            continue
        component = {other for other in reach[node] if node in reach[other]} | {node}
        assigned |= component
        path, position, current = [node], {node: 0}, node
        while True:
            current = min(item for item in successors[current] if item in component)
            if current in position:
                cycles.append(path[position[current] :] + [current])
                break
            position[current] = len(path)
            path.append(current)
    return cycles


def critical_path(tasks: Sequence[tuple[str, float, Sequence[str]]]) -> dict[str, Any]:
    """CPM forward and backward pass over (id, duration, depends_on). Dependencies on unknown ids are reported and
    ignored; a dependency cycle is reported (``acyclic`` false) instead of scheduled."""
    ids = {task_id for task_id, _, _ in tasks}
    duration = {task_id: float(hours) for task_id, hours, _ in tasks}
    predecessors: dict[str, list[str]] = {}
    successors: dict[str, list[str]] = {task_id: [] for task_id in ids}
    dangling: list[dict[str, str]] = []
    for task_id, _, depends_on in tasks:
        known = sorted({item for item in depends_on if item in ids})
        dangling += [{"task_id": task_id, "depends_on": item} for item in sorted(set(depends_on) - ids)]
        predecessors[task_id] = known
        for item in known:
            successors[item].append(task_id)
    for items in successors.values():
        items.sort()
    indegree = {task_id: len(predecessors[task_id]) for task_id in ids}
    ready = [task_id for task_id in ids if indegree[task_id] == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        node = heapq.heappop(ready)
        order.append(node)
        for item in successors[node]:
            indegree[item] -= 1
            if indegree[item] == 0:
                heapq.heappush(ready, item)
    if len(order) < len(ids):
        cycles = find_cycles(ids - set(order), successors)
        in_cycles = sorted({node for cycle in cycles for node in cycle})
        return {
            "acyclic": False,
            "cycles": cycles,
            "cycle_task_ids": in_cycles,
            "blocked_task_ids": sorted(ids - set(order) - set(in_cycles)),
            "dangling_dependencies": dangling,
        }
    early_start: dict[str, float] = {}
    early_finish: dict[str, float] = {}
    for node in order:
        early_start[node] = max((early_finish[item] for item in predecessors[node]), default=0.0)
        early_finish[node] = early_start[node] + duration[node]
    project = max(early_finish.values(), default=0.0)
    late_start: dict[str, float] = {}
    late_finish: dict[str, float] = {}
    for node in reversed(order):
        late_finish[node] = min((late_start[item] for item in successors[node]), default=project)
        late_start[node] = late_finish[node] - duration[node]
    rows = []
    critical: list[str] = []
    for node in order:
        total_float = late_start[node] - early_start[node]
        free_float = min((early_start[item] for item in successors[node]), default=project) - early_finish[node]
        is_critical = abs(total_float) < EPS
        if is_critical:
            critical.append(node)
        rows.append(
            {
                "task_id": node,
                "duration_hours": _round(duration[node]),
                "early_start": _round(early_start[node]),
                "early_finish": _round(early_finish[node]),
                "late_start": _round(late_start[node]),
                "late_finish": _round(late_finish[node]),
                "total_float": _round(total_float),
                "free_float": _round(free_float),
                "critical": is_critical,
            }
        )
    path: list[str] = []
    starts = [node for node in critical if abs(early_start[node]) < EPS]
    current = min(starts) if starts else None
    while current is not None:
        path.append(current)
        following = [
            item
            for item in successors[current]
            if item in critical and abs(early_start[item] - early_finish[current]) < EPS
        ]
        current = min(following) if following else None
    return {
        "acyclic": True,
        "project_duration_hours": _round(project),
        "topological_order": order,
        "schedule": rows,
        "critical_task_ids": critical,
        "critical_path": path,
        "dangling_dependencies": dangling,
    }


def schedule_of(doc: PlanDoc) -> dict[str, Any]:
    return critical_path([(task.id, expected_hours(task), task.depends_on) for task in doc.tasks])


# --- Sprint planning ----------------------------------------------------------------------------------------------


def plan_sprints(
    tasks: Sequence[Task], capacity_hours: float, max_sprints: int | None, floats: dict[str, float]
) -> tuple[list[tuple[list[str], float]], list[dict[str, str]]]:
    """Greedy capacity-constrained topological scheduling of the unfinished tasks.

    Sprint by sprint, the eligible task (every dependency done or already scheduled) with the least total float,
    then the lowest id, that still fits the remaining capacity is taken, until nothing fits. Returns the sprints
    (task ids, planned hours) and the tasks left unscheduled with the reason.
    """
    known = {task.id for task in tasks}
    done = {task.id for task in tasks if task.status == "done"}
    depends = {task.id: [item for item in task.depends_on if item in known] for task in tasks}
    hours = {task.id: expected_hours(task) for task in tasks}
    remaining = {task.id for task in tasks if task.status != "done"}
    scheduled: set[str] = set()
    sprints: list[tuple[list[str], float]] = []
    while remaining and (max_sprints is None or len(sprints) < max_sprints):
        left, chosen = capacity_hours, []
        while True:
            eligible = sorted(
                (item for item in remaining if all(dep in done or dep in scheduled for dep in depends[item])),
                key=lambda item: (floats.get(item, 0.0), item),
            )
            pick = next((item for item in eligible if hours[item] <= left + EPS), None)
            if pick is None:
                break
            chosen.append(pick)
            scheduled.add(pick)
            remaining.discard(pick)
            left -= hours[pick]
        if not chosen:
            break
        sprints.append((chosen, _round(capacity_hours - left)))
    successors: dict[str, list[str]] = {task_id: [] for task_id in known}
    for task_id, items in depends.items():
        for item in items:
            successors[item].append(task_id)
    cyclic = {node for cycle in find_cycles(remaining, successors) for node in cycle}
    unscheduled = []
    for item in sorted(remaining):
        waiting = [dep for dep in depends[item] if dep not in done and dep not in scheduled]
        if hours[item] > capacity_hours + EPS:
            reason = f"its estimate ({_round(hours[item])} h) exceeds the sprint capacity; split the task"
        elif item in cyclic:
            reason = "it is part of a dependency cycle"
        elif waiting:
            reason = f"it depends on unscheduled tasks {', '.join(waiting)}"
        else:
            reason = f"it does not fit within max_sprints ({max_sprints})"
        unscheduled.append({"task_id": item, "reason": reason})
    return sprints, unscheduled


# --- Risks --------------------------------------------------------------------------------------------------------


def risk_level(score: int) -> str:
    if score >= CRITICAL_RISK_SCORE:
        return "critical"
    if score >= 10:
        return "high"
    if score >= 5:
        return "medium"
    return "low"


def heatmap(risks: Sequence[Risk], top: int) -> dict[str, Any]:
    """The 5x5 probability x impact matrix of the risks that are not closed (impact 5 on the first row)."""
    active = [item for item in risks if item.status != "closed"]
    rows = []
    for impact in range(5, 0, -1):
        cells = []
        for probability in range(1, 6):
            members = sorted(item.id for item in active if item.impact == impact and item.probability == probability)
            score = probability * impact
            cells.append({"probability": probability, "score": score, "level": risk_level(score), "risk_ids": members})
        rows.append({"impact": impact, "cells": cells})
    open_risks = [item for item in risks if item.status in OPEN_RISK_STATUSES]
    by_level = {level: 0 for level in ("critical", "high", "medium", "low")}
    for item in open_risks:
        by_level[risk_level(item.score)] += 1
    by_status: dict[str, int] = {}
    by_owner: dict[str, int] = {}
    for item in risks:
        by_status[item.status] = by_status.get(item.status, 0) + 1
    for item in active:
        owner = item.owner or "unassigned"
        by_owner[owner] = by_owner.get(owner, 0) + 1
    ranked = sorted(active, key=lambda item: (-item.score, item.id))[:top]
    return {
        "matrix": rows,
        "top_risks": [
            {
                "risk_id": item.id,
                "title": item.title,
                "score": item.score,
                "level": risk_level(item.score),
                "status": item.status,
                "owner": item.owner,
                "mitigation_plan": item.mitigation_plan,
            }
            for item in ranked
        ],
        "exposure": {
            "open_risks": len(open_risks),
            "total_open_score": sum(item.score for item in open_risks),
            "by_level": by_level,
            "critical_without_plan": [item.id for item in unplanned_critical(risks)],
        },
        "by_status": dict(sorted(by_status.items())),
        "by_owner": dict(sorted(by_owner.items())),
    }


def unplanned_critical(risks: Sequence[Risk]) -> list[Risk]:
    """Open critical risks (score >= 15) without a mitigation plan."""
    return sorted(
        (
            item
            for item in risks
            if item.status in OPEN_RISK_STATUSES
            and item.score >= CRITICAL_RISK_SCORE
            and not item.mitigation_plan.strip()
        ),
        key=lambda item: item.id,
    )


# --- Milestone gate -----------------------------------------------------------------------------------------------


def milestone_row(milestone: Milestone, tasks: dict[str, Task]) -> dict[str, Any]:
    missing = [item for item in milestone.task_ids if item not in tasks]
    open_tasks = [item for item in milestone.task_ids if item in tasks and tasks[item].status != "done"]
    done = len(milestone.task_ids) - len(missing) - len(open_tasks)
    return {
        "milestone_id": milestone.id,
        "name": milestone.name,
        "target_date": milestone.target_date,
        "required": milestone.required,
        "status": milestone.status,
        "tasks": len(milestone.task_ids),
        "done": done,
        "progress_percent": round(100 * done / len(milestone.task_ids), 1) if milestone.task_ids else None,
        "open_task_ids": open_tasks,
        "blocked_task_ids": [item for item in open_tasks if tasks[item].status == "blocked"],
        "unknown_task_ids": missing,
    }


def milestone_card(doc: PlanDoc) -> dict[str, Any]:
    tasks = {task.id: task for task in doc.tasks}
    rows = [milestone_row(item, tasks) for item in sorted(doc.milestones, key=lambda item: item.id)]
    blockers: list[str] = []
    ready: list[str] = []
    for row in rows:
        if not row["required"]:
            continue
        label = f"{row['milestone_id']} {row['name']}"
        open_tasks = row["open_task_ids"] + row["unknown_task_ids"]
        blocked = f"; blocked: {', '.join(row['blocked_task_ids'])}" if row["blocked_task_ids"] else ""
        if row["status"] == "missed":
            blockers.append(f"{label} was missed")
        elif row["status"] == "achieved":
            if open_tasks:
                blockers.append(f"{label} is marked achieved but tasks are not done: {', '.join(open_tasks)}")
        elif open_tasks:
            blockers.append(
                f"{label} is not achieved: {len(open_tasks)} required task(s) not done ({', '.join(open_tasks)}){blocked}"
            )
        else:
            ready.append(f"{label}: every required task is done; mark it achieved with define_milestone")
    blockers += [
        f"{item.id} critical risk (score {item.score}) has no mitigation plan: {item.title}"
        for item in unplanned_critical(doc.risks)
    ]
    required = [row for row in rows if row["required"]]
    if not rows:
        verdict, summary = "incomplete", "No milestones yet: define them with define_milestone"
    elif blockers:
        verdict, summary = (
            "fail",
            f"{len(blockers)} blocker(s): open milestone tasks, missed milestones or unplanned critical risks",
        )
    elif not required:
        verdict, summary = "incomplete", "No required milestone: mark the delivery milestones as required"
    elif ready:
        verdict, summary = "incomplete", f"{len(ready)} required milestone(s) ready but not marked achieved"
    else:
        verdict, summary = "pass", f"All {len(required)} required milestone(s) achieved with every task done"
    return {
        "verdict": verdict,
        "summary": summary,
        "blockers": blockers,
        "ready_to_achieve": ready,
        "milestones": rows,
        "critical_risks_without_plan": [item.id for item in unplanned_critical(doc.risks)],
    }


def gate_signal(card: dict[str, Any]) -> GateSignal:
    return GateSignal(
        verdict=card["verdict"], summary=card["summary"], blockers=card["blockers"], computed_at=utc_now()
    )


# --- Gantt --------------------------------------------------------------------------------------------------------


def label(text: str) -> str:
    """Text Mermaid Gantt lines accept: no ':', ';' or '#', one line."""
    return re.sub(r"\s+", " ", re.sub(r"[:;#]", " ", text)).strip() or "untitled"


def alias(item_id: str) -> str:
    return item_id.replace("-", "").lower()


def render_gantt(title: str, doc: PlanDoc, schedule: dict[str, Any], start: date, hours_per_day: float) -> str:
    """A Mermaid Gantt chart of the CPM early schedule: one section per milestone (a task under the first milestone
    that lists it), then unassigned tasks; critical tasks are marked crit, done tasks done, started tasks active."""
    origin = datetime.combine(start, time())

    def at(hours: float) -> str:
        moment = origin + timedelta(minutes=round(hours / hours_per_day * 1440))
        return moment.strftime("%Y-%m-%d %H:%M")

    rows = {row["task_id"]: row for row in schedule["schedule"]}
    tasks = {task.id: task for task in doc.tasks}
    critical = set(schedule["critical_task_ids"])
    lines = [
        "gantt",
        f"    title {label(title)}",
        "    dateFormat YYYY-MM-DD HH:mm",
        "    axisFormat %Y-%m-%d",
    ]
    placed: set[str] = set()
    milestones = sorted(doc.milestones, key=lambda item: item.id)
    groups: list[tuple[str, list[str]]] = []
    for milestone in milestones:
        members = [item for item in milestone.task_ids if item in tasks and item not in placed]
        placed |= set(members)
        if members:
            groups.append((f"{milestone.id} {milestone.name}", members))
    rest = [task.id for task in doc.tasks if task.id not in placed]
    if rest:
        groups.append(("Unassigned", rest))
    for name, members in groups:
        lines.append(f"    section {label(name)}")
        for task_id in sorted(members, key=lambda item: (rows[item]["early_start"], item)):
            task, row = tasks[task_id], rows[task_id]
            tags = [tag for tag, on in (("crit", task_id in critical), ("done", task.status == "done"),
                                        ("active", task.status == "in_progress")) if on]  # fmt: skip
            lines.append(
                f"    {label(f'{task_id} {task.title}')} :{''.join(f'{tag}, ' for tag in tags)}{alias(task_id)}, "
                f"{at(row['early_start'])}, {at(row['early_finish'])}"
            )
    if milestones:
        lines.append("    section Milestones")
        for milestone in milestones:
            finish = max((rows[item]["early_finish"] for item in milestone.task_ids if item in rows), default=0.0)
            when = f"{milestone.target_date} 00:00" if milestone.target_date else at(finish)
            lines.append(
                f"    {label(f'{milestone.id} {milestone.name}')} :milestone, {alias(milestone.id)}, {when}, 0d"
            )
    return "\n".join(lines) + "\n"
