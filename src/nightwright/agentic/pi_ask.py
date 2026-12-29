"""SPEC-0891: ask the account whether a set's models answer, before a Pi run starts.

`pi_exec.mjs --ask` sends one minimal request per model (no tools, no project content). The
answers are kept in this process's memory, keyed by provider, model and the modification time
of Pi's `auth.json`, so signing in again forgets them."""
from __future__ import annotations

import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

from . import runproc as RP

TTL_S = {"answered": 24 * 3600, "refused": 3600, "signin": 3600}
TIMEOUT_S = 30.0
_CACHE: dict[tuple, tuple[str, float]] = {}
_LOCK = threading.Lock()         # the cache; never held across the request
_ASK_LOCK = threading.Lock()     # one request at a time
_REFUSED_RE = re.compile(r"model (\S+/\S+) refused by the account")
_SIGNIN_RE = re.compile(r"sign in to ([a-z0-9_-]+) again")


def refused_text(spec: str) -> str:
    return f"model {spec} refused by the account"


def signin_text(provider: str) -> str:
    return f"sign in to {provider} again"


def _auth_mtime(environ) -> int:
    env = os.environ if environ is None else environ
    agent = str(env.get("PI_CODING_AGENT_DIR") or "").strip()
    base = Path(agent) if agent else Path(env.get("HOME") or os.path.expanduser("~")) / ".pi" / "agent"
    try:
        return (base / "auth.json").stat().st_mtime_ns
    except OSError:
        return 0


def _get(spec: str, mtime: int, now: float) -> str | None:
    """The live cached answer for `spec`; `spec` with no `/` is a provider-wide sign-in."""
    hit = _CACHE.get((spec, mtime))
    return hit[0] if hit and hit[1] > now else None


def _put(spec: str, mtime: int, result: str, now: float) -> None:
    ttl = TTL_S.get(result)
    if ttl:                                     # `unknown` is never kept
        _CACHE[(spec, mtime)] = (result, now + ttl)


def _call(specs: list[str], environ, run) -> dict:
    env = os.environ if environ is None else environ
    node = RP._resolve_binary("node", env)
    if not node:
        return {}
    try:
        rec = (run or subprocess.run)(
            [node, str(RP._pi_exec_script()), "--ask", *specs],
            capture_output=True, text=True, timeout=TIMEOUT_S, env=dict(env))
        lines = (rec.stdout or "").strip().splitlines()
        doc = json.loads(lines[-1]) if lines else {}
    except (OSError, subprocess.TimeoutExpired, json.JSONDecodeError):
        return {}
    return doc if isinstance(doc, dict) else {}


def _fault(specs, mtime: int, now: float) -> str | None:
    for spec in specs:
        provider = spec.split("/", 1)[0]
        result = _get(spec, mtime, now)
        if _get(provider, mtime, now) == "signin" or result == "signin":
            return signin_text(provider)
        if result == "refused":
            return refused_text(spec)
    return None


def cached_fault(specs, environ=None) -> str | None:
    """The fault already known for any of `specs` (`provider/id`); no request is made."""
    with _LOCK:
        return _fault(specs, _auth_mtime(environ), time.monotonic())


def model_fault(specs, environ=None, *, run=None) -> str | None:
    """The fault of `specs`, asking the account for those not answered recently. An `unknown`
    answer (network, rate limit, timeout, no result) holds nothing."""
    specs = list(dict.fromkeys(specs))
    with _ASK_LOCK:
        with _LOCK:
            mtime, now = _auth_mtime(environ), time.monotonic()
            need = [s for s in specs if _get(s, mtime, now) is None]
            if not need or _fault(specs, mtime, now) is not None:
                return _fault(specs, mtime, now)
        answers = _call(need, environ, run)
        with _LOCK:
            mtime, now = _auth_mtime(environ), time.monotonic()    # a refresh rewrites auth.json
            for spec in specs:
                if spec in need:
                    _put(spec, mtime, str(answers.get(spec)), now)
                else:                           # keep it across the refresh
                    for (old, _), (result, until) in list(_CACHE.items()):
                        if old == spec and until > now:
                            _CACHE[(spec, mtime)] = (result, until)
            return _fault(specs, mtime, now)


def remember(error: str, environ=None) -> None:
    """Keep the fault a run reported, so the gate holds the step while it would recur."""
    with _LOCK:
        mtime, now = _auth_mtime(environ), time.monotonic()
        m = _REFUSED_RE.search(error)
        if m:
            _put(m.group(1), mtime, "refused", now)
        m = _SIGNIN_RE.search(error)
        if m:
            _put(m.group(1), mtime, "signin", now)


def reset() -> None:
    """Tests: forget the answers."""
    with _LOCK:
        _CACHE.clear()
