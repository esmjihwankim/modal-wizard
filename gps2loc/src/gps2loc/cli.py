"""Command line: ``gps2loc PATH [PATH ...]``."""

from __future__ import annotations

import argparse
import csv
import dataclasses
import math
import os
import sys
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from . import __version__
from .config import Config, ConfigError, load_config
from .locate import ALLOWABLE, FLAGS, UNRELIABLE, End, Result, locate
from .osm import Cache
from .traces import (
    LocationFilled,
    MetaError,
    check_location,
    find_traces,
    read_location,
    write_location,
)

Current = dict[Path, "str | MetaError"]  # what each trace's meta.yaml holds now


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="gps2loc",
        description="Work out a location label (district.street) for each trace from its "
                    "GPS log and OpenStreetMap. A trace that stayed at a spot named in the "
                    "places table gets that name instead.",
        epilog="Without --write nothing is changed. The map is downloaded once and kept in "
               "~/.cache/gps2loc.")
    parser.add_argument("paths", nargs="+", type=Path, metavar="PATH",
                        help="a trace folder, or a folder that contains traces")
    output = parser.add_mutually_exclusive_group()
    output.add_argument("--write", action="store_true",
                        help="fill the location field of meta.yaml where it is empty, after "
                             "asking; a location that is already filled is never changed")
    output.add_argument("--csv", action="store_true",
                        help="print every detail as CSV instead of a table")
    parser.add_argument("--allow", default="", metavar="FLAGS",
                        help="with --write: also write labels that carry these flags "
                             "(comma-separated: ambig, lowgps)")
    parser.add_argument("--links", action="store_true",
                        help="add OpenStreetMap and Google Maps links to each trace's start and end")
    parser.add_argument("--config", type=Path, metavar="FILE",
                        help="YAML file whose settings override the defaults")
    parser.add_argument("--no-places", action="store_true",
                        help="ignore the places table: name every trace by its streets")
    network = parser.add_mutually_exclusive_group()
    network.add_argument("--offline", action="store_true",
                         help="never download; use only the map that is already cached")
    network.add_argument("--refresh", action="store_true",
                         help="download the map again even if it is cached")
    parser.add_argument("--version", action="version", version=f"gps2loc {__version__}")
    return parser


def _log(message: str) -> None:
    print(f"gps2loc: {message}", file=sys.stderr, flush=True)


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _names(traces: Sequence[Path]) -> dict[Path, str]:
    """Short display names: the folder name, or the path when names collide."""
    names = [trace.resolve().name for trace in traces]
    if len(set(names)) < len(names):
        names = [str(trace) for trace in traces]
    return dict(zip(traces, names))


def _current(trace: Path) -> str | MetaError:
    try:
        return read_location(trace)
    except MetaError as exc:
        return exc


def _shown(current: str | MetaError) -> str:
    return "?" if isinstance(current, MetaError) else current or "-"


def _where(end: End) -> str:
    if end.kind == "place":
        return f"place {end.distance:.0f} m (radius {end.radius:.0f} m)"
    return f"{end.name} {end.distance:.0f} m"


def _links(end: End) -> tuple[str, str]:
    lat, lon = f"{end.lat:.5f}", f"{end.lon:.5f}"
    return (f"https://www.openstreetmap.org/?mlat={lat}&mlon={lon}#map=18/{lat}/{lon}",
            f"https://www.google.com/maps?q={lat},{lon}")


def _legend(cfg: Config) -> dict[str, str]:
    flags = cfg.flags
    return {
        "nogps": "no usable GPS fix, so no label",
        "nomap": "no named street or no district on the map there, so no label",
        "lowgps": "few or imprecise fixes: the label is a guess",
        "ambig": "another street or place fits almost as well: check the label",
        "offstreet": f"more than {flags.offstreet_m:g} m from the street: a lot, garage or yard",
        "gap": f"the GPS started over {flags.gap_s:g} s late or stopped that early",
        "border": "the fixes straddle two districts",
    }


