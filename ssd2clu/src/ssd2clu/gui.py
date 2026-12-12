"""The window: ``ssd2clu --gui``, or ``ssd2clu-gui``.

Checks and transfers run on threads of their own and report through a queue
that a timer empties, so the window never waits on rsync or ssh.
"""

from __future__ import annotations

import os
import queue
import signal
import sys
import threading
from datetime import datetime
from pathlib import Path

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QBrush, QCloseEvent, QColor, QFontDatabase, QIcon, QPalette
from PySide6.QtWidgets import (
    QApplication,
    QCheckBox,
    QComboBox,
    QFileDialog,
    QGridLayout,
    QHBoxLayout,
    QHeaderView,
    QLabel,
    QMainWindow,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QSizePolicy,
    QSpinBox,
    QSplitter,
    QTreeWidget,
    QTreeWidgetItem,
    QVBoxLayout,
    QWidget,
)

from . import fmt, state
from .destination import Destination, DestinationError, parse
from .scan import NEW, PRESENT, RESUME, Plan, SourceError, scan
from .transfer import (CHECKING, DEBUG, DONE, ERROR, FAILED, INFO, MAX_JOBS, SENDING, STOPPED,
                       VERIFYING, WAITING, WARN, Event, FolderChange, Progress, Summary, Transfer)

_SHOWN = {
    NEW: "new",
    RESUME: "new: resumes an unfinished copy",
    PRESENT: "already there, skipped",
    WAITING: "waiting",
    SENDING: "sending",
    CHECKING: "checking",
    VERIFYING: "verifying checksums",
    DONE: "sent",
    FAILED: "failed",
    STOPPED: "not finished: resumes next time",
}
# Mid tones, legible on light and dark backgrounds alike.
_COLORS = {DONE: "#2f9e44", FAILED: "#e03131", STOPPED: "#e8590c",
           SENDING: "#1c7ed6", CHECKING: "#1c7ed6", VERIFYING: "#1c7ed6"}
_LOG_COLORS = {WARN: "#e8590c", ERROR: "#e03131"}


