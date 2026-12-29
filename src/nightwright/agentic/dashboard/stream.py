"""Live snapshot stream (SPEC-0402): `GET /api/stream` fans the shared `SnapshotCache` out over
Server-Sent Events. One snapshotter thread exists only while a stream client is connected; it
ticks the cache every `refresh_s` and hands a changed snapshot to every subscriber's one-slot
mailbox. Sockets are written by each client's own handler thread, never by the snapshotter, so a
slow client lags (and is dropped by the send timeout) without delaying the others. Read-only;
stdlib only; not imported by any queue-side module."""
from __future__ import annotations

import json
import math
import select
import socket
import sys
import threading
import time

from .snapshot import Loading

HEARTBEAT_S = 15.0              # a `: hb` comment this often (tests inject a shorter one)
SEND_TIMEOUT_S = 10.0           # a client whose socket stays unwritable this long is dropped
RETRY_MS = 3000
DEFAULT_MAX_CLIENTS = 8
FAIL_AFTER_S = 30.0             # a builder failing this long ends open streams (see Hub._run)
ERROR_LOG_EVERY_S = 60.0        # the same snapshotter error is logged at most this often


def max_clients(cfg) -> int:
    """`agentic.dashboard.max_clients`; anything but a positive number falls back to 8."""
    ag = cfg.get("agentic")
    raw = ag.get("dashboard") if isinstance(ag, dict) else None
    v = raw.get("max_clients") if isinstance(raw, dict) else None
    ok = isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 1
    return int(v) if ok else DEFAULT_MAX_CLIENTS


# ---- SSE writers -------------------------------------------------------------------------

def write_retry(wfile, ms: int = RETRY_MS) -> None:
    wfile.write(f"retry: {ms}\n\n".encode("ascii"))


def write_event(wfile, event: str, ident: str, data: bytes) -> None:
    """One SSE event. `data` is a single line (JSON without newlines)."""
    wfile.write(b"event: " + event.encode("ascii") + b"\nid: " + ident.encode("ascii")
                + b"\ndata: " + data + b"\n\n")


def write_error(wfile, msg: str) -> None:
    """The final `error` event before the server ends a stream it can no longer keep current."""
    data = json.dumps({"error": msg}, separators=(",", ":")).encode("ascii", "replace")
    wfile.write(b"event: error\ndata: " + data + b"\n\n")


def write_comment(wfile, text: str = "hb") -> None:
    wfile.write(f": {text}\n\n".encode("ascii"))


def set_keepalive(sock: socket.socket) -> None:
    """Short TCP keepalives, so a half-open phone connection frees its slot in bounded time
    (about 30 s). Best effort: an option the platform lacks is skipped."""
    for opt, val in (("SO_KEEPALIVE", 1),):
        try:
            sock.setsockopt(socket.SOL_SOCKET, getattr(socket, opt), val)
        except (OSError, AttributeError):
            return
    for opt, val in (("TCP_KEEPIDLE", 15), ("TCP_KEEPINTVL", 5), ("TCP_KEEPCNT", 3),
                     ("TCP_USER_TIMEOUT", 30000)):
        try:
            sock.setsockopt(socket.IPPROTO_TCP, getattr(socket, opt), val)
        except (OSError, AttributeError):
            pass


def peer_gone(sock: socket.socket) -> bool:
    """True when the client closed or reset its end (a read-ready socket that yields EOF). A
    stream client sends nothing after its request, so any readable byte is not a reason to
    keep waiting either."""
    try:
        if not select.select([sock], [], [], 0)[0]:
            return False
        return sock.recv(1, socket.MSG_PEEK) == b""
    except (OSError, ValueError):
        return True


# ---- slots -------------------------------------------------------------------------------

class SlotPool:
    """The `max_clients` counter for every kind of open stream, under one lock."""

    def __init__(self, max_clients):
        self._max_clients = max_clients     # an int, or a callable read each time (SPEC-0871)
        self._used = 0
        self._lock = threading.Lock()

    @property
    def max_clients(self) -> int:
        return self._max_clients() if callable(self._max_clients) else self._max_clients

    def acquire(self) -> bool:
        with self._lock:
            if self._used >= self.max_clients:
                return False
            self._used += 1
            return True

    def release(self) -> None:
        with self._lock:
            self._used = max(0, self._used - 1)

    @property
    def used(self) -> int:
        with self._lock:
            return self._used


# ---- hub ---------------------------------------------------------------------------------

class Subscriber:
    """A one-slot mailbox: only the latest snapshot not yet written is kept."""

    def __init__(self, known_rev):
        self.rev = known_rev            # the rev last handed to this client (or that it holds)
        self.box = None
        self.offered = False            # the snapshotter has handed over something
        self.closed = False
        self.error = None               # set when the hub ended this stream because it cannot build
        self.event = threading.Event()
        self._lock = threading.Lock()

    def offer(self, snap: dict, *, initial: bool = False) -> None:
        """Hand over `snap`. An `initial` one (read from the cache on subscribe) never replaces
        what the snapshotter already delivered: that is at least as new."""
        with self._lock:
            if initial and self.offered:
                return
            self.offered = self.offered or not initial
            if snap["rev"] == self.rev:
                return
            self.rev, self.box = snap["rev"], snap
            self.event.set()

    def close(self) -> None:
        self.closed = True
        self.event.set()

    def fail(self, msg: str) -> None:
        self.error = msg
        self.close()

    def take(self, timeout: float):
        """The pending snapshot, or None after `timeout` (or once closed)."""
        self.event.wait(timeout)
        with self._lock:
            snap, self.box = self.box, None
            if self.box is None and not self.closed:
                self.event.clear()
            return snap


