"""SPEC-0836: the push routes, the static files, the HTTPS listener, `status` and `push test`."""
import datetime as dt
import http.client
import json
import re
import socket
import ssl
import stat
import subprocess
import threading

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec

from nightwright.agentic.dashboard import assets, auth as A
from nightwright.agentic.dashboard import lifecycle as LC
from nightwright.agentic.dashboard import push_store as PS
from nightwright.agentic.dashboard import server as DS
from nightwright.agentic.dashboard import webpush as WP
from nightwright.agentic.dashboard.https import HttpsSupervisor
from push_support import ENDPOINT, Subscriber, cfg_for, nw

pytestmark = pytest.mark.fast

MAGIC = "box.tail.ts.net"


class Client:
    def __init__(self, port, *, host=None, tls=False):
        self.port, self.tls = port, tls
        self.host = host or f"127.0.0.1:{port}"
        self.origin = f"{'https' if tls else 'http'}://{self.host}"
        self.csrf = None

    def request(self, method, path, body=None, headers=None):
        if self.tls:
            ctx = ssl.create_default_context()
            ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
            conn = http.client.HTTPSConnection("127.0.0.1", self.port, context=ctx, timeout=10)
        else:
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        conn.request(method, path, body=body, headers={"Host": self.host, **(headers or {})})
        r = conn.getresponse()
        data = r.read()
        conn.close()
        return r.status, data, dict(r.getheaders())

    def get(self, path):
        status, data, _ = self.request("GET", path)
        return status, json.loads(data)

    def post(self, path, body, **headers):
        if self.csrf is None:
            page = self.request("GET", "/")[1].decode()
            self.csrf = re.search(r'name="nw-csrf" content="([^"]+)"', page).group(1)
        h = {"Content-Type": "application/json", "Origin": self.origin, "X-NW-CSRF": self.csrf}
        h.update(headers)
        status, data, _ = self.request("POST", path, json.dumps(body),
                                       {k: v for k, v in h.items() if v is not None})
        return status, json.loads(data)


@pytest.fixture
def serve():
    servers = []

    def start(cfg):
        srv = DS.make_server(cfg, "127.0.0.1:0")
        threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.05},
                         daemon=True).start()
        servers.append(srv)
        return Client(srv.server_address[1])
    yield start
    for s in servers:
        s.shutdown()
        s.server_close()


@pytest.fixture
def no_unit(tmp_path, monkeypatch):
    """`status` without this machine's own unit file or systemd."""
    monkeypatch.setattr(LC, "unit_path", lambda name: tmp_path / "no.service")
    monkeypatch.setattr(LC, "systemctl_show", lambda *a, **k: None)
    monkeypatch.setattr(LC, "linger_enabled", lambda *a, **k: None)


def audit_text(cfg):
    return (PS.path_of(cfg, "x").parent.parent / "audit.jsonl").read_text()


def test_key_subscribe_unsubscribe_and_audit(tmp_path, serve):
    cfg = cfg_for(tmp_path)
    c, sub = serve(cfg), Subscriber()
    status, doc = c.get("/api/push/key")
    assert status == 200 and doc["enabled"] is True
    assert doc["public_key"] == WP.public_key_b64(WP.vapid_key(PS.push_dir(cfg)))
    assert c.post("/api/push/subscribe", {"subscription": sub.json()}) == (200, {"ok": True})
    assert c.post("/api/push/subscribe", {"subscription": sub.json()})[0] == 200
    row, = PS.subscriptions(cfg)                            # a repeat replaces its entry
    assert (row["endpoint"], row["login"]) == (ENDPOINT, "local")
    assert c.post("/api/push/unsubscribe", {"endpoint": ENDPOINT})[0] == 200
    assert c.post("/api/push/unsubscribe", {"endpoint": ENDPOINT})[0] == 200
    assert PS.subscriptions(cfg) == []
    text = audit_text(cfg)
    assert "SECRET-TOKEN" not in text
    lines = [json.loads(x) for x in text.splitlines()]
    assert [x["action"] for x in lines] == ["subscribe", "subscribe", "unsubscribe",
                                           "unsubscribe"]
    assert {(x["detail"], x["login"], x["node"]) for x in lines} == {
        ("fcm.googleapis.com", "local", "local")}


