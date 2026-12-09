import gzip
import json
import shutil
import tempfile
import unittest
import urllib.error
from pathlib import Path

import numpy as np

import gridtown
from gps2loc import osm
from gps2loc.config import make_config

GOOD = json.dumps(gridtown.reply()).encode()
HTML = b"<html><body><h1>504 Gateway Time-out</h1></body></html>"


class Reply:
    """What ``urlopen`` returns, as far as ``fetch`` uses it."""

    def __init__(self, body, compress=False):
        self.body = gzip.compress(body) if compress else body
        self.headers = {"Content-Encoding": "gzip"} if compress else {}

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class Opener:
    """Answers each call with the next scripted outcome and records the request."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append((request, timeout))
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, int):
            raise urllib.error.HTTPError(request.full_url, outcome, "error", None, None)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class Query(unittest.TestCase):
    def test_text(self):
        query = osm.build_query((40.42, -79.98, 40.47, -79.9), [10, 9, 8], 180)
        self.assertTrue(query.startswith("[out:json][timeout:180];"))
        self.assertIn('way["highway"]["name"](40.42000,-79.98000,40.47000,-79.90000);', query)
        self.assertIn('["admin_level"~"^(8|9|10)$"](40.42000,-79.98000,40.47000,-79.90000);', query)
        self.assertIn('relation["amenity"="university"]["name"]', query)
        self.assertIn("is_in(40.44500,-79.94000)->.enc;", query)
        self.assertEqual(query.count("out geom;"), 2)


class Validate(unittest.TestCase):
    def test_good_reply(self):
        self.assertEqual(len(osm.validate(GOOD)["elements"]), len(gridtown.elements()))

    def test_rejects_what_overloaded_servers_send(self):
        bad = {
            "not JSON": HTML,
            "no list of elements": b'{"version": 0.6}',
            "gave up": json.dumps({"elements": [], "remark": "runtime error: Query timed out"}).encode(),
            "no streets": b'{"elements": []}',
        }
        bad["no streets "] = json.dumps({"elements": [gridtown.elements()[-1]]}).encode()
        bad["no list of elements "] = b"[1, 2]"
        for message, body in bad.items():
            with self.subTest(body=body[:30]):
                with self.assertRaisesRegex(osm.OsmError, message.strip()):
                    osm.validate(body)


class Fetch(unittest.TestCase):
    def setUp(self):
        self.cfg = make_config().osm
        self.slept = []
        self.logged = []

    def fetch(self, opener):
        return osm.fetch("QUERY", self.cfg, opener=opener, sleep=self.slept.append,
                         log=self.logged.append)

    def test_moves_on_to_the_next_server(self):
        opener = Opener(Reply(HTML), 502, Reply(GOOD, compress=True))
        reply, endpoint = self.fetch(opener)
        self.assertEqual(len(reply["elements"]), len(gridtown.elements()))
        self.assertEqual(endpoint, self.cfg.endpoints[2])
        self.assertEqual([r.full_url for r, _ in opener.requests], list(self.cfg.endpoints))
        self.assertEqual(self.slept, [])
        self.assertEqual(len(self.logged), 2)

    def test_request(self):
        opener = Opener(Reply(GOOD))
        self.fetch(opener)
        request, timeout = opener.requests[0]
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.data, b"data=QUERY")
        self.assertEqual(request.get_header("User-agent"), "gps2loc/0.1")
        self.assertGreater(timeout, self.cfg.timeout_s)

    def test_gives_up_after_every_round(self):
        tries = len(self.cfg.endpoints) * self.cfg.rounds
        opener = Opener(*[TimeoutError("timed out"), 429, Reply(b'{"elements": []}')] * self.cfg.rounds)
        with self.assertRaisesRegex(osm.OsmError, "download failed.*HTTP 429"):
            self.fetch(opener)
        self.assertEqual(len(opener.requests), tries)
        self.assertEqual(self.slept, list(self.cfg.backoff_s))

    def test_succeeds_on_a_later_round(self):
        opener = Opener(503, urllib.error.URLError("no route"), 504, Reply(GOOD))
        _, endpoint = self.fetch(opener)
        self.assertEqual(endpoint, self.cfg.endpoints[0])
        self.assertEqual(self.slept, [self.cfg.backoff_s[0]])

    def test_a_rejected_query_is_not_retried(self):
        opener = Opener(400)
        with self.assertRaises(osm.QueryRejected):
            self.fetch(opener)
        self.assertEqual(len(opener.requests), 1)

    def test_broken_compression_counts_as_a_failure(self):
        broken = Reply(GOOD)
        broken.headers = {"Content-Encoding": "gzip"}
        _, endpoint = self.fetch(Opener(broken, Reply(GOOD)))
        self.assertEqual(endpoint, self.cfg.endpoints[1])


class Boxes(unittest.TestCase):
    def test_snap_grows_outward(self):
        self.assertEqual(osm.snap_bbox(40.4326, -79.9620, 40.4596, -79.9172, 0.01),
                         (40.43, -79.97, 40.46, -79.91))
        self.assertEqual(osm.snap_bbox(40.43, -79.97, 40.46, -79.91, 0.01),
                         (40.43, -79.97, 40.46, -79.91))

    def test_need_box_pads_then_snaps(self):
        cfg = make_config()
        lat, lon = np.array([40.4441, 40.4449]), np.array([-79.955, -79.953])
        self.assertEqual(osm.need_box(lat, lon, cfg), (40.43, -79.97, 40.46, -79.94))

    def test_need_box_always_reaches_the_search_radius(self):
        cfg = make_config({"osm": {"margin_deg": 0.0, "grid_deg": 0.0001}})
        south, west, north, east = osm.need_box(np.array([40.0]), np.array([-80.0]), cfg)
        self.assertGreaterEqual((40.0 - south) * 111_195, 250)
        self.assertGreaterEqual((east + 80.0) * 85_180, 250)

    def test_relations(self):
        a, b = (0.0, 0.0, 1.0, 1.0), (0.2, 0.2, 0.8, 0.8)
        self.assertTrue(osm.contains(a, b))
        self.assertTrue(osm.contains(a, a))
        self.assertFalse(osm.contains(b, a))
        self.assertEqual(osm.union(b, (0.5, 0.5, 2.0, 3.0)), (0.2, 0.2, 2.0, 3.0))
        self.assertAlmostEqual(osm.area((0.0, 0.0, 0.5, 0.2)), 0.1)

    def test_plan_groups_nearby_needs(self):
        a, b = (40.43, -79.97, 40.46, -79.94), (40.44, -79.95, 40.47, -79.92)
        far = (41.43, -79.97, 41.46, -79.94)
        self.assertEqual(osm.plan_fetches([a, b, a], [], 0.02), [(40.43, -79.97, 40.47, -79.92)])
        self.assertEqual(osm.plan_fetches([far, a], [], 0.02), [a, far])

    def test_plan_folds_in_a_cached_region_when_it_fits(self):
        old, new = (40.43, -79.97, 40.46, -79.94), (40.47, -79.93, 40.49, -79.91)
        self.assertEqual(osm.plan_fetches([new], [old], 0.02), [(40.43, -79.97, 40.49, -79.91)])
        far = (41.47, -79.93, 41.49, -79.91)
        self.assertEqual(osm.plan_fetches([far], [old], 0.02), [far])


class CacheTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.cache = osm.Cache(self.dir / "regions")
        self.cfg = make_config()
        self.need = (40.43, -79.97, 40.46, -79.94)

    def test_round_trip(self):
        self.assertEqual(self.cache.regions(), [])
        region = self.cache.save(gridtown.BOX, [10, 9, 8], gridtown.reply(), "https://x.test/api")
        self.assertEqual(region.path.name, "osm_39.9600_-80.0500_40.0400_-79.9400_a8-9-10.json")
        self.assertEqual(self.cache.regions(), [region])
        self.assertEqual((region.box, region.levels), (gridtown.BOX, frozenset({8, 9, 10})))
        record = self.cache.load(region)
        self.assertEqual(record["osm_base"], gridtown.OSM_BASE)
        self.assertEqual(record["endpoint"], "https://x.test/api")
        self.assertEqual(len(record["elements"]), len(gridtown.elements()))
        self.assertEqual([p.name for p in self.cache.root.iterdir()], [region.path.name])
        self.cache.remove(region)
        self.assertEqual(self.cache.regions(), [])

    def test_ignores_other_files_and_reports_damaged_ones(self):
        region = self.cache.save(gridtown.BOX, [8], gridtown.reply(), "x")
        (self.cache.root / "notes.txt").write_text("hello")
        self.assertEqual(self.cache.regions(), [region])
        region.path.write_text("{ not json")
        with self.assertRaises(osm.OsmError):
            self.cache.load(region)
        region.path.write_text('{"format": 99, "elements": [], "bbox": [0, 0, 1, 1]}')
        with self.assertRaises(osm.OsmError):
            self.cache.load(region)

    def test_default_location_follows_xdg(self):
        import os
        from unittest import mock
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.dir)}):
            self.assertEqual(osm.Cache().root, self.dir / "gps2loc" / "regions")
        with mock.patch.dict(os.environ, {"XDG_CACHE_HOME": "relative/path"}):
            self.assertEqual(osm.Cache().root, Path.home() / ".cache" / "gps2loc" / "regions")

    def ensure(self, needs, fetcher, **kwargs):
        cfg = kwargs.pop("cfg", self.cfg)
        return osm.ensure_regions(needs, cfg, self.cache, fetcher=fetcher, **kwargs)

    def test_downloads_once(self):
        fetcher = gridtown.Fetcher()
        regions, problems = self.ensure([self.need], fetcher)
        self.assertEqual(([r.box for r in regions], problems), ([self.need], []))
        self.assertIn("(40.43000,-79.97000,40.46000,-79.94000)", fetcher.queries[0])
        inner = (40.44, -79.96, 40.45, -79.95)
        regions, _ = self.ensure([inner, self.need], fetcher)
        self.assertEqual(len(fetcher.queries), 1)
        self.assertEqual([r.box for r in regions], [self.need])

    def test_offline_never_downloads(self):
        fetcher = gridtown.Fetcher()
        self.assertEqual(self.ensure([self.need], fetcher, offline=True), ([], []))
        self.assertEqual(fetcher.queries, [])

    def test_refresh_downloads_again_and_replaces(self):
        fetcher = gridtown.Fetcher()
        self.ensure([self.need], fetcher)
        self.ensure([self.need], fetcher, refresh=True)
        self.assertEqual(len(fetcher.queries), 2)
        self.assertEqual(len(self.cache.regions()), 1)

    def test_grows_the_cached_region(self):
        fetcher = gridtown.Fetcher()
        self.ensure([self.need], fetcher)
        regions, _ = self.ensure([(40.47, -79.93, 40.49, -79.91)], fetcher)
        grown = (40.43, -79.97, 40.49, -79.91)
        self.assertEqual([r.box for r in regions], [grown])
        self.assertEqual([r.box for r in self.cache.regions()], [grown])   # the old file is gone

    def test_another_city_gets_its_own_region(self):
        fetcher = gridtown.Fetcher()
        self.ensure([self.need], fetcher)
        regions, _ = self.ensure([(41.43, -79.97, 41.46, -79.94)], fetcher)
        self.assertEqual(len(regions), 2)
        self.assertEqual(len(self.cache.regions()), 2)

    def test_more_admin_levels_need_a_new_download(self):
        fetcher = gridtown.Fetcher()
        self.ensure([self.need], fetcher)
        wider = make_config({"district": {"levels": [10, 9, 8, 6]}})
        regions, _ = self.ensure([self.need], fetcher, cfg=wider)
        self.assertEqual(len(fetcher.queries), 2)
        self.assertIn("^(6|8|9|10)$", fetcher.queries[1])
        self.assertEqual([r.levels for r in self.cache.regions()], [frozenset({6, 8, 9, 10})])
        self.ensure([self.need], fetcher)                 # fewer levels: the wider file serves
        self.assertEqual(len(fetcher.queries), 2)

    def test_failed_download_is_reported(self):
        fetcher = gridtown.Fetcher(fail=osm.OsmError("boom"))
        self.assertEqual(self.ensure([self.need], fetcher), ([], ["boom"]))
        self.assertEqual(self.cache.regions(), [])

    def test_rejected_query_stops_further_downloads(self):
        fetcher = gridtown.Fetcher(fail=osm.QueryRejected("bad query"))
        _, problems = self.ensure([self.need, (41.43, -79.97, 41.46, -79.94)], fetcher)
        self.assertEqual((len(fetcher.queries), problems), (1, ["bad query"]))


class Parse(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = gridtown.config()
        cls.net = gridtown.network(cls.cfg)

    def test_streets(self):
        self.assertEqual(self.net.streets, ("ash", "campus", "elm", "far", "lost", "main", "mill",
                                            "oak", "quad", "river", "works"))
        self.assertEqual(len(self.net.ways), 11)

    def test_segments_are_grouped_by_street(self):
        net = self.net
        n = len(net.seg_a)
        self.assertEqual({len(a) for a in (net.seg_b, net.seg_street, net.seg_way, net.seg_penalty)},
                         {n})
        self.assertTrue((np.diff(net.seg_street) >= 0).all())
        main = net.seg_street == net.streets.index("main")
        self.assertEqual(int(main.sum()), 12)                       # 2400 m in 200 m pieces
        np.testing.assert_allclose(np.linalg.norm(net.seg_b[main] - net.seg_a[main], axis=1), 200,
                                   rtol=1e-6)

    def test_penalties_and_main_roads(self):
        net = self.net
        penalty = {net.ways[w].name: p for w, p in zip(net.seg_way, net.seg_penalty)}
        self.assertEqual((penalty["Main Street"], penalty["Mill Alley"], penalty["River Trail"],
                          penalty["Quad Walk"]), (0, 15, 30, 45))
        arterial = {w.name for w, flag in zip(net.ways, net.way_arterial) if flag}
        self.assertEqual(arterial, {"Main Street"})

    def test_a_tier_set_to_null_is_never_matched(self):
        cfg = make_config({"match": {"penalties_m": {"minor": None, "foot": None}}})
        self.assertEqual(gridtown.network(cfg).streets,
                         ("ash", "elm", "far", "lost", "main", "oak", "river"))
        cfg = make_config({"match": {"penalties_m": None}})
        self.assertEqual(gridtown.network(cfg).streets, ())

    def test_repeated_elements_count_once(self):
        doubled = gridtown.network(self.cfg, gridtown.elements())
        self.assertEqual(len(doubled.seg_a), len(self.net.seg_a))
        self.assertEqual(len(doubled.areas), len(self.net.areas))

    def test_areas_most_local_first(self):
        self.assertEqual([(a.name, a.level) for a in self.net.areas],
                         [("Westside", 10), ("Eastside North", 10), ("Eastside South", 10),
                          ("Gridtown", 8)])
        self.assertTrue(all(len(a.rings) == 1 for a in self.net.areas))

    def test_campus_keeps_both_outlines(self):
        (campus,) = self.net.campuses
        self.assertEqual(campus.rule.internal_label, "gu")
        self.assertEqual([a.id for a in campus.outlines], [302, 301])
        point = gridtown.xy(self.net, [(700, 100)])
        self.assertTrue(all(a.contains(point)[0] for a in campus.outlines))

    def test_empty_map(self):
        net = osm.parse({"bbox": list(gridtown.BOX), "elements": []}, self.cfg)
        self.assertEqual((net.seg_a.shape, net.streets, net.areas), ((0, 2), (), ()))

    def test_date(self):
        self.assertEqual(self.net.osm_base, gridtown.OSM_BASE)


if __name__ == "__main__":
    unittest.main()
