"""SPEC-0612: `GET /api/roadmap` on the real server, against `nw queue graph --json` and the
seeded roadmap fixture."""
import hashlib
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from fixtures.dashboard_data import roadmap_cid, seed_roadmap
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.cli import cli
from test_dashboard_server import Srv

pytestmark = pytest.mark.fast


@pytest.fixture
def s(tmp_path):
    srv = Srv(seed_roadmap(tmp_path))
    yield srv
    srv.close()


def get(s, project=None, headers=None):
    path = "/api/roadmap" + (f"?project={project}" if project else "")
    return s.req(path=path, headers=headers)


def cli_json(s, monkeypatch, project=None):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: s.cfg)
    args = ["queue", "graph", "--json"] + (["--project", project] if project else [])
    r = CliRunner().invoke(cli, args)
    assert r.exit_code == 0, r.output
    return json.loads(r.output)


@pytest.mark.parametrize("project", [None, "Meta-Tools", "other"])
def test_the_endpoint_is_the_cli_document(s, monkeypatch, project):
    st, h, body = get(s, project)
    assert st == 200 and h["content-type"] == "application/json" and h["etag"]
    doc = json.loads(body)
    assert doc == cli_json(s, monkeypatch, project)
    assert doc["projects"] == ["Meta-Tools", "other"] and doc["nodes"] and doc["edges"]


def test_the_fixture_has_what_the_view_shows(s):
    doc = json.loads(get(s)[2])
    nodes = {n["id"]: n for n in doc["nodes"]}
    assert doc["cycles"] == [["SPEC-0936", "SPEC-0937"]]
    assert nodes["SPEC-0933"]["depth"] == 2 and nodes["SPEC-0940"]["ready"] is True
    assert nodes["SPEC-0930"]["stub"] and nodes["SPEC-0939"]["stub"]
    ext = json.loads(get(s, "Meta-Tools")[2])
    node = next(n for n in ext["nodes"] if n["id"] == "SPEC-0935")
    assert node["stub"] and node["external"] and node["state"] == "IMPLEMENTING"


def test_unknown_project_is_empty_and_makes_no_entry(s, monkeypatch):
    st, _, body = get(s, "nope")
    assert st == 200 and json.loads(body) == cli_json(s, monkeypatch, "nope")
    assert json.loads(body)["nodes"] == []
    assert s.srv.roadmap.filters == {None}
    get(s, "other")
    assert s.srv.roadmap.filters == {None, "other"}


def test_a_project_that_left_the_graph_loses_its_entry(s):
    get(s, "other")
    for n in (935, 938):
        state = S.read_state(s.cfg, roadmap_cid(n))
        S.write_state(s.cfg, state["id"], {**state, "state": "ABANDONED"})
    s.srv.cache.expire()                        # expires the roadmap beside it
    s.clock.t += s.cache.max_stale_s
    assert json.loads(get(s)[2])["projects"] == ["Meta-Tools"]
    assert s.srv.roadmap.filters == {None}


def test_refusals(s):
    assert s.req(path="/api/roadmap", headers={"Host": "evil.example"}, host=False)[0] == 403
    assert s.req(path="/api/roadmap", headers={"Origin": "http://evil.example"})[0] == 403
    for method in ("POST", "PUT", "DELETE", "HEAD", "OPTIONS"):
        assert s.req(method, "/api/roadmap")[0] == 405, method


def test_refused_without_an_identity(s, monkeypatch):
    monkeypatch.setattr("nightwright.agentic.dashboard.server._Handler.identity",
                        lambda self, **kw: None)
    st, _, body = get(s)
    assert st == 403 and json.loads(body)["reason"] == "identity"
    assert s.srv.roadmap.filters == set()


def test_304_and_one_build_until_a_campaign_changes(s):
    builds = []
    real = s.srv.roadmap.builder
    s.srv.roadmap.builder = lambda cfg, project=None: builds.append(project) or real(cfg, project)
    _, h, body = get(s)
    st, h2, b2 = get(s, headers={"If-None-Match": h["etag"]})
    assert (st, b2, h2["etag"]) == (304, b"", h["etag"])
    assert get(s)[2] == body and builds == [None]
    state = S.read_state(s.cfg, roadmap_cid(932))
    S.write_state(s.cfg, state["id"], {**state, "state": "IMPLEMENTING"})
    s.cache.expire()                            # as a dashboard write does
    st, h3, _ = get(s, headers={"If-None-Match": h["etag"]})
    assert st == 200 and h3["etag"] != h["etag"] and builds == [None, None]


def test_a_failing_builder_is_a_503(s, monkeypatch):
    def boom(*a, **k):
        raise ValueError("no graph")
    monkeypatch.setattr(Q, "graph_view", boom)
    st, _, body = get(s)
    assert st == 503 and json.loads(body) == {"error": "ValueError: no graph"}


def test_serving_writes_nothing(s):
    root = Path(s.cfg["data_dir"]).parent

    def tree():
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""
                for p in root.rglob("*")}
    before = tree()
    for project in (None, "other", "nope"):
        assert get(s, project)[0] == 200
    assert tree() == before
