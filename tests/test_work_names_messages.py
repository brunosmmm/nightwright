"""SPEC-0693: messages and the remaining terminal views name project, idea and spec."""
import io
import json

import pytest
from click.testing import CliRunner
from identity_fixtures import Store
from rich.console import Console

from nightwright import digest as D
from nightwright import identity as ID
from nightwright import render as R
from nightwright import worknames as WN
from nightwright.agentic import cost_policy as CP
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import herdr_runpanes as RP
from nightwright.agentic import herdr_watch as HW
from nightwright.agentic import mailbox as M
from nightwright.agentic import queue as Q
from nightwright.agentic import redmain as RM
from nightwright.agentic import store as S
from nightwright.agentic import tail as TL
from nightwright.cli import cli

pytestmark = pytest.mark.fast

BOTH = "IDEA-1630-20261220-aaaa"
IDEA_ONLY = "IDEA-1132-20261220-bbbb"
SPEC_ONLY = "SPEC-0492-20261220-cccc"
MERGE = "merge-20261220-dddd"
BOTH_NAME = "Meta-Tools IDEA-1630 / SPEC-0655"
IDEA_NAME = "comfort-assistant IDEA-1132 / no spec yet"


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = Store(tmp_path)
    (s.org / "ideas.org").write_text("#+TODO: IDEA INCUBATE SPECCED | PROMOTED DROPPED\n")
    monkeypatch.setattr(WN, "_data_dir", lambda: s.cfg["data_dir"])
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: s.cfg)
    s.spec("SPEC-0655", source_idea="IDEA-1630")
    s.spec("SPEC-0492")
    s.idea("IDEA-1630", project="Meta-Tools")
    s.idea("IDEA-1132", project="comfort-assistant")
    s.campaign(BOTH, project="Meta-Tools", spec_id="SPEC-0655", idea={"id": "IDEA-1630"})
    s.campaign(IDEA_ONLY, project="comfort-assistant", idea={"id": "IDEA-1132"})
    s.campaign(SPEC_ONLY, project="Meta-Tools", spec_id="SPEC-0492")
    s.campaign(MERGE, project="Meta-Tools", kind="merge")
    return s


def _width(monkeypatch, width):
    from nightwright.console import console
    monkeypatch.setattr(console, "_width", int(width))
    monkeypatch.setattr(console, "_height", 50)


def _run(*args):
    res = CliRunner().invoke(cli, list(args))
    assert res.exit_code == 0, res.output + repr(res.exception)
    return res.output


def _has(out, *parts):
    for part in parts:
        assert part in out, f"{part!r} missing from:\n{out}"


def _esc(store, n=1, **kw):
    rec = {"schema": ESC.SCHEMA, "id": f"ESC-{n:04d}", "status": "open", "campaign": BOTH,
           "spec_id": "SPEC-0655", "project": "Meta-Tools", "question": "which way now?",
           "options": [{"n": 1, "label": "left"}], "recommendation": 1, "facts": [],
           "by": "conductor", "created": "2026-12-20T10:00:00+00:00", **kw}
    path = ESC.escalations_dir(store.cfg)
    path.mkdir(parents=True, exist_ok=True)
    (path / f"{rec['id']}.json").write_text(json.dumps(rec))
    return rec


@pytest.mark.parametrize("cid,line", [
    (BOTH, BOTH_NAME), (IDEA_ONLY, IDEA_NAME),
    (SPEC_ONLY, "Meta-Tools no idea / SPEC-0492"),
])
def test_message_names_of_campaigns(store, cid, line):
    assert WN.plain_name(WN.message_names(store.cfg, campaign=cid)) == line


def test_plain_name_without_project_and_for_a_merge(store):
    assert WN.plain_name({"project": None, "kind": "work", "idea_id": None,
                          "spec_id": None}) == "no project no idea / no spec yet"
    state = S.read_state(store.cfg, MERGE)
    assert WN.plain_name(WN.message_names(store.cfg, state)) == \
        f"Meta-Tools {Q.campaign_label(state)}"


