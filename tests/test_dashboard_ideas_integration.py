"""SPEC-0715: the ideas documents (list, detail, search), their cache and their routes."""
import gzip
import http.client
import json
import os
import pickle
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace
from zoneinfo import ZoneInfo

import pytest
import waits

from nightwright import idea_desk as D
from nightwright import ideas_board as B
from nightwright import org as ORG
from nightwright import report as R
from nightwright.agentic import store
from nightwright.agentic.dashboard import ideas as I
from nightwright.agentic.dashboard import ideas_build as IB
from nightwright.agentic.dashboard import server as DS
from nightwright.agentic.dashboard import snapshot as SNAP

pytestmark = pytest.mark.integration

SUMMARY = ('<script>alert("x")</script> <b>bold</b> [[https://example.org/][a link]] '
           "needle & more")
ROW_KEYS = {"id", "title", "project", "epic", "state", "kind", "tags", "priority", "bucket",
            "spec", "rollup", "open_questions", "clock_open", "created", "updated", "after",
            "runs"}


def _idea(state, iid, title, *, project="Meta-Tools", props="", body="", day=1):
    project_line = f"  :PROJECT: {project}\n" if project else ""
    ident = f"  :ID: {iid}\n" if iid else ""
    return (f"* {state} {title}\n  :PROPERTIES:\n{ident}{project_line}{props}"
            f"  :CREATED: [2026-11-0{day} 10:00]\n  :UPDATED: [2026-11-0{day} 11:00]\n"
            f"  :END:\n{body}")


def _spec(directory, name, sid, status, extra=""):
    directory.mkdir(parents=True, exist_ok=True)
    (directory / name).write_text(
        f'---\nid: {sid}\ntitle: "title of {sid}"\nstatus: {status}\nowner: b\n'
        f"created: 2026-11-20\nupdated: 2026-11-21\n{extra}---\n\n## Context\n\nx\n")


def _cfg(tmp_path):
    org, specs, data = tmp_path / "org", tmp_path / "specs", tmp_path / "data"
    for d in (org, specs, data):
        d.mkdir()
    cfg = {
        "org_files": [str(org)],
        "org_todo_keywords": ["TODO", "|", "DONE"],
        "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "EXPORTED",
                              "SHIPPED", "DROPPED", "RESEARCHED"],
        "org_question_keywords": ["OPEN", "|", "RESOLVED"],
        "timezone": "America/New_York",
        "_tz": ZoneInfo("America/New_York"),
        "data_dir": str(data),
        "org_capture_file": str(org / "inbox.org"),
        "org_ideas_file": str(org / "ideas.org"),
        "specs_dir": str(specs),
        "config_dir": str(tmp_path / "config"),
    }
    _spec(specs, "0001-epic.md", "SPEC-0001", "accepted", "kind: epic\n")
    _spec(specs, "0002-child.md", "SPEC-0002", "done", "parent: SPEC-0001\n")
    _spec(specs, "0003-other.md", "SPEC-0003", "accepted", "kind: epic\n")
    _spec(specs, "0004-two.md", "SPEC-0004", "in-progress",
          "parent: SPEC-0001\ndepends_on: [SPEC-0002]\n")
    _spec(data / "outbox" / "jerome", "JEROME-0001-x.md", "JEROME-0001", "accepted")
    log = "".join(f"*** [2026-11-05 Thu 10:{n:02d}]\nentry {n} {'long ' * 40}\n"
                  for n in range(59, -1, -1))
    body = (f"** Summary\n{SUMMARY}\n** Open questions\n*** OPEN [#A] why needle?\n"
            f"because of this\n*** RESOLVED how?\n** Log\n{log}")
    (org / "ideas.org").write_text(
        "#+TODO: IDEA INCUBATE SPECCED | PROMOTED EXPORTED SHIPPED DROPPED RESEARCHED\n\n"
        + _idea("SPECCED", "IDEA-001", "the epic", props="  :SPEC: SPEC-0001\n", body=body)
        + _idea("PROMOTED", "IDEA-002", "the child", props="  :SPEC: SPEC-0002\n", day=2)
        + _idea("IDEA", "IDEA-003", "a loose needle", props="  :AFTER: IDEA-002\n", day=3)
        + _idea("EXPORTED", "IDEA-004", "handed over", project="jerome",
                props="  :SPEC: JEROME-0001\n  :AFTER: IDEA-003\n", day=4)
        + _idea("DROPPED", "IDEA-005", "a dead one", project="jerome",
                props="  :AFTER: none\n", day=5)
        + _idea("SPECCED", "IDEA-006", "two epics",
                props="  :SPEC: SPEC-0004\n  :EPIC: SPEC-0003\n", day=6)
        + _idea("IDEA", "IDEA-007", "no epic", project="", props="  :EPIC: none\n", day=7)
        + _idea("IDEA", "", "nobody can address this needle", day=8))
    run = store.campaigns_dir(cfg) / "IDEA-001-20261105-aaaa"
    run.mkdir(parents=True)
    (run / "state.json").write_text(json.dumps({
        "id": run.name, "state": "MERGED", "idea": {"id": "IDEA-001"}, "project": "Meta-Tools",
        "created_at": "2026-11-05T10:00:00Z", "updated_at": "2026-11-05T12:00:00Z"}))
    return cfg


