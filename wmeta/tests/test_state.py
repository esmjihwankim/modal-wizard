import json
import unittest

from fixtures import Case
from wmeta import state


class ChangeLog(Case):
    def test_records_and_offers_the_newest_values(self):
        self.assertEqual(state.recent()["user"], [])
        self.assertTrue(state.record(self.tmp / "t1", {"user": ("", "jihwan"), "type": ("", "walk")},
                                     "checksums.yaml updated"))
        state.record(self.tmp / "t2", {"user": ("", "alex")}, "no checksums.yaml")
        state.record(self.tmp / "t3", {"user": ("alex", "jihwan"), "notes": ("x", "")}, "")
        found = state.recent()
        self.assertEqual(found["user"], ["jihwan", "alex"])
        self.assertEqual(found["type"], ["walk"])
        self.assertEqual(found["notes"], [])                  # a cleared field offers nothing

        self.assertTrue(state.log_path().is_relative_to(self.tmp / "state"))
        lines = state.log_path().read_text(encoding="utf-8").splitlines()
        self.assertEqual(len(lines), 3)
        first = json.loads(lines[0])
        self.assertEqual(first["trace"], str(self.tmp / "t1"))
        self.assertEqual(first["changes"], {"user": ["", "jihwan"], "type": ["", "walk"]})
        self.assertEqual(first["checksum"], "checksums.yaml updated")

    def test_offers_at_most_ten(self):
        for i in range(15):
            state.record(self.tmp / "t", {"user": ("", f"u{i}")}, "")
        self.assertEqual(state.recent()["user"], [f"u{i}" for i in range(14, 4, -1)])

    def test_damaged_lines_are_skipped(self):
        state.log_path().parent.mkdir(parents=True)
        state.log_path().write_text(
            'not json\n[1]\n{"changes": 5}\n{"changes": {"user": "x"}}\n'
            '{"changes": {"user": ["", 7]}}\n{"changes": {"user": ["", "ok"]}}\n', encoding="utf-8")
        self.assertEqual(state.recent()["user"], ["ok"])

    def test_a_log_that_cannot_be_written(self):
        (self.tmp / "state").write_text("a file where the folder should be")
        self.assertFalse(state.record(self.tmp / "t", {"user": ("", "x")}, ""))
        self.assertEqual(state.recent()["user"], [])


if __name__ == "__main__":
    unittest.main()
