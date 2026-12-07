from __future__ import annotations

import asyncio
import logging
import re
from contextlib import AsyncExitStack, asynccontextmanager
from typing import Any, AsyncIterator, Awaitable, cast
from uuid import uuid4

import httpx
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from langchain_core.language_models.chat_models import BaseChatModel
from langgraph.checkpoint.memory import InMemorySaver

from tianzhou_agent_platform.aina.builtin import ensure_builtin_ainas
from tianzhou_agent_platform.aina.document.service import DocumentService
from tianzhou_agent_platform.aina.document.task_service import DocumentEditTaskService, DocumentEditWorker
from tianzhou_agent_platform.aina.package.canvas_calls import CanvasCallBroker
from tianzhou_agent_platform.aina.package.canvas_host import HeadlessCanvasHost
from tianzhou_agent_platform.aina.package.bundled import register_bundled
from tianzhou_agent_platform.core.client_preferences import LOCALE_HEADER, TIMEZONE_HEADER, remember_client_preferences
from tianzhou_agent_platform.aina.package.mcp_client import McpToolClient
from tianzhou_agent_platform.aina.package.service import AinaPackageService
from tianzhou_agent_platform.aina.package.ui import PackageUiStore
from tianzhou_agent_platform.aina.package.tasks import AinaTaskService
from tianzhou_agent_platform.aina.gateway import RemoteCapabilityGateway
from tianzhou_agent_platform.aina.managed import ManagedAinaRuntime
from tianzhou_agent_platform.aina.project_service import (
    AinaProjectArtifactStore,
    AinaProjectService,
    InMemoryAinaProjectArtifactStore,
    NasAinaProjectArtifactStore,
)
from tianzhou_agent_platform.aina.scheduler import AinaScheduler
from tianzhou_agent_platform.api.aina_host import HOST_API_PREFIX, JWKS_PATH
from tianzhou_agent_platform.api.aina_ui import AINA_UI_PREFIX
from tianzhou_agent_platform.api.errors import install_exception_handlers
from tianzhou_agent_platform.api.auth import SESSION_COOKIE
from tianzhou_agent_platform.api.dependencies import RequestActor
from tianzhou_agent_platform.api.router import create_router


from tianzhou_agent_platform.config import AgentSettings
from tianzhou_agent_platform.model_providers.factory import create_model_from_runtime, describe_model
from unibot_agent.history import native_to_wire
from unibot_agent.model_calls import StandaloneCallRecorder
from tianzhou_agent_platform.model_providers.tokens import output_token_reserve
from tianzhou_agent_platform.observability.service import ObservabilityAspect
from tianzhou_agent_platform.observability.query import ObsQueryService
from tianzhou_agent_platform.observability.stream import RedisObsIngestWorker
from tianzhou_agent_platform.observability.analytics import OperationsAnalyticsService
from tianzhou_agent_platform.observability.logging import ObservationLogHandler
from tianzhou_agent_platform.store.aina_file_blobs import MemoryFileBlobs, NasFileBlobs
from tianzhou_agent_platform.store.memory_repository import InMemoryRepository
from tianzhou_agent_platform.observability.telemetry import (
    DurableBufferSpanProcessor,
    setup_tracer_provider,
    shutdown_tracer_provider,
)
from tianzhou_agent_platform.store.lifecycle import StorageStores, create_storage_stores
from tianzhou_agent_platform.store.schema import ensure_schema
from tianzhou_agent_platform.store.checkpoint import MySqlCheckpointSaver, graph_checkpoint_tables
from tianzhou_agent_platform.store.observability_raw import RawIoWriter
from tianzhou_agent_platform.store.observability_store import ObservabilityStore
from tianzhou_agent_platform.store.observability_buffer import build_producer_instance_id
from tianzhou_agent_platform.store.observability_redis import RedisObsBuffer
from tianzhou_agent_platform.store.repository import (
    CONVERSATION_RUN_TTL_SECONDS,
    PersistentRepository,
    repository_tables,
)
from tianzhou_agent_platform.store.runtime_check import (
    RUNTIME_CHECK_RESOURCE,
    run_storage_runtime_check,
    runtime_check_table,
)
from tianzhou_agent_platform.store.settings import StorageSettings
from tianzhou_agent_platform.sandbox.factory import create_sandbox_service
from tianzhou_agent_platform.sandbox.service import SandboxService
from tianzhou_agent_platform.auth.service import AuthService
from tianzhou_agent_platform.tasks.service import TaskEventBroker, TaskService
from tianzhou_agent_platform.tasks.store import InMemorySessionTaskStore, MySqlSessionTaskStore


