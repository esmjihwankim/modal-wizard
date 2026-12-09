"""Street map data from OpenStreetMap, through the Overpass API.

Three jobs: download an extract for a bounding box (:func:`fetch`), keep
extracts on disk so that later runs need no network (:class:`Cache`,
:func:`ensure_regions`), and turn an extract into arrays the matcher can use
(:func:`parse`).
"""

from __future__ import annotations

import gzip
import http.client
import json
import math
import os
import re
import tempfile
import time
import urllib.error
import urllib.parse
import urllib.request
import zlib
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np

from .config import CampusConfig, Config, OsmConfig
from .geo import METRES_PER_DEG_LAT, Area, Bool, F64, Frame, Idx, stitch_rings
from .names import street_token

Box = tuple[float, float, float, float]  # south, west, north, east in degrees
Log = Callable[[str], None]

FORMAT = 1  # layout version of a cached region file

# Way classes that can name a location, by tier. `service` covers alleys,
# driveways and campus roads alike: its sub-tags are mapped too unevenly to
# tell them apart. A class that is not listed (motorway, busway, construction,
# platform, ...) is never matched.
TIER_OF: dict[str, str] = {
    **dict.fromkeys(
        ("trunk", "trunk_link", "primary", "primary_link", "secondary", "secondary_link",
         "tertiary", "tertiary_link", "unclassified", "residential", "living_street", "road"),
        "street"),
    "service": "minor",
    **dict.fromkeys(("cycleway", "path", "track", "bridleway"), "path"),
    **dict.fromkeys(("footway", "pedestrian", "steps"), "foot"),
}

# Main roads. One that runs through a campus keeps the surrounding district.
ARTERIAL = frozenset({
    "trunk", "trunk_link", "primary", "primary_link",
    "secondary", "secondary_link", "tertiary", "tertiary_link",
})

# Access values that close a way. A way is ignored only when it is closed to
# vehicles, walkers and cyclists alike: campus drives are often tagged
# access=no together with foot=permissive.
CLOSED = frozenset({"no", "private"})


class OsmError(Exception):
    """Map data could not be downloaded or read; the message says why."""


class QueryRejected(OsmError):
    """The server refused the query itself (HTTP 400): retrying cannot help."""


def _quiet(_message: str) -> None:
    """Default logger: say nothing."""


# --------------------------------------------------------------------------
# Boxes
# --------------------------------------------------------------------------

def contains(outer: Box, inner: Box) -> bool:
    """Whether ``inner`` lies within ``outer``."""
    eps = 1e-9
    return (outer[0] <= inner[0] + eps and outer[1] <= inner[1] + eps
            and outer[2] >= inner[2] - eps and outer[3] >= inner[3] - eps)


def union(a: Box, b: Box) -> Box:
    """The smallest box around both."""
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def area(box: Box) -> float:
    """Size in square degrees."""
    return (box[2] - box[0]) * (box[3] - box[1])


def _gap(a: Box, b: Box) -> float:
    """Distance in degrees between two boxes; 0 when they touch or overlap."""
    return math.hypot(max(a[1] - b[3], b[1] - a[3], 0.0), max(a[0] - b[2], b[0] - a[2], 0.0))


def snap_bbox(south: float, west: float, north: float, east: float, grid: float) -> Box:
    """Grow a box outward to multiples of ``grid`` degrees."""
    def down(value: float) -> float:
        return round(math.floor(value / grid + 1e-9) * grid, 6)

    def up(value: float) -> float:
        return round(math.ceil(value / grid - 1e-9) * grid, 6)

    return (down(south), down(west), up(north), up(east))


def need_box(lat: F64, lon: F64, cfg: Config) -> Box:
    """The map region a group of fixes needs.

    Their bounding box, padded by ``osm.margin_deg`` (and at least by the
    search radius) and snapped outward to the ``osm.grid_deg`` grid, so that
    the box sent to the map server says little about where exactly a trace was.
    """
    reach = cfg.match.search_radius_m / METRES_PER_DEG_LAT
    shrink = max(math.cos(math.radians(float(np.abs(lat).max()))), 0.01)
    pad_lat = max(cfg.osm.margin_deg, reach)
    pad_lon = max(cfg.osm.margin_deg, reach / shrink)
    return snap_bbox(float(lat.min()) - pad_lat, float(lon.min()) - pad_lon,
                     float(lat.max()) + pad_lat, float(lon.max()) + pad_lon, cfg.osm.grid_deg)


