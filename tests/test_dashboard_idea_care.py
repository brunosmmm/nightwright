"""SPEC-0894: what nw did to an idea, in the ideas document and as the Ideas page's Undo, Close and
Keep open. SPEC-0898: its proposals there, with Accept and Reject."""

import datetime as dt
import json

import pytest

from nightwright import explore as EX
from nightwright import idea_origin as IO
from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright.agentic import idea_care as IC
from nightwright.agentic import idea_sort as IS
from nightwright.agentic.dashboard import answers as ANS
from nightwright.agentic.dashboard import ideas as IDS
from nightwright.agentic.dashboard import ideas_build as BUILD

from suggest_support import PROJECT, idea, spec
from test_dashboard_answers import Srv, tree
from test_idea_care import age, checked, env, is_open, live_campaign, log, prop, task
from test_idea_sort import epic, seed

pytestmark = pytest.mark.fast

DECIDED = "Decided by: a person on the Ideas page\nCarried out by: a person"


@pytest.fixture(autouse=True)
def _person(monkeypatch):
    for name in ("NW_AGENTIC_RUNNER", "NW_PERSONA", "NW_PERSONA_RUN", "NW_MAILBOX_ADDR",
                 "CLAUDE_CODE_SESSION_ID", "CLAUDECODE"):
        monkeypatch.delenv(name, raising=False)


def today():
    return dt.date.today().isoformat()


def made(tmp_path):
    """A closed idea (verdict), an asked one, a plainly checked one."""
    repo, cfg = env(tmp_path)
    spec(repo, "0003", status="done")
    ids = {"closed": idea(cfg, "built already", state="INCUBATE"),
           "asked": idea(cfg, "half built"), "checked": idea(cfg, "still wanted")}
    checked(cfg, repo, ids["closed"])
    checked(cfg, repo, ids["asked"], "partly_built")
    checked(cfg, repo, ids["checked"], "still_wanted")
    return repo, cfg, ids


def document(cfg):
    ORG.invalidate_tasks_cache()
    return BUILD.build(cfg)


def cares(doc):
    return {r["id"]: r["care"] for r in doc["list"]["ideas"]}


@pytest.fixture
def world(tmp_path):
    repo, cfg, ids = made(tmp_path)
    srv = Srv(cfg)
    yield {"repo": repo, "cfg": cfg, "srv": srv, **ids}
    srv.close()


def post(world, step, iid, body, **kw):
    return world["srv"].post(f"/api/care/{iid}/{step}", body, **kw)


def preview(world, iid, form):
    st, out = post(world, "plan", iid, {"form": form})
    assert st == 200, out
    return out


def confirm(world, iid, form, plan):
    return post(world, "apply", iid, {"form": form, "plan_token": plan["plan_token"]})


def refused(world, iid, form, words):
    before = tree(world["cfg"])
    for step, body in (("plan", {}), ("apply", {"plan_token": "1.x"})):
        st, out = post(world, step, iid, {"form": form, **body})
        assert (st, out["status"]) == (409, "not_applied"), out
        assert words in out["error"] and "plan_token" not in out, out
    assert tree(world["cfg"]) == before


# ---- the document -----------------------------------------------------------------------------

def test_rows_and_details_say_what_nw_did(tmp_path):
    _repo, cfg, ids = made(tmp_path)
    doc = document(cfg)
    got = cares(doc)
    assert got[ids["closed"]]["closed"] == {
        "date": today(), "text": f"Closed by nw on {today()}: already built by SPEC-0003"}
    assert got[ids["closed"]]["ask"] is None
    ask = got[ids["asked"]]["ask"]
    assert (ask["date"], ask["class"], ask["evidence"]) == (today(), "partly built", "seen")
    assert got[ids["asked"]]["closed"] is None
    assert got[ids["checked"]] == {"closed": None, "ask": None, "proposals": [],
                                   "checked": {"date": today(), "class": "still wanted"}}
    for iid, care in got.items():
        assert doc["details"][iid]["care"] == care
    for key, part in (("closed", "closed"), ("asks", "ask")):     # the lists of `nw idea care`
        assert [i for i, c in got.items() if c != "none" and c[part]] == [
            row["idea"] for row in IC.view(cfg)[key]]


