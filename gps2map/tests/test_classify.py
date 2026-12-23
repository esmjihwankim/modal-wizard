import unittest
from pathlib import Path

from gps2map.classify import NOT_GIVEN, classify, excluded, words
from gps2map.config import load_config, make_config

CFG = load_config()


def meta(type="", motion="", **more):
    return {"type": type, "motion": motion, **more}


class Words(unittest.TestCase):
    def test_words(self):
        self.assertEqual(words("walk-right'"), ["walk", "right"])
        self.assertEqual(words("Bike_Forward"), ["bike", "forward"])
        self.assertEqual(words(None), [])
        self.assertEqual(words(12), [])


class FromMeta(unittest.TestCase):
    def test_type_and_motion_together(self):
        s = classify(Path("/d/uwb-forward/t"), meta("walk", "forward"), CFG)
        self.assertEqual((s.orientation, s.motion), ("forward", "walk"))
        self.assertEqual((s.orientation_from, s.motion_from), ("meta.yaml", "meta.yaml"))

    def test_one_field_names_both(self):
        s = classify(Path("/d/uwb-side/t"), meta("outdoor", "bike-right"), CFG)
        self.assertEqual(s.key, ("side", "bike"))
        self.assertEqual(s.differs, "")

    def test_stray_quote(self):
        self.assertEqual(classify(Path("/d/uwb-side/t"), meta("outdoor", "walk-right'"), CFG).key,
                         ("side", "walk"))

    def test_meta_overrules_the_folder_and_says_so(self):
        s = classify(Path("/d/uwb-side/t"), meta("parking", "bike-forward"), CFG)
        self.assertEqual(s.key, ("forward", "bike"))
        self.assertEqual(s.differs, "meta.yaml says forward, folder uwb-side says side")

    def test_two_values_give_nothing(self):
        s = classify(Path("/d/uwb-static/t"), meta("walk", "bike"), CFG)
        self.assertEqual(s.motion, NOT_GIVEN)         # the folder is not asked either
        self.assertEqual(s.problem, "meta.yaml names walk and bike")

    def test_synonyms_agree(self):
        self.assertEqual(classify(Path("/d/x/t"), meta("walking", "walk"), CFG).motion, "walk")


class FromFolder(unittest.TestCase):
    def test_folder_fills_in(self):
        s = classify(Path("/d/uwb-side/t"), meta("parking", "parking"), CFG)
        self.assertEqual(s.key, ("side", NOT_GIVEN))
        self.assertEqual(s.orientation_from, "folder uwb-side")
        self.assertEqual(s.motion_from, "")

    def test_static_folder(self):
        s = classify(Path("/d/uwb-static/t"), meta("", "static"), CFG)
        self.assertEqual(s.key, (NOT_GIVEN, "static"))

    def test_nearest_folder_wins(self):
        s = classify(Path("/d/uwb-side/uwb-forward/t"), meta(), CFG)
        self.assertEqual(s.orientation, "forward")

    def test_patterns(self):
        cfg = make_config({"folders": {"*-SIDE-*": {"orientation": "side"}}})
        self.assertEqual(classify(Path("/d/run-side-2/t"), meta(), cfg).orientation, "side")

    def test_nothing_at_all(self):
        self.assertEqual(classify(Path("/d/misc/t"), meta(), CFG).key, (NOT_GIVEN, NOT_GIVEN))


class FromSettings(unittest.TestCase):
    def test_correction_beats_everything(self):
        cfg = make_config({"traces": {"t1": {"motion": "walk", "orientation": "side"}}})
        s = classify(Path("/d/uwb-forward/t1"), meta("bike", "forward"), cfg)
        self.assertEqual(s.key, ("side", "walk"))
        self.assertEqual((s.orientation_from, s.motion_from), ("settings", "settings"))
        self.assertEqual(classify(Path("/d/uwb-forward/t2"), meta("bike", "forward"), cfg).motion,
                         "bike")


class Excluded(unittest.TestCase):
    def test_calibration_folder(self):
        self.assertEqual(excluded(Path("/d/uwb-calibration/t"), meta(), CFG), "in uwb-calibration")
        self.assertEqual(excluded(Path("/d/UWB-Calibration/t"), meta(), CFG), "in UWB-Calibration")

    def test_trace_name(self):
        self.assertEqual(excluded(Path("/d/x/calibration-3"), meta(), CFG), "named calibration-3")

    def test_discard(self):
        self.assertEqual(excluded(Path("/d/x/t"), meta(discard=True), CFG),
                         "marked discard in meta.yaml")
        self.assertEqual(excluded(Path("/d/x/t"), meta(discard="yes"), CFG), "")

    def test_settings(self):
        cfg = make_config({"traces": {"t": {"exclude": True}}})
        self.assertEqual(excluded(Path("/d/x/t"), meta(), cfg), "left out by the settings")

    def test_kept(self):
        self.assertEqual(excluded(Path("/d/uwb-forward/t"), meta(discard=False), CFG), "")


if __name__ == "__main__":
    unittest.main()