class Clock:
    def __init__(self):
        self.t = 1000.0

    def __call__(self):
        return self.t


def _cache(cfg, **kw):
    kw.setdefault("builder", IB.write)
    kw.setdefault("refresh_s", 5)
    return I.IdeasCache(cfg, **kw)


def _join_build(cache):
    """Wait for the cache's running build, if any; fail when it outlives the bound."""
    thread = cache._thread
    if thread is not None:
        waits.join(thread)


def _built(cfg):
    doc = IB.build(cfg)
    return doc, {row["id"]: row for row in doc["list"]["ideas"]}


# --- documents --------------------------------------------------------------------------------

def test_terminal_and_detail_agree_for_every_bucket(tmp_path):
    cfg = _cfg(tmp_path)
    doc, rows = _built(cfg)
    board = B.load_board(cfg)
    assert {i.bucket for i in board.items} == set(B.BUCKET_ORDER)
    for iid, got in doc["details"].items():
        item = board.by_id[iid]
        term = D.load_detail(cfg, item.task)
        assert (got["title"], got["state"], got["bucket"]) == (
            term.heading, term.state, item.bucket)
        assert got["summary"] == (term.summary or "none")
        assert got["log"] == term.log
        assert got["next"] == (term.next_hint or "none")
        assert (got["clocked_hours"], got["clock_open"]) == (term.clocked_hours, term.clock_open)
        for key, shown in (("open_questions", term.open_questions),
                           ("resolved_questions", term.resolved_questions)):
            assert [(f"[#{q['priority']}] " if q["priority"] != "none" else "") + q["text"]
                    for q in got[key]] == shown
        if item.link is None:
            assert got["spec"] == item.spec_text
        else:
            assert (got["spec"]["id"], got["spec"]["status"]) == (item.link.id, item.link.status)
            assert got["spec"]["title"] == f"title of {item.link.id}"
        assert [r["id"] for r in got["runs"]] == [r.id for r in board.campaigns_for(iid)]
    assert doc["details"]["IDEA-001"]["runs"] == [
        {"id": "IDEA-001-20261105-aaaa", "state": "MERGED", "day": "2026-11-05"}]
    assert doc["details"]["IDEA-001"]["open_questions"][0]["rationale"] == "because of this"
    assert doc["details"]["IDEA-001"]["spec"]["outbound"] is False
    assert doc["details"]["IDEA-004"]["spec"]["outbound"] is True


