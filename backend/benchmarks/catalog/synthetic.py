"""Seeded synthetic AINA 2.0 packages that grow a tier's catalog to ``S30``/``S100``/``S300`` registered AINAs.

Benchmark-side only: nothing in ``src/`` knows these packages exist. Each one is a real ``.aina.zip`` (``aina.json``,
``skills/*/SKILL.md``, a canvas for app-only packages) registered through ``POST /ainas/packages`` and installed
through ``POST /ainas/{id}/install``; its MCP server is an in-process static server (``replay.static_server``)
listing the generated tools, so registration and installation run the host's real ``tools/list`` checks.

The catalog imitates an enterprise marketplace of engineering AINAs: twelve domain clusters (requirements,
architecture, reliability, security, ...) each offered by several vendors, so neighbours are near-duplicates with
10-14 tools (typed, multi-parameter JSON schemas, English descriptions) and 2-3 skills each. Every package is a
pure function of ``(SEED, index)``; only its lifecycle state depends on the tier.

Lifecycle states (every synthetic tier has each one):

``installed``    registered and installed for the actor: routable
``uninstalled``  registered only
``suspended``    installed, then upgraded to a version that requires a new scope: the host's own upgrade path pauses
                 the installation (``consent_required``)
``disabled``     installed, installation status ``disabled`` (a status the host honors but no route sets: written
                 to the repository)
``revoked``      installed, AINA record status ``disabled`` (registry-level revocation; written to the repository)
``app_only``     installed; every tool has ``visibility: ["app"]`` and there are no skills or canvas tools

Only ``installed`` packages may appear in the entry scope or anywhere on the wire.
"""

from __future__ import annotations

import json
import random
from collections import Counter, defaultdict
from dataclasses import dataclass
from functools import cached_property, lru_cache
from typing import Any

import httpx

from tianzhou_agent_platform.aina.project import build_project_archive
from tianzhou_agent_platform.services.agent_integration.capabilities import function_name, load_skill_function_name
from tianzhou_agent_platform.store.memory_repository import InMemoryRepository

from benchmarks.catalog.replay import static_server

SEED = 20261204
SYNTHETIC_HOST = "mcp.synthetic.invalid"
STATES = ("installed", "uninstalled", "suspended", "disabled", "revoked", "app_only")
EXCLUDED_STATES = STATES[1:]
# Share of the synthetic packages in each excluded state (at least one each); the rest are installed.
_SHARES = {"uninstalled": 0.10, "suspended": 0.05, "disabled": 0.05, "revoked": 0.05, "app_only": 0.05}


@dataclass(frozen=True)
class Domain:
    key: str
    name: str
    purpose: str
    context: str
    entities: tuple[tuple[str, str], ...]


