"""SPEC-0871: the running dashboard rereads `config.yaml`. The loader is the real `load_config`
over a tmp config dir; servers listen on loopback, cache clocks are injected (so no rebuild comes
from age) and the ideas and roadmap builds are fakes."""
import functools
import http.client
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

import pytest
import yaml
from click.testing import CliRunner

import waits
from nightwright.agentic import queue as Q
from nightwright.agentic import store
from nightwright.agentic.dashboard import auth as A
from nightwright.agentic.dashboard import flowcards, livecfg, server as DS, stream as ST
from nightwright.agentic.dashboard import ideas as IDEAS
from nightwright.agentic.dashboard import lifecycle as LC
from nightwright.agentic.dashboard import roadmap as ROAD
from nightwright.agentic.dashboard.https import HttpsSupervisor
from nightwright.agentic.dashboard.lastdoc import LastDoc
from nightwright.agentic.dashboard.snapshot import Loading, SnapshotCache, watermark
from nightwright.agentic.dashboard.watch import Watcher
from nightwright.config import load_config

pytestmark = pytest.mark.fast

BASE = {"agentic": {"dashboard": {"refresh_s": 3600, "max_stale_s": 3600,
                                  "notify": {"desktop": False}}}}


class Env:
    def __init__(self, tmp_path, monkeypatch, doc=BASE):
        for name in ("CONFIG", "DATA", "CACHE"):
            monkeypatch.setenv(f"NW_{name}_DIR", str(tmp_path / name.lower()))
        monkeypatch.setenv("HOME", str(tmp_path / "home"))  # no build reads the real one
        (tmp_path / "home").mkdir()
        (tmp_path / "data").mkdir()
        (tmp_path / "config").mkdir()
        self.path = tmp_path / "config" / "config.yaml"
        self._t = time.time_ns()
        self.doc = json.loads(json.dumps(doc)) if doc is not None else {}
        if doc is not None:
            self.write()
        self.cfg = load_config()
        self.lines = []

    def raw(self, text):
        self.path.write_text(text)
        self._t += 10**9
        os.utime(self.path, ns=(self._t, self._t))

    def write(self, **top):
        self.doc.update(top)
        self.raw(yaml.safe_dump(self.doc))

    def dash(self, **kv):
        self.doc.setdefault("agentic", {}).setdefault("dashboard", {}).update(kv)
        self.write()

    def live(self):
        return livecfg.LiveConfig(self.cfg, log=self.lines.append)


@pytest.fixture
def env(tmp_path, monkeypatch):
    return Env(tmp_path, monkeypatch)


def error(cfg):
    return livecfg.state(cfg)["load_error"]


def restarts(cfg):
    return {r["key"].removeprefix("agentic.dashboard."): r["how"]
            for r in livecfg.state(cfg)["restart_required"]}


# ---- loading -----------------------------------------------------------------------------

def test_an_edit_made_before_construction_is_applied(env):
    env.write(develops_nw=True)
    assert not env.cfg.get("develops_nw")
    env.live()
    assert env.cfg["develops_nw"] is True and error(env.cfg) is None


def test_a_removed_key_leaves_the_settings(env):
    env.write(develops_nw=True)
    env.cfg = load_config()
    live = env.live()
    del env.doc["develops_nw"]
    env.write()
    live.check()
    assert not env.cfg.get("develops_nw")
    assert any("applied" in line and "develops_nw" in line for line in env.lines)


def test_no_file_is_no_error_and_a_later_file_is_applied(tmp_path, monkeypatch):
    env = Env(tmp_path, monkeypatch, doc=None)
    live = env.live()
    live.check()
    assert error(env.cfg) is None and env.cfg[livecfg.STAMP]
    env.write(develops_nw=True)
    live.check()
    assert env.cfg["develops_nw"] is True and error(env.cfg) is None


