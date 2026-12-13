"""The change log: a line for every meta.yaml that wmeta writes.

It is ``$XDG_STATE_HOME/wmeta/changes.jsonl``, which is
``~/.local/state/wmeta/changes.jsonl`` unless that variable says otherwise.
Each line holds the time, the trace, and every changed field's old and new
value, so that a change can be undone by hand. The newest values are offered
again in the window's lists.
"""

from __future__ import annotations

import json
import os
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path

from .meta import FIELDS

RECENT = 10          # values offered per field


def home() -> Path:
    base = os.environ.get("XDG_STATE_HOME", "")
    root = Path(base) if os.path.isabs(base) else Path.home() / ".local" / "state"
    return root / "wmeta"


def log_path() -> Path:
    return home() / "changes.jsonl"


def record(trace: Path, changes: Mapping[str, tuple[str, str]], checksum: str) -> bool:
    """Add a line for one file written; False when the log cannot be written.

    A log that cannot be written is not worth failing a save for.
    """
    entry = {
        "time": datetime.now().astimezone().isoformat(timespec="seconds"),
        "trace": str(Path(trace).absolute()),
        "changes": {name: [old, new] for name, (old, new) in changes.items()},
        "checksum": checksum,
    }
    try:
        path = log_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "a", encoding="utf-8") as fh:
            fh.write(json.dumps(entry, ensure_ascii=False) + "\n")
    except OSError:
        return False
    return True


def recent(limit: int = RECENT) -> dict[str, list[str]]:
    """The values written to each field lately, newest first, each once."""
    found: dict[str, list[str]] = {name: [] for name in FIELDS}
    try:
        lines = log_path().read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError):
        return found
    for line in reversed(lines):
        try:
            changes = json.loads(line)["changes"]
        except (ValueError, KeyError, TypeError):
            continue
        if not isinstance(changes, dict):
            continue
        for name, values in found.items():
            pair = changes.get(name)
            if not (isinstance(pair, list) and len(pair) == 2 and isinstance(pair[1], str)):
                continue
            if pair[1] and pair[1] not in values and len(values) < limit:
                values.append(pair[1])
    return found