@pytest.mark.parametrize("path", ["/api/push/subscribe", "/api/push/unsubscribe"])
def test_writes_need_csrf_and_same_origin(tmp_path, serve, path):
    cfg = cfg_for(tmp_path)
    c, sub = serve(cfg), Subscriber()
    PS.add(cfg, sub.flat(), "a", "b")
    body = {"subscription": Subscriber(ENDPOINT + "x").json(), "endpoint": ENDPOINT}
    for headers, status in (({"X-NW-CSRF": None}, 403), ({"X-NW-CSRF": "nope"}, 403),
                            ({"Origin": "http://evil.example"}, 403), ({"Origin": None}, 403),
                            ({"Content-Type": "text/plain"}, 415)):
        assert c.post(path, body, **headers)[0] == status, headers
    assert c.request("GET", path)[0] == 405
    assert [r["endpoint"] for r in PS.subscriptions(cfg)] == [ENDPOINT]


BAD_ENDPOINTS = [
    "http://fcm.googleapis.com/x", "https://evil.example/x", "https://fcm.googleapis.com.evil/x",
    "https://evilpush.apple.com/x", "https://push.apple.com/x", "https://u@fcm.googleapis.com/x",
    "https://fcm.googleapis.com:8443/x", "https://fcm.googleapis.com/a b",
    "https://evil.example\\@fcm.googleapis.com/x", "https://fcm.googleapis.com:x/",
    "https://fcm.googleapis.com/" + "a" * 2100]


def test_subscribe_refuses_invalid_input(tmp_path, serve):
    cfg = cfg_for(tmp_path)
    c, good = serve(cfg), Subscriber().json()
    off_curve = WP.b64u(b"\x04" + b"\x01" * 64)
    bad = [None, "x", {}, {"endpoint": ENDPOINT}]
    bad += [{**good, "endpoint": e} for e in BAD_ENDPOINTS]
    bad += [{**good, "keys": {**good["keys"], "p256dh": v}}
            for v in (off_curve, "AAAA", "!!", None)]
    bad += [{**good, "keys": {**good["keys"], "auth": v}}
            for v in (WP.b64u(b"x" * 15), WP.b64u(b"x" * 17), "", None)]
    for item in bad:
        assert c.post("/api/push/subscribe", {"subscription": item})[0] == 400, item
    assert c.post("/api/push/unsubscribe", {})[0] == 400
    assert PS.subscriptions(cfg) == []


@pytest.mark.parametrize("endpoint", ["https://updates.push.services.mozilla.com/wpush/v2/a",
                                      "https://web.push.apple.com/a",
                                      "https://db5.notify.windows.com/w/?token=a",
                                      "https://fcm.googleapis.com:443/a"])
def test_subscribe_accepts_the_push_services(endpoint):
    assert PS.validate(Subscriber(endpoint).json())["endpoint"] == endpoint


def test_seventeenth_device_is_409(tmp_path, serve):
    cfg = cfg_for(tmp_path)
    for i in range(16):
        PS.add(cfg, Subscriber(f"{ENDPOINT}-{i}").flat(), "a", "b")
    c = serve(cfg)
    assert c.post("/api/push/subscribe", {"subscription": Subscriber().json()})[0] == 409
    again = Subscriber(f"{ENDPOINT}-3").json()               # a repeat is not a new device
    assert c.post("/api/push/subscribe", {"subscription": again})[0] == 200
    assert len(PS.subscriptions(cfg)) == 16


def test_disabled_push(tmp_path, serve, monkeypatch):
    cfg = cfg_for(tmp_path, push=False)
    PS.add(cfg, Subscriber().flat(), "a", "b")
    c = serve(cfg)
    assert c.get("/api/push/key")[1] == {"enabled": False, "public_key": None,
                                         "secure_url": None, "reason": "phone push is off"}
    assert not PS.path_of(cfg, "vapid.pem").exists()
    assert c.post("/api/push/subscribe", {"subscription": Subscriber().json()})[0] == 409
    assert c.post("/api/push/unsubscribe", {"endpoint": ENDPOINT})[0] == 409
    monkeypatch.setattr(WP, "post", lambda *a: pytest.fail("sent"))
    assert "nothing sent" in nw(cfg, monkeypatch, "dashboard", "push", "test", code=1)
    assert len(PS.subscriptions(cfg)) == 1


