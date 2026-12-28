"""SPEC-0848: phone notifications through the human's ntfy server: the watcher's `ntfy` channel
and `nw dashboard ntfy enroll | phone | test | remove | server-script` against a stub server on
loopback, with a fake `systemd-creds`. Nothing here touches the real user's systemd or
enrollment."""
import base64
import datetime as dt
import json
import os
import subprocess
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest
from click.testing import CliRunner

from fixtures import dashboard_data as F
from nightwright.agentic import cli_dashboard as CLI
from nightwright.agentic import escalations as ESC
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import auth as A
from nightwright.agentic.dashboard import lifecycle as LC
from nightwright.agentic.dashboard import ntfy as N
from nightwright.agentic.dashboard import ntfy_enroll as NE
from nightwright.agentic.dashboard import push_store as PS
from nightwright.agentic.dashboard import watch as W
from ntfy_support import SCRIPT
from push_support import cfg_for, escalate

pytestmark = pytest.mark.fast

ASK, HUMAN, RUN = (f"SPEC-010{i}-20261228-aaaa" for i in range(1, 4))
KEY = "tk_secretkeyvalue0123456789abcd"
KEY2 = "tk_anotherkeyvalue0123456789abc"
PASSWORD = "hunter2-not-a-key"
REAL_RUN = subprocess.run


class Stub:
    """An ntfy server: `keys` are the send-only keys it knows; records what is published."""

    def __init__(self):
        stub = self
        self.posts, self.probes, self.status = [], [], 200
        self.keys, self.open_post, self.open_read, self.key_reads = {KEY, KEY2}, False, False, False
        self.healthy = True

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def _key(self):
                got = self.headers.get("Authorization", "")
                return got.removeprefix("Bearer ") if got else None

            def do_GET(self):
                key = self._key()
                if self.path == "/v1/health":
                    return self._answer(200, b'{"healthy":%s}' % (b"true" if stub.healthy
                                                                  else b"false"))
                if key is None:
                    return self._answer(200 if stub.open_read else 403, b"{}")
                if key not in stub.keys:
                    return self._answer(401, b"{}")
                self._answer(200 if stub.key_reads else 403, b"{}")

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                key = self._key()
                if key is None:                      # the probe: nothing is delivered
                    stub.probes.append((self.path, self.headers.get("X-Priority"), body))
                    return self._answer(400 if stub.open_post else 403, b"{}")
                stub.posts.append((self.path, dict(self.headers), json.loads(body)))
                self._answer(stub.status if key in stub.keys else 401, b"{}")

            def _answer(self, status, body):
                self.send_response(status)
                if 300 <= status < 400:
                    self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, args=(0.01,), daemon=True).start()

    @property
    def messages(self):
        return [p[2] for p in self.posts]

    def close(self):
        self.httpd.shutdown()
        self.httpd.server_close()


@pytest.fixture
def stub(monkeypatch):
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:1")      # must not be used
    monkeypatch.delenv("no_proxy", raising=False)
    monkeypatch.delenv("NO_PROXY", raising=False)
    s = Stub()
    yield s
    s.close()


class Creds:
    """A fake `systemd-creds` bound to a `machine`, and `systemctl` / `loginctl` that know no
    unit. Any other command runs for real."""

    def __init__(self):
        self.calls, self.machine, self.works, self.tpm, self.broken = [], "this", True, True, None

    def seal(self, secret: str) -> bytes:
        return base64.b64encode(f"{self.machine}:{secret}".encode()[::-1])

    def run(self, argv, **kw):
        if argv[0] in ("systemctl", "loginctl"):
            self.calls.append((list(argv), kw))
            return subprocess.CompletedProcess(argv, 1, "", "")
        if argv[0] != "systemd-creds":
            return REAL_RUN(argv, **kw)
        self.calls.append((list(argv), kw))
        done = lambda rc, out=b"": subprocess.CompletedProcess(argv, rc, out, b"no luck")
        if "has-tpm2" in argv:
            return done(0 if self.tpm else 1)
        if not self.works:
            return done(1)
        data = kw["input"]
        if "encrypt" in argv:
            if data.decode() == self.broken:
                return done(1)
            return done(0, self.seal(data.decode()))
        machine, _, secret = base64.b64decode(data)[::-1].decode().partition(":")
        return done(0, secret.encode()) if machine == self.machine else done(1)

    def decrypts(self):
        return sum("decrypt" in argv for argv, _ in self.calls)


