"""SPEC-0799: the home page's answers to a queue order suggestion, `POST /api/order/<id>/plan|apply`,
over real sockets on a temporary queue. Applying is twin-checked against `nw queue order apply` on a
copy of the data dir."""
import fcntl
import os
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest

from nightwright.agentic import mailbox as MB
from nightwright.agentic import ordering_facts as OF
from nightwright.agentic import ordering_store as ST
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import answers as ANS
from nightwright.agentic.dashboard import suggestion_actions as SA
from test_agentic_e2e import SPEC_ACCEPTED, _git, _write, make_cfg, make_repo, script, write_review
from test_dashboard_answers import Srv
from test_forecast import history
from test_order_suggestions_integration import (campaign, cid, listing, nw, set_slots, set_state,
                                                share_a_file, start)

pytestmark = pytest.mark.fast


@pytest.fixture
def world(tmp_path, monkeypatch):
    """SPEC-0001 and SPEC-0002 queued; each test makes its suggestion."""
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    path = _write(repo, "docs/specs/0002-second.md",
                  SPEC_ACCEPTED.format(id="SPEC-0002", extra="")
                  + "\n## Design\n\nCalls `src/new_mod.py`.\n")
    write_review(cfg, path, "SPEC-0002")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "second spec")
    for spec in ("SPEC-0001", "SPEC-0002"):
        nw("add", spec, "--yes")
    srv = Srv(cfg)
    yield SimpleNamespace(cfg=cfg, repo=repo, srv=srv, tmp=tmp_path, mp=monkeypatch)
    srv.close()


def suggestion(world, rule=None):
    """The one current suggestion, kept in the record as the runner's tick keeps it."""
    ST.refresh(world.cfg)
    (r,) = [r for r in listing()["suggestions"] if rule in (None, r["rule"])]
    return r


def shared(world):
    share_a_file(world.repo)
    return suggestion(world, "add_wait")


def locked_priority(world):
    set_slots(world.cfg, 1)
    history(world.cfg, project="Meta-Tools")
    nw("prioritize", cid(world.cfg, "SPEC-0002"), "3", "--for-human", "--yes")
    r = suggestion(world, "for_human_first")
    assert r["locked"] is True
    return r


def url(rid, step):
    return f"/api/order/{rid}/{step}"


def preview(world, rid, form="apply"):
    st, out = world.srv.post(url(rid, "plan"), {"form": form})
    assert st == 200, out
    return out


def confirm(world, rid, plan, form="apply", **kw):
    return world.srv.post(url(rid, "apply"),
                          {"form": form, "plan_token": plan["plan_token"]}, **kw)


def answer(world, rid, form="apply"):
    return confirm(world, rid, preview(world, rid, form), form)


def campaigns(cfg):
    return {s["id"]: s for s in S.list_campaigns(cfg, include_terminal=True)}


def waits(cfg, spec_id):
    return [{k: v for k, v in e.items() if k != "at"} if isinstance(e, dict) else e
            for e in campaign(cfg, spec_id).get("after") or []]


def status(cfg, rid):
    return ST.load(cfg)["entries"][rid]["status"]


def mails(cfg):
    return MB.read_inbox(cfg, "conductor")


def test_apply_edits_the_campaign_as_the_cli_does(world):
    r = shared(world)
    twin = {**world.cfg, "data_dir": str(world.tmp / "twin")}
    shutil.copytree(world.cfg["data_dir"], twin["data_dir"])
    world.mp.setattr("nightwright.cli.load_config", lambda: twin)
    nw("order", "apply", r["id"], "--yes", "--by", "human")
    before = campaigns(world.cfg)

    plan = preview(world, r["id"])
    assert r["target"] in plan["summary"] and plan["effects"] == [r["reason"]]
    assert campaigns(world.cfg) == before                        # a plan edits no campaign
    st, out = confirm(world, r["id"], plan)
    assert st == 200, out
    assert out["campaign"] == r["target"] and "now waits for" in out["summary"]

    assert waits(world.cfg, "SPEC-0002") == waits(twin, "SPEC-0002") != []
    entry = ST.load(world.cfg)["entries"][r["id"]]
    assert (entry["status"], entry["by"]) == ("applied", "human")
    (mail,) = mails(world.cfg)
    assert mail["kind"] == "info" and r["target"] in mail["text"] and "nothing to do" in mail["text"]


def test_apply_takes_a_locked_priority_suggestion_as_human(world):
    r = locked_priority(world)
    st, out = answer(world, r["id"])
    assert st == 200, out
    state = campaign(world.cfg, "SPEC-0002")
    assert state["priority"] == 2 and "now has priority 2" in out["summary"]
    assert state["priority_set"]["by"] == "human"
    assert status(world.cfg, r["id"]) == "applied"


