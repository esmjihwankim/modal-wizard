import math
import unittest

import numpy as np

from gps2loc.geo import (
    METRES_PER_DEG_LAT,
    Area,
    Frame,
    closest_on_segments,
    in_ring,
    segment_distance,
    stitch_rings,
)


def square(x0, y0, x1, y1):
    return np.array([(x0, y0), (x1, y0), (x1, y1), (x0, y1), (x0, y0)], dtype=float)


def brute_distance(p, a, b):
    """Point-to-segment distance the slow, obvious way."""
    ab = b - a
    length2 = float(ab @ ab)
    t = 0.0 if length2 == 0 else min(max(float((p - a) @ ab) / length2, 0.0), 1.0)
    return float(np.hypot(*(p - (a + t * ab))))


class FrameTest(unittest.TestCase):
    def test_metres(self):
        frame = Frame(40.0, -80.0)
        np.testing.assert_allclose(frame.to_xy(40.0, -80.0), [0.0, 0.0])
        np.testing.assert_allclose(frame.to_xy(40.001, -80.0), [0.0, METRES_PER_DEG_LAT / 1000])
        east = frame.to_xy(40.0, -79.999)
        self.assertAlmostEqual(east[0], METRES_PER_DEG_LAT / 1000 * math.cos(math.radians(40)), 6)
        self.assertEqual(east[1], 0.0)

    def test_shapes(self):
        frame = Frame(40.0, -80.0)
        self.assertEqual(frame.to_xy(np.zeros(5), np.zeros(5)).shape, (5, 2))


class Distance(unittest.TestCase):
    def test_matches_brute_force(self):
        rng = np.random.default_rng(1)
        p = rng.uniform(-100, 100, (40, 2))
        a = rng.uniform(-100, 100, (25, 2))
        b = rng.uniform(-100, 100, (25, 2))
        b[3] = a[3]  # a zero-length segment
        d = segment_distance(p, a, b)
        self.assertEqual(d.shape, (40, 25))
        for i in range(len(p)):
            for j in range(len(a)):
                self.assertAlmostEqual(d[i, j], brute_distance(p[i], a[j], b[j]), 9)

    def test_closest_point_clamps_to_the_ends(self):
        a = np.array([[0.0, 0.0]] * 3)
        b = np.array([[10.0, 0.0]] * 3)
        p = np.array([[-5.0, 2.0], [4.0, 3.0], [20.0, -1.0]])
        np.testing.assert_allclose(closest_on_segments(p, a, b), [[0, 0], [4, 0], [10, 0]])


class Rings(unittest.TestCase):
    def test_in_ring(self):
        ring = square(0, 0, 10, 10)
        pts = np.array([[5, 5], [-1, 5], [5, 11], [9.9, 0.1], [10.1, 5]], dtype=float)
        np.testing.assert_array_equal(in_ring(pts, ring), [True, False, False, True, False])

    def test_stitches_pieces_in_any_order_and_direction(self):
        ring = square(0, 0, 10, 10)
        pieces = [ring[2:4], ring[:3][::-1], ring[3:]]
        (joined,) = stitch_rings(pieces)
        self.assertTrue((joined[0] == joined[-1]).all())
        self.assertEqual(len(joined), 5)
        np.testing.assert_array_equal(in_ring(np.array([[5.0, 5.0], [15.0, 5.0]]), joined),
                                      [True, False])

    def test_keeps_closed_pieces_and_drops_open_ones(self):
        closed = square(0, 0, 10, 10)
        open_piece = np.array([[20.0, 0.0], [30.0, 0.0], [30.0, 10.0]])
        rings = stitch_rings([open_piece, closed, np.array([[1.0, 1.0]])])
        self.assertEqual(len(rings), 1)
        np.testing.assert_array_equal(rings[0], closed)

    def test_two_separate_rings(self):
        a, b = square(0, 0, 10, 10), square(20, 0, 30, 10)
        rings = stitch_rings([a[:3], b[:3], a[2:], b[2:]])
        self.assertEqual(len(rings), 2)


class AreaTest(unittest.TestCase):
    def test_hole(self):
        area = Area(1, "ring road", 10, (square(0, 0, 30, 30), square(10, 10, 20, 20)))
        pts = np.array([[5, 5], [15, 15], [25, 25], [40, 5]], dtype=float)
        np.testing.assert_array_equal(area.contains(pts), [True, False, True, False])

    def test_two_islands(self):
        area = Area(1, "isles", 10, (square(0, 0, 10, 10), square(20, 0, 30, 10)))
        pts = np.array([[5, 5], [15, 5], [25, 5]], dtype=float)
        np.testing.assert_array_equal(area.contains(pts), [True, False, True])

    def test_outline_mapped_twice_needs_two_areas(self):
        # The same ring twice in one area cancels out under the even-odd rule.
        # That is why each map element becomes its own Area.
        ring = square(0, 0, 10, 10)
        p = np.array([[5.0, 5.0]])
        self.assertFalse(Area(1, "u", 0, (ring, ring)).contains(p)[0])
        twice = (Area(1, "u", 0, (ring,)), Area(2, "u", 0, (ring.copy(),)))
        self.assertTrue(any(a.contains(p)[0] for a in twice))

    def test_distance_to_outline(self):
        area = Area(1, "sq", 10, (square(0, 0, 10, 10),))
        pts = np.array([[5, 5], [5, -7], [13, 14], [5, 9]], dtype=float)
        np.testing.assert_allclose(area.distance(pts), [5, 7, 5, 1])


if __name__ == "__main__":
    unittest.main()
