import os
import unittest

from fixtures import Case, make_files
from ssd2clu.destination import STAGING, Local, Remote
from ssd2clu.scan import NEW, PRESENT, RESUME, SourceError, scan


class Scan(Case):
    def test_states_sizes_and_files(self):
        make_files(self.src, {"A/x": 10, "A/sub/y": 20, "A/empty/": 0, "B/z": 5, "C/": 0,
                              "D/w": 7, "notes.txt": b"n", ".hidden/q": 1, "lost+found/": 0})
        make_files(self.dst, {"B/other": 1, f"{STAGING}/C/": 0})
        for dest in (Local(self.dst), Remote("fakehost", str(self.dst))):
            with self.subTest(dest=type(dest).__name__):
                plan = scan(self.src, dest)
                self.assertTrue(plan.exists)
                self.assertEqual([(f.name, f.state, f.size) for f in plan.folders],
                                 [("A", NEW, 30), ("B", PRESENT, 0), ("C", RESUME, 0),
                                  ("D", NEW, 7)])
                self.assertEqual(plan.folders[0].files, [("A/sub/y", 20), ("A/x", 10)])
                self.assertEqual(plan.folders[1].files, [])          # not looked into
                self.assertEqual([f.name for f in plan.to_send], ["A", "C", "D"])
                self.assertEqual([f.name for f in plan.present], ["B"])
                self.assertEqual(plan.total, 37)
                self.assertEqual(plan.notes, ["Only folders are sent. Not sent: notes.txt."])

    def test_new_destination(self):
        make_files(self.src, {"A/x": 1})
        plan = scan(self.src, Local(self.dst))
        self.assertFalse(plan.exists)
        self.assertEqual([f.state for f in plan.folders], [NEW])

    def test_links_and_special_files(self):
        make_files(self.src, {"A/x": 3})
        os.symlink("x", self.src / "A" / "link")
        os.symlink("/nowhere", self.src / "A" / "dangling")
        os.mkfifo(self.src / "A" / "pipe")
        os.symlink("A", self.src / "linked-folder")
        plan = scan(self.src, Local(self.dst))
        self.assertEqual([f.name for f in plan.folders], ["A"])
        self.assertEqual(plan.folders[0].files, [("A/dangling", 0), ("A/link", 0), ("A/x", 3)])
        self.assertEqual(plan.notes, ["Only folders are sent. Not sent: linked-folder.",
                                      "Sockets, pipes and devices are not sent: A/pipe."])

    def test_unreadable_subfolder(self):
        make_files(self.src, {"A/x": 1, "A/secret/y": 1})
        self.lock(self.src / "A" / "secret")
        plan = scan(self.src, Local(self.dst))
        self.assertEqual(plan.folders[0].files, [("A/x", 1)])
        self.assertEqual(len(plan.notes), 1)
        self.assertRegex(plan.notes[0], r"Cannot read .*/A/secret: Permission denied")

    def test_leftover_staged_copy(self):
        make_files(self.src, {"A/x": 1})
        make_files(self.dst, {"A/x": 1, f"{STAGING}/A/x": 1})
        plan = scan(self.src, Local(self.dst))
        self.assertEqual(plan.folders[0].state, PRESENT)
        self.assertIn("holds older partial copies", plan.notes[0])

    def test_bad_sources(self):
        with self.assertRaisesRegex(SourceError, "does not exist. Is the drive mounted"):
            scan(self.tmp / "unplugged", Local(self.dst))
        (self.tmp / "file").write_text("x")
        with self.assertRaisesRegex(SourceError, "is not a folder"):
            scan(self.tmp / "file", Local(self.dst))

    def test_destination_inside_source(self):
        for dest in (self.src, self.src / "backup", self.src / "a" / ".."):
            with self.subTest(dest=dest), self.assertRaisesRegex(SourceError, "is inside the source"):
                scan(self.src, Local(dest))
        scan(self.src, Local(self.tmp / "src-other"))        # a shared prefix is not inside


if __name__ == "__main__":
    unittest.main()