def _print_table(results: Sequence[Result], current: Current, names: dict[Path, str],
                 cfg: Config) -> None:
    head = ["trace", "label", "in meta.yaml", "flags", "fixes", "start", "end"]
    rows = [[
        names[r.trace], r.label or "-", _shown(current[r.trace]), ",".join(r.flags) or "-",
        f"{r.good}/{r.total}", _where(r.start) if r.start else r.detail,
        _where(r.end) if r.end else "",
    ] for r in results]
    widths = [max(len(row[i]) for row in [head, *rows]) for i in range(len(head))]
    for row in [head, *rows]:
        print("  ".join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())

    labelled = sum(bool(r.label) for r in results)
    print()
    print(f"{_count(len(results), 'trace')}: {labelled} labelled, "
          f"{len(results) - labelled} without a label.")
    placed = sum(r.start is not None and r.start.kind == "place" for r in results)
    if placed:
        print(f"{_count(placed, 'label')} from the places table.")
    tally = Counter(flag for r in results for flag in r.flags)
    if tally:
        legend = _legend(cfg)
        print("Flags:")
        for flag in FLAGS:
            if tally[flag]:
                print(f"  {flag:<10}{tally[flag]:>4}  {legend[flag]}")
    unreadable = [(r, current[r.trace]) for r in results if isinstance(current[r.trace], MetaError)]
    for r, why in unreadable:
        print(f"{names[r.trace]}: {why}")
    dates = sorted({r.map_date for r in results if r.map_date})
    if dates:
        print("Map data from OpenStreetMap (openstreetmap.org/copyright), "
              f"as of {' and '.join(dates)}.")


def _print_links(results: Sequence[Result], names: dict[Path, str]) -> None:
    print()
    print("Links:")
    for r in results:
        if r.start is None:
            continue
        print(names[r.trace])
        for title, end in (("start", r.start), ("end", r.end)):
            if end is not None:
                osm_url, gmaps_url = _links(end)
                print(f"  {title:<5}  {osm_url}")
                print(f"         {gmaps_url}")


def _end_cells(end: End | None, links: bool) -> list[str]:
    if end is None:
        return [""] * (13 if links else 11)
    cells = [
        end.kind, end.district, end.street, end.name, f"{end.distance:.1f}",
        f"{end.radius:g}" if end.kind == "place" else "",
        "" if math.isinf(end.margin) else f"{end.margin:.1f}", end.runner_up,
        f"{end.share:.2f}", f"{end.lat:.6f}", f"{end.lon:.6f}",
    ]
    return cells + list(_links(end)) if links else cells


def _print_csv(results: Sequence[Result], current: Current, names: dict[Path, str],
               links: bool) -> None:
    # The computed label goes in a column called `label`, never `location`, so
    # that feeding this file to a bulk metadata updater cannot overwrite
    # locations by accident.
    head = ["trace", "label", "current_location", "flags", "good_fixes", "total_fixes", "detail"]
    for which in ("start", "end"):
        head += [f"{which}_{column}" for column in (
            "kind", "district", "street", "name", "distance_m", "radius_m", "margin_m",
            "runner_up", "district_share", "lat", "lon")]
        if links:
            head += [f"{which}_osm", f"{which}_gmaps"]
    head += ["map_date", "path"]
    out = csv.writer(sys.stdout, lineterminator="\n")
    out.writerow(head)
    for r in results:
        now = current[r.trace]
        out.writerow([
            names[r.trace], r.label, "?" if isinstance(now, MetaError) else now,
            " ".join(r.flags), r.good, r.total, r.detail,
            *_end_cells(r.start, links), *_end_cells(r.end, links), r.map_date, r.trace,
        ])


