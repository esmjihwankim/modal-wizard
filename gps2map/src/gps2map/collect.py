"""Read the traces: their meta.yaml, their configuration and what their GPS log shows.

Nothing here writes anything; trace folders are only read.
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field, replace
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
import yaml
from gps2loc.config import Config as LocConfig
from gps2loc.config import load_config as load_loc_config
from gps2loc.geo import F64, Frame
from gps2loc.gps import GpsError, clean_fixes, load_gps, thin
from gps2loc.traces import find_traces

from .classify import Setup, classify, excluded
from .config import Config

# The rig names a trace folder after the local time it started.
_STARTED_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})[-_T]+(\d{2})-(\d{2})-(\d{2})")

# Seconds the GPS log may run past the recording before the path is cut. The
# sensors start within about two seconds of each other.
WINDOW_SLACK_S = 3.0


@dataclass(frozen=True)
class Trace:
    """One trace folder and what gps2map makes of it.

    Attributes:
        path: the trace folder.
        name: its folder name, e.g. ``2026-12-08-15-06-33``.
        folder: the name of the folder it is in, e.g. ``uwb-forward``.
        started: local start time, from the folder name (or the GPS log).
        duration: seconds every sensor recorded, as ``meta.yaml`` gives it.
        meta: the ``meta.yaml`` fields shown on the page (type, motion,
            location, notes), as text.
        setup: the configuration.
        left_out: why the trace is left out; '' when it is kept.
        lat: latitudes of the usable fixes within the recording, degrees.
        lon: longitudes of those fixes.
        logged: number of fixes in the GPS log.
        gps_span: seconds the GPS log covers.
        cut: the GPS log ran well past the recording; the rest is not used.
        extent_m: how far the usable fixes stray from their middle, metres.
        distance_m: distance covered, metres; 0 for a static trace.
        shape: ``line``, ``point``, or '' when it cannot be drawn.
        point: latitude and longitude of a point; None for a line.
        position_from: ``gps``, or ``place`` when the point is the place
            named by its location label because the GPS gave nothing.
        problem: what is wrong with the GPS or the meta.yaml; '' if nothing.
    """

    path: Path
    name: str
    folder: str
    started: datetime | None
    duration: float
    meta: dict[str, str]
    setup: Setup
    left_out: str = ""
    lat: F64 = field(default_factory=lambda: np.empty(0))
    lon: F64 = field(default_factory=lambda: np.empty(0))
    logged: int = 0
    gps_span: float = 0.0
    cut: bool = False
    extent_m: float = 0.0
    distance_m: float = 0.0
    shape: str = ""
    point: tuple[float, float] | None = None
    position_from: str = ""
    problem: str = ""

    @property
    def fixes(self) -> int:
        return len(self.lat)


class MetaError(Exception):
    """A trace's meta.yaml cannot be read; the message says why."""


