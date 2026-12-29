"""SPEC-0232: `nw queue escalate` and `nw escalations list|show|withdraw` through the CLI."""
import json

import pytest
from click.testing import CliRunner

from test_agentic_escalations import CID, _camp, _cfg, _parked, calls, subj  # noqa: F401
from nightwright.agentic import escalations as ESC
from nightwright.agentic import mailbox as M
from nightwright.agentic import store as S
from nightwright.cli import cli

pytestmark = pytest.mark.fast


def run(cfg, monkeypatch, *args):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    # SPEC-0863: from a checkout the list is that project's; read from outside every one
    monkeypatch.chdir(cfg["specs_dir"])
    return CliRunner().invoke(cli, list(args))


ESCALATE = ["queue", "escalate", CID, "--question", "ship it?", "--option", "yes",
            "--option", "no", "--recommend", "1", "--topic", "scope", "--fact", "gate green"]


def test_escalate_dry_run_then_yes(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    r = run(cfg, monkeypatch, *ESCALATE, "--json")
    assert r.exit_code == 0, r.output
    d = json.loads(r.output)
    assert d["schema"] == "nw.queue.escalate.v1" and d["written"] is False
    assert d["park"]["escalated_from"] == "loop_exhausted"
    assert ESC.list_all(cfg) == [] and S.read_state(cfg, CID)["park"]["reason"] == "loop_exhausted"
    r = run(cfg, monkeypatch, *ESCALATE, "--yes", "--json")
    assert r.exit_code == 0, r.output
    d = json.loads(r.output)
    assert d["written"] is True and d["escalation"]["id"] == "ESC-0001"
    assert S.read_state(cfg, CID)["park"]["reason"] == "human_decision"
    r = run(cfg, monkeypatch, *ESCALATE, "--yes")          # SPEC-0704: the same question
    assert r.exit_code == 0 and "ESC-0001 already asks this" in r.output
    assert len(ESC.list_all(cfg)) == 1 and len(M.read_inbox(cfg, "human")) == 1
    other = ["another question?" if a == ESCALATE[ESCALATE.index("--question") + 1] else a
             for a in ESCALATE]
    r = run(cfg, monkeypatch, *other, "--yes")
    assert r.exit_code != 0 and "ESC-0001" in r.output


def test_escalate_text_output_and_bad_recommend(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    r = run(cfg, monkeypatch, "queue", "escalate", "--question", "q?", "--option", "a",
            "--recommend", "3", "--yes")
    assert r.exit_code != 0 and "not an option" in r.output
    r = run(cfg, monkeypatch, "queue", "escalate", "--question", "q?", "--option", "a")
    assert r.exit_code == 0 and "not written" in r.output
    r = run(cfg, monkeypatch, "queue", "escalate", "--question", "q?", "--option", "a", "--yes")
    assert r.exit_code == 0 and "ESC-0001 opened" in r.output


@pytest.fixture
def two(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    assert run(cfg, monkeypatch, *ESCALATE, "--yes").exit_code == 0
    assert run(cfg, monkeypatch, "queue", "escalate", "--question", "global?", "--yes",
               ).exit_code == 0
    return cfg


def test_list_all_and_json(two, monkeypatch):
    cfg = two
    ESC.withdraw(cfg, "ESC-0002", "n/a", "conductor")
    r = run(cfg, monkeypatch, "escalations", "list")
    assert "ESC-0001" in r.output and "ESC-0002" not in r.output
    r = run(cfg, monkeypatch, "escalations", "list", "--all")
    assert "ESC-0001" in r.output and "ESC-0002" in r.output and "withdrawn" in r.output
    d = json.loads(run(cfg, monkeypatch, "escalations", "list", "--all", "--json").output)
    assert d["schema"] == "nw.escalation.list.v1"
    assert [e["id"] for e in d["escalations"]] == ["ESC-0002", "ESC-0001"]
    d = json.loads(run(cfg, monkeypatch, "escalations", "list", "--json").output)
    assert [e["id"] for e in d["escalations"]] == ["ESC-0001"]


def test_show_text_and_json_and_unknown(two, monkeypatch):
    cfg = two
    r = run(cfg, monkeypatch, "escalations", "show", "ESC-0001")
    assert r.exit_code == 0 and "1. yes  (recommended)" in r.output
    assert "2. no" in r.output and "gate green" in r.output
    assert "loop_exhausted → IMPLEMENTING" in r.output
    rec = json.loads(run(cfg, monkeypatch, "escalations", "show", "ESC-0001", "--json").output)
    assert rec.pop("identity")["project"]                          # SPEC-0729: never stored
    assert rec.pop("human_decision")["counts"] is False            # SPEC-0766: never stored
    assert rec == ESC.read(cfg, "ESC-0001")
    r = run(cfg, monkeypatch, "escalations", "show", "ESC-0099")
    assert r.exit_code != 0 and "no escalation ESC-0099" in r.output
    assert run(cfg, monkeypatch, "escalations", "show", "bogus").exit_code != 0


def test_withdraw_dry_run_then_yes_leaves_campaign_parked(two, monkeypatch):
    cfg = two
    r = run(cfg, monkeypatch, "escalations", "withdraw", "ESC-0001", "--reason", "settled")
    assert r.exit_code == 0 and "not written" in r.output
    assert ESC.read(cfg, "ESC-0001")["status"] == "open"
    r = run(cfg, monkeypatch, "escalations", "withdraw", "ESC-0001", "--reason", "settled",
            "--yes")
    assert r.exit_code == 0, r.output
    assert f"nw queue resume {CID} --yes" in r.output
    rec = ESC.read(cfg, "ESC-0001")
    assert rec["status"] == "withdrawn" and rec["withdrawn"]["reason"] == "settled"
    st = S.read_state(cfg, CID)
    assert st["state"] == "PARKED" and st["park"]["reason"] == "human_decision"
    assert any("ESC-0001 withdrawn: settled" in e["text"]
               for e in S.read_ledger(cfg, CID, types=["note"]))
    infos = [m for m in M.read_inbox(cfg, "human") if m["kind"] == "info"]
    assert len(infos) == 1 and "ESC-0001" in infos[0]["text"] and "settled" in infos[0]["text"]
    r = run(cfg, monkeypatch, "escalations", "withdraw", "ESC-0001", "--reason", "again",
            "--yes", "--json")
    assert r.exit_code != 0 and "not open" in r.output
    r = run(cfg, monkeypatch, "escalations", "withdraw", "ESC-0099", "--reason", "x", "--yes")
    assert r.exit_code != 0


# ---- SPEC-0235: nw escalations answer ----------------------------------------------------

def test_answer_dry_run_then_yes(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    run(cfg, monkeypatch, *ESCALATE, "--yes")
    r = run(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--choose", "no", "--json")
    assert r.exit_code == 0, r.output
    d = json.loads(r.output)
    assert d["schema"] == "nw.escalation.answer.v1" and d["written"] is False
    assert d["answer"]["choice"] == 2 and d["by"] == "human"
    assert ESC.read(cfg, "ESC-0001")["status"] == "open"
    r = run(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--choose", "no")
    assert r.exit_code == 0 and "not written" in r.output
    assert ESC.read(cfg, "ESC-0001")["status"] == "open"
    r = run(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--choose", "2", "--yes",
            "--json")
    assert r.exit_code == 0, r.output
    assert json.loads(r.output)["written"] is True
    assert ESC.read(cfg, "ESC-0001")["status"] == "answered"
    r = run(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--text", "again", "--yes")
    assert r.exit_code != 0 and "answered" in r.output


def test_answer_mixed_forms_and_missing_reason_are_usage_errors(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    run(cfg, monkeypatch, *ESCALATE, "--yes")
    for args, msg in ((["--choose", "1", "--text", "x"], "exactly one"),
                      (["--waive", "a#0"], "non-empty --reason"),
                      (["--choose", "1", "--reason", "r"], "--reason belongs"),
                      ([], "exactly one")):
        r = run(cfg, monkeypatch, "escalations", "answer", "ESC-0001", *args, "--yes")
        assert r.exit_code == 2, (args, r.output)
        assert "Usage:" in r.output and msg in r.output, (args, r.output)
    assert ESC.read(cfg, "ESC-0001")["status"] == "open"
    r = run(cfg, monkeypatch, "escalations", "answer", "ESC-0099", "--choose", "1", "--yes")
    assert r.exit_code == 1 and "no escalation ESC-0099" in r.output       # not a usage error


from test_agentic_escalations import AC4, RV  # noqa: E402


def test_answer_override_plan_output_json_and_show(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    from test_agentic_escalations import _reviewed
    _reviewed(cfg)
    st = S.read_state(cfg, CID)
    st["last_review"]["verdicts"][RV]["findings"][0]["ac"] = AC4
    S.write_state(cfg, CID, st)
    base = ["escalations", "answer", "ESC-0001", "--waive", f"{RV}#0", "--attest", AC4,
            "--reason", "checked by hand"]
    r = run(cfg, monkeypatch, *base)
    assert r.exit_code == 0, r.output
    assert f"waive {RV}#0" in r.output and "major Wrong order" in r.output
    assert f"covers: {AC4}" in r.output and "implicitly attested" in r.output
    assert "not written" in r.output and ESC.read(cfg, "ESC-0001")["status"] == "open"
    assert "human_overrides" not in S.read_state(cfg, CID)
    r = run(cfg, monkeypatch, *base, "--json")
    d = json.loads(r.output)
    assert d["schema"] == "nw.escalation.answer.v1" and d["written"] is False
    ov = d["override"]
    assert [w["id"] for w in ov["waive"]] == [f"{RV}#0"] and ov["attest"] == [AC4]
    assert ov["implicitly_attested"] == [AC4] and ov["reach"] == {AC4: [AC4]}
    assert d["answer"]["kind"] == "override" and d["answer"]["reason"] == "checked by hand"
    r = run(cfg, monkeypatch, *base, "--yes", "--json")
    assert r.exit_code == 0 and json.loads(r.output)["written"] is True
    assert [w["id"] for w in S.read_state(cfg, CID)["human_overrides"]["waive"]] == [f"{RV}#0"]
    r = run(cfg, monkeypatch, "escalations", "show", "ESC-0001")
    assert f"answered by human at" in r.output and f"waived {RV}#0" in r.output
    assert "reason: checked by hand" in r.output


def test_answer_reports_failed_wake_event(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _parked(cfg)
    run(cfg, monkeypatch, *ESCALATE, "--yes")

    def boom(*a, **kw):
        raise OSError("events log unwritable")
    monkeypatch.setattr("nightwright.agentic.escalations.E.append", boom)
    r = run(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--choose", "1", "--yes",
            "--json")
    assert r.exit_code == 0, r.output
    assert "conductor was not woken" in r.output           # stderr is mixed into the output
    d = json.loads(r.output[r.output.index("{"):])
    assert d["written"] is True and d["event_error"] == "events log unwritable"
    rec = ESC.read(cfg, "ESC-0001")
    assert rec["status"] == "answered" and "event_error" not in rec


# ---- SPEC-0704 -------------------------------------------------------------------------------

STEWARD = "steward:Meta-Tools"
ASK = ["queue", "escalate", "--question", "Accept the draft?", "--from", STEWARD, "--yes"]
ANSWER = ["escalations", "answer", "ESC-0001", "--text", "ok", "--yes"]


@pytest.fixture
def quiet_env(monkeypatch):
    for k in ("NW_MAILBOX_ADDR", "CLAUDE_CODE_SESSION_ID", "CLAUDECODE"):
        monkeypatch.delenv(k, raising=False)


def test_escalate_a_subject_without_a_campaign(subj, monkeypatch, quiet_env):
    r = run(subj, monkeypatch, *ASK, "--idea", "IDEA-7", "--json")
    assert r.exit_code == 0, r.output
    rec = ESC.read(subj, "ESC-0001")
    assert (rec["project"], rec["idea_id"], rec["spec_id"], rec["topic"]) == \
        ("Meta-Tools", "IDEA-7", "SPEC-0688", "scope")
    r = run(subj, monkeypatch, *ASK, "--spec", "SPEC-0688")
    assert r.exit_code == 0 and "ESC-0001 already asks this" in r.output
    other = [a if a != "Accept the draft?" else "Which color?" for a in ASK]
    r = run(subj, monkeypatch, *other, "--idea", "IDEA-7")
    assert r.exit_code != 0 and "--another" in r.output
    r = run(subj, monkeypatch, *other, "--idea", "IDEA-7", "--another")
    assert r.exit_code == 0 and "ESC-0002 opened" in r.output
    for args in (["show", "ESC-0001"], ["list"]):                      # named as in SPEC-0693
        out = run(subj, monkeypatch, "escalations", *args).output
        assert "Meta-Tools" in out and "IDEA-7 / SPEC-0688" in out
        assert ("about: " in out) == (args[0] == "show")


def test_an_idea_without_a_spec_says_so(subj, monkeypatch, quiet_env):
    rec = ESC.apply_escalate(subj, ESC.plan_escalate(
        subj, None, question="Which?", idea="IDEA-8", frm="conductor"))
    assert ESC.subject(subj, rec) == "Other IDEA-8 / no spec yet"
    out = run(subj, monkeypatch, "escalations", "show", "ESC-0001").output
    assert "about: " in out and "IDEA-8 / no spec yet" in out


def test_escalate_subject_refusals(subj, monkeypatch, quiet_env):
    for extra in (["--project", "Other"], ["--idea", "IDEA-8"], ["--topic", "judgment"]):
        assert run(subj, monkeypatch, *ASK, *extra).exit_code != 0
    _parked(subj)
    r = run(subj, monkeypatch, *ASK, CID, "--idea", "IDEA-7")
    assert r.exit_code != 0 and "without a campaign" in r.output
    assert ESC.list_all(subj) == []


def _session(cfg, sid, reader):
    p = S.agentic_dir(cfg) / "conductor" / "sessions.jsonl"
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(json.dumps({"session_id": sid, "reader": reader}) + "\n")


@pytest.mark.parametrize("env, by, relayed", [
    ({"NW_MAILBOX_ADDR": STEWARD}, STEWARD, None),
    ({"CLAUDE_CODE_SESSION_ID": "s1", "CLAUDECODE": "1"}, "conductor", None),
    ({"CLAUDECODE": "1"}, "human", "agent:session"),
])
def test_an_agent_session_relays_the_human_s_words(subj, monkeypatch, quiet_env, env, by,
                                                   relayed):
    run(subj, monkeypatch, *ASK, "--idea", "IDEA-7")
    _session(subj, "s1", "conductor")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    r = run(subj, monkeypatch, *ANSWER)
    assert r.exit_code != 0 and "--human-said" in r.output
    r = run(subj, monkeypatch, *ANSWER, "--by", "human")
    assert r.exit_code != 0 and "--human-said" in r.output
    if by != "human":
        r = run(subj, monkeypatch, *ANSWER, "--by", "human", "--human-said", "yes, accept")
        assert r.exit_code != 0 and f"--by {by}" in r.output
    assert ESC.read(subj, "ESC-0001")["status"] == "open"
    r = run(subj, monkeypatch, *ANSWER, "--human-said", "yes, accept")
    assert r.exit_code == 0, r.output
    assert "the Meta-Tools steward applies it" in r.output
    rec = ESC.read(subj, "ESC-0001")
    assert (rec["answered_by"], rec["answer"]["human_said"], rec["answer"].get("relayed_by")) == \
        (by, "yes, accept", relayed)
    r = run(subj, monkeypatch, "escalations", "show", "ESC-0001")
    assert "yes, accept" in r.output and f"relayed by {relayed or by}" in r.output


def test_outside_an_agent_session_the_human_answers(subj, monkeypatch, quiet_env):
    run(subj, monkeypatch, *ASK, "--idea", "IDEA-7")
    r = run(subj, monkeypatch, *ANSWER)
    assert r.exit_code == 0, r.output
    rec = ESC.read(subj, "ESC-0001")
    assert rec["answered_by"] == "human" and "human_said" not in rec["answer"]
    assert run(subj, monkeypatch, *ANSWER).exit_code != 0            # a second answer


# ---- SPEC-0766 -----------------------------------------------------------------------------

_AGENT_VARS = ("CLAUDECODE", "CLAUDE_CODE_SESSION_ID", "NW_MAILBOX_ADDR", "NW_PERSONA",
               "NW_PERSONA_RUN")


@pytest.fixture
def plain(monkeypatch):
    """A terminal without agent markers."""
    for name in _AGENT_VARS:
        monkeypatch.delenv(name, raising=False)


def _asked(cfg, monkeypatch, *extra):
    r = run(cfg, monkeypatch, "queue", "escalate", "--question", "do it?", "--option", "a",
            "--option", "b", *extra, "--yes")
    assert r.exit_code == 0, r.output


def _ok(cfg, monkeypatch, *args):
    r = run(cfg, monkeypatch, *args)
    assert r.exit_code == 0, r.output
    return r.output


def _file(cfg):
    return (ESC.escalations_dir(cfg) / "ESC-0001.json").read_bytes()


def test_show_states_the_decision_the_origin_and_the_carrier(tmp_path, monkeypatch, plain):
    cfg = _cfg(tmp_path)
    _asked(cfg, monkeypatch)
    out = _ok(cfg, monkeypatch, "escalations", "show", "ESC-0001")
    assert "human decision: no" in out and "carried out by: conductor" in out
    _ok(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--choose", "1", "--yes")
    origin = ESC.read(cfg, "ESC-0001")["answer"]["origin"]
    assert origin["via"] == "cli" and origin["host"] and origin["agent"] is None
    before = _file(cfg)
    out = _ok(cfg, monkeypatch, "escalations", "show", "ESC-0001")
    for part in ("do it?", "1. a", "answered by human at ", "chose 1 (a)",
                 "human decision: yes — given by the human", "answered from: cli on",
                 "carried out by: conductor", "answered, not yet applied"):
        assert part in out, part
    d = json.loads(_ok(cfg, monkeypatch, "escalations", "show", "ESC-0001", "--json"))
    assert d["human_decision"] == {"counts": True, "why": "given by the human"}
    assert d["carrier"] == "conductor" and d["apply"]["applied_at"] is None
    assert d["answer"]["origin"] == origin and d["answered_by"] == "human" and d["answered_at"]
    assert _file(cfg) == before


def test_show_names_a_dashboard_origin(tmp_path, monkeypatch, plain):
    cfg = _cfg(tmp_path)
    _asked(cfg, monkeypatch)
    ESC.apply_answer(cfg, ESC.plan_answer(cfg, "ESC-0001", choose="1", origin={
        "via": "dashboard", "login": "h@example", "node": "phone", "node_ip": "100.0.0.1"}))
    out = _ok(cfg, monkeypatch, "escalations", "show", "ESC-0001")
    assert "human decision: yes" in out and "answered from: dashboard (h@example, phone)" in out


@pytest.mark.parametrize("env,agent", [
    ({"CLAUDECODE": "1"}, "agent:session"),
    ({"NW_MAILBOX_ADDR": "conductor"}, "conductor"),
    ({"NW_MAILBOX_ADDR": "human"}, None),
])
def test_the_answer_marks_an_agent_session(tmp_path, monkeypatch, plain, env, agent):
    cfg = _cfg(tmp_path)
    _asked(cfg, monkeypatch, "--topic", "recovery")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    _ok(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--choose", "1", "--yes")
    rec = ESC.read(cfg, "ESC-0001")
    assert rec["answer"]["origin"]["agent"] == agent
    assert ESC.human_decision(rec)[0] is (agent is None)


def test_applied_dry_run_then_yes(tmp_path, monkeypatch, plain):
    cfg = _cfg(tmp_path)
    _asked(cfg, monkeypatch)
    _ok(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--choose", "1", "--yes")
    args = ["escalations", "applied", "ESC-0001", "--result", "did it"]
    before = _file(cfg)
    assert "not written" in _ok(cfg, monkeypatch, *args)
    assert json.loads(_ok(cfg, monkeypatch, *args, "--json"))["written"] is False
    assert _file(cfg) == before
    _ok(cfg, monkeypatch, *args, "--yes")
    block = ESC.read(cfg, "ESC-0001")["apply"]
    assert (block["applied_by"], block["result"]) == ("human", "did it") and block["applied_at"]
    out = _ok(cfg, monkeypatch, "escalations", "show", "ESC-0001")
    assert "applied by human at " in out and ": did it" in out
    r = run(cfg, monkeypatch, *args, "--yes")
    assert r.exit_code != 0 and "already applied" in r.output


@pytest.mark.parametrize("env,by", [
    ({"CLAUDECODE": "1"}, "conductor"),            # an unregistered session names the carrier
    ({"NW_MAILBOX_ADDR": "conductor"}, None),      # the default is the session's address
])
def test_applied_by_the_carrier(tmp_path, monkeypatch, plain, env, by):
    cfg = _cfg(tmp_path)
    _asked(cfg, monkeypatch)
    _ok(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--choose", "1", "--yes")
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    _ok(cfg, monkeypatch, "escalations", "applied", "ESC-0001", "--result", "done",
        *(["--by", by] if by else []), "--yes")
    assert ESC.read(cfg, "ESC-0001")["apply"]["applied_by"] == "conductor"


def test_applied_defaults_to_the_steward_session(tmp_path, monkeypatch, plain):
    cfg = _cfg(tmp_path)
    cfg["outbox_targets"] = {"Meta-Tools": {"repo_path": str(tmp_path)}}
    _asked(cfg, monkeypatch, "--from", "steward:Meta-Tools")
    _ok(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--choose", "1", "--yes")
    monkeypatch.setenv("NW_MAILBOX_ADDR", "steward:Meta-Tools")
    _ok(cfg, monkeypatch, "escalations", "applied", "ESC-0001", "--result", "done", "--yes")
    assert ESC.read(cfg, "ESC-0001")["apply"]["applied_by"] == "steward:Meta-Tools"


@pytest.mark.parametrize("setup,env,args,msg", [
    ("open", {}, [], "not answered"),
    ("moved", {}, [], "has a campaign that is not waiting"),
    ("parked", {"NW_MAILBOX_ADDR": "steward:Meta-Tools"}, [], "carried out by conductor"),
    ("old", {}, [], "no apply block"),
    ("answered", {}, ["--result", "  "], "empty --result"),
    ("answered", {}, ["--by", "steward:Meta-Tools"], "carried out by conductor"),
    ("answered", {"NW_MAILBOX_ADDR": "conductor"}, ["--by", "human"], "this session is"),
    ("answered", {"CLAUDECODE": "1"}, [], "agent session"),
    ("answered", {"CLAUDECODE": "1"}, ["--by", "human"], "agent session"),
])
def test_applied_refusals_write_nothing(tmp_path, monkeypatch, plain, setup, env, args, msg):
    cfg = _cfg(tmp_path)
    cfg["outbox_targets"] = {"Meta-Tools": {"repo_path": str(tmp_path)}}
    if setup in ("moved", "parked"):
        _parked(cfg)
        _ok(cfg, monkeypatch, *ESCALATE, "--yes")
    else:
        _asked(cfg, monkeypatch)
    if setup != "open":
        _ok(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--choose", "1", "--yes")
    if setup == "moved":
        st = S.read_state(cfg, CID)
        S.write_state(cfg, CID, {**st, "state": "IMPLEMENTING", "park": None})
    if setup == "old":
        ESC._mutate(cfg, "ESC-0001", lambda r: r.pop("apply"))
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    before = _file(cfg)
    r = run(cfg, monkeypatch, "escalations", "applied", "ESC-0001", "--result", "x", *args,
            "--yes")
    assert r.exit_code != 0 and msg in r.output, r.output
    assert _file(cfg) == before


def test_list_shows_the_unapplied_until_applied(tmp_path, monkeypatch, plain):
    cfg = _cfg(tmp_path)
    _asked(cfg, monkeypatch)
    _ok(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--choose", "1", "--yes")
    _ok(cfg, monkeypatch, "queue", "escalate", "--question", "still open?", "--yes")

    def ids(*args):
        d = json.loads(_ok(cfg, monkeypatch, "escalations", "list", *args, "--json"))
        return [r["id"] for r in d["escalations"]]

    assert ids() == ["ESC-0002"]                       # --json: the open ones only
    assert ids("--unapplied") == ["ESC-0001"] and ids("--all") == ["ESC-0002", "ESC-0001"]
    monkeypatch.setenv("COLUMNS", "100")
    out = _ok(cfg, monkeypatch, "escalations", "list")
    assert "ESC-0002" in out and "answered, not yet applied" in out
    assert "conductor" in out
    out = _ok(cfg, monkeypatch, "escalations", "list", "--unapplied")
    assert "ESC-0001" in out and "ESC-0002" not in out
    _ok(cfg, monkeypatch, "escalations", "applied", "ESC-0001", "--result", "done", "--yes")
    assert "ESC-0001" not in _ok(cfg, monkeypatch, "escalations", "list")
    assert ids("--unapplied") == []


def test_a_parked_campaign_answer_is_shown_listed_and_applied(tmp_path, monkeypatch, plain):
    """SPEC-0821."""
    cfg = _cfg(tmp_path)
    _parked(cfg)
    _ok(cfg, monkeypatch, *ESCALATE, "--yes")
    assert "carried out by: conductor" in _ok(cfg, monkeypatch, "escalations", "show",
                                              "ESC-0001")
    _ok(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--choose", "1", "--yes")
    out = _ok(cfg, monkeypatch, "escalations", "show", "ESC-0001")
    assert "carried out by: conductor" in out and "answered, not yet applied" in out
    monkeypatch.setenv("COLUMNS", "100")
    for args in ((), ("--unapplied",)):
        out = _ok(cfg, monkeypatch, "escalations", "list", *args)
        for part in ("ESC-0001", "answered, not yet applied", "carried out by: conductor"):
            assert part in out, part
    monkeypatch.setenv("NW_MAILBOX_ADDR", "conductor")
    _ok(cfg, monkeypatch, "escalations", "applied", "ESC-0001", "--result", "stays", "--yes")
    assert ESC.read(cfg, "ESC-0001")["apply"]["applied_by"] == "conductor"
    out = _ok(cfg, monkeypatch, "escalations", "show", "ESC-0001")
    assert "applied by conductor at " in out and "not yet applied" not in out
    assert "ESC-0001" not in _ok(cfg, monkeypatch, "escalations", "list", "--unapplied",
                                 "--all-projects")              # SPEC-0863: the conductor


def test_the_carrier_completer_offers_no_human(tmp_path, monkeypatch):
    from nightwright import completion as C
    cfg = _cfg(tmp_path)
    cfg["outbox_targets"] = {"Meta-Tools": {"repo_path": str(tmp_path)}}
    monkeypatch.setattr(C, "_cfg_from_ctx", lambda ctx: cfg)
    got = [i.value for i in C.complete_carrier(None, None, "")]
    assert "conductor" in got and "steward:Meta-Tools" in got and "human" not in got


def test_escalate_refuses_a_bad_carrier(tmp_path, monkeypatch, plain):
    cfg = _cfg(tmp_path)
    r = run(cfg, monkeypatch, "queue", "escalate", "--question", "q?", "--carrier",
            "steward:Nope", "--yes")
    assert r.exit_code != 0 and "--carrier" in r.output and ESC.list_all(cfg) == []
