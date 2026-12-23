"""Shared by the tests: trace folders as the rig writes them, with made-up GPS logs.

Positions are given in metres east and north of a fixed spot and turned into
degrees here, so a test can say "a 300 m walk east" and mean it.
"""

import hashlib
import math
import os
from pathlib import Path

import numpy as np
import yaml
from gps2loc.geo import METRES_PER_DEG_LAT

LAT0, LON0 = 40.4440, -79.9450
T0 = 1_797_000_000.0            # some Unix time; only differences matter


def to_deg(x_m, y_m):
    """Latitude and longitude of points ``x_m`` east and ``y_m`` north of the spot."""
    x_m, y_m = np.asarray(x_m, dtype=float), np.asarray(y_m, dtype=float)
    lat = LAT0 + y_m / METRES_PER_DEG_LAT
    lon = LON0 + x_m / (METRES_PER_DEG_LAT * math.cos(math.radians(LAT0)))
    return lat, lon


def walk(start, end, speed=1.4, every_s=5.0):
    """Positions in metres along a straight line, one per fix, at ``speed`` m/s."""
    (x0, y0), (x1, y1) = start, end
    n = max(2, int(math.hypot(x1 - x0, y1 - y0) / (speed * every_s)) + 1)
    return list(zip(np.linspace(x0, x1, n), np.linspace(y0, y1, n)))


def stay(x, y, n=12, wobble_m=3.0, seed=0):
    """Positions of a rig standing still: ``n`` fixes within ``wobble_m`` of a spot."""
    rng = np.random.default_rng(seed)
    angles = rng.uniform(0, 2 * math.pi, n)
    radii = rng.uniform(0, wobble_m, n)
    return [(x + r * math.cos(a), y + r * math.sin(a)) for a, r in zip(angles, radii)]


def gps(points, every_s=5.0, sigma_m=4.0, start=T0):
    """A GPS log for ``points``: arrays for gps.npz, one fix every ``every_s`` seconds."""
    xy = np.asarray(points, dtype=float).reshape(-1, 2)
    lat, lon = to_deg(xy[:, 0], xy[:, 1])
    ts = start + every_s * np.arange(len(xy))
    cov = np.zeros((len(xy), 9))
    cov[:, 0] = cov[:, 4] = sigma_m ** 2
    return {"lat": lat, "lon": lon, "ts": ts, "cov": cov}


def write_trace(path, *, type="", motion="", location="", duration=60.0, discard=False,
                log=None, notes=""):
    """A trace folder: ``meta.yaml`` and ``gps.npz`` (``log`` from :func:`gps`).

    Without a log it gets an IMU log instead, so it still counts as a trace.
    ``duration=None`` leaves the duration out of meta.yaml.
    """
    path = Path(path)
    path.mkdir(parents=True)
    meta = {"user": "", "location": location, "type": type, "motion": motion, "notes": notes,
            "discard": discard, "rig": "WiseLAB Rig"}
    if duration is not None:
        meta["duration"] = duration
    (path / "meta.yaml").write_text(yaml.safe_dump({"meta": meta, "stats": {}}, sort_keys=False))
    if log is not None:
        np.savez(path / "gps.npz", **log)
    else:
        np.savez(path / "imu_zed.npz", ts=np.zeros(3))
    return path


def snapshot(root):
    """Every file and folder below ``root`` with its size, time and content hash."""
    out = {}
    for here, dirs, files in os.walk(root):
        for name in dirs + files:
            p = Path(here, name)
            st = p.lstat()
            digest = hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""
            out[str(p.relative_to(root))] = (st.st_mode, st.st_size, st.st_mtime_ns, digest)
    return out
