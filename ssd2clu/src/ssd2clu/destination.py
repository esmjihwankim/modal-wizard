"""Where the folders go: a folder on this machine, or ``host:path`` over ssh.

A folder is sent into a staging folder inside the destination and renamed into
place only once all of it has arrived. A name at the destination therefore
always stands for a complete folder, which is what lets a folder whose name is
already there be skipped without looking inside it.
"""

from __future__ import annotations

import os
import posixpath
import re
import shlex
import subprocess
from dataclasses import dataclass
from pathlib import Path

STAGING = ".ssd2clu-incoming"       # in the destination: folders still arriving
TEMP = ".tmp"                       # in STAGING: rsync's temporary files, out of the folders' way

# OpenSSH's default ciphers with AES-GCM moved to the front. With the AES
# instructions every recent CPU has, it runs several times faster than
# ChaCha20, which OpenSSH otherwise picks.
CIPHERS = ("aes128-gcm@openssh.com,aes256-gcm@openssh.com,chacha20-poly1305@openssh.com,"
           "aes128-ctr,aes192-ctr,aes256-ctr")

SSH_OPTIONS = (
    "-T", "-x",                        # no terminal, no X11
    "-o", "BatchMode=yes",             # fail at once rather than wait for a password or a prompt
    "-o", "ConnectTimeout=20",
    "-o", "ServerAliveInterval=15",    # give up on a dead connection after about two minutes
    "-o", "ServerAliveCountMax=8",
    "-o", "Compression=no",
)

# `host:path`, `user@host:path` or `[ipv6]:path`. As with rsync and scp, a
# slash before the first colon makes it a local path: `./a:b`.
_REMOTE_RE = re.compile(r"((?:[^@/:\[\]]+@)?(?:\[[^\]/]+\]|[^@/:\[\]]+)):(.*)", re.S)

_CIPHER_RE = re.compile(r"cipher", re.I)

_SSH_HINTS = (
    ("Permission denied", "ssh needs to log in without a password: set up a key with "
                          "`ssh-copy-id {host}`, or load yours with `ssh-add`"),
    ("Host key verification failed", "connect once with `ssh {host}` and accept the host's key"),
    ("Could not resolve hostname", "check the host name, and that you are online (and on the "
                                   "VPN, if the host needs it)"),
    ("timed out", "check the network, and the VPN if the host needs it"),
    ("No route to host", "check the network, and the VPN if the host needs it"),
    ("Connection refused", "the host does not accept ssh connections on that port"),
)

# The scripts below run under `sh -s` on the far side, whatever the login shell
# is. Each is preceded by assignments of d (the destination), s (STAGING) and t
# (TEMP), and answers with NUL-separated words after a marker (itself after a
# NUL), so that anything a login script prints first is skipped.
_MARK = b"ssd2clu"

_SCAN = r"""
LC_ALL=C; export LC_ALL
printf '\0%s\0' ssd2clu
command -v rsync >/dev/null 2>&1 || { printf '%s\0' norsync; exit 0; }
if [ ! -e "$d" ] && [ ! -L "$d" ]; then printf '%s\0' missing; exit 0; fi
[ -d "$d" ] || { printf '%s\0' notdir; exit 0; }
cd -- "$d" || exit 3
printf '%s\0' ok
for f in * .[!.]* ..?*; do
  if [ -e "$f" ] || [ -L "$f" ]; then printf 'n%s\0' "$f"; fi
done
if [ -d "$s" ] && cd -- "$s"; then
  for f in * .[!.]* ..?*; do
    if [ -e "$f" ] || [ -L "$f" ]; then printf 's%s\0' "$f"; fi
  done
fi
"""

_PREPARE = r"""
mkdir -p -- "$d/$s/$t"
"""

# The names to publish are the positional parameters.
_PUBLISH = r"""
cd -- "$d" || exit 3
printf '\0%s\0' ssd2clu
for n do
  if [ -e "$n" ] || [ -L "$n" ]; then printf '%s\0' exists
  elif mv -- "$s/$n" "$n"; then printf '%s\0' moved
  else printf '%s\0' failed
  fi
done
"""

