"""From trace folders to labels: clean the GPS, try the places, get the map, match, name."""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import numpy as np

from . import osm
from .config import Config
from .district import UNKNOWN, fix_districts, vote
from .geo import F64, Frame, Idx
from .gps import GpsError, clean_fixes, load_gps, thin
from .match import end_windows, pick_street
from .names import make_label
from .places import PlaceFit, find_place

# Every flag, in the order they are shown.
FLAGS = ("nogps", "nomap", "lowgps", "ambig", "offstreet", "gap", "border")
# With one of these the label is a guess, or there is no label at all.
UNRELIABLE = frozenset({"nogps", "nomap", "lowgps", "ambig"})
# The unreliable flags that still come with a label.
ALLOWABLE = frozenset({"lowgps", "ambig"})


@dataclass(frozen=True)
class End:
    """What one end of a trace was matched to: a street, or a place.

    Attributes:
        district: district token.
        street: street token; for a place, its own token.
        name: the map's name for the matched way; for a place, its label.
        distance: median distance from the fixes to that street, or to the
            place's point, metres.
        margin: how much worse the next-best street fits, metres per fix; for
            a place, how much farther away the next place that fits is.
        runner_up: token of the next-best street, or label of that next
            place; '' if there is none.
        share: share of the district vote the winner got; 1 for a place.
        fixes: number of fixes in the window.
        lat: median latitude of the window.
        lon: median longitude of the window.
        kind: ``"street"`` or ``"place"``.
        radius: the place's radius, metres; 0 for a street.
    """

    district: str
    street: str
    name: str
    distance: float
    margin: float
    runner_up: str
    share: float
    fixes: int
    lat: float
    lon: float
    kind: str = "street"
    radius: float = 0.0


@dataclass(frozen=True)
class Result:
    """The outcome for one trace.

    Attributes:
        trace: the trace folder.
        label: the location label, '' when none could be worked out.
        flags: what to know about the label, in :data:`FLAGS` order.
        start: the start of the trace, or the whole of a trace that stayed
            in one place. None without a label.
        end: the end of the trace; None when the trace has a single window.
        good: number of fixes used.
        total: number of fixes in the log.
        detail: why there is no label, '' otherwise.
        map_date: date of the map data used, ``YYYY-MM-DD``; '' when the
            label comes from the places table, which needs no map.
    """

    trace: Path
    label: str = ""
    flags: tuple[str, ...] = ()
    start: End | None = None
    end: End | None = None
    good: int = 0
    total: int = 0
    detail: str = ""
    map_date: str = ""


@dataclass
class _Prep:
    """A trace after GPS cleaning, before the map is involved."""

    trace: Path
    total: int = 0
    good: int = 0
    lat: F64 = field(default_factory=lambda: np.empty(0))
    lon: F64 = field(default_factory=lambda: np.empty(0))
    windows: list[Idx] = field(default_factory=list)  # one or two index arrays into lat / lon
    place: PlaceFit | None = None  # the place the trace stayed at; then no map is needed
    needs: list[osm.Box] = field(default_factory=list)  # the map box each window needs
    flags: set[str] = field(default_factory=set)
    detail: str = ""


def _prepare(trace: Path, cfg: Config) -> _Prep:
    """Load a trace's GPS log, keep the usable fixes and find its end windows."""
    try:
        gps = load_gps(trace)
    except GpsError as exc:
        return _Prep(trace, flags={"nogps"}, detail=str(exc))
    prep = _Prep(trace, total=len(gps))

    sel = thin(gps.ts, cfg.gps.max_rate_hz)
    lat, lon, ts = gps.lat[sel], gps.lon[sel], gps.ts[sel]
    sigma = np.where(np.isfinite(ts), gps.sigma[sel], np.nan)
    located = np.isfinite(lat) & np.isfinite(lon)
    if not located.any():
        prep.flags.add("nogps")
        prep.detail = "no fix has a position"
        return prep

    # Cleaning needs metres but no map yet: use a frame centred on the trace.
    xy = Frame(float(np.median(lat[located])), float(np.median(lon[located]))).to_xy(lat, lon)
    limits = {"v_max": cfg.gps.v_max_mps, "slack": cfg.gps.slack_m}
    keep = clean_fixes(xy, ts, sigma, sigma_max=cfg.gps.sigma_max_m, **limits)
    fallback = False
    if len(keep) < cfg.flags.lowgps_min_fixes:
        wide = clean_fixes(xy, ts, sigma, sigma_max=cfg.gps.sigma_fallback_m, **limits)
        if len(wide) > len(keep):
            keep, fallback = wide, True
    if len(keep) == 0:
        prep.flags.add("nogps")
        prep.detail = f"no fix is accurate to {cfg.gps.sigma_fallback_m:g} m"
        return prep

    prep.good = len(keep)
    prep.lat, prep.lon = lat, lon
    if (fallback or len(keep) < cfg.flags.lowgps_min_fixes
            or float(np.median(sigma[keep])) > cfg.flags.lowgps_median_sigma_m):
        prep.flags.add("lowgps")
    logged = gps.ts[np.isfinite(gps.ts)]
    if (ts[keep[0]] - logged.min() > cfg.flags.gap_s
            or logged.max() - ts[keep[-1]] > cfg.flags.gap_s):
        prep.flags.add("gap")

    a, b, merged = end_windows(xy[keep], cfg.match.window_radius_m, cfg.match.min_window_fixes)
    prep.windows = [keep] if merged else [keep[:a], keep[b:]]
    prep.place = find_place(lat, lon, keep, prep.windows, cfg.places)
    if prep.place is None:
        prep.needs = [osm.need_box(lat[w], lon[w], cfg) for w in prep.windows]
    return prep


