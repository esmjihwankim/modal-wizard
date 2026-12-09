# gps2loc

Turns the coarse GPS log of a recorded trace into a location label for its
`meta.yaml`, by matching the log against OpenStreetMap and against a table of
places you have named.

```
uv run gps2loc /media/jihwan/sid-0/traces
```

```
trace                label                                in meta.yaml  flags      fixes    start                         end
2026-10-13-01-12-19  oakland.melwood                      -             offstreet  7/7      Melwood Avenue 42 m
2026-10-20-16-00-19  cmu.eastcampusgarage                 -             -          16/16    place 66 m (radius 90 m)
2026-10-25-14-06-07  cmu.margaret_morrison-sqhill.beacon  -             -          110/111  Margaret Morrison Street 1 m  Beacon Street 6 m
2026-12-08-15-06-33  oakland.forbes-fifth                 -             -          315/316  Forbes Avenue 10 m            Fifth Avenue 7 m
2026-12-08-15-33-09  oakland.fifth-bouquet                -             -          305/306  Fifth Avenue 29 m             South Bouquet Street 8 m
```

`start` and `end` show the map's name for the matched street and the typical
distance of the fixes from it; `end` is empty for a trace that stayed in one
place. For a trace at a named place they show the typical distance of the
fixes from the place's point, and the radius they had to stay within. `fixes`
is used / logged. A folder counts as a trace when it has a `meta.yaml` and its
sensor logs.

## Labels

All lowercase. The district is written once when it does not change.

| Route | Form | Example |
| --- | --- | --- |
| The district changes | `district.street-district.street` | `cmu.margaret_morrison-sqhill.beacon` |
| Same district, different streets | `district.street-street` | `oakland.fifth-bouquet` |
| One street, or a trace that stayed put | `district.street` | `oakland.melwood` |
| A trace that stayed at a [place](#places) you named | the place's label | `cmu.cicgarage` |

A street name loses a leading North / South / East / West and its trailing
type word, and the rest is joined with `_`: "South Bouquet Street" becomes
`bouquet`, "Margaret Morrison Street" becomes `margaret_morrison`. A district
is the map's neighbourhood name in the same style (`shadyside`,
`east_liberty`), except where an alias says otherwise: the four Oaklands are
`oakland`, Squirrel Hill North and South are `sqhill`.

Carnegie Mellon is a special case. Ways inside the campus outline give `cmu`;
a main road running through the campus (Forbes, Fifth) stays `oakland`.

## Usage

```
gps2loc PATH [PATH ...]      a trace folder, or a folder that contains traces

  --write          fill the location field of meta.yaml where it is empty
  --allow FLAGS    with --write: also write labels flagged ambig and / or lowgps
  --csv            print every detail as CSV instead of a table
  --links          add OpenStreetMap and Google Maps links to each start and end
  --config FILE    YAML file whose settings override the defaults
  --no-places      ignore the places table: name every trace by its streets
  --offline        never download; use only the cached map
  --refresh        download the map again even if it is cached
```

Without `--write` nothing is changed.

### Writing

`--write` lists what it would fill in, asks, and then changes only the
`location:` line of each `meta.yaml`. Every other byte of the file stays as it
is.

- A `location` that already has a value is never changed. There is no option
  to override this; clear the field by hand if you want it recomputed.
- Labels flagged `ambig` or `lowgps` are left out unless you pass `--allow`.
- `checksums.yaml` is not updated.

### Flags

| Flag | Meaning | Written by `--write` |
| --- | --- | --- |
| `nogps` | No usable GPS fix, so no label | no label |
| `nomap` | No named street within 250 m, or no district outline, so no label | no label |
| `lowgps` | Few or imprecise fixes: the label is a guess | only with `--allow lowgps` |
| `ambig` | Another street, or another place, fits almost as well | only with `--allow ambig` |
| `offstreet` | More than 30 m from the matched street: a lot, garage or yard that is not in the places table | yes |
| `gap` | The GPS started late or stopped early | yes |
| `border` | The fixes straddle two districts | yes |

