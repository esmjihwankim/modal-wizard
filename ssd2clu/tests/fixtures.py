"""Shared by the tests: trees of files, and an ssh that runs its commands on this machine."""

import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

FAKE_SSH = r"""#!/bin/sh
# Test stand-in for ssh: drops the options and the host, and runs the command
# here, in $HOME as ssh would. Variables the tests set:
#   FAKESSH_LOG         file that gets one line per call, the arguments
#   FAKESSH_REFUSE      fail the way ssh does, with this message
#   FAKESSH_NO_CIPHERS  fail like an ssh that does not know a cipher passed with -c
#   FAKESSH_NOISE       print this first, like a chatty login script
#   FAKESSH_PATH        PATH on the far side
#   FAKESSH_DELAY       seconds to wait before starting the far side's rsync
#   FAKESSH_DROP        fail the far side's rsync as a dropped connection does
echo "$*" >> "${FAKESSH_LOG:-/dev/null}"
ciphers=
while [ $# -gt 0 ]; do
  case "$1" in
    -c) ciphers=1; shift 2 ;;
    -o|-p|-l|-i|-F|-J) shift 2 ;;
    -*) shift ;;
    *) break ;;
  esac
done
shift
if [ -n "$FAKESSH_REFUSE" ]; then echo "$FAKESSH_REFUSE" >&2; exit 255; fi
if [ -n "$ciphers" ] && [ -n "$FAKESSH_NO_CIPHERS" ]; then
  echo "Unknown cipher type 'aes128-gcm@openssh.com'" >&2; exit 255
fi
cd "$HOME" || exit 255
if [ -n "$FAKESSH_NOISE" ]; then printf '%s\n' "$FAKESSH_NOISE"; fi
if [ -n "$FAKESSH_PATH" ]; then PATH=$FAKESSH_PATH; export PATH; fi
case "$*" in
  *"rsync --server"*)
    if [ -n "$FAKESSH_DROP" ]; then echo "Connection to fakehost closed by remote host." >&2; exit 255; fi
    if [ -n "$FAKESSH_DELAY" ]; then sleep "$FAKESSH_DELAY"; fi ;;
esac
exec /bin/sh -c "$*"
"""

# An rsync that finds the destination full. FAKERSYNC_LOG gets a line per run.
FULL_RSYNC = r"""#!/bin/sh
if [ "$1" = "--version" ]; then echo "rsync  version 3.2.8  protocol version 31"; exit 0; fi
echo run >> "$FAKERSYNC_LOG"
echo 'rsync: [receiver] write failed on "/x/A/f": No space left on device (28)' >&2
echo 'rsync error: error in file IO (code 11) at receiver.c(381) [receiver=3.2.8]' >&2
exit 11
"""


def make_files(root: Path, files: dict[str, int | bytes]) -> None:
    """Create files under ``root``.

    A size gives that many random bytes, bytes are written as they are, and a
    name ending in ``/`` is an empty folder.
    """
    for name, content in files.items():
        path = root / name
        if name.endswith("/"):
            path.mkdir(parents=True, exist_ok=True)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(os.urandom(content) if isinstance(content, int) else content)


def tree(root: Path) -> dict[str, object]:
    """Everything under ``root`` by relative path: bytes for a file, ``"dir"`` for a
    folder, ``("link", target)`` for a link."""
    out: dict[str, object] = {}
    for here, dirs, files in os.walk(root):
        for name in [*dirs, *files]:
            path = Path(here, name)
            rel = str(path.relative_to(root))
            if path.is_symlink():
                out[rel] = ("link", os.readlink(path))
            elif path.is_dir():
                out[rel] = "dir"
            else:
                out[rel] = path.read_bytes()
    return out


class Case(unittest.TestCase):
    """A temporary folder with ``src`` and ``dst`` in it, the fake ssh first on PATH,
    and the saved state kept in the temporary folder too."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        bin_dir = self.tmp / "bin"
        bin_dir.mkdir()
        (bin_dir / "ssh").write_text(FAKE_SSH)
        (bin_dir / "ssh").chmod(0o755)
        self.ssh_log = self.tmp / "ssh.log"
        env = {"PATH": f"{bin_dir}{os.pathsep}{os.environ['PATH']}",
               "XDG_STATE_HOME": str(self.tmp / "state"),
               "FAKESSH_LOG": str(self.ssh_log)}
        patcher = mock.patch.dict(os.environ, env)        # restores the whole environment
        patcher.start()
        self.addCleanup(patcher.stop)
        for name in [n for n in os.environ if n.startswith("FAKESSH_") and n != "FAKESSH_LOG"]:
            del os.environ[name]
        self.src = self.tmp / "src"
        self.dst = self.tmp / "dst"
        self.src.mkdir()

    def env(self, **values: str) -> None:
        """Set environment variables for the rest of the test."""
        patcher = mock.patch.dict(os.environ, values)
        patcher.start()
        self.addCleanup(patcher.stop)

    def lock(self, path: Path) -> None:
        """Make ``path`` unreadable until the end of the test."""
        mode = path.stat().st_mode
        path.chmod(0)
        self.addCleanup(path.chmod, mode)

    def ssh_calls(self) -> list[str]:
        return self.ssh_log.read_text().splitlines() if self.ssh_log.exists() else []
