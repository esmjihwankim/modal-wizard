"""Sending a plan: parallel rsync streams, then each folder is checked and moved into place.

The files of the folders to send are cut into batches of similar size, and
``jobs`` rsync processes, each over its own ssh connection, work through them
into the staging folder. When the last batch of a folder is through, one more
rsync over the whole folder fills in what batches of files do not carry (empty
folders, folder times) and, with ``verify``, compares the checksums of every
file. Only then is the folder renamed into place.
"""

from __future__ import annotations

import os
import re
import shlex
import signal
import subprocess
import tempfile
import threading
import time
from collections import Counter, deque
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from . import fmt
from .destination import STAGING, TEMP, DestinationError
from .scan import Folder, Plan

JOBS = 4                        # rsync streams at once, unless told otherwise
MAX_JOBS = 16
ATTEMPTS = 3                    # tries of each rsync run
BACKOFF_S = (5, 20)             # waits before the second and the third try
MIN_BATCH = 256 * 2**20         # bytes; every batch costs a new ssh connection
MAX_BATCH = 8 * 2**30
MIN_BATCH_FILES = 500
MAX_BATCH_FILES = 20_000
BATCHES_PER_JOB = 4             # a few batches per stream, so that the streams end together
RATE_WINDOW_S = 8               # the rate shown is the average over this many seconds

RSYNC_OPTIONS = (
    "-lt",                           # links as links, modification times
    "--chmod=ugo=rwX",               # with the far side's umask: rw-r--r-- files, rwxr-xr-x folders
    "--partial-dir=.rsync-partial",  # keep an interrupted file, so the next try resumes it
    f"--temp-dir={TEMP}",            # relative to the staging folder: never inside a folder
    "--timeout=300",
    "--no-h",                        # plain numbers in the progress output
)

# Exit codes of rsync that may go away when tried again: a dropped or stalled
# connection, and files that could not be read or written this time. When the
# connection fails every try, the run ends: the rest would fail the same way.
CONNECTION = frozenset({5, 10, 12, 30, 35, 255})
RETRY = CONNECTION | {11, 23}
_CODES = {
    1: "usage error", 2: "protocol incompatibility", 3: "cannot select files",
    5: "cannot start the protocol", 10: "connection error", 11: "file I/O error",
    12: "connection broken", 20: "interrupted", 23: "some files were not transferred",
    24: "some files vanished", 30: "timed out", 35: "timed out", 255: "ssh failed",
}
FATAL_RE = re.compile(r"No space left on device|Disk quota exceeded")
PROGRESS_RE = re.compile(r"\s*(\d[\d,]*)\s+\d+%")
ITEM_RE = re.compile(r"([<>ch.*][fdLDS][^ ]{9}) (.+)")     # `--out-format=%i %n`

INFO, WARN, ERROR, DEBUG = "info", "warning", "error", "debug"

WAITING = "waiting"
SENDING = "sending"
CHECKING = "checking"
VERIFYING = "verifying"
DONE = "done"
FAILED = "failed"
STOPPED = "stopped"


class TransferError(Exception):
    """rsync cannot be run on this machine; the message says why."""


@dataclass(frozen=True)
class Message:
    """A line for the log. DEBUG lines go to the log file only."""

    level: str
    text: str


@dataclass(frozen=True)
class FolderChange:
    """A folder has a new status; ``detail`` says why it failed."""

    name: str
    status: str
    detail: str = ""


Event = Message | FolderChange


@dataclass(frozen=True)
class Progress:
    """How far a transfer is.

    Attributes:
        total: bytes to send.
        done: bytes through so far.
        rate: bytes per second, averaged over the last few seconds.
        folders: for each folder being sent, the share of it through so far.
    """

    total: int
    done: int
    rate: float
    folders: dict[str, float]

    @property
    def eta(self) -> float | None:
        """Seconds left at the current rate; None while there is no rate."""
        if self.rate <= 0:
            return None
        return max(0, self.total - self.done) / self.rate


