"""What every SE AINA server shares: MCP tool annotations per effect and its package files."""

from __future__ import annotations

from pathlib import Path

from mcp.types import ToolAnnotations

# The MCP annotations of each ``aina.json`` effect; Superbot applies the stricter of the two (design 6.1).
READ = ToolAnnotations(read_only_hint=True, destructive_hint=False, open_world_hint=False)
WRITE = ToolAnnotations(read_only_hint=False, destructive_hint=False, open_world_hint=False)
DESTRUCTIVE = ToolAnnotations(read_only_hint=False, destructive_hint=True, open_world_hint=False)


def package_files(package_dir: Path) -> dict[str, bytes]:
    """The files of an AINA package folder (``aina.json`` at its root) by their package path."""
    return {
        path.relative_to(package_dir).as_posix(): path.read_bytes()
        for path in sorted(package_dir.rglob("*"))
        if path.is_file()
    }
