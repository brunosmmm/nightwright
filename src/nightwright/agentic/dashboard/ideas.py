"""The ideas cache and its documents (SPEC-0715): `GET /api/ideas`, `/api/ideas/<IDEA-N>`,
`/api/ideas/map/<project>` (SPEC-0800) and `/api/ideas/search`, answered in memory from the last finished build.

A request never waits for a build and never reads org: a build (`ideas_build`, in its own
process) starts in the background, only when a request finds that a source has changed, and once
when the server has started (`warm`, SPEC-0797). One cache serves both listeners, beside the
snapshot cache. Not imported by the snapshot or roadmap builds, nor by any queue-side module."""
from __future__ import annotations

import gzip
import hashlib
import json
import multiprocessing
import re
import threading
import time
from pathlib import Path

from ... import system_map
from ...ideas_queue import idea_key
from ...report import rank_idea_hits, tokenize_idea_query
from .. import store
from . import dashboard_dir, livecfg, settings
from .lastdoc import MAX_AGE_S as SAVED_MAX_AGE_S, REV_PREFIX
from .snapshot import Loading

BUILD_SCHEMA = "nw.dashboard.ideas.build.v1"
LIST_SCHEMA = "nw.dashboard.ideas.v1"
DETAIL_SCHEMA = "nw.dashboard.idea.v1"
SEARCH_SCHEMA = "nw.dashboard.ideas.search.v1"
MAP_SCHEMA = "nw.dashboard.map.v1"
FILE = "ideas-build.json"
MIN_GAP_S = 60                  # between two build starts
MAX_AGE_S = 300                 # rebuilt even when the watermark did not move
BUILD_TIMEOUT_S = 300
STARTUP_NICE = 10               # the build nobody asked for gives way (SPEC-0797)
LIMIT_DEFAULT, LIMIT_MAX, QUERY_MAX = 50, 200, 200
ID_RE = re.compile(r"IDEA-[0-9]{1,12}")
_REF_RE = re.compile(r"[A-Z][A-Z0-9]*-[0-9]+")


class BuildFailed(Exception):
    """There is no document, and the last build failed."""


def map_roots(cfg, failed=None) -> list[tuple[str, Path]]:
    """`(project, root)` of every registered project whose repository root resolves (SPEC-0800),
    for the build and the watermark; `failed(project, error)` hears of a root that raised."""
    from ...rules import registered_projects, resolve_research_context

    out = []
    for project in registered_projects(cfg):
        try:
            root = resolve_research_context(cfg, project).get("root")
        except Exception as e:              # noqa: BLE001 - that project has no map
            if failed:
                failed(project, e)
            continue
        if root:
            out.append((project, Path(root)))
    return out


def watermark(cfg) -> tuple:
    """Path, mtime and size of the org sources, the internal and outbox spec files (the outbox
    `PROVENANCE.md` files included), the campaign state files, the idea care store (SPEC-0894),
    the attachment indexes (SPEC-1000) and each project's system map files.
    Under a project's root it only calls `stat()`."""
    from ...org import _iter_org_paths
    from ...rules import develops_nw
    from ...specs import _specs_dir, outbox_dir
    from .. import attachments, idea_care

    paths = [Path(p) for p in _iter_org_paths(cfg)]
    paths.append(idea_care.store_path(cfg))
    try:
        paths += Path(_specs_dir(cfg)).glob("[0-9]*.md")
    except ValueError:
        pass
    paths += outbox_dir(cfg).glob("*/*.md")
    paths += store.campaigns_dir(cfg).glob("*/state.json")
    paths += attachments.store_root(cfg).glob("*/index.jsonl")
    for _project, root in map_roots(cfg):
        try:
            paths += (root / system_map.MAP_DIR).glob("*.yaml")
        except OSError:
            pass
    out = [("develops_nw", int(develops_nw(cfg)), 0),     # SPEC-0861: it changes what is listed
           *livecfg.mark(cfg)]                            # SPEC-0871
    for path in paths:
        try:
            st = path.stat()
        except OSError:
            continue
        out.append((str(path), st.st_mtime_ns, st.st_size))
    return tuple(sorted(out))


def spawn_build(cfg, path, *, timeout_s: float = BUILD_TIMEOUT_S, nice: int = 0) -> None:
    """Run `ideas_build` in a `spawn` process and wait for it; raise when it failed, died or ran
    over `timeout_s` (it is killed). `nice` raises that process's niceness."""
    from . import ideas_build

    ctx = multiprocessing.get_context("spawn")
    recv, send = ctx.Pipe(duplex=False)
    args = (cfg, str(path), send) + ((nice,) if nice else ())
    proc = ctx.Process(target=ideas_build.child, args=args, daemon=True, name="nw-ideas-build")
    try:
        proc.start()
        send.close()
        if not recv.poll(timeout_s):
            raise RuntimeError(f"the ideas build ran over {timeout_s:g} s and was killed")
        try:
            error = recv.recv()
        except EOFError:
            proc.join(5)
            raise RuntimeError(f"the ideas build process died (exit {proc.exitcode})") from None
        if error:
            raise RuntimeError(error)
        proc.join(5)
    finally:
        recv.close()
        send.close()
        if proc.is_alive():
            proc.kill()
            proc.join()
        if proc.pid:        # a killed build leaves its temporary file
            Path(f"{path}.{proc.pid}.tmp").unlink(missing_ok=True)