@pytest.fixture(autouse=True)
def creds(monkeypatch, tmp_path):
    fake = Creds()
    monkeypatch.setattr(subprocess, "run", fake.run)
    monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
    N._keys.clear()
    yield fake
    N._keys.clear()


def channel_on(cfg, url, key=KEY):
    root = N.root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    (root / "channel.json").write_text(json.dumps({"url": url, "topic": "nw-alerts",
                                                   "key_bound_to": "host+tpm2"}))
    (root / "key.cred").write_bytes(Creds().seal(key))


def server_json(cfg, *listeners):
    path = LC.read_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": LC.SCHEMA, "pid": 1, "url": "http://127.0.0.1:8791",
                                "listeners": list(listeners)}))


IP = "100.64.0.7"
TAILNET = {"name": "tailnet", "state": "listening", "url": f"http://{IP}:8791"}
BASE = TAILNET["url"]


def make(tmp_path, monkeypatch, seed=("ask", "human", "run")):
    cfg = cfg_for(tmp_path, push=False)                         # Web Push off
    now = dt.datetime.now().astimezone()
    if "ask" in seed:
        escalate(cfg, monkeypatch, ASK, now)
    if "human" in seed:
        F._campaign(cfg, HUMAN, "PARKED", now, park={"reason": "main_not_on_base"})
    if "run" in seed:
        F._campaign(cfg, RUN, "IMPLEMENTING", now)              # no lease: runner_dead
    return cfg


class Rig:
    def __init__(self, cfg, stub):
        self.stub, self.t0 = stub, dt.datetime.now().astimezone()
        self.now, self.lines = self.t0, []
        self.w = W.Watcher(cfg, log=self.lines.append, clock=lambda: self.now)

    def at(self, seconds):
        self.now = self.t0 + dt.timedelta(seconds=seconds)
        self.stub.posts.clear()
        self.w.run_pass()
        return self.stub.messages


def set_topic(cfg, esc_id, topic):
    path = ESC._path(cfg, esc_id)
    path.write_text(json.dumps({**json.loads(path.read_text()), "topic": topic}))


def item(key, stuck=False, text=None):
    return {"key": key, "stuck": stuck, "text": text or key}


# ---- the watcher --------------------------------------------------------------------------

def test_without_an_enrollment_nothing_is_sent_and_status_says_so(tmp_path, monkeypatch, stub):
    cfg = make(tmp_path, monkeypatch)
    rig = Rig(cfg, stub)
    assert rig.at(0) == [] and rig.at(200) == []
    assert N.status(cfg) == {"enrolled": False, "url": None, "topic": None, "key_bound_to": None,
                             "healthy": None, "last_ok": None, "last_error": None,
                             "problems": []}
    assert N.publish(cfg, {"message": "x"})["ok"] is False and stub.posts == []


