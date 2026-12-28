"""SPEC-0629: the parked campaign's `handover` block and its plan / apply routes over real sockets.
Resume and abandon are twin-checked against `nw queue resume|abandon --yes` on a copy of the data
dir. Also the gate's entry to tests/js/parked.test.js (`app.js`, `parked.test.js`)."""
import copy
import datetime as dt
import json
import re
import shutil
import subprocess
from pathlib import Path

import pytest

from fixtures import dashboard_data as F
from nightwright.agentic import git_net as GN
from nightwright.agentic import mailbox as MB
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import answers as ANS
from nightwright.agentic.dashboard import campaign as CP
from nightwright.agentic.dashboard import parked as PK
from test_dashboard_answers import Srv, cfg_for, mask, nw, tree
from waits import WAIT_S

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
CID, BUSY = "SPEC-0961-20261104-a001", "SPEC-0962-20261104-a002"
PARK = {"reason": "loop_exhausted", "detail": "3/3 implement loops used", "resume_to": "IMPLEMENTING"}


BRIEF = "What the campaign parked on, still to be fixed: " + PARK["detail"]


def seed(root):
    cfg = cfg_for(root)
    now = dt.datetime.now().astimezone()
    F._campaign(cfg, CID, "PARKED", now, park=dict(PARK), last_review=F.review(),
                counters={"loops": 3, "runs": 9, "parks": 1})
    F._campaign(cfg, BUSY, "IMPLEMENTING", now)
    F._ledger(cfg, CID, now, "REVIEWING", "PARKED")
    return cfg


@pytest.fixture
def world(tmp_path):
    cfg = seed(tmp_path / "a")
    shutil.copytree(tmp_path / "a" / "data", tmp_path / "b" / "data")
    srv = Srv(cfg)
    yield {"cfg": cfg, "twin": cfg_for(tmp_path / "b"), "srv": srv}
    srv.close()


def url(step, cid=CID):
    return f"/api/campaigns/{cid}/{step}"


def act(srv, body):
    st, plan = srv.post(url("plan"), body)
    assert st == 200, plan
    return (*srv.post(url("apply"), {**body, "plan_token": plan["plan_token"]}), plan)


def left(cfg):
    st = mask(copy.deepcopy(S.read_state(cfg, CID)))
    return st, mask(S.read_ledger(cfg, CID))


@pytest.mark.parametrize("body,args,state", [
    ({"form": "resume", "mode": "continue"}, ["resume", CID, "--note", BRIEF], "IMPLEMENTING"),
    ({"form": "resume", "mode": "review"}, ["resume", CID, "--to", "REVIEWING"], "REVIEWING"),
    ({"form": "resume", "mode": "fresh", "note": "only the majors", "raise_cap": 20},
     ["resume", CID, "--reset-loops", "--note", BRIEF + "\n\nonly the majors", "--raise-cap", "20"],
     "IMPLEMENTING"),
    ({"form": "abandon", "keep_worktree": True}, ["abandon", CID, "--keep-worktree"], "ABANDONED"),
    ({"form": "abandon"}, ["abandon", CID], "ABANDONED"),
])
def test_an_action_leaves_what_the_cli_leaves(world, monkeypatch, body, args, state):
    st, out, _ = act(world["srv"], body)
    assert st == 200, out
    assert out["state"] == state and "mail_error" not in out
    nw(world["twin"], monkeypatch, "queue", *args, "--yes")
    (dash, dash_log), (cli, cli_log) = left(world["cfg"]), left(world["twin"])
    # SPEC-0795: of the dashboard's note only the typed part is the human's; a CLI `--note` is
    # the human's as a whole
    typed = body.get("note")
    assert dash.pop("human_notes", None) == (typed and [{"by": "human", "text": typed}])
    cli.pop("human_notes", None)
    assert (dash, dash_log) == (cli, cli_log)
    mail = MB.read_inbox(world["cfg"], "conductor")
    assert [(m["from"], m["kind"], m["campaign"]) for m in mail] == [("human", "info", CID)]
    assert not mail[0]["needs_reply"]