def read_meta(trace: Path) -> dict[str, Any]:
    """The ``meta`` block of ``<trace>/meta.yaml``.

    Raises:
        MetaError: the file is unreadable, not YAML or has no ``meta`` block.
    """
    try:
        data = yaml.safe_load((Path(trace) / "meta.yaml").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise MetaError(f"cannot read meta.yaml: {exc}") from exc
    meta = data.get("meta") if isinstance(data, dict) else None
    if not isinstance(meta, dict):
        raise MetaError("meta.yaml has no 'meta' block")
    return meta


def started_at(name: str) -> datetime | None:
    """The local start time in a folder name such as ``2026-12-08-15-06-33``."""
    m = _STARTED_RE.search(name)
    if not m:
        return None
    try:
        return datetime(*(int(v) for v in m.groups()))
    except ValueError:
        return None


def path_length(xy: F64, step: float) -> float:
    """Metres covered by a run of positions, ignoring moves shorter than ``step``.

    A position counts once it is ``step`` metres from the last one counted,
    so a rig that stands still adds nothing however much its fixes wander.
    """
    if len(xy) < 2:
        return 0.0
    total, anchor = 0.0, xy[0]
    for p in xy[1:]:
        d = math.hypot(*(p - anchor))
        if d >= step:
            total += d
            anchor = p
    return total


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def _number(value: Any) -> float:
    """A finite number from meta.yaml, or NaN."""
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        return math.nan
    return float(value)


def _place_point(location: str, loc_cfg: LocConfig) -> tuple[float, float] | None:
    for place in loc_cfg.places:
        if place.label == location:
            return (place.lat, place.lon)
    return None


def read_trace(trace: Path, cfg: Config, loc_cfg: LocConfig) -> Trace:
    """Read one trace folder. Problems are recorded on the trace, never raised."""
    trace = Path(trace)
    base = {"path": trace, "name": trace.name, "folder": trace.parent.name,
            "started": started_at(trace.name)}
    try:
        meta = read_meta(trace)
    except MetaError as exc:
        return Trace(**base, duration=0.0, meta={}, setup=Setup(), left_out=str(exc))
    shown = {key: _text(meta.get(key)) for key in ("type", "motion", "location", "notes")}
    setup = classify(trace, meta, cfg)
    why = excluded(trace, meta, cfg)
    duration = _number(meta.get("duration"))
    if why:
        return Trace(**base, duration=0.0 if math.isnan(duration) else duration, meta=shown,
                     setup=setup, left_out=why)
    return _with_gps(Trace(**base, duration=duration, meta=shown, setup=setup), cfg, loc_cfg)


def _with_gps(trace: Trace, cfg: Config, loc_cfg: LocConfig) -> Trace:
    """Fill in what the GPS log of a kept trace shows."""
    changes: dict[str, Any] = {}
    problems: list[str] = []
    duration = trace.duration
    try:
        gps = load_gps(trace.path)
    except GpsError as exc:
        gps = None
        problems.append(str(exc))

    if gps is not None:
        changes["logged"] = len(gps)
        logged_ts = gps.ts[np.isfinite(gps.ts)]
        inside = np.zeros(len(gps), dtype=bool)
        if len(logged_ts):
            t0, t1 = float(logged_ts.min()), float(logged_ts.max())
            changes["gps_span"] = t1 - t0
            if math.isnan(duration):
                duration = t1 - t0
                problems.append("meta.yaml gives no duration; the GPS log's is used")
            elif t1 - t0 > duration + WINDOW_SLACK_S:
                changes["cut"] = True
            if trace.started is None:
                changes["started"] = datetime.fromtimestamp(t0)
            # The recording is the time every sensor ran; they start together.
            inside = (gps.ts >= t0) & (gps.ts <= t0 + duration + WINDOW_SLACK_S)
        lat, lon, ts, sigma = gps.lat[inside], gps.lon[inside], gps.ts[inside], gps.sigma[inside]
        keep, xy = _clean(lat, lon, ts, sigma, loc_cfg)
        if len(keep):
            lat, lon, xy = lat[keep], lon[keep], xy[keep]
            middle = np.median(xy, axis=0)
            extent = float(np.hypot(*(xy - middle).T).max())
            static = trace.setup.motion == "static"
            changes.update(lat=lat, lon=lon, extent_m=extent, position_from="gps",
                           distance_m=0.0 if static else path_length(xy, cfg.draw.step_m))
            if static or len(keep) == 1 or extent <= cfg.draw.stay_m:
                changes["shape"] = "point"
                changes["point"] = (float(np.median(lat)), float(np.median(lon)))
            else:
                changes["shape"] = "line"
        elif len(gps):
            problems.append("no usable GPS fix")
    if not changes.get("shape"):
        spot = _place_point(trace.meta.get("location", ""), loc_cfg)
        if spot is not None:
            changes.update(shape="point", point=spot, position_from="place")
    if math.isnan(duration):
        duration = 0.0
        problems.append("meta.yaml gives no duration")
    changes["duration"] = duration
    if problems:
        changes["problem"] = "; ".join(problems)
    return replace(trace, **changes)


def _clean(lat: F64, lon: F64, ts: F64, sigma: F64,
           loc_cfg: LocConfig) -> tuple[np.ndarray, F64]:
    """Indices of the usable fixes, picked as gps2loc picks them, and all fixes in metres.

    Fixes with a large reported error, stuck repeats and impossible jumps are
    dropped; if fewer than three are left, a looser error limit is tried.
    """
    none = np.empty(0, dtype=np.intp)
    located = np.isfinite(lat) & np.isfinite(lon)
    if not located.any():
        return none, np.empty((len(lat), 2))
    g = loc_cfg.gps
    frame = Frame(float(np.median(lat[located])), float(np.median(lon[located])))
    xy = frame.to_xy(lat, lon)
    sel = thin(ts, g.max_rate_hz)
    s = np.where(np.isfinite(ts[sel]), sigma[sel], np.nan)
    limits = {"v_max": g.v_max_mps, "slack": g.slack_m}
    keep = clean_fixes(xy[sel], ts[sel], s, sigma_max=g.sigma_max_m, **limits)
    if len(keep) < 3:
        wide = clean_fixes(xy[sel], ts[sel], s, sigma_max=g.sigma_fallback_m, **limits)
        if len(wide) > len(keep):
            keep = wide
    return sel[keep], xy


def collect(paths: Iterable[Path], cfg: Config, *, loc_cfg: LocConfig | None = None,
            progress: Callable[[int, int], None] = lambda _done, _total: None) -> list[Trace]:
    """Every trace at or below ``paths``, read and sorted by start time.

    A folder counts as a trace when it has a ``meta.yaml`` and its sensor
    logs, as for gps2loc. Left-out traces are returned too, with the reason.
    """
    loc_cfg = loc_cfg if loc_cfg is not None else load_loc_config()
    folders = find_traces([Path(p) for p in paths])
    out = []
    for i, folder in enumerate(folders):
        out.append(read_trace(folder, cfg, loc_cfg))
        progress(i + 1, len(folders))
    return sorted(out, key=lambda t: (t.started or datetime.max, t.name, str(t.path)))


def kept(traces: Sequence[Trace]) -> list[Trace]:
    """The traces that are not left out."""
    return [t for t in traces if not t.left_out]
