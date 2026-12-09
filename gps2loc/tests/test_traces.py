import os
import shutil
import stat
import tempfile
import unittest
from pathlib import Path

import numpy as np
import yaml

import gridtown
from gps2loc.traces import (
    LocationFilled,
    MetaError,
    check_location,
    find_traces,
    is_trace,
    patch_location,
    read_location,
    write_location,
)

EMPTY = gridtown.META.format(location="")
LABEL = "oakland.forbes-fifth"


def sensor_folder(path: Path) -> Path:
    """A sensor subfolder as the rig writes it: its own meta.yaml and meta.npz."""
    path.mkdir(parents=True)
    (path / "meta.yaml").write_text("type: radar\n")
    np.savez(path / "meta.npz", ts=np.zeros(1))
    return path


class Finding(unittest.TestCase):
    def setUp(self):
        self.root = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.root)

    def test_what_counts_as_a_trace(self):
        gps = gridtown.write_trace(self.root / "gps", gridtown.stay(0, 0))
        self.assertTrue(is_trace(gps))
        imu_only = gridtown.write_trace(self.root / "imu", gps=False)
        self.assertTrue(is_trace(imu_only))

        sensors_only = self.root / "sensors"
        sensor_folder(sensors_only / "radar")
        (sensors_only / "meta.yaml").write_text(EMPTY)
        self.assertTrue(is_trace(sensors_only))
        self.assertFalse(is_trace(sensors_only / "radar"))      # has a meta.yaml, is no trace

        (self.root / "notes").mkdir()
        (self.root / "notes" / "meta.yaml").write_text(EMPTY)
        self.assertFalse(is_trace(self.root / "notes"))         # no recorded data
        self.assertFalse(is_trace(self.root / "missing"))

    def test_search(self):
        root = self.root
        a = gridtown.write_trace(root / "2026-01-02", gridtown.stay(0, 0))
        b = gridtown.write_trace(root / "2026-01-01", gridtown.stay(0, 0))
        c = gridtown.write_trace(root / "group" / "2026-01-03", gridtown.stay(0, 0))
        sensor_folder(a / "radar")
        sensor_folder(root / "broken" / "radar")                # a trace that lost its meta.yaml
        gridtown.write_trace(root / ".Trash-1000" / "old", gridtown.stay(0, 0))

        self.assertEqual(find_traces([root]), [b, a, c])
        self.assertEqual(find_traces([a]), [a])
        self.assertEqual(find_traces([root, a, root / "group"]), [b, a, c])
        self.assertEqual(find_traces([root / "broken"]), [])

    def test_symlinked_folders_are_not_searched(self):
        real = self.root / "real"
        gridtown.write_trace(real / "t1", gridtown.stay(0, 0))
        (self.root / "data").mkdir()
        os.symlink(real, self.root / "data" / "link")
        self.assertEqual(find_traces([self.root / "data"]), [])
        self.assertEqual(find_traces([self.root / "data" / "link"]),
                         [self.root / "data" / "link" / "t1"])


class Reading(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)

    def location(self, text):
        (self.dir / "meta.yaml").write_text(text)
        return read_location(self.dir)

    def test_values(self):
        self.assertEqual(self.location(EMPTY), "")
        self.assertEqual(self.location(gridtown.META.format(location="oakland.melwood")),
                         "oakland.melwood")
        self.assertEqual(self.location("meta:\n  location: ~\n"), "")
        self.assertEqual(self.location("meta:\n  user: ''\n"), "")
        self.assertEqual(self.location("meta:\n  location: 12\n"), "12")

    def test_problems(self):
        with self.assertRaisesRegex(MetaError, "no 'meta' block"):
            self.location("stats: {}\n")
        with self.assertRaisesRegex(MetaError, "not valid YAML"):
            self.location("meta: [1, 2\n")
        with self.assertRaisesRegex(MetaError, "cannot read"):
            read_location(self.dir / "nowhere")