def test_known_key_is_served_from_a_stale_cache(store, monkeypatch):
    ID.link_map(store.cfg)
    store.spec("SPEC-0700", source_idea="IDEA-1630")            # a source changed
    built = []
    real = ID._build_links
    monkeypatch.setattr(ID, "_build_links", lambda cfg: built.append(1) or real(cfg))
    assert WN.plain_name(WN.message_names(store.cfg, campaign=BOTH)) == BOTH_NAME
    ID._LINKS_MEMO.clear()                                      # another process: the file only
    assert ID.link_map(store.cfg, known=("Meta-Tools", "SPEC-0655"))["specs"]
    assert ID.link_map(store.cfg, known="IDEA-1630")["ideas"]
    assert not built
    assert "Meta-Tools\tSPEC-0700" in ID.link_map(store.cfg, known=("Meta-Tools",
                                                                    "SPEC-0700"))["specs"]
    assert built


def test_message_names_never_raises(store, monkeypatch):
    cache = store.cfg["data_dir"] + "/cache/identity-links.json"
    ID.link_map(store.cfg)
    ID._LINKS_MEMO.clear()
    with open(cache, "w") as fh:
        fh.write("{damaged")
    assert WN.plain_name(WN.message_names(store.cfg, campaign=BOTH)) == BOTH_NAME
    monkeypatch.setattr(ID, "link_map", lambda *a, **k: 1 / 0)
    names = WN.message_names(store.cfg, project="Meta-Tools", spec_id="SPEC-0655")
    assert (names["spec_id"], names["idea_id"]) == ("SPEC-0655", "not recorded")
    assert WN.plain_name(WN.message_names(store.cfg, campaign="gone")) == \
        "no project no idea / no spec yet"


# ---- messages ------------------------------------------------------------------------------------

def test_steward_notice(store):
    state = S.read_state(store.cfg, BOTH)
    names = WN.message_names(store.cfg, state)
    text = Q._steward_notice_text(state, "PARKED", "why", names)
    assert text.startswith(f"queue: campaign {BOTH} ({BOTH_NAME}) is PARKED (why)")
    assert "(SPEC-0655) is PARKED" in Q._steward_notice_text(state, "PARKED", "why")


def test_campaign_ref(store):
    assert WN.campaign_ref(store.cfg, IDEA_ONLY) == f"{IDEA_ONLY} ({IDEA_NAME})"


def test_cost_cap_question(store):
    state = S.read_state(store.cfg, BOTH)
    decision = CP.Decision.__new__(CP.Decision)
    object.__setattr__(decision, "facts", {"cap_usd": 5.0, "spent_usd": 6.0})
    object.__setattr__(decision, "topic", "judgment")
    object.__setattr__(decision, "why", "x")
    question = CP.escalation_text(state, decision, [], CP.settings(store.cfg),
                                  names=WN.message_names(store.cfg, state))[0]
    assert question.startswith(f"{BOTH} ({BOTH_NAME}) is parked at its cost cap")


def test_revert_mail_and_red_brief(store):
    rec = {"episode": 1, "culprit": {"campaign": BOTH, "spec_id": "SPEC-0655"},
           "merges": [{"campaign": BOTH, "spec_id": "SPEC-0655"}], "failing": ["t::a"]}
    RM._mail_reverted(store.cfg, "Meta-Tools", rec, {"campaign": SPEC_ONLY})
    text = M.read_inbox(store.cfg, "conductor")[-1]["text"]
    _has(text, f"{BOTH} ({BOTH_NAME}) reverted by {SPEC_ONLY} "
               f"(Meta-Tools no idea / SPEC-0492)", f"campaign {BOTH}")
    brief = RM.brief(store.cfg, rec, project="Meta-Tools")
    _has(brief, f"- {BOTH} ({BOTH_NAME}): ", f"Localized culprit: {BOTH} ({BOTH_NAME})")


def test_withdrawn_mail_names_the_campaign(store):
    _esc(store)
    ESC.withdraw(store.cfg, "ESC-0001", "moot", "conductor")
    text = M.read_inbox(store.cfg, "human")[-1]["text"]
    assert text.splitlines()[-1] == f"{BOTH} ({BOTH_NAME})"


# ---- notifications -------------------------------------------------------------------------------

TEMPLATE = ["{id}", "{campaign}", "{question}", "{recommendation}", "{project}", "{idea}",
            "{spec}", "{work}"]


def _argv(store, rec, mode):
    store.cfg["agentic"] = {**store.cfg.get("agentic", {}), "escalations": {"notify": mode}}
    return ESC._notify_argv(store.cfg, rec, "t")


