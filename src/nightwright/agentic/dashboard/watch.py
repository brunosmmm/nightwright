"""SPEC-0836: the dashboard's one watcher. Each pass reads current state (never the event
stream), decides what waits on the human or is stuck, and sends at most one push per device and
one desktop notice. It writes only under `agentic/dashboard/`.

A channel (`phone`, `desktop`) has its own sent times. It sends only when one of its items is
due, and the message then describes all of its items that are past their hold."""
from __future__ import annotations

import datetime as dt
import fcntl
import os
import sys
import threading

from .. import escalations as ESC
from .. import events as EV
from .. import queue as Q
from .. import store
from ... import notify as NT
from . import notify_settings, push_settings
from . import push_store as PS

RETRY_S = 60
_WATCHDOG = ("runner_dead", "lease_stale", "runner_journal_silent")


def _now():
    return dt.datetime.now().astimezone()


def _decision(key, hold, line=None):
    return {"key": key, "stuck": False, "hold": hold, "line": line, "desktop": line is not None}


def _stuck(key, hold, line):
    return {"key": key, "stuck": True, "hold": hold, "line": line, "desktop": True}


def _escalations(cfg, now, confirm_s):
    # `_live` only reads: a stale record is left for a follower to withdraw
    return [_decision(f"esc:{r['id']}", 0) for r in ESC.list_all(cfg, "open") if ESC._live(cfg, r)]


def _parks(cfg, now, confirm_s):
    out, sett = [], EV.settings(cfg)
    for st in store.list_campaigns(cfg):
        if st.get("state") != "PARKED":
            continue
        reason = (st.get("park") or {}).get("reason")
        if reason == "human_decision" or Q.park_owner(reason) != "human":
            continue
        seq = Q.park_view(cfg, st, now, sett)["park_seq"]
        out.append(_decision(f"park:{st['id']}:{seq}", confirm_s,
                             f"{st['id']}: parked ({reason})"))
    return out


def _watchdog(cfg, now, confirm_s):
    out = []
    for _, type_, cid, data in EV.watchdog_checks(cfg, now, save_facts=False):
        if type_ in _WATCHDOG:
            out.append(_stuck(f"stuck:{type_}", confirm_s, type_))
        elif type_ == "park_undecided" and data.get("owner") == "conductor" \
                and EV.reader_holder(cfg, "conductor") is None:
            out.append(_stuck(f"stuck:park:{cid}", confirm_s, f"{cid}: park undecided"))
    return out


# (key prefix, reader): a reader that fails keeps its keys' state, so nothing is sent twice
_SOURCES = (("esc:", _escalations), ("park:", _parks), ("stuck:", _watchdog))


def remind_s(cfg) -> float:
    try:
        return float(ESC.settings(cfg)["remind_s"] or 0)
    except (TypeError, ValueError):
        return float(ESC.DEFAULTS["remind_s"])


def desktop_on(cfg) -> bool:
    """Off when the dashboard's notices are, or when the human turned the escalation notifier off
    or replaced it."""
    return notify_settings(cfg)["desktop"] and ESC.settings(cfg)["notify"] == "auto"


def desktop_text(items) -> tuple[str, str]:
    title = "nightwright: " + ("decision waiting" if any(not i["stuck"] for i in items)
                               else "the queue is stuck")
    return title, "\n".join(i["line"] for i in sorted(items, key=lambda i: i["stuck"]))


class Watcher:
    """Test seams: `clock` (an aware `datetime`), `poster` (the push POST) and `runner` (runs
    the desktop notifier's argv)."""

    def __init__(self, cfg, *, log=None, clock=_now, poster=None, runner=None):
        self.cfg, self.clock, self.poster, self.runner = cfg, clock, poster, runner
        self.log = log or (lambda line: print(line, file=sys.stderr))
        self.interval_s = notify_settings(cfg)["interval_s"]
        self._stop = threading.Event()
        self._thread = None
        self._said: set[str] = set()

    def _warn(self, line):
        """Each distinct problem once, not every `interval_s`."""
        if line not in self._said and len(self._said) < 100:
            self._said.add(line)
            try:
                self.log(f"notify: {line}")
            except OSError:
                pass

    def run_pass(self) -> None:
        phone = push_settings(self.cfg)["enabled"] and bool(PS.subscriptions(self.cfg))
        desktop = desktop_on(self.cfg)
        if not (phone or desktop):
            return
        d = PS.push_dir(self.cfg)
        fd = os.open(d / "watch.lock", os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return                                  # another dashboard is sending
            self._locked_pass(d / "watch.json", phone, desktop)
        finally:
            os.close(fd)

    def _locked_pass(self, path, phone, desktop):
        cfg, now = self.cfg, self.clock()
        stamp = now.timestamp()
        state = PS.read_json(path, {})
        old = state.get("items") if isinstance(state.get("items"), dict) else {}
        confirm_s = notify_settings(cfg)["confirm_s"]
        items, seen = [], {}
        for prefix, source in _SOURCES:
            try:
                found = source(cfg, now, confirm_s)
            except Exception as e:                      # noqa: BLE001 - the others still run
                self._warn(f"cannot read {prefix[:-1]} items: {type(e).__name__}: {e}")
                seen.update((k, v) for k, v in old.items() if k.startswith(prefix))
                continue
            for i in found:
                items.append(i)
                seen[i["key"]] = dict(old.get(i["key"]) or {"first": stamp})
        new = {"items": seen, "retry": dict(state.get("retry") or {})}
        channels = [("phone", items, self._push)] if phone else []
        if desktop:
            channels.append(("desktop", [i for i in items if i["desktop"]], self._desktop))
        every = remind_s(cfg)
        for name, mine, send in channels:
            held = [i for i in mine if stamp - seen[i["key"]]["first"] >= i["hold"]]
            due = [i for i in held if seen[i["key"]].get(name) is None
                   or (every > 0 and stamp - seen[i["key"]][name] >= every)]
            if not due or stamp < new["retry"].get(name, 0):
                continue
            try:
                ok = send(held)
            except Exception as e:                      # noqa: BLE001 - keep serving
                self._warn(f"{name} send failed: {type(e).__name__}: {e}")
                ok = False
            if ok:
                new["retry"].pop(name, None)
                for i in held:
                    seen[i["key"]][name] = stamp
            else:
                new["retry"][name] = stamp + RETRY_S
        if new != state:
            PS.write_json(path, new)

    def _push(self, held) -> bool:
        payload = {"v": 1, "waiting": sum(not i["stuck"] for i in held),
                   "stuck": any(i["stuck"] for i in held)}
        results = PS.send_all(self.cfg, payload, poster=self.poster)
        for r in results:
            if not r["ok"]:
                self._warn(f"push to {r['node']} failed: {r['error']}")
        return any(r["ok"] for r in results)

    def _desktop(self, held) -> bool:
        title, body = desktop_text(held)
        via, argv, error = NT.auto_argv(title, body, urgency="critical")
        out = NT.run_argv(argv, via, error, runner=self.runner)
        if not out["ok"]:
            self._warn(f"desktop notice failed: {out['error']}")
        return out["ok"]

    def _run(self):
        while not self._stop.is_set():
            try:
                self.run_pass()
            except Exception as e:                      # noqa: BLE001 - never take the server down
                self._warn(f"pass failed: {type(e).__name__}: {e}")
            self._stop.wait(self.interval_s)

    def start(self):
        self._thread = threading.Thread(target=self._run, name="dashboard-notify", daemon=True)
        self._thread.start()

    def stop(self):
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=2)