def test_assets_and_csp(tmp_path, serve):
    c = serve(cfg_for(tmp_path, push=False))
    for path, ctype in (("/sw.js", "application/javascript; charset=utf-8"),
                        ("/push.js", "application/javascript; charset=utf-8"),
                        ("/manifest.webmanifest", "application/manifest+json"),
                        ("/icon-192.png", "image/png"), ("/icon-512.png", "image/png"),
                        ("/apple-touch-icon.png", "image/png")):
        status, data, headers = c.request("GET", path)
        assert status == 200 and data and headers["Content-Type"] == ctype, path
        assert "manifest-src 'self'; worker-src 'self'" in headers["Content-Security-Policy"]
    for icon in json.loads(c.request("GET", "/manifest.webmanifest")[1])["icons"]:
        data = c.request("GET", icon["src"])[1]
        size = f"{int.from_bytes(data[16:20], 'big')}x{int.from_bytes(data[20:24], 'big')}"
        assert data.startswith(b"\x89PNG") and size == icon["sizes"]
    page = c.request("GET", "/")[1].decode()
    assert 'src="/push.js"' in page and 'href="/manifest.webmanifest"' in page
    assert re.search(r'<button id="push-btn"[^>]* hidden ', page)


# ---- the HTTPS listener ----------------------------------------------------------------------

def self_signed(crt, key):
    k = ec.generate_private_key(ec.SECP256R1())
    name = x509.Name([x509.NameAttribute(x509.NameOID.COMMON_NAME, MAGIC)])
    now = dt.datetime.now(dt.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name)
            .public_key(k.public_key()).serial_number(1).not_valid_before(now)
            .not_valid_after(now + dt.timedelta(days=1)).sign(k, hashes.SHA256()))
    with open(crt, "wb") as f:
        f.write(cert.public_bytes(serialization.Encoding.PEM))
    with open(key, "wb") as f:
        f.write(k.private_bytes(serialization.Encoding.PEM,
                                serialization.PrivateFormat.PKCS8, serialization.NoEncryption()))


class Cert:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, []

    def __call__(self, argv):
        self.calls.append(argv)
        if self.fail:
            return subprocess.CompletedProcess(argv, 1, "", "HTTPS certificates not enabled")
        self_signed(argv[3], argv[5])
        return subprocess.CompletedProcess(argv, 0, "", "")


class Gate:
    allowed, magic = True, MAGIC

    def magic_name(self):
        return self.magic

    def check(self, peer):
        return A.Verdict(self.allowed, "ok" if self.allowed else "login_not_allowed",
                         "me@x", "phone", peer)


@pytest.fixture
def https(tmp_path):
    made = []

    def start(cfg, *, cert=None, gate=Gate, own=lambda: ["127.0.0.1"], clock=lambda: 0.0):
        primary = DS.make_server(cfg, "127.0.0.1:0")
        sup = HttpsSupervisor(cfg, 0, cert=cert or Cert(), clock=clock, cache=primary.cache,
                              hub=primary.hub, csrf=primary.csrf, gate=gate, own=own,
                              reason=lambda: ("logged out", None))
        made.append((sup, primary))
        sup.poll()
        return sup, primary
    yield start
    for sup, primary in made:
        sup.stop()
        primary.server_close()


def tls_client(sup, **kw):
    port = sup.server.server_address[1]
    return Client(port, host=f"{MAGIC}:{port}", tls=True, **kw)


def test_https_serves_page_and_api_to_an_allowed_peer(tmp_path, https):
    cfg = cfg_for(tmp_path)
    cert = Cert()
    sup, primary = https(cfg, cert=cert)
    for name in ("tls.crt", "tls.key"):                      # the fake wrote them by umask
        assert stat.S_IMODE((PS.push_dir(cfg) / name).stat().st_mode) == 0o600, name
    argv, = cert.calls
    assert argv[:2] == ["tailscale", "cert"] and argv[-1] == MAGIC
    assert sup.listener() == {"name": "https", "auth": "whois", "state": "listening",
                              "url": f"https://{MAGIC}:{sup.server.server_address[1]}",
                              "reason": None, "hint": None}
    assert sup.server.csrf is primary.csrf and sup.server.cache is primary.cache
    c = tls_client(sup)
    assert c.request("GET", "/")[0] == 200
    assert c.post("/api/push/subscribe", {"subscription": Subscriber().json()})[0] == 200
    assert PS.subscriptions(cfg)[0]["node"] == "phone"
    assert c.post("/api/push/subscribe", {}, Origin=f"http://{c.host}")[0] == 403
    assert c.request("GET", "/", headers={"Origin": "https://evil.example"})[0] == 403
    for host in ("evil.example", f"127.0.0.1:{c.port}", f"box:{c.port}", MAGIC):
        c.host = host
        assert c.request("GET", "/")[0] == 403, host


def test_https_refuses_a_denied_peer(tmp_path, https):
    class Denied(Gate):
        allowed = False
    sup, _ = https(cfg_for(tmp_path), gate=Denied)
    assert tls_client(sup).request("GET", "/")[0] == 403