## How it works

1. **Clean the fixes.** Drop fixes whose reported error is above 30 m, exact
   repeats (stuck coordinates), and jumps no walker or cyclist could have
   made. If fewer than three survive, retry with a 60 m limit and flag
   `lowgps`.
2. **Find the ends.** The start window is the leading fixes within 100 m of
   the first one; the end window likewise from the last. If they overlap, the
   trace stayed in one place and gets a single `district.street`.
3. **Try the places.** If the trace stayed within the radius of a place from
   the table, that place's label is the answer and the map is not needed.
4. **Pick a street per window.** Every named way nearby is scored by the sum
   of its distances to the window's fixes, plus a penalty for lesser ways
   (service roads 15 m, cycleways and paths 30 m, footways 45 m). The lowest
   total wins. Motorways, ways closed to everyone, and bike lanes that are
   mapped as ways of their own are never chosen.
5. **Pick a district per window.** Each fix votes for the neighbourhood that
   contains it, with the campus rule applied first.

## Places

A lot, a garage or a shop front has no street of its own, so you name it
yourself. The places table gives each label a point and a radius:

```yaml
places:
  cmu.cicgarage:           {lat: 40.44397, lon: -79.94696, radius_m: 65}
  east_liberty.traderjoes: {lat: 40.45894, lon: -79.91785, radius_m: 100}
```

A trace that stayed inside the radius gets the label exactly as written.
"Stayed" means that the median distance of its fixes from the point is within
the radius, for the trace as a whole and for each of its ends. So:

- A trace that moves about inside a large place, such as a car park, still
  gets the place.
- A ride that starts or ends at a place keeps its street names, and so does
  one that leaves and comes back.
- Where two places fit, the one whose point is nearer wins. If the other is
  less than 15 m farther away, the label is flagged `ambig`.

The table is the `places:` section of `src/gps2loc/default.yaml`. To add a
place, run `gps2loc --links` on a trace recorded there, copy the coordinates
from the link, and choose a radius that covers the spot plus about 15 m of GPS
error: 30 for a doorway or a small lot, more for a garage. `--no-places` shows
what the streets alone would give.

## The map

Map data comes from [OpenStreetMap](https://www.openstreetmap.org/copyright)
through the public Overpass API. One download covers a whole set of traces and
is kept in `~/.cache/gps2loc/regions/`, so later runs work offline until a
trace falls outside what is cached.

The only thing sent to the map server is a bounding box around the traces,
padded and rounded outward to about a kilometre. Nothing else leaves the
machine; the `--links` URLs are only printed.

## Settings

`src/gps2loc/default.yaml` holds every threshold, penalty, alias and place,
with comments. To change some of them, put just those keys in a file and pass
it with `--config`:

```yaml
district:
  aliases:
    Bloomfield: bloom
names:
  street_aliases:
    Boulevard of the Allies: allies
gps:
  v_max_mps: 30        # rig on a car
places:
  cmu.tepper: {radius_m: 80}       # change one value of a place
  sqhill.library:                  # remove a place
  oakland.somewhere: {lat: 40.4428, lon: -79.9531, radius_m: 50}    # add one
```

## Limits

- A lot or garage that is not in the places table is named after the nearest
  street and flagged `offstreet`.
- A place is a circle. A long garage needs a radius that also takes in the
  street in front of it, so a trace standing on that street gets the place.
- A trace with no usable GPS fix gets no label, even when the traces recorded
  just before and after it were at a known place.
- Names are reduced to `a-z`, `0-9` and `_`. A street or district whose name
  has no Latin letters needs an alias.
- The label describes where the trace started and ended, not the route in
  between.

## Development

```
uv sync
uv run python -m unittest discover -s tests -v
```

The tests use a made-up town built in code and need no network. Setting
`GPS2LOC_TEST_TRACES` to a folder of real traces adds a regression check
against known labels, using the cached map only.
