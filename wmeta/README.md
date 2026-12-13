# wmeta

Writes `user`, `location`, `type`, `motion` and `notes` into the `meta.yaml`
of many traces at once, from a window. The location can come from
[gps2loc](../gps2loc/README.md), which names a trace after the streets its GPS
log follows. Nothing is written until you press **Save**, and then only the
lines of the fields that change.

```
uv run wmeta /media/jihwan/sid-0/traces --gps2loc
```

```
8 traces in /media/jihwan/sid-0/traces                                                        [Tick all] [Tick none]

  trace                duration  user    location                type     motion  notes  GPS label                            status
☑ 2026-12-12-10-20-44     19:57  jihwan  shadyside.shady-spirit  outdoor  walk           shadyside.shady-spirit
☑ 2026-12-12-10-51-29     25:02  jihwan                          outdoor  bike           east_liberty.auto-whitfield [ambig]
☐ 2026-12-12-11-17-18      4:18                                           walk           east_liberty.beatty
  …

Write to the 7 ticked traces
  ☑ user      [jihwan                ▾]
  ☐ location  [from GPS (gps2loc)    ▾]
              ☑ Fill location from GPS (gps2loc)    ☐ also uncertain labels (ambig, lowgps)
  ☑ type      [outdoor               ▾]
  ☐ motion    [2 different values    ▾]
  ☐ notes     [empty                 ▾]

[Reload]                                                                                 Save changes 7 files  [Save]
```

Here Save would write `user: 'jihwan'` and `type: 'outdoor'` into the seven
ticked traces, and gps2loc's label as the location of each of them except
those whose label is only a guess, such as `2026-12-12-10-51-29`. Each trace
keeps its own `motion` and `notes`.

## Install

```
cd wmeta
uv sync
uv run wmeta --help
```

`uv tool install ./wmeta`, run from the top of this repository, instead puts
`wmeta` on the PATH, for use from anywhere.

gps2loc comes along as a library, straight from `../gps2loc` in this
repository. It needs no install of its own, and the `gps2loc` command is not
installed with wmeta. Changes to gps2loc apply at once; changes to wmeta, and
moving this repository, need `uv tool install --reinstall ./wmeta`.

## The window

`wmeta PATH` opens it for the traces in PATH: a trace folder, a folder that
contains traces, or a trace's `meta.yaml`.

- **The table** shows each trace's fields as its `meta.yaml` has them, and its
  duration. A cell that Save would change shows the new value in bold blue,
  with the current one in its tooltip; `(cleared)` means Save empties it.
- **The ticks** on the left choose the traces Save writes into. All are ticked
  at first; **Tick all** and **Tick none** change them all. A trace whose
  `meta.yaml` wmeta cannot use is greyed out, with the reason in its status.
- **The fields** below show the value the ticked traces share, or "N different
  values" in grey when they differ. Typing a value ticks the field, typing the
  shared value back unticks it, and unticking it puts the shared value back.
  Only ticked fields are written. A ticked field left empty clears that field
  in every ticked trace.
- Each field's list offers the values the traces already have, most common
  first, then the values written lately.
- **Save** asks first, saying how many files it will write, which values, what
  happens to `checksums.yaml`, and which traces it leaves out. Then it writes,
  reads every file again, and gives each trace's outcome in its status.
- **Reload** reads every `meta.yaml` again, for changes made elsewhere.
- The log shows what happened, warnings in orange and errors in red.

Closing the window, or Ctrl-C in the terminal, asks first when something is
not saved yet.

## Location from GPS

**Fill location from GPS**, which `--gps2loc` ticks at the start, has gps2loc
name each trace from its `gps.npz`, as the `gps2loc` command does. Its
[README](../gps2loc/README.md) explains the labels, the flags and the map.
While the box is ticked, the location field is off and a **GPS label** column
shows each trace's label.

- On Save, every ticked trace with a label gets it as its location, replacing
  whatever is there. This differs from `gps2loc --write`, which only fills
  empty locations.
- A trace without a label (`nogps`, `nomap`) keeps its location.
- A label flagged `ambig` or `lowgps` is a guess. It is shown in orange and is
  not written unless **also uncertain labels** is ticked.
- gps2loc runs once per window, in the background. If the traces lie outside
  the map it has cached, it downloads that part first, which can take a
  minute. Meanwhile Save waits; untick the box to save the other fields
  without it.

## What Save changes

- Only the ticked fields of the ticked traces, and only where the value
  differs. Each changed field's line is replaced, and every other byte of the
  file stays as it is: comments, the order of the keys, line endings. A field
  the file lacks is added at the end of the `meta:` block; `ts metadata`, for
  one, leaves out `notes`.
- Values are written in single quotes, so that `yes`, `08` or `null` stay
  text. Tabs, line breaks and other spacing become plain spaces, and spaces at
  either end are dropped. A value with a control character is refused.
- Before a file is written, its new text is read back as YAML and must give
  the old contents with only the new values changed. A `meta:` block that a
  line-by-line change cannot handle safely (a value over several lines, a
  `{...}` mapping, a key written twice) is left alone, with the reason in the
  trace's status.
- A file that changed on disk since it was read is not written: press Reload.
  Neither is a read-only file. Either stops that trace only.
- The new file is written beside the old one and then renamed over it, so a
  crash or a power cut leaves one or the other, never a mix.
- `discard`, `duration`, `rig` and the other keys are never changed.

## Checksums

A trace's `checksums.yaml`, written by tartanstar's `ts checksum`, holds a
digest of `meta.yaml` that `ts verify` checks. When wmeta changes `meta.yaml`
it brings that entry up to date, so that `ts verify` still passes, but only
if the entry matched the file before:

| `checksums.yaml` | What wmeta does |
| --- | --- |
| Its `meta.yaml` entry matched the file | Updates that entry. No other line of the file changes. |
| The entry was already out of date | Leaves it alone, so the problem it shows is not hidden. |
| It has no `meta.yaml` entry, or there is no `checksums.yaml` | Leaves it alone. An entry is never added. |
| It is not laid out the way `ts checksum` writes it | Leaves it alone. |

The Save dialog and the status column say which case applied.
`gps2loc --write` does not update the checksum.

## The change log

Each file written adds a line to `~/.local/state/wmeta/changes.jsonl`: the
time, the trace, the old and new value of each changed field, and what
happened to the checksum. It is there for undoing a mistake by hand. The
fields' lists offer the values written lately from it. `$XDG_STATE_HOME`
moves it.

## Usage

```
wmeta PATH [PATH ...]     a trace folder, a folder that contains traces, or a meta.yaml

  --gps2loc        start with 'Fill location from GPS' ticked
  --version        print the version and stop
```

A folder counts as a trace when it has a `meta.yaml` and its sensor logs, as
for gps2loc. Folders are searched at any depth below PATH, except hidden ones
and the insides of traces.

## Limits

- Only the five text fields. `discard` is not offered.
- A value is one line of text, and any value is accepted: wmeta has no list of
  allowed values for `type` or `motion`.
- Reload reads the files again but does not run gps2loc again. To have it run
  again, for instance after a change to its places table, open the window
  again.

## Development

```
uv sync
uv run python -m unittest discover -s tests -v
```

The tests need no network and no display: the window is tested offscreen, with
gps2loc replaced by a stand-in. The fixtures hold a `meta.yaml` from the rig
byte for byte, and its digest ties the checksum to tartanstar's.
