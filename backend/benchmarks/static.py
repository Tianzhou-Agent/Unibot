"""White-box static catalog benchmark: what each model request advertises and what a turn costs, per catalog tier.

Every tier runs in its own app, repository and document store, driven through the HTTP API with the production chat
model class answering from a script (``wire.py``). Per turn it records the requests exactly as sent (advertised
functions, system prompt, messages: canonical-JSON bytes and o200k_base tokens), the scope the capability provider
opened, and the storage work (logical repository calls; SQL statements on a disposable SQLite database).

Turns (each in a new conversation):

``entry``        an ordinary message in the unified entry scope; ``entry_warm`` repeats it
``scoped:<id>``  a message routed to one AINA (``preferred_aina_id``)
``activate``     the model activates an AINA from the entry scope, then answers in its scope
``resume``       the model activates an AINA and calls a destructive tool; the user approves; the run resumes
"""

from __future__ import annotations

import logging
import subprocess
from collections import Counter
from collections.abc import Awaitable, Callable, Iterator
from contextlib import contextmanager
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

import httpx

from benchmarks.cases import ACTOR
from benchmarks.catalog.loader import ExampleServers, example_servers, install_packages
from benchmarks.catalog.synthetic import EXCLUDED_STATES, SyntheticCatalog, register_synthetic, synthetic_catalog
from benchmarks.catalog.tiers import APP_ONLY_AINA, BUILTIN_AINAS, SE_AINAS, Tier
from benchmarks.counting import CountingRepository, measuring, sqlite_repository
from benchmarks.scaling import scaling
from benchmarks.wire import ENCODING, MODEL_BASE_URL, WireCapture, call, call_metrics, reply, wire_model
from tianzhou_agent_platform.aina.document.service import DocumentService
from tianzhou_agent_platform.aina.package.mcp_client import McpToolClient
from tianzhou_agent_platform.aina.package.models import PackageRuntimeDefinition
from tianzhou_agent_platform.aina.schedule.builtin import UNIBOT_SCHEDULER_ID
from tianzhou_agent_platform.config import AgentSettings
from tianzhou_agent_platform.main import create_app
from tianzhou_agent_platform.services.agent_integration.capabilities import function_name
from tianzhou_agent_platform.store.memory_repository import InMemoryRepository
from tianzhou_agent_platform.store.nas.filesystem import NasStore
from unibot_aina import host  # type: ignore[import-untyped]

REPORT_SCHEMA = "unibot-static-catalog-v1"
BACKEND = Path(__file__).resolve().parents[1]
HOST_API_BASE = "http://benchmark.invalid/aina-host/v1"
MESSAGE = "Hello! What can you help me with today?"


def _unbuffered_span(record: logging.LogRecord) -> bool:
    return not str(record.msg).startswith("OBS buffer submit failed")


@contextmanager
def _offline_telemetry_quiet() -> Iterator[None]:
    """Drop the host's ``OBS buffer submit failed`` errors while a tier runs, then stop dropping them.

    Importing ``tianzhou_agent_platform.main`` installs a global tracer provider whose buffer never starts, so every
    span of an in-process MCP call logs that error with a rendered traceback (~50 ms each): noise that would dominate
    registration time at hundreds of synthetic packages. It is outside every count.
    """
    telemetry = logging.getLogger("tianzhou_agent_platform.observability.telemetry")
    telemetry.addFilter(_unbuffered_span)
    try:
        yield
    finally:
        telemetry.removeFilter(_unbuffered_span)


class HermeticSettings(AgentSettings):
    """Defaults plus the benchmark's explicit values: no environment variables or ``.env`` file are read."""

    @classmethod
    def settings_customise_sources(cls, settings_cls: Any, init_settings: Any, *_: Any, **__: Any) -> tuple[Any, ...]:
        return (init_settings,)


def settings_overrides(work: Path, bundled_ainas: str) -> dict[str, Any]:
    """The app's settings. ``bundled_ainas`` is always explicit: the setting defaults to ``all``."""
    return {
        "bundled_ainas": bundled_ainas,
        "llm_model": "benchmark-wire",
        "llm_base_url": MODEL_BASE_URL,
        "llm_api_key": "benchmark",
        "aina_host_api_base": HOST_API_BASE,
        "obs_enabled": False,
        "dev_auth_bypass": False,
        "sandbox_workspace_root": work / "sandboxes",
        "obs_raw_root": work / "obs",
    }


