import dataclasses
import shutil
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

import numpy as np
import rig
from gps2loc.config import Place
from gps2loc.config import load_config as load_loc_config

from gps2map.collect import collect, kept, path_length, read_trace, started_at
from gps2map.config import load_config

CFG = load_config()
LOT = rig.to_deg(500.0, 500.0)
LOC = dataclasses.replace(load_loc_config(),
                          places=(Place("test.lot", float(LOT[0]), float(LOT[1]), 40.0),))


class Helpers(unittest.TestCase):
    def test_started_at(self):
        self.assertEqual(started_at("2026-12-08-15-06-33"), datetime(2026, 12, 8, 15, 6, 33))
        self.assertEqual(started_at("run_2026-12-08_15-06-33"), datetime(2026, 12, 8, 15, 6, 33))
        self.assertIsNone(started_at("2026-13-40-15-06-33"))
        self.assertIsNone(started_at("calibration"))

    def test_path_length_ignores_jitter(self):
        jitter = np.asarray(rig.stay(0, 0, n=50, wobble_m=4.0))
        self.assertEqual(path_length(jitter, 10.0), 0.0)

    def test_path_length_of_a_line(self):
        line = np.c_[np.arange(0.0, 101.0), np.zeros(101)]
        self.assertAlmostEqual(path_length(line, 10.0), 100.0)
        self.assertEqual(path_length(line[:1], 10.0), 0.0)


