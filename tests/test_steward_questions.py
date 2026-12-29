"""SPEC-0718: a park question a steward does not answer goes to the human."""
import contextlib
import datetime as dt
import json
import os
import threading
import time
from pathlib import Path

import pytest
import waits
from click.testing import CliRunner

from nightwright.agentic import conductor_cost as CC
from nightwright.agentic import decisions as DEC
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import gate_results as GR
from nightwright.agentic import mailbox as M
from nightwright.agentic import queue as Q
from nightwright.agentic import steward_questions as SQ
from nightwright.agentic import steward_wake as SW
from nightwright.agentic import store as S
from nightwright.agentic.cli_escalations import escalations_group
from nightwright.agentic.cli_mailbox import mailbox_group
from nightwright.agentic.dashboard import inbox as IB
from nightwright.agentic.dashboard import parked as PK
from nightwright.cli import cli

pytestmark = pytest.mark.fast

ADDR = "steward:Demo"
PID = os.getpid()


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    for key in ("HERDR_ENV", "HERDR_PANE_ID", "CLAUDE_PID", "CLAUDE_CODE_SESSION_ID"):
        monkeypatch.delenv(key, raising=False)
    (tmp_path / "cfg").mkdir()
    (tmp_path / "cfg" / "mappings.yaml").write_text("{}\n")
    return {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg"),
            "outbox_targets": {"Demo": {"repo_path": str(tmp_path)}}, "project_axis": "bucket",
            "specs_dir": str(tmp_path / "specs"), "escalations": {"notify": "none"},
            "agentic": {}}


def later(seconds):
    return dt.datetime.now().astimezone() + dt.timedelta(seconds=seconds)


def park(cfg, cid, detail="pcb updated itself to 2.1.0", reason="implementer_blocked",
         gate=None, **extra):
    S.create_campaign(cfg, {"id": cid, "spec_id": f"SPEC-{cid[-4:]}", "project": "Demo",
                            "kind": "spec", "state": "IMPLEMENTING", "counters": {},
                            "repo": {"root": cfg["data_dir"]}, **extra})
    if gate is not None:
        log_gate(cfg, cid, *gate)
    st = S.read_state(cfg, cid)
    Q._park(cfg, st, reason, detail, "IMPLEMENTING")
    assert S.read_state(cfg, cid)["state"] == "PARKED"
    return cid


def red(*tests, name="test", **fields):
    """One failed required gate result naming `tests`."""
    return {"name": name, "required": True, "ok": False, "timed_out": False,
            "summary": {"failing": list(tests)}, **fields}


def log_gate(cfg, cid, *results, ok=False):
    S.append_event(cfg, cid, "gate", {"gate_seq": 1, "ok": ok, "started_at": S.now_iso(),
                                      "duration_s": 0.0, "results": list(results)})


def ask(cfg, *cids, cause=None, text="which pcb?", **kw):
    return M.send(cfg, to=ADDR, frm="conductor", kind="question", text=text,
                  campaign=cids[0], campaigns=list(cids) if len(cids) > 1 else None,
                  cause_key=cause, **kw)


def answer(cfg, **kw):
    return M.send(cfg, to="conductor", frm=ADDR, kind="answer", text="leave it, I am on it", **kw)


def silent(cfg, status="open"):
    return [r for r in ESC.list_all(cfg, status) if r.get("kind") == SQ.KIND]


UNANSWERED = "Unanswered:"
SAME = "The steward did answer, about the same cause:"
OTHER = "Other answers of the steward, not recorded as about these parks:"


def section(rec, title):
    """The `- ` lines under `title` in a record's text; [] without that section."""
    lines = rec["question"].split("\n")
    out = []
    for line in lines[lines.index(title) + 1:] if title in lines else []:
        if not line.startswith("- "):
            break
        out.append(line)
    return out


def asked_of(rec):
    """The question texts under `Unanswered:`, in order."""
    return [line.split(": ", 1)[1] for line in section(rec, UNANSWERED)]


def snapshot(cfg, *cids):
    return {c: (S.read_state(cfg, c)["state"], S.read_state(cfg, c)["park"],
                len(S.read_ledger(cfg, c, types=["note"]))) for c in cids}


# ---- asking: presence and wake ---------------------------------------------------------------

def send_cli(cfg, *args):
    res = CliRunner().invoke(mailbox_group, ["send", "--to", ADDR, "--from", "conductor",
                                             "--kind", "question", *args, "why?"], obj=cfg)
    assert res.exit_code == 0, res.output
    return res.output


def test_send_says_nobody_follows(cfg):
    assert f"nobody is following {ADDR}" in send_cli(cfg)
    got = json.loads(send_cli(cfg, "--json"))["reader"]
    assert got["followed"] is False and got["woken"] is False and got["why"]
    with E.reader_lock(cfg, f"mailbox:{ADDR}"):
        assert "nobody" not in send_cli(cfg)
        assert "reader" not in json.loads(send_cli(cfg, "--json"))


def test_send_stores_what_the_human_will_need(cfg):
    out = send_cli(cfg, "--campaign", "A", "--campaign", "B", "--cause", "pcb-tool-updated",
                   "--option", "pin it", "--option", "wait", "--recommend", "1", "--json")
    rec = json.loads(out)
    assert rec["campaign"] == "A" and rec["campaigns"] == ["A", "B"]
    assert rec["cause_key"] == "pcb-tool-updated"
    assert rec["options"] == ["pin it", "wait"] and rec["recommendation"] == 1
    res = CliRunner().invoke(mailbox_group, ["send", "--to", "conductor", "--from", "human",
                                             "--cause", "x", "hi"], obj=cfg)
    assert res.exit_code == 2


class Herdr:
    def __init__(self, env, front, status="idle"):
        self.env, self.front, self.calls, self.status = env, front, [], status

    def call_json(self, args):
        self.calls.append(args)
        if args[:2] == ["pane", "get"]:
            return {"pane": {"agent_status": self.status}} if self.status else None
        return {"process_info": {"shell_pid": 1, "foreground_process_group_id": 2,
                                 "foreground_processes": [{"pid": p} for p in self.front]}}

    def call(self, args):
        self.calls.append(args)
        return True


@pytest.fixture
def herdr_env(tmp_path):
    exe = tmp_path / "bin" / "herdr"
    exe.parent.mkdir()
    exe.write_text("#!/bin/sh\n")
    exe.chmod(0o755)
    return {"HERDR_ENV": "1", "PATH": str(exe.parent)}


def follow(cfg, monkeypatch, sid, pid=PID):
    for key, value in (("HERDR_ENV", "1"), ("HERDR_PANE_ID", "w1:p1"),
                       ("CLAUDE_CODE_SESSION_ID", sid), ("CLAUDE_PID", str(pid))):
        monkeypatch.setenv(key, value)
    M.follow(cfg, ADDR, stop=lambda: True, poll_s=0, code_root=None, out=open(os.devnull, "w"))


@pytest.mark.parametrize("launched", [False, True])
def test_stopped_follower_is_woken_once(cfg, monkeypatch, herdr_env, launched):
    if launched:            # `nw launch` registers with an empty env: no claude_pid
        assert CC.record_session(cfg, ADDR, {}, source="launch",
                                 session_id="s1")["claude_pid"] is None
    follow(cfg, monkeypatch, "s1")
    assert [r["claude_pid"] for r in CC.sessions(cfg, ADDR)] == [PID]
    client = Herdr(herdr_env, [PID])
    woken, why = SW.wake(cfg, ADDR, f"{ADDR}:1", client=client)
    assert woken, why
    assert client.calls == [
        ["pane", "process-info", "--pane", "w1:p1"], ["pane", "get", "w1:p1"],
        ["pane", "run", "w1:p1", f"nw: {ADDR}:1 is waiting for {ADDR}. Arm the mailbox "
         "follower (/nw-steward) and answer it."]]


def test_wake_refusals_type_nothing(cfg, monkeypatch, herdr_env):
    def refused(client, why, conf=cfg):
        woken, got = SW.wake(conf, ADDR, "m", client=client)
        assert not woken and why in got, got
        assert not [c for c in client.calls if c[1] == "run"]

    refused(Herdr(herdr_env, [PID]), "no steward session")
    follow(cfg, monkeypatch, "s1")
    refused(Herdr(herdr_env, [PID + 1]), "not in pane")
    for status in ("blocked", "working", "unknown"):          # a dialog would take the Enter
        refused(Herdr(herdr_env, [PID], status), f"is {status}, not idle")
    refused(Herdr(herdr_env, [PID], None), "is unreadable")
    assert SW.wake(cfg, ADDR, "m", client=Herdr(herdr_env, [PID], "done"))[0]
    refused(Herdr({"PATH": ""}, [PID]), "herdr pane")
    refused(Herdr(herdr_env, [PID]), "steward_wake", {**cfg, "agentic": {"steward_wake": False}})
    follow(cfg, monkeypatch, "s2", pid=2 ** 22 + 7)          # no such process
    refused(Herdr(herdr_env, [2 ** 22 + 7]), "no live session")


# ---- which parks wait, and the hand-over -----------------------------------------------------

def test_replay_three_parks_one_record_and_a_fourth_joins(cfg):
    a, b, c = (park(cfg, f"BW-000{i}") for i in (1, 2, 3))
    ask(cfg, a, b, c, cause="pcb-tool-updated", options=["pin pcb", "wait"], recommendation=1)
    before = snapshot(cfg, a, b, c)
    SQ.tick(cfg, later(590))
    assert not silent(cfg)
    SQ.tick(cfg, later(601))
    SQ.tick(cfg, later(602))
    rec, = silent(cfg)
    assert rec["campaigns"] == [a, b, c] and rec["topic"] == "scope"
    assert not ESC.eligible(rec)
    assert [o["label"] for o in rec["options"]] == ["pin pcb", "wait"]
    assert rec["recommendation"] == 1 and "which pcb?" in rec["question"]
    assert snapshot(cfg, a, b, c) == before
    mails = len(M.read_inbox(cfg, "human"))

    d = park(cfg, "BW-0004")
    ask(cfg, d, cause="pcb-tool-updated")
    SQ.tick(cfg, later(603))
    rec, = silent(cfg)
    assert rec["campaigns"] == [a, b, c, d] and f"- {d}:" in rec["question"]
    assert len(M.read_inbox(cfg, "human")) == mails

    payload = Q.queue_payload(cfg)
    rows = {r["campaign"]: r for r in payload["items"]}
    assert rows[d]["waits_for"] == {"who": "human", "followed": None, "asks_human_at": None,
                                    "escalation_id": rec["id"]}
    assert rows[d]["park"]["owner"] == "human"
    needs = Q.dashboard_payload(cfg)["needs_you"]
    assert {r["campaign"] for r in needs} == {a, b, c, d}
    assert IB.park_entries(cfg, needs) == []


def test_waiting_work_shortens_the_deadline(cfg, monkeypatch):
    a = park(cfg, "BW-0001")
    ask(cfg, a)
    for cid, ref in (("BW-0002", a), ("BW-0003", "BW-0002")):
        S.create_campaign(cfg, {"id": cid, "spec_id": f"SPEC-{cid[-4:]}", "project": "Demo",
                                "kind": "spec", "state": "QUEUED", "repo": {}})
    refs = {"BW-0002": a, "BW-0003": "BW-0002"}
    monkeypatch.setattr(Q, "backlog_readiness", lambda c, st: (False, []))
    monkeypatch.setattr(Q, "after_entries", lambda st: [{"ref": refs[st["id"]]}])
    SQ.tick(cfg, later(290))
    assert not silent(cfg)
    SQ.tick(cfg, later(301))
    assert silent(cfg)


@pytest.mark.parametrize("kind,waits_on", [("ask_steward", None), ("wait", "steward")])
def test_a_decision_without_a_mail_starts_the_clock(cfg, kind, waits_on):
    a = park(cfg, "BW-0001")
    DEC.record(cfg, kind=kind, rule="parked.x", rationale="with the steward", campaign=a,
               waits_on=waits_on)
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    assert [o["label"] for o in rec["options"]] == list(SQ.DEFAULT_OPTIONS)
    assert rec["recommendation"] is None


@pytest.mark.parametrize("holder,filed", [(ADDR, 0), ("steward:Other", 1), ("conductor", 1)])
def test_a_stewards_own_hold_is_no_unanswered_question(cfg, holder, filed):
    """SPEC-0736"""
    a = park(cfg, "BW-0001", reason="human")
    st = S.read_state(cfg, a)
    st["park"]["park_request"] = {"reason": "human", "detail": "d", "at": S.now_iso(), "by": holder}
    S.write_state(cfg, a, st)
    DEC.record(cfg, kind="wait", rule="parked.held", rationale="left to its holder", campaign=a,
               waits_on="steward")
    SQ.tick(cfg, later(601))
    assert len(silent(cfg)) == filed
    if not filed:                                   # a question it is really asked still counts
        ask(cfg, a)
        SQ.tick(cfg, later(601))
        assert len(silent(cfg)) == 1


def test_derived_cause_groups_and_separates(cfg):
    a = park(cfg, "BW-0001", "tool 2.1.0 broke BW-0001 at 2026-12-26T23:06:00+00:00 abc1234f")
    b = park(cfg, "BW-0002", "tool 2.2.0 broke BW-0002 at 2026-12-26T23:07:00+00:00 fee9999a")
    c = park(cfg, "BW-0003", "the disk is full")
    for cid in (a, b, c):
        ask(cfg, cid)
    SQ.tick(cfg, later(601))
    assert sorted(r["campaigns"] for r in silent(cfg)) == [[a, b], [c]]


