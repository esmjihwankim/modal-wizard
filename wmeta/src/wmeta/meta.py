"""A trace's ``meta.yaml``: its text fields, read and changed in place.

wmeta writes only the five text fields the trace format documents. A change
rewrites the field's own line and nothing else, so every other byte of the
file (comments, key order, line endings, the ``stats`` block) stays as it is.
"""

from __future__ import annotations

import contextlib
import os
import re
import shutil
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

FIELDS = ("user", "location", "type", "motion", "notes")

_META_RE = re.compile(r"^meta:[ \t]*(?:#[^\r\n]*)?(?P<eol>\r?\n)", re.M)
_TOP_RE = re.compile(r"^[^\s#]", re.M)


class MetaError(Exception):
    """A ``meta.yaml`` cannot be read or safely changed; the message says why."""


class ChangedOnDisk(MetaError):
    """The file no longer holds what was read, so it is left alone."""


@dataclass(frozen=True)
class Meta:
    """A trace's ``meta.yaml`` as it was read.

    Attributes:
        trace: the trace folder.
        raw: the bytes of the file.
        values: each of :data:`FIELDS` as text; '' when it is empty or absent.
        duration: ``meta.duration`` in seconds; None when it is not a number.
    """

    trace: Path
    raw: bytes
    values: dict[str, str]
    duration: float | None = None


def _path(trace: Path) -> Path:
    return Path(trace) / "meta.yaml"


def _parse(text: str) -> dict[str, Any]:
    try:
        data = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise MetaError(f"meta.yaml is not valid YAML: {exc}") from exc
    if not isinstance(data, dict) or not isinstance(data.get("meta"), dict):
        raise MetaError("meta.yaml has no 'meta' block")
    return data


def load(trace: Path) -> Meta:
    """Read ``<trace>/meta.yaml``.

    Raises:
        MetaError: the file cannot be read, is not UTF-8 YAML, has no ``meta``
            block, or one of the fields holds more than a single value.
    """
    try:
        raw = _path(trace).read_bytes()
    except OSError as exc:
        raise MetaError(f"cannot read meta.yaml: {exc.strerror or exc}") from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise MetaError(f"meta.yaml is not UTF-8 text: {exc}") from exc
    block = _parse(text)["meta"]
    values = {}
    for name in FIELDS:
        value = block.get(name)
        if isinstance(value, (dict, list)):
            raise MetaError(f"'{name}' in meta.yaml holds more than a single value")
        values[name] = "" if value is None else str(value)
    duration = block.get("duration")
    if isinstance(duration, bool) or not isinstance(duration, (int, float)):
        duration = None
    return Meta(Path(trace), raw, values, None if duration is None else float(duration))


def clean(text: str) -> str:
    """``text`` as it is written: trimmed, with every kind of whitespace as a plain space.

    Raises:
        ValueError: it holds a character that has no place in a one-line
            value, such as a control character.
    """
    text = "".join(" " if ch.isspace() else ch for ch in text).strip()
    for ch in text:
        if not ch.isprintable():
            raise ValueError(f"it contains a character that cannot be written (U+{ord(ch):04X})")
    return text


def _quote(value: str) -> str:
    """A single-quoted YAML scalar, the way gps2loc writes its labels."""
    return "'" + value.replace("'", "''") + "'"


def _canonical(data: Any) -> str:
    return yaml.safe_dump(data, sort_keys=True, allow_unicode=True)


def _same(text: str, want: Any) -> bool:
    """Whether ``text`` parses to ``want``, type for type."""
    try:
        return _canonical(yaml.safe_load(text)) == _canonical(want)
    except yaml.YAMLError:
        return False


