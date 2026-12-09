"""Gridtown: a made-up town in Overpass reply form, plus helpers to fake traces.

Positions are metres east (x) and north (y) of the town centre::

       y
     500   River Trail (cycleway) ................................
     340   Ash Street ............................................
     300   Elm Street ............................................
     150                               | Campus Drive (service) |
      60   Mill Alley (service, x < -500)                         campus:
      50                               | Quad Walk (footway)    |   x 500..900
       0   Main Street (primary) ......|........................|.  y -100..250
      -5   Main Street Bikelane Eastbound (cycleway) .............
    -200   Skyway (motorway) ......................................
    -400   Depot Road (service, access=private, x < 0)
    -500                                     Works Lane (access=no, foot ok)

           x = -400  North Oak Avenue        x = 2000  Far Road
                                             x = 3000  Lost Road

Districts: Westside (x < 0), Eastside North (x > 0, y > -250), Eastside South
(x > 0, y < -250); the city, Gridtown, reaches x = 2500; nothing beyond.
"""

from __future__ import annotations

import math
from pathlib import Path

import numpy as np

from gps2loc.config import Config, default_settings, make_config
from gps2loc.geo import METRES_PER_DEG_LAT
from gps2loc.osm import Network, parse

LAT0, LON0 = 40.0, -80.0
OSM_BASE = "2026-01-02T03:04:05Z"

META = """\
meta:
  user: ''
  location: '{location}'
  type: ''
  motion: ''
  notes: ''
  discard: false
  duration: 31.160640001296997
  rig: WiseLAB Rig
stats:
  radar: {{frames: 10}}
"""


def ll(x, y):
    """Metres east / north of the centre to latitude / longitude."""
    lat = LAT0 + np.asarray(y, dtype=float) / METRES_PER_DEG_LAT
    lon = LON0 + np.asarray(x, dtype=float) / (METRES_PER_DEG_LAT * math.cos(math.radians(LAT0)))
    return lat, lon


def config(**overrides) -> Config:
    """The default settings, adapted to Gridtown.

    The packaged places table describes real spots, so it is emptied here;
    ``places=...`` then gives exactly the places a test wants.
    """
    places = dict.fromkeys(default_settings()["places"] or {})   # None removes a place
    places.update(overrides.pop("places", None) or {})
    settings = {
        "district": {
            "aliases": {"Eastside North": "eastside"},
            "campuses": [{"name": "Grid University", "buffer_m": 50,
                          "label": "eastside", "internal_label": "gu"}],
        },
        "places": places,
    }
    settings.update(overrides)
    return make_config(settings)


def place(x, y, radius) -> dict:
    """A places-table entry for a spot given in Gridtown metres."""
    lat, lon = ll(x, y)
    return {"lat": float(lat), "lon": float(lon), "radius_m": radius}


def _geometry(points):
    return [{"lat": float(lat), "lon": float(lon)} for lat, lon in (ll(x, y) for x, y in points)]


def _way(ident, points, **tags):
    return {"type": "way", "id": ident, "tags": tags, "geometry": _geometry(points)}


def _line(x0, y0, x1, y1, step=200.0):
    """A straight line with a node about every ``step`` metres."""
    n = max(int(round(math.hypot(x1 - x0, y1 - y0) / step)), 1)
    return [(x0 + (x1 - x0) * k / n, y0 + (y1 - y0) * k / n) for k in range(n + 1)]


def _relation(ident, parts, **tags):
    members = [{"type": "way", "ref": 5000 + ident * 10 + i, "role": role, "geometry": _geometry(p)}
               for i, (role, p) in enumerate(parts)]
    members.append({"type": "node", "ref": 1, "role": "label", "lat": LAT0, "lon": LON0})
    return {"type": "relation", "id": ident, "tags": tags, "members": members}


def _district(ident, name, level, x0, y0, x1, y1):
    # The outline comes as two pieces that run in opposite directions, the way
    # boundary relations do on the real map.
    lower = [(x0, y0), (x1, y0), (x1, y1)]
    upper = [(x0, y0), (x0, y1), (x1, y1)]
    return _relation(ident, [("outer", lower), ("outer", upper)],
                     boundary="administrative", admin_level=str(level), name=name)


CAMPUS = (500.0, -100.0, 900.0, 250.0)  # x0, y0, x1, y1