def test_hold_grouping_priority_repeat_and_click_with_web_push_off(tmp_path, monkeypatch, stub):
    cfg = make(tmp_path, monkeypatch)
    channel_on(cfg, stub.url)
    server_json(cfg, {"name": "local", "state": "listening", "url": "http://127.0.0.1:8791"},
                TAILNET)
    rig = Rig(cfg, stub)
    esc_id = ESC.list_all(cfg, "open")[0]["id"]
    set_topic(cfg, esc_id, "security")      # SPEC-0855: no buttons, so it is grouped

    first, = rig.at(0)                                  # the escalation has no hold
    assert first == {"topic": "nw-alerts", "title": "nightwright: decision waiting",
                     "message": f"{esc_id} {ASK}: Ship it?", "priority": 4,
                     "click": f"{BASE}/#/q/{esc_id}"}
    path, headers, _ = stub.posts[0]
    assert path == "/" and headers["Authorization"] == f"Bearer {KEY}"
    assert rig.at(119) == []

    held, = rig.at(121)                                 # one message about all of them
    lines = held["message"].splitlines()
    assert lines == [f"{esc_id} {ASK}: Ship it?", f"{HUMAN}: parked (main_not_on_base)",
                     "runner_dead"]
    assert held["priority"] == 5 and held["click"] == f"{BASE}/"
    assert rig.at(122) == [] and rig.at(3720) == []
    again, = rig.at(3721)                               # all due again, one question among them
    assert again["click"] == f"{BASE}/#/q/{esc_id}" and len(again["message"].splitlines()) == 3


def test_stuck_alone_has_the_stuck_title_and_priority_5(tmp_path, monkeypatch, stub):
    cfg = make(tmp_path, monkeypatch, seed=("run",))
    channel_on(cfg, stub.url)
    rig = Rig(cfg, stub)
    assert rig.at(0) == []
    msg, = rig.at(121)
    assert (msg["title"], msg["message"], msg["priority"]) == (
        "nightwright: the queue is stuck", "runner_dead", 5)
    assert "click" not in msg                           # no tailnet listener


@pytest.mark.parametrize("status", [500, 403, 302])
def test_a_failed_send_is_not_marked_sent_and_is_retried(tmp_path, monkeypatch, stub, status):
    cfg = make(tmp_path, monkeypatch, seed=("ask",))
    channel_on(cfg, stub.url)
    rig = Rig(cfg, stub)
    stub.status = status
    assert len(rig.at(0)) == 1                          # a redirect is not followed
    assert json.loads((N.root(cfg) / "last.json").read_text()) == {
        "last_error": f"HTTP {status}"}
    stub.status = 200
    assert rig.at(59) == []
    assert len(rig.at(60)) == 1
    assert rig.at(120) == []
    last = json.loads((N.root(cfg) / "last.json").read_text())
    assert last["last_error"] is None and last["last_ok"]
    assert any(f"HTTP {status}" in line for line in rig.lines)
    assert not any(KEY in line for line in rig.lines)
    assert KEY not in (N.root(cfg) / "last.json").read_text()


def test_an_unreachable_server_is_an_error_and_is_retried(tmp_path, monkeypatch):
    cfg = make(tmp_path, monkeypatch, seed=("ask",))
    channel_on(cfg, "http://127.0.0.1:1")
    out = N.publish(cfg, {"message": "x"})
    assert out == {"ok": False, "status": None, "error": "URLError"}
    stub = Stub()
    try:
        rig = Rig(cfg, stub)
        rig.at(0)                                       # not marked sent
        channel_on(cfg, stub.url)
        assert rig.at(59) == [] and len(rig.at(60)) == 1
    finally:
        stub.close()


def test_a_key_that_cannot_be_decrypted_sends_nothing(tmp_path, monkeypatch, stub, creds):
    cfg = make(tmp_path, monkeypatch, seed=("ask",))
    channel_on(cfg, stub.url)                           # a copy from another computer
    creds.machine = "another"
    rig = Rig(cfg, stub)
    assert rig.at(0) == [] and stub.posts == []
    assert any("cannot be decrypted" in line for line in rig.lines)
    said, = N.status(cfg)["problems"]
    assert "cannot be decrypted on this computer" in said and "enroll again" in said
    assert "nw dashboard ntfy enroll" in said
    (N.root(cfg) / "key.cred").unlink()
    N._keys.clear()
    assert "cannot be decrypted" in N.publish(cfg, {"message": "x"})["error"]