def test_excluded_parks(cfg):
    human = park(cfg, "BW-0001", reason="human_decision")
    auto = park(cfg, "BW-0002")
    st = S.read_state(cfg, auto)
    st["park"]["auto"] = {"rule": "x"}
    S.write_state(cfg, auto, st)
    escalated = park(cfg, "BW-0003")
    ask(cfg, human, auto, escalated)
    ESC.apply_escalate(cfg, ESC.plan_escalate(cfg, escalated, question="q?"))
    SQ.tick(cfg, later(601))
    assert not silent(cfg)


def test_zero_turns_the_hand_over_off(cfg):
    ask(cfg, park(cfg, "BW-0001"))
    cfg["agentic"] = {"events": {"steward_answer_s": 0}}
    SQ.tick(cfg, later(10_000))
    assert not silent(cfg)


def test_answer_before_the_deadline_files_nothing_until_a_new_question(cfg, monkeypatch):
    a = park(cfg, "BW-0001")
    q = ask(cfg, a)
    answer(cfg, re=q["id"])
    DEC.record(cfg, kind="wait", rule="parked.x", rationale="they are on it", campaign=a,
               waits_on="steward")
    SQ.tick(cfg, later(10_000))
    assert not silent(cfg)
    real = S.now_iso                    # mail timestamps have one-second resolution
    monkeypatch.setattr(S, "now_iso", lambda now=None: real(now or later(2)))
    ask(cfg, a)
    SQ.tick(cfg, later(610))
    assert silent(cfg)


def test_answer_after_filing_withdraws_the_record(cfg):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")
    ask(cfg, a, b, cause="x")
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    before = snapshot(cfg, a, b)
    msg = answer(cfg, campaign=b)
    SQ.tick(cfg, later(602))
    SQ.tick(cfg, later(5000))
    assert not silent(cfg)
    gone, = silent(cfg, "withdrawn")
    assert msg["id"] in gone["withdrawn"]["reason"]
    assert snapshot(cfg, a, b) == before
    assert Q.queue_payload(cfg)["items"][0]["park"]["owner"] == "conductor"


def test_human_answer_is_not_filed_again(cfg):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")
    ask(cfg, a, b, cause="x")
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    st = {**S.read_state(cfg, a), "id": a}
    DEC.record(cfg, kind="wait", rule="parked.x", rationale="steward has it", campaign=a,
               waits_on="steward")
    handover = PK.handover(cfg, a, st, S.read_ledger(cfg, a))
    assert (handover["owner"], handover["waits_on"], handover["question"]["id"]) == (
        "human", "you", rec["id"])
    assert "answered" not in handover

    ESC.apply_answer(cfg, ESC.plan_answer(cfg, rec["id"], choose=1, by="human"))
    events = [json.loads(line) for line in E.events_path(cfg).read_text().splitlines()]
    event = [e for e in events if e.get("type") == "escalation_answered"][-1]
    assert event["data"]["campaigns"] == [a, b]
    assert any("answered by human" in m["text"] for m in M.read_inbox(cfg, ADDR))
    SQ.tick(cfg, later(5000))
    assert not silent(cfg) and len(ESC.list_all(cfg)) == 1
    handover = PK.handover(cfg, a, st, S.read_ledger(cfg, a))
    assert (handover["owner"], handover["waits_on"], handover["answered"]) == (
        "conductor", "conductor", rec["id"])
    assert handover["question"] is None
    row = Q.queue_payload(cfg)["items"][0]
    assert row["waits_for"]["who"] == "conductor" and row["park"]["answered"] == rec["id"]


def test_a_campaign_that_leaves_the_park_is_pruned(cfg):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")
    ask(cfg, a, b, cause="x")
    SQ.tick(cfg, later(601))
    st = S.read_state(cfg, a)
    st["state"] = "ABANDONED"
    S.write_state(cfg, a, st)
    SQ.tick(cfg, later(602))
    assert silent(cfg)[0]["campaigns"] == [b]
    st = S.read_state(cfg, b)
    st["state"] = "ABANDONED"
    S.write_state(cfg, b, st)
    SQ.tick(cfg, later(603))
    assert not silent(cfg)


def test_a_failed_filing_is_journaled_and_retried(cfg, monkeypatch):
    ask(cfg, park(cfg, "BW-0001"))
    failures = []
    monkeypatch.setattr(Q, "journal", lambda c, event, **kw: failures.append(event))
    with monkeypatch.context() as m:
        m.setattr(ESC, "apply_escalate", lambda *a: (_ for _ in ()).throw(OSError("full")))
        SQ.tick(cfg, later(601))
    assert failures == ["steward_question_failed"] and not silent(cfg)
    SQ.tick(cfg, later(602))
    assert silent(cfg)


def test_rows_say_whom_a_park_waits_for(cfg):
    a = park(cfg, "BW-0001")
    ask(cfg, a)
    row = Q.queue_payload(cfg)["items"][0]
    assert row["waits_for"]["who"] == ADDR and row["waits_for"]["followed"] is False
    assert row["waits_for"]["asks_human_at"] and row["waits_for"]["escalation_id"] is None
    assert row["waits_for_text"].startswith(f"{ADDR} (nobody following) · asks you in ")
    dash, = Q.dashboard_payload(cfg)["conductor_handling"]
    assert dash["waits_for"]["who"] == ADDR


# ---- an answer covers its cause, and only what was asked before it ---------------------------

def clock_ahead(monkeypatch, seconds):
    """Everything written from here on is stamped `seconds` later."""
    real = S.now_iso
    monkeypatch.setattr(S, "now_iso", lambda now=None: real(now or later(seconds)))


def resume(cfg, cid):
    Q._transition(cfg, S.read_state(cfg, cid), "IMPLEMENTING", "resumed")


def wait_on_steward(cfg, cid):
    DEC.record(cfg, kind="wait", rule="parked.x", rationale="the steward has it", campaign=cid,
               waits_on="steward")


@pytest.mark.parametrize("sibling", ["question", "decision"])
def test_the_answer_still_covers_the_cause_after_its_campaign_left(cfg, sibling):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")
    q = ask(cfg, a, cause=None if sibling == "decision" else "x")
    if sibling == "question":
        ask(cfg, b, cause="x")
    else:
        DEC.record(cfg, kind="ask_steward", rule="parked.x", rationale="asked", campaign=b)
    answer(cfg, re=q["id"], campaign=a)
    resume(cfg, a)
    SQ.tick(cfg, later(10_000))
    assert not ESC.list_all(cfg)


def test_an_answer_naming_a_departed_campaign_covers_nothing(cfg, monkeypatch):
    """SPEC-0778 §2"""
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")
    ask(cfg, a, cause="x")
    ask(cfg, b, cause="x")
    SQ.tick(cfg, later(601))
    resume(cfg, a)
    SQ.tick(cfg, later(602))
    clock_ahead(monkeypatch, 5)
    answer(cfg, campaign=a)
    SQ.tick(cfg, later(603))
    rec, = silent(cfg)
    assert rec["campaigns"] == [b] and len(ESC.list_all(cfg)) == 1


@pytest.mark.parametrize("which", ["re-parked", "new"])
def test_a_wait_on_a_later_park_starts_the_clock(cfg, monkeypatch, which):
    a = park(cfg, "BW-0001")
    ask(cfg, a)
    answer(cfg, campaign=a)
    clock_ahead(monkeypatch, 5)
    if which == "new":
        cid = park(cfg, "BW-0002")
    else:
        cid = a
        resume(cfg, a)
        st = S.read_state(cfg, a)
        Q._park(cfg, st, "implementer_blocked", "pcb updated itself to 2.1.0", "IMPLEMENTING")
    wait_on_steward(cfg, cid)
    SQ.tick(cfg, later(700))
    rec, = silent(cfg)
    assert rec["campaigns"] == [cid]


# ---- what rows, the drilldown and the CLI say ------------------------------------------------

def handover(cfg, cid):
    return PK.handover(cfg, cid, {**S.read_state(cfg, cid), "id": cid}, S.read_ledger(cfg, cid))


def test_followed_readers_are_reported(cfg):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002", "the disk is full")
    ask(cfg, a)
    with E.reader_lock(cfg, f"mailbox:{ADDR}"), E.reader_lock(cfg, "conductor"):
        rows = {r["campaign"]: r for r in Q.queue_payload(cfg)["items"]}
    assert rows[a]["waits_for"]["who"] == ADDR and rows[b]["waits_for"]["who"] == "conductor"
    for row in rows.values():
        assert row["waits_for"]["followed"] is True
        assert "nobody following" not in row["waits_for_text"]


def test_handover_carries_the_words(cfg):
    a = park(cfg, "BW-0001")
    ask(cfg, a)
    got = handover(cfg, a)
    assert got["waits_for"]["who"] == ADDR and got["waits_for"]["asks_human_at"]
    assert got["waits_for_text"].startswith(f"{ADDR} (nobody following) · asks you in ")
    SQ.tick(cfg, later(601))
    got = handover(cfg, a)
    assert got["waits_for"]["who"] == "human" and got["waits_for_text"] == "you"
    assert got["waits_for"]["escalation_id"] == silent(cfg)[0]["id"]


def test_a_human_hold_wins_over_an_answered_record_and_an_open_one(cfg):
    a = park(cfg, "BW-0001")
    ask(cfg, a)
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    st = S.read_state(cfg, a)
    st["park"]["park_request"] = {"reason": "human", "detail": "hold", "by": "human",
                                  "at": S.now_iso()}
    S.write_state(cfg, a, st)
    for answered in (False, True):
        if answered:
            ESC.apply_answer(cfg, ESC.plan_answer(cfg, rec["id"], choose=1, by="human"))
        got, row = handover(cfg, a), Q.queue_payload(cfg)["items"][0]
        assert (got["owner"], got["waits_on"]) == ("human", "you") and "answered" not in got
        assert row["park"]["owner"] == "human" and "answered" not in row["park"]
        assert row["waits_for"]["who"] == "human"


def test_a_record_withdrawn_by_hand_is_not_filed_again(cfg):
    ask(cfg, park(cfg, "BW-0001"))
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    ESC.withdraw(cfg, rec["id"], "handled elsewhere", "conductor")
    SQ.tick(cfg, later(5000))
    assert not silent(cfg) and len(ESC.list_all(cfg)) == 1


def test_show_and_list_name_every_campaign(cfg):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")
    ask(cfg, a, b, cause="x")
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    assert ESC.subject(cfg, rec) == f"Demo: {a}, {b}"
    run = CliRunner(env={"COLUMNS": "200"})
    shown = run.invoke(escalations_group, ["show", rec["id"]], obj=cfg)
    assert f"campaigns: {a}, {b}" in shown.output, shown.output
    # SPEC-0863: from a checkout the list is that project's, and these records are Demo's
    listed = run.invoke(escalations_group, ["list", "--all-projects"], obj=cfg).output
    assert a in listed and b in listed


def test_registration_never_stops_the_follower_and_keeps_the_pid(cfg, monkeypatch):
    def pids():
        return [r["claude_pid"] for r in CC.sessions(cfg, ADDR)]
    follow(cfg, monkeypatch, "s1", pid=111)
    follow(cfg, monkeypatch, "s1", pid="")          # no numeric CLAUDE_PID: nothing erased
    assert pids() == [111]
    follow(cfg, monkeypatch, "s1", pid=222)         # resumed: replaced
    assert pids() == [222]

    def broken(*a, **kw):
        raise OSError("full")
    monkeypatch.setattr(CC, "record_session", broken)
    M.send(cfg, to=ADDR, frm="conductor", text="still there?")
    cursor = E.cursor_get(cfg, f"mailbox:{ADDR}")
    follow(cfg, monkeypatch, "s2")
    assert E.cursor_get(cfg, f"mailbox:{ADDR}") == cursor + 1


@pytest.mark.parametrize("skill,phrases", [
    ("nw-conduct", ["--kind question --cause <short-slug> --campaign <id> [--campaign <id> …]",
                    '[--option "…" --option "…" --recommend N]', "naming every affected campaign",
                    "do not file a second one",
                    "apply the answer to each of those campaigns that is still parked",
                    "`data.campaigns`", "armed or not",
                    "nw queue decision <id> --same-cause-as <other-id>",
                    "nw queue decision <id> --answered-by <msg_id>",
                    "A link alone does not apply an older answer to a newer park"]),
    ("nw-steward", ["Always pass `--re`", "--kind answer --re <msg_id>",
                    "--campaign <id> --needs-user no", "--campaign <id> --needs-user yes"])])
def test_the_skills_say_how_park_questions_work(skill, phrases):
    root = Path(__file__).resolve().parent.parent / "skills"
    text = " ".join((root / skill / "SKILL.md").read_text(encoding="utf-8").split())
    for phrase in phrases:
        assert phrase in text, phrase
    assert "steward_answer_timeout_s" not in text


# ---- a reply that waits on the user (SPEC-0769) -----------------------------------------------

TEXT = "I am checking with the user which pcb to pin"


def run_reply(cfg, *args, text=TEXT):
    return CliRunner().invoke(mailbox_group, ["send", "--to", "conductor", "--from", ADDR,
                                              "--kind", "answer", *args, text], obj=cfg)


def reply(cfg, *args, needs="yes", text=TEXT):
    res = run_reply(cfg, "--needs-user", needs, "--json", *args, text=text)
    assert res.exit_code == 0, res.output
    return json.loads(res.output)


def asks_records(cfg, status="open"):
    return [r for r in ESC.list_all(cfg, status) if r.get("kind") == SQ.ASKS]


def inbox(cfg):
    return M.read_inbox(cfg, "conductor")


def abandon(cfg, cid):
    st = S.read_state(cfg, cid)
    st["state"] = "ABANDONED"
    S.write_state(cfg, cid, st)


def labels(rec):
    return [o["label"] for o in rec["options"]]


