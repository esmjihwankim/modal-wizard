import os
import shutil
import threading
import time
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import yaml                                                         # noqa: E402
from fixtures import RIG_META, Case, make_trace, verify             # noqa: E402
from PySide6.QtCore import QPoint, QPointF, Qt                      # noqa: E402
from PySide6.QtGui import QWheelEvent                               # noqa: E402
from PySide6.QtTest import QTest                                    # noqa: E402
from PySide6.QtWidgets import QApplication, QComboBox, QMessageBox  # noqa: E402
from wmeta import checksums, gps, state                             # noqa: E402
from wmeta.gps import Guess                                         # noqa: E402
from wmeta.gui import COLUMN, GPS, STATUS, Window                   # noqa: E402

APP = QApplication.instance() or QApplication([])
YES, NO = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.No
CHECKED, UNCHECKED = Qt.CheckState.Checked, Qt.CheckState.Unchecked
NAMES = ["2026-12-12-10-20-44", "2026-12-12-10-42-26", "2026-12-12-10-51-29"]
LABELS = {NAMES[0]: Guess("oakland.forbes-fifth", map_date="2026-12-01"),
          NAMES[1]: Guess("oakland.melwood", ("ambig",), map_date="2026-12-01"),
          NAMES[2]: Guess("", ("nogps",), "no GPS log")}


def with_values(**values: str) -> str:
    """The rig's meta.yaml with some fields filled."""
    text = RIG_META
    for name, value in values.items():
        text = text.replace(f"  {name}: ''", f"  {name}: '{value}'")
    return text


def labels(traces, log):
    log("map from the cache")
    return {trace: LABELS[trace.name] for trace in traces}


def wheel() -> QWheelEvent:
    return QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0), QPoint(0, -120),
                       Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier,
                       Qt.ScrollPhase.NoScrollPhase, False)


