"""SPEC-0870: the `work` snapshot section and `POST /api/suggest/<key>/plan|apply`."""
import datetime as dt
import threading

import pytest

import waits
from nightwright import explore as EX
from nightwright import idea_origin as IO
from nightwright import org_write as OW
from nightwright.agentic import queue as Q
from nightwright.agentic import store
from nightwright.agentic import suggest as S
from nightwright.agentic.dashboard import livecfg
from nightwright.agentic.dashboard import snapshot as SN
from nightwright.agentic.dashboard import work_suggestions as WS

from suggest_support import candidates, idea, make_env, spec
from test_agentic_e2e import _git, write_review
from test_dashboard_answers import Srv
from test_spec_review_outbound_root import _world

pytestmark = pytest.mark.fast

LINE = "- [ ] nwfu:{n:012x} major tests/x: gap {n} (files: gates/test.sh)"


@pytest.fixture(autouse=True)
def _no_background_work_suggestions():
    """These tests need the real background thread, which `conftest.py` stubs everywhere else."""


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    monkeypatch.delenv("NW_PERSONA_RUN", raising=False)
    yield
    for held in list(WS._HELD.values()):
        if held.thread is not None:
            waits.join(held.thread)
    WS._HELD.clear()


def mark(cfg, key, verdict="still_wanted", built_by=(), **extra):
    """Store a fresh check of candidate `key`, as the runner would."""
    cand = candidates(cfg)[key]
    doc = S.load(cfg)
    doc["checks"][cand["key"]] = {"verdict": verdict, "evidence": "seen it", "size": "s",
                                  "built_by": list(built_by), "files": [], "blobs": {},
                                  "text": S.text_key(cand), **extra}
    S._save(cfg, doc)


@pytest.fixture
def env(tmp_path, monkeypatch):
    """One suggested idea and the repository's SPEC-0001; nw's own work is shown."""
    repo, cfg = make_env(tmp_path)
    cfg["develops_nw"] = True
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    first = idea(cfg, "polish the thing")
    mark(cfg, first)
    mark(cfg, "SPEC-0001")
    return type("Env", (), {"repo": repo, "cfg": cfg, "first": first, "tmp": tmp_path})


@pytest.fixture
def srv(env):
    server = Srv(env.cfg)
    yield server
    server.close()


def settle(cfg):
    WS.signature(cfg)
    held = WS.held(cfg)
    assert waits.until(lambda: held.thread is None and held.finished is not None)


def keys(cfg):
    return [e["key"] for e in WS.section(cfg)["suggestions"]]


def built(cfg):
    return [e["key"] for e in SN.build(cfg)["work"]["suggestions"]]


def plan(srv, key, form):
    return srv.post(f"/api/suggest/{key}/plan", {"form": form})


def act(srv, key, form):
    st, out = plan(srv, key, form)
    assert st == 200, out
    return srv.post(f"/api/suggest/{key}/apply", {"form": form, "plan_token": out["plan_token"]})


def campaigns(cfg):
    return [s["spec_id"] for s in store.list_campaigns(cfg, include_terminal=True)]


def stores(cfg):
    ideas = open(cfg["org_ideas_file"], encoding="utf-8").read()
    path = S.store_path(cfg)
    return ideas, path.read_bytes() if path.exists() else None, campaigns(cfg)


def spec_files(repo):
    return {p.name: (p.read_bytes(), p.stat().st_mtime_ns)
            for p in (repo / "docs/specs").iterdir() if p.is_file()}


def test_section_lists_fields_and_identity_and_writes_nothing(env):
    before, specs = stores(env.cfg), spec_files(env.repo)       # before any computation
    SN.build(env.cfg)                                           # starts the background one
    assert WS.held(env.cfg).started is not None
    settle(env.cfg)
    doc = SN.build(env.cfg)
    assert "work" in SN.TOP_KEYS
    rows = {e["key"]: e for e in doc["work"]["suggestions"]}
    assert set(rows) == {env.first, "SPEC-0001"}
    row = rows[env.first]
    assert (row["kind"], row["idea_id"], row["spec_id"]) == ("idea", env.first, None)
    assert (row["size"], row["size_source"], row["built_by"]) == ("s", "estimate", [])
    assert row["created"] and row["identity"]["idea_id"] == env.first
    assert rows["SPEC-0001"]["kind"] == "spec"
    assert rows["SPEC-0001"]["identity"]["spec_id"] == "SPEC-0001"
    assert stores(env.cfg) == before and spec_files(env.repo) == specs