def test_the_date_of_a_question_and_unreadable_stamps(tmp_path):
    _repo, cfg, ids = made(tmp_path)
    iid = ids["asked"]
    OW.set_property(cfg, task(cfg, iid), "NW_CHECKED", "nonsense")
    OW.set_property(cfg, task(cfg, iid), "NW_CARE", "nw | x | 2026-01-02 | by | none | none")
    care = cares(document(cfg))[iid]
    assert care["checked"] is None and care["ask"]["date"] == "2026-01-02"
    OW.clear_property(cfg, task(cfg, iid), "NW_CARE")
    assert cares(document(cfg))[iid]["ask"]["date"] == "none"
    assert [IC.ask_class(v) for v in ("already_built", "partly_built", "outdated", "unclear",
                                      "postmerge-settled", "leftovers-settled")] == [
        "already built", "partly built", "outdated", "unclear", "settled", "settled"]


def test_a_writers_close_and_a_lost_reason(tmp_path):
    repo, cfg = env(tmp_path)
    spec(repo, "0003", status="done", extra=f"updated: {today()}\n")
    iid = idea(cfg, "synced")
    OW.set_property(cfg, task(cfg, iid), "SPEC", "SPEC-0003")
    before = IC.snapshot(task(cfg, iid))
    EX.set_idea_state(cfg, iid, "DONE")
    IC.record_change(cfg, iid, before, rule="spec-status", reason="spec SPEC-0003 is done")
    doc = document(cfg)
    assert cares(doc)[iid]["closed"]["text"] == (
        f"Closed by nw on {today()}: spec SPEC-0003 is done")
    # a built idea keeps its `built` line and gets no `nw-closed` one that day
    kinds = [a["kind"] for a in doc["list"]["activity"] if a["id"] == iid]
    assert "built" in kinds and "nw-closed" not in kinds
    OW.clear_property(cfg, task(cfg, iid), "CLOSE_REASON")
    evidence = prop(cfg, iid, "NW_CLOSED").split(" | ", 4)[4]
    assert cares(document(cfg))[iid]["closed"]["text"] == (
        f"Closed by nw on {today()} (rule spec-status): {evidence}")


def test_a_rule_offer_is_settled(tmp_path):
    _repo, cfg = env(tmp_path)
    cfg["agentic"]["idea_care"] = {"auto_close": False}
    iid = idea(cfg, "done", origin=IO.review_leftover("aaa"), summary="- [x] one")
    IC.run_rules(cfg)
    ask = cares(document(cfg))[iid]["ask"]
    assert ask["class"] == "settled" and ask["date"] == "none" and ask["evidence"] != "none"
    assert [a for a in document(cfg)["list"]["activity"] if a["kind"] == "nw-asks"] == []


def test_undone_person_closed_and_unmarked_ideas(tmp_path):
    _repo, cfg, ids = made(tmp_path)
    IC.undo(cfg, ids["closed"])
    EX.close_idea(cfg, ids["asked"], "drop", reason="not needed")
    plain = idea(cfg, "never looked at")
    got = cares(document(cfg))
    assert (got[ids["closed"]] or {})["closed"] is None
    assert got[ids["asked"]]["closed"] is None and got[ids["asked"]]["ask"] is None
    assert got[plain] == "none"


