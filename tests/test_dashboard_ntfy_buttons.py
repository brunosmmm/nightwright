"""SPEC-0855: which questions get buttons, the message, the one-time codes, what a tap records and
how the watcher sends, against a stub ntfy server on loopback with a fake `systemd-creds`."""
import datetime as dt
import hashlib
import json
import stat
import threading

import pytest

import waits
from nightwright.agentic import cli_constants as K
from nightwright.agentic import escalations as ESC
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import answers as ANS
from nightwright.agentic.dashboard import ntfy as N
from nightwright.agentic.dashboard import ntfy_buttons as NB
from nightwright.agentic.dashboard import push_store as PS
from nightwright.agentic.dashboard import watch as W
from push_support import cfg_for, escalate, nw
from test_dashboard_ntfy import (ASK, BASE, TAILNET, Rig, channel_on, creds,  # noqa: F401
                                 server_json, stub)

pytestmark = pytest.mark.fast

PHONE = ANS.Identity("me@example.com", "pixel", "100.101.1.2")
NOW = 1_000_000.0


@pytest.fixture
def cfg(tmp_path):
    c = cfg_for(tmp_path, push=False)
    server_json(c, TAILNET)
    return c


def ask(cfg, monkeypatch, question="Ship it?", options=("yes", "no"), topic="scope", extra=()):
    """A question without a campaign, through the real CLI; its record."""
    before = {r["id"] for r in ESC.list_all(cfg)}
    args = ["queue", "escalate", "--from", "conductor", "--question", question, "--topic", topic]
    for o in options:
        args += ["--option", o]
    nw(cfg, monkeypatch, *args, *extra, "--yes")
    rec, = [r for r in ESC.list_all(cfg) if r["id"] not in before]
    return rec


def rec_of(**kw):
    return {"id": "ESC-0001", "status": "open", "campaign": None, "topic": "scope",
            "question": "Ship it?", "options": [{"n": 1, "label": "yes"}], **kw}


def opts(n, label="x"):
    return [{"n": i, "label": label} for i in range(1, n + 1)]


def rewrite(cfg, esc_id, **kw):
    path = ESC._path(cfg, esc_id)
    path.write_text(json.dumps({**json.loads(path.read_text()), **kw}))


def codes_file(cfg):
    return json.loads(NB._path(cfg).read_text())


# ---- which questions get buttons ----------------------------------------------------------

def test_the_topic_list_is_the_allow_list_and_security_is_human_only():
    assert set(NB.BUTTON_TOPICS) == {"recovery", "judgment", "scope", "product", "manual_ac"}
    assert "security" in ESC.HUMAN_ONLY_TOPICS
    assert tuple(K.ESCALATION_TOPICS) == ESC.TOPICS


@pytest.mark.parametrize("topic", [*ESC.TOPICS, None, "made_up"])
def test_every_topic(cfg, topic):
    ok, why = NB.eligible(cfg, rec_of(topic=topic))
    assert ok is (topic in ("recovery", "judgment", "scope", "product", "manual_ac")), why


def test_a_topic_less_recovery_kind_has_buttons_and_cost_never(cfg):
    assert NB.eligible(cfg, rec_of(topic=None, kind="red_main"))[0]
    assert NB.eligible(cfg, rec_of(kind="cost")) == (False, "kind cost gets no buttons")


@pytest.mark.parametrize("options,ok", [
    ([], False), (None, False), (opts(1), True), (opts(3), True), (opts(4), False),
    ([*opts(1), "junk"], False),
    ([{"n": 1, "label": "a", "waive": ["F1"]}], False),
    ([{"n": 1, "label": "a"}, {"n": 2, "label": "b", "attest": ["AC1"]}], False),
    ([{"n": 1, "label": "a", "waive": []}], False)])
def test_options(cfg, options, ok):
    assert NB.eligible(cfg, rec_of(options=options))[0] is ok


@pytest.mark.parametrize("kw,ok", [
    ({"question": "q" * 1500}, True), ({"question": "q" * 1501}, False),
    ({"options": opts(1, "l" * 300)}, True), ({"options": opts(1, "l" * 301)}, False)])