class Traces(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def trace(self, folder, name, **kw):
        return read_trace(rig.write_trace(self.tmp / folder / name, **kw), CFG, LOC)

    def test_walk_is_a_line(self):
        t = self.trace("uwb-forward", "2026-12-08-15-06-33", type="walk", motion="forward",
                       duration=210.0, log=rig.gps(rig.walk((0, 0), (300, 0))),
                       location="test.street")
        self.assertEqual((t.folder, t.name, t.left_out, t.problem),
                         ("uwb-forward", "2026-12-08-15-06-33", "", ""))
        self.assertEqual(t.started, datetime(2026, 12, 8, 15, 6, 33))
        self.assertEqual(t.setup.key, ("forward", "walk"))
        self.assertEqual((t.shape, t.position_from, t.cut), ("line", "gps", False))
        self.assertEqual(t.fixes, t.logged)
        self.assertAlmostEqual(t.distance_m, 300.0, delta=15.0)
        self.assertGreater(t.extent_m, 100.0)
        self.assertEqual(t.duration, 210.0)
        self.assertEqual(t.meta["location"], "test.street")

    def test_standing_still_is_a_point(self):
        t = self.trace("uwb-side", "2026-10-19-13-35-38", type="parking", motion="walk-right",
                       log=rig.gps(rig.stay(100, 100)))
        self.assertEqual(t.shape, "point")
        self.assertEqual(t.distance_m, 0.0)
        self.assertLessEqual(t.extent_m, CFG.draw.stay_m)
        lat, lon = rig.to_deg(100, 100)
        self.assertAlmostEqual(t.point[0], float(lat), places=4)
        self.assertAlmostEqual(t.point[1], float(lon), places=4)

    def test_static_is_a_point_without_distance(self):
        t = self.trace("uwb-static", "2026-12-18-10-00-00", motion="static",
                       log=rig.gps(rig.walk((0, 0), (200, 0))))
        self.assertEqual((t.setup.key, t.shape, t.distance_m), (("", "static"), "point", 0.0))

    def test_path_cut_to_the_recording(self):
        t = self.trace("uwb-forward", "2026-12-07-15-35-11", type="bike", motion="forward",
                       duration=100.0, log=rig.gps(rig.walk((0, 0), (1000, 0), speed=5.0)))
        self.assertTrue(t.cut)
        self.assertEqual(t.logged, 41)
        self.assertEqual(t.gps_span, 200.0)
        self.assertEqual(t.fixes, 21)              # 0 .. 100 s, and the slack takes no more
        self.assertEqual(t.duration, 100.0)

    def test_no_duration(self):
        t = self.trace("uwb-forward", "2026-12-07-16-00-00", type="walk", duration=None,
                       log=rig.gps(rig.walk((0, 0), (100, 0))))
        self.assertEqual(t.duration, t.gps_span)
        self.assertIn("meta.yaml gives no duration", t.problem)

    def test_no_gps_drawn_at_its_place(self):
        t = self.trace("uwb-side", "2026-10-19-14-00-00", location="test.lot")
        self.assertEqual((t.shape, t.position_from), ("point", "place"))
        self.assertEqual(t.point, (float(LOT[0]), float(LOT[1])))

    def test_useless_gps_drawn_at_its_place(self):
        t = self.trace("uwb-side", "2026-10-19-14-01-00", location="test.lot",
                       log=rig.gps(rig.stay(0, 0), sigma_m=100.0))
        self.assertEqual((t.shape, t.position_from, t.fixes), ("point", "place", 0))
        self.assertEqual(t.problem, "no usable GPS fix")

    def test_not_drawn(self):
        t = self.trace("uwb-side", "2026-10-19-14-02-00", location="somewhere.else")
        self.assertEqual((t.shape, t.point, t.left_out), ("", None, ""))

    def test_left_out_traces_are_not_read_further(self):
        t = self.trace("uwb-calibration", "2026-10-01-10-00-00", duration=30.0,
                       log=rig.gps(rig.walk((0, 0), (100, 0))))
        self.assertEqual((t.left_out, t.fixes, t.shape), ("in uwb-calibration", 0, ""))
        self.assertEqual(t.duration, 30.0)

    def test_broken_meta(self):
        path = rig.write_trace(self.tmp / "x" / "2026-10-01-11-00-00")
        (path / "meta.yaml").write_text("meta: [\n")
        t = read_trace(path, CFG, LOC)
        self.assertTrue(t.left_out.startswith("cannot read meta.yaml"))
        (path / "meta.yaml").write_text("other: 1\n")
        self.assertEqual(read_trace(path, CFG, LOC).left_out, "meta.yaml has no 'meta' block")

    def test_start_from_gps_without_a_dated_name(self):
        t = self.trace("misc", "run-a", log=rig.gps(rig.walk((0, 0), (100, 0))))
        self.assertEqual(t.started, datetime.fromtimestamp(rig.T0))


class Collect(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        self.root = self.tmp / "data"
        walk = rig.gps(rig.walk((0, 0), (200, 0)))
        rig.write_trace(self.root / "uwb-side" / "2026-10-20-09-00-00", motion="bike-right", log=walk)
        rig.write_trace(self.root / "uwb-forward" / "2026-10-13-01-14-00", type="walk", log=walk)
        rig.write_trace(self.root / "uwb-calibration" / "2026-10-01-10-00-00", log=walk)
        rig.write_trace(self.root / ".hidden" / "2026-10-02-10-00-00", log=walk)
        old = self.root / "uwb-old" / "2026-09-01-10-00-00"      # no meta.yaml: not a trace
        old.mkdir(parents=True)
        np.savez(old / "gps.npz", **walk)

    def test_finds_and_sorts(self):
        traces = collect([self.root], CFG, loc_cfg=LOC)
        self.assertEqual([t.name for t in traces],
                         ["2026-10-01-10-00-00", "2026-10-13-01-14-00", "2026-10-20-09-00-00"])
        self.assertEqual([t.name for t in kept(traces)], ["2026-10-13-01-14-00", "2026-10-20-09-00-00"])

    def test_reports_progress(self):
        seen = []
        collect([self.root], CFG, loc_cfg=LOC, progress=lambda done, total: seen.append((done, total)))
        self.assertEqual(seen, [(1, 3), (2, 3), (3, 3)])

    def test_reads_only(self):
        before = rig.snapshot(self.root)
        collect([self.root], CFG, loc_cfg=LOC)
        self.assertEqual(rig.snapshot(self.root), before)


if __name__ == "__main__":
    unittest.main()
