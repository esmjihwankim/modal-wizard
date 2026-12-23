"""Settings: packaged defaults (``default.yaml``) plus an optional override file."""

from __future__ import annotations

import math
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any

import yaml


class ConfigError(Exception):
    """The configuration is malformed; the message names the key."""


@dataclass(frozen=True)
class Words:
    """How words in ``meta.yaml`` map to an orientation and a motion."""

    fields: tuple[str, ...]
    orientation: dict[str, str]
    motion: dict[str, str]


@dataclass(frozen=True)
class Fixed:
    """What a folder, or a correction for one trace, says about its traces.

    ``None`` leaves that part to ``meta.yaml`` (for a folder) or to the usual
    rules (for a trace).
    """

    orientation: str | None = None
    motion: str | None = None
    exclude: bool = False


@dataclass(frozen=True)
class DrawConfig:
    stay_m: float
    group_m: float
    step_m: float


@dataclass(frozen=True)
class BasemapConfig:
    margin_deg: float
    grid_deg: float
    max_area_deg2: float
    min_area_m2: float
    tolerance_m: float
    timeout_s: int


@dataclass(frozen=True)
class Config:
    words: Words
    folders: dict[str, Fixed]
    exclude: tuple[str, ...]
    traces: dict[str, Fixed]
    draw: DrawConfig
    basemap: BasemapConfig

    @property
    def orientations(self) -> tuple[str, ...]:
        """Every orientation, in the order the table lists them."""
        return tuple(dict.fromkeys(self.words.orientation.values()))

    @property
    def motions(self) -> tuple[str, ...]:
        """Every motion, in the order the table lists them."""
        return tuple(dict.fromkeys(self.words.motion.values()))


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Overlay ``over`` on ``base``: mappings merge, everything else replaces."""
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _mapping(value: Any, where: str) -> dict[str, Any]:
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{where}: expected a mapping")
    return value


def _words(value: Any, where: str) -> dict[str, str]:
    """A word -> value mapping, both lowercase text; a null value removes the word."""
    out = {}
    for word, meaning in _mapping(value, where).items():
        if meaning is None:
            continue
        if not isinstance(meaning, str) or not meaning.strip():
            raise ConfigError(f"{where}.{word}: expected a name")
        out[str(word).strip().lower()] = meaning.strip().lower()
    if not out:
        raise ConfigError(f"{where}: needs at least one word")
    return out


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value) \
            or value < 0:
        raise ConfigError(f"{where}: expected a number >= 0")
    return float(value)


def _fixed(value: Any, where: str, orientations: tuple[str, ...], motions: tuple[str, ...],
           allow_exclude: bool) -> Fixed:
    data = _mapping(value, where)
    unknown = set(data) - {"orientation", "motion", "exclude"}
    if unknown or (not allow_exclude and "exclude" in data):
        raise ConfigError(f"{where}: unknown key {sorted(unknown or {'exclude'})[0]!r}")
    out: dict[str, Any] = {}
    for key, known in (("orientation", orientations), ("motion", motions)):
        if data.get(key) is None:
            continue
        name = str(data[key]).strip().lower()
        if name not in known:
            raise ConfigError(f"{where}.{key}: {data[key]!r} is not one of {', '.join(known)}")
        out[key] = name
    if "exclude" in data:
        if not isinstance(data["exclude"], bool):
            raise ConfigError(f"{where}.exclude: expected true or false")
        out["exclude"] = data["exclude"]
    return Fixed(**out)


def build_config(data: dict[str, Any]) -> Config:
    """Check a merged settings tree and turn it into a :class:`Config`.

    Raises:
        ConfigError: a key is missing or has the wrong kind of value.
    """
    words_data = _mapping(data.get("words"), "words")
    fields = words_data.get("fields")
    if not isinstance(fields, list) or not fields or not all(isinstance(f, str) for f in fields):
        raise ConfigError("words.fields: expected a list of meta.yaml field names")
    words = Words(tuple(fields), _words(words_data.get("orientation"), "words.orientation"),
                  _words(words_data.get("motion"), "words.motion"))
    orientations = tuple(dict.fromkeys(words.orientation.values()))
    motions = tuple(dict.fromkeys(words.motion.values()))

    folders = {str(pattern): _fixed(value, f"folders.{pattern}", orientations, motions, False)
               for pattern, value in _mapping(data.get("folders"), "folders").items()
               if value is not None}
    exclude = data.get("exclude") or []
    if not isinstance(exclude, list) or not all(isinstance(p, str) for p in exclude):
        raise ConfigError("exclude: expected a list of folder name patterns")
    traces = {str(name): _fixed(value, f"traces.{name}", orientations, motions, True)
              for name, value in _mapping(data.get("traces"), "traces").items()
              if value is not None}

    def section(name: str, keys: tuple[str, ...]) -> dict[str, float]:
        part = _mapping(data.get(name), name)
        missing = [key for key in keys if key not in part]
        if missing:
            raise ConfigError(f"{name}.{missing[0]}: missing")
        extra = sorted(set(part) - set(keys))
        if extra:
            raise ConfigError(f"{name}.{extra[0]}: unknown key")
        return {key: _number(part[key], f"{name}.{key}") for key in keys}

    draw = DrawConfig(**section("draw", ("stay_m", "group_m", "step_m")))
    base = section("basemap", ("margin_deg", "grid_deg", "max_area_deg2", "min_area_m2",
                               "tolerance_m", "timeout_s"))
    if base["grid_deg"] <= 0 or base["max_area_deg2"] <= 0:
        raise ConfigError("basemap.grid_deg and basemap.max_area_deg2 must be above 0")
    basemap = BasemapConfig(**{**base, "timeout_s": int(base["timeout_s"])})
    return Config(words=words, folders=folders, exclude=tuple(exclude), traces=traces,
                  draw=draw, basemap=basemap)


def default_settings() -> dict[str, Any]:
    """The packaged settings tree, unparsed."""
    text = resources.files("gps2map").joinpath("default.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text)


def make_config(overrides: dict[str, Any] | None = None) -> Config:
    """The defaults with ``overrides`` merged in."""
    return build_config(_merge(default_settings(), overrides or {}))


def load_config(path: Path | None = None) -> Config:
    """The defaults, with the settings of ``path`` merged in when it is given.

    Raises:
        ConfigError: the file cannot be read or its settings are malformed.
    """
    if path is None:
        return make_config()
    try:
        over = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    if over is not None and not isinstance(over, dict):
        raise ConfigError(f"{path}: expected a mapping at the top")
    return make_config(over)