def test_command_notifier_substitutions(store):
    rec = _esc(store, question="keep {spec} literal")
    assert _argv(store, rec, TEMPLATE)[1] == [
        "ESC-0001", BOTH, "keep {spec} literal", "1", "Meta-Tools", "IDEA-1630", "SPEC-0655",
        "IDEA-1630 / SPEC-0655"]
    rec = _esc(store, campaign=IDEA_ONLY, project="comfort-assistant", spec_id=None)
    assert _argv(store, rec, TEMPLATE[4:])[1] == [
        "comfort-assistant", "IDEA-1132", "no spec yet", "IDEA-1132 / no spec yet"]
    rec = _esc(store, campaign=None, project=None, spec_id="SPEC-0492")
    assert _argv(store, rec, TEMPLATE[4:])[1] == [
        "no project", "no idea", "SPEC-0492", "no idea / SPEC-0492"]
    rec = _esc(store, campaign=None, project=None, spec_id=None)
    assert _argv(store, rec, ["{work}"])[1] == [""]


def test_auto_notification_body_starts_with_the_name(store, monkeypatch):
    seen = []
    monkeypatch.setattr(ESC._notify_mod, "auto_argv",
                        lambda title, body, **kw: seen.append(body) or ("x", None, None))
    _argv(store, _esc(store), "auto")
    assert seen == [f"{BOTH_NAME}: which way now?"]


# ---- commands ------------------------------------------------------------------------------------

@pytest.mark.parametrize("width", ["80", "120"])
def test_escalations_list_and_show(store, monkeypatch, width):
    _width(monkeypatch, width)
    _esc(store)
    _esc(store, 2, campaign=IDEA_ONLY, project="comfort-assistant", spec_id=None)
    out = _run("escalations", "list")
    _has(out, "comfort-assistant", "Meta-Tools", "IDEA-1630", "SPEC-0655", "IDEA-1132",
         "no spec yet", BOTH)
    assert ("Escalations  (" in out) == (width == "120")       # a table, else blocks
    shown = _run("escalations", "show", "ESC-0001")
    assert shown.index(f"campaign: {BOTH}") < shown.index(BOTH_NAME)
    data = json.loads(_run("escalations", "list", "--json"))
    assert data["escalations"][1]["campaign"] == BOTH and "names" not in data["escalations"][1]


@pytest.mark.parametrize("width", ["80", "120"])
def test_mailbox_views(store, monkeypatch, width):
    _width(monkeypatch, width)
    first = M.send(store.cfg, to="conductor", frm="human", text="look [here]", campaign=BOTH)
    M.send(store.cfg, to="conductor", frm="human", text="no campaign")
    out = _run("mailbox", "list", "--to", "conductor")
    _has(out, "Meta-Tools", "IDEA-1630", "SPEC-0655", BOTH, "no campaign")
    assert "no idea" not in out                         # nothing behind it: no invented name
    if width == "80":                                   # blocks, else a table
        _has(out, f"{first['id']}  info  from=human")
        assert "┃" not in out
    else:
        _has(out, "┃", "│")
        assert "from=human" not in out
    _has(_run("mailbox", "thread", first["id"]), f"[{BOTH}] ({BOTH_NAME})")
    _has(M.summary_line(first, WN.Cached(store.cfg)), f"[{BOTH}] ({BOTH_NAME})")
    assert "names" not in json.loads(_run("mailbox", "list", "--to", "conductor",
                                          "--json"))["messages"][0]


def test_event_lines_and_wake_digest(store):
    names = WN.Cached(store.cfg)
    ev = {"id": 3, "type": "parked", "campaign": BOTH, "data": {"reason": "x"}}
    line = E.summary_line(ev, names)
    assert line == f"#3 parked {BOTH} ({BOTH_NAME}) reason=x"
    assert R.queue_event(ev, names).plain == line
    digest = {"type": "conductor_digest", "data": {"first_id": 1, "last_id": 2, "merged": [
        {"campaign": BOTH, "label": "a"}, {"campaign": IDEA_ONLY, "label": "b"}]}}
    assert f"merged={BOTH_NAME}; {IDEA_NAME}" in E.summary_line(digest, names)


