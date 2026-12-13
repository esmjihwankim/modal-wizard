"""Command line: ``wmeta PATH [PATH ...]``, which opens the window."""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wmeta",
        description="Open a window that writes user, location, type, motion and notes into "
                    "the meta.yaml of many traces at once.",
        epilog="Nothing is written until you press Save. Every change is logged in "
               "~/.local/state/wmeta/changes.jsonl.")
    parser.add_argument("paths", nargs="+", type=Path, metavar="PATH",
                        help="a trace folder, a folder that contains traces, or a meta.yaml")
    parser.add_argument("--gps2loc", action="store_true",
                        help="start with 'Fill location from GPS' ticked: Save then sets the "
                             "location of each trace that gps2loc can name")
    parser.add_argument("--version", action="version", version=f"wmeta {__version__}")
    return parser


def _log(message: str) -> None:
    print(f"wmeta: {message}", file=sys.stderr, flush=True)


def _run(argv: Sequence[str] | None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    roots: list[Path] = []
    problems: list[str] = []
    for path in args.paths:
        if path.name == "meta.yaml" and path.is_file():
            path = path.parent
        if path.is_dir():
            roots.append(path)
        else:
            problems.append(f"not a folder: {path}" if path.exists() else f"not found: {path}")
    if problems:
        parser.error("; ".join(problems))

    from gps2loc.traces import find_traces

    traces = find_traces(roots)
    if not traces:
        _log("no trace folders found (a trace has a meta.yaml and its sensor logs)")
        return 1
    from .gui import main as window

    return window(traces, gps=args.gps2loc)


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point of the ``wmeta`` command; returns the exit code."""
    try:
        return _run(argv)
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130
