"""SPEC-0414 / SPEC-0428: `nw serve --dashboard` as a real subprocess against the seeded data
dir."""
import http.client
import json
import os
import signal
import socket
import stat
import subprocess
import time
from pathlib import Path

import pytest
from click.testing import CliRunner

from fixtures.dashboard_data import seed
from nightwright.agentic.cli_worker import serve_cmd
from nightwright.agentic.dashboard import lifecycle as LC
from nightwright.agentic.dashboard.snapshot import SnapshotCache
from test_dashboard_cli import nw_argv, nw_env
from waits import until

pytestmark = pytest.mark.fast


def dash(fx) -> Path:
    return fx["data"] / "agentic" / "dashboard"


def stub_env(fx, tmp_path):
    """`nw_env` plus a recording `tailscale` stub first on PATH."""
    env = nw_env(fx)
    bindir = tmp_path / "stubbin"
    bindir.mkdir(exist_ok=True)
    stub = bindir / "tailscale"
    stub.write_text(f'#!/bin/sh\necho "$@" >> {tmp_path}/tailscale.calls\nexit 1\n')
    stub.chmod(0o755)
    env["PATH"] = f"{bindir}{os.pathsep}{env['PATH']}"
    return env


def run_serve(fx, *args, env=None):
    return subprocess.run([*nw_argv(), "serve", *args], env=env or nw_env(fx),
                          capture_output=True, text=True, timeout=120)


def start(fx, *args, env=None):
    return subprocess.Popen([*nw_argv(), "serve", "--dashboard", *args],
                            env=env or nw_env(fx), stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, text=True)


def get(port, token=None, path="/api/snapshot"):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request("GET", path, headers={"Authorization": f"Bearer {token}"} if token else {})
    r = c.getresponse()
    return r.status, r.read()


def wait_server(fx, proc):
    p = dash(fx) / "server.json"
    assert until(lambda: p.exists() or proc.poll() is not None)
    assert proc.poll() is None, proc.stderr.read()
    return json.loads(p.read_text())


def wait_loaded(port):
    """SPEC-0663: a fresh server answers "loading" until its first snapshot is built."""
    assert until(lambda: get(port)[0] != 503)


def stop(proc):
    if proc.poll() is None:
        proc.send_signal(signal.SIGTERM)
    try:
        return proc.communicate(timeout=30)
    except subprocess.TimeoutExpired:
        proc.kill()
        return proc.communicate()


def listening(port):
    s = socket.socket()
    try:
        return s.connect_ex(("127.0.0.1", port)) == 0
    finally:
        s.close()


@pytest.fixture
def fx(tmp_path):
    return seed(tmp_path)


@pytest.fixture
def tls_files(tmp_path):
    cert, key = tmp_path / "c.pem", tmp_path / "k.pem"
    cert.write_text("dummy")
    key.write_text("dummy")
    return ["--tls-cert", str(cert), "--tls-key", str(key)]


REFUSED = {"0.0.0.0:0": "wildcard", "[::]:0": "wildcard", "::": "wildcard",
           "192.168.1.20:0": "loopback",
           "example.com:8791": "not an IP"}


@pytest.mark.parametrize("bind,word", list(REFUSED.items()))
@pytest.mark.parametrize("with_tls", [False, True])
def test_refused_binds_exit_2_with_the_rule(fx, tmp_path, tls_files, bind, word, with_tls):
    busy = bind.endswith(":8791") and listening(8791)
    r = run_serve(fx, "--dashboard", "--bind", bind, *(tls_files if with_tls else []),
                  env=stub_env(fx, tmp_path))
    assert r.returncode == 2, r.stderr
    assert "refusing to bind" in r.stderr and "TLS is not supported" not in r.stderr
    assert word in r.stderr
    assert not (dash(fx) / "server.json").exists()
    assert not (tmp_path / "tailscale.calls").exists()
    if bind.endswith(":8791") and not busy:
        assert not listening(8791)


def test_loopback_with_tls_flags_is_refused_with_the_tls_message(fx, tls_files):
    r = run_serve(fx, "--dashboard", "--bind", "127.0.0.1:0", *tls_files)
    assert r.returncode == 2
    assert "TLS is not supported with --dashboard" in r.stderr
    assert "refusing to bind" not in r.stderr
    assert not (dash(fx) / "server.json").exists()


def test_port_in_use_exits_1(fx):
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    s.listen()
    try:
        r = run_serve(fx, "--dashboard", "--bind", f"127.0.0.1:{s.getsockname()[1]}")
    finally:
        s.close()
    assert r.returncode == 1 and "Usage:" not in r.stderr
    assert not (dash(fx) / "server.json").exists()


def test_exactly_one_mode_flag(fx):
    assert run_serve(fx).returncode == 2
    assert run_serve(fx, "--federate", "--dashboard").returncode == 2


def test_dashboard_without_bind_binds_8791(fx):
    s = socket.socket()
    if s.connect_ex(("127.0.0.1", 8791)) == 0:
        s.close()
        pytest.skip("127.0.0.1:8791 is busy")
    s.close()
    proc = start(fx)
    try:
        rec = wait_server(fx, proc)
        assert rec["port"] == 8791 and rec["host"] == "127.0.0.1"
    finally:
        stop(proc)


