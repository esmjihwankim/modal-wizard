"""The window: the traces and their text fields, the values to write, and Save.

gps2loc runs on a thread of its own and reports through a queue that a timer
empties, so the window never waits on the map server.
"""

from __future__ import annotations

import os
import queue
import signal
import sys
import threading
from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, Qt, QTimer
from PySide6.QtGui import QBrush, QCloseEvent, QColor, QFont, QFontDatabase, QIcon, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QGridLayout,
    QGroupBox,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QPushButton,
    QSizePolicy,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import checksums, meta, state
from . import gps as gpsfill
from .meta import FIELDS, ChangedOnDisk, Meta, MetaError

INFO, WARN, ERROR = "info", "warning", "error"
# Mid tones, legible on light and dark backgrounds alike.
BLUE, GREEN, ORANGE, RED = "#1c7ed6", "#2f9e44", "#e8590c", "#e03131"
_LOG_COLORS = {WARN: ORANGE, ERROR: RED}

TRACE, DURATION = 0, 1
COLUMN = {name: 2 + i for i, name in enumerate(FIELDS)}
GPS = 2 + len(FIELDS)
STATUS = GPS + 1
_HEADERS = ["trace", "duration", *FIELDS, "GPS label", "status"]

_YES = QMessageBox.StandardButton.Yes
_CHECKED, _UNCHECKED = Qt.CheckState.Checked, Qt.CheckState.Unchecked
_CHANGED_ON_DISK = "not saved: meta.yaml changed since it was read; press Reload"

