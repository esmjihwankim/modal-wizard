"""What ssd2clu remembers between runs, and the log of each transfer.

Both live in ``$XDG_STATE_HOME/ssd2clu``, which is
``~/.local/state/ssd2clu`` unless that variable says otherwise.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from datetime import datetime
from pathlib import Path

from .destination import Destination, Local
from .transfer import JOBS, MAX_JOBS

RECENT = 10          # sources and destinations offered in the window's lists
KEEP_LOGS = 50       # log files kept, newest first


def home() -> Path:
    base = os.environ.get("XDG_STATE_HOME", "")
    root = Path(base) if os.path.isabs(base) else Path.home() / ".local" / "state"
    return root / "ssd2clu"


@dataclass
class Settings:
    """The last source and destination sent from and to, and the options used.

    Attributes:
        source: the folder last sent from.
        dest: the destination last sent to.
        recent_sources: sources used before, newest first, ``source`` included.
        recent_dests: the same for destinations.
        jobs: parallel rsync streams.
        verify: compare checksums before moving a folder into place.
    """

    source: str = ""
    dest: str = ""
    recent_sources: list[str] = field(default_factory=list)
    recent_dests: list[str] = field(default_factory=list)
    jobs: int = JOBS
    verify: bool = False

    def remember(self, source: str, dest: str, jobs: int, verify: bool) -> None:
        self.source, self.dest, self.jobs, self.verify = source, dest, jobs, verify
        self.recent_sources = _first(source, self.recent_sources)
        self.recent_dests = _first(dest, self.recent_dests)


def _first(item: str, items: list[str]) -> list[str]:
    return [item, *(i for i in items if i != item)][:RECENT]


def _strings(value: object) -> list[str]:
    return [v for v in value if isinstance(v, str) and v][:RECENT] if isinstance(value, list) else []


def load() -> Settings:
    """The saved settings; the defaults where there are none or they cannot be read."""
    try:
        data = json.loads((home() / "state.json").read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return Settings()
    if not isinstance(data, dict):
        return Settings()
    settings = Settings(recent_sources=_strings(data.get("recent_sources")),
                        recent_dests=_strings(data.get("recent_dests")))
    if isinstance(data.get("source"), str):
        settings.source = data["source"]
    if isinstance(data.get("dest"), str):
        settings.dest = data["dest"]
    jobs = data.get("jobs")
    if isinstance(jobs, int) and not isinstance(jobs, bool) and 1 <= jobs <= MAX_JOBS:
        settings.jobs = jobs
    if isinstance(data.get("verify"), bool):
        settings.verify = data["verify"]
    return settings


def save(settings: Settings) -> Path:
    """Write the settings so that a crash or a power cut leaves the old file or the new one.

    Raises:
        OSError: the file cannot be written.
    """
    path = home() / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f".{path.name}.tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        json.dump(asdict(settings), fh, indent=2, ensure_ascii=False)
        fh.write("\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, path)
    folder = os.open(path.parent, os.O_RDONLY)
    try:
        os.fsync(folder)                 # the rename itself must reach the disk too
    finally:
        os.close(folder)
    return path


def remember(settings: Settings, source: str, dest: Destination, jobs: int,
             verify: bool) -> None:
    """Record what a transfer is about to use, and save it at once.

    Local paths are saved absolute, so that they still hold when the next run
    starts somewhere else.

    Raises:
        OSError: the settings cannot be written.
    """
    there = str(dest.path.absolute()) if isinstance(dest, Local) else str(dest)
    settings.remember(str(Path(source).expanduser().absolute()), there, jobs, verify)
    save(settings)


class RunLog:
    """The log of one transfer: ``logs/<date>_<time>.log``.

    Writing never fails: a log that cannot be written is not worth stopping a
    transfer for.
    """

    def __init__(self) -> None:
        folder = home() / "logs"
        self.path: Path | None = None
        try:
            folder.mkdir(parents=True, exist_ok=True)
            old = sorted(folder.glob("*.log"))
            for stale in old[:max(0, len(old) - (KEEP_LOGS - 1))]:
                stale.unlink(missing_ok=True)
            self.path = folder / f"{datetime.now():%Y-%m-%d_%H%M%S}.log"
        except OSError:
            self.path = None

    def write(self, level: str, text: str) -> None:
        if self.path is None:
            return
        try:
            with open(self.path, "a", encoding="utf-8") as fh:
                fh.write(f"{datetime.now():%H:%M:%S} {level:<7} {text}\n")
        except OSError:
            pass