@pytest.mark.parametrize("break_it, message", [
    (lambda e: e.raw("a: [1\n"), "Error"),
    (lambda e: e.raw(""), "is empty"),
    (lambda e: e.raw("- 1\n"), "is not a mapping"),
    (lambda e: e.raw("agentic:\n  poll_interval_s: -1\n"), "poll_interval_s"),
    (lambda e: e.path.unlink(), "is missing"),
])
def test_a_file_that_does_not_load_keeps_the_settings(env, break_it, message):
    env.write(develops_nw=True)
    env.cfg = load_config()
    live = env.live()
    stamp = env.cfg[livecfg.STAMP]
    break_it(env)
    live.check()
    assert env.cfg["develops_nw"] is True and env.cfg[livecfg.STAMP] == stamp
    got = error(env.cfg)
    assert message in got["message"] and got["since"]
    assert len(got["message"]) <= 200 and "\n" not in got["message"]
    said = len(env.lines)
    live.check()
    assert len(env.lines) == said and error(env.cfg) == got
    env.write(develops_nw=False)
    live.check()
    assert error(env.cfg) is None and env.cfg["develops_nw"] is False


@pytest.mark.parametrize("state, refused", [("QUEUED", True), ("MERGED", False)])
def test_a_profile_a_live_campaign_names_cannot_be_removed(env, state, refused):
    env.doc["agentic"]["profiles"] = {"mine": {"slots": 2}}
    env.write()
    env.cfg = load_config()
    live = env.live()
    path = store.campaigns_dir(env.cfg) / "C-1" / "state.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"id": "C-1", "state": state, "profile": "mine",
                                "created_at": "2026-12-28T00:00:00Z"}))
    del env.doc["agentic"]["profiles"]
    env.write()
    live.check()
    if refused:
        assert "unknown profile" in error(env.cfg)["message"]
        assert "mine" in env.cfg["agentic"]["profiles"]
    else:
        assert error(env.cfg) is None
        assert "mine" not in (env.cfg["agentic"].get("profiles") or {})


def _project_campaign(env, tmp_path, body):
    """A live campaign of project `demo` on the profile `board`, which `body` defines in the
    project's own checkout (None: no such file)."""
    root = tmp_path / "demo"
    profiles = root / ".nw" / "profiles"
    profiles.mkdir(parents=True)
    if body is not None:
        (profiles / "board.yaml").write_text(body)
    path = store.campaigns_dir(env.cfg) / "DEMO-1" / "state.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"id": "DEMO-1", "state": "CLOSING", "profile": "board",
                                "project": "demo", "repo": {"root": str(root)},
                                "created_at": "2026-12-28T00:00:00Z"}))
    return profiles


def test_a_live_campaigns_profile_is_looked_up_in_its_project(env, tmp_path):      # SPEC-0986
    _project_campaign(env, tmp_path, "schema: nw.profile.v1\nextends: balanced\n")
    live = env.live()                       # the load at the start of the dashboard
    assert error(env.cfg) is None and env.lines == []
    env.write(develops_nw=True)
    live.check()
    assert env.cfg["develops_nw"] is True and error(env.cfg) is None


@pytest.mark.parametrize("body, where", [
    (None, "profiles"), ("schema: nw.profile.v1\nextends: balanced\nslots: many\n", "profiles/board.yaml")])
def test_a_projects_broken_profile_does_not_block_the_settings(env, tmp_path, body, where):
    _project_campaign(env, tmp_path, body)
    live = env.live()
    env.lines.clear()
    env.write(develops_nw=True)
    live.check()
    assert env.cfg["develops_nw"] is True and error(env.cfg) is None
    (line,) = [x for x in env.lines if "demo" in x]
    assert "board" in line and f"{tmp_path}/demo/.nw/{where}" in line
    assert "config.yaml does not load" not in line


def test_an_edit_that_breaks_a_projects_profile_is_refused(env, tmp_path):
    env.doc["agentic"]["profiles"] = {"mine": {"slots": 2}}
    env.write()
    env.cfg = load_config()
    _project_campaign(env, tmp_path, "schema: nw.profile.v1\nextends: mine\n")
    live = env.live()
    assert error(env.cfg) is None
    del env.doc["agentic"]["profiles"]
    env.write()
    live.check()
    got = error(env.cfg)["message"]
    assert "project demo" in got and "unknown profile 'mine'" in got
    assert "mine" in env.cfg["agentic"]["profiles"]


