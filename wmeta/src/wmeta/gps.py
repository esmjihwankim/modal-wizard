"""Location labels from gps2loc, which wmeta uses as a library.

gps2loc, and numpy with it, are imported on first use, so the window opens
without waiting for them.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Guess:
    """What gps2loc made of one trace.

    Attributes:
        label: the location label; '' when there is none.
        flags: what to know about it, in gps2loc's words (ambig, lowgps, ...).
        detail: why there is no label; '' otherwise.
        map_date: date of the map data used; '' when no map was needed.
    """

    label: str = ""
    flags: tuple[str, ...] = ()
    detail: str = ""
    map_date: str = ""


def guess(traces: Sequence[Path], log: Callable[[str], None]) -> dict[Path, Guess]:
    """Run gps2loc over ``traces`` with its own settings and map cache.

    A part of the map that is not cached yet is downloaded first, which can
    take minutes. ``log`` gets gps2loc's progress messages, on the calling
    thread.

    Raises:
        OSError: the map cache cannot be used.
    """
    from gps2loc.config import load_config
    from gps2loc.locate import locate
    from gps2loc.osm import Cache

    results = locate(list(traces), load_config(), cache=Cache(), log=log)
    return {trace: Guess(r.label, tuple(r.flags), r.detail, r.map_date)
            for trace, r in zip(traces, results)}


def usable(g: Guess | None, uncertain: bool) -> str:
    """The label to write for ``g``; '' when there is none to write.

    A label flagged ambig or lowgps is only a guess, so it is used only when
    ``uncertain`` allows it: the rule of ``gps2loc --write --allow``.
    """
    if g is None or not g.label:
        return ""
    from gps2loc.locate import ALLOWABLE, UNRELIABLE

    held = set(g.flags) & UNRELIABLE
    if uncertain:
        held -= ALLOWABLE
    return "" if held else g.label
