import unittest

import gridtown
from gps2loc.district import UNKNOWN, fix_districts, vote
from gps2loc.match import pick_street

# A campus rule whose "surrounding" label differs from every district on the
# map, so the tests can tell the campus rule from the plain district lookup.
DISTRICT = {
    "aliases": {"Eastside North": "eastside"},
    "campuses": [{"name": "Grid University", "buffer_m": 50,
                  "label": "around", "internal_label": "gu"}],
}


class Districts(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = gridtown.config(district=DISTRICT)
        cls.net = gridtown.network(cls.cfg)

    def districts(self, points, net=None, cfg=None):
        """Districts of fixes that are matched, as a group, to their best street."""
        net, cfg = net or self.net, cfg or self.cfg
        xy = gridtown.xy(net, points)
        pick = pick_street(xy, net.seg_a, net.seg_b, net.seg_street, net.seg_penalty)
        return fix_districts(xy, pick.seg, net, cfg.district.aliases)

    def test_neighbourhood_by_name_or_alias(self):
        self.assertEqual(self.districts([(-100, 300)]), ["westside"])
        self.assertEqual(self.districts([(100, 300)]), ["eastside"])            # alias
        self.assertEqual(self.districts([(1000, -500)]), ["eastside_south"])    # snake case

    def test_each_fix_gets_its_own(self):
        found = self.districts([(-50, 300), (-20, 300), (20, 300)])
        self.assertEqual(found, ["westside", "westside", "eastside"])
        self.assertEqual(vote(found), ("westside", 2 / 3))

    def test_city_when_no_neighbourhood_contains_the_fix(self):
        self.assertEqual(self.districts([(2000, 0)]), ["gridtown"])

    def test_unknown_outside_every_outline(self):
        self.assertEqual(self.districts([(3000, 0)]), [UNKNOWN])

    def test_campus_way_gives_the_campus(self):
        self.assertEqual(self.districts([(700, 160)]), ["gu"])                  # Campus Drive

    def test_main_road_through_the_campus_keeps_the_surrounding_label(self):
        self.assertEqual(self.districts([(700, 5)]), ["around"])                # Main Street

    def test_buffer_around_the_outline(self):
        self.assertEqual(self.districts([(470, 150)]), ["gu"])                  # 30 m outside
        self.assertEqual(self.districts([(420, 150)]), ["eastside"])            # 80 m outside

    def test_near_the_campus_but_on_a_street_outside_it(self):
        self.assertEqual(self.districts([(520, 280)]), ["around"])              # Elm Street

    def test_without_a_campus_rule_the_campus_is_just_its_district(self):
        cfg = gridtown.config(district={"aliases": {}, "campuses": []})
        net = gridtown.network(cfg)
        self.assertEqual(net.campuses, ())
        self.assertEqual(self.districts([(700, 160)], net, cfg), ["eastside_north"])

    def test_levels_decide_which_outlines_count(self):
        cfg = gridtown.config(district={"levels": [8], "aliases": {}, "campuses": []})
        net = gridtown.network(cfg)
        self.assertEqual(self.districts([(-100, 300)], net, cfg), ["gridtown"])

    def test_name_without_latin_letters_is_skipped(self):
        extra = [gridtown.district(205, "東區", 10, 1800, -400, 2200, 400)]
        net = gridtown.network(self.cfg, extra)
        self.assertEqual(self.districts([(2000, 0)], net), ["gridtown"])
        cfg = gridtown.config(district={**DISTRICT, "aliases": {"東區": "east_end"}})
        self.assertEqual(self.districts([(2000, 0)], gridtown.network(cfg, extra), cfg),
                         ["east_end"])


class Vote(unittest.TestCase):
    def test_majority_and_share(self):
        self.assertEqual(vote(["a"]), ("a", 1.0))
        self.assertEqual(vote(["a", "b", "b", "b"]), ("b", 0.75))

    def test_tie_goes_to_the_first_seen(self):
        self.assertEqual(vote(["b", "a", "a", "b"]), ("b", 0.5))


if __name__ == "__main__":
    unittest.main()
