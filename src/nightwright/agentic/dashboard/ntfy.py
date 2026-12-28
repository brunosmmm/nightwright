"""SPEC-0848: the watcher's `ntfy` channel: the channel record, the key, the message, the send
and the status, against the human's ntfy server on another computer of the tailnet. Everything
lives under `agentic/dashboard/ntfy/`; the channel is on only while `channel.json` is there
(`nw dashboard ntfy enroll` writes it, see `ntfy_enroll.py`). The send-only key is on disk only
as `key.cred`, encrypted by `systemd-creds`; in plain text it is only in memory and in the
`Authorization` header."""
from __future__ import annotations

import json
import subprocess
import urllib.error
import urllib.request
from pathlib import Path
from urllib.parse import quote

from .. import store
from . import lifecycle as LC
from . import push_store as PS

TOPIC = "nw-alerts"
CRED_NAME = "nw-ntfy-key"
CREDS_TIMEOUT_S = 30
TIMEOUT_S = 10
HEALTH_TIMEOUT_S = 3
MAX_LINES = 10
TEXT_MAX = 200
MESSAGE_MAX_BYTES = 4000       # ntfy refuses more than 4096 without attachments
PRIORITY_DECISION = 4
PRIORITY_STUCK = 5
# ntfy checks who may publish before it reads the message, so an impossible priority tells the two
# apart without delivering anything: 401 / 403 refused, 400 accepted
PROBE_HEADERS = {"X-Priority": "9"}
REFUSED = (401, 403)

# what `nw dashboard status` can report: (what is wrong, what to do); the guide lists each
PROBLEMS = {
    "unreachable": ("the ntfy server does not answer",
                    "check that the server computer is on, that ntfy runs there and that "
                    "Tailscale is connected on both computers"),
    "key_refused": ("the ntfy server refuses the key",
                    "get a new key on the server (`--new-key`), then enroll again with "
                    "`nw dashboard ntfy enroll URL`"),
    "key_locked": ("the stored key cannot be decrypted on this computer",
                   "enroll again with `nw dashboard ntfy enroll URL`"),
    "open": ("the ntfy server accepts messages without a login",
             "run the server script on that computer again"),
}


class KeyLocked(Exception):
    """`systemd-creds` cannot do its work here."""


_keys: dict = {}            # path -> (what the file was, key): in memory only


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


def _creds(args, data: bytes) -> bytes:
    """One `systemd-creds --user` call; the secret travels on standard input and output only."""
    try:
        p = subprocess.run(["systemd-creds", "--user", f"--name={CRED_NAME}", *args, "-", "-"],
                           input=data, capture_output=True, timeout=CREDS_TIMEOUT_S)
    except (OSError, subprocess.SubprocessError) as e:
        raise KeyLocked(f"systemd-creds: {type(e).__name__}") from None
    if p.returncode != 0:
        said = p.stderr.decode("utf-8", "replace").strip()[-300:]
        raise KeyLocked(f"systemd-creds exited {p.returncode}: {said}")
    return p.stdout


def seal(secret: str, bound_to: str) -> bytes:
    """`secret` encrypted for this user and computer; `bound_to` is `host+tpm2` or `host`."""
    return _creds([f"--with-key={bound_to}", "encrypt"], secret.encode("utf-8"))


def unseal(blob: bytes) -> str:
    return _creds(["decrypt"], blob).decode("utf-8", "replace")


def load_key(cfg) -> str:
    """The key, decrypted when first needed and again when `key.cred` changes. `KeyLocked`."""
    path = root(cfg) / "key.cred"
    try:
        st = path.stat()
        mark = (st.st_ino, st.st_mtime_ns, st.st_size)
        had = _keys.get(str(path))
        if had and had[0] == mark:
            return had[1]
        blob = path.read_bytes()
    except OSError as e:
        raise KeyLocked(f"key.cred: {type(e).__name__}") from None
    key = unseal(blob)
    _keys[str(path)] = (mark, key)
    return key


def click_base(cfg) -> str | None:
    """The dashboard's tailnet URL: the listening `tailnet` item of `server.json`. Never the
    top-level `url`, which may be loopback."""
    rec = LC.read_server_record(cfg)
    for x in (rec or {}).get("listeners") or []:
        if isinstance(x, dict) and x.get("name") == "tailnet" and x.get("state") == "listening" \
                and x.get("url"):
            return str(x["url"]).rstrip("/")
    return None