class _Atlas:
    """Hands out the parsed map for a needed box, parsing each region once."""

    def __init__(self, regions: Sequence[osm.Region], cache: osm.Cache, cfg: Config,
                 log: osm.Log) -> None:
        self._regions = sorted(regions, key=lambda r: (osm.area(r.box), r.box))
        self._cache, self._cfg, self._log = cache, cfg, log
        self._parsed: dict[Path, osm.Network | None] = {}

    def network(self, need: osm.Box) -> osm.Network | None:
        for region in self._regions:
            if not osm.contains(region.box, need):
                continue
            if region.path not in self._parsed:
                try:
                    self._parsed[region.path] = osm.parse(self._cache.load(region), self._cfg)
                except osm.OsmError as exc:
                    self._log(f"{exc}; delete the file or run with --refresh")
                    self._parsed[region.path] = None
            net = self._parsed[region.path]
            if net is not None:
                return net
        return None


def _match(lat: F64, lon: F64, voters: slice, net: osm.Network, cfg: Config) -> tuple[End | None, str]:
    """Street and district for one window; on failure, None and the reason."""
    xy = net.frame.to_xy(lat, lon)
    pick = pick_street(xy, net.seg_a, net.seg_b, net.seg_street, net.seg_penalty,
                       cfg.match.search_radius_m)
    if pick is None:
        return None, f"no named street within {cfg.match.search_radius_m:g} m"
    district, share = vote(fix_districts(xy[voters], pick.seg[voters], net, cfg.district.aliases))
    if district == UNKNOWN:
        return None, "no district outline on the map here"
    name = Counter(net.ways[i].name for i in net.seg_way[pick.seg]).most_common(1)[0][0]
    return End(
        district=district, street=net.streets[pick.street], name=name,
        distance=pick.distance, margin=pick.margin,
        runner_up=net.streets[pick.runner_up] if pick.runner_up >= 0 else "",
        share=share, fixes=len(xy), lat=float(np.median(lat)), lon=float(np.median(lon)),
    ), ""


def _finish(prep: _Prep, atlas: _Atlas, cfg: Config) -> Result:
    """Match a prepared trace against the map and name it."""
    def result(**kwargs: Any) -> Result:
        return Result(trace=prep.trace, good=prep.good, total=prep.total,
                      flags=tuple(f for f in FLAGS if f in flags), **kwargs)

    flags = set(prep.flags)
    if not prep.windows:
        return result(detail=prep.detail)
    if prep.place is not None:
        fit, place = prep.place, prep.place.place
        district, token = place.label.split(".")
        at = [End(district=district, street=token, name=place.label, distance=distance,
                  margin=fit.margin, runner_up=fit.runner_up, share=1.0, fixes=len(window),
                  lat=float(np.median(prep.lat[window])), lon=float(np.median(prep.lon[window])),
                  kind="place", radius=place.radius_m)
              for window, distance in zip(prep.windows, fit.distances)]
        if fit.margin < cfg.flags.ambig_place_m:
            flags.add("ambig")
        return result(label=place.label, start=at[0], end=at[1] if len(at) == 2 else None)

    ends: list[End] = []
    map_date = ""
    votes = cfg.district.vote_fixes
    for i, (window, need) in enumerate(zip(prep.windows, prep.needs)):
        net = atlas.network(need)
        if net is None:
            flags.add("nomap")
            return result(detail="no map data for this area")
        if len(prep.windows) == 1:
            voters = slice(None)               # a trace that stayed put: every fix votes
        elif i == 0:
            voters = slice(0, votes)           # the first fixes of the start window
        else:
            voters = slice(-votes, None)       # the last fixes of the end window
        end, why = _match(prep.lat[window], prep.lon[window], voters, net, cfg)
        if end is None:
            flags.add("nomap")
            return result(detail=why)
        ends.append(end)
        map_date = map_date or net.osm_base[:10]

    start, end = ends[0], (ends[1] if len(ends) == 2 else None)
    for e in ends:
        if e.margin < cfg.flags.ambig_margin_m:
            flags.add("ambig")
        if e.distance > cfg.flags.offstreet_m:
            flags.add("offstreet")
        if e.share < cfg.flags.border_share:
            flags.add("border")
    label = make_label(start.district, start.street,
                       end.district if end else None, end.street if end else None)
    return result(label=label, start=start, end=end, map_date=map_date)


def locate(
    traces: Sequence[Path], cfg: Config, *, cache: osm.Cache | None = None,
    offline: bool = False, refresh: bool = False,
    fetcher: Callable[..., tuple[dict[str, Any], str]] = osm.fetch,
    log: osm.Log = lambda _message: None,
) -> list[Result]:
    """Work out the location label of each trace.

    The GPS logs are read first, so that one map download can cover all the
    traces; a region that is already cached is not downloaded again. A trace
    that stayed at one of ``cfg.places`` is named after it without the map.

    Args:
        traces: trace folders.
        cfg: settings.
        cache: where map extracts are kept; the user's cache folder by default.
        offline: never download; traces outside the cached map get ``nomap``.
        refresh: download the map again even where it is cached.
        fetcher: stands in for :func:`gps2loc.osm.fetch` in tests.
        log: receives progress and problem messages.

    Returns:
        One :class:`Result` per trace, in the order given.
    """
    cache = cache if cache is not None else osm.Cache()
    preps = [_prepare(Path(trace), cfg) for trace in traces]
    needs = [box for prep in preps for box in prep.needs]
    regions, problems = osm.ensure_regions(
        needs, cfg, cache, offline=offline, refresh=refresh, fetcher=fetcher, log=log)
    for problem in problems:
        log(problem)
    atlas = _Atlas(regions, cache, cfg, log)
    return [_finish(prep, atlas, cfg) for prep in preps]