def create_app(
    *,
    settings: AgentSettings | None = None,
    repository: InMemoryRepository | None = None,
    storage_settings: StorageSettings | None = None,
    llm: BaseChatModel | None = None,
    capability_http_client: httpx.AsyncClient | None = None,
    model_health_http_client: httpx.AsyncClient | None = None,
    document_service: DocumentService | None = None,
    aina_project_artifact_store: AinaProjectArtifactStore | None = None,
    sandbox_service: SandboxService | None = None,
    github_auth_http_client: httpx.AsyncClient | None = None,
    huawei_auth_http_client: httpx.AsyncClient | None = None,
    oidc_auth_http_client: httpx.AsyncClient | None = None,
    mcp_client: McpToolClient | None = None,
    aina_oauth_http_client: httpx.AsyncClient | None = None,
    enforce_auth: bool = False,
) -> FastAPI:
    resolved_settings = settings or AgentSettings()
    storage_stores: StorageStores | None = None
    resolved_repository: InMemoryRepository

    # OBS pipeline: Redis Streams durable buffer, dedicated MySQL pool and raw IO.
    obs_store: ObservabilityStore | None = None
    obs_buffer: RedisObsBuffer | None = None
    obs_ingest_worker: RedisObsIngestWorker | None = None
    obs_query_service: ObsQueryService | None = None
    raw_io_writer: RawIoWriter | None = None
    if resolved_settings.obs_enabled and storage_settings is not None:
        obs_store = ObservabilityStore.from_dsn(storage_settings.mysql_dsn.get_secret_value())
        raw_io_writer = RawIoWriter(
            resolved_settings.obs_raw_root,
            max_file_size_bytes=storage_settings.nas_max_file_size_bytes,
        )
        producer_instance_id = build_producer_instance_id(resolved_settings.node_id)
        obs_redis_secret = storage_settings.obs_redis_dsn or storage_settings.redis_dsn
        obs_redis_url = obs_redis_secret.get_secret_value()
        obs_buffer = RedisObsBuffer.from_url(
            obs_redis_url,
            producer_instance_id,
            socket_timeout=storage_settings.redis_timeout_seconds,
            stream_key=resolved_settings.obs_redis_stream_key,
            producers_key=resolved_settings.obs_redis_producers_key,
            durability_timeout_ms=resolved_settings.obs_redis_durability_timeout_ms,
            wait_replicas=resolved_settings.obs_redis_wait_replicas,
        )
        obs_ingest_worker = RedisObsIngestWorker.from_url(
            obs_redis_url,
            obs_store,
            producer_instance_id,
            socket_timeout=storage_settings.redis_timeout_seconds,
            stream_key=resolved_settings.obs_redis_stream_key,
            group_name=resolved_settings.obs_redis_group_name,
            dlq_key=resolved_settings.obs_redis_dlq_key,
            producers_key=resolved_settings.obs_redis_producers_key,
            claim_idle_ms=resolved_settings.obs_redis_claim_idle_ms,
            producer_stale_seconds=resolved_settings.obs_redis_producer_stale_seconds,
            durability_timeout_ms=resolved_settings.obs_redis_durability_timeout_ms,
            wait_replicas=resolved_settings.obs_redis_wait_replicas,
            retention_days=resolved_settings.obs_retention_days,
            raw_root=resolved_settings.obs_raw_root,
        )
        obs_query_service = ObsQueryService(obs_store, resolved_settings.obs_raw_root)

    if repository is None and storage_settings is not None:
        storage_stores = create_storage_stores(
            storage_settings,
            mysql_resource_tables={
                **repository_tables,
                **graph_checkpoint_tables,
                RUNTIME_CHECK_RESOURCE: runtime_check_table,
            },
        )
        resolved_repository = PersistentRepository(
            storage_stores,
            # Disabling the OBS pipeline keeps legacy Trace/LLMCall tables
            # writable and restart-recoverable.
            persist_observability=not resolved_settings.obs_enabled,
            obs_trace_status_resolver=(
                (lambda trace_id: _resolve_obs_trace_status(obs_store, trace_id))
                if obs_store is not None
                else None
            ),
        )
    else:
        resolved_repository = repository or InMemoryRepository()
    resolved_document_service = document_service or (
        DocumentService(storage_stores.nas) if storage_stores is not None else None
    )
    resolved_aina_project_artifact_store = aina_project_artifact_store or (
        NasAinaProjectArtifactStore(storage_stores.nas)
        if storage_stores is not None
        else InMemoryAinaProjectArtifactStore()
    )
    aina_project_service = AinaProjectService(resolved_repository, resolved_aina_project_artifact_store)
    # The shared Redis gives scheduled runs, sandbox operations and document edits cross-node exclusion.
    # A persistent repository passed in brings its own stores; its Redis (if any) is the one to share.
    lease_stores = storage_stores or (
        resolved_repository.stores if isinstance(resolved_repository, PersistentRepository) else None
    )
    leases = lease_stores.redis if lease_stores is not None else None
    resolved_sandbox_service = sandbox_service or create_sandbox_service(
        resolved_settings,
        resolved_repository,
        enforce_isolation=enforce_auth,
        persistent_workspace_root=(
            storage_settings.nas_root_path / "workspaces"
            if storage_settings is not None
            else None
        ),
        leases=leases,
    )
    tracer_provider = (
        setup_tracer_provider(
            DurableBufferSpanProcessor(obs_buffer),
            service_instance_id=obs_buffer.producer_instance_id,
        )
        if obs_buffer is not None
        else None
    )
    observability = ObservabilityAspect(
        resolved_repository,
        buffer=obs_buffer,
        raw_io_writer=raw_io_writer,
        # Final fallback: direct OBS MySQL write when Redis is unavailable.
        obs_store=obs_store,
        # P0 fix: the aspect needs a Tracer (start_span), not a TracerProvider.
        tracer=(tracer_provider.get_tracer("unibot") if tracer_provider is not None else None),
    )
    obs_log_handler = (
        ObservationLogHandler(obs_buffer) if obs_buffer is not None else None
    )
    managed_aina_runtime = ManagedAinaRuntime(
        resolved_settings,
        resolved_repository,
        aina_project_service,
        resolved_sandbox_service,
    )
    # Configured model; an actor's selected provider model replaces it per request (see ModelRuntimes).
    resolved_llm: BaseChatModel | None = llm
    if resolved_llm is None and resolved_settings.llm_model and resolved_settings.llm_base_url:
        from tianzhou_agent_platform.model_providers.factory import create_native_chat_model

        resolved_llm = create_native_chat_model(
            model=resolved_settings.llm_model,
            api_key=resolved_settings.llm_api_key.get_secret_value()
            if resolved_settings.llm_api_key
            else "",
            base_url=resolved_settings.llm_base_url,
            timeout_seconds=resolved_settings.llm_timeout_seconds,
            max_completion_tokens=output_token_reserve(
                resolved_settings.context_window_tokens, resolved_settings.max_output_tokens
            ),
            max_retries=0,
        )
    def document_model_callbacks(model: BaseChatModel, task_id: str) -> list[Any]:
        model_name, endpoint = describe_model(model)
        return [
            StandaloneCallRecorder(
                call_sink=observability.record_llm_call,
                context_type="document_edit_task",
                context_id=task_id,
                model=model_name,
                endpoint=endpoint,
                to_wire=native_to_wire,
            )
        ]

    document_edit_task_service = (
        DocumentEditTaskService(
            resolved_document_service,
            resolved_repository,
            resolved_llm,
            model_callbacks=document_model_callbacks,
            leases=leases,
        )
        if resolved_document_service is not None
        else None
    )
    document_edit_worker = DocumentEditWorker(document_edit_task_service) if document_edit_task_service else None
    gateway = RemoteCapabilityGateway(
        resolved_settings,
        capability_http_client,
        managed_runtime=managed_aina_runtime,
        enforce_destination_policy=enforce_auth,
    )
    health_client = model_health_http_client or httpx.AsyncClient()
    scheduler = AinaScheduler(resolved_repository, gateway, node_id=resolved_settings.node_id, leases=leases)
    aina_packages = AinaPackageService(
        repository=resolved_repository,
        settings=resolved_settings,
        mcp=mcp_client,
        ui=PackageUiStore(resolved_aina_project_artifact_store),
        enforce_destination_policy=enforce_auth,
        oauth_http=aina_oauth_http_client,
    )
    auth_service = AuthService(
        settings=resolved_settings,
        repository=resolved_repository,
        github_http_client=github_auth_http_client,
        huawei_http_client=huawei_auth_http_client,
        oidc_http_client=oidc_auth_http_client,
    )
    task_store = (
        MySqlSessionTaskStore(storage_stores.mysql, storage_stores.redis)
        if storage_stores is not None
        else InMemorySessionTaskStore()
    )
    task_service = TaskService(
        resolved_repository,
        task_store,
        event_broker=TaskEventBroker(storage_stores.redis if storage_stores is not None else None),
        verification_timeout_seconds=resolved_settings.capability_timeout_seconds,
    )
    agent_checkpointer = (
        MySqlCheckpointSaver(storage_stores.mysql)
        if storage_stores is not None
        else InMemorySaver()
    )

    @asynccontextmanager
    async def lifespan(lifespan_app: FastAPI) -> AsyncIterator[None]:
        bundled = AsyncExitStack()
        try:
            if storage_stores is not None and storage_settings is not None:
                await ensure_schema(storage_stores.mysql.engine)
                storage_settings.nas_root_path.mkdir(parents=True, exist_ok=True)
                await cast(PersistentRepository, resolved_repository).initialize()
                lifespan_app.state.storage_status = await run_storage_runtime_check(storage_stores)
            if obs_buffer is not None and obs_store is not None:
                # Startup order: Redis durability check/group -> producer/consumer.
                resolved_settings.obs_raw_root.mkdir(parents=True, exist_ok=True)
                await obs_buffer.initialize()
                if obs_ingest_worker is not None:
                    await obs_ingest_worker.initialize()
                obs_buffer.start()
                if obs_log_handler is not None:
                    logging.getLogger().addHandler(obs_log_handler)
                if obs_ingest_worker is not None:
                    obs_ingest_worker.start()
            await ensure_builtin_ainas(
                resolved_repository,
                document_enabled=resolved_document_service is not None,
            )
            # Bundled first-party AINAs; their servers reach the Host API in process, through this app.
            await bundled.enter_async_context(
                register_bundled(
                    aina_packages,
                    resolved_repository,
                    lifespan_app,
                    selection=resolved_settings.bundled_ainas,
                    documents_enabled=resolved_document_service is not None,
                    api_base=f"http://unibot{HOST_API_PREFIX}",
                )
            )
            scheduler_task = asyncio.create_task(scheduler.run())
            lifespan_app.state.background_tasks.add(scheduler_task)
            if resolved_settings.aina_tool_check_hours > 0:
                # Not in background_tasks: it never ends by itself, so shutdown cancels it.
                lifespan_app.state.tool_check_task = asyncio.create_task(
                    _check_package_tools(aina_packages, resolved_settings.aina_tool_check_hours * 3600)
                )
            if document_edit_worker is not None:
                document_worker_task = asyncio.create_task(document_edit_worker.run())
                lifespan_app.state.background_tasks.add(document_worker_task)
            # Not in background_tasks: it waits for the old run leases to expire, so shutdown cancels it.
            lifespan_app.state.run_recovery_task = asyncio.create_task(_resume_interrupted_runs(lifespan_app))
            yield
        finally:
            scheduler.stop()
            for name in ("tool_check_task", "run_recovery_task"):
                waiting_task = getattr(lifespan_app.state, name, None)
                if waiting_task is not None:
                    waiting_task.cancel()
                    await asyncio.gather(waiting_task, return_exceptions=True)
            if document_edit_worker is not None:
                document_edit_worker.stop()
            background_tasks = cast(set[asyncio.Task[Any]], lifespan_app.state.background_tasks)
            if background_tasks:
                await asyncio.gather(*background_tasks, return_exceptions=True)
            await bundled.aclose()
            if canvas_host is not None:
                await canvas_host.aclose()
            # Stop new records, flush the Redis producer, then stop the consumer.
            if obs_log_handler is not None:
                logging.getLogger().removeHandler(obs_log_handler)
            if obs_buffer is not None:
                obs_buffer.close()
                await obs_buffer.wait_closed()
            if obs_ingest_worker is not None:
                await obs_ingest_worker.stop()
            if obs_buffer is not None:
                shutdown_tracer_provider()
            if obs_store is not None:
                await obs_store.close()
            await gateway.aclose()
            await resolved_sandbox_service.aclose()
            await auth_service.aclose()
            if model_health_http_client is None:
                await health_client.aclose()
            close = getattr(resolved_llm, "aclose", None)
            if close is not None:
                await close()
            if storage_stores is not None:
                await storage_stores.close()

    app = FastAPI(
        title="Tianzhou Agent Platform",
        version="0.1.0",
        lifespan=lifespan,
    )
    app.state.settings = resolved_settings
    app.state.repository = resolved_repository
    app.state.llm = resolved_llm
    # Feature services; the concrete repository is injected through their protocols.
    from tianzhou_agent_platform.conversations.attachment_service import AttachmentService
    from tianzhou_agent_platform.conversations.service import ConversationService
    from tianzhou_agent_platform.model_providers.service import ModelProviderService
    from tianzhou_agent_platform.services.chat import ChatService
    from tianzhou_agent_platform.services.run_stops import RunStops

    conversation_service = ConversationService(resolved_repository)
    aina_tasks = AinaTaskService(resolved_repository, conversation_service)
    model_provider_service = ModelProviderService(resolved_repository)
    app.state.conversation_service = conversation_service
    app.state.model_provider_service = model_provider_service
    app.state.capability_gateway = gateway
    app.state.model_health_http_client = health_client
    app.state.document_service = resolved_document_service
    app.state.aina_project_service = aina_project_service
    app.state.aina_packages = aina_packages
    # Plugin-private files (Host API storage/files): on the NAS when storage is configured.
    app.state.aina_file_blobs = NasFileBlobs(storage_stores.nas) if storage_stores is not None else MemoryFileBlobs()
    app.state.chat_attachments = AttachmentService(
        resolved_repository, app.state.aina_file_blobs, resolved_document_service
    )
    app.state.aina_tasks = aina_tasks
    async def canvas_host_session(conversation_id: str) -> str | None:
        """A session of the conversation's owner for the headless canvas host (none for the dev auth bypass user)."""
        owner = await resolved_repository.find_user_by_id((await conversation_service.get(conversation_id)).user_id)
        return auth_service.issue_session(owner) if owner is not None else None

    canvas_host = (
        HeadlessCanvasHost(frontend_base_url=resolved_settings.frontend_base_url, session_token=canvas_host_session)
        if resolved_settings.canvas_host_enabled
        else None
    )
    canvas_calls = CanvasCallBroker(storage_stores.redis if storage_stores is not None else None, headless=canvas_host)
    app.state.canvas_calls = canvas_calls
    app.state.managed_aina_runtime = managed_aina_runtime
    app.state.document_edit_task_service = document_edit_task_service
    app.state.document_edit_worker = document_edit_worker
    app.state.storage_stores = storage_stores
    app.state.storage_status = None
    app.state.observability = observability
    app.state.obs_store = obs_store
    app.state.obs_ingest_worker = obs_ingest_worker
    app.state.obs_buffer = obs_buffer
    app.state.obs_log_handler = obs_log_handler
    app.state.obs_query = obs_query_service or ObsQueryService(None, None)
    app.state.agent_checkpointer = agent_checkpointer
    app.state.operations_analytics = OperationsAnalyticsService(obs_store)
    from tianzhou_agent_platform.core.run_events import RunEventPublisher
    from tianzhou_agent_platform.services.agent_integration.adapters import (
        ConversationSessions,
        Memories,
        ModelRuntimes,
        agent_config,
    )
    from tianzhou_agent_platform.services.agent_integration.capabilities import CapabilityCatalog
    from tianzhou_agent_platform.services.agent_integration.executor import CapabilityExecutor
    from tianzhou_agent_platform.services.agent_integration.prompts import SystemPrompts
    from tianzhou_agent_platform.services.agent_integration.provider import AinaCapabilities
    from unibot_agent.agent import Agent

    run_events = RunEventPublisher(observability)
    catalog = CapabilityCatalog(
        settings=resolved_settings,
        registry=resolved_repository,
        document_service=resolved_document_service,
        auth_enforced=enforce_auth,
    )
    prompts = SystemPrompts(settings=resolved_settings, registry=resolved_repository, auth_enforced=enforce_auth)
    sessions = ConversationSessions(conversation_service, aina_tasks)
    model_runtimes = ModelRuntimes(
        settings=resolved_settings,
        model=resolved_llm,
        # Models the app builds itself follow the actor's model settings per request; an injected model is fixed.
        model_factory=(lambda runtime, **options: create_model_from_runtime(runtime, **options)) if llm is None else None,
    )
    app.state.model_runtimes = model_runtimes
    app.state.chat_service = ChatService(
        conversations=conversation_service,
        attachments=app.state.chat_attachments,
        model_providers=model_provider_service,
        events=run_events,
        runner=Agent(
            config=agent_config(resolved_settings),
            sessions=sessions,
            approvals=sessions,
            models=model_runtimes,
            capabilities=AinaCapabilities(
                registry=resolved_repository,
                conversations=conversation_service,
                catalog=catalog,
                prompts=prompts,
                executor=CapabilityExecutor(
                    repository=resolved_repository,
                    conversations=conversation_service,
                    gateway=gateway,
                    catalog=catalog,
                    prompts=prompts,
                    document_service=resolved_document_service,
                    document_edit_task_service=document_edit_task_service,
                    task_service=task_service,
                    packages=aina_packages,
                    aina_tasks=aina_tasks,
                    canvas_calls=canvas_calls,
                ),
            ),
            memory=Memories(resolved_repository),
            checkpointer=agent_checkpointer,
            events=run_events,
            model_call_log=observability.record_llm_call,
        ),
        stops=RunStops(storage_stores.redis if storage_stores is not None else None),
        aina_tasks=aina_tasks,
    )
    scheduler.chat_service = app.state.chat_service
    scheduler.catalog = catalog
    app.state.background_tasks = set()
    app.state.aina_scheduler = scheduler
    app.state.sandbox_service = resolved_sandbox_service
    app.state.auth_service = auth_service
    app.state.task_service = task_service
    app.state.auth_enforced = enforce_auth

    @app.middleware("http")
    async def attach_request_context(request: Request, call_next):  # type: ignore[no-untyped-def]
        request.state.request_trace_id = request.headers.get("X-Trace-ID") or f"request_{uuid4().hex}"
        remember_client_preferences(request.headers.get(LOCALE_HEADER), request.headers.get(TIMEZONE_HEADER))
        user = await auth_service.resolve_session(request.cookies.get(SESSION_COOKIE))
        if user is None and request.method == "POST" and _DEVELOPER_TOKEN_PATHS.match(request.url.path):
            user = await auth_service.resolve_developer_token(request.headers.get("authorization"))
        if user is None and resolved_settings.dev_auth_bypass:
            user = await auth_service.ensure_dev_user()
        if user is not None:
            request.state.user = user
            request.state.actor = RequestActor(user_id=user.id, tenant_id=user.tenant_id)
        elif enforce_auth and not _is_public_path(request.url.path):
            trace_id = request.state.request_trace_id
            return JSONResponse(
                status_code=401,
                content={
                    "error": {
                        "code": "AUTHENTICATION_REQUIRED",
                        "message": "Authentication is required",
                        "retryable": False,
                        "source": "auth",
                        "user_message": "请先登录。",
                        "trace_id": trace_id,
                    }
                },
                headers={"X-Trace-ID": trace_id},
            )
        response = await call_next(request)
        response.headers.setdefault("X-Trace-ID", request.state.request_trace_id)
        return response

    install_exception_handlers(app)
    app.include_router(create_router())

    return app