def test_own_project_is_left_out_unless_developed(env):
    env.cfg["develops_nw"] = False
    settle(env.cfg)
    assert keys(env.cfg) == []


def test_build_never_waits_and_the_section_fails_alone(env, monkeypatch):
    gate = threading.Event()

    def slow(*a, **kw):
        gate.wait(30)
        raise RuntimeError("no backlog")

    monkeypatch.setattr(S, "view", slow)
    assert SN.build(env.cfg)["work"]["suggestions"] == []       # before the first result
    gate.set()
    settle(env.cfg)
    doc = SN.build(env.cfg)
    assert doc["work"] == {"error": "RuntimeError: no backlog"}
    assert "error" not in doc["backlog"]


def test_recompute_on_a_changed_store_and_on_age(env, monkeypatch):
    settle(env.cfg)
    moved = WS.signature(env.cfg)
    assert WS.signature(env.cfg) == moved                       # nothing changed
    S.hide(env.cfg, env.first, by="human")
    assert WS.signature(env.cfg) == moved                       # not within 30 seconds
    monkeypatch.setattr(WS, "GAP_S", 0)
    settle(env.cfg)
    assert keys(env.cfg) == ["SPEC-0001"] and WS.signature(env.cfg) == moved + 1
    finished = WS.held(env.cfg).finished
    monkeypatch.setattr(WS, "HOLD_S", 0)                        # 5 minutes old: computed again
    WS.signature(env.cfg)
    assert waits.until(lambda: WS.held(env.cfg).finished > finished)
    assert WS.held(env.cfg).moves == moved + 1                  # the same list moves nothing
    assert WS.signature(env.cfg) in SN.watermark(env.cfg)


@pytest.mark.parametrize("form", ["not_now", "never"])
def test_hide_and_undo(env, srv, form):
    settle(env.cfg)
    st, out = act(srv, env.first, form)
    assert st == 200, out
    entry = S.load(env.cfg)["hidden"][env.first]
    assert entry["until"] == (None if form == "never"
                              else (dt.date.today() + dt.timedelta(days=14)).isoformat())
    assert env.first not in built(env.cfg)
    st, out = act(srv, env.first, "unhide")
    assert st == 200, out
    settle(env.cfg)
    assert env.first in built(env.cfg)
    st, out = act(srv, env.first, "unhide")
    assert st == 409 and "is not hidden" in out["error"]
    lines = [x for x in srv.audit() if x["path"].startswith("/api/suggest/")]
    assert {x["action"] for x in lines} == {"plan", "apply"}
    assert lines[-1]["status"] == 409 and lines[-1]["suggestion_id"] == env.first


def test_a_computation_started_before_a_write_is_discarded(env, srv, monkeypatch):
    settle(env.cfg)
    real, gate, started = S.view, threading.Event(), threading.Event()

    def held_back(*a, **kw):
        out = real(*a, **kw)
        if not started.is_set():
            started.set()
            gate.wait(30)
        return out

    monkeypatch.setattr(S, "view", held_back)
    monkeypatch.setattr(WS, "HOLD_S", 0)
    monkeypatch.setattr(WS, "GAP_S", 0)
    WS.signature(env.cfg)
    assert started.wait(20)
    monkeypatch.setattr(WS, "HOLD_S", 300)
    st, out = act(srv, env.first, "not_now")
    assert st == 200, out
    assert env.first not in built(env.cfg)
    gate.set()
    settle(env.cfg)
    assert built(env.cfg) == ["SPEC-0001"]


def test_add_a_suggested_idea_by_the_idea_route(env, srv):
    settle(env.cfg)
    st, out = srv.post(f"/api/ideas/{env.first}/plan", {})
    assert st == 200, out
    assert env.first not in campaigns(env.cfg)
    st, out = srv.post(f"/api/ideas/{env.first}/apply", {"plan_token": out["plan_token"]})
    assert st == 200, out
    assert env.first not in [e["key"] for e in SN.build(env.cfg)["work"]["suggestions"]]


