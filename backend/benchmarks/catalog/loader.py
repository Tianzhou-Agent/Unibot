"""Example packages as a tier installs them: their MCP servers in process, registered and installed through the API.

Python example servers are loaded fresh from ``examples/<name>/server/main.py`` for every app (they keep state in
module globals); a package whose server is not Python is served by a replay (``replay.py``). Host API calls the
servers make are routed to the benchmarked app in process. ``unibot_aina.host.set_default_transport`` is process
global, so whatever it was is restored when the servers close.
"""

from __future__ import annotations

import importlib.util
import itertools
import json
import sys
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any, cast

import httpx
from fastapi import FastAPI

from tianzhou_agent_platform.aina.project import build_project_archive
from unibot_aina import host  # type: ignore[import-untyped]

from benchmarks.catalog.replay import replay_server

EXAMPLES = Path(__file__).resolve().parents[3] / "examples"
# Packages whose MCP server is not Python, by the recorded tool table that replays it.
REPLAYED = {"excalidraw-aina": "excalidraw"}


def package_files(name: str) -> dict[str, bytes]:
    folder = EXAMPLES / name / "package"
    return {
        path.relative_to(folder).as_posix(): path.read_bytes() for path in sorted(folder.rglob("*")) if path.is_file()
    }


def manifest(name: str) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads(package_files(name)["aina.json"]))


@dataclass
class ExampleServers:
    """The MCP servers of a tier's packages, by the URL their manifest declares."""

    servers: dict[str, Any] = field(default_factory=dict)
    modules: dict[str, ModuleType] = field(default_factory=dict)

    def route_host_api(self, app: FastAPI, api_base: str) -> None:
        """Send the servers' Host API calls to ``app`` in process."""
        for module in self.modules.values():
            if hasattr(module, "HOST_TRANSPORT"):
                setattr(module, "HOST_TRANSPORT", httpx.ASGITransport(app=app))
        host.set_default_transport(httpx.ASGITransport(app=app), api_base=api_base)


_sequence = itertools.count(1)


def _load_module(name: str) -> ModuleType:
    module_name = f"benchmark_example_{name.replace('-', '_')}_{next(_sequence)}"
    spec = importlib.util.spec_from_file_location(module_name, EXAMPLES / name / "server" / "main.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Pydantic resolves the server's postponed annotations through its module.
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


@contextmanager
def example_servers(names: tuple[str, ...]) -> Iterator[ExampleServers]:
    saved = host._in_process
    result = ExampleServers()
    try:
        for name in names:
            url = manifest(name)["tools"]["mcp"]["url"]
            if name in REPLAYED:
                result.servers[url] = replay_server(REPLAYED[name])
                continue
            module = _load_module(name)
            result.modules[name] = module
            result.servers[url] = module.mcp
        yield result
    finally:
        if saved is None:
            host.set_default_transport(None)
        else:
            host.set_default_transport(saved[0], api_base=saved[1])
        for module in result.modules.values():
            sys.modules.pop(module.__name__, None)


async def install_packages(client: httpx.AsyncClient, names: tuple[str, ...], actor: dict[str, str]) -> list[str]:
    """Register each package (``POST /ainas/packages``) and install it for ``actor`` with every declared scope."""
    installed = []
    for name in names:
        archive = build_project_archive(package_files(name))
        registered = await client.post(
            "/ainas/packages", files={"file": (f"{name}.aina.zip", archive, "application/zip")}
        )
        if registered.status_code != 201:
            raise RuntimeError(f"Registering {name} failed: {registered.status_code} {registered.text}")
        aina_id = registered.json()["manifest"]["aina"]["id"]
        scopes = sorted({item["scope"] for item in manifest(name).get("permissions") or []})
        response = await client.post(f"/ainas/{aina_id}/install", json={**actor, "granted_permissions": scopes})
        if response.status_code != 200 or response.json()["status"] != "active":
            raise RuntimeError(f"Installing {aina_id} failed: {response.status_code} {response.text}")
        installed.append(aina_id)
    return installed