def test_the_key_is_decrypted_once_and_again_when_the_file_changes(tmp_path, stub, creds):
    cfg = cfg_for(tmp_path)
    channel_on(cfg, stub.url)
    for _ in range(3):
        assert N.publish(cfg, {"message": "x"})["ok"]
    assert creds.decrypts() == 1
    (N.root(cfg) / "key.cred").write_bytes(creds.seal(KEY2 + "x"))
    stub.keys.add(KEY2 + "x")
    assert N.publish(cfg, {"message": "x"})["ok"] and creds.decrypts() == 2
    assert stub.posts[-1][1]["Authorization"] == f"Bearer {KEY2}x"


@pytest.mark.parametrize("rec", [{}, {"url": "http://x"}, {"url": "", "topic": "t"}])
def test_an_unusable_channel_record_is_off(tmp_path, rec):
    cfg = cfg_for(tmp_path)
    N.root(cfg).mkdir(parents=True)
    (N.root(cfg) / "channel.json").write_text(json.dumps(rec))
    assert N.channel(cfg) is None


def test_the_question_line_is_its_first_line_cut_at_200():
    rec = {"id": "ESC-0001", "campaign": "C", "question": "  é" + "x" * 300 + "\nsecond"}
    line = W._question_line(rec)
    assert len(line) == 200 and line.startswith("ESC-0001 C: éx") and "second" not in line
    assert W._question_line({"id": "ESC-0002"}) == "ESC-0002 -: "


def test_click_and_message_cap():
    q1, q2 = item("esc:ESC-0001"), item("esc:ESC-0002")
    park = item("park:SPEC-1-aaaa:3")
    stuck_park, runner = item("stuck:park:SPEC-2", True), item("stuck:runner_dead", True)
    assert N.click_url("u", [q1, q2, park], [q2]) == "u/#/q/ESC-0002"     # the one due question
    assert N.click_url("u", [q1, q2], [q1, q2]) == "u/"
    assert N.click_url("u", [q1], []) == "u/#/q/ESC-0001"
    assert N.click_url("u", [park], [park]) == "u/#/c/SPEC-1-aaaa"
    assert N.click_url("u", [stuck_park], [stuck_park]) == "u/#/c/SPEC-2"
    assert N.click_url("u", [runner], [runner]) == "u/"
    assert N.click_url("u", [park, runner], [park]) == "u/"
    many = [item("stuck:x", True, "s")] + [item(f"esc:{n}", text=f"l{n}") for n in range(12)]
    lines = N.message("t", many, many, None)["message"].splitlines()
    assert lines == [f"l{n}" for n in range(10)] + ["and 3 more"]        # decisions first
    ten = many[1:11]
    assert N.message("t", ten, ten, None)["message"].splitlines() == [f"l{n}" for n in range(10)]


@pytest.mark.parametrize("listeners", [
    [], [{"name": "local", "state": "listening", "url": "http://127.0.0.1:8791"}],
    [{**TAILNET, "state": "waiting"}]])
def test_no_click_without_a_listening_tailnet_listener(tmp_path, listeners):
    cfg = cfg_for(tmp_path)
    assert N.click_base(cfg) is None                    # no server.json
    server_json(cfg, *listeners)
    assert N.click_base(cfg) is None


# ---- enroll, phone, remove, test, status ----------------------------------------------------

def nw(cfg, *args, input=None):
    return CliRunner().invoke(CLI.dashboard_group, list(args), obj=cfg, input=input)