def test_conduct_status_and_history_header(store):
    E.append(store.cfg, "parked", campaign=BOTH, spec_id="SPEC-0655", project="Meta-Tools",
             by="queue", data={"reason": "why", "detail": "d", "resume_to": "QUEUED"})
    out = _run("queue", "conduct-status")
    _has(out, "Meta-Tools", "IDEA-1630", "SPEC-0655")
    lines = _run("campaign", "history", BOTH).splitlines()
    assert lines[0] == BOTH_NAME and lines[1].startswith(BOTH)


def test_digest_text(store):
    payload = {"needs_you": [{"title": "parked", "detail": "d", "command": "c", "age_s": 1,
                              "ref": {"campaign": BOTH}}],
               "fyi": [{"title": "free", "detail": "d", "command": "c", "age_s": 1, "ref": {}}],
               "clocked": [{"spec_id": "SPEC-0655", "hours": 1.0}]}
    out = D.render(payload, D.work_namer(store.cfg)).plain
    _has(out, f"- {BOTH_NAME}  parked", "- free", f"clocked: {BOTH_NAME} 1.00h")
    assert "parked  [" in D.render(payload)


# ---- herdr ---------------------------------------------------------------------------------------

def test_herdr_toast(store):
    names = WN.Cached(store.cfg)
    note = HW.notification_for({"type": "merged", "campaign": BOTH, "spec_id": "SPEC-0655",
                                "data": {}}, names)
    assert note[1] == BOTH_NAME
    note = HW.notification_for({"type": "merged", "campaign": MERGE, "data": {}}, names)
    assert note[1].endswith(MERGE)


@pytest.mark.parametrize("project", ["Meta-Tools", "comfort-assistant", "x" * 40])
def test_steward_display_never_cuts_the_name(store, project):
    snap = {"active_states": ("RUNNING",), "items": [
        {"project": project, "state": "RUNNING", "campaign": BOTH, "loops": "2/3",
         "cost_usd": 40.95, "cap_usd": 115}]}
    line = HW.steward_display(snap, project, WN.Cached(store.cfg))
    assert "IDEA-1630 / SPEC-0655" in line and len(line) <= HW.DISPLAY_MAX
    if project == "Meta-Tools":
        assert line.endswith("SPEC-0655 loop 2")                # the cost gave way first


def test_tab_label_pane_label_and_viewer(store, monkeypatch):
    names = WN.message_names(store.cfg, campaign=BOTH)
    assert RP.tab_label("SPEC-0655", "nw doctor", names) == f"{BOTH_NAME} nw doctor"
    assert RP.pane_label(BOTH) == f"nw-run:{BOTH}"
    buf = io.StringIO()
    TL.follow_campaign(store.cfg, BOTH, out=Console(file=buf, width=80), stop=lambda: True,
                       clear=False)
    assert buf.getvalue().splitlines()[0] == BOTH_NAME


def test_auto_applied_and_conflict_mail(store, tmp_path):
    ESC._announce_auto(store.cfg, _esc(store, status="answered", answer={"choice": 1,
                                                                        "label": "left"}))
    assert M.read_inbox(store.cfg, "human")[-1]["text"].splitlines()[-1] == \
        f"{BOTH} ({BOTH_NAME})"
    state = {**S.read_state(store.cfg, BOTH), "repo": {"branch": "nw/x"}}
    Q._worktree_conflict_mail(store.cfg, state, tmp_path, "done")
    assert M.read_inbox(store.cfg, "conductor")[-1]["text"].startswith(
        f"{BOTH} ({BOTH_NAME}) already has worktree")


def test_json_outputs_carry_no_names(store):
    store.cfg["cache_dir"] = store.cfg["data_dir"] + "/c"
    E.append(store.cfg, "parked", campaign=BOTH, by="queue",
             data={"reason": "why", "detail": "d", "resume_to": "QUEUED"})
    for args in (("queue", "events"), ("queue", "conduct-status", "--json"),
                 ("campaign", "history", BOTH, "--json"), ("digest", "--pending", "--json")):
        out = _run(*args)
        json.loads(out)
        assert BOTH_NAME not in out and '"_names"' not in out and '"tag"' not in out, args
    # listings give back the stored records, field for field
    _esc(store)
    M.send(store.cfg, to="conductor", frm="human", text="hi", campaign=BOTH)
    assert json.loads(_run("queue", "events"))["events"] == E.read_since(store.cfg, 0)
    assert json.loads(_run("mailbox", "list", "--to", "conductor", "--json"))["messages"] == \
        M.read_inbox(store.cfg, "conductor")
    listed = json.loads(_run("escalations", "list", "--json"))["escalations"]
    assert all(r.pop("identity")["spec_id"] == "SPEC-0655" for r in listed)     # SPEC-0729
    assert listed == ESC.list_all(store.cfg, "open")                            # never stored
    assert set(ESC.list_all(store.cfg, "open")[0]) == set(_esc(store, carrier="conductor"))


