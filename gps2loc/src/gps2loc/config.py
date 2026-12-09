"""Settings: packaged defaults (``default.yaml``) plus an optional override file."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass, fields
from importlib import resources
from pathlib import Path
from typing import Any

import yaml

from .names import PLACE_RE, TOKEN_RE

TIERS = ("street", "minor", "path", "foot")


class ConfigError(Exception):
    """The configuration is malformed; the message names the key."""


@dataclass(frozen=True)
class GpsConfig:
    sigma_max_m: float
    sigma_fallback_m: float
    v_max_mps: float
    slack_m: float
    max_rate_hz: float


@dataclass(frozen=True)
class MatchConfig:
    window_radius_m: float
    min_window_fixes: int
    search_radius_m: float
    penalties_m: dict[str, float]
    name_exclude: tuple[str, ...]


@dataclass(frozen=True)
class FlagConfig:
    offstreet_m: float
    ambig_margin_m: float
    ambig_place_m: float
    lowgps_min_fixes: int
    lowgps_median_sigma_m: float
    gap_s: float
    border_share: float


@dataclass(frozen=True)
class NamesConfig:
    street_aliases: dict[str, str]


@dataclass(frozen=True)
class CampusConfig:
    name: str
    buffer_m: float
    label: str
    internal_label: str


@dataclass(frozen=True)
class DistrictConfig:
    levels: tuple[int, ...]
    vote_fixes: int
    aliases: dict[str, str]
    campuses: tuple[CampusConfig, ...]


@dataclass(frozen=True)
class OsmConfig:
    endpoints: tuple[str, ...]
    user_agent: str
    timeout_s: int
    rounds: int
    backoff_s: tuple[float, ...]
    grid_deg: float
    margin_deg: float
    max_area_deg2: float


@dataclass(frozen=True)
class Place:
    """A spot the user has named.

    Attributes:
        label: the whole location label, ``district.place``.
        lat: latitude of its point, degrees.
        lon: longitude of its point, degrees.
        radius_m: how far from the point the label applies, metres.
    """

    label: str
    lat: float
    lon: float
    radius_m: float


@dataclass(frozen=True)
class Config:
    gps: GpsConfig
    match: MatchConfig
    flags: FlagConfig
    names: NamesConfig
    district: DistrictConfig
    places: tuple[Place, ...]
    osm: OsmConfig


def _merge(base: dict[str, Any], over: dict[str, Any]) -> dict[str, Any]:
    """Overlay ``over`` on ``base``: mappings merge, everything else replaces."""
    out = dict(base)
    for key, value in over.items():
        if isinstance(value, dict) and isinstance(out.get(key), dict):
            out[key] = _merge(out[key], value)
        else:
            out[key] = value
    return out


def _section(cls: type, data: Any, where: str) -> dict[str, Any]:
    """Check a mapping against a dataclass's fields and return it."""
    if not isinstance(data, dict):
        raise ConfigError(f"{where} must be a mapping")
    names = [f.name for f in fields(cls)]
    unknown = sorted(set(data) - set(names))
    if unknown:
        raise ConfigError(f"unknown key(s) in {where}: {', '.join(map(str, unknown))}")
    missing = [n for n in names if n not in data]
    if missing:
        raise ConfigError(f"missing key(s) in {where}: {', '.join(missing)}")
    return data


def _tokens(mapping: Any, where: str) -> dict[str, str]:
    """A ``name -> token`` mapping whose values are valid label tokens."""
    if mapping is None:
        return {}
    if not isinstance(mapping, dict):
        raise ConfigError(f"{where} must be a mapping")
    out = {}
    for key, value in mapping.items():
        out[str(key)] = _token(value, f"{where}[{key!r}]")
    return out


def _token(value: Any, where: str) -> str:
    # `.` and `-` are structural in a label, so a token may not contain them.
    if not isinstance(value, str) or not TOKEN_RE.fullmatch(value):
        raise ConfigError(f"{where} must be a token of a-z, 0-9 and _ (got {value!r})")
    return value


