import unittest

import numpy as np

import gridtown
from gps2loc.match import end_windows, pick_street


def reference_pick(xy, seg_a, seg_b, seg_street, seg_penalty, search_radius=250.0):
    """The one-pass formulation the matcher was first checked with on real traces."""
    lo, hi = xy.min(0) - search_radius, xy.max(0) + search_radius
    near = np.flatnonzero((np.maximum(seg_a, seg_b) >= lo).all(1)
                          & (np.minimum(seg_a, seg_b) <= hi).all(1))
    a, b, street = seg_a[near], seg_b[near], seg_street[near]
    ab = b - a
    t = ((xy[:, None] - a[None]) * ab[None]).sum(-1)
    t = np.clip(t / np.maximum((ab ** 2).sum(-1), 1e-12), 0.0, 1.0)
    d = np.linalg.norm(xy[:, None] - (a[None] + t[..., None] * ab[None]), axis=-1)
    cost = d + seg_penalty[near][None]
    first = np.flatnonzero(np.r_[True, street[1:] != street[:-1]])
    total = np.minimum.reduceat(cost, first, axis=1).sum(0)
    order = np.argsort(total, kind="stable")
    k = int(order[0])
    stop = first[k + 1] if k + 1 < len(first) else len(street)
    j = cost[:, first[k]:stop].argmin(1) + first[k]
    return (int(street[first[k]]), float(np.median(d[np.arange(len(xy)), j])),
            float(total[order[1]] - total[k]) / len(xy), int(street[first[order[1]]]), near[j])


class EndWindows(unittest.TestCase):
    def test_a_walk_has_two_ends(self):
        xy = np.column_stack([7.5 * np.arange(41), np.zeros(41)])  # 300 m
        self.assertEqual(end_windows(xy), (14, 27, False))

    def test_staying_put_is_one_window(self):
        xy = np.random.default_rng(0).normal(0, 5, (50, 2))
        self.assertEqual(end_windows(xy), (50, 0, True))

    def test_a_short_walk_is_one_window(self):
        xy = np.column_stack([7.5 * np.arange(20), np.zeros(20)])  # 142 m: the ends overlap
        self.assertEqual(end_windows(xy), (20, 0, True))

    def test_each_end_gets_at_least_three_fixes(self):
        xy = np.column_stack([200.0 * np.arange(8), np.zeros(8)])
        self.assertEqual(end_windows(xy), (3, 5, False))
        self.assertEqual(end_windows(xy[:3]), (3, 0, True))

    def test_one_fix(self):
        self.assertEqual(end_windows(np.zeros((1, 2))), (1, 0, True))

    def test_radius(self):
        xy = np.column_stack([7.5 * np.arange(41), np.zeros(41)])
        self.assertEqual(end_windows(xy, radius=30.0), (5, 36, False))


