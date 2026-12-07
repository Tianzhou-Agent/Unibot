"""Bundled first-party AINAs (design §11): packages shipped with Superbot under ``unibot_plugins``.

Each ``unibot_plugins/<name>/`` with a ``package/aina.json`` holds an ordinary AINA 2.0 package folder and its MCP
server (``server.py``, an ``mcp`` object). At startup the host registers the selected ones (``bundled_ainas``) and
serves their tools in process; their Host API calls reach this app in process too. Their code imports only the MCP
SDK and ``unibot_aina``, so moving one to its own MCP server needs no change but its URL.

Bundled packages are platform-signed: every user has them without an installation, with every declared scope.
"""

from __future__ import annotations

import importlib
import json
import logging
from collections.abc import AsyncIterator, Iterable, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, cast
from urllib.parse import urlsplit

import httpx
from unibot_aina import host as aina_host

from tianzhou_agent_platform.aina.package.models import PackageRuntimeDefinition
from tianzhou_agent_platform.aina.project import build_project_archive
from tianzhou_agent_platform.aina.protocol.models import AinaInstallation, AinaRecord
from tianzhou_agent_platform.core.errors import PlatformError

if TYPE_CHECKING:
    from tianzhou_agent_platform.aina.package.service import AinaPackageService

logger = logging.getLogger(__name__)

# The MCP URL host of bundled packages; it never resolves (their servers run in process), and only packages
# registered through ``register_bundled`` may claim it.
BUNDLED_HOST = "bundled.unibot.invalid"
PLUGINS_PACKAGE = "unibot_plugins"


class InstallationLookup(Protocol):
    async def get_installation(self, *, tenant_id: str, user_id: str, aina_id: str) -> AinaInstallation: ...


class AinaListing(Protocol):
    async def list_ainas(self) -> list[AinaRecord]: ...


def is_bundled_url(url: str) -> bool:
    return urlsplit(url).hostname == BUNDLED_HOST


def is_bundled(record: AinaRecord) -> bool:
    runtime = record.manifest.runtime
    return isinstance(runtime, PackageRuntimeDefinition) and runtime.bundled


def bundled_installation(record: AinaRecord, *, tenant_id: str, user_id: str) -> AinaInstallation:
    """The implicit installation of a bundled package: every declared scope, default configuration."""
    runtime = record.manifest.runtime
    assert isinstance(runtime, PackageRuntimeDefinition)
    return AinaInstallation(
        user_id=user_id,
        tenant_id=tenant_id,
        aina_id=record.manifest.aina.id,
        installed_version=record.manifest.aina.version,
        granted_permissions=sorted(item.scope for item in runtime.package.permissions),
    )


async def effective_installation(
    repository: InstallationLookup, record: AinaRecord, *, tenant_id: str, user_id: str
) -> AinaInstallation | None:
    """The user's installation of an AINA, or a bundled package's implicit one."""
    if is_bundled(record):
        return bundled_installation(record, tenant_id=tenant_id, user_id=user_id)
    try:
        installation = await repository.get_installation(
            tenant_id=tenant_id, user_id=user_id, aina_id=record.manifest.aina.id
        )
        return cast(AinaInstallation, installation)
    except PlatformError as exc:
        if exc.code != "RESOURCE_NOT_FOUND":
            raise
    return None


async def with_bundled(
    repository: AinaListing, installations: list[AinaInstallation], *, tenant_id: str, user_id: str
) -> list[AinaInstallation]:
    """A user's installations plus the implicit ones of every registered bundled package."""
    bundled = {
        record.manifest.aina.id: bundled_installation(record, tenant_id=tenant_id, user_id=user_id)
        for record in await repository.list_ainas()
        if record.status == "registered" and is_bundled(record)
    }
    return [*(item for item in installations if item.aina_id not in bundled), *bundled.values()]


# --- Discovery and startup registration ---------------------------------------------------------------------------


class BundledRegistry(AinaListing, Protocol):
    async def remove_aina(self, aina_id: str) -> None: ...


@dataclass(frozen=True)
class BundledPlugin:
    aina_id: str
    # The module of its MCP server, e.g. ``unibot_plugins.se_req.server``.
    module: str
    package_dir: Path
    mcp_url: str

    def archive(self) -> bytes:
        """The package folder as an ``.aina.zip`` archive (hidden files and caches left out)."""
        files = {
            path.relative_to(self.package_dir).as_posix(): path.read_bytes()
            for path in sorted(self.package_dir.rglob("*"))
            if path.is_file()
            and not any(part.startswith((".", "__")) for part in path.relative_to(self.package_dir).parts)
        }
        return build_project_archive(files)

    def server(self) -> Any:
        """Its ``mcp`` server, imported without the MCP SDK's logging setup reconfiguring the host's root logger."""
        root = logging.getLogger()
        handlers, level = list(root.handlers), root.level
        try:
            return importlib.import_module(self.module).mcp
        finally:
            root.handlers[:] = handlers
            root.setLevel(level)