class Box:
    def __init__(self, tmp_path, monkeypatch, stub, creds):
        self.tmp, self.stub, self.creds = tmp_path, stub, creds
        self.cfg = cfg_for(tmp_path)
        self.said = []
        real = A.is_tailnet_ip                  # the injected address check: the stub is local
        monkeypatch.setattr(A, "is_tailnet_ip",
                            lambda ip: str(ip) == "127.0.0.1" or real(ip))
        monkeypatch.setattr(CLI, "_is_tty", lambda: True)

    @property
    def root(self):
        return N.root(self.cfg)

    def nw(self, *args, input=None):
        r = nw(self.cfg, *args, input=input)
        self.said.append(r.output)
        return r

    def enroll(self, *args, url=None, input=f"{KEY}\n"):
        return self.nw("ntfy", "enroll", url or self.stub.url, *args, input=input)

    def snapshot(self):
        return {p.name: p.read_bytes() for p in self.root.iterdir()} if self.root.exists() else None

    def assert_no_secret(self, *secrets):
        """Not in output, argv, a child's environment or any file."""
        for secret in secrets:
            assert not any(secret in out for out in self.said)
            for argv, kw in self.creds.calls:
                assert secret not in " ".join(argv)
                assert not any(secret in v for v in (kw.get("env") or os.environ).values())
            for p in self.tmp.rglob("*"):
                if p.is_file():
                    assert secret.encode() not in p.read_bytes(), p


@pytest.fixture
def box(tmp_path, monkeypatch, stub, creds):
    return Box(tmp_path, monkeypatch, stub, creds)


def test_enroll_stores_the_encrypted_key_and_prints_the_phone_steps(box):
    server_json(box.cfg, TAILNET)
    r = box.enroll()
    assert r.exit_code == 0, r.output
    record = json.loads((box.root / "channel.json").read_text())
    assert record["url"] == box.stub.url and record["topic"] == "nw-alerts"
    assert record["key_bound_to"] == "host+tpm2" and record["created"]
    assert (box.root / "key.cred").read_bytes() == box.creds.seal(KEY)
    assert sorted(box.snapshot()) == ["channel.json", "key.cred"]
    assert box.root.stat().st_mode & 0o777 == 0o700
    for p in box.root.iterdir():
        assert p.stat().st_mode & 0o777 == 0o600, p
    # one test message with the key; the anonymous probe delivers nothing
    msg, = box.stub.messages
    assert (msg["topic"], msg["title"], msg["priority"], msg["click"]) == (
        "nw-alerts", "nightwright: test", 4, f"{BASE}/")
    assert box.stub.probes == [("/nw-alerts", "9", b"")]
    for said in ("encrypted (host+tpm2)", box.stub.url, "Subscribe to topic nw-alerts",
                 "WebSockets", "battery", "nw dashboard ntfy test", "phone-notifications.md"):
        assert said in r.output
    encrypt, = [argv for argv, kw in box.creds.calls
                if "encrypt" in argv and kw["input"] == KEY.encode()]
    assert encrypt == ["systemd-creds", "--user", "--name=nw-ntfy-key", "--with-key=host+tpm2",
                       "encrypt", "-", "-"]
    box.assert_no_secret(KEY)


def test_without_a_tpm_the_key_is_bound_to_the_host_and_a_topic_can_be_named(box):
    box.creds.tpm = False
    r = box.enroll("--topic", "other_topic")
    assert r.exit_code == 0, r.output
    record = json.loads((box.root / "channel.json").read_text())
    assert (record["key_bound_to"], record["topic"]) == ("host", "other_topic")
    assert box.stub.messages[0]["topic"] == "other_topic"
    assert any("--with-key=host" in argv for argv, _ in box.creds.calls)
    assert "click" not in box.stub.messages[0]


@pytest.mark.parametrize("url", [
    "http://ntfy.example.com:2586", "http://localhost:2586", "https://100.64.0.1:2586",
    "http://8.8.8.8:2586", "http://192.168.1.4:2586", "http://100.128.0.1:2586",
    "http://100.64.0.1", "http://100.64.0.1:0", "http://100.64.0.1:70000",
    "http://100.64.0.1:2586/nw-alerts", "http://u:p@100.64.0.1:2586",
    "http://100.64.0.1:2586?x=1", "100.64.0.1:2586", "http://[::1", ""])
def test_an_address_outside_the_tailnet_is_refused(box, url):
    r = nw(box.cfg, "ntfy", "enroll", url, input=f"{KEY}\n")
    assert r.exit_code == 2 and "http://<tailnet IP>:<port>" in r.output
    assert box.snapshot() is None and box.creds.calls == [] and box.stub.probes == []