class ScopeProbe:
    """Times and inspects the scopes the app's capability provider opens, by wrapping two of its instance methods."""

    def __init__(self, provider: Any, *, sql: bool) -> None:
        self.sql = sql
        self.records: list[dict[str, Any]] = []
        self.scopes: list[Any] = []
        for method in ("open_scope", "resume_scope"):
            setattr(provider, method, self._wrap(method, getattr(provider, method)))

    def _wrap(self, method: str, original: Callable[..., Awaitable[Any]]) -> Callable[..., Awaitable[Any]]:
        async def wrapped(*args: Any, **kwargs: Any) -> Any:
            with measuring() as measurement:
                scope = await original(*args, **kwargs)
            self.scopes.append(scope)
            self.records.append(
                {
                    "method": method,
                    "scope_id": scope.id,
                    "visible_count": len(scope.visible),
                    "visible_by_kind": dict(sorted(Counter(item.kind for item in scope.visible.values()).items())),
                    "registered_count": len(scope.registered),
                    "registered_by_kind": dict(
                        sorted(Counter(item.kind for item in scope.registered.values()).items())
                    ),
                    "forced_function": scope.forced_function,
                    "latency_ms": measurement.elapsed_ms,
                    **measurement.summary(sql=self.sql),
                }
            )
            return scope

        return wrapped

    def take(self) -> tuple[list[dict[str, Any]], list[Any]]:
        records, scopes = self.records, self.scopes
        self.records, self.scopes = [], []
        return records, scopes