app = create_app(storage_settings=StorageSettings(), enforce_auth=True)


def _resolve_obs_trace_status(store: ObservabilityStore | None, trace_id: str) -> Awaitable[str | None]:
    """Phase-four fallback: resolve a trace's status from the OBS pipeline."""

    async def resolver() -> str | None:
        if store is None:
            return None
        canonical_trace_id = (
            trace_id[6:]
            if trace_id.startswith("trace_") and len(trace_id) == 38
            else trace_id
        )
        try:
            trace = await store.get_trace(canonical_trace_id)
        except Exception:  # noqa: BLE001 - resolver must never break reconciliation
            return None
        return trace["status"] if trace else None

    return resolver()


async def _check_package_tools(packages: AinaPackageService, interval_seconds: float) -> None:
    """Re-check every package's tools on a schedule (design §6.1), until the app stops."""
    log = logging.getLogger("tianzhou_agent_platform.aina.tool_check")
    while True:
        await asyncio.sleep(interval_seconds)
        try:
            outcomes = await packages.check_all_tools()
        except Exception:  # noqa: BLE001 - the next round tries again
            log.exception("AINA tool check failed")
            continue
        for aina_id, outcome in outcomes.items():
            if outcome != "ok":
                log.warning("AINA %s tool check: %s", aina_id, outcome)