def test_character_limits(cfg, kw, ok):
    assert NB.eligible(cfg, rec_of(**kw))[0] is ok


def test_the_message_is_at_most_3000_bytes(cfg):
    base = len(NB.text_of(rec_of(question="é", options=opts(3, "é" * 300))).encode()) - 2
    fill = 3000 - base
    assert fill // 2 < 1500
    q = "é" * (fill // 2) + "a" * (fill % 2)
    assert NB.eligible(cfg, rec_of(question=q, options=opts(3, "é" * 300)))[0]
    assert NB.eligible(cfg, rec_of(question=q + "a", options=opts(3, "é" * 300))) == (
        False, "the question does not fit in the message")


def test_no_tailnet_listener_and_not_open(tmp_path):
    c = cfg_for(tmp_path)
    assert NB.eligible(c, rec_of()) == (False, "the dashboard has no tailnet listener")
    server_json(c, TAILNET)
    for status in ("answered", "withdrawn"):
        assert NB.eligible(c, rec_of(status=status)) == (False, f"the question is {status}")


def test_a_question_not_waiting_and_one_not_parked_yet(cfg, monkeypatch):
    escalate(cfg, monkeypatch, ASK, dt.datetime.now().astimezone())
    rec, = ESC.list_all(cfg, "open")
    assert NB.eligible(cfg, rec)[0]
    set_campaign(cfg, ASK, "IMPLEMENTING", requested=True)
    assert NB.eligible(cfg, rec) == (False, NB.PARK_PENDING)
    # "only for that reason": anything else wrong is reported instead
    assert NB.eligible(cfg, {**rec, "topic": "security"})[1] != NB.PARK_PENDING
    set_campaign(cfg, ASK, "IMPLEMENTING")
    ok, why = NB.eligible(cfg, rec)
    assert not ok and why != NB.PARK_PENDING and "not parked" in why


def set_campaign(cfg, cid, state, requested=False):
    st = S.read_state(cfg, cid)
    st["state"] = state
    st["park"] = {"reason": "human_decision", "resume_to": "IMPLEMENTING"} \
        if state == "PARKED" else None
    st["park_requested"] = {"reason": "human_decision", "detail": "d"} if requested else None
    S.write_state(cfg, cid, st)


# ---- the message --------------------------------------------------------------------------

def test_message_and_actions_have_the_shape_of_the_design():
    long = "a label that is much longer than twenty four characters"
    rec = rec_of(id="ESC-0012", campaign="SPEC-9", question="Line one\nline two",
                 options=[{"n": 1, "label": "yes"}, {"n": 2, "label": long}], recommendation=2)
    msg = NB.message("T", rec, BASE, ["c1", "c2"])
    assert msg == {
        "title": "T", "priority": 4, "click": f"{BASE}/#/q/ESC-0012",
        "message": f"ESC-0012 SPEC-9\nLine one\nline two\n1. yes\n2. {long}\nRecommended: 2",
        "actions": [
            {"action": "http", "label": "1. yes", "method": "POST",
             "url": f"{BASE}/api/ntfy/answer", "headers": {"Content-Type": "application/json"},
             "body": '{"esc":"ESC-0012","option":1,"code":"c1"}', "clear": True},
            {"action": "http", "label": f"2. {long[:24]}", "method": "POST",
             "url": f"{BASE}/api/ntfy/answer", "headers": {"Content-Type": "application/json"},
             "body": '{"esc":"ESC-0012","option":2,"code":"c2"}', "clear": True}]}
    plain = NB.text_of(rec_of(project="Meta-Tools"))
    assert plain.splitlines()[0] == "ESC-0001 Meta-Tools" and "Recommended" not in plain


# ---- the codes ----------------------------------------------------------------------------

def test_codes_are_hashed_and_the_file_is_private(cfg):
    a, b = NB.mint(cfg, rec_of(options=opts(2)), NOW)
    assert a != b and len(a) >= 43
    stored = codes_file(cfg)
    assert set(stored) == {hashlib.sha256(c.encode()).hexdigest() for c in (a, b)}
    entry = stored[hashlib.sha256(b.encode()).hexdigest()]
    assert (entry["esc"], entry["option"], entry["used"]) == ("ESC-0001", 2, False)
    assert stat.S_IMODE(NB._path(cfg).stat().st_mode) == 0o600


def test_every_write_prunes_day_old_codes_and_discard_removes(cfg):
    old = NB.mint(cfg, rec_of(), NOW)
    NB.mint(cfg, rec_of(), NOW + 86399)
    assert len(codes_file(cfg)) == 2
    fresh = NB.mint(cfg, rec_of(), NOW + 86400)         # `old` is now 24 hours old
    assert len(codes_file(cfg)) == 2
    assert NB._hash(old[0]) not in codes_file(cfg)
    NB.discard(cfg, fresh, NOW + 86400)
    assert NB._hash(fresh[0]) not in codes_file(cfg) and len(codes_file(cfg)) == 1


# ---- a tap --------------------------------------------------------------------------------

def test_a_tap_answers_as_the_human_over_ntfy(cfg, monkeypatch):
    rec = ask(cfg, monkeypatch)
    one, two = NB.mint(cfg, rec, NOW)
    status, why, told = NB.redeem(cfg, rec["id"], 2, two, PHONE, NOW + 5)
    assert (status, why, told) == (200, None, f"Recorded: {rec['id']}, 2. no")
    done = ESC.read(cfg, rec["id"])
    a = done["answer"]
    assert (done["answered_by"], a["kind"], a["choice"], a["text"], a["note"]) == (
        "human", "choose", 2, None, None)
    assert a["origin"] == {"via": "ntfy", "login": "me@example.com", "node": "pixel",
                           "node_ip": "100.101.1.2"}
    assert ESC.human_decision(done) == (True, "given by the human")
    assert ESC.answered_from(done) == "ntfy (me@example.com, pixel)"
    assert "answered from: ntfy (me@example.com, pixel)" in nw(cfg, monkeypatch,
                                                               "escalations", "show", rec["id"])
    assert all(e["used"] for e in codes_file(cfg).values())
    for code, n in ((two, 2), (one, 1)):                # every code of the question is spent
        status, why, told = NB.redeem(cfg, rec["id"], n, code, PHONE, NOW + 6)
        assert status == 409 and "already" in why and told.startswith("Not recorded: ")


def test_a_code_that_does_not_match_is_bad_and_says_nothing(cfg, monkeypatch):
    rec = ask(cfg, monkeypatch)
    assert NB.redeem(cfg, rec["id"], 1, "x", PHONE, NOW) == (403, "bad_code", None)
    assert not N.root(cfg).exists()                     # a removed channel is not recreated
    one, _ = NB.mint(cfg, rec, NOW)
    before = codes_file(cfg)
    for esc, n, code in ((rec["id"], 1, "guess"), (rec["id"], 2, one), ("ESC-0999", 1, one),
                         (rec["id"], 1, "\ud800")):
        assert NB.redeem(cfg, esc, n, code, PHONE, NOW) == (403, "bad_code", None)
    assert codes_file(cfg) == before and ESC.read(cfg, rec["id"])["status"] == "open"


def test_a_code_lasts_24_hours(cfg, monkeypatch):
    rec = ask(cfg, monkeypatch)
    one, _ = NB.mint(cfg, rec, NOW)
    status, why, _ = NB.redeem(cfg, rec["id"], 1, one, PHONE, NOW + 86400)
    assert (status, why) == (409, "the button is over 24 hours old")
    assert ESC.read(cfg, rec["id"])["status"] == "open"
    assert NB.redeem(cfg, rec["id"], 1, one, PHONE, NOW + 86399)[0] == 200


@pytest.mark.parametrize("change,said", [
    ({"question": "Another?"}, "changed"),
    ({"options": [{"n": 1, "label": "other"}, {"n": 2, "label": "no"}]}, "changed"),
    ({"topic": "product"}, "changed"),
    ({"created": "2000-01-01T00:00:00+00:00"}, "changed"),
    ({"kind": "cost"}, "no buttons"),
    ({"status": "withdrawn", "withdrawn": {"at": "x", "by": "y"}}, "withdrawn"),
    ({"status": "answered", "answered_at": "x", "answer": {"kind": "text"}}, "answered")])
def test_a_changed_or_ended_question_refuses(cfg, monkeypatch, change, said):
    rec = ask(cfg, monkeypatch)
    one, _ = NB.mint(cfg, rec, NOW)
    rewrite(cfg, rec["id"], **change)
    before = ESC._path(cfg, rec["id"]).read_text()
    status, why, told = NB.redeem(cfg, rec["id"], 1, one, PHONE, NOW + 1)
    assert status == 409 and said in why
    assert told.startswith(f"Not recorded: {rec['id']} ")
    assert ESC._path(cfg, rec["id"]).read_text() == before
    assert not any(e["used"] for e in codes_file(cfg).values())


def test_a_question_no_longer_waiting_refuses(cfg, monkeypatch):
    escalate(cfg, monkeypatch, ASK, dt.datetime.now().astimezone())
    rec, = ESC.list_all(cfg, "open")
    one, = NB.mint(cfg, rec, NOW)
    set_campaign(cfg, ASK, "IMPLEMENTING")
    status, why, told = NB.redeem(cfg, rec["id"], 1, one, PHONE, NOW)
    assert status == 409 and "not parked" in why
    assert told.count(rec["id"]) == 1                   # the id is not repeated
    assert ESC.read(cfg, rec["id"])["status"] == "open"


def test_a_tap_never_reverses_an_auto_answer(cfg, monkeypatch):
    rec = ask(cfg, monkeypatch, topic="recovery", extra=("--recommend", "1"))
    one, two = NB.mint(cfg, rec, NOW)
    real = ESC.plan_answer
    auto = {"status": "answered", "answered_by": "conductor", "answered_at": "x",
            "answer": {"kind": "choose", "choice": 1, "auto": True}}

    def raced(*a, **kw):                                # the auto answer lands after `eligible`
        rewrite(cfg, rec["id"], **auto)
        return real(*a, **kw)

    monkeypatch.setattr(ESC, "plan_answer", raced)
    status, why, _ = NB.redeem(cfg, rec["id"], 2, two, PHONE, NOW)
    assert status == 409 and "never reverses" in why
    assert ESC.read(cfg, rec["id"])["answer"] == auto["answer"]


@pytest.mark.parametrize("error,status,said", [
    (ValueError("it moved"), 409, "it moved"), (OSError("disk"), 500, "OSError")])
def test_a_failed_write_is_reported_and_leaves_the_code(cfg, monkeypatch, error, status, said):
    rec = ask(cfg, monkeypatch)
    one, _ = NB.mint(cfg, rec, NOW)

    def fail(*a):
        raise error

    with monkeypatch.context() as m:
        m.setattr(ESC, "apply_answer", fail)
        got, why, told = NB.redeem(cfg, rec["id"], 1, one, PHONE, NOW)
    assert got == status and said in why and told.startswith("Not recorded: ")
    assert NB.redeem(cfg, rec["id"], 1, one, PHONE, NOW)[0] == 200


def test_two_concurrent_taps_record_one_answer(cfg, monkeypatch):
    rec = ask(cfg, monkeypatch)
    codes = NB.mint(cfg, rec, NOW)
    got, start = [], threading.Barrier(2)

    def tap(n):
        start.wait(10)
        got.append(NB.redeem(cfg, rec["id"], n, codes[n - 1], PHONE, NOW)[0])

    threads = [threading.Thread(target=tap, args=(n,)) for n in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        waits.join(t, 30)
    assert sorted(got) == [200, 409]
    assert not ESC.read(cfg, rec["id"]).get("answer_history")


def test_a_record_that_is_gone_refuses_and_the_result_needs_no_listener(tmp_path, monkeypatch):
    c = cfg_for(tmp_path, push=False)
    server_json(c, TAILNET)
    rec = ask(c, monkeypatch)
    one, _ = NB.mint(c, rec, NOW)
    assert NB.result_message(c, rec["id"], "t")["click"] == f"{BASE}/#/q/{rec['id']}"
    ESC._path(c, rec["id"]).unlink()
    status, why, told = NB.redeem(c, rec["id"], 1, one, PHONE, NOW)
    assert status == 409 and "no escalation" in why and told.startswith("Not recorded: ")
    server_json(c)
    assert NB.result_message(c, rec["id"], "t") == {"title": "nightwright", "message": "t",
                                                    "priority": 3}


def test_an_answer_stands_when_the_codes_cannot_be_saved(cfg, monkeypatch):
    rec = ask(cfg, monkeypatch)
    one, _ = NB.mint(cfg, rec, NOW)

    def full(path, doc):
        raise OSError("disk full")

    monkeypatch.setattr(PS, "write_json", full)
    assert NB.redeem(cfg, rec["id"], 1, one, PHONE, NOW)[0] == 200
    assert ESC.read(cfg, rec["id"])["status"] == "answered"
    assert NB.redeem(cfg, rec["id"], 1, one, PHONE, NOW)[0] == 409


# ---- the watcher --------------------------------------------------------------------------

def state(cfg):
    return json.loads((PS.push_dir(cfg) / "watch.json").read_text())["items"]


def sent_at(cfg, esc_id):
    return state(cfg)[f"esc:{esc_id}"].get("ntfy")


def of(msgs):
    """(the ids of the messages with buttons, the grouped messages)."""
    return ([m["message"].split()[0] for m in msgs if "actions" in m],
            [m for m in msgs if "actions" not in m])


def test_alone_and_grouped_and_sent_times(cfg, stub, monkeypatch):
    channel_on(cfg, stub.url)
    a = ask(cfg, monkeypatch, "A?")
    risky = ask(cfg, monkeypatch, "Risky?", topic="security")
    rig = Rig(cfg, stub)
    alone, grouped = of(rig.at(0))
    assert alone == [a["id"]]
    other, = grouped
    assert other["message"].splitlines() == [f"{risky['id']} -: Risky?"]
    assert other["click"] == f"{BASE}/#/q/{risky['id']}"
    t_a = sent_at(cfg, a["id"])
    b = ask(cfg, monkeypatch, "Risky too?", topic="push_main")
    alone, grouped = of(rig.at(10))                     # `a` is neither sent nor re-stamped
    assert alone == []
    other, = grouped
    assert len(other["message"].splitlines()) == 2 and a["id"] not in other["message"]
    assert other["click"] == f"{BASE}/#/q/{b['id']}"    # the one due question
    assert sent_at(cfg, a["id"]) == t_a
    assert rig.at(20) == []
    alone, grouped = of(rig.at(3601))                   # `a` is due again, with new codes
    assert alone == [a["id"]] and grouped == []
    assert len(codes_file(cfg)) == 4


def test_an_eligible_question_alone_sends_no_grouped_message(cfg, stub, monkeypatch):
    channel_on(cfg, stub.url)
    a = ask(cfg, monkeypatch)
    msg, = Rig(cfg, stub).at(0)
    assert msg["title"] == "nightwright: decision waiting"
    assert msg["message"].startswith(f"{a['id']} ")
    assert [x["label"] for x in msg["actions"]] == ["1. yes", "2. no"]
    codes = [json.loads(x["body"])["code"] for x in msg["actions"]]
    files = [p for p in S.agentic_dir(cfg).parent.rglob("*") if p.is_file()]
    assert NB._path(cfg) in files
    for path in files:                                  # no file holds a plain code
        for code in codes:
            assert code.encode() not in path.read_bytes(), path


def test_five_per_pass_and_the_sixth_later(cfg, stub, monkeypatch):
    channel_on(cfg, stub.url)
    ids = [ask(cfg, monkeypatch, f"Q{i}?")["id"] for i in range(6)]
    rig = Rig(cfg, stub)
    first, grouped = of(rig.at(0))
    assert len(first) == 5 and grouped == []
    left, = set(ids) - set(first)
    assert sent_at(cfg, left) is None
    second, grouped = of(rig.at(10))
    assert second == [left] and grouped == []
    assert rig.at(20) == []


def test_the_oldest_sent_goes_first_when_more_than_five_are_due(tmp_path, stub, monkeypatch):
    c = cfg_for(tmp_path, push=False, escalations={"remind_s": 5})
    server_json(c, TAILNET)
    channel_on(c, stub.url)
    ids = [ask(c, monkeypatch, f"Q{i}?")["id"] for i in range(6)]
    rig = Rig(c, stub)
    first, _ = of(rig.at(0))
    left, = set(ids) - set(first)
    second, _ = of(rig.at(10))                          # all six due: the unsent one first
    assert second[0] == left and len(second) == 5


def test_a_failed_message_does_not_resend_the_delivered_ones(cfg, stub, monkeypatch):
    channel_on(cfg, stub.url)
    a, b = ask(cfg, monkeypatch, "A?"), ask(cfg, monkeypatch, "B?")
    risky = ask(cfg, monkeypatch, "R?", topic="security")
    real = N.publish

    def publish(c, msg):
        if msg["message"].startswith(a["id"]):
            return {"ok": False, "status": 500, "error": "HTTP 500"}
        return real(c, msg)

    rig = Rig(cfg, stub)
    with monkeypatch.context() as m:
        m.setattr(N, "publish", publish)
        alone, grouped = of(rig.at(0))
    assert alone == [b["id"]] and len(grouped) == 1
    assert sent_at(cfg, a["id"]) is None and sent_at(cfg, b["id"]) and sent_at(cfg, risky["id"])
    assert len(codes_file(cfg)) == 2                    # the unsent message's codes are gone
    assert rig.at(59) == []
    alone, grouped = of(rig.at(60))
    assert alone == [a["id"]] and grouped == []


def test_a_server_that_does_not_answer_is_tried_once(cfg, stub, monkeypatch):
    channel_on(cfg, stub.url)
    ask(cfg, monkeypatch, "A?")
    ask(cfg, monkeypatch, "B?")
    ask(cfg, monkeypatch, "R?", topic="security")
    tried = []

    def publish(c, msg):
        tried.append(msg)
        return {"ok": False, "status": None, "error": "URLError"}

    monkeypatch.setattr(N, "publish", publish)
    Rig(cfg, stub).at(0)
    assert len(tried) == 1 and codes_file(cfg) == {}
    assert not any("ntfy" in v for v in state(cfg).values())


def test_a_publish_that_raises_keeps_no_codes(cfg, stub, monkeypatch):
    channel_on(cfg, stub.url)
    a = ask(cfg, monkeypatch)

    def boom(c, msg):
        raise RuntimeError("boom")

    monkeypatch.setattr(N, "publish", boom)
    rig = Rig(cfg, stub)
    rig.at(0)
    assert codes_file(cfg) == {} and sent_at(cfg, a["id"]) is None
    assert any("boom" in line for line in rig.lines)


def test_a_failed_grouped_message_does_not_resend_the_buttons(cfg, stub, monkeypatch):
    channel_on(cfg, stub.url)
    a = ask(cfg, monkeypatch, "A?")
    risky = ask(cfg, monkeypatch, "R?", topic="security")
    real = N.publish

    def publish(c, msg):
        if "actions" not in msg:
            return {"ok": False, "status": 500, "error": "HTTP 500"}
        return real(c, msg)

    rig = Rig(cfg, stub)
    with monkeypatch.context() as m:
        m.setattr(N, "publish", publish)
        alone, grouped = of(rig.at(0))
    assert alone == [a["id"]] and grouped == []
    assert sent_at(cfg, a["id"]) and sent_at(cfg, risky["id"]) is None
    alone, grouped = of(rig.at(60))
    assert alone == [] and len(grouped) == 1


def test_a_question_that_cannot_be_judged_goes_without_buttons(cfg, stub, monkeypatch):
    channel_on(cfg, stub.url)
    a = ask(cfg, monkeypatch)

    def broken(*args):
        raise OSError("unreadable")

    monkeypatch.setattr(NB, "eligible", broken)
    rig = Rig(cfg, stub)
    msg, = rig.at(0)
    assert "actions" not in msg and a["id"] in msg["message"]
    assert any("no buttons for" in line for line in rig.lines)


@pytest.mark.parametrize("remind", [0, 3600])
def test_buttons_follow_once_the_campaign_has_parked(tmp_path, stub, monkeypatch, remind):
    c = cfg_for(tmp_path, push=False, escalations={"remind_s": remind})
    server_json(c, TAILNET)
    channel_on(c, stub.url)
    escalate(c, monkeypatch, ASK, dt.datetime.now().astimezone())
    esc_id = ESC.list_all(c, "open")[0]["id"]
    set_campaign(c, ASK, "IMPLEMENTING", requested=True)
    rig = Rig(c, stub)
    msg, = rig.at(0)
    assert "actions" not in msg and msg["message"] == f"{esc_id} {ASK}: Ship it?"
    assert state(c)[f"esc:{esc_id}"]["ntfy_buttons"] is True
    assert rig.at(10) == []
    set_campaign(c, ASK, "PARKED")
    real = N.publish
    with monkeypatch.context() as m:                    # the mark survives a failed send
        m.setattr(N, "publish", lambda *a: {"ok": False, "status": 500, "error": "HTTP 500"})
        rig.at(20)
    assert state(c)[f"esc:{esc_id}"]["ntfy_buttons"] is True and N.publish is real
    msg, = rig.at(80)
    assert [x["label"] for x in msg["actions"]] == ["1. resume"]
    assert "ntfy_buttons" not in state(c)[f"esc:{esc_id}"]
    assert rig.at(90) == []
    assert bool(rig.at(3700)) is (remind > 0)


def test_the_mark_survives_the_limit_of_five(tmp_path, stub, monkeypatch):
    c = cfg_for(tmp_path, push=False, escalations={"remind_s": 0})
    server_json(c, TAILNET)
    channel_on(c, stub.url)
    escalate(c, monkeypatch, ASK, dt.datetime.now().astimezone())
    waiting = ESC.list_all(c, "open")[0]["id"]
    set_campaign(c, ASK, "IMPLEMENTING", requested=True)
    rig = Rig(c, stub)
    rig.at(0)
    set_campaign(c, ASK, "PARKED")
    for i in range(5):                                  # five never-sent ones go first
        ask(c, monkeypatch, f"Q{i}?")
    first, _ = of(rig.at(10))
    assert len(first) == 5 and waiting not in first
    second, _ = of(rig.at(20))
    assert second == [waiting]


def test_phone_still_gets_every_question_in_one_push(tmp_path, stub, monkeypatch):
    c = cfg_for(tmp_path, push=True)
    server_json(c, TAILNET)
    channel_on(c, stub.url)
    ask(c, monkeypatch, "A?")
    ask(c, monkeypatch, "B?")
    monkeypatch.setattr(PS, "subscriptions", lambda cfg: [{"endpoint": "e"}])
    w = W.Watcher(c, log=pytest.fail)
    pushed = []
    monkeypatch.setattr(w, "_push", lambda held, due: pushed.append((len(held), len(due))) or True)
    w.run_pass()
    assert pushed == [(2, 2)] and len(stub.messages) == 2
    assert all("actions" in m for m in stub.messages)


# ---- the security topic -------------------------------------------------------------------

def test_security_can_be_named_and_is_human_only(cfg, monkeypatch):
    rec = ask(cfg, monkeypatch, topic="security")
    assert rec["topic"] == "security" and ESC.human_only(rec) and not ESC.eligible(rec)
    assert not NB.eligible(cfg, rec)[0]