class TierRun:
    """One run of a tier: its own app, repository and document store, driven through the API."""

    def __init__(self, tier: Tier, work: Path, *, sql: bool) -> None:
        self.tier = tier
        self.work = work
        self.sql = sql
        self.capture = WireCapture()
        self.turns: dict[str, Any] = {}
        self.scope_objects: dict[str, list[Any]] = {}

    async def turn(self, name: str, steps: list[Any], requests: Callable[[], Awaitable[list[dict[str, Any]]]]) -> None:
        self.capture.script(*steps)
        with measuring() as measurement:
            responses = await requests()
        if self.capture.pending():
            raise AssertionError(f"{name}: {self.capture.pending()} scripted model responses were never requested")
        scopes, scope_objects = self.probe.take()
        calls = [
            {"index": index, **call_metrics(request["raw_bytes"], request["body"])}
            for index, request in enumerate(self.capture.take())
        ]
        self.turns[name] = {
            "statuses": [response["status"] for response in responses],
            "request_latency_ms": [response["latency_ms"] for response in responses],
            "latency_ms": measurement.elapsed_ms,
            "wire": calls,
            "scopes": scopes,
            **measurement.summary(sql=self.sql),
        }
        self.scope_objects[name] = scope_objects

    async def chat(self, **fields: Any) -> dict[str, Any]:
        return await self._post("/chat", {**ACTOR, "message": MESSAGE, **fields})

    async def _post(self, path: str, payload: dict[str, Any]) -> dict[str, Any]:
        start = perf_counter()
        response = await self.client.post(path, json=payload)
        latency = (perf_counter() - start) * 1000
        if response.status_code != 200:
            raise RuntimeError(f"POST {path} failed: {response.status_code} {response.text}")
        return {**response.json(), "latency_ms": latency}

    async def run(self) -> dict[str, Any]:
        if not self.sql:
            return await self._serve(CountingRepository())
        repository, counter = await sqlite_repository(self.work / "sql")
        try:
            return await self._serve(repository)
        finally:
            await counter.engine.dispose()

    async def _serve(self, repository: InMemoryRepository) -> dict[str, Any]:
        tier = self.tier
        (self.work / "documents").mkdir(parents=True)
        documents = DocumentService(NasStore(self.work / "documents"))
        settings = HermeticSettings(**settings_overrides(self.work, tier.bundled_ainas))
        synthetic = tier_catalog(tier)
        transport_before = host._in_process
        with example_servers(tier.packages) as examples:
            async with httpx.AsyncClient(transport=httpx.MockTransport(self.capture.handle)) as model_http:
                app = create_app(
                    settings=settings,
                    repository=repository,
                    llm=wire_model(model_http),
                    document_service=documents,
                    mcp_client=McpToolClient(servers={**examples.servers, **synthetic.servers}),
                )
                examples.route_host_api(app, HOST_API_BASE)
                async with (
                    app.router.lifespan_context(app),
                    httpx.AsyncClient(
                        transport=httpx.ASGITransport(app=app), base_url="http://benchmark.invalid"
                    ) as client,
                ):
                    # Bundled AINAs replace the default Host API transport at startup: it must still reach this app.
                    host_api = _host_api_routes(app, examples)
                    self.client = client
                    installed = await install_packages(client, tier.packages, ACTOR)
                    synthetic_installations = await register_synthetic(client, repository, synthetic, ACTOR)
                    for document, content in tier.resume.seed_documents.items():
                        await documents.create_document(document, content, **ACTOR)
                    categories = {
                        **{aina_id: "built-in" for aina_id in BUILTIN_AINAS},
                        **{aina_id: "example" for aina_id in installed},
                        **{item.aina_id: f"synthetic-{item.state}" for item in synthetic.packages},
                    }
                    inventory = await _registered(repository, categories)
                    inventory["synthetic_installations"] = synthetic_installations
                    self.probe = ScopeProbe(app.state.chat_service.runner.capabilities, sql=self.sql)
                    await self._turns()
        if host._in_process != transport_before:
            raise AssertionError(f"Tier {tier.name}: the default Host API transport was not restored after the run")
        return {
            "installed": installed,
            "registered": inventory,
            "host_api": host_api,
            "turns": self.turns,
            "scope_objects": self.scope_objects,
        }

    def _message(self, **fields: Any) -> Callable[[], Awaitable[list[dict[str, Any]]]]:
        async def send() -> list[dict[str, Any]]:
            return [await self.chat(**fields)]

        return send

    async def _turns(self) -> None:
        tier = self.tier
        for name in ("entry", "entry_warm"):
            await self.turn(name, [reply("Hello.")], self._message())
        for aina_id in tier.scoped:
            await self.turn(f"scoped:{aina_id}", [reply("Ready.")], self._message(preferred_aina_id=aina_id))
        entry = function_name("aina", tier.activate)
        await self.turn("activate", [call(entry, {}, call_id="call_activate"), reply("Done.")], self._message())
        destructive = tier.resume
        tool = function_name(destructive.kind, destructive.capability_id)

        async def approve() -> list[dict[str, Any]]:
            paused = await self.chat()
            if paused["status"] != "approval_required":
                return [paused]
            resumed = await self._post(f"/approvals/{paused['approval']['id']}/confirm", dict(ACTOR))
            return [paused, resumed]

        await self.turn(
            "resume",
            [
                call(function_name("aina", destructive.aina_id), {}, call_id="call_activate"),
                call(tool, destructive.arguments, call_id="call_destructive"),
                reply("Deleted."),
            ],
            approve,
        )


def tier_catalog(tier: Tier) -> SyntheticCatalog:
    """The tier's synthetic packages: enough to reach ``synthetic_total`` registered AINAs (none without one)."""
    if not tier.synthetic_total:
        return synthetic_catalog(0)
    base = len(BUILTIN_AINAS) + len(tier.packages) + (len(SE_AINAS) if tier.bundled_ainas == "all" else 0)
    return synthetic_catalog(tier.synthetic_total - base)


def _host_api_routes(app: Any, examples: ExampleServers) -> dict[str, Any]:
    """Where the in-process MCP servers' Host API calls go: the default transport (bundled and example servers) and
    the transports example modules keep; every one must reach ``app``."""
    default = host._in_process
    routes = {"default": default[0] if default is not None else None} | {
        name: getattr(module, "HOST_TRANSPORT")
        for name, module in examples.modules.items()
        if hasattr(module, "HOST_TRANSPORT")
    }
    wrong = sorted(name for name, transport in routes.items() if getattr(transport, "app", None) is not app)
    if wrong:
        raise AssertionError(f"Host API calls of {wrong} do not reach the benchmarked app")
    return {"default_api_base": default[1] if default is not None else None, "routes_to_app": sorted(routes)}