def test_list_has_one_row_per_idea_with_counts_and_no_body(tmp_path):
    cfg = _cfg(tmp_path)
    doc, rows = _built(cfg)
    listing = doc["list"]
    assert sorted(rows) == [f"IDEA-00{n}" for n in range(1, 8)]
    assert listing["unaddressable"] == 1
    for row in rows.values():
        assert set(row) == ROW_KEYS and "" not in row.values()
        assert len(json.dumps(row)) < 1024
    assert rows["IDEA-007"]["project"] == "(no project)"
    assert rows["IDEA-007"]["spec"] == "no spec yet"
    assert rows["IDEA-001"]["open_questions"] == 1
    board = B.load_board(cfg)
    projects = {p["key"]: p for p in listing["projects"]}
    assert set(projects) == {"all", "jerome", "Meta-Tools", "none"}
    assert projects["all"]["sentinel"] and not projects["jerome"]["sentinel"]
    total = board.scoreboard[-1]
    assert (projects["all"]["open"], projects["all"]["new_recent"]) == (
        board.rail[0].open, total.new_recent)
    assert [(a["kind"], a["text"]) for a in listing["activity"]] == [
        (a.kind, a.text) for a in board.activity]
    text = json.dumps(listing)
    assert "alert" not in text and "entry 59" not in text and "why needle" not in text


def test_epic_and_prerequisites_are_the_resolvers(tmp_path):
    cfg = _cfg(tmp_path)
    doc, rows = _built(cfg)
    assert rows["IDEA-002"]["epic"] == "SPEC-0001"      # `parent`, no `:EPIC:`
    assert rows["IDEA-006"]["epic"] == "conflict"
    assert rows["IDEA-007"]["epic"] == "none"
    assert rows["IDEA-003"]["epic"] == "not recorded"

    details = doc["details"]
    assert details["IDEA-003"]["prerequisites"] == [
        {"ref": "IDEA-002", "ref_kind": "idea", "project": "Meta-Tools", "met": True}]
    assert rows["IDEA-003"]["after"] == ["IDEA-002"]
    assert details["IDEA-005"]["prerequisites"] == "none"
    assert details["IDEA-007"]["prerequisites"] == "not recorded"
    assert sorted((w["id"], w["ref"]) for w in details["IDEA-002"]["waited_on_by"]) == [
        ("IDEA-003", "IDEA-002"), ("IDEA-006", "SPEC-0002")]
    assert details["IDEA-003"]["waited_on_by"] == [
        {"id": "IDEA-004", "title": "handed over", "ref": "IDEA-003"}]
    assert details["IDEA-007"]["waited_on_by"] == []


@pytest.mark.parametrize("query", ["needle", "needle why", "entry", "nothing-here", "  ", "a"])
def test_search_is_nw_idea_search(tmp_path, query):
    cfg = _cfg(tmp_path)
    view = I.View(IB.build(cfg), error=None, restored=False)
    got = json.loads(view.search(query, 50)[1])
    want = [(t.properties["ID"], score, snippet)
            for t, score, snippet in R.search_idea_tasks(cfg, query, limit=0)
            if t.properties.get("ID")]
    assert [(h["id"], h["score"], h["snippet"]) for h in got["hits"]] == want
    assert got["total"] == len(want)
    assert len(json.loads(view.search(query, 1)[1])["hits"]) == min(1, len(want))