def test_a_plain_request_to_https_does_not_stop_it(tmp_path, https):
    sup, _ = https(cfg_for(tmp_path))
    plain = Client(sup.server.server_address[1])
    with pytest.raises((OSError, http.client.HTTPException)):
        plain.request("GET", "/")
    assert tls_client(sup).request("GET", "/")[0] == 200


def test_a_silent_client_does_not_block_the_handshake_of_others(tmp_path, https):
    sup, _ = https(cfg_for(tmp_path))
    with socket.create_connection(("127.0.0.1", sup.server.server_address[1])):
        assert tls_client(sup).request("GET", "/")[0] == 200


def test_the_live_stream_stays_open_over_https(tmp_path, https):
    sup, _ = https(cfg_for(tmp_path))
    sup.server.heartbeat_s = 0.1
    ctx = ssl.create_default_context()
    ctx.check_hostname, ctx.verify_mode = False, ssl.CERT_NONE
    port = sup.server.server_address[1]
    conn = http.client.HTTPSConnection("127.0.0.1", port, context=ctx, timeout=30)
    conn.request("GET", "/api/stream", headers={"Host": f"{MAGIC}:{port}"})
    r = conn.getresponse()
    assert r.status == 200
    seen = b""
    for _ in range(200):
        seen += r.fp.readline()
        if seen.count(b"\n\n") >= 4:          # the snapshot, then heartbeats
            break
    assert seen.count(b"\n\n") >= 4, seen
    conn.close()


def test_https_rebinds_when_the_address_changes(tmp_path, https):
    ips = ["127.0.0.1"]
    sup, _ = https(cfg_for(tmp_path), own=lambda: ips)
    first = sup.server
    ips[0] = "127.0.0.2"
    assert sup.poll()["state"] == "listening"
    assert sup.server is not first and sup.server.server_address[0] == "127.0.0.2"


def test_failing_cert_waits_with_the_reason_and_retries_hourly(tmp_path, https, monkeypatch,
                                                              no_unit):
    cfg = cfg_for(tmp_path)
    cert, now = Cert(fail=True), [0.0]
    sup, primary = https(cfg, cert=cert, clock=lambda: now[0])
    entry = sup.listener()
    assert sup.server is None and entry["state"] == "waiting"
    assert "HTTPS certificates not enabled" in entry["reason"]
    threading.Thread(target=primary.serve_forever, daemon=True).start()
    assert Client(primary.server_address[1]).request("GET", "/")[0] == 200
    DS.write_server_json(cfg, primary, listeners=[
        DS.listener_entry("local", primary, auth="local"), entry])
    assert "not enabled" in LC.read_server_record(cfg)["listeners"][1]["reason"]
    monkeypatch.setattr(LC, "record_live", lambda rec: True)
    out = nw(cfg, monkeypatch, "dashboard", "status")
    assert "not enabled" in next(x for x in out.splitlines() if x.startswith("push "))
    doc = json.loads(nw(cfg, monkeypatch, "dashboard", "status", "--json"))
    assert doc["push"]["secure_url"] is None and "not enabled" in doc["push"]["reason"]
    primary.shutdown()
    now[0] = 3599
    sup.poll()
    assert len(cert.calls) == 1
    cert.fail, now[0] = False, 3600
    assert sup.poll()["state"] == "listening"
    cert.fail, now[0] = True, 3600 + 86400                   # a failed daily refresh
    entry = sup.poll()
    assert entry["state"] == "listening" and "not enabled" in entry["reason"]
    assert tls_client(sup).request("GET", "/")[0] == 200


def test_https_waits_for_an_address_and_a_magic_name(tmp_path, https):
    ips, cert = [], Cert()
    sup, _ = https(cfg_for(tmp_path), cert=cert, own=lambda: ips)
    assert sup.listener()["reason"] == "logged out" and not cert.calls
    ips.append("127.0.0.1")
    assert sup.poll()["state"] == "listening"
    ips.clear()
    assert sup.poll()["state"] == "waiting" and sup.server is None

    class NoMagic(Gate):
        magic = None
    sup2, _ = https(cfg_for(tmp_path / "b"), gate=NoMagic)
    assert "MagicDNS" in sup2.listener()["reason"] and sup2.server is None


# ---- status and `push test` --------------------------------------------------------------------

