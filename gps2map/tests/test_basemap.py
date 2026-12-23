import re
import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np
import rig
from gps2loc import osm
from gps2loc.geo import Frame

from gps2map import basemap
from gps2map.config import load_config

CFG = load_config().basemap
BOX = (40.43, -79.96, 40.46, -79.93)


def decode(enc):
    """The page's decoder, in Python: parts of integer (lat, lon) points."""
    parts, la, lo, k = [], 0, 0, 0
    for n in enc["n"]:
        part = []
        for _ in range(n):
            la, lo, k = la + enc["d"][k], lo + enc["d"][k + 1], k + 2
            part.append((la, lo))
        parts.append(part)
    return parts


def lls(points):
    lat, lon = rig.to_deg(*np.asarray(points, dtype=float).T)
    return np.c_[lat, lon]


def geometry(points):
    return [{"lat": float(a), "lon": float(b)} for a, b in lls(points)]


def way(id, tags, points):
    return {"type": "way", "id": id, "tags": tags, "geometry": geometry(points)}


def node(id, tags, x, y):
    (lat, lon), = lls([(x, y)])
    return {"type": "node", "id": id, "lat": float(lat), "lon": float(lon), "tags": tags}


class Query(unittest.TestCase):
    def setUp(self):
        self.q = basemap.build_query(BOX, 180)

    def test_frame(self):
        self.assertTrue(self.q.startswith("[out:json][timeout:180];\n(\n"))
        self.assertTrue(self.q.endswith(");\nout geom;\n"))
        self.assertIn("(40.43000,-79.96000,40.46000,-79.93000)", self.q)

    def test_roads(self):
        m = re.search(r'way\["highway"~"\^\(([a-z_|]+)\)\$"\]', self.q)
        roads = set(m.group(1).split("|"))
        self.assertIn("residential", roads)
        self.assertIn("cycleway", roads)
        self.assertNotIn("service", roads)      # asked for apart, without driveways
        self.assertNotIn("footway", roads)      # asked for apart, without sidewalks
        self.assertIn('["service"!~"^(driveway|drive-through)$"]', self.q)
        self.assertIn('["footway"!~"^(sidewalk|crossing|access_aisle)$"]', self.q)

    def test_areas_and_places(self):
        self.assertIn('way["natural"="water"]', self.q)
        self.assertNotIn('relation["natural"="water"]', self.q)     # rivers run for miles
        self.assertIn('relation["leisure"~"^(', self.q)
        self.assertIn('node["place"~"^(neighbourhood|quarter|suburb)$"]["name"]', self.q)

    def test_need_box(self):
        box = basemap.need_box(np.array([40.4431, 40.4452]), np.array([-79.9450, -79.9401]), CFG)
        self.assertEqual(box, (40.43, -79.96, 40.46, -79.93))


