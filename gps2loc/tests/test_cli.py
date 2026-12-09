import contextlib
import csv
import io
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import gridtown
from gps2loc.cli import main
from gps2loc.osm import Cache


class CliTest(unittest.TestCase):
    """Runs the command against Gridtown traces with the map already cached."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)
        env = mock.patch.dict(os.environ, {"XDG_CACHE_HOME": str(self.tmp / "cache")})
        env.start()
        self.addCleanup(env.stop)
        Cache().save(gridtown.BOX, [8, 9, 10], gridtown.reply(), "test")

        self.root = self.tmp / "traces"
        self.elm = gridtown.write_trace(
            self.root / "a_elm", gridtown.noisy(gridtown.walk((-1000, 300), (-700, 300))))
        self.lot = gridtown.write_trace(self.root / "b_lot", gridtown.stay(-900, -60))
        self.done = gridtown.write_trace(
            self.root / "c_done", gridtown.noisy(gridtown.walk((-1000, 0), (-700, 0))),
            location="westside.custom")
        self.ambig = gridtown.write_trace(
            self.root / "d_ambig", gridtown.walk((-1000, 320), (-900, 320)))
        self.nogps = gridtown.write_trace(self.root / "e_nogps", gps=False)
        self.metas = {p.name: (p / "meta.yaml").read_bytes() for p in self.root.iterdir()}
        # Settings that put the lot of `b_lot` in the places table.
        self.places = self.tmp / "places.yaml"
        spot = gridtown.place(-900, -60, 40)
        self.places.write_text(f"places:\n  westside.lot: {{lat: {spot['lat']!r}, "
                               f"lon: {spot['lon']!r}, radius_m: 40}}\n")

    def run_cli(self, *args, answer=None):
        out, err = io.StringIO(), io.StringIO()
        ask = mock.Mock(return_value=answer) if answer is not None else mock.Mock(side_effect=EOFError)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("builtins.input", ask):
            try:
                code = main([str(a) for a in args])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue(), ask

    def meta(self, trace: Path) -> bytes:
        return (trace / "meta.yaml").read_bytes()

    def unchanged(self, *traces: Path) -> bool:
        return all(self.meta(t) == self.metas[t.name] for t in traces)

    def filled(self, trace: Path, label: str) -> bool:
        want = self.metas[trace.name].replace(b"location: ''", f"location: '{label}'".encode())
        return self.meta(trace) == want


class Table(CliTest):
    def test_table(self):
        code, out, err, ask = self.run_cli(self.root, "--offline")
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual(lines[0].split(), ["trace", "label", "in", "meta.yaml", "flags", "fixes",
                                            "start", "end"])
        self.assertEqual(lines[1].split()[:5], ["a_elm", "westside.elm", "-", "-", "41/41"])
        self.assertIn("Elm Street", lines[1])
        self.assertEqual(lines[2].split()[:5], ["b_lot", "westside.main", "-", "offstreet", "20/20"])
        self.assertEqual(lines[3].split()[:4], ["c_done", "westside.main", "westside.custom", "-"])
        self.assertEqual(lines[4].split()[3], "ambig")
        self.assertEqual(lines[5].split(), ["e_nogps", "-", "-", "nogps", "0/0", "no", "gps.npz"])
        self.assertIn("5 traces: 4 labelled, 1 without a label.", out)
        self.assertIn("as of 2026-01-02", out)
        self.assertRegex(out, r"offstreet +1  more than 30 m")
        self.assertNotIn("lowgps", out)                   # the legend lists only what occurred
        self.assertNotIn("places table", out)
        self.assertTrue(self.unchanged(*self.root.iterdir()))
        ask.assert_not_called()

    def test_places(self):
        code, out, err, _ = self.run_cli(self.root, "--offline", "--config", self.places)
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual(lines[2].split()[:5], ["b_lot", "westside.lot", "-", "-", "20/20"])
        self.assertRegex(lines[2], r"  place \d m \(radius 40 m\)$")
        self.assertIn("Main Street", lines[3])            # `c_done`, on the street, is unaffected
        self.assertIn("5 traces: 4 labelled, 1 without a label.\n1 label from the places table.\n", out)
        self.assertNotIn("offstreet", out)

    def test_no_places(self):
        _, out, _, _ = self.run_cli(self.root, "--offline", "--config", self.places, "--no-places")
        _, plain, _, _ = self.run_cli(self.root, "--offline")
        self.assertEqual(out, plain)
        self.assertEqual(out.splitlines()[2].split()[:4], ["b_lot", "westside.main", "-", "offstreet"])

    def test_single_trace_and_several_paths(self):
        code, out, _, _ = self.run_cli(self.elm, self.lot, "--offline")
        self.assertEqual(code, 0)
        self.assertIn("2 traces: 2 labelled", out)

    def test_links(self):
        _, plain, _, _ = self.run_cli(self.elm, "--offline")
        self.assertNotIn("http", plain)
        _, out, _, _ = self.run_cli(self.elm, "--offline", "--links")
        self.assertEqual(out.count("https://www.openstreetmap.org/?mlat=40.00"), 2)   # start, end
        self.assertEqual(out.count("https://www.google.com/maps?q=40.00"), 2)

    def test_csv(self):
        code, out, _, _ = self.run_cli(self.root, "--offline", "--csv", "--links")
        self.assertEqual(code, 0)
        rows = list(csv.DictReader(io.StringIO(out)))
        self.assertEqual(len(rows), 5)
        self.assertNotIn("location", rows[0])             # the label must not pose as the field
        self.assertEqual([r["label"] for r in rows],
                         ["westside.elm", "westside.main", "westside.main", rows[3]["label"], ""])
        self.assertEqual(rows[2]["current_location"], "westside.custom")
        self.assertEqual(rows[1]["flags"], "offstreet")
        self.assertEqual((rows[0]["start_name"], rows[0]["end_street"]), ("Elm Street", "elm"))
        self.assertEqual(rows[1]["end_street"], "")       # a trace that stayed put has no end
        self.assertTrue(rows[0]["start_gmaps"].startswith("https://www.google.com/maps?q=40.0"))
        self.assertEqual(rows[4]["detail"], "no gps.npz")
        self.assertEqual(rows[0]["path"], str(self.elm))
        self.assertEqual([(r["start_kind"], r["start_radius_m"]) for r in rows],
                         [("street", "")] * 4 + [("", "")])

    def test_csv_with_places(self):
        _, out, _, _ = self.run_cli(self.root, "--offline", "--csv", "--config", self.places)
        _, plain, _, _ = self.run_cli(self.root, "--offline", "--csv")
        self.assertEqual(out.splitlines()[0], plain.splitlines()[0])          # same columns
        lot = list(csv.DictReader(io.StringIO(out)))[1]
        self.assertEqual((lot["label"], lot["flags"], lot["map_date"]), ("westside.lot", "", ""))
        self.assertEqual((lot["start_kind"], lot["start_district"], lot["start_street"],
                          lot["start_name"], lot["start_radius_m"], lot["start_margin_m"],
                          lot["start_runner_up"], lot["end_kind"]),
                         ("place", "westside", "lot", "westside.lot", "40", "", "", ""))
        self.assertLess(float(lot["start_distance_m"]), 5)
        self.assertEqual(len(lot), len(plain.splitlines()[0].split(",")))

    def test_config_file(self):
        cfg = self.tmp / "mine.yaml"
        cfg.write_text("district:\n  aliases:\n    Westside: west\n")
        _, out, _, _ = self.run_cli(self.elm, "--offline", "--config", cfg)
        self.assertIn("west.elm", out)

    def test_offline_without_a_map(self):
        shutil.rmtree(self.tmp / "cache")
        code, out, _, _ = self.run_cli(self.elm, "--offline")
        self.assertEqual(code, 0)
        self.assertIn("nomap", out)
        self.assertIn("no map data for this area", out)


class Write(CliTest):
    def test_fills_only_empty_locations(self):
        code, out, err, ask = self.run_cli(self.root, "--offline", "--write", answer="y")
        self.assertEqual((code, err), (0, ""))
        ask.assert_called_once_with("Fill the location in 2 meta.yaml files? [y/N] ")
        self.assertTrue(self.filled(self.elm, "westside.elm"))
        self.assertTrue(self.filled(self.lot, "westside.main"))
        self.assertTrue(self.unchanged(self.done, self.ambig, self.nogps))
        self.assertIn("To fill in (2):", out)
        self.assertRegex(out, r"b_lot +location: 'westside.main' +\[offstreet\]")
        self.assertIn("Left alone: 1 already filled, 1 without a label, 1 flagged ambig "
                      "(--allow ambig writes them).", out)
        self.assertIn("Wrote 2 files.", out)
        self.assertIn("checksums.yaml is not updated", out)

        code, out, _, ask = self.run_cli(self.root, "--offline", "--write", answer="y")
        self.assertEqual(code, 0)
        self.assertIn("Left alone: 3 already filled", out)
        self.assertIn("Nothing to write.", out)
        ask.assert_not_called()

    def test_writes_a_place(self):
        code, out, _, ask = self.run_cli(self.lot, self.done, "--offline", "--write",
                                         "--config", self.places, answer="y")
        self.assertEqual(code, 0)
        ask.assert_called_once_with("Fill the location in 1 meta.yaml file? [y/N] ")
        self.assertRegex(out, r"b_lot +location: 'westside.lot'\n")
        self.assertTrue(self.filled(self.lot, "westside.lot"))
        self.assertTrue(self.unchanged(self.done))

    def test_a_filled_location_is_never_changed(self):
        code, out, _, _ = self.run_cli(self.done, "--offline", "--write", "--allow", "ambig,lowgps",
                                       answer="y")
        self.assertEqual(code, 0)
        self.assertIn("westside.custom", out)             # shown beside the computed label
        self.assertIn("Nothing to write.", out)
        self.assertTrue(self.unchanged(self.done))

    def test_anything_but_yes_writes_nothing(self):
        for answer in ("", "n", "maybe", None):           # None: no terminal to answer from
            with self.subTest(answer=answer):
                code, out, _, _ = self.run_cli(self.root, "--offline", "--write", answer=answer)
                self.assertEqual(code, 0)
                self.assertIn("Nothing written.", out)
                self.assertTrue(self.unchanged(*self.root.iterdir()))

    def test_allow_writes_flagged_labels(self):
        code, out, _, ask = self.run_cli(self.ambig, "--offline", "--write", "--allow", "ambig",
                                         answer="yes")
        self.assertEqual(code, 0)
        ask.assert_called_once_with("Fill the location in 1 meta.yaml file? [y/N] ")
        self.assertNotEqual(self.meta(self.ambig), self.metas["d_ambig"])
        self.assertRegex(out, r"location: 'westside\.(elm|ash)' +\[ambig\]")

    def test_layout_it_cannot_patch_is_reported_not_written(self):
        odd = "meta:\n  site:\n    location: ''\n"
        (self.elm / "meta.yaml").write_text(odd)
        code, out, _, ask = self.run_cli(self.elm, "--offline", "--write", answer="y")
        self.assertEqual(code, 0)
        self.assertIn("1 with a meta.yaml that cannot be changed", out)
        self.assertIn("Nothing to write.", out)
        self.assertEqual((self.elm / "meta.yaml").read_text(), odd)
        ask.assert_not_called()

    def test_write_failure_sets_the_exit_code(self):
        with mock.patch("gps2loc.cli.write_location", side_effect=OSError("read-only drive")):
            code, out, err, _ = self.run_cli(self.elm, "--offline", "--write", answer="y")
        self.assertEqual(code, 1)
        self.assertIn("Wrote 0 files.", out)
        self.assertIn("read-only drive", err)
        self.assertTrue(self.unchanged(self.elm))


class Usage(CliTest):
    def test_bad_arguments(self):
        cases = [
            (self.root, "--allow", "ambig"),                        # needs --write
            (self.root, "--write", "--allow", "nogps"),             # not something to allow
            (self.root, "--write", "--csv"),
            (self.root, "--offline", "--refresh"),
            (self.tmp / "nowhere",),
            (),
        ]
        for args in cases:
            with self.subTest(args=args):
                code, out, err, _ = self.run_cli(*args)
                self.assertEqual((code, out), (2, ""))
                self.assertIn("usage: gps2loc", err)
        self.assertTrue(self.unchanged(*self.root.iterdir()))

    def test_bad_config(self):
        cfg = self.tmp / "bad.yaml"
        cfg.write_text("gps:\n  sigma_maximum: 3\n")
        code, _, err, _ = self.run_cli(self.root, "--config", cfg)
        self.assertEqual(code, 2)
        self.assertIn("unknown key(s) in gps: sigma_maximum", err)
        cfg.write_text("places:\n  westside.lot: {lat: 40.0, lon: -80.0}\n")
        code, _, err, _ = self.run_cli(self.root, "--config", cfg)
        self.assertEqual(code, 2)
        self.assertIn("missing key(s) in places['westside.lot']: radius_m", err)

    def test_no_traces(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        code, out, err, _ = self.run_cli(empty)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("no trace folders found", err)

    def test_version(self):
        code, out, _, _ = self.run_cli("--version")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"^gps2loc \d+\.\d+\.\d+\n$")


if __name__ == "__main__":
    unittest.main()
