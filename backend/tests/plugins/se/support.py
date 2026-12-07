"""A Superbot app with the ten SE AINAs registered (``POST /ainas/packages``) and installed for the test user.

The packages declare their production MCP URL on the bundled host, which only Superbot's own bundled registration
may claim (``aina/package/bundled.py``, tested in ``test_bundled_startup``). Here each package is registered as an
ordinary package whose ``tools.mcp.url`` is rewritten to a loopback test URL that ``McpToolClient(servers=...)``
maps to the package's in-process MCP server; nothing else in the package changes. Host API calls of the servers reach the app in process (``unibot_aina`` default transport).
"""

from __future__ import annotations

import functools
import json
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any

import httpx
from fastapi import FastAPI
from fastapi.testclient import TestClient
from unibot_aina import host as host_module

from tests.support.fake_llm import ScriptedLLM
from tests.test_aina_package import _settings
from tianzhou_agent_platform.aina.document.service import DocumentService
from tianzhou_agent_platform.aina.package.mcp_client import McpCallResult, McpToolClient
from tianzhou_agent_platform.aina.package.service import ToolOutcome
from tianzhou_agent_platform.aina.project import build_project_archive
from tianzhou_agent_platform.aina.protocol.models import AinaInstallation, AinaRecord
from tianzhou_agent_platform.main import create_app
from tianzhou_agent_platform.services.agent_integration.capabilities import function_name
from tianzhou_agent_platform.store.nas.filesystem import NasStore
from unibot_plugins.se_api import server as api_server
from unibot_plugins.se_arch import server as arch_server
from unibot_plugins.se_code import server as code_server
from unibot_plugins.se_dfx import server as dfx_server
from unibot_plugins.se_dlv import server as dlv_server
from unibot_plugins.se_plan import server as plan_server
from unibot_plugins.se_rel import server as rel_server
from unibot_plugins.se_req import server as req_server
from unibot_plugins.se_sec import server as sec_server
from unibot_plugins.se_test import server as test_server
from unibot_plugins.sekit import package_files

API_BASE = "http://testserver/aina-host/v1"
SERVERS: dict[str, ModuleType] = {
    "unibot.se.req": req_server,
    "unibot.se.dfx": dfx_server,
    "unibot.se.rel": rel_server,
    "unibot.se.arch": arch_server,
    "unibot.se.api": api_server,
    "unibot.se.sec": sec_server,
    "unibot.se.plan": plan_server,
    "unibot.se.code": code_server,
    "unibot.se.test": test_server,
    "unibot.se.dlv": dlv_server,
}
REQ, DFX, REL, ARCH, API, SEC, PLAN, CODE, TEST, DLV = SERVERS


def local_url(aina_id: str) -> str:
    return f"http://127.0.0.1:8790/{aina_id}/mcp"


def package(aina_id: str) -> dict[str, bytes]:
    """The package files exactly as shipped."""
    return package_files(Path(SERVERS[aina_id].PACKAGE_DIR))


def manifest(aina_id: str) -> dict[str, Any]:
    return json.loads(package(aina_id)["aina.json"])


def local_package(aina_id: str) -> dict[str, bytes]:
    files = package(aina_id)
    data = json.loads(files["aina.json"])
    data["tools"]["mcp"]["url"] = local_url(aina_id)
    return {**files, "aina.json": json.dumps(data).encode()}


def model_function(aina_id: str, tool: str) -> str:
    """The function name the model sees for a package tool."""
    return function_name("mcp", f"{aina_id}.{tool}")


class CountingMcp(McpToolClient):
    def __init__(self, servers: dict[str, Any]) -> None:
        super().__init__(servers=servers)
        self.calls: list[tuple[str, dict[str, Any]]] = []

    async def call_tool(self, url: str, name: str, arguments: dict[str, Any], **kwargs: Any) -> McpCallResult:
        self.calls.append((name, dict(arguments)))
        return await super().call_tool(url, name, arguments, **kwargs)


