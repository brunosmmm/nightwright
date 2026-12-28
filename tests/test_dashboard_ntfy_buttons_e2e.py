"""SPEC-0855 end to end: a watcher pass publishes to a stand-in ntfy server, and the request a
phone would make (URL, headers and body exactly as published) goes to a real dashboard server in
`whois` mode, with a fake `tailscale` and an injected peer address."""
import datetime as dt
import http.client
import io
import json
import threading
from urllib.parse import urlsplit

import pytest

import waits
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as EV
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import auth as A
from nightwright.agentic.dashboard import ntfy_buttons as NB
from nightwright.agentic.dashboard import server as DS
from nightwright.agentic.dashboard import watch as W
from push_support import cfg_for, nw
from fixtures import dashboard_data as F
from test_dashboard_ntfy import channel_on, creds, server_json, stub  # noqa: F401
from test_dashboard_whois_server import PEER, FakeTailscale

pytestmark = pytest.mark.integration

CID, TWIN = "SPEC-0101-20261228-aaaa", "SPEC-0102-20261228-aaaa"


class Served:
    def __init__(self, srv):
        self.srv, self.port = srv, srv.server_address[1]
        self.thread = threading.Thread(target=srv.serve_forever, args=(0.02,), daemon=True)
        self.thread.start()

    def close(self):
        self.srv.shutdown()
        waits.join(self.thread, 10)
        self.srv.server_close()


class Phone:
    """The dashboard, the stand-in ntfy server and the notifications they produced."""

    def __init__(self, tmp_path, monkeypatch, stub):
        self.cfg, self.stub, self.monkeypatch = cfg_for(tmp_path, push=False), stub, monkeypatch
        self.ts = FakeTailscale()
        self.served = Served(DS.make_server(self.cfg, "127.0.0.1:0", mode="whois",
                                            gate=A.Gate(run=self.ts), peer=lambda addr: PEER))
        server_json(self.cfg, {"name": "tailnet", "state": "listening",
                               "url": f"http://127.0.0.1:{self.served.port}"})
        channel_on(self.cfg, stub.url)

    def escalate(self, cid):
        F._campaign(self.cfg, cid, "IMPLEMENTING", dt.datetime.now().astimezone())
        nw(self.cfg, self.monkeypatch, "queue", "escalate", "--yes", cid, "--question",
           "Ship it?", "--option", "resume", "--option", "abandon", "--recommend", "2",
           "--topic", "scope")
        return next(r for r in ESC.list_all(self.cfg, "open") if r["campaign"] == cid)["id"]

    def notify(self, esc_id):
        """A watcher pass; the actions of the message about `esc_id`."""
        W.Watcher(self.cfg, log=pytest.fail).run_pass()
        msg, = [m for m in self.stub.messages
                if "actions" in m and m["message"].startswith(f"{esc_id} ")]
        return msg["actions"]

    def results(self):
        return [m for m in self.stub.messages if m["title"] == "nightwright"]

    def tap(self, action, *, method=None, body=None, headers=None, port=None):
        url = urlsplit(action["url"])
        port = port or url.port
        c = http.client.HTTPConnection(url.hostname, port, timeout=30)
        try:
            c.request(method or action["method"], url.path,
                      body=action["body"] if body is None else body,
                      headers={**action["headers"], **(headers or {})})
            r = c.getresponse()
            return r.status, json.loads(r.read() or b"null")
        finally:
            c.close()

    def audit(self):
        p = S.agentic_dir(self.cfg) / "dashboard" / "audit.jsonl"
        return [json.loads(x) for x in p.read_text().splitlines()] if p.exists() else []

    def snapshot(self, esc_id):
        """Everything a refused tap must leave alone."""
        campaign = ESC.read(self.cfg, esc_id)["campaign"]
        return (ESC._path(self.cfg, esc_id).read_bytes(),
                (S.campaign_dir(self.cfg, campaign) / "state.json").read_bytes(),
                NB._path(self.cfg).read_bytes())


@pytest.fixture
def phone(tmp_path, monkeypatch, stub):
    monkeypatch.setattr(A, "ALLOWED_TTL_S", 0.0)
    monkeypatch.setattr(A, "DENIED_TTL_S", 0.0)
    p = Phone(tmp_path, monkeypatch, stub)
    yield p
    p.served.close()


