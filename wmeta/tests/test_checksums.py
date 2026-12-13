import os
import unittest
from unittest import mock

import yaml

from fixtures import RIG_DIGEST, RIG_META, Case, checksums_text, make_trace, verify, xxh
from wmeta import checksums
from wmeta.checksums import LAYOUT, NO_ENTRY, NO_FILE, STALE, UPDATED, digest, update
from wmeta.meta import patch_fields

OLD = RIG_META.encode()
NEW = patch_fields(RIG_META, {"user": "jihwan"}).encode()


class Digest(unittest.TestCase):
    def test_same_as_ts_checksum(self):
        self.assertEqual(digest(OLD), RIG_DIGEST)


class Updating(Case):
    def setUp(self):
        super().setUp()
        self.trace = make_trace(self.tmp / "t")
        self.file = self.trace / "checksums.yaml"
        (self.trace / "meta.yaml").write_bytes(NEW)          # as wmeta has just written it

    def entries(self, text: str) -> None:
        self.file.write_text(text)

    def unchanged(self, note: str, expected: str, **kwargs) -> None:
        before = (self.file.read_bytes(), self.file.stat().st_mtime_ns)
        self.assertEqual(update(self.trace, OLD, NEW, **kwargs), expected)
        self.assertEqual((self.file.read_bytes(), self.file.stat().st_mtime_ns), before, note)

    def test_updates_an_entry_that_matched(self):
        before = self.file.read_text()
        self.assertFalse(verify(self.trace))
        self.assertEqual(update(self.trace, OLD, NEW), UPDATED)
        after = self.file.read_text()
        self.assertEqual(after, before.replace(xxh(OLD), xxh(NEW)))
        self.assertEqual(after, checksums_text({"gps.npz": xxh(b""), "meta.yaml": xxh(NEW)}))
        self.assertTrue(verify(self.trace))
        self.assertEqual(sorted(os.listdir(self.trace)), ["checksums.yaml", "gps.npz", "meta.yaml"])

    def test_only_says_what_it_would_do(self):
        self.unchanged("write=False writes nothing", UPDATED, write=False)

    def test_quoting_matches_safe_dump(self):
        for new in ("1234567890123456", "0123456701234567", "0123456789012345",
                    "0b10101010101010", "1e10000000000000", "a1b2c3d4e5f60718"):
            with self.subTest(digest=new):
                self.entries(checksums_text({"gps.npz": "aaaaaaaaaaaaaaaa",
                                             "meta.yaml": "bbbbbbbbbbbbbbbb"}))
                fake = {OLD: "bbbbbbbbbbbbbbbb", NEW: new}.__getitem__
                with mock.patch.object(checksums, "digest", side_effect=fake):
                    self.assertEqual(update(self.trace, OLD, NEW), UPDATED)
                text = self.file.read_text()
                self.assertEqual(text, checksums_text({"gps.npz": "aaaaaaaaaaaaaaaa",
                                                       "meta.yaml": new}))
                self.assertEqual(yaml.safe_load(text)["meta.yaml"], new)

    def test_an_entry_already_out_of_date_is_left_alone(self):
        self.entries(checksums_text({"gps.npz": xxh(b""), "meta.yaml": "0000000000000000"}))
        self.unchanged("a stale entry stays stale", STALE)

    def test_an_entry_is_never_added(self):
        self.entries(checksums_text({"gps.npz": xxh(b"")}))
        self.unchanged("no entry is added", NO_ENTRY)

    def test_no_file(self):
        self.file.unlink()
        self.assertEqual(update(self.trace, OLD, NEW), NO_FILE)
        self.assertFalse(self.file.exists())

    def test_a_file_laid_out_by_hand_is_left_alone(self):
        for text in (f"gps.npz:    {xxh(b'')}\nmeta.yaml:  {xxh(OLD)}\n",
                     f"meta.yaml: {xxh(OLD)}\ngps.npz: {xxh(b'')}\n",
                     f"# checked\ngps.npz: {xxh(b'')}\nmeta.yaml: {xxh(OLD)}\n",
                     "meta.yaml: [\n", "- meta.yaml\n"):
            with self.subTest(text=text):
                self.entries(text)
                self.unchanged("a file it would reformat is left alone", LAYOUT)

    @unittest.skipIf(os.geteuid() == 0, "root may write anything")
    def test_a_read_only_file(self):
        self.lock(self.file)
        before = self.file.read_bytes()
        note = update(self.trace, OLD, NEW)
        self.assertEqual(note, "checksums.yaml not updated: it is read-only")
        self.assertEqual(self.file.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
