import os
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fixtures import Case, make_files, tree                        # noqa: E402
from PySide6.QtWidgets import QApplication, QMessageBox             # noqa: E402
from ssd2clu import state                                           # noqa: E402
from ssd2clu.gui import Window                                      # noqa: E402

APP = QApplication.instance() or QApplication([])


class Gui(Case):
    def setUp(self):
        super().setUp()
        make_files(self.src, {"2026-12-01/a": 2000, "2026-12-02/b": 10, "2026-12-03/c": 5})
        make_files(self.dst, {"2026-12-03/theirs": b"theirs"})

    def window(self, **kwargs) -> Window:
        window = Window(state.load(), **kwargs)
        self.addCleanup(window.deleteLater)
        return window

    def settle(self, window: Window, timeout: float = 30) -> None:
        """Let the window's threads and timer run until it is idle again."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            APP.processEvents()
            if not window.working and window.inbox.empty():
                return
            time.sleep(0.02)
        self.fail("the window stayed busy")

    def rows(self, window: Window) -> list[tuple[str, str, str]]:
        table = window.table
        return [tuple(table.topLevelItem(i).text(c) for c in range(3))
                for i in range(table.topLevelItemCount())]

    def test_starts_with_the_saved_paths_and_checks(self):
        settings = state.Settings()
        settings.remember(str(self.src), str(self.dst), 3, True)
        state.save(settings)
        window = self.window()
        self.assertEqual(window.source.currentText(), str(self.src))
        self.assertEqual(window.dest.currentText(), str(self.dst))
        self.assertEqual((window.jobs.value(), window.verify.isChecked()), (3, True))
        deadline = time.monotonic() + 5
        while not window.items and time.monotonic() < deadline:   # the check at start
            APP.processEvents()
            time.sleep(0.02)
        self.settle(window)
        self.assertEqual([r[0] for r in self.rows(window)], ["2026-12-01", "2026-12-02",
                                                             "2026-12-03"])

    def test_drive_not_mounted(self):
        settings = state.Settings()
        settings.remember(str(self.tmp / "unplugged"), str(self.dst), 4, False)
        state.save(settings)
        window = self.window()
        self.assertIn("unplugged is not there. Is the drive mounted?", window.log.toPlainText())
        self.assertFalse(window.working)                    # no check started

    def test_check_then_send(self):
        window = self.window(source=str(self.src), dest=str(self.dst), check=False)
        window._begin(send=False)
        self.settle(window)
        self.assertEqual(self.rows(window), [("2026-12-01", "2.0 kB", "new"),
                                             ("2026-12-02", "10 B", "new"),
                                             ("2026-12-03", "", "already there, skipped")])
        self.assertEqual(window.summary.text(), "2 new folders to send, 2.0 kB · 1 already there")
        self.assertEqual(sorted(os.listdir(self.dst)), ["2026-12-03"])  # checking sends nothing

        window._begin(send=True)
        self.settle(window)
        self.assertEqual([r[2] for r in self.rows(window)], ["sent", "sent",
                                                             "already there, skipped"])
        self.assertEqual(tree(self.dst / "2026-12-01"), tree(self.src / "2026-12-01"))
        self.assertEqual(tree(self.dst / "2026-12-03"), {"theirs": b"theirs"})
        self.assertEqual((window.bar.value(), window.bar.format()), (1000, "100%"))
        self.assertRegex(window.stats.text(), r"^Sent 2 folders \(2.0 kB\) in 0:0\d")
        log = window.log.toPlainText()
        self.assertIn("Sent 2026-12-01 (2.0 kB).", log)
        self.assertIn("Log file: ", log)
        saved = state.load()
        self.assertEqual((saved.source, saved.dest), (str(self.src), str(self.dst)))
        self.assertEqual(window.dest.itemText(0), str(self.dst))         # offered next time
        self.assertTrue(window.send_button.isEnabled())

    def test_asks_before_creating_the_destination(self):
        dest = self.tmp / "new"
        window = self.window(source=str(self.src), dest=str(dest), check=False)
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.No) as ask:
            window._begin(send=True)
            self.settle(window)
        ask.assert_called_once()
        self.assertFalse(dest.exists())
        self.assertIn("Nothing sent.", window.log.toPlainText())
        with mock.patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes):
            window._begin(send=True)
            self.settle(window)
        self.assertEqual(sorted(os.listdir(dest)), ["2026-12-01", "2026-12-02", "2026-12-03"])

    def test_errors_go_to_the_log(self):
        window = self.window(source=str(self.tmp / "unplugged"), dest=str(self.dst), check=False)
        window._begin(send=True)
        self.settle(window)
        self.assertIn("does not exist. Is the drive mounted?", window.log.toPlainText())
        self.assertTrue(window.send_button.isEnabled())
        window.dest.setCurrentText("")
        window._begin(send=True)
        self.assertIn("Choose a folder to send from, and where to send it.",
                      window.log.toPlainText())

    def test_stop(self):
        self.env(FAKESSH_DELAY="30")
        window = self.window(source=str(self.src), dest=f"fakehost:{self.dst}", check=False)
        window._begin(send=True)
        deadline = time.monotonic() + 10
        while "sending" not in [r[2][:7] for r in self.rows(window)] and time.monotonic() < deadline:
            APP.processEvents()
            time.sleep(0.02)
        self.assertTrue(window.stop_button.isEnabled())
        window._stop()
        self.settle(window, timeout=10)
        self.assertEqual([r[2] for r in self.rows(window)][:2],
                         ["not finished: resumes next time"] * 2)
        self.assertEqual(sorted(os.listdir(self.dst)), ["2026-12-03"])

    def test_paths_changed_clears_the_table(self):
        window = self.window(source=str(self.src), dest=str(self.dst), check=False)
        window._begin(send=False)
        self.settle(window)
        self.assertEqual(len(self.rows(window)), 3)
        window.dest.setCurrentText(str(self.tmp / "elsewhere"))
        self.assertEqual(self.rows(window), [])


if __name__ == "__main__":
    unittest.main()