def followed(cfg):
    out = io.StringIO()
    EV.follow(cfg, "conductor", out=out, max_events=2, from_start=True, code_root=None,
              poll_s=0.01, quiet=False, types=["escalation_answered"])
    return {e["data"]["escalation_id"]: e
            for e in map(json.loads, out.getvalue().splitlines())}


def test_a_tap_records_what_the_cli_records_and_reports_back(phone):
    cfg = phone.cfg
    esc_id, twin = phone.escalate(CID), phone.escalate(TWIN)
    actions = phone.notify(esc_id)
    nw(cfg, phone.monkeypatch, "escalations", "answer", twin, "--choose", "2", "--yes")

    status, body = phone.tap(actions[1])
    assert (status, body) == (200, {"ok": True, "esc": esc_id, "option": 2})
    got, cli = ESC.read(cfg, esc_id), ESC.read(cfg, twin)
    origin = got["answer"].pop("origin")
    assert cli["answer"].pop("origin")["via"] == "cli"
    assert origin == {"via": "ntfy", "login": "me@example.com", "node": "phone",
                      "node_ip": PEER}
    assert got["answer"] == cli["answer"] and got["answer"]["text"] is None
    assert (got["status"], got["answered_by"]) == (cli["status"], cli["answered_by"]) \
        == ("answered", "human")

    def ledger(cid):
        return [(e["type"], e["by"]) for e in S.read_ledger(cfg, cid)]

    assert ledger(CID) == ledger(TWIN)
    assert sorted(S.read_state(cfg, CID)) == sorted(S.read_state(cfg, TWIN))
    events = followed(cfg)                              # the conductor's follower
    assert set(events) == {esc_id, twin}
    assert events[esc_id]["type"] == "escalation_answered"

    waits.until(phone.results)
    said, = phone.results()
    assert said["message"] == f"Recorded: {esc_id}, 2. abandon" and said["priority"] == 3
    assert said["click"].endswith(f"/#/q/{esc_id}") and "actions" not in said
    line, = [x for x in phone.audit() if x["action"] == "ntfy_answer"]
    assert (line["esc_id"], line["option"], line["node"], line["result"], line["status"]) == (
        esc_id, 2, "phone", "ok", 200)
    code = json.loads(actions[1]["body"])["code"]
    assert code not in json.dumps(phone.audit())

    for action in actions:                              # a double tap, and the other button
        status, body = phone.tap(action)
        assert status == 409 and "already" in body["error"]


def test_every_refusal_of_the_route_changes_nothing(phone):
    esc_id = phone.escalate(CID)
    action = phone.notify(esc_id)[0]
    good = json.loads(action["body"])
    origin = f"http://127.0.0.1:{phone.served.port}"
    local = Served(DS.make_server(phone.cfg, "127.0.0.1:0"))
    bad_bodies = [
        "", "not json", "[1]", "[" * 3000, json.dumps({**good, "text": "x"}),
        json.dumps({k: good[k] for k in ("esc", "option")}), json.dumps({**good, "esc": "x"}),
        json.dumps({**good, "esc": good["esc"] + "\n"}), json.dumps({**good, "esc": 1}),
        json.dumps({**good, "option": 0}), json.dumps({**good, "option": 4}),
        json.dumps({**good, "option": "1"}), json.dumps({**good, "option": True}),
        json.dumps({**good, "option": 1.0}), json.dumps({**good, "code": 1}),
        json.dumps({**good, "code": "c" * 129})]
    cases = [
        (404, {"port": local.port}),
        (405, {"method": "PUT"}),
        (403, {"headers": {"Origin": origin}}),
        (403, {"headers": {"Origin": "https://evil.example"}}),
        (403, {"headers": {"Host": "evil.example"}}),
        (415, {"headers": {"Content-Type": "text/plain"}}),
        (413, {"body": "x" * (DS.POST_MAX + 1)}),
        *[(400, {"body": b}) for b in bad_bodies],
        (403, {"body": json.dumps({**good, "code": "guess"})}),
        (403, {"body": json.dumps({**good, "code": "c" * 128})}),
        (403, {"body": json.dumps({**good, "option": 2})}),
        (403, {"body": json.dumps({**good, "esc": "ESC-9999"})})]
    before = phone.snapshot(esc_id)
    try:
        for want, how in cases:
            seen = len(phone.audit())
            status, _ = phone.tap(action, **how)
            assert status == want, how
            assert phone.snapshot(esc_id) == before, how
            line, = phone.audit()[seen:]
            assert line["status"] == want
            if "Host" not in str(how) and "evil" not in str(how):   # refused before the route
                assert line["action"] == "ntfy_answer", how
    finally:
        local.close()
    assert phone.results() == []                        # no unknown code reaches the phone
    assert phone.tap(action)[0] == 200                  # and none of it spent the code