def patch_fields(text: str, changes: Mapping[str, str]) -> str:
    """Return ``text`` (a ``meta.yaml``) with the given fields set.

    Each field's line in the top-level ``meta:`` block gets the new value in
    single quotes, keeping its line ending. A field the block does not have
    gets a line of its own after the block's last one. Nothing else changes.
    The result is parsed and compared with what was intended, so a layout this
    function does not understand is refused rather than damaged.

    Raises:
        ValueError: a name is not one of :data:`FIELDS`, or a value is not as
            :func:`clean` returns it.
        MetaError: the file cannot be changed safely; the message says why.
    """
    for name, value in changes.items():
        if name not in FIELDS:
            raise ValueError(f"not a field wmeta writes: {name!r}")
        if clean(value) != value:
            raise ValueError(f"{name}: {value!r} is not a clean value")
    head = _META_RE.search(text)
    if not head:
        raise MetaError("meta.yaml has no top-level 'meta:' block")
    want = _parse(text)
    start = head.end()
    following = _TOP_RE.search(text, start)
    end = following.start() if following else len(text)
    lines = text[start:end].split("\n")       # a CRLF line keeps its "\r"
    content = [i for i, line in enumerate(lines)
               if line.strip() and not line.lstrip().startswith("#")]
    if not content:
        raise MetaError("the 'meta:' block is empty")
    first = lines[content[0]]
    indent = first[:len(first) - len(first.lstrip(" "))]
    if not indent:
        raise MetaError("the 'meta:' block has a layout that cannot be changed safely")

    added: list[str] = []
    for name, value in changes.items():
        key = re.compile(rf"{re.escape(indent)}{re.escape(name)}:(?:[ \t]|\r?\Z)")
        hits = [i for i, line in enumerate(lines) if key.match(line)]
        if len(hits) > 1:
            raise MetaError(f"the 'meta:' block has '{name}' more than once")
        if hits:
            line = lines[hits[0]]
            lines[hits[0]] = f"{indent}{name}: {_quote(value)}" + ("\r" if line.endswith("\r") else "")
        elif name in want["meta"]:
            raise MetaError(f"the line of '{name}' has a layout that cannot be changed safely")
        else:
            added.append(f"{indent}{name}: {_quote(value)}")
        want["meta"][name] = value

    if added:
        last = content[-1]
        at_end = last == len(lines) - 1        # the file ends on that line, without a line ending
        crlf = lines[last].endswith("\r") or (at_end and head["eol"] == "\r\n")
        new = [line + ("\r" if crlf else "") for line in added]
        if at_end:
            if crlf and not lines[last].endswith("\r"):
                lines[last] += "\r"
            new[-1] = added[-1]                # and still does
        lines[last + 1:last + 1] = new

    patched = text[:start] + "\n".join(lines) + text[end:]
    if not _same(patched, want):
        raise MetaError("meta.yaml has a layout that cannot be changed safely")
    return patched


def replace_file(path: Path, data: bytes) -> None:
    """Put ``data`` in ``path`` in one step, keeping the file's mode.

    The bytes go to a temporary file beside it, which then replaces it, so a
    crash or a pulled cable leaves the old file or the new one, never half of
    one.
    """
    path = Path(path)
    fd, tmp = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "wb") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        with contextlib.suppress(OSError):
            shutil.copymode(path, tmp)
        os.replace(tmp, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(tmp)
        raise
    with contextlib.suppress(OSError):          # the rename itself must reach the disk too
        folder = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(folder)
        finally:
            os.close(folder)


def _target(trace: Path, expected: bytes) -> Path:
    path = Path(os.path.realpath(_path(trace)))
    try:
        now = path.read_bytes()
    except OSError as exc:
        raise MetaError(f"cannot read meta.yaml: {exc.strerror or exc}") from exc
    if now != expected:
        raise ChangedOnDisk("meta.yaml changed since it was read")
    if not os.access(path, os.W_OK):
        raise MetaError("meta.yaml is read-only")
    return path


def check(trace: Path, expected: bytes) -> None:
    """Raise what :func:`write` would raise before writing, without writing."""
    _target(trace, expected)


def write(trace: Path, expected: bytes, text: str) -> bytes:
    """Replace ``<trace>/meta.yaml``, which must still hold ``expected``, with ``text``.

    A symbolic link is followed: the file it points to is the one changed.

    Returns:
        The bytes written.

    Raises:
        ChangedOnDisk: the file no longer holds ``expected``; it is left alone.
        MetaError: it cannot be read, or it is read-only; it is left alone.
        OSError: it could not be written; it is left as it was.
    """
    path = _target(trace, expected)
    data = text.encode("utf-8")
    replace_file(path, data)
    return data
