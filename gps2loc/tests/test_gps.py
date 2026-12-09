import shutil
import tempfile
import unittest
from pathlib import Path

import numpy as np

from gps2loc.gps import GpsError, clean_fixes, load_gps, thin


def track(n=12, step=7.5, dt=5.0):
    """A steady walk east: positions, times and a 5 m error for every fix."""
    xy = np.column_stack([step * np.arange(n), np.zeros(n)]).astype(float)
    return xy, dt * np.arange(n, dtype=float), np.full(n, 5.0)


class Load(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def save(self, **arrays):
        np.savez(self.dir / "gps.npz", **arrays)

    def test_reads_and_takes_the_worse_variance(self):
        cov = np.array([[9.0, 16.0, np.nan], [25.0, 4.0, np.nan], [np.nan, np.nan, np.nan]])
        self.save(lat=np.array([40.0, 40.1, 40.2]), lon=np.array([-80.0, -80.1, -80.2]),
                  ts=np.array([1.0, 2.0, 3.0]), cov=cov)
        gps = load_gps(self.dir)
        self.assertEqual(len(gps), 3)
        np.testing.assert_array_equal(gps.lat, [40.0, 40.1, 40.2])
        np.testing.assert_array_equal(gps.sigma[:2], [4.0, 5.0])
        self.assertTrue(np.isnan(gps.sigma[2]))

    def test_without_covariance_every_fix_counts_as_exact(self):
        self.save(lat=np.zeros(2), lon=np.zeros(2), ts=np.arange(2.0))
        np.testing.assert_array_equal(load_gps(self.dir).sigma, [0.0, 0.0])

    def test_problems(self):
        with self.assertRaisesRegex(GpsError, "no gps.npz"):
            load_gps(self.dir)
        self.save(lat=np.zeros(2), lon=np.zeros(2))
        with self.assertRaisesRegex(GpsError, "lacks ts"):
            load_gps(self.dir)
        self.save(lat=np.zeros(2), lon=np.zeros(3), ts=np.zeros(2))
        with self.assertRaisesRegex(GpsError, "differ in length"):
            load_gps(self.dir)
        self.save(lat=np.zeros(0), lon=np.zeros(0), ts=np.zeros(0))
        with self.assertRaisesRegex(GpsError, "empty"):
            load_gps(self.dir)
        (self.dir / "gps.npz").write_bytes(b"not an archive")
        with self.assertRaisesRegex(GpsError, "cannot read"):
            load_gps(self.dir)


class Thin(unittest.TestCase):
    def test_sparse_log_is_left_whole(self):
        ts = np.array([0.0, 0.01, 0.02, 5.0, 5.01, 10.0])
        np.testing.assert_array_equal(thin(ts, 1.0), np.arange(6))

    def test_dense_log_is_cut_to_the_rate(self):
        ts = np.arange(0.0, 100.0, 0.1)
        kept = thin(ts, 1.0)
        self.assertEqual(len(kept), 100)
        self.assertEqual(kept[0], 0)
        self.assertTrue((np.diff(ts[kept]) > 0.89).all())

    def test_tiny_logs(self):
        np.testing.assert_array_equal(thin(np.array([]), 1.0), [])
        np.testing.assert_array_equal(thin(np.array([3.0]), 1.0), [0])


class Clean(unittest.TestCase):
    def test_good_track_is_kept(self):
        xy, ts, sigma = track()
        np.testing.assert_array_equal(clean_fixes(xy, ts, sigma), np.arange(12))

    def test_large_error_and_missing_values(self):
        xy, ts, sigma = track()
        sigma[2] = 80.0
        sigma[4] = np.nan
        xy[6] = np.nan
        np.testing.assert_array_equal(clean_fixes(xy, ts, sigma), [0, 1, 3, 5, 7, 8, 9, 10, 11])
        np.testing.assert_array_equal(clean_fixes(xy, ts, sigma, sigma_max=100.0),
                                      [0, 1, 2, 3, 5, 7, 8, 9, 10, 11])

    def test_exact_repeats_of_the_previous_fix(self):
        xy, ts, sigma = track()
        xy[5] = xy[4]
        xy[6] = xy[4]
        np.testing.assert_array_equal(clean_fixes(xy, ts, sigma), [0, 1, 2, 3, 4, 7, 8, 9, 10, 11])

    def test_teleport_in_the_middle(self):
        xy, ts, sigma = track()
        xy[5] += [0.0, 3000.0]
        np.testing.assert_array_equal(clean_fixes(xy, ts, sigma), [0, 1, 2, 3, 4, 6, 7, 8, 9, 10, 11])

    def test_teleport_at_the_first_fix(self):
        xy, ts, sigma = track()
        xy[0] = [5000.0, 5000.0]
        np.testing.assert_array_equal(clean_fixes(xy, ts, sigma), np.arange(1, 12))

    def test_teleport_at_the_last_fix(self):
        xy, ts, sigma = track()
        xy[-1] = [5000.0, 5000.0]
        np.testing.assert_array_equal(clean_fixes(xy, ts, sigma), np.arange(11))

    def test_a_burst_elsewhere_loses_to_the_longer_chain(self):
        xy, ts, sigma = track(n=14)
        xy[4:8] += [2000.0, 2000.0]  # four fixes somewhere else entirely
        np.testing.assert_array_equal(clean_fixes(xy, ts, sigma), [0, 1, 2, 3, 8, 9, 10, 11, 12, 13])

    def test_nothing_usable(self):
        xy, ts, sigma = track()
        self.assertEqual(len(clean_fixes(xy, ts, np.full(12, 200.0))), 0)
        self.assertEqual(len(clean_fixes(np.empty((0, 2)), np.empty(0), np.empty(0))), 0)

    def test_one_or_two_fixes(self):
        xy, ts, sigma = track(n=2)
        np.testing.assert_array_equal(clean_fixes(xy[:1], ts[:1], sigma[:1]), [0])
        np.testing.assert_array_equal(clean_fixes(xy, ts, sigma), [0, 1])


if __name__ == "__main__":
    unittest.main()