def question_url(base, esc_id) -> str:
    return f"{base}/#/q/{quote(esc_id, safe='')}"


def _question_url(base, item) -> str:
    return question_url(base, item['key'][len('esc:'):])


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


def request(url, *, key=None, data=None, headers=None, timeout=TIMEOUT_S) -> int:
    """The HTTP status of one request (a POST when there is `data`). Raises when there is no
    answer."""
    h = dict(headers or {})
    if key:
        h["Authorization"] = f"Bearer {key}"
    try:
        with _open(urllib.request.Request(url, data=data, headers=h), timeout) as res:
            return res.status
    except urllib.error.HTTPError as e:
        return e.code


def send(url, topic, key, msg) -> tuple[int | None, str | None]:
    """One message as JSON to the server root: `(status, error)`; `error` never holds the key."""
    try:
        # unescaped: ntfy also limits the size of the JSON body
        body = json.dumps({"topic": topic, **msg}, ensure_ascii=False).encode("utf-8", "replace")
        status = request(url.rstrip("/") + "/", key=key, data=body,
                         headers={"Content-Type": "application/json"})
    except Exception as e:                      # noqa: BLE001 - the text could name the key
        return None, type(e).__name__
    return status, None if 200 <= status < 300 else f"HTTP {status}"


def publish(cfg, msg) -> dict:
    """Send `msg` through the enrolled channel: `{ok, status, error}`, also in `last.json`."""
    ch = channel(cfg)
    if ch is None:
        return {"ok": False, "status": None, "error": "the ntfy channel is not enrolled"}
    try:
        key = load_key(cfg)
    except KeyLocked:
        status, error = None, PROBLEMS["key_locked"][0]
    else:
        status, error = send(ch["url"], ch["topic"], key, msg)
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


def anonymous(url, topic) -> tuple[int, int]:
    """The statuses of a message and of a read without a login (nothing is delivered)."""
    base = f"{url.rstrip('/')}/{quote(topic, safe='')}"
    return (request(base, data=b"", headers=PROBE_HEADERS, timeout=HEALTH_TIMEOUT_S),
            request(f"{base}/json?poll=1", timeout=HEALTH_TIMEOUT_S))


def _is_open(url, topic) -> bool:
    try:
        post, read = anonymous(url, topic)
    except Exception:                               # noqa: BLE001 - no answer: not known open
        return False
    return 200 <= post < 300 or post == 400 or 200 <= read < 300


def _refuses(url, topic, key) -> bool:
    """401 is an unknown key; a send-only key that is known is answered 403 here."""
    try:
        return request(f"{url.rstrip('/')}/{quote(topic, safe='')}/auth", key=key,
                       timeout=HEALTH_TIMEOUT_S) == 401
    except Exception:                               # noqa: BLE001
        return False


def status(cfg) -> dict:
    """The `ntfy` part of `nw dashboard status` (read-only): the record plus `problems`."""
    out = {"enrolled": False, "url": None, "topic": None, "key_bound_to": None, "healthy": None,
           "last_ok": None, "last_error": None, "problems": []}
    ch = channel(cfg)
    if ch is None:
        return out
    url, topic = ch["url"], ch["topic"]
    last = PS.read_json(root(cfg) / "last.json", {})
    out.update(enrolled=True, url=url, topic=topic, key_bound_to=ch.get("key_bound_to"),
               healthy=healthy(url), last_ok=last.get("last_ok"),
               last_error=last.get("last_error"))
    found = []
    try:
        key = load_key(cfg)
    except KeyLocked:
        key = None
        found.append("key_locked")
    if not out["healthy"]:
        found.append("unreachable")
    else:
        if (key and _refuses(url, topic, key)) or out["last_error"] in ("HTTP 401", "HTTP 403"):
            found.append("key_refused")
        if _is_open(url, topic):
            found.append("open")
    out["problems"] = [f"ntfy ({url}): {PROBLEMS[p][0]}; {PROBLEMS[p][1]}" for p in found]
    return out
