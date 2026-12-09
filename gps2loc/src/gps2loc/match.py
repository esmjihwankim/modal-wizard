"""Decide which street a group of fixes belongs to."""

from __future__ import annotations

from typing import NamedTuple

import numpy as np

from .geo import F64, Idx, segment_distance

_BLOCK = 256  # fixes handled at a time, which bounds the size of the distance table


class Pick(NamedTuple):
    """The street chosen for a group of fixes."""

    street: int       # index into the network's street tokens
    distance: float   # median fix-to-way distance in metres (no penalty)
    margin: float     # mean cost gap to the runner-up, metres per fix
    runner_up: int    # street index of the runner-up, -1 if there is none
    seg: Idx          # matched segment (row of the segment arrays) per fix


def end_windows(xy: F64, radius: float = 100.0, min_fixes: int = 3) -> tuple[int, int, bool]:
    """Split a track into the fixes around its start and around its end.

    The start window is ``xy[:a]``: the leading fixes up to the first one
    farther than ``radius`` from the first fix, and at least ``min_fixes`` of
    them. The end window is ``xy[b:]``, the mirror image from the last fix.

    Returns:
        ``(a, b, merged)``. When the two windows would overlap (a short or
        stationary track) ``merged`` is true and there is one window, the
        whole track: ``(len(xy), 0, True)``.
    """
    n = len(xy)
    far0 = np.flatnonzero(np.hypot(*(xy - xy[0]).T) > radius)
    far1 = np.flatnonzero(np.hypot(*(xy - xy[-1]).T) > radius)
    a = min(max(int(far0[0]) if len(far0) else n, min_fixes), n)
    b = max(min(int(far1[-1]) + 1 if len(far1) else 0, n - min_fixes), 0)
    return (n, 0, True) if a > b else (a, b, False)


def pick_street(
    xy: F64, seg_a: F64, seg_b: F64, seg_street: Idx, seg_penalty: F64,
    search_radius: float = 250.0,
) -> Pick | None:
    """The street that fits a group of fixes best.

    Each fix costs a street its distance to the nearest segment of that street
    plus the segment's tier penalty; the street with the lowest total wins.
    Summing over the group is what keeps a side street that one fix happens to
    sit on from beating the street the whole group runs along.

    Args:
        xy: the fixes, ``(N, 2)`` metres, at least one.
        seg_a: segment start points, ``(S, 2)``.
        seg_b: segment end points, ``(S, 2)``.
        seg_street: street index per segment; equal values must be contiguous.
        seg_penalty: penalty in metres per segment.
        search_radius: a street farther than this from every fix cannot win.

    Returns:
        The pick, or None when no segment is within ``search_radius`` of any fix.
    """
    if len(xy) == 0:
        return None
    lo, hi = xy.min(0) - search_radius, xy.max(0) + search_radius
    near = np.flatnonzero((np.maximum(seg_a, seg_b) >= lo).all(1)
                          & (np.minimum(seg_a, seg_b) <= hi).all(1))
    if len(near) == 0:
        return None
    a, b, street, penalty = seg_a[near], seg_b[near], seg_street[near], seg_penalty[near]
    first = np.flatnonzero(np.r_[True, street[1:] != street[:-1]])  # where each street starts

    total = np.zeros(len(first))
    closest = np.inf
    for i in range(0, len(xy), _BLOCK):
        d = segment_distance(xy[i:i + _BLOCK], a, b)                 # (n, S)
        closest = min(closest, float(d.min()))
        total += np.minimum.reduceat(d + penalty[None], first, axis=1).sum(0)
    if closest > search_radius:
        return None

    order = np.argsort(total, kind="stable")
    k = int(order[0])
    run = slice(int(first[k]), int(first[k + 1]) if k + 1 < len(first) else len(street))
    d = segment_distance(xy, a[run], b[run])
    j = (d + penalty[run][None]).argmin(1)
    if len(order) > 1:
        margin = float(total[order[1]] - total[k]) / len(xy)
        runner = int(street[first[order[1]]])
    else:
        margin, runner = float("inf"), -1
    return Pick(street=int(street[first[k]]),
                distance=float(np.median(d[np.arange(len(xy)), j])),
                margin=margin, runner_up=runner, seg=near[run][j])
