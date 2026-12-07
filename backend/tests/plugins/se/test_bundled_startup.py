"""Bundled first-party AINAs at startup (``aina/package/bundled.py``): discovery, ``UNIBOT_BUNDLED_AINAS``, the
Documents requirement, stale-record cleanup, and the process-global Host API transport across app lifespans."""

from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from unibot_aina import host as aina_host

from tests.plugins.se.support import DFX, DLV, REQ, SERVERS, local_package, local_url, manifest, model_function
from tests.support.fake_llm import ScriptedLLM, assistant, call_first_tool
from tests.test_aina_package import _settings
from tianzhou_agent_platform.aina.document.service import DocumentService
from tianzhou_agent_platform.aina.package import bundled
from tianzhou_agent_platform.aina.package.bundled import (
    BUNDLED_HOST,
    bundled_installation,
    discover_bundled,
    is_bundled,
    select_bundled,
)
from tianzhou_agent_platform.aina.package.mcp_client import McpToolClient
from tianzhou_agent_platform.aina.package.service import AinaPackageService
from tianzhou_agent_platform.aina.project import build_project_archive
from tianzhou_agent_platform.main import create_app
from tianzhou_agent_platform.services.agent_integration.capabilities import function_name
from tianzhou_agent_platform.store.memory_repository import InMemoryRepository
from tianzhou_agent_platform.store.nas.filesystem import NasStore

SE_IDS = sorted(SERVERS)
SENTINEL = (httpx.MockTransport(lambda request: httpx.Response(599)), "http://sentinel.invalid/aina-host/v1")


@pytest.fixture(autouse=True)
def sentinel_transport() -> Iterator[None]:
    """Each test starts with a known default transport and leaves the process as it found it."""
    saved = aina_host._in_process  # noqa: SLF001
    aina_host.set_default_transport(SENTINEL[0], api_base=SENTINEL[1])
    try:
        yield
    finally:
        aina_host._in_process = saved  # noqa: SLF001


def _app(
    tmp_path: Path,
    selection: str,
    *,
    documents: bool = True,
    repository: InMemoryRepository | None = None,
    mcp: McpToolClient | None = None,
    llm: ScriptedLLM | None = None,
) -> FastAPI:
    (tmp_path / "documents").mkdir(parents=True, exist_ok=True)
    return create_app(
        settings=_settings().model_copy(update={"bundled_ainas": selection}),
        llm=llm or ScriptedLLM([]),
        repository=repository,
        mcp_client=mcp,
        document_service=DocumentService(NasStore(tmp_path / "documents")) if documents else None,
    )


def _ainas(client: TestClient) -> dict[str, bool]:
    """Every registered package AINA by id: True when it is bundled."""
    records = client.portal.call(client.app.state.repository.list_ainas)  # type: ignore[union-attr,attr-defined]
    return {item.manifest.aina.id: is_bundled(item) for item in records if item.manifest.runtime.type == "package"}


def _transport() -> Any:
    current = aina_host._in_process  # noqa: SLF001
    return None if current is None else current[0]


def _serves(app: FastAPI) -> bool:
    """The default transport sends the bundled servers' Host API calls to ``app``."""
    transport = _transport()
    return isinstance(transport, httpx.ASGITransport) and transport.app is app


def _bundled_urls(mcp: McpToolClient) -> set[str]:
    return {url for url in mcp.servers if BUNDLED_HOST in url}


# --- Discovery and selection ----------------------------------------------------------------------------------------


def test_discovery_finds_the_ten_se_packages_and_skips_folders_without_one() -> None:
    plugins = discover_bundled()

    assert [plugin.aina_id for plugin in plugins] == SE_IDS
    for plugin in plugins:
        assert plugin.mcp_url == f"https://{BUNDLED_HOST}/{plugin.aina_id}/mcp" == manifest(plugin.aina_id)[
            "tools"]["mcp"]["url"]  # fmt: skip
        assert plugin.server() is SERVERS[plugin.aina_id].mcp
        assert plugin.module == SERVERS[plugin.aina_id].__name__
    assert not any(plugin.module.startswith(("unibot_plugins.sekit", "unibot_plugins.image_recognition"))
                   for plugin in plugins)  # fmt: skip


