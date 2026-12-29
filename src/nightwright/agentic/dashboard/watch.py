"""SPEC-0836: the dashboard's one watcher. Each pass reads current state (never the event
stream), decides what waits on the human or is stuck, and sends at most one push per device, one
desktop notice and one ntfy message (SPEC-0848) for it (and one push and one desktop notice for
new mail). It writes only under `agentic/dashboard/`.

A channel (`phone`, `desktop`, `ntfy`) has its own sent times. It sends only when one of its items is
due, and the message then describes all of its items that are past their hold.

SPEC-0855: on `ntfy`, a question that may have buttons (`ntfy_buttons.eligible`) is a message of
its own, at most `MAX_PER_PASS` per pass; the grouped message holds the other items only.

SPEC-0842: unread mail to `human` is a second notice of its own on the `phone` and `desktop`
channels, sent once. Each of them keeps the highest inbox `seq` it has dealt with.

SPEC-0977: on `ntfy`, one message per absence with the opening sentences of the away story
(`story_notice.py`)."""
from __future__ import annotations

import datetime as dt
import fcntl
import os
import threading

from .. import escalations as ESC
from .. import events as EV
from .. import mailbox as M
from .. import queue as Q
from .. import store
from ... import notify as NT
from ...render import warn
from . import notify_settings, push_settings
from . import ntfy as NF
from . import ntfy_buttons as NB
from . import push_store as PS
from . import story_notice as SN

RETRY_S = 60
MAIL_LINES, MAIL_LINE_CHARS = 5, 120
_WATCHDOG = ("runner_dead", "lease_stale", "runner_journal_silent")


def _now():
    return dt.datetime.now().astimezone()


def _decision(key, hold, line=None, text=None):
    """`line` is the desktop notice's (None: no desktop notice); `text` is ntfy's."""
    return {"key": key, "stuck": False, "hold": hold, "line": line, "desktop": line is not None,
            "text": text or line}


def _stuck(key, hold, line):
    return {"key": key, "stuck": True, "hold": hold, "line": line, "desktop": True, "text": line}


def _question_line(rec) -> str:
    first = next(iter(str(rec.get("question") or "").strip().splitlines()), "")
    return f"{rec['id']} {rec.get('campaign') or '-'}: {first}"[:NF.TEXT_MAX]


def _escalations(cfg, now, confirm_s):
    # `_live` only reads: a stale record is left for a follower to withdraw
    return [{**_decision(f"esc:{r['id']}", 0, text=_question_line(r)), "rec": r,
             "once": r.get("kind") == "steward_unwatched"}        # SPEC-0874
            for r in ESC.list_all(cfg, "open") if ESC._live(cfg, r)]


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


def _conductor(cfg, now, confirm_s):
    """SPEC-0874: the open absence episode, sent once per channel."""
    absence = EV.conductor_absence(cfg, now)
    if not absence or not absence["since"]:           # no open episode
        return []
    count = EV.waiting_count(absence["waiting"])
    item = _stuck(f"conductor:{absence['since']}", 0, f"{absence['text']}; {count} waiting")
    push = {k: absence[k] for k in ("state", "since", "until")}
    return [{**item, "once": True, "conductor": {**push, "waiting": count}}]


def _watchdog(cfg, now, confirm_s):
    out, episode = [], EV.conductor_episode(cfg)
    for _, type_, cid, data in EV.watchdog_checks(cfg, now, save_facts=False):
        if type_ in _WATCHDOG:
            out.append(_stuck(f"stuck:{type_}", confirm_s, type_))
        elif type_ == "park_undecided" and data.get("owner") == "conductor" and not episode \
                and EV.reader_holder(cfg, "conductor") is None:
            out.append(_stuck(f"stuck:park:{cid}", confirm_s, f"{cid}: park undecided"))
    return out


# (key prefix, reader): a reader that fails keeps its keys' state, so nothing is sent twice
_SOURCES = (("esc:", _escalations), ("park:", _parks), ("stuck:", _watchdog),
            ("conductor:", _conductor))


def remind_s(cfg) -> float:
    try:
        return float(ESC.settings(cfg)["remind_s"] or 0)
    except (TypeError, ValueError):
        return float(ESC.DEFAULTS["remind_s"])


def desktop_on(cfg) -> bool:
    """Off when the dashboard's notices are, or when the human turned the escalation notifier off
    or replaced it."""
    return notify_settings(cfg)["desktop"] and ESC.settings(cfg)["notify"] == "auto"


def title_of(items) -> str:
    if len(items) == 1 and "conductor" in items[0]:
        return "nightwright: conductor absent"
    return "nightwright: " + ("decision waiting" if any(not i["stuck"] for i in items)
                              else "the queue is stuck")


def desktop_text(items) -> tuple[str, str]:
    return title_of(items), "\n".join(i["line"] for i in sorted(items, key=lambda i: i["stuck"]))