@pytest.mark.parametrize("denied", [
    lambda ts: ts.whois["UserProfile"].update(LoginName="other@example.com"),
    lambda ts: ts.whois["Node"].update(Tags=["tag:server"]),
    lambda ts: setattr(ts, "fail", True)], ids=["login", "tagged", "whois"])
def test_a_denied_identity_is_refused_with_a_valid_code_which_stays_usable(phone, denied):
    esc_id = phone.escalate(CID)
    action = phone.notify(esc_id)[0]
    before = phone.snapshot(esc_id)
    good = json.loads(json.dumps(phone.ts.whois))
    denied(phone.ts)
    status, body = phone.tap(action)
    assert (status, body["reason"]) == (403, "identity")
    assert phone.snapshot(esc_id) == before and phone.results() == []
    phone.ts.whois, phone.ts.fail = good, False
    assert phone.tap(action)[0] == 200


def answered_elsewhere(phone, esc_id):
    nw(phone.cfg, phone.monkeypatch, "escalations", "answer", esc_id, "--choose", "1", "--yes")


def withdrawn(phone, esc_id):
    nw(phone.cfg, phone.monkeypatch, "escalations", "withdraw", esc_id, "--reason", "moot",
       "--yes")


def changed(phone, esc_id):
    path = ESC._path(phone.cfg, esc_id)
    path.write_text(json.dumps({**json.loads(path.read_text()), "question": "Other?"}))


def not_waiting(phone, esc_id):
    st = S.read_state(phone.cfg, CID)
    st.update(state="IMPLEMENTING", park=None, park_requested=None)
    S.write_state(phone.cfg, CID, st)


def expired(phone, esc_id):
    codes = json.loads(NB._path(phone.cfg).read_text())
    for entry in codes.values():
        entry["sent_at"] -= 86400
    NB._path(phone.cfg).write_text(json.dumps(codes))


@pytest.mark.parametrize("ended", [answered_elsewhere, withdrawn, changed, not_waiting, expired])
def test_a_stale_button_is_refused_and_the_phone_told_why(phone, ended):
    esc_id = phone.escalate(CID)
    action = phone.notify(esc_id)[0]
    ended(phone, esc_id)
    before = phone.snapshot(esc_id)
    status, body = phone.tap(action)
    assert status == 409 and body["error"] and body["reason"] == "not_recorded"
    assert phone.snapshot(esc_id) == before
    waits.until(phone.results)
    said, = phone.results()
    assert said["message"].startswith(f"Not recorded: {esc_id} ")
    line = phone.audit()[-1]
    assert (line["action"], line["status"], line["esc_id"]) == ("ntfy_answer", 409, esc_id)


def test_two_concurrent_taps_record_one_answer(phone):
    esc_id = phone.escalate(CID)
    actions = phone.notify(esc_id)
    got, start = [], threading.Barrier(2)

    def tap(action):
        start.wait(10)
        got.append(phone.tap(action)[0])

    threads = [threading.Thread(target=tap, args=(a,)) for a in actions]
    for t in threads:
        t.start()
    for t in threads:
        waits.join(t, 30)
    assert sorted(got) == [200, 409]
    assert [e["type"] for e in S.read_ledger(phone.cfg, CID)].count("human_decision") == 1


def test_a_failed_result_message_does_not_undo_the_answer(phone):
    esc_id = phone.escalate(CID)
    action = phone.notify(esc_id)[0]
    phone.stub.status = 500
    assert phone.tap(action)[0] == 200
    waits.until(phone.results)
    assert ESC.read(phone.cfg, esc_id)["status"] == "answered"


def test_a_failure_of_the_route_is_an_answer_and_audited(phone):
    esc_id = phone.escalate(CID)
    action = phone.notify(esc_id)[0]

    def broken(*a, **kw):
        raise OSError("disk")

    with phone.monkeypatch.context() as m:
        m.setattr(NB, "redeem", broken)
        status, body = phone.tap(action)
    assert (status, body["reason"]) == (500, "not_recorded")
    line = phone.audit()[-1]
    assert (line["action"], line["status"], line["detail"]) == ("ntfy_answer", 500, "OSError")
    assert ESC.read(phone.cfg, esc_id)["status"] == "open" and phone.results() == []
