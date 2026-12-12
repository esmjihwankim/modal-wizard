import os
import unittest
from pathlib import Path

from fixtures import Case, make_files
from ssd2clu.destination import (STAGING, TEMP, DestinationError, Local, Remote, parse)


class Parse(unittest.TestCase):
    def test_remote(self):
        cases = {
            "host:/data/traces": ("host", "/data/traces", "/data/traces"),
            "me@host:rel/traces": ("me@host", "rel/traces", "rel/traces"),
            "host:": ("host", "", "."),
            "host:~": ("host", "~", "."),
            "host:~/traces": ("host", "~/traces", "traces"),
            "[fe80::1]:/x": ("[fe80::1]", "/x", "/x"),
            "me@[fe80::1]:/x": ("me@[fe80::1]", "/x", "/x"),
            " host:/a b ": ("host", "/a b", "/a b"),
        }
        for text, (host, path, folder) in cases.items():
            with self.subTest(text=text):
                dest = parse(text)
                self.assertIsInstance(dest, Remote)
                self.assertEqual((dest.host, dest.path, dest.dir), (host, path, folder))
                self.assertEqual(str(dest), text.strip())

    def test_local(self):
        for text in ("/data/traces", "./a:b", "relative/path", "~/traces", "/a:b"):
            with self.subTest(text=text):
                self.assertIsInstance(parse(text), Local)
        self.assertEqual(parse("~/traces").path, Path.home() / "traces")

    def test_empty(self):
        with self.assertRaises(DestinationError):
            parse("  ")

    def test_targets(self):
        self.assertEqual(Remote("h", "/d").target(STAGING), f"h:/d/{STAGING}/")
        self.assertEqual(Remote("h", "").target(STAGING), f"h:./{STAGING}/")
        self.assertEqual(Remote("h", "~/d").target(STAGING), f"h:d/{STAGING}/")
        self.assertEqual(Local(Path("/d")).target(STAGING), f"/d/{STAGING}/")

    def test_rsync_options(self):
        self.assertEqual(Local(Path("/d")).rsync_options(), [])
        options = Remote("h", "/d").rsync_options()
        self.assertEqual(options[:2], ["-s", "-e"])
        self.assertIn("BatchMode=yes", options[2])
        self.assertIn("-c aes128-gcm@openssh.com,", options[2])

    def test_ipv6_is_bare_for_ssh(self):
        dest = Remote("me@[fe80::1]", "/x")
        self.assertEqual(dest._login, "me@fe80::1")
        self.assertEqual(dest.target("s"), "me@[fe80::1]:/x/s/")