async def _registered(repository: InMemoryRepository, categories: dict[str, str]) -> dict[str, Any]:
    """What the repository holds: AINAs and their package tools, skills and canvas tools; tool and skill records.

    ``category`` says where an AINA comes from (built-in, example, bundled, synthetic in its lifecycle state) and
    ``installation`` the actor's installation status (``implicit`` for built-in and bundled AINAs).
    """
    statuses = {item.aina_id: item.status for item in await repository.list_installations(**ACTOR)}
    ainas = []
    for record in sorted(await repository.list_ainas(), key=lambda item: item.manifest.aina.id):
        runtime = record.manifest.runtime
        aina_id = record.manifest.aina.id
        bundled = isinstance(runtime, PackageRuntimeDefinition) and runtime.bundled
        item: dict[str, Any] = {
            "id": aina_id,
            "category": "bundled" if bundled else categories.get(aina_id, "other"),
            "runtime": runtime.type,
            "status": record.status,
            "installation": "implicit" if bundled or aina_id in BUILTIN_AINAS else statuses.get(aina_id, "-"),
        }
        if isinstance(runtime, PackageRuntimeDefinition):
            canvas = runtime.package.canvas
            item.update(
                mcp_tools=len(runtime.tools),
                model_visible_tools=sum(1 for tool in runtime.tools if tool.model_visible),
                app_only_tools=sum(1 for tool in runtime.tools if not tool.model_visible),
                canvas_tools=len(canvas.tools) if canvas is not None else 0,
                skills=len(runtime.skills),
            )
        ainas.append(item)
    installations = await repository.list_installations(**ACTOR)
    return {
        "ainas": ainas,
        "tool_records": len(await repository.list_tools()),
        "skill_records": len(await repository.list_skills()),
        "installations": sorted(item.aina_id for item in installations if item.status == "active"),
    }


