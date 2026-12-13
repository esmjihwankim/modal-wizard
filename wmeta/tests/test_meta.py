import os
import unittest

import yaml

from fixtures import RIG_META, SORTED_META, Case, make_trace
from wmeta.meta import (FIELDS, ChangedOnDisk, MetaError, check, clean, load, patch_fields,
                        write)


class Loading(Case):
    def test_the_rig_file(self):
        trace = make_trace(self.tmp / "t")
        got = load(trace)
        self.assertEqual(got.values, dict.fromkeys(FIELDS, ""))
        self.assertEqual(got.duration, 1196.969737291336)
        self.assertEqual(got.raw, RIG_META.encode())
        self.assertEqual(got.trace, trace)

    def test_values_are_text(self):
        trace = make_trace(self.tmp / "t", "meta:\n  user: jihwan\n  location: ~\n  type: 12\n"
                                           "  motion: yes\n  duration: x\n")
        got = load(trace)
        self.assertEqual(got.values, {"user": "jihwan", "location": "", "type": "12",
                                      "motion": "True", "notes": ""})
        self.assertIsNone(got.duration)

    def test_problems(self):
        cases = {
            "cannot read meta.yaml": None,
            "not UTF-8": b"meta:\n  user: '\xff'\n",
            "not valid YAML": b"meta: [1, 2\n",
            "no 'meta' block": b"stats: {}\n",
            "no 'meta' block ": b"meta: 5\n",
            "holds more than a single value": b"meta:\n  user:\n    name: x\n",
        }
        for message, data in cases.items():
            with self.subTest(message=message):
                folder = self.tmp / str(abs(hash(message)))
                folder.mkdir()
                if data is not None:
                    (folder / "meta.yaml").write_bytes(data)
                with self.assertRaisesRegex(MetaError, message.strip()):
                    load(folder)


class Patching(unittest.TestCase):
    def test_only_the_changed_lines_change(self):
        new = patch_fields(RIG_META, {"user": "jihwan", "type": "outdoor"})
        self.assertEqual(new, RIG_META.replace("  user: ''", "  user: 'jihwan'")
                                      .replace("  type: ''", "  type: 'outdoor'"))
        data = yaml.safe_load(new)
        self.assertEqual((data["meta"]["user"], data["meta"]["type"]), ("jihwan", "outdoor"))

    def test_every_field_and_clearing(self):
        values = {"user": "a", "location": "oakland.forbes-fifth", "type": "b", "motion": "c",
                  "notes": "d"}
        filled = patch_fields(RIG_META, values)
        self.assertEqual({k: yaml.safe_load(filled)["meta"][k] for k in FIELDS}, values)
        self.assertEqual(patch_fields(filled, dict.fromkeys(FIELDS, "")), RIG_META)

    def test_quotes_and_other_scripts(self):
        notes = "김지환 · rain, 5 °C: ok # not a comment"
        new = patch_fields(RIG_META, {"user": "O'Brien", "notes": notes})
        self.assertIn("  user: 'O''Brien'\n", new)
        self.assertEqual(yaml.safe_load(new)["meta"]["user"], "O'Brien")
        self.assertEqual(yaml.safe_load(new)["meta"]["notes"], notes)

    def test_keeps_windows_line_endings(self):
        text = RIG_META.replace("\n", "\r\n")
        new = patch_fields(text, {"user": "a", "notes": "b"})
        self.assertEqual(new, text.replace("user: ''", "user: 'a'").replace("notes: ''", "notes: 'b'"))
        self.assertNotIn("\n", new.replace("\r\n", ""))

    def test_last_line_without_a_line_ending(self):
        self.assertEqual(patch_fields("meta:\n  user: ''", {"user": "a"}), "meta:\n  user: 'a'")

    def test_inserts_a_missing_field(self):
        new = patch_fields(SORTED_META, {"notes": "n", "user": "u"})
        self.assertEqual(new, SORTED_META.replace("  user: ''\n", "  user: 'u'\n  notes: 'n'\n"))

    def test_inserts_after_the_lines_of_a_nested_block(self):
        text = "meta:\n  user: ''\n  errata:\n    radar: 'dropped frames'\n\nstats: {}\n"
        self.assertEqual(patch_fields(text, {"notes": "n"}),
                         "meta:\n  user: ''\n  errata:\n    radar: 'dropped frames'\n  notes: 'n'\n"
                         "\nstats: {}\n")

    def test_inserts_at_the_very_end(self):
        self.assertEqual(patch_fields("meta:\n  user: ''", {"notes": "n"}),
                         "meta:\n  user: ''\n  notes: 'n'")
        self.assertEqual(patch_fields("meta:\r\n  user: ''", {"notes": "n"}),
                         "meta:\r\n  user: ''\r\n  notes: 'n'")
        self.assertEqual(patch_fields("meta:\r\n  user: ''\r\n", {"notes": "n"}),
                         "meta:\r\n  user: ''\r\n  notes: 'n'\r\n")

    def test_a_nested_key_of_the_same_name_is_not_the_field(self):
        text = "meta:\n  errata:\n    user: 'x'\n  user: ''\n"
        self.assertEqual(patch_fields(text, {"user": "a"}),
                         "meta:\n  errata:\n    user: 'x'\n  user: 'a'\n")
        text = "meta:\n  errata:\n    notes: 'x'\n  user: ''\n"
        self.assertEqual(patch_fields(text, {"notes": "n"}), text + "  notes: 'n'\n")

    def test_other_indentation_and_comments_around(self):
        text = "# rig\nmeta:\n    # who\n    user: ''\n\n    location: ''\n# end\nstats: {}\n"
        self.assertEqual(patch_fields(text, {"user": "a"}), text.replace("user: ''", "user: 'a'"))

    def test_a_field_elsewhere_is_not_the_field(self):
        text = "meta:\n  user: ''\nstats:\n  user: ''\n"
        self.assertEqual(patch_fields(text, {"user": "a"}),
                         "meta:\n  user: 'a'\nstats:\n  user: ''\n")

    def test_layouts_it_does_not_understand_are_refused(self):
        cases = [
            ("no top-level 'meta:' block", "meta: {user: '', location: ''}\n", "user"),
            ("no top-level 'meta:' block", "stats: {}\n", "user"),
            ("cannot be changed safely", "meta:\n  notes: |\n    two\n    lines\n", "notes"),
            ("cannot be changed safely", "meta:\n  notes: two\n    lines\n", "notes"),
            ("cannot be changed safely", "meta:\n  location: &a ''\n  user: *a\n", "location"),
            ("cannot be changed safely", "meta:\n  'notes': x\n", "notes"),
            ("cannot be changed safely", "meta:\n  user: ''\nmeta:\n  user: ''\n", "user"),
            ("more than once", "meta:\n  user: ''\n  user: 'b'\n", "user"),
            ("not valid YAML", "meta:\n  user: 'unfinished\n", "user"),
            ("no 'meta' block", "meta:\n# nothing\n", "user"),
        ]
        for message, text, name in cases:
            with self.subTest(text=text):
                with self.assertRaisesRegex(MetaError, message):
                    patch_fields(text, {name: "x"})

    def test_names_and_values_are_checked(self):
        for changes in ({"rig": "x"}, {"user": " padded"}, {"user": "two\nlines"},
                        {"user": "bell\a"}):
            with self.subTest(changes=changes):
                with self.assertRaises(ValueError):
                    patch_fields(RIG_META, changes)