def test_reply_about_park_needs_flag(cfg):
    a = park(cfg, "BW-20261227-aaaa")
    q = ask(cfg, a)
    for args, text in ((["--campaign", a], "ok"), (["--re", q["id"], "--no-campaign"], "ok"),
                       ([], f"{a} can wait")):
        res = run_reply(cfg, *args, text=text)
        assert res.exit_code == 2, res.output
        assert "--needs-user yes" in res.output and "--needs-user no" in res.output
    assert not inbox(cfg) and not ESC.list_all(cfg)
    resume(cfg, a)
    assert run_reply(cfg, "--campaign", a).exit_code == 0       # not parked
    assert run_reply(cfg, text="nothing to report").exit_code == 0
    base = ["send", "--to", "conductor", "--from", ADDR, "--needs-user", "no", "hi"]
    assert CliRunner().invoke(mailbox_group, base, obj=cfg).exit_code == 2      # not a reply
    b = park(cfg, "BW-0002")
    info = ["send", "--to", "conductor", "--from", ADDR, "--campaign", b, "fyi"]
    assert CliRunner().invoke(mailbox_group, info, obj=cfg).exit_code == 0      # not a reply
    sent = len(inbox(cfg))
    res = run_reply(cfg, "--needs-user", "yes", "--campaign", a)                # nothing parked
    assert res.exit_code == 2 and len(inbox(cfg)) == sent and not ESC.list_all(cfg)


def test_needs_user_no_refuses_waiting_phrases(cfg):
    a = park(cfg, "BW-0001")
    for text in ("Asking   the\nUSER now", "still Waiting for the user"):
        res = run_reply(cfg, "--needs-user", "no", "--campaign", a, text=text)
        assert res.exit_code == 2, res.output
    assert not inbox(cfg)
    assert reply(cfg, "--campaign", a, needs="no", text="leave it")["needs_user"] == "no"
    assert not ESC.list_all(cfg)


def test_yes_reply_files_steward_asks_record(cfg, monkeypatch):
    a = park(cfg, "BW-0001")
    q = ask(cfg, a, cause="pcb")
    real, seen = M.send, []

    def send(c, **kw):
        if kw["to"] == "conductor":
            seen.append(len(asks_records(c)))
        return real(c, **kw)
    monkeypatch.setattr(M, "send", send)
    with monkeypatch.context() as m:                    # no record: no mail
        m.setattr(ESC, "apply_escalate", lambda *x: (_ for _ in ()).throw(OSError("full")))
        res = run_reply(cfg, "--needs-user", "yes", "--re", q["id"])
        assert res.exit_code == 1 and "no mail was sent" in res.output
    assert not inbox(cfg)

    got = reply(cfg, "--re", q["id"])
    rec, = asks_records(cfg)
    assert seen == [1] and got["escalations"] == [rec["id"]] and got["needs_user"] == "yes"
    assert (rec["campaign"], rec["project"], rec["by"], rec["topic"]) == (
        None, "Demo", "conductor", "scope")
    assert ESC.human_only(rec) and not ESC.eligible(rec)
    assert rec["steward"] == ADDR and rec["cause_key"] == "pcb" and rec["asked_at"]
    assert rec["campaigns"] == [a] and rec["questions"] == [q["id"]] and rec["after_seq"] == 0
    assert rec["parks"][a]["line"].startswith(f"- {a}: implementer_blocked")
    assert rec["intro"] == f"{ADDR} waits for you. Parked for one cause (pcb):"
    assert rec["asked"] == f"{ADDR} says: {TEXT}"
    assert rec["question"] == "\n".join([rec["intro"], rec["parks"][a]["line"], rec["asked"]])
    assert labels(rec) == list(SQ.DEFAULT_OPTIONS) and rec["recommendation"] is None

    b = park(cfg, "BW-0002", "the disk is full")        # the mail fails after the record
    with monkeypatch.context() as m:
        m.setattr(M, "send", lambda c, **kw: real(c, **kw) if kw["to"] != "conductor"
                  else (_ for _ in ()).throw(OSError("disk")))
        res = run_reply(cfg, "--needs-user", "yes", "--campaign", b, "--option", "free space",
                        "--option", "wait", "--recommend", "2")
    other = next(r for r in asks_records(cfg) if r["campaigns"] == [b])
    assert res.exit_code == 1 and other["id"] in res.output
    assert labels(other) == ["free space", "wait"] and other["recommendation"] == 2
    got = reply(cfg, "--campaign", b, "--option", "free space", "--option", "wait")
    assert got["escalations"] == [other["id"]] and len(asks_records(cfg)) == 2
    assert got["options"] == ["free space", "wait"]

    c = park(cfg, "BW-0003")
    ESC.apply_escalate(cfg, ESC.plan_escalate(cfg, c, question="q?"))
    res = run_reply(cfg, "--needs-user", "yes", "--campaign", c)
    assert res.exit_code == 0 and "already covered" in res.output, res.output
    assert len(asks_records(cfg)) == 2


def test_one_record_per_cause_join_and_replace(cfg):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002", "the disk is full")
    got = reply(cfg, "--campaign", a, "--campaign", b)
    assert len(got["escalations"]) == 2 == len(asks_records(cfg))
    first, = [r for r in asks_records(cfg) if r["campaigns"] == [a]]
    mails = len(M.read_inbox(cfg, "human"))

    c = park(cfg, "BW-0003")
    got = reply(cfg, "--campaign", c, text="the user has not replied")
    assert got["escalations"] == [first["id"]] and len(M.read_inbox(cfg, "human")) == mails
    joined = ESC.read(cfg, first["id"])
    assert joined["campaigns"] == [a, c] and joined["after_seq"] > first["after_seq"]
    assert joined["asked"].splitlines() == [f"{ADDR} says: {TEXT}",
                                            f"{ADDR} says: the user has not replied"]
    assert joined["question"].endswith(joined["asked"])

    q = ask(cfg, c, cause=joined["cause_key"])
    got = reply(cfg, "--re", q["id"], "--option", "pin", "--option", "wait")
    new = ESC.read(cfg, got["escalations"][0])
    assert new["id"] != first["id"] and ESC.read(cfg, first["id"])["status"] == "withdrawn"
    assert new["campaigns"] == [a, c] and set(new["parks"]) == {a, c}
    assert new["questions"] == [q["id"]] and labels(new) == ["pin", "wait"]
    assert f"{ADDR} says: the user has not replied" in new["asked"]
    assert new["asked_at"] >= joined["asked_at"]
    SQ.tick(cfg, later(5000))
    assert len(asks_records(cfg)) == 2 and not silent(cfg)


def test_concurrent_replies_leave_one_record(cfg, monkeypatch):
    a = park(cfg, "BW-0001")
    real, gate, errors = SQ._open, threading.Barrier(2), []

    def slow(*args, **kw):                  # widens the window between find and file
        time.sleep(0.2)
        return real(*args, **kw)
    monkeypatch.setattr(SQ, "_open", slow)

    def run(text):                          # different texts: the question dedup cannot help
        try:
            gate.wait(waits.WAIT_S)
            SQ.asks(cfg, "Demo", [a], text=text)
        except Exception as e:                      # noqa: BLE001
            errors.append(e)
    texts = [TEXT, f"{TEXT} again"]
    threads = [threading.Thread(target=run, args=(text,)) for text in texts]
    for th in threads:
        th.start()
    for th in threads:
        waits.join(th)
    assert not errors
    rec, = asks_records(cfg)
    assert sorted(rec["asked"].splitlines()) == [f"{ADDR} says: {text}" for text in texts]


def test_yes_reply_does_not_duplicate_open_human_record(cfg):
    own = park(cfg, "BW-0001")
    ESC.apply_escalate(cfg, ESC.plan_escalate(cfg, own, question="q?"))
    assert reply(cfg, "--campaign", own)["escalations"] == [] and not asks_records(cfg)

    a = park(cfg, "BW-0002")
    ask(cfg, a)
    SQ.tick(cfg, later(601))
    old, = silent(cfg)
    got = reply(cfg, "--campaign", a)
    assert ESC.read(cfg, old["id"])["status"] == "withdrawn"
    assert [r["id"] for r in asks_records(cfg)] == got["escalations"]
    ESC.withdraw(cfg, got["escalations"][0], "done", "conductor")


def test_named_human_record_covers_the_reply(cfg):
    named = ESC.apply_escalate(cfg, ESC.plan_escalate(
        cfg, None, question="clean the checkout?", topic="scope", project="Demo"))["id"]
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")
    ask(cfg, a)
    SQ.tick(cfg, later(601))
    old, = silent(cfg)
    ask(cfg, b, cause="other")
    got = reply(cfg, "--campaign", a, "--campaign", b, text=f"it waits on {named}")
    assert got["escalations"] == [] and got["covered_by"] == named
    assert got["covered_campaigns"] == [a, b]
    SQ.tick(cfg, later(10_000))
    SQ.tick(cfg, later(10_001))
    assert not silent(cfg) and not asks_records(cfg)
    assert ESC.read(cfg, old["id"])["status"] == "withdrawn"
    ESC.withdraw(cfg, named, "not needed", "conductor")
    SQ.tick(cfg, later(10_002))
    assert sorted(c for r in silent(cfg) for c in r["campaigns"]) == [a, b]


def test_yes_reply_is_not_an_answer(cfg):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")
    q = ask(cfg, a, b, cause="x")
    SQ.tick(cfg, later(601))
    old, = silent(cfg)
    resume(cfg, b)
    reply(cfg, "--re", q["id"], "--campaign", a)
    rows = SQ.parks(cfg, S.list_campaigns(cfg))
    assert [m["id"] for m in rows[a]["questions"]] == [q["id"]]
    SQ.tick(cfg, later(5000))
    assert not silent(cfg) and len(asks_records(cfg)) == 1
    assert "answered" not in ESC.read(cfg, old["id"])["withdrawn"]["reason"]


def test_earlier_answer_does_not_withdraw_asks_record(cfg):
    a = park(cfg, "BW-0001")
    q = ask(cfg, a)
    answer(cfg, re=q["id"])
    reply(cfg, "--campaign", a)
    SQ.tick(cfg, later(5000))
    assert len(asks_records(cfg)) == 1
    answer(cfg, campaign=a)                             # no flag: not a `no`
    SQ.tick(cfg, later(5001))
    assert len(asks_records(cfg)) == 1


@pytest.mark.parametrize("how", ["question", "campaign", "cause"])
def test_later_no_reply_withdraws(cfg, how):
    a = park(cfg, "BW-0001")
    q = ask(cfg, a, cause="x")
    reply(cfg, "--re", q["id"])
    if how == "cause":                                  # a question the record does not hold
        b = park(cfg, "BW-0002")
        other = ask(cfg, b, cause="x")
        resume(cfg, b)
    else:
        args = ["--re", q["id"]] if how == "question" else ["--campaign", a]
    before = snapshot(cfg, a)
    if how == "cause":
        M.send(cfg, to="conductor", frm=ADDR, kind="answer", text="done", re=other["id"],
               needs_user="no")
    else:
        reply(cfg, *args, needs="no", text="the wait is over")
    SQ.tick(cfg, later(5))
    assert not asks_records(cfg) and len(asks_records(cfg, "withdrawn")) == 1
    assert snapshot(cfg, a) == before
    rows = {r["campaign"]: r for r in Q.queue_payload(cfg)["items"]}
    assert rows[a]["park"]["owner"] == "conductor"


def test_prune_one_of_two_keeps_reply_text(cfg):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")
    reply(cfg, "--campaign", a, "--campaign", b)
    abandon(cfg, a)
    SQ.tick(cfg, later(1))
    rec, = asks_records(cfg)
    assert rec["campaigns"] == [b] and TEXT in rec["question"] and a not in rec["question"]
    c = park(cfg, "BW-0003")
    q = ask(cfg, c)
    SQ.tick(cfg, later(2))
    rec, = asks_records(cfg)
    assert rec["campaigns"] == [b, c] and q["id"] in rec["questions"] and not silent(cfg)
    abandon(cfg, b)
    abandon(cfg, c)
    SQ.tick(cfg, later(3))
    assert not asks_records(cfg) and len(ESC.list_all(cfg)) == 1


def test_asks_record_shown_to_human(cfg):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")
    got = reply(cfg, "--campaign", a, "--campaign", b)
    esc_id, = got["escalations"]
    rows = {r["campaign"]: r for r in Q.queue_payload(cfg)["items"]}
    assert rows[a]["park"]["owner"] == "human"
    assert rows[a]["waits_for"]["who"] == "human"
    assert rows[a]["waits_for"]["escalation_id"] == esc_id
    shown = handover(cfg, a)
    assert (shown["owner"], shown["waits_on"], shown["question"]["id"]) == ("human", "you", esc_id)
    needs = Q.dashboard_payload(cfg)["needs_you"]
    assert {r["campaign"] for r in needs} == {a, b} and IB.park_entries(cfg, needs) == []
    assert [r["id"] for r in ESC.list_all(cfg, "open")] == [esc_id]

    mails = len(M.read_inbox(cfg, ADDR))
    ESC.apply_answer(cfg, ESC.plan_answer(cfg, esc_id, choose=1, by="human"))
    events = [json.loads(line) for line in E.events_path(cfg).read_text().splitlines()]
    event = [e for e in events if e.get("type") == "escalation_answered"][-1]
    assert event["data"]["campaigns"] == [a, b]
    told, = M.read_inbox(cfg, ADDR)[mails:]
    assert told["text"].endswith(      # SPEC-0766: no `campaign`, so the conductor records it
        f"No campaign: conductor carries it out and records the result: "
        f"{ESC.applied_command(esc_id, 'conductor')}\ncheck: nw escalations show {esc_id}")
    SQ.tick(cfg, later(5000))
    assert len(ESC.list_all(cfg)) == 1
    shown = handover(cfg, a)
    assert (shown["owner"], shown["answered"]) == ("conductor", esc_id)
    row = Q.queue_payload(cfg)["items"][0]
    assert row["park"]["answered"] == esc_id and row["waits_for"]["who"] == "conductor"
    again = reply(cfg, "--campaign", a)                 # an answered record is not open
    assert again["escalations"] != [esc_id] and len(asks_records(cfg)) == 1


