# ssd2clu

Sends the folders of a mounted SSD that a server or cluster does not have yet.
A folder whose name is already at the destination is skipped; every other
folder is sent whole, over several rsync streams at once, and appears at the
destination only once all of it has arrived. Nothing is ever overwritten or
deleted, on either side. It runs in a window or on the command line, and
remembers the last source and destination, across reboots too.

```
uv run ssd2clu /media/jihwan/sid-0/traces bridges2.psc.edu:/ocean/projects/abc123/traces
```

```
From  /media/jihwan/sid-0/traces
To    bridges2.psc.edu:/ocean/projects/abc123/traces

folder                  size  files
2026-12-08-15-06-33  12.3 GB     87
2026-12-08-15-33-09  10.1 GB     85  resumes an unfinished copy

2 folders to send (22.5 GB); 3 already there: 2026-10-13-01-12-19, 2026-10-20-16-00-19 and 2026-10-25-14-06-07.
Send 2 folders (22.5 GB) to bridges2.psc.edu:/ocean/projects/abc123/traces? [y/N] y
Sending 2 folders (22.5 GB) with 4 parallel streams.
Sent 2026-12-08-15-06-33 (12.3 GB).
Sent 2026-12-08-15-33-09 (10.1 GB).

Sent 2 folders (22.5 GB) in 3:15, 115.2 MB/s.
3 folders already there, not sent.
Log: /home/jihwan/.local/state/ssd2clu/logs/2026-12-12_101500.log
```

On a terminal, a progress line (share done, bytes, rate, time left) runs
below the messages.

## Install

```
cd ssd2clu
uv sync
uv run ssd2clu --help
```

`uv tool install ./ssd2clu` instead puts `ssd2clu` and `ssd2clu-gui`
on the PATH, for use from anywhere.

It needs `rsync` 3.1 or later and `ssh` on this machine, and `rsync` on the
server. Ubuntu has both; clusters have rsync.

## The window

`ssd2clu --gui`, or `ssd2clu-gui`. `ssd2clu --install-launcher`
adds it to the desktop's applications menu.

- **From** and **To** start out filled with the last source and destination,
  and their lists offer the ones used before. **Browse…** picks a local folder;
  for a server, type `host:/path`.
- **Check** lists the folders of the source: new, already there, or left half
  sent by a run that did not finish. It runs by itself when the window opens.
- **Send new folders** checks again and sends. It asks first if the
  destination does not exist yet.
- The progress bar and the line below it give the share done, bytes, rate,
  time left and folders sent; the table gives each folder's status.
- **Stop** ends the transfer at once. Folders not finished resume next time.
- The log shows what happened, warnings in orange and errors in red. Each
  transfer's log is also kept in `~/.local/state/ssd2clu/logs/`.

Closing the window during a transfer asks first.

## Usage

```
ssd2clu [SOURCE DEST]     SOURCE: a folder, e.g. on the SSD; each folder in it is sent whole
                          DEST: host:/path over ssh, or a folder on this machine

  -j, --jobs N     rsync streams in parallel, 1 to 16 (default 4)
  --verify         compare checksums of both copies before a folder is moved into place
  -n, --dry-run    show what would be sent, and stop
  -y, --yes        send without asking first
  --gui            open the window
  --install-launcher
                   add ssd2clu to the applications menu
```

Without SOURCE and DEST, those of the last transfer are used, and so are the
last `--jobs` and `--verify`. `ssd2clu -n` shows what is new on the SSD
without sending it.

DEST is written as for rsync and scp: `host:/abs/path`, `user@host:path`, or
`host:~/path`, where a relative path starts in the home folder. `host` is
anything ssh accepts, so the aliases, keys and jump hosts in `~/.ssh/config`
apply. Anything else is a folder on this machine, such as a mounted share.

## What is sent

- Each folder directly in SOURCE is sent whole, under the same name, into DEST.
- A folder whose name DEST already has is skipped without looking inside.
- Files directly in SOURCE are not sent, and the plan names them. Neither are
  hidden entries (`.Trash-1000`) or the drive's `lost+found`.
- Inside a folder, everything is sent: hidden files, empty folders, and
  symbolic links as links. Sockets, pipes and devices are not.
- Modification times are kept. Files arrive as `rw-r--r--` and folders as
  `rwxr-xr-x`, less the server's umask, whatever the SSD's file system says,
  and they belong to the user who logged in.

## How a folder arrives