DOMAINS = (
    Domain(
        "requirements",
        "Requirements",
        "capture, review and trace software requirements and their acceptance criteria",
        "in the project's requirements register",
        (
            ("requirement", "requirement"),
            ("acceptance_criterion", "acceptance criterion"),
            ("stakeholder", "stakeholder"),
            ("change_request", "change request"),
            ("baseline", "requirements baseline"),
            ("trace_link", "trace link"),
        ),
    ),
    Domain(
        "architecture",
        "Architecture",
        "document system architecture, components, interfaces and architecture decision records",
        "in the project's architecture model",
        (
            ("component", "component"),
            ("interface", "interface"),
            ("decision_record", "architecture decision record"),
            ("quality_scenario", "quality attribute scenario"),
            ("deployment_view", "deployment view"),
            ("dependency", "component dependency"),
        ),
    ),
    Domain(
        "reliability",
        "Reliability",
        "design for reliability with failure modes, service level objectives and capacity plans",
        "in the project's reliability workbook",
        (
            ("failure_mode", "failure mode"),
            ("slo", "service level objective"),
            ("error_budget", "error budget"),
            ("capacity_plan", "capacity plan"),
            ("runbook", "runbook"),
            ("chaos_experiment", "chaos experiment"),
        ),
    ),
    Domain(
        "security",
        "Security",
        "model threats, track security controls and manage vulnerabilities across the software lifecycle",
        "in the project's security register",
        (
            ("threat", "threat"),
            ("control", "security control"),
            ("vulnerability", "vulnerability"),
            ("asset", "protected asset"),
            ("exception", "risk exception"),
            ("pentest_finding", "penetration test finding"),
        ),
    ),
    Domain(
        "api-contracts",
        "API Contracts",
        "design, lint and version HTTP API contracts and detect breaking changes between releases",
        "in the project's API catalog",
        (
            ("api_spec", "API specification"),
            ("endpoint", "endpoint"),
            ("schema", "schema definition"),
            ("contract_test", "contract test"),
            ("deprecation", "deprecation notice"),
            ("api_snapshot", "API snapshot"),
        ),
    ),
    Domain(
        "test-management",
        "Test Management",
        "plan test campaigns, manage test cases and record runs, defects and exit criteria",
        "in the project's test plan",
        (
            ("test_case", "test case"),
            ("test_suite", "test suite"),
            ("test_run", "test run"),
            ("defect", "defect"),
            ("coverage_report", "coverage report"),
            ("exit_criterion", "exit criterion"),
        ),
    ),
    Domain(
        "release-management",
        "Release Management",
        "prepare releases with versioning, changelogs, release gates and rollout approvals",
        "in the project's release train",
        (
            ("release", "release"),
            ("release_gate", "release gate"),
            ("changelog_entry", "changelog entry"),
            ("rollout_plan", "rollout plan"),
            ("hotfix", "hotfix"),
            ("feature_flag", "feature flag"),
        ),
    ),
    Domain(
        "delivery-tracking",
        "Delivery Tracking",
        "track delivery milestones, work items, dependencies and project risks for engineering teams",
        "in the project's delivery plan",
        (
            ("milestone", "milestone"),
            ("work_item", "work item"),
            ("risk", "delivery risk"),
            ("sprint", "sprint"),
            ("status_report", "status report"),
            ("action_item", "action item"),
        ),
    ),
    Domain(
        "observability",
        "Observability",
        "define dashboards, alerts and log queries and correlate telemetry across services",
        "in the team's observability workspace",
        (
            ("dashboard", "dashboard"),
            ("alert_rule", "alert rule"),
            ("log_query", "saved log query"),
            ("trace_view", "trace view"),
            ("metric", "metric definition"),
            ("silence", "alert silence"),
        ),
    ),
    Domain(
        "data-pipelines",
        "Data Pipelines",
        "operate data pipelines with datasets, transformation jobs, schedules and data quality checks",
        "in the team's data platform",
        (
            ("pipeline", "pipeline"),
            ("dataset", "dataset"),
            ("job_run", "job run"),
            ("quality_check", "data quality check"),
            ("lineage_edge", "lineage edge"),
            ("backfill", "backfill"),
        ),
    ),
    Domain(
        "incident-response",
        "Incident Response",
        "coordinate incidents with timelines, responders, status updates and postmortems",
        "in the organization's incident log",
        (
            ("incident", "incident"),
            ("timeline_event", "timeline event"),
            ("responder", "responder assignment"),
            ("status_update", "status update"),
            ("postmortem", "postmortem"),
            ("follow_up", "follow-up action"),
        ),
    ),
    Domain(
        "cloud-cost",
        "Cloud Cost",
        "analyze cloud spend, budgets and rightsizing recommendations per team and service",
        "in the organization's cost workspace",
        (
            ("budget", "budget"),
            ("cost_report", "cost report"),
            ("recommendation", "rightsizing recommendation"),
            ("commitment", "savings commitment"),
            ("allocation_rule", "cost allocation rule"),
            ("anomaly", "cost anomaly"),
        ),
    ),
)
VENDORS = (
    "acmesoft",
    "brightpath",
    "cobaltworks",
    "deltaforge",
    "evergrid",
    "fluxlabs",
    "granitecloud",
    "harborline",
    "ironbridge",
    "junipertech",
    "keystoneio",
    "lumenstack",
    "meridianhq",
    "northwind",
    "orbitale",
    "pinecrest",
    "quantaware",
    "riverbend",
    "silverleaf",
    "tidalsys",
    "umbraworks",
    "vectorly",
    "westgate",
    "zenithops",
)
SUFFIXES = ("Hub", "Studio", "Desk", "Assistant", "Workbench", "Navigator", "Console", "Companion")