def spoil(cfg, to, msg, **fields):
    """Rewrite a stored message as a hand edit or a foreign writer would leave it."""
    path = M._inbox_path(cfg, to)
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    path.write_text("".join(json.dumps({**r, **fields} if r["id"] == msg["id"] else r) + "\n"
                            for r in lines))


@pytest.mark.parametrize("bad", [123, ["x"], {"a": 1}])
def test_a_non_string_stored_campaign_is_ignored(cfg, bad):
    a = park(cfg, "BW-20261227-aaaa")
    odd = M.send(cfg, to=ADDR, frm="conductor", kind="question", text="?")
    spoil(cfg, ADDR, odd, campaign=bad, campaigns=[bad, bad])
    assert reply(cfg, "--re", odd["id"], text=f"{a} waits")["escalations"]
    no = M.send(cfg, to="conductor", frm=ADDR, kind="answer", text="ok", needs_user="no")
    spoil(cfg, "conductor", no, campaign=bad)
    SQ.tick(cfg, later(5))
    rec, = asks_records(cfg)
    assert rec["campaigns"] == [a]


def test_a_reply_by_re_alone_needs_the_flag(cfg):
    a = park(cfg, "BW-0001")
    q = ask(cfg, a)
    base = ["send", "--to", "conductor", "--from", ADDR, "--re", q["id"]]
    res = CliRunner().invoke(mailbox_group, [*base, "ok"], obj=cfg)
    assert res.exit_code == 2 and "--needs-user yes" in res.output, res.output
    assert not inbox(cfg) and not ESC.list_all(cfg)
    res = CliRunner().invoke(mailbox_group, [*base, "--needs-user", "no", "ok"], obj=cfg)
    assert res.exit_code == 0, res.output


def test_another_projects_park_is_not_the_stewards(cfg):
    other = park(cfg, "BW-0001", project="Other")
    assert run_reply(cfg, "--campaign", other).exit_code == 0
    res = run_reply(cfg, "--needs-user", "yes", "--campaign", other)
    assert res.exit_code == 2 and len(inbox(cfg)) == 1 and not ESC.list_all(cfg)


def test_yes_reply_lists_the_other_pending_parks_of_the_cause(cfg):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")
    qa, qb = ask(cfg, a, cause="x"), ask(cfg, b, cause="x")
    reply(cfg, "--campaign", a)
    rec, = asks_records(cfg)
    assert rec["campaigns"] == [a, b] and set(rec["parks"]) == {a, b}
    assert rec["questions"] == [qa["id"], qb["id"]]


def test_only_a_later_and_related_no_withdraws(cfg):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002", "the disk is full")
    reply(cfg, "--campaign", a, needs="no", text="leave it")
    reply(cfg, "--campaign", a)
    SQ.tick(cfg, later(1))                              # the `no` came before the record
    rec, = asks_records(cfg)
    q = ask(cfg, b, cause="y")
    reply(cfg, "--re", q["id"], needs="no", text="leave it")
    SQ.tick(cfg, later(2))                              # another question, campaign and cause
    assert [r["id"] for r in asks_records(cfg)] == [rec["id"]]


def record(cfg, campaign=None, **kw):
    """A human-only question already open: a campaign-less one, or `campaign`'s own."""
    kw = kw if campaign else {"topic": "scope", "project": "Demo", **kw}
    return ESC.apply_escalate(cfg, ESC.plan_escalate(
        cfg, campaign, question=f"clean the checkout {campaign or kw.get('topic')}?", **kw))["id"]


def test_naming_a_deferral_still_files_for_the_others(cfg):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002", "the disk is full")
    deferral = record(cfg, a, defer=True, frm=ADDR)
    got = reply(cfg, "--campaign", a, "--campaign", b, text=f"see {deferral}")
    assert "covered_by" not in got
    rec, = asks_records(cfg)
    assert got["escalations"] == [rec["id"]] and rec["campaigns"] == [b]


@pytest.mark.parametrize("kind", [SQ.ASKS, SQ.KIND, "judgment"])
def test_these_records_cover_no_reply(cfg, kind):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002", "the disk is full")
    if kind == SQ.ASKS:
        named, = reply(cfg, "--campaign", a)["escalations"]
    elif kind == SQ.KIND:
        ask(cfg, a)
        SQ.tick(cfg, later(601))
        named = silent(cfg)[0]["id"]
    else:                                               # not for the human only
        named = record(cfg, topic="judgment")
    got = reply(cfg, "--campaign", b, text=f"like {named}")
    assert "covered_by" not in got
    new, = got["escalations"]
    assert new != named and ESC.read(cfg, new)["campaigns"] == [b]


@pytest.mark.parametrize("how", ["answered", "re-parked"])
def test_the_covering_mark_is_per_park(cfg, monkeypatch, how):
    named = record(cfg)
    a = park(cfg, "BW-0001")
    ask(cfg, a)
    assert reply(cfg, "--campaign", a, text=f"waits on {named}")["covered_by"] == named
    if how == "answered":                               # still settles the park
        ESC.apply_answer(cfg, ESC.plan_answer(cfg, named, text="done", by="human"))
        SQ.tick(cfg, later(10_000))
        assert not silent(cfg)
    else:                                               # an old mark: the record is still open
        clock_ahead(monkeypatch, 5)
        resume(cfg, a)
        Q._park(cfg, S.read_state(cfg, a), "implementer_blocked", "pcb updated again",
                "IMPLEMENTING")
        ask(cfg, a)
        SQ.tick(cfg, later(700))
        rec, = silent(cfg)
        assert rec["campaigns"] == [a]


@pytest.mark.parametrize("when", ["at send", "at tick"])
def test_a_silent_record_drops_only_the_replaced_campaign(cfg, monkeypatch, when):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")
    ask(cfg, a, b, cause="x")
    SQ.tick(cfg, later(601))
    old, = silent(cfg)
    st = S.read_state(cfg, b)                           # held: the reply does not take b along
    st["park"]["park_request"] = {"reason": "human", "detail": "d", "at": S.now_iso(),
                                  "by": "human"}
    S.write_state(cfg, b, st)
    with monkeypatch.context() as m:
        if when == "at tick":                           # as if the tick filed it concurrently
            m.setattr(SQ, "_drop", lambda *args: None)
        reply(cfg, "--campaign", a)
    if when == "at tick":
        assert silent(cfg)[0]["campaigns"] == [a, b]
        SQ.tick(cfg, later(602))
    rec, = silent(cfg)
    assert rec["id"] == old["id"] and rec["campaigns"] == [b] and a not in rec["question"]
    assert asks_records(cfg)[0]["campaigns"] == [a]


def test_a_differing_recommendation_alone_replaces(cfg):
    a = park(cfg, "BW-0001")
    opts = ["--campaign", a, "--option", "pin", "--option", "wait", "--recommend"]
    first, = reply(cfg, *opts, "1")["escalations"]
    second, = reply(cfg, *opts, "2")["escalations"]
    assert second != first and ESC.read(cfg, first)["status"] == "withdrawn"
    assert ESC.read(cfg, second)["recommendation"] == 2


def test_a_new_cause_key_keeps_the_listed_record(cfg):
    a = park(cfg, "BW-0001")
    got = reply(cfg, "--campaign", a)
    cause = asks_records(cfg)[0]["cause_key"]
    q = ask(cfg, a, cause="another-slug")
    assert reply(cfg, "--re", q["id"])["escalations"] == got["escalations"]
    rec, = asks_records(cfg)
    assert rec["cause_key"] == cause and q["id"] in rec["questions"]


# ---- SPEC-0778: what a message covers, and parks failing the same tests -------------------------

def causes(cfg):
    return {c: p["cause"] for c, p in SQ.parks(cfg, S.list_campaigns(cfg)).items()}


@pytest.mark.parametrize("both,second,shared", [
    ({}, {}, True),
    ({}, {"tests": ["t::b"]}, False),
    ({}, {"reason": "gates_failed"}, False),
    ({"timed_out": True}, {}, True),            # SPEC-0784: both timed out, on the same test
    ({"infra": "disk"}, {}, False),
    ({"infra_error": "no log"}, {}, False),
    ({"summary": None}, {}, False),
    ({"summary": {"failing": []}}, {}, False)])
def test_the_gate_key(cfg, both, second, shared):
    for i, extra in ((1, {}), (2, second)):
        kw = {"reason": extra.get("reason", "implementer_blocked")}
        park(cfg, f"BW-000{i}", f"wording {'one' if i == 1 else 'two'}", **kw,
             gate=[red(*extra.get("tests", ["t::a"]), **both),
                   red(name="lint", required=False)])          # an optional gate is not read
    first, other = causes(cfg).values()
    assert (first == other) is shared
    assert first.startswith("auto-" if both and "timed_out" not in both else "gate-")


def test_the_gate_key_reads_only_the_run_before_the_park(cfg):
    a = park(cfg, "BW-0001", gate=[red("t::a")])
    assert causes(cfg)[a].startswith("gate-")
    Q._park(cfg, S.read_state(cfg, a), "implementer_blocked", "again", "IMPLEMENTING")
    assert causes(cfg)[a].startswith("auto-")           # no run since the previous park
    resume(cfg, a)
    log_gate(cfg, a, red("t::a"))
    log_gate(cfg, a, ok=True)                           # the newest run is green
    Q._park(cfg, S.read_state(cfg, a), "implementer_blocked", "green", "IMPLEMENTING")
    assert causes(cfg)[a].startswith("auto-")


def three_wordings(cfg, cause=None):
    cids = [park(cfg, f"BW-000{i}", detail, gate=[red("t::a")]) for i, detail in
            enumerate(("the pcb test is red", "tool update broke a test", "cannot proceed"), 1)]
    for cid in cids:
        ask(cfg, cid, cause=cause)
    return cids


@pytest.mark.parametrize("cause", [None, "pcb-tool"])
def test_differently_worded_parks_of_one_test_are_one_cause(cfg, cause):
    cids = three_wordings(cfg, cause)
    got = set(causes(cfg).values())
    assert len(got) == 1 and (got == {cause} if cause else got.pop().startswith("gate-"))
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    assert rec["campaigns"] == cids


def test_one_answer_about_one_covers_all_three(cfg):
    cids = three_wordings(cfg)
    answer(cfg, campaign=cids[1])
    SQ.tick(cfg, later(601))
    assert not ESC.list_all(cfg)


@pytest.mark.parametrize("kind", [SQ.KIND, SQ.ASKS])
def test_a_message_about_a_departed_campaign_touches_no_record(cfg, monkeypatch, kind):
    """Finding a30807d9bb1b"""
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")          # one text key
    resume(cfg, a)
    if kind == SQ.KIND:
        ask(cfg, b)
        SQ.tick(cfg, later(601))
    else:
        reply(cfg, "--campaign", b)
    clock_ahead(monkeypatch, 5)
    M.send(cfg, to="conductor", frm=ADDR, kind="answer", text="done", campaign=a,
           needs_user="no")
    SQ.tick(cfg, later(602))
    rec, = ESC.list_all(cfg, "open")
    assert rec["kind"] == kind and rec["campaigns"] == [b] and len(ESC.list_all(cfg)) == 1


def test_an_inferred_campaign_adds_nothing_to_a_reply(cfg):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002", "the disk is full")
    q = ask(cfg, a)
    ask(cfg, b)
    M.send(cfg, to="conductor", frm=ADDR, kind="answer", text="ok", re=q["id"], campaign=b,
           campaign_from="text")
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    assert rec["campaigns"] == [b]


@pytest.mark.parametrize("named", [True, False])
def test_a_reply_to_a_cause_question_covers_that_cause(cfg, monkeypatch, named):
    if named:
        a = park(cfg, "BW-0001")
        q = ask(cfg, a, cause="x")
        resume(cfg, a)
    else:
        q = M.send(cfg, to=ADDR, frm="conductor", kind="question", text="?", cause_key="x")
    b = park(cfg, "BW-0002", "the disk is full")
    ask(cfg, b, cause="x")
    SQ.tick(cfg, later(601))
    assert silent(cfg)
    clock_ahead(monkeypatch, 5)
    answer(cfg, re=q["id"])
    SQ.tick(cfg, later(602))
    assert not silent(cfg)
    clock_ahead(monkeypatch, 10)                        # a park newer than the reply
    c = park(cfg, "BW-0003", "cannot proceed")
    ask(cfg, c, cause="x")
    SQ.tick(cfg, later(700))
    rec, = silent(cfg)
    assert rec["campaigns"] == [c]


def test_a_late_answer_drops_only_the_parks_it_covers(cfg, monkeypatch):
    a = park(cfg, "BW-0001")
    ask(cfg, a, text="which pcb for one?")
    with monkeypatch.context() as m:
        clock_ahead(m, 10)
        b = park(cfg, "BW-0002")
        ask(cfg, b, text="which pcb for two?")
    SQ.tick(cfg, later(700))
    rec, = silent(cfg)
    assert rec["campaigns"] == [a, b] and "which pcb for one?" in rec["question"]
    mails = len(M.read_inbox(cfg, "human"))
    with monkeypatch.context() as m:                    # sent before `b` parked
        clock_ahead(m, 5)
        answer(cfg, campaign=a)
    SQ.tick(cfg, later(701))
    rec, = silent(cfg)
    assert rec["campaigns"] == [b] and "which pcb for one?" not in rec["question"]
    assert asked_of(rec) == ["which pcb for two?"]
    assert len(M.read_inbox(cfg, "human")) == mails
    clock_ahead(monkeypatch, 20)
    msg = answer(cfg, campaign=b)
    SQ.tick(cfg, later(702))
    gone, = silent(cfg, "withdrawn")
    assert not silent(cfg) and msg["id"] in gone["withdrawn"]["reason"]