def elements() -> list[dict]:
    cx0, cy0, cx1, cy1 = CAMPUS
    ring = [(cx0, cy0), (cx1, cy0), (cx1, cy1), (cx0, cy1), (cx0, cy0)]
    return [
        _way(101, _line(-1200, 0, 1200, 0), highway="primary", name="Main Street"),
        _way(102, _line(-1200, 300, 1200, 300), highway="residential", name="Elm Street"),
        _way(103, _line(-1200, 340, 1200, 340), highway="residential", name="Ash Street"),
        _way(104, _line(-400, -600, -400, 600), highway="residential", name="North Oak Avenue"),
        _way(105, _line(-1200, -5, 1200, -5), highway="cycleway",
             name="Main Street Bikelane Eastbound"),
        _way(106, _line(-1200, 60, -500, 60), highway="service", name="Mill Alley"),
        _way(107, _line(-1200, -200, 1200, -200), highway="motorway", name="Skyway"),
        _way(108, _line(-1200, -400, 0, -400), highway="service", access="private",
             name="Depot Road"),
        _way(109, _line(800, -500, 1200, -500), highway="service", access="no",
             foot="permissive", bicycle="yes", name="Works Lane"),
        _way(110, _line(-1200, 500, 1200, 500), highway="cycleway", name="River Trail"),
        _way(111, _line(520, 150, 880, 150), highway="service", name="Campus Drive"),
        _way(112, _line(520, 50, 880, 50), highway="footway", name="Quad Walk"),
        _way(113, _line(2000, -300, 2000, 300), highway="residential", name="Far Road"),
        _way(114, _line(3000, -300, 3000, 300), highway="residential", name="Lost Road"),
        _way(115, _line(-1200, -700, 1200, -700), highway="residential"),  # no name
        _district(201, "Westside", 10, -1500, -800, 0, 800),
        _district(202, "Eastside North", 10, 0, -250, 1500, 800),
        _district(203, "Eastside South", 10, 0, -800, 1500, -250),
        _district(204, "Gridtown", 8, -1500, -800, 2500, 800),
        # The campus outline is on the map twice, as a way and as a relation.
        _way(301, ring, amenity="university", name="Grid University"),
        _relation(302, [("outer", ring[:3]), ("outer", ring[2:])],
                  type="multipolygon", amenity="university", name="Grid University"),
    ]


def reply() -> dict:
    """What an Overpass server would answer for Gridtown."""
    return {"version": 0.6, "generator": "gridtown",
            "osm3s": {"timestamp_osm_base": OSM_BASE}, "elements": elements()}


BOX = (39.96, -80.05, 40.04, -79.94)  # south, west, north, east: all of Gridtown and more


def record(extra=()) -> dict:
    """Gridtown as a cached region file would hold it, plus any ``extra`` elements."""
    return {"format": 1, "bbox": list(BOX), "levels": [8, 9, 10], "osm_base": OSM_BASE,
            "elements": elements() + list(extra)}


def network(cfg: Config | None = None, extra=()) -> Network:
    return parse(record(extra), cfg or config())


def district(ident, name, level, x0, y0, x1, y1) -> dict:
    """An extra administrative area, for tests that need one."""
    return _district(ident, name, level, x0, y0, x1, y1)


def xy(net: Network, points):
    """Gridtown metres to positions in the network's own frame."""
    points = np.asarray(points, dtype=float).reshape(-1, 2)
    return net.frame.to_xy(*ll(points[:, 0], points[:, 1]))


class Fetcher:
    """Stands in for ``gps2loc.osm.fetch``; remembers the queries it was given."""

    def __init__(self, fail: Exception | None = None) -> None:
        self.queries: list[str] = []
        self.fail = fail

    def __call__(self, query, cfg, *, log=None):
        self.queries.append(query)
        if self.fail is not None:
            raise self.fail
        return reply(), "https://example.test/api/interpreter"


def walk(*corners, step=7.5):
    """Points about every ``step`` metres along the polyline through ``corners``."""
    points = [np.asarray(corners[0], dtype=float)]
    for a, b in zip(corners, corners[1:]):
        a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
        n = max(int(round(float(np.hypot(*(b - a))) / step)), 1)
        points.extend(a + (b - a) * k / n for k in range(1, n + 1))
    return np.array(points)


def stay(x, y, n=20, spread=2.0, seed=0):
    """``n`` fixes scattered around one spot."""
    return np.array([x, y]) + np.random.default_rng(seed).normal(0.0, spread, (n, 2))


def noisy(points, spread=1.5, seed=0):
    return np.asarray(points) + np.random.default_rng(seed).normal(0.0, spread, np.shape(points))


def write_trace(folder: Path, points=None, *, location="", dt=5.0, sigma=4.0, gps=True) -> Path:
    """Create a trace folder with a ``meta.yaml`` and, by default, a ``gps.npz``.

    ``sigma`` is the reported 1-sigma error in metres, one value or one per fix.
    """
    folder.mkdir(parents=True)
    with open(folder / "meta.yaml", "w", encoding="utf-8", newline="") as fh:
        fh.write(META.format(location=location))
    np.savez(folder / "imu_zed.npz", ts=np.zeros(1))
    if gps:
        points = np.asarray(points, dtype=float)
        n = len(points)
        lat, lon = ll(points[:, 0], points[:, 1])
        var = np.broadcast_to(np.asarray(sigma, dtype=float) ** 2, (n,))
        cov = np.column_stack([var, var, np.full(n, np.nan)])
        np.savez(folder / "gps.npz", lat=lat, lon=lon, alt=np.zeros(n), cov=cov,
                 fix=np.ones(n, dtype=np.int8), ts=1.7e9 + dt * np.arange(n))
    return folder
