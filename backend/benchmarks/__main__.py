"""Benchmark CLI, run from ``backend/``.

python -m benchmarks static --tiers as-shipped,R0 --label B0-r0 --out benchmarks/baselines/B0
python -m benchmarks diff benchmarks/baselines/B0 path/to/other   (directories or static.json files)
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import sys
from pathlib import Path
from typing import Any, cast

from benchmarks.catalog.tiers import TIERS, selected_tiers
from benchmarks.report import diff_reports, render_markdown
from benchmarks.static import run_static


def _load(path: Path) -> dict[str, Any]:
    return cast(dict[str, Any], json.loads((path / "static.json" if path.is_dir() else path).read_text("utf-8")))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="python -m benchmarks")
    commands = parser.add_subparsers(dest="command", required=True)
    static = commands.add_parser("static", help="Measure the advertised catalog and turn costs per tier")
    static.add_argument("--tiers", default="as-shipped,R0", help=f"Comma-separated, of {sorted(TIERS)}")
    static.add_argument("--label", required=True)
    static.add_argument("--out", type=Path, required=True, help="Directory for static.json and static.md")
    diff = commands.add_parser("diff", help="Compare two static reports")
    diff.add_argument("a", type=Path)
    diff.add_argument("b", type=Path)
    args = parser.parse_args(argv)

    if args.command == "diff":
        sys.stdout.write(diff_reports(_load(args.a), _load(args.b)))
        return 0
    report = asyncio.run(run_static(selected_tiers(args.tiers), label=args.label))
    args.out.mkdir(parents=True, exist_ok=True)
    (args.out / "static.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8", newline="\n")
    (args.out / "static.md").write_text(render_markdown(report), encoding="utf-8", newline="\n")
    sys.stdout.write(f"Wrote {args.out / 'static.json'} and {args.out / 'static.md'}\n")
    return 0


if __name__ == "__main__":
    # The example MCP servers turn on INFO logging for the whole process; the report is the output.
    logging.disable(logging.INFO)
    raise SystemExit(main())
