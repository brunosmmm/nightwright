"""SPEC-0848: the watcher's `ntfy` channel: the channel record, the message, the send and the
status of the own ntfy server. Everything lives under `agentic/dashboard/ntfy/`; the channel is
on only while `channel.json` is there (`nw dashboard ntfy setup` writes it, see
`ntfy_setup.py`). The access token is only ever read into the `Authorization` header."""
from __future__ import annotations

import json
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote, urlsplit

from .. import store
from . import lifecycle as LC
from . import push_store as PS

UNIT = "nw-ntfy"
TOPIC = "nightwright"
TIMEOUT_S = 10
HEALTH_TIMEOUT_S = 3
MAX_LINES = 10
TEXT_MAX = 200
MESSAGE_MAX_BYTES = 4000       # ntfy refuses more than 4096 without attachments
PRIORITY_DECISION = 4
PRIORITY_STUCK = 5


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **kw):
        return None


def _open(req, timeout):
    """No redirect is followed and no proxy is taken from the environment."""
    return urllib.request.build_opener(urllib.request.ProxyHandler({}),
                                       _NoRedirect).open(req, timeout=timeout)


def root(cfg) -> Path:
    """Where the channel's files live, without creating anything."""
    return store.agentic_dir(cfg) / "dashboard" / "ntfy"


def channel(cfg) -> dict | None:
    """`channel.json`, or None when the channel is off."""
    rec = PS.read_json(root(cfg) / "channel.json", {})
    ok = all(isinstance(rec.get(k), str) and rec.get(k) for k in ("url", "topic"))
    return rec if ok else None


def token(cfg) -> str:
    try:
        return (root(cfg) / "publisher.token").read_text(encoding="utf-8").strip()
    except OSError:
        return ""


def click_base(cfg) -> str | None:
    """The dashboard's tailnet URL: the listening `tailnet` item of `server.json`. Never the
    top-level `url`, which may be loopback."""
    rec = LC.read_server_record(cfg)
    for x in (rec or {}).get("listeners") or []:
        if isinstance(x, dict) and x.get("name") == "tailnet" and x.get("state") == "listening" \
                and x.get("url"):
            return str(x["url"]).rstrip("/")
    return None


def _question_url(base, item) -> str:
    return f"{base}/#/q/{quote(item['key'][len('esc:'):], safe='')}"


def click_url(base, held, due) -> str:
    """The one due question, else the one item of the message, else the dashboard home."""
    questions = [i for i in due if i["key"].startswith("esc:")]
    if len(questions) == 1:
        return _question_url(base, questions[0])
    if len(held) == 1:
        key = held[0]["key"]
        if key.startswith("esc:"):
            return _question_url(base, held[0])
        for prefix in ("park:", "stuck:park:"):
            if key.startswith(prefix):
                cid = key[len(prefix):]
                if prefix == "park:":
                    cid = cid.rsplit(":", 1)[0]          # `park:<cid>:<seq>`
                return f"{base}/#/c/{quote(cid, safe='')}"
    return f"{base}/"


def message(title, held, due, base) -> dict:
    """One message about every item in `held` (non-empty), decisions first."""
    lines = [i["text"] for i in sorted(held, key=lambda i: i["stuck"])]
    if len(lines) > MAX_LINES:
        lines = lines[:MAX_LINES] + [f"and {len(lines) - MAX_LINES} more"]
    text = "\n".join(lines).encode("utf-8", "replace")[:MESSAGE_MAX_BYTES]
    msg = {"title": title, "message": text.decode("utf-8", "ignore"),
           "priority": PRIORITY_STUCK if any(i["stuck"] for i in held) else PRIORITY_DECISION}
    if base:
        msg["click"] = click_url(base, held, due)
    return msg


def publish(cfg, msg) -> dict:
    """Send one message as JSON to the server root: `{ok, status, error}`, also recorded in
    `last.json`. `error` never holds the token."""
    ch = channel(cfg)
    if ch is None:
        return {"ok": False, "status": None, "error": "the ntfy channel is not set up"}
    status, error = None, None
    tok = token(cfg)
    if not tok:
        error = "no publisher token (run `nw dashboard ntfy setup` again)"
    else:
        try:
            req = urllib.request.Request(
                ch["url"].rstrip("/") + "/", method="POST",
                # unescaped: ntfy also limits the size of the JSON body
                data=json.dumps({"topic": ch["topic"], **msg},
                                ensure_ascii=False).encode("utf-8", "replace"),
                headers={"Content-Type": "application/json", "Authorization": f"Bearer {tok}"})
            with _open(req, TIMEOUT_S) as res:
                status = res.status
        except urllib.error.HTTPError as e:
            status = e.code
        except Exception as e:                      # noqa: BLE001 - the text could name the token
            error = type(e).__name__
        if status is not None and not 200 <= status < 300:
            error = f"HTTP {status}"
    _record(cfg, error)
    return {"ok": error is None, "status": status, "error": error}


def _record(cfg, error) -> None:
    path = root(cfg) / "last.json"
    last = PS.read_json(path, {})
    if error is None:
        last["last_ok"] = store.now_iso()
    last["last_error"] = error
    try:
        PS.write_json(path, last)
    except OSError:
        pass                                        # the send itself already happened


def healthy(url) -> bool:
    try:
        with _open(urllib.request.Request(url.rstrip("/") + "/v1/health"),
                   HEALTH_TIMEOUT_S) as res:
            return json.loads(res.read(4096)).get("healthy") is True
    except Exception:                               # noqa: BLE001 - any failure: not healthy
        return False


def status(cfg) -> dict:
    """The `ntfy` part of `nw dashboard status` (read-only): the record plus `problems`."""
    out = {"set_up": False, "url": None, "topic": None, "unit": None, "healthy": None,
           "last_ok": None, "last_error": None, "problems": []}
    ch = channel(cfg)
    if ch is None:
        return out
    from . import auth as A
    name = ch.get("unit") or UNIT
    show = LC.systemctl_show(name)
    state = (show or {}).get("ActiveState")
    last = PS.read_json(root(cfg) / "last.json", {})
    out.update(set_up=True, url=ch["url"], topic=ch["topic"],
               unit={"name": f"{name}.service", "state": state}, healthy=healthy(ch["url"]),
               last_ok=last.get("last_ok"), last_error=last.get("last_error"))
    if state != "active":
        out["problems"].append(f"ntfy is set up but {name}.service is not active "
                               f"({state or 'unknown'}); logs: {LC.logs_command(name)}")
    try:
        ips = A.own_tailnet_ips(A.run_tailscale)
    except A.TailnetMissing:
        out["problems"].append("this computer has no tailnet address now (is Tailscale up?), "
                               "so the phone cannot reach ntfy")
    else:
        if urlsplit(ch["url"]).hostname not in ips:
            out["problems"].append(f"ntfy's address {ch['url']} is no longer this computer's; "
                                   f"run `nw dashboard ntfy setup` again")
    return out
