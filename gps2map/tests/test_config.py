import shutil
import tempfile
import unittest
from pathlib import Path

from gps2map.config import ConfigError, Fixed, load_config, make_config


class Defaults(unittest.TestCase):
    def test_orders(self):
        cfg = load_config()
        self.assertEqual(cfg.orientations, ("forward", "side"))
        self.assertEqual(cfg.motions, ("walk", "bike", "static"))

    def test_folders_and_exclude(self):
        cfg = load_config()
        self.assertEqual(cfg.folders["uwb-side"], Fixed(orientation="side"))
        self.assertEqual(cfg.folders["uwb-static"], Fixed(motion="static"))
        self.assertEqual(cfg.exclude, ("*calibration*",))
        self.assertEqual(cfg.traces, {})


class Overrides(unittest.TestCase):
    def test_mappings_merge(self):
        cfg = make_config({"words": {"motion": {"jog": "walk", "scooter": "scooter"}}})
        self.assertEqual(cfg.words.motion["jog"], "walk")
        self.assertEqual(cfg.words.motion["bike"], "bike")
        self.assertEqual(cfg.motions, ("walk", "bike", "static", "scooter"))

    def test_null_removes_a_word(self):
        cfg = make_config({"words": {"orientation": {"left": None}}})
        self.assertNotIn("left", cfg.words.orientation)
        self.assertIn("right", cfg.words.orientation)

    def test_lists_replace(self):
        cfg = make_config({"exclude": ["*test*"], "words": {"fields": ["motion"]}})
        self.assertEqual(cfg.exclude, ("*test*",))
        self.assertEqual(cfg.words.fields, ("motion",))

    def test_words_are_lowercased(self):
        cfg = make_config({"words": {"motion": {"Skate": "Walk"}}})
        self.assertEqual(cfg.words.motion["skate"], "walk")

    def test_trace_corrections(self):
        cfg = make_config({"traces": {"2026-12-11-21-37-03": {"motion": "Walk"},
                                      "2026-12-11-15-06-28": {"exclude": True}}})
        self.assertEqual(cfg.traces["2026-12-11-21-37-03"], Fixed(motion="walk"))
        self.assertTrue(cfg.traces["2026-12-11-15-06-28"].exclude)


class Errors(unittest.TestCase):
    def check(self, overrides, *words):
        with self.assertRaises(ConfigError) as caught:
            make_config(overrides)
        for word in words:
            self.assertIn(word, str(caught.exception))

    def test_unknown_values(self):
        self.check({"folders": {"x": {"orientation": "up"}}}, "folders.x.orientation", "forward, side")
        self.check({"traces": {"t": {"motion": "fly"}}}, "traces.t.motion")

    def test_wrong_keys(self):
        self.check({"folders": {"x": {"exclude": True}}}, "folders.x", "exclude")
        self.check({"traces": {"t": {"facing": "side"}}}, "traces.t", "facing")
        self.check({"draw": {"stay": 3}}, "draw.stay")

    def test_wrong_kinds(self):
        self.check({"traces": {"t": {"exclude": "yes"}}}, "traces.t.exclude")
        self.check({"draw": {"stay_m": -1}}, "draw.stay_m")
        self.check({"draw": {"stay_m": True}}, "draw.stay_m")
        self.check({"exclude": "*calibration*"}, "exclude")
        self.check({"words": {"fields": []}}, "words.fields")
        self.check({"basemap": {"grid_deg": 0}}, "grid_deg")

    def test_no_words_left(self):
        self.check({"words": {"orientation": {w: None for w in
                                              ("forward", "front", "side", "right", "left")}}},
                   "words.orientation")


class Files(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp)

    def test_file_overrides(self):
        path = self.tmp / "settings.yaml"
        path.write_text("traces:\n  2026-12-11-21-37-03: {motion: walk}\n")
        self.assertEqual(load_config(path).traces["2026-12-11-21-37-03"].motion, "walk")

    def test_empty_file_is_the_defaults(self):
        path = self.tmp / "empty.yaml"
        path.write_text("")
        self.assertEqual(load_config(path), load_config())

    def test_bad_files(self):
        with self.assertRaises(ConfigError):
            load_config(self.tmp / "missing.yaml")
        path = self.tmp / "list.yaml"
        path.write_text("- a\n- b\n")
        with self.assertRaises(ConfigError):
            load_config(path)
        path.write_text("a: [\n")
        with self.assertRaises(ConfigError):
            load_config(path)


if __name__ == "__main__":
    unittest.main()