def test_the_stamp_is_the_settings_not_the_bytes(env):
    live = env.live()
    stamp = env.cfg[livecfg.STAMP]
    env.raw(env.path.read_text() + "# a comment\n")
    live.check()
    assert env.cfg[livecfg.STAMP] == stamp == livecfg.settings_stamp(load_config())
    env.write(develops_nw=True)
    live.check()
    assert env.cfg[livecfg.STAMP] != stamp


def test_a_file_rewritten_while_read_is_read_again(env):
    live = env.live()
    once = []

    def loader():
        new = load_config()
        if not once:
            once.append(env.write(develops_nw=False))
        return new

    live.loader = loader
    env.write(develops_nw=True)
    live.check()
    assert not env.cfg.get("develops_nw") and error(env.cfg) is None
    live.check()
    assert env.cfg["develops_nw"] is False


def test_a_reload_drops_the_memos_beside_the_caches(env):
    live = env.live()
    cache = SnapshotCache(env.cfg, builder=lambda c: {"rev": "1"})
    live.bind(cache)
    cache.aggregate = object()
    flowcards._CACHE["x"] = 1
    env.write(develops_nw=True)
    live.check()
    assert cache.aggregate is None and flowcards._CACHE == {}


# ---- no document with other settings ------------------------------------------------------

def doc_of(view):
    value = view.get("develops_nw", False)
    return {"schema": "t", "rev": f"r-{value}", "value": value}


def test_the_snapshot_cache_never_serves_an_old_stamp(env):
    live = env.live()
    cache = SnapshotCache(env.cfg, clock=lambda: 0.0, builder=doc_of, watermark_fn=watermark)
    live.bind(cache)
    assert cache.get()["value"] is False
    gate = threading.Event()
    cache.builder = lambda view: gate.wait(waits.WAIT_S) and doc_of(view)
    env.write(develops_nw=True)
    live.check()
    assert cache.held() is None and cache._cached is None
    with pytest.raises(Loading):
        cache.peek(wait_s=0)
    gate.set()
    assert cache.get()["value"] is True
    assert cache.peek()["value"] is True


def test_a_change_during_a_build_is_loading_not_old(env):
    live = env.live()

    def builder(view):
        if not view.get("develops_nw"):
            env.write(develops_nw=True)
            live.check()
        return doc_of(view)

    cache = SnapshotCache(env.cfg, builder=builder)
    live.bind(cache)
    with pytest.raises(Loading):
        cache.get()
    assert cache.get()["value"] is True


def test_saved_documents_of_another_stamp_are_refused(env):
    live = env.live()
    last = LastDoc(env.cfg, "snapshot", "t")
    cache = SnapshotCache(env.cfg, builder=doc_of, last=last)
    live.bind(cache)
    cache.get()
    stamp = env.cfg[livecfg.STAMP]
    cache.save_last()
    assert last.load(stamp)["value"] is False
    assert last.load("other") is None
    last.save({"schema": "t", "rev": "x"}, "x", force=True)
    assert last.load(stamp) is None, "a record with no stamp"


def test_a_restored_document_is_not_served_after_a_change(env):
    live = env.live()
    last = LastDoc(env.cfg, "snapshot", "t")
    last.save({"schema": "t", "rev": "x", "value": False}, "x", force=True,
              stamp=env.cfg[livecfg.STAMP])
    gate = threading.Event()
    cache = SnapshotCache(env.cfg, last=last,
                          builder=lambda view: gate.wait(waits.WAIT_S) and doc_of(view))
    live.bind(cache)
    cache.warm()
    try:
        assert cache.peek()["restored"] is True
        env.write(develops_nw=True)
        live.check()
        with pytest.raises(Loading):
            cache.peek()
    finally:
        gate.set()