def test_an_unreadable_store_or_view_leaves_the_page_working(tmp_path, monkeypatch, caplog):
    _repo, cfg, ids = made(tmp_path)
    IC.store_path(cfg).write_text("{not json")
    got = cares(document(cfg))
    assert got[ids["closed"]]["closed"] and got[ids["asked"]]["ask"] is None

    def broken(*a, **k):
        raise RuntimeError("no care")
    monkeypatch.setattr(IC, "view", broken)
    doc = document(cfg)
    assert set(cares(doc).values()) == {"none"} and len(cares(doc)) == 3
    assert not [a for a in doc["list"]["activity"] if a["kind"].startswith("nw-")]
    assert "idea care unavailable" in caplog.text


def test_the_feed_holds_closes_questions_and_a_count(tmp_path):
    _repo, cfg, ids = made(tmp_path)
    feed = document(cfg)["list"]["activity"]
    nw = {a["kind"]: a for a in feed if a["kind"].startswith("nw-")}
    assert (nw["nw-closed"]["id"], nw["nw-closed"]["when"]) == (ids["closed"], today())
    assert (nw["nw-asks"]["id"], nw["nw-asks"]["when"]) == (ids["asked"], today())
    assert nw["nw-checked"] == {
        "when": today(), "kind": "nw-checked", "id": "none", "project": "Meta-Tools", "count": 1,
        "text": "nw checked 1 idea; nothing closed or asked"}
    assert [a["when"][:10] for a in feed] == sorted((a["when"][:10] for a in feed), reverse=True)


def _row(iid, project="P", closed=None, ask=None, seen=None):
    return {"id": iid, "project": project, "care": {
        "closed": closed and {"date": closed, "text": "t"},
        "ask": ask and {"date": ask, "class": "unclear", "evidence": "e"},
        "checked": seen and {"date": seen, "class": "outdated"}}}


def _entry(when, kind, iid):
    return {"when": when, "kind": kind, "id": iid, "text": kind}


def test_feed_rules_order_and_cap(monkeypatch):
    activity = [_entry("2026-03-03T09:00:00", "updated", "A"),
                _entry("2026-03-03T08:00:00", "built", "B"),
                _entry("2026-03-02T08:00:00", "updated", "B"),
                _entry("2026-03-01T08:00:00", "captured", "C")]
    rows = [_row("A", closed="2026-03-03"), _row("B", closed="2026-03-03"),
            _row("C", ask="2026-03-02", seen="2026-03-02"), _row("D", ask="none"),
            _row("E", seen="2026-03-03"), _row("F", seen="2026-03-03"),
            _row("G", "Q", seen="2026-03-03"), {"id": "H", "project": "P", "care": "none"}]
    out = BUILD._care_activity(activity, rows, {"B": "2026-03-03"})
    assert [(a["kind"], a["id"], a.get("count")) for a in out] == [
        ("nw-closed", "A", None), ("built", "B", None),
        ("nw-checked", "none", 2), ("nw-checked", "none", 1),
        ("nw-asks", "C", None), ("updated", "B", None), ("captured", "C", None)]
    assert out[2]["text"] == "nw checked 2 ideas; nothing closed or asked"
    # a `built` line of another day does not stand for the close
    later = BUILD._care_activity([], [_row("B", closed="2026-03-05")], {"B": "2026-03-03"})
    assert [a["kind"] for a in later] == ["nw-closed"]
    monkeypatch.setattr(BUILD.B, "ACTIVITY_LIMIT", 2)
    assert [a["id"] for a in BUILD._care_activity(activity, rows, {})] == ["A", "B"]


def test_a_changed_store_rebuilds_the_document(tmp_path):
    _repo, cfg, ids = made(tmp_path)
    before = IDS.watermark(cfg)
    assert str(IC.store_path(cfg)) in [row[0] for row in before]
    with IC._edit(cfg) as doc:
        doc["offers"].pop(ids["asked"])
    assert IDS.watermark(cfg) != before


# ---- the actions ------------------------------------------------------------------------------

