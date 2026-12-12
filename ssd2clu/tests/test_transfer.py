import os
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

from fixtures import FULL_RSYNC, Case, make_files, tree
from ssd2clu import transfer as transfer_module
from ssd2clu.destination import STAGING, Local, Remote
from ssd2clu.scan import NEW, RESUME, Folder, scan
from ssd2clu.transfer import (DONE, ERROR, FAILED, SENDING, STOPPED, WARN, FolderChange,
                              Message, Summary, Transfer, _detail, _take, make_batches)


def folder(name: str, sizes: list[int]) -> Folder:
    files = [(f"{name}/f{i:03d}", size) for i, size in enumerate(sizes)]
    return Folder(name, NEW, sum(sizes), files)


class Batches(unittest.TestCase):
    def test_order_sizes_and_parts(self):
        folders = [folder("a", [50] * 10), folder("b", [10] * 30), folder("c", [5000])]
        with mock.patch.multiple(transfer_module, MIN_BATCH=100, MAX_BATCH=10_000):
            batches = make_batches(folders, jobs=2)        # 5800 bytes / 8 batches: 725 each
        self.assertEqual([p for b in batches for p in b.paths],
                         [p for f in folders for p, _ in f.files])     # every file, in order
        self.assertEqual([b.folders for b in batches], [["a", "b"], ["b"], ["c"]])
        self.assertEqual([b.size for b in batches], [720, 80, 5000])   # c is too big to share
        self.assertEqual(batches[0].parts, [["a", 500], ["b", 220]])

    def test_file_count_limit(self):
        with mock.patch.multiple(transfer_module, MIN_BATCH_FILES=10, MAX_BATCH_FILES=20):
            capped = make_batches([folder("a", [1] * 95)], jobs=1)     # 95 / 4 is above 20
            raised = make_batches([folder("a", [1] * 30)], jobs=1)     # 30 / 4 is below 10
        self.assertEqual([len(b.paths) for b in capped], [20, 20, 20, 20, 15])
        self.assertEqual([len(b.paths) for b in raised], [10, 10, 10])

    def test_bounds(self):
        with mock.patch.multiple(transfer_module, MIN_BATCH=1000, MAX_BATCH=2000):
            self.assertEqual(len(make_batches([folder("a", [100] * 10)], jobs=4)), 1)
            self.assertEqual(len(make_batches([folder("a", [100] * 100)], jobs=1)), 5)
        self.assertEqual(make_batches([folder("a", [])], jobs=4), [])


class Output(unittest.TestCase):
    def test_progress_and_messages(self):
        seen, lines = [], []
        _take(b"     1,234,567  12%   10.50MB/s    0:00:10 (xfr#3, to-chk=10/20)", lines,
              seen.append)
        _take(b"  300000003 100%  2.17GB/s  0:00:00 (xfr#1, to-chk=0/7)", lines, seen.append)
        _take(b'rsync: [sender] send_files failed to open "x": Permission denied (13)', lines,
              seen.append)
        _take(b"  ", lines, seen.append)
        self.assertEqual(seen, [1234567, 300000003])
        self.assertEqual(len(lines), 1)

    def test_detail(self):
        self.assertEqual(_detail(["rsync: a", "rsync: b",
                                  "rsync error: some files were not transferred (code 23)"]),
                         "rsync: a (and 1 more)")
        self.assertEqual(_detail(["rsync error: x"]), "rsync error: x")
        self.assertEqual(_detail([]), "no message")

    def test_summary(self):
        s = Summary(sent=("a", "b"), failed=("c",), stopped=(), present=3, bytes=2_000_000_000,
                    seconds=10)
        self.assertFalse(s.ok)
        self.assertEqual(s.lines(), [
            "Sent 2 folders (2.0 GB) in 0:10, 200.0 MB/s.",
            "Failed: c. Run again to retry; what arrived is kept.",
            "3 folders already there, not sent."])
        self.assertEqual(Summary((), (), (), 0, 0, 0).lines(), ["Nothing to send."])