1. Into `DEST/.ssd2clu-incoming/NAME`, not `DEST/NAME`.
2. rsync writes each file under a temporary name and renames it once it is
   complete. It checks every file it sends with a whole-file checksum (xxHash
   or MD5) worked out at both ends, and sends it again if they differ.
3. When all files of a folder are through, one more rsync goes over the whole
   folder. It adds what the batches of files do not carry (empty folders, the
   folders' times) and anything still missing. With `--verify` it also reads
   both copies again and compares checksums, sending again any file that
   differs.
4. Only then is the folder renamed into place, and only if `NAME` is still
   free. On the same file system, that rename is a single step.

So a folder appears at DEST complete or not at all, which is what makes the
check by name safe. What DEST had before is never touched.

A run that ends early, through **Stop**, Ctrl-C, a dropped connection, a
reboot or a pulled cable, leaves its unfinished folders in
`.ssd2clu-incoming`. The next run sends only what is missing, and carries
on with a half-sent file where it stopped.

- A file that cannot be read fails its own folder only. The rest go on, and
  what arrived of that folder is kept for the next run.
- A connection that drops is tried again after 5 and 20 seconds; if it is
  still down, the run ends.
- A destination that is full or over quota ends the run at once.

## Speed, and why rsync rather than rclone

The time goes to the slowest link: the network (1 Gb/s Ethernet carries about
115 MB/s) or the SSD's USB port (about 400 MB/s for USB 3.2 Gen 1, 1 GB/s for
Gen 2). One rsync over ssh fills a 1 Gb/s link by itself. Several streams pay
off on faster links, on long-distance ones, and with many small files.

- **Parallel streams.** The files of the new folders are cut into batches of
  similar size, and 4 rsync processes (`--jobs`), each over its own ssh
  connection, work through them. The streams finish close together even when
  one folder is far bigger than the rest.
- **The fast cipher.** ssh is asked for AES-GCM first. CPUs encrypt it in
  hardware: on an i5-13400F, 8.6 GB/s against 2.7 GB/s for ChaCha20, which
  OpenSSH picks by default.
- **No compression.** It costs more CPU time than it saves on sensor data over
  a fast link.

rclone would add a program to install and its own ssh implementation, which
does not read `~/.ssh/config` (aliases, jump hosts, the agent, shared
connections) without extra setup. Its SFTP checksum checks need shell access
and `md5sum` on the server anyway. What it has that rsync lacks: since v1.76,
`--sftp-multithread-upload` sends one large file over several connections.
That helps when a single file is a large part of a transfer and one stream
cannot fill the link, as over a long distance. For folders of many files,
parallel rsync streams do the same job.

## Logging in with ssh

Every connection runs without a terminal, so ssh must log in without a
password. Check with:

```
ssh -o BatchMode=yes HOST true
```

If that fails, set up a key with `ssh-copy-id HOST` (and `ssh-add` if the key
has a passphrase), and connect once with `ssh HOST` to accept the host's key.

For a cluster that asks for a second factor at every login, let ssh share one
connection that you open yourself. In `~/.ssh/config`:

```
Host bridges2.psc.edu
    ControlMaster auto
    ControlPath ~/.ssh/cm-%C
    ControlPersist 8h
```

Then log in once with `ssh HOST true` before sending. The streams then share
that one connection, so they add less speed.

If the cluster has hosts meant for data transfer, send to one of those rather
than a login node.

## Settings and logs

- `~/.local/state/ssd2clu/state.json`: the last source and destination,
  the recent ones, `--jobs` and `--verify`. It is written when a transfer
  starts, in a way that a crash or power cut cannot leave half written.
- `~/.local/state/ssd2clu/logs/`: one log per transfer, with every rsync
  command and what it said. The newest 50 are kept.

`$XDG_STATE_HOME` moves both.

## Limits

- A folder is skipped by its name alone. A folder of the same name with other
  contents is not sent and not compared, and a folder that gained files on the
  SSD after it was sent is not sent again. Rename or remove it at DEST to send
  it again.
- One file goes over one stream, however large it is.
- Files left by an unfinished run count as sent when their size and time
  match, as rsync judges. `--verify` compares them by checksum instead.
- A file deleted from a source folder between an unfinished run and the next
  stays in the copy.
- Two transfers to the same destination at the same time should be avoided.
- A server needs a POSIX `sh` and rsync; any Linux cluster has both.

## Development

```
uv sync
uv run python -m unittest discover -s tests -v
```

The tests need no network and no server: a stand-in for ssh runs the far side
on this machine, and the window is tested offscreen.
