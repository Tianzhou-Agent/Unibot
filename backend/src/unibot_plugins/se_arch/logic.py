"""Deterministic architecture analyses: dependency graph metrics, layer rules, decision matrices and diagrams."""

from __future__ import annotations

import heapq
from collections.abc import Iterable, Sequence
from typing import Any

from unibot_plugins.se_arch.models import (
    DEFAULT_LAYERS,
    Component,
    Criterion,
    Dependency,
    LayerRules,
    OptionScore,
    QualityAttribute,
    Scenario,
    SensitivityCase,
)

# A component is a "god component" candidate from this many distinct neighbours (fan-in + fan-out) on.
GOD_DEGREE = 6
# ...or from this many declared responsibilities on.
GOD_RESPONSIBILITIES = 8
SENSITIVITY_PERCENTS = (-10, 10)
_RATING = {"H": 3, "M": 2, "L": 1}


# --- Dependency graph ---------------------------------------------------------------------------------------------


def _graph(components: Sequence[Component], dependencies: Sequence[Dependency]) -> dict[str, set[str]]:
    known = {item.id for item in components}
    edges: dict[str, set[str]] = {item.id: set() for item in components}
    for dep in dependencies:
        if dep.source in known and dep.target in known:
            edges[dep.source].add(dep.target)
    return edges


def strongly_connected(edges: dict[str, set[str]]) -> list[list[str]]:
    """Tarjan's strongly connected components (iterative), each sorted, in the order Tarjan completes them."""
    index: dict[str, int] = {}
    low: dict[str, int] = {}
    stack: list[str] = []
    on_stack: set[str] = set()
    found: list[list[str]] = []
    counter = 0
    for root in sorted(edges):
        if root in index:
            continue
        index[root] = low[root] = counter
        counter += 1
        stack.append(root)
        on_stack.add(root)
        work = [(root, iter(sorted(edges[root])))]
        while work:
            node, children = work[-1]
            descended = False
            for child in children:
                if child not in index:
                    index[child] = low[child] = counter
                    counter += 1
                    stack.append(child)
                    on_stack.add(child)
                    work.append((child, iter(sorted(edges[child]))))
                    descended = True
                    break
                if child in on_stack:
                    low[node] = min(low[node], index[child])
            if descended:
                continue
            work.pop()
            if work:
                parent = work[-1][0]
                low[parent] = min(low[parent], low[node])
            if low[node] == index[node]:
                members: list[str] = []
                while True:
                    member = stack.pop()
                    on_stack.discard(member)
                    members.append(member)
                    if member == node:
                        break
                found.append(sorted(members))
    return found


def topological_order(edges: dict[str, set[str]]) -> list[str] | None:
    """Kahn's algorithm (smallest id first among the ready ones); None when the graph has a cycle."""
    incoming = {node: 0 for node in edges}
    for targets in edges.values():
        for target in targets:
            incoming[target] += 1
    ready = [node for node, count in incoming.items() if count == 0]
    heapq.heapify(ready)
    order: list[str] = []
    while ready:
        node = heapq.heappop(ready)
        order.append(node)
        for target in sorted(edges[node]):
            incoming[target] -= 1
            if incoming[target] == 0:
                heapq.heappush(ready, target)
    return order if len(order) == len(edges) else None


def instability(afferent: int, efferent: int) -> float | None:
    """Robert C. Martin's instability I = Ce / (Ca + Ce): 0 is maximally stable, 1 maximally unstable."""
    total = afferent + efferent
    return round(efferent / total, 3) if total else None