class Run(Case):
    def run_transfer(self, dest=None, **options):
        plan = scan(self.src, dest or Local(self.dst))
        events = []
        transfer = Transfer(plan, emit=events.append, **options)
        return transfer.run(), events, transfer

    def messages(self, events, level):
        return [e.text for e in events if isinstance(e, Message) and e.level == level]

    def test_sends_new_folders_only(self):
        files = {"A/meta.yaml": b"meta", "A/radar/frames.npz": 3_000_000, "A/radar/empty/": 0,
                 "A/gps.npz": 1000, "B/x": 10, "C/": 0, 'it\'s "odd" (1)/f': 5}
        for kind in ("local", "remote"):
            with self.subTest(kind=kind):
                self.src, self.dst = self.tmp / kind / "src", self.tmp / kind / "dst"
                make_files(self.src, files)
                os.symlink("meta.yaml", self.src / "A" / "link")
                os.utime(self.src / "A" / "radar", (1_700_000_000, 1_700_000_000))
                os.utime(self.src / "A", (1_600_000_000, 1_600_000_000))
                make_files(self.dst, {"B/mine": b"mine"})
                dest = Local(self.dst) if kind == "local" else Remote("fakehost", str(self.dst))

                summary, events, transfer = self.run_transfer(dest)
                self.assertTrue(summary.ok)
                self.assertEqual(summary.sent, ("A", "C", 'it\'s "odd" (1)'))
                self.assertEqual((summary.present, summary.bytes), (1, 3_001_009))
                self.assertEqual(tree(self.dst / "A"), tree(self.src / "A"))
                self.assertEqual(tree(self.dst / 'it\'s "odd" (1)'), tree(self.src / 'it\'s "odd" (1)'))
                self.assertEqual(tree(self.dst / "C"), {})
                self.assertEqual(tree(self.dst / "B"), {"mine": b"mine"})     # left alone
                self.assertEqual(sorted(os.listdir(self.dst)), ["A", "B", "C", 'it\'s "odd" (1)'])
                for rel in ("A", "A/radar", "A/radar/frames.npz", "A/gps.npz"):
                    self.assertEqual(int(os.stat(self.dst / rel).st_mtime),
                                     int(os.stat(self.src / rel).st_mtime), rel)
                self.assertEqual(self.messages(events, ERROR), [])
                done = [e.name for e in events if isinstance(e, FolderChange) and e.status == DONE]
                self.assertEqual(sorted(done), sorted(summary.sent))
                progress = transfer.snapshot()
                self.assertEqual((progress.done, progress.total, progress.folders),
                                 (3_001_009, 3_001_009, {}))

    def test_many_batches_per_folder(self):
        make_files(self.src, {**{f"A/{i:02d}": 1000 for i in range(30)},
                              **{f"B/sub/{i:02d}": 10 for i in range(12)}})
        with mock.patch.multiple(transfer_module, MIN_BATCH=1, MIN_BATCH_FILES=4):
            for jobs in (1, 3):
                with self.subTest(jobs=jobs):
                    self.dst = self.tmp / f"dst{jobs}"
                    summary, _, _ = self.run_transfer(jobs=jobs)
                    self.assertEqual(summary.sent, ("A", "B"))
                    self.assertEqual(tree(self.dst), tree(self.src))

    def test_nothing_to_send(self):
        make_files(self.src, {"A/x": 1})
        make_files(self.dst, {"A/y": 1})
        summary, events, _ = self.run_transfer()
        self.assertTrue(summary.ok)
        self.assertEqual(summary.lines(), ["1 folder already there, not sent."])
        self.assertFalse((self.dst / STAGING).exists())
        self.assertEqual(events, [])

    def test_resume(self):
        make_files(self.src, {"A/big": 2_000_000, "A/small": 100, "A/sub/more": 50})
        staged = self.dst / STAGING / "A"
        make_files(staged, {"small": (self.src / "A" / "small").read_bytes(), "sub/": 0,
                            ".rsync-partial/big": (self.src / "A" / "big").read_bytes()[:900_000]})
        st = os.stat(self.src / "A" / "small")
        os.utime(staged / "small", ns=(st.st_atime_ns, st.st_mtime_ns))
        plan = scan(self.src, Local(self.dst))
        self.assertEqual(plan.folders[0].state, RESUME)
        summary = Transfer(plan).run()
        self.assertEqual(summary.sent, ("A",))
        self.assertEqual(tree(self.dst / "A"), tree(self.src / "A"))   # no partial left in it
        self.assertFalse((self.dst / STAGING).exists())

    def test_unreadable_file_fails_only_its_folder(self):
        make_files(self.src, {"A/ok": 10, "A/secret": 10, "B/ok": 10})
        self.lock(self.src / "A" / "secret")
        with mock.patch.object(transfer_module, "BACKOFF_S", (0, 0)):
            summary, events, transfer = self.run_transfer()
        self.assertEqual((summary.sent, summary.failed, summary.stopped), (("B",), ("A",), ()))
        self.assertIsNone(summary.error)
        self.assertFalse((self.dst / "A").exists())
        self.assertTrue((self.dst / STAGING / "A" / "ok").exists())    # kept for the next run
        self.assertEqual(tree(self.dst / "B"), tree(self.src / "B"))
        errors = self.messages(events, ERROR)
        self.assertEqual(len(errors), 1)
        self.assertRegex(errors[0], r'^A: rsync: some files were not transferred: .*secret.*'
                                    r'Permission denied')
        self.assertEqual(transfer.status, {"A": FAILED, "B": DONE})

    def test_destination_takes_the_name_meanwhile(self):
        make_files(self.src, {"A/x": 10})
        plan = scan(self.src, Local(self.dst))
        make_files(self.dst, {"A/theirs": b"theirs"})
        summary = Transfer(plan).run()
        self.assertEqual(summary.failed, ("A",))
        self.assertEqual(tree(self.dst / "A"), {"theirs": b"theirs"})
        self.assertTrue((self.dst / STAGING / "A" / "x").exists())

    def test_verify_finds_and_repairs_a_bad_copy(self):
        make_files(self.src, {"A/data": 1_000_000})
        good = (self.src / "A" / "data").read_bytes()
        bad = bytearray(good)
        bad[1000] ^= 0xFF
        staged = self.dst / STAGING / "A" / "data"
        make_files(self.dst, {f"{STAGING}/A/data": bytes(bad)})
        st = os.stat(self.src / "A" / "data")
        os.utime(staged, ns=(st.st_atime_ns, st.st_mtime_ns))    # same size and time: looks done
        summary, events, _ = self.run_transfer(verify=True)
        self.assertEqual(summary.sent, ("A",))
        self.assertEqual((self.dst / "A" / "data").read_bytes(), good)
        self.assertIn("Checksums differed, sent again: A/data.", self.messages(events, WARN))

    def test_stop(self):
        make_files(self.src, {"A/x": 1000, "B/y": 1000})
        self.env(FAKESSH_DELAY="30")
        plan = scan(self.src, Remote("fakehost", str(self.dst)))
        transfer = Transfer(plan)
        result = []
        thread = threading.Thread(target=lambda: result.append(transfer.run()))
        thread.start()
        deadline = time.monotonic() + 10
        while SENDING not in transfer.status.values() and time.monotonic() < deadline:
            time.sleep(0.05)
        time.sleep(0.3)                                    # rsync waits on the slow far side
        started = time.monotonic()
        transfer.stop()
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertLess(time.monotonic() - started, 5)
        self.assertEqual(result[0].stopped, ("A", "B"))
        self.assertEqual(transfer.status, {"A": STOPPED, "B": STOPPED})
        self.assertEqual(os.listdir(self.dst), [])        # nothing arrived, nothing published

    def test_destination_full_ends_the_run(self):
        make_files(self.src, {"A/x": 10, "B/y": 10})
        bin_dir = self.tmp / "full"
        bin_dir.mkdir()
        (bin_dir / "rsync").write_text(FULL_RSYNC)
        (bin_dir / "rsync").chmod(0o755)
        self.env(PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
                 FAKERSYNC_LOG=str(self.tmp / "rsync.log"))
        summary, events, _ = self.run_transfer()
        self.assertRegex(summary.error, r"^The destination is full: .*No space left on device")
        self.assertEqual((summary.sent, summary.failed), ((), ()))
        self.assertEqual(summary.stopped, ("A", "B"))
        self.assertEqual(len((self.tmp / "rsync.log").read_text().splitlines()), 1)   # no retry
        self.assertEqual(self.messages(events, WARN), [])

    def test_lost_connection_ends_the_run(self):
        make_files(self.src, {"A/x": 10})
        self.env(FAKESSH_DROP="1")
        with mock.patch.object(transfer_module, "BACKOFF_S", (0, 0)):
            summary, events, _ = self.run_transfer(Remote("fakehost", str(self.dst)))
        self.assertRegex(summary.error, r"^Lost the connection to fakehost:.*closed by remote host")
        self.assertEqual(summary.stopped, ("A",))
        tries = [c for c in self.ssh_calls() if "rsync --server" in c]
        self.assertEqual(len(tries), 3)
        self.assertEqual(len(self.messages(events, WARN)), 2)        # "trying again", twice

    def test_rsync_missing(self):
        make_files(self.src, {"A/x": 10})
        self.env(PATH=str(self.tmp / "bin"))
        summary, _, _ = self.run_transfer()
        self.assertRegex(summary.error, "rsync is not installed on this machine")
        self.assertEqual(summary.stopped, ("A",))


if __name__ == "__main__":
    unittest.main()