@pytest.mark.parametrize("url,want", [
    ("http://100.64.0.1:2586/", "http://100.64.0.1:2586"),
    ("http://[fd7a:115c:a1e0::7]:2586", "http://[fd7a:115c:a1e0::7]:2586")])
def test_a_tailnet_address_is_taken(url, want):
    assert NE.parse_url(url) == want


@pytest.mark.parametrize("breaks", ["topic", "empty-topic", "creds"])
def test_a_bad_topic_or_no_systemd_creds_exits_2(box, breaks):
    if breaks == "creds":
        box.creds.works = False
        r = box.enroll()
        assert "systemd-creds" in r.output and "unencrypted" in r.output
    else:
        r = box.enroll("--topic", "a/b" if breaks == "topic" else "")
        assert "not a topic name" in r.output
    assert r.exit_code == 2 and box.snapshot() is None
    assert box.stub.probes == [] and box.stub.posts == []


@pytest.mark.parametrize("breaks,typed,says", [
    ("unhealthy", KEY, "does not answer"),
    ("open_post", KEY, "open to anyone on the tailnet"),
    ("open_read", KEY, "open to anyone on the tailnet"),
    ("tty", KEY, "only asked for on a terminal"),
    (None, PASSWORD, "this is not a key; do not enter a password here"),
    (None, "tk_short", "this is not a key"),
    ("key_reads", KEY, "this key can read the topic"),
    (None, "tk_unknownkey0123456789abcdefgh", "does not know this key"),
    (403, KEY, "may not send to topic nw-alerts"),
    (429, KEY, "too many attempts"),
    (500, KEY, "see the ntfy log")],
    ids=["unhealthy", "open-post", "open-read", "no-tty", "password", "short", "can-read",
         "unknown-key", "403", "429", "500"])    # no key in PYTEST_CURRENT_TEST
def test_a_failed_check_exits_1_and_changes_nothing(box, monkeypatch, breaks, typed, says):
    if breaks == "unhealthy":
        box.stub.healthy = False
    elif breaks in ("open_post", "open_read", "key_reads"):
        setattr(box.stub, breaks, True)
    elif breaks == "tty":
        monkeypatch.setattr(CLI, "_is_tty", lambda: False)
    elif breaks:
        box.stub.status = breaks
    r = box.enroll(input=f"{typed}\n")
    assert r.exit_code == 1 and says in r.output, r.output
    assert box.snapshot() is None
    if typed in (PASSWORD, "tk_short") or breaks == "key_reads":
        assert box.stub.posts == []
    box.assert_no_secret(typed)


def test_no_key_typed_changes_nothing(box):
    assert box.enroll(input="").exit_code == 1 and box.snapshot() is None


def test_a_second_enrollment_asks_and_replaces(box):
    assert box.enroll().exit_code == 0
    (box.root / "last.json").write_text('{"last_error": "HTTP 401"}')
    before = box.snapshot()
    for answer in ("n\n", "\n"):
        r = box.enroll(input=answer)
        assert r.exit_code == 0 and "Replace it?" in r.output and "nothing changed" in r.output
        assert box.snapshot() == before
    r = box.enroll(input=f"y\n{KEY2}\n")
    assert r.exit_code == 0, r.output
    assert (box.root / "key.cred").read_bytes() == box.creds.seal(KEY2)
    assert not (box.root / "last.json").exists()         # it was about the old key
    box.assert_no_secret(KEY, KEY2)


