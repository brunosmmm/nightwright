"""SPEC-0836: Web Push sending: RFC 8291 (`aes128gcm`) payload encryption and RFC 8292 (VAPID,
ES256). Only push code imports this module, so `cryptography` is loaded only for push."""
from __future__ import annotations

import base64
import hashlib
import hmac
import http.client
import json
import os
import tempfile
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

VAPID_NAME = "vapid.pem"
TTL_S = 86400
SEND_TIMEOUT_S = 10
JWT_LIFE_S = 12 * 3600
_POINT = (serialization.Encoding.X962, serialization.PublicFormat.UncompressedPoint)


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def unb64u(text: str) -> bytes:
    """`ValueError` for anything that is not base64url."""
    if not isinstance(text, str):
        raise ValueError("not a base64url string")
    t = text.rstrip("=")
    if not t or not all(c.isascii() and (c.isalnum() or c in "-_") for c in t):
        raise ValueError("not a base64url string")
    return base64.urlsafe_b64decode(t + "=" * (-len(t) % 4))


def point(raw: bytes) -> ec.EllipticCurvePublicKey:
    """The P-256 public key for an uncompressed point; `ValueError` when it is not one."""
    if len(raw) != 65 or raw[0] != 4:
        raise ValueError("not an uncompressed P-256 point")
    return ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), raw)


def vapid_key(directory) -> ec.EllipticCurvePrivateKey:
    """`<dir>/vapid.pem` (mode 0600), created on first use. A concurrent creator wins."""
    path = os.path.join(os.fspath(directory), VAPID_NAME)
    if not os.path.exists(path):
        pem = ec.generate_private_key(ec.SECP256R1()).private_bytes(
            serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
            serialization.NoEncryption())
        # a file of its own: the server's threads and the watcher may all be first
        fd, tmp = tempfile.mkstemp(dir=os.fspath(directory), suffix=".tmp")     # 0600
        try:
            os.write(fd, pem)
        finally:
            os.close(fd)
        try:
            os.link(tmp, path)              # whole or not at all, and never over another key
        except FileExistsError:
            pass
        finally:
            os.unlink(tmp)
    with open(path, "rb") as f:
        return serialization.load_pem_private_key(f.read(), password=None)


def public_key_b64(key) -> str:
    return b64u(key.public_key().public_bytes(*_POINT))


def _hmac(key: bytes, data: bytes) -> bytes:
    return hmac.new(key, data, hashlib.sha256).digest()


def encrypt(plaintext: bytes, ua_public: bytes, auth: bytes, *, as_private=None,
            salt: bytes | None = None) -> bytes:
    """The `aes128gcm` request body for one subscriber (RFC 8291). `as_private` and `salt` are
    fresh per message; tests pass the RFC's."""
    as_private = as_private or ec.generate_private_key(ec.SECP256R1())
    salt = os.urandom(16) if salt is None else salt
    as_public = as_private.public_key().public_bytes(*_POINT)
    shared = as_private.exchange(ec.ECDH(), point(ua_public))
    ikm = _hmac(_hmac(auth, shared), b"WebPush: info\0" + ua_public + as_public + b"\x01")
    prk = _hmac(salt, ikm)
    cek = _hmac(prk, b"Content-Encoding: aes128gcm\0\x01")[:16]
    nonce = _hmac(prk, b"Content-Encoding: nonce\0\x01")[:12]
    sealed = AESGCM(cek).encrypt(nonce, plaintext + b"\x02", None)     # 0x02: the last record
    return salt + (4096).to_bytes(4, "big") + bytes([len(as_public)]) + as_public + sealed


def vapid_header(endpoint: str, key, contact: str, *, now=None) -> str:
    u = urlsplit(endpoint)
    now = int(time.time() if now is None else now)
    head = {"typ": "JWT", "alg": "ES256"}
    claims = {"aud": f"{u.scheme}://{u.netloc}", "exp": now + JWT_LIFE_S, "sub": contact}
    signed = ".".join(b64u(json.dumps(x, separators=(",", ":")).encode()) for x in (head, claims))
    r, s = utils.decode_dss_signature(key.sign(signed.encode("ascii"), ec.ECDSA(hashes.SHA256())))
    sig = b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
    return f"vapid t={signed}.{sig}, k={public_key_b64(key)}"


def post(url: str, headers: dict, body: bytes) -> int:
    """POST and return the status. `http.client` never follows a redirect."""
    u = urlsplit(url)
    cls = http.client.HTTPSConnection if u.scheme == "https" else http.client.HTTPConnection
    conn = cls(u.hostname, u.port, timeout=SEND_TIMEOUT_S)
    try:
        conn.request("POST", (u.path or "/") + (f"?{u.query}" if u.query else ""),
                     body=body, headers=headers)
        return conn.getresponse().status
    finally:
        conn.close()


def send(sub: dict, payload: dict, key, contact: str, *, poster=None,
         topic: str | None = "nightwright") -> int:
    """Encrypt `payload` for one stored subscription and POST it; returns the HTTP status. A push
    service replaces an undelivered push with a later one of the same `topic`; `None` sends no
    `Topic` header."""
    body = encrypt(json.dumps(payload, separators=(",", ":")).encode(),
                   unb64u(sub["p256dh"]), unb64u(sub["auth"]))
    headers = {"TTL": str(TTL_S), "Urgency": "high",
               "Content-Encoding": "aes128gcm", "Content-Type": "application/octet-stream",
               "Authorization": vapid_header(sub["endpoint"], key, contact)}
    if topic is not None:
        headers["Topic"] = topic
    return (poster or post)(sub["endpoint"], headers, body)