def test_an_idea_moved_during_the_build_is_found_again(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    real, moved = IB.idea_facts, []

    def facts(cfg_, task):
        if not moved:
            moved.append(1)
            path = Path(cfg["org_ideas_file"])
            path.write_text("# written during the build\n" + path.read_text())
        return real(cfg_, task)

    monkeypatch.setattr(IB, "idea_facts", facts)
    doc, _ = _built(cfg)
    assert moved and doc["details"]["IDEA-001"]["summary"] == SUMMARY


# --- cache --------------------------------------------------------------------------------------

class Builder:
    """Writes a minimal build file; `fail` makes the next builds raise."""

    def __init__(self, wall=lambda: 5000.0):
        self.calls, self.fail, self.wall = 0, None, wall

    def __call__(self, cfg, path):
        self.calls += 1
        if self.fail:
            raise RuntimeError(self.fail)
        Path(path).write_text(json.dumps({
            "schema": I.BUILD_SCHEMA, "saved_at": self.wall(), "built_at": "t",
            "list": {"schema": I.LIST_SCHEMA, "built_at": f"t{self.calls}", "ideas": []},
            "details": {}, "search": {}}))


def _get(cache):
    """A request, then wait for whatever build it started."""
    try:
        return cache.get()
    finally:
        _join_build(cache)


def test_cache_builds_on_a_change_no_sooner_than_the_spacing(tmp_path):
    cfg = _cfg(tmp_path)
    clock, builder, wm = Clock(), Builder(), [0]
    cache = _cache(cfg, clock=clock, builder=builder, watermark_fn=lambda c: wm[0])
    assert builder.calls == 0                               # no request, no build
    with pytest.raises(SNAP.Loading):
        _get(cache)
    assert _get(cache).prefix == "" and builder.calls == 1
    wm[0] = 1
    clock.t += 59
    _get(cache)
    assert builder.calls == 1                               # 60 s spacing
    clock.t += 1
    _get(cache)
    assert builder.calls == 2
    clock.t += 100
    _get(cache)
    assert builder.calls == 2                               # nothing moved
    clock.t += 200
    _get(cache)
    assert builder.calls == 3                               # 300 s age
    wm[0] = 2
    cache.expire()
    _get(cache)
    assert builder.calls == 4                               # expired: no spacing


def test_a_failed_build_keeps_the_document_and_changes_the_rev(tmp_path):
    cfg = _cfg(tmp_path)
    clock, builder, wm = Clock(), Builder(), [0]
    cache = _cache(cfg, clock=clock, builder=builder, watermark_fn=lambda c: wm[0])
    with pytest.raises(SNAP.Loading):
        _get(cache)
    old = _get(cache)
    wm[0], builder.fail = 1, "boom"
    clock.t += 60
    _get(cache)
    failed = cache.get()
    doc = json.loads(failed.body)
    assert doc["error"] == "boom" and failed.rev != old.rev and doc["built_at"] == "t1"
    builder.fail = None
    clock.t += 60
    _get(cache)
    assert json.loads(cache.get().body)["error"] == "none"


def test_failed_first_build_is_an_error_until_one_succeeds(tmp_path):
    cfg = _cfg(tmp_path)
    clock, builder = Clock(), Builder()
    builder.fail = "boom"
    cache = _cache(cfg, clock=clock, builder=builder)
    with pytest.raises(SNAP.Loading):
        _get(cache)
    for _ in range(2):
        with pytest.raises(I.BuildFailed, match="boom"):
            _get(cache)
    assert builder.calls == 1
    builder.fail = None
    clock.t += 60
    with pytest.raises(I.BuildFailed):
        _get(cache)
    assert _get(cache) and builder.calls == 2


def test_restart_serves_the_saved_file_marked_restored(tmp_path):
    cfg = _cfg(tmp_path)
    with pytest.raises(SNAP.Loading):
        _get(_cache(cfg, builder=Builder(), wall=lambda: 5000.0))
    builder = Builder()
    builder.fail = "boom"
    cache = _cache(cfg, builder=builder, wall=lambda: 5100.0)
    view = _get(cache)
    doc = json.loads(view.body)
    assert doc["restored"] is True and doc["saved_at"] == 5000.0
    assert view.rev.startswith("last-") and doc["rev"] == view.rev
    assert view.search("x", 5)[0].startswith("last-")
    assert builder.calls == 1
    assert json.loads(cache.get().body)["error"] == "boom"


@pytest.mark.parametrize("damage", ["old", "future", "schema", "garbage"])
def test_restart_ignores_an_unusable_file(tmp_path, damage):
    cfg = _cfg(tmp_path)
    with pytest.raises(SNAP.Loading):
        _get(_cache(cfg, builder=Builder()))
    path = Path(cfg["data_dir"]) / "agentic" / "dashboard" / I.FILE
    if damage == "schema":
        path.write_text(path.read_text().replace(I.BUILD_SCHEMA, "other"))
    elif damage == "garbage":
        path.write_text("{")
    wall = {"old": 5000.0 + 25 * 3600, "future": 4000.0}.get(damage, 5001.0)
    with pytest.raises(SNAP.Loading):
        _get(_cache(cfg, builder=Builder(), wall=lambda: wall))


def test_watermark_sees_org_specs_provenance_and_campaign_state(tmp_path):
    cfg = _cfg(tmp_path)
    seen = {I.watermark(cfg)}
    for path in (Path(cfg["org_ideas_file"]), Path(cfg["specs_dir"]) / "0001-epic.md",
                 Path(cfg["data_dir"]) / "outbox" / "jerome" / "PROVENANCE.md",
                 store.campaigns_dir(cfg) / "IDEA-001-20261105-aaaa" / "state.json"):
        with path.open("a") as f:
            f.write("\n")
        seen.add(I.watermark(cfg))
    assert len(seen) == 5


def test_a_real_spawn_build_and_its_failure(tmp_path):
    cfg = _cfg(tmp_path)
    path = tmp_path / "build.json"
    I.spawn_build(cfg, path)
    assert os.stat(path).st_mode & 0o777 == 0o600
    assert len(json.loads(path.read_text())["details"]) == 7
    with pytest.raises(RuntimeError, match="FileNotFoundError"):
        I.spawn_build(cfg, tmp_path / "missing" / "build.json")


# --- routes -------------------------------------------------------------------------------------

class Served:
    def __init__(self, cfg, **kw):
        self.clock = Clock()
        cache = SNAP.SnapshotCache(cfg)
        self.ideas = cache.ideas = _cache(cfg, clock=self.clock, **kw.pop("ideas", {}))
        self.srv = DS.make_server(cfg, "127.0.0.1:0", cache=cache, **kw)
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def request(self, path, method="GET", **headers):
        conn = http.client.HTTPConnection("127.0.0.1", self.srv.server_address[1], timeout=30)
        try:
            conn.request(method, path, headers=headers)
            res = conn.getresponse()
            return res.status, dict(res.getheaders()), res.read()
        finally:
            conn.close()

    def close(self):
        self.srv.shutdown()
        self.srv.server_close()


@pytest.fixture
def served(tmp_path):
    s = Served(_cfg(tmp_path))
    yield s
    s.close()


def test_routes_answer_from_memory(served, monkeypatch):
    status, headers, body = served.request("/api/ideas")
    assert status == 503 and json.loads(body)["loading"] and headers["Retry-After"] == "2"
    _join_build(served.ideas)

    def boom(*a, **kw):
        raise AssertionError("the server read org")

    monkeypatch.setattr(ORG, "load_tasks", boom)
    monkeypatch.setattr(R, "load_tasks", boom)
    status, headers, body = served.request("/api/ideas")
    doc = json.loads(body)
    assert status == 200 and doc["schema"] == I.LIST_SCHEMA and doc["error"] == "none"
    assert doc["restored"] is False and doc["saved_at"] == "none"
    assert headers["Content-Type"] == "application/json"
    assert headers["X-Content-Type-Options"] == "nosniff"
    assert headers["ETag"] == f'"{doc["rev"]}"' and headers["Vary"] == "Accept-Encoding"
    assert served.request("/api/ideas", **{"If-None-Match": headers["ETag"]})[0] == 304
    status, zipped, data = served.request("/api/ideas", **{"Accept-Encoding": "gzip, br"})
    assert zipped["Content-Encoding"] == "gzip" and gzip.decompress(data) == body

    for ident in ("IDEA-001", "IDEA-1", "IDEA-0001"):
        status, headers, body = served.request(f"/api/ideas/{ident}")
        detail = json.loads(body)
        assert status == 200 and detail["id"] == "IDEA-001" and detail["summary"] == SUMMARY
        assert headers["Content-Type"] == "application/json"
    assert detail["schema"] == I.DETAIL_SCHEMA
    assert served.request("/api/ideas/IDEA-001",
                          **{"If-None-Match": headers["ETag"]})[0] == 304

    status, _, body = served.request("/api/ideas/search?q=needle&limit=1")
    found = json.loads(body)
    assert status == 200 and found["schema"] == I.SEARCH_SCHEMA and len(found["hits"]) == 1
    assert found["total"] > 1 and found["query"] == "needle"
    assert json.loads(served.request("/api/ideas/search?q=")[2])["hits"] == []
    assert served.request("/api/ideas/search?q=" + "a" * 201)[0] == 400
    assert served.request("/api/ideas/search?q=a&limit=x")[0] == 400

    for path in ("/api/ideas/IDEA-999", "/api/ideas/nope", "/api/ideas/IDEA-", "/api/ideas/"):
        assert served.request(path)[0] == 404, path
    for path in ("/api/ideas", "/api/ideas/IDEA-001", "/api/ideas/search?q=a"):
        assert served.request(path, "POST")[0] == 405


def test_old_etag_gets_200_after_a_failed_build(tmp_path):
    builder, wm = Builder(), [0]
    s = Served(_cfg(tmp_path), ideas={"builder": builder, "watermark_fn": lambda c: wm[0]})
    try:
        s.request("/api/ideas")
        _join_build(s.ideas)
        etag = s.request("/api/ideas")[1]["ETag"]
        wm[0], builder.fail = 1, "boom"
        s.clock.t += 60
        s.request("/api/ideas")
        _join_build(s.ideas)
        status, _, body = s.request("/api/ideas", **{"If-None-Match": etag})
        assert status == 200 and json.loads(body)["error"] == "boom"
    finally:
        s.close()


def test_failed_first_build_answers_503_with_the_error(tmp_path):
    builder = Builder()
    builder.fail = "boom"
    s = Served(_cfg(tmp_path), ideas={"builder": builder})
    try:
        s.request("/api/ideas")
        _join_build(s.ideas)
        status, _, body = s.request("/api/ideas/IDEA-001")
        assert status == 503 and json.loads(body) == {"error": "boom"}
    finally:
        s.close()


def test_a_refused_identity_gets_403(tmp_path):
    verdict = SimpleNamespace(allowed=False, reason="not_allowed", login="x", node="n",
                              node_ip="100.0.0.1")
    gate = SimpleNamespace(check=lambda peer: verdict, magic_name=lambda: None)
    builder = Builder()
    s = Served(_cfg(tmp_path), mode="whois", gate=gate, ideas={"builder": builder})
    try:
        for path in ("/api/ideas", "/api/ideas/IDEA-001", "/api/ideas/search?q=a"):
            assert s.request(path)[0] == 403
        assert builder.calls == 0
    finally:
        s.close()


def test_a_dashboard_write_expires_the_ideas_cache(tmp_path):
    cache = SNAP.SnapshotCache(_cfg(tmp_path))
    ideas = I.beside(cache.cfg, cache)
    assert I.beside(cache.cfg, cache) is ideas
    cache.expire()
    assert ideas._expired


# --- imports ------------------------------------------------------------------------------------

def _modules_after(code, *args):
    out = subprocess.run([sys.executable, "-c", code + "\nimport sys; print(chr(10).join("
                          "sys.modules))", *args], capture_output=True, text=True, check=True,
                         timeout=120).stdout
    return set(out.split())


def test_ideas_modules_import_neither_textual_nor_the_tui():
    got = _modules_after(
        "import nightwright.ideas_board, nightwright.ideas_queue, nightwright.idea_desk\n"
        "import nightwright.agentic.dashboard.ideas, nightwright.agentic.dashboard.ideas_build\n"
        "import nightwright.agentic.dashboard.server")
    assert not {m for m in got if m.split(".")[0] == "textual" or m.startswith("nightwright.tui")}
    tui = Path(B.__file__).parent / "tui"
    assert not (tui / "ideas_board.py").exists() and not (tui / "ideas_queue.py").exists()


def test_snapshot_and_roadmap_builds_import_no_ideas_module(tmp_path):
    blob = tmp_path / "cfg.pickle"
    blob.write_bytes(pickle.dumps(_cfg(tmp_path)))
    got = _modules_after(
        "import pickle, sys\n"
        "from nightwright.agentic.dashboard import roadmap, snapshot\n"
        "cfg = pickle.loads(open(sys.argv[1], 'rb').read())\n"
        "snapshot.build(cfg); roadmap.build(cfg)", str(blob))
    ideas = {"nightwright.ideas_board", "nightwright.ideas_queue", "nightwright.idea_desk",
             "nightwright.agentic.dashboard.ideas", "nightwright.agentic.dashboard.ideas_build"}
    assert not got & ideas