class Window(QMainWindow):
    """Source and destination, the folders and their status, progress and a log."""

    def __init__(self, settings: state.Settings, source: str | None = None,
                 dest: str | None = None, check: bool = True) -> None:
        super().__init__()
        self.settings = settings
        self.inbox: queue.Queue[tuple] = queue.Queue()
        self.transfer: Transfer | None = None
        self.items: dict[str, QTreeWidgetItem] = {}
        self.shown: dict[str, str] = {}               # status shown for each folder
        self.run_log: state.RunLog | None = None
        self.working = False                          # a check or a transfer is running
        self.closing = False

        self.setWindowTitle("ssd2clu")
        self.setWindowIcon(QIcon.fromTheme("drive-removable-media"))
        self.resize(960, 720)

        self.source = self._combo(settings.recent_sources, source or settings.source,
                                  "The folder to send from, e.g. /media/you/ssd/traces")
        self.dest = self._combo(settings.recent_dests, dest or settings.dest,
                                "host:/path on the cluster, or a folder on this machine")
        self.source_browse = QPushButton("Browse…")
        self.source_browse.clicked.connect(lambda: self._browse(self.source, "Send from"))
        self.dest_browse = QPushButton("Browse…")
        self.dest_browse.setToolTip("Pick a folder on this machine. For a server, type "
                                    "host:/path in the box.")
        self.dest_browse.clicked.connect(lambda: self._browse(self.dest, "Send to"))

        self.jobs = QSpinBox()
        self.jobs.setRange(1, MAX_JOBS)
        self.jobs.setValue(settings.jobs)
        self.jobs.setToolTip("rsync streams running at once. More of them help on fast "
                             "networks and with many small files.")
        self.verify = QCheckBox("Verify checksums")
        self.verify.setChecked(settings.verify)
        self.verify.setToolTip("Before a folder is moved into place, read both copies once more "
                               "and compare checksums. Slower; rsync checks every file it "
                               "sends in any case.")
        self.check_button = QPushButton("Check")
        self.check_button.setToolTip("See which folders are new, without sending anything.")
        self.check_button.clicked.connect(lambda: self._begin(send=False))
        self.send_button = QPushButton("Send new folders")
        self.send_button.setDefault(True)
        self.send_button.clicked.connect(lambda: self._begin(send=True))
        self.stop_button = QPushButton("Stop")
        self.stop_button.setToolTip("Stop now. Folders not finished resume next time.")
        self.stop_button.clicked.connect(self._stop)

        self.bar = QProgressBar()
        self.bar.setRange(0, 1000)
        self.bar.setFormat("")
        self.stats = QLabel(" ")
        self.summary = QLabel(" ")

        self.table = QTreeWidget()
        self.table.setHeaderLabels(["Folder", "Size", "Status"])
        self.table.setRootIsDecorated(False)
        self.table.setUniformRowHeights(True)
        self.table.setAlternatingRowColors(True)
        header = self.table.header()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        header.setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        header.setStretchLastSection(True)

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.SystemFont.FixedFont))
        self.log.setPlaceholderText("Messages and errors appear here.")

        form = QGridLayout()
        form.addWidget(QLabel("From"), 0, 0)
        form.addWidget(self.source, 0, 1)
        form.addWidget(self.source_browse, 0, 2)
        form.addWidget(QLabel("To"), 1, 0)
        form.addWidget(self.dest, 1, 1)
        form.addWidget(self.dest_browse, 1, 2)
        form.setColumnStretch(1, 1)

        controls = QHBoxLayout()
        controls.addWidget(QLabel("Parallel streams"))
        controls.addWidget(self.jobs)
        controls.addSpacing(16)
        controls.addWidget(self.verify)
        controls.addStretch(1)
        controls.addWidget(self.check_button)
        controls.addWidget(self.send_button)
        controls.addWidget(self.stop_button)

        folders = QWidget()
        box = QVBoxLayout(folders)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(self.summary)
        box.addWidget(self.table)
        messages = QWidget()
        box = QVBoxLayout(messages)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(QLabel("Log"))
        box.addWidget(self.log)
        splitter = QSplitter(Qt.Orientation.Vertical)
        splitter.addWidget(folders)
        splitter.addWidget(messages)
        splitter.setStretchFactor(0, 3)
        splitter.setStretchFactor(1, 2)
        splitter.setChildrenCollapsible(False)

        central = QWidget()
        layout = QVBoxLayout(central)
        layout.addLayout(form)
        layout.addLayout(controls)
        layout.addWidget(self.bar)
        layout.addWidget(self.stats)
        layout.addWidget(splitter, 1)
        self.setCentralWidget(central)

        self.source.currentTextChanged.connect(self._stale)
        self.dest.currentTextChanged.connect(self._stale)
        self.timer = QTimer(self)
        self.timer.timeout.connect(self._poll)
        self.timer.start(150)
        self._working(False)
        self._stale()
        here = self.source.currentText().strip()
        if check and here and self.dest.currentText().strip():
            if os.path.isdir(here):
                QTimer.singleShot(200, lambda: self._begin(send=False))
            else:
                self._say(INFO, f"{here} is not there. Is the drive mounted? Press Check "
                                "once it is.")

    # Building blocks.

    def _combo(self, items: list[str], text: str, hint: str) -> QComboBox:
        combo = QComboBox()
        combo.setEditable(True)
        combo.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        combo.addItems(items)
        combo.setCurrentText(text)
        line = combo.lineEdit()
        line.setPlaceholderText(hint)
        line.setClearButtonEnabled(True)
        return combo

    def _refill(self, combo: QComboBox, items: list[str], text: str) -> None:
        combo.blockSignals(True)
        combo.clear()
        combo.addItems(items)
        combo.setCurrentText(text)
        combo.blockSignals(False)

    def _browse(self, combo: QComboBox, title: str) -> None:
        start = combo.currentText().strip()
        if not os.path.isdir(start):
            media = Path("/media") / os.environ.get("USER", "")
            start = str(media) if media.is_dir() else str(Path.home())
        chosen = QFileDialog.getExistingDirectory(self, title, start)
        if chosen:
            combo.setCurrentText(chosen)

    def _say(self, level: str, text: str) -> None:
        """A line for the log pane and, during a transfer, the log file."""
        if self.run_log is not None:
            self.run_log.write(level, text)
        if level == DEBUG:
            return
        line = f"{datetime.now():%H:%M:%S}  {text}"
        color = _LOG_COLORS.get(level)
        if color:
            escaped = line.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
            self.log.appendHtml(f'<span style="color:{color}">{escaped}</span>')
        else:
            self.log.appendPlainText(line)

    def _working(self, busy: bool) -> None:
        self.working = busy
        for widget in (self.source, self.dest, self.source_browse, self.dest_browse, self.jobs,
                       self.verify, self.check_button, self.send_button):
            widget.setEnabled(not busy)
        self.stop_button.setEnabled(busy and self.transfer is not None)

    def _stale(self) -> None:
        """The paths changed: what the table shows no longer applies."""
        if self.working:
            return
        self.table.clear()
        self.items, self.shown = {}, {}
        self.summary.setText("Press Check to see which folders are new, or Send to send them.")

    # Checking and sending.

    def _begin(self, send: bool) -> None:
        if self.working:
            return
        source = self.source.currentText().strip()
        text = self.dest.currentText().strip()
        if not source or not text:
            self._say(ERROR, "Choose a folder to send from, and where to send it.")
            return
        try:
            dest = parse(text)
        except DestinationError as exc:
            self._say(ERROR, str(exc))
            return
        self._working(True)
        self._say(INFO, f"Checking which folders {dest} has already …")
        threading.Thread(target=self._check, args=(source, dest, send), daemon=True).start()

    def _check(self, source: str, dest: Destination, send: bool) -> None:
        """On a thread: list the folders, then hand the plan to the window."""
        try:
            self.inbox.put(("plan", scan(Path(source), dest), send))
        except (SourceError, DestinationError) as exc:
            self.inbox.put(("failed", str(exc)))
        except Exception as exc:                   # a bug: report it rather than hang
            self.inbox.put(("failed", f"unexpected error: {exc!r}"))

    def _planned(self, plan: Plan, send: bool) -> None:
        self._show(plan)
        for note in plan.notes:
            self._say(WARN, note)
        if not send:
            self._say(INFO, self.summary.text() + ".")
            self._working(False)
            return
        if not plan.to_send:
            self._say(INFO, "Nothing to send: the destination has every folder.")
            self._remember(plan)
            self._working(False)
            return
        if not plan.exists:
            answer = QMessageBox.question(
                self, "Create the destination?",
                f"{plan.dest} does not exist yet.\n\nCreate it and send "
                f"{fmt.count(len(plan.to_send), 'folder')} there?")
            if answer != QMessageBox.StandardButton.Yes:
                self._say(INFO, "Nothing sent.")
                self._working(False)
                return
        self._remember(plan)
        self._start(plan)

    def _remember(self, plan: Plan) -> None:
        try:
            state.remember(self.settings, str(plan.source), plan.dest, self.jobs.value(),
                           self.verify.isChecked())
        except OSError as exc:
            self._say(WARN, f"Cannot save the settings: {exc}")
        self._refill(self.source, self.settings.recent_sources, self.settings.source)
        self._refill(self.dest, self.settings.recent_dests, self.settings.dest)

    def _start(self, plan: Plan) -> None:
        self.run_log = state.RunLog()
        self.run_log.write(INFO, f"From {plan.source} to {plan.dest}, "
                                 f"{fmt.count(self.jobs.value(), 'stream')}, "
                                 f"verify {'on' if self.verify.isChecked() else 'off'}.")
        self.transfer = Transfer(plan, jobs=self.jobs.value(), verify=self.verify.isChecked(),
                                 emit=lambda event: self.inbox.put(("event", event)))
        self.bar.setValue(0)
        self.bar.setFormat("0%")
        self._working(True)
        threading.Thread(target=self._run, args=(self.transfer,), daemon=True).start()

    def _run(self, transfer: Transfer) -> None:
        """On a thread: the transfer itself."""
        try:
            result: Summary | Exception = transfer.run()
        except Exception as exc:                   # a bug: report it rather than hang
            result = exc
        self.inbox.put(("done", result))

    def _stop(self) -> None:
        if self.transfer is not None:
            self._say(INFO, "Stopping. Folders not finished stay staged and resume next time.")
            self.transfer.stop()
            self.stop_button.setEnabled(False)

    # What the threads report.

    def _poll(self) -> None:
        while True:
            try:
                message = self.inbox.get_nowait()
            except queue.Empty:
                break
            kind = message[0]
            if kind == "event":
                self._event(message[1])
            elif kind == "plan":
                self._planned(message[1], message[2])
            elif kind == "failed":
                self._say(ERROR, message[1])
                self._working(False)
            elif kind == "done":
                self._done(message[1])
        if self.transfer is not None:
            self._progress(self.transfer.snapshot())

    def _event(self, event: Event) -> None:
        if isinstance(event, FolderChange):
            self._status(event.name, event.status, event.detail)
        else:
            self._say(event.level, event.text)

    def _show(self, plan: Plan) -> None:
        """Fill the table: the folders to send first, then those already there."""
        self.table.clear()
        self.items, self.shown = {}, {}
        for folder in [*plan.to_send, *plan.present]:
            item = QTreeWidgetItem([folder.name, "" if folder.state == PRESENT
                                    else fmt.size(folder.size), ""])
            item.setTextAlignment(1, Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self.items[folder.name] = item
            self._status(folder.name, folder.state)
        self.table.addTopLevelItems(list(self.items.values()))
        parts = [f"{fmt.count(len(plan.to_send), 'new folder')} to send, {fmt.size(plan.total)}"
                 if plan.to_send else "No new folders"]
        if plan.present:
            parts.append(f"{len(plan.present)} already there")
        self.summary.setText(" · ".join(parts))
        self.bar.setValue(0)
        self.bar.setFormat("")
        self.stats.setText(" ")

    def _status(self, name: str, status: str, detail: str = "") -> None:
        item = self.items.get(name)
        if item is None:
            return
        self.shown[name] = status
        text = f"failed: {detail}" if status == FAILED and detail else _SHOWN.get(status, status)
        item.setText(2, text)
        item.setToolTip(2, text)
        if status == PRESENT:
            gray = self.palette().brush(QPalette.ColorRole.PlaceholderText)
            for column in range(3):
                item.setForeground(column, gray)
        else:
            color = _COLORS.get(status)
            item.setForeground(2, QBrush(QColor(color)) if color else QBrush())

    def _progress(self, progress: Progress) -> None:
        share = progress.done / progress.total if progress.total else 0.0
        self.bar.setValue(round(share * 1000))
        self.bar.setFormat(f"{share:.0%}")
        parts = [f"{fmt.size(progress.done)} of {fmt.size(progress.total)}"]
        if progress.rate:
            parts.append(fmt.rate(progress.rate))
        if progress.eta is not None:
            parts.append(f"about {fmt.duration(progress.eta)} left")
        statuses = list(self.shown.values())
        sending = sum(s != PRESENT for s in statuses)
        parts.append(f"{statuses.count(DONE)} of {fmt.count(sending, 'folder')} sent")
        self.stats.setText(" · ".join(parts))
        for name, part in progress.folders.items():
            if self.shown.get(name) == SENDING and name in self.items:
                # All its bytes may be through while its batch still runs: not done yet.
                self.items[name].setText(2, f"sending {min(part, 0.99):.0%}")

    def _done(self, result: Summary | Exception) -> None:
        transfer, self.transfer = self.transfer, None
        if isinstance(result, Exception):
            self._say(ERROR, f"unexpected error: {result!r}")
        else:
            if transfer is not None:
                self._progress(transfer.snapshot())
            for line in result.lines():
                self._say(INFO, line)
            self.stats.setText(result.lines()[0])
        if self.run_log is not None and self.run_log.path is not None:
            self._say(INFO, f"Log file: {self.run_log.path}")
        self.run_log = None
        self._working(False)
        if self.closing:
            self.close()

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.transfer is None:
            event.accept()
            return
        if not self.closing:
            answer = QMessageBox.question(
                self, "Stop the transfer?",
                "A transfer is running. Stop it and close?\n\nFolders not finished stay "
                "staged at the destination and resume next time.")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.closing = True
            self._stop()
        event.ignore()                     # the window closes once the transfer has ended


def main(source: str | None = None, dest: str | None = None) -> int:
    """Open the window, with ``source`` and ``dest`` or the last ones used; returns the exit code."""
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName("ssd2clu")
    app.setDesktopFileName("ssd2clu")
    window = Window(state.load(), source, dest)
    window.show()
    # Ctrl-C in the terminal closes the window, asking first during a transfer.
    signal.signal(signal.SIGINT, lambda *_: window.close())
    return app.exec()