def test_a_question_after_the_answer_keeps_the_park_listed(cfg, monkeypatch):
    a = park(cfg, "BW-0001")
    ask(cfg, a)
    SQ.tick(cfg, later(601))
    with monkeypatch.context() as m:
        clock_ahead(m, 5)
        answer(cfg, campaign=a)
    clock_ahead(monkeypatch, 10)
    ask(cfg, a)
    SQ.tick(cfg, later(602))
    assert silent(cfg)[0]["campaigns"] == [a]


def test_a_dropped_campaigns_question_leaves_the_text(cfg):
    a, b, c, d = (park(cfg, f"BW-000{i}") for i in (1, 2, 3, 4))
    ask(cfg, a, text="about one?")
    ask(cfg, b, c, text="about two and three?")
    wait_on_steward(cfg, d)
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    waits = "decision wait (parked.x): the steward has it"
    assert rec["campaigns"] == [a, b, c, d]
    assert asked_of(rec) == ["about one?", "about two and three?", waits]
    for gone, want in ((a, ["about two and three?", waits]), (b, ["about two and three?", waits]),
                       (c, [waits])):
        resume(cfg, gone)
        SQ.tick(cfg, later(602))
        rec, = silent(cfg)
        assert asked_of(rec) == want
        assert "about one?" not in rec["question"]
    ask(cfg, d, text="about four?")                     # a first mail replaces the decision
    SQ.tick(cfg, later(603))
    assert asked_of(silent(cfg)[0]) == ["about four?"]


@pytest.mark.parametrize("old_text", [False, True])
def test_a_park_joins_the_record_that_lists_its_cause(cfg, monkeypatch, old_text):
    a = park(cfg, "BW-0001", "one wording", gate=[red("t::a")])
    ask(cfg, a)
    with monkeypatch.context() as m:                    # filed by the text key, as before
        m.setattr(SQ, "_gate_key", lambda *args: None)
        SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    assert rec["cause_key"].startswith("auto-")
    if old_text:                                        # a record filed before this spec
        def as_before(r):
            del r["followed"]
            r["asked"] = "The conductor asked: the stored one?"
            for entry in r["parks"].values():
                del entry["asked"]
        ESC._mutate(cfg, rec["id"], as_before)
    mails = len(M.read_inbox(cfg, "human"))
    b = park(cfg, "BW-0002", "another wording", gate=[red("t::a")])
    ask(cfg, b)
    SQ.tick(cfg, later(602))
    SQ.tick(cfg, later(5000))
    got, = ESC.list_all(cfg)
    assert got["id"] == rec["id"] and got["campaigns"] == [a, b]
    assert ("the stored one?" in got["question"]) is old_text
    assert len(M.read_inbox(cfg, "human")) == mails


@pytest.mark.parametrize("other", [{"summary": None}, {"infra": "disk"}])
def test_one_unnamed_required_gate_gives_no_gate_key(cfg, other):
    a = park(cfg, "BW-0001", gate=[red("t::a"), red("t::b", name="lint", **other)])
    assert causes(cfg)[a].startswith("auto-")


def test_the_gate_key_reads_gate_names_and_not_test_order(cfg):
    a = park(cfg, "BW-0001", gate=[red("t::a", "t::b")])
    b = park(cfg, "BW-0002", gate=[red("t::b", "t::a")])
    c = park(cfg, "BW-0003", gate=[red("t::a", "t::b", name="lint")])
    got = causes(cfg)
    assert got[a] == got[b] != got[c]


def asked_before_the_gate_key(cfg, monkeypatch, cid, detail):
    """A `steward_asks` record of one asked park, filed under the text key, as before SPEC-0778."""
    park(cfg, cid, detail, gate=[red("t::a")])
    ask(cfg, cid)
    with monkeypatch.context() as m:
        m.setattr(SQ, "_gate_key", lambda *args: None)
        got, = reply(cfg, "--campaign", cid)["escalations"]
    return got


def test_a_reply_joins_the_record_that_lists_its_cause(cfg, monkeypatch):
    first = asked_before_the_gate_key(cfg, monkeypatch, "BW-0001", "one wording")
    stored = ESC.read(cfg, first)["cause_key"]
    mails = len(M.read_inbox(cfg, "human"))
    b = park(cfg, "BW-0002", "another wording", gate=[red("t::a")])
    assert reply(cfg, "--campaign", b)["escalations"] == [first]
    rec, = asks_records(cfg)
    assert rec["campaigns"] == ["BW-0001", b] and rec["cause_key"] == stored
    assert len(M.read_inbox(cfg, "human")) == mails


def test_a_reply_leaves_a_listed_park_in_its_record(cfg, monkeypatch):
    first = asked_before_the_gate_key(cfg, monkeypatch, "BW-0001", "one wording")
    second = asked_before_the_gate_key(cfg, monkeypatch, "BW-0002", "another wording")
    assert first != second
    c = park(cfg, "BW-0003", "cannot proceed", gate=[red("t::a")])
    assert reply(cfg, "--campaign", c)["escalations"] == [first]    # the oldest match
    assert ESC.read(cfg, first)["campaigns"] == ["BW-0001", c]
    assert ESC.read(cfg, second)["campaigns"] == ["BW-0002"]
    # a reply that names a listed park reaches the record it is in
    got = reply(cfg, "--campaign", "BW-0002", "--campaign", c, text="still waiting")
    assert got["escalations"] == [second, first]
    assert ESC.read(cfg, second)["campaigns"] == ["BW-0002"]
    assert "still waiting" in ESC.read(cfg, second)["question"]
    assert "BW-0002" not in ESC.read(cfg, first)["campaigns"] and len(asks_records(cfg)) == 2


def test_a_park_joins_the_oldest_matching_record_and_listed_parks_stay(cfg, monkeypatch):
    a = park(cfg, "BW-0001", "one wording", gate=[red("t::a")])
    b = park(cfg, "BW-0002", "another wording", gate=[red("t::a")])
    with monkeypatch.context() as m:                    # two text keys, two records
        m.setattr(SQ, "_gate_key", lambda *args: None)
        ask(cfg, a)
        SQ.tick(cfg, later(601))
        ask(cfg, b)
        SQ.tick(cfg, later(602))
    old, new = sorted(silent(cfg), key=lambda r: r["campaigns"])
    assert (old["campaigns"], new["campaigns"]) == ([a], [b])
    c = park(cfg, "BW-0003", "cannot proceed", gate=[red("t::a")])
    ask(cfg, c)
    again = ask(cfg, b, text="and now?")                # goes to the record that lists `b`
    SQ.tick(cfg, later(603))
    old, new = ESC.read(cfg, old["id"]), ESC.read(cfg, new["id"])
    assert old["campaigns"] == [a, c] and new["campaigns"] == [b]
    assert again["id"] in new["questions"] and again["id"] not in old["questions"]
    assert len(ESC.list_all(cfg)) == 2


def test_a_question_asked_after_the_campaign_left_covers_nothing(cfg, monkeypatch):
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")          # one text key
    ask(cfg, b)
    SQ.tick(cfg, later(601))
    resume(cfg, a)
    clock_ahead(monkeypatch, 5)
    q = ask(cfg, a)
    answer(cfg, re=q["id"])
    SQ.tick(cfg, later(602))
    assert silent(cfg)[0]["campaigns"] == [b]


@pytest.mark.parametrize("after,covers", [(0, True), (5, False)])
def test_a_move_in_the_same_second_is_not_before_the_message(cfg, monkeypatch, after, covers):
    at = later(10).replace(microsecond=0)
    real = S.now_iso
    a, b = park(cfg, "BW-0001"), park(cfg, "BW-0002")
    monkeypatch.setattr(S, "now_iso", lambda now=None: real(now or at))
    resume(cfg, a)
    monkeypatch.setattr(S, "now_iso",
                        lambda now=None: real(now or at + dt.timedelta(seconds=after)))
    answer(cfg, campaign=a)
    wait_on_steward(cfg, b)
    assert (SQ.parks(cfg, S.list_campaigns(cfg))[b]["asked_at"] is None) is covers


def test_the_text_quotes_the_oldest_mail_before_any_decision(cfg):
    a, b, c = (park(cfg, f"BW-000{i}") for i in (1, 2, 3))
    wait_on_steward(cfg, a)
    ask(cfg, c, text="about three?")                    # listed last, mailed first
    ask(cfg, b, text="about two?")
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    assert rec["campaigns"][0] == a
    assert asked_of(rec) == ["about three?", "about two?",
                             "decision wait (parked.x): the steward has it"]
    old = {k: v for k, v in rec.items() if k != "followed"}     # a record of the old form
    assert SQ._text(old).endswith("The conductor asked: about three?")
    assert SQ._text({**old, "parks": {x: {**p, "asked": None} for x, p in rec["parks"].items()}}
                    ).endswith("The conductor asked: (no question was mailed)")


# ---- recorded links (SPEC-0783) ---------------------------------------------------------------

def link(cfg, cid, same=None, answered=None):
    """What `nw queue decision CID [--same-cause-as SAME] [--answered-by ANSWERED]` records."""
    DEC.record(cfg, kind="no_action", rule="parked.x", rationale="one fault", campaign=cid,
               link=SQ.link_of(cfg, cid, "no_action", same_cause_as=same, answered_by=answered))


def apart(cfg, *names):
    """One park per name, each of its own base key."""
    return [park(cfg, f"BW-{i:04d}", f"the {name} is broken") for i, name in
            enumerate(names, 1)]


def repark(cfg, cid, detail):
    resume(cfg, cid)
    Q._park(cfg, S.read_state(cfg, cid), "implementer_blocked", detail, "IMPLEMENTING")


def mails(cfg):
    return len(M.read_inbox(cfg, "human"))


def records(cfg):
    return [r for r in ESC.list_all(cfg) if r.get("kind") in SQ.KINDS]


def test_linked_parks_are_one_cause_and_one_record(cfg):
    a, b = apart(cfg, "pcb", "router")
    ask(cfg, a)
    ask(cfg, b)
    assert len(set(causes(cfg).values())) == 2
    link(cfg, b, same=a)
    got = causes(cfg)
    assert got[a] == got[b]
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    assert sorted(rec["campaigns"]) == [a, b] and rec["cause_key"] == got[a]


def test_a_cause_slug_in_the_class_is_the_cause(cfg, monkeypatch):
    a, = apart(cfg, "pcb")
    ask(cfg, a)
    clock_ahead(monkeypatch, 5)                                 # the slug park is the newer one
    b = park(cfg, "BW-0002", "the router is broken")
    ask(cfg, b, cause="pcb-tool")
    link(cfg, b, same=a)
    assert causes(cfg) == {a: "pcb-tool", b: "pcb-tool"}


def test_without_a_slug_the_oldest_parks_key_is_the_cause(cfg, monkeypatch):
    a, = apart(cfg, "pcb")
    mine = causes(cfg)[a]
    clock_ahead(monkeypatch, 5)
    b = park(cfg, "BW-0000", "the router is broken")            # a lower id, a later park
    link(cfg, a, same=b)
    assert causes(cfg) == {a: mine, b: mine}


def test_an_equal_base_key_joins_the_linked_class(cfg):
    a, b = apart(cfg, "pcb", "router")
    c = park(cfg, "BW-0003", "the router is broken")            # b's key, no link of its own
    d = park(cfg, "BW-0004", "the fan is broken")
    link(cfg, b, same=a)
    got = causes(cfg)
    assert got[a] == got[b] == got[c] != got[d]


def test_a_later_park_of_the_campaign_is_not_linked(cfg):
    a, b = apart(cfg, "pcb", "router")
    link(cfg, b, same=a)
    repark(cfg, b, "the fan is broken")
    got = causes(cfg)
    assert got[a] != got[b]


def test_a_link_reaches_through_a_departed_park(cfg):
    a, b, c = apart(cfg, "pcb", "router", "fan")
    link(cfg, b, same=a)
    link(cfg, c, same=a)
    resume(cfg, a)
    got = causes(cfg)
    assert got[b] == got[c]


def test_a_link_alone_starts_no_clock(cfg):
    a, b = apart(cfg, "pcb", "router")
    link(cfg, b, same=a)
    SQ.tick(cfg, later(10_000))
    assert not ESC.list_all(cfg)
    assert SQ.deadlines(cfg, S.list_campaigns(cfg), SQ.parks(cfg, S.list_campaigns(cfg))) == {}
    ask(cfg, a)                                     # the linked park without an ask stays out
    SQ.tick(cfg, later(10_000))
    rec, = silent(cfg)
    assert rec["campaigns"] == [a]


@pytest.mark.parametrize("departed", [False, True])
def test_an_answer_covers_the_linked_parks_not_newer_than_it(cfg, departed):
    a, b = apart(cfg, "pcb", "router")
    ask(cfg, a)
    ask(cfg, b)
    link(cfg, b, same=a)
    answer(cfg, campaign=a)
    if departed:
        resume(cfg, a)
    SQ.tick(cfg, later(601))
    assert not ESC.list_all(cfg)


