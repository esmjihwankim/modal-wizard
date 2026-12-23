import contextlib
import io
import os
import re
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import rig

from gps2map import basemap
from gps2map.cli import main

BIG_BOX = (40.40, -80.00, 40.50, -79.90)


class CliTest(unittest.TestCase):
    """Runs the command on made-up traces, with their map already in a private cache."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        env = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.tmp / "cache")})
        env.start()
        self.addCleanup(env.stop)
        real_ensure = basemap.ensure

        def no_network(*args, **kw):
            return real_ensure(*args, fetcher=self.download, **kw)
        patch = mock.patch("gps2map.basemap.ensure", no_network)
        patch.start()
        self.addCleanup(patch.stop)

        self.root = self.tmp / "data"
        walk = rig.gps(rig.walk((0, 0), (300, 0)))
        rig.write_trace(self.root / "uwb-forward" / "2026-12-08-15-06-33", type="walk",
                        motion="forward", duration=210.0, log=walk, location="oakland.forbes-fifth")
        rig.write_trace(self.root / "uwb-side" / "2026-10-19-14-02-15", type="parking",
                        motion="bike-right", duration=60.0, log=rig.gps(rig.stay(200, 100)))
        rig.write_trace(self.root / "uwb-static" / "2026-12-18-10-00-00", motion="static",
                        duration=600.0, log=rig.gps(rig.stay(-100, 50)))
        rig.write_trace(self.root / "uwb-calibration" / "2026-10-01-10-00-00", duration=30.0, log=walk)
        self.before = rig.snapshot(self.root)
        self.out = self.tmp / "site" / "map.html"

    def download(self, query, cfg, log):
        self.fail("the tests must not download anything")

    def cache_map(self):
        elements = [{"type": "way", "id": 1, "tags": {"highway": "residential", "name": "Craig Street"},
                     "geometry": [{"lat": 40.44, "lon": -79.95}, {"lat": 40.45, "lon": -79.95}]}]
        basemap.Cache().save(BIG_BOX, {"elements": elements,
                                       "osm3s": {"timestamp_osm_base": "2026-12-21T10:00:00Z"}}, "test")

    def run_cli(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = main([str(a) for a in args])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue()

    def tearDown(self):
        self.assertEqual(rig.snapshot(self.root), self.before, "a trace folder was changed")


class Page(CliTest):
    def test_page_from_the_cached_map(self):
        self.cache_map()
        code, out, err = self.run_cli(self.root, "-o", self.out)
        self.assertEqual((code, err), (0, ""))
        self.assertIn("4 traces found, 3 kept.", out)
        table = {cells[0]: cells[1:] for cells in (re.split(r"\s{2,}", line.rstrip())
                                                   for line in out.splitlines()) if len(cells) > 1}
        self.assertEqual(table[""], ["walk", "bike", "static", "all"])
        self.assertEqual(table["forward"], ["4 min (1)", "-", "-", "4 min (1)"])
        self.assertEqual(table["not given"], ["-", "-", "10 min (1)", "10 min (1)"])
        self.assertEqual(table["all"], ["4 min (1)", "1 min (1)", "10 min (1)", "15 min (3)"])
        self.assertIn("- Left out: 1 trace in uwb-calibration.", out)
        self.assertIn(f"Wrote {self.out} (", out)
        page = self.out.read_text()
        self.assertIn("<h1>15 min recorded in 3 traces</h1>", page)
        self.assertIn("contributors, as of 2026-12-21.", page)
        self.assertIn('"Craig St"', page)
        self.assertEqual(list(self.out.parent.iterdir()), [self.out])    # no temporary file left

    def test_folder_output(self):
        site = self.tmp / "site"
        site.mkdir()
        code, _out, err = self.run_cli(self.root, "-o", site, "--offline")
        self.assertEqual(code, 0)
        self.assertTrue((site / "index.html").is_file())
        self.assertIn("--offline", err)                                   # the map stays blank

    def test_title_and_trace_list(self):
        code, out, _err = self.run_cli(self.root, "-o", self.out, "--offline", "--title", "Rig <runs>",
                                       "--traces")
        self.assertEqual(code, 0)
        self.assertIn("<title>Rig &lt;runs&gt;</title>", self.out.read_text())
        lines = out.splitlines()
        self.assertTrue(lines[0].startswith("started"))
        self.assertTrue(any("uwb-side/2026-10-19-14-02-15" in line and "side bike" in line
                            and "point" in line for line in lines))
        self.assertTrue(any("uwb-calibration/2026-10-01-10-00-00" in line and "left out" in line
                            for line in lines))

    def test_settings_file(self):
        settings = self.tmp / "settings.yaml"
        settings.write_text("traces:\n  2026-12-18-10-00-00: {orientation: forward}\n")
        code, out, _err = self.run_cli(self.root, "-o", self.out, "--offline", "--config", settings)
        self.assertEqual(code, 0)
        self.assertNotIn("Facing not given", out)


class Refusals(CliTest):
    def test_never_writes_into_the_data(self):
        for target in (self.root / "map.html", self.root / "uwb-side", self.root):
            code, _out, err = self.run_cli(self.root, "-o", target, "--offline")
            self.assertEqual(code, 2)
            self.assertIn("the page must go elsewhere, since the trace folders are only read", err)

    def test_never_writes_into_a_trace(self):
        trace = self.root / "uwb-side" / "2026-10-19-14-02-15"
        code, _out, err = self.run_cli(trace, "-o", trace / "index.html", "--offline")
        self.assertEqual(code, 2)
        self.assertIn("is inside", err)

    def test_bad_arguments(self):
        self.assertEqual(self.run_cli(self.tmp / "missing", "-o", self.out)[0], 2)
        settings = self.tmp / "bad.yaml"
        settings.write_text("draw: {stay_m: -1}\n")
        code, _out, err = self.run_cli(self.root, "-o", self.out, "--config", settings)
        self.assertEqual(code, 2)
        self.assertIn("draw.stay_m", err)
        self.assertEqual(self.run_cli(self.root, "--offline", "--refresh")[0], 2)
        self.assertFalse(self.out.exists())

    def test_nothing_to_show(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        code, _out, err = self.run_cli(empty, "-o", self.out)
        self.assertEqual(code, 1)
        self.assertIn("no trace folders found", err)
        code, _out, err = self.run_cli(self.root / "uwb-calibration", "-o", self.out)
        self.assertEqual(code, 1)
        self.assertIn("all 1 traces are left out", err)
        self.assertFalse(self.out.exists())


if __name__ == "__main__":
    unittest.main()