@dataclass(frozen=True)
class Summary:
    """How a transfer ended.

    Attributes:
        sent: folders now in place at the destination.
        failed: folders that could not be sent. What did arrive stays in the
            staging folder, and the next run carries on from it.
        stopped: folders left unfinished because the run was stopped.
        present: folders not sent because the destination had them already.
        bytes: total size of the folders sent.
        seconds: how long the run took.
        error: what ended the run early, if anything did.
    """

    sent: tuple[str, ...]
    failed: tuple[str, ...]
    stopped: tuple[str, ...]
    present: int
    bytes: int
    seconds: float
    error: str | None = None

    @property
    def ok(self) -> bool:
        return not (self.failed or self.stopped or self.error)

    def lines(self) -> list[str]:
        """The outcome in a few sentences."""
        out = []
        if self.sent:
            speed = f", {fmt.rate(self.bytes / self.seconds)}" if self.seconds > 0 else ""
            out.append(f"Sent {fmt.count(len(self.sent), 'folder')} ({fmt.size(self.bytes)}) "
                       f"in {fmt.duration(self.seconds)}{speed}.")
        if self.failed:
            out.append(f"Failed: {fmt.names(self.failed)}. Run again to retry; what arrived "
                       "is kept.")
        if self.stopped:
            out.append(f"Not finished: {fmt.names(self.stopped)}. Run again to resume.")
        if self.present:
            out.append(f"{fmt.count(self.present, 'folder')} already there, not sent.")
        if self.error:
            out.append(f"Ended early: {self.error}")
        if not out:
            out.append("Nothing to send.")
        return out


@dataclass
class Batch:
    """Whole files that one rsync run sends, in folder order.

    Attributes:
        paths: paths relative to the source.
        size: their total bytes.
        parts: ``[folder, bytes]`` for each folder with files here, in order.
    """

    paths: list[str] = field(default_factory=list)
    size: int = 0
    parts: list[list] = field(default_factory=list)

    @property
    def folders(self) -> list[str]:
        return [name for name, _ in self.parts]

    def add(self, folder: str, path: str, size: int) -> None:
        self.paths.append(path)
        self.size += size
        if self.parts and self.parts[-1][0] == folder:
            self.parts[-1][1] += size
        else:
            self.parts.append([folder, size])


