"""The streets, parks and water drawn under the traces, from OpenStreetMap.

The page carries its own map instead of loading map tiles, so it works the
same wherever it is opened or hosted, offline included. The map data is
downloaded once through the Overpass API, with gps2loc's downloader, and kept
in ``~/.cache/gps2map``. Only a bounding box around the traces, padded and
snapped outward to about a kilometre, is sent.
"""

from __future__ import annotations

import dataclasses
import json
import math
import os
import re
import tempfile
from collections.abc import Callable, Iterable, Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import numpy as np
from gps2loc import osm
from gps2loc.config import load_config as load_loc_config
from gps2loc.geo import F64, Frame, stitch_rings

from . import __version__
from .config import BasemapConfig

Box = osm.Box
Log = Callable[[str], None]

QUERY_VERSION = 1   # bump when the query changes, so cached maps are fetched again
SCALE = 100_000     # coordinates are sent to the page as integers of 1e-5 degrees (about 1 m)

# Line layers, drawn bottom to top, and the way classes in each.
LINES: dict[str, frozenset[str]] = {
    "path": frozenset({"cycleway", "footway", "path", "track"}),
    "service": frozenset({"service", "pedestrian"}),
    "minor": frozenset({"unclassified", "residential", "living_street", "busway"}),
    "mid": frozenset({"secondary", "secondary_link", "tertiary", "tertiary_link"}),
    "major": frozenset({"motorway", "motorway_link", "trunk", "trunk_link",
                        "primary", "primary_link"}),
}
RAIL = frozenset({"rail", "light_rail", "subway", "tram", "narrow_gauge"})
# Area layers, drawn bottom to top: (key, values) pairs that put a feature in each.
AREAS: dict[str, tuple[tuple[str, frozenset[str]], ...]] = {
    "green": (
        ("leisure", frozenset({"park", "golf_course", "nature_reserve", "garden", "pitch",
                               "playground", "dog_park"})),
        ("landuse", frozenset({"grass", "forest", "cemetery", "recreation_ground", "meadow",
                               "village_green"})),
        ("natural", frozenset({"wood", "scrub", "grassland"})),
    ),
    "campus": (("amenity", frozenset({"university", "college"})),),
    "parking": (("amenity", frozenset({"parking"})),),
    "water": (("natural", frozenset({"water"})), ("waterway", frozenset({"riverbank"}))),
}
PLACES = frozenset({"suburb", "neighbourhood", "quarter"})

# Labels, in the order the page places them; a label that would overlap one
# placed before it is left out at that zoom. The page shows each rank from a
# zoom level of its own, so more names appear as the map is zoomed in.
RANK_SUBURB, RANK_MAJOR, RANK_NEIGHBOURHOOD, RANK_MID, RANK_MINOR = range(5)
STREET_RANK = {
    **dict.fromkeys(("motorway", "trunk", "primary"), RANK_MAJOR),
    **dict.fromkeys(("secondary", "tertiary"), RANK_MID),
    **dict.fromkeys(("unclassified", "residential", "living_street"), RANK_MINOR),
}
LABEL_SPACING_M = {RANK_MAJOR: 700.0, RANK_MID: 500.0, RANK_MINOR: 350.0}  # same street, apart
LABEL_MIN_WAY_M = 40.0      # shorter ways get no label of their own
ABBREVIATIONS = {
    "Avenue": "Ave", "Street": "St", "Boulevard": "Blvd", "Road": "Rd", "Drive": "Dr",
    "Place": "Pl", "Lane": "Ln", "Terrace": "Ter", "Court": "Ct", "Parkway": "Pkwy",
    "Highway": "Hwy", "Square": "Sq", "Circle": "Cir", "Extension": "Ext",
}
DIRECTIONS = {"North": "N", "South": "S", "East": "E", "West": "W"}