_CLEANUP = r"""
cd -- "$d" 2>/dev/null || exit 0
rmdir -- "$s/$t" "$s" 2>/dev/null
exit 0
"""


class DestinationError(Exception):
    """The destination cannot be reached or used; the message says why."""


@dataclass(frozen=True)
class Listing:
    """What the destination holds.

    Attributes:
        exists: the destination folder exists.
        names: the entries directly in it.
        staged: the folders in its staging folder, which a run that did not
            finish left behind.
    """

    exists: bool
    names: frozenset[str]
    staged: frozenset[str]


class Local:
    """A folder on this machine: another disk, or a cluster's storage mounted here."""

    def __init__(self, path: Path) -> None:
        self.path = Path(path)

    def __str__(self) -> str:
        return str(self.path)

    def rsync_options(self) -> list[str]:
        return []

    def target(self, sub: str) -> str:
        """The rsync destination argument for the folder ``sub`` inside this one."""
        return os.path.join(self.path, sub, "")

    def scan(self) -> Listing:
        try:
            names = frozenset(os.listdir(self.path))
        except FileNotFoundError:
            return Listing(False, frozenset(), frozenset())
        except NotADirectoryError:
            raise DestinationError(f"{self.path} is not a folder") from None
        except OSError as exc:
            raise DestinationError(f"cannot read {self.path}: {exc.strerror}") from exc
        try:
            staged = frozenset(os.listdir(self.path / STAGING))
        except OSError:
            staged = frozenset()
        return Listing(True, names, staged)

    def prepare(self) -> None:
        """Create the destination, if need be, and its staging folder."""
        try:
            os.makedirs(self.path / STAGING / TEMP, exist_ok=True)
        except OSError as exc:
            raise DestinationError(f"cannot create {self.path / STAGING}: {exc.strerror}") from exc

    def publish(self, names: list[str]) -> dict[str, str | None]:
        """Move staged folders into place; for each name, None or why it stayed staged."""
        out: dict[str, str | None] = {}
        for name in names:
            if os.path.lexists(self.path / name):
                out[name] = "the destination has that name already"
                continue
            try:
                os.rename(self.path / STAGING / name, self.path / name)
            except OSError as exc:
                out[name] = exc.strerror
            else:
                out[name] = None
        return out

    def cleanup(self) -> None:
        """Remove the staging folder if nothing is left in it."""
        for path in (self.path / STAGING / TEMP, self.path / STAGING):
            try:
                os.rmdir(path)
            except FileNotFoundError:
                continue
            except OSError:
                return


