"""SPEC-0414 / SPEC-0400 invariant 1 over HTTP: the running server writes nothing outside
`agentic/dashboard/`, and only the allowed files appear inside it (no `local.token`, SPEC-0428)."""
import http.client
import json

from fixtures.dashboard_data import ACTIVE, seed
from identity_fixtures import without_names_files
from test_dashboard_readonly import tree
from test_dashboard_serve_cli import dash, get, start, stop, wait_server, wait_loaded
from test_dashboard_snapshot import ledger_run_end
from waits import until
import pytest

pytestmark = pytest.mark.fast

ALLOWED = {"audit.jsonl", "audit.jsonl.1", "server.json", "server.lock",
           "secret",  # secret: SPEC-0434; server.lock: SPEC-0689
           "last-snapshot.json", "last-roadmap.json",  # SPEC-0705
           "ideas-build.json",  # SPEC-0715; SPEC-0797 builds it without a request
           "push"}  # SPEC-0836: the watcher's folder
PUSH_ALLOWED = {"watch.lock", "watch.json"}  # push off by default: no key, no subscriptions


def outside(data):
    return without_names_files({k: v for k, v in tree(data).items()
            if k != "agentic/dashboard" and not k.startswith("agentic/dashboard/")})


def raw(port, method, path, headers, body=None):
    c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    c.request(method, path, body=body, headers=headers)
    st = c.getresponse().status
    c.close()
    return st


@pytest.mark.integration
def test_server_writes_nothing_outside_its_directory(tmp_path):
    fx = seed(tmp_path)
    data = fx["data"]
    proc = start(fx, "--bind", "127.0.0.1:0")
    try:
        rec = wait_server(fx, proc)
        port = rec["port"]
        wait_loaded(port)           # SPEC-0692: the first build reads the link map
        auth = {"Authorization": "Bearer junk"}             # ignored on loopback (SPEC-0428)
        before = outside(data)

        def traffic():
            etag = None
            for i in range(100):
                c = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
                h = dict(auth) if i % 3 else {}
                if etag and i % 2:
                    h["If-None-Match"] = etag
                c.request("GET", "/api/snapshot", headers=h)
                r = c.getresponse()
                r.read()
                etag = r.getheader("ETag")
                c.close()
            assert get(port)[0] == 200                               # no credential needed
            assert raw(port, "GET", "/api/snapshot", {}, b"abc") == 413     # body_on_get
            assert raw(port, "GET", "/api/snapshot", {**auth, "Origin": "http://evil.example"}) == 403
            assert raw(port, "GET", "/api/snapshot", {**auth, "Host": "evil.example"}) == 403
            assert raw(port, "POST", "/api/snapshot", auth) == 405

        traffic()
        # SPEC-0797: wait for the startup build, so the checks below cover what it wrote
        assert until(lambda: (dash(fx) / "ideas-build.json").exists(), timeout=60)
        assert outside(data) == before
        ledger_run_end(fx["cfg"], ACTIVE, 0.9)                       # a queue-side write
        before = outside(data)
        # the snapshot rebuilds on the next read after refresh_s; keep reading until it has
        first = json.loads(get(port)[1])["rev"]
        assert until(lambda: json.loads(get(port)[1])["rev"] != first, timeout=30)
        traffic()
        assert outside(data) == before
        assert {p.name for p in dash(fx).iterdir()} <= ALLOWED
        reasons = {json.loads(x)["reason"]
                   for x in (dash(fx) / "audit.jsonl").read_text().splitlines()}
        assert reasons == {"body_on_get", "bad_origin", "bad_host", "method_not_allowed"}
    finally:
        stop(proc)
    assert {p.name for p in dash(fx).iterdir()} <= ALLOWED - {"server.json"}
    assert {p.name for p in (dash(fx) / "push").glob("*")} <= PUSH_ALLOWED
