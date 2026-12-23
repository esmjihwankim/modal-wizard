import json
import re
import unittest
from datetime import date, datetime
from pathlib import Path

import numpy as np
import rig

from gps2map.classify import Setup
from gps2map.collect import Trace
from gps2map.config import load_config
from gps2map.page import group_points, payload, render, summary_table, trace_notes, trace_rows
from gps2map.summary import summarize

CFG = load_config()


def make(o, m, name, shape="line", points=((0, 0), (300, 0)), **kw):
    lat, lon = rig.to_deg(*np.asarray(points, dtype=float).T)
    point = kw.pop("point", (float(lat[0]), float(lon[0])) if shape == "point" else None)
    return Trace(path=Path("/data/uwb-side") / name, name=name, folder=kw.pop("folder", "uwb-side"),
                 started=kw.pop("started", datetime(2026, 10, 13, 1, 14)),
                 duration=kw.pop("duration", 60.0), meta=kw.pop("meta", {"location": "test.lot"}),
                 setup=kw.pop("setup", Setup(o, m, "meta.yaml", "meta.yaml")),
                 lat=lat, lon=lon, logged=len(lat), shape=shape, point=point,
                 position_from=kw.pop("position_from", "gps"), **kw)


def data_of(page):
    m = re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S)
    return json.loads(m.group(1))


class Points(unittest.TestCase):
    def test_grouping(self):
        traces = [make("side", "bike", "a", "point", [(0, 0)]),
                  make("side", "bike", "b", "point", [(10, 0)]),       # joins a
                  make("side", "bike", "c", "point", [(200, 0)]),      # too far
                  make("side", "walk", "d", "point", [(5, 0)]),        # other configuration
                  make("side", "bike", "e"),                           # a line
                  make("side", "bike", "f", "point", [(0, 0)], left_out="in x")]
        spots = group_points(traces, 25.0)
        self.assertEqual([[t.name for t in s.members] for s in spots], [["a", "b"], ["c"], ["d"]])
        lat, lon = rig.to_deg(5.0, 0.0)
        self.assertAlmostEqual(spots[0].lat, float(lat), places=6)
        self.assertAlmostEqual(spots[0].lon, float(lon), places=6)


class Payload(unittest.TestCase):
    def test_paths_decode(self):
        t = make("forward", "walk", "a", points=((0, 0), (100, 0), (100, 100)))
        p = payload([t], [], {})["traces"][0]
        la = np.cumsum(p["path"][0::2]) / 1e5
        lo = np.cumsum(p["path"][1::2]) / 1e5
        np.testing.assert_allclose(la, t.lat, atol=1e-5)
        np.testing.assert_allclose(lo, t.lon, atol=1e-5)
        self.assertEqual((p["o"], p["m"], p["label"], p["from"]), ("forward", "walk", "forward walk", "gps"))

    def test_spots_point_at_traces(self):
        traces = [make("side", "bike", "a"), make("", "static", "b", "point", [(0, 0)]),
                  make("", "static", "c", "point", [(3, 0)])]
        data = payload(traces, group_points(traces, 25.0), {})
        self.assertIsNone(data["traces"][1]["path"])
        self.assertEqual(data["spots"][0]["ids"], [1, 2])
        self.assertEqual((data["spots"][0]["o"], data["spots"][0]["m"]), ("", "static"))


class Notes(unittest.TestCase):
    def test_trace_notes(self):
        t = make("forward", "bike", "a", cut=True, duration=125.0, gps_span=525.0,
                 setup=Setup("forward", "bike", "meta.yaml", "meta.yaml",
                             differs="meta.yaml says forward, folder uwb-side says side"))
        notes = trace_notes(t)
        self.assertIn("Meta.yaml says forward, folder uwb-side says side; meta.yaml wins.", notes)
        self.assertIn("Path cut to the 2 min every sensor recorded; the GPS logged 9 min.", notes)
        self.assertIn("GPS: 2 of 2 fixes used.", notes)

    def test_sources(self):
        t = make("side", "", "a", setup=Setup("side", "", "folder uwb-side", ""))
        self.assertEqual(trace_notes(t)[:2], ["Facing side: from its folder uwb-side.",
                                              "Motion not given in meta.yaml."])

    def test_points(self):
        stood = make("forward", "walk", "a", "point", [(0, 0), (4, 0)], extent_m=4.2)
        self.assertIn("Stayed within 4 m, so drawn as a point.", trace_notes(stood))
        placed = make("side", "bike", "b", "point", [(0, 0)], position_from="place")
        self.assertIn("No usable GPS fix: drawn at the place its location label names.",
                      trace_notes(placed))