def plan_fetches(todo: Sequence[Box], existing: Sequence[Box], max_area: float) -> list[Box]:
    """Boxes to download so that every box in ``todo`` is covered.

    Needs are grouped greedily: a need joins the first group whose bounding
    box stays within ``max_area`` square degrees. A region that is already
    cached is folded into a group on the same condition, nearest first, so
    that the cache ends up with one growing region per city instead of many
    overlapping ones.
    """
    groups: list[Box] = []
    for box in sorted(set(todo)):
        for i, group in enumerate(groups):
            if area(union(group, box)) <= max_area:
                groups[i] = union(group, box)
                break
        else:
            groups.append(box)
    out = []
    for group in groups:
        for old in sorted(existing, key=lambda b, g=group: (_gap(g, b), b)):
            if area(union(group, old)) <= max_area:
                group = union(group, old)
        out.append(group)
    return out


# --------------------------------------------------------------------------
# Download
# --------------------------------------------------------------------------

def build_query(box: Box, levels: Iterable[int], timeout_s: int) -> str:
    """Overpass QL for everything :func:`parse` uses inside ``box``.

    Named ways with a ``highway`` tag, administrative boundaries of the given
    levels, and university outlines. The second statement adds the boundaries
    that enclose the whole box, which have no member inside it.
    """
    south, west, north, east = box
    bbox = f"{south:.5f},{west:.5f},{north:.5f},{east:.5f}"
    centre = f"{(south + north) / 2:.5f},{(west + east) / 2:.5f}"
    pattern = "|".join(str(level) for level in sorted(set(levels)))
    admin = f'["boundary"="administrative"]["admin_level"~"^({pattern})$"]'
    return (
        f"[out:json][timeout:{timeout_s}];\n"
        "(\n"
        f'  way["highway"]["name"]({bbox});\n'
        f"  relation{admin}({bbox});\n"
        f'  way["amenity"="university"]["name"]({bbox});\n'
        f'  relation["amenity"="university"]["name"]({bbox});\n'
        ");\n"
        "out geom;\n"
        f"is_in({centre})->.enc;\n"
        f"rel(pivot.enc){admin};\n"
        "out geom;\n"
    )


def validate(body: bytes) -> dict[str, Any]:
    """Parse an Overpass reply.

    Raises:
        OsmError: the body is not a usable extract. Servers under load answer
            HTTP 200 with an HTML error page, a JSON ``remark`` about a
            timeout, or an empty result, so the status code alone proves
            nothing.
    """
    try:
        data = json.loads(body)
    except ValueError as exc:
        raise OsmError("the reply is not JSON") from exc
    if not isinstance(data, dict) or not isinstance(data.get("elements"), list):
        raise OsmError("the reply has no list of elements")
    remark = data.get("remark")
    if isinstance(remark, str) and "error" in remark.lower():
        raise OsmError(f"the server gave up: {remark.strip()}")
    if not any(isinstance(el, dict) and el.get("type") == "way"
               and "highway" in (el.get("tags") or {}) for el in data["elements"]):
        raise OsmError("the reply contains no streets")
    return data


def _host(endpoint: str) -> str:
    return urllib.parse.urlsplit(endpoint).netloc or endpoint


