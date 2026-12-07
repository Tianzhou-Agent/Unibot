"""The API documents: ``se/<project>/api/specs/<name>.json`` and the frozen ``api/snapshots/<name>@<version>.json``.

Each wraps one OpenAPI 3.1.0 document (``openapi``) with the bookkeeping the SE suite needs: the revision, the
component the API belongs to, and the trace links (with target versions) of every operation's ``x-trace`` ids.
"""

from __future__ import annotations

from typing import Any

from pydantic import Field

from unibot_plugins.sekit import SeDocument, TraceLink, utc_now


class ApiSpecDoc(SeDocument):
    name: str
    component_id: str | None = None
    component_trace: list[TraceLink] = Field(default_factory=list)
    # By endpoint key ("GET /orders/{orderId}"): the links of the operation's x-trace ids.
    trace: dict[str, list[TraceLink]] = Field(default_factory=dict)
    openapi: dict[str, Any]


class ApiSnapshot(SeDocument):
    """An immutable copy of a spec at one version."""

    name: str
    version: str
    spec_revision: int
    digest: str
    frozen_at: str = Field(default_factory=utc_now)
    openapi: dict[str, Any]
