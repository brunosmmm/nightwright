"""SPEC-0848: phone notifications through an own ntfy server: the watcher's `ntfy` channel
against a stub server on loopback, and `nw dashboard ntfy setup | test | remove` with a fake
command runner, download and tailnet. Nothing here touches the real user's systemd."""
import datetime as dt
import hashlib
import io
import json
import platform
import subprocess
import tarfile
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from click.testing import CliRunner

from fixtures import dashboard_data as F
from nightwright.agentic import escalations as ESC
from nightwright.agentic import store as S
from nightwright.agentic.cli_dashboard import dashboard_group
from nightwright.agentic.dashboard import auth as A
from nightwright.agentic.dashboard import lifecycle as LC
from nightwright.agentic.dashboard import ntfy as N
from nightwright.agentic.dashboard import ntfy_setup as NS
from nightwright.agentic.dashboard import watch as W
from push_support import cfg_for, escalate

pytestmark = pytest.mark.fast

ASK, HUMAN, RUN = (f"SPEC-010{i}-20261228-aaaa" for i in range(1, 4))
TOKEN = "tk_secrettokenvalue0123456789abc"
PASSWORD = "s3cret-phone-pw"
IP = "100.64.0.7"


class Stub:
    """An ntfy server that records what is published."""

    def __init__(self):
        stub = self
        self.posts, self.status = [], 200

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                self._answer(200, b'{"healthy":true}')

            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                stub.posts.append((self.path, dict(self.headers), json.loads(body)))
                self._answer(stub.status, b"{}")

            def _answer(self, status, body):
                self.send_response(status)
                if 300 <= status < 400:
                    self.send_header("Location", "/elsewhere")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.httpd.server_address[1]}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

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


def channel_on(cfg, url, tok=TOKEN):
    root = N.root(cfg)
    root.mkdir(parents=True, exist_ok=True)
    (root / "channel.json").write_text(json.dumps({"url": url, "topic": "nightwright",
                                                   "unit": "nw-ntfy"}))
    (root / "publisher.token").write_text(tok + "\n")


def server_json(cfg, *listeners):
    path = LC.read_path(cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": LC.SCHEMA, "pid": 1, "url": "http://127.0.0.1:8791",
                                "listeners": list(listeners)}))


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


def item(key, stuck=False, text=None):
    return {"key": key, "stuck": stuck, "text": text or key}


# ---- the watcher --------------------------------------------------------------------------