def discover_bundled() -> list[BundledPlugin]:
    """Every bundled plugin by AINA id: each ``unibot_plugins/<name>/`` with ``package/aina.json`` and ``server.py``.

    Folders without a package (shared code such as ``sekit``, leftover caches) are skipped. A package must serve
    its tools at the bundled host and its AINA id must be unique.
    """
    try:
        root = importlib.import_module(PLUGINS_PACKAGE)
    except ImportError:
        return []
    plugins: dict[str, BundledPlugin] = {}
    for base in (Path(item) for item in root.__path__):
        for folder in sorted(item for item in base.iterdir() if item.is_dir()):
            manifest = folder / "package" / "aina.json"
            if not manifest.is_file():
                continue
            if not (folder / "server.py").is_file():
                raise RuntimeError(f"Bundled plugin {folder.name!r} has a package but no server.py")
            data = json.loads(manifest.read_text(encoding="utf-8"))
            aina_id, mcp_url = str(data["aina"]["id"]), str(data["tools"]["mcp"]["url"])
            if not is_bundled_url(mcp_url):
                raise RuntimeError(
                    f"Bundled plugin {folder.name!r} must serve its MCP tools at https://{BUNDLED_HOST}/"
                )
            if aina_id in plugins:
                raise RuntimeError(f"Bundled plugins {plugins[aina_id].module!r} and {folder.name!r} share {aina_id!r}")
            plugins[aina_id] = BundledPlugin(
                aina_id, f"{PLUGINS_PACKAGE}.{folder.name}.server", folder / "package", mcp_url
            )
    return [plugins[key] for key in sorted(plugins)]


def select_bundled(selection: str, plugins: Iterable[BundledPlugin]) -> list[BundledPlugin]:
    """The plugins ``selection`` names: ``all``, ``none`` (or empty) or comma-separated AINA ids."""
    available = {plugin.aina_id: plugin for plugin in plugins}
    value = selection.strip()
    if value.lower() == "all":
        return list(available.values())
    if value.lower() in {"", "none"}:
        return []
    wanted = list(dict.fromkeys(item.strip() for item in value.split(",") if item.strip()))
    unknown = [item for item in wanted if item not in available]
    if unknown:
        raise ValueError(
            f"UNIBOT_BUNDLED_AINAS names unknown bundled AINAs: {', '.join(unknown)}; "
            f"available: {', '.join(available) or 'none'} (or 'all' / 'none')"
        )
    return [available[item] for item in wanted]


async def remove_stale_bundled(repository: BundledRegistry, *, known: set[str], keep: set[str]) -> list[str]:
    """Remove the bundled records of shipped plugins (``known``) that are no longer selected (``keep``).

    Only records registered as bundled are touched; a user's own installation of any AINA never is.
    """
    removed = []
    for record in await repository.list_ainas():
        aina_id = record.manifest.aina.id
        if is_bundled(record) and aina_id in known and aina_id not in keep:
            await repository.remove_aina(aina_id)
            removed.append(aina_id)
    return removed


# The Host API transports of the running apps that serve bundled AINAs, oldest first, and the default transport
# that was in place before the first of them started (``unibot_aina`` keeps one process-global default).
_running: list[tuple[httpx.AsyncBaseTransport, str]] = []
_before: list[tuple[httpx.AsyncBaseTransport, str] | None] = []


@contextmanager
def _host_api_in_process(app: Any, api_base: str) -> Iterator[None]:
    """Route the bundled servers' Host API calls to ``app`` while it runs; then hand the route back.

    On exit the default goes to the newest app still running, else to whatever was in place before any of them,
    unless someone else replaced it in the meantime; overlapping apps may stop in any order.
    """
    entry: tuple[httpx.AsyncBaseTransport, str] = (httpx.ASGITransport(app=app), api_base)
    if not _running:
        _before[:] = [aina_host._in_process]  # noqa: SLF001 - the process-global default, restored below
    _running.append(entry)
    aina_host.set_default_transport(entry[0], api_base=api_base)
    try:
        yield
    finally:
        current = aina_host._in_process  # noqa: SLF001
        ours = current is not None and current[0] is entry[0]
        _running[:] = [item for item in _running if item is not entry]
        if ours:
            fallback = _running[-1] if _running else _before[0]
            if fallback is None:
                aina_host.set_default_transport(None)
            else:
                aina_host.set_default_transport(fallback[0], api_base=fallback[1])


@asynccontextmanager
async def register_bundled(
    service: AinaPackageService,
    repository: BundledRegistry,
    app: Any,
    *,
    selection: str,
    documents_enabled: bool,
    api_base: str,
) -> AsyncIterator[list[AinaRecord]]:
    """Serve and register the selected bundled AINAs for the lifetime of an app, then undo what it changed.

    The bundled servers' Host API calls reach ``app`` in process (``unibot_aina`` default transport). On exit,
    also after a failed startup, the MCP client mounts and the default transport are restored, so apps never leak
    that process-global state into each other. Stale bundled records (shipped plugins no longer selected) are
    removed; other records are never touched. The SE AINAs keep their state in Documents, so without Documents
    nothing is registered.
    """
    plugins = discover_bundled()
    selected = select_bundled(selection, plugins)
    if selected and not documents_enabled:
        logger.warning("Bundled AINAs need Documents, which are not configured; none is registered")
        selected = []
    removed = await remove_stale_bundled(
        repository, known={plugin.aina_id for plugin in plugins}, keep={plugin.aina_id for plugin in selected}
    )
    if removed:
        logger.info("Removed bundled AINAs that are no longer selected: %s", ", ".join(removed))
    if not selected:
        yield []
        return
    mounted: dict[str, tuple[bool, Any]] = {}
    with _host_api_in_process(app, api_base):
        try:
            records: list[AinaRecord] = []
            for plugin in selected:
                servers = service.mcp.servers
                mounted.setdefault(plugin.mcp_url, (plugin.mcp_url in servers, servers.get(plugin.mcp_url)))
                servers[plugin.mcp_url] = plugin.server()
                try:
                    records.append(await service.register(plugin.archive(), bundled=True))
                except PlatformError as exc:
                    if exc.code != "CONFLICT":
                        raise
                    # Another runtime (a user's own package) already holds the id: leave it alone.
                    logger.warning("Bundled AINA %s is not registered: %s", plugin.aina_id, exc.message)
            yield records
        finally:
            for url, (present, server) in mounted.items():
                if present:
                    service.mcp.servers[url] = server
                else:
                    service.mcp.servers.pop(url, None)
