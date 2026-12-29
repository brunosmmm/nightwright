"""The last good documents on disk (SPEC-0705): a restarted server serves them at once while its
first build runs.

One file per document in `agentic/dashboard/`, `last-snapshot.json` and `last-roadmap.json`,
mode 0600, replaced atomically. A served one is marked: `restored: true`, and a `rev` no build
produces, so a page never takes it for the current document. Only the server writes them, and only
through `SnapshotCache`."""
from __future__ import annotations

import json
import os
import threading
import time

from . import dashboard_dir

SCHEMA = "nw.dashboard.last.v1"
MAX_AGE_S = 24 * 3600
SAVE_EVERY_S = 30.0             # a busy queue rebuilds every few seconds
REV_PREFIX = "last-"


class LastDoc:
    """The file of one document of schema `doc_schema`. Neither method raises: without the file
    the server only starts as it did before."""

    def __init__(self, cfg, name: str, doc_schema: str, *, clock=time.monotonic, wall=time.time):
        self.cfg, self.doc_schema = cfg, doc_schema
        self.filename = f"last-{name}.json"
        self.clock, self.wall = clock, wall
        self._saved_at = None
        self._lock = threading.Lock()

    def save(self, doc: dict, rev: str, *, force: bool = False, stamp=None) -> bool:
        """Write `doc`, at most once per `SAVE_EVERY_S` unless `force`, with the stamp of the
        settings it was built with (SPEC-0871)."""
        with self._lock:
            now = self.clock()
            if not force and self._saved_at is not None and now - self._saved_at < SAVE_EVERY_S:
                return False
            self._saved_at = now
            tmp = None
            try:
                path = dashboard_dir(self.cfg) / self.filename
                data = json.dumps({"schema": SCHEMA, "doc_schema": self.doc_schema,
                                   "saved_at": self.wall(), "rev": rev, "doc": doc,
                                   **({} if stamp is None else {"stamp": stamp})})
                tmp = path.with_name(f"{self.filename}.{os.getpid()}.tmp")
                tmp.unlink(missing_ok=True)
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
                with os.fdopen(fd, "w", encoding="utf-8") as f:
                    f.write(data)
                os.replace(tmp, path)
                return True
            except (OSError, TypeError, ValueError, RecursionError):
                if tmp is not None:
                    try:
                        tmp.unlink(missing_ok=True)
                    except OSError:
                        pass
                return False

    def load(self, stamp=None) -> dict | None:
        """The saved document, marked, with `saved_at` (epoch seconds) in it; None when there is
        none, it cannot be read, it is of another schema or it is over `MAX_AGE_S` old. With a
        `stamp`, also None for one saved with another stamp or with none (SPEC-0871)."""
        try:
            path = dashboard_dir(self.cfg) / self.filename
            rec = json.loads(path.read_text(encoding="utf-8"))
            doc, saved, rev = rec["doc"], rec["saved_at"], rec["rev"]
            if rec["schema"] != SCHEMA or rec["doc_schema"] != self.doc_schema \
                    or doc["schema"] != self.doc_schema or not isinstance(rev, str) \
                    or not 0 <= self.wall() - saved <= MAX_AGE_S \
                    or (stamp is not None and rec.get("stamp") != stamp):
                return None
            return {**doc, "rev": REV_PREFIX + rev, "restored": True, "saved_at": saved}
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            return None
