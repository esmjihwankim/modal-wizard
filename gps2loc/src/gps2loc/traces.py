"""Trace folders and the ``location`` field of their ``meta.yaml``."""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import tempfile
from collections.abc import Iterable
from pathlib import Path

import yaml

from .names import LABEL_RE

_ROOT_LOGS = ("gps.npz", "gnss.npz", "trigger.npz")


class MetaError(Exception):
    """A ``meta.yaml`` cannot be read or safely changed; the message says why."""


class LocationFilled(MetaError):
    """The ``location`` field already has a value, so it is left alone."""


def is_trace(path: Path) -> bool:
    """Whether ``path`` is a trace folder: a ``meta.yaml`` plus recorded data.

    Recorded data means a GPS, IMU or trigger log in the folder itself, or a
    sensor subfolder with its ``meta.npz``. A sensor subfolder such as
    ``radar/`` has a ``meta.yaml`` of its own and must not pass for a trace.
    """
    if not (path / "meta.yaml").is_file():
        return False
    if any((path / name).is_file() for name in _ROOT_LOGS):
        return True
    return any(path.glob("imu_*.npz")) or any(path.glob("*/meta.npz"))


def find_traces(paths: Iterable[Path]) -> list[Path]:
    """Trace folders at or below the given paths, sorted.

    The search does not look inside a trace, skips hidden folders and does not
    descend into symbolic links.
    """
    found: dict[str, Path] = {}
    for root in paths:
        root = Path(root)
        if is_trace(root):
            found.setdefault(os.path.realpath(root), root)
            continue
        for here, dirs, _files in os.walk(root):
            dirs[:] = sorted(name for name in dirs if not name.startswith("."))
            for name in list(dirs):
                sub = Path(here, name)
                if is_trace(sub):
                    found.setdefault(os.path.realpath(sub), sub)
                    dirs.remove(name)
    return sorted(found.values())


def _read_text(path: Path) -> str:
    """The file's text with its line endings untouched."""
    try:
        with open(path, encoding="utf-8", newline="") as fh:
            return fh.read()
    except (OSError, UnicodeDecodeError) as exc:
        raise MetaError(f"cannot read meta.yaml: {exc}") from exc


def read_location(trace: Path) -> str:
    """The trace's current ``location``; ``''`` when it is empty or absent.

    Raises:
        MetaError: ``meta.yaml`` is unreadable or has no ``meta`` block.
    """
    try:
        data = yaml.safe_load(_read_text(Path(trace) / "meta.yaml"))
    except yaml.YAMLError as exc:
        raise MetaError(f"meta.yaml is not valid YAML: {exc}") from exc
    meta = data.get("meta") if isinstance(data, dict) else None
    if not isinstance(meta, dict):
        raise MetaError("meta.yaml has no 'meta' block")
    value = meta.get("location")
    return "" if value is None else str(value)


_META_RE = re.compile(r"^meta:[ \t]*\r?\n", re.M)
_TOP_RE = re.compile(r"^[^\s#]", re.M)
_LOCATION_RE = re.compile(
    r"^(?P<indent>[ \t]+)location:[ \t]*(?P<value>[^\r\n]*?)[ \t]*(?P<eol>\r?\n|\Z)", re.M)


def patch_location(text: str, label: str) -> str:
    """Return ``text`` (a ``meta.yaml``) with an empty ``location`` set to ``label``.

    Only the ``location:`` line inside the top-level ``meta:`` block changes;
    every other byte, line endings included, stays as it is. The result is
    parsed and compared with the intended document, so a layout this function
    does not understand is refused rather than damaged.

    Raises:
        ValueError: ``label`` is not a well-formed label.
        LocationFilled: ``location`` already has a value.
        MetaError: the block or the line is missing, or the patched text would
            not mean exactly "the same, with this location".
    """
    if not LABEL_RE.fullmatch(label):
        raise ValueError(f"not a location label: {label!r}")
    head = _META_RE.search(text)
    if not head:
        raise MetaError("meta.yaml has no top-level 'meta:' block")
    start = head.end()
    following = _TOP_RE.search(text, start)
    end = following.start() if following else len(text)
    block = text[start:end]
    line = _LOCATION_RE.search(block)
    if not line:
        raise MetaError("the 'meta:' block has no 'location:' line")
    try:
        old = yaml.safe_load("x: " + line["value"])["x"] if line["value"] else None
        want = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise MetaError(f"meta.yaml is not valid YAML: {exc}") from exc
    if old not in (None, ""):
        raise LocationFilled(f"location is already {old!r}")
    if not isinstance(want, dict) or not isinstance(want.get("meta"), dict):
        raise MetaError("meta.yaml has no 'meta' block")
    want["meta"]["location"] = label

    patched = f"{line['indent']}location: '{label}'{line['eol']}"
    new = text[:start] + block[:line.start()] + patched + block[line.end():] + text[end:]
    try:
        same = yaml.safe_load(new) == want
    except yaml.YAMLError:
        same = False
    if not same:
        raise MetaError("the 'location:' line has a layout that cannot be changed safely")
    return new


def check_location(trace: Path, label: str) -> None:
    """Raise what :func:`write_location` would raise, without writing."""
    patch_location(_read_text(Path(trace) / "meta.yaml"), label)


def write_location(trace: Path, label: str) -> None:
    """Fill the empty ``location`` of ``<trace>/meta.yaml`` with ``label``.

    The new text goes to a temporary file beside the original, which then
    replaces it in one step, so an interrupted run cannot leave half a file.

    Raises:
        LocationFilled: ``location`` already has a value; the file is untouched.
        MetaError: the file cannot be changed safely; it is untouched.
        OSError: the file could not be written.
    """
    path = Path(os.path.realpath(Path(trace) / "meta.yaml"))
    new = patch_location(_read_text(path), label)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=".meta.yaml.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as fh:
            fh.write(new)
            fh.flush()
            os.fsync(fh.fileno())
        with contextlib.suppress(OSError):
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