def fetch(
    query: str, cfg: OsmConfig, *, opener: Callable[..., Any] = urllib.request.urlopen,
    sleep: Callable[[float], None] = time.sleep, log: Log = _quiet,
) -> tuple[dict[str, Any], str]:
    """Run ``query`` on the first endpoint that gives a usable answer.

    Every endpoint is tried in turn, ``cfg.rounds`` times over, with a pause
    from ``cfg.backoff_s`` before each further pass.

    Returns:
        The parsed reply and the endpoint it came from.

    Raises:
        QueryRejected: an endpoint answered HTTP 400.
        OsmError: no endpoint gave a usable answer.
    """
    body = urllib.parse.urlencode({"data": query}).encode("ascii")
    headers = {"User-Agent": cfg.user_agent, "Accept-Encoding": "gzip"}
    problems: list[str] = []
    for attempt in range(max(cfg.rounds, 1)):
        if attempt and cfg.backoff_s:
            wait = cfg.backoff_s[min(attempt, len(cfg.backoff_s)) - 1]
            log(f"no map server answered; trying again in {wait:g} s")
            sleep(wait)
        problems.clear()
        for endpoint in cfg.endpoints:
            request = urllib.request.Request(endpoint, data=body, headers=headers)
            try:
                with opener(request, timeout=cfg.timeout_s + 15) as reply:
                    raw = reply.read()
                    if (reply.headers.get("Content-Encoding") or "").lower() == "gzip":
                        raw = gzip.decompress(raw)
                return validate(raw), endpoint
            except urllib.error.HTTPError as exc:
                if exc.code == 400:
                    raise QueryRejected(
                        f"{_host(endpoint)} rejected the map query (HTTP 400)") from exc
                problem = f"HTTP {exc.code}"
            except OsmError as exc:
                problem = str(exc)
            except (OSError, http.client.HTTPException, EOFError, zlib.error) as exc:
                problem = str(exc) or type(exc).__name__
            problems.append(f"{_host(endpoint)}: {problem}")
            log(problems[-1])
    raise OsmError("the map download failed (" + "; ".join(problems) + ")")


# --------------------------------------------------------------------------
# Cache
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Region:
    """One cached extract: what it covers and where it is stored."""

    box: Box
    levels: frozenset[int]
    path: Path


_NAME_RE = re.compile(
    r"osm_(-?\d+\.\d+)_(-?\d+\.\d+)_(-?\d+\.\d+)_(-?\d+\.\d+)_a(\d+(?:-\d+)*)\.json")


def cache_dir() -> Path:
    """``$XDG_CACHE_HOME/gps2loc/regions``, by default under ``~/.cache``."""
    base = os.environ.get("XDG_CACHE_HOME", "")
    root = Path(base) if os.path.isabs(base) else Path.home() / ".cache"
    return root / "gps2loc" / "regions"


class Cache:
    """Map extracts on disk, one JSON file per region.

    The file name carries the region's box and the admin levels it was
    queried with, so finding a region that covers a trace opens no file.
    """

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else cache_dir()

    def _region(self, path: Path) -> Region | None:
        m = _NAME_RE.fullmatch(path.name)
        if not m:
            return None
        south, west, north, east = (float(v) for v in m.groups()[:4])
        return Region((south, west, north, east), frozenset(int(v) for v in m[5].split("-")), path)

    def regions(self) -> list[Region]:
        """Every region in the cache."""
        if not self.root.is_dir():
            return []
        found = (self._region(path) for path in sorted(self.root.iterdir()))
        return [region for region in found if region is not None]

    def save(self, box: Box, levels: Iterable[int], reply: dict[str, Any], endpoint: str) -> Region:
        """Store a reply; replaces a region with the same box and levels."""
        levels = sorted(set(levels))
        south, west, north, east = box
        name = (f"osm_{south:.4f}_{west:.4f}_{north:.4f}_{east:.4f}"
                f"_a{'-'.join(map(str, levels))}.json")
        record = {
            "format": FORMAT,
            "bbox": list(box),
            "levels": levels,
            "fetched": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "endpoint": endpoint,
            "osm_base": str((reply.get("osm3s") or {}).get("timestamp_osm_base", "")),
            "elements": reply["elements"],
        }
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".osm_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(record, fh, separators=(",", ":"))
            os.replace(tmp, self.root / name)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        region = self._region(self.root / name)
        assert region is not None
        return region

    def load(self, region: Region) -> dict[str, Any]:
        """Read a region back.

        Raises:
            OsmError: the file is unreadable or not in the current format.
        """
        try:
            with open(region.path, encoding="utf-8") as fh:
                record = json.load(fh)
        except (OSError, ValueError) as exc:
            raise OsmError(f"cannot read the cached map {region.path}: {exc}") from exc
        if (not isinstance(record, dict) or record.get("format") != FORMAT
                or not isinstance(record.get("elements"), list)
                or not isinstance(record.get("bbox"), list) or len(record["bbox"]) != 4):
            raise OsmError(f"the cached map {region.path} is not in a format this version reads")
        return record

    def remove(self, region: Region) -> None:
        region.path.unlink(missing_ok=True)