class Remote:
    """A folder on another machine, reached with ssh: ``host:path``.

    ``host`` is anything ssh accepts, so the aliases, keys, jump hosts and
    connection sharing set up in ``~/.ssh/config`` all apply. A relative path,
    like ``~/path``, is relative to the home folder.
    """

    def __init__(self, host: str, path: str) -> None:
        self.host = host
        self.path = path
        if path in ("", "~", "~/"):
            path = "."
        elif path.startswith("~/"):
            path = path[2:]                    # ssh and rsync start in the home folder anyway
        self.dir = path
        self._login = host.replace("[", "").replace("]", "")    # ssh takes an IPv6 address bare
        self._ciphers = True

    def __str__(self) -> str:
        return f"{self.host}:{self.path}"

    def ssh(self) -> list[str]:
        """The ssh command, up to the host, that every connection uses."""
        command = ["ssh", *SSH_OPTIONS]
        if self._ciphers:
            command += ["-c", CIPHERS]
        return command

    def rsync_options(self) -> list[str]:
        # -s passes the paths to the remote rsync as they are, not through a shell.
        return ["-s", "-e", shlex.join(self.ssh())]

    def target(self, sub: str) -> str:
        """The rsync destination argument for the folder ``sub`` inside this one."""
        return f"{self.host}:{posixpath.join(self.dir, sub, '')}"

    def _shell(self, body: str, *args: str, timeout: float = 120) -> subprocess.CompletedProcess:
        """Run a script there with ``sh -s``; raise DestinationError if ssh cannot connect."""
        script = (f"d={shlex.quote(self.dir)}; s={shlex.quote(STAGING)}; t={shlex.quote(TEMP)}\n"
                  f"set -- {shlex.join(args)}\n{body}")
        command = [*self.ssh(), self._login, "sh -s"]
        try:
            done = subprocess.run(command, input=script.encode("utf-8", "surrogateescape"),
                                  capture_output=True, timeout=timeout)
        except FileNotFoundError:
            raise DestinationError("ssh is not installed on this machine") from None
        except subprocess.TimeoutExpired:
            raise DestinationError(f"{self.host} did not answer within {timeout:.0f} s") from None
        if done.returncode == 255:
            err = done.stderr.decode(errors="replace")
            if self._ciphers and _CIPHER_RE.search(err):
                self._ciphers = False          # this ssh or host will not take the list: use defaults
                return self._shell(body, *args, timeout=timeout)
            raise DestinationError(_ssh_problem(self.host, err))
        return done

    def _answer(self, done: subprocess.CompletedProcess, what: str) -> list[bytes]:
        """The NUL-separated words after the marker; raise if the script failed."""
        words = done.stdout.split(b"\0")
        if done.returncode != 0 or _MARK not in words:
            raise DestinationError(f"cannot {what} {self}: {_last_line(done.stderr)}")
        return words[words.index(_MARK) + 1:]

    def scan(self) -> Listing:
        words = self._answer(self._shell(_SCAN), "list")
        status = words[0] if words else b""
        if status == b"norsync":
            raise DestinationError(f"rsync is not installed on {self.host}")
        if status == b"missing":
            return Listing(False, frozenset(), frozenset())
        if status == b"notdir":
            raise DestinationError(f"{self} is not a folder")
        names = frozenset(os.fsdecode(w[1:]) for w in words[1:] if w[:1] == b"n")
        staged = frozenset(os.fsdecode(w[1:]) for w in words[1:] if w[:1] == b"s")
        return Listing(True, names, staged)

    def prepare(self) -> None:
        """Create the destination, if need be, and its staging folder."""
        done = self._shell(_PREPARE)
        if done.returncode != 0:
            raise DestinationError(f"cannot create {self.dir}/{STAGING} on {self.host}: "
                                   f"{_last_line(done.stderr)}")

    def publish(self, names: list[str]) -> dict[str, str | None]:
        """Move staged folders into place; for each name, None or why it stayed staged."""
        done = self._shell(_PUBLISH, *names)
        words = self._answer(done, "move folders into place in")
        failed = _last_line(done.stderr)
        why = {b"moved": None, b"exists": "the destination has that name already"}
        return {name: why.get(word, failed) if word else failed
                for name, word in zip(names, [*words, *[b""] * len(names)])}

    def cleanup(self) -> None:
        """Remove the staging folder if nothing is left in it."""
        self._shell(_CLEANUP)


Destination = Local | Remote


def parse(text: str) -> Destination:
    """The destination written as ``host:path`` or as a folder on this machine."""
    text = text.strip()
    if not text:
        raise DestinationError("no destination given")
    match = _REMOTE_RE.fullmatch(text)
    if match:
        return Remote(match[1], match[2])
    return Local(Path(text).expanduser())


def _last_line(stderr: bytes) -> str:
    lines = [line.strip() for line in stderr.decode(errors="replace").splitlines() if line.strip()]
    return lines[-1] if lines else "no reason given"


def _ssh_problem(host: str, stderr: str) -> str:
    """A message for an ssh that could not connect, with a hint where one helps."""
    message = f"cannot connect to {host}: {_last_line(stderr.encode())}"
    for needle, hint in _SSH_HINTS:
        if needle.lower() in stderr.lower():
            return f"{message}. To fix: {hint.format(host=host)}."
    return message
