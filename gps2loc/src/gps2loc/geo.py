"""Planar geometry on a local metre frame: distances, rings and polygons."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np
from numpy.typing import NDArray

F64 = NDArray[np.float64]
Bool = NDArray[np.bool_]
Idx = NDArray[np.intp]

EARTH_RADIUS_M = 6371008.8
METRES_PER_DEG_LAT = math.radians(1.0) * EARTH_RADIUS_M


@dataclass(frozen=True)
class Frame:
    """Equirectangular projection around an origin.

    Good to about 0.1 % within 20 km of the origin, which is far tighter than
    the GPS error this tool deals with. ``x`` points east, ``y`` north.
    """

    lat0: float
    lon0: float

    def to_xy(self, lat: F64 | float, lon: F64 | float) -> F64:
        """Latitude / longitude in degrees to ``(..., 2)`` metres."""
        lat = np.asarray(lat, dtype=np.float64)
        lon = np.asarray(lon, dtype=np.float64)
        x = np.radians(lon - self.lon0) * math.cos(math.radians(self.lat0)) * EARTH_RADIUS_M
        y = np.radians(lat - self.lat0) * EARTH_RADIUS_M
        return np.stack([x, y], axis=-1)


def closest_on_segments(p: F64, a: F64, b: F64) -> F64:
    """Closest point to ``p[i]`` on the segment ``a[i]``-``b[i]`` (all ``(N, 2)``)."""
    ab = b - a
    t = ((p - a) * ab).sum(-1) / np.maximum((ab**2).sum(-1), 1e-12)
    return a + np.clip(t, 0.0, 1.0)[..., None] * ab


def segment_distance(p: F64, a: F64, b: F64) -> F64:
    """Distance from each of ``N`` points to each of ``S`` segments, ``(N, S)``."""
    ab = b - a
    t = ((p[:, None] - a[None]) * ab[None]).sum(-1)
    t = np.clip(t / np.maximum((ab**2).sum(-1), 1e-12), 0.0, 1.0)
    return np.linalg.norm(p[:, None] - (a[None] + t[..., None] * ab[None]), axis=-1)


def _same(p: F64, q: F64) -> bool:
    return bool(p[0] == q[0] and p[1] == q[1])


def stitch_rings(parts: Sequence[F64]) -> list[F64]:
    """Join polylines end to end into closed rings.

    Map relations store an outline as several ways in no particular order or
    direction. Pieces are matched on identical end coordinates (they share
    the same map node). Pieces that never close are dropped.
    """
    todo = [np.asarray(p, dtype=np.float64) for p in parts if len(p) >= 2]
    rings: list[F64] = []
    while todo:
        cur = todo.pop(0)
        grew = True
        while grew and not _same(cur[0], cur[-1]):
            grew = False
            for i, piece in enumerate(todo):
                if _same(piece[0], cur[-1]):
                    cur = np.concatenate([cur, piece[1:]])
                elif _same(piece[-1], cur[-1]):
                    cur = np.concatenate([cur, piece[::-1][1:]])
                elif _same(piece[-1], cur[0]):
                    cur = np.concatenate([piece[:-1], cur])
                elif _same(piece[0], cur[0]):
                    cur = np.concatenate([piece[::-1][:-1], cur])
                else:
                    continue
                todo.pop(i)
                grew = True
                break
        if len(cur) >= 4 and _same(cur[0], cur[-1]):
            rings.append(cur)
    return rings


def in_ring(xy: F64, ring: F64) -> Bool:
    """Even-odd test of ``(N, 2)`` points against one closed ring ``(M, 2)``."""
    x, y = xy[:, 0][:, None], xy[:, 1][:, None]
    x1, y1 = ring[:-1, 0][None], ring[:-1, 1][None]
    x2, y2 = ring[1:, 0][None], ring[1:, 1][None]
    crosses = (y1 > y) != (y2 > y)
    with np.errstate(divide="ignore", invalid="ignore"):
        x_at = x1 + (y - y1) * (x2 - x1) / (y2 - y1)
    return np.count_nonzero(crosses & (x < x_at), axis=1) % 2 == 1


@dataclass(frozen=True)
class Area:
    """One map element with an outline: a neighbourhood, a city or a campus.

    ``rings`` holds every ring of this one element, outer and inner alike; a
    point is inside when it is inside an odd number of them, which makes holes
    work. Two elements that draw the same outline must stay two ``Area``
    objects: put into one, their rings would cancel out.
    """

    id: int
    name: str
    level: int
    rings: tuple[F64, ...]

    def contains(self, xy: F64) -> Bool:
        """Which of the ``(N, 2)`` points lie inside the outline."""
        odd = np.zeros(len(xy), dtype=np.intp)
        for ring in self.rings:
            lo, hi = ring.min(0), ring.max(0)
            cand = ((xy >= lo) & (xy <= hi)).all(1)
            if cand.any():
                odd[cand] += in_ring(xy[cand], ring)
        return odd % 2 == 1

    def distance(self, xy: F64) -> F64:
        """Distance in metres from each point to the nearest outline edge."""
        best = np.full(len(xy), np.inf)
        for ring in self.rings:
            best = np.minimum(best, segment_distance(xy, ring[:-1], ring[1:]).min(1))
        return best