def ensure_regions(
    needs: Iterable[Box], cfg: Config, cache: Cache, *, offline: bool = False,
    refresh: bool = False, fetcher: Callable[..., tuple[dict[str, Any], str]] = fetch,
    log: Log = _quiet,
) -> tuple[list[Region], list[str]]:
    """Make the cache cover every needed box, downloading what is missing.

    Args:
        needs: boxes from :func:`need_box`.
        offline: never download; whatever is cached has to do.
        refresh: download again even where the cache already covers a need.
        fetcher: stands in for :func:`fetch` in tests.

    Returns:
        The usable regions, and one message per download that failed. A need
        that no region covers after this is left to the caller to report.
    """
    levels = frozenset(cfg.district.levels)
    have = [r for r in cache.regions() if r.levels >= levels]
    wanted = sorted(set(needs))
    if offline or not wanted:
        return have, []
    if refresh:
        todo = wanted
    else:
        todo = [box for box in wanted if not any(contains(r.box, box) for r in have)]
    problems: list[str] = []
    for box in plan_fetches(todo, [r.box for r in have], cfg.osm.max_area_deg2):
        log("downloading the street map for "
            f"{box[0]:g}..{box[2]:g} N, {box[1]:g}..{box[3]:g} E from OpenStreetMap")
        try:
            reply, endpoint = fetcher(build_query(box, levels, cfg.osm.timeout_s), cfg.osm, log=log)
        except OsmError as exc:
            problems.append(str(exc))
            if isinstance(exc, QueryRejected):
                break
            continue
        new = cache.save(box, levels, reply, endpoint)
        log(f"saved {len(reply['elements'])} map elements from {_host(endpoint)} in {new.path}")
        for old in cache.regions():
            if old.path != new.path and contains(new.box, old.box) and new.levels >= old.levels:
                cache.remove(old)
        have = [r for r in have if not contains(new.box, r.box)] + [new]
    return have, problems


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------

@dataclass(frozen=True)
class Way:
    """A named way that fixes can be matched to."""

    id: int
    name: str
    highway: str


@dataclass(frozen=True)
class Campus:
    """A configured campus and its outline(s) on the map.

    The same outline is sometimes mapped twice, as a way and as a relation.
    Each stays its own :class:`~gps2loc.geo.Area`; a point is on campus when
    it is inside any of them.
    """

    rule: CampusConfig
    outlines: tuple[Area, ...]


@dataclass(frozen=True)
class Network:
    """A map extract, ready for matching.

    Positions are metres in ``frame``. The ``seg_*`` arrays have one row per
    way segment and are sorted by ``seg_street``, so the segments of one
    street are contiguous.

    Attributes:
        frame: the metre frame, centred on the extract.
        box: what the extract covers.
        osm_base: time stamp of the map data, as the server reported it.
        seg_a: segment start points, ``(S, 2)``.
        seg_b: segment end points, ``(S, 2)``.
        seg_street: index into ``streets`` per segment.
        seg_way: index into ``ways`` per segment.
        seg_penalty: the tier penalty in metres per segment.
        streets: street tokens, sorted. Ways whose names shorten to the same
            token ("Forbes Avenue", "Forbes Avenue Extension") are one street.
        ways: the matched-to ways.
        way_arterial: per way, whether it is a main road.
        areas: administrative areas, most local level first.
        campuses: the configured campuses that this extract contains.
    """

    frame: Frame
    box: Box
    osm_base: str
    seg_a: F64
    seg_b: F64
    seg_street: Idx
    seg_way: Idx
    seg_penalty: F64
    streets: tuple[str, ...]
    ways: tuple[Way, ...]
    way_arterial: Bool
    areas: tuple[Area, ...]
    campuses: tuple[Campus, ...]


def _closed(tags: dict[str, str]) -> bool:
    """Closed to vehicles, walkers and cyclists alike."""
    access = tags.get("access")
    return (access in CLOSED and tags.get("foot", access) in CLOSED
            and tags.get("bicycle", access) in CLOSED)


def _line(frame: Frame, geometry: Any) -> F64 | None:
    """An element's ``geometry`` list as ``(M, 2)`` metres; None if degenerate."""
    points = [(p["lat"], p["lon"]) for p in geometry or ()
              if isinstance(p, dict) and "lat" in p and "lon" in p]
    if len(points) < 2:
        return None
    lat, lon = np.asarray(points, dtype=np.float64).T
    return frame.to_xy(lat, lon)