def analyze(
    components: Sequence[Component], dependencies: Sequence[Dependency], god_degree: int = GOD_DEGREE
) -> dict[str, Any]:
    edges = _graph(components, dependencies)
    names = {item.id: item.name for item in components}
    afferent: dict[str, set[str]] = {node: set() for node in edges}
    for source, targets in edges.items():
        for target in targets:
            afferent[target].add(source)
    metrics = []
    stability: dict[str, float | None] = {}
    for item in sorted(components, key=lambda component: component.id):
        ca, ce = len(afferent[item.id]), len(edges[item.id])
        stability[item.id] = instability(ca, ce)
        metrics.append(
            {
                "component_id": item.id,
                "name": item.name,
                "fan_in": ca,
                "fan_out": ce,
                "instability": stability[item.id],
            }
        )
    sccs = strongly_connected(edges)
    cycles = sorted(
        (members for members in sccs if len(members) > 1 or members[0] in edges[members[0]]),
        key=lambda members: members[0],
    )
    order = topological_order(edges) if not cycles else None
    god = [
        item.id
        for item in sorted(components, key=lambda component: component.id)
        if len(afferent[item.id]) + len(edges[item.id]) >= god_degree
        or len(item.responsibilities) >= GOD_RESPONSIBILITIES
    ]
    # Stable dependencies principle: depend in the direction of stability (target no less stable than source).
    sdp = []
    for dep in sorted(dependencies, key=lambda item: item.id):
        source_i, target_i = stability.get(dep.source), stability.get(dep.target)
        if source_i is not None and target_i is not None and target_i > source_i:
            sdp.append(
                {
                    "dependency_id": dep.id,
                    "source": dep.source,
                    "target": dep.target,
                    "source_instability": source_i,
                    "target_instability": target_i,
                }
            )
    dangling = sorted(dep.id for dep in dependencies if dep.source not in edges or dep.target not in edges)
    return {
        "components": len(components),
        "dependencies": len(dependencies),
        "metrics": metrics,
        "cycles": [{"component_ids": members, "names": [names[node] for node in members]} for members in cycles],
        "acyclic": not cycles,
        "topological_order": order,
        "build_order": list(reversed(order)) if order is not None else None,
        "orphans": [row["component_id"] for row in metrics if row["fan_in"] == 0 and row["fan_out"] == 0],
        "god_components": god,
        "sdp_violations": sdp,
        "dangling_dependencies": dangling,
    }


# --- Layer rules --------------------------------------------------------------------------------------------------


def default_rules() -> LayerRules:
    return LayerRules(layers=list(DEFAULT_LAYERS))


def check_layers(
    components: Sequence[Component], dependencies: Sequence[Dependency], rules: LayerRules
) -> dict[str, Any]:
    position = {layer: index for index, layer in enumerate(rules.layers)}
    by_id = {item.id: item for item in components}
    exceptions = {(item.source_layer, item.target_layer) for item in rules.allowed_transitions}
    violations: list[dict[str, Any]] = []
    unchecked: list[str] = []
    checked = 0
    for dep in sorted(dependencies, key=lambda item: item.id):
        source, target = by_id.get(dep.source), by_id.get(dep.target)
        if source is None or target is None or source.layer not in position or target.layer not in position:
            unchecked.append(dep.id)
            continue
        checked += 1
        upper, lower = position[source.layer], position[target.layer]
        if (source.layer, target.layer) in exceptions:
            continue
        if upper == lower:
            rule = None if rules.allow_same_layer else "same_layer"
        elif lower < upper:
            rule = "upward_dependency"
        elif rules.mode == "strict" and lower > upper + 1:
            rule = "skips_layer"
        else:
            rule = None
        if rule is None:
            continue
        explanation = {
            "same_layer": "dependencies inside one layer are not allowed",
            "upward_dependency": f"{source.layer} may not depend on the higher layer {target.layer}",
            "skips_layer": f"strict layering: {source.layer} may depend only on {rules.layers[upper + 1]}",
        }[rule]
        violations.append(
            {
                "dependency_id": dep.id,
                "rule": rule,
                "source": dep.source,
                "target": dep.target,
                "source_layer": source.layer,
                "target_layer": target.layer,
                "message": f"{dep.id} {source.name} -> {target.name}: {explanation}",
            }
        )
    return {
        "rules": rules.model_dump(exclude_none=True),
        "checked": checked,
        "violations": violations,
        "unchecked_dependencies": unchecked,
        "unlayered_components": sorted(item.id for item in components if item.layer not in position),
        "conforms": not violations,
    }