def test_add_an_internal_spec_entry(env, srv):
    settle(env.cfg)
    st, out = plan(srv, "SPEC-0001", "add")
    assert st == 200 and out["summary"] == "Add SPEC-0001 to the queue", out
    assert out["effects"] and campaigns(env.cfg) == []          # nothing before Confirm
    st, out = act(srv, "SPEC-0001", "add")
    assert st == 200 and out["campaign"], out
    assert campaigns(env.cfg) == ["SPEC-0001"]
    assert "SPEC-0001" not in built(env.cfg)
    st, out = plan(srv, "SPEC-0001", "add")
    assert st == 409, out                                       # stale: queued meanwhile


def test_add_an_outbound_spec_entry(tmp_path, monkeypatch):
    _wt, _target, _spec, cfg = _world(tmp_path)
    cfg["org_idea_keywords"] = ["IDEA", "|", "DROPPED"]
    cfg["agentic"]["suggest"] = {"projects": {"acme": "on"}}
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    mark(cfg, "ACME-0001")
    write_review(cfg, _spec, "ACME-0001")
    server = Srv(cfg)
    try:
        settle(cfg)
        assert "ACME-0001" in keys(cfg)                         # listed without develops_nw
        st, out = act(server, "ACME-0001", "add")
        assert st == 200, out
        assert campaigns(cfg) == ["ACME-0001"]
        assert "ACME-0001" not in built(cfg)
    finally:
        server.close()


def test_close_a_built_entry_on_confirm(env, srv, monkeypatch):
    head = _git(env.repo, "rev-parse", "HEAD")
    mark(env.cfg, env.first, "already_built", [head])
    settle(env.cfg)
    entry = [e for e in WS.section(env.cfg)["suggestions"] if e["key"] == env.first][0]
    assert (entry["action"], entry["built_by"]) == ("close", [head])
    before = stores(env.cfg)
    st, out = plan(srv, env.first, "close")
    assert st == 200 and env.first in out["summary"], out
    assert stores(env.cfg) == before
    with monkeypatch.context() as m:                            # the write itself refuses
        def stop(*a, **kw):
            raise SystemExit("cannot close it")
        m.setattr(EX, "close_idea", stop)
        st, out = act(srv, env.first, "close")
        assert st == 409 and out["error"] == "cannot close it", out
    st, out = act(srv, env.first, "close")
    assert st == 200, out
    task = EX.resolve_selector(env.cfg, env.first)
    assert task.state == "DROPPED"
    assert task.properties["CLOSE_REASON"] == f"already built: {head}"
    assert env.first not in built(env.cfg)


def test_refusals_write_nothing(env, srv):
    settle(env.cfg)
    before = stores(env.cfg)
    st, out = plan(srv, env.first, "not_now")
    body = {"form": "not_now", "plan_token": out["plan_token"]}
    url = f"/api/suggest/{env.first}/apply"
    assert srv.post(url, body, csrf=False)[0] == 403
    assert srv.post(url, body, origin=False)[0] == 403
    assert srv.post(url, {**body, "plan_token": "1.x"})[0] == 409
    assert srv.post(url, {**body, "form": "never"})[0] == 409    # the token binds the form
    assert srv.post(f"/api/suggest/SPEC-0001/apply", body)[0] == 409         # and the key
    assert srv.post(url, {"form": "not_now"})[0] == 400
    assert srv.post(url, {**body, "extra": 1})[0] == 400
    assert plan(srv, env.first, "nope")[0] == 400
    assert srv.post(f"/api/suggest/{env.first}/plan", ["not_now"])[0] == 400
    assert plan(srv, env.first, "add")[0] == 409                # an idea entry: the idea route
    assert plan(srv, env.first, "close")[0] == 409              # not a built entry
    assert plan(srv, "cleanup-0000000000", "cleanup")[0] == 409
    st, out = plan(srv, "SPEC-9999", "add")
    assert st == 409 and "not a candidate" in out["error"]
    S.hide(env.cfg, "SPEC-0001", by="human")
    st, out = plan(srv, "SPEC-0001", "add")
    assert st == 409 and "is hidden" in out["error"]
    S.unhide(env.cfg, "SPEC-0001")
    mark(env.cfg, "SPEC-0001", "already_built", ["abc1234"])
    st, out = plan(srv, "SPEC-0001", "close")                   # built, with no idea to close
    assert st == 409 and "with an idea" in out["error"]
    before = (before[0], stores(env.cfg)[1], before[2])         # those were this test's writes
    st, out = act(srv, "IDEA-999", "not_now")
    assert st == 409 and "not a candidate" in out["error"]
    assert stores(env.cfg) == before