@pytest.mark.parametrize("stamp", ["other", None])
def test_start_up_refuses_a_saved_document_of_other_settings(env, stamp):
    live = env.live()
    last = LastDoc(env.cfg, "snapshot", "t")        # as an earlier server process left it
    assert last.save({"schema": "t", "rev": "x", "value": "saved"}, "x", force=True, stamp=stamp)
    gate = threading.Event()
    cache = SnapshotCache(env.cfg, last=last,
                          builder=lambda view: gate.wait(waits.WAIT_S) and doc_of(view))
    live.bind(cache)
    cache.warm()
    try:
        with pytest.raises(Loading):
            cache.peek()
    finally:
        gate.set()
    assert waits.until(lambda: not cache._warming)
    assert cache.peek()["value"] is False


def fake_ideas(cfg, path, *, stamp="view", value=None):
    value = cfg.get("develops_nw", False) if value is None else value
    build = {"schema": IDEAS.BUILD_SCHEMA, "saved_at": time.time(), "details": {}, "search": {},
             "list": {"schema": IDEAS.LIST_SCHEMA, "ideas": [], "value": value}}
    stamp = cfg.get(livecfg.STAMP) if stamp == "view" else stamp
    if stamp is not None:
        build["stamp"] = stamp
    path.write_text(json.dumps(build))


def ideas_value(cache):
    try:
        return json.loads(cache.get().body)["value"]
    except Loading:
        return "loading"


@pytest.mark.parametrize("stamp, restored", [("view", True), ("other", False), (None, False)])
def test_the_ideas_build_file_is_restored_only_with_the_same_stamp(env, stamp, restored):
    env.live()
    fake_ideas(env.cfg, IDEAS.dashboard_dir(env.cfg) / IDEAS.FILE, stamp=stamp, value="saved")
    cache = IDEAS.IdeasCache(env.cfg, builder=lambda cfg, path: threading.Event().wait(5))
    assert ideas_value(cache) == ("saved" if restored else "loading")


def test_the_ideas_view_is_never_old(env):
    live = env.live()
    cache = IDEAS.IdeasCache(env.cfg, builder=fake_ideas, clock=lambda: 0.0)
    assert waits.until(lambda: ideas_value(cache) is False)
    cache.builder = lambda cfg, path: (time.sleep(0.2), fake_ideas(cfg, path))
    env.write(develops_nw=True)
    live.check()
    cache.expire()
    seen = []
    assert waits.until(lambda: seen.append(ideas_value(cache)) or seen[-1] is True)
    assert False not in seen


def test_a_held_copy_of_an_old_stamp_is_not_handed_out(env):
    live = env.live()
    now = [0.0]
    cache = SnapshotCache(env.cfg, clock=lambda: now[0], builder=doc_of, wall=lambda: now[0])
    live.bind(cache)
    cache.get()
    now[0] = 3 * 3600.0                         # over the hold limit of two hours
    held = cache.held()
    assert held["held"] is True and held.stamp == env.cfg[livecfg.STAMP]
    env.write(develops_nw=True)
    live.check()
    assert cache.held() is None


def test_the_real_ideas_build_records_the_stamp_of_its_view(env):
    from nightwright.agentic.dashboard import ideas_build
    live = env.live()
    path = IDEAS.dashboard_dir(env.cfg) / IDEAS.FILE
    ideas_build.write(live.view(), path)
    assert json.loads(path.read_text())["stamp"] == env.cfg[livecfg.STAMP]


def test_names_looked_up_under_other_settings_are_not_reused(env, monkeypatch):
    from nightwright.agentic.dashboard import identity_doc as ID
    asked = []
    monkeypatch.setattr(ID, "_complete", lambda cfg, pending: asked.append(1)
                        or pending[0][0].update(name="n"))
    live = env.live()
    records = ID.Records()

    def look():
        identity = {}
        records.complete(env.cfg, [(identity, {"campaign": "c"})])
        assert waits.until(lambda: not records._busy)
        return identity

    look()
    assert look() == {"name": "n"} and len(asked) == 1
    env.write(develops_nw=True)
    live.check()
    assert look() == {} and len(asked) == 2


