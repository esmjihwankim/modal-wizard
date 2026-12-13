"""Shared by the tests: trace folders as the rig writes them, and the check ts verify makes."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import xxhash
import yaml

# /media/jihwan/sid-0/traces/2026-12-12-10-20-44/meta.yaml, byte for byte.
RIG_META = """\
meta:
  user: ''
  location: ''
  type: ''
  motion: ''
  notes: ''
  discard: false
  duration: 1196.969737291336
  rig: WiseLAB Rig
stats:
  radar:
    n_total: 1919799
    n_dropped: 0
    sync: false
  rgb:
    n_total: 36066
    n_dropped: 0
    sync: false
  uwb:
    n_total: 300480
    n_dropped: 0
    sync: false
  gps:
    n_total: 241
    n_dropped: 0
    sync: false
  imu_zed:
    n_total: 199106
    n_dropped: 0
    sync: false
"""
RIG_DIGEST = "29e84fb4bb0164c9"     # its entry in that trace's checksums.yaml

# What `ts metadata --src` writes: keys sorted, and no notes.
SORTED_META = """\
meta:
  duration: 31.2
  location: ''
  motion: ''
  type: ''
  user: ''
stats:
  gps:
    n_dropped: 0
    n_total: 10
"""


def xxh(data: bytes) -> str:
    return xxhash.xxh3_64(data).hexdigest()


def checksums_text(entries: dict[str, str]) -> str:
    """A checksums.yaml as ts checksum writes it."""
    return yaml.safe_dump(entries, default_flow_style=False, sort_keys=True)


def make_trace(folder: Path, meta_text: str = RIG_META, checksums: bool = True) -> Path:
    """A trace folder: its meta.yaml, an (empty) GPS log, and the root checksums.yaml."""
    folder.mkdir(parents=True)
    (folder / "meta.yaml").write_bytes(meta_text.encode("utf-8"))
    (folder / "gps.npz").write_bytes(b"")          # all that counts for a trace is that it is there
    if checksums:
        (folder / "checksums.yaml").write_text(checksums_text({
            "gps.npz": xxh(b""), "meta.yaml": xxh(meta_text.encode("utf-8"))}))
    return folder


def verify(trace: Path) -> bool:
    """What ts verify checks at the root of a trace: every entry matches its file."""
    entries = yaml.safe_load((trace / "checksums.yaml").read_text())
    return all(xxh((trace / name).read_bytes()) == expected for name, expected in entries.items())


class Case(unittest.TestCase):
    """A temporary folder, with wmeta's change log and gps2loc's cache kept inside it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        patcher = mock.patch.dict(os.environ, {"XDG_STATE_HOME": str(self.tmp / "state"),
                                               "XDG_CACHE_HOME": str(self.tmp / "cache")})
        patcher.start()
        self.addCleanup(patcher.stop)

    def lock(self, path: Path) -> None:
        """Make ``path`` read-only until the end of the test."""
        mode = path.stat().st_mode
        path.chmod(0o444)
        self.addCleanup(path.chmod, mode)
