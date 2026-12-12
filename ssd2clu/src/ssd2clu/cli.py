"""Command line: ``ssd2clu [SOURCE DEST]``."""

from __future__ import annotations

import argparse
import os
import re
import shutil
import sys
import threading
from collections.abc import Sequence
from pathlib import Path

from . import __version__, fmt, state
from .destination import Destination, DestinationError, parse
from .scan import RESUME, Plan, SourceError, scan
from .transfer import (DEBUG, DONE, INFO, JOBS, MAX_JOBS, Event, Message, Progress, Summary,
                       Transfer)

_LAUNCHER = """\
[Desktop Entry]
Type=Application
Name=ssd2clu
Comment=Send new folders from a drive to a server or cluster
Exec={command}
Icon=drive-removable-media
Terminal=false
Categories=Utility;
"""


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="ssd2clu",
        description="Send the folders in SOURCE that DEST does not have yet. A folder whose "
                    "name DEST has already is skipped, and nothing is ever overwritten or "
                    "deleted. Folders go over parallel rsync streams and appear at DEST only "
                    "once complete.",
        epilog="Without SOURCE and DEST, those of the last transfer are used. They are kept in "
               "~/.local/state/ssd2clu, with a log of every transfer.")
    parser.add_argument("source", nargs="?", metavar="SOURCE",
                        help="a folder, e.g. on the SSD; each folder in it is sent whole")
    parser.add_argument("dest", nargs="?", metavar="DEST",
                        help="host:/path over ssh, or a folder on this machine")
    parser.add_argument("-j", "--jobs", type=int, metavar="N",
                        help=f"rsync streams in parallel, 1 to {MAX_JOBS} "
                             f"(default: as last time, at first {JOBS})")
    parser.add_argument("--verify", action=argparse.BooleanOptionalAction,
                        help="compare the checksums of both copies before a folder is moved "
                             "into place; reads everything once more (default: as last time, "
                             "at first off)")
    parser.add_argument("-n", "--dry-run", action="store_true",
                        help="show what would be sent, and stop")
    parser.add_argument("-y", "--yes", action="store_true", help="send without asking first")
    parser.add_argument("--gui", action="store_true", help="open the window instead")
    parser.add_argument("--install-launcher", action="store_true",
                        help="add ssd2clu to the desktop's applications menu, and stop")
    parser.add_argument("--version", action="version", version=f"ssd2clu {__version__}")
    return parser


def _log(message: str) -> None:
    print(f"ssd2clu: {message}", file=sys.stderr, flush=True)


def _remember(settings: state.Settings, source: str, dest: Destination, jobs: int,
              verify: bool) -> None:
    try:
        state.remember(settings, source, dest, jobs, verify)
    except OSError as exc:
        _log(f"warning: cannot save the settings: {exc}")


def _print_plan(plan: Plan) -> None:
    print()
    sending = plan.to_send
    if sending:
        head = ["folder", "size", "files", ""]
        rows = [[f.name, fmt.size(f.size), str(len(f.files)),
                 "resumes an unfinished copy" if f.state == RESUME else ""] for f in sending]
        widths = [max(len(row[i]) for row in [head, *rows]) for i in range(3)]
        for row in [head, *rows]:
            print(f"{row[0]:<{widths[0]}}  {row[1]:>{widths[1]}}  {row[2]:>{widths[2]}}  "
                  f"{row[3]}".rstrip())
        print()
    parts = []
    if sending:
        parts.append(f"{fmt.count(len(sending), 'folder')} to send ({fmt.size(plan.total)})")
    if plan.present:
        parts.append(f"{len(plan.present)} already there: "
                     f"{fmt.names([f.name for f in plan.present])}")
    print("; ".join(parts) + "." if parts else "The source has no folders.")
    if sending and not plan.exists:
        print(f"{plan.dest} does not exist yet; it will be created.")
    for note in plan.notes:
        print(note)


def _confirm(plan: Plan) -> bool:
    try:
        answer = input(f"Send {fmt.count(len(plan.to_send), 'folder')} "
                       f"({fmt.size(plan.total)}) to {plan.dest}? [y/N] ")
    except EOFError:
        answer = ""
    return answer.strip().lower() in ("y", "yes")


class _Console:
    """Prints a transfer's messages and, on a terminal, a progress line below them."""

    def __init__(self, log: state.RunLog) -> None:
        self.log = log
        self.tty = sys.stderr.isatty()
        self.lock = threading.Lock()
        self.showing = False

    def event(self, event: Event) -> None:
        if not isinstance(event, Message):
            return                       # folders' statuses come out as messages as well
        self.log.write(event.level, event.text)
        if event.level == DEBUG:
            return
        with self.lock:
            self._clear()
            if event.level == INFO:
                print(event.text, flush=True)
            else:
                print(f"ssd2clu: {event.level}: {event.text}", file=sys.stderr, flush=True)

    def progress(self, progress: Progress, status: dict[str, str]) -> None:
        if not self.tty:
            return
        share = progress.done / progress.total if progress.total else 1.0
        parts = [f"{share:4.0%}", f"{fmt.size(progress.done)} of {fmt.size(progress.total)}"]
        if progress.rate:
            parts.append(fmt.rate(progress.rate))
        if progress.eta is not None:
            parts.append(f"{fmt.duration(progress.eta)} left")
        done = sum(s == DONE for s in list(status.values()))
        parts.append(f"{done} of {fmt.count(len(status), 'folder')} sent")
        width = shutil.get_terminal_size().columns - 1
        with self.lock:
            sys.stderr.write("\r\033[K" + "  ".join(parts)[:width])
            sys.stderr.flush()
            self.showing = True

    def clear(self) -> None:
        with self.lock:
            self._clear()

    def _clear(self) -> None:
        if self.showing:
            sys.stderr.write("\r\033[K")
            sys.stderr.flush()
            self.showing = False


