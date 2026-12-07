"""A project's documents through the Host API ``documents`` scopes.

Rules every SE AINA follows:

* Every stateful call names its project explicitly; ids, tags and versions are checked as safe path segments
  before a document name is built from them.
* Documents are found by their deterministic names; a folder is listed with an unfiltered ``documents()`` call and
  filtered here, never with the Host API search (it matches content too and returns at most 20 items).
* Documents are user-editable: JSON is parsed and validated with Pydantic models on every read.
* One AINA writes each document (``contracts.OWNERS``), under an in-process lock per (project, document); every
  write increments the document's ``revision``. In a create-only folder (``contracts.CREATE_ONLY``: ``feedback/``)
  an AINA adds new files only; it never overwrites or deletes one.
* An archived project (``delivery/closure.json``) accepts no writes.
"""

from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Any, TypeVar
from weakref import WeakKeyDictionary

from pydantic import BaseModel, ValidationError
from unibot_aina import HostApi, HostApiError, unibot_context
from unibot_aina.host import PassedFile

from unibot_plugins.sekit.contracts import CHARTER, CLOSURE, CREATE_ONLY, OWNERS, Closure, ProjectCharter
from unibot_plugins.sekit.errors import SeError
from unibot_plugins.sekit.ids import safe_segment
from unibot_plugins.sekit.models import SeDocument, utc_now
from unibot_plugins.sekit.trace import find_references

M = TypeVar("M", bound=BaseModel)
D = TypeVar("D", bound=SeDocument)

ROOT = "se"

# Locks by event loop, then (project, document): an asyncio lock belongs to the loop it is used on.
_locks: WeakKeyDictionary[asyncio.AbstractEventLoop, dict[tuple[str, str], asyncio.Lock]] = WeakKeyDictionary()


def document_lock(project_id: str, path: str) -> asyncio.Lock:
    """The in-process lock of one project document (one writer at a time per document)."""
    locks = _locks.setdefault(asyncio.get_running_loop(), {})
    return locks.setdefault((project_id, path), asyncio.Lock())


