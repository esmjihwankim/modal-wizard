"""How much was recorded in each configuration: a table of orientation by motion."""

from __future__ import annotations

import math
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass, field

from .classify import NOT_GIVEN
from .collect import Trace
from .config import Config


@dataclass
class Cell:
    """What one cell of the table adds up."""

    traces: int = 0
    seconds: float = 0.0
    metres: float = 0.0

    def add(self, trace: Trace) -> None:
        self.traces += 1
        self.seconds += trace.duration
        self.metres += trace.distance_m


@dataclass(frozen=True)
class Summary:
    """Recording time, traces and distance per orientation (rows) and motion (columns).

    Only orientations and motions that some trace has are listed, in the
    order of the settings; :data:`NOT_GIVEN` comes last.
    """

    rows: tuple[str, ...]
    cols: tuple[str, ...]
    cells: dict[tuple[str, str], Cell] = field(default_factory=dict)

    def cell(self, orientation: str, motion: str) -> Cell:
        return self.cells.get((orientation, motion), Cell())

    def row(self, orientation: str) -> Cell:
        return _sum(c for (o, _m), c in self.cells.items() if o == orientation)

    def col(self, motion: str) -> Cell:
        return _sum(c for (_o, m), c in self.cells.items() if m == motion)

    @property
    def total(self) -> Cell:
        return _sum(self.cells.values())


def _sum(cells) -> Cell:
    out = Cell()
    for c in cells:
        out.traces += c.traces
        out.seconds += c.seconds
        out.metres += c.metres
    return out


def _order(present: set[str], known: Sequence[str]) -> tuple[str, ...]:
    return tuple(v for v in known if v in present) + ((NOT_GIVEN,) if NOT_GIVEN in present else ())


def summarize(traces: Sequence[Trace], cfg: Config) -> Summary:
    """Add up the kept traces by configuration; left-out traces are ignored."""
    cells: dict[tuple[str, str], Cell] = {}
    for trace in traces:
        if not trace.left_out:
            cells.setdefault(trace.setup.key, Cell()).add(trace)
    return Summary(rows=_order({o for o, _m in cells}, cfg.orientations),
                   cols=_order({m for _o, m in cells}, cfg.motions), cells=cells)


def setup_label(orientation: str, motion: str) -> str:
    """``forward walk``, ``static``, ``side, motion not given`` ..."""
    if orientation and motion:
        return f"{orientation} {motion}"
    if motion:
        return motion
    if orientation:
        return f"{orientation}, motion not given"
    return "not given"


def _count(n: int, noun: str) -> str:
    return f"{n} {noun}" if n == 1 else f"{n} {noun}s"


def _names(traces: Sequence[Trace], most: int = 8) -> str:
    names = [f"{t.folder}/{t.name}" for t in traces]
    return ", ".join(names[:most]) + (f" and {len(names) - most} more" if len(names) > most else "")


def notes(traces: Sequence[Trace], cfg: Config) -> list[str]:
    """What to know when reading the table and the map, one sentence each."""
    out = []
    left = [t for t in traces if t.left_out]
    kept = [t for t in traces if not t.left_out]
    if left:
        why = Counter(t.left_out for t in left)
        out.append("Left out: " + "; ".join(f"{_count(n, 'trace')} {reason}"
                                            for reason, n in sorted(why.items())) + ".")
    differs = [t for t in kept if t.setup.differs]
    if differs:
        out.append(f"meta.yaml overrules the folder for {_count(len(differs), 'trace')}: "
                   + "; ".join(f"{t.folder}/{t.name} ({t.setup.differs})" for t in differs) + ".")
    facing = [t for t in kept if not t.setup.orientation]
    if facing:
        static = all(t.setup.motion == "static" for t in facing)
        out.append(f"Facing not given: {_count(len(facing), 'trace')}"
                   f"{' (the static ones)' if static else ''} name no orientation in meta.yaml.")
    moving = [t for t in kept if not t.setup.motion]
    if moving:
        words = ", ".join(cfg.motions[:-1]) + f" or {cfg.motions[-1]}" if len(cfg.motions) > 1 \
            else cfg.motions[0]
        out.append(f"Motion not given: {_count(len(moving), 'trace')} name no {words} in "
                   f"meta.yaml, drawn in grey: {_names(moving)}.")
    unclear = [t for t in kept if t.setup.problem]
    if unclear:
        out.append("Unclear meta.yaml: " + "; ".join(f"{t.folder}/{t.name} ({t.setup.problem})"
                                                     for t in unclear) + ".")
    placed = [t for t in kept if t.position_from == "place"]
    if placed:
        labels = sorted({t.meta.get("location", "") for t in placed})
        out.append(f"{_count(len(placed), 'trace')} without a usable GPS fix "
                   f"{'is' if len(placed) == 1 else 'are'} drawn at the place "
                   f"{'its' if len(placed) == 1 else 'their'} location label names "
                   f"({', '.join(labels)}).")
    lost = [t for t in kept if not t.shape]
    if lost:
        out.append(f"Not on the map, for want of a usable GPS fix: {_names(lost)}. "
                   "The table counts them.")
    cut = [t for t in kept if t.cut]
    if cut:
        out.append(f"{_count(len(cut), 'path')} {'is' if len(cut) == 1 else 'are'} cut to the "
                   "time every sensor recorded; the GPS logged longer: " + _names(cut) + ".")
    out.append("Time is the duration in meta.yaml, the time every sensor recorded. Distance "
               f"counts moves of {cfg.draw.step_m:g} m or more, so GPS jitter adds nothing.")
    return out


def _round(value: float) -> int:
    """Halves round up, as the page's script rounds them (``round`` would go to even)."""
    return math.floor(value + 0.5)


def fmt_short(seconds: float) -> str:
    """``45 s``, ``58 min`` or ``4.6 h``: short enough for a narrow table."""
    if seconds < 59.5:
        return f"{_round(seconds)} s"
    if seconds < 3570:
        return f"{_round(seconds / 60)} min"
    return f"{seconds / 3600:.1f} h"


def fmt_duration(seconds: float) -> str:
    """``45 s``, ``11 min`` or ``5 h 02 min``."""
    if seconds < 59.5:
        return f"{_round(seconds)} s"
    minutes = _round(seconds / 60)
    return f"{minutes} min" if minutes < 60 else f"{minutes // 60} h {minutes % 60:02d} min"


def fmt_distance(metres: float) -> str:
    """``850 m`` or ``21.3 km``."""
    return f"{_round(metres)} m" if metres < 999.5 else f"{metres / 1000:.1f} km"