def test_a_stale_check_refuses_close(env, srv):
    mark(env.cfg, env.first, "already_built", [_git(env.repo, "rev-parse", "HEAD")])
    st, out = plan(srv, env.first, "close")
    token = out["plan_token"]
    EX.set_summary(env.cfg, env.first, "it now says something else")
    before = stores(env.cfg)
    st, out = srv.post(f"/api/suggest/{env.first}/apply", {"form": "close", "plan_token": token})
    assert st == 409 and "no fresh check" in out["error"], out
    assert stores(env.cfg) == before


def assert_changed(srv, env, key, form, token):
    """The old token is refused because what it showed is not what would be applied."""
    before = stores(env.cfg)
    st, out = srv.post(f"/api/suggest/{key}/apply", {"form": form, "plan_token": token})
    assert (st, out.get("status"), out.get("reason")) == (409, "changed", "bad_plan_token"), out
    assert stores(env.cfg) == before


def test_an_add_token_binds_the_spec_the_plan_showed(env, srv):
    st, out = plan(srv, "SPEC-0001", "add")
    assert st == 200, out
    (path,) = (env.repo / "docs/specs").glob("0001-*.md")
    path.write_text(path.read_text() + "\nOne more line.\n")
    _git(env.repo, "commit", "-aqm", "edit the spec")
    write_review(env.cfg, path, "SPEC-0001")
    mark(env.cfg, "SPEC-0001")                                  # still suggested, checked afresh
    assert plan(srv, "SPEC-0001", "add")[0] == 200
    assert_changed(srv, env, "SPEC-0001", "add", out["plan_token"])


def test_a_close_token_binds_the_reference_the_plan_showed(env, srv):
    first = _git(env.repo, "rev-parse", "HEAD")
    mark(env.cfg, env.first, "already_built", [first])
    st, out = plan(srv, env.first, "close")
    assert st == 200, out
    mark(env.cfg, env.first, "already_built", ["SPEC-0001"])
    assert plan(srv, env.first, "close")[0] == 200
    assert_changed(srv, env, env.first, "close", out["plan_token"])


def test_a_token_binds_the_caller(env):
    from types import SimpleNamespace

    from nightwright.agentic.dashboard import answers as ANS
    from nightwright.agentic.dashboard import auth as A
    from nightwright.agentic.dashboard import work_suggestion_actions as WA
    mark(env.cfg, env.first, "already_built", [_git(env.repo, "rev-parse", "HEAD")])
    csrf, one, other = A.Csrf(), SimpleNamespace(key="one"), SimpleNamespace(key="other")
    out = WA.plan(env.cfg, env.first, {"form": "close"}, one, csrf)
    before = stores(env.cfg)
    with pytest.raises(ANS.Refusal) as refused:
        WA.apply(env.cfg, env.first, {"form": "close", "plan_token": out["plan_token"]}, other, csrf)
    assert (refused.value.status, refused.value.body["status"]) == (409, "changed")
    assert stores(env.cfg) == before


@pytest.fixture
def group(env):
    """Three review follow-up ideas on one file, checked: two wanted, one built."""
    ids = [idea(env.cfg, f"nwfug:c{n} [SPEC-0001] review follow-ups (1 finding)",
                summary=LINE.format(n=n), origin=IO.review_leftover(f"c{n}"))
           for n in range(1, 4)]
    (key,) = [k for k in candidates(env.cfg) if k.startswith("cleanup-")]
    head = _git(env.repo, "rev-parse", "HEAD")
    members = [{"id": iid, "verdict": v, "evidence": "e", "files": [],
                "built_by": [head] if v == "already_built" else []}
               for iid, v in zip(ids, ("still_wanted", "still_wanted", "already_built"))]
    mark(env.cfg, key, members=members)
    env.ids, env.key = ids, key
    return env


def states(env):
    return [EX.resolve_selector(env.cfg, i).state for i in env.ids]


