"""The dashboard HTTP server: `nw serve --dashboard`.

- SPEC-0414 (superseded by SPEC-0428 for auth): a stdlib `ThreadingHTTPServer`, the bind gate,
  refusals audited, `GET /api/snapshot` from the shared `SnapshotCache` with an ETag.
- SPEC-0418: the phone page (`GET /`, `/app.js`, `/app.css` via `assets.ROUTES`).
- SPEC-0428: no credential on a loopback bind; a strict `Host` allowlist and `Origin` check on
  every request; on a tailnet bind every request passes the whois `Gate` first; writes need JSON,
  same-origin and the per-page CSRF value embedded in `/`; no CORS header is ever sent.
- SPEC-0402: `GET /api/stream`, the shared snapshot over Server-Sent Events.
- SPEC-0429: `POST /api/escalations/<id>/plan|answer` through `escalations.plan_answer` /
  `apply_answer` (`answers`), audited.
- SPEC-0434: the CSRF / plan-token secret persists under `agentic/dashboard/secret`, so a page
  outlives a restart; a successful answer expires the snapshot cache's watermark check.
- SPEC-0635: `GET /api/roadmap` from the roadmap cache beside the snapshot cache.
- SPEC-0903: `GET /api/system` (`system_doc`), cached the same way, built off the request.
- SPEC-0715: `GET /api/ideas`, `/api/ideas/<IDEA-N>` and `/api/ideas/search` from the ideas cache.
- SPEC-0637: `POST /api/roadmap/<SPEC-NNNN>/plan|apply` (`roadmap_actions`), audited.
- SPEC-0712: `POST /api/ideas/<IDEA-n>/plan|apply` (`idea_actions`), audited.
- SPEC-0799: `POST /api/order/<result id>/plan|apply` (`suggestion_actions`), audited.
- SPEC-0802: `POST /api/queue-order/plan|apply` (`queue_order_actions`), audited.
- SPEC-0974: `POST /api/tuning/<id>/plan|apply` (`tuning_actions`), audited.
- SPEC-0894: `POST /api/care/<IDEA-n>/plan|apply` (`care_actions`), audited.
- SPEC-0965: `GET /api/story` and `POST /api/story/visit|write|hide` (`..stories`); the GET adds
  each project's color slot (SPEC-0970).
- SPEC-0614: `GET /api/flow/aggregate`, the flow across campaigns (`aggregate.py`, lazy).
- SPEC-0994: `GET /api/attachments/<sha256>`, one stored picture, as an image and nothing else.
- SPEC-0430: `GET /api/campaigns/<cid>` and the live run tail `GET /api/campaigns/<cid>/tail`.
- SPEC-0432: the default bind `auto[:PORT]`, one process with a loopback listener (mode `local`)
  and, whenever this host has a tailnet address, a tailnet listener (mode `whois`) kept by
  `TailnetSupervisor`. Both share the snapshot cache, the stream hub and the CSRF secret; the
  auth mode belongs to the listening socket, never to a request header.

- SPEC-0855: `POST /api/ntfy/answer` (`ntfy_buttons`), tailnet listeners only: a button of a
  phone notification, its one-time code in place of the CSRF value; audited.
- SPEC-0836: `GET /api/push/key`, `POST /api/push/subscribe|unsubscribe`, audited; the HTTPS
  listener is `https.py`, the watcher that sends is `watch.py`.

The queue-side writes are `escalations.apply_answer`, a parked campaign's resume / abandon
(SPEC-0629), the roadmap's `queue.apply_add` (SPEC-0637), an idea's `queue.apply_add_idea`
(SPEC-0712) and mail from the human; the server's own files live under `agentic/dashboard/` (`audit.jsonl`, `server.json`). Not imported by any queue-side module."""
from __future__ import annotations

import contextlib
import http.server
import json
import os
import re
import socket
import sys
import threading
import time
from urllib.parse import parse_qs, unquote, urlsplit

from ... import project_colors as PC
from .. import attachments as ATT
from .. import stories as STORY
from . import answers as ANS
from . import assets as AS
from . import auth as A
from . import audit as AU
from . import campaign as CP
from . import dashboard_dir, push_settings, settings
from . import identity_doc as ID
from . import ideas as IDEAS
from . import lifecycle as LC
from . import ntfy_buttons as NB
from . import push_store as PS
from . import roadmap as ROAD
from . import system_doc as SYS
from . import work_suggestions as WS
from . import stream as ST
from . import livecfg
from .snapshot import Loading, serving_cache

DEFAULT_BIND = f"127.0.0.1:{A.DEFAULT_PORT}"
HANDLER_TIMEOUT_S = 30.0            # a connection silent this long is closed (tests patch it)
DRAIN_MAX = 64 * 1024               # a refused request's body is read (and dropped) up to this
POST_MAX = 16 * 1024                # a write's JSON body (SPEC-0429)
DEFAULT_TAIL_POLL_S = 1.0
_ESC_ROUTE = re.compile(r"^/api/escalations/([^/]+)/(plan|answer)$")
_ACT_ROUTE = re.compile(r"^/api/campaigns/([^/]+)/(plan|apply)$")      # SPEC-0629
_ROAD_ROUTE = re.compile(r"^/api/roadmap/([^/]+)/(plan|apply)$")       # SPEC-0637
_ORDER_ROUTE = re.compile(r"^/api/order/([0-9a-f]{12})/(plan|apply)$")    # SPEC-0799
_QUEUE_ORDER_ROUTE = re.compile(r"^/api/queue-order/(plan|apply)$")    # SPEC-0802
_TUNING_ROUTE = re.compile(r"^/api/tuning/(tn-[0-9a-f]{8})/(plan|apply)$")   # SPEC-0974
_SUGGEST_ROUTE = re.compile(r"^/api/suggest/([A-Za-z0-9._-]{1,80})/(plan|apply)$")  # SPEC-0870
_IDEA_ROUTE = re.compile(r"^/api/ideas/(IDEA-\d+)/(plan|apply)$")     # SPEC-0712
_CARE_ROUTE = re.compile(r"^/api/care/(IDEA-\d+)/(plan|apply)$")     # SPEC-0894
_STORY_POSTS = ("/api/story/visit", "/api/story/write", "/api/story/hide")     # SPEC-0965
_PICTURE_ROUTE = re.compile(r"^/api/attachments/([^/]+)$")              # SPEC-0994
_PICTURE_CSP = "default-src 'none'; sandbox"
_CAMPAIGN_ROUTE = re.compile(r"^/api/campaigns/([^/]+)(/tail)?$")