def test_apply_takes_a_never_automatic_suggestion(world):
    where = start(world.cfg, world.repo, "SPEC-0001")
    (where / "src").mkdir(exist_ok=True)
    (where / "src" / "new_mod.py").write_text("x = 1\n")
    _git(where, "add", "-A")
    _git(where, "commit", "-q", "-m", "adds it")
    set_state(world.cfg, "SPEC-0001", "PARKED")
    r = suggestion(world, "add_wait")
    assert r["never_automatic"] is True
    st, out = answer(world, r["id"])
    assert st == 200, out
    assert waits(world.cfg, "SPEC-0002")[0]["by"] == "human"
    assert status(world.cfg, r["id"]) == "applied"


def test_dismiss_edits_no_campaign_and_sends_no_mail(world):
    r = shared(world)
    before = campaigns(world.cfg)
    plan = preview(world, r["id"], "dismiss")
    st, out = confirm(world, r["id"], plan, "dismiss")
    assert st == 200, out
    entry = ST.load(world.cfg)["entries"][r["id"]]
    assert (entry["status"], entry["by"]) == ("dismissed", "human")
    assert campaigns(world.cfg) == before and mails(world.cfg) == []
    assert confirm(world, r["id"], plan, "dismiss")[0] == 200            # already dismissed
    st, out = world.srv.post(url(r["id"], "plan"), {"form": "dismiss"})
    assert (st, out["error"], out["status"]) == (409, "it is dismissed", "not_applied")
    st, out = world.srv.post(url(r["id"], "plan"), {"form": "apply"})
    assert (st, out["error"]) == (409, "dismissed")


def test_a_second_apply_is_refused_and_changes_nothing(world):
    r = shared(world)
    plan = preview(world, r["id"])
    assert confirm(world, r["id"], plan)[0] == 200
    before = campaigns(world.cfg)
    st, out = confirm(world, r["id"], plan)
    assert st == 409 and out["status"] == "not_applied" and out["error"]
    assert campaigns(world.cfg) == before and len(mails(world.cfg)) == 1


def test_an_unknown_id_is_refused(world):
    shared(world)
    for form, words in (("apply", "unknown id"), ("dismiss", "unknown id")):
        st, out = world.srv.post(url("0" * 12, "plan"), {"form": form})
        assert (st, out["error"]) == (409, words)


def gone(world):
    """A suggestion the record has as open, though its cause is gone."""
    r = shared(world)
    set_state(world.cfg, "SPEC-0002", "PARKED")
    assert status(world.cfg, r["id"]) == "open"
    return r


def test_a_gone_suggestion_is_refused_and_leaves_the_record_after_the_plan(world):
    r = gone(world)
    expired = []
    real = world.srv.srv.cache.expire
    world.mp.setattr(world.srv.srv.cache, "expire",
                     lambda wrote=False: (expired.append(wrote), real(wrote)))
    before = campaigns(world.cfg)
    st, out = world.srv.post(url(r["id"], "plan"), {"form": "apply"})
    assert (st, out["error"]) == (409, "no longer a current suggestion")
    assert status(world.cfg, r["id"]) == "expired" and campaigns(world.cfg) == before
    assert expired == [True]                        # a refusal expires the snapshot cache


def test_a_gone_suggestion_is_refused_at_the_dismiss_apply(world):
    r = gone(world)
    before = campaigns(world.cfg)
    st, out = answer(world, r["id"], "dismiss")
    assert (st, out["error"]) == (409, "it is expired")
    assert status(world.cfg, r["id"]) == "expired" and campaigns(world.cfg) == before


def test_a_refused_plan_does_not_wait_for_the_lock(world):
    r = gone(world)
    fd = os.open(Path(world.cfg["data_dir"]) / ST.LOCK, os.O_RDWR | os.O_CREAT)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        st, _ = world.srv.post(url(r["id"], "plan"), {"form": "apply"})
    finally:
        os.close(fd)
    assert st == 409 and status(world.cfg, r["id"]) == "open"


def test_a_failed_refresh_does_not_hide_the_refusal(world):
    r = gone(world)

    def broken(*a, **k):
        raise OSError("disk full")

    world.mp.setattr(ST, "refresh", broken)
    st, out = world.srv.post(url(r["id"], "plan"), {"form": "apply"})
    assert (st, out["error"]) == (409, "no longer a current suggestion")


