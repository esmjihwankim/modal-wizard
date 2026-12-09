import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np

import gridtown
from gps2loc.locate import locate
from gps2loc.osm import Cache, OsmError


class LocateTest(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.cache = Cache(self.tmp / "cache")
        self.fetcher = gridtown.Fetcher()
        self.cfg = gridtown.config()
        self.count = 0

    def trace(self, points=None, **kwargs) -> Path:
        self.count += 1
        return gridtown.write_trace(self.tmp / f"trace{self.count:02d}", points, **kwargs)

    def locate(self, traces, **kwargs):
        kwargs.setdefault("fetcher", self.fetcher)
        return locate(traces, self.cfg, cache=self.cache, **kwargs)

    def one(self, points=None, **kwargs):
        return self.locate([self.trace(points, **kwargs)])[0]


class Labels(LocateTest):
    def test_along_one_street(self):
        r = self.one(gridtown.noisy(gridtown.walk((-1000, 300), (-700, 300))))
        self.assertEqual((r.label, r.flags), ("westside.elm", ()))
        self.assertEqual((r.start.name, r.end.name), ("Elm Street", "Elm Street"))
        self.assertEqual((r.good, r.total), (41, 41))
        self.assertEqual(r.map_date, "2026-01-02")
        self.assertLess(r.start.distance, 5)

    def test_turning_onto_another_street(self):
        r = self.one(gridtown.noisy(gridtown.walk((-700, 0), (-400, 0), (-400, 300))))
        self.assertEqual((r.label, r.flags), ("westside.main-oak", ()))
        self.assertEqual((r.start.name, r.end.name), ("Main Street", "North Oak Avenue"))

    def test_crossing_into_another_district_on_the_same_street(self):
        r = self.one(gridtown.noisy(gridtown.walk((-300, 0), (300, 0))))
        self.assertEqual((r.label, r.flags), ("westside.main-eastside.main", ()))

    def test_other_district_and_other_street(self):
        r = self.one(gridtown.noisy(gridtown.walk((-400, 100), (-400, 300), (300, 300))))
        self.assertEqual(r.label, "westside.oak-eastside.elm")

    def test_staying_put(self):
        r = self.one(gridtown.stay(-900, 300))
        self.assertEqual((r.label, r.flags), ("westside.elm", ()))
        self.assertIsNone(r.end)
        self.assertEqual(r.start.fixes, 20)

    def test_bike_lane_beside_the_street(self):
        r = self.one(gridtown.walk((-1000, -5), (-800, -5)))
        self.assertEqual(r.label, "westside.main")

    def test_cycleway_of_its_own(self):
        r = self.one(gridtown.stay(-800, 500))
        self.assertEqual((r.label, r.flags), ("westside.river", ()))

    def test_district_by_name_alias_and_city(self):
        self.assertEqual(self.one(gridtown.stay(1000, -500)).label, "eastside_south.works")
        self.assertEqual(self.one(gridtown.stay(100, 300)).label, "eastside.elm")
        self.assertEqual(self.one(gridtown.stay(2000, 0)).label, "gridtown.far")


class Campus(LocateTest):
    def test_campus_road(self):
        r = self.one(gridtown.stay(700, 160))
        self.assertEqual((r.label, r.flags), ("gu.campus", ()))

    def test_main_road_through_the_campus(self):
        r = self.one(gridtown.noisy(gridtown.walk((600, 0), (800, 0))))
        self.assertEqual((r.label, r.flags), ("eastside.main", ()))

    def test_just_outside_the_outline(self):
        r = self.one(gridtown.stay(470, 150))
        self.assertEqual((r.label, r.flags), ("gu.campus", ("offstreet",)))
        r = self.one(gridtown.stay(420, 150))
        self.assertEqual((r.label, r.flags), ("eastside.campus", ("offstreet",)))

    def test_leaving_the_campus(self):
        r = self.one(gridtown.noisy(gridtown.walk((700, 150), (880, 150), (880, 300), (1100, 300))))
        self.assertEqual(r.label, "gu.campus-eastside.elm")


class Flags(LocateTest):
    def test_lot_beside_a_street(self):
        r = self.one(gridtown.stay(-900, -60))
        self.assertEqual((r.label, r.flags), ("westside.main", ("offstreet",)))
        self.assertAlmostEqual(r.start.distance, 60, delta=3)

    def test_standing_on_the_motorway(self):
        r = self.one(gridtown.stay(-800, -200))
        self.assertEqual((r.label, r.flags), ("westside.main", ("offstreet",)))

    def test_no_street_in_reach(self):
        r = self.one(gridtown.stay(-800, -480))
        self.assertEqual((r.label, r.flags), ("", ("nomap",)))
        self.assertIn("no named street within 250 m", r.detail)
        self.assertEqual((r.start, r.end, r.good), (None, None, 20))

    def test_no_district_outline(self):
        r = self.one(gridtown.stay(3000, 0))
        self.assertEqual((r.label, r.flags), ("", ("nomap",)))
        self.assertIn("district", r.detail)

    def test_between_two_streets(self):
        r = self.one(gridtown.walk((-1000, 320), (-900, 320)))
        self.assertIn(r.label, ("westside.elm", "westside.ash"))
        self.assertEqual(r.flags, ("ambig",))
        self.assertEqual({r.start.street, r.start.runner_up}, {"elm", "ash"})

    def test_straddling_two_districts(self):
        points = [(x, 300.0) for x in (-21, -15, -9, -3, 3, 9, 15, 21)]
        r = self.one(points)
        self.assertEqual(r.flags, ("border",))
        self.assertEqual(r.start.share, 0.5)

    def test_no_gps_log(self):
        r = self.one(gps=False)
        self.assertEqual((r.label, r.flags, r.detail), ("", ("nogps",), "no gps.npz"))
        self.assertEqual((r.good, r.total), (0, 0))

    def test_no_fix_good_enough(self):
        r = self.one(gridtown.stay(-900, 300), sigma=200.0)
        self.assertEqual((r.label, r.flags), ("", ("nogps",)))
        self.assertEqual((r.good, r.total), (0, 20))
        self.assertIn("60 m", r.detail)

    def test_poor_fixes_are_used_but_flagged(self):
        r = self.one(gridtown.stay(-900, 300), sigma=45.0)
        self.assertEqual((r.label, r.flags), ("westside.elm", ("lowgps",)))
        r = self.one(gridtown.stay(-900, 300), sigma=25.0)       # usable, but poor on the whole
        self.assertEqual((r.label, r.flags), ("westside.elm", ("lowgps",)))

    def test_two_fixes(self):
        r = self.one([(-900, 300), (-890, 300)])
        self.assertEqual((r.label, r.flags, r.good), ("westside.elm", ("lowgps",), 2))

    def test_gps_starting_late(self):
        points = gridtown.noisy(gridtown.walk((-1000, 300), (-700, 300)))
        sigma = np.where(np.arange(len(points)) < 10, 200.0, 4.0)   # 50 s without a usable fix
        r = self.one(points, sigma=sigma)
        self.assertEqual((r.label, r.flags), ("westside.elm", ("gap",)))
        self.assertEqual((r.good, r.total), (31, 41))

    def test_teleport_is_dropped(self):
        points = gridtown.noisy(gridtown.walk((-1000, 300), (-700, 300)))
        points[20] += [0.0, 3000.0]
        r = self.one(points)
        self.assertEqual((r.label, r.flags), ("westside.elm", ()))
        self.assertEqual((r.good, r.total), (40, 41))

    def test_repeated_fixes_are_dropped(self):
        points = np.repeat(gridtown.walk((-1000, 300), (-700, 300)), 3, axis=0)
        r = self.one(points)
        self.assertEqual((r.label, r.good, r.total), ("westside.elm", 41, 123))


class Places(LocateTest):
    """A lot 60 m south of Main Street is in the places table."""

    def setUp(self):
        super().setUp()
        self.cfg = gridtown.config(places={"westside.lot": gridtown.place(-900, -60, 40)})

    def test_staying_at_a_place(self):
        r = self.one(gridtown.stay(-900, -60))
        self.assertEqual((r.label, r.flags), ("westside.lot", ()))          # not offstreet
        self.assertIsNone(r.end)
        s = r.start
        self.assertEqual((s.kind, s.district, s.street, s.name), ("place", "westside", "lot", "westside.lot"))
        self.assertEqual((s.radius, s.fixes, s.share, s.runner_up), (40.0, 20, 1.0, ""))
        self.assertLess(s.distance, 5)
        self.assertEqual(r.map_date, "")
        self.assertEqual(self.fetcher.queries, [])                           # no map was needed

    def test_streets_have_no_radius(self):
        r = self.one(gridtown.stay(-900, 300))
        self.assertEqual((r.label, r.start.kind, r.start.radius), ("westside.elm", "street", 0.0))

    def test_outside_the_radius(self):
        r = self.one(gridtown.stay(-900, -110))                              # 50 m from the point
        self.assertEqual((r.label, r.flags, r.start.kind), ("westside.main", ("offstreet",), "street"))

    def test_gps_flags_stay(self):
        r = self.one(gridtown.stay(-900, -60), sigma=45.0)
        self.assertEqual((r.label, r.flags), ("westside.lot", ("lowgps",)))
        points = gridtown.stay(-900, -60, n=40)
        sigma = np.where(np.arange(40) < 10, 200.0, 4.0)
        r = self.one(points, sigma=sigma)
        self.assertEqual((r.label, r.flags, r.good), ("westside.lot", ("gap",), 30))

    def test_a_ride_from_a_place_keeps_its_streets(self):
        ride = gridtown.walk((-900, -60), (-900, 0), (-400, 0), (-400, 300))
        r = self.one(gridtown.noisy(ride))
        self.assertEqual(r.label, "westside.main-oak")
        self.assertEqual((r.start.kind, r.end.kind), ("street", "street"))

    def test_a_long_stay_before_riding_off(self):
        # Most fixes are at the place and so is the start, but the trace ends elsewhere.
        ride = gridtown.walk((-900, -60), (-900, 0), (-400, 0), (-400, 300))
        points = np.vstack([gridtown.stay(-900, -60, n=200), gridtown.noisy(ride)])
        r = self.one(points)
        self.assertEqual(r.label, "westside.main-oak")
        self.assertIn("offstreet", r.flags)

    def test_leaving_and_coming_back(self):
        out = gridtown.walk((-900, -60), (-900, 0), (-500, 0))
        points = np.vstack([gridtown.stay(-900, -60, n=12), gridtown.noisy(out),
                            gridtown.noisy(out[::-1], seed=1), gridtown.stay(-900, -60, n=12, seed=2)])
        r = self.one(points)
        self.assertEqual((r.label, r.start.kind, r.end.kind), ("westside.main", "street", "street"))
        # With a long enough stay at either end the trace did, on the whole, stay there.
        points = np.vstack([gridtown.stay(-900, -60, n=150), gridtown.noisy(out),
                            gridtown.noisy(out[::-1], seed=1), gridtown.stay(-900, -60, n=150, seed=2)])
        r = self.one(points)
        self.assertEqual((r.label, r.start.kind, r.end.kind), ("westside.lot", "place", "place"))

    def test_moving_about_inside_a_large_place(self):
        self.cfg = gridtown.config(places={"westside.yard": gridtown.place(-900, -450, 120)})
        r = self.one(gridtown.noisy(gridtown.walk((-1000, -450), (-800, -450))))
        self.assertEqual((r.label, r.flags), ("westside.yard", ()))
        self.assertEqual((r.start.kind, r.end.kind), ("place", "place"))
        self.assertLess(r.start.lon, r.end.lon)                              # it moved east
        self.assertAlmostEqual(r.start.distance, 52, delta=8)

    def test_two_places_side_by_side(self):
        self.cfg = gridtown.config(places={"westside.lot": gridtown.place(-900, -60, 60),
                                           "westside.shed": gridtown.place(-850, -60, 60)})
        r = self.one(gridtown.stay(-892, -60, spread=1.0))
        self.assertEqual((r.label, r.flags, r.start.runner_up), ("westside.lot", (), "westside.shed"))
        self.assertAlmostEqual(r.start.margin, 34, delta=3)
        r = self.one(gridtown.stay(-858, -60, spread=1.0))
        self.assertEqual((r.label, r.flags, r.start.runner_up), ("westside.shed", (), "westside.lot"))
        r = self.one(gridtown.stay(-878, -60, spread=1.0))                   # 22 m against 28 m
        self.assertEqual((r.label, r.flags), ("westside.lot", ("ambig",)))
        self.cfg = gridtown.config(places={"westside.lot": gridtown.place(-900, -60, 60),
                                           "westside.shed": gridtown.place(-850, -60, 60)},
                                   flags={"ambig_place_m": 3})
        self.assertEqual(self.locate([self.tmp / "trace03"])[0].flags, ())

    def test_a_place_needs_no_map(self):
        self.cfg = gridtown.config(places={"westside.lot": gridtown.place(-900, -60, 40),
                                           "nowhere.spot": gridtown.place(3000, 0, 40)})
        traces = [self.trace(gridtown.stay(-900, -60)), self.trace(gridtown.stay(3000, 0)),
                  self.trace(gridtown.stay(-900, 300))]
        results = self.locate(traces, offline=True)
        self.assertEqual([(r.label, r.flags) for r in results],
                         [("westside.lot", ()), ("nowhere.spot", ()), ("", ("nomap",))])
        results = self.locate(traces)                # the map is fetched for the street trace only
        self.assertEqual([r.label for r in results], ["westside.lot", "nowhere.spot", "westside.elm"])
        self.assertEqual([r.map_date for r in results], ["", "", "2026-01-02"])
        self.assertEqual(len(self.fetcher.queries), 1)

    def test_no_usable_fix(self):
        r = self.one(gridtown.stay(-900, -60), sigma=200.0)
        self.assertEqual((r.label, r.flags), ("", ("nogps",)))


class Maps(LocateTest):
    def test_one_download_for_all_traces(self):
        traces = [
            self.trace(gridtown.stay(-900, 300)),
            self.trace(gps=False),
            self.trace(gridtown.stay(2000, 0)),
            self.trace(gridtown.noisy(gridtown.walk((-300, 0), (300, 0)))),
        ]
        results = self.locate(traces)
        self.assertEqual([r.trace for r in results], traces)
        self.assertEqual([r.label for r in results],
                         ["westside.elm", "", "gridtown.far", "westside.main-eastside.main"])
        self.assertEqual(len(self.fetcher.queries), 1)
        self.assertEqual(len(self.cache.regions()), 1)

        again = self.locate(traces)
        self.assertEqual(again, results)
        self.assertEqual(len(self.fetcher.queries), 1)

    def test_offline_matches_online(self):
        trace = self.trace(gridtown.stay(-900, 300))
        online = self.locate([trace])
        offline = self.locate([trace], offline=True, fetcher=gridtown.Fetcher(OsmError("no network")))
        self.assertEqual(offline, online)

    def test_offline_without_a_map(self):
        r = self.locate([self.trace(gridtown.stay(-900, 300))], offline=True)[0]
        self.assertEqual((r.label, r.flags, r.detail), ("", ("nomap",), "no map data for this area"))
        self.assertEqual(self.fetcher.queries, [])

    def test_failed_download(self):
        logged = []
        r = self.locate([self.trace(gridtown.stay(-900, 300))], log=logged.append,
                        fetcher=gridtown.Fetcher(OsmError("every server is down")))[0]
        self.assertEqual((r.label, r.flags), ("", ("nomap",)))
        self.assertIn("every server is down", logged)

    def test_damaged_cache_file(self):
        trace = self.trace(gridtown.stay(-900, 300))
        self.locate([trace])
        (region,) = self.cache.regions()
        region.path.write_text("{ damaged")
        logged = []
        r = self.locate([trace], log=logged.append)[0]
        self.assertEqual(r.flags, ("nomap",))
        self.assertTrue(any("--refresh" in line for line in logged))
        r = self.locate([trace], refresh=True)[0]
        self.assertEqual(r.label, "westside.elm")

    def test_no_traces(self):
        self.assertEqual(self.locate([]), [])
        self.assertEqual(self.fetcher.queries, [])

    def test_settings_change_the_outcome(self):
        trace = self.trace(gridtown.stay(-900, -60))
        self.cfg = gridtown.config(flags={"offstreet_m": 100})
        self.assertEqual(self.locate([trace])[0].flags, ())
        self.cfg = gridtown.config(match={"search_radius_m": 50})
        self.assertEqual(self.locate([trace])[0].flags, ("nomap",))
        self.cfg = gridtown.config(names={"street_aliases": {"Main Street": "high"}})
        self.assertEqual(self.locate([trace])[0].label, "westside.high")


if __name__ == "__main__":
    unittest.main()
