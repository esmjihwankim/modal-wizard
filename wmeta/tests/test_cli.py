import contextlib
import io
import os
import unittest
from unittest import mock

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from fixtures import Case, make_trace          # noqa: E402
from wmeta.cli import main                      # noqa: E402


class Cli(Case):
    def setUp(self):
        super().setUp()
        self.a = make_trace(self.tmp / "traces" / "2026-12-12-10-20-44")
        self.b = make_trace(self.tmp / "traces" / "2026-12-12-10-42-26")

    def run_cli(self, *argv):
        err = io.StringIO()
        with mock.patch("wmeta.gui.main", return_value=0) as window, \
                contextlib.redirect_stderr(err):
            code = main([str(arg) for arg in argv])
        return code, window, err.getvalue()

    def test_a_folder_of_traces(self):
        code, window, _ = self.run_cli(self.tmp / "traces")
        self.assertEqual(code, 0)
        window.assert_called_once_with([self.a, self.b], gps=False)

    def test_one_trace_or_its_meta_yaml(self):
        for path in (self.a, self.a / "meta.yaml"):
            with self.subTest(path=path):
                code, window, _ = self.run_cli(path, "--gps2loc")
                self.assertEqual(code, 0)
                window.assert_called_once_with([self.a], gps=True)

    def test_paths_that_are_not_folders(self):
        err = io.StringIO()
        with self.assertRaises(SystemExit) as stop, contextlib.redirect_stderr(err):
            main([str(self.tmp / "nowhere"), str(self.a / "gps.npz")])
        self.assertEqual(stop.exception.code, 2)
        self.assertIn(f"not found: {self.tmp / 'nowhere'}", err.getvalue())
        self.assertIn(f"not a folder: {self.a / 'gps.npz'}", err.getvalue())

    def test_no_traces(self):
        (self.tmp / "empty" / "radar").mkdir(parents=True)
        (self.tmp / "empty" / "radar" / "meta.yaml").write_text("type: radar\n")
        code, window, err = self.run_cli(self.tmp / "empty")
        self.assertEqual(code, 1)
        window.assert_not_called()
        self.assertIn("no trace folders found", err)


if __name__ == "__main__":
    unittest.main()