def _write(results: Sequence[Result], current: Current, names: dict[Path, str],
           allow: set[str]) -> int:
    """Fill empty locations after showing the list and asking. Returns the exit code."""
    todo: list[Result] = []
    held: list[Result] = []
    broken: list[tuple[Result, str]] = []
    filled = unlabelled = 0
    for r in results:
        now = current[r.trace]
        if isinstance(now, MetaError):
            broken.append((r, str(now)))
        elif now:
            filled += 1                      # never touched, whatever the label says
        elif not r.label:
            unlabelled += 1
        elif set(r.flags) & (UNRELIABLE - allow):
            held.append(r)
        else:
            try:
                check_location(r.trace, r.label)
            except LocationFilled:
                filled += 1
            except MetaError as exc:
                broken.append((r, str(exc)))
            else:
                todo.append(r)

    print()
    if todo:
        width = max(len(names[r.trace]) for r in todo)
        print(f"To fill in ({len(todo)}):")
        for r in todo:
            note = f"   [{', '.join(r.flags)}]" if r.flags else ""
            print(f"  {names[r.trace]:<{width}}  location: '{r.label}'{note}")
    left = []
    if filled:
        left.append(f"{filled} already filled")
    if unlabelled:
        left.append(f"{unlabelled} without a label")
    if held:
        why = " or ".join(sorted({flag for r in held for flag in r.flags} & ALLOWABLE))
        left.append(f"{len(held)} flagged {why} (--allow {why.replace(' or ', ',')} writes them)")
    if broken:
        left.append(f"{len(broken)} with a meta.yaml that cannot be changed")
    if left:
        print("Left alone: " + ", ".join(left) + ".")
    for r, why in broken:
        print(f"  {names[r.trace]}: {why}")
    if not todo:
        print("Nothing to write.")
        return 0

    try:
        answer = input(f"Fill the location in {_count(len(todo), 'meta.yaml file')}? [y/N] ")
    except EOFError:
        answer = ""
    if answer.strip().lower() not in ("y", "yes"):
        print("Nothing written.")
        return 0

    written = 0
    failed: list[tuple[Result, str]] = []
    for r in todo:
        try:
            write_location(r.trace, r.label)
        except LocationFilled:
            failed.append((r, "filled in the meantime, left alone"))
        except (MetaError, OSError) as exc:
            failed.append((r, str(exc)))
        else:
            written += 1
    print(f"Wrote {_count(written, 'file')}.")
    for r, why in failed:
        print(f"  not written: {names[r.trace]}: {why}", file=sys.stderr)
    if written:
        print("checksums.yaml is not updated, so its entry for meta.yaml is now out of date.")
    return 1 if failed else 0


def _run(argv: Sequence[str] | None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    allow = set(args.allow.replace(",", " ").split())
    if allow - ALLOWABLE:
        parser.error(f"--allow takes {' and '.join(sorted(ALLOWABLE))}, "
                     f"not {', '.join(sorted(allow - ALLOWABLE))}")
    if allow and not args.write:
        parser.error("--allow only applies together with --write")
    try:
        cfg = load_config(args.config)
    except ConfigError as exc:
        parser.error(str(exc))
    if args.no_places:
        cfg = dataclasses.replace(cfg, places=())
    missing = [str(path) for path in args.paths if not path.is_dir()]
    if missing:
        parser.error("not a folder: " + ", ".join(missing))

    traces = find_traces(args.paths)
    if not traces:
        _log("no trace folders found (a trace has a meta.yaml and its sensor logs)")
        return 1
    try:
        results = locate(traces, cfg, cache=Cache(), offline=args.offline,
                         refresh=args.refresh, log=_log)
    except OSError as exc:
        _log(f"error: {exc}")
        return 1
    current: Current = {trace: _current(trace) for trace in traces}
    names = _names(traces)

    if args.csv:
        _print_csv(results, current, names, args.links)
        return 0
    _print_table(results, current, names, cfg)
    if args.links:
        _print_links(results, names)
    if args.write:
        return _write(results, current, names, allow)
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point of the ``gps2loc`` command; returns the exit code."""
    try:
        return _run(argv)
    except BrokenPipeError:
        # The reader went away (`gps2loc ... | head`). Point stdout at nothing
        # so the interpreter's closing flush has nowhere to fail.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130