def rev_of(doc: dict) -> str:
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode("utf-8")).hexdigest()[:16]


def _id_text(iid: str, detail) -> str:
    """The idea's id and the ids of its spec, and of the spec that superseded it."""
    spec = (detail or {}).get("spec")
    if isinstance(spec, dict):
        spec = f"{spec.get('id')} {spec.get('via')}"
    return " ".join([iid, *_REF_RE.findall(str(spec or ""))])


class View:
    """One build as it is served: immutable, so a request reads it without the cache's lock."""

    def __init__(self, build: dict, *, error: str | None, restored: bool):
        self.prefix = REV_PREFIX if restored else ""
        self.details, self.search_texts = build["details"], build["search"]
        maps = build.get("maps")            # a saved build may predate them (SPEC-0800)
        self.maps = maps if isinstance(maps, dict) else {}
        self.by_number = {idea_key(i): i for i in self.details if idea_key(i)}
        doc = {**build["list"], "error": error or "none", "restored": restored,
               "saved_at": build["saved_at"] if restored else "none"}
        self.rev = doc["rev"] = self.prefix + rev_of(doc)
        self.body = json.dumps(doc).encode("utf-8")
        self._gzipped = None

    def gzipped(self) -> bytes:
        if self._gzipped is None:
            self._gzipped = gzip.compress(self.body, 6, mtime=0)
        return self._gzipped

    def _answer(self, doc: dict) -> tuple[str, bytes]:
        rev = self.prefix + rev_of(doc)
        return rev, json.dumps({**doc, "rev": rev}).encode("utf-8")

    def detail(self, ident: str):
        """`(rev, body)` of one idea, ids compared by number; None when no idea has it."""
        doc = self.details.get(ident) or self.details.get(self.by_number.get(idea_key(ident)))
        return None if doc is None else self._answer(doc)

    def map_doc(self, project: str):
        """`(rev, body)` of one project's system map; None when it has none."""
        doc = self.maps.get(project)
        return None if doc is None else self._answer(doc)

    def _hits(self, tokens, with_ids: bool = False) -> list[tuple]:
        """The ranked hits; `with_ids` searches each idea's id and spec ids too (SPEC-0780)."""
        if not tokens:
            return []
        return rank_idea_hits(tokens, (
            (iid, s["key"], s["heading"], s["summary"], s["questions"],
             f"{s['log']}\n{_id_text(iid, self.details.get(iid))}" if with_ids else s["log"])
            for iid, s in self.search_texts.items()))

    def search_ids(self, query: str) -> tuple[str, bytes]:
        """Every matching idea id, no limit: the plain search's hits in its order, then those
        that match only with an id or a spec id."""
        tokens = tokenize_idea_query(query)
        ids = [hit[0] for hit in self._hits(tokens)]
        plain = set(ids)
        ids += [hit[0] for hit in self._hits(tokens, with_ids=True) if hit[0] not in plain]
        return self._answer({"schema": SEARCH_SCHEMA, "query": query or "none",
                             "total": len(ids), "ids": ids})

    def search(self, query: str, limit: int = LIMIT_DEFAULT) -> tuple[str, bytes]:
        hits = self._hits(tokenize_idea_query(query))
        return self._answer({
            "schema": SEARCH_SCHEMA, "query": query or "none", "total": len(hits),
            "hits": [{"id": iid, "score": score, "snippet": snippet or "none"}
                     for iid, score, snippet in hits[:min(limit, LIMIT_MAX)]]})


def _read(path) -> dict | None:
    """The build file, or None when it cannot be read or is of another schema."""
    try:
        build = json.loads(Path(path).read_text(encoding="utf-8"))
        if build["schema"] != BUILD_SCHEMA or build["list"]["schema"] != LIST_SCHEMA \
                or not isinstance(build["details"], dict) \
                or not isinstance(build["search"], dict) \
                or not isinstance(build["saved_at"], (int, float)):
            return None
        return build
    except (OSError, ValueError, KeyError, TypeError, RecursionError):
        return None


