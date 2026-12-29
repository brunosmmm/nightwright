"""SPEC-0635: `GET /api/roadmap` on the real server, against `nw queue roadmap --json` and the
seeded roadmap fixture."""
import datetime as dt
import hashlib
import json
import os
from pathlib import Path

import pytest
from click.testing import CliRunner

from fixtures.dashboard_data import _campaign, roadmap_cid, seed_roadmap
from identity_fixtures import without_names_files
from nightwright.agentic import queue as Q
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import roadmap as ROAD
from nightwright.agentic.dashboard import snapshot as SN
from nightwright.cli import cli
from test_dashboard_server import Srv
from waits import WAIT_S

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
        "finished": 1, "rejected": 0, "total": 2, "open_scope": 0, "closable": False}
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


@pytest.fixture
def full_wait(monkeypatch):
    """A request waits for a due refresh to end: on a busy machine the server's short wait ends
    first and the previous document (a 304) is served, as designed (SPEC-0659, SPEC-0755)."""
    monkeypatch.setattr(SN, "PEEK_SOON_S", WAIT_S)
    monkeypatch.setattr(SN, "PEEK_WAIT_S", WAIT_S)


def test_304_and_one_build_until_a_campaign_changes(s, full_wait):
    _, h, body = get(s)
    st, h2, b2 = get(s, headers={"If-None-Match": h["etag"]})
    assert (st, b2, h2["etag"]) == (304, b"", h["etag"])
    assert get(s)[2] == body and s.srv.roadmap.builds == 1
    state = S.read_state(s.cfg, roadmap_cid(932))
    S.write_state(s.cfg, state["id"], {**state, "state": "IMPLEMENTING"})
    s.cache.expire(wrote=True)                            # as a dashboard write does
    st, h3, _ = get(s, headers={"If-None-Match": h["etag"]})
    assert st == 200 and h3["etag"] != h["etag"] and s.srv.roadmap.builds == 2


def test_a_spec_file_edit_shows_after_max_stale(s, full_wait):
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
        return without_names_files(             # SPEC-0681: the color slots and their lock
            {str(p): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""
             for p in root.rglob("*")})         # SPEC-0754: and the name caches
    before = tree()
    for query in ("", "?project=other"):
        assert get(s, query)[0] == 200
    assert tree() == before


def counted_loads(monkeypatch):
    """The spec files whose front matter the queue reads, kept or not, by name."""
    seen = []
    for name in ("_load_frontmatter_text", "_indexed_frontmatter"):
        def read(path, *rest, real=getattr(Q, name)):
            seen.append(Path(path).name)
            return real(path, *rest)
        monkeypatch.setattr(Q, name, read)
    return seen


def test_a_second_build_parses_only_the_edited_spec(tmp_path, monkeypatch):
    """SPEC-0663: the dependency specs keep their parse while their file is unchanged."""
    fx = seed_roadmap(tmp_path)
    seen = counted_loads(monkeypatch)
    first = rows(RV.build(fx["cfg"]))
    assert "0930-s930.md" in seen and "SPEC-0930" in first["SPEC-0934"]["needs"]
    seen.clear()
    assert rows(RV.build(fx["cfg"])) == first and seen == []
    spec = Path(fx["cfg"]["specs_dir"]) / "0930-s930.md"
    spec.write_text(spec.read_text().replace("status: accepted", "status: done"))
    changed = rows(RV.build(fx["cfg"]))
    assert seen == ["0930-s930.md"] and "SPEC-0930" not in changed["SPEC-0934"]["needs"]


def test_nothing_parsed_outlives_a_view_that_does_not_reuse(tmp_path, monkeypatch):
    fx = seed_roadmap(tmp_path)
    spec = Path(fx["cfg"]["specs_dir"]) / "0930-s930.md"
    with Q.read_once(reuse_parsed=True):
        kept = Q._read_frontmatter_text(spec)
        listed = len(Q._campaigns(fx["cfg"]))
    kept["status"] = "mutated"                          # a caller's copy, not the stored one
    seen = counted_loads(monkeypatch)
    with Q.read_once(reuse_parsed=True):
        assert Q._read_frontmatter_text(spec)["status"] == "accepted" and seen == []
    assert Q._read_frontmatter_text(spec) == Q._read_frontmatter_text(spec)
    assert len(seen) == 2
    for total in (3, 4):
        with Q.read_once():
            Q._read_frontmatter_text(spec)
            Q._read_frontmatter_text(spec)
        assert len(seen) == total
    _campaign(fx["cfg"], "SPEC-0970-20261103-aaaa", "QUEUED", dt.datetime.now().astimezone())
    with Q.read_once(reuse_parsed=True):
        assert len(Q._campaigns(fx["cfg"])) == listed + 1