def _check(run: dict[str, Any], tier: Tier) -> dict[str, Any]:
    """Invariants (hard: violations raise) and measured facts about the advertised surfaces."""
    catalog = tier_catalog(tier)
    turns = run["turns"]
    entry_scope = run["scope_objects"]["entry"][0]
    registered = entry_scope.registered
    app_only_names = {name for name, item in registered.items() if item.owner_id == APP_ONLY_AINA} | {
        function_name("aina", APP_ONLY_AINA)
    }
    scheduler_entry = function_name("aina", UNIBOT_SCHEDULER_ID)
    entry_wires = [turns[name]["wire"][0] for name in ("entry", "entry_warm", "activate", "resume")]
    all_calls = [(name, call) for name, turn in turns.items() for call in turn["wire"]]
    advertised_everywhere = {item["name"] for _, call in all_calls for item in call["tools"]}
    failures = []
    for name, wire in all_calls:
        if not (wire["names_valid"] and wire["names_unique"]):
            failures.append(f"{name} call {wire['index']}: invalid or duplicate function names")
    for wire in entry_wires:
        names = {item["name"] for item in wire["tools"]}
        if names & app_only_names:
            failures.append(f"{APP_ONLY_AINA} is advertised in the entry surface: {sorted(names & app_only_names)}")
        if scheduler_entry in names:
            failures.append(f"{UNIBOT_SCHEDULER_ID} is advertised as a routable entry")
        if names != set(entry_scope.visible):
            failures.append("The entry surface on the wire differs from the scope the provider opened")
    routable = sorted(item.capability_id for item in entry_scope.visible.values() if item.kind == "aina")
    if UNIBOT_SCHEDULER_ID in routable:
        failures.append(f"{UNIBOT_SCHEDULER_ID} is routable")
    # Synthetic packages in an excluded lifecycle state: never routable, none of their functions ever advertised.
    excluded = catalog.excluded_function_names()
    excluded_advertised = {state: sorted(advertised_everywhere & names) for state, names in excluded.items()}
    excluded_routable = {
        state: sorted(set(routable) & {item.aina_id for item in catalog.by_state(state)}) for state in EXCLUDED_STATES
    }
    for state in EXCLUDED_STATES:
        if excluded_routable[state] or excluded_advertised[state]:
            failures.append(
                f"synthetic {state} AINAs reach the model: routable {excluded_routable[state]}, "
                f"advertised {excluded_advertised[state]}"
            )
    missing = sorted({item.aina_id for item in catalog.by_state("installed")} - set(routable))
    if missing:
        failures.append(f"installed synthetic AINAs are not routable: {missing}")
    se_routable = sorted(item for item in routable if item.startswith("unibot.se."))
    expected_se = sorted(SE_AINAS) if tier.bundled_ainas == "all" else []
    if tier.bundled_ainas in {"all", "none"} and se_routable != expected_se:
        failures.append(f"bundled_ainas={tier.bundled_ainas!r} but the routable SE AINAs are {se_routable}")
    if failures:
        raise AssertionError("; ".join(failures))
    statuses = {name: turn["statuses"] for name, turn in turns.items()}
    if any(status[-1] != "completed" for status in statuses.values()) or statuses["resume"][0] != "approval_required":
        raise AssertionError(f"Unexpected turn outcomes: {statuses}")
    resumed = turns["resume"]["wire"][2]
    resumed_scope = turns["resume"]["scopes"][-1]
    return {
        "function_names_valid_and_unique": True,
        "app_only_aina_absent_from_entry": True,
        "scheduler_not_routable": True,
        "entry_wire_matches_opened_scope": True,
        "uninstalled_ainas_absent_from_entry": True,
        "inactive_installation_ainas_absent_from_entry": True,
        "installed_synthetic_ainas_routable": True,
        "routable_ainas": routable,
        "app_only_names_advertised_anywhere": sorted(
            advertised_everywhere & (app_only_names | excluded.get("app_only", set()))
        ),
        "uninstalled_names_advertised_anywhere": excluded_advertised["uninstalled"],
        "inactive_names_advertised_anywhere": sorted(
            name for state in ("suspended", "disabled", "revoked") for name in excluded_advertised[state]
        ),
        "scheduler_entry_advertised_anywhere": scheduler_entry in advertised_everywhere,
        "resume": {
            "scope_method": resumed_scope["method"],
            "scope_id": resumed_scope["scope_id"],
            "advertised_tool_count": resumed["tool_count"],
            "activated_scope_tool_count": turns["resume"]["wire"][1]["tool_count"],
            "registered_count": resumed_scope["registered_count"],
            "same_surface_as_before_approval": resumed["tools_sha256"] == turns["resume"]["wire"][1]["tools_sha256"],
        },
    }


def _summary(run: dict[str, Any], invariants: dict[str, Any]) -> dict[str, Any]:
    turns = run["turns"]
    ainas = run["registered"]["ainas"]
    entry = turns["entry"]["wire"][0]
    entry_scope = turns["entry"]["scopes"][0]

    def surface(wire: dict[str, Any]) -> dict[str, Any]:
        return {
            key: wire[key]
            for key in ("tool_count", "tools_tokens", "tools_bytes", "system_prompt_tokens", "request_tokens")
        }

    return {
        "registered_ainas": len(ainas),
        "registered_by_category": dict(sorted(Counter(item["category"] for item in ainas).items())),
        "registered_package_tools": sum(item.get("mcp_tools", 0) for item in ainas),
        "registered_model_visible_tools": sum(item.get("model_visible_tools", 0) for item in ainas),
        "registered_app_only_tools": sum(item.get("app_only_tools", 0) for item in ainas),
        "registered_canvas_tools": sum(item.get("canvas_tools", 0) for item in ainas),
        "registered_skills": sum(item.get("skills", 0) for item in ainas),
        "routable_ainas": len(invariants["routable_ainas"]),
        "run_registered_functions": entry_scope["registered_count"],
        "entry": surface(entry),
        "scoped": {name.split(":", 1)[1]: surface(turn["wire"][0]) for name, turn in turns.items() if ":" in name},
        "activate": {"before": surface(turns["activate"]["wire"][0]), "after": surface(turns["activate"]["wire"][1])},
        "resume_advertised_tool_count": invariants["resume"]["advertised_tool_count"],
        "repository_calls": {name: turn["repository_calls"] for name, turn in turns.items()},
        "open_scope_repository_calls": entry_scope["repository_calls"],
    }


