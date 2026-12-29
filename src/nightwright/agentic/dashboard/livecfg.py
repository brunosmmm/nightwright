"""The running dashboard's settings (SPEC-0871): `config.yaml` is reread when it changes, with the
runner's load and check, and applied in place to the one `cfg` every part of the server holds.

Two private keys of that `cfg` carry what the documents need: `STAMP`, a hash of the settings (a
document with another stamp is never served), and `STATE`, the load error and the settings that
need a restart. A `cfg` without them is never reloaded. A file that does not load leaves the
previous settings in use. Writes nothing."""
from __future__ import annotations

import hashlib
import json
import threading
from pathlib import Path

from ... import config
from ...render import warn
from .. import store
from . import push_settings, settings

STAMP = "_config_stamp"
STATE = "_config_state"
ERROR_MAX = 200
RESTART_HOW = "restart the dashboard (systemctl --user restart nw-dashboard)"
BIND_HOW = ("not used by the running service: set the address and port with "
            "`nw dashboard install --bind … --port …`")
_LOCK = threading.Lock()            # an in-place update against `view()`


def view(cfg) -> dict:
    """A copy of `cfg` for one build, so it never mixes old and new settings; `cfg` itself when
    nothing reloads it."""
    if STAMP not in cfg:
        return cfg
    with _LOCK:
        return dict(cfg)


def state(cfg) -> dict:
    """`health.config`: `{load_error, restart_required}`."""
    return cfg.get(STATE) or {"load_error": None, "restart_required": []}


def mark(cfg) -> tuple:
    """The settings' part of a watermark: empty when nothing reloads `cfg`."""
    if STAMP not in cfg:
        return ()
    return (("config", cfg[STAMP], json.dumps(cfg.get(STATE), sort_keys=True)),)


class Stamped(dict):
    """A document that knows the settings it was built with, for an open stream."""
    stamp = None


def stamped(doc, stamp):
    """`doc` carrying `stamp`; unchanged without one, or when it is not a mapping."""
    if stamp is None or not isinstance(doc, dict):
        return doc
    out = Stamped(doc)
    out.stamp = stamp
    return out


def _canonical(v):
    if isinstance(v, dict):
        return {str(k): _canonical(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_canonical(x) for x in v]
    return v


def settings_stamp(cfg) -> str:
    """A hash of the loaded settings, the `_*` keys left out: the same for the same settings in
    any process, defined with no file, and not moved by a comment."""
    doc = _canonical({k: v for k, v in cfg.items() if not str(k).startswith("_")})
    data = json.dumps(doc, sort_keys=True, default=str).encode("utf-8")
    return hashlib.sha256(data).hexdigest()[:16]


def _restart_values(cfg) -> dict:
    """The settings the running server cannot apply, parsed."""
    from . import lifecycle as LC
    push = push_settings(cfg)
    return {"push.enabled": push["enabled"], "push.https_port": push["https_port"],
            "code_check_s": LC.code_check_s(cfg), "bind": settings(cfg)["bind"]}


def _say(line: str) -> None:
    try:
        warn(line)
    except (Exception, SystemExit):     # noqa: BLE001 - Rich exits on a dead stderr
        pass


class LiveConfig:
    """`check()` costs one stat while `config.yaml` is unchanged. Construction loads the file when
    there is one, so an edit made after the caller's own load is not missed."""

    def __init__(self, cfg, loader=config.load_config, *, log=None):
        self.cfg, self.loader = cfg, loader
        self.log = log or _say
        self.cache = None                   # the shared snapshot cache, once `bind` ran
        self._reload_lock = threading.Lock()
        config_dir = cfg.get("config_dir")
        self.path = Path(config_dir) / "config.yaml" if config_dir else None
        self._key = None                    # the file's `(mtime_ns, size)` last dealt with
        self._keys = set(cfg)               # what the previous load set
        self._error = None
        self._start = None                  # `_restart_values` of the start-up settings
        stamp = settings_stamp(cfg)
        with _LOCK:
            cfg[STAMP] = stamp
            cfg[STATE] = {"load_error": None, "restart_required": []}
        self.check()
        self._start = _restart_values(cfg)

    def bind(self, cache) -> None:
        """Expire `cache` (and what hangs off it) after each reload; `cache.live` is this."""
        self.cache, cache.live = cache, self

    def view(self) -> dict:
        return view(self.cfg)

    def state(self) -> dict:
        return state(self.cfg)

    def check(self) -> None:
        """Apply a changed file. Never raises: it runs in front of every request."""
        from .. import queue as Q
        if self.path is None:
            return
        try:
            if Q._stat_key(self.path) == self._key:
                return
            with self._reload_lock:
                self._reload(Q)
        except Exception as e:              # noqa: BLE001 - keep serving
            self.log(f"nw dashboard: config.yaml check failed: {type(e).__name__}: {e}")

    def _reload(self, Q) -> None:
        key = Q._stat_key(self.path)
        if key == self._key:
            return
        try:
            live = [c for c in store.list_campaigns(self.cfg)
                    if c.get("state") not in Q.TERMINAL_STATES]
            new = Q.load_user_config(self.path, self.loader, live, key, self.cfg)
        except (Exception, SystemExit) as e:    # noqa: BLE001 - the previous settings stay
            self._failed(e)
        else:
            if new is None:                 # rewritten while we read it: the next check
                return
            self._apply(Q, new)
            for *_, message in Q.campaign_profile_errors(new, live):    # SPEC-0986
                self.log(f"nw dashboard: {message}")
        self._expire()
        # last: a request that finds the key unchanged must find the caches expired too
        self._key = key

    def _apply(self, Q, new: dict) -> None:
        changed = Q.config_diff(self.cfg, new)
        stamp = settings_stamp(new)
        with _LOCK:
            self.cfg[STAMP] = stamp         # first: what was built before is old from here on
            self.cfg.update(new)
            for k in self._keys - set(new):
                self.cfg.pop(k, None)
            self._keys = set(new)
            self._error = None
            self.cfg[STATE] = {"load_error": None, "restart_required": self._restarts()}
        if changed:
            self.log(f"nw dashboard: config.yaml applied: {', '.join(changed)}")

    def _failed(self, e: BaseException) -> None:
        # the file by its name: a long path would push the reason past the limit
        text = f"{type(e).__name__}: {e}".replace(str(self.path), self.path.name)
        message = " ".join(text.split())[:ERROR_MAX]
        if self._error is not None and self._error["message"] == message:
            return
        self._error = {"message": message, "since": store.now_iso()}
        with _LOCK:
            self.cfg[STATE] = {**self.cfg[STATE], "load_error": dict(self._error)}
        self.log(f"nw dashboard: config.yaml does not load: {message}")

    def _restarts(self) -> list[dict]:
        if self._start is None:             # the construction load: these are the start-up ones
            return []
        now = _restart_values(self.cfg)
        out = []
        for name, value in now.items():
            if value == self._start[name] or (name == "push.https_port"
                                              and not now["push.enabled"]):
                continue
            out.append({"key": f"agentic.dashboard.{name}",
                        "how": BIND_HOW if name == "bind" else RESTART_HOW})
        return out

    def _expire(self) -> None:
        from . import flowcards
        flowcards.forget()                  # profile limits per campaign
        if self.cache is not None:
            self.cache.aggregate = None     # SPEC-0614: its reader's memo
            self.cache.expire(wrote=True)   # the roadmap and ideas caches with it