class Operations(Case):
    """The same operations on a local folder and over (fake) ssh."""

    def dests(self):
        return [Local(self.dst), Remote("fakehost", str(self.dst))]

    def test_missing(self):
        for dest in self.dests():
            with self.subTest(dest=type(dest).__name__):
                listing = dest.scan()
                self.assertFalse(listing.exists)
                self.assertEqual((listing.names, listing.staged), (frozenset(), frozenset()))

    def test_listing(self):
        names = ["a", "b c", "-dash", "new\nline", ".hidden", "it's \"q\"", "file"]
        make_files(self.dst, {**{f"{n}/": 0 for n in names[:-1]}, "file": b"x",
                              f"{STAGING}/x/": 0, f"{STAGING}/y z/": 0})
        for dest in self.dests():
            with self.subTest(dest=type(dest).__name__):
                listing = dest.scan()
                self.assertTrue(listing.exists)
                self.assertEqual(listing.names, frozenset([*names, STAGING]))
                self.assertEqual(listing.staged, frozenset({"x", "y z"}))

    def test_not_a_folder(self):
        self.dst.write_text("x")
        for dest in self.dests():
            with self.subTest(dest=type(dest).__name__), \
                    self.assertRaisesRegex(DestinationError, "is not a folder"):
                dest.scan()

    def test_prepare_publish_cleanup(self):
        for dest in self.dests():
            with self.subTest(dest=type(dest).__name__):
                if self.dst.exists():
                    for here, dirs, files in os.walk(self.dst, topdown=False):
                        for name in files:
                            os.unlink(os.path.join(here, name))
                        for name in dirs:
                            os.rmdir(os.path.join(here, name))
                    os.rmdir(self.dst)
                dest.prepare()
                self.assertTrue((self.dst / STAGING / TEMP).is_dir())
                make_files(self.dst, {f"{STAGING}/a/f": b"1", f"{STAGING}/b/f": b"2",
                                      f"{STAGING}/c d/f": b"3", "b/old": b"old"})
                moved = dest.publish(["a", "b", "c d"])
                self.assertEqual(moved, {"a": None, "c d": None,
                                         "b": "the destination has that name already"})
                self.assertEqual((self.dst / "a" / "f").read_bytes(), b"1")
                self.assertEqual((self.dst / "c d" / "f").read_bytes(), b"3")
                self.assertEqual((self.dst / "b" / "old").read_bytes(), b"old")   # untouched
                self.assertTrue((self.dst / STAGING / "b" / "f").exists())        # kept staged
                dest.cleanup()
                self.assertTrue((self.dst / STAGING / "b").exists())              # not empty: kept
                os.unlink(self.dst / STAGING / "b" / "f")
                os.rmdir(self.dst / STAGING / "b")
                dest.cleanup()
                self.assertFalse((self.dst / STAGING).exists())

    def test_publish_reports_a_failed_move(self):
        for dest in self.dests():
            with self.subTest(dest=type(dest).__name__):
                self.dst.mkdir(exist_ok=True)
                why = dest.publish(["nothing-staged"])["nothing-staged"]
                self.assertIsNotNone(why)
                self.assertFalse((self.dst / "nothing-staged").exists())


class OverSsh(Case):
    def test_relative_to_home(self):
        self.env(HOME=str(self.tmp))
        make_files(self.dst, {"a/": 0})
        for text in ("fakehost:dst", "fakehost:~/dst"):
            with self.subTest(text=text):
                self.assertEqual(parse(text).scan().names, frozenset({"a"}))

    def test_login_script_noise(self):
        self.env(FAKESSH_NOISE="Welcome to the cluster!")
        make_files(self.dst, {"a/": 0})
        self.assertEqual(Remote("fakehost", str(self.dst)).scan().names, frozenset({"a"}))

    def test_refused(self):
        self.env(FAKESSH_REFUSE="me@fakehost: Permission denied (publickey,password).")
        with self.assertRaises(DestinationError) as caught:
            Remote("fakehost", str(self.dst)).scan()
        self.assertIn("cannot connect to fakehost: me@fakehost: Permission denied", str(caught.exception))
        self.assertIn("ssh-copy-id fakehost", str(caught.exception))

    def test_unknown_host_key(self):
        self.env(FAKESSH_REFUSE="Host key verification failed.")
        with self.assertRaisesRegex(DestinationError, "connect once with `ssh fakehost`"):
            Remote("fakehost", str(self.dst)).scan()

    def test_cipher_list_refused(self):
        self.env(FAKESSH_NO_CIPHERS="1")
        dest = Remote("fakehost", str(self.dst))
        self.assertFalse(dest.scan().exists)
        calls = self.ssh_calls()
        self.assertEqual(len(calls), 2)
        self.assertIn(" -c ", calls[0])
        self.assertNotIn(" -c ", calls[1])
        self.assertNotIn(" -c ", dest.rsync_options()[2])     # and rsync is not given it either

    def test_no_rsync_there(self):
        only_sh = self.tmp / "only-sh"
        only_sh.mkdir()
        os.symlink("/bin/sh", only_sh / "sh")
        self.env(FAKESSH_PATH=str(only_sh))
        with self.assertRaisesRegex(DestinationError, "rsync is not installed on fakehost"):
            Remote("fakehost", str(self.dst)).scan()

    def test_prepare_fails(self):
        self.dst.write_text("a file in the way")
        with self.assertRaisesRegex(DestinationError, f"cannot create .*{STAGING} on fakehost"):
            Remote("fakehost", str(self.dst)).prepare()


if __name__ == "__main__":
    unittest.main()
