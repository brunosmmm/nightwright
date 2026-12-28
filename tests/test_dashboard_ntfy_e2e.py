"""SPEC-0848 end to end: the server script with a real ntfy (on loopback), a real enrollment with
the key it shows, who may do what, and one watcher pass read back as the phone. Only `tailscale`,
`systemctl`, `firewall-cmd` and `id` are stand-ins. The binary is `NW_TEST_NTFY`, else `ntfy` on
PATH; without one the module skips."""
import base64
import datetime as dt
import json
import os
import re
import shutil
import signal
import socket
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright.agentic import cli_dashboard as CLI
from nightwright.agentic import escalations as ESC
from nightwright.agentic.dashboard import auth as A
from nightwright.agentic.dashboard import lifecycle as LC
from nightwright.agentic.dashboard import ntfy as N
from nightwright.agentic.dashboard import ntfy_buttons as NB
from nightwright.agentic.dashboard import ntfy_enroll as NE
from nightwright.agentic.dashboard import watch as W
from ntfy_support import run_script, stand_in
from push_support import cfg_for, escalate

BINARY = os.environ.get("NW_TEST_NTFY") or shutil.which("ntfy")
pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not BINARY, reason="no ntfy (set NW_TEST_NTFY)")]

PW, PW2 = "phone-password-1", "phone-password-2"
CID = "SPEC-0101-20261228-aaaa"