def test_undo(world, monkeypatch):
    cfg, iid = world["cfg"], world["closed"]
    before = tree(cfg), log(cfg, iid)
    plan = preview(world, iid, "undo")
    assert plan["summary"] == f"Undo nw's close of {iid}: built already"
    assert "The idea is reopened as INCUBATE." in plan["effects"]
    assert (tree(cfg), log(cfg, iid)) == before
    monkeypatch.setenv("CLAUDECODE", "1")                   # however the server was started
    monkeypatch.setenv("NW_PERSONA", "implementer")
    st, out = confirm(world, iid, "undo", plan)
    assert (st, out["summary"]) == (200, f"{iid} is reopened as INCUBATE"), out
    assert task(cfg, iid).state == "INCUBATE" and prop(cfg, iid, "NW_KEEP") == "yes"
    assert prop(cfg, iid, "NW_CLOSED") is None and prop(cfg, iid, "CLOSE_REASON") is None
    assert "Undone: reopened." in log(cfg, iid) and DECIDED in log(cfg, iid)
    line = world["srv"].audit()[-1]
    assert (line["action"], line["idea_id"], line["form"], line["result"], line["summary"]) == (
        "apply", iid, "undo", "ok", out["summary"])
    refused(world, iid, "undo", "not on the list")


def test_undo_of_a_close_from_exported(world):
    cfg, iid = world["cfg"], world["closed"]
    parts = prop(cfg, iid, "NW_CLOSED").split(" | ", 4)
    parts[3] = "EXPORTED"
    OW.set_property(cfg, task(cfg, iid), "NW_CLOSED", " | ".join(parts))
    plan = preview(world, iid, "undo")
    assert "The idea is reopened as EXPORTED." in plan["effects"]
    assert confirm(world, iid, "undo", plan)[0] == 200
    assert task(cfg, iid).state == "EXPORTED"


def test_keep(world):
    cfg, iid = world["cfg"], world["asked"]
    plan = preview(world, iid, "keep")
    assert plan["summary"] == f"Keep {iid} open: half built" and prop(cfg, iid, "NW_KEEP") is None
    st, out = confirm(world, iid, "keep", plan)
    assert (st, out["summary"]) == (200, f"{iid} is kept open"), out
    assert is_open(cfg, iid) and prop(cfg, iid, "NW_KEEP") == "yes"
    assert iid not in IC.load(cfg)["offers"] and DECIDED in log(cfg, iid)
    assert cares(document(cfg))[iid]["ask"] is None
    line = world["srv"].audit()[-1]
    assert (line["form"], line["result"], line["summary"]) == ("keep", "ok", out["summary"])
    refused(world, iid, "keep", "nw asks nothing")
    refused(world, iid, "close", "nw asks nothing")


def test_close(world):
    cfg, iid = world["cfg"], world["asked"]
    OW.set_property(cfg, task(cfg, iid), "SPEC", "SPEC-0009")
    reason = "Closed from the Ideas page on nw's question: partly built. seen"
    plan = preview(world, iid, "close")
    assert f"Close reason: {reason}" in plan["effects"]
    assert "It has SPEC-0009, which is not changed." in plan["effects"]
    assert is_open(cfg, iid)
    st, out = confirm(world, iid, "close", plan)
    assert (st, out["summary"]) == (200, f"{iid} is closed"), out
    assert task(cfg, iid).state == "DROPPED" and prop(cfg, iid, "CLOSE_REASON") == reason
    assert prop(cfg, iid, "NW_CLOSED") is None
    assert iid not in [row["idea"] for row in IC.view(cfg)["closed"]]
    assert cares(document(cfg))[iid]["closed"] is None
    line = world["srv"].audit()[-1]
    assert (line["form"], line["result"], line["summary"]) == ("close", "ok", out["summary"])


