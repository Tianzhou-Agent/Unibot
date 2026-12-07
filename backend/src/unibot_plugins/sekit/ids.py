"""Identifiers: safe path segments (project ids, tags, versions) and sequential artifact ids (``REQ-001``)."""

from __future__ import annotations

import re
from collections.abc import Iterable
from typing import Annotated

from pydantic import Field

from unibot_plugins.sekit.errors import SeError

# Also the ``pattern`` of tool parameters, so the host rejects most bad segments before a call reaches the server;
# ``safe_segment`` adds the ``..`` check (pydantic's regex engine has no look-ahead).
SEGMENT_PATTERN = r"^[a-z0-9][a-z0-9._-]{0,63}$"
_SEGMENT = re.compile(SEGMENT_PATTERN)


def safe_segment(value: str, *, label: str) -> str:
    """``value`` when it can be one path segment of a document name; else a ``SeError``.

    Checked before any path is built from user input: lowercase letters, digits, ``.``, ``_`` and ``-``, at most
    64 characters, no ``/``, ``\\`` or ``..``.
    """
    if not isinstance(value, str) or not _SEGMENT.fullmatch(value) or ".." in value:
        raise SeError(
            f"{label} {value!r} is invalid: use 1-64 lowercase letters, digits, '.', '_' or '-', "
            "starting with a letter or digit, without '..'"
        )
    return value


def artifact_id(prefix: str, sequence: int) -> str:
    return f"{prefix}-{sequence:03d}"


def artifact_pattern(prefix: str) -> str:
    return rf"^{prefix}-\d{{3,6}}$"


def require_artifact_id(value: str, prefixes: Iterable[str], *, label: str) -> str:
    allowed = tuple(prefixes)
    if not any(re.fullmatch(artifact_pattern(prefix), value) for prefix in allowed):
        shapes = ", ".join(f"{prefix}-001" for prefix in allowed)
        raise SeError(f"{label} {value!r} is invalid: expected an id like {shapes}")
    return value


ProjectId = Annotated[
    str,
    Field(
        description="The project id (slug) every SE document lives under, e.g. 'payments'.",
        pattern=SEGMENT_PATTERN,
    ),
]