class IdeasCache:
    """`builder(cfg, path)` writes the build file or raises; it runs on a daemon thread. The
    startup build passes it `nice` as well."""

    def __init__(self, cfg, *, clock=time.monotonic, wall=time.time, builder=spawn_build,
                 watermark_fn=watermark, refresh_s=None):
        self.cfg, self.clock, self.wall = cfg, clock, wall
        self.builder, self.watermark_fn = builder, watermark_fn
        self._refresh_s = refresh_s         # None: read from `cfg` each time (SPEC-0871)
        # the settings stamps of `_view`'s build and of `_error` (SPEC-0871)
        self._stamp_built = self._stamp_error = None
        self._lock = threading.Lock()
        self._loaded = False                # the saved file was looked at
        self._build = None
        self._view = None
        self._restored = False
        self._error = None
        self._wm = None
        self._built_at = self._last_start = self._last_check = None
        self._expired = False
        self._thread = None

    @property
    def refresh_s(self):
        return settings(self.cfg)["refresh_s"] if self._refresh_s is None else self._refresh_s

    def expire(self) -> None:
        """After a dashboard write: the next request checks now, whatever the spacing."""
        self._expired = True

    def warm(self) -> None:
        """Start the server's startup build at low priority, unless a build was ever started
        (SPEC-0797). Does not wait for it."""
        with self._lock:
            # restore first: a later restore would read this build's file and mark it `restored`
            if not self._loaded:
                self._restore()
            if self._last_start is None:
                self._maybe_start(nice=STARTUP_NICE)

    def get(self) -> View:
        """The current view, at once; may start a build. Raises `Loading` before the first
        document under the current settings, `BuildFailed` when that build failed."""
        with self._lock:
            if not self._loaded:
                self._restore()
            self._maybe_start()
            stamp = self.cfg.get(livecfg.STAMP)
            if self._view is not None and self._stamp_built == stamp:
                return self._view
            if self._error is not None and self._stamp_error == stamp:
                raise BuildFailed(self._error)
            raise Loading("building the first document")

    def _restore(self) -> None:
        self._loaded = True
        try:
            build = _read(dashboard_dir(self.cfg) / FILE)
            stamp = self.cfg.get(livecfg.STAMP)
            if build is not None and 0 <= self.wall() - build["saved_at"] <= SAVED_MAX_AGE_S \
                    and (stamp is None or build.get("stamp") == stamp):
                self._stamp_built = stamp
                self._view = View(build, error=None, restored=True)
                self._build, self._restored = build, True
        except (OSError, ValueError, KeyError, TypeError, RecursionError):
            pass                            # as without the file

    def _watermark(self, view):
        try:
            return self.watermark_fn(view)
        except Exception:                   # noqa: BLE001 - counts as a move
            return object()

    def _maybe_start(self, nice: int = 0) -> None:
        if self._thread is not None and self._thread.is_alive():
            return
        t = self.clock()
        if not self._expired and self._last_start is not None and t - self._last_start < MIN_GAP_S:
            return
        # cleared before the view is taken: a reload after it expires the cache again
        expired, self._expired = self._expired, False
        view = livecfg.view(self.cfg)
        if self._built_at is None or self._error is not None or t - self._built_at >= MAX_AGE_S:
            wm = self._watermark(view)
        elif expired or t - self._last_check >= self.refresh_s:
            self._last_check = t
            wm = self._watermark(view)
            if wm == self._wm:
                return
        else:
            return
        self._last_start = self._last_check = t
        self._thread = threading.Thread(target=self._run, args=(wm, view, nice), daemon=True,
                                        name="nw-dashboard-ideas")
        self._thread.start()

    def _run(self, wm, view_cfg, nice: int = 0) -> None:
        stamp = view_cfg.get(livecfg.STAMP)
        try:
            path = dashboard_dir(view_cfg) / FILE
            self.builder(view_cfg, path, **({"nice": nice} if nice else {}))
            build = _read(path)
            if build is None:
                raise RuntimeError("the ideas build wrote no readable document")
            view = View(build, error=None, restored=False)
        except (Exception, SystemExit) as e:    # noqa: BLE001 - keep the previous document
            error = str(e) if type(e) is RuntimeError else f"{type(e).__name__}: {e}"
            with self._lock:
                self._error = error or "the ideas build failed"
                self._stamp_error = stamp
                if self._build is not None:
                    self._view = View(self._build, error=self._error, restored=self._restored)
            return
        with self._lock:
            # the watermark is stored only with the build it describes
            self._wm, self._build, self._view = wm, build, view
            self._stamp_built = stamp
            self._restored, self._error = False, None
            self._built_at = self.clock()


def beside(cfg, cache) -> IdeasCache:
    """The one ideas cache of a snapshot cache: both listeners of an `auto` bind share it, and
    whatever expires the snapshot cache expires it too."""
    ideas = getattr(cache, "ideas", None)
    if ideas is None:
        ideas = cache.ideas = IdeasCache(cfg, clock=getattr(cache, "clock", time.monotonic),
                                         refresh_s=getattr(cache, "_refresh_s",
                                                           getattr(cache, "refresh_s", None)))
    return ideas
