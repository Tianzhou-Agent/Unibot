"""Human-readable ``static.md`` from a static catalog report, and the difference between two reports."""

from __future__ import annotations

from collections import defaultdict
from typing import Any

from benchmarks.scaling import METRICS
from benchmarks.static import strip_timing

# Above this many registered AINAs a tier's synthetic packages are summarized by lifecycle state and domain.
INVENTORY_ROWS = 25

NOTES = (
    "Every tier runs in its own app, `InMemoryRepository` and document store; tiers never share state.",
    "Wire numbers are measured on the model requests exactly as sent: the production chat model class "
    "(`create_native_chat_model`) talks to an `httpx.MockTransport` that records each request body and answers from "
    "a script. Bytes and tokens are of the canonical JSON (`tools` array, `messages`, whole body); the system prompt "
    "is measured as text. `request_bytes` is the raw HTTP body size.",
    "Registered = what the repository holds; routable = AINA entries the entry scope offers; run-registered = every "
    "capability the run registers as a tool (`CapabilityScope.registered`); wire = what the request advertises.",
    "Repository calls are the host's outermost calls of public repository coroutines during the turn (background "
    "pollers excluded), including the Host API calls in-process MCP servers make.",
    "SQL runs repeat every turn on `PersistentRepository` over a disposable SQLite file with the application schema. "
    "Redis is an in-process stand-in (`counting.LocalRedisStore`); agent checkpoints and the session task store "
    "stay in memory because `create_app` wires their SQL versions only from MySQL storage settings. SQLite timings "
    "are indicative, not MySQL latencies.",
    "Each tier runs twice in memory and twice on SQLite; all four must agree on everything but timings. The second "
    "run of each pair is reported, so timings leave out process start-up: `entry` is the first turn of a fresh app "
    "(cold), `entry_warm` the turn after it. Timings are wall-clock on the machine that ran the report.",
    "`examples/excalidraw-aina` is served by a replay of the upstream server's tool table "
    "(`catalog/fixtures/excalidraw_tools.json`, yctimlin/mcp_excalidraw@8084a1c, 26 tools; the package exposes 25).",
    "Packages are installed with every permission scope they declare (required and optional).",
    "`bundled_ainas` is set explicitly per tier (the setting defaults to `all`): `as-shipped` and `R0` register no "
    "bundled AINA, so they measure the catalog as it was before the bundled first-party SE AINAs; `R1` and the "
    "synthetic tiers register all ten. Bundled AINAs are implicitly installed for every user.",
    "Synthetic tiers add seeded packages (`catalog/synthetic.py`, seed in the tier's `synthetic.seed`) to `R1` "
    "until the tier has that many registered AINAs. Each is a real `.aina.zip` registered through "
    "`POST /ainas/packages` and installed through `POST /ainas/{id}/install`; its MCP server is an in-process "
    "static server listing the generated tools. Lifecycle states: `installed`; `uninstalled` (registered only); "
    "`suspended` (installed, then upgraded to a version requiring a new scope: the host sets `consent_required`); "
    "`disabled` (installation status `disabled`, written to the repository); `revoked` (AINA record status "
    '`disabled`, written to the repository); `app_only` (installed, every tool `visibility: ["app"]`).',
    "While a tier runs, the host's `OBS buffer submit failed` error log (see below) is filtered out: rendering its "
    "traceback for every in-process MCP span cost ~50 ms per span and would dominate registration time.",
    "Scaling fits are ordinary least squares `y = a + b * N` over the tiers in the report: the advertised surface "
    "against `N = routable AINAs`, storage work against `N = registered AINAs` (uninstalled, suspended and revoked "
    "AINAs are registered but never routable).",
    "Importing `tianzhou_agent_platform.main` builds its module-level app, which installs a global OpenTelemetry "
    "tracer provider whose buffer is never started; spans of in-process MCP tool calls then log "
    "`OBS buffer submit failed`. This is offline and outside every count.",
)


