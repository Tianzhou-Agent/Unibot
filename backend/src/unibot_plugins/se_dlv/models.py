"""The delivery documents: ``se/<project>/delivery/delivery.json`` (UAT sign-offs, lessons learned, the runbook
record and raised change requests), ``delivery/manifest.json`` (the delivery package) and ``delivery/closure.json``
(the archive record that locks the project)."""

from __future__ import annotations

from typing import Literal

from pydantic import Field

from unibot_plugins.sekit import SeDocument, SeModel, TrackedItem, utc_now

UatVerdict = Literal["approved", "rejected", "conditional"]
LessonCategory = Literal["went_well", "improve", "action_item"]
LessonStage = Literal["req", "arch", "dfx", "api", "sec", "plan", "code", "test", "rel", "dlv", "general"]


class UatSignoff(TrackedItem):
    stakeholder: str = Field(min_length=1, max_length=200)
    role: str = Field(min_length=1, max_length=200)
    release_version: str
    verdict: UatVerdict
    conditions: list[str] = Field(default_factory=list)
    notes: str = ""
    signed_at: str = Field(default_factory=utc_now)


class Lesson(TrackedItem):
    stage: LessonStage
    category: LessonCategory
    summary: str = Field(min_length=1, max_length=500)
    root_cause: str = ""
    recommendation: str = ""
    owner: str = ""


class RunbookRecord(SeModel):
    path: str
    digest: str
    release_version: str | None
    # The revision of every source document the runbook was synthesized from (None: missing).
    sources: dict[str, int | None]
    generated_at: str = Field(default_factory=utc_now)


class RaisedChange(SeModel):
    change_request: str
    title: str
    change: Literal["add", "modify", "remove"]
    target: str | None = None
    uat_id: str | None = None
    raised_at: str = Field(default_factory=utc_now)


class DeliveryDoc(SeDocument):
    next_uat: int = 1
    next_lesson: int = 1
    uat_signoffs: list[UatSignoff] = Field(default_factory=list)
    lessons: list[Lesson] = Field(default_factory=list)
    runbook: RunbookRecord | None = None
    change_requests: list[RaisedChange] = Field(default_factory=list)


class ManifestFile(SeModel):
    path: str
    sha256: str
    bytes: int


class ReleaseSnapshot(SeModel):
    release_id: str
    version: str
    status: str
    last_gate: str | None
    decision: str | None


class ManifestDoc(SeDocument):
    """The delivery package: every project document (but this manifest and the closure record) with its SHA-256."""

    package_id: str
    sequence: int = Field(ge=1)
    release_version: str | None = None
    digest: str
    file_count: int
    total_bytes: int
    files: list[ManifestFile]
    releases: list[ReleaseSnapshot] = Field(default_factory=list)
    # Stage -> the verdict of the gate it publishes (contracts.STAGE_GATES), 'unknown' when it publishes none.
    gates: dict[str, str] = Field(default_factory=dict)
    assembled_at: str = Field(default_factory=utc_now)


class ClosureDoc(SeDocument):
    """``delivery/closure.json``: once ``archived``, no SE AINA changes the project any more."""

    status: Literal["archived"] = "archived"
    archived_at: str = Field(default_factory=utc_now)
    archived_by: str
    release_version: str | None
    package_id: str | None
    manifest_digest: str | None
    notes: str = ""
    forced: bool = False
    # The readiness blockers a forced archive accepted.
    readiness_blockers: list[str] = Field(default_factory=list)