# --- Decision matrix ----------------------------------------------------------------------------------------------


def _totals(options: Sequence[OptionScore], weights: dict[str, float]) -> list[tuple[str, float]]:
    total_weight = sum(weights.values())
    totals = [
        (option.name, sum(weight / total_weight * option.scores[name] for name, weight in weights.items()))
        for option in options
    ]
    return sorted(totals, key=lambda row: (-round(row[1], 9), row[0]))


def decision_matrix(criteria: Sequence[Criterion], options: Sequence[OptionScore]) -> dict[str, Any]:
    """Weighted sum (weights normalized to 1) and the winner after each criterion's weight moves by -10% / +10%."""
    weights = {item.name: item.weight for item in criteria}
    ranked = _totals(options, weights)
    winner = ranked[0][0]
    by_name = {option.name: option for option in options}
    scored = []
    for rank, (name, total) in enumerate(ranked, start=1):
        option = by_name[name]
        scored.append(OptionScore(name=name, scores=option.scores, total=round(total, 4), rank=rank))
    sensitivity = []
    for criterion in criteria:
        for percent in SENSITIVITY_PERCENTS:
            changed = {**weights, criterion.name: weights[criterion.name] * (1 + percent / 100)}
            new_winner = _totals(options, changed)[0][0]
            sensitivity.append(
                SensitivityCase(
                    criterion=criterion.name, change_percent=percent, winner=new_winner, flips=new_winner != winner
                )
            )
    total_weight = sum(weights.values())
    return {
        "options": scored,
        "winner": winner,
        "margin": round(ranked[0][1] - ranked[1][1], 4),
        "normalized_weights": {name: round(weight / total_weight, 4) for name, weight in weights.items()},
        "sensitivity": sensitivity,
        "robust": not any(case.flips for case in sensitivity),
    }


# --- Utility tree -------------------------------------------------------------------------------------------------


def ranked_scenarios(attributes: Iterable[QualityAttribute]) -> list[dict[str, Any]]:
    """Scenarios by priority: importance first, then difficulty (H,H before H,M before M,H ...)."""
    rows: list[tuple[QualityAttribute, str, Scenario]] = [
        (attribute, refinement.refinement, scenario)
        for attribute in attributes
        for refinement in attribute.refinements
        for scenario in refinement.scenarios
    ]
    rows.sort(key=lambda row: (-_RATING[row[2].importance], -_RATING[row[2].difficulty], row[2].id))
    return [
        {
            "scenario_id": scenario.id,
            "attribute": attribute.attribute,
            "refinement": refinement,
            "scenario": scenario.scenario,
            "priority": f"({scenario.importance},{scenario.difficulty})",
            "driver": (scenario.importance, scenario.difficulty) in {("H", "H"), ("H", "M"), ("M", "H")},
            "trace": [link.target for link in scenario.trace],
        }
        for attribute, refinement, scenario in rows
    ]


# --- Diagrams -----------------------------------------------------------------------------------------------------

_C4_ELEMENT = {"datastore": "ContainerDb", "cache": "ContainerDb", "queue": "ContainerQueue"}
_FLOW_SHAPE = {
    "datastore": ('[("', '")]'),
    "cache": ('[("', '")]'),
    "queue": ('[["', '"]]'),
    "external": ('{{"', '"}}'),
    "ui": ('(["', '"])'),
}


def _alias(item_id: str) -> str:
    return item_id.replace("-", "_")


def _label(text: str) -> str:
    return " ".join(text.replace('"', "'").replace("<", "").replace(">", "").split())


def _edge_label(dep: Dependency) -> str:
    return _label(dep.data_flow or dep.protocol or dep.mode)