def _table(headers: list[str], rows: list[list[Any]]) -> list[str]:
    lines = ["| " + " | ".join(headers) + " |", "|" + "|".join("---" for _ in headers) + "|"]
    lines += ["| " + " | ".join(str(cell) for cell in row) + " |" for row in rows]
    return lines


def _kinds(counts: dict[str, int]) -> str:
    return ", ".join(f"{kind} {count}" for kind, count in counts.items()) or "-"


def _top(counts: dict[str, int], limit: int = 6) -> str:
    ranked = sorted(counts.items(), key=lambda item: (-item[1], item[0]))[:limit]
    return ", ".join(f"{name} {count}" for name, count in ranked)


_COUNTS = ("mcp_tools", "model_visible_tools", "app_only_tools", "canvas_tools", "skills")


def _inventory(tier: dict[str, Any]) -> list[str]:
    """One row per AINA; above ``INVENTORY_ROWS`` registered AINAs, synthetic ones grouped by state and domain."""
    ainas = tier["registered"]["ainas"]
    headers = ["AINA", "category", "runtime", "status", "installation"]
    headers += ["MCP tools", "model-visible", "app-only", "canvas tools", "skills"]

    def row(item: dict[str, Any]) -> list[Any]:
        cells = [f"`{item['id']}`", item["category"], item["runtime"], item["status"], item["installation"]]
        return cells + [item.get(key, "-") for key in _COUNTS]

    if len(ainas) <= INVENTORY_ROWS:
        return _table(headers, [row(item) for item in ainas])
    synthetic = [item for item in ainas if item["category"].startswith("synthetic-")]
    lines = _table(headers, [row(item) for item in ainas if item not in synthetic])
    domains = {item["id"]: item["domain"] for item in tier["synthetic"]["packages"]}
    for title, key in (
        ("lifecycle state", lambda item: item["category"]),
        ("domain", lambda item: domains[item["id"]]),
    ):
        groups: dict[str, list[dict[str, Any]]] = defaultdict(list)
        for item in synthetic:
            groups[key(item)].append(item)
        lines += ["", f"Synthetic packages by {title} (full per-AINA inventory in `static.json`):", ""]
        lines += _table(
            [title, "AINAs", "MCP tools", "model-visible", "app-only", "skills"],
            [
                [
                    group,
                    len(items),
                    *(sum(item.get(count, 0) for item in items) for count in _COUNTS if count != "canvas_tools"),
                ]
                for group, items in sorted(groups.items())
            ],
        )
    return lines


def _routable(ids: list[str], tier: dict[str, Any]) -> str:
    if len(ids) <= INVENTORY_ROWS:
        return ", ".join(f"`{item}`" for item in ids)
    synthetic = {item["id"] for item in (tier["synthetic"] or {}).get("packages", [])}
    named = [item for item in ids if item not in synthetic]
    return ", ".join(f"`{item}`" for item in named) + f", and {len(ids) - len(named)} synthetic"


def _scaling(scaling: dict[str, Any] | None) -> list[str]:
    if not scaling:
        return []
    lines = ["## Cross-tier scaling (entry turn)", ""]
    lines += _table(
        [
            "tier",
            "registered",
            "routable",
            "entry functions",
            "entry tools tok",
            "entry request tok",
            "entry repo calls",
            "entry SQL stmts",
            "open_scope repo calls",
        ],
        [
            [
                f"`{name}`",
                point["registered_ainas"],
                point["routable_ainas"],
                point["entry.tool_count"],
                point["entry.tools_tokens"],
                point["entry.request_tokens"],
                point["entry.repository_calls"],
                point["entry.sql_statements"],
                point["open_scope.repository_calls"],
            ]
            for name, point in scaling["tiers"].items()
        ],
    )
    lines += ["", "Linear fits `y = a + b * N` (ordinary least squares over the tiers above):", ""]
    lines += _table(
        ["metric", "N", "a", "b", "R^2", "fit"],
        [
            [
                f"`{metric}`",
                fit["x"],
                f"{fit['a']:.2f}",
                f"{fit['b']:.3f}",
                f"{fit['r2']:.4f}",
                f"{fit['a']:.1f} + {fit['b']:.2f} * {'routable' if fit['x'] == 'routable_ainas' else 'registered'}",
            ]
            for metric, fit in scaling["fits"].items()
            if metric in METRICS
        ],
    )
    return [*lines, ""]