def build_query(box: Box, timeout_s: int) -> str:
    """Overpass QL for everything the base map draws inside ``box``.

    Sidewalks, crossings, steps and driveways are left out: they double the
    streets without telling where a trace went. Water is asked for as ways
    only, since a river's relation can run for a hundred kilometres.
    """
    south, west, north, east = box
    b = f"({south:.5f},{west:.5f},{north:.5f},{east:.5f})"
    roads = set().union(*LINES.values()) - {"service", "footway"}

    def regex(values: Iterable[str]) -> str:
        return "^(" + "|".join(sorted(values)) + ")$"

    areas = "".join(f'  {kind}["{key}"~"{regex(values)}"]{b};\n'
                    for layer, rules in AREAS.items() if layer != "water"
                    for key, values in rules for kind in ("way", "relation"))
    return (
        f"[out:json][timeout:{timeout_s}];\n"
        "(\n"
        f'  way["highway"~"{regex(roads)}"]{b};\n'
        f'  way["highway"="service"]["service"!~"^(driveway|drive-through)$"]{b};\n'
        f'  way["highway"="footway"]["footway"!~"^(sidewalk|crossing|access_aisle)$"]{b};\n'
        f'  way["railway"~"{regex(RAIL)}"]{b};\n'
        f'  way["natural"="water"]{b};\n'
        f'  way["waterway"="riverbank"]{b};\n'
        f"{areas}"
        f'  node["place"~"{regex(PLACES)}"]["name"]{b};\n'
        ");\n"
        "out geom;\n"
    )


def need_box(lat: F64, lon: F64, cfg: BasemapConfig) -> Box:
    """The map area a group of positions needs: their box, padded and snapped outward."""
    return osm.snap_bbox(float(np.min(lat)) - cfg.margin_deg, float(np.min(lon)) - cfg.margin_deg,
                         float(np.max(lat)) + cfg.margin_deg, float(np.max(lon)) + cfg.margin_deg,
                         cfg.grid_deg)


# --------------------------------------------------------------------------
# Cache
# --------------------------------------------------------------------------

_NAME_RE = re.compile(rf"map_v{QUERY_VERSION}_(-?\d+\.\d+)_(-?\d+\.\d+)_(-?\d+\.\d+)_(-?\d+\.\d+)\.json")


def cache_dir() -> Path:
    """``$XDG_CACHE_HOME/gps2map``, by default under ``~/.cache``."""
    base = os.environ.get("XDG_CACHE_HOME", "")
    root = Path(base) if os.path.isabs(base) else Path.home() / ".cache"
    return root / "gps2map"


