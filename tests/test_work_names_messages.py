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