def test_serve_snapshot_no_login_sigterm_and_no_tailscale(fx, tmp_path):
    """SPEC-0428: a loopback dashboard serves the snapshot with no credential (an
    Authorization header is ignored), creates no `local.token`, and `server.json` carries no
    secret."""
    proc = start(fx, "--bind", "127.0.0.1:0", env=stub_env(fx, tmp_path))
    try:
        rec = wait_server(fx, proc)
        assert rec["auth"] == "local" and rec["pid"] == proc.pid and rec["port"] > 0
        assert not [k for k in rec if "token" in k or "secret" in k]
        d = dash(fx)
        assert stat.S_IMODE(d.stat().st_mode) == 0o700
        wait_loaded(rec["port"])
        for tok in (None, "junk"):
            st, body = get(rec["port"], tok)
            doc = json.loads(body)
            assert st == 200 and doc["schema"] == "nw.dashboard.v1"
        assert not (d / "local.token").exists()
    finally:
        _, err = stop(proc)
    assert proc.returncode == 0
    assert f"nw serve: dashboard on {rec['url']} (loopback, no login)" in err
    assert "token" not in err.lower()
    assert not (d / "server.json").exists()
    assert not (d / "local.token").exists()
    assert not (tmp_path / "tailscale.calls").exists()


def test_stale_server_json_is_replaced_and_foreign_one_is_kept(fx):
    d = dash(fx)
    d.mkdir(parents=True)
    sj = d / "server.json"
    sj.write_text(json.dumps({"pid": 999999, "port": 1}))
    proc = start(fx, "--bind", "127.0.0.1:0")
    try:
        assert until(lambda: sj.exists() and json.loads(sj.read_text()).get("pid") == proc.pid)
        assert proc.poll() is None
        # another process takes the record over: this server's shutdown must leave it alone
        sj.write_text(json.dumps({"pid": 1, "port": 2}))
    finally:
        stop(proc)
    assert proc.returncode == 0
    assert json.loads(sj.read_text()) == {"pid": 1, "port": 2}


def test_sigint_shuts_down_cleanly_and_server_json_is_0600(fx):
    proc = start(fx, "--bind", "127.0.0.1:0")
    sj = dash(fx) / "server.json"
    try:
        wait_server(fx, proc)
        assert stat.S_IMODE(sj.stat().st_mode) == 0o600
        proc.send_signal(signal.SIGINT)
        proc.communicate(timeout=30)
    finally:
        stop(proc)
    assert proc.returncode == 0
    assert not sj.exists()


def test_reference_docs_list_serve_dashboard():
    root = Path(__file__).resolve().parent.parent
    assert "serve --dashboard" in (root / "docs/product/reference/index.md").read_text()


def test_signal_handlers_are_installed_before_server_json_is_written(fx, monkeypatch):
    """A SIGTERM between `server.json` and the handler install would skip the cleanup."""
    from nightwright.agentic import cli_worker as CW
    from nightwright.agentic.dashboard import server as DS
    seen = {}

    class Stop(Exception):
        pass

    def fake_write(cfg, srv, **kw):
        seen["term"] = signal.getsignal(signal.SIGTERM)
        seen["int"] = signal.getsignal(signal.SIGINT)
        raise Stop

    monkeypatch.setattr(DS, "write_server_json", fake_write)
    old = signal.getsignal(signal.SIGTERM), signal.getsignal(signal.SIGINT)
    try:
        with pytest.raises(Stop):
            CW._serve_dashboard(fx["cfg"], "127.0.0.1:0", None, None)
    finally:
        signal.signal(signal.SIGTERM, old[0])
        signal.signal(signal.SIGINT, old[1])
    assert seen["term"] is not old[0] and callable(seen["term"])
    assert seen["int"] is not old[1] and callable(seen["int"])
    assert not (dash(fx) / "server.json").exists()


def test_serve_dashboard_warms_the_cache_once(tmp_path, monkeypatch):
    """SPEC-0663: one call over the whole life of the command. In process: the signal handlers
    are collected, not installed, and the first record refresh raises SIGTERM's. SPEC-0797: the
    warm-up then warms the server's ideas cache."""
    calls, handlers = [], {}

    class Refresher:
        def __init__(self, *args):
            pass

        def tick(self):
            handlers[signal.SIGTERM]()
    monkeypatch.setattr(signal, "signal", handlers.__setitem__)
    monkeypatch.setattr(LC, "RecordRefresher", Refresher)
    monkeypatch.setattr(SnapshotCache, "warm",
                        lambda cache, after=None: calls.append((cache, after)))
    r = CliRunner().invoke(serve_cmd, ["--dashboard", "--bind", "127.0.0.1:0", "--no-code-watch"],
                           obj=seed(tmp_path)["cfg"])
    assert r.exit_code == 0 and "dashboard on" in r.output, r.output
    assert len(calls) == 1
    cache, after = calls[0]
    assert cache.roadmap is not None and cache.builds == 0
    assert after == cache.ideas.warm