def test_refusals_of_the_request(world):
    cfg, iid, s = world["cfg"], world["asked"], world["srv"]
    before = tree(cfg)
    for step in ("plan", "apply"):
        assert post(world, step, iid, {"form": "keep"}, csrf=False)[0] == 403
        assert post(world, step, iid, {})[0] == 400
        assert post(world, step, iid, {"form": "drop"})[0] == 400
        assert post(world, step, iid, {"form": "keep", "x": 1})[0] == 400
        assert post(world, step, iid, ["keep"])[0] == 400
        assert s.req("GET", f"/api/care/{iid}/{step}")[0] == 405
    assert post(world, "plan", iid, {"form": "keep", "plan_token": "x"})[0] == 400
    assert post(world, "apply", iid, {"form": "keep"})[0] == 400
    assert post(world, "apply", iid, {"form": "keep", "plan_token": 1})[0] == 400
    st, out = post(world, "apply", iid, {"form": "keep", "plan_token": "1.x"})
    assert (st, out["status"]) == (409, "changed"), out
    # a token of one form does not confirm another
    st, out = confirm(world, iid, "close", preview(world, iid, "keep"))
    assert (st, out["status"]) == (409, "changed"), out
    assert tree(cfg) == before and is_open(cfg, iid)
    refused(world, world["checked"], "undo", "not on the list")
    refused(world, world["checked"], "keep", "nw asks nothing")
    refused(world, "IDEA-9999", "close", "nw asks nothing")


@pytest.mark.parametrize("change", ["title", "summary", "offer"])
def test_a_changed_fact_refuses_the_apply(world, change):
    cfg, iid = world["cfg"], world["asked"]
    plan = preview(world, iid, "close")
    if change == "title":
        t = task(cfg, iid)
        path = t.file
        text = open(path).read().replace("half built", "half made")
        open(path, "w").write(text)
    elif change == "summary":
        EX.set_summary(cfg, iid, "something else")
    else:
        with IC._edit(cfg) as doc:
            doc["offers"][iid]["evidence"] = "other"
    st, out = confirm(world, iid, "close", plan)
    assert st == 409, out
    assert is_open(cfg, iid)


@pytest.mark.parametrize("by", ["idea", "spec"])
def test_close_waits_for_a_live_campaign(world, by):
    cfg, iid = world["cfg"], world["asked"]
    if by == "idea":
        live_campaign(cfg, iid)
    else:
        OW.set_property(cfg, task(cfg, iid), "SPEC", "SPEC-0009")
        live_campaign(cfg, spec_id="SPEC-0009")
    refused(world, iid, "close", "live campaign")
    assert is_open(cfg, iid)
    preview(world, iid, "keep")                              # only a close is held back


def test_close_of_an_id_two_ideas_carry_is_refused(world):
    cfg, iid = world["cfg"], world["asked"]
    other = idea(cfg, "a twin")
    EX.close_idea(cfg, other, "drop")
    OW.set_property(cfg, task(cfg, other), "ID", iid)
    refused(world, iid, "close", "no single idea")
    assert is_open(cfg, world["checked"])


@pytest.mark.parametrize("form,owner,name", [("undo", IC, "undo"), ("keep", IC, "keep"),
                                             ("close", EX, "close_idea")])
def test_a_refusal_below_is_relayed(world, monkeypatch, form, owner, name):
    iid = world["closed" if form == "undo" else "asked"]
    plan = preview(world, iid, form)

    def no(*a, **k):
        raise ValueError("not today")
    monkeypatch.setattr(owner, name, no)
    st, out = confirm(world, iid, form, plan)
    assert (st, out["error"]) == (409, "not today"), out


def test_a_care_env_is_who_says_who(tmp_path, monkeypatch):
    """`undo` and `keep` read the environment they are given, else the process's."""
    _repo, cfg, ids = made(tmp_path)
    monkeypatch.setenv("CLAUDECODE", "1")
    monkeypatch.setenv("NW_PERSONA", "implementer")
    IC.keep(cfg, ids["asked"])
    IC.keep(cfg, ids["checked"], env={})
    assert "Carried out by: a person" not in log(cfg, ids["asked"])
    assert "Carried out by: a person" in log(cfg, ids["checked"])
    assert json.loads(IC.store_path(cfg).read_text())["offers"] == {}