def _rings(frame: Frame, element: dict[str, Any]) -> tuple[F64, ...]:
    """The closed rings of a way or of a relation's member ways."""
    if element["type"] == "way":
        parts = [_line(frame, element.get("geometry"))]
    else:
        parts = [_line(frame, member.get("geometry")) for member in element.get("members") or ()
                 if member.get("type") == "way" and member.get("role", "") in ("outer", "inner", "")]
    return tuple(stitch_rings([part for part in parts if part is not None]))


def parse(record: dict[str, Any], cfg: Config) -> Network:
    """Turn a cached region (see :meth:`Cache.load`) into a :class:`Network`."""
    south, west, north, east = (float(v) for v in record["bbox"])
    frame = Frame((south + north) / 2, (west + east) / 2)

    # The two query statements can return the same element twice; map order
    # is not guaranteed either. Deduplicate and sort so results are repeatable.
    unique: dict[tuple[str, int], dict[str, Any]] = {}
    for el in record["elements"]:
        if isinstance(el, dict) and isinstance(el.get("type"), str) and isinstance(el.get("id"), int):
            unique.setdefault((el["type"], el["id"]), el)
    elements = [unique[key] for key in sorted(unique)]

    exclude = [re.compile(pattern) for pattern in cfg.match.name_exclude]
    ways: list[Way] = []
    tokens: list[str] = []
    penalties: list[float] = []
    lines: list[F64] = []
    for el in elements:
        tags = el.get("tags") or {}
        name, highway = tags.get("name"), tags.get("highway", "")
        tier = TIER_OF.get(highway)
        if el["type"] != "way" or not name or tier not in cfg.match.penalties_m:
            continue
        if _closed(tags) or any(rx.search(name) for rx in exclude):
            continue
        token = street_token(name, cfg.names.street_aliases)
        line = _line(frame, el.get("geometry"))
        if not token or line is None:
            continue
        ways.append(Way(el["id"], name, highway))
        tokens.append(token)
        penalties.append(cfg.match.penalties_m[tier])
        lines.append(line)

    streets = tuple(sorted(set(tokens)))
    index = {token: i for i, token in enumerate(streets)}
    if lines:
        seg_a = np.concatenate([line[:-1] for line in lines])
        seg_b = np.concatenate([line[1:] for line in lines])
    else:
        seg_a = seg_b = np.empty((0, 2), dtype=np.float64)
    seg_way = np.repeat(np.arange(len(ways), dtype=np.intp),
                        np.array([len(line) - 1 for line in lines], dtype=np.intp))
    seg_street = np.array([index[token] for token in tokens], dtype=np.intp)[seg_way]
    seg_penalty = np.array(penalties, dtype=np.float64)[seg_way]
    order = np.argsort(seg_street, kind="stable")

    rank = {level: i for i, level in enumerate(cfg.district.levels)}
    areas: list[Area] = []
    for el in elements:
        tags = el.get("tags") or {}
        level = tags.get("admin_level", "")
        if (el["type"] != "relation" or tags.get("boundary") != "administrative"
                or not tags.get("name") or not level.isdigit() or int(level) not in rank):
            continue
        rings = _rings(frame, el)
        if rings:
            areas.append(Area(el["id"], tags["name"], int(level), rings))
    areas.sort(key=lambda a: (rank[a.level], a.id))

    campuses: list[Campus] = []
    for rule in cfg.district.campuses:
        outlines = []
        for el in elements:
            tags = el.get("tags") or {}
            if (el["type"] in ("way", "relation") and tags.get("amenity") == "university"
                    and tags.get("name") == rule.name):
                rings = _rings(frame, el)
                if rings:
                    outlines.append(Area(el["id"], rule.name, 0, rings))
        if outlines:
            campuses.append(Campus(rule, tuple(outlines)))

    return Network(
        frame=frame, box=(south, west, north, east), osm_base=str(record.get("osm_base", "")),
        seg_a=seg_a[order], seg_b=seg_b[order], seg_street=seg_street[order],
        seg_way=seg_way[order], seg_penalty=seg_penalty[order], streets=streets,
        ways=tuple(ways), way_arterial=np.array([w.highway in ARTERIAL for w in ways], dtype=bool),
        areas=tuple(areas), campuses=tuple(campuses))