def make_batches(folders: Sequence[Folder], jobs: int) -> list[Batch]:
    """Cut the files of ``folders`` into batches of similar size, keeping their order.

    Aims at BATCHES_PER_JOB batches per stream, so that the streams finish
    close together, within MIN_BATCH and MAX_BATCH bytes and MIN_BATCH_FILES
    and MAX_BATCH_FILES files. A file larger than a batch gets one to itself.
    """
    per = max(1, jobs) * BATCHES_PER_JOB
    total = sum(f.size for f in folders)
    count = sum(len(f.files) for f in folders)
    max_bytes = min(max(total // per, MIN_BATCH), MAX_BATCH)
    max_files = min(max(count // per, MIN_BATCH_FILES), MAX_BATCH_FILES)
    batches: list[Batch] = []
    batch = Batch()
    for folder in folders:
        for path, size in folder.files:
            if batch.paths and (batch.size + size > max_bytes or len(batch.paths) >= max_files):
                batches.append(batch)
                batch = Batch()
            batch.add(folder.name, path, size)
    if batch.paths:
        batches.append(batch)
    return batches


def check_rsync() -> None:
    """Raise TransferError unless rsync 3.1 or later is installed here."""
    try:
        out = subprocess.run(["rsync", "--version"], capture_output=True, text=True,
                             timeout=30).stdout
    except FileNotFoundError:
        raise TransferError("rsync is not installed on this machine "
                            "(on Ubuntu: sudo apt install rsync)") from None
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise TransferError(f"cannot run rsync: {exc}") from exc
    match = re.search(r"version\s+(\d+)\.(\d+)", out)
    if not match or (int(match[1]), int(match[2])) < (3, 1):
        first = out.splitlines()[0] if out else "no version"
        raise TransferError(f"rsync 3.1 or later is needed; found: {first}")


class Transfer:
    """One run that sends the folders of a plan that the destination lacks.

    ``run`` blocks until the end, so it belongs on a thread of its own;
    ``stop`` and ``snapshot`` may be called from any thread meanwhile. Events
    reach ``emit`` from several threads at once.
    """

    def __init__(self, plan: Plan, jobs: int = JOBS, verify: bool = False,
                 emit: Callable[[Event], None] | None = None) -> None:
        self.plan = plan
        self.jobs = max(1, min(jobs, MAX_JOBS))
        self.verify = verify
        self.status = {f.name: WAITING for f in plan.to_send}
        self._emit = emit or (lambda event: None)
        self._sizes = {f.name: f.size for f in plan.to_send}
        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._procs: set[subprocess.Popen] = set()
        self._batches: list[Batch] = []
        self._left: Counter[str] = Counter()         # batches not through yet, per folder
        self._suspect: set[str] = set()              # folders in a batch that failed
        self._per_folder: Counter[str] = Counter()   # bytes of their batches that are through
        self._flight: dict[int, int] = {}            # batch running -> its bytes through so far
        self._moved = 0                              # bytes rsync reported moving, for the rate
        self._samples: deque[tuple[float, int]] = deque()
        self._lists = 0
        self._tmp = Path()
        self._error: str | None = None

    def run(self) -> Summary:
        """Send everything; returns once done, stopped, or ended by an error."""
        started = time.monotonic()
        folders = self.plan.to_send
        if folders:
            try:
                check_rsync()
                self.plan.dest.prepare()
            except (TransferError, DestinationError) as exc:
                self._abort(str(exc))
            else:
                if not self.plan.exists:
                    self._say(INFO, f"Created {self.plan.dest}.")
                streams = fmt.count(self.jobs, "parallel stream")
                checks = ", verifying checksums" if self.verify else ""
                self._say(INFO, f"Sending {fmt.count(len(folders), 'folder')} "
                                f"({fmt.size(self.plan.total)}) with {streams}{checks}.")
                with tempfile.TemporaryDirectory(prefix="ssd2clu-") as tmp:
                    self._tmp = Path(tmp)
                    self._send_all(folders)
                if self._error is None:        # after a lost connection, not worth the wait
                    try:
                        self.plan.dest.cleanup()
                    except DestinationError as exc:
                        self._say(DEBUG, f"cleanup: {exc}")
        for name, status in list(self.status.items()):
            if status not in (DONE, FAILED):
                self._set(name, STOPPED)
        return self._summary(time.monotonic() - started)

    def stop(self) -> None:
        """End the run soon. Folders not finished stay staged for the next run."""
        self._stop.set()
        with self._lock:
            procs = list(self._procs)
        for proc in procs:
            _kill(proc)

    def snapshot(self) -> Progress:
        """The progress so far."""
        now = time.monotonic()
        with self._lock:
            per = Counter(self._per_folder)
            for index, through in self._flight.items():
                for name, size in self._batches[index].parts:
                    if through <= 0:
                        break
                    per[name] += min(size, through)
                    through -= size
            done = sum(size if self.status[name] == DONE else min(size, per[name])
                       for name, size in self._sizes.items())
            self._samples.append((now, self._moved))
            while len(self._samples) > 2 and now - self._samples[1][0] >= RATE_WINDOW_S:
                self._samples.popleft()
            then, moved = self._samples[0]
            rate = (self._moved - moved) / (now - then) if now - then >= 1 else 0.0
            shares = {name: min(1.0, per[name] / size) if size else 0.0
                      for name, size in self._sizes.items() if self.status[name] == SENDING}
        return Progress(total=self.plan.total, done=done, rate=rate, folders=shares)

    # The run.

    def _send_all(self, folders: list[Folder]) -> None:
        self._batches = make_batches(folders, self.jobs)
        for batch in self._batches:
            for name in batch.folders:
                self._left[name] += 1
        empty = [f.name for f in folders if not self._left[f.name]]
        if empty:
            self._finish(empty)
        todo = deque(range(len(self._batches)))
        workers = [threading.Thread(target=self._work, args=(todo,), daemon=True)
                   for _ in range(min(self.jobs, len(todo)))]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join()

    def _work(self, todo: deque[int]) -> None:
        """One stream: take batches until none are left, finishing folders on the way."""
        try:
            while not self._stop.is_set():
                with self._lock:
                    if not todo:
                        return
                    index = todo.popleft()
                batch = self._batches[index]
                ok = self._send(index, batch)
                ready: list[str] = []
                with self._lock:
                    for name in batch.folders:
                        self._left[name] -= 1
                        if not ok:
                            self._suspect.add(name)
                        if not self._left[name] and not self._stop.is_set():
                            ready.append(name)
                    suspect = [name for name in ready if name in self._suspect]
                # A batch that failed may have failed for one file of one of its
                # folders: each of them is checked on its own, once, to find out.
                if len(suspect) < len(ready):
                    self._finish([name for name in ready if name not in suspect])
                for name in suspect:
                    self._finish([name], attempts=1)
        except Exception as exc:                         # a bug: say so, and stop cleanly
            self._abort(f"internal error: {exc!r}")

    def _send(self, index: int, batch: Batch) -> bool:
        """Send one batch into the staging folder; returns whether it went through."""
        with self._lock:
            started = [self._mark(name, SENDING) for name in batch.folders
                       if self.status[name] == WAITING]
        for change in started:
            self._report(change)
        args = [*self._rsync(), "--info=progress2", f"--files-from={self._list(batch.paths)}",
                "--from0", self._source(), self.plan.dest.target(STAGING)]
        label = fmt.names(batch.folders, 2)
        ok, reason, _ = self._attempt(args, label, lambda: self._progress(index))
        with self._lock:
            self._flight.pop(index, None)
            if ok:
                for name, size in batch.parts:
                    self._per_folder[name] += size
        if not ok and not self._stop.is_set():
            self._say(WARN, f"{label}: {reason}")
        return ok

    def _finish(self, names: list[str], attempts: int = 0) -> None:
        """Check folders whose files are all through, then move them into place."""
        for name in names:
            self._set(name, VERIFYING if self.verify else CHECKING)
        # Recursive, unlike the batches: whatever they did not carry comes now.
        args = [*self._rsync(), "-r", *(["-c"] if self.verify else []), "--out-format=%i %n",
                f"--files-from={self._list(names)}", "--from0", self._source(),
                self.plan.dest.target(STAGING)]
        ok, reason, lines = self._attempt(args, fmt.names(names, 2), attempts=attempts)
        if not ok:
            if self._stop.is_set():
                return
            if len(names) > 1:                 # find out which of them is at fault
                for name in names:
                    self._finish([name], attempts=1)
                return
            self._set(names[0], FAILED, reason)
            return
        again = [m[2] for line in lines
                 if (m := ITEM_RE.fullmatch(line)) and m[1][:2] in ("<f", ">f")]
        if again:
            what = "Checksums differed, sent again" if self.verify else "Sent in the final check"
            self._say(WARN, f"{what}: {fmt.names(again)}.")
        try:
            moved = self.plan.dest.publish(names)
        except DestinationError as exc:
            for name in names:
                self._set(name, FAILED, f"not moved into place: {exc}")
            return
        for name in names:
            why = moved.get(name, "no answer")
            if why is None:
                self._set(name, DONE)
                self._say(INFO, f"Sent {name} ({fmt.size(self._sizes[name])}).")
            else:
                self._set(name, FAILED, f"not moved into place ({why}); what arrived is in "
                                        f"{STAGING}")

    def _attempt(self, args: list[str], label: str,
                 progress: Callable[[], Callable[[int], None]] | None = None,
                 attempts: int = 0) -> tuple[bool, str, list[str]]:
        """Run rsync, again after errors that may pass. Returns ok, why not, and its output.

        ``attempts`` defaults to ATTEMPTS. A connection that fails every
        attempt, or a full destination, ends the whole run.
        """
        attempts = attempts or ATTEMPTS
        lines: list[str] = []
        for attempt in range(attempts):
            code, lines = self._call(args, progress() if progress else None)
            if self._stop.is_set():
                return False, "stopped", lines
            errors = [line for line in lines if not ITEM_RE.fullmatch(line)]
            if code == 24:
                self._say(WARN, f"{label}: files vanished from the source while being sent: "
                                f"{_detail(errors)}")
            if code in (0, 24):
                return True, "", lines
            reason = f"rsync: {_CODES.get(code, f'exit code {code}')}: {_detail(errors)}"
            if any(FATAL_RE.search(line) for line in errors):
                self._abort(f"The destination is full: {_detail(errors)}")
                return False, reason, lines
            if code not in RETRY or attempt + 1 == attempts:
                if code in CONNECTION:
                    self._abort(f"Lost the connection to {self.plan.dest}: {_detail(errors)}")
                return False, reason, lines
            wait = BACKOFF_S[min(attempt, len(BACKOFF_S) - 1)]
            self._say(WARN, f"{label}: {reason}; trying again in {wait} s.")
            if self._stop.wait(wait):
                return False, "stopped", lines
        return False, "no attempt made", lines

    def _call(self, args: list[str], progress: Callable[[int], None] | None = None,
              ) -> tuple[int, list[str]]:
        """Run rsync once; returns its exit code and the lines it printed besides progress."""
        self._say(DEBUG, shlex.join(args))
        try:
            # A session of its own, so that stopping reaches its ssh too.
            proc = subprocess.Popen(args, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.STDOUT, start_new_session=True,
                                    env={**os.environ, "LC_ALL": "C"})
        except OSError as exc:
            return -1, [f"cannot run rsync: {exc}"]
        with self._lock:
            self._procs.add(proc)
        if self._stop.is_set():
            _kill(proc)
        lines: list[str] = []
        try:
            assert proc.stdout is not None
            rest = b""
            while chunk := proc.stdout.read1(1 << 16):
                *parts, rest = re.split(rb"[\r\n]", rest + chunk)
                for part in parts:
                    _take(part, lines, progress)
            _take(rest, lines, progress)
            code = proc.wait()
        finally:
            if proc.stdout is not None:
                proc.stdout.close()
            with self._lock:
                self._procs.discard(proc)
        for line in lines:
            if not ITEM_RE.fullmatch(line):
                self._say(DEBUG, line)
        return code, lines

    def _progress(self, index: int) -> Callable[[int], None]:
        """A callback for one rsync run of batch ``index``, given the bytes it has moved."""
        last = 0
        size = self._batches[index].size

        def update(moved: int) -> None:
            nonlocal last
            with self._lock:
                self._moved += max(0, moved - last)
                last = moved
                # A second try counts from 0 again; the share shown does not go back.
                self._flight[index] = max(self._flight.get(index, 0), min(moved, size))

        return update

    # Bookkeeping.

    def _rsync(self) -> list[str]:
        return ["rsync", *RSYNC_OPTIONS, *self.plan.dest.rsync_options()]

    def _source(self) -> str:
        return os.path.join(self.plan.source, "")

    def _list(self, paths: Sequence[str]) -> Path:
        """A file listing ``paths`` for ``--files-from``, NUL-separated."""
        with self._lock:
            self._lists += 1
            path = self._tmp / f"list-{self._lists}"
        path.write_bytes(b"".join(os.fsencode(p) + b"\0" for p in paths))
        return path

    def _mark(self, name: str, status: str, detail: str = "") -> FolderChange:
        """Record a folder's new status, holding the lock; returns the event to report."""
        self.status[name] = status
        return FolderChange(name, status, detail)

    def _report(self, change: FolderChange) -> None:
        self._emit(change)
        if change.status == FAILED:
            self._say(ERROR, f"{change.name}: {change.detail}")

    def _set(self, name: str, status: str, detail: str = "") -> None:
        with self._lock:
            change = self._mark(name, status, detail)
        self._report(change)

    def _say(self, level: str, text: str) -> None:
        self._emit(Message(level, text))

    def _abort(self, message: str) -> None:
        """End the whole run because of ``message``."""
        with self._lock:
            first = self._error is None
            if first:
                self._error = message
        if first:
            self._say(ERROR, message)
            self.stop()

    def _summary(self, seconds: float) -> Summary:
        def having(status: str) -> tuple[str, ...]:
            return tuple(name for name, s in self.status.items() if s == status)

        sent = having(DONE)
        return Summary(sent=sent, failed=having(FAILED), stopped=having(STOPPED),
                       present=len(self.plan.present), bytes=sum(self._sizes[n] for n in sent),
                       seconds=seconds, error=self._error)


def _take(raw: bytes, lines: list[str], progress: Callable[[int], None] | None) -> None:
    """Sort one line of rsync's output: progress goes to ``progress``, the rest to ``lines``."""
    line = raw.decode(errors="replace").strip()
    if not line:
        return
    match = PROGRESS_RE.match(line)
    if match:
        if progress:
            progress(int(match[1].replace(",", "")))
    else:
        lines.append(line)


def _detail(errors: list[str]) -> str:
    """The line of rsync's output that says best what went wrong."""
    specific = [line for line in errors if not line.startswith("rsync error:")]
    if not specific:
        return errors[-1] if errors else "no message"
    more = f" (and {len(specific) - 1} more)" if len(specific) > 1 else ""
    return specific[0] + more


def _kill(proc: subprocess.Popen) -> None:
    """Stop an rsync and its ssh, which share a process group of their own."""
    try:
        os.killpg(proc.pid, signal.SIGTERM)
    except (ProcessLookupError, PermissionError):
        pass
