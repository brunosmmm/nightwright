"""SPEC-0614: `GET /api/flow/aggregate` on the real server against `nw campaign flow --aggregate
--json`, and the page's `#/flow` view under node on those real payloads (`app.js`, `flow.js`,
`index.html`, `fakedom.js`, `flow_aggregate.test.js`)."""
import datetime as dt
import hashlib
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from fixtures.dashboard_data import (AGG_ABANDONED, AGG_MERGED, AGG_UNREADABLE,
                                     seed_aggregate)
from nightwright.agentic import flow as FL
from nightwright.agentic import flowread as FLR
from nightwright.cli import cli
from test_dashboard_imports import QUEUE_SIDE
from test_dashboard_server import Srv
from waits import WAIT_S

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
PATH = "/api/flow/aggregate"


@pytest.fixture
def s(tmp_path):
    srv = Srv(seed_aggregate(tmp_path))
    yield srv
    srv.close()


def get(s, query="", **kw):
    status, _, body = s.req(path=PATH + query, **kw)
    return status, json.loads(body)


def settled(doc):
    """`doc` without what the clock moves between two reads."""
    doc = json.loads(json.dumps(doc))
    doc.pop("generated_at")
    doc.pop("definition", None)
    doc.pop("dominant")
    for node in doc["nodes"].values():
        node.pop("time_s")
    return doc


@pytest.mark.parametrize("query,args", [
    ("", []), ("?project=&since=&until=", []),
    ("?project=Meta-Tools", ["--project", "Meta-Tools"]),
    ("?since=2000-01-01&until=2999-01-01", ["--since", "2000-01-01", "--until", "2999-01-01"]),
])
def test_the_endpoint_is_the_cli_document_plus_the_definition(s, monkeypatch, query, args):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: s.cfg)
    result = CliRunner().invoke(cli, ["campaign", "flow", "--aggregate", "--json", *args])
    assert result.exit_code == 0, result.output
    want = json.loads(result.output)
    status, doc = get(s, query)
    assert status == 200 and doc["definition"] == FL.full_definition()
    assert set(doc) == set(want) | {"definition"}
    assert settled(doc) == settled(want)


def test_requests_share_one_reader_and_its_memo(s, monkeypatch):
    built, real = [], FL.overlay
    monkeypatch.setattr(FL, "overlay",
                        lambda st, ev, **kw: built.append(st["id"]) or real(st, ev, **kw))
    assert get(s)[0] == 200
    assert {AGG_MERGED, AGG_ABANDONED} <= set(built)
    built.clear()
    assert get(s)[0] == 200
    assert built, "live campaigns are rebuilt"
    assert not {AGG_MERGED, AGG_ABANDONED} & set(built)


def test_bad_date_unknown_project_failure_and_identity(s, monkeypatch):
    status, body = get(s, "?since=soon")
    assert status == 400 and body == {"error": "invalid date 'soon'"}
    status, doc = get(s, "?project=nope")
    assert status == 200 and doc["sample"]["campaigns"] == 0
    assert doc["caption"] == "no campaigns match"
    assert s.req(path=PATH, headers={"Host": "evil.example"}, host=False)[0] == 403
    assert s.req("POST", PATH)[0] == 405

    with monkeypatch.context() as m:
        m.setattr("nightwright.agentic.dashboard.server._Handler.identity",
                  lambda self, **kw: None)
        status, body = get(s)
        assert status == 403 and body["reason"] == "identity"

    def boom(self, **kw):
        raise RuntimeError("no aggregate")
    monkeypatch.setattr(FLR.AggregateReader, "read", boom)
    assert get(s) == (503, {"error": "RuntimeError: no aggregate"})


@pytest.mark.parametrize("cached", [False, True])
def test_serving_writes_nothing(s, tmp_path, cached):
    cache_dir = tmp_path / "cache"
    cache_dir.mkdir()
    s.cfg["cache_dir"] = str(cache_dir)
    s.cfg["agentic"] = {**s.cfg["agentic"], "history": {"cache": cached}}

    def tree():
        return {str(p): hashlib.sha256(p.read_bytes()).hexdigest() if p.is_file() else ""
                for root in (Path(s.cfg["data_dir"]), cache_dir) for p in root.rglob("*")}
    before = tree()
    for query in ("", "", "?project=Meta-Tools", "?since=nope"):
        assert get(s, query)[0] in (200, 400)
    assert tree() == before


def test_page_under_node(s, tmp_path):
    node = shutil.which("node")
    assert node, "node is required to run tests/js/flow_aggregate.test.js"
    today = dt.date.today().isoformat()
    docs = {name: get(s, query)[1] for name, query in (
        ("all", "?project=&since=&until="), ("project", "?project=Other&since=&until="),
        ("empty", "?project=&since=2999-01-01&until="))}
    assert docs["all"]["unreadable"][0]["campaign"] == AGG_UNREADABLE
    fixture = tmp_path / "aggregate.json"
    fixture.write_text(json.dumps({**docs, "today": today}))
    env = {"NW_AGG_FIXTURE": str(fixture), "PATH": str(Path(node).parent)}
    r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "flow_aggregate.test.js")],
                       cwd=ROOT, env=env, capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode == 0, f"flow_aggregate.test.js failed:\n{r.stdout}\n{r.stderr}"
    assert re.search(r"skipped\s+0\b", r.stdout), "the real-payload tests must run, not skip"


def test_no_queue_side_module_loads_the_aggregate():
    mods = ", ".join(f"nightwright.agentic.{m}" for m in QUEUE_SIDE)
    code = (f"import sys, {mods}; print([m for m in ('nightwright.agentic.flowread', "
            "'nightwright.agentic.dashboard.aggregate') if m in sys.modules])")
    out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True,
                         timeout=WAIT_S).stdout.strip()
    assert out == "[]"
