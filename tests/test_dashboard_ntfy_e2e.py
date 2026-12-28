"""SPEC-0848 end to end: a real `ntfy serve` on loopback with the config, users and token the
setup functions make; who may do what; one watcher pass read back as the phone. The binary is
`NW_TEST_NTFY`, else `ntfy` on PATH; without one the module skips."""
import base64
import datetime as dt
import json
import os
import shutil
import socket
import subprocess
import urllib.error
import urllib.request
from pathlib import Path

import pytest

import waits
from nightwright.agentic import escalations as ESC
from nightwright.agentic.dashboard import lifecycle as LC
from nightwright.agentic.dashboard import ntfy as N
from nightwright.agentic.dashboard import ntfy_setup as NS
from nightwright.agentic.dashboard import watch as W
from push_support import cfg_for, escalate

BINARY = os.environ.get("NW_TEST_NTFY") or shutil.which("ntfy")
pytestmark = [pytest.mark.integration,
              pytest.mark.skipif(not BINARY, reason="no ntfy (set NW_TEST_NTFY)")]

PASSWORD = "phone-password-1"
CID = "SPEC-0101-20261228-aaaa"


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.fixture
def server(tmp_path):
    cfg = cfg_for(tmp_path, push=False)
    root = NS.make_root(cfg)
    (root / "bin").mkdir()
    (root / "bin" / "ntfy").symlink_to(Path(BINARY).resolve())
    port = free_port()
    url = f"http://127.0.0.1:{port}"
    (root / "server.yml").write_text(NS.server_config(root, "127.0.0.1", port))
    env = {k: v for k, v in os.environ.items() if not k.startswith("NTFY_")}
    log = tmp_path / "ntfy.log"
    with open(log, "w") as out:
        proc = subprocess.Popen([str(root / "bin/ntfy"), "serve", "--config",
                                 str(root / "server.yml")], stdout=out, stderr=out, env=env)
        try:
            waits.until(lambda: N.healthy(url))
            NS.ensure_users(root, PASSWORD)
            (root / "channel.json").write_text(json.dumps({"url": url, "topic": N.TOPIC}))
            yield cfg, root, url
        finally:
            proc.terminate()
            proc.wait(timeout=waits.WAIT_S)


def call(url, *, auth=None, data=None) -> tuple[int, str]:
    req = urllib.request.Request(url, data=data, headers={"Authorization": auth} if auth else {})
    try:
        with N._open(req, waits.WAIT_S) as r:
            return r.status, r.read().decode()
    except urllib.error.HTTPError as e:
        return e.code, e.read().decode()


def test_permissions_and_one_watcher_pass_read_back_as_the_phone(server, monkeypatch):
    cfg, root, url = server
    publisher = f"Bearer {N.token(cfg)}"
    phone = "Basic " + base64.b64encode(f"phone:{PASSWORD}".encode()).decode()
    read, post = f"{url}/nightwright/json?poll=1", f"{url}/nightwright"

    assert call(post, data=b"x")[0] == 403 and call(read)[0] == 403          # anonymous
    assert call(post, auth=publisher, data=b"hello")[0] == 200
    assert call(read, auth=publisher)[0] == 403
    assert call(read, auth=phone)[0] == 200
    assert call(post, auth=phone, data=b"x")[0] == 403

    escalate(cfg, monkeypatch, CID, dt.datetime.now().astimezone())
    esc_id = ESC.list_all(cfg, "open")[0]["id"]
    path = LC.read_path(cfg)
    path.write_text(json.dumps({"schema": LC.SCHEMA, "listeners": [
        {"name": "tailnet", "state": "listening", "url": "http://100.64.0.7:8791"}]}))
    W.Watcher(cfg, log=pytest.fail).run_pass()

    status, body = call(read, auth=phone)
    got = [json.loads(line) for line in body.splitlines()][-1]
    assert status == 200
    assert (got["title"], got["priority"], got["message"], got["click"]) == (
        "nightwright: decision waiting", 4, f"{esc_id} {CID}: Ship it?",
        f"http://100.64.0.7:8791/#/q/{esc_id}")

    # ten long non-ASCII lines are still one plain message, not a refused attachment
    many = [{"key": f"stuck:{n}", "stuck": True, "text": "漢" * N.TEXT_MAX} for n in range(12)]
    assert N.publish(cfg, N.message("nightwright: é", many, many, None))["status"] == 200
    last = json.loads(call(read, auth=phone)[1].splitlines()[-1])
    assert last["title"] == "nightwright: é" and last["message"].startswith("漢" * 200)
    assert "attachment" not in last

    # a second run keeps the token and the password
    token = N.token(cfg)
    NS.ensure_users(root, None)
    assert N.token(cfg) == token and call(read, auth=phone)[0] == 200
    NS.ensure_users(root, "phone-password-2")
    assert call(read, auth=phone)[0] in (401, 403)