def test_a_same_cause_link_alone_does_not_cover_a_newer_park(cfg, monkeypatch):
    a, = apart(cfg, "pcb")
    answer(cfg, campaign=a)
    clock_ahead(monkeypatch, 5)
    b = park(cfg, "BW-0002", "the router is broken")
    link(cfg, b, same=a)
    wait_on_steward(cfg, b)
    SQ.tick(cfg, later(700))
    rec, = silent(cfg)
    assert rec["campaigns"] == [b]


def test_answered_by_covers_only_the_named_park_with_an_older_answer(cfg, monkeypatch):
    with monkeypatch.context() as m:
        a, = apart(cfg, "pcb")
        msg = answer(cfg, campaign=a)
        clock_ahead(m, 5)
        b, c = (park(cfg, f"BW-000{i}", f"the {n} is broken") for i, n in
                ((2, "router"), (3, "fan")))
        link(cfg, b, same=a)
        link(cfg, c, same=a)
        ask(cfg, b)
        ask(cfg, c)
    SQ.tick(cfg, later(700))
    rec, = silent(cfg)
    assert sorted(rec["campaigns"]) == [b, c]
    clock_ahead(monkeypatch, 10)
    link(cfg, b, answered=msg["id"])
    SQ.tick(cfg, later(701))
    rec, = silent(cfg)
    assert rec["campaigns"] == [c]
    rows = SQ.parks(cfg, S.list_campaigns(cfg))
    assert rows[b]["answer"] == msg["id"] and rows[b]["asked_at"] is None
    assert rows[c]["answer"] is None and rows[c]["asked_at"]
    link(cfg, c, answered=msg["id"])
    SQ.tick(cfg, later(702))
    assert not silent(cfg) and silent(cfg, "withdrawn")
    clock_ahead(monkeypatch, 20)                                # a later question: a new clock
    ask(cfg, b, text="and now?")
    assert SQ.parks(cfg, S.list_campaigns(cfg))[b]["asked_at"]
    SQ.tick(cfg, later(1500))
    rec, = silent(cfg)
    assert rec["campaigns"] == [b]


def test_the_time_of_the_link_answers_what_was_asked_before_it(cfg, monkeypatch):
    a, = apart(cfg, "pcb")
    msg = answer(cfg, campaign=a)
    b = park(cfg, "BW-0002", "the router is broken")
    with monkeypatch.context() as m:
        clock_ahead(m, 5)                                       # asked after the message
        ask(cfg, b)
        DEC.record(cfg, kind="ask_steward", rule="parked.x", rationale="asked", campaign=b)
    clock_ahead(monkeypatch, 10)                                # linked after both
    link(cfg, b, answered=msg["id"])
    row = SQ.parks(cfg, S.list_campaigns(cfg))[b]
    assert row["answer"] == msg["id"] and row["asked_at"] is None and row["questions"] == []


def test_answered_by_ends_no_steward_asks_record(cfg):
    a, = apart(cfg, "pcb")
    reply(cfg, "--campaign", a)
    msg = answer(cfg, campaign=a)
    link(cfg, a, answered=msg["id"])
    SQ.tick(cfg, later(700))
    rec, = asks_records(cfg)
    assert rec["campaigns"] == [a]


def test_a_no_reply_about_a_linked_park_ends_the_record(cfg, monkeypatch):
    a, b = apart(cfg, "pcb", "router")
    reply(cfg, "--campaign", b)
    clock_ahead(monkeypatch, 5)
    reply(cfg, "--campaign", a, needs="no", text="leave it")
    SQ.tick(cfg, later(10))
    assert asks_records(cfg)                                    # not linked: nothing to do with b
    link(cfg, a, same=b)
    SQ.tick(cfg, later(11))
    assert not asks_records(cfg) and len(asks_records(cfg, "withdrawn")) == 1


def test_a_reply_older_than_a_listed_park_ends_nothing_through_a_link(cfg, monkeypatch):
    a, b = apart(cfg, "pcb", "router")
    reply(cfg, "--campaign", b)
    with monkeypatch.context() as m:
        clock_ahead(m, 5)
        reply(cfg, "--campaign", a, needs="no", text="leave it")
    with monkeypatch.context() as m:
        clock_ahead(m, 10)                                      # c parks after the reply
        c = park(cfg, "BW-0003", "the fan is broken")
        link(cfg, c, same=b)
        ask(cfg, c)
    SQ.tick(cfg, later(20))                                     # c joins through the link
    assert sorted(asks_records(cfg)[0]["campaigns"]) == [b, c]
    link(cfg, c, same=a)                                        # now the old reply matches
    SQ.tick(cfg, later(21))
    rec, = asks_records(cfg)
    assert sorted(rec["campaigns"]) == [b, c]
    clock_ahead(monkeypatch, 30)                                # a reply newer than every park
    reply(cfg, "--campaign", a, needs="no", text="leave it")
    SQ.tick(cfg, later(31))
    assert not asks_records(cfg)


# join

def test_a_linked_park_joins_the_open_silent_record(cfg):
    a, = apart(cfg, "pcb")
    ask(cfg, a)
    SQ.tick(cfg, later(601))
    sent = mails(cfg)
    b = park(cfg, "BW-0002", "the router is broken")
    link(cfg, b, same=a)
    ask(cfg, b)
    SQ.tick(cfg, later(602))
    rec, = records(cfg)
    assert rec["campaigns"] == [a, b] and mails(cfg) == sent


def test_a_linked_park_joins_the_asks_record_before_the_silent_one(cfg, monkeypatch):
    monkeypatch.setattr(SQ, "_merge", lambda cfg: None)         # the order of the join alone
    a, b = apart(cfg, "pcb", "router")
    ask(cfg, a)
    SQ.tick(cfg, later(601))
    reply(cfg, "--campaign", b)
    sent = mails(cfg)
    c = park(cfg, "BW-0003", "the fan is broken")
    link(cfg, c, same=a)
    link(cfg, c, same=b)
    ask(cfg, c)
    SQ.tick(cfg, later(602))
    rec, = asks_records(cfg)
    assert rec["campaigns"] == [b, c] and silent(cfg)[0]["campaigns"] == [a]
    assert len(records(cfg)) == 2 and mails(cfg) == sent


def test_a_yes_reply_about_two_linked_parks_files_one_record(cfg):
    a, b = apart(cfg, "pcb", "router")
    link(cfg, b, same=a)
    reply(cfg, "--campaign", a, "--campaign", b)
    rec, = asks_records(cfg)
    assert sorted(rec["campaigns"]) == [a, b]


def test_a_yes_reply_takes_the_pending_linked_park_and_joins_its_record(cfg):
    a, b = apart(cfg, "pcb", "router")
    ask(cfg, b)
    link(cfg, b, same=a)
    first, = reply(cfg, "--campaign", a)["escalations"]
    assert sorted(ESC.read(cfg, first)["campaigns"]) == [a, b]
    sent = mails(cfg)
    c = park(cfg, "BW-0003", "the fan is broken")
    link(cfg, c, same=a)
    assert reply(cfg, "--campaign", c)["escalations"] == [first]
    rec, = asks_records(cfg)
    assert sorted(rec["campaigns"]) == [a, b, c] and mails(cfg) == sent


# merge

def two_silent(cfg):
    a, b = apart(cfg, "pcb", "router")
    ask(cfg, a, text="about the pcb?", options=["pin it", "wait"], recommendation=1)
    SQ.tick(cfg, later(601))
    ask(cfg, b, text="about the router?")
    SQ.tick(cfg, later(602))
    second, first = silent(cfg)
    assert first["campaigns"] == [a] and second["campaigns"] == [b]
    return a, b, first, second


@pytest.mark.parametrize("how", ["direct", "departed park", "equal key"])
def test_two_linked_silent_records_become_the_oldest(cfg, how):
    a, b, first, second = two_silent(cfg)
    sent = mails(cfg)
    if how == "direct":
        link(cfg, b, same=a)
    elif how == "departed park":
        c = park(cfg, "BW-0003", "the fan is broken")
        link(cfg, a, same=c)
        link(cfg, b, same=c)
        resume(cfg, c)
    else:                                       # c has b's key and is linked to a
        c = park(cfg, "BW-0003", "the router is broken")
        link(cfg, c, same=a)
    SQ.tick(cfg, later(603))
    rec, = silent(cfg)
    assert rec["id"] == first["id"] and rec["campaigns"] == [a, b]
    assert rec["questions"] == first["questions"] + second["questions"]
    assert f"- {b}:" in rec["question"] and "about the pcb?" in rec["question"]
    assert (rec["options"], rec["recommendation"], rec["intro"], rec["cause_key"]) == (
        first["options"], 1, first["intro"], first["cause_key"])
    gone, = silent(cfg, "withdrawn")
    assert gone["id"] == second["id"]
    assert gone["withdrawn"]["reason"] == f"merged into {first['id']}"
    assert len(records(cfg)) == 2 and mails(cfg) == sent
    assert [e for e in E.read_since(cfg, 0) if e["type"] == "escalation_withdrawn"]
    SQ.tick(cfg, later(604))
    assert records(cfg) == [gone, rec] and mails(cfg) == sent


def test_a_merge_interrupted_before_the_withdrawal_finishes_on_the_next_tick(cfg, monkeypatch):
    a, b, first, second = two_silent(cfg)
    link(cfg, b, same=a)
    with monkeypatch.context() as m:
        def broken(*args, **kw):
            raise OSError("disk")
        m.setattr(ESC, "withdraw", broken)
        SQ.tick(cfg, later(603))
    assert len(silent(cfg)) == 2 and ESC.read(cfg, first["id"])["campaigns"] == [a, b]
    SQ.tick(cfg, later(604))
    rec, = silent(cfg)
    assert rec["id"] == first["id"] and rec["campaigns"] == [a, b]


def test_a_linked_silent_record_merges_into_the_asks_record(cfg):
    a, b = apart(cfg, "pcb", "router")
    ask(cfg, a)
    SQ.tick(cfg, later(601))
    old, = silent(cfg)                                          # older than the asks record
    reply(cfg, "--campaign", b)
    asks, = asks_records(cfg)
    sent = mails(cfg)
    link(cfg, b, same=a)
    SQ.tick(cfg, later(602))
    rec, = asks_records(cfg)
    assert rec["id"] == asks["id"] and rec["campaigns"] == [b, a]
    assert set(old["questions"]) <= set(rec["questions"]) and TEXT in rec["question"]
    assert f"- {a}:" in rec["question"] and rec["cause_key"] == asks["cause_key"]
    gone, = silent(cfg, "withdrawn")
    assert gone["id"] == old["id"] and gone["withdrawn"]["reason"] == f"merged into {rec['id']}"
    assert "followed" not in rec and rec["question"] == "\n".join(     # SPEC-0786: as before
        [rec["intro"], rec["parks"][b]["line"], rec["parks"][a]["line"], rec["asked"]])
    assert len(records(cfg)) == 2 and mails(cfg) == sent


def test_two_linked_asks_records_both_stay(cfg):
    a, b = apart(cfg, "pcb", "router")
    reply(cfg, "--campaign", a)
    reply(cfg, "--campaign", b)
    before, sent = asks_records(cfg), mails(cfg)
    link(cfg, b, same=a)
    SQ.tick(cfg, later(601))
    assert asks_records(cfg) == before and len(before) == 2 and mails(cfg) == sent


def test_unlinked_records_are_not_merged(cfg):
    a, b, first, second = two_silent(cfg)
    c = park(cfg, "BW-0003", "the fan is broken")
    d = park(cfg, "BW-0004", "the hub is broken")
    link(cfg, c, same=d)                                        # a link elsewhere
    SQ.tick(cfg, later(603))
    assert [r["id"] for r in silent(cfg)] == [second["id"], first["id"]]


# the replay of 2026-12-26

def test_replay_of_the_2026_12_26_parks(cfg, monkeypatch):
    _replay(cfg, monkeypatch, answered=True)


def test_replay_of_the_2026_12_26_parks_unanswered(cfg, monkeypatch):
    _replay(cfg, monkeypatch, answered=False)


def _replay(cfg, monkeypatch, answered):
    def at(hour, minute, day=26):
        return dt.datetime(2026, 12, day, hour, minute).astimezone()

    now, real = [at(23, 6)], S.now_iso
    monkeypatch.setattr(S, "now_iso", lambda when=None: real(when or now[0]))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)

    def stopped(number, detail, when):
        now[0] = when
        return park(cfg, f"BOARDWRIGHT-{number}", detail, gate=[red()])    # names no tests

    def decision(cid, kind, *flags):
        res = CliRunner().invoke(cli, ["queue", "decision", cid, "--kind", kind, "--rule",
                                       "parked.implementer_blocked", *flags, "host fault"])
        assert res.exit_code == 0, res.output

    a = stopped("0007", "pcb tool differs from the pin", at(23, 6))
    q = ask(cfg, a)
    b = stopped("0008", "the build refuses this host", at(23, 7))
    ask(cfg, b)
    c = stopped("0018", "cannot run the board checks", at(23, 23))
    decision(c, "ask_steward")
    assert len(set(causes(cfg).values())) == 3                       # 1: no links yet
    decision(b, "no_action", "--same-cause-as", a)
    decision(c, "no_action", "--same-cause-as", a)
    now[0] = at(23, 31)
    if not answered:                                                 # 2
        SQ.tick(cfg, at(23, 34))
        rec, = records(cfg)
        assert sorted(rec["campaigns"]) == [a, b, c]
        return
    msg = answer(cfg, re=q["id"], campaign=a)
    SQ.tick(cfg, at(23, 34))
    assert not records(cfg)                                          # 3
    d = stopped("0019", "host tool too new", at(0, 5, 27))           # 4
    decision(d, "wait", "--waits-on", "steward", "--same-cause-as", a)
    SQ.tick(cfg, at(0, 20, 27))
    rec, = records(cfg)
    assert rec["campaigns"] == [d] and rec["status"] == "open"
    waited, = section(rec, UNANSWERED)                               # SPEC-0786
    assert waited.startswith(f"- no question was mailed about {d}; the conductor recorded at "
                             f"{at(0, 5, 27).isoformat(' ', 'minutes')} that it waits for the "
                             "steward: decision wait ")
    assert ": host fault" in waited
    assert section(rec, SAME) == [f"- {msg['id']}, {at(23, 31).isoformat(' ', 'minutes')}, {a}: "
                                  "leave it, I am on it"]
    now[0] = at(0, 21, 27)
    decision(d, "no_action", "--answered-by", msg["id"])             # 5
    SQ.tick(cfg, at(0, 22, 27))
    rec, = records(cfg)
    assert rec["status"] == "withdrawn"