def _number(value: Any, where: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not math.isfinite(value):
        raise ConfigError(f"{where} must be a number (got {value!r})")
    return float(value)


def _places(mapping: Any) -> tuple[Place, ...]:
    """The places table: ``label -> {lat, lon, radius_m}``, sorted by label."""
    if mapping is None:
        return ()
    if not isinstance(mapping, dict):
        raise ConfigError("places must be a mapping of label to {lat, lon, radius_m}")
    keys = ("lat", "lon", "radius_m")
    out = []
    for label, raw in mapping.items():
        where = f"places[{label!r}]"
        if not isinstance(label, str) or not PLACE_RE.fullmatch(label):
            raise ConfigError(f"{where}: a place label is district.place, each part made of "
                              "a-z, 0-9 and _")
        if raw is None:
            continue                         # how an override file removes a place
        if not isinstance(raw, dict):
            raise ConfigError(f"{where} must be a mapping with {', '.join(keys)}")
        unknown = sorted(set(raw) - set(keys), key=str)
        if unknown:
            raise ConfigError(f"unknown key(s) in {where}: {', '.join(map(str, unknown))}")
        missing = [key for key in keys if key not in raw]
        if missing:
            raise ConfigError(f"missing key(s) in {where}: {', '.join(missing)}")
        lat, lon, radius = (_number(raw[key], f"{where}.{key}") for key in keys)
        if not -90 <= lat <= 90 or not -180 <= lon <= 180:
            raise ConfigError(f"{where}: lat must be within -90..90 and lon within -180..180")
        if radius <= 0:
            raise ConfigError(f"{where}.radius_m must be above 0")
        out.append(Place(label=label, lat=lat, lon=lon, radius_m=radius))
    return tuple(sorted(out, key=lambda place: place.label))


def build_config(data: dict[str, Any]) -> Config:
    """Turn a fully populated settings mapping into a :class:`Config`."""
    top = _section(Config, data, "the config")

    gps = GpsConfig(**_section(GpsConfig, top["gps"], "gps"))
    flags = FlagConfig(**_section(FlagConfig, top["flags"], "flags"))

    m = _section(MatchConfig, top["match"], "match")
    penalties = m["penalties_m"] or {}
    bad = sorted(set(penalties) - set(TIERS))
    if bad:
        raise ConfigError(f"match.penalties_m: unknown tier(s) {', '.join(map(str, bad))}; "
                          f"tiers are {', '.join(TIERS)}")
    exclude = tuple(m["name_exclude"] or ())
    for pattern in exclude:
        try:
            re.compile(pattern)
        except re.error as exc:
            raise ConfigError(f"match.name_exclude: bad regex {pattern!r}: {exc}") from exc
    match = MatchConfig(
        window_radius_m=m["window_radius_m"], min_window_fixes=int(m["min_window_fixes"]),
        search_radius_m=m["search_radius_m"],
        # A tier set to null is dropped here, which excludes its ways altogether.
        penalties_m={str(k): float(v) for k, v in penalties.items() if v is not None},
        name_exclude=exclude)

    n = _section(NamesConfig, top["names"], "names")
    names = NamesConfig(street_aliases=_tokens(n["street_aliases"], "names.street_aliases"))

    d = _section(DistrictConfig, top["district"], "district")
    campuses = []
    for i, raw in enumerate(d["campuses"] or ()):
        c = _section(CampusConfig, raw, f"district.campuses[{i}]")
        campuses.append(CampusConfig(
            name=str(c["name"]), buffer_m=float(c["buffer_m"]),
            label=_token(c["label"], f"district.campuses[{i}].label"),
            internal_label=_token(c["internal_label"], f"district.campuses[{i}].internal_label")))
    district = DistrictConfig(
        levels=tuple(int(v) for v in d["levels"]), vote_fixes=int(d["vote_fixes"]),
        aliases=_tokens(d["aliases"], "district.aliases"), campuses=tuple(campuses))

    o = _section(OsmConfig, top["osm"], "osm")
    osm = OsmConfig(
        endpoints=tuple(o["endpoints"]), user_agent=str(o["user_agent"]),
        timeout_s=int(o["timeout_s"]), rounds=int(o["rounds"]),
        backoff_s=tuple(float(v) for v in o["backoff_s"]), grid_deg=float(o["grid_deg"]),
        margin_deg=float(o["margin_deg"]), max_area_deg2=float(o["max_area_deg2"]))
    if not osm.endpoints:
        raise ConfigError("osm.endpoints is empty")

    return Config(gps=gps, match=match, flags=flags, names=names, district=district,
                  places=_places(top["places"]), osm=osm)


def default_settings() -> dict[str, Any]:
    """The packaged defaults as a plain mapping."""
    text = resources.files("gps2loc").joinpath("default.yaml").read_text(encoding="utf-8")
    return yaml.safe_load(text)


def make_config(overrides: dict[str, Any] | None = None) -> Config:
    """The defaults with ``overrides`` (same shape as the YAML) laid over them."""
    data = default_settings()
    if overrides:
        data = _merge(data, overrides)
    return build_config(data)


def load_config(path: Path | None = None) -> Config:
    """Defaults, overlaid with the settings in ``path`` when one is given."""
    if path is None:
        return make_config()
    try:
        over = yaml.safe_load(Path(path).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError) as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path} is not valid YAML: {exc}") from exc
    if over is not None and not isinstance(over, dict):
        raise ConfigError(f"{path} must contain a mapping")
    return make_config(over)