def test_a_plan_writes_nothing_and_says_what_happens(world):
    before = tree(world["cfg"])
    st, out = world["srv"].post(url("plan"), {"form": "resume", "mode": "fresh", "raise_cap": 25})
    assert st == 200 and out["summary"] == "Resume this campaign"
    assert "The fix-loop count goes back to 0." in out["effects"]
    assert "The cost cap becomes $25.00." in out["effects"]
    assert tree(world["cfg"]) == before


def test_apply_needs_the_token_of_that_exact_request(world):
    s, body = world["srv"], {"form": "resume", "mode": "continue"}
    before = tree(world["cfg"])
    tok = s.post(url("plan"), body)[1]["plan_token"]
    assert s.post(url("apply"), body)[0] == 400
    for bad in ({**body, "plan_token": "1.x"}, {**body, "mode": "fresh", "plan_token": tok},
                {"form": "abandon", "plan_token": tok}):
        st, out = s.post(url("apply"), bad)
        assert (st, out["reason"]) == (409, "bad_plan_token")
    assert tree(world["cfg"]) == before


def test_an_expired_or_overtaken_plan_is_refused(world):
    cfg, s, body = world["cfg"], world["srv"], {"form": "resume", "mode": "continue"}
    me = ANS.Identity("local", "local", "127.0.0.1")
    old = PK.plan(cfg, CID, body, me, s.srv.csrf, now=1000.0)["plan_token"]
    with pytest.raises(ANS.Refusal) as e:
        PK.apply(cfg, CID, {**body, "plan_token": old}, me, s.srv.csrf)
    assert (e.value.status, e.value.body["status"]) == (409, "plan_expired")
    tok = s.post(url("plan"), body)[1]["plan_token"]
    assert act(s, body)[0] == 200                      # someone else resumed it first
    before = tree(cfg)
    st, out = s.post(url("apply"), {**body, "plan_token": tok})
    assert (st, out["status"]) == (409, "not_parked")
    assert s.post(url("plan", BUSY), body)[0] == 409
    assert s.post(url("plan", "SPEC-0000-none"), body)[0] == 404
    assert tree(cfg) == before


@pytest.mark.parametrize("body", [
    None, [], {}, {"form": "merge"}, {"form": ["resume"]}, {"form": "resume"},
    {"form": "resume", "mode": "CLOSING"}, {"form": "resume", "mode": "continue", "text": "x"},
    {"form": "resume", "mode": "continue", "raise_cap": 5},           # below the current 10
    {"form": "resume", "mode": "continue", "raise_cap": True},
    {"form": "resume", "mode": "continue", "raise_cap": float("nan")},
    {"form": "resume", "mode": "continue", "raise_cap": 10 ** 400},
    {"form": "resume", "mode": "continue", "note": "\ud800"},
    {"form": "resume", "mode": "continue", "note": "x" * 2001},
    {"form": "abandon", "keep_worktree": "yes"}, {"form": "ask", "text": "hi"}])
def test_a_malformed_plan_is_a_400(world, body):
    st, out = world["srv"].post(url("plan"), body)
    assert st == 400 and out["error"]


def test_both_routes_keep_the_write_checks(world):
    s, before = world["srv"], tree(world["cfg"])
    body = {"form": "ask", "text": "hello"}
    for step in ("plan", "apply"):
        assert s.post(url(step), body, csrf=False)[0] == 403
        assert s.post(url(step), body, {"Origin": "http://evil.example"})[0] == 403
        assert s.post(url(step), body, ctype=False)[0] == 415
        assert s.req("GET", url(step))[0] == 405
    assert tree(world["cfg"]) == before
    refused = [a for a in s.audit() if a["reason"] == "bad_csrf"]
    assert refused and all(a["campaign"] == CID for a in refused)


