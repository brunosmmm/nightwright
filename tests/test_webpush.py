"""SPEC-0836: Web Push encryption (RFC 8291), VAPID (RFC 8292) and the subscription store."""
import http.server
import json
import stat
import threading
import time
from concurrent.futures import ThreadPoolExecutor

import pytest
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric import ec, utils

from nightwright.agentic.dashboard import push_store as PS
from nightwright.agentic.dashboard import webpush as WP
from push_support import ENDPOINT, Subscriber, cfg_for

pytestmark = pytest.mark.fast


def test_rfc8291_section_5_example():
    private = ec.derive_private_key(
        int.from_bytes(WP.unb64u("yfWPiYE-n46HLnH0KqZOF1fJJU3MYrct3AELtAQ-oRw"), "big"),
        ec.SECP256R1())
    body = WP.encrypt(
        b"When I grow up, I want to be a watermelon",
        WP.unb64u("BCVxsr7N_eNgVRqvHtD0zTZsEc6-VV-JvLexhqUzORcxaOzi6-AYWXvTBHm4bjyPjs7Vd8pZGH6SRp"
                  "kNtoIAiw4"),
        WP.unb64u("BTBZMqHH6r4Tts7J_aSIgg"), as_private=private,
        salt=WP.unb64u("DGv6ra1nlYgDCS1FRnbzlw"))
    assert WP.b64u(body) == (
        "DGv6ra1nlYgDCS1FRnbzlwAAEABBBP4z9KsN6nGRTbVYI_c7VJSPQTBtkgcy27mlmlMoZIIgDll6e3vCYLocInmY"
        "WAmS6TlzAC8wEqKK6PBru3jl7A_yl95bQpu6cVPTpK4Mqgkf1CXztLVBSt2Ks3oZwbuwXPXLWyouBWLVWGNWQex"
        "SgSxsj_Qulcy4a-fN")


@pytest.mark.parametrize("topic", [None, "other"])
def test_send_topic(tmp_path, topic):
    sent = []
    WP.send(Subscriber().flat(), {"v": 1, "mail": 1}, WP.vapid_key(tmp_path),
            "mailto:x@example.com", topic=topic,
            poster=lambda url, h, b: sent.append(h) or 201)
    assert sent[0].get("Topic") == topic and ("Topic" in sent[0]) is (topic is not None)


def test_send_body_headers_and_vapid_jwt(tmp_path):
    sub, key, sent = Subscriber(), WP.vapid_key(tmp_path), []
    payload = {"v": 1, "waiting": 2, "stuck": True}
    status = WP.send(sub.flat(), payload, key, "mailto:x@example.com",
                     poster=lambda url, h, b: sent.append((url, h, b)) or 201)
    (url, headers, body), = sent
    assert status == 201 and url == ENDPOINT
    assert json.loads(sub.decrypt(body)) == payload
    assert {k: headers[k] for k in ("TTL", "Urgency", "Topic", "Content-Encoding")} == {
        "TTL": "86400", "Urgency": "high", "Topic": "nightwright",
        "Content-Encoding": "aes128gcm"}
    t, k = headers["Authorization"].removeprefix("vapid t=").split(", k=")
    head, claims, sig = t.split(".")
    raw = WP.unb64u(sig)
    WP.point(WP.unb64u(k)).verify(
        utils.encode_dss_signature(int.from_bytes(raw[:32], "big"),
                                   int.from_bytes(raw[32:], "big")),
        f"{head}.{claims}".encode(), ec.ECDSA(hashes.SHA256()))
    assert k == WP.public_key_b64(key)
    assert json.loads(WP.unb64u(head)) == {"typ": "JWT", "alg": "ES256"}
    c = json.loads(WP.unb64u(claims))
    assert c["aud"] == "https://fcm.googleapis.com" and c["sub"] == "mailto:x@example.com"
    assert time.time() < c["exp"] < time.time() + 86400


def test_key_and_file_modes_and_key_is_kept(tmp_path):
    cfg = cfg_for(tmp_path)
    d = PS.push_dir(cfg)
    first = WP.public_key_b64(WP.vapid_key(d))
    assert WP.public_key_b64(WP.vapid_key(d)) == first
    PS.add(cfg, Subscriber().flat(), "me@x", "phone")
    assert stat.S_IMODE(d.stat().st_mode) == 0o700
    for name in ("vapid.pem", "subscriptions.json"):
        assert stat.S_IMODE((d / name).stat().st_mode) == 0o600
    row, = PS.subscriptions(cfg)
    assert set(row) == {"endpoint", "p256dh", "auth", "login", "node", "created", "last_ok",
                        "last_error"}


@pytest.mark.parametrize("status,kept", [(404, False), (410, False), (500, True), (403, True),
                                         (301, True), (None, True), (201, True)])
def test_send_all_prunes_only_gone_subscriptions(tmp_path, status, kept):
    cfg = cfg_for(tmp_path)
    PS.add(cfg, Subscriber().flat(), "me@x", "phone")

    def post(url, headers, body):
        if status is None:
            raise TimeoutError(url)
        return status
    result, = PS.send_all(cfg, {"v": 1}, poster=post)
    assert "SECRET" not in json.dumps(result)
    assert result["ok"] is (status == 201)
    rows = PS.subscriptions(cfg)
    assert bool(rows) is kept
    if kept:
        assert bool(rows[0]["last_ok"]) is (status == 201)
        assert bool(rows[0]["last_error"]) is (status != 201)


def test_send_all_disabled_or_empty_sends_nothing(tmp_path):
    off, on = cfg_for(tmp_path / "a", push=False), cfg_for(tmp_path / "b")
    PS.add(off, Subscriber().flat(), "me@x", "phone")

    def post(*_):
        raise AssertionError("sent")
    assert PS.send_all(off, {"v": 1}, poster=post) == []
    assert PS.send_all(on, {"v": 1}, poster=post) == []
    assert len(PS.subscriptions(off)) == 1


def test_concurrent_first_use_makes_one_key(tmp_path):
    with ThreadPoolExecutor(8) as pool:
        keys = list(pool.map(lambda _: WP.public_key_b64(WP.vapid_key(tmp_path)), range(32)))
    assert len(set(keys)) == 1
    assert [p.name for p in tmp_path.iterdir()] == ["vapid.pem"]


def test_post_returns_a_redirect_without_following_it():
    paths = []

    class Redirect(http.server.BaseHTTPRequestHandler):
        def do_POST(self):
            paths.append(self.path)
            self.rfile.read(int(self.headers["Content-Length"]))
            self.send_response(302)
            self.send_header("Location", "/elsewhere")
            self.send_header("Content-Length", "0")
            self.end_headers()

        do_GET = do_POST

        def log_message(self, *a):
            pass

    srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Redirect)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        url = f"http://127.0.0.1:{srv.server_address[1]}/push/1?k=v"
        assert WP.post(url, {}, b"x") == 302
    finally:
        srv.shutdown()
        srv.server_close()
    assert paths == ["/push/1?k=v"]