def test_status_and_push_test(tmp_path, monkeypatch, no_unit):
    cfg = cfg_for(tmp_path)
    assert "no device" in nw(cfg, monkeypatch, "dashboard", "push", "test", code=1)
    a, b = Subscriber(ENDPOINT + "-a"), Subscriber(ENDPOINT + "-b")
    PS.add(cfg, a.flat(), "me@x", "phone")
    PS.add(cfg, b.flat(), "me@x", "tablet")
    codes = {a.endpoint: 201, b.endpoint: 201}
    sent = []
    monkeypatch.setattr(WP, "post", lambda url, h, body: sent.append(url) or codes[url])
    out = nw(cfg, monkeypatch, "dashboard", "push", "test")
    assert out.splitlines() == ["phone: HTTP 201", "tablet: HTTP 201"] and len(sent) == 2
    codes[b.endpoint] = 500
    out = nw(cfg, monkeypatch, "dashboard", "push", "test", code=1)
    assert out.splitlines() == ["phone: HTTP 201", "tablet: HTTP 500"]
    assert "SECRET" not in out and a.flat()["auth"] not in out
    doc = json.loads(nw(cfg, monkeypatch, "dashboard", "status", "--json"))["push"]
    assert doc["enabled"] is True and doc["subscriptions"] == 2 and doc["last_ok"]
    assert doc["secure_url"] is None and doc["reason"]
    assert "2 device(s)" in nw(cfg, monkeypatch, "dashboard", "status")


def test_https_same_origin_by_referer(tmp_path, https):
    sup, _ = https(cfg_for(tmp_path))
    c = tls_client(sup)
    body = {"endpoint": ENDPOINT}
    assert c.post("/api/push/unsubscribe", body, Origin=None,
                  Referer=f"https://{c.host}/")[0] == 200
    assert c.post("/api/push/unsubscribe", body, Origin=None,
                  Referer=f"http://{c.host}/")[0] == 403


def test_store_failures_answer_500(tmp_path, serve, monkeypatch):
    c = serve(cfg_for(tmp_path))

    def boom(*a, **k):
        raise OSError("disk full")
    monkeypatch.setattr(PS, "add", boom)
    status, doc = c.post("/api/push/subscribe", {"subscription": Subscriber().json()})
    assert status == 500 and "disk full" in doc["error"]
    monkeypatch.setattr(PS, "summary", boom)
    status, doc = c.get("/api/push/key")
    assert status == 500 and "disk full" in doc["error"]


def test_a_broken_subscription_file_reads_as_none(tmp_path):
    cfg = cfg_for(tmp_path)
    path = PS.push_dir(cfg) / "subscriptions.json"
    for text in ("{not json", '{"a": 1}', '[1, {"endpoint": 2}]'):
        path.write_text(text)
        assert PS.subscriptions(cfg) == []


@pytest.mark.parametrize("cert,reason", [
    (lambda argv: (_ for _ in ()).throw(subprocess.TimeoutExpired(argv, 90)), "TimeoutExpired"),
    (lambda argv: subprocess.CompletedProcess(argv, 0, "", ""), "cannot load the certificate")])
def test_other_cert_failures_wait_with_the_reason(tmp_path, https, cert, reason):
    sup, _ = https(cfg_for(tmp_path), cert=cert)
    assert sup.server is None and reason in sup.listener()["reason"]


def test_a_stopped_supervisor_does_not_bind_again(tmp_path, https):
    sup, _ = https(cfg_for(tmp_path))
    sup.stop()
    sup.poll()
    assert sup.server is None


def test_a_listening_https_url_reaches_status_and_the_page(tmp_path, https, monkeypatch,
                                                           no_unit):
    cfg = cfg_for(tmp_path)
    cert, now = Cert(), [0.0]
    sup, primary = https(cfg, cert=cert, clock=lambda: now[0])
    url = f"https://{MAGIC}:{sup.server.server_address[1]}"
    monkeypatch.setattr(LC, "record_live", lambda rec: True)

    def check(reason):
        DS.write_server_json(cfg, primary, listeners=[
            DS.listener_entry("local", primary, auth="local"), sup.listener()])
        push = json.loads(nw(cfg, monkeypatch, "dashboard", "status", "--json"))["push"]
        assert push["secure_url"] == url
        line = next(x for x in nw(cfg, monkeypatch, "dashboard", "status").splitlines()
                    if x.startswith("push "))
        doc = tls_client(sup).get("/api/push/key")[1]
        assert url in line and doc["secure_url"] == url
        if reason is None:
            assert push["reason"] is None and doc["reason"] is None
            assert "failed" not in line
        else:
            assert reason in push["reason"] and reason in doc["reason"] and reason in line

    check(None)
    cert.fail, now[0] = True, 86400                          # the daily refresh fails
    sup.poll()
    check("not enabled")