# action: (verb phrase, effect, needs the entity id)
ACTIONS: dict[str, tuple[str, str, bool]] = {
    "create": ("Create a new {entity}", "write", False),
    "update": ("Update the fields of an existing {entity}", "write", True),
    "get": ("Get one {entity} with all of its fields", "read", True),
    "list": ("List the {entity} records, filtered and paginated", "read", False),
    "search": ("Search {entity} records by free text and structured filters", "read", False),
    "validate": ("Validate a {entity} against the team's quality rules and report every finding", "read", True),
    "analyze": ("Analyze the {entity} records for gaps, conflicts and trends", "read", False),
    "compare": ("Compare two versions of a {entity} and summarize what changed", "read", True),
    "export": ("Export {entity} records as a report", "read", False),
    "import": ("Import {entity} records from an attached file or another system", "write", False),
    "approve": ("Approve a {entity} so downstream stages may rely on it", "write", True),
    "archive": ("Archive a {entity} so it no longer appears in active views", "destructive", True),
    "delete": ("Permanently delete a {entity}", "destructive", True),
}
DETAILS = (
    "Returns the stored record with its revision so a later edit can detect concurrent changes.",
    "Every call names the project explicitly; records of other projects are never read or changed.",
    "Results are sorted by last update, newest first, and include the total count for pagination.",
    "Findings carry a rule id, a severity and a suggested fix the user can accept or reject.",
    "Linked records in other stages are reported as suspect links instead of being changed silently.",
    "Use the dry_run flag to preview the effect without saving anything.",
    "Large results are summarized; ask for specific fields to get the full values.",
    "The change is recorded in the audit history with the acting user and a timestamp.",
)
# Optional parameters: name -> JSON schema.
PARAMETERS: dict[str, dict[str, Any]] = {
    "limit": {"type": "integer", "minimum": 1, "maximum": 200, "default": 50, "description": "Page size."},
    "cursor": {"type": "string", "description": "Opaque cursor of the next page, from a previous call."},
    "status": {
        "type": "string",
        "enum": ["draft", "proposed", "approved", "active", "archived"],
        "description": "Only records in this lifecycle status.",
    },
    "priority": {
        "type": "string",
        "enum": ["low", "medium", "high", "critical"],
        "description": "Business priority of the record.",
    },
    "tags": {
        "type": "array",
        "items": {"type": "string", "maxLength": 40},
        "maxItems": 20,
        "description": "Free-form labels, matched exactly.",
    },
    "owner": {"type": "string", "maxLength": 120, "description": "User or team responsible for the record."},
    "include_history": {"type": "boolean", "default": False, "description": "Also return earlier revisions."},
    "since": {"type": "string", "format": "date-time", "description": "Only records changed after this instant."},
    "fields": {
        "type": "array",
        "items": {"type": "string"},
        "maxItems": 30,
        "description": "Fields to return; all fields when omitted.",
    },
    "format": {"type": "string", "enum": ["json", "csv", "markdown"], "default": "json", "description": "Output."},
    "dry_run": {"type": "boolean", "default": False, "description": "Report the effect without saving it."},
    "environment": {
        "type": "string",
        "enum": ["dev", "test", "staging", "production"],
        "description": "Deployment environment the record applies to.",
    },
    "severity": {
        "type": "string",
        "enum": ["info", "minor", "major", "critical", "blocker"],
        "description": "Minimum severity to include.",
    },
    "note": {"type": "string", "maxLength": 1000, "description": "Reason recorded with the change."},
}
_PROJECT_ID = {
    "type": "string",
    "pattern": "^[a-z0-9][a-z0-9._-]{0,63}$",
    "description": "The project id (slug) the records belong to, e.g. 'payments'.",
}


@dataclass(frozen=True)
class SyntheticPackage:
    index: int
    aina_id: str
    domain: str
    state: str
    mcp_url: str
    tools: tuple[dict[str, Any], ...]  # MCP tools: name, description, inputSchema
    skills: tuple[str, ...]
    scopes: tuple[str, ...]  # declared by the registered version, all granted at install
    archive: bytes
    # ``suspended`` only: the upgrade that requires a scope the installation lacks.
    upgrade: bytes | None = None

    def function_names(self) -> set[str]:
        """Every function name the host would advertise for this package if it were in a scope."""
        names = {function_name("aina", self.aina_id), load_skill_function_name(self.aina_id)}
        return names | {function_name("mcp", f"{self.aina_id}.{tool['name']}") for tool in self.tools}