# ---- campaigns with no readable state ------------------------------------------------------------

GONE = ["gone", f"{BOTH}@box"]           # removed or mistyped, and a federated id


PARKED = {"reason": "x", "detail": "d", "resume_to": "QUEUED"}


def _no_name(out):
    for invented in ("no idea", "no spec yet", "no project", "not recorded"):
        assert invented not in out, out


@pytest.mark.parametrize("cid", GONE)
def test_event_and_message_lines_of_a_gone_campaign(store, cid):
    names = WN.Cached(store.cfg)
    ev = {"id": 3, "type": "parked", "campaign": cid, "data": {"reason": "x"}}
    assert R.queue_event(ev, names).plain == E.summary_line(ev, names) == \
        f"#3 parked {cid} reason=x"
    msg = {"id": "M-1", "kind": "info", "from": "human", "campaign": cid, "text": "t"}
    assert R.message(msg, names).plain == M.summary_line(msg, names)
    assert WN.campaign_ref(store.cfg, cid) == cid
    E.append(store.cfg, "parked", campaign=cid, by="queue", data=PARKED)
    out = _run("queue", "events", "--text")
    assert f"parked {cid} reason=x" in out
    _no_name(out)


@pytest.mark.parametrize("cid", GONE)
@pytest.mark.parametrize("width", ["80", "120"])
def test_commands_invent_no_name_for_a_gone_campaign(store, monkeypatch, width, cid):
    _width(monkeypatch, width)
    first = M.send(store.cfg, to="conductor", frm="human", text="look", campaign=cid)
    for out in (_run("mailbox", "list", "--to", "conductor"),
                _run("mailbox", "thread", first["id"])):
        _has(out, cid if width == "80" else "look")
        _no_name(out)
        assert "Meta-Tools" not in out
    # the record's own project and spec stay; nothing else is filled in
    _esc(store, campaign=cid, project="comfort-assistant", spec_id=None)
    _esc(store, 2, campaign=cid, project="boardwright", spec_id="SPEC-0492")
    listed = _run("escalations", "list")
    one, two = _run("escalations", "show", "ESC-0001"), _run("escalations", "show", "ESC-0002")
    _has(listed, "comfort-assistant", "boardwright", "SPEC-0492")
    _has(one, "comfort-assistant")
    _no_name(one)
    _has(two, "boardwright", "SPEC-0492")
    for out in (listed, one, two):
        assert "Meta-Tools IDEA" not in out and "Meta-Tools no" not in out, out
    assert "no spec yet" not in listed + one + two


def test_merge_names_need_no_link_map(store, monkeypatch):
    state = S.read_state(store.cfg, MERGE)
    monkeypatch.setattr(ID, "link_map", lambda *a, **k: 1 / 0)
    names = WN.message_names(store.cfg, state)
    assert names["kind"] == "merge" and names["label"] == Q.campaign_label(state)


def test_steward_display_without_readable_names(store):
    snap = {"active_states": ("RUNNING",), "items": [
        {"project": "Meta-Tools", "state": "RUNNING", "campaign": "gone", "label": "SPEC-0001",
         "loops": "1/3", "cost_usd": 1.0, "cap_usd": 5}]}
    line = HW.steward_display(snap, "Meta-Tools", WN.Cached(store.cfg))
    assert line == HW.steward_display(snap, "Meta-Tools") and "SPEC-0001 loop 1" in line


# ---- the producers and the wiring ----------------------------------------------------------------