def test_an_expired_confirmation_is_refused(world, monkeypatch):
    iid = world["asked"]
    monkeypatch.setattr(ANS, "PLAN_TTL_S", -5)
    st, out = confirm(world, iid, "close", preview(world, iid, "close"))
    assert (st, out["status"]) == (409, "plan_expired"), out
    assert is_open(world["cfg"], iid)


# ---- SPEC-0898: proposals ---------------------------------------------------------------------

def proposed(tmp_path):
    """An idea with no project (project and duplicate proposals), one that lacks an epic (epic
    and duplicate), and the idea both repeat. Stored in another order than they are listed."""
    repo, cfg = env(tmp_path)
    epic(repo, "0005")
    ids = {"keep": idea(cfg, "the first one"), "lost": idea(cfg, "lost", project=None),
           "part": idea(cfg, "part of it")}
    age(cfg, ids["keep"], "CREATED")
    seed(cfg, ids["lost"], "duplicate", ids["keep"])
    seed(cfg, ids["lost"], "project", PROJECT)
    seed(cfg, ids["part"], "duplicate", ids["keep"])
    seed(cfg, ids["part"], "epic", "SPEC-0005", epic_in=PROJECT)
    return repo, cfg, ids


@pytest.fixture
def asks(tmp_path):
    repo, cfg, ids = proposed(tmp_path)
    srv = Srv(cfg)
    yield {"repo": repo, "cfg": cfg, "srv": srv, **ids}
    srv.close()


def offered(cfg, iid):
    care = cares(document(cfg))[iid]
    return [] if care == "none" else [(p["kind"], p["value"]) for p in care["proposals"]]


def redate(cfg, iid, kind, date):
    with IC._edit(cfg) as doc:
        if date is None:
            del doc["proposals"][iid][kind]["date"]
        else:
            doc["proposals"][iid][kind]["date"] = date


def test_rows_and_details_carry_the_proposals(tmp_path):
    _repo, cfg, ids = proposed(tmp_path)
    title = IS._View(cfg).index.specs[(PROJECT, "SPEC-0005")].fm["title"]
    doc = document(cfg)
    got = cares(doc)
    project = {"kind": "project", "value": PROJECT, "title": "", "why": "why", "date": today()}
    dup = {"kind": "duplicate", "value": ids["keep"], "title": "the first one", "why": "why",
           "date": today()}
    assert got[ids["lost"]] == {"closed": None, "ask": None, "checked": None,
                                "proposals": [project, dup]}
    assert got[ids["part"]]["proposals"] == [
        {"kind": "epic", "value": "SPEC-0005", "title": title, "why": "why", "date": today()}, dup]
    assert got[ids["keep"]] == "none"                   # not shown on the target
    assert title and all(doc["details"][i]["care"] == got[i] for i in got)


def test_a_proposal_that_no_longer_stands_is_nowhere_and_one_may_lack_a_date(tmp_path):
    _repo, cfg, ids = proposed(tmp_path)
    EX.set_summary(cfg, ids["lost"], "now about something else")
    redate(cfg, ids["part"], "epic", None)
    doc = document(cfg)
    assert cares(doc)[ids["lost"]] == "none"
    assert [p["date"] for p in cares(doc)[ids["part"]]["proposals"]] == ["none", today()]
    assert [a["id"] for a in doc["list"]["activity"] if a["kind"] == "nw-asks"] == [ids["part"]]