class Hub:
    def __init__(self, cache, pool: SlotPool, refresh_s: float | None = None,
                 fail_after_s: float = FAIL_AFTER_S):
        self.cache, self.pool = cache, pool
        self.fail_after_s = fail_after_s
        self._refresh_s = refresh_s         # None: the cache's, read each tick (SPEC-0871)
        self.builds_published = 0
        self._subs: list[Subscriber] = []
        self._lock = threading.Lock()
        self._stop = None               # the running snapshotter's own stop event
        self._thread = None
        self._last_rev = None
        self._last_err = (None, 0.0)    # (message, when) of the last logged snapshotter error

    @property
    def refresh_s(self):
        return self.cache.refresh_s if self._refresh_s is None else self._refresh_s

    def subscribe(self, known_rev=None):
        """A `Subscriber` whose mailbox already holds the current snapshot unless it is
        `known_rev`; None when the pool is full. Raises when the cache cannot produce one."""
        if not self.pool.acquire():
            return None
        sub = Subscriber(known_rev)
        with self._lock:
            self._subs.append(sub)
            if self._thread is None:
                self._stop = threading.Event()
                self._thread = threading.Thread(target=self._run, args=(self._stop,),
                                                name="nw-dashboard-snapshotter", daemon=True)
                self._last_rev = None
                self._thread.start()
        try:
            sub.offer(self.cache.peek(), initial=True)     # not a forced rebuild: the cache decides
        except BaseException:
            self.unsubscribe(sub)
            raise
        return sub

    def unsubscribe(self, sub: Subscriber) -> None:
        with self._lock:
            if sub not in self._subs:
                return
            self._subs.remove(sub)
            if not self._subs and self._stop is not None:
                self._stop.set()                # the thread exits at once; a new one may start
                self._stop = self._thread = None
        self.pool.release()

    def close(self) -> None:
        with self._lock:
            subs = list(self._subs)
        for s in subs:
            s.close()

    def _run(self, stop: threading.Event) -> None:
        failing_since = None
        while not stop.wait(self.refresh_s):
            try:
                live = getattr(self.cache, "live", None)
                if live is not None:
                    live.check()                                # SPEC-0871
                self._offer_held(stop)
                # SPEC-0434: this tick is the stream's refresh; without the expiry a cache whose
                # own check clock runs a hair behind skips it, doubling the latency to 2 x refresh_s
                expire = getattr(self.cache, "expire", None)
                if expire is not None:
                    expire()
                snap = self.cache.get()
                failing_since = None
            except Exception as e:              # noqa: BLE001 - retry next tick, never die
                msg = f"{type(e).__name__}: {e}"
                self._log_error(msg)
                now = time.monotonic()
                failing_since = now if failing_since is None else failing_since
                if now - failing_since >= self.fail_after_s:
                    # heartbeats must not make a client believe it is current: end the streams
                    # so the page falls back to polling, where the same failure is a 503
                    with self._lock:
                        subs = list(self._subs)
                    for s in subs:
                        s.fail(msg)
                continue
            with self._lock:
                if stop.is_set():
                    return
                # a marked copy (`get()` while another thread builds) is not a build
                if snap["rev"] != self._last_rev and not snap.get("held"):
                    if self._last_rev is not None:
                        self.builds_published += 1
                    self._last_rev = snap["rev"]
                subs = list(self._subs)
            for s in subs:
                s.offer(snap)

    def _offer_held(self, stop: threading.Event) -> None:
        """SPEC-0716: before `get()` rebuilds it, tell the open streams that what they hold is
        old, so heartbeats do not pass it off as current. One over a day old ends them: the page
        falls back to polling, which greys what it holds while the server says "loading"."""
        held = getattr(self.cache, "held", None)
        if held is None:
            return
        try:
            snap, too_old = held(), None
        except Loading as e:
            snap, too_old = None, str(e)
        if snap is None and too_old is None:
            return
        with self._lock:
            if stop.is_set():
                return
            subs = list(self._subs)
        for s in subs:
            if too_old is None:
                s.offer(snap)
            else:
                s.fail(too_old)

    def _log_error(self, msg: str) -> None:
        """To stderr; a repeat of the same message is held back for `ERROR_LOG_EVERY_S`."""
        now = time.monotonic()
        last_msg, at = self._last_err
        if msg == last_msg and now - at < ERROR_LOG_EVERY_S:
            return
        self._last_err = (msg, now)
        print(f"nw dashboard: snapshot failed: {msg}", file=sys.stderr)

    @property
    def thread_alive(self) -> bool:
        t = self._thread
        return t is not None and t.is_alive()

    def stats(self) -> dict:
        with self._lock:
            n = len(self._subs)
        return {"snapshot_clients": n, "builds_published": self.builds_published}
