"""The flow across campaigns (SPEC-0614): `GET /api/flow/aggregate?project=&since=&until=`, the
`nw.flow.aggregate.v1` document of `nw campaign flow --aggregate --json` plus `definition`. Built
per request from one `AggregateReader`'s memo. Lazy and read-only. Not imported by any queue-side
module."""
from __future__ import annotations

import threading

from .. import flow as FL
from .. import flowread as FLR

_LOCK = threading.Lock()


def beside(cfg, cache) -> FLR.AggregateReader:
    """The one reader of a snapshot cache: both listeners of an `auto` bind share it."""
    with _LOCK:
        reader = getattr(cache, "aggregate", None)
        if reader is None:
            reader = cache.aggregate = FLR.AggregateReader(cfg)
    return reader


def build(cfg, cache, *, project=None, since=None, until=None) -> dict:
    """The response body. An invalid date raises ValueError."""
    doc = beside(cfg, cache).read(project=project, since=since, until=until)
    return {**doc, "definition": FL.full_definition()}