class Cache:
    """Downloaded map extracts, one JSON file per box; the name carries the box."""

    def __init__(self, root: Path | None = None) -> None:
        self.root = Path(root) if root is not None else cache_dir()

    def boxes(self) -> dict[Box, Path]:
        if not self.root.is_dir():
            return {}
        out = {}
        for path in sorted(self.root.iterdir()):
            m = _NAME_RE.fullmatch(path.name)
            if m:
                south, west, north, east = (float(v) for v in m.groups())
                out[(south, west, north, east)] = path
        return out

    def save(self, box: Box, reply: dict[str, Any], endpoint: str) -> Path:
        south, west, north, east = box
        path = self.root / f"map_v{QUERY_VERSION}_{south:.4f}_{west:.4f}_{north:.4f}_{east:.4f}.json"
        record = {
            "query": QUERY_VERSION,
            "bbox": list(box),
            "fetched": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
            "endpoint": endpoint,
            "osm_base": str((reply.get("osm3s") or {}).get("timestamp_osm_base", "")),
            "elements": reply["elements"],
        }
        self.root.mkdir(parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self.root, prefix=".map_", suffix=".tmp")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(record, fh, separators=(",", ":"))
            os.replace(tmp, path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return path

    def load(self, path: Path) -> dict[str, Any]:
        """Read a saved extract.

        Raises:
            osm.OsmError: the file is unreadable or not in the expected form.
        """
        try:
            with open(path, encoding="utf-8") as fh:
                record = json.load(fh)
        except (OSError, ValueError) as exc:
            raise osm.OsmError(f"cannot read the cached map {path}: {exc}") from exc
        if not isinstance(record, dict) or not isinstance(record.get("elements"), list):
            raise osm.OsmError(f"the cached map {path} is not in the expected form")
        return record


def ensure(needs: Sequence[Box], cfg: BasemapConfig, cache: Cache, *, offline: bool = False,
           refresh: bool = False, fetcher: Callable[..., tuple[dict[str, Any], str]] = osm.fetch,
           log: Log = lambda _m: None) -> tuple[list[dict[str, Any]], list[str]]:
    """The cached extracts that cover ``needs``, downloading what is missing.

    Needs close together are fetched as one box no larger than
    ``cfg.max_area_deg2``; a cached box is grown rather than duplicated.

    Returns:
        The extracts that overlap a need, and one message per problem.
    """
    have = cache.boxes()
    problems: list[str] = []
    todo = sorted(set(needs)) if refresh else sorted(
        {box for box in needs if not any(osm.contains(c, box) for c in have)})
    if todo and offline:
        problems.append("part of the map is not cached and --offline is set: it stays blank")
        todo = []
    loc = load_loc_config().osm
    query_cfg = dataclasses.replace(loc, user_agent=f"gps2map/{__version__}",
                                    timeout_s=cfg.timeout_s)
    for box in osm.plan_fetches(todo, [] if refresh else list(have), cfg.max_area_deg2):
        log(f"downloading the map for {box[0]:g}..{box[2]:g} N, {box[1]:g}..{box[3]:g} E "
            "from OpenStreetMap; this can take a minute")
        try:
            reply, endpoint = fetcher(build_query(box, cfg.timeout_s), query_cfg, log=log)
        except osm.OsmError as exc:
            problems.append(str(exc))
            if isinstance(exc, osm.QueryRejected):
                break
            continue
        path = cache.save(box, reply, endpoint)
        log(f"saved {len(reply['elements'])} map elements in {path}")
        for old, old_path in cache.boxes().items():
            if old_path != path and osm.contains(box, old):
                old_path.unlink(missing_ok=True)
        have = cache.boxes()

    records = []
    for box, path in have.items():
        if any(_overlap(box, need) for need in needs):
            try:
                records.append(cache.load(path))
            except osm.OsmError as exc:
                problems.append(f"{exc}; delete it or run with --refresh")
    return records, problems


def _overlap(a: Box, b: Box) -> bool:
    return a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]


# --------------------------------------------------------------------------
# Turning extracts into what the page draws
# --------------------------------------------------------------------------

def simplify(xy: F64, tolerance: float) -> np.ndarray:
    """Which points of a line to keep so it moves less than ``tolerance`` (Douglas-Peucker)."""
    n = len(xy)
    keep = np.zeros(n, dtype=bool)
    if n == 0:
        return keep
    keep[0] = keep[-1] = True
    stack = [(0, n - 1)]
    while stack:
        i, j = stack.pop()
        if j <= i + 1:
            continue
        a, ab = xy[i], xy[j] - xy[i]
        rest = xy[i + 1:j] - a
        length2 = float(ab @ ab)
        t = np.clip(rest @ ab / length2, 0.0, 1.0) if length2 > 0 else np.zeros(len(rest))
        d = np.hypot(*(rest - t[:, None] * ab).T)
        k = int(np.argmax(d))
        if d[k] > tolerance:
            keep[i + 1 + k] = True
            stack += [(i, i + 1 + k), (i + 1 + k, j)]
    return keep


def _points(geometry: Any) -> F64 | None:
    pts = [(p["lat"], p["lon"]) for p in geometry or () if isinstance(p, dict)
           and isinstance(p.get("lat"), (int, float)) and isinstance(p.get("lon"), (int, float))]
    return np.asarray(pts, dtype=np.float64) if len(pts) >= 2 else None


def _signed_area(xy: F64) -> float:
    x, y = xy[:, 0], xy[:, 1]
    return 0.5 * float(np.dot(x[:-1], y[1:]) - np.dot(x[1:], y[:-1]))


