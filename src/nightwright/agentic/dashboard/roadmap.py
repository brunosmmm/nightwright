"""The queue roadmap (SPEC-0612): `GET /api/roadmap[?project=P]`, the `nw.queue.graph.v1` document
of `nw queue graph --json`, cached like the snapshot with one `SnapshotCache` per project filter.
Lazy and read-only. Not imported by any queue-side module."""
from __future__ import annotations

import functools
import hashlib
import json
import threading
import time
from typing import NamedTuple

from .. import queue as Q
from .snapshot import SnapshotCache


class Roadmap(NamedTuple):
    graph: dict
    body: bytes
    rev: str


def _encode(graph: dict) -> Roadmap:
    body = json.dumps(graph).encode("utf-8")
    return Roadmap(graph, body, hashlib.sha256(body).hexdigest()[:16])


def build(cfg, project=None) -> Roadmap:
    return _encode(Q.graph_view(cfg, project=project))


class RoadmapCache:
    """One `SnapshotCache` per filter (None, or a project of the graph's `projects`), so it shares
    the snapshot's watermark, `refresh_s` and `max_stale_s` behaviour. `max_stale_s` picks up
    spec-file edits, which the watermark does not see."""

    def __init__(self, cfg, clock=time.monotonic, builder=build, *, refresh_s=None,
                 max_stale_s=None):
        self.cfg, self.builder = cfg, builder
        self._cache_kw = {"clock": clock, "refresh_s": refresh_s, "max_stale_s": max_stale_s}
        self._lock = threading.Lock()           # guards the dict only, never held over a build
        self._caches: dict = {}

    @property
    def filters(self) -> set:
        with self._lock:
            return set(self._caches)

    def _entry(self, project) -> SnapshotCache:
        with self._lock:
            if project not in self._caches:
                self._caches[project] = SnapshotCache(
                    self.cfg, builder=functools.partial(self.builder, project=project),
                    **self._cache_kw)
            return self._caches[project]

    def get(self, project: str | None = None) -> Roadmap:
        """The graph under `project`. A project with no campaign in the graph gets the empty graph
        `graph_view` returns for it and no cache entry."""
        if project is not None and project not in self.filters:
            projects = self.get().graph["projects"]
            if project not in projects:
                return _encode({"schema": "nw.queue.graph.v1", "nodes": [], "edges": [],
                                "roots": [], "cycles": [], "projects": projects})
        doc = self._entry(project).get()
        with self._lock:                        # drop the projects that left the graph
            for gone in set(self._caches) - set(doc.graph["projects"]) - {None}:
                del self._caches[gone]
        return doc

    def expire(self) -> None:
        with self._lock:
            caches = list(self._caches.values())
        for c in caches:
            c.expire()


def beside(cfg, cache) -> RoadmapCache:
    """The one RoadmapCache of a snapshot cache: both listeners of an `auto` bind share it, and
    whatever expires the snapshot cache expires it too."""
    road = getattr(cache, "roadmap", None)
    if road is None:
        road = cache.roadmap = RoadmapCache(
            cfg, clock=getattr(cache, "clock", time.monotonic),
            refresh_s=getattr(cache, "refresh_s", None),
            max_stale_s=getattr(cache, "max_stale_s", None))
    return road
