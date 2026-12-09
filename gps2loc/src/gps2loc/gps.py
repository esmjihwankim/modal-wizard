"""Load a trace's ``gps.npz`` and keep the fixes worth trusting."""

from __future__ import annotations

import zipfile
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from .geo import F64, Idx


class GpsError(Exception):
    """The GPS log is missing or cannot be used; the message says why."""


@dataclass(frozen=True)
class Gps:
    """A GPS log: one row per fix.

    Attributes:
        lat: latitude in degrees.
        lon: longitude in degrees.
        ts: unix time in seconds.
        sigma: reported horizontal 1-sigma error in metres (0 when the log
            carries no covariance).
    """

    lat: F64
    lon: F64
    ts: F64
    sigma: F64

    def __len__(self) -> int:
        return len(self.lat)


def load_gps(trace: Path) -> Gps:
    """Read ``<trace>/gps.npz`` (keys ``lat``, ``lon``, ``ts``, optional ``cov``).

    Raises:
        GpsError: the file is missing, unreadable, incomplete or empty.
    """
    path = Path(trace) / "gps.npz"
    if not path.is_file():
        raise GpsError("no gps.npz")
    try:
        with np.load(path, allow_pickle=False) as data:
            missing = [k for k in ("lat", "lon", "ts") if k not in data.files]
            if missing:
                raise GpsError(f"gps.npz lacks {', '.join(missing)}")
            lat = np.asarray(data["lat"], dtype=np.float64).reshape(-1)
            lon = np.asarray(data["lon"], dtype=np.float64).reshape(-1)
            ts = np.asarray(data["ts"], dtype=np.float64).reshape(-1)
            cov = np.asarray(data["cov"], dtype=np.float64) if "cov" in data.files else None
    except (OSError, ValueError, EOFError, zipfile.BadZipFile) as exc:
        raise GpsError(f"cannot read gps.npz: {exc}") from exc
    if not (len(lat) == len(lon) == len(ts)):
        raise GpsError("gps.npz arrays differ in length")
    if len(lat) == 0:
        raise GpsError("gps.npz is empty")
    if cov is not None and cov.ndim == 2 and cov.shape[0] == len(lat) and cov.shape[1] >= 2:
        # Variances in m^2 for latitude and longitude; take the worse of the
        # two. A fix whose variance is unknown (NaN in both) gets a NaN sigma
        # and is dropped by `clean_fixes`.
        sigma = np.sqrt(np.maximum(np.fmax(cov[:, 0], cov[:, 1]), 0.0))
    else:
        sigma = np.zeros(len(lat))
    return Gps(lat=lat, lon=lon, ts=ts, sigma=sigma)


def thin(ts: F64, max_rate_hz: float) -> Idx:
    """Indices that bring a dense log down to about ``max_rate_hz``.

    Logs at or below that average rate are returned whole, so the short bursts
    of repeated fixes in a sparse log stay visible to :func:`clean_fixes`.
    """
    n = len(ts)
    span = float(ts[-1] - ts[0]) if n > 1 else 0.0
    if n < 3 or span <= 0 or (n - 1) / span <= max_rate_hz:
        return np.arange(n)
    bucket = np.floor((ts - ts[0]) * max_rate_hz).astype(np.int64)
    return np.flatnonzero(np.r_[True, bucket[1:] != bucket[:-1]])


def clean_fixes(
    xy: F64, ts: F64, sigma: F64, *, sigma_max: float = 30.0,
    v_max: float = 15.0, slack: float = 20.0,
) -> Idx:
    """Indices of usable fixes.

    Drops non-finite fixes, fixes with ``sigma > sigma_max`` and exact repeats
    of the previous raw fix (stuck or fallback coordinates), then keeps the
    longest chain in which each fix is reachable from the one before it at
    ``v_max`` m/s plus ``slack`` metres. That removes teleports wherever they
    occur, including at the very first fix.
    """
    ok = np.isfinite(xy).all(1) & np.isfinite(sigma) & (sigma <= sigma_max)
    ok[1:] &= ~(xy[1:] == xy[:-1]).all(1)
    idx = np.flatnonzero(ok)
    if len(idx) < 2:
        return idx
    p, t = xy[idx], ts[idx]
    best = np.ones(len(idx), dtype=int)
    prev = np.full(len(idx), -1)
    for j in range(1, len(idx)):
        reach = (np.hypot(*(p[:j] - p[j]).T)
                 <= v_max * np.maximum(t[j] - t[:j], 0.0) + slack)
        if reach.any():
            cand = np.where(reach, best[:j], 0)
            i = int(np.flatnonzero(cand == cand.max())[-1])  # latest best
            best[j], prev[j] = cand[i] + 1, i
    j = int(np.flatnonzero(best == best.max())[-1])
    chain = []
    while j >= 0:
        chain.append(j)
        j = int(prev[j])
    return idx[chain[::-1]]