def test_without_a_channel_nothing_is_sent_and_status_says_so(tmp_path, monkeypatch, stub):
    cfg = make(tmp_path, monkeypatch)
    rig = Rig(cfg, stub)
    assert rig.at(0) == [] and rig.at(200) == []
    assert N.status(cfg) == {"set_up": False, "url": None, "topic": None, "unit": None,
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

    first, = rig.at(0)                                  # the escalation has no hold
    assert first == {"topic": "nightwright", "title": "nightwright: decision waiting",
                     "message": f"{esc_id} {ASK}: Ship it?", "priority": 4,
                     "click": f"{BASE}/#/q/{esc_id}"}
    path, headers, _ = stub.posts[0]
    assert path == "/" and headers["Authorization"] == f"Bearer {TOKEN}"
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
    assert not any(TOKEN in line for line in rig.lines)


def test_a_server_that_is_down_and_a_missing_token_are_errors(tmp_path):
    cfg = cfg_for(tmp_path)
    channel_on(cfg, "http://127.0.0.1:1")
    out = N.publish(cfg, {"message": "x"})
    assert out == {"ok": False, "status": None, "error": "URLError"}
    (N.root(cfg) / "publisher.token").unlink()
    assert "no publisher token" in N.publish(cfg, {"message": "x"})["error"]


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


# ---- setup, remove, test, status ----------------------------------------------------------

def archive(members) -> bytes:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        for name, data in members.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tf.addfile(info, io.BytesIO(data))
    return buf.getvalue()


RELEASE = archive({f"ntfy_{NS.VERSION}_linux_amd64/ntfy": b"#!fake ntfy",
                   f"ntfy_{NS.VERSION}_linux_amd64/README.md": b"readme"})


class Box:
    """A fake computer: systemctl, the installed `ntfy` program's commands, the download."""

    def __init__(self, tmp_path, monkeypatch):
        self.cfg = cfg_for(tmp_path)
        self.tmp = tmp_path
        self.calls, self.envs = [], []
        self.users, self.access, self.tokens = {}, {}, []
        self.active, self.fail, self.payload = False, None, RELEASE
        self.tailnet, self.linger, self.healthy = f"{IP}\n", True, True
        monkeypatch.setenv("XDG_CONFIG_HOME", str(tmp_path / "xdg"))
        monkeypatch.setenv("NTFY_AUTH_FILE", "/etc/ntfy/user.db")
        monkeypatch.setattr(platform, "system", lambda: "Linux")
        monkeypatch.setattr(platform, "machine", lambda: "x86_64")
        monkeypatch.setattr(subprocess, "run", self.run)
        monkeypatch.setattr(A, "run_tailscale", lambda args: self.tailnet)
        monkeypatch.setattr(NS, "ARCHES",
                            {"x86_64": ("amd64", hashlib.sha256(RELEASE).hexdigest())})
        monkeypatch.setattr(NS, "_fetch", lambda url, dest: Path(dest).write_bytes(self.payload))
        monkeypatch.setattr(NS, "HEALTH_WAIT_S", 0)
        monkeypatch.setattr(N, "healthy", lambda url: self.healthy)
        monkeypatch.setattr(LC, "linger_enabled", lambda *a, **kw: self.linger)

    @property
    def root(self):
        return N.root(self.cfg)

    @property
    def unit(self):
        return self.tmp / "xdg/systemd/user/nw-ntfy.service"

    def run(self, argv, **kw):
        self.calls.append(list(argv))
        done = lambda out="", rc=0: subprocess.CompletedProcess(argv, rc, out, "")
        if self.fail and self.fail in " ".join(argv):
            if argv[0] == "systemctl":
                return done("boom", 1)
            return done(f"boom {TOKEN} {kw['env'].get('NTFY_PASSWORD', '')}", 1)
        if argv[0] == "systemctl":
            if argv[2] == "show":
                if argv[3] != "nw-ntfy.service":
                    return done("ActiveState=inactive\nLoadState=not-found\n")
                return done(f"ActiveState={'active' if self.active else 'inactive'}\n"
                            "LoadState=loaded\n")
            if argv[2] in ("enable", "restart"):
                self.active = True
                (self.root / "auth.db").write_bytes(b"")
            return done()
        assert argv[0] == str(self.root / "bin/ntfy"), argv
        assert argv[2:4] == ["--config", str(self.root / "server.yml")]
        env = kw["env"]
        self.envs.append(env)
        assert "NTFY_AUTH_FILE" not in env
        cmd, args = argv[1], argv[4:]
        if cmd == "user" and args[0] == "list":
            return done("".join(f"user {u} (role: user, tier: none)\n" for u in self.users))
        if cmd == "user" and args[0] == "add":
            name = args[-1]
            if name in self.users:
                return done("exists", 0 if "--ignore-exists" in args else 1)
            self.users[name] = env["NTFY_PASSWORD"]
        elif cmd == "user":
            self.users[args[-1]] = env["NTFY_PASSWORD"]
        elif cmd == "access":
            self.access[args[0]] = (args[1], args[2])
        elif args[0] == "list":
            return done("".join(f"- {t}, never expires\n" for t in self.tokens))
        else:
            self.tokens.append(TOKEN if not self.tokens else f"{TOKEN}{len(self.tokens)}")
            return done(f"token {self.tokens[-1]} created for user nw, never expires\n")
        return done()

    def nw(self, *args, input=None):
        return CliRunner().invoke(dashboard_group, list(args), obj=self.cfg, input=input)

    def setup(self, *args, input=f"y\n{PASSWORD}\n{PASSWORD}\n"):
        return self.nw("ntfy", "setup", *args, input=input)

    def files(self):
        return {p for p in self.tmp.rglob("*") if p.is_file()} if self.tmp.exists() else set()


@pytest.fixture
def box(tmp_path, monkeypatch):
    return Box(tmp_path, monkeypatch)


def test_setup_installs_the_server_users_and_channel(box):
    server_json(box.cfg, TAILNET)
    r = box.setup()
    assert r.exit_code == 0, r.output
    for said in (NS.VERSION, "releases/download", "SHA-256", "nw-ntfy.service", f"{IP}:8793",
                 f"server   http://{IP}:8793", "topic    nightwright", "user     phone",
                 "nw dashboard ntfy test", "battery optimization", "always-on VPN"):
        assert said in r.output
    assert "enable-linger" not in r.output
    assert "dashboard service is not running" in r.output      # server.json's pid is not live

    yml = (box.root / "server.yml").read_text()
    conf = dict(line.split(": ", 1) for line in yml.splitlines() if not line.startswith("#"))
    assert json.loads(conf["listen-http"]) == f"{IP}:8793"
    assert json.loads(conf["base-url"]) == f"http://{IP}:8793"
    assert conf["auth-default-access"] == "deny-all" and conf["enable-signup"] == "false"
    assert conf["web-root"] == "disable"
    assert set(conf) == {"listen-http", "base-url", "auth-file", "cache-file",
                         "auth-default-access", "enable-signup", "web-root"}
    unit = box.unit.read_text()
    assert f"ExecStart={box.root}/bin/ntfy serve --config {box.root}/server.yml" in unit
    for line in ("Restart=always", "RestartSec=10", "StartLimitIntervalSec=0",
                 "WantedBy=default.target"):
        assert line in unit.splitlines()
    assert ["systemctl", "--user", "enable", "--now", "nw-ntfy.service"] in box.calls
    assert ["systemctl", "--user", "restart", "nw-ntfy.service"] not in box.calls

    assert box.access == {"nw": ("nightwright", "write-only"),
                          "phone": ("nightwright", "read-only")}
    assert box.users["phone"] == PASSWORD and len(box.users["nw"]) >= 32
    assert (box.root / "publisher.token").read_text() == TOKEN + "\n"
    record = json.loads((box.root / "channel.json").read_text())
    assert record["url"] == f"http://{IP}:8793" and record["topic"] == "nightwright"
    assert record["version"] == NS.VERSION and record["unit"] == "nw-ntfy" and record["created"]
    assert (box.root / "bin/ntfy").read_bytes() == b"#!fake ntfy"
    assert sorted(p.name for p in (box.root / "bin").iterdir()) == ["ntfy"]
    mode = lambda p: p.stat().st_mode & 0o777
    assert mode(box.root) == 0o700 and mode(box.root / "bin/ntfy") == 0o755
    for name in ("server.yml", "publisher.token", "channel.json"):
        assert mode(box.root / name) == 0o600, name

    # no secret in output, argv or any file but the token's own
    argv = " ".join(" ".join(c) for c in box.calls)
    for secret in (PASSWORD, TOKEN, box.users["nw"]):
        assert secret not in r.output and secret not in argv
        for p in box.files() - {box.root / "publisher.token"}:
            assert secret.encode() not in p.read_bytes(), p


def test_a_rerun_keeps_the_password_and_token_and_restarts(box):
    assert box.setup().exit_code == 0
    nw_pw, box.calls = box.users["nw"], []
    r = box.setup("--yes", input="")                    # no password is asked for
    assert r.exit_code == 0, r.output
    assert box.users == {"nw": nw_pw, "phone": PASSWORD} and box.tokens == [TOKEN]
    assert ["systemctl", "--user", "restart", "nw-ntfy.service"] in box.calls
    r = box.setup("--yes", "--new-phone-password", input="another-pw\nanother-pw\n")
    assert r.exit_code == 0, r.output
    assert box.users["phone"] == "another-pw" and "another-pw" not in r.output
    box.tokens = ["tk_other"]                           # the stored one no longer works
    assert box.setup("--yes", input="").exit_code == 0
    assert (box.root / "publisher.token").read_text().strip() == box.tokens[-1] != TOKEN


@pytest.mark.parametrize("args,input", [(("--dry-run",), ""), ((), "n\n"), ((), "\n")])
def test_declined_or_dry_run_changes_nothing(box, args, input):
    before = box.files()
    r = box.setup(*args, input=input)
    assert r.exit_code == 0 and "This installs" in r.output
    assert box.files() == before and not box.root.exists()
    assert box.calls == [["systemctl", "--user", "show-environment"]]


def test_no_answer_and_a_short_password_abort(box):
    assert box.setup(input="").exit_code == 1
    r = box.setup(input="y\nshort\n")                   # asked again, then input closes
    assert r.exit_code == 1 and "Error:" in r.output
    assert not box.root.exists() and not box.unit.exists()


def test_a_seven_character_password_is_refused_and_eight_taken(box):
    r = box.setup(input="y\n1234567\n12345678\n12345678\n")
    assert r.exit_code == 0, r.output
    assert box.users["phone"] == "12345678"


@pytest.mark.parametrize("breaks,says", [
    ("tailnet", "tailscale up"), ("ipv6", "tailscale up"), ("os", "Linux"),
    ("machine", "x86_64"), ("systemd", "systemd user manager")])
def test_preflight_refusals_exit_2_and_change_nothing(box, monkeypatch, breaks, says):
    if breaks == "tailnet":
        box.tailnet = ""
    elif breaks == "ipv6":
        box.tailnet = "fd7a:115c:a1e0::7\n"
    elif breaks == "os":
        monkeypatch.setattr(platform, "system", lambda: "Darwin")
    elif breaks == "machine":
        monkeypatch.setattr(platform, "machine", lambda: "riscv64")
    else:
        box.fail = "show-environment"
    r = box.setup("--yes")
    assert r.exit_code == 2 and says in r.output
    assert not box.root.exists() and not box.unit.exists()


def test_checksum_mismatch_installs_nothing(box):
    box.payload = RELEASE + b"x"
    r = box.setup()
    assert r.exit_code == 1 and "download ntfy: checksum mismatch" in r.output
    assert not (box.root / "bin/ntfy").exists() and list((box.root / "bin").iterdir()) == []
    assert N.channel(box.cfg) is None and not box.unit.exists()


@pytest.mark.parametrize("payload", [
    archive({"other": b"x"}), b"not an archive"])
def test_an_archive_without_the_program_installs_nothing(box, monkeypatch, payload):
    box.payload = payload
    monkeypatch.setattr(NS, "ARCHES",
                        {"x86_64": ("amd64", hashlib.sha256(payload).hexdigest())})
    r = box.setup()
    assert r.exit_code == 1 and "download ntfy" in r.output
    assert not (box.root / "bin/ntfy").exists() and N.channel(box.cfg) is None


@pytest.mark.parametrize("breaks,says", [
    ("enable --now", "start the unit"), ("health", "wait for the server"),
    ("access --config", "create the users"), ("token --config", "create the users"),
    ("user --config", "create the users")])
def test_a_failed_step_exits_1_names_it_and_leaves_the_channel_off(box, breaks, says):
    if breaks == "health":
        box.healthy = False
    else:
        box.fail = breaks if breaks.startswith("enable") else f"bin/ntfy {breaks.split()[0]}"
    r = box.setup()
    assert r.exit_code == 1 and says in r.output, r.output
    assert PASSWORD not in r.output and TOKEN not in r.output
    assert N.channel(box.cfg) is None


def test_a_failed_rerun_leaves_the_channel_as_it_was(box):
    assert box.setup().exit_code == 0
    before = (box.root / "channel.json").read_bytes()
    box.payload = b"tampered"
    assert box.setup("--yes", "--port", "9999", input="").exit_code == 1
    assert (box.root / "channel.json").read_bytes() == before


def test_setup_names_the_linger_command_without_running_it(box, monkeypatch):
    box.linger = False
    monkeypatch.setattr(LC, "read_server_record", lambda cfg: {"listeners": []})
    monkeypatch.setattr(LC, "record_live", lambda rec: True)
    r = box.setup("--port", "9000")
    assert r.exit_code == 0 and "loginctl enable-linger" in r.output
    assert "dashboard service is not running" not in r.output
    assert not any(c[0] == "loginctl" for c in box.calls)
    assert N.channel(box.cfg)["url"] == f"http://{IP}:9000"


def test_the_test_command(box, stub):
    r = box.nw("ntfy", "test")
    assert r.exit_code == 1 and "not set up" in r.output and stub.posts == []
    channel_on(box.cfg, stub.url)
    server_json(box.cfg, TAILNET)
    r = box.nw("ntfy", "test")
    assert r.exit_code == 0 and r.output == "HTTP 200\n"
    msg, = stub.messages
    assert (msg["title"], msg["priority"], msg["click"]) == ("nightwright: test", 4, f"{BASE}/")
    stub.status = 403
    r = box.nw("ntfy", "test")
    assert r.exit_code == 1 and r.output == "HTTP 403\n" and TOKEN not in r.output


def test_status_shows_the_channel_and_its_problems(box):
    r = box.nw("status")
    assert "ntfy     not set up" in r.output
    assert box.setup().exit_code == 0
    (box.root / "last.json").write_text(json.dumps({"last_ok": "then", "last_error": "HTTP 500"}))
    r = box.nw("status")
    assert r.exit_code == 0, r.output
    for said in (f"http://{IP}:8793", "nw-ntfy.service active", "healthy yes", "last sent then",
                 "last error HTTP 500"):
        assert said in r.output
    doc = box.nw("status", "--json")
    got = json.loads(doc.stdout)
    assert got["ntfy"] == {"set_up": True, "url": f"http://{IP}:8793", "topic": "nightwright",
                           "unit": {"name": "nw-ntfy.service", "state": "active"},
                           "healthy": True, "last_ok": "then", "last_error": "HTTP 500"}
    assert PASSWORD not in r.output + doc.output and TOKEN not in r.output + doc.output

    box.active, box.healthy = False, False
    r = box.nw("status")
    assert r.exit_code == 1 and "nw-ntfy.service is not active" in r.output
    assert "healthy no" in r.output
    box.active, box.tailnet = True, "100.64.0.99\n"
    r = box.nw("status")
    assert r.exit_code == 1 and "run `nw dashboard ntfy setup` again" in r.output
    box.tailnet = ""
    r = box.nw("status")
    assert r.exit_code == 1 and "no tailnet address" in r.output
    assert json.loads(box.nw("status", "--json").stdout)["ok"] is False


def test_remove(box):
    r = box.nw("ntfy", "remove")
    assert r.exit_code == 0 and "nothing to remove" in r.output
    assert box.setup().exit_code == 0
    r = box.nw("ntfy", "remove", input="n\n")
    assert str(box.root) in r.output and box.root.exists() and box.unit.exists()
    box.calls = []
    r = box.nw("ntfy", "remove", input="y\n")
    assert r.exit_code == 0, r.output
    assert not box.root.exists() and not box.unit.exists()
    assert ["systemctl", "--user", "disable", "--now", "nw-ntfy.service"] in box.calls
    assert N.channel(box.cfg) is None


def test_remove_reports_a_failed_systemctl_and_still_removes(box):
    assert box.setup().exit_code == 0
    box.fail = "disable --now"
    r = box.nw("ntfy", "remove", "--yes")
    assert r.exit_code == 1
    assert not box.root.exists() and not box.unit.exists()


def test_the_campaign_store_is_untouched_by_a_pass(tmp_path, monkeypatch, stub):
    cfg = make(tmp_path, monkeypatch, seed=("ask",))
    channel_on(cfg, stub.url)
    before = S.read_state(cfg, ASK)
    Rig(cfg, stub).at(0)
    assert S.read_state(cfg, ASK) == before and len(ESC.list_all(cfg, "open")) == 1


def test_healthy_reads_the_server(tmp_path, stub):
    assert N.healthy(stub.url) is True and N.healthy(stub.url + "/") is True
    assert N.healthy("http://127.0.0.1:1") is False


def test_an_archive_whose_program_is_a_link_installs_nothing(box, monkeypatch):
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(f"ntfy_{NS.VERSION}_linux_amd64/ntfy")
        info.type, info.linkname = tarfile.SYMTYPE, "/bin/sh"
        tf.addfile(info)
    box.payload = buf.getvalue()
    monkeypatch.setattr(NS, "ARCHES",
                        {"x86_64": ("amd64", hashlib.sha256(box.payload).hexdigest())})
    r = box.setup()
    assert r.exit_code == 1 and "not a regular file" in r.output
    assert not (box.root / "bin/ntfy").exists()


def test_a_download_error_leaves_the_installed_program(box, monkeypatch):
    assert box.setup().exit_code == 0

    def down(url, dest):
        raise OSError("network is down")
    monkeypatch.setattr(NS, "_fetch", down)
    r = box.setup("--yes", input="")
    assert r.exit_code == 1 and "download ntfy: network is down" in r.output
    assert (box.root / "bin/ntfy").read_bytes() == b"#!fake ntfy"


def test_user_step_errors(tmp_path, monkeypatch):
    root = tmp_path / "root"
    root.mkdir()
    assert NS.phone_exists(root) is False               # nothing installed yet
    with pytest.raises(NS.Failed, match="ntfy user list: FileNotFoundError"):
        NS._ntfy(root, "user", "list")                  # no program
    monkeypatch.setattr(NS, "_ntfy", lambda root, *a, **kw: "")
    with pytest.raises(NS.Failed, match="needs a password"):
        NS.ensure_users(root, None)
    with pytest.raises(NS.Failed, match="printed no token"):
        NS.ensure_users(root, PASSWORD)
    assert not (root / "publisher.token").exists()


def test_remove_without_a_unit_file_runs_no_systemctl(box):
    box.root.mkdir(parents=True)
    r = box.nw("ntfy", "remove", "--yes")
    assert r.exit_code == 0 and not box.root.exists() and box.calls == []


def test_the_workflow_doc_covers_the_commands_phone_steps_and_priorities():
    doc = (Path(__file__).resolve().parents[1] / "docs/WORKFLOW.md").read_text()
    part = doc.split("your own ntfy server (SPEC-0848)")[1].split("\n## ")[0]
    for said in ("nw dashboard ntfy setup", "nw dashboard ntfy test", "nw dashboard ntfy remove",
                 "battery optimization", "always-on VPN", "priority 4", "5 (max)"):
        assert said in part, said


def test_a_long_message_is_cut_to_what_ntfy_takes():
    many = [item(f"stuck:{n}", True, "漢" * 200) for n in range(10)]
    text = N.message("t", many, many, None)["message"]
    assert 3990 < len(text.encode()) <= N.MESSAGE_MAX_BYTES and text.startswith("漢" * 200)