def test_a_link_record_that_names_no_usable_park_is_ignored(cfg):
    a, b = apart(cfg, "pcb", "router")
    other = park(cfg, "BW-0003", "the router is broken", project="Else")    # b's key

    def seq(cid):
        return S.read_ledger(cfg, cid, types=["park"])[-1]["seq"]

    base = causes(cfg)
    good = {"campaign": a, "park_seq": seq(a)}
    bad = [None, "BW-0002", {"campaign": b}, {"campaign": "ghost", "park_seq": 1},
           {"campaign": b, "park_seq": 999}, {"campaign": other, "park_seq": seq(other)}]
    DEC.log_path(cfg).parent.mkdir(parents=True)
    with open(DEC.log_path(cfg), "w", encoding="utf-8") as f:
        for n, named in enumerate(bad, 1):
            f.write(json.dumps({"seq": n, "ts": S.now_iso(),
                                "link": {"park": good, "same_cause_as": named}}) + "\n")
        f.write(json.dumps({"seq": 99, "link": {"park": "nothing"}}) + "\n")
    assert causes(cfg) == base
    link(cfg, b, same=a)                                        # a good one still counts
    got = causes(cfg)
    assert got[a] == got[b]


def test_a_merge_moves_nothing_from_or_into_a_closed_record(cfg):
    a, b, first, second = two_silent(cfg)
    ESC.withdraw(cfg, second["id"], "by hand", "human")
    SQ._move(cfg, first["id"], second["id"])                    # the source closed meanwhile
    assert ESC.read(cfg, first["id"])["campaigns"] == [a]
    with pytest.raises(ValueError, match="not open"):
        SQ._move(cfg, second["id"], first["id"])                # the target closed meanwhile
    assert ESC.read(cfg, first["id"])["status"] == "open"
    assert ESC.read(cfg, second["id"])["campaigns"] == [b]
# ---- SPEC-0784: a failed gate that names no tests ----------------------------------------------

PCB = "tests/pcb.test.ts > the pinned pcb has the flags and output shapes we use"
PCB2 = "tests/pcb.test.ts > the pinned pcb writes its outputs"


def unnamed(*lines, name="test", **fields):
    """One failed required gate result without `results:`, with its failure lines."""
    fields.setdefault("failure_lines", list(lines))
    return {"name": name, "required": True, "ok": False, "timed_out": False, **fields}


def vitest(tmp_path, cid, *names, ms=12):
    """The failure lines of a colored vitest log of the worktree of `cid`."""
    log = tmp_path / f"{cid}.log"
    log.write_text("".join(f"\x1b[41m\x1b[1m FAIL \x1b[22m\x1b[49m {n} ({ms} ms)\n" for n in names)
                   + " Test Files  1 failed (1)\nnpm error code 1\n")
    return GR.failure_lines(log, tmp_path)


def test_boardwright_parks_of_one_vitest_failure_are_one_cause(cfg, tmp_path):
    cids = [park(cfg, f"BW-{n}", detail,
                 gate=[unnamed(*vitest(tmp_path, n, PCB, ms=ms))])
            for n, detail, ms in (("0007", "the pcb test is red", 12),
                                  ("0008", "tool update broke a test", 40),
                                  ("0019", "cannot proceed", 7))]
    two = park(cfg, "BW-0018", "two tests are red",
               gate=[unnamed(*vitest(tmp_path, "0018", PCB, PCB2))])
    got = causes(cfg)
    assert len({got[c] for c in cids}) == 1 and got[cids[0]].startswith("gate-")
    assert got[two].startswith("gate-") and got[two] != got[cids[0]]
    for cid in cids:
        ask(cfg, cid)
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    assert rec["campaigns"] == cids


def test_one_answer_covers_the_boardwright_parks(cfg, tmp_path):
    cids = [park(cfg, f"BW-000{i}", detail, gate=[unnamed(*vitest(tmp_path, str(i), PCB))])
            for i, detail in enumerate(("red", "broken", "stuck"), 1)]
    for cid in cids:
        ask(cfg, cid)
    answer(cfg, campaign=cids[1])
    SQ.tick(cfg, later(601))
    assert not ESC.list_all(cfg)


TIMED = {"timed_out": True}


@pytest.mark.parametrize("one,two,shared", [
    (unnamed(**TIMED), unnamed(**TIMED), True),
    (unnamed(PCB, **TIMED), unnamed(PCB, **TIMED), True),
    (red("t::a", **TIMED), red("t::a", **TIMED), True),
    (red("t::a", **TIMED), red("t::b", **TIMED), False),             # parsed names count too
    (unnamed(PCB, **TIMED), unnamed(PCB2, **TIMED), False),
    (unnamed(PCB, **TIMED), unnamed(PCB, PCB2, **TIMED), False),     # got further
    (unnamed(**TIMED), unnamed(PCB, **TIMED), False),
    (unnamed(PCB, **TIMED), unnamed(PCB), False),
    (unnamed(**TIMED), unnamed(name="lint", **TIMED), False),
    ({**unnamed(**TIMED), "failure_lines": []}, {"name": "test", "ok": False,
                                                 "timed_out": True}, True)])   # an old event
def test_the_gate_key_of_a_timeout(cfg, one, two, shared):
    a = park(cfg, "BW-0001", "wording one", gate=[one])
    b = park(cfg, "BW-0002", "wording two", gate=[two])
    got = causes(cfg)
    assert got[a].startswith("gate-") and got[b].startswith("gate-")
    assert (got[a] == got[b]) is shared


def test_timeouts_of_another_reason_do_not_share_a_key(cfg):
    a = park(cfg, "BW-0001", gate=[unnamed(**TIMED)])
    b = park(cfg, "BW-0002", gate=[unnamed(**TIMED)], reason="gates_failed")
    got = causes(cfg)
    assert got[a].startswith("gate-") and got[b].startswith("gate-") and got[a] != got[b]


@pytest.mark.parametrize("bad", [
    unnamed(),                                  # nothing named, no timeout
    {"name": "test", "ok": False},              # an event from before the field
    unnamed(PCB, infra="oom"),
    unnamed(PCB, infra_error="no log"),
    unnamed(PCB, interrupted=True),
    unnamed(infra="slurm_timeout", **TIMED),
    unnamed(infra_error="no log", **TIMED),
    unnamed(interrupted=True, **TIMED)])
@pytest.mark.parametrize("alone", [True, False])
def test_results_that_give_no_gate_key(cfg, bad, alone):
    results = [bad] if alone else [red("t::a", name="lint"), bad]
    a = park(cfg, "BW-0001", gate=results)
    assert causes(cfg)[a].startswith("auto-")


def test_a_names_only_key_is_the_spec_0778_key(cfg):
    a = park(cfg, "BW-0001", gate=[red("t::a", failure_lines=["not read"])])
    assert causes(cfg)[a] == "gate-b95b2444eb02"


# ---- the truthful text (SPEC-0786) -------------------------------------------------------------

T0 = dt.datetime(2026, 12, 20, 9, 0).astimezone()


def when(minute):
    return T0 + dt.timedelta(minutes=minute)


def stamp(minute):
    return when(minute).isoformat(" ", "minutes")


def clock(monkeypatch):
    """A clock that stands at minute 0; calling it sets the minute and returns that time."""
    now, real = [T0], S.now_iso
    monkeypatch.setattr(S, "now_iso", lambda at=None: real(at or now[0]))

    def to(minute):
        now[0] = when(minute)
        return now[0]
    return to


def said(msg, minute, cids="no campaign", text="leave it, I am on it"):
    return f"- {msg['id']}, {stamp(minute)}, {cids}: {text}"


@pytest.mark.parametrize("followed,presence", [
    (True, "its mailbox was followed when this was filed"),
    (False, "nobody was following its mailbox when this was filed")])
def test_the_record_says_what_is_unanswered_and_since_when(cfg, monkeypatch, followed,
                                                           presence):
    to = clock(monkeypatch)
    a, b, c = (park(cfg, f"BW-000{i}") for i in (1, 2, 3))
    to(1)
    q = ask(cfg, a, b)
    to(2)
    wait_on_steward(cfg, c)
    with E.reader_lock(cfg, f"mailbox:{ADDR}") if followed else contextlib.nullcontext():
        SQ.tick(cfg, to(20))
    rec, = silent(cfg)
    first = (f"No recorded answer from {ADDR} since {stamp(1)} for these parks ({presence}). "
             f"Parked for one cause ({rec['cause_key']}):")
    assert rec["followed"] is followed and rec["intro"] == first
    assert rec["question"] == "\n".join([
        first, *(rec["parks"][x]["line"] for x in (a, b, c)), UNANSWERED,
        f"- {q['id']}, {stamp(1)}, {a}, {b}: which pcb?",
        f"- no question was mailed about {c}; the conductor recorded at {stamp(2)} that it waits "
        "for the steward: decision wait (parked.x): the steward has it"])
    assert "has not answered for" not in rec["question"]
    assert rec["parks"][a]["unanswered"] == [
        {"id": q["id"], "seq": q["seq"], "at": q["ts"], "text": "which pcb?"}]
    assert rec["answers"] == [] and rec["answers_more"] == 0


def test_only_the_oldest_pending_decision_is_kept_without_a_mail(cfg, monkeypatch):
    to = clock(monkeypatch)
    a = park(cfg, "BW-0001")
    for minute, why in ((1, "first"), (2, "second")):
        to(minute)
        DEC.record(cfg, kind="ask_steward", rule="parked.x", rationale=why, campaign=a)
    SQ.tick(cfg, to(20))
    line, = section(silent(cfg)[0], UNANSWERED)
    assert f"recorded at {stamp(1)} " in line and line.endswith("first")


@pytest.mark.parametrize("refreshed", [True, False])
def test_a_second_question_appears_on_the_next_tick(cfg, monkeypatch, refreshed):
    if not refreshed:                                   # the join alone sets it
        monkeypatch.setattr(SQ, "_refresh", lambda *a: None)
    to = clock(monkeypatch)
    a = park(cfg, "BW-0001")
    to(1)
    long = "which pcb?\n" + "x" * 400
    first = ask(cfg, a, text=long)
    SQ.tick(cfg, to(20))
    sent = mails(cfg)
    to(21)
    second = ask(cfg, a, text="and\n  which   router? " + "y" * 400)
    SQ.tick(cfg, to(22))
    rec, = silent(cfg)
    cut = ("and which router? " + "y" * 400)[:300]      # not the oldest: collapsed and cut
    assert rec["question"].endswith("\n".join([
        UNANSWERED, f"- {first['id']}, {stamp(1)}, {a}: {long}",
        f"- {second['id']}, {stamp(21)}, {a}: {cut}"]))
    assert mails(cfg) == sent


def test_the_refresh_replaces_an_answered_question_with_the_pending_decision(cfg, monkeypatch):
    to = clock(monkeypatch)
    a = park(cfg, "BW-0001")
    to(1)
    ask(cfg, a)
    SQ.tick(cfg, to(20))
    to(21)
    msg = answer(cfg, campaign=a)
    to(22)
    DEC.record(cfg, kind="ask_steward", rule="parked.x", rationale="asked again", campaign=a)
    SQ.tick(cfg, to(23))                                # nothing to join: only the refresh
    rec, = silent(cfg)
    line, = section(rec, UNANSWERED)
    assert f"recorded at {stamp(22)} " in line and "which pcb?" not in rec["question"]
    assert rec["intro"].startswith(f"No recorded answer from {ADDR} since {stamp(22)} ")
    assert section(rec, SAME) == [said(msg, 21, a)]


def test_join_merge_and_prune_keep_the_unanswered_of_the_listed_campaigns(cfg, monkeypatch):
    monkeypatch.setattr(SQ, "_refresh", lambda *a: None)    # join, merge and prune alone
    to = clock(monkeypatch)
    a, b = apart(cfg, "pcb", "router")
    to(1)
    qa = ask(cfg, a, text="about the pcb?")
    SQ.tick(cfg, to(20))
    to(21)
    qb = ask(cfg, b, text="about the router?")
    SQ.tick(cfg, to(40))
    assert len(silent(cfg)) == 2
    c = park(cfg, "BW-0003", "the pcb is broken")           # a's cause: joins
    to(41)
    qc = ask(cfg, c, text="about the hub?")
    SQ.tick(cfg, to(42))

    def line(q, minute, cid):
        return f"- {q['id']}, {stamp(minute)}, {cid}: {q['text']}"

    def first_line(rec):
        return rec["question"].split("\n")[0]

    joined = next(r for r in silent(cfg) if a in r["campaigns"])
    assert section(joined, UNANSWERED) == [line(qa, 1, a), line(qc, 41, c)]
    assert f"since {stamp(1)} " in first_line(joined)
    link(cfg, b, same=a)
    SQ.tick(cfg, to(43))                                    # merged
    rec, = silent(cfg)
    assert section(rec, UNANSWERED) == [line(qa, 1, a), line(qb, 21, b), line(qc, 41, c)]
    assert f"since {stamp(1)} " in first_line(rec)
    resume(cfg, a)
    SQ.tick(cfg, to(44))                                    # pruned
    rec, = silent(cfg)
    assert section(rec, UNANSWERED) == [line(qb, 21, b), line(qc, 41, c)]
    assert f"since {stamp(21)} " in first_line(rec) and rec["intro"] == first_line(rec)