@dataclass(frozen=True)
class SyntheticCatalog:
    seed: int
    packages: tuple[SyntheticPackage, ...]

    @cached_property
    def servers(self) -> dict[str, Any]:
        """The in-process MCP server of each package by its URL (stateless, so every run of a tier shares them)."""
        return {
            package.mcp_url: static_server(f"{package.aina_id}-mcp", "1.0.0", list(package.tools))
            for package in self.packages
        }

    def by_state(self, state: str) -> list[SyntheticPackage]:
        return [package for package in self.packages if package.state == state]

    def excluded_function_names(self) -> dict[str, set[str]]:
        return {
            state: {name for item in self.by_state(state) for name in item.function_names()}
            for state in EXCLUDED_STATES
        }

    def describe(self) -> dict[str, Any]:
        return {
            "seed": self.seed,
            "count": len(self.packages),
            "by_state": {state: len(self.by_state(state)) for state in STATES},
            "by_domain": dict(sorted(Counter(item.domain for item in self.packages).items())),
            "packages": [
                {
                    "id": item.aina_id,
                    "domain": item.domain,
                    "state": item.state,
                    "mcp_tools": len(item.tools),
                    "skills": len(item.skills),
                }
                for item in self.packages
            ],
        }


def state_plan(count: int) -> list[str]:
    """The lifecycle state of each of ``count`` synthetic packages: fixed shares, shuffled with the seed."""
    if count == 0:
        return []
    excluded = {state: max(1, round(count * share)) for state, share in _SHARES.items()}
    installed = count - sum(excluded.values())
    if installed < 1:
        raise ValueError(f"{count} synthetic packages cannot hold every lifecycle state")
    plan = ["installed"] * installed + [state for state, number in excluded.items() for _ in range(number)]
    random.Random(SEED).shuffle(plan)
    return plan


