"""SPEC-0635: `GET /api/roadmap` on the real server, against `nw queue roadmap --json` and the
seeded roadmap fixture."""
import hashlib
import json
from pathlib import Path

import pytest
from click.testing import CliRunner

from fixtures.dashboard_data import roadmap_cid, seed_roadmap
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import roadmap as ROAD
from nightwright.cli import cli
from test_dashboard_server import Srv

pytestmark = pytest.mark.fast


@pytest.fixture
def s(tmp_path):
    srv = Srv(seed_roadmap(tmp_path))
    yield srv
    srv.close()


def get(s, query="", headers=None):
    return s.req(path="/api/roadmap" + query, headers=headers)


def all_rows(doc):
    todo = [r for section in doc["sections"] for r in section["rows"]]
    for row in todo:
        todo += row["children"]
    return todo


def rows(doc):
    return {r["id"]: r for r in all_rows(doc)}


@pytest.mark.parametrize("query", ["", "?project=Meta-Tools", "?project=nope"])
def test_the_endpoint_is_the_cli_document(s, monkeypatch, query):
    st, h, body = get(s, query)
    assert st == 200 and h["content-type"] == "application/json" and h["etag"]
    monkeypatch.setattr("nightwright.cli.load_config", lambda: s.cfg)
    r = CliRunner().invoke(cli, ["queue", "roadmap", "--json"])
    assert r.exit_code == 0, r.output
    assert json.loads(body) == json.loads(r.output)
    assert json.loads(body)["schema"] == "nw.dashboard.roadmap.v1"
    found = list(all_rows(json.loads(body)))
    assert found and all({"key", "needs", "frees_ids", "parent"} <= set(r) for r in found)


def test_the_fixture_has_what_the_page_shows(s):
    doc = json.loads(get(s)[2])
    found = rows(doc)
    assert found["SPEC-0941"]["parts"] == {
        "finished": 1, "rejected": 0, "total": 2, "closable": False}
    assert [c["id"] for c in found["SPEC-0944"]["children"]] == ["SPEC-0945"]
    assert found["SPEC-0936"]["cycle"] == ["SPEC-0937"]
    assert any(r["project"] == "other" for r in all_rows(doc))
    assert any(r["campaign"] for r in found.values())


def test_two_builds_give_identical_bytes(s):
    first = get(s)
    again = ROAD.build(s.cfg)
    assert (again.body, f'"{again.rev}"') == (first[2], first[1]["etag"])


def test_refusals(s):
    assert s.req(path="/api/roadmap", headers={"Host": "evil.example"}, host=False)[0] == 403
    assert s.req(path="/api/roadmap", headers={"Origin": "http://evil.example"})[0] == 403
    for method in ("POST", "PUT", "DELETE", "HEAD", "OPTIONS"):
        assert s.req(method, "/api/roadmap")[0] == 405, method
    assert s.srv.roadmap.builds == 0


def test_refused_without_an_identity(s, monkeypatch):
    monkeypatch.setattr("nightwright.agentic.dashboard.server._Handler.identity",
                        lambda self, **kw: None)
    st, _, body = get(s)
    assert st == 403 and json.loads(body)["reason"] == "identity"
    assert s.srv.roadmap.builds == 0


def test_304_and_one_build_until_a_campaign_changes(s):
    _, h, body = get(s)
    st, h2, b2 = get(s, headers={"If-None-Match": h["etag"]})
    assert (st, b2, h2["etag"]) == (304, b"", h["etag"])
    assert get(s)[2] == body and s.srv.roadmap.builds == 1
    state = S.read_state(s.cfg, roadmap_cid(932))
    S.write_state(s.cfg, state["id"], {**state, "state": "IMPLEMENTING"})
    s.cache.expire()                            # as a dashboard write does
    st, h3, _ = get(s, headers={"If-None-Match": h["etag"]})
    assert st == 200 and h3["etag"] != h["etag"] and s.srv.roadmap.builds == 2


def test_a_spec_file_edit_shows_after_max_stale(s):
    _, h, _ = get(s)
    spec = next((Path(s.cfg["specs_dir"])).glob("0930-*.md"))
    spec.write_text(spec.read_text().replace("Roadmap item 930", "Renamed item 930"))
    s.clock.t += s.srv.roadmap.max_stale_s
    st, _, body = get(s, headers={"If-None-Match": h["etag"]})
    assert st == 200 and rows(json.loads(body))["SPEC-0930"]["title"].startswith("Renamed")


def test_a_failing_builder_is_a_503(s, monkeypatch):
    def boom(*a, **k):
        raise ValueError("no roadmap")
    monkeypatch.setattr(RV, "build", boom)
    st, _, body = get(s)
    assert st == 503 and json.loads(body) == {"error": "ValueError: no roadmap"}


def test_serving_writes_nothing(s):
    root = Path(s.cfg["data_dir"]).parent

    def tree():
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""
                for p in root.rglob("*")}
    before = tree()
    for query in ("", "?project=other"):
        assert get(s, query)[0] == 200
    assert tree() == before
