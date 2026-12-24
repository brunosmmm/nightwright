"""What the servers and their clients share (SPEC-0521): socket limits, token hashing and the
rule for which address may be served without TLS. Imports nothing from nightwright; stdlib only."""
from __future__ import annotations

import hashlib
import ipaddress

HANDLER_TIMEOUT_S = 60.0            # a connection silent this long (handshake, request) is closed
MAX_BODY_BYTES = 4 << 20            # a frames batch (and any other JSON body)
TAILSCALE_NETS = (ipaddress.ip_network("100.64.0.0/10"),
                  ipaddress.ip_network("fd7a:115c:a1e0::/48"))


def token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def check_bind(host: str, tls: bool) -> str | None:
    """Why `host` may not be bound, else None: without TLS only loopback and the Tailscale
    ranges; a wildcard address never without TLS."""
    if tls:
        return None
    if host == "localhost":
        return None
    try:
        ip = ipaddress.ip_address(host.strip("[]"))
    except ValueError:
        return f"{host!r} is not an IP address; without TLS bind a loopback or Tailscale address"
    if ip.is_unspecified:
        return f"{host} is a wildcard bind; it needs --tls-cert/--tls-key"
    if ip.is_loopback or any(ip.version == n.version and ip in n for n in TAILSCALE_NETS):
        return None
    return (f"{host} is neither loopback nor Tailscale (100.64.0.0/10, fd7a:115c:a1e0::/48); "
            "it needs --tls-cert/--tls-key")


def split_bind(bind: str) -> tuple[str, int]:
    host, sep, port = bind.rpartition(":")
    if not sep or not port.isdigit():
        raise ValueError(f"--bind {bind!r} is not ADDR:PORT")
    return host.strip("[]"), int(port)
