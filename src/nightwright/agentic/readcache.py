"""Disposable on-disk caches of what the read commands extract from source files (SPEC-0697).

They live in `<cache_dir>/reads/`, with the parser version and a hash of the source location in
the file name, so installs and data dirs coexist. A missing, corrupt or unwritable cache only
means the source files are read again; nothing here raises for a cache's sake. A config without
a `cache_dir` caches nothing."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path

from .. import jsonl_tail
from ..export import _atomic_write


def cache_file(cfg, name: str, version: int, source) -> Path | None:
    root = cfg.get("cache_dir")
    if not root:
        return None
    key = hashlib.sha256(os.fsencode(str(source))).hexdigest()[:16]
    return Path(root) / "reads" / f"{name}-v{version}-{key}.json"


def load(path) -> dict:
    """The saved document, or {} when there is none to use."""
    if path is None:
        return {}
    try:
        with open(path, "rb") as f:
            doc = json.loads(f.read())
    except (OSError, ValueError, RecursionError):
        return {}
    return doc if isinstance(doc, dict) else {}


def save(path, doc: dict) -> None:
    if path is None:
        return
    try:
        _atomic_write(path, json.dumps(doc, separators=(",", ":")), encoding="utf-8")
    except (OSError, ValueError, TypeError, RecursionError):
        pass


def signature(path) -> list | None:
    """`[mtime_ns, size, inode]`, or None when the file cannot be stat'ed."""
    try:
        st = os.stat(path)
    except OSError:
        return None
    return [st.st_mtime_ns, st.st_size, st.st_ino]


class Files:
    """Values extracted from whole documents, each kept while its file's signature holds.
    `save` keeps only the files asked for since loading, so vanished ones drop out."""

    def __init__(self, cfg, name: str, version: int, source):
        self.path = cache_file(cfg, name, version, source)
        self._old = load(self.path)
        self._new: dict = {}
        self._changed = False

    def get(self, path: str, extract):
        """`extract(path)` (JSON-serializable), from the cache while `path` is unchanged."""
        sig = signature(path)                       # before the read
        hit = self._old.get(path)
        if sig is not None and isinstance(hit, list) and len(hit) == 2 and hit[0] == sig:
            self._new[path] = hit
            return hit[1]
        value = extract(path)
        if sig is not None:
            self._new[path] = [sig, value]
            self._changed = True
        return value

    def save(self) -> None:
        if self._changed or len(self._new) != len(self._old):
            save(self.path, self._new)


def fold_jsonl(path, name: str, entry, new_data, fold) -> tuple[dict, bool, bool]:
    """Fold the complete lines of the JSONL file at `path` that `entry` does not cover yet:
    `fold(entry["data"], record)` per JSON object, a gap (worded as `history._jsonl` words it)
    per other non-blank line. `entry` is what an earlier call returned, or anything else to
    start over, as does a replaced or truncated file. Returns `(entry, changed, rebuilt)`.
    Raises OSError when the file cannot be read."""
    with open(path, "rb") as f:
        usable = (isinstance(entry, dict) and isinstance(entry.get("offset"), int)
                  and isinstance(entry.get("lines"), int) and isinstance(entry.get("gaps"), list)
                  and type(entry.get("data")) is type(new_data())
                  and jsonl_tail.unchanged(f, entry.get("mark")))
        if not usable:
            entry = {"offset": 0, "lines": 0, "gaps": [], "data": new_data(), "mark": None}
        offset = start = entry["offset"]
        f.seek(offset)
        for raw in f:
            if not raw.endswith(b"\n"):             # a line still being written
                break
            offset += len(raw)
            entry["lines"] += 1
            if not raw.strip():
                continue
            try:
                value = json.loads(raw.decode("utf-8"))
            except (ValueError, UnicodeError):
                value = None
            if isinstance(value, dict):
                fold(entry["data"], value)
            else:
                entry["gaps"].append(f"{name}: line {entry['lines']} unparsable")
        changed = not usable or offset != start
        if changed:
            entry["offset"] = offset
            entry["mark"] = jsonl_tail.checkpoint(f, offset)
    return entry, changed, not usable
