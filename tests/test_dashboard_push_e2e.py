"""SPEC-0836: a real `nw serve --dashboard` process pushes an open escalation to a (local, fake)
push service, and writes nothing outside `agentic/dashboard/`."""
import datetime as dt
import http.client
import http.server
import json
import os
import subprocess
import sys
import threading
from urllib.parse import urlsplit

import pytest

import waits
from nightwright.agentic.dashboard import push_store as PS
from push_support import Subscriber, cfg_for, escalate

pytestmark = pytest.mark.integration


def test_serve_pushes_an_open_escalation(tmp_path, monkeypatch):
    cfg = cfg_for(tmp_path, notify={"interval_s": 0.2, "desktop": False})
    escalate(cfg, monkeypatch, "SPEC-0101-20261228-aaaa", dt.datetime.now().astimezone())
    got = []

    class Push(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append(self.rfile.read(int(self.headers["Content-Length"])))
            self.send_response(201)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Push)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    sub = Subscriber(f"http://127.0.0.1:{fake.server_address[1]}/push/1")
    PS.write_json(PS.push_dir(cfg) / "subscriptions.json", [sub.flat()])
    data = tmp_path / "data"

    def tree():
        # `cache/`: the identity caches the server's warm-up derives (SPEC-0682), not the watcher
        skip = (data / "agentic" / "dashboard", data / "cache")
        return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in data.rglob("*")
                if p.is_file() and not any(s in p.parents for s in skip)}
    before = tree()
    env = {**os.environ, "NW_DATA_DIR": str(data), "NW_CONFIG_DIR": str(tmp_path / "config")}
    with open(tmp_path / "serve.log", "wb") as log:
        proc = subprocess.Popen(
            [sys.executable, "-c", "from nightwright.cli import cli; cli()", "serve",
             "--dashboard", "--bind", "127.0.0.1:0", "--no-code-watch"],
            env=env, stdout=log, stderr=log)
    try:
        assert waits.until(lambda: got or proc.poll() is not None)
        assert got, (tmp_path / "serve.log").read_text()
        assert json.loads(sub.decrypt(got[0])) == {"v": 1, "waiting": 1, "stuck": False}
        assert waits.until(lambda: PS.path_of(cfg, "watch.json").exists())
        # push is on, but an explicit loopback bind gets no HTTPS listener
        record = data / "agentic" / "dashboard" / "server.json"
        assert [x["name"] for x in json.loads(record.read_text())["listeners"]] == ["local"]
    finally:
        proc.terminate()
        proc.wait(timeout=waits.WAIT_S)
        fake.shutdown()
        fake.server_close()
    assert tree() == before


