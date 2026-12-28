"""SPEC-0848: enrolling this computer with the human's ntfy server: the checks, then the key
encrypted by `systemd-creds` and `channel.json`. Nothing is written until every check has passed,
and nothing here ever prints the key."""
from __future__ import annotations

import ipaddress
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import urlsplit

from .. import store
from . import auth as A
from . import dashboard_dir
from . import ntfy as N
from . import push_store as PS

_KEY_RE = re.compile(r"tk_[A-Za-z0-9]{16,}")
_TOPIC_RE = re.compile(r"[-_A-Za-z0-9]{1,64}")
_DUMMY = "nw-dummy-value"


class Refused(Exception):
    """This address or this computer cannot be enrolled (exit 2)."""


class Failed(Exception):
    """A check of the server or the key, or writing the enrollment, failed (exit 1)."""


def parse_url(url: str) -> str:
    """`http://<tailnet IP>:<port>`, without a trailing slash. No host name, so that the key can
    only go to that address."""
    fix = (f"{url!r} is not http://<tailnet IP>:<port> (for example http://100.64.0.1:2586; "
           f"the server script prints it; `tailscale ip -4` on the server gives the IP)")
    try:
        u = urlsplit(url)
        port, host = u.port, u.hostname
        ip = ipaddress.ip_address(host or "")
    except ValueError:
        raise Refused(fix) from None
    if (u.scheme != "http" or not port or u.path not in ("", "/") or u.query or u.fragment
            or u.username is not None or u.password is not None or not A.is_tailnet_ip(ip)):
        raise Refused(fix)
    return f"http://{u.netloc}"


def check_topic(topic: str) -> str:
    if not _TOPIC_RE.fullmatch(topic or ""):
        raise Refused(f"{topic!r} is not a topic name (letters, digits, - and _)")
    return topic


def _has_tpm() -> bool:
    try:
        return subprocess.run(["systemd-creds", "has-tpm2", "--quiet"], capture_output=True,
                              timeout=N.CREDS_TIMEOUT_S).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def creds_bound_to() -> str:
    """What the key will be bound to, after a dummy value survived encrypt and decrypt."""
    bound = "host+tpm2" if _has_tpm() else "host"
    try:
        ok = N.unseal(N.seal(_DUMMY, bound)) == _DUMMY
    except N.KeyLocked as e:
        ok, why = False, str(e)
    else:
        why = "the dummy value came back changed"
    if not ok:
        raise Refused(f"`systemd-creds --user` cannot keep a key encrypted here ({why}). It needs "
                      f"systemd 256 or newer with its credential service; nw never stores the "
                      f"key unencrypted, so the channel stays off")
    return bound


def check_server(url: str, topic: str) -> None:
    """The server answers, and refuses both a message and a read without a login."""
    if not N.healthy(url):
        raise Failed(f"{url}/v1/health does not answer; check that ntfy runs there, that "
                     f"Tailscale is connected on both computers and that the port is open")
    try:
        post, read = N.anonymous(url, topic)
    except Exception as e:                          # noqa: BLE001
        raise Failed(f"{url} stopped answering ({type(e).__name__})") from None
    if 200 <= post < 300 or post == 400 or 200 <= read < 300:      # 400: let in, then rejected
        raise Failed(f"the server does not refuse a request without a login (message HTTP {post},"
                     f" read HTTP {read}): it is open to anyone on the tailnet. Run the server "
                     f"script there, then enroll again")
    if post not in N.REFUSED or read not in N.REFUSED:
        raise Failed(f"{url} gave an unexpected answer to a request without a login (message "
                     f"HTTP {post}, read HTTP {read}); is it an ntfy server? Wait and retry")


def check_key(url: str, topic: str, key: str, click: str | None) -> None:
    """A `tk_` key that cannot read the topic and can publish: one test message is sent."""
    if not _KEY_RE.fullmatch(key):
        raise Failed("this is not a key; do not enter a password here (a key starts with tk_, "
                     "and the server script shows it)")
    try:
        read = N.request(f"{url}/{topic}/json?poll=1", key=key)
    except Exception as e:                          # noqa: BLE001 - the text could name the key
        raise Failed(f"could not check the key ({type(e).__name__})") from None
    if 200 <= read < 300:
        raise Failed("this key can read the topic; use nw's send-only key from the server script")
    msg = {"title": "nightwright: test", "message": "This computer is enrolled.",
           "priority": N.PRIORITY_DECISION}
    if click:
        msg["click"] = click
    status, error = N.send(url, topic, key, msg)
    if error is None:
        return
    likely = {401: "the server does not know this key (mistyped, or cancelled by --new-key)",
              403: f"the key's user may not send to topic {topic} (another topic on the server?)",
              429: "the server limits this computer after too many attempts; wait and retry"}
    raise Failed(f"the test message was refused ({error}): "
                 f"{likely.get(status, 'see the ntfy log on the server')}")


def _replace(path: Path, data: bytes) -> None:
    tmp = Path(f"{path}.{os.getpid()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            os.fchmod(f.fileno(), 0o600)
            f.write(data)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def store_enrollment(cfg, url: str, topic: str, key: str, bound_to: str) -> None:
    """Encrypt the key, decrypt it back to compare, then write `key.cred` and, last,
    `channel.json`, each atomically. A failure leaves a previous enrollment as it was."""
    try:
        blob = N.seal(key, bound_to)
        if N.unseal(blob) != key:
            raise Failed("the encrypted key does not decrypt to what was typed; nothing stored")
        root = dashboard_dir(cfg) / "ntfy"
        root.mkdir(exist_ok=True)
        os.chmod(root, 0o700)
        cred = root / "key.cred"
        old = cred.read_bytes() if cred.is_file() else None
        _replace(cred, blob)
        try:
            PS.write_json(root / "channel.json", {"url": url, "topic": topic,
                                                  "key_bound_to": bound_to,
                                                  "created": store.now_iso()})
        except OSError:
            if old is None:
                cred.unlink(missing_ok=True)
            else:
                _replace(cred, old)
            raise
        (root / "last.json").unlink(missing_ok=True)      # of the enrollment before
    except (N.KeyLocked, OSError) as e:
        raise Failed(f"could not store the key: {e}") from None