def _layer(tags: dict[str, str]) -> tuple[str, str]:
    """``("line", name)``, ``("area", name)`` or ``("", "")`` for a way's or relation's tags."""
    highway = tags.get("highway", "")
    for name, classes in LINES.items():
        if highway in classes:
            return "line", name
    if tags.get("railway") in RAIL:
        return "line", "rail"
    for name, rules in AREAS.items():
        if any(tags.get(key) in values for key, values in rules):
            return "area", name
    return "", ""


def _morton(x: int, y: int) -> int:
    z = 0
    for i in range(20):
        z |= ((x >> i) & 1) << (2 * i) | ((y >> i) & 1) << (2 * i + 1)
    return z


def _encode(parts: list[np.ndarray]) -> dict[str, list[int]]:
    """Integer polylines as one stream of differences, in an order that keeps them small.

    ``n`` gives the number of points of each part, ``d`` the differences in
    latitude and longitude from the point before, carried on from one part to
    the next; the very first is the point itself.
    """
    if not parts:
        return {"n": [], "d": []}
    lo = np.min([p.min(axis=0) for p in parts], axis=0)
    parts = sorted(parts, key=lambda p: _morton(*(int(v) for v in (p[0] - lo)[::-1])))
    flat = np.concatenate(parts)
    deltas = np.diff(flat, axis=0, prepend=np.zeros((1, 2), dtype=flat.dtype))
    return {"n": [len(p) for p in parts], "d": deltas.reshape(-1).tolist()}


def short_name(name: str) -> str:
    """A street name as maps print it: ``South Negley Avenue`` gives ``S Negley Ave``."""
    words = name.split()
    if len(words) > 1 and words[-1] in ABBREVIATIONS:
        words[-1] = ABBREVIATIONS[words[-1]]
    if len(words) > 2 and words[0] in DIRECTIONS:
        words[0] = DIRECTIONS[words[0]]
    if words and words[0] == "Boulevard":
        words[0] = "Blvd"
    return " ".join(words)


def _along(xy: F64, ll: F64, at: float) -> tuple[F64, F64]:
    """The point ``at`` metres along a line, in metres and in degrees."""
    seg = np.hypot(*np.diff(xy, axis=0).T)
    cum = np.r_[0.0, np.cumsum(seg)]
    i = int(np.clip(np.searchsorted(cum, at, side="right") - 1, 0, len(seg) - 1))
    t = 0.0 if seg[i] == 0 else float(np.clip((at - cum[i]) / seg[i], 0.0, 1.0))
    return xy[i] + t * (xy[i + 1] - xy[i]), ll[i] + t * (ll[i + 1] - ll[i])


def street_labels(ways: Iterable[tuple[str, str, F64]], frame: Frame) -> list[list[Any]]:
    """Where to print street names: ``[text, lat, lon, angle, rank]`` per label.

    Each named way long enough gets a candidate at its middle, turned to the
    way's direction there and kept upright. Of the candidates of one street,
    the longest ways' come first, and one closer than the street's spacing to
    a label already kept is dropped.
    """
    candidates = []
    for name, highway, ll in ways:
        rank = STREET_RANK.get(highway)
        if rank is None or not name:
            continue
        xy = frame.to_xy(ll[:, 0], ll[:, 1])
        length = float(np.hypot(*np.diff(xy, axis=0).T).sum())
        if length < LABEL_MIN_WAY_M:
            continue
        (mx, my), (lat, lon) = _along(xy, ll, length / 2)
        (ax, ay), _ = _along(xy, ll, max(length / 2 - 20.0, 0.0))
        (bx, by), _ = _along(xy, ll, min(length / 2 + 20.0, length))
        angle = math.degrees(math.atan2(-(by - ay), bx - ax))   # screen y points down
        if angle > 90:
            angle -= 180
        elif angle <= -90:
            angle += 180
        candidates.append((rank, -length, short_name(name), float(lat), float(lon),
                           round(angle, 1), (float(mx), float(my))))
    kept: dict[str, list[tuple[float, float]]] = {}
    out = []
    for rank, _neg, text, lat, lon, angle, p in sorted(candidates, key=lambda c: (c[0], c[1], c[2])):
        near = kept.setdefault(text, [])
        if all(math.hypot(p[0] - q[0], p[1] - q[1]) >= LABEL_SPACING_M[rank] for q in near):
            near.append(p)
            out.append([text, round(lat, 5), round(lon, 5), angle, rank])
    return out


