import math
import tempfile
import unittest
from pathlib import Path

import numpy as np

import gridtown
from gps2loc.config import ConfigError, Place, build_config, default_settings, load_config, make_config
from gps2loc.places import find_place


def place(label, x, y, radius) -> Place:
    return Place(label=label, **gridtown.place(x, y, radius))


def east_of(x, y, offsets):
    """Fixes on a line running east from a spot, at the given distances from it."""
    return [(x + d, y) for d in offsets]


class Find(unittest.TestCase):
    LOT = place("westside.lot", -900, -60, 40)

    def find(self, points, windows=None, places=None, keep=None):
        points = np.asarray(points, dtype=float)
        lat, lon = gridtown.ll(points[:, 0], points[:, 1])
        keep = np.arange(len(points)) if keep is None else np.asarray(keep)
        windows = [keep] if windows is None else [np.asarray(w) for w in windows]
        return find_place(lat, lon, keep, windows, [self.LOT] if places is None else places)

    def test_staying_inside(self):
        fit = self.find(gridtown.stay(-900, -60))
        self.assertIs(fit.place, self.LOT)
        self.assertEqual(len(fit.distances), 1)
        self.assertLess(fit.distances[0], 5)
        self.assertEqual((fit.margin, fit.runner_up), (math.inf, ""))

    def test_the_distance_is_the_median(self):
        fit = self.find(east_of(-900, -60, [10, 20, 30, 100, 200]))
        self.assertAlmostEqual(fit.distances[0], 30, delta=0.1)

    def test_the_radius_is_the_limit(self):
        self.assertIsNotNone(self.find(east_of(-900, -60, [39, 39, 39])))
        self.assertIsNone(self.find(east_of(-900, -60, [41, 41, 41])))

    def test_most_fixes_outside(self):
        self.assertIsNotNone(self.find(east_of(-900, -60, [5, 5, 5, 5, 80, 80, 80])))
        self.assertIsNone(self.find(east_of(-900, -60, [5, 5, 5, 80, 80, 80, 80])))

    def test_both_ends_must_be_inside(self):
        # Most of the trace is at the place, but it ends 300 m away.
        points = east_of(-900, -60, [5] * 20 + [300] * 5)
        self.assertIsNotNone(self.find(points))                       # as one window it would fit
        self.assertIsNone(self.find(points, windows=[range(20), range(20, 25)]))
        self.assertIsNone(self.find(points[::-1], windows=[range(5), range(5, 25)]))

    def test_leaving_and_coming_back(self):
        # Both ends are at the place, most of the trace is not.
        points = east_of(-900, -60, [5] * 5 + [300] * 20 + [5] * 5)
        self.assertIsNone(self.find(points, windows=[range(5), range(25, 30)]))
        # A long stay with a short trip in between still counts.
        points = east_of(-900, -60, [5] * 20 + [300] * 5 + [5] * 20)
        fit = self.find(points, windows=[range(20), range(25, 45)])
        self.assertIs(fit.place, self.LOT)

    def test_moving_about_inside_a_large_place(self):
        yard = place("westside.yard", -900, -450, 120)
        points = gridtown.walk((-1000, -450), (-800, -450))
        half = len(points) // 2
        fit = self.find(points, windows=[range(half), range(half, len(points))], places=[yard])
        self.assertIs(fit.place, yard)
        self.assertEqual(len(fit.distances), 2)
        self.assertAlmostEqual(fit.distances[0], 52, delta=6)
        self.assertAlmostEqual(fit.distances[1], 52, delta=6)

    def test_the_nearest_place_wins(self):
        lot = place("westside.lot", -900, -60, 60)
        shed = place("westside.shed", -850, -60, 60)
        fit = self.find(east_of(-890, -60, [0, 0, 0]), places=[shed, lot])
        self.assertIs(fit.place, lot)
        self.assertAlmostEqual(fit.margin, 30, delta=0.1)             # 10 m against 40 m
        self.assertEqual(fit.runner_up, "westside.shed")
        fit = self.find(east_of(-860, -60, [0, 0, 0]), places=[shed, lot])
        self.assertIs(fit.place, shed)
        self.assertEqual(fit.runner_up, "westside.lot")

    def test_a_tie_goes_to_the_first_label(self):
        lot = place("westside.lot", -900, -60, 60)
        shed = place("westside.shed", -850, -60, 60)
        for places in ([lot, shed], [shed, lot]):
            fit = self.find(east_of(-875, -60, [0, 0, 0]), places=places)
            self.assertIs(fit.place, lot)
            self.assertAlmostEqual(fit.margin, 0, delta=0.01)

    def test_a_place_that_does_not_fit_is_no_runner_up(self):
        far = place("westside.far", -700, -60, 60)
        fit = self.find(gridtown.stay(-900, -60), places=[far, self.LOT])
        self.assertEqual((fit.place, fit.margin, fit.runner_up), (self.LOT, math.inf, ""))

    def test_unusable_fixes_are_ignored(self):
        points = east_of(-900, -60, [5, 5, 5000, 5, 5])
        points[1] = (math.nan, math.nan)
        self.assertIsNone(self.find(east_of(-900, -60, [5, 5000, 5000, 5000, 5])))
        fit = self.find(points, keep=[0, 3, 4])
        self.assertIs(fit.place, self.LOT)

    def test_nothing_to_go_on(self):
        self.assertIsNone(self.find(gridtown.stay(-900, -60), places=[]))
        self.assertIsNone(self.find(gridtown.stay(-900, -60), keep=[], windows=[]))