def test_ask_mails_the_conductor_and_moves_nothing(world):
    before = left(world["cfg"])
    st, out = world["srv"].post(url("apply"), {"form": "ask", "text": " Is this worth another loop? "})
    assert (st, out["summary"]) == (200, "Sent to the conductor")
    m, = MB.read_inbox(world["cfg"], "conductor")
    assert (m["from"], m["kind"], m["campaign"], m["text"], m["needs_reply"]) == \
        ("human", "request", CID, "Is this worth another loop?", True)
    assert left(world["cfg"]) == before
    assert world["srv"].audit()[-1]["action"] == "apply"


@pytest.mark.parametrize("form,lifted", [("resume", True), ("abandon", False)])
def test_the_pages_resume_lifts_a_refused_sign_in(world, monkeypatch, form, lifted):
    """SPEC-0859: the human's resume, and nothing else on this page."""
    seen = []
    monkeypatch.setattr(GN, "human_resumed", lambda cfg, cid: seen.append(cid))
    body = {"form": form, **({"mode": "continue"} if form == "resume" else {})}
    st, out, _ = act(world["srv"], body)
    assert st == 200, out
    assert seen == ([CID] if lifted else [])


def test_a_failed_mail_does_not_undo_the_resume(world, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("disk full")
    monkeypatch.setattr(MB, "send", boom)
    st, out, _ = act(world["srv"], {"form": "resume", "mode": "continue"})
    assert st == 200 and "disk full" in out["mail_error"]
    assert S.read_state(world["cfg"], CID)["state"] == "IMPLEMENTING"


def test_handover_says_whose_move_it_is(world):
    cfg = world["cfg"]
    assert CP.build(cfg, BUSY)["handover"] is None
    h = CP.build(cfg, CID)["handover"]
    assert (h["waits_on"], h["decision"], h["word"], h["loops"]) == ("conductor", None, None, 3)
    assert h["modes"] == ["continue", "review", "fresh"]
    S.append_event(cfg, CID, "review_outcome", {"loop": 3, "score": 16, "pass_score": 80,
                                                "major": 3, "must_fix": 0, "outcome": "fix"})
    S.append_event(cfg, CID, "note", {"text": "decision wait: leave it", "author": "conductor",
                                      "decision": {"seq": 1, "kind": "wait", "rule": "x",
                                                   "waits_on": "steward"}})
    later = (dt.datetime.now().astimezone() + dt.timedelta(minutes=1)).isoformat(timespec="seconds")
    box = MB._inbox_path(cfg, "conductor")
    rows = [("steward:Meta-Tools", CID, "2020-01-01T00:00:00+00:00", "before the park"),
            ("steward:Meta-Tools", CID, later, "the human decides"),
            ("steward:Meta-Tools", BUSY, later, "another campaign")]
    box.parent.mkdir(parents=True, exist_ok=True)
    box.write_text("".join(json.dumps({"seq": i, "from": f, "campaign": c, "ts": t, "text": x,
                                       "kind": "answer"}) + "\n"
                           for i, (f, c, t, x) in enumerate(rows, 1)))
    h = CP.build(cfg, CID)["handover"]
    assert (h["waits_on"], h["decision"]["kind"], h["word"]["text"]) == \
        ("steward", "wait", "the human decides")            # SPEC-0704: never "you"
    assert h["rounds"] == [{"loop": 3, "score": 16, "pass_score": 80, "major": 3, "must_fix": 0}]


def test_a_question_that_landed_without_waking_anyone_is_not_reported_unsent(world, monkeypatch):
    def boom(*a, **k):
        raise OSError("events.jsonl")
    monkeypatch.setattr(MB.E, "append", boom)
    st, out = world["srv"].post(url("apply"), {"form": "ask", "text": "hello"})
    assert st == 200 and "events.jsonl" in out["mail_error"]
    assert len(MB.read_inbox(world["cfg"], "conductor")) == 1


def test_a_question_needs_a_parked_campaign(world):
    assert world["srv"].post(url("apply", BUSY), {"form": "ask", "text": "hello"})[0] == 409
    assert MB.read_inbox(world["cfg"], "conductor") == []


@pytest.mark.parametrize("change", [
    lambda st: st["park"].update(detail="stop now"),
    lambda st: st.update(state="WAITING", park=None, waiting={"resume_to": "GATING"})])
def test_a_change_after_the_preview_stops_the_write(world, change):
    """Also one that lands after the first look, just before the lock."""
    cfg, s, body = world["cfg"], world["srv"], {"form": "abandon"}
    me = ANS.Identity("local", "local", "127.0.0.1")
    tok = PK.plan(cfg, CID, body, me, s.srv.csrf)["plan_token"]
    real, seen = CP.read_state, []

    def read(c, cid):
        out = real(c, cid)
        if not seen:
            seen.append(1)
            st = S.read_state(c, cid)
            change(st)
            S.write_state(c, cid, st)
        return out
    with pytest.MonkeyPatch.context() as mp:
        mp.setattr(CP, "read_state", read)
        with pytest.raises(ANS.Refusal) as e:
            PK.apply(cfg, CID, {**body, "plan_token": tok}, me, s.srv.csrf)
    assert e.value.status == 409 and S.read_state(cfg, CID)["state"] != "ABANDONED"


def test_the_token_is_bound_to_the_time_of_the_state_and_to_the_caller(world):
    cfg, csrf, body = world["cfg"], world["srv"].srv.csrf, {"form": "resume", "mode": "continue"}
    a, b = ANS.Identity("ann@x", "phone", "100.1.1.1"), ANS.Identity("bob@x", "pc", "100.1.1.2")
    tok = PK.plan(cfg, CID, body, a, csrf)["plan_token"]
    before = tree(cfg)
    with pytest.raises(ANS.Refusal):
        PK.apply(cfg, CID, {**body, "plan_token": tok}, b, csrf)
    assert tree(cfg) == before
    p = S.campaign_dir(cfg, CID) / "state.json"
    p.write_text(json.dumps({**json.loads(p.read_text()), "updated_at": "2030-01-01T00:00:00+00:00"}))
    with pytest.raises(ANS.Refusal) as e:
        PK.apply(cfg, CID, {**body, "plan_token": tok}, a, csrf)
    assert (e.value.status, e.value.body["status"]) == (409, "changed")


def test_a_second_park_within_the_same_second_is_another_park(world):
    """`updated_at` has whole seconds, so the token is bound to the park itself too."""
    cfg, s, body = world["cfg"], world["srv"], {"form": "abandon"}
    tok = s.post(url("plan"), body)[1]["plan_token"]
    p = S.campaign_dir(cfg, CID) / "state.json"
    st = json.loads(p.read_text())
    st["park"]["detail"] = "stop now"
    p.write_text(json.dumps(st))
    assert s.post(url("apply"), {**body, "plan_token": tok})[0] == 409
    assert S.read_state(cfg, CID)["state"] == "PARKED"


def test_an_unexpected_error_is_a_json_500_and_audited(world, monkeypatch):
    from nightwright.agentic import queue as Q

    def boom(*a, **k):
        raise RuntimeError("git broke")
    monkeypatch.setattr(Q, "apply_abandon", boom)
    st, out, _ = act(world["srv"], {"form": "abandon"})
    assert st == 500 and "git broke" in out["error"]
    assert world["srv"].audit()[-1]["status"] == 500


def test_the_default_abandon_says_it_deletes_the_worktree(world, tmp_path):
    cfg, wt = world["cfg"], tmp_path / "wt"
    wt.mkdir()
    st = S.read_state(cfg, CID)
    st["repo"]["worktree"] = str(wt)
    S.write_state(cfg, CID, st)
    gone = "The worktree and any uncommitted changes in it are deleted."
    assert gone in world["srv"].post(url("plan"), {"form": "abandon"})[1]["effects"]
    kept = world["srv"].post(url("plan"), {"form": "abandon", "keep_worktree": True})[1]["effects"]
    assert gone not in kept and "The worktree stays on disk." in kept


def test_an_open_question_is_named_before_it_is_withdrawn(world, monkeypatch):
    cfg = world["cfg"]
    nw(cfg, monkeypatch, "queue", "escalate", "--yes", BUSY, "--question", "Ship it?", "--option",
       "yes", "--topic", "scope")
    h = CP.build(cfg, BUSY)["handover"]
    assert h["waits_on"] == "you" and h["question"] == {"id": "ESC-0001", "text": "Ship it?"}
    st, out = world["srv"].post(url("plan", BUSY), {"form": "resume", "mode": "continue"})
    assert st == 200
    assert "Withdraws the open question ESC-0001 without an answer: Ship it?" in out["effects"]


def test_a_spent_cap_is_pointed_out(world):
    st = S.read_state(world["cfg"], CID)
    st["cost"].update(total_usd=50.0)
    S.write_state(world["cfg"], CID, st)
    say = lambda **kw: " ".join(world["srv"].post(                              # noqa: E731
        url("plan"), {"form": "resume", "mode": "continue", **kw})[1]["effects"])
    assert "It has spent $50.00 of a $10.00 cap" in say()
    assert "expect it to stop" not in say(raise_cap=60)


WAIT_STEWARD = {"kind": "wait", "by": "conductor", "waits_on": "steward"}
WAIT_Q, WAIT_C = {"kind": "wait", "by": "queue"}, {"kind": "wait", "by": "conductor"}


@pytest.mark.parametrize("park,decision,who", [
    ({"reason": "cost_cap", "auto": {"rule": "r", "resume_at": None}}, WAIT_Q, "queue"),
    ({"reason": "cost_cap"}, WAIT_Q, "conductor"), ({"reason": "human"}, WAIT_C, "conductor"),
    ({"reason": "loop_exhausted"}, WAIT_C, "conductor"),
    ({"reason": "loop_exhausted"}, WAIT_STEWARD, "steward"), ({"reason": "restart"}, WAIT_STEWARD, "you"),
    ({"reason": "loop_exhausted", "park_request": {"by": "human"}}, WAIT_STEWARD, "you"), ({"reason": "loop_exhausted"}, None, "conductor"),
    ({"reason": "main_not_on_base"}, None, "you")])
def test_whose_move(park, decision, who):
    assert PK.waits_on(park, decision) == who


def test_the_last_review_is_the_last_finished_one():
    def f(title, sev="major"):
        return {"type": "finding", "title": title, "severity": sev, "files": []}

    def to(state):
        return {"type": "transition", "to": state}
    ev = [to("REVIEWING"), f("old"), {"type": "review_outcome"}, to("PARKED"), to("IMPLEMENTING"),
          to("REVIEWING"), f("cost unknown", "info"), f("new"), {"type": "review_outcome"},
          to("IMPLEMENTING"), f("gate broke")]
    key = lambda t: PK.followups.finding_key("SPEC-1", t, [])                   # noqa: E731
    assert PK.last_review_keys({"spec_id": "SPEC-1"}, ev) == [key("new")]
    assert PK.last_review_keys({"spec_id": "SPEC-1"}, ev[:2]) == []


def test_the_card_under_node():
    node = shutil.which("node")
    assert node, "node is required to run tests/js/parked.test.js"
    r = subprocess.run([node, "--test", str(ROOT / "tests" / "js" / "parked.test.js")], cwd=ROOT,
                       capture_output=True, text=True, timeout=WAIT_S)
    assert r.returncode == 0, f"node --test parked.test.js failed:\n{r.stdout}\n{r.stderr}"
    assert re.search(r"skipped\s+0\b", r.stdout) and re.search(r"pass\s+18\b", r.stdout)
