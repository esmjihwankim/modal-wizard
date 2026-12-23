import unittest
from datetime import datetime
from pathlib import Path

from gps2map.classify import Setup
from gps2map.collect import Trace
from gps2map.config import load_config
from gps2map.summary import (fmt_distance, fmt_duration, fmt_short, notes, setup_label,
                             summarize)

CFG = load_config()


def make(o, m, seconds=60.0, metres=0.0, name="2026-10-13-01-14-00", folder="uwb-side", **kw):
    setup = kw.pop("setup", None) or Setup(o, m, "meta.yaml" if o else "", "meta.yaml" if m else "")
    return Trace(path=Path("/data") / folder / name, name=name, folder=folder,
                 started=datetime(2026, 10, 13, 1, 14), duration=seconds,
                 meta=kw.pop("meta", {"location": "test.lot"}), setup=setup,
                 distance_m=metres, shape=kw.pop("shape", "line"), **kw)


class Table(unittest.TestCase):
    def setUp(self):
        self.traces = [
            make("forward", "walk", 600, 800), make("forward", "walk", 300, 400),
            make("side", "bike", 120, 500), make("", "static", 1800),
            make("side", "", 30), make("forward", "bike", 99, 99, left_out="in uwb-calibration"),
        ]
        self.s = summarize(self.traces, CFG)

    def test_rows_and_columns(self):
        self.assertEqual(self.s.rows, ("forward", "side", ""))   # not given comes last
        self.assertEqual(self.s.cols, ("walk", "bike", "static", ""))

    def test_cells(self):
        c = self.s.cell("forward", "walk")
        self.assertEqual((c.traces, c.seconds, c.metres), (2, 900, 1200))
        self.assertEqual(self.s.cell("forward", "bike").traces, 0)  # left out: not counted
        self.assertEqual(self.s.cell("forward", "static").traces, 0)

    def test_totals(self):
        self.assertEqual(self.s.row("side").traces, 2)
        self.assertEqual(self.s.col("static").seconds, 1800)
        t = self.s.total
        self.assertEqual((t.traces, t.seconds, t.metres), (5, 2850, 1700))

    def test_only_present_values(self):
        s = summarize([make("side", "bike")], CFG)
        self.assertEqual((s.rows, s.cols), (("side",), ("bike",)))


class Labels(unittest.TestCase):
    def test_setup_label(self):
        self.assertEqual(setup_label("forward", "walk"), "forward walk")
        self.assertEqual(setup_label("", "static"), "static")
        self.assertEqual(setup_label("side", ""), "side, motion not given")
        self.assertEqual(setup_label("", ""), "not given")

    def test_fmt_short(self):
        self.assertEqual(fmt_short(45.2), "45 s")
        self.assertEqual(fmt_short(59.5), "1 min")
        self.assertEqual(fmt_short(3569), "59 min")
        self.assertEqual(fmt_short(3570), "1.0 h")
        self.assertEqual(fmt_short(16560), "4.6 h")

    def test_fmt_duration(self):
        self.assertEqual(fmt_duration(59.4), "59 s")
        self.assertEqual(fmt_duration(660), "11 min")
        self.assertEqual(fmt_duration(3599), "1 h 00 min")
        self.assertEqual(fmt_duration(18120), "5 h 02 min")
        self.assertEqual(fmt_duration(870), "15 min")          # halves up, as on the page
        self.assertEqual(fmt_duration(2.5), "3 s")

    def test_fmt_distance(self):
        self.assertEqual(fmt_distance(850.2), "850 m")
        self.assertEqual(fmt_distance(999.4), "999 m")
        self.assertEqual(fmt_distance(999.5), "1.0 km")
        self.assertEqual(fmt_distance(21_340), "21.3 km")


class Notes(unittest.TestCase):
    def test_all_notes(self):
        traces = [
            make("forward", "walk", name="a"),
            make("forward", "bike", name="b", setup=Setup("forward", "bike", "meta.yaml", "meta.yaml",
                                                          differs="meta.yaml says forward, folder uwb-side says side")),
            make("", "static", name="c", folder="uwb-static", shape="point"),
            make("side", "", name="d"),
            make("side", "", name="e", setup=Setup("side", "", "folder uwb-side", "",
                                                   problem="meta.yaml names walk and bike")),
            make("side", "bike", name="f", shape="point", position_from="place"),
            make("side", "bike", name="g", shape=""),
            make("forward", "walk", name="h", cut=True, folder="uwb-forward"),
            make("", "", name="i", left_out="in uwb-calibration", folder="uwb-calibration"),
            make("", "", name="j", left_out="in uwb-calibration", folder="uwb-calibration"),
        ]
        text = notes(traces, CFG)
        self.assertEqual(text[0], "Left out: 2 traces in uwb-calibration.")
        self.assertIn("meta.yaml overrules the folder for 1 trace: uwb-side/b "
                      "(meta.yaml says forward, folder uwb-side says side).", text)
        self.assertIn("Facing not given: 1 trace (the static ones) name no orientation in meta.yaml.",
                      text)
        self.assertIn("Motion not given: 2 traces name no walk, bike or static in meta.yaml, "
                      "drawn in grey: uwb-side/d, uwb-side/e.", text)
        self.assertIn("Unclear meta.yaml: uwb-side/e (meta.yaml names walk and bike).", text)
        self.assertIn("1 trace without a usable GPS fix is drawn at the place its location label "
                      "names (test.lot).", text)
        self.assertIn("Not on the map, for want of a usable GPS fix: uwb-side/g. The table counts them.",
                      text)
        self.assertIn("1 path is cut to the time every sensor recorded; the GPS logged longer: "
                      "uwb-forward/h.", text)
        self.assertTrue(text[-1].startswith("Time is the duration in meta.yaml"))

    def test_quiet_when_all_is_well(self):
        self.assertEqual(len(notes([make("forward", "walk")], CFG)), 1)

    def test_long_lists_are_cut(self):
        traces = [make("side", "", name=f"t{i:02d}") for i in range(11)]
        moving = next(n for n in notes(traces, CFG) if n.startswith("Motion not given"))
        self.assertTrue(moving.endswith("uwb-side/t07 and 3 more."))


if __name__ == "__main__":
    unittest.main()
