"""SPEC-0705: a restarted server serves the last good documents at once, marked as old, while its
first build runs."""
import http.client
import json
import os
import stat
import threading

import pytest

from fixtures.dashboard_data import seed
from nightwright.agentic.dashboard import lastdoc as LD
from nightwright.agentic.dashboard import roadmap as ROAD
from nightwright.agentic.dashboard import server as DS
from nightwright.agentic.dashboard import snapshot as SN
from test_dashboard_serve_cli import dash, start, stop, wait_loaded, wait_server
from waits import until

pytestmark = pytest.mark.fast


@pytest.fixture
def fx(tmp_path):
    return seed(tmp_path)


class Clock:
    def __init__(self, t=1_000_000.0):
        self.t = t

    def __call__(self):
        return self.t


def last(cfg, **kw):
    return LD.LastDoc(cfg, "snapshot", SN.SCHEMA, **kw)


DOC = {"schema": SN.SCHEMA, "rev": "abc", "generated_at": "2026-12-26T10:00:00+00:00"}


def test_a_saved_document_comes_back_marked_and_private(fx):
    cfg = fx["cfg"]
    old = os.umask(0)
    try:
        assert last(cfg).save(DOC, "abc")
    finally:
        os.umask(old)
    path = dash(fx) / "last-snapshot.json"
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [p.name for p in dash(fx).iterdir()] == [path.name]          # no temporary file left
    got = last(cfg).load()
    assert got.pop("saved_at") > 0
    assert got == {**DOC, "rev": "last-abc", "restored": True}


def _edit(**changes):
    def change(path):
        path.write_text(json.dumps({**json.loads(path.read_text()), **changes}))
    return change


@pytest.mark.parametrize("damage", [
    lambda p: p.unlink(), lambda p: p.write_bytes(b"\xff{"), lambda p: p.write_text("[]"),
    lambda p: p.write_text(p.read_text()[:40]), _edit(schema="nw.dashboard.last.v0"),
    _edit(doc_schema="nw.dashboard.v0"), _edit(doc={**DOC, "schema": "nw.dashboard.v0"}),
    _edit(doc=None), _edit(rev=None), _edit(saved_at="now")],
    ids=["missing", "binary", "not-an-object", "cut", "file-schema", "doc-schema", "inner-schema",
         "no-doc", "no-rev", "no-time"])
def test_a_file_that_cannot_be_used_is_ignored(fx, damage):
    assert last(fx["cfg"]).save(DOC, "abc")
    damage(dash(fx) / "last-snapshot.json")
    assert last(fx["cfg"]).load() is None


def test_a_document_over_a_day_old_or_from_the_future_is_ignored(fx):
    wall = Clock()
    doc = last(fx["cfg"], wall=wall)
    assert doc.save(DOC, "abc")
    wall.t += LD.MAX_AGE_S
    assert doc.load() is not None
    wall.t += 1
    assert doc.load() is None
    wall.t -= LD.MAX_AGE_S + 2
    assert doc.load() is None


def test_saves_are_spaced_and_a_failed_one_is_silent(fx, monkeypatch):
    clock = Clock()
    doc = last(fx["cfg"], clock=clock)
    assert doc.save(DOC, "a") and not doc.save(DOC, "b")
    assert doc.save(DOC, "c", force=True)
    clock.t += LD.SAVE_EVERY_S
    assert doc.save(DOC, "d") and doc.load()["rev"] == "last-d"
    monkeypatch.setattr(LD.os, "replace", lambda *a: (_ for _ in ()).throw(OSError("full")))
    assert not doc.save(DOC, "e", force=True)
    assert [p.name for p in dash(fx).iterdir()] == ["last-snapshot.json"]


def _get(port, path, etag=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
    c.request("GET", path, headers={"If-None-Match": etag} if etag else {})
    r = c.getresponse()
    body = r.read()
    c.close()
    return r.status, r.getheader("ETag"), json.loads(body) if body else None


def _serve(cfg):
    srv = DS.make_server(cfg, "127.0.0.1:0")
    threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
    return srv, srv.server_address[1]


def test_a_second_server_serves_the_first_ones_documents_until_its_own_are_built(fx):
    cfg = fx["cfg"]
    srv, port = _serve(cfg)
    srv.cache.warm()
    assert until(lambda: srv.roadmap.builds == 1 and not srv.roadmap._warming)
    built = {path: _get(port, path) for path in ("/api/snapshot", "/api/roadmap")}
    srv.shutdown()
    srv.server_close()
    assert all("restored" not in body for _, _, body in built.values())

    srv, port = _serve(cfg)
    release = threading.Event()

    def blocked(build):
        return lambda cfg: release.wait(60) and build(cfg)
    srv.cache.builder, srv.roadmap.builder = blocked(SN.build), blocked(ROAD.build)
    srv.cache.warm()
    try:
        for path, (_, tag, body) in built.items():
            status, old_tag, old = _get(port, path)
            assert status == 200 and old["restored"] is True and old["saved_at"] > 0
            assert old_tag != tag and old_tag.startswith('"last-')      # never the live document's
            assert old["schema"] == body["schema"]
            assert _get(port, path, old_tag)[0] == 304
        sub = srv.hub.subscribe()
        assert sub.take(5)["restored"] is True                          # the stream too
        release.set()
        assert "restored" not in sub.take(60)
        srv.hub.unsubscribe(sub)
        assert until(lambda: "restored" not in _get(port, "/api/roadmap")[2])
        assert "restored" not in _get(port, "/api/snapshot")[2]
    finally:
        release.set()
        srv.shutdown()
        srv.server_close()


def test_a_failed_first_build_is_an_error_not_the_old_document(fx, capsys):
    cfg = fx["cfg"]
    assert last(cfg).save(DOC, "abc")
    cache = SN.serving_cache(cfg)

    def boom(cfg):
        raise ValueError("no snapshot")
    cache.builder = boom
    cache.warm()
    assert until(lambda: not cache._warming)
    with pytest.raises(ValueError, match="no snapshot"):
        cache.peek()


def test_only_the_servers_cache_writes(fx):
    SN.SnapshotCache(fx["cfg"]).get()
    SN.build(fx["cfg"])
    assert not (fx["data"] / "agentic" / "dashboard").exists()


@pytest.mark.integration
def test_a_restarted_process_answers_its_first_request(fx):
    for turn in range(2):
        proc = start(fx, "--bind", "127.0.0.1:0")
        try:
            port = wait_server(fx, proc)["port"]
            if turn:
                assert _get(port, "/api/snapshot")[0] == 200            # never "loading"
            wait_loaded(port)
        finally:
            stop(proc)
        assert (dash(fx) / "last-snapshot.json").is_file()
