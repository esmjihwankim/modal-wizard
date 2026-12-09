"""Opt-in check against real traces.

Set ``GPS2LOC_TEST_TRACES`` to the folder that holds the rig traces. The test
uses the cached map only, so run ``gps2loc`` on that folder once beforehand.
The street labels below were checked by hand against the map; they can shift
when OpenStreetMap is edited and the cache is refreshed. The place labels are
the ones those traces were given by hand, and depend on the packaged places
table.
"""

import os
import unittest
from pathlib import Path

from gps2loc.config import load_config
from gps2loc.locate import locate
from gps2loc.traces import find_traces

ROOT = os.environ.get("GPS2LOC_TEST_TRACES", "")

EXPECTED = {
    "2026-12-08-15-06-33": "oakland.forbes-fifth",
    "2026-12-07-15-35-11": "oakland.forbes",
    "2026-12-08-14-04-54": "oakland.forbes",
    "2026-12-08-15-33-09": "oakland.fifth-bouquet",
    "2026-12-08-16-00-48": "oakland.oakland-thackeray",
    "2026-12-08-16-19-12": "oakland.fifth-forbes",
    "2026-10-25-14-06-07": "cmu.margaret_morrison-sqhill.beacon",
    "2026-10-25-14-36-54": "sqhill.beacon-hobart",
    # Places.
    "2026-10-13-16-46-31": "cmu.cic",
    "2026-10-19-13-21-44": "cmu.cicgarage",
    "2026-10-20-16-00-19": "cmu.eastcampusgarage",
    "2026-10-30-14-55-59": "east_liberty.traderjoes",   # moves about inside the place
    # Streets that a place must not take over: Filmore Street runs beside
    # cmu.tcsgarage, and the 12-07 ride above starts at cmu.cic.
    "2026-10-19-14-00-15": "oakland.filmore",
}


@unittest.skipUnless(ROOT and Path(ROOT).is_dir(), "set GPS2LOC_TEST_TRACES to a folder of traces")
class KnownLabels(unittest.TestCase):
    def test_labels(self):
        traces = [t for t in find_traces([Path(ROOT)]) if t.name in EXPECTED]
        if not traces:
            self.skipTest("none of the known traces are in that folder")
        results = locate(traces, load_config(), offline=True)
        if all("nomap" in r.flags for r in results):
            self.skipTest("the map is not cached; run gps2loc on the folder once")
        for r in results:
            with self.subTest(trace=r.trace.name):
                self.assertEqual(r.label, EXPECTED[r.trace.name])


if __name__ == "__main__":
    unittest.main()