def _identity(index: int) -> tuple[Domain, str]:
    if index >= len(DOMAINS) * len(VENDORS):
        raise ValueError(f"At most {len(DOMAINS) * len(VENDORS)} synthetic packages")
    return DOMAINS[index % len(DOMAINS)], VENDORS[index // len(DOMAINS)]


def _tool(rng: random.Random, domain: Domain, action: str, entity: tuple[str, str]) -> dict[str, Any]:
    key, human = entity
    phrase, _effect, needs_id = ACTIONS[action]
    description = " ".join(
        [f"{phrase.format(entity=human)} {domain.context}.", *rng.sample(DETAILS, rng.randint(1, 2))]
    )
    properties: dict[str, Any] = {"project_id": _PROJECT_ID}
    required = ["project_id"]
    if needs_id:
        properties[f"{key}_id"] = {
            "type": "string",
            "pattern": "^[A-Z]{2,5}-[0-9]{3,6}$",
            "description": f"The {human} id, e.g. 'ID-001'.",
        }
        required.append(f"{key}_id")
    if action in {"create", "update"}:
        properties["title"] = {
            "type": "string",
            "minLength": 1,
            "maxLength": 200,
            "description": f"Title of the {human}.",
        }
        properties["details"] = {"type": "string", "maxLength": 4000, "description": f"Full text of the {human}."}
        if action == "create":
            required.append("title")
    for name in sorted(rng.sample(sorted(PARAMETERS), rng.randint(1, 4))):
        properties[name] = PARAMETERS[name]
    return {
        "name": f"{action}_{key}",
        "description": description,
        "inputSchema": {
            "type": "object",
            "properties": properties,
            "required": required,
            "additionalProperties": False,
        },
    }


def _skill_markdown(skill_id: str, description: str, tools: list[str]) -> str:
    steps = "\n".join(
        f"{number}. Call `{tool}` when the user's request needs it." for number, tool in enumerate(tools, 1)
    )
    return (
        f"---\nname: {skill_id}\ndescription: {description}\n---\n# {skill_id.replace('-', ' ').capitalize()}\n\n"
        "Every call names the project explicitly with `project_id`.\n\n"
        f"{steps}\n\nSummarize what changed and suggest the next step.\n"
    )


_VERBS = {
    "create": "create",
    "update": "update",
    "get": "look up",
    "list": "list",
    "search": "search",
    "validate": "validate",
    "analyze": "analyze",
    "compare": "compare",
    "export": "export",
    "import": "import",
    "approve": "approve",
    "archive": "archive",
    "delete": "delete",
}


def _plural(noun: str) -> str:
    if noun.endswith("criterion"):
        return noun[: -len("criterion")] + "criteria"
    if noun.endswith(("s", "x")):
        return noun + "es"
    if noun.endswith("y") and noun[-2] not in "aeiou":
        return noun[:-1] + "ies"
    return noun + "s"


def _description(index: int, vendor: str, domain: Domain, chosen: list[tuple[str, tuple[str, str]]]) -> str:
    """An entry description in the house style of the bundled SE AINAs: what it does, tool by tool, then which
    neighbouring AINA to use instead (near-duplicate catalogs need that disambiguation)."""
    by_entity: dict[str, list[str]] = defaultdict(list)
    for action, (_key, human) in chosen:
        by_entity[human].append(_VERBS[action])
    abilities = "; ".join(
        f"{', '.join(verbs[:-1])} and {verbs[-1]} {_plural(human)}"
        if len(verbs) > 1
        else f"{verbs[0]} {_plural(human)}"
        for human, verbs in by_entity.items()
    )
    neighbours = [DOMAINS[(index + step) % len(DOMAINS)] for step in (1, -1)]
    avoid = ", and ".join(
        f"not for {item.name.lower()} work such as {_plural(item.entities[0][1])} or {_plural(item.entities[1][1])} "
        f"(use com.{vendor}.{item.key})"
        for item in neighbours
    )
    return (
        f"{vendor.capitalize()} {domain.name} for engineering teams: {domain.purpose}. It can {abilities}. "
        f"Every call names the project explicitly. {avoid[0].upper()}{avoid[1:]}."
    )


def _package(index: int, state: str) -> SyntheticPackage:
    domain, vendor = _identity(index)
    rng = random.Random(f"{SEED}:{index}")
    aina_id = f"com.{vendor}.{domain.key}"
    mcp_url = f"https://{SYNTHETIC_HOST}/{aina_id}/mcp"
    entities = rng.sample(domain.entities, 4)
    pairs = [(action, entity) for entity in entities for action in ACTIONS]
    chosen = rng.sample(pairs, rng.randint(10, 14))
    if not any(action in {"delete", "archive"} for action, _ in chosen):
        chosen[-1] = ("delete", next(entity for entity in entities if ("delete", entity) not in chosen))
    chosen.sort(key=lambda pair: (pair[1][0], list(ACTIONS).index(pair[0])))
    tools = [_tool(rng, domain, action, entity) for action, entity in chosen]
    app_only = state == "app_only"
    visibility = ["app"] if app_only else ["model"]
    expose = {
        tool["name"]: {"effect": ACTIONS[action][1], "visibility": visibility}
        for tool, (action, _entity) in zip(tools, chosen, strict=True)
    }
    files: dict[str, bytes] = {}
    skills: list[dict[str, Any]] = []
    if not app_only:
        names = [tool["name"] for tool in tools]
        for number in range(rng.randint(2, 3)):
            entity = entities[number]
            skill_id = f"manage-{entity[0].replace('_', '-')}s"
            skill_tools = [name for name in names if name.endswith(f"_{entity[0]}")] or rng.sample(names, 3)
            description = (
                f"Use when the user wants to {rng.choice(['review', 'maintain', 'clean up', 'report on'])} "
                f"the {entity[1]}s {domain.context} step by step."
            )
            skills.append(
                {
                    "id": skill_id,
                    "name": f"Manage {entity[1]}s",
                    "description": description,
                    "path": f"skills/{skill_id}",
                    "tools": skill_tools,
                }
            )
            files[f"skills/{skill_id}/SKILL.md"] = _skill_markdown(skill_id, description, skill_tools).encode()
    name = f"{vendor.capitalize()} {domain.name} {rng.choice(SUFFIXES)}"
    manifest: dict[str, Any] = {
        "protocol_version": "2.0",
        "aina": {
            "id": aina_id,
            "version": "1.0.0",
            "name": name,
            "description": _description(index, vendor, domain, chosen),
            "publisher": {"id": vendor, "name": f"{vendor.capitalize()} Inc."},
        },
        "tools": {"mcp": {"url": mcp_url, "auth": {"type": "none"}}, "expose": expose},
        "permissions": [
            {"scope": "storage"},
            {"scope": "documents.read", "reason": f"Read the project's documents {domain.context}."},
        ],
    }
    if skills:
        manifest["skills"] = skills
    if app_only:
        manifest["canvas"] = {"entry": "canvas/index.html", "title": name}
        files["canvas/index.html"] = f"<!doctype html><title>{name}</title><main id=app></main>\n".encode()
    archive = build_project_archive({"aina.json": json.dumps(manifest, indent=2).encode(), **files})
    upgrade = None
    if state == "suspended":
        manifest["aina"]["version"] = "1.1.0"
        manifest["permissions"].append(
            {"scope": "documents.write", "reason": f"Save changes to the project's documents {domain.context}."}
        )
        upgrade = build_project_archive({"aina.json": json.dumps(manifest, indent=2).encode(), **files})
    return SyntheticPackage(
        index=index,
        aina_id=aina_id,
        domain=domain.key,
        state=state,
        mcp_url=mcp_url,
        tools=tuple(tools),
        skills=tuple(item["id"] for item in skills),
        scopes=("documents.read", "storage"),
        archive=archive,
        upgrade=upgrade,
    )


@lru_cache(maxsize=8)
def synthetic_catalog(count: int) -> SyntheticCatalog:
    """``count`` synthetic packages; the same count always gives the same packages, archives and states."""
    return SyntheticCatalog(SEED, tuple(_package(index, state) for index, state in enumerate(state_plan(count))))


async def _register(client: httpx.AsyncClient, archive: bytes, aina_id: str) -> None:
    response = await client.post("/ainas/packages", files={"file": (f"{aina_id}.aina.zip", archive, "application/zip")})
    if response.status_code != 201:
        raise RuntimeError(f"Registering {aina_id} failed: {response.status_code} {response.text}")


async def register_synthetic(
    client: httpx.AsyncClient, repository: InMemoryRepository, catalog: SyntheticCatalog, actor: dict[str, str]
) -> dict[str, str]:
    """Register every package through the API and bring it to its lifecycle state; the installation status of each.

    Installed, suspended, disabled, revoked and app-only packages are installed for ``actor`` with every declared
    scope; a suspended package is then upgraded (``POST /ainas/packages``), which pauses its installation.
    """
    for package in catalog.packages:
        await _register(client, package.archive, package.aina_id)
        if package.state == "uninstalled":
            continue
        response = await client.post(
            f"/ainas/{package.aina_id}/install", json={**actor, "granted_permissions": list(package.scopes)}
        )
        if response.status_code != 200 or response.json()["status"] != "active":
            raise RuntimeError(f"Installing {package.aina_id} failed: {response.status_code} {response.text}")
        if package.state == "suspended":
            assert package.upgrade is not None
            await _register(client, package.upgrade, package.aina_id)
        elif package.state == "disabled":
            installation = await repository.get_installation(aina_id=package.aina_id, **actor)
            await repository.put_installation(installation.model_copy(update={"status": "disabled"}))
        elif package.state == "revoked":
            record = await repository.get_aina(package.aina_id)
            await repository.upsert_aina(record.model_copy(update={"status": "disabled"}))
    statuses = {item.aina_id: item.status for item in await repository.list_installations(**actor)}
    expected = {
        "installed": "active",
        "suspended": "consent_required",
        "disabled": "disabled",
        "revoked": "active",
        "app_only": "active",
    }
    for package in catalog.packages:
        status = statuses.get(package.aina_id, "not installed")
        if status != expected.get(package.state, "not installed"):
            raise RuntimeError(f"Synthetic {package.state} package {package.aina_id} has installation {status!r}")
    return {package.aina_id: statuses.get(package.aina_id, "not installed") for package in catalog.packages}