class ProjectStore:
    def __init__(self, host: HostApi, project_id: str, *, owner: str) -> None:
        self.host = host
        self.project_id = safe_segment(project_id, label="project_id")
        self.owner = owner
        self.prefix = f"{ROOT}/{self.project_id}/"

    @classmethod
    def for_call(cls, ctx: Any, project_id: str, *, owner: str) -> ProjectStore:
        """The store of one tool call, authorized by its Superbot context."""
        safe_segment(project_id, label="project_id")
        try:
            host = unibot_context(ctx).host
        except (ValueError, RuntimeError) as exc:
            raise SeError(str(exc)) from exc
        return cls(host, project_id, owner=owner)

    def name(self, path: str) -> str:
        return self.prefix + path

    # --- reads --------------------------------------------------------------------------------------------------

    async def read_text(self, path: str) -> str | None:
        document = await self._host(self.host.document(self.name(path)))
        if document is None:
            return None
        return str(document.get("content") or "")

    async def read_json(self, path: str) -> Any | None:
        text = await self.read_text(path)
        if text is None:
            return None
        try:
            return json.loads(text)
        except ValueError as exc:
            raise SeError(f"Document {self.name(path)} is not valid JSON ({exc}); fix or remove it") from exc

    async def read(self, path: str, model: type[M]) -> M | None:
        raw = await self.read_json(path)
        if raw is None:
            return None
        try:
            return model.model_validate(raw)
        except ValidationError as exc:
            problems = "; ".join(
                f"{'.'.join(str(part) for part in error['loc']) or '(root)'}: {error['msg']}"
                for error in exc.errors()[:5]
            )
            raise SeError(f"Document {self.name(path)} is not valid: {problems}") from exc

    async def require(self, path: str, model: type[M], *, missing: str) -> M:
        found = await self.read(path, model)
        if found is None:
            raise SeError(missing)
        return found

    async def charter(self) -> ProjectCharter:
        return await self.require(
            CHARTER,
            ProjectCharter,
            missing=f"Project {self.project_id!r} does not exist; create it with unibot.se.req init_project first",
        )

    async def list_paths(self, folder: str) -> list[str]:
        """Paths (relative to the project) of the documents under ``folder``, sorted."""
        items = await self._host(self.host.documents())
        start = self.name(folder)
        return sorted(
            str(item["name"])[len(self.prefix) :] for item in items if str(item.get("name", "")).startswith(start)
        )

    async def read_user_document(self, name: str) -> str | None:
        """The text of any of the user's documents by its full name (e.g. 'src/orders/api.py'), or None."""
        if not name or len(name) > 512 or name.startswith("/") or ".." in name.split("/") or "\\" in name:
            raise SeError(f"Document name {name!r} is invalid: give the full Documents path without '..'")
        document = await self._host(self.host.document(name))
        return None if document is None else str(document.get("content") or "")

    async def passed_file(self, file_ref: str) -> PassedFile | None:
        """A file the user attached and this tool call was passed by its ``file_ref``, or None."""
        found: PassedFile | None = await self._host(self.host.passed_file(file_ref))
        return found

    async def references(self, artifact_id: str, *, skip: tuple[str, ...] = ()) -> dict[str, list[str]]:
        """JSON documents of the project that mention ``artifact_id``, with where (skipping ``skip``)."""
        found: dict[str, list[str]] = {}
        for path in await self.list_paths(""):
            if not path.endswith(".json") or path in skip:
                continue
            try:
                raw = await self.read_json(path)
            except SeError:
                continue  # an unreadable document is reported by its owner, not here
            places = find_references(raw, artifact_id)
            if places:
                found[path] = places
        return found

    # --- writes -------------------------------------------------------------------------------------------------

    async def require_open(self) -> None:
        closure = await self.read(CLOSURE, Closure)
        if closure is not None and closure.status == "archived":
            raise SeError(f"Project {self.project_id!r} is archived (delivery/closure.json); it accepts no changes")

    def _require_owner(self, path: str) -> None:
        if not any(
            path == prefix or (prefix.endswith("/") and path.startswith(prefix)) for prefix in OWNERS[self.owner]
        ):
            raise SeError(f"{self.owner} does not write {self.name(path)}; another AINA owns it")

    async def _require_new(self, path: str) -> None:
        """A create-only folder's file is written once, by whoever created it."""
        folder = next((prefix for prefix in CREATE_ONLY if path.startswith(prefix)), None)
        if folder is not None and await self.read_text(path) is not None:
            raise SeError(f"{self.name(path)} already exists; {self.owner} only adds new files under {folder}")

    async def write(self, path: str, document: D) -> D:
        """Save ``document`` with the next revision. Call it under the document's lock (``edit``) when it exists."""
        self._require_owner(path)
        await self._require_new(path)
        document.project_id = self.project_id
        document.revision += 1
        document.updated_at = utc_now()
        content = json.dumps(document.model_dump(mode="json"), indent=2, ensure_ascii=False)
        await self._host(self.host.put_document(self.name(path), content))
        return document

    async def write_text(self, path: str, text: str) -> None:
        self._require_owner(path)
        await self._require_new(path)
        await self._host(self.host.put_document(self.name(path), text))

    async def delete(self, path: str) -> None:
        self._require_owner(path)
        if any(path.startswith(prefix) for prefix in CREATE_ONLY):
            raise SeError(f"{self.owner} does not delete {self.name(path)}; files under it are kept")
        await self._host(self.host.delete_document(self.name(path)))

    @asynccontextmanager
    async def edit(
        self, path: str, model: type[D], *, create: Callable[[], D] | None = None, missing: str = ""
    ) -> AsyncIterator[D]:
        """Load a document for a change and save it with the next revision when the block succeeds.

        Without ``create`` a missing document is an error (``missing``). Nothing is saved when the block raises.
        """
        self._require_owner(path)
        async with document_lock(self.project_id, path):
            await self.require_open()
            document = await self.read(path, model)
            if document is None:
                if create is None:
                    raise SeError(missing or f"Document {self.name(path)} does not exist")
                document = create()
            yield document
            await self.write(path, document)

    async def _host(self, call: Any) -> Any:
        try:
            return await call
        except HostApiError as exc:
            raise SeError(f"Superbot Documents refused the request ({exc.status} {exc.code}): {exc}") from exc


def result(store: ProjectStore, revision: int, **fields: Any) -> dict[str, Any]:
    """A structured tool result: always the project and the revision of the document it reflects."""
    return {"project_id": store.project_id, "revision": revision, **fields}