@pytest.mark.parametrize("step", ["encrypt", "compare", "channel"])
@pytest.mark.parametrize("enrolled", [True, False])
def test_a_failed_store_leaves_the_enrollment_as_it_was(box, monkeypatch, step, enrolled):
    if enrolled:
        assert box.enroll().exit_code == 0
    before = box.snapshot()
    if step == "encrypt":
        box.creds.broken = KEY2
    elif step == "compare":
        real = N.unseal
        monkeypatch.setattr(N, "unseal", lambda b: real(b).replace(KEY2, "tk_changed"))
    else:
        def full(path, doc):
            raise OSError("disk full")
        monkeypatch.setattr(PS, "write_json", full)
    r = box.enroll(input=f"{'y' + chr(10) if enrolled else ''}{KEY2}\n")
    assert r.exit_code == 1, r.output
    assert box.snapshot() == before or (before is None and box.snapshot() == {})
    box.assert_no_secret(KEY2)


def test_phone_prints_the_address_and_topic_and_no_password(box):
    r = box.nw("ntfy", "phone")
    assert r.exit_code == 1 and "not enrolled" in r.output
    channel_on(box.cfg, box.stub.url)
    r = box.nw("ntfy", "phone")
    assert r.exit_code == 0, r.output
    for said in ("Connect Tailscale", "Install the ntfy app", box.stub.url, "topic nw-alerts",
                 "use another server", "WebSockets", "notifications", "nw dashboard ntfy test"):
        assert said in r.output
    assert "tk_" not in r.output and box.creds.calls == [] and box.stub.probes == []


def test_the_test_command(box):
    r = box.nw("ntfy", "test")
    assert r.exit_code == 1 and "not enrolled" in r.output and box.stub.posts == []
    channel_on(box.cfg, box.stub.url)
    server_json(box.cfg, TAILNET)
    r = box.nw("ntfy", "test")
    assert r.exit_code == 0 and r.output == "HTTP 200\n"
    msg, = box.stub.messages
    assert (msg["title"], msg["priority"], msg["click"]) == ("nightwright: test", 4, f"{BASE}/")
    box.stub.status = 403
    r = box.nw("ntfy", "test")
    assert r.exit_code == 1 and r.output.startswith("HTTP 403\n")
    box.assert_no_secret(KEY)


def test_status_shows_the_channel(box):
    r = box.nw("status")
    assert "ntfy     not enrolled" in r.output
    assert box.enroll().exit_code == 0
    assert box.nw("ntfy", "test").exit_code == 0
    r = box.nw("status")
    assert r.exit_code == 0, r.output
    for said in (box.stub.url, "topic nw-alerts", "key bound to host+tpm2", "healthy yes",
                 "last sent 2"):
        assert said in r.output
    got = json.loads(box.nw("status", "--json").stdout)
    assert got["ok"] is True
    assert {k: got["ntfy"][k] for k in ("enrolled", "url", "topic", "key_bound_to", "healthy",
                                         "last_error")} == {
        "enrolled": True, "url": box.stub.url, "topic": "nw-alerts",
        "key_bound_to": "host+tpm2", "healthy": True, "last_error": None}
    assert got["ntfy"]["last_ok"]
    box.assert_no_secret(KEY)


@pytest.mark.parametrize("breaks,problem", [
    ("down", "unreachable"), ("unknown_key", "key_refused"), ("last_403", "key_refused"),
    ("open_post", "open"), ("open_read", "open"), ("copied", "key_locked")])
def test_status_reports_each_problem_with_its_fix(box, breaks, problem):
    assert box.enroll().exit_code == 0
    if breaks == "down":
        box.stub.healthy = False
    elif breaks == "unknown_key":
        box.stub.keys = set()
    elif breaks == "last_403":
        box.stub.status = 403
        assert box.nw("ntfy", "test").exit_code == 1
    elif breaks == "copied":
        box.creds.machine = "another"
        N._keys.clear()                                   # that computer's dashboard
    else:
        setattr(box.stub, breaks, True)
    sent = len(box.stub.posts)
    r = box.nw("status")
    what, fix = N.PROBLEMS[problem]
    assert r.exit_code == 1 and f"ntfy ({box.stub.url}): {what}; {fix}" in r.output, r.output
    assert r.output.count("problem: ntfy") == 1 and len(box.stub.posts) == sent
    doc = json.loads(box.nw("status", "--json").stdout)
    assert doc["ok"] is False
    box.assert_no_secret(KEY)


