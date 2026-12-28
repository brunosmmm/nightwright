"""Shared helpers for the SPEC-0836 push tests: a subscriber with its own keys, the decryption a
browser does, and a seeded data dir."""
import copy
import hashlib
import hmac
import os

import yaml
from click.testing import CliRunner
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from fixtures import dashboard_data as F
from nightwright.agentic.dashboard import webpush as WP
from nightwright.cli import cli

ENDPOINT = "https://fcm.googleapis.com/fcm/send/SECRET-TOKEN-1"


class Subscriber:
    def __init__(self, endpoint=ENDPOINT):
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.public = self.key.public_key().public_bytes(
            serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)
        self.auth = os.urandom(16)
        self.endpoint = endpoint

    def flat(self):
        return {"endpoint": self.endpoint, "p256dh": WP.b64u(self.public),
                "auth": WP.b64u(self.auth)}

    def json(self):
        f = self.flat()
        return {"endpoint": f["endpoint"], "keys": {"p256dh": f["p256dh"], "auth": f["auth"]}}

    def decrypt(self, body: bytes) -> bytes:
        def mac(k, d):
            return hmac.new(k, d, hashlib.sha256).digest()
        salt, n = body[:16], body[20]
        as_public, sealed = body[21:21 + n], body[21 + n:]
        shared = self.key.exchange(ec.ECDH(), WP.point(as_public))
        ikm = mac(mac(self.auth, shared), b"WebPush: info\0" + self.public + as_public + b"\x01")
        prk = mac(salt, ikm)
        plain = AESGCM(mac(prk, b"Content-Encoding: aes128gcm\0\x01")[:16]).decrypt(
            mac(prk, b"Content-Encoding: nonce\0\x01")[:12], sealed, None)
        assert plain.endswith(b"\x02")
        return plain[:-1]


def cfg_for(root, *, push=True, notify=None, escalations=None):
    """`data/` + `config/config.yaml` (also read by a subprocess `nw`). `push=None` leaves the
    `push` section out: the defaults."""
    agentic = {"lease_ttl_s": 120,
               "escalations": {"notify": "none", "auto_apply_after_s": 0, **(escalations or {})},
               "dashboard": {"notify": dict(notify or {}),
                             **({} if push is None else {"push": {"enabled": push}})}}
    (root / "data").mkdir(parents=True, exist_ok=True)
    (root / "config").mkdir(parents=True, exist_ok=True)
    (root / "config" / "config.yaml").write_text(yaml.safe_dump({"agentic": agentic}))
    cfg = F.make_cfg(root / "data", root / "config")
    cfg["agentic"] = copy.deepcopy(agentic)
    return cfg


def nw(cfg, monkeypatch, *args, code=0):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    r = CliRunner().invoke(cli, list(args))
    assert r.exit_code == code, r.output
    return r.output


def escalate(cfg, monkeypatch, cid, now):
    """A campaign parked `human_decision` with one open escalation, through the real CLI."""
    F._campaign(cfg, cid, "IMPLEMENTING", now)
    nw(cfg, monkeypatch, "queue", "escalate", "--yes", cid, "--question", "Ship it?",
       "--option", "resume", "--topic", "scope")