def mail_text(msgs) -> tuple[str, str]:
    lines = [" ".join(f"{m.get('from')}: {m.get('text')}".split())[:MAIL_LINE_CHARS]
             for m in msgs[:MAIL_LINES]]
    if len(msgs) > MAIL_LINES:
        lines.append(f"and {len(msgs) - MAIL_LINES} more")
    return "nightwright: new mail", "\n".join(lines)


class Watcher:
    """Test seams: `clock` (an aware `datetime`), `poster` (the push POST) and `runner` (runs
    the desktop notifier's argv)."""

    def __init__(self, cfg, *, log=None, clock=_now, poster=None, runner=None):
        self.cfg, self.clock, self.poster, self.runner = cfg, clock, poster, runner
        self.log = log or warn
        self._interval_s = None             # set by tests; else from `cfg` (SPEC-0871)
        self._stop = threading.Event()
        self._thread = None
        self._said: set[str] = set()

    @property
    def interval_s(self):
        if self._interval_s is None:
            return notify_settings(self.cfg)["interval_s"]
        return self._interval_s

    @interval_s.setter
    def interval_s(self, value):
        self._interval_s = value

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
        ntfy = NF.channel(self.cfg) is not None
        if not (phone or desktop or ntfy):
            return
        d = PS.push_dir(self.cfg)
        fd = os.open(d / "watch.lock", os.O_WRONLY | os.O_CREAT, 0o600)
        try:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return                                  # another dashboard is sending
            self._locked_pass(d / "watch.json", phone, desktop, ntfy)
            if ntfy:
                self._story_notice()
        finally:
            os.close(fd)

    def _locked_pass(self, path, phone, desktop, ntfy):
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
        if isinstance(state.get("mail"), dict):
            new["mail"] = dict(state["mail"])           # a channel that is off keeps its mark
        channels = [("phone", items, self._push)] if phone else []
        if desktop:
            channels.append(("desktop", [i for i in items if i["desktop"]], self._desktop))
        every = remind_s(cfg)
        def holds(i, name):                  # SPEC-0874: a sent `once` item is not repeated
            entry = seen[i["key"]]
            return stamp - entry["first"] >= i["hold"] \
                and not (i.get("once") and entry.get(name) is not None)

        for name, mine, send in channels:
            held = [i for i in mine if holds(i, name)]
            due = [i for i in held if seen[i["key"]].get(name) is None
                   or (every > 0 and stamp - seen[i["key"]][name] >= every)]
            if not due or stamp < new["retry"].get(name, 0):
                continue
            try:
                ok = send(held, due)
            except Exception as e:                      # noqa: BLE001 - keep serving
                self._warn(f"{name} send failed: {type(e).__name__}: {e}")
                ok = False
            if ok:
                new["retry"].pop(name, None)
                for i in held:
                    seen[i["key"]][name] = stamp
            else:
                new["retry"][name] = stamp + RETRY_S
        if ntfy:
            held = [i for i in items if holds(i, "ntfy")]
            self._ntfy_channel(held, seen, new["retry"], stamp, every)
        try:                                            # after the items: their marks are kept
            self._mail(new, stamp, [n for n, on in (("phone", phone), ("desktop", desktop)) if on])
        except Exception as e:                          # noqa: BLE001 - the items' state is saved
            self._warn(f"cannot read mail: {type(e).__name__}: {e}")
        if new != state:
            PS.write_json(path, new)

    def _story_notice(self):
        """SPEC-0977: its failure leaves the other notices as they are."""
        try:
            SN.run(self.cfg, self.clock(), self._warn)
        except Exception as e:                          # noqa: BLE001 - keep serving
            self._warn(f"story notice failed: {type(e).__name__}: {e}")

    def _mail(self, new, stamp, channels):
        """SPEC-0842: one notice per channel for the unread mail it has not dealt with. Only
        reads the inbox and the follower's cursor."""
        inbox = sorted(M.read_inbox(self.cfg, "human"), key=lambda m: m["seq"])
        cursor = EV.cursor_get(self.cfg, "mailbox:human")
        last = inbox[-1]["seq"] if inbox else 0
        marks = new.setdefault("mail", {})
        for name in channels:
            key = f"mail_{name}"
            mark = marks.get(name)
            if not isinstance(mark, int):
                marks[name] = last                      # the history is not reported
                continue
            mark = marks[name] = min(mark, last)
            unread = [m for m in inbox if m["seq"] > max(mark, cursor)
                      and m.get("from") != "human" and name not in (m.get("noticed") or ())]
            if not unread:
                marks[name] = last
                new["retry"].pop(key, None)
                continue
            if stamp < new["retry"].get(key, 0):
                continue
            send = self._push_mail if name == "phone" else self._desktop_mail
            try:
                ok = send(unread)
            except Exception as e:                      # noqa: BLE001 - keep serving
                self._warn(f"{name} send failed: {type(e).__name__}: {e}")
                ok = False
            if ok:
                new["retry"].pop(key, None)
                marks[name] = last
            else:
                new["retry"][key] = stamp + RETRY_S

    def _push(self, held, due) -> bool:
        others = [i for i in held if "conductor" not in i]
        payload = {"v": 1, "waiting": sum(not i["stuck"] for i in others),
                   "stuck": any(i["stuck"] for i in others)}
        for i in held:
            if "conductor" in i:                        # SPEC-0874: states and a count, no names
                payload["conductor"] = i["conductor"]
        return self._send_push(payload)

    def _push_mail(self, unread) -> bool:
        # no Topic: the push service must not replace one notice with another
        return self._send_push({"v": 1, "mail": len(unread)}, topic=None)

    def _send_push(self, payload, **kw) -> bool:
        results = PS.send_all(self.cfg, payload, poster=self.poster, **kw)
        for r in results:
            if not r["ok"]:
                self._warn(f"push to {r['node']} failed: {r['error']}")
        return any(r["ok"] for r in results)

    def _desktop(self, held, due) -> bool:
        return self._notice(*desktop_text(held))

    def _desktop_mail(self, unread) -> bool:
        return self._notice(*mail_text(unread))

    def _notice(self, title, body) -> bool:
        via, argv, error = NT.auto_argv(title, body, urgency="critical")
        out = NT.run_argv(argv, via, error, runner=self.runner)
        if not out["ok"]:
            self._warn(f"desktop notice failed: {out['error']}")
        return out["ok"]

    def _ntfy_channel(self, held, seen, retry, stamp, every):
        """SPEC-0855: each due question that may have buttons alone, then one message about the
        other items. Only what was delivered gets a sent time."""
        def due(i):
            sent = seen[i["key"]].get("ntfy")
            return sent is None or (every > 0 and stamp - sent >= every)

        base = NF.click_base(self.cfg)
        alone, grouped = [], []
        for i in held:
            ok, why = self._may_have_buttons(i, base)
            (alone if ok else grouped).append(i)
            if why == NB.PARK_PENDING:          # sent without now, again once it has parked
                seen[i["key"]]["ntfy_buttons"] = True
        single = sorted((i for i in alone if due(i) or seen[i["key"]].get("ntfy_buttons")),
                        key=lambda i: (seen[i["key"]].get("ntfy") or 0, i["key"]))
        wanted = [i for i in grouped if due(i)]
        if not (single or wanted) or stamp < retry.get("ntfy", 0):
            return
        failed = False
        for i in single[:NB.MAX_PER_PASS]:
            try:
                out = self._ntfy_question(i, base, stamp)
            except Exception as e:                      # noqa: BLE001 - keep serving
                self._warn(f"ntfy send failed: {type(e).__name__}: {e}")
                out = {"ok": False, "status": 0}
            if out["ok"]:
                seen[i["key"]]["ntfy"] = stamp
                seen[i["key"]].pop("ntfy_buttons", None)
                continue
            failed = True
            if out["status"] is None:           # no answer at all: do not wait for each one
                wanted = []
                break
        if wanted:
            try:
                ok = self._ntfy(grouped, wanted)
            except Exception as e:                      # noqa: BLE001 - keep serving
                self._warn(f"ntfy send failed: {type(e).__name__}: {e}")
                ok = False
            if ok:
                for i in grouped:
                    seen[i["key"]]["ntfy"] = stamp
            failed = failed or not ok
        if failed:
            retry["ntfy"] = stamp + RETRY_S
        else:
            retry.pop("ntfy", None)

    def _may_have_buttons(self, item, base) -> tuple[bool, str]:
        if "rec" not in item:
            return False, "not a question"
        try:
            return NB.eligible(self.cfg, item["rec"], base)
        except Exception as e:                          # noqa: BLE001 - then without buttons
            self._warn(f"no buttons for {item['key']}: {type(e).__name__}: {e}")
            return False, "unreadable"

    def _ntfy_question(self, item, base, stamp) -> dict:
        rec = item["rec"]
        codes = NB.mint(self.cfg, rec, stamp)
        out = {"ok": False}
        try:
            out = NF.publish(self.cfg, NB.message(title_of([item]), rec, base, codes))
        finally:
            if not out["ok"]:
                NB.discard(self.cfg, codes, stamp)
        if not out["ok"]:
            self._warn(f"ntfy send failed: {out['error']}")
        return out

    def _ntfy(self, held, due) -> bool:
        out = NF.publish(self.cfg, NF.message(title_of(held), held, due, NF.click_base(self.cfg)))
        if not out["ok"]:
            self._warn(f"ntfy send failed: {out['error']}")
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