Changes = dict[str, tuple[str, str]]          # field: (old value, new value)


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return ""
    minutes, secs = divmod(round(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02d}:{secs:02d}" if hours else f"{minutes}:{secs:02d}"


def _where(traces: list[Path]) -> str:
    """The line above the table: how many traces, and where."""
    if len(traces) == 1:
        return f"1 trace: {traces[0]}"
    try:
        folder = os.path.commonpath([str(trace.absolute().parent) for trace in traces])
    except ValueError:
        return _count(len(traces), "trace")
    return f"{_count(len(traces), 'trace')} in {folder}"


class _NoWheel(QObject):
    """Keeps the mouse wheel from changing a field's value, and so from ticking it."""

    def eventFilter(self, watched: QObject, event: QEvent) -> bool:
        return event.type() == QEvent.Type.Wheel


@dataclass
class _Row:
    """A trace in the table."""

    trace: Path
    item: QTreeWidgetItem
    meta: Meta | None = None
    error: str = ""             # why its meta.yaml cannot be changed
    ticked: bool = True
    status: str = ""            # what the last Save did with it
    color: str = ""


@dataclass
class _Field:
    """A text field of the form."""

    name: str
    tick: QCheckBox
    combo: QComboBox
    baseline: str = ""          # what it shows while untouched


class Window(QMainWindow):
    """The traces and their fields above, the values to write below, and Save."""

    def __init__(self, traces: list[Path], fill_gps: bool = False) -> None:
        super().__init__()
        self.inbox: queue.Queue[tuple[str, object]] = queue.Queue()
        self.guesses: dict[Path, gpsfill.Guess] | None = None
        self.locating = False                     # gps2loc is at work
        self.recent = state.recent()
        self.no_wheel = _NoWheel(self)

        self.setWindowTitle("wmeta")
        self.setWindowIcon(QIcon.fromTheme("document-properties"))
        self.resize(1100, 760)

        # The traces.
        self.where = QLabel(_where(traces))
        self.where.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        tick_all = QPushButton("Tick all")
        tick_all.clicked.connect(lambda: self._tick_all(True))
        tick_none = QPushButton("Tick none")
        tick_none.clicked.connect(lambda: self._tick_all(False))

        self.table = QTreeWidget()
        self.table.setHeaderLabels(_HEADERS)
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setAlternatingRowColors(True)
        header = self.table.header()
        header.setSectionResizeMode(QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)
        self.bold = QFont(self.table.font())
        self.bold.setBold(True)
        self.order: list[_Row] = []
        for index, trace in enumerate(traces):
            item = QTreeWidgetItem([trace.name] + [""] * (len(_HEADERS) - 1))
            item.setData(TRACE, Qt.ItemDataRole.UserRole, index)
            item.setToolTip(TRACE, str(trace))
            item.setTextAlignment(DURATION, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.order.append(_Row(trace, item))
        self.rows = {row.trace: row for row in self.order}
        self.table.addTopLevelItems([row.item for row in self.order])
        self.table.setColumnHidden(GPS, True)
        self.table.itemChanged.connect(self._item_changed)

        # The values to write.
        self.form = QGroupBox()
        grid = QGridLayout(self.form)
        grid.setColumnStretch(1, 1)
        self.gps_box = QCheckBox("Fill location from GPS (gps2loc)")
        self.gps_box.setToolTip(
            "On Save, set the location of every ticked trace that gps2loc can name, replacing "
            "what is there. A trace it cannot name keeps its location.")
        self.uncertain_box = QCheckBox("also uncertain labels (ambig, lowgps)")
        self.uncertain_box.setToolTip(
            "Also write the labels gps2loc marks as guesses: another street or place fits "
            "almost as well (ambig), or the GPS fixes are few or imprecise (lowgps).")
        self.fields: dict[str, _Field] = {}
        line = 0
        for name in FIELDS:
            tick = QCheckBox(name)
            tick.setToolTip(f"Write {name} into the ticked traces. Typing a value ticks it; "
                            "untick it to keep each trace's own value. Ticked and empty "
                            "clears it.")
            field = _Field(name, tick, self._combo())
            self.fields[name] = field
            grid.addWidget(tick, line, 0)
            grid.addWidget(field.combo, line, 1)
            field.combo.lineEdit().textEdited.connect(lambda _text, f=field: self._edited(f))
            field.combo.textActivated.connect(lambda _text, f=field: self._edited(f))
            tick.clicked.connect(lambda checked, f=field: self._tick_clicked(f, checked))
            line += 1
            if name == "location":
                gps_line = QHBoxLayout()
                gps_line.addWidget(self.gps_box)
                gps_line.addSpacing(16)
                gps_line.addWidget(self.uncertain_box)
                gps_line.addStretch(1)
                grid.addLayout(gps_line, line, 1)
                line += 1
        self.gps_box.clicked.connect(self._gps)
        self.uncertain_box.clicked.connect(lambda _checked: self._refresh())

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.log.setPlaceholderText("Messages and errors appear here.")

        self.reload_button = QPushButton("Reload")
        self.reload_button.setToolTip("Read every meta.yaml again.")
        self.reload_button.clicked.connect(self._reload)
        self.summary = QLabel(" ")
        self.save_button = QPushButton("Save")
        self.save_button.setDefault(True)
        self.save_button.clicked.connect(self._save)

        top = QHBoxLayout()
        top.addWidget(self.where, 1)
        top.addWidget(tick_all)
        top.addWidget(tick_none)
        bottom = QHBoxLayout()
        bottom.addWidget(self.reload_button)
        bottom.addStretch(1)
        bottom.addWidget(self.summary)
        bottom.addSpacing(8)
        bottom.addWidget(self.save_button)
        central = QWidget()
        layout = QVBoxLayout(central)
        layout.addLayout(top)
        layout.addWidget(self.table, 3)
        layout.addWidget(self.form)
        layout.addWidget(self.log, 1)
        layout.addLayout(bottom)
        self.setCentralWidget(central)

        self.timer = QTimer(self)               # always running, which also lets Ctrl-C through
        self.timer.timeout.connect(self._poll)
        self.timer.start(150)

        self._read()
        self._lists()
        self.gps_box.setChecked(fill_gps)
        self._gps(fill_gps)

    # Building blocks.

    def _combo(self) -> QComboBox:
        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        combo.setCompleter(None)                # its inline completion turns "walk" into "Walking"
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        combo.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        combo.lineEdit().setClearButtonEnabled(True)
        for widget in (combo, combo.lineEdit()):
            widget.installEventFilter(self.no_wheel)
        return combo

    def _say(self, level: str, text: str) -> None:
        """A line for the log pane."""
        line = f"{datetime.now():%H:%M:%S}  {text}"
        color = _LOG_COLORS.get(level)
        if color:
            escaped = line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            self.log.appendHtml(f'<span style="color:{color}">{escaped}</span>')
        else:
            self.log.appendPlainText(line)

    def _ticked_rows(self) -> list[_Row]:
        return [row for row in self.order if row.ticked and row.meta is not None]

    # Reading.

    def _read(self) -> None:
        """Read every meta.yaml again."""
        self.table.blockSignals(True)
        for row in self.order:
            try:
                row.meta, row.error = meta.load(row.trace), ""
            except MetaError as exc:
                row.meta, row.error = None, str(exc)
            item = row.item
            if row.meta is None:
                row.ticked = False
                item.setCheckState(TRACE, _UNCHECKED)
                item.setDisabled(True)
                item.setText(DURATION, "")
            else:
                item.setDisabled(False)
                item.setCheckState(TRACE, _CHECKED if row.ticked else _UNCHECKED)
                item.setText(DURATION, _duration(row.meta.duration))
        self.table.blockSignals(False)

    def _lists(self) -> None:
        """Offer in each field's list the values the traces have, then those written lately."""
        metas = [row.meta for row in self.order if row.meta is not None]
        for field in self.fields.values():
            seen = Counter(m.values[field.name] for m in metas if m.values[field.name])
            items = [value for value, _n in seen.most_common()]
            items += [value for value in self.recent.get(field.name, []) if value not in items]
            combo = field.combo
            text = combo.currentText()
            combo.blockSignals(True)
            combo.clear()
            combo.addItems(items)
            combo.setCurrentIndex(-1)
            combo.setEditText(text)
            combo.blockSignals(False)

    def _baselines(self) -> None:
        """What each untouched field shows: the value the ticked traces share."""
        metas = [row.meta for row in self._ticked_rows()]
        for field in self.fields.values():
            values = Counter(m.values[field.name] for m in metas)
            if len(values) > 1:
                field.baseline, hint = "", f"{len(values)} different values"
            elif values:
                field.baseline = next(iter(values))
                hint = "" if field.baseline else "empty"
            else:
                field.baseline, hint = "", ""
            if field.name == "location" and self.gps_box.isChecked():
                continue                          # it says "from GPS" meanwhile
            field.combo.lineEdit().setPlaceholderText(hint)
            if not field.tick.isChecked():
                field.combo.setEditText(field.baseline)

    # What Save would do.

    def _edits(self) -> dict[str, str]:
        """The ticked fields and the values they write, as far as they can be written."""
        edits = {}
        for field in self.fields.values():
            if not field.tick.isChecked() or (field.name == "location" and self.gps_box.isChecked()):
                continue
            text = field.combo.currentText()
            try:
                text = meta.clean(text)
            except ValueError:
                pass                              # Save says what is wrong with it
            edits[field.name] = text
        return edits

    def _changes(self, edits: dict[str, str]) -> dict[Path, Changes]:
        """What Save would change in each ticked trace: its values, the edits on top, then GPS."""
        guesses = self.guesses if self.gps_box.isChecked() else None
        uncertain = self.uncertain_box.isChecked()
        plan: dict[Path, Changes] = {}
        for row in self._ticked_rows():
            now = row.meta.values
            new = {**now, **edits}
            if guesses is not None:
                label = gpsfill.usable(guesses.get(row.trace), uncertain)
                if label:
                    new["location"] = label
            diff = {name: (now[name], new[name]) for name in FIELDS if new[name] != now[name]}
            if diff:
                plan[row.trace] = diff
        return plan

    def _refresh(self) -> None:
        """Show what Save would write: in the table, beside the button, and on it."""
        plan = self._changes(self._edits())
        gps_on = self.gps_box.isChecked()
        self.table.blockSignals(True)
        for row in self.order:
            self._show(row, plan.get(row.trace, {}), gps_on)
        self.table.blockSignals(False)
        ticked = len(self._ticked_rows())
        self.form.setTitle("No trace is ticked" if not ticked else
                           "Write to the ticked trace" if ticked == 1 else
                           f"Write to the {ticked} ticked traces")
        waiting = gps_on and self.locating
        if waiting:
            self.summary.setText("Waiting for gps2loc …")
        elif plan:
            self.summary.setText(f"Save changes {_count(len(plan), 'file')}")
        else:
            self.summary.setText("Nothing to save")
        self.save_button.setEnabled(bool(plan) and not waiting)

    def _show(self, row: _Row, diff: Changes, gps_on: bool) -> None:
        item = row.item
        for name, column in COLUMN.items():
            now = row.meta.values[name] if row.meta is not None else ""
            if name in diff:
                new = diff[name][1]
                item.setText(column, new or "(cleared)")
                item.setToolTip(column, f"Save writes '{new}'; now '{now}'")
                item.setForeground(column, QBrush(QColor(BLUE)))
                item.setFont(column, self.bold)
            else:
                item.setText(column, now)
                item.setToolTip(column, now)
                item.setForeground(column, QBrush())
                item.setFont(column, self.table.font())
        if gps_on:
            text, tip, color = self._gps_cell(row)
            item.setText(GPS, text)
            item.setToolTip(GPS, tip)
            item.setForeground(GPS, QBrush(QColor(color)) if color else QBrush())
        if row.meta is None:
            status, color = f"cannot be changed: {row.error}", RED
        else:
            status, color = row.status, row.color
        item.setText(STATUS, status)
        item.setToolTip(STATUS, status)
        item.setForeground(STATUS, QBrush(QColor(color)) if color else QBrush())

    def _gps_cell(self, row: _Row) -> tuple[str, str, str]:
        """The GPS column of a row: its text, tooltip and colour."""
        if self.guesses is None:
            return ("…", "gps2loc is at work", "") if self.locating else ("", "", "")
        g = self.guesses.get(row.trace)
        if g is None:
            return "", "", ""
        flags = ", ".join(g.flags)
        if not g.label:
            gray = self.palette().color(QPalette.ColorRole.PlaceholderText).name()
            return (f"no label ({flags})" if flags else "no label"), g.detail, gray
        text = f"{g.label} [{flags}]" if flags else g.label
        if gpsfill.usable(g, self.uncertain_box.isChecked()):
            return text, "", ""
        return text, "Only a guess: tick 'also uncertain labels' to write it.", ORANGE

    # What the user does.

    def _item_changed(self, item: QTreeWidgetItem, column: int) -> None:
        """A trace was ticked or unticked."""
        if column != TRACE:
            return
        row = self.order[item.data(TRACE, Qt.ItemDataRole.UserRole)]
        ticked = item.checkState(TRACE) == _CHECKED
        if row.meta is None or ticked == row.ticked:
            return
        row.ticked = ticked
        self._baselines()
        self._refresh()

    def _tick_all(self, on: bool) -> None:
        self.table.blockSignals(True)
        for row in self.order:
            if row.meta is not None:
                row.ticked = on
                row.item.setCheckState(TRACE, _CHECKED if on else _UNCHECKED)
        self.table.blockSignals(False)
        self._baselines()
        self._refresh()

    def _edited(self, field: _Field) -> None:
        """The user typed in a field, or picked a value from its list."""
        field.tick.setChecked(field.combo.currentText() != field.baseline)
        self._refresh()

    def _tick_clicked(self, field: _Field, checked: bool) -> None:
        if not checked:
            field.combo.setEditText(field.baseline)
        self._refresh()

    def _gps(self, on: bool) -> None:
        """Fill location from GPS, or not: the box's clicks, and --gps2loc."""
        location = self.fields["location"]
        location.tick.setEnabled(not on)
        location.combo.setEnabled(not on)
        self.uncertain_box.setEnabled(on)
        self.table.setColumnHidden(GPS, not on)
        if on:
            location.tick.setChecked(False)
            location.combo.setEditText("")
            location.combo.lineEdit().setPlaceholderText("from GPS (gps2loc)")
            if self.guesses is None and not self.locating:
                self._locate()
        self._baselines()
        self._refresh()

    def _reload(self) -> None:
        if any(field.tick.isChecked() for field in self.fields.values()):
            answer = QMessageBox.question(
                self, "Read again?", "Forget the values typed below and read every meta.yaml again?")
            if answer != _YES:
                return
        for field in self.fields.values():
            field.tick.setChecked(False)
        for row in self.order:
            row.status, row.color = "", ""
        self._read()
        self._lists()
        self._baselines()
        self._refresh()
        self._say(INFO, f"Read {_count(len(self.order), 'meta.yaml file')} again.")

    # gps2loc.

    def _locate(self) -> None:
        self.locating = True
        traces = [row.trace for row in self.order]
        self._say(INFO, f"gps2loc is naming {_count(len(traces), 'trace')}. Any part of the map "
                        "not in its cache yet is downloaded first.")
        threading.Thread(target=self._locate_thread, args=(traces,), daemon=True).start()

    def _locate_thread(self, traces: list[Path]) -> None:
        """On a thread: gps2loc's labels, handed to the window."""
        try:
            guesses = gpsfill.guess(traces, lambda text: self.inbox.put(("log", text)))
        except Exception as exc:                  # a cache problem or a bug: report it, don't hang
            self.inbox.put(("failed", f"gps2loc failed: {exc}"))
        else:
            self.inbox.put(("guesses", guesses))

    def _poll(self) -> None:
        while True:
            try:
                kind, value = self.inbox.get_nowait()
            except queue.Empty:
                return
            if kind == "log":
                self._say(INFO, f"gps2loc: {value}")
            elif kind == "guesses":
                self._located(value)              # type: ignore[arg-type]
            elif kind == "failed":
                self.locating = False
                self._say(ERROR, str(value))
                self.gps_box.setChecked(False)
                self._gps(False)

    def _located(self, guesses: dict[Path, gpsfill.Guess]) -> None:
        self.guesses, self.locating = guesses, False
        named = sum(bool(g.label) for g in guesses.values())
        self._say(INFO, f"gps2loc named {named} of {_count(len(guesses), 'trace')}.")
        dates = sorted({g.map_date for g in guesses.values() if g.map_date})
        if dates:
            self._say(INFO, "Map data from OpenStreetMap (openstreetmap.org/copyright), "
                            f"as of {' and '.join(dates)}.")
        self._refresh()

    # Saving.

    def _save(self) -> None:
        """Check what would be written, ask, write it, and read everything again."""
        if self.gps_box.isChecked() and self.locating:
            return
        edits: dict[str, str] = {}
        for field in self.fields.values():
            if not field.tick.isChecked() or (field.name == "location" and self.gps_box.isChecked()):
                continue
            try:
                edits[field.name] = meta.clean(field.combo.currentText())
            except ValueError as exc:
                QMessageBox.warning(self, "Cannot save",
                                    f"The value of {field.name} cannot be written: {exc}.")
                return
        for row in self.order:
            row.status, row.color = "", ""
        ready: list[tuple[_Row, Changes, str, str]] = []
        left: list[_Row] = []
        for trace, diff in self._changes(edits).items():
            row = self.rows[trace]
            assert row.meta is not None
            try:
                meta.check(trace, row.meta.raw)
                text = meta.patch_fields(row.meta.raw.decode("utf-8"),
                                         {name: new for name, (_old, new) in diff.items()})
            except ChangedOnDisk:
                row.status, row.color = _CHANGED_ON_DISK, RED
            except (MetaError, ValueError) as exc:
                row.status, row.color = f"not saved: {exc}", RED
            else:
                note = checksums.update(trace, row.meta.raw, text.encode("utf-8"), write=False)
                ready.append((row, diff, text, note))
                continue
            left.append(row)
        if not ready:
            if left:
                self._say(WARN, f"Nothing written: {_count(len(left), 'trace')} cannot be "
                                "changed, see the status column.")
            else:
                self._say(INFO, "Nothing to write.")
            self._refresh()
            return
        if not self._confirm(ready, left):
            self._say(INFO, "Nothing written.")
            self._refresh()
            return
        self._write(ready, len(left))

    def _confirm(self, ready: list[tuple[_Row, Changes, str, str]], left: list[_Row]) -> bool:
        lines = []
        for name in FIELDS:
            pairs = [diff[name] for _row, diff, _text, _note in ready if name in diff]
            if not pairs:
                continue
            if name == "location" and self.gps_box.isChecked():
                replaced = sum(bool(old) for old, _new in pairs)
                also = f", {replaced} of them replace a location" if replaced else ""
                lines.append(f"location from GPS ({len(pairs)}{also})")
                continue
            for value, n in Counter(new for _old, new in pairs).items():
                lines.append(f"{name} → '{value}' ({n})" if value else f"{name} cleared ({n})")
        notes = Counter(note for _row, _diff, _text, note in ready)
        text = f"Write {_count(len(ready), 'meta.yaml file')}?\n\n" + "\n".join(lines)
        text += "\n\n" + "\n".join(f"{note} ({n})" for note, n in notes.items())
        if left:
            text += (f"\n\nNot written: {_count(len(left), 'trace')} that cannot be changed "
                     "(see the status column).")
        return QMessageBox.question(self, "Save", text) == _YES

    def _write(self, ready: list[tuple[_Row, Changes, str, str]], left: int) -> None:
        written = failed = unlogged = 0
        notes: Counter[str] = Counter()
        for row, diff, text, _note in ready:
            assert row.meta is not None
            try:
                data = meta.write(row.trace, row.meta.raw, text)
            except ChangedOnDisk:
                row.status, row.color = _CHANGED_ON_DISK, RED
                failed += 1
                continue
            except (MetaError, OSError) as exc:
                row.status, row.color = f"not saved: {exc}", RED
                failed += 1
                continue
            written += 1
            note = checksums.update(row.trace, row.meta.raw, data)
            notes[note] += 1
            if not state.record(row.trace, diff, note):
                unlogged += 1
            row.status = f"saved; {note}"
            row.color = GREEN if note in checksums.FINE else ORANGE
        self._say(INFO, f"Wrote {_count(written, 'meta.yaml file')}.")
        for note, n in notes.items():
            self._say(INFO if note in checksums.FINE else WARN, f"{note} ({n})")
        if failed or left:
            self._say(ERROR, f"{_count(failed + left, 'trace')} not written: see the status column.")
        if unlogged:
            self._say(WARN, f"{_count(unlogged, 'change')} could not be added to the change log "
                            f"{state.log_path()}.")
        for field in self.fields.values():
            field.tick.setChecked(False)
        self.recent = state.recent()
        self._read()
        self._lists()
        self._baselines()
        self._refresh()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._changes(self._edits()):
            answer = QMessageBox.question(
                self, "Close without saving?", "Nothing has been written yet. Close anyway?")
            if answer != _YES:
                event.ignore()
                return
        event.accept()


def main(traces: list[Path], gps: bool = False) -> int:
    """Open the window for ``traces``; returns the exit code."""
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("wmeta")
    app.setDesktopFileName("wmeta")
    window = Window(traces, fill_gps=gps)
    window.show()
    # Ctrl-C in the terminal closes the window, asking first if something is not saved.
    signal.signal(signal.SIGINT, lambda *_: window.close())
    return app.exec()