def test_check_never_raises_and_does_nothing_without_a_config_dir(env):
    bare = {}
    none = livecfg.LiveConfig(bare, log=env.lines.append)
    none.check()
    assert bare[livecfg.STAMP] and env.lines == []
    live = env.live()

    def boom(Q):
        raise RuntimeError("boom")

    live._reload = boom
    env.write(develops_nw=True)
    live.check()
    assert any("check failed: RuntimeError: boom" in line for line in env.lines)


def test_the_default_log_is_one_stderr_line_and_a_dead_stderr_is_harmless(env, capsys,
                                                                          monkeypatch):
    live = livecfg.LiveConfig(env.cfg)
    env.write(develops_nw=True)
    live.check()
    err = capsys.readouterr().err
    assert err.count("\n") == 1 and "config.yaml applied: " in err and "develops_nw" in err

    def dead(line):
        raise SystemExit(1)

    monkeypatch.setattr(livecfg, "warn", dead)
    env.write(develops_nw=False)
    live.check()
    assert env.cfg["develops_nw"] is False


def test_a_change_during_an_ideas_build_is_loading_not_old(env):
    live = env.live()
    cache = SnapshotCache(env.cfg, builder=doc_of)
    live.bind(cache)
    ideas = IDEAS.beside(env.cfg, cache)
    builds, second = [], threading.Event()

    def builder(view, path):
        builds.append(1)
        if len(builds) == 1:                    # the settings change while this one runs
            env.write(develops_nw=True)
            live.check()
        else:
            second.wait(waits.WAIT_S)
        fake_ideas(view, path)                  # from the view this build was given

    ideas.builder = builder
    try:
        assert ideas_value(ideas) == "loading"
        waits.join(ideas._thread)               # the first build has ended, with the old value
        assert env.cfg["develops_nw"] is True
        assert ideas_value(ideas) == "loading"  # it starts the second build
        assert ideas_value(ideas) == "loading"
    finally:
        second.set()
    assert waits.until(lambda: ideas_value(ideas) is True)
    assert len(builds) == 2


# ---- the server ----------------------------------------------------------------------------

def road_of(view):
    doc = {"schema": "t", "value": view.get("develops_nw", False)}
    return ROAD.Roadmap(doc, json.dumps(doc).encode(), f"road-{doc['value']}")


@pytest.fixture
def serve(env):
    made = []

    def start(**kw):
        live = env.live()
        srv = DS.make_server(env.cfg, "127.0.0.1:0", **kw)
        live.bind(srv.cache)
        srv.roadmap.builder = road_of
        srv.ideas.builder = fake_ideas
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()
        made.append(srv)
        return srv

    yield start
    for srv in made:
        srv.shutdown()
        srv.server_close()


def get(srv, path):
    conn = http.client.HTTPConnection(*srv.server_address[:2], timeout=waits.WAIT_S)
    try:
        conn.request("GET", path)
        r = conn.getresponse()
        return r.status, json.loads(r.read() or b"null")
    finally:
        conn.close()


READS = {"/api/snapshot": lambda d: d["health"]["develops_nw"],
         "/api/roadmap": lambda d: d["value"],
         "/api/ideas": lambda d: d["value"]}


def test_requests_show_a_change_and_never_the_old_settings(env, serve):
    srv = serve()
    for path, value in READS.items():
        assert waits.until(lambda: get(srv, path)[0] == 200)
        assert value(get(srv, path)[1]) is False
    env.write(develops_nw=True)                 # within `refresh_s`; no tick, no `check()`
    for path, value in READS.items():
        seen = []

        def new():
            status, doc = get(srv, path)
            if status == 200:
                seen.append(value(doc))
            return seen[-1:] == [True]

        assert waits.until(new)
        assert False not in seen, path


def test_a_load_error_reaches_the_snapshot_and_clears(env, serve):
    srv = serve()
    assert waits.until(lambda: get(srv, "/api/snapshot")[0] == 200)

    def config():
        status, doc = get(srv, "/api/snapshot")        # `Loading` right after a change
        return doc["health"]["config"] if status == 200 else {"load_error": "loading"}

    assert config() == {"load_error": None, "restart_required": []}
    env.raw("")
    assert waits.until(lambda: "is empty" in str(config()["load_error"]))
    env.write(develops_nw=False)
    assert waits.until(lambda: config()["load_error"] is None)


