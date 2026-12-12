import json
import os
import unittest
from pathlib import Path

from fixtures import Case
from ssd2clu import state
from ssd2clu.destination import Local, Remote
from ssd2clu.state import RECENT, RunLog, Settings


class SavedSettings(Case):
    def test_defaults_when_nothing_is_saved(self):
        self.assertEqual(state.load(), Settings())

    def test_round_trip(self):
        settings = Settings()
        settings.remember("/media/me/ssd/traces", "bridges:/ocean/traces", 6, True)
        path = state.save(settings)
        self.assertEqual(path, self.tmp / "state" / "ssd2clu" / "state.json")
        self.assertEqual(state.load(), settings)
        self.assertEqual(os.listdir(path.parent), ["state.json"])     # no temporary file left

    def test_recent_lists(self):
        settings = Settings()
        for i in range(RECENT + 2):
            settings.remember(f"/src{i}", f"h:/dst{i}", 4, False)
        self.assertEqual(settings.recent_sources[:2], [f"/src{RECENT + 1}", f"/src{RECENT}"])
        self.assertEqual(len(settings.recent_dests), RECENT)
        settings.remember("/src5", "h:/dst5", 4, False)
        self.assertEqual(settings.recent_sources[:2], ["/src5", f"/src{RECENT + 1}"])
        self.assertEqual(settings.recent_sources.count("/src5"), 1)

    def test_bad_files_give_defaults(self):
        path = self.tmp / "state" / "ssd2clu" / "state.json"
        path.parent.mkdir(parents=True)
        for text in ("{not json", "[]", "null"):
            with self.subTest(text=text):
                path.write_text(text)
                self.assertEqual(state.load(), Settings())
        path.write_text(json.dumps({"source": 3, "dest": "h:/x", "jobs": 99, "verify": "yes",
                                    "recent_sources": ["/a", 7, ""], "recent_dests": "h:/x"}))
        self.assertEqual(state.load(), Settings(dest="h:/x", recent_sources=["/a"]))

    def test_remember_saves_absolute_local_paths(self):
        os.chdir(self.tmp)
        self.addCleanup(os.chdir, Path(__file__).parent)
        settings = Settings()
        state.remember(settings, "src", Local(Path("dst")), 2, False)
        saved = state.load()
        self.assertEqual((saved.source, saved.dest), (str(self.tmp / "src"), str(self.tmp / "dst")))
        state.remember(settings, "src", Remote("host", "~/dst"), 2, False)
        self.assertEqual(state.load().dest, "host:~/dst")             # as written
        self.assertEqual(state.load().recent_dests, ["host:~/dst", str(self.tmp / "dst")])

    def test_relative_xdg_state_home_is_ignored(self):
        self.env(XDG_STATE_HOME="relative", HOME=str(self.tmp))
        self.assertEqual(state.home(), self.tmp / ".local" / "state" / "ssd2clu")


class Logs(Case):
    def test_writes_and_keeps_the_newest(self):
        folder = self.tmp / "state" / "ssd2clu" / "logs"
        folder.mkdir(parents=True)
        for i in range(state.KEEP_LOGS + 5):
            (folder / f"2020-01-01_{i:06d}.log").write_text("old")
        log = RunLog()
        log.write("info", "hello")
        log.write("error", "oops")
        logs = sorted(folder.glob("*.log"))
        self.assertEqual(len(logs), state.KEEP_LOGS)
        self.assertEqual(logs[0].name, "2020-01-01_000006.log")      # the oldest went
        lines = log.path.read_text().splitlines()
        self.assertRegex(lines[0], r"^\d\d:\d\d:\d\d info    hello$")
        self.assertRegex(lines[1], r"^\d\d:\d\d:\d\d error   oops$")

    def test_unwritable_log_is_ignored(self):
        self.env(XDG_STATE_HOME=str(self.tmp / "file"))
        (self.tmp / "file").write_text("in the way")
        log = RunLog()
        self.assertIsNone(log.path)
        log.write("info", "nowhere")                                   # and does not raise


if __name__ == "__main__":
    unittest.main()
