"""SPEC-0712: an idea's plan / apply routes over real sockets. The add is twin-checked against
`nw queue add --yes` on a copy of the data dir and the org files."""
import ast
import inspect
import json
import shutil
from types import SimpleNamespace

import pytest

from nightwright import explore as EX
from nightwright import idea_link as IL
from nightwright import identity as ID
from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright.agentic import mailbox as MB
from nightwright.agentic import queue as Q
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import answers as ANS
from nightwright.agentic.dashboard import idea_actions as IA
from test_agentic_e2e import make_cfg, make_repo, run_cli, script
from test_dashboard_answers import Srv, mask, tree
from test_dashboard_roadmap_actions import both, campaigns

pytestmark = pytest.mark.fast

SPEC_FIRST = ("The queue writes the spec first: a campaign for {} is created and opens into "
              "spec writing.")
NO_SUMMARY = "This idea has no Summary: the spec writer has only the title."


@pytest.fixture
def world(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    iid = capture(cfg)
    srv = Srv(cfg)
    yield {"cfg": cfg, "repo": repo, "tmp": tmp_path, "srv": srv, "iid": iid}
    srv.close()


def capture(cfg, text="Add a thing", **kw):
    return OW.add_idea(cfg, text, **kw)[2]


def task(cfg, iid):
    ORG.invalidate_tasks_cache()
    return Q._idea_task(cfg, iid)


def prop(cfg, iid, name, value):
    OW.set_property(cfg, task(cfg, iid), name, value)


def spec(world, number, extra="", status="accepted"):
    (world["repo"] / "docs" / "specs" / f"{number}-x.md").write_text(
        f"---\nid: SPEC-{number}\ntitle: X\nstatus: {status}\ncreated: 2099-01-01\n{extra}---\n")


def agreed(monkeypatch, summary="The agreed text.", cites=None):
    """A linked public request; the dict can be changed between preview and confirm."""
    box = {"summary": summary}
    monkeypatch.setattr(IL, "load_agreed_request", lambda *a: SimpleNamespace(
        req_id="REQ-0001", spec=cites, summary=box["summary"]))
    return box


def url(step, iid):
    return f"/api/ideas/{iid}/{step}"


def preview(world, iid=None):
    st, plan = world["srv"].post(url("plan", iid or world["iid"]), {})
    assert st == 200, plan
    return plan


def confirm(world, plan, iid=None):
    return world["srv"].post(url("apply", iid or world["iid"]),
                             {"plan_token": plan["plan_token"]})


def files(world):
    roots = (world["repo"] / "docs" / "specs", world["tmp"] / "org")
    return {str(p): p.read_bytes() for r in roots for p in r.rglob("*") if p.is_file()}


def refused(world, iid, words):
    before, texts = tree(world["cfg"]), files(world)
    for step, body in (("plan", {}), ("apply", {"plan_token": "1.x"})):
        st, out = world["srv"].post(url(step, iid), body)
        assert (st, out["status"]) == (409, "not_applied"), out
        assert words == out["error"] and "plan_token" not in out, out
    assert tree(world["cfg"]) == before and files(world) == texts


def queue_message(cfg, iid):
    try:
        Q.plan_add_idea(cfg, iid)
    except (ValueError, SystemExit) as e:
        return str(e)
    raise AssertionError(f"{iid} was admitted")


# ---- plan -------------------------------------------------------------------------------------

def test_a_plan_says_what_happens_and_writes_nothing(world):
    iid = world["iid"]
    before, texts = tree(world["cfg"]), files(world)
    out = preview(world)
    assert out["summary"] == f"Add {iid} to the queue: Add a thing" and out["plan_token"]
    p = Q.plan_add_idea(world["cfg"], iid)
    assert out["effects"] == [
        SPEC_FIRST.format(iid), "Project Meta-Tools, from `default_project` in config.yaml.",
        f"Profile balanced, priority {p['priority']}.", *IA.plan_lines(p)[1:],
        "It waits for nothing.", "A slot is free.", NO_SUMMARY]
    assert "Base branch main." in out["effects"]
    assert tree(world["cfg"]) == before and files(world) == texts


def test_the_cost_cap_and_loop_limit_are_named(world):
    profile = world["cfg"]["agentic"]["profiles"]["balanced"]
    profile.update(campaign_cap_usd=7, loop_max=4)
    fx = preview(world)["effects"]
    assert "Cost cap $7.00." in fx and "Fix-loop limit 4." in fx
    assert IA.plan_lines({"profile": "p", "priority": 1, "base": "b"})[1:3] == [
        "No cost cap.", "No fix-loop limit."]


def test_a_filled_summary_has_no_warning(world):
    EX.set_summary(world["cfg"], world["iid"], "Do the thing well.")
    assert NO_SUMMARY not in preview(world)["effects"]


def test_the_warning_is_about_the_agreed_requests_summary(world, monkeypatch):
    EX.set_summary(world["cfg"], world["iid"], "A private text.")
    box = agreed(monkeypatch, summary="")
    assert NO_SUMMARY in preview(world)["effects"]
    box["summary"] = "Public text."
    assert NO_SUMMARY not in preview(world)["effects"]


def test_unmet_waits_are_named_and_kept_on_the_campaign(world):
    cfg, iid = world["cfg"], world["iid"]
    other = capture(cfg, "The first thing")
    spec(world, "0002", status="done")
    prop(cfg, iid, "AFTER", f"{other} SPEC-0002")
    planned = Q.plan_add_idea(cfg, iid)
    out = preview(world)
    fx = out["effects"]
    at = fx.index(f"Waits for {other}, which is not in the queue.")
    assert fx[at + 1] == "It is queued now and waits."
    assert not any("SPEC-0002" in line for line in fx) and "It waits for nothing." not in fx
    st, done = confirm(world, out)
    assert st == 200, done
    after = S.read_state(cfg, done["campaign"])["after"]
    assert [e["ref"] for e in after] == [e["ref"] for e in planned["after"]] == [other,
                                                                               "SPEC-0002"]


def test_only_met_waits_wait_for_nothing(world):
    spec(world, "0002", status="done")
    prop(world["cfg"], world["iid"], "AFTER", "SPEC-0002")
    assert "It waits for nothing." in preview(world)["effects"]


# ---- wait sentences and slot counts (SPEC-0724) -----------------------------------------------

def queued(cfg, iid, state="QUEUED") -> str:
    """An idea campaign for `iid`, put in `state`."""
    cid = Q.apply_add_idea(cfg, Q.plan_add_idea(cfg, iid))["id"]
    path = S.campaigns_dir(cfg) / cid / "state.json"
    st = {**json.loads(path.read_text()), "state": state}
    if Q.needs_claude(st):                                 # SPEC-0772: with its grant
        st["slot"] = {"since": S.now_iso()}
    path.write_text(json.dumps(st))
    return cid


def waits_of(world, ref) -> list[str]:
    prop(world["cfg"], world["iid"], "AFTER", ref)
    fx = preview(world)["effects"]
    assert not any(part in line for line in fx for part in ("(after:", "(idea,", "(spec,"))
    return [line for line in fx if line.startswith("Waits for")]


@pytest.mark.parametrize("state,words", [
    ("QUEUED", "whose campaign {} is queued."),
    ("SPEC_REVIEW", "whose campaign {} is spec review."),
    ("ABANDONED", "whose campaign {} was abandoned."),
])
def test_a_prerequisite_idea_with_a_campaign(world, state, words):
    other = capture(world["cfg"], "The first thing")
    cid = queued(world["cfg"], other, state)
    assert waits_of(world, other) == [f"Waits for {other}, {words.format(cid)}"]


def test_a_later_preview_reads_a_finished_campaign_that_changed(world):
    """Terminal states are held between previews only while their file is unchanged."""
    other = capture(world["cfg"], "The first thing")
    cid = queued(world["cfg"], other, "ABANDONED")
    assert waits_of(world, other) == [f"Waits for {other}, whose campaign {cid} was abandoned."]
    path = S.campaigns_dir(world["cfg"]) / cid / "state.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "state": "MERGED"}))
    assert waits_of(world, other) == []


@pytest.mark.parametrize("state,words", [
    ("QUEUED", "which is queued."), ("ABANDONED", "which was abandoned.")])
def test_a_prerequisite_campaign(world, state, words):
    """An idea's `:AFTER:` holds no campaign id, so the words are `after_met`'s own."""
    cfg = world["cfg"]
    cid = queued(cfg, capture(cfg, "The first thing"), state)
    entry = {"ref": cid, "kind": "campaign"}
    met, why = Q.after_met(cfg, {"project": "Meta-Tools"}, entry)
    assert not met and IA.wait_line(entry, why) == f"Waits for campaign {cid}, {words}"


def test_a_prerequisite_spec_that_is_not_done(world):
    spec(world, "0002")
    assert waits_of(world, "SPEC-0002") == ["Waits for SPEC-0002, which is not finished."]


@pytest.mark.parametrize("kind,why,line", [
    ("campaign", "after X: campaign not found", "Waits for campaign X, which was not found."),
    ("idea", "after X: idea not found", "Waits for X, which was not found."),
    ("spec", "after X not found", "Waits for X, which was not found."),
    ("spec", "waiting on c1 (after: campaign c1 is HUMAN_REVIEW)",
     "Waits for X, whose campaign c1 is human review."),
    ("idea", "waiting on SPEC-9 (after: X -> SPEC-9 is accepted)",
     "Waits for X, which is not finished."),
])
def test_wait_line(kind, why, line):
    assert IA.wait_line({"ref": "X", "kind": kind}, why) == line


@pytest.mark.parametrize("busy,sentence", [
    (False, "A slot is free."), (True, "All slots are busy, so it waits for a free one.")])
def test_the_plan_carries_the_slots_of_its_sentence(world, busy, sentence):
    cfg = world["cfg"]
    cfg["agentic"]["profiles"]["balanced"]["slots"] = 1
    if busy:
        queued(cfg, capture(cfg, "Running"), "IMPLEMENTING")
    out = preview(world)
    assert out["slots"] == {"total": 1, "busy": int(busy), "free": int(not busy)}
    assert sentence in out["effects"]


def test_a_slot_taken_after_the_preview_keeps_the_token(world):
    """The counts are no part of the plan token: the add goes through and waits."""
    cfg = world["cfg"]
    cfg["agentic"]["profiles"]["balanced"]["slots"] = 1
    plan = preview(world)
    assert plan["slots"]["free"] == 1
    queued(cfg, capture(cfg, "Running"), "IMPLEMENTING")
    assert Q.slot_counts(cfg)["free"] == 0
    st, out = confirm(world, plan)
    assert st == 200, out


def test_a_plan_reads_each_input_once(world, monkeypatch):
    other = capture(world["cfg"], "The first thing")
    queued(world["cfg"], other)
    prop(world["cfg"], world["iid"], "AFTER", other)
    calls = []

    def count(name, owner, attr):
        real = getattr(owner, attr)

        def counted(*a, **k):
            calls.append(name)
            return real(*a, **k)

        monkeypatch.setattr(owner, attr, counted)

    count("org", ORG, "load_tasks")
    count("scan", S, "_entries")
    count("breakdowns", ID.Index, "_link_breakdowns")
    ORG.invalidate_tasks_cache()
    IA.plan(world["cfg"], world["iid"], {}, ANS.Identity("local", "h", None),
            SimpleNamespace(sign=lambda *a: "mac"))
    assert calls.count("org") <= 1 and calls.count("scan") == 1 and "breakdowns" not in calls, calls
    ID.Index(world["cfg"])                          # without the keyword they are linked
    assert "breakdowns" in calls


# ---- apply ------------------------------------------------------------------------------------

def test_an_add_leaves_what_the_cli_leaves_and_mails_once(world, monkeypatch):
    cfg, iid, tmp = world["cfg"], world["iid"], world["tmp"]
    EX.set_summary(cfg, iid, "Do the thing.")
    shutil.copytree(cfg["data_dir"], tmp / "twin")
    shutil.copytree(tmp / "org", tmp / "twin-org")
    twin = {**cfg, "specs_dir": cfg["specs_dir"], "data_dir": str(tmp / "twin"),
            "org_files": [str(tmp / "twin-org")],
            "org_ideas_file": str(tmp / "twin-org" / "ideas.org"),
            "org_capture_file": str(tmp / "twin-org" / "inbox.org")}
    st, out = confirm(world, preview(world))
    assert st == 200 and "mail_error" not in out, out
    cid = out["campaign"]
    assert out["summary"] == f"Added to queue as {cid}"
    assert task(cfg, iid).properties["CAMPAIGN"] == cid
    mail = MB.read_inbox(cfg, "conductor")
    assert [(m["from"], m["kind"], m["campaign"], m["text"]) for m in mail] == [
        ("human", "info", cid, f"The human added {iid} to the queue from the dashboard as {cid}. "
                               "Already applied; nothing to do.")]

    ORG.invalidate_tasks_cache()
    r = run_cli(twin, monkeypatch, ["queue", "add", iid, "--yes", "--json"])
    assert r.exit_code == 0, r.output
    other = json.loads(r.output)["campaign"]

    def left(c, i):
        text = json.dumps([S.read_state(c, i), S.read_ledger(c, i)]).replace(i, "<cid>")
        for root in (c["data_dir"], c["org_files"][0]):
            text = text.replace(root, "<root>")
        return mask(json.loads(text))

    assert left(cfg, cid) == left(twin, other)
    assert [a["result"] for a in world["srv"].audit()] == ["ok", "ok"]
    assert [a["idea_id"] for a in world["srv"].audit()] == [iid, iid]


def test_a_mail_failure_keeps_the_campaign(world, monkeypatch):
    def boom(*a, **k):
        raise OSError("disk full")

    plan = preview(world)
    monkeypatch.setattr(MB, "send", boom)
    st, out = confirm(world, plan)
    assert st == 200 and "disk full" in out["mail_error"], out
    assert [c["id"] for c in campaigns(world["cfg"])] == [out["campaign"]]


def test_two_confirms_add_one_campaign(world):
    plan = preview(world)
    first, second = both(lambda: confirm(world, plan))
    assert (first[0], second[0]) == (200, 409), (first, second)
    assert second[1]["status"] == "not_applied" and "active campaign" in second[1]["error"]
    assert len(campaigns(world["cfg"])) == 1 and len(MB.read_inbox(world["cfg"], "conductor")) == 1


@pytest.mark.parametrize("change", ["title", "summary", "state", "priority-cap", "after",
                                    "agreed"])
def test_a_change_after_the_preview_is_changed(world, monkeypatch, change):
    cfg, iid = world["cfg"], world["iid"]
    box = agreed(monkeypatch) if change == "agreed" else None
    spec(world, "0002", status="done")
    plan = preview(world)
    if change == "title":
        path = world["tmp"] / "org" / "ideas.org"
        path.write_text(path.read_text().replace("Add a thing", "Add another thing"))
    elif change == "summary":
        EX.set_summary(cfg, iid, "New text.")
    elif change == "state":
        OW.set_state(cfg, task(cfg, iid), "INCUBATE")
    elif change == "priority-cap":
        cfg["agentic"]["profiles"]["balanced"]["loop_max"] = 9
    elif change == "after":
        prop(cfg, iid, "AFTER", "SPEC-0002")
    else:
        box["summary"] = "Another agreed text."
    ORG.invalidate_tasks_cache()
    st, out = confirm(world, plan)
    assert (st, out["status"]) == (409, "changed") and "preview it again" in out["error"], out
    assert campaigns(cfg) == [] and MB.read_inbox(cfg, "conductor") == []


# ---- refusals ---------------------------------------------------------------------------------

def test_the_queues_own_refusals_are_given_verbatim(world, monkeypatch):
    cfg, iid = world["cfg"], world["iid"]
    refused(world, "IDEA-999", queue_message(cfg, "IDEA-999"))

    linked = capture(cfg, "Has a spec")
    prop(cfg, linked, "SPEC", "SPEC-0001")
    closed = capture(cfg, "Closed")
    OW.set_state(cfg, task(cfg, closed), "DROPPED")
    lost = capture(cfg, "No project")
    prop(cfg, lost, "PROJECT", "nope")
    ORG.invalidate_tasks_cache()
    for other, word in ((linked, "already has SPEC-0001"), (closed, "DROPPED"), (lost, "nope")):
        why = queue_message(cfg, other)
        assert word in why
        refused(world, other, why)

    assert confirm(world, preview(world))[0] == 200
    why = queue_message(cfg, iid)
    assert "active campaign" in why
    refused(world, iid, why)


def test_a_request_that_cites_a_spec_is_refused(world, monkeypatch):
    agreed(monkeypatch, cites="SPEC-0009")
    refused(world, world["iid"], "REQ-0001 already cites SPEC-0009")


@pytest.mark.parametrize("kind,words", [
    ("", "{} already has SPEC-0002"),
    ("kind: epic\n", "{} is the idea of epic SPEC-0002: its parts are queued, not the epic"),
])
def test_a_spec_that_claims_the_idea_is_refused(world, kind, words):
    iid = world["iid"]
    spec(world, "0002", f"source_idea: {iid}\n{kind}")
    Q.plan_add_idea(world["cfg"], iid)              # no `:SPEC:`: the queue alone admits it
    refused(world, iid, words.format(iid))


def test_any_error_of_the_plan_is_a_refusal(world, monkeypatch):
    def boom(*a, **k):
        raise SystemExit("no ideas file")

    monkeypatch.setattr(Q, "plan_add_idea", boom)
    refused(world, world["iid"], "no ideas file")


# ---- the route --------------------------------------------------------------------------------

def test_both_routes_keep_the_write_checks_and_audit(world):
    s, iid, before = world["srv"], world["iid"], tree(world["cfg"])
    for step in ("plan", "apply"):
        assert s.post(url(step, iid), {}, csrf=False)[0] == 403
        assert s.post(url(step, iid), {}, {"Origin": "http://evil.example"})[0] == 403
        assert s.post(url(step, iid), {}, ctype=False)[0] == 415
        assert s.post(url(step, iid), b"not json")[0] == 400
        assert s.post(url(step, iid), {"priority": 1})[0] == 400
        assert s.post(url(step, iid), {"form": "add"})[0] == 400
        assert s.req("GET", url(step, iid))[0] == 405
    assert s.post(url("plan", iid), {"plan_token": "x"})[0] == 400
    assert s.post(url("apply", iid), {})[0] == 400
    assert s.post(url("apply", iid), {"plan_token": 1})[0] == 400
    assert tree(world["cfg"]) == before
    lines = s.audit()
    assert len(lines) == 17
    assert {a["idea_id"] for a in lines if a["action"] != "refused"} == {iid}
    st, headers, _ = s.req("POST", url("plan", iid), b"{}", {
        "Content-Type": "application/json", "Origin": s.origin, "X-NW-CSRF": s.csrf})
    assert st == 200 and headers["cache-control"] == "no-store"


def test_both_routes_refuse_a_denied_identity(world, monkeypatch):
    s = world["srv"]
    monkeypatch.setattr(s.srv.RequestHandlerClass, "identity", lambda self, **k: None)
    for step in ("plan", "apply"):
        st, out = s.post(url(step, world["iid"]), {})
        assert (st, out["reason"]) == (403, "identity")
    assert campaigns(world["cfg"]) == []


def test_the_route_needs_no_roadmap(world, monkeypatch):
    def boom(*a, **k):
        raise AssertionError("a roadmap was built")

    monkeypatch.setattr(RV, "build", boom)
    assert confirm(world, preview(world))[0] == 200
    names = {a.name for node in ast.walk(ast.parse(inspect.getsource(IA)))
             if isinstance(node, ast.ImportFrom) for a in node.names}
    assert not names & {"roadmap_view", "roadmap_map"}