def render_markdown(report: dict[str, Any]) -> str:
    lines = [
        f"# Static catalog benchmark: {report['label']}",
        "",
        f"- git: `{report['git_sha']}` (backend/src modified: {report['src_modified']})",
        f"- tokens: `{report['token_encoding']}`; canonical JSON: `{report['canonical_json']}`",
        "",
    ]
    lines += _scaling(report.get("scaling"))
    for name, tier in report["tiers"].items():
        summary, invariants = tier["summary"], tier["invariants"]
        lines += [f"## Tier `{name}`", "", tier["description"], ""]
        lines += [f"- bundled AINAs (`bundled_ainas`): `{tier['bundled_ainas']}`"]
        if tier["synthetic"]:
            states = ", ".join(f"{state} {count}" for state, count in tier["synthetic"]["by_state"].items())
            lines += [
                f"- synthetic packages: {tier['synthetic']['count']} (seed {tier['synthetic']['seed']}): {states}"
            ]
        lines += ["", "### Inventory", ""]
        lines += _inventory(tier)
        by_category = ", ".join(f"{key} {count}" for key, count in summary["registered_by_category"].items())
        lines += [
            "",
            f"- registered AINAs: {summary['registered_ainas']} ({by_category}); package MCP tools: "
            f"{summary['registered_package_tools']} ({summary['registered_model_visible_tools']} model-visible, "
            f"{summary['registered_app_only_tools']} app-only); canvas tools: {summary['registered_canvas_tools']}; "
            f"skills: {summary['registered_skills']}",
            f"- routable AINAs ({summary['routable_ainas']}): " + _routable(invariants["routable_ainas"], tier),
            f"- run-registered functions (every capability registered as a tool): {summary['run_registered_functions']}",
            f"- entry wire: {summary['entry']['tool_count']} functions",
            "",
            "### Wire (per model request)",
            "",
        ]
        rows = []
        for turn_name, turn in tier["turns"].items():
            for call in turn["wire"]:
                rows.append(
                    [
                        turn_name,
                        call["index"],
                        call["tool_count"],
                        _kinds(call["tools_by_kind"]),
                        call["tools_tokens"],
                        call["tools_bytes"],
                        call["system_prompt_tokens"],
                        call["messages_tokens"],
                        call["request_tokens"],
                        call["request_bytes"],
                    ]
                )
        lines += _table(
            [
                "turn",
                "call",
                "functions",
                "by kind",
                "tools tok",
                "tools B",
                "system tok",
                "messages tok",
                "request tok",
                "request B",
            ],
            rows,
        )
        lines += ["", "### Storage and latency (per turn)", ""]
        sql_turns = tier["sql"]["turns"]
        rows = []
        for turn_name, turn in tier["turns"].items():
            sql = sql_turns[turn_name]
            scopes = turn["scopes"]
            rows.append(
                [
                    turn_name,
                    turn["repository_calls"],
                    _top(turn["repository_calls_by_method"]),
                    sql["sql_statements"],
                    _kinds(sql["sql_statements_by_verb"]),
                    " / ".join(f"{scope['method']} {scope['repository_calls']}" for scope in scopes),
                    " / ".join(f"{scope['latency_ms']:.1f}" for scope in scopes),
                    f"{turn['latency_ms']:.0f}",
                    f"{sql['latency_ms']:.0f}",
                ]
            )
        lines += _table(
            [
                "turn",
                "repo calls",
                "top methods",
                "SQL stmts",
                "SQL by verb",
                "scope repo calls",
                "scope ms",
                "turn ms",
                "SQL turn ms",
            ],
            rows,
        )
        resume = invariants["resume"]
        lines += [
            "",
            "### Invariants",
            "",
            "- every advertised function name matches `^[A-Za-z0-9_-]{1,64}$` and is unique per request: pass",
            "- `unibot.image-recognition` (app-only tools) absent from the entry surface: pass "
            f"(advertised anywhere: {invariants['app_only_names_advertised_anywhere'] or 'none'})",
            "- `unibot-scheduler` never a routable entry: pass "
            f"(advertised anywhere: {invariants['scheduler_entry_advertised_anywhere']})",
            "- uninstalled AINAs never routable or advertised: pass "
            f"(advertised anywhere: {invariants['uninstalled_names_advertised_anywhere'] or 'none'})",
            "- AINAs with an inactive installation or record (suspended, disabled, revoked) never routable or "
            f"advertised: pass (advertised anywhere: {invariants['inactive_names_advertised_anywhere'] or 'none'})",
            "- every installed synthetic AINA routable; the bundled SE AINAs routable exactly when bundled: pass",
            f"- Host API calls of in-process servers reach the benchmarked app ({', '.join(tier['host_api']['routes_to_app'])}"
            f"; default base `{tier['host_api']['default_api_base']}`), and the default transport is restored after "
            "each run: pass",
            "- entry wire equals the scope the provider opened: pass",
            "- two consecutive runs (in memory, and on SQLite) identical except timings: pass",
            f"- resume after approval: `{resume['scope_method']}` reopened scope `{resume['scope_id']}`, advertising "
            f"{resume['advertised_tool_count']} functions (the activated scope advertised "
            f"{resume['activated_scope_tool_count']}; same surface: {resume['same_surface_as_before_approval']}); "
            f"{resume['registered_count']} run-registered",
            "",
        ]
    lines += ["## Method and caveats", ""] + [f"- {note}" for note in NOTES] + [""]
    return "\n".join(lines)


