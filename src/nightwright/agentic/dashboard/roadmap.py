"""The queue roadmap (SPEC-0635): `GET /api/roadmap`, the `nw.dashboard.roadmap.v1` document of
`nw queue roadmap --json`, cached like the snapshot in one `SnapshotCache`, so it shares the
snapshot's watermark, `refresh_s` and `max_stale_s` behaviour. `max_stale_s` picks up spec-file
and ideas-file edits, which the watermark does not see. Lazy and read-only: the server writes
nothing outside `agentic/dashboard/` (SPEC-0400), so a build reads the stored project color slots
(SPEC-0681) and stores none. Not imported by any queue-side module."""
from __future__ import annotations

import hashlib
import json
import time
from typing import NamedTuple

from .. import roadmap_view as RV
from .lastdoc import LastDoc
from .snapshot import HELD_PREFIX, SnapshotCache


class Roadmap(NamedTuple):
    doc: dict
    body: bytes
    rev: str


def build(cfg) -> Roadmap:
    doc = RV.build(cfg, save_colors=False)
    body = json.dumps(doc).encode("utf-8")
    keyed = body
    if isinstance(doc.get("forecast"), dict):       # SPEC-0740: `generated_at` keeps the rev
        keyed = json.dumps({**doc, "forecast": {
            k: v for k, v in doc["forecast"].items() if k != "generated_at"}}).encode("utf-8")
    return Roadmap(doc, body, hashlib.sha256(keyed).hexdigest()[:16])


class _RoadmapCache(SnapshotCache):
    def _restore(self, doc: dict) -> Roadmap:
        """SPEC-0705: the document itself carries no `rev`."""
        rev = doc.pop("rev")
        return Roadmap(doc, json.dumps(doc).encode("utf-8"), rev)

    def _mark(self, value: Roadmap, saved_at: float) -> Roadmap:
        """SPEC-0716: as the snapshot's, with the body encoded again."""
        doc = {**value.doc, "held": True, "saved_at": saved_at}
        return Roadmap(doc, json.dumps(doc).encode("utf-8"),
                       f"{HELD_PREFIX}{int(saved_at)}-{value.rev}")


def beside(cfg, cache) -> SnapshotCache:
    """The one roadmap cache of a snapshot cache: both listeners of an `auto` bind share it, and
    whatever expires the snapshot cache expires it too."""
    road = getattr(cache, "roadmap", None)
    if road is None:
        last = LastDoc(cfg, "roadmap", RV.SCHEMA) if getattr(cache, "last", None) else None
        road = cache.roadmap = _RoadmapCache(
            cfg, clock=getattr(cache, "clock", time.monotonic), builder=build,
            # only explicit values: else read from `cfg` each time (SPEC-0871)
            refresh_s=getattr(cache, "_refresh_s", getattr(cache, "refresh_s", None)),
            max_stale_s=getattr(cache, "_max_stale_s", getattr(cache, "max_stale_s", None)),
            last=last)
    return road