class Patching(unittest.TestCase):
    def test_only_the_location_line_changes(self):
        new = patch_location(EMPTY, LABEL)
        self.assertEqual(new, EMPTY.replace("  location: ''\n", f"  location: '{LABEL}'\n"))
        before, after = EMPTY.splitlines(), new.splitlines()
        changed = [i for i, (x, y) in enumerate(zip(before, after)) if x != y]
        self.assertEqual((len(before), changed), (len(after), [2]))
        self.assertEqual(yaml.safe_load(new)["meta"]["location"], LABEL)

    def test_keeps_windows_line_endings(self):
        text = EMPTY.replace("\n", "\r\n")
        new = patch_location(text, LABEL)
        self.assertEqual(new, text.replace("location: ''", f"location: '{LABEL}'"))
        self.assertNotIn("\n", new.replace("\r\n", ""))

    def test_every_way_of_writing_empty(self):
        for value in ("''", '""', "", "~", "null", "   ''   "):
            with self.subTest(value=value):
                text = f"meta:\n  user: ''\n  location: {value}\n  type: ''\nstats: {{}}\n"
                new = patch_location(text, LABEL)
                self.assertEqual(new, f"meta:\n  user: ''\n  location: '{LABEL}'\n  type: ''\nstats: {{}}\n")

    def test_last_line_without_a_newline(self):
        self.assertEqual(patch_location("meta:\n  location: ''", LABEL),
                         f"meta:\n  location: '{LABEL}'")

    def test_other_indentation_and_comments_around(self):
        text = "# rig metadata\nmeta:\n    # where\n    location: ''\n\n    user: ''\n# end\nstats: {}\n"
        self.assertEqual(patch_location(text, LABEL), text.replace("''\n\n", f"'{LABEL}'\n\n", 1))

    def test_location_elsewhere_is_not_the_field(self):
        both = "meta:\n  location: ''\nstats:\n  location: ''\n"
        self.assertEqual(patch_location(both, LABEL),
                         f"meta:\n  location: '{LABEL}'\nstats:\n  location: ''\n")
        with self.assertRaisesRegex(MetaError, "no 'location:' line"):
            patch_location("meta:\n  user: ''\nstats:\n  location: ''\n", LABEL)

    def test_filled_is_refused(self):
        for value in ("'oakland.melwood'", "oakland.melwood", '"cmu.cicgarage"', "0", "' '"):
            with self.subTest(value=value):
                with self.assertRaises(LocationFilled):
                    patch_location(f"meta:\n  location: {value}\n", LABEL)

    def test_layouts_it_does_not_understand_are_refused(self):
        cases = {
            "no top-level 'meta:' block": "stats: {}\n",
            "no top-level 'meta:' block ": "meta: {user: '', location: ''}\n",
            "no top-level 'meta:' block  ": "  meta:\n    location: ''\n",
            "cannot be changed safely": "meta:\n  location: |\n    two\n    lines\n",
            "cannot be changed safely ": "meta:\n  site:\n    location: ''\n",
            "cannot be changed safely  ": "meta:\n  location: &anchor ''\n  user: *anchor\n",
            "not valid YAML": "meta:\n  location: 'unfinished\n",
            "no 'location:' line": "meta:\n# nothing\n",
            "no 'location:' line ": "meta:\n  - location: ''\n",
            "no 'meta' block": "meta:\n  location: ''\nmeta: 5\n",
        }
        for message, text in cases.items():
            with self.subTest(text=text):
                with self.assertRaisesRegex(MetaError, message.strip()):
                    patch_location(text, LABEL)

    def test_label_must_be_a_label(self):
        for label in ("", "Oakland.forbes", "oakland", "a.b c", "a.b'\n  discard: true", "a.b # x"):
            with self.subTest(label=label):
                with self.assertRaises(ValueError):
                    patch_location(EMPTY, label)


class Writing(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir)
        self.meta = self.dir / "meta.yaml"

    def put(self, text, newline=""):
        with open(self.meta, "w", encoding="utf-8", newline=newline) as fh:
            fh.write(text)

    def test_fills_an_empty_location(self):
        self.put(EMPTY)
        os.chmod(self.meta, 0o640)
        check_location(self.dir, LABEL)
        write_location(self.dir, LABEL)
        self.assertEqual(self.meta.read_bytes(),
                         EMPTY.replace("location: ''", f"location: '{LABEL}'").encode())
        self.assertEqual(stat.S_IMODE(self.meta.stat().st_mode), 0o640)
        self.assertEqual(os.listdir(self.dir), ["meta.yaml"])      # no temporary file left
        self.assertEqual(read_location(self.dir), LABEL)

    def test_never_touches_a_filled_location(self):
        self.put(gridtown.META.format(location="cmu.cicgarage"))
        before = (self.meta.read_bytes(), self.meta.stat().st_mtime_ns)
        with self.assertRaises(LocationFilled):
            check_location(self.dir, LABEL)
        with self.assertRaises(LocationFilled):
            write_location(self.dir, LABEL)
        self.assertEqual((self.meta.read_bytes(), self.meta.stat().st_mtime_ns), before)
        self.assertEqual(os.listdir(self.dir), ["meta.yaml"])

    def test_second_write_is_refused(self):
        self.put(EMPTY)
        write_location(self.dir, LABEL)
        with self.assertRaises(LocationFilled):
            write_location(self.dir, "oakland.fifth")
        self.assertEqual(read_location(self.dir), LABEL)

    def test_windows_line_endings_survive_on_disk(self):
        self.put(EMPTY.replace("\n", "\r\n"))
        write_location(self.dir, LABEL)
        data = self.meta.read_bytes()
        self.assertEqual(data.count(b"\r\n"), EMPTY.count("\n"))
        self.assertEqual(data.count(b"\n"), EMPTY.count("\n"))

    def test_unreadable_layout_leaves_the_file_alone(self):
        text = "meta:\n  location: |\n    two\n    lines\n"
        self.put(text)
        with self.assertRaises(MetaError):
            write_location(self.dir, LABEL)
        self.assertEqual(self.meta.read_text(), text)

    def test_follows_a_symlinked_meta_file(self):
        real = self.dir / "real.yaml"
        real.write_text(EMPTY)
        os.symlink(real, self.meta)
        write_location(self.dir, LABEL)
        self.assertTrue(self.meta.is_symlink())
        self.assertEqual(yaml.safe_load(real.read_text())["meta"]["location"], LABEL)


if __name__ == "__main__":
    unittest.main()