def test_remove(box):
    r = box.nw("ntfy", "remove")
    assert r.exit_code == 0 and "nothing to remove" in r.output
    assert box.enroll().exit_code == 0
    r = box.nw("ntfy", "remove", input="n\n")
    assert str(box.root) in r.output and "nothing changed" in r.output and box.root.exists()
    r = box.nw("ntfy", "remove", input="y\n")
    assert r.exit_code == 0 and not box.root.exists() and N.channel(box.cfg) is None
    assert "sudo ntfy token remove nw" in r.output
    channel_on(box.cfg, box.stub.url)
    r = box.nw("ntfy", "remove", "--yes")
    assert r.exit_code == 0 and not box.root.exists() and "Proceed?" not in r.output


def test_server_script_prints_the_script_and_does_nothing_else(box):
    r = box.nw("ntfy", "server-script")
    assert r.exit_code == 0 and r.output == SCRIPT.read_text()
    assert box.creds.calls == [] and box.stub.probes == [] and box.snapshot() is None


def test_healthy_reads_the_server(stub):
    assert N.healthy(stub.url) is True and N.healthy(stub.url + "/") is True
    assert N.healthy("http://127.0.0.1:1") is False
    stub.healthy = False
    assert N.healthy(stub.url) is False


def test_a_long_message_is_cut_to_what_ntfy_takes():
    many = [item(f"stuck:{n}", True, "漢" * 200) for n in range(10)]
    text = N.message("t", many, many, None)["message"]
    assert 3990 < len(text.encode()) <= N.MESSAGE_MAX_BYTES and text.startswith("漢" * 200)


@pytest.mark.parametrize("post,read", [(429, 403), (403, 404)])
def test_an_unexpected_answer_without_a_login_is_not_called_open(box, monkeypatch, post, read):
    monkeypatch.setattr(N, "anonymous", lambda url, topic: (post, read))
    r = box.enroll()
    assert r.exit_code == 1 and "unexpected answer" in r.output and "open to" not in r.output
    assert box.snapshot() is None


@pytest.mark.parametrize("what,says", [("anonymous", "stopped answering (OSError)"),
                                       ("request", "could not check the key (OSError)")])
def test_a_server_that_stops_answering_changes_nothing(box, monkeypatch, what, says):
    real = N.request

    def gone(*a, **kw):
        if what == "anonymous" or kw.get("key"):
            raise OSError(f"reset {kw.get('key')}")
        return real(*a, **kw)
    monkeypatch.setattr(N, what, gone)
    r = box.enroll()
    assert r.exit_code == 1 and says in r.output, r.output
    assert box.snapshot() is None
    box.assert_no_secret(KEY)


def test_probes_that_get_no_answer_report_nothing_of_their_own(box, monkeypatch):
    def gone(*a, **kw):
        raise OSError("reset")
    channel_on(box.cfg, box.stub.url)
    monkeypatch.setattr(N, "request", gone)          # health has its own way in
    assert N.status(box.cfg)["problems"] == []


@pytest.mark.parametrize("error", [FileNotFoundError(), subprocess.TimeoutExpired("x", 1)])
def test_a_missing_or_stuck_systemd_creds_locks_the_key(monkeypatch, error):
    def fail(*a, **kw):
        raise error
    monkeypatch.setattr(subprocess, "run", fail)
    with pytest.raises(N.KeyLocked, match=type(error).__name__):
        N.unseal(b"x")
    with pytest.raises(NE.Refused, match="systemd-creds"):
        NE.creds_bound_to()


def test_a_dummy_value_that_comes_back_changed_is_refused(monkeypatch):
    monkeypatch.setattr(N, "unseal", lambda blob: "other")
    with pytest.raises(NE.Refused, match="came back changed"):
        NE.creds_bound_to()
