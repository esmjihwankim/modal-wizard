"""Command line: ``gps2map PATH [PATH ...]``."""

from __future__ import annotations

import argparse
import os
import sys
import tempfile
from collections.abc import Sequence
from pathlib import Path

import numpy as np

from . import __version__, basemap
from .collect import Trace, collect
from .config import Config, ConfigError, load_config
from .page import render
from .summary import Summary, fmt_distance, fmt_duration, notes, setup_label, summarize


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gps2map",
        description="Make one web page that shows where the rig recorded, as coloured lines "
                    "and marks on a map, and how much it recorded in each configuration: "
                    "which way it faced and how it moved.",
        epilog="Trace folders are only read; nothing in them is changed. The map is "
               "downloaded once from OpenStreetMap and kept in ~/.cache/gps2map.")
    parser.add_argument("paths", nargs="+", type=Path, metavar="PATH",
                        help="a trace folder, or a folder that contains traces")
    parser.add_argument("-o", "--output", type=Path, default=Path("gps2map.html"), metavar="FILE",
                        help="where to write the page (default: gps2map.html); "
                             "for a folder, index.html in it")
    parser.add_argument("--title", default="Data collection map",
                        help="the page's title, shown in the browser tab")
    parser.add_argument("--config", type=Path, metavar="FILE",
                        help="YAML file whose settings override the defaults")
    parser.add_argument("--traces", action="store_true",
                        help="also list every trace with its configuration and what was drawn")
    network = parser.add_mutually_exclusive_group()
    network.add_argument("--offline", action="store_true",
                         help="never download; the map stays blank where it is not cached")
    network.add_argument("--refresh", action="store_true",
                         help="download the map again even if it is cached")
    parser.add_argument("--version", action="version", version=f"gps2map {__version__}")
    return parser


def _log(message: str) -> None:
    print(f"gps2map: {message}", file=sys.stderr, flush=True)


def _inside(path: Path, roots: Sequence[Path]) -> Path | None:
    """The first of ``roots`` that ``path`` is in, or None."""
    target = path.resolve()
    for root in roots:
        if target.is_relative_to(root.resolve()):
            return root
    return None


def _table(rows: list[list[str]]) -> None:
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def _print_summary(summary: Summary) -> None:
    def cell(c) -> str:
        return f"{fmt_duration(c.seconds)} ({c.traces})" if c.traces else "-"

    rows = [["", *(m or "not given" for m in summary.cols), "all"]]
    for o in summary.rows:
        rows.append([o or "not given", *(cell(summary.cell(o, m)) for m in summary.cols),
                     cell(summary.row(o))])
    rows.append(["all", *(cell(summary.col(m)) for m in summary.cols), cell(summary.total)])
    print("Recording time (traces), by which way the rig faced (rows) and how it moved:")
    print()
    _table(rows)
    print()
    print(f"Distance covered on the move: {fmt_distance(summary.total.metres)}.")


def _print_traces(traces: Sequence[Trace]) -> None:
    rows = [["started", "trace", "configuration", "from", "time", "distance", "drawn", "problem"]]
    for t in traces:
        s = t.setup
        if t.left_out:
            rows.append([f"{t.started:%Y-%m-%d %H:%M}" if t.started else "?", f"{t.folder}/{t.name}",
                         "left out", t.left_out, "", "", "", ""])
            continue
        source = "/".join(dict.fromkeys(x for x in (s.orientation_from, s.motion_from) if x)) or "-"
        drawn = {"line": "line", "point": "point"}.get(t.shape, "-")
        if t.position_from == "place":
            drawn = "at place"
        rows.append([f"{t.started:%Y-%m-%d %H:%M}" if t.started else "?", f"{t.folder}/{t.name}",
                     setup_label(s.orientation, s.motion), source, fmt_duration(t.duration),
                     fmt_distance(t.distance_m) if t.distance_m else "-",
                     drawn + (" (cut)" if t.cut else ""), "; ".join(
                         x for x in (s.problem, s.differs, t.problem) if x)])
    _table(rows)
    print()


def _map(traces: Sequence[Trace], cfg: Config, args: argparse.Namespace) -> dict:
    """The base map for the traces, downloading what the cache lacks."""
    needs = set()
    for t in traces:
        if t.left_out:
            continue
        if t.fixes:
            needs.add(basemap.need_box(t.lat, t.lon, cfg.basemap))
        elif t.point is not None:
            needs.add(basemap.need_box(np.array([t.point[0]]), np.array([t.point[1]]), cfg.basemap))
    if not needs:
        return {}
    try:
        records, problems = basemap.ensure(sorted(needs), cfg.basemap, basemap.Cache(),
                                           offline=args.offline, refresh=args.refresh, log=_log)
    except OSError as exc:
        _log(f"the map cache cannot be used: {exc}")
        return {}
    for problem in problems:
        _log(problem)
    return basemap.build(records, cfg.basemap)


def _write(path: Path, text: str) -> None:
    """Write ``text`` to ``path`` in one step: a crash leaves the old file or the new one."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        mask = os.umask(0)
        os.umask(mask)
        os.chmod(tmp, 0o666 & ~mask)        # as an ordinary new file, not mkstemp's 0600
        os.replace(tmp, path)
    except BaseException:
        Path(tmp).unlink(missing_ok=True)
        raise


def _run(argv: Sequence[str] | None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        parser.error(str(exc))
    missing = [str(path) for path in args.paths if not path.is_dir()]
    if missing:
        parser.error("not a folder: " + ", ".join(missing))
    out = args.output / "index.html" if args.output.is_dir() else args.output
    root = _inside(out, args.paths)
    if root is not None:
        parser.error(f"{out} is inside {root}; the page must go elsewhere, "
                     "since the trace folders are only read")

    traces = collect(args.paths, cfg)
    if not traces:
        _log("no trace folders found (a trace has a meta.yaml and its sensor logs)")
        return 1
    kept = [t for t in traces if not t.left_out]
    if not kept:
        _log(f"all {len(traces)} traces are left out; nothing to show")
        return 1

    summary = summarize(traces, cfg)
    if args.traces:
        _print_traces(traces)
    print(f"{len(traces)} traces found, {len(kept)} kept.")
    print()
    _print_summary(summary)
    print()
    for note in notes(traces, cfg):
        print(f"- {note}")
    print(flush=True)          # before the map download logs to stderr

    page = render(traces, summary, _map(traces, cfg, args), cfg, title=args.title)
    try:
        _write(out, page)
    except OSError as exc:
        _log(f"cannot write {out}: {exc}")
        return 1
    print(f"Wrote {out} ({len(page.encode('utf-8')) / 1000:.0f} kB). "
          "Open it in a browser, or put it on any web host as it is.")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point of the ``gps2map`` command; returns the exit code."""
    try:
        return _run(argv)
    except BrokenPipeError:
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130