def build(records: Sequence[dict[str, Any]], cfg: BasemapConfig) -> dict[str, Any]:
    """The page's map: line and area layers, labels, extent and data date."""
    unique: dict[tuple[str, int], dict[str, Any]] = {}
    boxes = []
    for record in records:
        boxes.append([float(v) for v in record.get("bbox", ())] or None)
        for el in record.get("elements", ()):
            if isinstance(el, dict) and isinstance(el.get("id"), int) and isinstance(el.get("type"), str):
                unique.setdefault((el["type"], el["id"]), el)
    boxes = [b for b in boxes if b and len(b) == 4]
    if not unique or not boxes:
        return {}
    south = min(b[0] for b in boxes)
    west = min(b[1] for b in boxes)
    north = max(b[2] for b in boxes)
    east = max(b[3] for b in boxes)
    frame = Frame((south + north) / 2, (west + east) / 2)

    def quantize(ll: F64) -> np.ndarray:
        q = np.round(ll * SCALE).astype(np.int64)
        same = np.r_[False, (q[1:] == q[:-1]).all(axis=1)]
        return q[~same]

    lines: dict[str, list[np.ndarray]] = {name: [] for name in ("rail", *LINES)}
    areas: dict[str, list[np.ndarray]] = {name: [] for name in AREAS}
    places = []
    named: list[tuple[str, str, F64]] = []
    for (kind, _id), el in sorted(unique.items()):
        tags = el.get("tags") or {}
        if kind == "node":
            if tags.get("place") in PLACES and tags.get("name") and "lat" in el and "lon" in el:
                rank = RANK_SUBURB if tags["place"] == "suburb" else RANK_NEIGHBOURHOOD
                places.append([str(tags["name"]), round(float(el["lat"]), 5),
                               round(float(el["lon"]), 5), 0.0, rank])
            continue
        if kind == "way" and tags.get("highway") in STREET_RANK:
            ll = _points(el.get("geometry"))
            text = tags.get("name") or tags.get("ref") or ""
            if ll is not None and text:
                named.append((str(text), tags["highway"], ll))
        shape, layer = _layer(tags)
        if not shape:
            continue
        if kind == "way":
            pieces = [_points(el.get("geometry"))]
        else:
            pieces = [_points(m.get("geometry")) for m in el.get("members") or ()
                      if m.get("type") == "way"]
        pieces = [p for p in pieces if p is not None]
        if shape == "line":
            if kind != "way":
                continue
            for ll in pieces:
                xy = frame.to_xy(ll[:, 0], ll[:, 1])
                q = quantize(ll[simplify(xy, cfg.tolerance_m)])
                if len(q) >= 2:
                    lines[layer].append(q)
            continue
        for ring in stitch_rings(pieces):
            xy = frame.to_xy(ring[:, 0], ring[:, 1])
            area = _signed_area(xy)
            if abs(area) < cfg.min_area_m2:
                continue
            if area < 0:            # one winding for all, so overlapping areas fill alike
                ring, xy = ring[::-1], xy[::-1]
            q = quantize(ring[simplify(xy, cfg.tolerance_m)])
            if len(q) >= 4:
                areas[layer].append(q)

    dates = sorted(str(r.get("osm_base", ""))[:10] for r in records if r.get("osm_base"))
    labels = sorted(places, key=lambda p: (p[4], p[0])) + street_labels(named, frame)
    return {
        "lines": {name: _encode(parts) for name, parts in lines.items() if parts},
        "areas": {name: _encode(parts) for name, parts in areas.items() if parts},
        "labels": sorted(labels, key=lambda label: label[4]),   # stable: keeps order within a rank
        "box": [south, west, north, east],
        "date": dates[-1] if dates else "",
    }