SYSTEMCTL = r"""
import signal, subprocess, time
pidfile = os.environ["PIDFILE"]
def stop():
    try:
        pid = int(open(pidfile).read())
        os.kill(pid, signal.SIGKILL)
        for _ in range(6000):               # until it is gone or a zombie: the port is free
            if open(f"/proc/{pid}/stat").read().rsplit(")", 1)[1].split()[0] in ("Z", "X"):
                break
            time.sleep(0.01)
    except (OSError, ValueError):
        pass
if args == ["restart", "ntfy"]:
    stop()
    log = open(pidfile + ".log", "a")
    conf = os.environ["NW_NTFY_ROOT"] + "/etc/ntfy/server.yml"
    server = os.path.join(os.path.dirname(sys.argv[0]), "ntfy")
    p = subprocess.Popen([server, "serve", "--config", conf], stdin=subprocess.DEVNULL,
                         stdout=log, stderr=log, start_new_session=True)
    open(pidfile, "w").write(str(p.pid))
elif args == ["stop", "ntfy"]:
    stop()
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Server:
    def __init__(self, tmp_path):
        self.root, self.bin = tmp_path / "server", tmp_path / "bin"
        self.pidfile = tmp_path / "ntfy.pid"
        self.port = free_port()
        self.url = f"http://127.0.0.1:{self.port}"
        stand_in(self.bin, "systemctl", SYSTEMCTL)
        stand_in(self.bin, "tailscale", 'if args == ["ip", "-4"]: print("127.0.0.1")')
        stand_in(self.bin, "firewall-cmd", "sys.exit(1)")           # firewalld not running
        stand_in(self.bin, "id", 'if args == ["-u"]: print(0)\nelse: sys.exit(1)')
        (self.bin / "ntfy").symlink_to(Path(BINARY).resolve())
        self.env = {"PATH": f"{self.bin}:/usr/bin:/usr/sbin:/bin", "PIDFILE": str(self.pidfile),
                    "NW_NTFY_ROOT": str(self.root), "NW_NTFY_PORT": str(self.port)}

    def script(self, *args, answers=()):
        code, out = run_script(self.env, *args, answers=answers)
        keys = re.findall(r"tk_[A-Za-z0-9]+", out)
        return code, out, keys[0] if keys else None

    def ntfy(self, *args):
        subprocess.run([str(self.bin / "ntfy"), args[0], "--config",
                        str(self.root / "etc/ntfy/server.yml"), *args[1:]],
                       check=True, capture_output=True)

    def stop(self):
        try:
            os.kill(int(self.pidfile.read_text()), signal.SIGKILL)
        except (OSError, ValueError):
            pass


@pytest.fixture
def server(tmp_path):
    s = Server(tmp_path)
    yield s
    s.stop()


def call(url, *, auth=None, data=None) -> tuple[int, str]:
    req = urllib.request.Request(url, data=data, headers={"Authorization": auth} if auth else {})
    try:
        with N._open(req, 30) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def basic(password):
    return "Basic " + base64.b64encode(f"phone:{password}".encode()).decode()


def test_real_systemd_creds_keep_a_value_encrypted():
    try:
        bound = NE.creds_bound_to()
    except NE.Refused as e:
        pytest.skip(str(e))
    blob = N.seal("tk_dummyvalue0123456789", bound)
    assert b"tk_dummy" not in blob and N.unseal(blob) == "tk_dummyvalue0123456789"


def test_script_enrollment_permissions_and_a_watcher_pass(server, tmp_path, monkeypatch):
    code, out, key = server.script(answers=[PW, PW])
    assert code == 0 and key, out
    assert PW not in out
    databases = list((server.root / "var").rglob("*.db*"))      # the real ntfy's own files
    assert {"user.db", "cache.db"} <= {p.name for p in databases}
    for path in databases:
        assert path.stat().st_mode & 0o007 == 0, path

    post, read = f"{server.url}/nw-alerts", f"{server.url}/nw-alerts/json?poll=1"
    publisher, phone = f"Bearer {key}", basic(PW)
    assert call(post, data=b"x")[0] == 403 and call(read)[0] == 403          # anonymous
    assert call(post, auth=publisher, data=b"hello")[0] == 200
    assert call(read, auth=publisher)[0] == 403
    assert call(read, auth=phone)[0] == 200
    assert call(post, auth=phone, data=b"x")[0] == 403

    cfg = cfg_for(tmp_path, push=False)
    real = A.is_tailnet_ip
    monkeypatch.setattr(A, "is_tailnet_ip", lambda ip: str(ip) == "127.0.0.1" or real(ip))
    monkeypatch.setattr(CLI, "_is_tty", lambda: True)
    try:
        NE.creds_bound_to()
    except NE.Refused:                  # no credential service here: the rest is still real
        monkeypatch.setattr(N, "seal", lambda s, b: base64.b64encode(s.encode()[::-1]))
        monkeypatch.setattr(N, "unseal", lambda b: base64.b64decode(b)[::-1].decode())
    r = CliRunner().invoke(CLI.dashboard_group, ["ntfy", "enroll", server.url], obj=cfg,
                           input=f"{key}\n")
    assert r.exit_code == 0, r.output
    assert key not in r.output
    for path in tmp_path.rglob("*"):
        if path.is_file() and server.root not in path.parents:
            assert key.encode() not in path.read_bytes(), path
    before = len(call(read, auth=phone)[1].splitlines())

    escalate(cfg, monkeypatch, CID, dt.datetime.now().astimezone())
    esc_id = ESC.list_all(cfg, "open")[0]["id"]
    LC.read_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    LC.read_path(cfg).write_text(json.dumps({"schema": LC.SCHEMA, "listeners": [
        {"name": "tailnet", "state": "listening", "url": "http://100.64.0.7:8791"}]}))
    W.Watcher(cfg, log=pytest.fail).run_pass()
    messages = call(read, auth=phone)[1].splitlines()
    got = json.loads(messages[-1])
    assert len(messages) == before + 1
    assert (got["title"], got["priority"], got["message"], got["click"]) == (
        "nightwright: decision waiting", 4, f"{esc_id} {CID}\nShip it?\n1. resume",
        f"http://100.64.0.7:8791/#/q/{esc_id}")

    # SPEC-0855: a real ntfy takes three actions and hands them to the phone unchanged
    three = NB.message("nightwright: buttons", {
        "id": esc_id, "campaign": CID, "question": "Which?",
        "options": [{"n": n, "label": f"option {n}"} for n in (1, 2, 3)]},
        "http://100.64.0.7:8791", ["c" * 43, "d" * 43, "e" * 43])
    assert N.publish(cfg, three)["status"] == 200
    last = json.loads(call(read, auth=phone)[1].splitlines()[-1])
    assert [{k: v for k, v in a.items() if k != "id"} for a in last["actions"]] \
        == three["actions"]

    # ten long non-ASCII lines are still one plain message, not a refused attachment
    many = [{"key": f"stuck:{n}", "stuck": True, "text": "漢" * N.TEXT_MAX} for n in range(12)]
    assert N.publish(cfg, N.message("nightwright: é", many, many, None))["status"] == 200
    last = json.loads(call(read, auth=phone)[1].splitlines()[-1])
    assert last["title"] == "nightwright: é" and last["message"].startswith("漢" * 200)
    assert "attachment" not in last
    assert N.status(cfg)["problems"] == []

    code, out, again = server.script()                  # a re-run keeps key and password
    assert code == 0 and again is None, out
    assert call(post, auth=publisher, data=b"x")[0] == 200 and call(read, auth=phone)[0] == 200

    code, out, new = server.script("--new-key")
    assert code == 0 and new and new != key, out
    assert call(post, auth=publisher, data=b"x")[0] == 401      # the old key stopped working
    assert call(post, auth=f"Bearer {new}", data=b"x")[0] == 200
    assert call(read, auth=f"Bearer {new}")[0] == 403 and call(read, auth=phone)[0] == 200
    said, = N.status(cfg)["problems"]
    assert N.PROBLEMS["key_refused"][0] in said

    code, out, _ = server.script("--new-phone-password", answers=[PW2, PW2])
    assert code == 0 and PW2 not in out, out
    assert call(read, auth=phone)[0] == 401 and call(read, auth=basic(PW2))[0] == 200

    server.ntfy("access", "everyone", "nw-alerts", "write-only")
    assert any(N.PROBLEMS["open"][0] in p for p in N.status(cfg)["problems"])
    code, out, _ = server.script()
    assert code == 1 and "does not refuse a message without a login" in out, out
    assert N.healthy(server.url) is False               # ntfy was stopped