@pytest.mark.parametrize("project,spec_id", [(None, None), ("other", None), (None, "SPEC-0932"),
                                             ("Meta-Tools", "SPEC-0935")])
def test_the_view_campaign_list_filters_as_the_store_does(tmp_path, project, spec_id):
    cfg = seed_roadmap(tmp_path)["cfg"]
    with Q.read_once(reuse_parsed=True):
        assert Q._campaigns(cfg, project=project, spec_id=spec_id) == S.list_campaigns(
            cfg, include_terminal=True, project=project, spec_id=spec_id)


def test_campaign_listings_do_not_grow_with_the_waiting_rows(tmp_path, monkeypatch):
    """SPEC-0663: one listing per view for the rows that wait `after` a spec."""
    listings, real = [], S._entries
    monkeypatch.setattr(S, "_entries",
                        lambda *a, **k: listings.append(1) or real(*a, **k))
    counts = []
    for waiting in (1, 10):
        fx = seed_roadmap(tmp_path / str(waiting))
        cfg = fx["cfg"]
        for n in range(960, 960 + waiting):
            rel = f"docs/specs/{n:04d}-s{n}.md"
            (fx["repo"] / rel).write_text(
                f"---\nid: SPEC-{n:04d}\ntitle: Waits {n}\nstatus: accepted\n---\n")
            _campaign(cfg, roadmap_cid(n), "QUEUED", dt.datetime.now().astimezone(),
                      repo={"root": str(fx["repo"]), "base": "main", "branch": f"nw/SPEC-{n}"},
                      spec={"rel_path": rel, "internal": True},
                      after=[{"ref": "SPEC-0931", "kind": "spec"}])
        listings.clear()
        doc = RV.build(cfg)
        counts.append(len(listings))
        assert rows(doc)[f"SPEC-{959 + waiting:04d}"]["needs"] == ["SPEC-0931"]
        assert doc == RV._build(cfg)                    # outside a view: every lookup lists
    assert counts == [1, 1]


def viewed(path):
    with Q.read_once(reuse_parsed=True):
        return Q._read_frontmatter_text(path)


def test_a_failed_read_is_not_kept(tmp_path, monkeypatch):
    """SPEC-0663: a passing fault moves no signature, so the next view reads the file again."""
    spec = tmp_path / "0001-a.md"
    spec.write_text("---\nstatus: draft\n---\n")
    real, faults = Q._indexed_frontmatter, [None]
    monkeypatch.setattr(Q, "_indexed_frontmatter",
                        lambda *a: faults.pop() if faults else real(*a))
    assert viewed(spec) is None
    assert viewed(spec) == {"status": "draft"}


def test_a_kept_parse_follows_the_file(tmp_path):
    """SPEC-0663: a missing or deleted file, and a move of each part of the signature alone."""
    spec, other = tmp_path / "0001-a.md", tmp_path / "other.md"

    def text(status):
        return f"---\nstatus: {status}\n---\n"
    assert viewed(spec) is None
    spec.write_text(text("aaaa"))
    assert viewed(spec) == {"status": "aaaa"}
    first = spec.stat()

    spec.write_text(text("bbbb"))                       # mtime only: same size and inode
    os.utime(spec, ns=(first.st_atime_ns, first.st_mtime_ns + 1_000_000_000))
    assert viewed(spec) == {"status": "bbbb"}
    second = spec.stat()
    assert (second.st_size, second.st_ino) == (first.st_size, first.st_ino)

    other.write_text(text("cccc"))                      # inode only: an atomic replace
    os.utime(other, ns=(second.st_atime_ns, second.st_mtime_ns))
    os.replace(other, spec)
    third = spec.stat()
    assert (third.st_size, third.st_mtime_ns) == (second.st_size, second.st_mtime_ns)
    assert third.st_ino != second.st_ino and viewed(spec) == {"status": "cccc"}

    spec.write_text(text("ddddd"))                      # size only
    os.utime(spec, ns=(third.st_atime_ns, third.st_mtime_ns))
    assert viewed(spec) == {"status": "ddddd"}

    spec.unlink()
    assert viewed(spec) is None