def test_serve_pushes_mail_sent_to_the_human(tmp_path):
    cfg = cfg_for(tmp_path, notify={"interval_s": 0.2, "desktop": False})
    got = []

    class Push(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            got.append((self.headers["Topic"],
                        self.rfile.read(int(self.headers["Content-Length"]))))
            self.send_response(201)
            self.send_header("Content-Length", "0")
            self.end_headers()

        def log_message(self, *a):
            pass

    fake = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Push)
    threading.Thread(target=fake.serve_forever, daemon=True).start()
    sub = Subscriber(f"http://127.0.0.1:{fake.server_address[1]}/push/1")
    PS.write_json(PS.push_dir(cfg) / "subscriptions.json", [sub.flat()])
    data = tmp_path / "data"

    def tree():
        # `cache/`: the identity caches the server's warm-up derives (SPEC-0682), not the watcher.
        # The color files: a dashboard build stores the color slot of each project the snapshot
        # names (SPEC-0681, SPEC-0846).
        skip = (data / "agentic" / "dashboard", data / "agentic" / "mailbox", data / "cache")
        colors = (data / "project-colors.json", data / "project-colors.json.lock")
        return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in data.rglob("*")
                if p.is_file() and p not in colors and not any(s in p.parents for s in skip)}

    def mark():
        return PS.read_json(PS.path_of(cfg, "watch.json"), {}).get("mail", {}).get("phone")
    before = tree()
    env = {**os.environ, "NW_DATA_DIR": str(data), "NW_CONFIG_DIR": str(tmp_path / "config")}
    nw = [sys.executable, "-c", "from nightwright.cli import cli; cli()"]
    with open(tmp_path / "serve.log", "wb") as log:
        proc = subprocess.Popen(
            [*nw, "serve", "--dashboard", "--bind", "127.0.0.1:0", "--no-code-watch"],
            env=env, stdout=log, stderr=log)
    try:
        assert waits.until(lambda: mark() == 0 or proc.poll() is not None)
        assert mark() == 0, (tmp_path / "serve.log").read_text()
        subprocess.run([*nw, "mailbox", "send", "--to", "human", "--from", "conductor", "hi"],
                       env=env, check=True, capture_output=True, timeout=waits.WAIT_S)
        assert waits.until(lambda: got or proc.poll() is not None)
        assert got, (tmp_path / "serve.log").read_text()
        topic, body = got[0]
        assert topic is None and json.loads(sub.decrypt(body)) == {"v": 1, "mail": 1}
        assert waits.until(lambda: mark() == 1)
    finally:
        proc.terminate()
        proc.wait(timeout=waits.WAIT_S)
        fake.shutdown()
        fake.server_close()
    assert tree() == before
    assert sorted(p.name for p in (data / "agentic" / "mailbox").iterdir()) == [
        "human.jsonl", "human.lock"]


FAKE_TAILSCALE = """#!/bin/sh
case "$1" in
  ip) echo 100.101.102.103 ;;
  status) echo '{"Self":{"DNSName":"box.tail.ts.net.","UserID":1},"User":{"1":{"LoginName":"me@x"}}}' ;;
  cert) echo "HTTPS certificates are not enabled" >&2; exit 1 ;;
  *) exit 1 ;;
esac
"""


@pytest.mark.parametrize("push", [True, False, None])     # None: default settings
def test_serve_has_an_https_listener_only_with_push_on(tmp_path, push):
    cfg_for(tmp_path, push=push, notify={"desktop": False})
    bin_ = tmp_path / "bin"
    bin_.mkdir()
    (bin_ / "tailscale").write_text(FAKE_TAILSCALE)
    (bin_ / "tailscale").chmod(0o755)
    env = {**os.environ, "NW_DATA_DIR": str(tmp_path / "data"),
           "NW_CONFIG_DIR": str(tmp_path / "config"),
           "PATH": f"{bin_}{os.pathsep}{os.environ['PATH']}"}
    record = tmp_path / "data" / "agentic" / "dashboard" / "server.json"

    def listeners():
        try:
            return {x["name"]: x for x in json.loads(record.read_text())["listeners"]}
        except (OSError, ValueError, KeyError):
            return {}

    def settled():
        ls = listeners()
        return ls.get("tailnet", {}).get("reason") != "checking" and "local" in ls and (
            not push or "cert" in str(ls.get("https", {}).get("reason")))
    with open(tmp_path / "serve.log", "wb") as log:
        proc = subprocess.Popen(
            [sys.executable, "-c", "from nightwright.cli import cli; cli()", "serve",
             "--dashboard", "--bind", "auto:0", "--no-code-watch"],
            env=env, stdout=log, stderr=log)
    try:
        assert waits.until(lambda: settled() or proc.poll() is not None)
        ls = listeners()
        assert ls["local"]["state"] == "listening", (tmp_path / "serve.log").read_text()
        url = urlsplit(ls["local"]["url"])
        conn = http.client.HTTPConnection(url.hostname, url.port, timeout=10)
        conn.request("GET", "/")
        assert conn.getresponse().status == 200
        conn.close()
        assert ("https" in ls) is bool(push)
        if push:
            assert ls["https"]["state"] == "waiting"
            assert "not enabled" in ls["https"]["reason"]
    finally:
        proc.terminate()
        proc.wait(timeout=waits.WAIT_S)