def test_close_gate_note_names_the_campaign(store):
    with RM.locked(store.cfg, "Meta-Tools"):
        RM._save(store.cfg, "Meta-Tools", {**RM._blank(), "episode": 1, "open": True,
                                           "source": "cadence:tui"})
    RM.on_green(store.cfg, "Meta-Tools", "a" * 40, source="cadence:tui",
                evidence={"campaign": BOTH, "gate": "tui", "gate_seq": 3})
    what = RM.read(store.cfg, "Meta-Tools")["history"][-1]["what"]
    assert f"(close gate tui #3 of {BOTH} ({BOTH_NAME}))" in what


def test_red_base_escalation_facts(store):
    rec = {"episode": 1, "failing": ["t::a"], "culprit": {"campaign": BOTH},
           "fixes": [{"campaign": IDEA_ONLY, "kind": "fix", "outcome": "parked"}]}
    # SPEC-0856: the culprit is a fact of the repair-on escalation only
    store.cfg.setdefault("agentic", {}).setdefault("red_main", {}).setdefault(
        "projects", {})["Meta-Tools"] = {"repair": True}
    facts = RM.escalation_plan(store.cfg, "Meta-Tools", rec, "why")["facts"]
    assert f"culprit: {BOTH} ({BOTH_NAME})" in facts
    assert f"fix {IDEA_ONLY} ({IDEA_NAME}) (fix): parked" in facts
    facts = RM.escalation_plan(store.cfg, "Meta-Tools", {**rec, "culprit": None}, "why")["facts"]
    assert "culprit: not localized" in facts


def test_dashboard_park_mail(store, monkeypatch):
    from nightwright.agentic.dashboard import parked as PK
    st = {**S.read_state(store.cfg, BOTH), "state": "PARKED"}
    monkeypatch.setattr(PK, "_read", lambda cfg, cid: st)
    monkeypatch.setattr(PK, "_plan", lambda *a: ({}, "", []))
    monkeypatch.setattr(PK.ANS, "check_token", lambda *a: None)
    monkeypatch.setattr(Q, "apply_abandon", lambda cfg, p: {"state": "ABANDONED"})
    PK.apply(store.cfg, BOTH, {"form": "abandon", "plan_token": "t"}, None, "csrf")
    text = M.read_inbox(store.cfg, "conductor")[-1]["text"]
    assert text.startswith(f"The human abandoned {BOTH} ({BOTH_NAME}) from the dashboard")


def test_notify_steward_stores_the_name(store, monkeypatch):
    monkeypatch.setattr("nightwright.rules.projects_payload",
                        lambda cfg: {"projects": [{"name": "Meta-Tools"}]})
    state = S.read_state(store.cfg, BOTH)
    with E.reader_lock(store.cfg, "mailbox:steward:Meta-Tools"):
        Q._notify_steward(store.cfg, state, "PARKED", "why", 1, "tick")
    text = M.read_inbox(store.cfg, "steward:Meta-Tools")[-1]["text"]
    assert text.startswith(f"queue: campaign {BOTH} ({BOTH_NAME}) is PARKED")


def test_cost_escalate_files_the_name(store):
    decision = CP.Decision.__new__(CP.Decision)
    for key, value in (("facts", {"cap_usd": 5.0, "spent_usd": 6.0}), ("topic", "judgment"),
                       ("why", "x")):
        object.__setattr__(decision, key, value)
    rec = Q._cost_escalate(store.cfg, BOTH, decision, [])
    assert rec and ESC.read(store.cfg, rec["id"])["question"].startswith(
        f"{BOTH} ({BOTH_NAME}) is parked at its cost cap")


def test_plain_followers_and_queue_events_name_work(store):
    M.send(store.cfg, to="conductor", frm="human", text="hi", campaign=BOTH)
    buf = io.StringIO()
    M.follow(store.cfg, "conductor", as_json=False, from_start=True, out=buf, max_events=1,
             code_root=None, poll_s=0)
    assert f"[{BOTH}] ({BOTH_NAME})" in buf.getvalue()
    E.append(store.cfg, "parked", campaign=IDEA_ONLY, by="queue", data=PARKED)
    buf = io.StringIO()
    E.follow(store.cfg, "tester", as_json=False, from_start=True, out=buf, max_events=1,
             code_root=None, poll_s=0, types=["parked"])
    assert f"parked {IDEA_ONLY} ({IDEA_NAME})" in buf.getvalue()
    assert f"parked {IDEA_ONLY} ({IDEA_NAME})" in _run("queue", "events", "--text")


