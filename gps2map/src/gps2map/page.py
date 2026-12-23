"""The web page: one HTML file that carries everything it shows, its map included.

The text, the table and the list are written into the HTML itself, so they
read the same without JavaScript and export as they are. The map is drawn in
the browser by Leaflet, from data embedded in the page.
"""

from __future__ import annotations

import html
import json
import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import date
from importlib import resources
from typing import Any

import numpy as np
from gps2loc.geo import METRES_PER_DEG_LAT

from . import __version__
from .basemap import SCALE
from .collect import Trace
from .config import Config
from .summary import (
    Cell,
    Summary,
    fmt_distance,
    fmt_duration,
    fmt_short,
    notes,
    setup_label,
)


@dataclass
class Spot:
    """Traces of one configuration that stayed put close together: one mark on the map."""

    orientation: str
    motion: str
    members: list[Trace] = field(default_factory=list)
    lat: float = 0.0
    lon: float = 0.0

    @property
    def key(self) -> tuple[str, str]:
        return (self.orientation, self.motion)


def _metres(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    dy = (lat2 - lat1) * METRES_PER_DEG_LAT
    dx = (lon2 - lon1) * METRES_PER_DEG_LAT * math.cos(math.radians((lat1 + lat2) / 2))
    return math.hypot(dx, dy)


def group_points(traces: Sequence[Trace], radius_m: float) -> list[Spot]:
    """Gather the point-shaped traces into spots.

    A trace joins the first spot of its configuration whose middle is within
    ``radius_m``; the middle then moves to the mean of its members.
    """
    spots: list[Spot] = []
    for t in traces:
        if t.left_out or t.shape != "point" or t.point is None:
            continue
        lat, lon = t.point
        for s in spots:
            if s.key == t.setup.key and _metres(s.lat, s.lon, lat, lon) <= radius_m:
                s.members.append(t)
                s.lat = float(np.mean([m.point[0] for m in s.members]))
                s.lon = float(np.mean([m.point[1] for m in s.members]))
                break
        else:
            spots.append(Spot(t.setup.orientation, t.setup.motion, [t], lat, lon))
    return spots


def trace_notes(t: Trace) -> list[str]:
    """What the page says about one trace beyond its configuration and duration."""
    out = []
    s = t.setup
    for part, value, source in (("Facing", s.orientation, s.orientation_from),
                                ("Motion", s.motion, s.motion_from)):
        if not value:
            out.append(f"{part} not given in meta.yaml.")
        elif source.startswith("folder "):
            out.append(f"{part} {value}: from its {source}.")
        elif source == "settings":
            out.append(f"{part} {value}: set in the settings.")
    if s.differs:
        out.append(f"{s.differs[0].upper()}{s.differs[1:]}; meta.yaml wins.")
    if s.problem:
        out.append(f"{s.problem[0].upper()}{s.problem[1:]}.")
    if t.cut:
        out.append(f"Path cut to the {fmt_duration(t.duration)} every sensor recorded; "
                   f"the GPS logged {fmt_duration(t.gps_span)}.")
    if t.position_from == "place":
        out.append("No usable GPS fix: drawn at the place its location label names.")
    elif t.shape == "point" and s.motion != "static":
        out.append(f"Stayed within {t.extent_m:.0f} m, so drawn as a point.")
    elif not t.shape:
        out.append("Not on the map: no usable GPS fix.")
    if t.logged:
        out.append(f"GPS: {t.fixes} of {t.logged} fixes used.")
    return out


def _deltas(lat: np.ndarray, lon: np.ndarray) -> list[int]:
    q = np.round(np.stack([lat, lon], axis=1) * SCALE).astype(np.int64)
    return np.diff(q, axis=0, prepend=np.zeros((1, 2), dtype=np.int64)).reshape(-1).tolist()


def payload(kept: Sequence[Trace], spots: Sequence[Spot], basemap: dict[str, Any]) -> dict[str, Any]:
    """The data the page's script draws from: traces, spots and the map."""
    index = {id(t): i for i, t in enumerate(kept)}
    traces = []
    for t in kept:
        if t.shape == "line":
            mid = [round(float(np.median(t.lat)), 5), round(float(np.median(t.lon)), 5)]
        elif t.point is not None:
            mid = [round(t.point[0], 5), round(t.point[1], 5)]
        else:
            mid = None
        traces.append({
            "name": t.name, "folder": t.folder,
            "t": t.started.isoformat(timespec="seconds") if t.started else "",
            "o": t.setup.orientation, "m": t.setup.motion,
            "label": setup_label(t.setup.orientation, t.setup.motion),
            "dur": round(t.duration, 1), "dist": round(t.distance_m),
            "loc": t.meta.get("location", ""), "type": t.meta.get("type", ""),
            "motion": t.meta.get("motion", ""), "notes": trace_notes(t),
            "path": _deltas(t.lat, t.lon) if t.shape == "line" else None,
            "mid": mid, "from": t.position_from,
        })
    return {
        "traces": traces,
        "spots": [{"o": s.orientation, "m": s.motion, "at": [round(s.lat, 6), round(s.lon, 6)],
                   "ids": [index[id(m)] for m in s.members]} for s in spots],
        "basemap": basemap,
    }


# --------------------------------------------------------------------------
# HTML
# --------------------------------------------------------------------------

def _e(text: Any) -> str:
    return html.escape(str(text), quote=True)


def _swatch(orientation: str, motion: str) -> str:
    cls = f"m-{_e(motion or 'none')} o-{_e(orientation or 'none')}"
    mark = (f'<circle cx="8" cy="5" r="4.5" class="pt {cls}"/>' if motion == "static"
            else f'<line x1="2" y1="5" x2="24" y2="5" class="tr {cls}"/>')
    return f'<svg class="sw" viewBox="0 0 26 10" aria-hidden="true">{mark}</svg>'


def _figures(cell: Cell) -> str:
    out = f"<b>{_e(fmt_short(cell.seconds))}</b><small>{cell.traces} trace{'s' if cell.traces != 1 else ''}</small>"
    if cell.metres >= 50:
        out += f"<small>{_e(fmt_distance(cell.metres))}</small>"
    return out


def summary_table(summary: Summary) -> str:
    """The table of orientation (rows) by motion (columns), as HTML."""
    head = "".join(
        f'<th scope="col"><button type="button" data-m="{_e(m)}" aria-pressed="true">'
        f"{_e(m or 'not given')}</button></th>" for m in summary.cols)
    rows = []
    for o in summary.rows:
        cells = []
        for m in summary.cols:
            c = summary.cell(o, m)
            if not c.traces:
                cells.append('<td class="nil">–</td>')
                continue
            cells.append(f'<td><button type="button" data-k="{_e(o)}|{_e(m)}" aria-pressed="true" '
                         f'title="{_e(setup_label(o, m))}: {_e(fmt_duration(c.seconds))}">'
                         f"{_swatch(o, m)}{_figures(c)}</button></td>")
        rows.append(f'<tr><th scope="row"><button type="button" data-o="{_e(o)}" aria-pressed="true">'
                    f"{_e(o or 'not given')}</button></th>{''.join(cells)}"
                    f'<td class="tot">{_figures(summary.row(o))}</td></tr>')
    totals = "".join(f'<td class="tot">{_figures(summary.col(m))}</td>' for m in summary.cols)
    rows.append(f'<tr class="all"><th scope="row" class="tot">all</th>{totals}'
                f'<td class="tot">{_figures(summary.total)}</td></tr>')
    return (f'<div class="sumwrap"><table id="summary" class="sum"><thead><tr><th scope="col">'
            f'<span class="hd">facing</span></th>{head}<th scope="col"><span class="hd">all</span></th></tr></thead>'
            f"<tbody>{''.join(rows)}</tbody></table></div>")


def _when(t: Trace, one_year: bool) -> str:
    if t.started is None:
        return "unknown"
    s = t.started
    return f"{s.day} {s:%b}{'' if one_year else f' {s.year}'} {s:%H:%M}"


def trace_rows(kept: Sequence[Trace]) -> str:
    """Every kept trace as a table row, in time order."""
    years = {t.started.year for t in kept if t.started}
    rows = []
    for i, t in enumerate(kept):
        o, m = t.setup.key
        drawn = bool(t.shape)
        attrs = f' data-id="{i}" tabindex="0"' if drawn else ' class="nodraw" title="Not on the map: no usable GPS fix"'
        rows.append(
            f"<tr{attrs}><td data-l=\"Started\">{_e(_when(t, len(years) <= 1))}</td>"
            f'<td data-l="Configuration">{_swatch(o, m)}{_e(setup_label(o, m))}</td>'
            f'<td data-l="Time">{_e(fmt_duration(t.duration))}</td>'
            f'<td data-l="Location" class="loc">{_e(t.meta.get("location") or "–")}</td></tr>')
    return ('<table class="list stack"><thead><tr><th>Started</th><th>Configuration</th>'
            f"<th>Time</th><th>Location</th></tr></thead><tbody>{''.join(rows)}</tbody></table>")


def _and(words: Sequence[str]) -> str:
    words = list(words)
    return words[0] if len(words) == 1 else ", ".join(words[:-1]) + " and " + words[-1]


def render(traces: Sequence[Trace], summary: Summary, basemap: dict[str, Any], cfg: Config, *,
           title: str, made: date | None = None) -> str:
    """The whole page as one HTML document."""
    made = made or date.today()
    kept = [t for t in traces if not t.left_out]
    spots = group_points(kept, cfg.draw.group_m)
    total = summary.total
    dated = sorted(t.started for t in kept if t.started)
    if dated:
        first, last = dated[0], dated[-1]
        span = (f"{first.day} {first:%b %Y}" if first.date() == last.date() else
                f"{first.day} {first:%b}{'' if first.year == last.year else f' {first.year}'}"
                f" – {last.day} {last:%b %Y}")
        days = len({d.date() for d in dated})
        day_kept = [t for t in kept if t.started and t.started.date() == last.date()]
        latest = (f" Latest day, {last.day} {last:%b}: {len(day_kept)} trace{'s' if len(day_kept) != 1 else ''}, "
                  f"{fmt_duration(sum(t.duration for t in day_kept))}.")
        sub = (f"{span}, on {days} day{'s' if days != 1 else ''}; "
               f"{fmt_distance(total.metres)} covered on the move.{latest if days > 1 else ''}")
    else:
        sub = f"{fmt_distance(total.metres)} covered on the move."
    folders = sorted({t.folder for t in kept})
    data = json.dumps(payload(kept, spots, basemap), ensure_ascii=True, separators=(",", ":"))
    map_date = basemap.get("date", "")
    footer = (f"<p>Made with gps2map {_e(__version__)} on {made.day} {made:%b %Y}, from "
              f"{len(traces)} trace folders in {_e(_and(folders) if folders else 'no folder')}. "
              "Times are local, as the rig recorded them.</p>"
              '<p>Map data &copy; <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> '
              f"contributors{_e(f', as of {map_date}') if map_date else ''}.</p>")
    values = {
        "TITLE": _e(title),
        "VERSION": _e(__version__),
        "HEADLINE": _e(f"{fmt_duration(total.seconds)} recorded in {total.traces} "
                       f"trace{'s' if total.traces != 1 else ''}"),
        "SUBLINE": _e(sub),
        "SUMMARY": summary_table(summary),
        "NOTES": '<ul class="notes">' + "".join(f"<li>{_e(n)}</li>" for n in notes(traces, cfg)) + "</ul>",
        "TRACE_COUNT": _e(f"{len(kept)} trace{'s' if len(kept) != 1 else ''}"),
        "TRACES": trace_rows(kept),
        "FOOTER": footer,
        "DATA": data.replace("<", "\\u003c"),
    }
    template = resources.files("gps2map").joinpath("page.html").read_text(encoding="utf-8")
    return re.sub(r"\{\{([A-Z_]+)\}\}", lambda m: values[m.group(1)], template)
