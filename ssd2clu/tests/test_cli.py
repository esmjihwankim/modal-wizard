import contextlib
import io
import os
import sys
import unittest
from unittest import mock

from fixtures import Case, make_files, tree
from ssd2clu import state
from ssd2clu import transfer as transfer_module
from ssd2clu.cli import main
from ssd2clu.destination import STAGING


class Cli(Case):
    def setUp(self):
        super().setUp()
        make_files(self.src, {"2026-12-01/a.npz": 2000, "2026-12-02/b.npz": 1000,
                              "2026-12-02/sub/c": 10, "2026-12-03/old": 5, "notes.txt": b"x"})
        make_files(self.dst, {"2026-12-03/theirs": b"theirs"})

    def run_cli(self, *args, answer=None):
        out, err = io.StringIO(), io.StringIO()
        ask = mock.Mock(return_value=answer) if answer is not None else mock.Mock(side_effect=EOFError)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err), \
                mock.patch("builtins.input", ask):
            try:
                code = main([str(a) for a in args])
            except SystemExit as exc:
                code = exc.code
        return code, out.getvalue(), err.getvalue(), ask

    def sent(self) -> list[str]:
        return sorted(n for n in os.listdir(self.dst) if n not in ("2026-12-03", STAGING))

    def test_dry_run(self):
        code, out, err, ask = self.run_cli(self.src, self.dst, "--dry-run")
        self.assertEqual((code, err), (0, ""))
        lines = out.splitlines()
        self.assertEqual(lines[0], f"From  {self.src}")
        self.assertEqual(lines[1], f"To    {self.dst}")
        self.assertEqual(lines[3].split(), ["folder", "size", "files"])
        self.assertEqual(lines[4].split(), ["2026-12-01", "2.0", "kB", "1"])
        self.assertEqual(lines[5].split(), ["2026-12-02", "1.0", "kB", "2"])
        self.assertIn("2 folders to send (3.0 kB); 1 already there: 2026-12-03.", out)
        self.assertIn("Only folders are sent. Not sent: notes.txt.", out)
        ask.assert_not_called()
        self.assertEqual(self.sent(), [])
        self.assertFalse((self.tmp / "state" / "ssd2clu" / "state.json").exists())

    def test_asks_before_sending(self):
        code, out, _, ask = self.run_cli(self.src, self.dst, answer="n")
        self.assertEqual(code, 0)
        ask.assert_called_once_with(f"Send 2 folders (3.0 kB) to {self.dst}? [y/N] ")
        self.assertIn("Nothing sent.", out)
        self.assertEqual(self.sent(), [])
        for answer in ("", None):                  # None: no terminal to answer from
            with self.subTest(answer=answer):
                self.run_cli(self.src, self.dst, answer=answer)
                self.assertEqual(self.sent(), [])

        code, out, err, _ = self.run_cli(self.src, self.dst, answer="y")
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.sent(), ["2026-12-01", "2026-12-02"])
        self.assertEqual(tree(self.dst / "2026-12-02"), tree(self.src / "2026-12-02"))
        self.assertEqual(tree(self.dst / "2026-12-03"), {"theirs": b"theirs"})
        self.assertIn("Sent 2026-12-01 (2.0 kB).", out)
        self.assertRegex(out, r"Sent 2 folders \(3.0 kB\) in 0:0\d")
        self.assertIn("1 folder already there, not sent.", out)
        self.assertRegex(out, r"Log: .*/state/ssd2clu/logs/.*\.log")

    def test_remembers_for_next_time(self):
        code, _, _, _ = self.run_cli(self.src, f"fakehost:{self.dst}", "--yes", "-j", "2",
                                     "--verify")
        self.assertEqual(code, 0)
        saved = state.load()
        self.assertEqual((saved.source, saved.dest, saved.jobs, saved.verify),
                         (str(self.src), f"fakehost:{self.dst}", 2, True))

        make_files(self.src, {"2026-12-04/new": 7})
        code, out, _, _ = self.run_cli("--yes")                    # the saved paths and options
        self.assertEqual(code, 0)
        self.assertIn("Sending 1 folder (7 B) with 2 parallel streams, verifying checksums.", out)
        self.assertEqual(self.sent(), ["2026-12-01", "2026-12-02", "2026-12-04"])

        code, out, _, ask = self.run_cli()
        self.assertEqual(code, 0)
        self.assertIn("Nothing to send.", out)
        ask.assert_not_called()

    def test_creates_the_destination(self):
        dest = self.tmp / "new" / "traces"
        code, out, _, _ = self.run_cli(self.src, dest, "--yes")
        self.assertEqual(code, 0)
        self.assertIn(f"{dest} does not exist yet; it will be created.", out)
        self.assertEqual(sorted(os.listdir(dest)), ["2026-12-01", "2026-12-02", "2026-12-03"])

    def test_usage_errors(self):
        code, _, err, _ = self.run_cli(self.src)
        self.assertEqual(code, 2)
        self.assertIn("give both SOURCE and DEST, or neither", err)
        code, _, err, _ = self.run_cli()
        self.assertEqual(code, 2)
        self.assertIn("none saved from an earlier transfer", err)
        code, _, err, _ = self.run_cli(self.src, self.dst, "-j", "0")
        self.assertEqual(code, 2)
        self.assertIn("--jobs takes 1 to 16", err)

    def test_missing_source(self):
        code, _, err, _ = self.run_cli(self.tmp / "unplugged", self.dst, "--yes")
        self.assertEqual(code, 1)
        self.assertIn("does not exist. Is the drive mounted?", err)

    def test_unreachable_destination(self):
        self.env(FAKESSH_REFUSE="Permission denied (publickey).")
        code, _, err, _ = self.run_cli(self.src, "fakehost:/data", "--yes")
        self.assertEqual(code, 1)
        self.assertIn("cannot connect to fakehost: Permission denied (publickey).", err)

    def test_failure_exit_code(self):
        self.lock(self.src / "2026-12-02" / "b.npz")
        with mock.patch.object(transfer_module, "BACKOFF_S", (0, 0)):
            code, out, err, _ = self.run_cli(self.src, self.dst, "--yes")
        self.assertEqual(code, 1)
        self.assertEqual(self.sent(), ["2026-12-01"])
        self.assertIn("ssd2clu: error: 2026-12-02: rsync: some files were not transferred", err)
        self.assertIn("Failed: 2026-12-02. Run again to retry; what arrived is kept.", out)
        self.assertTrue((self.dst / STAGING / "2026-12-02").is_dir())

    def test_install_launcher(self):
        self.env(XDG_DATA_HOME=str(self.tmp / "share"))
        code, out, _, _ = self.run_cli("--install-launcher")
        self.assertEqual(code, 0)
        entry = (self.tmp / "share" / "applications" / "ssd2clu.desktop").read_text()
        self.assertIn(f"Exec={sys.executable} -m ssd2clu --gui\n", entry)
        self.assertIn("Terminal=false", entry)


if __name__ == "__main__":
    unittest.main()