def _flatten(value: Any, prefix: str, into: dict[str, Any]) -> None:
    if isinstance(value, dict):
        for key, item in value.items():
            _flatten(item, f"{prefix}.{key}" if prefix else str(key), into)
    elif isinstance(value, list) and value and all(isinstance(item, dict) for item in value):
        for index, item in enumerate(value):
            key = item.get("name") or item.get("id") or index
            _flatten(item, f"{prefix}[{key}]", into)
    elif isinstance(value, list):
        into[prefix] = ", ".join(str(item) for item in value)
    else:
        into[prefix] = value


def diff_reports(a: dict[str, Any], b: dict[str, Any]) -> str:
    """Every measured value (timings excluded) that differs between two reports, as a Markdown table."""
    left: dict[str, Any] = {}
    right: dict[str, Any] = {}
    _flatten(strip_timing(a["tiers"]), "", left)
    _flatten(strip_timing(b["tiers"]), "", right)
    rows = []
    for key in sorted(left.keys() | right.keys()):
        before, after = left.get(key, "(absent)"), right.get(key, "(absent)")
        if before == after:
            continue
        numeric = all(isinstance(item, int | float) and not isinstance(item, bool) for item in (before, after))
        rows.append([f"`{key}`", before, after, f"{after - before:+}" if numeric else ""])
    header = [f"# Diff: {a['label']} (`{a['git_sha']}`) vs {b['label']} (`{b['git_sha']}`)", ""]
    if not rows:
        return "\n".join([*header, "No measured differences.", ""])
    return "\n".join(
        [*header, f"{len(rows)} measured values differ.", "", *_table(["value", "A", "B", "change"], rows), ""]
    )
