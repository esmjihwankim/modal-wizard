"""Which configuration a trace was recorded in, and whether it is left out."""

from __future__ import annotations

import fnmatch
import re
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .config import Config, Fixed

NOT_GIVEN = ""  # an orientation or motion that nothing names

_WORD_RE = re.compile(r"[a-z]+")


@dataclass(frozen=True)
class Setup:
    """A trace's configuration.

    Attributes:
        orientation: which way the rig faced (``forward``, ``side``, ...), or
            :data:`NOT_GIVEN`.
        motion: ``walk``, ``bike``, ``static``, ..., or :data:`NOT_GIVEN`.
        orientation_from: where the orientation came from: ``meta.yaml``,
            ``folder <name>`` or ``settings``; '' when not given.
        motion_from: the same for the motion.
        problem: why a part is not given although meta.yaml has words for it
            (two orientations, say); '' otherwise.
        differs: where meta.yaml overrules the folder, e.g. ``meta.yaml says
            forward, folder uwb-side says side``; '' otherwise.
    """

    orientation: str = NOT_GIVEN
    motion: str = NOT_GIVEN
    orientation_from: str = ""
    motion_from: str = ""
    problem: str = ""
    differs: str = ""

    @property
    def key(self) -> tuple[str, str]:
        return (self.orientation, self.motion)


def words(text: Any) -> list[str]:
    """Lowercase words of a value: ``"walk-right'"`` gives ``walk``, ``right``."""
    return _WORD_RE.findall(str(text or "").lower())


def _folders(trace: Path) -> list[str]:
    """The trace's own folder name, then its parents' names, nearest first."""
    trace = Path(trace).absolute()
    return [part.name for part in (trace, *trace.parents) if part.name]


def _matches(pattern: str, name: str) -> bool:
    return fnmatch.fnmatchcase(name.lower(), pattern.lower())


def excluded(trace: Path, meta: Mapping[str, Any], cfg: Config) -> str:
    """Why the trace is left out, or '' when it is kept.

    It is left out when it, or a folder above it, matches a pattern of
    ``exclude`` (calibration runs), when its ``meta.yaml`` says
    ``discard: true``, or when the settings exclude it by name.
    """
    name = Path(trace).name
    if cfg.traces.get(name, Fixed()).exclude:
        return "left out by the settings"
    for folder in _folders(trace):
        for pattern in cfg.exclude:
            if _matches(pattern, folder):
                return f"in {folder}" if folder != name else f"named {name}"
    if meta.get("discard") is True:
        return "marked discard in meta.yaml"
    return ""


def classify(trace: Path, meta: Mapping[str, Any], cfg: Config) -> Setup:
    """Work out the configuration of one trace.

    For each of orientation and motion, in order: a correction for this trace
    in the settings; the words of the ``meta.yaml`` fields in
    ``words.fields``; the nearest folder that ``folders`` names. Words that
    name two different values (``walk`` and ``bike``) give nothing, and the
    folder is not asked: meta.yaml was filled in, but wrongly.
    """
    found: dict[str, list[str]] = {"orientation": [], "motion": []}
    for field in cfg.words.fields:
        for word in words(meta.get(field)):
            for part, table in (("orientation", cfg.words.orientation),
                                ("motion", cfg.words.motion)):
                if word in table and table[word] not in found[part]:
                    found[part].append(table[word])

    correction = cfg.traces.get(Path(trace).name, Fixed())
    folders = [(folder, fixed) for folder in _folders(trace)
               for pattern, fixed in cfg.folders.items() if _matches(pattern, folder)]
    result: dict[str, str] = {}
    problems, differs = [], []
    for part in ("orientation", "motion"):
        folder, default = next(((folder, getattr(rule, part)) for folder, rule in folders
                                if getattr(rule, part) is not None), ("", None))
        fixed = getattr(correction, part)
        named = found[part]
        if fixed is not None:
            result[part], result[f"{part}_from"] = fixed, "settings"
        elif len(named) == 1:
            result[part], result[f"{part}_from"] = named[0], "meta.yaml"
            if default is not None and default != named[0]:
                differs.append(f"meta.yaml says {named[0]}, folder {folder} says {default}")
        elif len(named) > 1:
            problems.append(f"meta.yaml names {' and '.join(named)}")
        elif default is not None:
            result[part], result[f"{part}_from"] = default, f"folder {folder}"
    return Setup(**result, problem="; ".join(problems), differs="; ".join(differs))
