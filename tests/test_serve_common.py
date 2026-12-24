"""SPEC-0521: the helpers the servers share, moved out of the retired pull-worker API."""
from __future__ import annotations

import hashlib

import pytest

from nightwright.agentic import serve_common as SC

pytestmark = pytest.mark.fast


@pytest.mark.parametrize("host,plain_ok", [
    ("127.0.0.1", True), ("::1", True), ("[::1]", True), ("localhost", True),       # loopback
    ("100.64.0.1", True), ("100.127.255.254", True), ("fd7a:115c:a1e0::1", True),   # Tailscale
    ("0.0.0.0", False), ("::", False),                                              # wildcard
    ("8.8.8.8", False), ("192.168.1.10", False), ("100.128.0.1", False),            # public
    ("fd7a:115c:a1e1::1", False), ("example.com", False)])
def test_check_bind_with_and_without_tls(host, plain_ok):
    assert (SC.check_bind(host, tls=False) is None) is plain_ok
    assert SC.check_bind(host, tls=True) is None


@pytest.mark.parametrize("bind,expected", [
    ("127.0.0.1:8792", ("127.0.0.1", 8792)), ("[::1]:0", ("::1", 0)),
    ("0.0.0.0:80", ("0.0.0.0", 80))])
def test_split_bind(bind, expected):
    assert SC.split_bind(bind) == expected


@pytest.mark.parametrize("bind", ["127.0.0.1", "127.0.0.1:", "host:http", "8792"])
def test_split_bind_refuses_what_is_not_addr_port(bind):
    with pytest.raises(ValueError, match="not ADDR:PORT"):
        SC.split_bind(bind)


def test_token_hash_is_the_sha256_hex_of_the_token():
    assert SC.token_hash("t\u00f6ken") == hashlib.sha256("t\u00f6ken".encode("utf-8")).hexdigest()
