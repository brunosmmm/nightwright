"""SPEC-0836: the dashboard's own HTTPS listener on the tailnet, which a phone needs to
subscribe to Web Push. Like the plain tailnet listener (SPEC-0432) it waits and retries while
there is no tailnet address and rebinds when the address changes; the certificate comes from
`tailscale cert`, refreshed daily and retried hourly after a failure."""
from __future__ import annotations

import os
import ssl
import subprocess
import time

from . import auth as A
from . import push_store as PS
from . import server as DS

CERT_TIMEOUT_S = 90
REFRESH_S = 86400
RETRY_S = 3600


class HttpsDashboardServer(DS.DashboardServer):
    """A `whois` `DashboardServer` behind TLS. Only the MagicDNS `Host` and an `https://`
    Origin are accepted; the handshake runs in the handler thread under the handler timeout."""

    scheme = "https"

    def __init__(self, cfg, addr, cache, *, context, magic, **kw):
        self.context = context
        super().__init__(cfg, addr, cache, mode="whois", **kw)
        port = self.server_address[1]
        self.hosts = {f"{magic}:{port}".lower()} | ({magic.lower()} if port == 443 else set())

    def finish_request(self, request, client_address):
        request.settimeout(DS.HANDLER_TIMEOUT_S)
        conn = self.context.wrap_socket(request, server_side=True)   # an OSError ends it
        with self._conns_lock:
            self._conns.add(conn)           # `request` is detached: close and track this one
        try:
            super().finish_request(conn, client_address)
        finally:
            self.shutdown_request(conn)


def run_cert(argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=CERT_TIMEOUT_S)


class HttpsSupervisor(DS.TailnetSupervisor):
    """Test seams on top of `TailnetSupervisor`'s: `cert` (runs the `tailscale cert` argv) and
    `clock` (monotonic seconds)."""

    name = "https"

    def __init__(self, cfg, port, *, cert=None, clock=time.monotonic, **kw):
        super().__init__(cfg, port, **kw)
        self._cert, self._clock = cert or run_cert, clock
        self._magic = None                  # the MagicDNS name the listener was built for
        self._next_cert = 0.0
        self._cert_error = None
        self._context = None

    def _new_gate(self):
        if self._gate:
            return self._gate()
        from . import settings
        return A.Gate(allowed_logins=lambda: settings(self.cfg)["allowed_logins"])

    def _fetch(self, magic):
        """Get or refresh the certificate and load it into the context new handshakes use."""
        d = PS.push_dir(self.cfg)
        crt, key = d / "tls.crt", d / "tls.key"
        argv = ["tailscale", "cert", "--cert-file", str(crt), "--key-file", str(key), magic]
        error = None
        try:
            r = self._cert(argv)
            if r.returncode != 0:
                error = f"tailscale cert failed: {(r.stderr or r.stdout or '').strip()[:200]}"
        except Exception as e:              # noqa: BLE001 - missing binary, timeout
            error = f"tailscale cert failed: {type(e).__name__}: {e}"[:220]
        try:                                # a failed refresh keeps the certificate we have
            for f in (crt, key):
                os.chmod(f, 0o600)
            context = self._context or ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            context.load_cert_chain(crt, key)
            self._context = context
        except (OSError, ssl.SSLError) as e:
            error = error or f"cannot load the certificate: {type(e).__name__}"
        self._cert_error = error
        self._next_cert = self._clock() + (RETRY_S if error else REFRESH_S)

    def poll(self) -> dict:
        magic = self._new_gate().magic_name()
        try:
            addressed = bool(list(self._own()))
        except Exception:                   # noqa: BLE001 - no tailnet
            addressed = False
        if magic and magic != self._magic:
            with self._lock:
                self._close()
            self._magic, self._context, self._next_cert = magic, None, 0.0
        if addressed and magic and self._clock() >= self._next_cert:
            self._fetch(magic)              # outside the lock: it may take CERT_TIMEOUT_S
        if self._stop.is_set():             # stopped while the certificate was fetched
            return self.listener()
        if addressed and self._context is None:
            if self._magic:
                self._waiting(self._cert_error, "tailscale set --operator=$USER")
            else:
                self._waiting("no MagicDNS name: enable MagicDNS in the Tailscale admin console",
                              None)
            return self.listener()
        entry = super().poll()
        if self.server is not None:
            self._listening(self.server)    # the reason of a failed refresh may have changed
            entry = self.listener()
        return entry

    def _bind(self, want):
        return HttpsDashboardServer(self.cfg, (want, self.port), self.cache,
                                    context=self._context, magic=self._magic,
                                    gate=self._new_gate(), peer=self._peer, hub=self.hub,
                                    csrf=self.csrf)

    def _listening(self, srv):
        port = srv.server_address[1]
        url = f"https://{self._magic}" + ("" if port == 443 else f":{port}")
        entry = {**DS.listener_entry(self.name, auth="whois"), "state": "listening",
                 "url": url, "reason": self._cert_error}
        self._set(entry, f"https: listening on {url}" +
                  (f" ({self._cert_error})" if self._cert_error else ""))