def strip_timing(value: Any) -> Any:
    if isinstance(value, dict):
        return {key: strip_timing(item) for key, item in value.items() if not key.endswith("_ms")}
    if isinstance(value, list):
        return [strip_timing(item) for item in value]
    return value


async def _run_once(tier: Tier, *, sql: bool) -> dict[str, Any]:
    with TemporaryDirectory(prefix=f"unibot-static-{tier.name}-") as directory:
        return await TierRun(tier, Path(directory), sql=sql).run()


def _sql_view(run: dict[str, Any]) -> dict[str, Any]:
    return {
        name: {
            key: turn[key]
            for key in (
                "statuses",
                "latency_ms",
                "repository_calls",
                "repository_calls_by_method",
                "sql_statements",
                "sql_statements_by_verb",
                "sql_statements_by_table",
                "redis_operations",
            )
        }
        | {
            "open_scope": [
                {key: scope[key] for key in ("method", "latency_ms", "repository_calls", "sql_statements")}
                for scope in turn["scopes"]
            ]
        }
        for name, turn in run["turns"].items()
    }


async def run_tier(tier: Tier) -> dict[str, Any]:
    """Run the tier twice in memory and twice on SQLite; every result except timings must repeat exactly.

    The second run of each pair is reported, so its timings leave out process start-up (imports, first-use caches).
    """
    with _offline_telemetry_quiet():
        runs = [await _run_once(tier, sql=False) for _ in range(2)]
        sql_runs = [await _run_once(tier, sql=True) for _ in range(2)]
    for run in (runs[0], *sql_runs):
        _check(run, tier)
    invariants = _check(runs[1], tier)
    for run in (*runs, *sql_runs):
        run.pop("scope_objects")
    if strip_timing(runs[0]) != strip_timing(runs[1]):
        raise AssertionError(f"Tier {tier.name}: two consecutive runs measured different surfaces or calls")
    sql_views = [_sql_view(run) for run in sql_runs]
    if strip_timing(sql_views[0]) != strip_timing(sql_views[1]):
        raise AssertionError(f"Tier {tier.name}: two consecutive SQLite runs executed different statements")
    for name, turn in runs[1]["turns"].items():
        if sql_runs[1]["turns"][name]["wire"] != turn["wire"]:
            raise AssertionError(f"Tier {tier.name}: the {name} wire differs between the in-memory and SQL repository")
    reported = runs[1]
    synthetic = tier_catalog(tier).describe()
    return {
        "description": tier.description,
        "packages": list(tier.packages),
        "bundled_ainas": tier.bundled_ainas,
        "synthetic": synthetic if synthetic["count"] else None,
        "installed": reported["installed"],
        "host_api": reported["host_api"],
        "registered": reported["registered"],
        "summary": _summary(reported, invariants),
        "invariants": {**invariants, "deterministic_across_two_runs": True},
        "turns": reported["turns"],
        "sql": {
            "backend": "PersistentRepository on SQLite (sqlite+aiosqlite), schema from store.schema.ensure_schema",
            "turns": sql_views[1],
        },
    }


def git_state() -> dict[str, Any]:
    def git(*args: str) -> str:
        return subprocess.run(["git", *args], cwd=BACKEND, capture_output=True, text=True, check=True).stdout.strip()

    return {
        "git_sha": git("rev-parse", "--short=7", "HEAD"),
        "src_modified": bool(git("status", "--porcelain", "--", "src")),
    }


async def run_static(tiers: list[Tier], *, label: str) -> dict[str, Any]:
    results = {tier.name: await run_tier(tier) for tier in tiers}
    return {
        "schema": REPORT_SCHEMA,
        "label": label,
        **git_state(),
        "token_encoding": ENCODING,
        "canonical_json": 'json.dumps(value, sort_keys=True, separators=(",", ":"))',
        "settings": {
            key: value.as_posix() if isinstance(value, Path) else value
            for key, value in settings_overrides(Path("<work>"), "<tier.bundled_ainas>").items()
        },
        "tiers": results,
        "scaling": scaling(results),
    }