@dataclass
class SeHost:
    client: TestClient
    app: FastAPI
    llm: ScriptedLLM
    mcp: CountingMcp
    installations: dict[str, AinaInstallation] = field(default_factory=dict)
    _sequence: int = 0

    def run(self, function: Callable[..., Any], *args: Any, **kwargs: Any) -> Any:
        return self.client.portal.call(functools.partial(function, *args, **kwargs))  # type: ignore[union-attr]

    def record(self, aina_id: str) -> AinaRecord:
        return self.run(self.app.state.repository.get_aina, aina_id)

    def outcome(self, aina_id: str, tool: str, *, conversation_id: str | None = None, **arguments: Any) -> ToolOutcome:
        """Call an exposed tool the way the agent does (host argument check, context token, MCP, Host API).

        With ``conversation_id`` the call may read the attachments of that conversation whose file_ref it is passed.
        """
        self._sequence += 1
        return self.run(
            self.app.state.aina_packages.call_tool,
            self.record(aina_id),
            self.installations[aina_id],
            tool,
            arguments,
            invocation_id=f"call_{self._sequence}",
            conversation_id=conversation_id,
            workspace_id=None,
        )

    def call(self, aina_id: str, tool: str, *, conversation_id: str | None = None, **arguments: Any) -> dict[str, Any]:
        visible = self.outcome(aina_id, tool, conversation_id=conversation_id, **arguments).visible
        return visible["structuredContent"]  # type: ignore[no-any-return]

    def attach(self, name: str, data: bytes) -> tuple[str, str]:
        """(conversation id, file_ref) of a file the user attached to a message of a new conversation."""
        conversation_id = self.client.post("/conversations", json={"title": "Attachments"}).json()["id"]
        uploaded = self.client.post("/attachments", files={"file": (name, data, "text/plain")})
        assert uploaded.status_code == 201, uploaded.text
        file_ref = uploaded.json()["file_ref"]
        state = self.app.state
        conversation = self.run(state.conversation_service.get, conversation_id)
        self.run(state.chat_attachments.bind, conversation, [file_ref])
        return conversation_id, file_ref

    # --- the user's own documents, as the Documents app writes them ---------------------------------------------

    @property
    def _actor(self) -> dict[str, str]:
        installation = self.installations[REQ]
        return {"user_id": installation.user_id, "tenant_id": installation.tenant_id}

    def put_document(self, name: str, content: str) -> None:
        documents: DocumentService = self.app.state.document_service
        try:
            self.run(documents.update_document, name, content, **self._actor)
        except Exception:  # noqa: BLE001 - a missing document is created
            self.run(documents.create_document, name, content, **self._actor)

    def read_document(self, name: str) -> str:
        documents: DocumentService = self.app.state.document_service
        return self.run(documents.get_document, name, **self._actor).content  # type: ignore[no-any-return]

    def document_json(self, name: str) -> Any:
        return json.loads(self.read_document(name))

    def document_names(self) -> list[str]:
        documents: DocumentService = self.app.state.document_service
        return [item.name for item in self.run(documents.list_documents, **self._actor)]


@contextmanager
def se_host(tmp_path: Path, llm: ScriptedLLM | None = None) -> Iterator[SeHost]:
    saved = host_module._in_process  # noqa: SLF001 - process-global; restored below
    mcp = CountingMcp({local_url(aina_id): module.mcp for aina_id, module in SERVERS.items()})
    scripted = llm or ScriptedLLM([])
    app = create_app(
        settings=_settings(),
        llm=scripted,
        mcp_client=mcp,
        document_service=DocumentService(NasStore(tmp_path)),
    )
    try:
        host_module.set_default_transport(httpx.ASGITransport(app=app), api_base=API_BASE)
        with TestClient(app) as client:
            se = SeHost(client=client, app=app, llm=scripted, mcp=mcp)
            for aina_id in SERVERS:
                archive = build_project_archive(local_package(aina_id))
                registered = client.post(
                    "/ainas/packages", files={"file": (f"{aina_id}.aina.zip", archive, "application/zip")}
                )
                assert registered.status_code == 201, registered.text
                installed = client.post(
                    f"/ainas/{aina_id}/install", json={"granted_permissions": ["documents.read", "documents.write"]}
                )
                assert installed.status_code == 200, installed.text
                se.installations[aina_id] = AinaInstallation.model_validate(
                    {
                        key: value
                        for key, value in installed.json().items()
                        if key not in {"configured_secrets", "oauth_connected"}
                    }
                )
            mcp.calls.clear()
            yield se
    finally:
        if saved is None:
            host_module.set_default_transport(None)
        else:
            host_module.set_default_transport(saved[0], api_base=saved[1])
