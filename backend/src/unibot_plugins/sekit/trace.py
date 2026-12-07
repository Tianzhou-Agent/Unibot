"""Trace links between artifacts of different AINAs, and the suspect links a later change leaves behind.

A link records the ``version`` its target had when it was made. When the target changes (its version grows) or
disappears, the link is *suspect*: whatever was derived from the target needs a review.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from typing import Any, Literal

from pydantic import BaseModel, Field

from unibot_plugins.sekit.models import SeModel, utc_now


class TraceLink(SeModel):
    target: str
    # The stage that owns the target (``req``, ``dfx``, ...).
    stage: str
    relation: str = "derives_from"
    # The target's version when the link was made; None when the target did not exist then.
    target_version: int | None = None
    linked_at: str = Field(default_factory=utc_now)


class SuspectLink(BaseModel):
    source: str
    target: str
    reason: Literal["changed", "missing"]
    linked_version: int | None
    current_version: int | None


def make_link(target: str, *, stage: str, versions: Mapping[str, int], relation: str = "derives_from") -> TraceLink:
    return TraceLink(target=target, stage=stage, relation=relation, target_version=versions.get(target))


def suspect_links(source: str, links: Iterable[TraceLink], versions: Mapping[str, int]) -> list[SuspectLink]:
    """The links of ``source`` whose target is gone or changed since the link was made."""
    suspects: list[SuspectLink] = []
    for link in links:
        current = versions.get(link.target)
        if current is None:
            reason: Literal["changed", "missing"] | None = "missing"
        elif link.target_version is None or current > link.target_version:
            reason = "changed"
        else:
            reason = None
        if reason is not None:
            suspects.append(
                SuspectLink(
                    source=source,
                    target=link.target,
                    reason=reason,
                    linked_version=link.target_version,
                    current_version=current,
                )
            )
    return suspects


def find_references(value: Any, artifact_id: str, *, path: str = "$") -> list[str]:
    """JSON paths in ``value`` whose string is exactly ``artifact_id`` (dict keys included)."""
    found: list[str] = []
    if isinstance(value, str):
        if value == artifact_id:
            found.append(path)
    elif isinstance(value, dict):
        for key, child in value.items():
            if key == artifact_id:
                found.append(f"{path}.{key}")
            found.extend(find_references(child, artifact_id, path=f"{path}.{key}"))
    elif isinstance(value, list):
        for index, child in enumerate(value):
            found.extend(find_references(child, artifact_id, path=f"{path}[{index}]"))
    return found