@pytest.mark.parametrize(
    ("selection", "expected"),
    [
        ("all", SE_IDS),
        (" ALL ", SE_IDS),
        ("none", []),
        ("", []),
        ("  ", []),
        ("unibot.se.req,unibot.se.dfx", [REQ, DFX]),
        (" unibot.se.dlv , unibot.se.req,unibot.se.dlv,", [DLV, REQ]),
    ],
)
def test_the_selection_names_all_none_or_a_list(selection: str, expected: list[str]) -> None:
    assert [plugin.aina_id for plugin in select_bundled(selection, discover_bundled())] == expected


def test_an_unknown_id_in_the_selection_is_an_error_that_names_it() -> None:
    with pytest.raises(ValueError, match=r"unknown bundled AINAs: unibot\.se\.nope; available: unibot\.se\.api"):
        select_bundled("unibot.se.req,unibot.se.nope", discover_bundled())


# --- Startup ----------------------------------------------------------------------------------------------------------


def test_all_registers_the_ten_ainas_and_the_agent_calls_them_through_the_host_api(tmp_path: Path) -> None:
    llm = ScriptedLLM(
        [
            call_first_tool(prefix=function_name("aina", REQ), call_id="activate"),
            call_first_tool(
                prefix=model_function(REQ, "init_project"),
                arguments='{"project_id": "shop", "name": "Web shop", "goals": null}',
                call_id="init",
            ),  # fmt: skip
            assistant("The project is ready."),
        ]
    )
    mcp = McpToolClient()
    app = _app(tmp_path, "all", mcp=mcp, llm=llm)
    with TestClient(app) as client:
        registered = _ainas(client)
        listed = {item["manifest"]["aina"]["id"] for item in client.get("/ainas").json()}
        serving = _serves(app) and _bundled_urls(mcp) == {f"https://{BUNDLED_HOST}/{key}/mcp" for key in SE_IDS}
        first = client.post("/chat", json={"message": "Start a project called Web shop"}).json()
        confirmed = client.post(f"/approvals/{first['approval']['id']}/confirm", json={}).json()
        conversation = client.portal.call(app.state.conversation_service.get, first["conversation_id"])
        actor = {"user_id": conversation.user_id, "tenant_id": conversation.tenant_id}
        charter = client.portal.call(lambda: app.state.document_service.get_document("se/shop/project.json", **actor))
        # A second AINA reads the same documents through the Host API (an implicit bundled installation).
        record = client.portal.call(app.state.repository.get_aina, DLV)
        status = client.portal.call(
            lambda: app.state.aina_packages.call_tool(
                record, bundled_installation(record, **actor), "get_delivery_status", {"project_id": "shop"},
                invocation_id="call_status", conversation_id=None, workspace_id=None,
            )
        ).visible["structuredContent"]  # fmt: skip
        tools = {key: len(client.portal.call(app.state.repository.get_aina, key).manifest.runtime.tools)
                 for key in SE_IDS}  # fmt: skip

    assert registered == dict.fromkeys(SE_IDS, True) and set(SE_IDS) <= listed and serving
    assert sum(tools.values()) == 128
    assert first["status"] == "approval_required" and confirmed["status"] == "completed", confirmed
    assert json.loads(charter.content)["name"] == "Web shop"
    assert status["status"] == "not_started" and status["project_id"] == "shop"
    # Shutdown unmounts the servers and hands the default transport back.
    assert _bundled_urls(mcp) == set() and _transport() is SENTINEL[0]


def test_none_registers_nothing_and_leaves_the_transport_alone(tmp_path: Path) -> None:
    mcp = McpToolClient()
    with TestClient(_app(tmp_path, "none", mcp=mcp)) as client:
        assert _ainas(client) == {} and _bundled_urls(mcp) == set()
        assert _transport() is SENTINEL[0]


def test_a_list_registers_only_those_and_an_unknown_id_stops_the_startup(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path, "unibot.se.req, unibot.se.dfx")) as client:
        assert _ainas(client) == {REQ: True, DFX: True}

    mcp = McpToolClient()
    with pytest.raises(ValueError, match=r"unibot\.se\.nope"), TestClient(_app(tmp_path, "unibot.se.nope", mcp=mcp)):
        pass
    assert _bundled_urls(mcp) == set() and _transport() is SENTINEL[0]