def test_cleanup_files_on_confirm_and_queues_nothing(group, srv):
    settle(group.cfg)
    entry = [e for e in SN.build(group.cfg)["work"]["suggestions"] if e["key"] == group.key][0]
    assert (entry["kind"], entry["idea_id"], entry["spec_id"]) == ("cleanup", None, None)
    before = stores(group.cfg)
    st, out = plan(srv, group.key, "cleanup")
    assert st == 200 and stores(group.cfg) == before, out
    st, out = act(srv, group.key, "cleanup")
    assert st == 200, out
    assert out["idea_id"] and out["left"] == [] and len(out["closed"]) == 3
    assert states(group) == ["DROPPED"] * 3 and campaigns(group.cfg) == []
    assert group.key not in built(group.cfg)


def test_a_cleanup_token_binds_the_members_the_plan_showed(group, srv):
    st, out = plan(srv, group.key, "cleanup")
    assert st == 200, out
    members = S.load(group.cfg)["checks"][group.key]["members"]
    members[1]["verdict"] = "partly_built"
    mark(group.cfg, group.key, members=members)
    assert plan(srv, group.key, "cleanup")[0] == 200
    assert_changed(srv, group, group.key, "cleanup", out["plan_token"])


def test_cleanup_that_leaves_a_member_open(group, srv, monkeypatch):
    real = EX.close_idea

    def refuse_one(cfg, selector, *a, **kw):
        if selector == group.ids[1]:
            raise ValueError("locked")
        return real(cfg, selector, *a, **kw)

    monkeypatch.setattr(EX, "close_idea", refuse_one)
    st, out = act(srv, group.key, "cleanup")
    assert st == 200, out
    (left,) = out["left"]
    assert (left["id"], left["error"]) == (group.ids[1], "locked")
    assert left["command"].startswith(f"nw idea close {group.ids[1]} --as drop --folded-into")


def test_cleanup_whose_summary_fails_after_filing(group, srv, monkeypatch):
    def boom(*a, **kw):
        raise OSError("disk full")

    st, out = plan(srv, group.key, "cleanup")
    monkeypatch.setattr(EX, "set_summary", boom)
    st, out = srv.post(f"/api/suggest/{group.key}/apply",
                       {"form": "cleanup", "plan_token": out["plan_token"]})
    assert st == 409, out
    assert out["error"].startswith("filed IDEA-") and "disk full" in out["error"]
    assert "nw idea close IDEA-" in out["error"] and states(group) == ["IDEA"] * 3


def test_a_project_rejected_by_shown_is_dropped_before_ranking(env):
    S.hide(env.cfg, env.first, by="human")
    assert S.view(env.cfg)["counts"]["hidden"] == 1
    out = S.view(env.cfg, shown=lambda name: False)
    assert out["suggestions"] == [] and out["counts"]["hidden"] == 0
    assert len(S.view(env.cfg, shown=lambda name: True)["suggestions"]) == 1


def test_the_close_reason_names_a_spec_before_a_commit():
    from nightwright.agentic.dashboard import work_suggestion_actions as WA
    assert WA._reason({"built_by": ["abc123", "SPEC-9"]}) == "already built: SPEC-9"
    assert WA._reason({"built_by": ["abc123", "def456"]}) == "already built: abc123"


def test_a_changed_user_config_is_read_again(env, monkeypatch):
    home = env.tmp / "user-config"
    home.mkdir()
    monkeypatch.setenv("NW_CONFIG_DIR", str(home))
    monkeypatch.setattr(WS, "GAP_S", 0)
    settle(env.cfg)
    assert keys(env.cfg)
    (home / "config.yaml").write_text("agentic:\n  suggest:\n    projects: {Meta-Tools: 'off'}\n")
    settle(env.cfg)
    assert keys(env.cfg) == []


def test_a_list_computed_under_other_settings_is_not_served(env, monkeypatch):
    """SPEC-0871: after a reload the held list is withheld and computed again within the gap,
    from the reloaded `cfg` and without a second read of `config.yaml`."""
    old = {**env.cfg, livecfg.STAMP: "a"}
    settle(old)
    assert env.first in keys(old)
    held, moves = WS.held(old), WS.signature(old)
    new = {**old, livecfg.STAMP: "b"}
    with monkeypatch.context() as m:
        m.setattr(WS, "_start", lambda cfg, h: None)
        assert keys(new) == []

    def unread():
        raise AssertionError("config.yaml read again")

    monkeypatch.setattr(WS, "load_config", unread)
    held.config = "changed"
    WS.signature(new)
    assert waits.until(lambda: held.thread is None and held.stamp == "b")
    assert env.first in keys(new)
    assert WS.signature(new) > moves