def render_mermaid(
    components: Sequence[Component],
    dependencies: Sequence[Dependency],
    *,
    view: str,
    notation: str,
    system_name: str,
) -> str:
    """A deterministic Mermaid diagram: a C4 (or flowchart) context or container view."""
    items = sorted(components, key=lambda item: item.id)
    by_id = {item.id: item for item in items}
    deps = sorted((dep for dep in dependencies if dep.source in by_id and dep.target in by_id), key=lambda dep: dep.id)
    system = _label(system_name)
    if view == "context":
        return _context(items, deps, by_id, notation, system)
    if notation == "c4":
        lines = ["C4Container", f"    title Container view of {system}", f'    System_Boundary(system, "{system}") {{']
        for item in items:
            if item.kind == "external":
                continue
            element = _C4_ELEMENT.get(item.kind, "Container")
            technology = _label(", ".join(item.tech_stack) or item.kind)
            lines.append(
                f'        {element}({_alias(item.id)}, "{_label(item.name)}", "{technology}", "{_label(item.description)}")'
            )
        lines.append("    }")
        lines += [
            f'    System_Ext({_alias(item.id)}, "{_label(item.name)}", "{_label(item.description)}")'
            for item in items
            if item.kind == "external"
        ]
        lines += [
            f'    Rel({_alias(dep.source)}, {_alias(dep.target)}, "{_edge_label(dep)}", "{_label(dep.protocol or dep.mode)}")'
            for dep in deps
        ]
        return "\n".join(lines) + "\n"
    lines = ["flowchart LR"]
    layers: dict[str, list[Component]] = {}
    for item in items:
        layers.setdefault(item.layer, []).append(item)
    for layer in sorted(layers):
        members = layers[layer]
        indent = "    "
        if layer:
            lines.append(f'    subgraph layer_{_alias(_label(layer).replace(" ", "_"))}["{_label(layer)}"]')
            indent = "        "
        for item in members:
            opening, closing = _FLOW_SHAPE.get(item.kind, ('["', '"]'))
            lines.append(f"{indent}{_alias(item.id)}{opening}{_label(item.name)}{closing}")
        if layer:
            lines.append("    end")
    for dep in deps:
        arrow = "-.->" if dep.mode == "async" else "-->"
        lines.append(f'    {_alias(dep.source)} {arrow}|"{_edge_label(dep)}"| {_alias(dep.target)}')
    return "\n".join(lines) + "\n"


def _context(
    items: list[Component],
    deps: list[Dependency],
    by_id: dict[str, Component],
    notation: str,
    system: str,
) -> str:
    """The system as one box, the external systems around it, and the relations aggregated per direction."""

    def node(item_id: str) -> str:
        return _alias(item_id) if by_id[item_id].kind == "external" else "system"

    relations: dict[tuple[str, str], list[str]] = {}
    for dep in deps:
        source, target = node(dep.source), node(dep.target)
        if source != target:
            relations.setdefault((source, target), []).append(_edge_label(dep))
    externals = [item for item in items if item.kind == "external"]
    inside = len(items) - len(externals)
    if notation == "c4":
        lines = ["C4Context", f"    title System context of {system}"]
        lines.append(f'    System(system, "{system}", "{inside} internal component(s)")')
        lines += [
            f'    System_Ext({_alias(item.id)}, "{_label(item.name)}", "{_label(item.description)}")'
            for item in externals
        ]
        lines += [
            f'    Rel({source}, {target}, "{"; ".join(sorted(set(labels)))}")'
            for (source, target), labels in sorted(relations.items())
        ]
        return "\n".join(lines) + "\n"
    lines = ["flowchart LR", f'    system["{system}"]']
    lines += [f'    {_alias(item.id)}{{{{"{_label(item.name)}"}}}}' for item in externals]
    lines += [
        f'    {source} -->|"{"; ".join(sorted(set(labels)))}"| {target}'
        for (source, target), labels in sorted(relations.items())
    ]
    return "\n".join(lines) + "\n"