def _send(plan: Plan, jobs: int, verify: bool) -> int:
    """Run the transfer with a progress line; returns the exit code."""
    log = state.RunLog()
    log.write(INFO, f"From {plan.source} to {plan.dest}, {fmt.count(jobs, 'stream')}, "
                    f"verify {'on' if verify else 'off'}.")
    console = _Console(log)
    transfer = Transfer(plan, jobs=jobs, verify=verify, emit=console.event)
    outcome: list[Summary | BaseException] = []

    def body() -> None:
        try:
            outcome.append(transfer.run())
        except BaseException as exc:          # shown below rather than lost with the thread
            outcome.append(exc)

    thread = threading.Thread(target=body, daemon=True)
    thread.start()
    interrupted = False
    try:
        while thread.is_alive():
            thread.join(0.5)
            console.progress(transfer.snapshot(), transfer.status)
    except KeyboardInterrupt:
        interrupted = True
        console.clear()
        _log("stopping; folders not finished stay staged and resume next time")
        transfer.stop()
        thread.join()
    console.clear()

    result = outcome[0] if outcome else RuntimeError("the transfer ended without a result")
    if isinstance(result, BaseException):
        _log(f"error: {result!r}")
        log.write("error", repr(result))
        return 1
    print()
    for line in result.lines():
        print(line)
        log.write(INFO, line)
    if log.path:
        print(f"Log: {log.path}")
    if interrupted:
        return 130
    return 0 if result.ok else 1


def _desktop_quote(arg: str) -> str:
    """One argument of a desktop entry's Exec line, quoted as the specification asks."""
    if re.fullmatch(r"[\w/.+:=-]+", arg):
        return arg
    return '"' + re.sub(r'(["`$\\])', r"\\\1", arg).replace("%", "%%") + '"'


def _install_launcher() -> int:
    data = os.environ.get("XDG_DATA_HOME", "")
    apps = (Path(data) if os.path.isabs(data) else Path.home() / ".local" / "share") / "applications"
    path = apps / "ssd2clu.desktop"
    command = " ".join(_desktop_quote(arg) for arg in (sys.executable, "-m", "ssd2clu", "--gui"))
    try:
        apps.mkdir(parents=True, exist_ok=True)
        path.write_text(_LAUNCHER.format(command=command), encoding="utf-8")
    except OSError as exc:
        _log(f"error: cannot write {path}: {exc.strerror}")
        return 1
    print(f"Wrote {path}; ssd2clu is in the applications menu now.")
    return 0


def _run(argv: Sequence[str] | None) -> int:
    parser = _parser()
    args = parser.parse_args(argv)
    if args.install_launcher:
        return _install_launcher()
    if (args.source is None) != (args.dest is None):
        parser.error("give both SOURCE and DEST, or neither to use the last ones")
    if args.jobs is not None and not 1 <= args.jobs <= MAX_JOBS:
        parser.error(f"--jobs takes 1 to {MAX_JOBS}")
    if args.gui:
        from .gui import main as window
        return window(args.source, args.dest)

    settings = state.load()
    source = args.source or settings.source
    if not source or not (args.dest or settings.dest):
        parser.error("no SOURCE and DEST given, and none saved from an earlier transfer")
    try:
        dest = parse(args.dest or settings.dest)
    except DestinationError as exc:
        parser.error(str(exc))
    jobs = args.jobs or settings.jobs
    verify = settings.verify if args.verify is None else args.verify

    print(f"From  {source}")
    print(f"To    {dest}")
    try:
        plan = scan(Path(source), dest)
    except (SourceError, DestinationError) as exc:
        _log(f"error: {exc}")
        return 1
    _print_plan(plan)
    if not plan.to_send:
        print("Nothing to send.")
        if not args.dry_run:
            _remember(settings, source, dest, jobs, verify)
        return 0
    if args.dry_run:
        return 0
    if not args.yes and not _confirm(plan):
        print("Nothing sent.")
        return 0
    _remember(settings, source, dest, jobs, verify)
    return _send(plan, jobs, verify)


def main(argv: Sequence[str] | None = None) -> int:
    """Entry point of the ``ssd2clu`` command; returns the exit code."""
    try:
        return _run(argv)
    except BrokenPipeError:
        # The reader went away (`ssd2clu -n | head`). Point stdout at
        # nothing so the interpreter's closing flush has nowhere to fail.
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        return 1
    except KeyboardInterrupt:
        print(file=sys.stderr)
        return 130