class CacheAndDownload(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.cache = basemap.Cache(self.tmp / "cache")
        self.calls = []

    def fetcher(self, query, cfg, log):
        self.calls.append(query)
        self.assertTrue(cfg.user_agent.startswith("gps2map/"))
        return {"elements": [node(len(self.calls), {"place": "suburb", "name": "X"}, 0, 0)],
                "osm3s": {"timestamp_osm_base": "2026-12-21T10:00:00Z"}}, "stub"

    def ensure(self, needs, **kw):
        return basemap.ensure(needs, CFG, self.cache, fetcher=kw.pop("fetcher", self.fetcher), **kw)

    def test_cache_round_trip(self):
        path = self.cache.save(BOX, {"elements": [1, 2]}, "stub")
        self.assertEqual(path.name, "map_v1_40.4300_-79.9600_40.4600_-79.9300.json")
        (self.tmp / "cache" / "notes.txt").write_text("not a map")
        self.assertEqual(self.cache.boxes(), {BOX: path})
        self.assertEqual(self.cache.load(path)["elements"], [1, 2])
        path.write_text("{")
        with self.assertRaises(osm.OsmError):
            self.cache.load(path)

    def test_offline_downloads_nothing(self):
        records, problems = self.ensure([BOX], offline=True)
        self.assertEqual((records, self.calls), ([], []))
        self.assertIn("--offline", problems[0])

    def test_downloads_once(self):
        records, problems = self.ensure([BOX])
        self.assertEqual((len(records), problems, len(self.calls)), (1, [], 1))
        self.assertEqual(records[0]["osm_base"], "2026-12-21T10:00:00Z")
        records, _ = self.ensure([BOX])
        self.assertEqual((len(records), len(self.calls)), (1, 1))
        self.ensure([BOX], refresh=True)
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(len(self.cache.boxes()), 1)

    def test_a_grown_box_replaces_the_old_one(self):
        small = (40.43, -79.96, 40.44, -79.95)
        self.ensure([small])
        self.ensure([small, (40.44, -79.96, 40.45, -79.95)])
        boxes = list(self.cache.boxes())
        self.assertEqual(len(boxes), 1)
        self.assertTrue(osm.contains(boxes[0], small))

    def test_rejected_query_stops(self):
        def rejected(query, cfg, log):
            self.calls.append(query)
            raise osm.QueryRejected("HTTP 400")
        far = (41.43, -78.96, 41.46, -78.93)
        records, problems = self.ensure([BOX, far], fetcher=rejected)
        self.assertEqual((records, problems, len(self.calls)), ([], ["HTTP 400"], 1))

    def test_other_errors_go_on(self):
        def failing(query, cfg, log):
            self.calls.append(query)
            raise osm.OsmError("timed out")
        far = (41.43, -78.96, 41.46, -78.93)
        _, problems = self.ensure([BOX, far], fetcher=failing)
        self.assertEqual((problems, len(self.calls)), (["timed out", "timed out"], 2))


class Shapes(unittest.TestCase):
    def test_simplify(self):
        line = np.c_[np.arange(10.0), np.r_[0, 0.1, -0.1, 0, 0.2, 0, 0, 0.1, 0, 0]]
        self.assertEqual(np.flatnonzero(basemap.simplify(line, 1.0)).tolist(), [0, 9])
        corner = np.array([[0.0, 0], [5, 0], [10, 0], [10, 5], [10, 10]])
        self.assertEqual(np.flatnonzero(basemap.simplify(corner, 1.0)).tolist(), [0, 2, 4])
        self.assertEqual(basemap.simplify(np.empty((0, 2)), 1.0).tolist(), [])

    def test_encode_round_trip(self):
        parts = [np.array([[4044400, -7994500], [4044410, -7994490]]),
                 np.array([[4040000, -7990000], [4040001, -7990002], [4040005, -7990001]]),
                 np.array([[4044401, -7994499], [4044402, -7994400]])]
        enc = basemap._encode(parts)
        self.assertEqual(sum(enc["n"]) * 2, len(enc["d"]))
        self.assertEqual(sorted(decode(enc)), sorted([list(map(tuple, p.tolist())) for p in parts]))
        self.assertEqual(basemap._encode([]), {"n": [], "d": []})

    def test_short_name(self):
        self.assertEqual(basemap.short_name("South Negley Avenue"), "S Negley Ave")
        self.assertEqual(basemap.short_name("North Avenue"), "North Ave")
        self.assertEqual(basemap.short_name("Boulevard of the Allies"), "Blvd of the Allies")
        self.assertEqual(basemap.short_name("Fifth Avenue"), "Fifth Ave")
        self.assertEqual(basemap.short_name("Avenue"), "Avenue")


class Labels(unittest.TestCase):
    frame = Frame(rig.LAT0, rig.LON0)

    def labels(self, *ways):
        return basemap.street_labels([(name, kind, lls(points)) for name, kind, points in ways],
                                     self.frame)

    def test_angles_and_ranks(self):
        out = self.labels(("Forbes Avenue", "primary", [(-500, 0), (500, 0)]),
                          ("Craig Street", "residential", [(0, -100), (0, 100)]))
        self.assertEqual([(t, a, r) for t, _la, _lo, a, r in out],
                         [("Forbes Ave", 0.0, basemap.RANK_MAJOR), ("Craig St", 90.0, basemap.RANK_MINOR)])
        (lat, lon), = lls([(0, 0)])
        self.assertAlmostEqual(out[0][1], lat, places=4)
        self.assertAlmostEqual(out[0][2], lon, places=4)

    def test_upright(self):
        out = self.labels(("Up Street", "tertiary", [(0, 0), (100, 100)]),
                          ("Down Street", "tertiary", [(200, 100), (300, 0)]),
                          ("Back Street", "tertiary", [(500, 500), (300, 300)]))
        angles = {t: a for t, _la, _lo, a, _r in out}
        self.assertEqual(angles, {"Up St": -45.0, "Down St": 45.0, "Back St": -45.0})

    def test_left_out(self):
        out = self.labels(("Short Street", "residential", [(0, 0), (30, 0)]),
                          ("", "residential", [(0, 0), (300, 0)]),
                          ("Lot Road", "service", [(0, 0), (300, 0)]))
        self.assertEqual(out, [])

    def test_spacing(self):
        near = self.labels(("Craig Street", "residential", [(0, 0), (0, 100)]),
                           ("Craig Street", "residential", [(0, 100), (0, 300)]))
        self.assertEqual(len(near), 1)
        far = self.labels(("Craig Street", "residential", [(0, 0), (0, 100)]),
                          ("Craig Street", "residential", [(0, 900), (0, 1000)]))
        self.assertEqual(len(far), 2)


class Build(unittest.TestCase):
    def setUp(self):
        square = [(0, 0), (100, 0), (100, 100), (0, 100), (0, 0)]        # anticlockwise
        self.elements = [
            way(1, {"highway": "residential", "name": "Craig Street"}, [(0, -150), (0, 150)]),
            way(2, {"highway": "primary", "name": "Forbes Avenue"}, [(-500, 100), (500, 100)]),
            way(3, {"leisure": "park"}, square[::-1]),                        # clockwise
            way(4, {"amenity": "parking"}, [(0, 0), (10, 0), (10, 10), (0, 0)]),   # too small
            way(5, {"railway": "rail"}, [(-500, -200), (500, -200)]),
            way(6, {"building": "yes"}, square),                              # not drawn
            node(7, {"place": "neighbourhood", "name": "Oakland"}, 50, 50),
            node(8, {"place": "suburb", "name": "East End"}, 300, 300),
            {"type": "relation", "id": 9, "tags": {"amenity": "university"}, "members": [
                {"type": "way", "role": "outer", "geometry": geometry([(200, 0), (400, 0), (400, 200)])},
                {"type": "way", "role": "outer", "geometry": geometry([(200, 0), (200, 200), (400, 200)])},
            ]},
        ]
        self.records = [{"bbox": list(BOX), "osm_base": "2026-12-21T10:00:00Z", "elements": self.elements},
                        {"bbox": list(BOX), "osm_base": "2026-11-02T10:00:00Z", "elements": self.elements[:2]}]
        self.out = basemap.build(self.records, CFG)

    def test_layers(self):
        self.assertEqual(set(self.out["lines"]), {"minor", "major", "rail"})
        self.assertEqual(set(self.out["areas"]), {"green", "campus"})
        minor = decode(self.out["lines"]["minor"])            # the second copy is dropped
        want = [tuple(int(v) for v in np.round(p * basemap.SCALE)) for p in lls([(0, -150), (0, 150)])]
        self.assertEqual(minor, [want])

    def test_one_winding(self):
        def signed(ring):
            r = np.asarray(ring, dtype=float)
            return np.sign(np.dot(r[:-1, 1], r[1:, 0]) - np.dot(r[1:, 1], r[:-1, 0]))
        rings = decode(self.out["areas"]["green"]) + decode(self.out["areas"]["campus"])
        self.assertEqual(len(rings), 2)
        self.assertEqual(len({signed(r) for r in rings}), 1)

    def test_labels(self):
        self.assertEqual([(text, rank) for text, _la, _lo, _a, rank in self.out["labels"]],
                         [("East End", 0), ("Forbes Ave", 1), ("Oakland", 2), ("Craig St", 4)])

    def test_box_and_date(self):
        self.assertEqual(self.out["box"], list(BOX))
        self.assertEqual(self.out["date"], "2026-12-21")

    def test_nothing(self):
        self.assertEqual(basemap.build([], CFG), {})
        self.assertEqual(basemap.build([{"bbox": list(BOX), "elements": []}], CFG), {})


if __name__ == "__main__":
    unittest.main()
