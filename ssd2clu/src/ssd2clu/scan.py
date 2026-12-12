"""What to send: the folders at the top of the source, checked against the destination."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from . import fmt
from .destination import STAGING, Destination, Local

NEW = "new"
RESUME = "resume"        # an earlier run left part of it in the staging folder
PRESENT = "present"      # the destination has the name already, so it is not sent

# Folders a file system or an OS keeps at the top of a drive.
SYSTEM = frozenset({"lost+found", "System Volume Information", "$RECYCLE.BIN"})


class SourceError(Exception):
    """The source cannot be used; the message says why."""


@dataclass
class Folder:
    """A folder at the top of the source.

    Attributes:
        name: its name, here and at the destination.
        state: NEW, RESUME or PRESENT.
        size: total bytes of its files; left at 0 for a PRESENT folder, which
            is not looked into.
        files: path relative to the source and size of each file and link in
            it, sorted, for a folder that is to be sent.
    """

    name: str
    state: str
    size: int = 0
    files: list[tuple[str, int]] = field(default_factory=list)


@dataclass
class Plan:
    """The source's folders and what the destination already has.

    Attributes:
        source: the folder whose folders are sent.
        dest: where they go.
        exists: the destination folder exists; otherwise it is created.
        folders: every folder at the top of the source, by name.
        notes: what the person should know before sending: entries that are
            not sent, paths that could not be read.
    """

    source: Path
    dest: Destination
    exists: bool
    folders: list[Folder]
    notes: list[str]

    @property
    def to_send(self) -> list[Folder]:
        return [f for f in self.folders if f.state != PRESENT]

    @property
    def present(self) -> list[Folder]:
        return [f for f in self.folders if f.state == PRESENT]

    @property
    def total(self) -> int:
        """Bytes to send."""
        return sum(f.size for f in self.to_send)


def scan(source: Path, dest: Destination) -> Plan:
    """List the folders of ``source`` and find those ``dest`` does not have yet.

    Hidden entries and the system folders of a drive are left out. A folder is
    sent whole or not at all, so only its name is checked at the destination.

    Raises:
        SourceError: ``source`` is not a readable folder, or it holds the
            destination.
        DestinationError: the destination cannot be listed.
    """
    source = Path(source).expanduser()
    if not source.exists():
        raise SourceError(f"{source} does not exist. Is the drive mounted?")
    if not source.is_dir():
        raise SourceError(f"{source} is not a folder")
    if isinstance(dest, Local):
        _not_inside(source, dest.path)
    try:
        with os.scandir(source) as it:
            entries = sorted(it, key=lambda entry: entry.name)
    except OSError as exc:
        raise SourceError(f"cannot read {source}: {exc.strerror}") from exc

    names: list[str] = []
    loose: list[str] = []
    for entry in entries:
        if entry.name.startswith(".") or entry.name in SYSTEM:
            continue
        (names if entry.is_dir(follow_symlinks=False) else loose).append(entry.name)

    listing = dest.scan()
    notes: list[str] = []
    if loose:
        notes.append(f"Only folders are sent. Not sent: {fmt.names(loose)}.")
    folders: list[Folder] = []
    for name in names:
        if name in listing.names:
            folders.append(Folder(name, PRESENT))
            continue
        folder = Folder(name, RESUME if name in listing.staged else NEW)
        _walk(source, folder, notes)
        folders.append(folder)
    leftovers = sorted(listing.staged & listing.names)
    if leftovers:
        notes.append(f"{dest}/{STAGING} holds older partial copies of folders that are at the "
                     f"destination now; they can be deleted: {fmt.names(leftovers)}.")
    return Plan(source=source, dest=dest, exists=listing.exists, folders=folders, notes=notes)


def _walk(source: Path, folder: Folder, notes: list[str]) -> None:
    """Fill in the files of ``folder`` and their total size."""
    special: list[str] = []
    pending = [folder.name]
    while pending:
        rel = pending.pop()
        try:
            with os.scandir(source / rel) as it:
                entries = list(it)
        except OSError as exc:
            notes.append(f"Cannot read {source / rel}: {exc.strerror}.")
            continue
        for entry in entries:
            path = f"{rel}/{entry.name}"
            try:
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
                elif entry.is_symlink():
                    folder.files.append((path, 0))           # rsync copies the link itself
                elif entry.is_file(follow_symlinks=False):
                    size = entry.stat(follow_symlinks=False).st_size
                    folder.files.append((path, size))
                    folder.size += size
                else:
                    special.append(path)
            except OSError as exc:
                notes.append(f"Cannot read {source / path}: {exc.strerror}.")
    folder.files.sort()
    if special:
        notes.append(f"Sockets, pipes and devices are not sent: {fmt.names(sorted(special))}.")


def _not_inside(source: Path, dest: Path) -> None:
    here = os.path.realpath(source)
    there = os.path.realpath(dest)
    if there == here or there.startswith(here.rstrip(os.sep) + os.sep):
        raise SourceError(f"the destination {dest} is inside the source {source}")