@pytest.mark.parametrize("form", SA.FORMS)
def test_an_unreadable_record_is_refused_without_a_refresh(world, form):
    r = made(world) if form == "undo" else shared(world)
    plan = preview(world, r["id"], form)
    before = campaigns(world.cfg)
    ST.record_path(world.cfg).write_text("{nope")
    world.mp.setattr(ST, "refresh", lambda *a, **k: pytest.fail("refreshed"))
    for st, out in (world.srv.post(url(r["id"], "plan"), {"form": form}),
                    confirm(world, r["id"], plan, form)):
        assert st == 409 and out["status"] == "not_applied"
        assert out["error"].startswith("order record unreadable")
    assert campaigns(world.cfg) == before
    assert ST.record_path(world.cfg).read_text() == "{nope"


def test_apply_without_a_good_token_changes_nothing(world):
    r = shared(world)
    plan, other = preview(world, r["id"]), preview(world, r["id"], "dismiss")
    before, record = campaigns(world.cfg), ST.record_path(world.cfg).read_bytes()
    for body in ({"form": "apply"},
                 {"form": "apply", "plan_token": "123.nope"},
                 {"form": "apply", "plan_token": other["plan_token"]},
                 {"form": "dismiss", "plan_token": plan["plan_token"]}):
        st, out = world.srv.post(url(r["id"], "apply"), body)
        assert st == 400, out
    assert campaigns(world.cfg) == before and ST.record_path(world.cfg).read_bytes() == record


def test_another_persons_or_an_expired_token_changes_nothing(world):
    r = shared(world)
    mine, theirs = SimpleNamespace(key="a"), SimpleNamespace(key="b")
    csrf, before = world.srv.srv.csrf, campaigns(world.cfg)
    token = SA.plan(world.cfg, r["id"], {"form": "apply"}, mine, csrf, now=1000.0)["plan_token"]
    body = {"form": "apply", "plan_token": token}
    for who, at, code in ((theirs, 1001.0, 400), (mine, 1000.0 + ANS.PLAN_TTL_S + 5, 409)):
        with pytest.raises(ANS.Refusal) as e:
            SA.apply(world.cfg, r["id"], body, who, csrf, now=at)
        assert e.value.status == code
    assert campaigns(world.cfg) == before and status(world.cfg, r["id"]) == "open"


def test_csrf_and_origin_are_required(world):
    r = shared(world)
    plan = preview(world, r["id"])
    before = campaigns(world.cfg)
    for kw in ({"csrf": False}, {"origin": False}, {"headers": {"X-NW-CSRF": "wrong"}},
               {"headers": {"Origin": "http://evil.example"}}):
        st, _ = confirm(world, r["id"], plan, **kw)
        assert st == 403, kw
    assert campaigns(world.cfg) == before and status(world.cfg, r["id"]) == "open"
    # a foreign `Origin` is turned away before any route, as for every write: no id there
    assert {a["suggestion_id"] for a in world.srv.audit()
            if a["reason"] in ("bad_csrf", "no_origin")} == {r["id"]}


def test_bad_requests_and_routes(world):
    r = shared(world)
    for step, body, words in (
            ("plan", {"form": "redo"}, "form must be one of"),     # `undo`: SPEC-0809
            ("plan", ["apply"], "JSON object"),
            ("plan", {"form": "apply", "plan_token": "x"}, "fields not allowed"),
            ("apply", {"form": "apply", "plan_token": "x", "by": "nw"}, "fields not allowed")):
        st, out = world.srv.post(url(r["id"], step), body)
        assert st == 400 and words in out["error"], (body, out)
    assert world.srv.req("GET", url(r["id"], "plan"))[0] == 405
    assert world.srv.post(url("not-an-id", "plan"), {"form": "apply"})[0] != 200
    assert status(world.cfg, r["id"]) == "open"


def test_every_request_is_audited_with_the_suggestion_id(world):
    r = shared(world)
    assert answer(world, r["id"])[0] == 200
    assert world.srv.post(url(r["id"], "plan"), {"form": "apply"})[0] == 409
    lines = world.srv.audit()
    assert [(a["action"], a["status"], a["suggestion_id"]) for a in lines] == [
        ("plan", 200, r["id"]), ("apply", 200, r["id"]), ("plan", 409, r["id"])]
    assert lines[0]["result"] == lines[1]["result"] == "ok" != lines[2]["result"]


def test_a_failed_mail_is_reported_and_the_change_stays(world):
    r = shared(world)

    def broken(*a, **k):
        raise OSError("no mailbox")

    world.mp.setattr(MB, "send", broken)
    st, out = answer(world, r["id"])
    assert st == 200 and "no mailbox" in out["mail_error"]
    assert status(world.cfg, r["id"]) == "applied" and waits(world.cfg, "SPEC-0002")