class Gui(Case):
    def setUp(self):
        super().setUp()
        self.root = self.tmp / "traces"
        self.traces = [
            make_trace(self.root / NAMES[0], with_values(user="jihwan", motion="walk")),
            make_trace(self.root / NAMES[1], with_values(user="jihwan", motion="bike")),
            make_trace(self.root / NAMES[2], with_values(user="jihwan", location="cmu.cicgarage")),
        ]

    def window(self, **kwargs) -> Window:
        window = Window(self.traces, **kwargs)
        self.addCleanup(window.deleteLater)
        return window

    def settle(self, window: Window, timeout: float = 10) -> None:
        """Let gps2loc's thread and the window's timer run until it is idle again."""
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            APP.processEvents()
            if not window.locating and window.inbox.empty():
                return
            time.sleep(0.02)
        self.fail("gps2loc never finished")

    def values(self, trace) -> dict:
        return yaml.safe_load((trace / "meta.yaml").read_text(encoding="utf-8"))["meta"]

    def files(self) -> list[bytes]:
        return [(trace / "meta.yaml").read_bytes() for trace in self.traces]

    def type(self, window: Window, name: str, text: str) -> None:
        """Type over a field's value, as a user does."""
        line = window.fields[name].combo.lineEdit()
        line.selectAll()
        if text:
            QTest.keyClicks(line, text)
        else:
            QTest.keyClick(line, Qt.Key.Key_Delete)

    def save(self, window: Window, answer=YES) -> mock.Mock:
        with mock.patch.object(QMessageBox, "question", return_value=answer) as ask:
            window._save()
        return ask

    def cell(self, window: Window, row: int, column: int) -> str:
        return window.table.topLevelItem(row).text(column)

    def test_shows_the_traces_and_what_they_share(self):
        window = self.window()
        self.assertEqual([self.cell(window, i, 0) for i in range(3)], NAMES)
        self.assertEqual(self.cell(window, 0, 1), "19:57")
        self.assertEqual(window.where.text(), f"3 traces in {self.root}")
        fields = window.fields
        self.assertEqual(fields["user"].combo.currentText(), "jihwan")
        self.assertEqual(fields["type"].combo.lineEdit().placeholderText(), "empty")
        self.assertEqual(fields["motion"].combo.currentText(), "")
        self.assertEqual(fields["motion"].combo.lineEdit().placeholderText(), "3 different values")
        motion = fields["motion"].combo
        self.assertEqual([motion.itemText(i) for i in range(motion.count())], ["walk", "bike"])
        self.assertFalse(any(field.tick.isChecked() for field in fields.values()))
        self.assertEqual(window.summary.text(), "Nothing to save")
        self.assertFalse(window.save_button.isEnabled())
        self.assertTrue(window.table.isColumnHidden(GPS))

    def test_unticking_traces_changes_only_what_untouched_fields_show(self):
        window = self.window()
        self.type(window, "notes", "kept")
        window.table.topLevelItem(1).setCheckState(0, UNCHECKED)
        fields = window.fields
        self.assertEqual(fields["motion"].combo.lineEdit().placeholderText(), "2 different values")
        window.table.topLevelItem(2).setCheckState(0, UNCHECKED)
        self.assertEqual(fields["motion"].combo.currentText(), "walk")
        self.assertEqual(fields["notes"].combo.currentText(), "kept")
        self.assertEqual([f.name for f in fields.values() if f.tick.isChecked()], ["notes"])
        self.assertEqual(window.form.title(), "Write to the ticked trace")
        self.assertEqual(window.summary.text(), "Save changes 1 file")
        window._tick_all(False)
        self.assertEqual(window.form.title(), "No trace is ticked")
        self.assertFalse(window.save_button.isEnabled())

    def test_typing_ticks_a_field_and_typing_it_back_unticks_it(self):
        window = self.window()
        user = window.fields["user"]
        self.type(window, "user", "alex")
        self.assertTrue(user.tick.isChecked())
        self.assertEqual(window.summary.text(), "Save changes 3 files")
        self.assertEqual(self.cell(window, 0, COLUMN["user"]), "alex")
        self.type(window, "user", "jihwan")
        self.assertFalse(user.tick.isChecked())
        self.assertFalse(window.save_button.isEnabled())

        motion = window.fields["motion"]
        self.type(window, "motion", "x")
        self.assertTrue(motion.tick.isChecked())
        self.type(window, "motion", "")                     # back to "each keeps its own"
        self.assertFalse(motion.tick.isChecked())
        motion.tick.click()                                 # ticked and empty: clears it
        self.assertEqual(window.summary.text(), "Save changes 2 files")
        self.assertEqual(self.cell(window, 0, COLUMN["motion"]), "(cleared)")
        motion.tick.click()                                 # unticked: back to each its own
        self.assertEqual(self.cell(window, 0, COLUMN["motion"]), "walk")

        user.tick.click()
        self.type(window, "user", "alex")
        user.tick.click()                                   # unticking restores the value
        self.assertEqual(user.combo.currentText(), "jihwan")

    def test_picking_from_the_list_ticks_but_the_wheel_changes_nothing(self):
        plain = QComboBox()                                 # what the wheel does unless kept out
        plain.addItems(["a", "b"])
        QApplication.sendEvent(plain, wheel())
        self.assertEqual(plain.currentText(), "b")

        window = self.window()
        motion = window.fields["motion"]
        QApplication.sendEvent(motion.combo, wheel())
        QApplication.sendEvent(motion.combo.lineEdit(), wheel())
        self.assertEqual(motion.combo.currentText(), "")
        self.assertFalse(motion.tick.isChecked())

        motion.combo.setCurrentIndex(motion.combo.findText("bike"))
        motion.combo.textActivated.emit("bike")
        self.assertTrue(motion.tick.isChecked())
        self.assertEqual(window.summary.text(), "Save changes 2 files")

    def test_save_writes_the_ticked_fields_into_the_ticked_traces(self):
        window = self.window()
        window.table.topLevelItem(2).setCheckState(0, UNCHECKED)
        self.type(window, "type", "outdoor")
        self.type(window, "notes", "it's raining")
        untouched = self.files()[2]
        ask = self.save(window)
        text = ask.call_args.args[2]
        self.assertIn("Write 2 meta.yaml files?", text)
        self.assertIn("type → 'outdoor' (2)", text)
        self.assertIn("notes → 'it's raining' (2)", text)
        self.assertIn("checksums.yaml updated (2)", text)

        expected = with_values(user="jihwan", motion="walk", type="outdoor").replace(
            "  notes: ''", "  notes: 'it''s raining'")
        self.assertEqual(self.files()[0], expected.encode())
        self.assertEqual(self.values(self.traces[1])["motion"], "bike")
        self.assertEqual(self.files()[2], untouched)
        self.assertTrue(all(verify(trace) for trace in self.traces))

        self.assertFalse(any(field.tick.isChecked() for field in window.fields.values()))
        self.assertEqual(window.fields["type"].combo.currentText(), "outdoor")
        self.assertFalse(window.save_button.isEnabled())
        self.assertEqual(self.cell(window, 0, STATUS), "saved; checksums.yaml updated")
        self.assertEqual(self.cell(window, 2, STATUS), "")
        self.assertIn("Wrote 2 meta.yaml files.", window.log.toPlainText())
        self.assertEqual(state.recent()["type"], ["outdoor"])

    def test_answering_no_writes_nothing(self):
        window = self.window()
        self.type(window, "user", "alex")
        before = self.files()
        self.save(window, NO)
        self.assertEqual(self.files(), before)
        self.assertIn("Nothing written.", window.log.toPlainText())
        self.assertTrue(window.fields["user"].tick.isChecked())

    def test_a_value_that_cannot_be_written(self):
        window = self.window()
        line = window.fields["notes"].combo.lineEdit()
        line.setText("zero​width")
        line.textEdited.emit(line.text())
        with mock.patch.object(QMessageBox, "warning") as warn, \
                mock.patch.object(QMessageBox, "question") as ask:
            window._save()
        warn.assert_called_once()
        ask.assert_not_called()
        self.assertEqual(self.files(), [(t / "meta.yaml").read_bytes() for t in self.traces])
        self.assertEqual(self.values(self.traces[0])["notes"], "")

    def test_a_file_changed_on_disk_is_left_alone(self):
        window = self.window()
        self.type(window, "user", "alex")
        changed = with_values(user="someone").encode()
        (self.traces[0] / "meta.yaml").write_bytes(changed)
        ask = self.save(window)
        self.assertIn("Write 2 meta.yaml files?", ask.call_args.args[2])
        self.assertIn("Not written: 1 trace that cannot be changed", ask.call_args.args[2])
        self.assertEqual(self.files()[0], changed)
        self.assertEqual(self.values(self.traces[1])["user"], "alex")
        self.assertIn("changed since it was read", self.cell(window, 0, STATUS))

    def test_an_unreadable_trace_is_left_out(self):
        (self.traces[1] / "meta.yaml").write_text("meta: [\n")
        window = self.window()
        item = window.table.topLevelItem(1)
        self.assertTrue(item.isDisabled())
        self.assertEqual(item.checkState(0), UNCHECKED)
        self.assertIn("cannot be changed: meta.yaml is not valid YAML", item.text(STATUS))
        self.assertEqual(window.fields["motion"].combo.lineEdit().placeholderText(),
                         "2 different values")
        self.type(window, "user", "alex")
        self.save(window)
        self.assertEqual((self.traces[1] / "meta.yaml").read_text(), "meta: [\n")
        self.assertEqual(self.values(self.traces[0])["user"], "alex")

    def test_a_stale_checksum_is_left_alone_and_reported(self):
        (self.traces[0] / "meta.yaml").write_text(with_values(user="someone"))   # edited by hand
        window = self.window()
        self.type(window, "type", "outdoor")
        ask = self.save(window)
        self.assertIn(f"{checksums.STALE} (1)", ask.call_args.args[2])
        self.assertIn(f"{checksums.UPDATED} (2)", ask.call_args.args[2])
        self.assertEqual(self.values(self.traces[0])["type"], "outdoor")
        self.assertEqual(self.cell(window, 0, STATUS), f"saved; {checksums.STALE}")
        self.assertEqual([verify(trace) for trace in self.traces], [False, True, True])

    def test_gps_fill_replaces_every_location_gps2loc_can_name(self):
        shutil.rmtree(self.traces[0])
        make_trace(self.traces[0], with_values(user="jihwan", location="cmu.tepper"))
        with mock.patch.object(gps, "guess", side_effect=labels) as run:
            window = self.window(fill_gps=True)
            self.settle(window)
        location = window.fields["location"]
        self.assertFalse(location.combo.isEnabled())
        self.assertEqual(location.combo.lineEdit().placeholderText(), "from GPS (gps2loc)")
        self.assertFalse(window.table.isColumnHidden(GPS))
        self.assertEqual(self.cell(window, 0, COLUMN["location"]), "oakland.forbes-fifth")
        self.assertEqual(self.cell(window, 1, GPS), "oakland.melwood [ambig]")
        self.assertEqual(self.cell(window, 1, COLUMN["location"]), "")
        self.assertEqual(self.cell(window, 2, GPS), "no label (nogps)")
        log = window.log.toPlainText()
        self.assertIn("gps2loc: map from the cache", log)
        self.assertIn("gps2loc named 2 of 3 traces.", log)
        self.assertIn("as of 2026-12-01.", log)

        self.type(window, "type", "outdoor")
        ask = self.save(window)
        self.assertIn("location from GPS (1, 1 of them replace a location)", ask.call_args.args[2])
        self.assertEqual(self.values(self.traces[0])["location"], "oakland.forbes-fifth")
        self.assertEqual(self.values(self.traces[1])["location"], "")              # ambig: held
        self.assertEqual(self.values(self.traces[2])["location"], "cmu.cicgarage")  # no label: kept
        self.assertEqual([self.values(t)["type"] for t in self.traces], ["outdoor"] * 3)
        self.assertTrue(all(verify(trace) for trace in self.traces))

        window.uncertain_box.click()
        self.assertEqual(window.summary.text(), "Save changes 1 file")
        self.save(window)
        self.assertEqual(self.values(self.traces[1])["location"], "oakland.melwood")
        run.assert_called_once()                             # its labels last the window's life

    def test_gps_fill_off_again_gives_the_location_field_back(self):
        with mock.patch.object(gps, "guess", side_effect=labels):
            window = self.window()
            self.type(window, "location", "somewhere.else")
            window.gps_box.click()
            self.settle(window)
        location = window.fields["location"]
        self.assertFalse(location.tick.isChecked())
        self.assertEqual(location.combo.currentText(), "")
        window.gps_box.click()
        self.assertTrue(location.combo.isEnabled())
        self.assertEqual(location.combo.lineEdit().placeholderText(), "2 different values")
        self.assertTrue(window.table.isColumnHidden(GPS))
        self.assertFalse(window.save_button.isEnabled())

    def test_save_waits_for_gps2loc_only_while_gps_fill_is_on(self):
        gate = threading.Event()
        self.addCleanup(gate.set)

        def slow(traces, log):
            gate.wait(10)
            return labels(traces, log)

        with mock.patch.object(gps, "guess", side_effect=slow) as run:
            window = self.window()
            self.type(window, "user", "alex")
            self.assertTrue(window.save_button.isEnabled())
            window.gps_box.click()
            self.assertTrue(window.locating)
            self.assertFalse(window.save_button.isEnabled())
            self.assertEqual(window.summary.text(), "Waiting for gps2loc …")
            self.assertEqual(self.cell(window, 0, GPS), "…")
            window.gps_box.click()                           # off: the rest can be saved meanwhile
            self.assertTrue(window.save_button.isEnabled())
            window.gps_box.click()                           # on again: the same run, not another
            gate.set()
            self.settle(window)
        self.assertEqual(run.call_count, 1)
        self.assertTrue(window.save_button.isEnabled())
        self.assertEqual(window.summary.text(), "Save changes 3 files")

    def test_gps2loc_failing_turns_gps_fill_off(self):
        with mock.patch.object(gps, "guess", side_effect=OSError("cannot make the cache folder")):
            window = self.window(fill_gps=True)
            self.settle(window)
        self.assertFalse(window.gps_box.isChecked())
        self.assertTrue(window.fields["location"].combo.isEnabled())
        self.assertIn("gps2loc failed: cannot make the cache folder", window.log.toPlainText())

    def test_reload_reads_again_and_asks_before_dropping_values(self):
        window = self.window()
        (self.traces[0] / "meta.yaml").write_text(with_values(user="jihwan", motion="run"))
        window._reload()
        self.assertEqual(self.cell(window, 0, COLUMN["motion"]), "run")
        self.type(window, "user", "alex")
        with mock.patch.object(QMessageBox, "question", return_value=NO) as ask:
            window._reload()
        ask.assert_called_once()
        self.assertTrue(window.fields["user"].tick.isChecked())
        with mock.patch.object(QMessageBox, "question", return_value=YES):
            window._reload()
        self.assertFalse(window.fields["user"].tick.isChecked())
        self.assertEqual(window.fields["user"].combo.currentText(), "jihwan")

    def test_closing_with_something_to_save_asks_first(self):
        window = self.window()
        with mock.patch.object(QMessageBox, "question") as ask:
            self.assertTrue(self.window().close())
        ask.assert_not_called()
        self.type(window, "user", "alex")
        with mock.patch.object(QMessageBox, "question", return_value=NO) as ask:
            self.assertFalse(window.close())
        ask.assert_called_once()
        with mock.patch.object(QMessageBox, "question", return_value=YES):
            self.assertTrue(window.close())


if __name__ == "__main__":
    unittest.main()