def test_an_open_stream_never_writes_an_old_document(env, serve):
    srv = serve()
    srv.heartbeat_s = 0.05
    assert waits.until(lambda: get(srv, "/api/snapshot")[0] == 200)
    conn = http.client.HTTPConnection(*srv.server_address[:2], timeout=waits.WAIT_S)
    conn.request("GET", "/api/stream")
    body = conn.getresponse()

    def event():
        while True:
            line = body.readline()
            assert line, "the stream ended"
            if line.startswith(b"data: "):
                return json.loads(line[6:])

    try:
        assert event()["health"]["develops_nw"] is False
        sub = srv.hub._subs[0]
        sub.offer(livecfg.stamped({"rev": "old", "marker": "old"}, "another stamp"))
        assert waits.until(lambda: sub.box is None and sub.rev is None)
        sub.offer(livecfg.stamped({"rev": "new", "marker": "new"}, env.cfg[livecfg.STAMP]))
        assert event()["marker"] == "new"
    finally:
        conn.close()


def test_a_hub_tick_applies_a_change(env):
    live = env.live()
    cache = SnapshotCache(env.cfg, builder=doc_of, refresh_s=0.02)
    live.bind(cache)
    hub = ST.Hub(cache, ST.SlotPool(1))
    sub = hub.subscribe()
    try:
        assert sub.take(waits.WAIT_S)["value"] is False
        env.write(develops_nw=True)
        assert sub.take(waits.WAIT_S)["value"] is True
    finally:
        hub.unsubscribe(sub)


# ---- values copied at construction ---------------------------------------------------------

def test_copied_values_follow_the_settings(env, serve):
    srv = serve()
    live = srv.cache.live
    sup = DS.TailnetSupervisor(env.cfg, 0, cache=srv.cache, hub=srv.hub, csrf=srv.csrf)
    watcher = Watcher(env.cfg)
    env.doc["agentic"]["dashboard"]["notify"]["interval_s"] = 77
    env.dash(refresh_s=11, max_stale_s=22, tail_poll_s=3, max_clients=2, tailnet_recheck_s=33)
    live.check()
    assert [c.refresh_s for c in (srv.cache, srv.roadmap, srv.ideas, srv.hub)] == [11] * 4
    assert srv.cache.max_stale_s == srv.roadmap.max_stale_s == 22
    assert (srv.tail_poll_s, srv.hub.pool.max_clients) == (3.0, 2)
    assert (sup.recheck_s, watcher.interval_s) == (33.0, 77)


def test_explicit_values_stay(env):
    live = env.live()
    cache = SnapshotCache(env.cfg, refresh_s=1, max_stale_s=2)
    live.bind(cache)
    road, ideas = ROAD.beside(env.cfg, cache), IDEAS.beside(env.cfg, cache)
    pool = ST.SlotPool(3)
    hub = ST.Hub(cache, pool, refresh_s=4)
    sup = DS.TailnetSupervisor(env.cfg, 0, cache=cache, hub=hub, csrf=None, recheck_s=5)
    env.dash(refresh_s=11, max_stale_s=22, max_clients=9, tailnet_recheck_s=33)
    live.check()
    assert (cache.refresh_s, road.refresh_s, ideas.refresh_s, hub.refresh_s) == (1, 1, 1, 4)
    assert (cache.max_stale_s, road.max_stale_s, pool.max_clients, sup.recheck_s) == (2, 2, 3, 5)


PEER = "100.64.0.9"


def tailscale(on_whois=lambda: None):
    def run(argv):
        if argv[0] == "status":
            return json.dumps({"Self": {"UserID": 1, "DNSName": "box.ts.net."},
                               "User": {"1": {"LoginName": "me@x"}}})
        on_whois()
        return json.dumps({"Node": {"Name": "phone"},
                           "UserProfile": {"LoginName": "pal@x"}})
    return run


