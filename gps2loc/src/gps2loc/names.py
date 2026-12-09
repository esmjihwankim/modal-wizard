"""Street and district tokens, and the label grammar.

A label is built from lowercase tokens made of ``[a-z0-9_]``. Because a token
never contains ``.`` or ``-``, the three label forms cannot be confused::

    oakland.melwood                        one street, or a stationary trace
    oakland.fifth-bouquet                  same district, different streets
    cmu.margaret_morrison-sqhill.beacon    the district changes

A place from the places table (``cmu.cicgarage``) has the first form.
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Mapping

DIRECTIONS = frozenset({"north", "south", "east", "west", "n", "s", "e", "w"})

TYPE_WORDS = frozenset({
    "avenue", "ave", "street", "st", "road", "rd", "drive", "dr", "boulevard",
    "blvd", "place", "pl", "way", "lane", "ln", "court", "ct", "terrace", "ter",
    "alley", "parkway", "pkwy", "circle", "cir", "square", "sq", "extension",
    "ext", "highway", "hwy", "trail", "bridge", "row", "walk", "path",
})

TOKEN_RE = re.compile(r"[a-z0-9_]+")
PLACE_RE = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+")  # the label of a place: district.place
LABEL_RE = re.compile(r"[a-z0-9_]+\.[a-z0-9_]+(?:-(?:[a-z0-9_]+\.)?[a-z0-9_]+)?")


def _words(name: str) -> list[str]:
    """Lowercase ASCII words of a name; apostrophes vanish, other marks split."""
    text = name.replace("'", "").replace("’", "")
    text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return re.sub(r"[^a-z0-9]+", " ", text.lower()).split()


def snake(name: str) -> str:
    """``"Point Breeze North"`` -> ``"point_breeze_north"``."""
    return "_".join(_words(name))


def street_token(name: str, aliases: Mapping[str, str] | None = None) -> str:
    """Short token for a street name: ``"South Bouquet Street"`` -> ``"bouquet"``.

    An alias, looked up by the exact map name, wins over the rules. Otherwise a
    leading direction word is dropped when a real name follows it, then
    trailing type words (Avenue, Street, Way, ...) are dropped while something
    is left. ``"North Avenue"`` therefore stays ``"north"`` and
    ``"Boulevard of the Allies"`` stays whole.
    """
    if aliases and name in aliases:
        return aliases[name]
    words = _words(name)
    if len(words) > 2 and words[0] in DIRECTIONS and words[1] not in TYPE_WORDS:
        words = words[1:]
    while len(words) > 1 and words[-1] in TYPE_WORDS and words[:-1] != ["the"]:
        words = words[:-1]
    return "_".join(words)


def district_token(name: str, aliases: Mapping[str, str] | None = None) -> str:
    """Token for a district name: an alias if one is configured, else snake case."""
    if aliases and name in aliases:
        return aliases[name]
    return snake(name)


def make_label(
    district: str, street: str, end_district: str | None = None, end_street: str | None = None
) -> str:
    """Assemble a label, writing the district once when it does not change."""
    if end_district is None or end_street is None:
        return f"{district}.{street}"
    if district != end_district:
        return f"{district}.{street}-{end_district}.{end_street}"
    if street != end_street:
        return f"{district}.{street}-{end_street}"
    return f"{district}.{street}"
