"""SPEC-0681: the stored color slot of each project, in `<data_dir>/project-colors.json`.
`slots` is this module's only reader and writer of it. The file is the one SPEC-0682 keeps,
`{"schema": "nw.projectcolors.v1", "slots": {name: 1..8}}`, under the same lock; `slots` answers
0 to 7. A stored slot is never reassigned, so a human may edit the file; a file that cannot be
read is left as it is, and a rewrite keeps the keys this module does not know."""
from __future__ import annotations

import json
from pathlib import Path

from .agentic import store
from .export import _atomic_write
from .rules import INTERNAL_PROJECT

FILE = "project-colors.json"
SCHEMA = "nw.projectcolors.v1"
STORED = range(1, 9)


def _read(path: Path) -> dict | None:
    """The stored document; one with no slots without a file, None for one that cannot be read."""
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if all(type(v) is int and v in STORED for v in doc["slots"].values()):
            return doc
    except FileNotFoundError:
        return {"slots": {}}
    except (OSError, ValueError, KeyError, TypeError, AttributeError, RecursionError):
        pass
    return None


def _assign(stored: dict, names) -> list:
    """Give each name not in `stored` the lowest unused slot (the internal project first, then by
    name), else the least used one; the names that were new."""
    new = sorted(set(names) - set(stored), key=lambda n: (n != INTERNAL_PROJECT, n))
    for name in new:
        used = list(stored.values())
        stored[name] = min(STORED, key=lambda s: (used.count(s), s))
    return new


def slots(cfg, names, *, save: bool = True) -> dict[str, int]:
    """`{name: slot 0..7}` for `names`; the file is written only when a new project appears, and
    not at all without `save`. Never raises for a file that cannot be read or written."""
    path = Path(cfg["data_dir"]) / FILE
    doc = _read(path)
    if save and doc is not None and set(names) - set(doc["slots"]):
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            with store._flocked(path.with_name(FILE + ".lock")):
                doc = _read(path)                       # another writer may have got there
                if doc is not None and _assign(doc["slots"], names):
                    doc["schema"] = SCHEMA
                    _atomic_write(path, json.dumps(doc, indent=1) + "\n", encoding="utf-8")
        except OSError:
            pass
    stored = dict(doc["slots"]) if doc else {}
    _assign(stored, names)                              # for what was not stored
    return {name: stored[name] - 1 for name in names}