def test_quiet_follower_digest_line_names_merges(store):
    import datetime as dt
    E.append(store.cfg, "merged", campaign=BOTH, by="queue", data={"merged_sha": "a" * 40})
    start = dt.datetime.now().astimezone()
    ticks = iter(range(1000))
    buf = io.StringIO()
    E.follow(store.cfg, "conductor", as_json=False, from_start=True, out=buf, max_events=1,
             code_root=None, poll_s=0, quiet=True, types=["merged"],
             now=lambda: start + dt.timedelta(days=next(ticks)))
    assert f"merged={BOTH_NAME}" in buf.getvalue()


def test_conductor_top_campaigns_cell(store, monkeypatch):
    from nightwright.agentic import cli_conductor as CLC
    _width(monkeypatch, "160")
    rep = {"sessions": [{"session_id": "s", "found": True}], "unpriced_models": [], "by_day": [],
           "campaigns": [{"campaign": BOTH, "spec_id": "SPEC-0655", "outcome": None,
                          "conductor_usd": 1.0, "persona_usd": 2.0}],
           "idle_usd": 0.0, "persona_usd": 0.0, "subagents": None}
    monkeypatch.setattr(CLC.CC, "cost_report", lambda cfg, **kw: rep)
    monkeypatch.setattr(CLC, "summary_line", lambda rep: "summary")
    out = _run("queue", "conductor-cost")
    table = out[out.index("campaigns by conductor share"):]
    _has(table, "Meta-Tools", "IDEA-1630 / SPEC-0655", BOTH)


def test_conduct_status_parked_and_mail_cells(store, monkeypatch):
    _width(monkeypatch, "160")
    path = S.campaign_dir(store.cfg, IDEA_ONLY) / "state.json"
    path.write_text(json.dumps({**json.loads(path.read_text()), "state": "PARKED",
                                "park": PARKED}))
    M.send(store.cfg, to="conductor", frm="human", text="please", kind="request", campaign=BOTH)
    out = _run("queue", "conduct-status")
    parked = out[out.index("Parked"):out.index("Unanswered conductor mail")]
    _has(parked, "comfort-assistant", "IDEA-1132 / no spec yet", IDEA_ONLY)
    mail = out[out.index("Unanswered conductor mail"):].split("Recent events")[0]
    _has(mail, "Meta-Tools", "IDEA-1630 / SPEC-0655", BOTH)


class _Herdr:
    def __init__(self):
        self.calls = []

    def next_seq(self):
        return len(self.calls) + 1

    def call(self, args):
        self.calls.append(args)
        return True


def test_herdr_watcher_poll_carries_the_names(store, monkeypatch):
    E.append(store.cfg, "merged", campaign=BOTH, spec_id="SPEC-0655", by="queue",
             data={"merged_sha": "a" * 40})
    client = _Herdr()
    w = HW.Watcher(store.cfg, client, env={}, conductor_pane="pane-c")
    assert w.poll_events() == 1
    assert BOTH_NAME in client.calls[-1][client.calls[-1].index("--body") + 1]
    monkeypatch.setattr(w, "placements", lambda: {"steward:Meta-Tools": {"pane_id": "p1"}})
    snap = {"active_states": ("RUNNING",), "items": [
        {"project": "Meta-Tools", "state": "RUNNING", "campaign": BOTH, "loops": "2/3",
         "cost_usd": 1.0, "cap_usd": 5}]}
    monkeypatch.setattr(w, "conductor_cost", lambda sid: "")
    monkeypatch.setattr(HW, "conductor_display", lambda *a: "conductor")
    display = [d for _, target, _, d in w.targets({**snap, "active": 1, "queued": 0, "parked": 0,
                                                   "escalations": 0, "undecided": 0,
                                                   "spend_today": 0.0}) if target == "p1"]
    assert display and "IDEA-1630 / SPEC-0655 loop 2" in display[0]


def test_auto_body_of_a_record_with_no_work_is_the_question(store, monkeypatch):
    seen = []
    monkeypatch.setattr(ESC._notify_mod, "auto_argv",
                        lambda title, body, **kw: seen.append(body) or ("x", None, None))
    _argv(store, _esc(store, campaign=None, project="Meta-Tools", spec_id=None), "auto")
    assert seen == ["which way now?"]