def test_a_removed_login_is_refused_at_its_next_request(env, serve, monkeypatch):
    monkeypatch.setattr(A, "Gate", functools.partial(A.Gate, run=tailscale()))
    env.dash(allowed_logins=["pal@x"])
    env.cfg = load_config()
    srv = serve(mode="whois", peer=lambda address: PEER)
    https = HttpsSupervisor(env.cfg, 0, cache=srv.cache, hub=srv.hub, csrf=srv.csrf)._new_gate()
    assert waits.until(lambda: get(srv, "/api/snapshot")[0] == 200)
    assert https.check(PEER).allowed
    env.dash(allowed_logins=["other@x"])
    assert get(srv, "/api/snapshot")[0] == 403
    assert not https.check(PEER).allowed


def test_a_lookup_running_during_the_change_is_not_kept(env):
    logins = ["pal@x"]
    calls = []

    def change():
        calls.append(1)
        logins[:] = ["other@x"]

    gate = A.Gate(run=tailscale(change), allowed_logins=lambda: list(logins))
    gate.check(PEER)
    assert not gate.check(PEER).allowed and len(calls) == 2


def test_nw_serve_wires_its_listeners_to_the_settings(env, monkeypatch):
    """The `auto` bind with push on: the CLI's own pool, tailnet and HTTPS supervisors."""
    from nightwright.agentic import cli_worker as CW
    from nightwright.agentic.dashboard import https as HS
    made = {}

    def recording(name, cls):
        class Recording(cls):
            def __init__(self, *a, **kw):
                super().__init__(*a, **kw)
                made[name] = self
        return Recording

    class Stop(Exception):
        pass

    def stop_at_record(cfg, srv, **kw):         # everything is built by now; nothing serves
        made["server"] = srv
        raise Stop

    monkeypatch.setattr(DS, "TailnetSupervisor", recording("tailnet", DS.TailnetSupervisor))
    monkeypatch.setattr(HS, "HttpsSupervisor", recording("https", HS.HttpsSupervisor))
    monkeypatch.setattr(DS, "write_server_json", stop_at_record)
    monkeypatch.setattr(SnapshotCache, "warm", lambda self, after=None: None)
    env.dash(push={"enabled": True, "https_port": 0})
    env.cfg = load_config()
    handlers = {sig: signal.getsignal(sig) for sig in (signal.SIGTERM, signal.SIGINT)}
    try:
        with pytest.raises(Stop):
            CW._serve_dashboard(env.cfg, "auto:0", None, None, no_code_watch=True)
    finally:
        for sig, handler in handlers.items():
            signal.signal(sig, handler)
    env.dash(max_clients=2, tailnet_recheck_s=33)
    made["server"].cache.live.check()
    assert made["server"].hub.pool.max_clients == 2
    assert (made["tailnet"].recheck_s, made["https"].recheck_s) == (33.0, 33.0)


# ---- settings that need a restart ----------------------------------------------------------

@pytest.mark.parametrize("name, changed, back", [
    ("push.enabled", {"push": {"enabled": True}}, {"push": {"enabled": False}}),
    ("code_check_s", {"code_check_s": 99}, {"code_check_s": 10}),
    ("bind", {"bind": "127.0.0.1:1234"}, {"bind": "tailscale:8791"}),
])
def test_a_restart_setting_is_listed_until_set_back(env, name, changed, back):
    live = env.live()
    env.dash(**changed)
    live.check()
    got = restarts(env.cfg)
    assert list(got) == [name]
    if name == "bind":
        assert "nw dashboard install --bind" in got[name]
    else:
        assert "systemctl --user restart nw-dashboard" in got[name]
    env.dash(**back)
    live.check()
    assert restarts(env.cfg) == {}


def test_the_https_port_is_listed_only_with_push_on(env):
    env.dash(push={"enabled": True})
    env.cfg = load_config()
    live = env.live()
    env.dash(push={"enabled": True, "https_port": 9000})
    live.check()
    assert list(restarts(env.cfg)) == ["push.https_port"]
    env.dash(push={"enabled": True})
    live.check()
    assert restarts(env.cfg) == {}
    env.dash(push={"enabled": False, "https_port": 9000})
    live.check()
    assert list(restarts(env.cfg)) == ["push.enabled"]