def test_without_documents_nothing_is_registered(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    mcp = McpToolClient()
    with (
        caplog.at_level("WARNING", logger=bundled.__name__),
        TestClient(_app(tmp_path, "all", documents=False, mcp=mcp)) as client,
    ):
        assert _ainas(client) == {} and _bundled_urls(mcp) == set() and _transport() is SENTINEL[0]
    assert "Bundled AINAs need Documents" in caplog.text


# --- Stale records ------------------------------------------------------------------------------------------------


def test_stale_bundled_records_go_and_a_users_own_package_is_never_touched(tmp_path: Path) -> None:
    repository = InMemoryRepository()
    mcp = McpToolClient(servers={local_url(DLV): SERVERS[DLV].mcp})

    def lifespan(selection: str) -> TestClient:
        return TestClient(_app(tmp_path, selection, repository=repository, mcp=mcp))

    with lifespan("all") as client:
        assert _ainas(client) == dict.fromkeys(SE_IDS, True)
    with lifespan("unibot.se.req,unibot.se.dfx") as client:
        assert _ainas(client) == {REQ: True, DFX: True}
        # The user registers and installs their own copy of unibot.se.dlv (an ordinary package).
        archive = build_project_archive(local_package(DLV))
        uploaded = client.post("/ainas/packages", files={"file": ("dlv.aina.zip", archive, "application/zip")})
        installed = client.post(f"/ainas/{DLV}/install", json={"granted_permissions": ["documents.read"]})
        assert uploaded.status_code == 201 and installed.status_code == 200, (uploaded.text, installed.text)
    with lifespan("all") as client:
        # Every shipped AINA is back, but the user's unibot.se.dlv keeps its own runtime and installation.
        assert _ainas(client) == {**dict.fromkeys(SE_IDS, True), DLV: False}
        assert [item["aina_id"] for item in client.get("/installations").json()] == [DLV]
    with lifespan("none") as client:
        assert _ainas(client) == {DLV: False}
        assert [item["aina_id"] for item in client.get("/installations").json()] == [DLV]
    assert _transport() is SENTINEL[0] and _bundled_urls(mcp) == set()


# --- The Host API transport across lifespans ----------------------------------------------------------------------


def test_apps_one_after_the_other_each_serve_their_own_host_api(tmp_path: Path) -> None:
    first, second = _app(tmp_path / "a", REQ), _app(tmp_path / "b", REQ)
    with TestClient(first):
        assert _serves(first)
    assert _transport() is SENTINEL[0]
    with TestClient(second):
        assert _serves(second)
    assert _transport() is SENTINEL[0]


def test_overlapping_apps_hand_the_transport_back_in_any_order(tmp_path: Path) -> None:
    outer, inner = _app(tmp_path / "a", REQ), _app(tmp_path / "b", REQ)

    with TestClient(outer):
        with TestClient(inner):
            assert _serves(inner)
        assert _serves(outer)  # the inner app stopped first: back to the outer one
    assert _transport() is SENTINEL[0]

    first, second = TestClient(_app(tmp_path / "c", REQ)), TestClient(_app(tmp_path / "d", REQ))
    first.__enter__()
    second.__enter__()
    first.__exit__(None, None, None)  # the older app stops first: the newer one keeps serving
    assert _serves(second.app)  # type: ignore[arg-type]
    second.__exit__(None, None, None)
    assert _transport() is SENTINEL[0]


def test_a_failed_startup_restores_the_transport_and_the_mounts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = AinaPackageService.register
    calls: list[str] = []

    async def failing(self: AinaPackageService, payload: bytes, **kwargs: Any) -> Any:
        calls.append("register")
        if len(calls) == 2:
            raise RuntimeError("registry unavailable")
        return await original(self, payload, **kwargs)

    monkeypatch.setattr(AinaPackageService, "register", failing)
    mcp = McpToolClient()
    app = _app(tmp_path, "unibot.se.req,unibot.se.dfx", mcp=mcp)

    with pytest.raises(RuntimeError, match="registry unavailable"), TestClient(app):
        pass
    assert calls == ["register", "register"]
    assert _transport() is SENTINEL[0] and _bundled_urls(mcp) == set()
    assert bundled._running == []  # noqa: SLF001
