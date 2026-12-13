import unittest
from pathlib import Path
from unittest import mock

from gps2loc.locate import Result
from gps2loc.osm import Cache

from fixtures import Case
from wmeta.gps import Guess, guess, usable


class Guessing(Case):
    def test_runs_gps2loc_and_keeps_the_order(self):
        traces = [Path("/x/a"), Path("/x/b")]
        results = [Result(Path("/x/a"), "oakland.forbes", ("ambig",), map_date="2026-12-01"),
                   Result(Path("/x/b"), "", ("nogps",), detail="no gps.npz")]
        messages: list[str] = []
        with mock.patch("gps2loc.locate.locate", return_value=results) as locate:
            got = guess(traces, messages.append)
        args, kwargs = locate.call_args
        self.assertEqual(args[0], traces)
        self.assertEqual(kwargs["log"], messages.append)
        self.assertIsInstance(kwargs["cache"], Cache)
        self.assertEqual(got, {traces[0]: Guess("oakland.forbes", ("ambig",), "", "2026-12-01"),
                               traces[1]: Guess("", ("nogps",), "no gps.npz", "")})


class Usable(unittest.TestCase):
    def test_the_rule_of_gps2loc_write(self):
        cases = [
            (Guess("a.b"), False, "a.b"),
            (Guess("a.b", ("offstreet", "gap", "border")), False, "a.b"),
            (Guess("a.b", ("ambig",)), False, ""),
            (Guess("a.b", ("ambig",)), True, "a.b"),
            (Guess("a.b", ("lowgps", "offstreet")), False, ""),
            (Guess("a.b", ("lowgps", "offstreet")), True, "a.b"),
            (Guess("", ("nogps",)), True, ""),
            (None, True, ""),
        ]
        for g, uncertain, expected in cases:
            with self.subTest(guess=g, uncertain=uncertain):
                self.assertEqual(usable(g, uncertain), expected)


if __name__ == "__main__":
    unittest.main()