class Cleaning(unittest.TestCase):
    def test_whitespace_becomes_a_plain_space(self):
        self.assertEqual(clean("  a\tb c d\n "), "a b c d")
        self.assertEqual(clean(""), "")
        self.assertEqual(clean("김지환 O'Brien"), "김지환 O'Brien")

    def test_control_characters_are_refused(self):
        for text in ("a\x00", "a\x7f", "a​", "a﻿"):
            with self.subTest(text=repr(text)):
                with self.assertRaises(ValueError):
                    clean(text)


class Writing(Case):
    def setUp(self):
        super().setUp()
        self.trace = make_trace(self.tmp / "t")
        self.meta = self.trace / "meta.yaml"
        self.loaded = load(self.trace)
        self.text = patch_fields(RIG_META, {"user": "jihwan"})

    def test_writes_in_place_and_keeps_the_mode(self):
        self.meta.chmod(0o640)
        check(self.trace, self.loaded.raw)
        data = write(self.trace, self.loaded.raw, self.text)
        self.assertEqual(self.meta.read_bytes(), data)
        self.assertEqual(data, self.text.encode())
        self.assertEqual(self.meta.stat().st_mode & 0o777, 0o640)
        self.assertEqual(sorted(os.listdir(self.trace)), ["checksums.yaml", "gps.npz", "meta.yaml"])

    def test_follows_a_symlink(self):
        real = self.tmp / "real.yaml"
        real.write_text(RIG_META)
        self.meta.unlink()
        self.meta.symlink_to(real)
        write(self.trace, RIG_META.encode(), self.text)
        self.assertTrue(self.meta.is_symlink())
        self.assertEqual(real.read_text(), self.text)

    def test_refuses_a_file_changed_on_disk(self):
        changed = RIG_META.replace("user: ''", "user: 'someone'")
        self.meta.write_text(changed)
        with self.assertRaises(ChangedOnDisk):
            check(self.trace, self.loaded.raw)
        with self.assertRaises(ChangedOnDisk):
            write(self.trace, self.loaded.raw, self.text)
        self.assertEqual(self.meta.read_text(), changed)

    @unittest.skipIf(os.geteuid() == 0, "root may write anything")
    def test_refuses_a_read_only_file(self):
        self.lock(self.meta)
        with self.assertRaisesRegex(MetaError, "read-only"):
            write(self.trace, self.loaded.raw, self.text)
        self.assertEqual(self.meta.read_text(), RIG_META)


if __name__ == "__main__":
    unittest.main()
