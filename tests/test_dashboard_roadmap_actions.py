"""SPEC-0637: the roadmap's plan / apply routes over real sockets, and the conductor's rule. The
add is twin-checked against `nw queue add --yes` on a copy of the data dir."""
import json
import shutil
import threading
from pathlib import Path

import pytest

from nightwright.agentic import mailbox as MB
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import answers as ANS
from test_agentic_e2e import SPEC_ACCEPTED, added, make_cfg, make_repo, script, write_review
from test_dashboard_answers import Srv, mask, tree
from waits import WAIT_S

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
ADD, CLOSE = "SPEC-0001", "SPEC-0002"
TICKED = SPEC_ACCEPTED.replace("- [ ]", "- [x]")


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    ticked = repo / "docs" / "specs" / "0002-ticked.md"
    ticked.write_text(TICKED.format(id=CLOSE, extra=""))
    srv = Srv(cfg)
    yield {"cfg": cfg, "repo": repo, "tmp": tmp_path, "srv": srv}
    srv.close()


def url(step, sid=ADD):
    return f"/api/roadmap/{sid}/{step}"


def preview(srv, sid=ADD, form="add"):
    st, plan = srv.post(url("plan", sid), {"form": form})
    assert st == 200, plan
    return plan


def confirm(srv, plan, sid=ADD, form="add"):
    return srv.post(url("apply", sid), {"form": form, "plan_token": plan["plan_token"]})


def specs(world):
    return {p.name: p.read_bytes() for p in (world["repo"] / "docs" / "specs").glob("*.md")}


def campaigns(cfg):
    return S.list_campaigns(cfg, include_terminal=True)


def action(srv, sid):
    doc = json.loads(srv.req("GET", "/api/roadmap")[2])
    rows = [r for s in doc["sections"] for r in s["rows"]]
    return next(r for r in rows if r["id"] == sid)["action"]