class Settings(unittest.TestCase):
    ENTRY = {"lat": 40.5, "lon": -80.5, "radius_m": 40}

    def build(self, places):
        data = default_settings()
        data["places"] = places
        return build_config(data).places

    def test_table(self):
        places = self.build({"b.shed": {"lat": 1, "lon": 2, "radius_m": 3.5}, "a.lot": self.ENTRY})
        self.assertEqual(places, (Place("a.lot", 40.5, -80.5, 40.0), Place("b.shed", 1.0, 2.0, 3.5)))
        self.assertIsInstance(places[0].radius_m, float)

    def test_no_table(self):
        self.assertEqual(self.build(None), ())
        self.assertEqual(self.build({}), ())
        self.assertEqual(make_config({"places": None}).places, ())

    def test_null_removes_a_place(self):
        self.assertEqual(self.build({"a.lot": self.ENTRY, "b.shed": None}),
                         (Place("a.lot", 40.5, -80.5, 40.0),))

    def test_an_override_file_adds_changes_and_removes(self):
        packaged = default_settings()["places"] or {}
        if len(packaged) < 2:
            self.skipTest("the packaged places table has fewer than two places")
        changed, removed = sorted(packaged)[:2]
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "mine.yaml"
            path.write_text(
                "places:\n"
                "  gridtown.new_spot: {lat: 40.0, lon: -80.0, radius_m: 25}\n"
                f"  {changed}: {{radius_m: 7}}\n"
                f"  {removed}:\n")
            places = {p.label: p for p in load_config(path).places}
        self.assertEqual(places["gridtown.new_spot"], Place("gridtown.new_spot", 40.0, -80.0, 25.0))
        self.assertEqual(places[changed], Place(changed, float(packaged[changed]["lat"]),
                                                float(packaged[changed]["lon"]), 7.0))
        self.assertNotIn(removed, places)
        self.assertEqual(len(places), len(packaged))

    def test_packaged_table(self):
        places = make_config().places
        self.assertEqual([p.label for p in places], sorted(p.label for p in places))
        for p in places:
            self.assertTrue(10 <= p.radius_m <= 500, p)

    def test_bad_tables(self):
        good = self.ENTRY
        cases = [
            (["a.lot"], "places must be a mapping"),
            ({"Lot": good}, "a place label is district.place"),
            ({"lot": good}, "a place label is district.place"),
            ({"a.b.c": good}, "a place label is district.place"),
            ({"a.b-c": good}, "a place label is district.place"),
            ({7: good}, "a place label is district.place"),
            ({"a.lot": [40.5, -80.5, 40]}, "places['a.lot'] must be a mapping with lat, lon, radius_m"),
            ({"a.lot": {**good, "radius": 40}}, "unknown key(s) in places['a.lot']: radius"),
            ({"a.lot": {"lat": 40.5, "lon": -80.5}}, "missing key(s) in places['a.lot']: radius_m"),
            ({"a.lot": {**good, "lat": "40.5"}}, "places['a.lot'].lat must be a number"),
            ({"a.lot": {**good, "radius_m": True}}, "places['a.lot'].radius_m must be a number"),
            ({"a.lot": {**good, "lon": math.nan}}, "places['a.lot'].lon must be a number"),
            ({"a.lot": {**good, "radius_m": math.inf}}, "places['a.lot'].radius_m must be a number"),
            ({"a.lot": {**good, "radius_m": 0}}, "places['a.lot'].radius_m must be above 0"),
            ({"a.lot": {**good, "lat": 95}}, "lat must be within -90..90"),
            ({"a.lot": {**good, "lon": 190}}, "lon within -180..180"),
        ]
        for places, message in cases:
            with self.subTest(places=places):
                with self.assertRaises(ConfigError) as caught:
                    self.build(places)
                self.assertIn(message, str(caught.exception))


if __name__ == "__main__":
    unittest.main()