def test_a_park_of_the_old_form_has_no_time(cfg):
    rec = {"steward": ADDR, "cause_key": "x", "followed": False, "campaigns": ["A", "B", "C"],
           "parks": {"A": {"line": "- A", "asked": {"seq": 3, "text": "the\n  old one"}},
                     "B": {"line": "- B", "asked": {"text": "waiting " + "w" * 400}},
                     "C": {"line": "- C", "asked": None}}}
    got = SQ._text(rec)
    first = (f"No recorded answer from {ADDR} for these parks (nobody was following its mailbox "
             "when this was filed). Parked for one cause (x):")
    assert got == "\n".join([
        first, "- A", "- B", "- C", UNANSWERED,
        "- time not recorded, A: the\n  old one",          # the oldest mailed question, in full
        "- time not recorded, B: " + ("waiting " + "w" * 400)[:300]])
    empty = SQ._text({**rec, "campaigns": ["C"], "answers": [], "answers_more": 0})
    assert empty == f"{first}\n- C"                     # empty sections are left out


def test_an_answer_of_the_same_cause_before_the_park_is_shown(cfg, monkeypatch):
    to = clock(monkeypatch)
    a = park(cfg, "BW-0001")
    to(1)
    early = answer(cfg, campaign=a)
    to(5)
    b = park(cfg, "BW-0002")                                # one text key
    to(6)
    ask(cfg, b)
    SQ.tick(cfg, to(30))
    rec, = silent(cfg)
    assert rec["campaigns"] == [b]
    assert section(rec, SAME) == [said(early, 1, a)] and OTHER not in rec["question"]


def test_an_answer_reaches_through_a_link_to_a_departed_campaign(cfg, monkeypatch):
    to = clock(monkeypatch)
    a, = apart(cfg, "pcb")
    to(1)
    early = answer(cfg, campaign=a)
    to(5)
    b = park(cfg, "BW-0002", "the router is broken")
    link(cfg, b, same=a)
    resume(cfg, a)
    to(6)
    ask(cfg, b)
    SQ.tick(cfg, to(30))
    rec, = silent(cfg)
    assert section(rec, SAME) == [said(early, 1, a)]


@pytest.mark.parametrize("on", ["listed park", "linked park"])
def test_an_answer_an_answered_by_link_names_is_of_the_same_cause(cfg, monkeypatch, on):
    to = clock(monkeypatch)
    a, = apart(cfg, "pcb")
    to(1)
    first = answer(cfg)                                     # names no campaign
    to(2)
    second = answer(cfg)
    to(5)
    b = park(cfg, "BW-0002", "the router is broken")
    linked = b if on == "listed park" else a
    for msg in (first, second):                             # every link counts, not the newest
        link(cfg, linked, answered=msg["id"])
    if on == "linked park":
        link(cfg, b, same=a)
        resume(cfg, a)                                      # and after it left the park
    to(7)
    ask(cfg, b)
    SQ.tick(cfg, to(30))
    rec, = silent(cfg)
    assert rec["campaigns"] == [b]
    assert section(rec, SAME) == [said(second, 2), said(first, 1)]


def test_other_answers_count_from_the_earliest_listed_park(cfg, monkeypatch):
    cfg["outbox_targets"]["Other"] = dict(cfg["outbox_targets"]["Demo"])
    to = clock(monkeypatch)
    to(1)
    answer(cfg)                                             # before the park
    to(5)
    a = park(cfg, "BW-0001")
    at_park = answer(cfg)
    to(6)
    q = ask(cfg, a)
    to(7)
    after = answer(cfg)
    M.send(cfg, to="conductor", frm=ADDR, kind="answer", text="ask them", needs_user="yes")
    M.send(cfg, to="conductor", frm="steward:Other", kind="answer", text="not mine")
    M.send(cfg, to="conductor", frm=ADDR, kind="info", text="neither a reply nor an answer")
    SQ.tick(cfg, to(30))
    rec, = silent(cfg)
    assert section(rec, OTHER) == [said(after, 7), said(at_park, 5)]
    assert SAME not in rec["question"] and section(rec, UNANSWERED)[0].startswith(f"- {q['id']}")


@pytest.mark.parametrize("inferred", [False, True])
def test_a_reply_that_names_no_campaign_takes_those_of_the_question(cfg, inferred):
    a, b = apart(cfg, "pcb", "router")
    q = ask(cfg, a)
    named = {"campaign": b, "campaign_from": "re"} if inferred else {}
    answer(cfg, re=q["id"], **named)
    got = SQ._shown_answers(cfg, "Demo", {"campaigns": [b], "parks": {b: {
        "at": S.read_ledger(cfg, b, types=["park"])[-1]["ts"]}}})
    assert [x["campaigns"] for x in got["answers"]] == [[a]]


@pytest.mark.parametrize("same,other,shown_same,shown_other,more", [
    (1, 2, 1, 2, 0), (2, 5, 2, 3, 2), (4, 3, 4, 1, 2), (7, 2, 5, 0, 4)])
def test_the_answers_are_capped(cfg, monkeypatch, same, other, shown_same, shown_other, more):
    to = clock(monkeypatch)
    d = park(cfg, "BW-0009")
    mine, rest = [], []
    for i in range(same):
        to(1 + i)
        mine.append(M.send(cfg, to="conductor", frm=ADDR, kind="answer", campaign=d,
                           text="same\n " + "s" * 400))
    to(20)
    a = park(cfg, "BW-0001")                                # d's text key
    to(21)
    ask(cfg, a)
    for i in range(other):
        to(22 + i)
        rest.append(answer(cfg))
    SQ.tick(cfg, to(60))
    rec, = silent(cfg)
    cut = ("same " + "s" * 400)[:300]
    assert section(rec, SAME) == [said(mine[i], 1 + i, d, cut)
                                  for i in reversed(range(same))][:shown_same]
    assert section(rec, OTHER) == [said(rest[i], 22 + i)
                                   for i in reversed(range(other))][:shown_other]
    assert rec["answers_more"] == more
    assert ("more answers not shown" in rec["question"]) is bool(more)
    if more:
        assert rec["question"].endswith(f"({more} more answers not shown)")


def test_only_the_newest_answers_are_looked_at(cfg, monkeypatch):
    to = clock(monkeypatch)
    d = park(cfg, "BW-0009")
    to(1)
    answer(cfg, campaign=d)                 # the oldest of 51, of the cause: it would be shown
    to(5)
    a = park(cfg, "BW-0001")                                # d's text key
    to(6)
    ask(cfg, a)
    rest = []
    for i in range(SQ.SCANNED):
        to(7 + i)
        rest.append(answer(cfg))
    SQ.tick(cfg, to(90))
    rec, = silent(cfg)
    assert SQ.SCANNED == 50 and SAME not in rec["question"]
    assert section(rec, OTHER) == [said(rest[i], 7 + i) for i in (49, 48, 47)]
    assert rec["answers_more"] == 50 - 3


def test_the_earliest_of_two_listed_parks_bounds_the_other_answers(cfg, monkeypatch):
    to = clock(monkeypatch)
    to(1)
    answer(cfg)                                             # before both parks
    to(5)
    a = park(cfg, "BW-0001")
    to(10)
    between = answer(cfg)
    to(15)
    b = park(cfg, "BW-0002")                                # one text key
    to(16)
    ask(cfg, a)
    ask(cfg, b)
    SQ.tick(cfg, to(40))
    rec, = silent(cfg)
    assert rec["campaigns"] == [a, b]
    assert section(rec, OTHER) == [said(between, 10)] and rec["answers_more"] == 0


def test_a_change_of_the_pending_ask_alone_is_written(cfg, monkeypatch):
    to = clock(monkeypatch)
    d = park(cfg, "BW-0009")
    to(1)
    msg = answer(cfg, campaign=d)
    to(5)
    a = park(cfg, "BW-0001")                                # d's text key

    def asked(why):
        DEC.record(cfg, kind="ask_steward", rule="parked.x", rationale=why, campaign=a)
    to(6)
    asked("first")
    SQ.tick(cfg, to(30))
    rec, = silent(cfg)
    assert section(rec, SAME) == [said(msg, 1, d)]
    to(40)
    link(cfg, a, answered=msg["id"])                        # covers the first ask
    to(41)
    asked("second")
    SQ.tick(cfg, to(42))                                    # no mail to join, the same answers
    got, = silent(cfg)
    line, = section(got, UNANSWERED)
    assert f"recorded at {stamp(41)} " in line and "second" in line
    assert (got["answers"], got["answers_more"]) == (rec["answers"], rec["answers_more"])


def outside(cfg, monkeypatch):
    """What must not grow while a record is refreshed."""
    notified = []
    monkeypatch.setattr(ESC, "notify", lambda *a, **kw: notified.append(a) or {})

    def count():
        return (len(ESC.list_all(cfg)), mails(cfg), len(notified),
                len([e for e in E.read_since(cfg, 0) if e["type"].startswith("escalation")]))
    return count


def test_a_later_answer_appears_without_a_second_notification(cfg, monkeypatch):
    count = outside(cfg, monkeypatch)
    ask(cfg, park(cfg, "BW-0001"))
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    assert OTHER not in rec["question"]
    before = count()
    msg = answer(cfg)                                       # covers no listed park
    SQ.tick(cfg, later(602))
    got, = silent(cfg)
    assert section(got, OTHER)[0].startswith(f"- {msg['id']}, ") and count() == before
    path = next(ESC.escalations_dir(cfg).glob(f"{rec['id']}*"))
    stat = path.stat().st_mtime_ns, path.read_bytes()
    monkeypatch.setattr(ESC, "_mutate", lambda *a: pytest.fail("an unchanged record is written"))
    SQ.tick(cfg, later(603))
    assert (path.stat().st_mtime_ns, path.read_bytes()) == stat and count() == before


def test_a_failed_refresh_is_journaled_and_the_others_go_on(cfg, monkeypatch):
    a, b, first, second = two_silent(cfg)
    answer(cfg)
    failures = []
    monkeypatch.setattr(Q, "journal", lambda c, event, **kw: failures.append((event, kw["what"])))
    real = SQ._shown_answers

    def broken(cfg_, project, rec):
        if rec["id"] == first["id"]:
            raise OSError("disk")
        return real(cfg_, project, rec)
    monkeypatch.setattr(SQ, "_shown_answers", broken)
    SQ.tick(cfg, later(603))
    assert failures == [("steward_question_failed", first["id"])]
    assert ESC.read(cfg, first["id"])["question"] == first["question"]
    assert section(ESC.read(cfg, second["id"]), OTHER)


def test_a_refresh_that_cannot_start_is_journaled(cfg, monkeypatch):
    ask(cfg, park(cfg, "BW-0001"))
    failures = []
    monkeypatch.setattr(Q, "journal", lambda c, event, **kw: failures.append(kw["what"]))
    monkeypatch.setattr(SQ, "_refresh", lambda *a: (_ for _ in ()).throw(OSError("disk")))
    SQ.tick(cfg, later(601))
    assert failures == ["refresh"] and silent(cfg)


def test_a_record_closed_during_the_refresh_is_not_written(cfg, monkeypatch):
    ask(cfg, park(cfg, "BW-0001"))
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    answer(cfg)
    failures = []
    monkeypatch.setattr(Q, "journal", lambda c, event, **kw: failures.append(kw["error"]))
    real = SQ._shown_answers

    def closing(cfg_, project, listed):
        ESC.withdraw(cfg, rec["id"], "by hand", "human")
        return real(cfg_, project, listed)
    monkeypatch.setattr(SQ, "_shown_answers", closing)
    SQ._refresh(cfg, {})
    gone = ESC.read(cfg, rec["id"])
    assert gone["status"] == "withdrawn" and gone["question"] == rec["question"]
    assert len(failures) == 1 and "not open" in failures[0]


def test_the_refresh_keeps_the_asks_of_a_park_with_nothing_pending(cfg):
    a = park(cfg, "BW-0001")
    ask(cfg, a)
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    for rows in ({}, {a: {"asked_at": None, "unanswered": []}}):
        SQ._refresh(cfg, rows)
        assert silent(cfg)[0] == rec


def test_a_record_of_the_old_form_keeps_its_text(cfg, monkeypatch):
    failures = []
    monkeypatch.setattr(Q, "journal", lambda c, event, **kw: failures.append(event))
    a = park(cfg, "BW-0001")
    ask(cfg, a)
    SQ.tick(cfg, later(601))
    rec, = silent(cfg)
    intro = f"{ADDR} has not answered for 10 min (nobody is following its mailbox):"

    def as_before(r):
        for key in ("followed", "answers", "answers_more"):
            del r[key]
        del r["parks"][a]["unanswered"]
        r["intro"] = intro
        r["question"] = SQ._text(r)
    ESC._mutate(cfg, rec["id"], as_before)

    def text(*cids):
        got, = silent(cfg)
        assert got["question"] == "\n".join(
            [intro, *(got["parks"][c]["line"] for c in cids), "The conductor asked: which pcb?"])

    text(a)
    b = park(cfg, "BW-0002")
    ask(cfg, b)
    answer(cfg)
    SQ.tick(cfg, later(602))                                # joined
    text(a, b)
    resume(cfg, a)
    SQ.tick(cfg, later(603))                                # pruned
    text(b)
    assert "followed" not in silent(cfg)[0] and "answers" not in silent(cfg)[0]
    assert "steward_question_failed" not in failures       # the refresh passes it by