def test_the_feed_has_one_line_per_idea_and_counts_no_proposed_one():
    def row(iid, *dates, ask=None, seen=None):
        out = _row(iid, ask=ask, seen=seen)
        out["care"]["proposals"] = [{"kind": "epic", "value": "v", "date": d} for d in dates]
        return out
    rows = [row("A", "2026-03-01", "2026-03-04"), row("B", "2026-03-05", ask="2026-03-02"),
            row("C", "2026-03-01", ask="2026-03-06"), row("D", "none"),
            row("E", "2026-03-03", ask="none"), row("F", "none", seen="2026-03-03"),
            row("G", seen="2026-03-03")]
    out = BUILD._care_activity([], rows, {})
    assert sorted((a["id"], a["when"]) for a in out if a["kind"] == "nw-asks") == [
        ("A", "2026-03-04"), ("B", "2026-03-05"), ("C", "2026-03-06"), ("E", "2026-03-03")]
    assert [a["count"] for a in out if a["kind"] == "nw-checked"] == [1]        # only G


def test_a_checked_idea_with_a_proposal_is_not_counted(tmp_path):
    repo, cfg = env(tmp_path)
    keep, dup = idea(cfg, "the first one"), idea(cfg, "still wanted")
    checked(cfg, repo, dup, "still_wanted")
    seed(cfg, dup, "duplicate", keep)
    feed = document(cfg)["list"]["activity"]
    assert [a["id"] for a in feed if a["kind"].startswith("nw-")] == [dup]


WRITTEN = [
    ("lost", "accept-project", "The idea's project is set to Meta-Tools."),
    ("part", "accept-epic", "The idea's epic is set to SPEC-0005; the epic's spec is not changed."),
    ("part", "accept-duplicate", "Undo on this page reopens it."),
    ("lost", "reject-project", "nw does not propose this value again."),
    ("part", "reject-epic", "nw does not propose this value again."),
    ("part", "reject-duplicate", "nw does not propose this pair again."),
]


@pytest.mark.parametrize("who,form,effect", WRITTEN)
def test_each_answer_is_previewed_applied_and_audited(asks, monkeypatch, who, form, effect):
    cfg, iid, keep = asks["cfg"], asks[who], asks["keep"]
    verb, kind = form.split("-")
    value = {"project": PROJECT, "epic": "SPEC-0005", "duplicate": keep}[kind]
    before = tree(cfg), log(cfg, iid), IC.load(cfg)["proposals"]
    spec_file = next((asks["repo"] / "docs/specs").glob("0005-*.md"))
    spec_text = spec_file.read_text()
    monkeypatch.setenv("CLAUDECODE", "1")                   # however the server was started
    monkeypatch.setenv("NW_PERSONA", "implementer")
    plan = preview(asks, iid, form)
    assert plan["summary"].startswith(f"{verb.title()} the {kind} {value} for {iid}: ")
    assert len(plan["effects"]) == 1 and plan["effects"][0].endswith(effect), plan
    if kind == "duplicate" and verb == "accept":
        assert f"a duplicate of {keep} (the first one)" in plan["effects"][0]
    assert (tree(cfg), log(cfg, iid), IC.load(cfg)["proposals"]) == before
    st, out = confirm(asks, iid, form, plan)
    assert st == 200, out
    assert DECIDED in log(cfg, iid) and spec_file.read_text() == spec_text
    if verb == "reject":
        assert out["summary"] == f"{iid}: rejected {kind} {value}"
        assert prop(cfg, iid, "NW_REJECTED") == f"{kind}={value}" and is_open(cfg, iid)
        assert prop(cfg, iid, "EPIC") is None and prop(cfg, iid, "FOLDED_INTO") is None
        assert prop(cfg, iid, "PROJECT") == (None if who == "lost" else PROJECT)
    elif kind == "duplicate":
        assert out["summary"] == f"{iid}: closed as duplicate of {keep}"
        assert task(cfg, iid).state == "DROPPED" and prop(cfg, iid, "FOLDED_INTO") == keep
    else:
        assert out["summary"] == f"{iid}: {kind} set to {value}"
        assert prop(cfg, iid, kind.upper()) == value and is_open(cfg, iid)
    assert (kind, value) not in offered(cfg, iid)
    if verb == "accept" and kind != "duplicate":            # the page shows what was set
        row = next(r for r in document(cfg)["list"]["ideas"] if r["id"] == iid)
        assert row[kind] == value
    line = asks["srv"].audit()[-1]
    assert (line["action"], line["idea_id"], line["form"], line["result"], line["summary"]) == (
        "apply", iid, form, "ok", out["summary"])
    refused(asks, iid, form, f"no standing {kind} proposal")