# ---- `nw dashboard status` -----------------------------------------------------------------

CONF = {"load_error": {"message": "ValueError: nope", "since": "x"},
        "restart_required": [{"key": "agentic.dashboard.bind", "how": "reinstall"}]}


@pytest.fixture
def no_unit(monkeypatch, tmp_path):
    monkeypatch.setattr(LC, "unit_path", lambda name: tmp_path / "none.service")
    monkeypatch.setattr(LC, "systemctl_show", lambda *a, **kw: None)
    monkeypatch.setattr(LC, "linger_enabled", lambda *a, **kw: None)


def record(env, **kw):
    rec = LC.build_record(None, code_watch=False, code_sha=None, bind="auto",
                          listeners=[{"name": "local", "state": "listening"}], **kw)
    LC.write_server_record(env.cfg, rec)
    return rec


def test_status_reports_a_live_servers_config(env, no_unit):
    from nightwright.cli import cli
    record(env, config=CONF)
    result = CliRunner().invoke(cli, ["dashboard", "status", "--json"])
    doc = json.loads(result.output)
    assert result.exit_code == 1
    assert any("config.yaml does not load: ValueError: nope" in p for p in doc["problems"])
    assert "restart needed: agentic.dashboard.bind: reinstall" in doc["warnings"]


@pytest.mark.parametrize("make", [
    lambda env: record(env),                                            # no key
    lambda env: LC.write_server_record(env.cfg, {**record(env, config=CONF),
                                                 "pid": 2**22 + 1, "ticks": 1}),
])
def test_status_says_nothing_without_a_live_record_of_it(env, no_unit, make):
    make(env)
    got = LC.status(env.cfg, query_unit=False)
    assert got["problems"] == []
    assert not any("restart needed" in w for w in got["warnings"])


def test_nw_serve_applies_edits_and_records_them(env):
    """The CLI's wiring: the first record carries `config`, and the serve loop rewrites it."""
    proc = subprocess.Popen([sys.executable, "-m", "nightwright.cli", "serve", "--dashboard",
                             "--bind", "127.0.0.1:0", "--no-code-watch"],
                            stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True)

    def config():
        assert proc.poll() is None, proc.stderr.read()
        return (LC.read_server_record(env.cfg) or {}).get("config")

    try:
        assert waits.until(lambda: config() == {"load_error": None, "restart_required": []})
        env.raw("")                             # no request: the serve loop's tick finds it
        assert waits.until(lambda: "is empty" in str((config() or {}).get("load_error")))
    finally:
        proc.send_signal(signal.SIGTERM)
        proc.communicate(timeout=waits.WAIT_S)


@pytest.mark.skipif(shutil.which("node") is None, reason="needs node")
def test_the_health_line_of_the_other_pages_says_so_too():
    app = Path(__file__).resolve().parents[1] / "src/nightwright/agentic/dashboard/static/app.js"
    held = {"lease": {"held": True}}
    config = {"load_error": CONF["load_error"], "restart_required": CONF["restart_required"]}
    snaps = [{"health": {"runner": held, "config": config}},
             {"health": {"runner": {"lease": {}}, "config": config}},
             {"health": {"runner": held}}]
    script = (f"var a = require({json.dumps(str(app))});"
              f"console.log(JSON.stringify({json.dumps(snaps)}.map(function (s) "
              "{ return a.assess(s, 'ok').reason; })))")
    out = subprocess.run(["node", "-e", script], capture_output=True, text=True, check=True)
    assert json.loads(out.stdout) == ["settings not loaded, restart needed",
                                      "runner down, settings not loaded, restart needed",
                                      "all good"]


def test_the_runner_and_the_dashboard_share_one_load(env):
    key = Q._stat_key(env.path)
    assert Q.load_user_config(env.path, load_config, [], key)["timezone"]
    assert Q.load_user_config(env.path, load_config, [], (0, 0)) is None
    assert store.list_campaigns(env.cfg) == []
