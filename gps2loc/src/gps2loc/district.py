"""Which district a fix belongs to."""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence

import numpy as np

from .geo import F64, Idx, closest_on_segments
from .names import district_token
from .osm import Network

UNKNOWN = "unknown"  # no outline on the map contains the fix


def fix_districts(xy: F64, seg: Idx, net: Network, aliases: Mapping[str, str]) -> list[str]:
    """District token for each fix.

    A fix inside a configured campus, or within the campus's buffer of its
    outline, follows the campus rule: the campus's own label when the way the
    fix was matched to lies inside the outline and is not a main road, the
    surrounding label otherwise. That is what makes a lot behind a campus
    building ``cmu`` while Forbes Avenue stays ``oakland`` on its way through.

    Every other fix takes the most local administrative area that contains
    it, through the alias table.

    Args:
        xy: the fixes, ``(N, 2)`` metres in the network's frame.
        seg: for each fix, the row of the segment it was matched to.
        net: the map.
        aliases: map name of a district -> token.

    Returns:
        One token per fix; :data:`UNKNOWN` where the map has no outline.
    """
    n = len(xy)
    out = [UNKNOWN] * n
    todo = np.ones(n, dtype=bool)

    for campus in net.campuses:
        near = np.zeros(n, dtype=bool)
        for outline in campus.outlines:
            near |= outline.contains(xy) | (outline.distance(xy) <= campus.rule.buffer_m)
        idx = np.flatnonzero(near & todo)
        if len(idx) == 0:
            continue
        rows = seg[idx]
        on_way = closest_on_segments(xy[idx], net.seg_a[rows], net.seg_b[rows])
        internal = np.zeros(len(idx), dtype=bool)
        for outline in campus.outlines:
            internal |= outline.contains(on_way)
        internal &= ~net.way_arterial[net.seg_way[rows]]
        for i, own in zip(idx, internal):
            out[i] = campus.rule.internal_label if own else campus.rule.label
        todo[idx] = False

    for area in net.areas:  # most local level first
        if not todo.any():
            break
        token = district_token(area.name, aliases)
        if not token:
            continue
        idx = np.flatnonzero(todo)
        hit = idx[area.contains(xy[idx])]
        for i in hit:
            out[i] = token
        todo[hit] = False
    return out


def vote(districts: Sequence[str]) -> tuple[str, float]:
    """The most common district and the share of the fixes that chose it."""
    name, count = Counter(districts).most_common(1)[0]
    return name, count / len(districts)