def test_an_accepted_duplicate_shows_as_closed_and_undo_reopens_it(asks):
    cfg, iid = asks["cfg"], asks["part"]
    assert confirm(asks, iid, "accept-duplicate", preview(asks, iid, "accept-duplicate"))[0] == 200
    care = cares(document(cfg))[iid]
    assert care["closed"]["text"] == f"Closed by nw on {today()}: duplicate of {asks['keep']}"
    assert care["proposals"] == []
    st, out = confirm(asks, iid, "undo", preview(asks, iid, "undo"))
    assert st == 200, out
    assert is_open(cfg, iid) and prop(cfg, iid, "FOLDED_INTO") is None


def test_a_bad_csrf_value_or_plan_token_writes_nothing(asks):
    cfg, iid = asks["cfg"], asks["lost"]
    plan = preview(asks, iid, "accept-project")
    before = tree(cfg)
    for step in ("plan", "apply"):
        assert post(asks, step, iid, {"form": "accept-project"}, csrf=False)[0] == 403
    for form, token in (("accept-project", "1.x"), ("reject-project", plan["plan_token"])):
        st, out = post(asks, "apply", iid, {"form": form, "plan_token": token})
        assert (st, out["status"]) == (409, "changed"), out
    assert tree(cfg) == before and prop(cfg, iid, "PROJECT") is None
    refused(asks, asks["keep"], "accept-duplicate", "no standing duplicate proposal")
    refused(asks, "IDEA-9999", "reject-epic", "no standing epic proposal")


@pytest.mark.parametrize("change", ["title", "summary", "why", "gone", "rejected", "target"])
def test_a_proposal_changed_since_the_preview_is_not_answered(asks, change):
    cfg, iid = asks["cfg"], asks["part"]
    plan = preview(asks, iid, "accept-duplicate")
    if change == "title":
        path = task(cfg, iid).file
        text = open(path).read().replace("part of it", "part of that")
        open(path, "w").write(text)
    elif change == "summary":
        EX.set_summary(cfg, iid, "something else")
    elif change == "target":
        EX.close_idea(cfg, asks["keep"], "drop")
    else:
        with IC._edit(cfg) as doc:
            if change == "why":
                doc["proposals"][iid]["duplicate"]["why"] = "another reason"
            else:
                del doc["proposals"][iid]["duplicate"]
        if change == "rejected":
            OW.set_property(cfg, task(cfg, iid), "NW_REJECTED", f"duplicate={asks['keep']}")
    before = tree(cfg)
    st, out = confirm(asks, iid, "accept-duplicate", plan)
    assert st == 409, out
    assert tree(cfg) == before and is_open(cfg, iid)


@pytest.mark.parametrize("form", ["accept-project", "reject-project"])
def test_a_refusal_of_accept_or_reject_is_relayed(asks, monkeypatch, form):
    iid = asks["lost"]
    plan = preview(asks, iid, form)

    def no(*a, **k):
        raise ValueError("not today")
    monkeypatch.setattr(IS, form.split("-")[0], no)
    st, out = confirm(asks, iid, form, plan)
    assert (st, out["error"]) == (409, "not today"), out


def test_an_answer_for_an_id_two_ideas_carry_is_refused(asks):
    cfg, iid = asks["cfg"], asks["lost"]
    other = idea(cfg, "a twin")
    EX.close_idea(cfg, other, "drop")
    OW.set_property(cfg, task(cfg, other), "ID", iid)
    refused(asks, iid, "accept-project", "no single idea")