async def _resume_interrupted_runs(app: FastAPI) -> None:
    """Continue the turns a restart or crash cut off: at once, and again once the run leases of the process that
    ran them have expired. The resumed runs are background tasks, so shutdown waits for them like any other run."""
    log = logging.getLogger("tianzhou_agent_platform.run_recovery")
    background_tasks = cast(set[asyncio.Task[Any]], app.state.background_tasks)

    async def resume() -> None:
        try:
            await app.state.chat_service.resume_interrupted()
        except Exception:  # noqa: BLE001 - the next round tries again
            log.exception("Interrupted turns could not be resumed")

    for delay in (0, CONVERSATION_RUN_TTL_SECONDS + 10):
        await asyncio.sleep(delay)
        task = asyncio.create_task(resume())
        background_tasks.add(task)
        task.add_done_callback(background_tasks.discard)


def run() -> None:
    uvicorn.run("tianzhou_agent_platform.main:app", host="0.0.0.0", port=8000, reload=False)


# The only routes a developer token (``aina publish``) may call: package validation, registration and tool refresh.
_DEVELOPER_TOKEN_PATHS = re.compile(r"^/ainas/(?:packages|packages/validate|[^/]+/tools/refresh)$")


def _is_public_path(path: str) -> bool:
    # The AINA Host API authenticates MCP servers with context tokens, never with a user session.
    return (
        path in {"/health", "/openapi.json", "/docs", "/redoc", JWKS_PATH}
        or path.startswith("/auth/")
        or path.startswith(f"{HOST_API_PREFIX}/")
        # Packaged UI files are public package content, served to sandboxed frames without a session.
        or path.startswith(f"{AINA_UI_PREFIX}/")
    )
