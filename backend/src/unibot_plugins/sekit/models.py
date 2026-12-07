"""Base models of the JSON documents the Software Engineering AINAs keep in the user's Documents."""

from __future__ import annotations

from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, Field


def utc_now() -> str:
    return datetime.now(UTC).replace(microsecond=0).isoformat().replace("+00:00", "Z")


class SeModel(BaseModel):
    """A strict model: documents are user-editable, so unknown or mistyped fields are reported, never kept."""

    model_config = ConfigDict(extra="forbid")


class SeDocument(SeModel):
    """One JSON document, written by exactly one AINA; ``revision`` increases with every write."""

    schema_version: int = 1
    project_id: str
    revision: int = Field(default=0, ge=0)
    updated_at: str | None = None


class TrackedItem(SeModel):
    """An item inside a document; ``version`` increases with every change, so trace links can notice it."""

    id: str
    version: int = Field(default=1, ge=1)
    created_at: str = Field(default_factory=utc_now)
    updated_at: str = Field(default_factory=utc_now)

    def touch(self) -> None:
        self.version += 1
        self.updated_at = utc_now()