def tail_poll_s(cfg) -> float:
    """`agentic.dashboard.tail_poll_s` (SPEC-0430); anything but a number in (0, 60] is 1.0."""
    ag = cfg.get("agentic")
    raw = ag.get("dashboard") if isinstance(ag, dict) else None
    v = raw.get("tail_poll_s") if isinstance(raw, dict) else None
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= 60
    return float(v) if ok else DEFAULT_TAIL_POLL_S


class DashboardServer(http.server.ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    scheme = "http"                             # `Origin` must match (SPEC-0836: `https.py`)

    def __init__(self, cfg, addr, cache, *, mode=None, gate=None, peer=None, hub=None,
                 csrf=None):
        self.cfg, self.cache = cfg, cache
        self.roadmap = ROAD.beside(cfg, cache)      # SPEC-0635
        self.ideas = IDEAS.beside(cfg, cache)       # SPEC-0715
        self.system = SYS.beside(cfg, cache)        # SPEC-0903
        self.records = ID.Records()                 # SPEC-0755
        self.mode = mode or A.bind_mode(addr[0])
        if self.mode not in ("local", "whois"):
            raise ValueError(f"unknown auth mode {self.mode!r}")
        if self.mode == "local" and A.bind_mode(addr[0]) != "local":
            # SPEC-0432: no-login serving only ever on a loopback socket
            raise ValueError(f"auth mode local needs a loopback address, not {addr[0]}")
        self.gate = None
        if self.mode == "whois":
            self.gate = gate or A.Gate(
                allowed_logins=lambda: settings(cfg)["allowed_logins"])
        self.peer = peer or (lambda address: address)   # test seam: never set by the CLI
        # SPEC-0428 secret, shared by both listeners (0432); `make_server` passes the persisted
        # one (SPEC-0434), a bare server keeps a random per-instance one
        self.csrf = csrf or A.Csrf()
        self.serializations = 0                 # body encodings; the body is cached by `rev`
        self._own_hub = hub is None             # a shared hub (SPEC-0432) outlives this socket
        self.hub = hub or ST.Hub(cache, ST.SlotPool(lambda: ST.max_clients(cfg)))
        self.closed = threading.Event()         # set by server_close: open streams end
        self._conns: set = set()
        self._conns_lock = threading.Lock()
        self.heartbeat_s = ST.HEARTBEAT_S       # stream knobs: tests inject shorter ones
        self.send_timeout_s = ST.SEND_TIMEOUT_S
        self._tail_poll_s = None                # set by tests; else from `cfg` (SPEC-0871)
        # re-run every heartbeat_s on an open stream: on a tailnet bind the whois gate (through
        # its per-peer cache), so a revoked device loses its stream (SPEC-0402 Decision 3)
        self.stream_auth_ok = lambda handler: handler.identity(audit=False) is not None
        self._body = self._body_stamp = None
        self._body_lock = threading.Lock()
        if ":" in addr[0]:
            self.address_family = socket.AF_INET6
        super().__init__(addr, _Handler)
        magic = self.gate.magic_name() if self.gate is not None else None
        self.hosts = A.host_values(addr[0], self.server_address[1], self.mode, magic)

    @property
    def tail_poll_s(self) -> float:
        return tail_poll_s(self.cfg) if self._tail_poll_s is None else self._tail_poll_s

    @tail_poll_s.setter
    def tail_poll_s(self, value):
        self._tail_poll_s = value

    def check_config(self) -> None:
        """SPEC-0871: apply a changed `config.yaml` before the request is answered."""
        live = getattr(self.cache, "live", None)
        if live is not None:
            live.check()

    def finish_request(self, request, client_address):
        request.settimeout(HANDLER_TIMEOUT_S)
        super().finish_request(request, client_address)

    def handle_error(self, request, client_address):
        """A peer that resets or drops its connection is not an error worth a traceback."""
        if not isinstance(sys.exc_info()[1], OSError):
            super().handle_error(request, client_address)

    def process_request(self, request, client_address):
        with self._conns_lock:
            self._conns.add(request)
        super().process_request(request, client_address)

    def shutdown_request(self, request):
        with self._conns_lock:
            self._conns.discard(request)
        super().shutdown_request(request)

    def server_close(self):
        """Close the listening socket and every open connection on it (streams end); the hub
        too unless it is shared."""
        self.closed.set()
        if self._own_hub:
            self.hub.close()
        super().server_close()
        with self._conns_lock:
            conns = list(self._conns)
        for c in conns:
            with contextlib.suppress(OSError):
                c.shutdown(socket.SHUT_RDWR)

    def client_count(self) -> int:
        """Open live streams (snapshot and tail; `server.json` `clients`)."""
        return self.hub.pool.used

    def snapshot_body(self) -> tuple[str, bytes]:
        """`(rev, JSON bytes)` of the current snapshot; encoded once per `rev`."""
        return self.encode(self.cache.peek())

    def encode(self, doc: dict) -> tuple[str, bytes]:
        rev = doc["rev"]
        stamp = getattr(doc, "stamp", None)
        with self._body_lock:
            if self._body is None or self._body[0] != rev or self._body_stamp != stamp:
                self._body, self._body_stamp = (rev, json.dumps(doc).encode("utf-8")), stamp
                self.serializations += 1
            return self._body


def make_server(cfg, bind: str | None = None, *, cache=None, own=None, mode=None, gate=None,
                peer=None, hub=None, csrf=None) -> DashboardServer:
    """The server, bound (not yet serving). `BindRefused` for a refused bind, `TailnetMissing`
    when the bind needs a tailnet this host lacks; the bind `OSError` propagates. Test seams,
    never passed by `serve_cmd`: `cache` (a `SnapshotCache` with an injected clock or builder),
    `own` (replaces `auth.own_tailnet_ips`), `gate` / `peer` (with `mode="whois"`: run the whois
    mode on a loopback socket with a fake gate and an injected peer address). `serve_cmd` passes
    `mode="local"` for the loopback half of an `auto` bind (refused on any other address). `hub` / `csrf` are shared
    with the tailnet listener of an `auto` bind (SPEC-0432)."""
    host, port = A.resolve_bind(bind or DEFAULT_BIND, own_fn=own or A.own_tailnet_ips)
    d = dashboard_dir(cfg)
    if csrf is None:                            # SPEC-0434: a secret that survives restarts
        csrf = A.Csrf(A.load_secret(d))
    return DashboardServer(cfg, (host, port), cache or serving_cache(cfg), mode=mode,
                           gate=gate, peer=peer, hub=hub, csrf=csrf)


def _etag_matches(header: str | None, rev: str) -> bool:
    for tag in (header or "").split(","):
        tag = tag.strip()
        if tag == "*":
            return True
        if tag.startswith("W/"):
            tag = tag[2:]
        if tag == f'"{rev}"':
            return True
    return False


def _accepts_gzip(header: str | None) -> bool:
    for part in (header or "").lower().split(","):
        coding, _, params = part.partition(";")
        if coding.strip() == "gzip":
            return params.replace(" ", "") not in ("q=0", "q=0.0", "q=0.00", "q=0.000")
    return False


class _Handler(http.server.BaseHTTPRequestHandler):
    server: DashboardServer
    protocol_version = "HTTP/1.1"
    timeout = HANDLER_TIMEOUT_S

    def setup(self):
        self.timeout = HANDLER_TIMEOUT_S        # read at connection time, so tests can patch it
        self._who = None
        super().setup()

    def log_message(self, fmt, *args):
        if os.environ.get("NW_SERVE_LOG"):
            super().log_message(fmt, *args)

    def _send(self, status, body=None, *, headers=(), ctype="application/json", raw=None):
        data = raw if raw is not None else (b"" if body is None else
                                            json.dumps(body).encode("utf-8"))
        self.send_response(status)
        if data:
            self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("X-Content-Type-Options", "nosniff")
        if not any(k == "Cache-Control" for k, _ in headers):
            self.send_header("Cache-Control", "no-cache")
        for k, v in headers:
            self.send_header(k, v)
        if self.close_connection:
            self.send_header("Connection", "close")
        self.end_headers()
        if data and self.command != "HEAD":
            self.wfile.write(data)

    def _who_fields(self) -> dict:
        return self._who.audit() if self._who is not None else {}

    def _refuse(self, status, reason, error, headers=(), **extra):
        who = self._who_fields() or {"node_ip": self.server.peer(self.client_address[0])}
        if extra.keys() & {"esc_id", "campaign", "idea_id"}:    # a refused write: its result too
            extra.setdefault("result", str(status))
        AU.audit(self.server.cfg, reason=reason, status=status, method=self.command,
                 path=self.path, user_agent=self.headers.get("User-Agent"), **who, **extra)
        self._send(status, {"error": error, "reason": reason}, headers=headers)

    def _body_len(self):
        """Declared body size (0 for none); None when it cannot be read (chunked, malformed)."""
        if self.headers.get("Transfer-Encoding") is not None:
            return None
        raw = self.headers.get("Content-Length")
        if raw is None:
            return 0
        # over 18 digits is far beyond any body we read (and int() of 4300+ digits raises)
        return int(raw) if raw.isascii() and raw.isdigit() and len(raw) <= 18 else None

    # ---- identity (SPEC-0428) ------------------------------------------------------------

    def identity(self, *, audit: bool = True):
        """The caller's `Identity`: `local` on a loopback bind; on a tailnet bind the whois
        verdict for the peer (cached by the gate). None, audited, when the gate denies."""
        srv = self.server
        peer = srv.peer(self.client_address[0])
        if srv.mode == "local":
            return ANS.Identity("local", "local", peer)
        v = srv.gate.check(peer)
        if not v.allowed:
            if audit:
                AU.audit(srv.cfg, reason=v.reason, status=403, method=self.command,
                         path=self.path, user_agent=self.headers.get("User-Agent"),
                         login=v.login, node=v.node, node_ip=v.node_ip or peer)
            return None
        return ANS.Identity(v.login, v.node, v.node_ip or peer)

    # ---- dispatch ------------------------------------------------------------------------

    def _handle(self):
        self.server.check_config()              # before the identity gate (SPEC-0871)
        method = self.command
        n = self._body_len()
        body = b""
        if n is None or n > (POST_MAX if method == "POST" else DRAIN_MAX):
            self.close_connection = True        # a body we will not read
        elif n:
            with contextlib.suppress(OSError):
                body = self.rfile.read(n)       # no unread bytes behind the response
        why = A.check_host_origin(self.headers, self.server.hosts, self.server.scheme)
        if why:
            return self._refuse(403, why, "bad host or origin")
        self._who = self.identity()
        if self._who is None:
            return self._send(403, {"error": "this device is not allowed", "reason": "identity"})
        parts = urlsplit(self.path)
        path = parts.path
        # http.server folds a leading `//` into `/`; the request as sent is not a route
        sent = self.requestline.split(" ")[1:2]
        if sent and sent[0].startswith("//"):
            return self._send(404, {"error": "not found"})
        m = _ESC_ROUTE.match(path)
        if m:
            if method != "POST":
                return self._refuse(405, "method_not_allowed", "method not allowed",
                                    headers=[("Allow", "POST")])
            return self._post_answer(m.group(1), m.group(2), n, body)
        m = _ACT_ROUTE.match(path)
        if m:
            if method != "POST":
                return self._refuse(405, "method_not_allowed", "method not allowed",
                                    headers=[("Allow", "POST")])
            return self._post_answer(m.group(1), m.group(2), n, body, campaign=True)
        m = _ROAD_ROUTE.match(path)
        if m:
            if method != "POST":
                return self._refuse(405, "method_not_allowed", "method not allowed",
                                    headers=[("Allow", "POST")])
            return self._post_answer(m.group(1), m.group(2), n, body, roadmap=True)
        m = _ORDER_ROUTE.match(path)
        if m:
            if method != "POST":
                return self._refuse(405, "method_not_allowed", "method not allowed",
                                    headers=[("Allow", "POST")])
            return self._post_answer(m.group(1), m.group(2), n, body, order=True)
        m = _QUEUE_ORDER_ROUTE.match(path)
        if m:
            if method != "POST":
                return self._refuse(405, "method_not_allowed", "method not allowed",
                                    headers=[("Allow", "POST")])
            return self._post_answer("queue", m.group(1), n, body, queue_order=True)
        m = _TUNING_ROUTE.match(path)
        if m:
            if method != "POST":
                return self._refuse(405, "method_not_allowed", "method not allowed",
                                    headers=[("Allow", "POST")])
            return self._post_answer(m.group(1), m.group(2), n, body, tuning=True)
        m = _IDEA_ROUTE.match(path)
        if m:
            if method != "POST":
                return self._refuse(405, "method_not_allowed", "method not allowed",
                                    headers=[("Allow", "POST")])
            return self._post_answer(m.group(1), m.group(2), n, body, idea=True)
        m = _CARE_ROUTE.match(path)
        if m:
            if method != "POST":
                return self._refuse(405, "method_not_allowed", "method not allowed",
                                    headers=[("Allow", "POST")])
            return self._post_answer(m.group(1), m.group(2), n, body, care=True)
        m = _SUGGEST_ROUTE.match(path)
        if m:
            if method != "POST":
                return self._refuse(405, "method_not_allowed", "method not allowed",
                                    headers=[("Allow", "POST")])
            return self._post_answer(m.group(1), m.group(2), n, body, work=True)
        if path in ("/api/push/subscribe", "/api/push/unsubscribe"):
            if method != "POST":
                return self._refuse(405, "method_not_allowed", "method not allowed",
                                    headers=[("Allow", "POST")])
            return self._post_push(path.rsplit("/", 1)[1], n, body)
        if path == NB.ROUTE:
            return self._post_ntfy(n, body)
        if path in _STORY_POSTS:
            if method != "POST":
                return self._refuse(405, "method_not_allowed", "method not allowed",
                                    headers=[("Allow", "POST")])
            return self._post_story(path.rsplit("/", 1)[1], n, body)
        try:
            asset = AS.read_asset(path)
        except Exception as e:                  # noqa: BLE001 - a broken install must not kill us
            return self._send(500, {"error": f"{type(e).__name__}: {e}"})
        if method != "GET":
            return self._refuse(405, "method_not_allowed", "method not allowed",
                                headers=[("Allow", "GET")])
        if n != 0:
            self.close_connection = True
            return self._refuse(413, "body_on_get", "a GET takes no body")
        if asset is not None:
            data, ctype = asset
            headers = [("Content-Security-Policy", AS.CSP)]
            if path == "/":
                data = AS.render_index(data, self.server.csrf.mint(self._who.key))
                headers.append(("Cache-Control", "no-store"))
            return self._send(200, raw=data, ctype=ctype, headers=headers)
        if path == "/api/push/key":
            return self._push_key()
        if path == "/api/story":
            return self._story()
        if path == "/api/stream":
            return self._stream((parse_qs(parts.query).get("rev") or [None])[0])
        if path == "/api/snapshot":
            return self._snapshot()
        if path == "/api/roadmap":
            return self._cached_doc(self.server.roadmap)
        if path == "/api/system":
            return self._cached_doc(self.server.system)
        if path == "/api/ideas" or path.startswith("/api/ideas/"):
            return self._ideas(path, parse_qs(parts.query))
        if path == "/api/flow/aggregate":
            q = parse_qs(parts.query)               # an empty parameter is dropped: no bound
            return self._aggregate(**{key: (q.get(key) or [None])[0]
                                      for key in ("project", "since", "until")})
        m = _PICTURE_ROUTE.match(path)
        if m:
            return self._picture(m.group(1))
        m = _CAMPAIGN_ROUTE.match(path)
        if m:
            if m.group(2):
                q = parse_qs(parts.query)
                return self._tail(m.group(1), (q.get("run") or [None])[0],
                                  (q.get("offset") or ["0"])[0])
            return self._campaign(m.group(1))
        return self._send(404, {"error": "not found"})

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_OPTIONS = do_HEAD = _handle

    # ---- reads -------------------------------------------------------------------------------

    def _picture(self, sha256):
        """SPEC-0994: the checksum is all the request gives; the reader finds and checks the file."""
        found = ATT.read_picture_by_sha(self.server.cfg, sha256)
        if found is None:
            return self._send(404, {"error": "not found"})
        self._send(200, raw=found[0], ctype=found[1],
                   headers=[("Content-Security-Policy", _PICTURE_CSP)])

    def _loading(self, e: Loading):
        """SPEC-0663: the first document is still being built."""
        self._send(503, {"loading": True, "error": str(e)}, headers=[("Retry-After", "2")])

    def _snapshot(self):
        try:
            rev, data = self.server.snapshot_body()
        except Loading as e:
            return self._loading(e)
        except Exception as e:                  # noqa: BLE001 - keep serving
            return self._send(503, {"error": f"{type(e).__name__}: {e}"})
        etag = ("ETag", f'"{rev}"')
        if _etag_matches(self.headers.get("If-None-Match"), rev):
            return self._send(304, headers=[etag])
        self._send(200, raw=data, headers=[etag])

    def _cached_doc(self, cache):
        """A document of a cache beside the snapshot's: the roadmap's, the system page's."""
        try:
            doc = cache.peek()
        except Loading as e:
            return self._loading(e)
        except Exception as e:                  # noqa: BLE001 - keep serving
            return self._send(503, {"error": f"{type(e).__name__}: {e}"})
        etag = ("ETag", f'"{doc.rev}"')
        if _etag_matches(self.headers.get("If-None-Match"), doc.rev):
            return self._send(304, headers=[etag])
        self._send(200, raw=doc.body, headers=[etag])

    def _ideas(self, path, q):
        """SPEC-0715: the ideas documents and SPEC-0800's maps, from the last finished build."""
        name = path[len("/api/ideas/"):]
        query, limit = "", IDEAS.LIMIT_DEFAULT
        if name == "search":
            query = (q.get("q") or [""])[0]
            raw = (q.get("limit") or [str(limit)])[0]
            if len(query) > IDEAS.QUERY_MAX:
                return self._send(400, {"error": f"q is over {IDEAS.QUERY_MAX} characters"})
            if not (raw.isascii() and raw.isdigit() and len(raw) <= 9 and int(raw) > 0):
                return self._send(400, {"error": "limit must be a positive number"})
            limit = int(raw)
        elif (path != "/api/ideas" and not name.startswith("map/")
              and not IDEAS.ID_RE.fullmatch(name)):
            return self._send(404, {"error": "not found"})
        try:
            view = self.server.ideas.get()
            found = ((view.rev, view.body) if path == "/api/ideas" else
                     # SPEC-0800: the decoded name is only a key, never a path
                     view.map_doc(unquote(name[4:])) if name.startswith("map/") else
                     view.detail(name) if name != "search" else
                     view.search_ids(query) if q.get("ids") == ["1"] else    # SPEC-0780
                     view.search(query, limit))
        except Loading as e:
            return self._loading(e)
        except Exception as e:                  # noqa: BLE001 - keep serving
            return self._send(503, {"error": str(e) if isinstance(e, IDEAS.BuildFailed)
                                    else f"{type(e).__name__}: {e}"})
        if found is None:
            return self._send(404, {"error": "not found"})
        rev, data = found
        headers = [("ETag", f'"{rev}"')]
        if path == "/api/ideas":
            headers.append(("Vary", "Accept-Encoding"))
        if _etag_matches(self.headers.get("If-None-Match"), rev):
            return self._send(304, headers=headers)
        if path == "/api/ideas" and _accepts_gzip(self.headers.get("Accept-Encoding")):
            data = view.gzipped()
            headers.append(("Content-Encoding", "gzip"))
        self._send(200, raw=data, headers=headers)

    def _aggregate(self, **filters):
        try:
            from . import aggregate as AGG          # SPEC-0614: loaded on first use
            doc = AGG.build(self.server.cfg, self.server.cache, **filters)
        except ValueError as e:                     # an invalid date
            return self._send(400, {"error": str(e)})
        except Exception as e:                      # noqa: BLE001 - keep serving
            return self._send(503, {"error": f"{type(e).__name__}: {e}"})
        self._send(200, doc)

    def _campaign(self, cid):
        try:
            from . import aggregate as AGG          # SPEC-0622: the medians share its memo
            doc = CP.build(self.server.cfg, cid,
                           reader=AGG.beside(self.server.cfg, self.server.cache),
                           records=self.server.records)
        except Exception as e:                  # noqa: BLE001 - keep serving
            return self._send(503, {"error": f"{type(e).__name__}: {e}"})
        if doc is None:
            return self._send(404, {"error": f"no campaign {cid!r}"})
        self._send(200, doc)

    # ---- writes (SPEC-0428 checks, SPEC-0429 routes) ----------------------------------------

    def _checked_body(self, n, raw, tag):
        """The checks every write passes (size, JSON type, same origin, CSRF): `(True, parsed
        body or None)`, or `(False, None)` with the refusal already sent."""
        srv = self.server
        ctype = (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower()
        if n is None or n > POST_MAX:
            self._refuse(413, "body_too_large", f"the body is over {POST_MAX} bytes",
                         **tag)
            return False, None
        if ctype != "application/json":
            self._refuse(415, "bad_content_type", "the body must be application/json",
                         **tag)
            return False, None
        why = A.check_same_origin(self.headers, srv.hosts, srv.scheme)
        if why:
            self._refuse(403, why, "a write must come from the dashboard page",
                         **tag)
            return False, None
        if not srv.csrf.check(self.headers.get("X-NW-CSRF"), self._who.key):
            self._refuse(403, "bad_csrf", "the page's CSRF value is missing or stale: "
                                          "reload the page", **tag)
            return False, None
        try:
            body = json.loads(raw.decode("utf-8")) if raw else None
        except (UnicodeDecodeError, ValueError):
            body = None
        return True, body

    # ---- stories (SPEC-0965) -------------------------------------------------------------------

    def _story(self):
        nostore = [("Cache-Control", "no-store")]
        try:
            doc = STORY.document(self.server.cfg)
            found = [kv for period in doc["periods"].values() for kv in period["projects"].items()]
            slots = PC.slots(self.server.cfg, sorted({name for name, _ in found}), save=False)
            for name, project in found:          # SPEC-0970: the project's color
                project["slot"] = slots[name]
        except Exception as e:                  # noqa: BLE001 - keep serving
            return self._send(500, {"error": f"{type(e).__name__}: {e}"}, headers=nostore)
        self._send(200, doc, headers=nostore)

    def _post_story(self, action, n, raw):
        ok, body = self._checked_body(n, raw, {})
        if not ok:
            return
        cfg, nostore, out = self.server.cfg, [("Cache-Control", "no-store")], {"ok": True}
        try:
            if action == "visit":
                STORY.visit(cfg)
            elif action == "hide":
                STORY.hide(cfg)
            else:
                body = body if isinstance(body, dict) else {}
                project, period = body.get("project"), body.get("period")
                if not isinstance(project, str) or not project or period not in STORY.PERIODS:
                    return self._refuse(400, "bad_body", "the body must hold project and period")
                out["writing"] = STORY.write(cfg, project, period)
        except Exception as e:                  # noqa: BLE001 - an answer, never a dropped socket
            return self._send(500, {"error": f"{type(e).__name__}: {e}"}, headers=nostore)
        self._send(200, out, headers=nostore)

    # ---- phone push (SPEC-0836) ----------------------------------------------------------------

    def _push_key(self):
        cfg, nostore = self.server.cfg, [("Cache-Control", "no-store")]
        try:
            rec = LC.read_server_record(cfg)
            st = PS.summary(cfg, LC.record_listeners(rec) if rec else [])
            key = None
            if st["enabled"]:
                from . import webpush as WP
                key = WP.public_key_b64(WP.vapid_key(PS.push_dir(cfg)))
        except Exception as e:                  # noqa: BLE001 - keep serving
            return self._send(500, {"error": f"{type(e).__name__}: {e}"}, headers=nostore)
        self._send(200, {"enabled": st["enabled"], "public_key": key,
                         "secure_url": st["secure_url"], "reason": st["reason"]},
                   headers=nostore)

    def _post_push(self, action, n, raw):
        ok, body = self._checked_body(n, raw, {})
        if not ok:
            return
        cfg, nostore = self.server.cfg, [("Cache-Control", "no-store")]
        if not push_settings(cfg)["enabled"]:
            return self._refuse(409, "push_disabled", "phone push is off")
        body = body if isinstance(body, dict) else {}
        try:
            if action == "subscribe":
                sub = PS.validate(body.get("subscription"))
                PS.add(cfg, sub, self._who.login, self._who.node)
                endpoint = sub["endpoint"]
            else:
                endpoint = body.get("endpoint")
                if not isinstance(endpoint, str) or not endpoint:
                    raise ValueError("no endpoint")
                PS.remove(cfg, endpoint)
        except PS.Full as e:
            return self._refuse(409, "too_many_devices", str(e))
        except ValueError as e:
            return self._refuse(400, "bad_subscription", str(e))
        except Exception as e:                  # noqa: BLE001 - an answer, never a dropped socket
            return self._send(500, {"error": f"{type(e).__name__}: {e}"}, headers=nostore)
        try:
            host = urlsplit(endpoint).hostname
        except ValueError:
            host = None
        AU.audit(cfg, action=action, result="ok", status=200, method="POST", path=self.path,
                 detail=host, user_agent=self.headers.get("User-Agent"), **self._who_fields())
        self._send(200, {"ok": True}, headers=nostore)

    def _post_answer(self, target, action, n, raw, *, campaign=False, roadmap=False,
                     idea=False, order=False, queue_order=False, work=False, care=False,
                     tuning=False):
        """One checked write: an escalation's plan / answer, (`campaign`, SPEC-0629) a parked
        campaign's plan / apply, (`roadmap`, SPEC-0637) a roadmap row's, (`idea`,
        SPEC-0712) an idea's, (`order`, SPEC-0799) an order suggestion's, or (`queue_order`,
        SPEC-0802) a move or undo in the queue, (`work`, SPEC-0870) a suggested work row's, or
        (`care`, SPEC-0894) an Undo, Close or Keep open of what nw did to an idea."""
        srv = self.server
        tag = ({"campaign": target[:100]} if campaign else
               {"spec_id": target[:40]} if roadmap else
               {"idea_id": target[:40]} if idea or care else
               {"suggestion_id": target} if order else
               {} if queue_order else
               {"suggestion_id": target[:40]} if tuning else
               {"suggestion_id": target[:40]} if work else {"esc_id": target[:40]})
        ok, body = self._checked_body(n, raw, tag)
        if not ok:
            return
        form = body.get("form") if isinstance(body, dict) else None
        base = {"action": action, **tag, "method": "POST", "path": self.path,
                "form": form if isinstance(form, str) else None,
                "user_agent": self.headers.get("User-Agent"), **self._who_fields()}
        if campaign:
            from . import parked as PK
            fn = PK.plan if action == "plan" else PK.apply
        elif roadmap:
            from . import roadmap_actions as RA
            fn = RA.plan if action == "plan" else RA.apply
        elif idea:
            from . import idea_actions as IA
            fn = IA.plan if action == "plan" else IA.apply
        elif order:
            from . import suggestion_actions as SA
            fn = SA.plan if action == "plan" else SA.apply
        elif queue_order:
            from . import queue_order_actions as QA
            fn = QA.plan if action == "plan" else QA.apply
        elif tuning:
            from . import tuning_actions as TA
            fn = TA.plan if action == "plan" else TA.apply
        elif care:
            from . import care_actions as CA
            fn = CA.plan if action == "plan" else CA.apply
        elif work:
            from . import work_suggestion_actions as WA
            fn = WA.plan if action == "plan" else WA.apply
        else:
            fn = ANS.plan if action == "plan" else ANS.answer
        nostore = [("Cache-Control", "no-store")]
        def expire():
            fn_ = getattr(srv.cache, "expire", None)
            if fn_ is not None:                 # SPEC-0434: the page's next poll sees the answer
                fn_(wrote=True)

        try:
            out = fn(srv.cfg, target, body, self._who, srv.csrf)
        except ANS.Refusal as r:
            if order or queue_order or tuning:  # SPEC-0799: the refusal may have moved the record
                expire()
            AU.audit(srv.cfg, **base, result=r.result, status=r.status,
                     detail=r.body.get("error"))
            return self._send(r.status, r.body, headers=nostore)
        except Exception as e:                  # noqa: BLE001 - an answer, never a dropped socket
            AU.audit(srv.cfg, **base, result="500", status=500, detail=str(e))
            return self._send(500, {"error": f"{type(e).__name__}: {e}"}, headers=nostore)
        if action != "plan":
            if idea:                                    # SPEC-0870: an add by the idea route
                WS.drop(srv.cfg, target)
            expire()
        summary = out.get("summary") or (out.get("plan") or {}).get("summary")
        AU.audit(srv.cfg, **base, result="ok", status=200, summary=summary,
                 detail=out.get("event_error") or out.get("mail_error"))
        self._send(200, out, headers=nostore)

    # ---- notification buttons (SPEC-0855) ------------------------------------------------------

    def _post_ntfy(self, n, raw):
        """A tap on a notification button. The phone app is no page, so there is no CSRF value:
        behind the identity gate the one-time code is the credential. The body is never
        logged."""
        srv = self.server
        base = {"action": "ntfy_answer"}

        def refuse(status, reason, error, **kw):
            self._refuse(status, reason, error, result=str(status), **base, **kw)

        if srv.mode != "whois":
            return refuse(404, "not_tailnet", "not found")
        if self.command != "POST":
            return refuse(405, "method_not_allowed", "method not allowed",
                          headers=[("Allow", "POST")])
        if self.headers.get("Origin") is not None:
            return refuse(403, "bad_origin", "no browser page may call this")
        if (self.headers.get("Content-Type") or "").split(";", 1)[0].strip().lower() \
                != "application/json":
            return refuse(415, "bad_content_type", "the body must be application/json")
        if n is None or n > POST_MAX:
            return refuse(413, "body_too_large", f"the body is over {POST_MAX} bytes")
        try:
            body = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            body = None
        if not (isinstance(body, dict) and set(body) == {"esc", "option", "code"}
                and isinstance(body["esc"], str) and ANS.ID_RE.fullmatch(body["esc"])
                and type(body["option"]) is int and 1 <= body["option"] <= NB.MAX_OPTIONS
                and isinstance(body["code"], str) and len(body["code"]) <= NB.CODE_MAX):
            return refuse(400, "bad_body", "the body must be exactly esc, option and code")
        esc, option = body["esc"], body["option"]
        line = {**base, "esc_id": esc[:40], "option": option, "method": "POST",
                "path": self.path, "user_agent": self.headers.get("User-Agent"),
                **self._who_fields()}
        try:
            status, why, told = NB.redeem(srv.cfg, esc, option, body["code"], self._who)
        except Exception as e:                  # noqa: BLE001 - an answer, never a dropped socket
            status, why, told = 500, type(e).__name__, None
        if status == 200:
            expire = getattr(srv.cache, "expire", None)
            if expire is not None:              # SPEC-0434: the page's next poll sees it
                expire(wrote=True)
        AU.audit(srv.cfg, **line, status=status, detail=why,
                 result="ok" if status == 200 else "bad_code" if status == 403 else str(status))
        out = {"ok": True, "esc": esc, "option": option} if status == 200 else \
            {"error": why, "reason": "bad_code" if status == 403 else "not_recorded"}
        self._send(status, out, headers=[("Cache-Control", "no-store")])
        if told is not None:                    # after the response; a failure changes nothing
            with contextlib.suppress(Exception):
                NB.report(srv.cfg, esc, told)

    # ---- streams (SPEC-0402, SPEC-0430) -------------------------------------------------------

    def _stream_headers(self):
        self.close_connection = True
        self.connection.settimeout(self.server.send_timeout_s)
        ST.set_keepalive(self.connection)
        self.send_response(200)
        for k, v in (("Content-Type", "text/event-stream; charset=utf-8"),
                     ("Cache-Control", "no-store"), ("X-Accel-Buffering", "no"),
                     ("X-Content-Type-Options", "nosniff"), ("Connection", "close")):
            self.send_header(k, v)
        self.end_headers()
        ST.write_retry(self.wfile)

    def _stream(self, known_rev):
        """SSE: the snapshot on connect (unless `?rev=` is current), then on each `rev` change,
        and a `: hb` comment every `heartbeat_s`. `stream_auth_ok` is re-run every `heartbeat_s`
        whatever else was written. Ends on any socket error, an auth denial or server close; the
        slot is always released."""
        srv = self.server
        try:
            sub = srv.hub.subscribe(known_rev)
        except Loading as e:
            return self._loading(e)
        except Exception as e:                  # noqa: BLE001 - keep serving
            return self._send(503, {"error": f"{type(e).__name__}: {e}"})
        if sub is None:
            return self._send(503, {"error": "too many streams"},
                              headers=[("Retry-After", "5")])
        try:
            self._stream_headers()
            slice_s = max(0.01, min(srv.heartbeat_s, srv.hub.refresh_s))
            last_write = last_auth = time.monotonic()
            while not (sub.closed or srv.closed.is_set()):
                snap = sub.take(slice_s)
                if snap is not None and \
                        getattr(snap, "stamp", None) != srv.cfg.get(livecfg.STAMP):
                    # offered before a settings change: never written, and its `rev` may be
                    # offered again (SPEC-0871)
                    sub.rev = snap = None
                if time.monotonic() - last_auth >= srv.heartbeat_s:
                    # on its own clock, so a busy queue (a snapshot every few seconds, each
                    # resetting `last_write`) cannot starve the revocation check
                    last_auth = time.monotonic()
                    if not srv.stream_auth_ok(self):
                        break
                if snap is not None:
                    rev, data = srv.encode(snap)
                    ST.write_event(self.wfile, "snapshot", rev, data)
                    last_write = time.monotonic()
                elif sub.closed or srv.closed.is_set() or ST.peer_gone(self.connection):
                    break                       # free the slot now, not at the next write
                elif time.monotonic() - last_write >= srv.heartbeat_s:
                    ST.write_comment(self.wfile, "hb")
                    last_write = time.monotonic()
            if sub.error is not None:           # the hub cannot build snapshots any more
                ST.write_error(self.wfile, sub.error)
        except OSError:
            pass
        finally:
            srv.hub.unsubscribe(sub)

    def _tail(self, cid, run, offset):
        """SPEC-0430: a run's transcript as `nw campaign tail -f` renders it, `event: lines`
        every `tail_poll_s` while lines arrive, `event: end` once the run has ended. Takes one
        slot of the shared pool."""
        srv = self.server
        if CP.read_state(srv.cfg, cid) is None:
            return self._send(404, {"error": f"no campaign {cid!r}"})
        off = int(offset) if isinstance(offset, str) and offset.isdigit() and \
            len(offset) <= 15 else 0
        try:
            if run is None:
                run = CP.current_run(srv.cfg, cid)[0]
                if run is None:
                    return self._send(404, {"error": f"no runs yet in {cid}"})
            if not CP.valid_cid(run):
                return self._send(404, {"error": f"no run {run!r}"})
            tailer = CP.Tailer(srv.cfg, cid, run, off)
        except (ValueError, OSError) as e:
            return self._send(404, {"error": str(e)})
        if not srv.hub.pool.acquire():
            return self._send(503, {"error": "too many streams"},
                              headers=[("Retry-After", "5")])

        def send(event, doc):
            data = json.dumps(doc, separators=(",", ":"), ensure_ascii=True).encode("ascii")
            ST.write_event(self.wfile, event, str(tailer.offset), data)

        try:
            self._stream_headers()
            send("start", {"run": tailer.run, "offset": tailer.offset, "header": tailer.header,
                           "status": tailer.status()})
            first = True
            last_write = last_auth = time.monotonic()
            while True:
                ended = tailer.ended()
                if not tailer.streaming:
                    lines = tailer.summary_lines() if ended else []
                else:
                    lines = tailer.poll(final=ended)
                if first:
                    lines, first = lines[-CP.BACKLOG_LINES:], False
                if lines:
                    send("lines", {"run": tailer.run, "offset": tailer.offset, "lines": lines})
                    last_write = time.monotonic()
                if ended:
                    send("end", {"run": tailer.run, "offset": tailer.offset,
                                 "status": tailer.status()})
                    break
                deadline = time.monotonic() + srv.tail_poll_s
                while time.monotonic() < deadline:
                    if srv.closed.is_set() or ST.peer_gone(self.connection):
                        return
                    time.sleep(min(0.1, srv.tail_poll_s))
                if time.monotonic() - last_auth >= srv.heartbeat_s:
                    last_auth = time.monotonic()
                    if not srv.stream_auth_ok(self):
                        break
                if time.monotonic() - last_write >= srv.heartbeat_s:
                    ST.write_comment(self.wfile, "hb")
                    last_write = time.monotonic()
        except OSError:
            pass
        finally:
            srv.hub.pool.release()


# ---- the default bind: loopback always, the tailnet whenever there is one (SPEC-0432) --------

AUTO = "auto"
DEFAULT_SERVE_BIND = f"{AUTO}:{A.DEFAULT_PORT}"     # what `nw serve --dashboard` binds by default
DEFAULT_RECHECK_S = 15.0
MAX_RECHECK_S = 300.0


def auto_port(spec) -> int | None:
    """The port of `auto` / `auto:PORT` (8791 when omitted, 0 = ephemeral); None for any other
    bind spec. `BindRefused` for `auto:` with a bad port."""
    s = spec.strip().lower() if isinstance(spec, str) else ""
    if s == AUTO:
        return A.DEFAULT_PORT
    if not s.startswith(AUTO + ":"):
        return None
    p = s[len(AUTO) + 1:]
    if not (p.isascii() and p.isdigit()) or int(p) > 65535:
        raise A.BindRefused(f"--bind {spec!r}: the port must be 0-65535")
    return int(p)


def tailnet_recheck_s(cfg) -> float:
    """`agentic.dashboard.tailnet_recheck_s`: seconds between tailnet address checks in `auto`
    mode (default 15; anything but a number in (0, 300] is the default)."""
    ag = cfg.get("agentic")
    raw = ag.get("dashboard") if isinstance(ag, dict) else None
    v = raw.get("tailnet_recheck_s") if isinstance(raw, dict) else None
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v <= MAX_RECHECK_S
    return float(v) if ok else DEFAULT_RECHECK_S


def server_url(srv) -> str:
    host, port = srv.server_address[:2]
    return f"http://{f'[{host}]' if ':' in host else host}:{port}"


def listener_entry(name, srv=None, *, auth, state="listening", reason=None, hint=None) -> dict:
    """One `server.json` `listeners` item (SPEC-0432 Decision 5)."""
    return {"name": name, "auth": auth, "state": state,
            "url": server_url(srv) if srv is not None and state == "listening" else None,
            "reason": reason, "hint": hint}


class TailnetSupervisor:
    """Keeps the tailnet listener of an `auto` server (SPEC-0432): every `recheck_s` seconds it
    reads this host's own tailnet addresses; it binds a `whois`-mode `DashboardServer` on the
    first one (sharing `cache`, `hub` and `csrf` with the loopback listener) and closes it again
    when the address goes away or changes. `on_change(entry)` and `log(line)` are called once
    per state change. Test seams, never passed by the CLI: `own` (replaces
    `auth.own_tailnet_ips`), `reason` (replaces `auth.tailnet_reason`), `gate` (a zero-argument
    factory for the listener's gate) and `peer`."""

    name = "tailnet"

    def __init__(self, cfg, port, *, cache, hub, csrf, recheck_s=None,
                 on_change=None, log=None, own=None, reason=None, gate=None, peer=None):
        self.cfg, self.port, self.cache, self.hub, self.csrf = cfg, port, cache, hub, csrf
        self._recheck_s = recheck_s             # None: from `cfg` each time (SPEC-0871)
        self.on_change = on_change or (lambda entry: None)
        self.log = log or (lambda line: None)
        self._own = own or A.own_tailnet_ips
        self._reason = reason or A.tailnet_reason
        self._gate, self._peer = gate, peer
        self.server: DashboardServer | None = None
        self._serve_thread = None
        self._thread = None
        self._stop = threading.Event()
        self._lock = threading.Lock()           # one poll at a time (thread vs. a direct call)
        self._state = listener_entry(self.name, auth="whois", state="waiting",
                                     reason="checking")

    @property
    def recheck_s(self) -> float:
        return tailnet_recheck_s(self.cfg) if self._recheck_s is None else self._recheck_s

    def listener(self) -> dict:
        return dict(self._state)

    def _set(self, entry, line):
        if entry == self._state:
            return
        self._state = entry
        self.log(line)
        self.on_change(dict(entry))

    def _waiting(self, reason, hint):
        self._set(listener_entry(self.name, auth="whois", state="waiting", reason=reason,
                                 hint=hint),
                  f"{self.name}: waiting for a Tailscale address ({reason})")

    def poll(self) -> dict:
        """One check; returns the listener entry."""
        with self._lock:
            try:
                ips = list(self._own())
            except Exception:                   # TailnetMissing, or anything else: no address
                ips = []
            want = ips[0] if ips else None
            if want is not None and A.check_bind(want, ips) is not None:
                want = None
            cur = self.server.server_address[0] if self.server is not None else None
            if cur is not None and A._ip(cur) != A._ip(want or ""):
                self._close()
                self._set(listener_entry(self.name, auth="whois", state="waiting",
                                         reason="address gone"),
                          f"{self.name}: address gone, listener closed (loopback keeps serving)")
            if want is None:
                if self.server is None:
                    self._waiting(*self._reason())
                return self.listener()
            if self.server is None:
                try:
                    srv = self._bind(want)
                except OSError as e:
                    self._waiting(f"cannot bind {want}:{self.port}: {e.strerror or e}", None)
                    return self.listener()
                t = threading.Thread(target=srv.serve_forever, kwargs={"poll_interval": 0.2},
                                     name=f"dashboard-{self.name}", daemon=True)
                t.start()
                self.server, self._serve_thread = srv, t
                self._listening(srv)
            return self.listener()

    def _bind(self, want):
        return DashboardServer(self.cfg, (want, self.port), self.cache, mode="whois",
                               gate=self._gate() if self._gate else None,
                               peer=self._peer, hub=self.hub, csrf=self.csrf)

    def _listening(self, srv):
        self._set(listener_entry(self.name, srv, auth="whois"),
                  f"{self.name}: listening on {server_url(srv)} (tailscale whois identity gate)")

    def _close(self):
        srv, t = self.server, self._serve_thread
        self.server = self._serve_thread = None
        if srv is None:
            return
        srv.shutdown()
        if t is not None:
            t.join()
        srv.server_close()

    def _run(self):
        while not self._stop.is_set():
            try:
                self.poll()
            except Exception as e:              # noqa: BLE001 - never take loopback down
                self.log(f"{self.name}: check failed: {type(e).__name__}: {e}")
            self._stop.wait(self.recheck_s)

    def start(self):
        self._thread = threading.Thread(target=self._run, name=f"dashboard-{self.name}-watch",
                                        daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=10)
        with self._lock:
            self._close()


# ---- server.json (the record itself lives in `lifecycle`, SPEC-0404) -------------------------

server_json_path = LC.server_json_path
remove_server_json = LC.remove_server_record


def write_server_json(cfg, server: DashboardServer, *, code_watch=False, code_sha=None,
                      bind=None, listeners=None, code_root=None, config=None) -> dict:
    host, port = server.server_address[:2]
    if listeners is None:
        listeners = [listener_entry("local" if server.mode == "local" else "tailnet", server,
                                    auth=server.mode)]
    return LC.write_server_record(cfg, LC.build_record(
        server, code_watch=code_watch, code_sha=code_sha, bind=bind or f"{host}:{port}",
        listeners=listeners, code_root=code_root, config=config))