def both(fn):
    out, gate = [], threading.Barrier(2)

    def run():
        gate.wait(WAIT_S)
        out.append(fn())

    threads = [threading.Thread(target=run) for _ in range(2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(WAIT_S)
    return sorted(out, key=lambda r: r[0])


def refused(world, sid, form, plan, words, status="not_applied"):
    before, mail = tree(world["cfg"]), specs(world)
    st, out = confirm(world["srv"], plan, sid, form)
    assert (st, out["status"]) == (409, status), out
    assert words in out["error"], out
    assert tree(world["cfg"]) == before and specs(world) == mail


# ---- plan -------------------------------------------------------------------------------------

def test_a_plan_says_what_happens_and_writes_nothing(world):
    before, files = tree(world["cfg"]), specs(world)
    add = preview(world["srv"])
    assert add["summary"] == f"Add {ADD} to the queue" and add["plan_token"]
    text = "\n".join(add["effects"])
    for part in ("is created in QUEUED", "Profile balanced, priority", "cost cap", "oop limit",
                 "Base branch main.", "A slot is free."):
        assert part.lower() in text.lower(), part
    close = preview(world["srv"], CLOSE, "close")
    assert close["effects"][0] == (
        f"Sends the conductor this message: Check and close {CLOSE}: Trivial feature. Requested "
        "from the dashboard's roadmap page. Run /nw-verify and answer this message.")
    assert "does not change now" in close["effects"][1] and "/nw-verify" in close["effects"][2]
    assert tree(world["cfg"]) == before and specs(world) == files


@pytest.mark.parametrize("total,sentence", [
    (1, "A slot is free."), (0, "All slots are busy, so it waits for a free one.")])
def test_an_add_plan_carries_the_slots_of_its_sentence(world, monkeypatch, total, sentence):
    """SPEC-0724: and a close plan has neither."""
    from nightwright.agentic import queue as Q
    monkeypatch.setattr(Q, "slots_for", lambda *a: total)
    add = preview(world["srv"])
    assert add["slots"] == {"total": total, "busy": 0, "free": total}
    assert sentence in add["effects"]
    assert "slots" not in preview(world["srv"], CLOSE, "close")


def test_a_slot_taken_after_the_preview_keeps_the_token(world, monkeypatch):
    """SPEC-0724: the counts are no part of the plan token."""
    from nightwright.agentic import queue as Q
    cfg = world["cfg"]
    monkeypatch.setattr(Q, "slots_for", lambda *a: 1)
    plan = preview(world["srv"])
    assert plan["slots"]["free"] == 1
    S.create_campaign(cfg, {
        "id": "SPEC-0099-other", "state": "IMPLEMENTING", "spec_id": "SPEC-0099",
        "slot": {"since": "2026-01-01T00:00:00+00:00"},
        "project": "Meta-Tools",
        "repo": {"root": str(world["repo"]), "base": "main", "branch": "nw/other"}})
    assert Q.slot_counts(cfg)["free"] == 0
    st, out = confirm(world["srv"], plan)
    assert st == 200, out


@pytest.mark.parametrize("extra,line", [
    ({"split": {"parts": [{"title": "A"}, {"title": "B"}]}}, "into these parts: A; B."),
    ({"revision": {"pending": True}}, "spec writer first amends"),
    ({"revision": {"findings": []}}, "implementer gets the review findings"),
])
def test_the_add_effects_name_split_revision_and_a_full_queue(world, monkeypatch, extra, line):
    from nightwright.agentic import queue as Q
    real = Q.plan_add
    monkeypatch.setattr(Q, "plan_add", lambda *a, **k: {**real(*a, **k), **extra})
    monkeypatch.setattr(Q, "slots_for", lambda *a: 0)
    text = "\n".join(preview(world["srv"])["effects"])
    assert line in text and "All slots are busy" in text


# ---- one row for an add (SPEC-0735) -----------------------------------------------------------

def counted(monkeypatch, *names):
    """The names of the calls made to each `(module, name)`, in order."""
    calls = []
    for mod, name in names:
        def fn(*a, _real=getattr(mod, name), _name=name, **k):
            calls.append(_name)
            return _real(*a, **k)

        monkeypatch.setattr(mod, name, fn)
    return calls


def test_an_add_reads_one_row_scans_once_and_asks_for_one_plan(world, monkeypatch):
    from nightwright.agentic import queue as Q
    S.create_campaign(world["cfg"], {
        "id": "SPEC-0099-other", "state": "IMPLEMENTING", "spec_id": "SPEC-0099",
        "slot": {"since": "2026-01-01T00:00:00+00:00"},
        "project": "Meta-Tools",
        "repo": {"root": str(world["repo"]), "base": "main", "branch": "nw/other"}})
    calls = counted(monkeypatch, (RV, "build"), (Q, "backlog_view"), (Q, "plan_add"), (S, "_entries"))
    plan = preview(world["srv"])
    assert sorted(calls) == ["_entries", "plan_add"], calls
    calls.clear()
    st, out = confirm(world["srv"], plan)
    assert st == 200, out
    assert calls.count("plan_add") == 1 and not {"build", "backlog_view"} & set(calls), calls


@pytest.mark.parametrize("error,words", [
    (ValueError("no spec review"), "no spec review"), (SystemExit("no such project"),
     "no such project"), (RuntimeError(), "RuntimeError")])
def test_a_plan_add_error_is_a_409_with_its_text(world, monkeypatch, error, words):
    from nightwright.agentic import queue as Q

    def boom(*a, **k):
        raise error

    monkeypatch.setattr(Q, "plan_add", boom)
    for step, body in (("plan", {"form": "add"}), ("apply", {"form": "add", "plan_token": "1.x"})):
        st, out = world["srv"].post(url(step), body)
        assert (st, out["status"], out["error"]) == (409, "not_applied", words), out


# ---- add --------------------------------------------------------------------------------------

def test_an_add_leaves_what_the_cli_leaves_and_mails_once(world, monkeypatch):
    cfg = world["cfg"]
    shutil.copytree(cfg["data_dir"], world["tmp"] / "twin")
    twin = {**cfg, "data_dir": str(world["tmp"] / "twin")}
    st, out = confirm(world["srv"], preview(world["srv"]))
    assert st == 200 and "mail_error" not in out, out
    cid = out["campaign"]
    assert out["summary"] == f"Added to queue as {cid}"
    other = added(twin, monkeypatch)

    def left(c, i):
        text = json.dumps([S.read_state(c, i), S.read_ledger(c, i)]).replace(i, "<cid>")
        return mask(json.loads(text.replace(c["data_dir"], "<data>")))

    assert left(cfg, cid) == left(twin, other)
    mail = MB.read_inbox(cfg, "conductor")
    assert [(m["from"], m["kind"], m["campaign"]) for m in mail] == [("human", "info", cid)]
    assert [a["result"] for a in world["srv"].audit()] == ["ok", "ok"]
    assert world["srv"].audit()[-1]["spec_id"] == ADD


def test_two_confirms_add_one_campaign(world):
    plan = preview(world["srv"])
    first, second = both(lambda: confirm(world["srv"], plan))
    assert (first[0], second[0]) == (200, 409), (first, second)
    assert second[1]["status"] == "not_applied"
    assert len(campaigns(world["cfg"])) == 1 and len(MB.read_inbox(world["cfg"], "conductor")) == 1


def test_a_mail_failure_keeps_the_campaign(world, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")

    plan = preview(world["srv"])
    monkeypatch.setattr(MB, "send", boom)
    st, out = confirm(world["srv"], plan)
    assert st == 200 and "disk full" in out["mail_error"], out
    assert [c["id"] for c in campaigns(world["cfg"])] == [out["campaign"]]


# ---- close ------------------------------------------------------------------------------------

def test_two_confirms_send_one_request_and_change_no_spec(world):
    cfg, files = world["cfg"], specs(world)
    plan = preview(world["srv"], CLOSE, "close")
    first, second = both(lambda: confirm(world["srv"], plan, CLOSE, "close"))
    assert (first[0], second[0]) == (200, 409), (first, second)
    assert first[1] == {"summary": "Request sent to the conductor"}
    assert "not answered yet" in second[1]["error"]
    mail = MB.read_inbox(cfg, "conductor")
    assert [(m["from"], m["kind"], m["campaign"], m["needs_reply"]) for m in mail] == \
        [("human", "request", None, True)]
    assert mail[0]["text"].startswith(f"{RV.CLOSE_REQUEST}{CLOSE}:")
    assert specs(world) == files and campaigns(cfg) == []


def test_the_sent_mark_survives_a_restart_and_gives_way_to_the_answer(world):
    cfg, s = world["cfg"], world["srv"]
    s.srv.cache.roadmap.refresh_s = 3600            # only an expiry shows the write
    assert action(s, CLOSE)["requested_at"] is None
    assert confirm(s, preview(s, CLOSE, "close"), CLOSE, "close")[0] == 200
    sent = MB.read_inbox(cfg, "conductor")[-1]
    assert action(s, CLOSE) == {"kind": "close", "requested_at": sent["ts"], "answer": None}
    again = Srv(cfg)
    try:
        assert action(again, CLOSE)["requested_at"] == sent["ts"]
        MB.send(cfg, to="human", frm="conductor", kind="answer", re=sent["id"], text="one box open")
        again.srv.cache.roadmap.expire()
        got = action(again, CLOSE)
        assert got["requested_at"] is None and got["answer"]["text"] == "one box open"
    finally:
        again.close()


def test_a_request_not_stored_is_a_500_and_an_unwoken_conductor_is_not(world, monkeypatch):
    s, real = world["srv"], MB.send

    def lost(*a, **k):
        raise OSError("disk full")

    plan = preview(s, CLOSE, "close")
    monkeypatch.setattr(MB, "send", lost)
    st, out = confirm(s, plan, CLOSE, "close")
    assert st == 500 and "not sent" in out["error"], out

    def unwoken(*a, **k):
        real(*a, **k)
        raise OSError("no wake")

    monkeypatch.setattr(MB, "send", unwoken)
    st, out = confirm(s, plan, CLOSE, "close")
    assert st == 200 and "no wake" in out["mail_error"], out
    assert len(MB.read_inbox(world["cfg"], "conductor")) == 1


# ---- refusals ---------------------------------------------------------------------------------

def test_apply_refuses_when_a_campaign_appeared(world, monkeypatch):
    plan = preview(world["srv"])
    added(world["cfg"], monkeypatch)
    refused(world, ADD, "add", plan, "live campaign")


@pytest.mark.parametrize("old,new,words", [
    ("owner: t\n", "owner: t\ndepends_on: [SPEC-0002]\n", "still needs SPEC-0002"),
    ("status: accepted", "status: draft", "is draft, not accepted"),
    ("status: accepted", "status: done", "finished or gone"),
])
def test_apply_refuses_after_the_spec_changed(world, old, new, words):
    plan = preview(world["srv"])
    path = world["repo"] / "docs" / "specs" / "0001-trivial.md"
    path.write_text(path.read_text().replace(old, new))
    before = tree(world["cfg"])
    st, out = confirm(world["srv"], plan)
    assert st == 409 and words in out["error"], out
    assert tree(world["cfg"]) == before


@pytest.mark.parametrize("sid,form,name", [
    (ADD, "add", "0001-trivial.md"), (CLOSE, "close", "0002-ticked.md"),
])
def test_the_token_is_bound_to_the_spec_text(world, sid, form, name):
    """Only the body changes, so every condition still holds and the token alone refuses."""
    plan = preview(world["srv"], sid, form)
    path = world["repo"] / "docs" / "specs" / name
    path.write_text(path.read_text().replace("run the gates", "run all the gates"))
    if form == "add":                               # reviews are keyed by the text's sha
        write_review(world["cfg"], path, sid)
    refused(world, sid, form, plan, "preview it again", "changed")
    assert MB.read_inbox(world["cfg"], "conductor") == [] and campaigns(world["cfg"]) == []


def test_the_token_covers_the_short_title_line(world):
    """SPEC-0638: the name voids no review, but the preview was of another file."""
    plan = preview(world["srv"])
    path = world["repo"] / "docs" / "specs" / "0001-trivial.md"
    path.write_text(path.read_text().replace("---\n", "---\nshort_title: Trivial\n", 1))
    refused(world, ADD, "add", plan, "preview it again", "changed")


def test_apply_refuses_a_changed_plan_value_and_a_bad_or_expired_token(world, monkeypatch):
    s, cfg = world["srv"], world["cfg"]
    plan = preview(s)
    cfg["agentic"]["profiles"]["balanced"]["loop_max"] = 9
    refused(world, ADD, "add", plan, "preview it again", "changed")
    for token in ("1.x", "nonsense"):
        refused(world, ADD, "add", {"plan_token": token}, "preview it again", "changed")
    refused(world, CLOSE, "close", preview(s), "preview it again", "changed")   # another spec's
    monkeypatch.setattr(ANS, "PLAN_TTL_S", -5.0)
    refused(world, ADD, "add", preview(s), "expired", "plan_expired")


@pytest.mark.parametrize("sid,form,words", [
    ("SPEC-0999", "add", "finished or gone"), (CLOSE, "add", "fully ticked"),
    (ADD, "close", "not fully ticked"),
])
def test_both_routes_give_the_reason(world, sid, form, words):
    for step, body in (("plan", {"form": form}), ("apply", {"form": form, "plan_token": "1.x"})):
        st, out = world["srv"].post(url(step, sid), body)
        assert (st, out["status"]) == (409, "not_applied") and words in out["error"], out


def test_both_routes_keep_the_write_checks_and_audit(world):
    s, before = world["srv"], tree(world["cfg"])
    body = {"form": "add"}
    for step in ("plan", "apply"):
        assert s.post(url(step), body, csrf=False)[0] == 403
        assert s.post(url(step), body, {"Origin": "http://evil.example"})[0] == 403
        assert s.post(url(step), body, ctype=False)[0] == 415
        assert s.post(url(step), b"not json")[0] == 400
        assert s.post(url(step), {"form": "add", "priority": 1})[0] == 400
        assert s.post(url(step), {"form": "abandon"})[0] == 400
        assert s.req("GET", url(step))[0] == 405
    assert s.post(url("plan"), {"form": "add", "plan_token": "x"})[0] == 400
    assert s.post(url("apply"), body)[0] == 400
    assert tree(world["cfg"]) == before
    lines = s.audit()
    assert len(lines) == 16 and {a["action"] for a in lines} == {"plan", "apply", "refused"}
    assert {a["spec_id"] for a in lines if a["action"] != "refused"} == {ADD}


def test_both_routes_refuse_a_denied_identity(world, monkeypatch):
    s = world["srv"]
    monkeypatch.setattr(s.srv.RequestHandlerClass, "identity", lambda self, **k: None)
    for step in ("plan", "apply"):
        st, out = s.post(url(step), {"form": "add"})
        assert (st, out["reason"]) == (403, "identity")
    assert campaigns(world["cfg"]) == []


def test_the_workflow_doc_names_both_actions():
    text = " ".join((ROOT / "docs" / "WORKFLOW.md").read_text().split())
    assert "Add to queue" in text and "Ask the conductor to check and close" in text


# ---- the conductor's rule ---------------------------------------------------------------------

def test_the_skill_says_how_to_handle_a_close_request():
    text = (ROOT / "skills" / "nw-conduct" / "SKILL.md").read_text()
    row = next(x for x in text.splitlines() if x.startswith("| `message.close_check` |"))
    for part in (f"`{RV.CLOSE_REQUEST}`", "nw mailbox send --to human --kind answer --re",
                 "nw queue merge <branch> --by conductor --docs-only --note 'close request",
                 "--yes", "--strict --file", "`MERGED`", "set `done` if the audit passes",
                 "abandon the merge campaign"):
        assert part in row, part
    assert text.index("| `message.close_check`") < text.index("| `message.human_order`")
    assert "`merge.note` starts `close request `" in text