def test_dropping_a_wait_says_what_takes_its_place():
    base = {"campaign": "c", "ref": "r"}
    assert SA._changed({"edit": {"drop_wait": {**base, "add": []}}}) == "c no longer waits for r"
    assert SA._changed({"edit": {"drop_wait": {**base, "add": ["a", "b"]}}}) == (
        "c no longer waits for r and waits for a, b instead")


@pytest.mark.parametrize("form", SA.FORMS)
def test_a_record_that_turns_unreadable_at_the_write_is_a_409(world, form):
    r = made(world) if form == "undo" else shared(world)
    plan = preview(world, r["id"], form)

    def broken(*a, **k):
        raise ST.RecordError("order record unreadable: torn")

    world.mp.setattr(ST, form, broken)
    st, out = confirm(world, r["id"], plan, form)
    assert (st, out["error"], out["status"]) == (
        409, "order record unreadable: torn", "not_applied")
    assert mails(world.cfg) == []


def test_the_roadmap_document_has_no_ordering(world):
    shared(world)
    doc = world.srv.req("GET", "/api/roadmap")[2]
    assert b'"sections"' in doc and b'"ordering"' not in doc and b'"suggestions"' not in doc


def test_gathering_the_facts_reads_the_org_once_for_the_whole_computation(world):
    """The campaign-entry helper was moved out of `gather`: `gather` keeps its read-once view."""
    seen = []
    for name in ("_spec_ideas", "_entry"):
        real = getattr(OF, name)

        def spy(*a, _real=real, _name=name, **k):
            seen.append((_name, getattr(Q._READ_ONCE, "memo", None)))
            return _real(*a, **k)

        world.mp.setattr(OF, name, spy)
    OF.gather(world.cfg)
    assert {name for name, _ in seen} == {"_spec_ideas", "_entry"}
    assert all(memo is not None for _, memo in seen)
    assert all(memo is seen[0][1] for _, memo in seen)          # one view, not one per read


# ---- SPEC-0809: the form `undo` ---------------------------------------------------------------

def made(world):
    """The automatic mode's one change: SPEC-0002 now waits."""
    share_a_file(world.repo)
    world.cfg["agentic"]["ordering"] = {"mode": "auto"}
    ST.on_tick(world.cfg, SimpleNamespace(ordering_failed=None, runner_since=None))
    (change,) = ST.load(world.cfg)["changes"]
    return change


def test_undo_takes_the_change_back_as_human(world):
    rid = made(world)["id"]
    plan = preview(world, rid, "undo")
    assert plan["summary"].startswith("Undo the change to ") and plan["effects"]
    assert waits(world.cfg, "SPEC-0002")                        # a plan edits nothing
    st, out = confirm(world, rid, plan, "undo")
    assert st == 200 and out["summary"] == f"Undone: {cid(world.cfg, 'SPEC-0002')}", out
    assert waits(world.cfg, "SPEC-0002") == []
    assert campaign(world.cfg, "SPEC-0002")["after_removed"][0]["by"] == "human"
    assert status(world.cfg, rid) == "dismissed"
    assert f"undid order change {rid}" in str(mails(world.cfg))
    assert [(a["action"], a["form"], a["status"], a["suggestion_id"])
            for a in world.srv.audit()] == [("plan", "undo", 200, rid), ("apply", "undo", 200, rid)]


def test_undo_needs_the_token_of_this_form(world):
    rid = made(world)["id"]
    plan = preview(world, rid, "undo")
    st, _ = confirm(world, rid, {"plan_token": "nope"}, "undo")
    assert st != 200
    st, _ = confirm(world, rid, plan, "dismiss")
    assert st != 200 and waits(world.cfg, "SPEC-0002")


@pytest.mark.parametrize("why", ["unknown", "started", "changed"])
def test_undo_of_a_gone_or_started_change_is_refused(world, why):
    rid = made(world)["id"]
    plan = preview(world, rid, "undo")
    reason = "unknown id"
    if why == "unknown":
        rid = "ffffffffffff"
    elif why == "started":
        set_state(world.cfg, "SPEC-0002", "IMPLEMENTING")
        reason = "already started"
    else:
        nw("after", cid(world.cfg, "SPEC-0002"), "--remove", "SPEC-0001", "--yes")
        reason = "changed since nw made it"
    before = campaigns(world.cfg)
    st, out = world.srv.post(url(rid, "plan"), {"form": "undo"})
    assert st == 409 and reason in out["error"], out
    if why != "unknown":
        st, out = confirm(world, rid, plan, "undo")             # planned before it went
        assert st == 409 and reason in out["error"], out
    assert campaigns(world.cfg) == before and not mails(world.cfg)