class Html(unittest.TestCase):
    def setUp(self):
        self.traces = [make("forward", "walk", "2026-12-08-15-06-33", duration=1500.0, distance_m=2100.0,
                            started=datetime(2026, 12, 8, 15, 6, 33), folder="uwb-forward"),
                       make("", "static", "2026-12-18-10-00-00", "point", [(0, 0)],
                            started=datetime(2026, 12, 18, 10, 0), folder="uwb-static"),
                       make("side", "bike", "2026-10-19-14-02-15", shape="", point=None,
                            started=datetime(2026, 10, 19, 14, 2, 15)),
                       make("", "", "2026-10-01-10-00-00", left_out="in uwb-calibration",
                            folder="uwb-calibration")]
        self.summary = summarize(self.traces, CFG)

    def render(self, traces=None, basemap=None):
        traces = traces or self.traces
        return render(traces, summarize(traces, CFG), basemap or {}, CFG, title="Map <test>",
                      made=date(2026, 12, 21))

    def test_table(self):
        html = summary_table(self.summary)
        self.assertEqual(re.findall(r'data-k="([^"]*)"', html), ["forward|walk", "side|bike", "|static"])
        self.assertEqual(re.findall(r'data-o="([^"]*)"', html), ["forward", "side", ""])
        self.assertEqual(re.findall(r'data-m="([^"]*)"', html), ["walk", "bike", "static"])
        self.assertIn(">not given</button></th>", html)
        self.assertEqual(html.count('<td class="nil">–</td>'), 6)
        self.assertIn("<b>25 min</b><small>1 trace</small><small>2.1 km</small>", html)

    def test_list(self):
        html = trace_rows([t for t in self.traces if not t.left_out])
        self.assertEqual(re.findall(r'data-id="(\d+)"', html), ["0", "1"])
        self.assertIn('class="nodraw"', html)
        self.assertIn('<td data-l="Started">8 Dec 15:06</td>', html)

    def test_page(self):
        page = self.render()
        self.assertNotIn("{{", page)
        self.assertIn("<title>Map &lt;test&gt;</title>", page)
        self.assertIn("<h1>27 min recorded in 3 traces</h1>", page)
        self.assertIn("19 Oct – 18 Dec 2026, on 3 days; 2.1 km covered on the move. "
                      "Latest day, 18 Dec: 1 trace, 1 min.", page)
        self.assertIn("from 4 trace folders in uwb-forward, uwb-side and uwb-static.", page)
        self.assertIn("<li>Left out: 1 trace in uwb-calibration.</li>", page)
        data = data_of(page)
        self.assertEqual(len(data["traces"]), 3)
        self.assertEqual(len(data["spots"]), 1)

    def test_text_from_meta_is_escaped(self):
        evil = "</script><script>alert(1)</script>"
        t = make("side", "bike", "2026-10-20-09-00-00", meta={"location": evil, "type": "<b>"})
        page = self.render([t])
        self.assertNotIn("<script>alert", page)
        self.assertIn("&lt;/script&gt;&lt;script&gt;alert(1)&lt;/script&gt;", page)
        data = re.search(r'<script id="data" type="application/json">(.*?)</script>', page, re.S).group(1)
        self.assertNotIn("<", data)
        self.assertEqual(data_of(page)["traces"][0]["loc"], evil)

    def test_basemap_and_date(self):
        page = self.render(basemap={"lines": {}, "areas": {}, "labels": [], "box": [0, 0, 1, 1],
                                    "date": "2026-12-21"})
        self.assertIn("contributors, as of 2026-12-21.", page)
        self.assertEqual(data_of(page)["basemap"]["box"], [0, 0, 1, 1])


if __name__ == "__main__":
    unittest.main()
