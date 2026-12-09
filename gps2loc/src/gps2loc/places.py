"""Places: spots the user has named, which label a trace that stayed there.

A place is a point, a radius and a label (``cmu.cicgarage``). It needs no map.
A trace is at a place when it *stayed* there: the typical (median) distance of
its fixes from the point is within the radius, for the trace as a whole and
for each of its ends. A ride that merely starts or ends at a place therefore
keeps its street names, and so does one that leaves and comes back.
"""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass

import numpy as np

from .config import Place
from .geo import F64, Frame, Idx


@dataclass(frozen=True)
class PlaceFit:
    """The place a trace stayed at.

    Attributes:
        place: the place.
        distances: median distance from the fixes of each end window to the
            place's point, metres; one value per window.
        margin: how much farther away the next place that also fits is,
            metres; ``inf`` when no other place fits.
        runner_up: label of that next place, '' if there is none.
    """

    place: Place
    distances: tuple[float, ...]
    margin: float
    runner_up: str


def find_place(lat: F64, lon: F64, keep: Idx, windows: Sequence[Idx],
               places: Sequence[Place]) -> PlaceFit | None:
    """The place a trace stayed at, or None.

    When several places fit, the one whose point is nearest to the trace's
    fixes wins.

    Args:
        lat: latitude of every fix, degrees.
        lon: longitude of every fix, degrees.
        keep: indices of the usable fixes.
        windows: indices of the fixes in each end window (one or two windows).
        places: the places table.
    """
    if len(keep) == 0:
        return None
    fits: list[tuple[float, str, Place, tuple[float, ...]]] = []
    for place in places:
        distance = np.hypot(*Frame(place.lat, place.lon).to_xy(lat, lon).T)
        overall = float(np.median(distance[keep]))
        ends = tuple(float(np.median(distance[window])) for window in windows)
        if max(overall, *ends) <= place.radius_m:
            fits.append((overall, place.label, place, ends))
    if not fits:
        return None
    fits.sort(key=lambda fit: fit[:2])
    overall, _, place, ends = fits[0]
    if len(fits) == 1:
        return PlaceFit(place, ends, math.inf, "")
    return PlaceFit(place, ends, fits[1][0] - overall, fits[1][1])
