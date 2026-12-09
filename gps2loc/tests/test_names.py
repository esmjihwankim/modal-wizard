import unittest

from gps2loc.names import LABEL_RE, district_token, make_label, snake, street_token


class StreetToken(unittest.TestCase):
    def test_rules(self):
        cases = {
            "Forbes Avenue": "forbes",
            "Fifth Avenue": "fifth",
            "5th Avenue": "5th",
            "South Bouquet Street": "bouquet",
            "Margaret Morrison Street": "margaret_morrison",
            "Randy Pausch Memorial Bridge": "randy_pausch_memorial",
            "Schenley Drive Extension": "schenley",
            "Oakland Avenue": "oakland",
            # A direction that is the whole name stays.
            "North Avenue": "north",
            "South Street": "south",
            "West North Avenue": "north",
            "East Street Extension": "east",
            # A type word that is the whole name stays, too.
            "Boulevard of the Allies": "boulevard_of_the_allies",
            "The Boulevard": "the_boulevard",
            "Broadway": "broadway",
            # Punctuation and accents.
            "O'Hara Street": "ohara",
            "O’Hara Street": "ohara",
            "Saint-Pierre Road": "saint_pierre",
            "Café Way": "cafe",
        }
        for name, token in cases.items():
            with self.subTest(name=name):
                self.assertEqual(street_token(name), token)

    def test_alias_wins(self):
        aliases = {"East Liberty Boulevard": "east_liberty_blvd"}
        self.assertEqual(street_token("East Liberty Boulevard"), "liberty")
        self.assertEqual(street_token("East Liberty Boulevard", aliases), "east_liberty_blvd")
        self.assertEqual(street_token("Liberty Avenue", aliases), "liberty")

    def test_nothing_latin_left(self):
        self.assertEqual(street_token("中山路"), "")


class DistrictToken(unittest.TestCase):
    def test_snake_case_by_default(self):
        self.assertEqual(snake("Point Breeze North"), "point_breeze_north")
        self.assertEqual(district_token("Shadyside"), "shadyside")
        self.assertEqual(district_token("East Liberty", {}), "east_liberty")

    def test_alias(self):
        aliases = {"North Oakland": "oakland", "Squirrel Hill South": "sqhill"}
        self.assertEqual(district_token("North Oakland", aliases), "oakland")
        self.assertEqual(district_token("Squirrel Hill South", aliases), "sqhill")
        self.assertEqual(district_token("Bloomfield", aliases), "bloomfield")


class Label(unittest.TestCase):
    def test_three_forms(self):
        self.assertEqual(make_label("cmu", "margaret_morrison", "sqhill", "beacon"),
                         "cmu.margaret_morrison-sqhill.beacon")
        self.assertEqual(make_label("oakland", "fifth", "oakland", "bouquet"),
                         "oakland.fifth-bouquet")
        self.assertEqual(make_label("oakland", "melwood", "oakland", "melwood"), "oakland.melwood")
        self.assertEqual(make_label("oakland", "melwood"), "oakland.melwood")

    def test_same_street_across_a_district_line_keeps_both(self):
        self.assertEqual(make_label("oakland", "forbes", "sqhill", "forbes"),
                         "oakland.forbes-sqhill.forbes")

    def test_grammar(self):
        for good in ("oakland.melwood", "oakland.fifth-bouquet", "oakland.forbes-sqhill.forbes",
                     "east_liberty.penn-east_liberty_blvd", "cmu.5th"):
            with self.subTest(label=good):
                self.assertTrue(LABEL_RE.fullmatch(good))
        for bad in ("", "oakland", "Oakland.forbes", "oakland.forbes-", "a.b-c.d-e", "a..b",
                    "a.b c", "a.b\n", "a: b"):
            with self.subTest(label=bad):
                self.assertIsNone(LABEL_RE.fullmatch(bad))


if __name__ == "__main__":
    unittest.main()
