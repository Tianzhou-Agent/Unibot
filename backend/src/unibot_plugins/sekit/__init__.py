"""sekit: the shared framework of the Software Engineering AINAs (``unibot.se.*``).

Each SE AINA is a headless AINA 2.0 package with its own MCP server; the AINAs share state only through JSON and
Markdown documents in the user's Documents (``se/<project_id>/...``), read and written through the Host API.
sekit depends on the standard library, pydantic, mcp and unibot_aina only, never on the Superbot host.
"""

from unibot_plugins.sekit.errors import SeError
from unibot_plugins.sekit.ids import SEGMENT_PATTERN, ProjectId, artifact_id, require_artifact_id, safe_segment
from unibot_plugins.sekit.models import SeDocument, SeModel, TrackedItem, utc_now
from unibot_plugins.sekit.server import DESTRUCTIVE, READ, WRITE, package_files
from unibot_plugins.sekit.store import ProjectStore, document_lock, result
from unibot_plugins.sekit.trace import SuspectLink, TraceLink, find_references, make_link, suspect_links

__all__ = [
    "DESTRUCTIVE",
    "SEGMENT_PATTERN",
    "READ",
    "WRITE",
    "ProjectId",
    "ProjectStore",
    "SeDocument",
    "SeError",
    "SeModel",
    "SuspectLink",
    "TraceLink",
    "TrackedItem",
    "artifact_id",
    "document_lock",
    "find_references",
    "make_link",
    "package_files",
    "require_artifact_id",
    "result",
    "safe_segment",
    "suspect_links",
    "utc_now",
]
