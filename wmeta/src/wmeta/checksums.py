"""The ``meta.yaml`` entry of a trace's ``checksums.yaml``.

tartanstar's ``ts checksum`` writes that file with ``yaml.safe_dump`` and
xxh3_64 digests, and ``ts verify`` checks every file against it. After wmeta
changes ``meta.yaml``, the entry is brought up to date, but only where it
matched the file as it was before: an entry that was already wrong stays as
it is, so that the problem it shows is not hidden.
"""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import xxhash
import yaml

from .meta import replace_file

NAME = "checksums.yaml"
ENTRY = "meta.yaml"

UPDATED = "checksums.yaml updated"
NO_FILE = "no checksums.yaml"
NO_ENTRY = "checksums.yaml has no meta.yaml entry"
STALE = "checksums.yaml left alone: its meta.yaml entry was already out of date"
LAYOUT = "checksums.yaml left alone: it is not laid out the way ts checksum writes it"
FINE = frozenset({UPDATED, NO_FILE})            # nothing for the user to look into


def digest(data: bytes) -> str:
    """The xxh3_64 digest of ``data`` in hex, as ``ts checksum`` writes it."""
    return xxhash.xxh3_64(data).hexdigest()


def _dump(data: dict[str, Any]) -> str:
    """The file as ``ts checksum`` writes it."""
    return yaml.safe_dump(data, default_flow_style=False, sort_keys=True)


def update(trace: Path, old: bytes, new: bytes, *, write: bool = True) -> str:
    """Move the ``meta.yaml`` entry from the digest of ``old`` to that of ``new``.

    The file is written again only if it is exactly as ``ts checksum`` writes
    it, so that nothing but the one value changes. An entry is never added.

    Args:
        trace: the trace folder.
        old: ``meta.yaml`` before the change.
        new: ``meta.yaml`` after it.
        write: False to only say what would happen.

    Returns:
        What happened, for the user: one of the constants above, or a
        sentence that starts with "checksums.yaml not updated".
    """
    path = Path(trace) / NAME
    try:
        text = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return NO_FILE
    except (OSError, UnicodeDecodeError) as exc:
        return f"checksums.yaml not updated: cannot read it ({exc})"
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError:
        return LAYOUT
    if not isinstance(data, dict):
        return LAYOUT
    if ENTRY not in data:
        return NO_ENTRY
    if data[ENTRY] != digest(old):
        return STALE
    if _dump(data) != text:
        return LAYOUT
    data[ENTRY] = digest(new)
    out = _dump(data)
    if yaml.safe_load(out) != data:
        return LAYOUT
    target = Path(os.path.realpath(path))
    if not os.access(target, os.W_OK):
        return "checksums.yaml not updated: it is read-only"
    if write:
        try:
            replace_file(target, out.encode("utf-8"))
        except OSError as exc:
            return f"checksums.yaml not updated: {exc.strerror or exc}"
    return UPDATED
