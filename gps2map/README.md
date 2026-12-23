# gps2map

Makes one web page that shows where the rig recorded: each trace as a coloured
line or mark on a map, and a table of how much was recorded in each
configuration, that is, which way the rig faced (forward, side) and how it
moved (walk, bike, static). Calibration traces are left out.

```
uv run gps2map /data0/projects/uwbsense/data -o site/index.html
```

```
139 traces found, 135 kept.

Recording time (traces), by which way the rig faced (rows) and how it moved:

           walk             bike             static           not given  all
forward    2 h 49 min (15)  15 min (6)       -                2 min (2)  3 h 06 min (23)
side       16 min (18)      1 h 09 min (61)  -                1 min (2)  1 h 26 min (81)
not given  -                -                1 h 00 min (31)  -          1 h 00 min (31)
all        3 h 04 min (33)  1 h 25 min (67)  1 h 00 min (31)  4 min (4)  5 h 32 min (135)

Distance covered on the move: 24.4 km.
```

Notes follow the table, then the page is written. It is a single file: open
it in a browser, or put it on any web host as it is. The trace folders are
only read. gps2map will not write the page inside them.

## The page

- **Map.** A trace that moved is a line. A trace that stayed within 15 m is a
  mark, and static traces are always marks. Colour gives the motion: blue
  walk, orange bike, green static, grey when not given. A dashed line or a
  ring means the rig faced sideways. Drag to move, scroll or pinch to zoom.
  Hover over a trace for its time and configuration. Click it for the rest:
  the `meta.yaml` fields, how its configuration was worked out, and a link to
  the spot on OpenStreetMap. **Fit** zooms back to the traces.
  **Detailed** switches to OpenStreetMap's own map, with buildings and shops.
- **Table.** Recording time, traces and distance for each orientation and
  motion. Click a cell, a row or a column to hide it on the map, and click it
  again to bring it back.
- **Notes.** What was left out and why, where `meta.yaml` and the folder
  disagree, which traces name no orientation or motion, and which paths were
  cut.
- **List.** Every trace, in time order. Click a row to zoom the map to it.

The page follows the browser's light or dark setting.

## Configurations

Orientation and motion are worked out one at a time. The first of these that
gives a value wins:

1. A correction for that trace in the settings (`traces:`).
2. The words of the `meta.yaml` fields `type` and `motion`. `bike-right`
   gives bike and side, and `walk` with `forward` gives forward walk. The
   word lists are in `default.yaml`. If the words name two different values,
   such as walk and bike, that part is not given and a note says so.
3. The nearest folder that `folders:` names: `uwb-forward` gives forward,
   `uwb-side` gives side and `uwb-static` gives static.

So `meta.yaml` overrules the folder: a trace in `uwb-side` whose `meta.yaml`
says `bike-forward` counts as forward bike, and a note lists it. Static traces
name no orientation, so they are in the table's "not given" row.

A trace is left out when it, or a folder above it, matches `exclude`
(`*calibration*`), when its `meta.yaml` says `discard: true`, or when the
settings exclude it. A folder counts as a trace when it has a `meta.yaml` and
its sensor logs, as for gps2loc. A folder without a `meta.yaml` (`uwb-old`)
is not a trace.

## Time and distance

- Time is the `duration` in `meta.yaml`, which is the time every sensor
  recorded. Where the GPS logged longer than that (because the UWB stopped
  early, say), the path is cut to the recording and a note lists the trace.
- Distance counts a move once the rig is 10 m from where it was last counted,
  so GPS jitter adds nothing. Static traces add none.
- GPS fixes are cleaned the same way gps2loc cleans them. Fixes whose
  reported error is above 30 m are dropped, and so are stuck repeats and jumps
  no walker or cyclist could make. If fewer than three survive, the limit
  goes up to 60 m.
- A trace with no usable fix is drawn at the place its `location` label
  names, if that label is in gps2loc's places table. Otherwise the trace is
  counted and listed but not drawn.

## Usage

```
gps2map PATH [PATH ...]      a trace folder, or a folder that contains traces

  -o, --output FILE  where to write the page (default gps2map.html); a folder gets index.html
  --title TEXT       the page's title, shown in the browser tab
  --config FILE      YAML file whose settings override the defaults
  --traces           also list every trace with its configuration and what was drawn
  --offline          never download; the map stays blank where it is not cached
  --refresh          download the map again even if it is cached
```

## Sharing

The page holds everything it shows. Only the map library (Leaflet, from
cdnjs) and the fonts are fetched when it opens. Ways to share it:

- **Send the file.** Anyone can open it in a browser.
- **A static web host**, such as GitHub Pages, Netlify or a university web
  space. Upload the file as `index.html`. A GitHub Pages site is public, even
  when its repository is private.
- **A claude.ai artifact.** It starts private, and you can share it from
  claude.ai. Pages there may not load map tiles, so they always show the
  page's own map and offer no Detailed button.

The cluster cannot host the page: only SSH reaches it from outside. To look
at the page yourself, copy it to your computer with `scp`.

The page shows exact paths with dates and times, so anyone who has it can see
where and when you recorded. Pages written in this folder (`site/`,
`gps2map.html`) are kept out of git.

## The map

Map data comes from [OpenStreetMap](https://www.openstreetmap.org/copyright)
through the public Overpass API. It covers streets, paths, railways, parks,
campus grounds, car parks, water, and the names of neighbourhoods and
streets. Each area is downloaded once and kept in `~/.cache/gps2map`. Only a
box around the traces, padded and rounded outward to about a kilometre, is
sent to the server.

The **Detailed** button loads map tiles from `tile.openstreetmap.org`. The
page offers it only when one tile has loaded. That first tile shows the whole
world, so it reveals nothing about where the traces are. OpenStreetMap's
tile usage policy allows light use like this. A busy page should use another
tile provider.

## Settings

`src/gps2map/default.yaml` holds every rule and threshold, with comments. To
change some of them, put just those keys in a file and pass it with
`--config`. Mappings merge key by key, while lists and single values replace:

```yaml
traces:                                 # by trace folder name
  2026-12-11-21-37-03: {motion: walk}   # meta.yaml names no motion
  2026-12-11-15-06-28: {exclude: true}  # leave a trace out
folders:
  uwb-night: {orientation: side}
words:
  motion:
    jog: walk                           # one more word for walk
draw:
  stay_m: 20                            # traces that stay within 20 m are marks
```

To correct a trace, use a settings file rather than editing its `meta.yaml`.

## Limits

- Times are local, as the rig wrote them in the folder name. They are never
  converted.
- A static trace has no orientation unless `meta.yaml` or the settings give
  it one.
- Marks of the same configuration less than 25 m apart are drawn as one
  mark, and its popup lists the traces.
- The map has colours for walk, bike and static, and a dash for side. A
  motion you add in the settings gets a column in the table but is drawn in
  grey, and an orientation you add is drawn solid.
- Without internet the map cannot load its library. The page then says so,
  and the table and list still work.

## Development

```
uv sync
uv run python -m unittest discover -s tests -v
```

The tests use made-up traces and a stand-in map server, and need no network.