class PickStreet(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.net = gridtown.network()

    def pick(self, points):
        net = self.net
        return pick_street(gridtown.xy(net, points), net.seg_a, net.seg_b, net.seg_street,
                           net.seg_penalty)

    def street(self, points):
        pick = self.pick(points)
        return None if pick is None else self.net.streets[pick.street]

    def test_on_a_street(self):
        pick = self.pick(gridtown.walk((-1000, 300), (-900, 300)))
        self.assertEqual(self.net.streets[pick.street], "elm")
        self.assertLess(pick.distance, 0.01)
        self.assertAlmostEqual(pick.margin, 40.0, delta=0.1)          # Ash Street, 40 m on
        self.assertEqual(self.net.streets[pick.runner_up], "ash")
        names = {self.net.ways[i].name for i in self.net.seg_way[pick.seg]}
        self.assertEqual(names, {"Elm Street"})

    def test_bike_lane_mapped_beside_the_street_is_ignored(self):
        pick = self.pick(gridtown.walk((-1000, -5), (-900, -5)))
        self.assertEqual(self.net.streets[pick.street], "main")
        self.assertAlmostEqual(pick.distance, 5.0, delta=0.01)
        self.assertNotIn("main_street_bikelane_eastbound", self.net.streets)

    def test_alley_wins_only_when_clearly_closer(self):
        self.assertEqual(self.street(gridtown.walk((-1000, 60), (-900, 60))), "mill")
        self.assertEqual(self.street(gridtown.walk((-1000, 20), (-900, 20))), "main")  # 20 vs 40+15

    def test_path_and_footway_carry_larger_penalties(self):
        self.assertEqual(self.street([(-800, 500)]), "river")
        self.assertEqual(self.street([(-800, 425)]), "ash")     # trail 75+30, street 85
        self.assertEqual(self.street([(700, 50)]), "quad")      # walk 0+45, Main 50
        self.assertEqual(self.street([(700, 40)]), "main")      # walk 10+45, Main 40

    def test_motorway_never_wins(self):
        self.assertNotIn("skyway", self.net.streets)
        pick = self.pick([(-800, -200)])                        # standing on it
        self.assertEqual(self.net.streets[pick.street], "main")
        self.assertAlmostEqual(pick.distance, 200.0, delta=0.1)

    def test_closed_road_never_wins_but_a_walkable_one_does(self):
        self.assertNotIn("depot", self.net.streets)
        self.assertEqual(self.street([(-450, -400)]), "oak")
        self.assertEqual(self.street([(1000, -500)]), "works")  # access=no, foot=permissive

    def test_nothing_nearby(self):
        self.assertIsNone(self.pick([(-800, -480)]))

    def test_search_radius_is_a_distance_not_a_box(self):
        # Main and Elm both end 266 m away, inside the 250 m box around the fix.
        self.assertIsNone(self.pick([(1420, 150)]))
        self.assertEqual(self.street([(1390, 160)]), "elm")     # Elm's end is 236 m away

    def test_the_group_decides_not_the_single_fix(self):
        # Walking along Main across the Oak junction: one fix sits right on Oak.
        self.assertEqual(self.street(gridtown.walk((-450, 0), (-350, 0), step=10)), "main")

    def test_between_two_parallel_streets(self):
        pick = self.pick(gridtown.walk((-1000, 320), (-900, 320)))
        self.assertLess(pick.margin, 0.01)
        self.assertEqual({self.net.streets[pick.street], self.net.streets[pick.runner_up]},
                         {"elm", "ash"})

    def test_only_one_street_in_reach(self):
        seg_a, seg_b = np.array([[0.0, 0.0]]), np.array([[100.0, 0.0]])
        pick = pick_street(np.array([[50.0, 10.0]]), seg_a, seg_b,
                           np.zeros(1, dtype=np.intp), np.zeros(1))
        self.assertEqual((pick.street, pick.runner_up), (0, -1))
        self.assertEqual(pick.margin, float("inf"))
        self.assertAlmostEqual(pick.distance, 10.0)

    def test_no_fixes_or_no_segments(self):
        net = self.net
        self.assertIsNone(pick_street(np.empty((0, 2)), net.seg_a, net.seg_b, net.seg_street,
                                      net.seg_penalty))
        self.assertIsNone(pick_street(np.zeros((3, 2)), np.empty((0, 2)), np.empty((0, 2)),
                                      np.empty(0, dtype=np.intp), np.empty(0)))

    def test_same_answer_as_the_one_pass_formulation(self):
        for seed in range(6):
            with self.subTest(seed=seed):
                rng = np.random.default_rng(seed)
                seg_a = rng.uniform(0, 1000, (300, 2))
                seg_b = seg_a + rng.uniform(-80, 80, (300, 2))
                seg_street = np.sort(rng.integers(0, 25, 300)).astype(np.intp)
                seg_penalty = rng.choice([0.0, 15.0, 30.0, 45.0], 25)[seg_street]
                xy = rng.uniform(300, 700, (700, 2))             # more fixes than one block
                pick = pick_street(xy, seg_a, seg_b, seg_street, seg_penalty)
                street, distance, margin, runner, seg = reference_pick(
                    xy, seg_a, seg_b, seg_street, seg_penalty)
                self.assertEqual((pick.street, pick.runner_up), (street, runner))
                self.assertAlmostEqual(pick.distance, distance, 9)
                self.assertAlmostEqual(pick.margin, margin, 6)
                np.testing.assert_array_equal(pick.seg, seg)


if __name__ == "__main__":
    unittest.main()
