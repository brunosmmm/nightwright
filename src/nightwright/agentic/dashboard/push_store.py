"""SPEC-0836: which devices asked to be told. Files live under `agentic/dashboard/push/`
(directory 0700, files 0600). Changes are serialized across processes by a file lock: the
server subscribes, the watcher and `nw dashboard push test` prune."""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
from urllib.parse import urlsplit

from .. import store
from . import dashboard_dir, push_settings

MAX_DEVICES = 16
ENDPOINT_MAX = 2048
_HOSTS = ("fcm.googleapis.com",)
_SUFFIXES = (".push.services.mozilla.com", ".push.apple.com", ".notify.windows.com")


class Full(Exception):
    """A 17th device."""


def path_of(cfg, name: str):
    """A file under `push/`, without creating anything."""
    return store.agentic_dir(cfg) / "dashboard" / "push" / name


def push_dir(cfg):
    d = dashboard_dir(cfg) / "push"
    d.mkdir(exist_ok=True)
    os.chmod(d, 0o700)
    return d


def read_json(path, default):
    try:
        v = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return default
    return v if isinstance(v, type(default)) else default


def write_json(path, doc) -> None:
    tmp = f"{path}.{os.getpid()}.tmp"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as f:
        json.dump(doc, f)
    os.replace(tmp, path)


def subscriptions(cfg) -> list[dict]:
    rows = read_json(path_of(cfg, "subscriptions.json"), [])
    return [r for r in rows if isinstance(r, dict) and all(
        isinstance(r.get(k), str) for k in ("endpoint", "p256dh", "auth"))]


@contextlib.contextmanager
def _editing(cfg):
    """The subscription list, saved on a clean exit, under the lock."""
    d = push_dir(cfg)
    fd = os.open(d / "subscriptions.lock", os.O_WRONLY | os.O_CREAT, 0o600)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        rows = subscriptions(cfg)
        yield rows
        write_json(d / "subscriptions.json", rows)
    finally:
        os.close(fd)


def validate(sub) -> dict:
    """The `{endpoint, p256dh, auth}` of a browser's `PushSubscription` JSON; `ValueError` with
    the reason when it is not one this dashboard will send to."""
    from . import webpush as WP
    keys = sub.get("keys") if isinstance(sub, dict) else None
    endpoint = sub.get("endpoint") if isinstance(sub, dict) else None
    if not isinstance(keys, dict) or not isinstance(endpoint, str):
        raise ValueError("not a push subscription")
    if len(endpoint) > ENDPOINT_MAX or not all("!" <= c <= "~" and c != "\\" for c in endpoint):
        raise ValueError("bad endpoint")
    u = urlsplit(endpoint)
    host = (u.hostname or "").lower()
    if (u.scheme != "https" or u.username is not None or u.password is not None
            or u.port not in (None, 443)
            or not (host in _HOSTS or host.endswith(_SUFFIXES))):
        raise ValueError("the endpoint is not a known push service")
    try:
        WP.point(WP.unb64u(keys.get("p256dh")))
    except ValueError:
        raise ValueError("p256dh is not a P-256 point") from None
    try:
        ok = len(WP.unb64u(keys.get("auth"))) == 16
    except ValueError:
        ok = False
    if not ok:
        raise ValueError("auth is not 16 bytes")
    return {"endpoint": endpoint, "p256dh": keys["p256dh"], "auth": keys["auth"]}


def add(cfg, sub: dict, login, node) -> None:
    """Store a validated subscription; a repeat endpoint replaces its entry. `Full`."""
    entry = {**sub, "login": login, "node": node, "created": store.now_iso(),
             "last_ok": None, "last_error": None}
    with _editing(cfg) as rows:
        rows[:] = [r for r in rows if r["endpoint"] != sub["endpoint"]]
        if len(rows) >= MAX_DEVICES:
            raise Full(f"{MAX_DEVICES} devices are already subscribed")
        rows.append(entry)


def remove(cfg, endpoint: str) -> None:
    with _editing(cfg) as rows:
        rows[:] = [r for r in rows if r["endpoint"] != endpoint]


def send_all(cfg, payload: dict, *, poster=None, topic="nightwright") -> list[dict]:
    """One push per device: `{node, status, ok, error}` each. 404 / 410 removes the
    subscription; any other failure keeps it and records `last_error`. With push disabled
    nothing is sent and the list is empty. Never puts an endpoint or key in a result."""
    sett = push_settings(cfg)
    subs = subscriptions(cfg)
    if not sett["enabled"] or not subs:
        return []
    from . import webpush as WP
    key = WP.vapid_key(push_dir(cfg))
    out, seen = [], {}
    for s in subs:
        status, error = None, None
        try:
            status = WP.send(s, payload, key, sett["contact"], poster=poster, topic=topic)
            if not 200 <= status < 300:
                error = f"HTTP {status}"
        except Exception as e:                  # noqa: BLE001 - one device never stops the rest
            error = type(e).__name__            # the message could name the endpoint
        out.append({"node": s.get("node"), "status": status, "ok": error is None,
                    "error": error})
        seen[s["endpoint"]] = (status, error)
    with _editing(cfg) as rows:
        rows[:] = [r for r in rows if seen.get(r["endpoint"], (0,))[0] not in (404, 410)]
        for r in rows:
            if r["endpoint"] in seen:
                error = seen[r["endpoint"]][1]
                if error is None:
                    r["last_ok"] = store.now_iso()
                r["last_error"] = error
    return out


def summary(cfg, listeners) -> dict:
    """The `push` part of `nw dashboard status`: read-only."""
    enabled = push_settings(cfg)["enabled"]
    https = next((x for x in listeners or [] if x.get("name") == "https"), None)
    url = https.get("url") if https and https.get("state") == "listening" else None
    reason = None
    if not enabled:
        reason = "phone push is off"
    elif https is None:
        reason = "no HTTPS listener (is the dashboard running on the tailnet?)"
    elif https.get("reason") or not url:
        reason = https.get("reason") or "waiting"
    subs = subscriptions(cfg)
    oks = [s["last_ok"] for s in subs if s.get("last_ok")]
    return {"enabled": enabled, "secure_url": url, "reason": reason,
            "subscriptions": len(subs), "last_ok": max(oks) if oks else None}
