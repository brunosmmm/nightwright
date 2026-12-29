"""File-based mailbox between the conductor and stewards (SPEC-0183).

Addresses: `conductor`, `human`, `steward:<Project>` (project names from the registry). Each
address has an append-only inbox `<data_dir>/agentic/mailbox/<addr>.jsonl` of `nw.message.v1`
records with a monotonic per-inbox `seq` assigned under a per-inbox flock. Followers stream new
messages with a per-reader cursor (same model as the event stream). A message to the conductor
is mirrored into `events.jsonl` as a `message` event, so the conductor's one Monitor on the
event stream wakes on mail too."""
from __future__ import annotations

import json
import os
import sys
import time
import uuid
from pathlib import Path

from .. import worknames as WN
from . import codewatch as CW
from . import events as E
from . import store

SCHEMA = "nw.message.v1"
KINDS = ("question", "answer", "request", "info")
_STEWARD = "steward:"


def mailbox_dir(cfg) -> Path:
    return store.agentic_dir(cfg) / "mailbox"


def _inbox_path(cfg, addr) -> Path:
    return mailbox_dir(cfg) / f"{E._safe(addr)}.jsonl"


def _inbox_lock(cfg, addr) -> Path:
    return mailbox_dir(cfg) / f"{E._safe(addr)}.lock"


def known_addresses(cfg) -> list[str]:
    from ..rules import projects_payload
    try:
        names = [p["name"] for p in projects_payload(cfg)["projects"]]
    except Exception:
        names = []
    return ["conductor", "human"] + [f"{_STEWARD}{n}" for n in names]


def validate_address(cfg, addr) -> str:
    """Canonical address or ValueError. Steward project names match case-insensitively."""
    a = (addr or "").strip()
    if a in ("conductor", "human"):
        return a
    if a.lower().startswith(_STEWARD):
        name = a[len(_STEWARD):].strip()
        from ..rules import projects_payload
        known = [p["name"] for p in projects_payload(cfg)["projects"]]
        hit = {n.casefold(): n for n in known}.get(name.casefold())
        if not hit:
            raise ValueError(f"unknown steward project {name!r}; known: "
                             f"{', '.join(known) or '(none)'}")
        return f"{_STEWARD}{hit}"
    raise ValueError(f"unknown address {addr!r} (conductor | human | steward:<Project>)")


def _last_seq(path: Path) -> int:
    if not path.is_file():
        return 0
    last = 0
    with open(path, "rb") as f:
        for raw in f:
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if isinstance(rec, dict) and isinstance(rec.get("seq"), int):
                last = max(last, rec["seq"])
    return last


def send(cfg, *, to, frm, text, kind="info", campaign=None, re=None, needs_reply=None,
         campaign_from=None, campaigns=None, cause_key=None, options=None,
         recommendation=None, needs_user=None, covered_by=None, covered_campaigns=None,
         noticed=None) -> dict:
    """Append one message to `to`'s inbox; mirror conductor-bound mail into the event stream.
    `campaign_from` (SPEC-0431) marks an inferred stamp: `"text"` or `"re"`, only with a campaign.
    `noticed` (SPEC-0842) lists the channels (`"phone"`, `"desktop"`) that already report the
    message, so the dashboard's watcher sends no mail notice on them."""
    if campaign_from is not None and (campaign is None or campaign_from not in ("text", "re")):
        raise ValueError(f"campaign_from {campaign_from!r} needs a campaign and must be "
                         "'text' or 're'")
    to = validate_address(cfg, to)
    frm = validate_address(cfg, frm)
    if kind not in KINDS:
        raise ValueError(f"unknown kind {kind!r} ({' | '.join(KINDS)})")
    if not (text or "").strip():
        raise ValueError("empty message text")
    if needs_reply is None:
        needs_reply = kind in ("question", "request")
    path = _inbox_path(cfg, to)
    with E._locked(_inbox_lock(cfg, to)):
        seq = _last_seq(path) + 1
        rec = {"schema": SCHEMA, "id": f"{to}:{seq}", "seq": seq, "ts": store.now_iso(),
               "from": frm, "to": to, "kind": kind, "campaign": campaign, "re": re,
               "text": text, "needs_reply": bool(needs_reply)}
        if campaign_from:
            rec["campaign_from"] = campaign_from
        for key, value in (("campaigns", campaigns), ("cause_key", cause_key),
                           ("options", options), ("recommendation", recommendation),
                           ("needs_user", needs_user), ("covered_by", covered_by),   # SPEC-0769
                           ("covered_campaigns", covered_campaigns), ("noticed", noticed)):
            if value:                             # SPEC-0718: what a park question carries
                rec[key] = value
        if to == "conductor" and (Path(cfg["config_dir"]) / "secrets" / "federation.json").is_file():
            rec["msg_uid"] = uuid.uuid4().hex     # SPEC-0532: an enrolled host's mail carries its id
        line = (json.dumps(rec, ensure_ascii=False) + "\n").encode("utf-8")
        fd = os.open(path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            os.write(fd, line)
        finally:
            os.close(fd)
    if to == "conductor" or (to.startswith(_STEWARD) and not campaign):
        # SPEC-0863: steward mail without a campaign is in the stream for its project's view
        st = {}
        if campaign:
            try:
                st = store.read_state(cfg, campaign)
            except ValueError:
                st = {}
        project = st.get("project")
        if not campaign:                        # SPEC-0863: the recipient steward's, else the
            steward = next((a for a in (to, frm) if a.startswith(_STEWARD)), None)  # sender's
            project = steward[len(_STEWARD):] if steward else None
        data = {"msg_id": rec["id"], "from": frm, "kind": kind, "text": text, "re": re}
        if to != "conductor":
            data["to"] = to                     # `events.steward_mail`: not the conductor's
        E.append(cfg, "message", campaign=campaign, spec_id=st.get("spec_id"),
                 project=project, by=frm, data=data)
    return rec


def read_inbox(cfg, addr, after_seq=0) -> list[dict]:
    path = _inbox_path(cfg, addr)
    if not path.is_file():
        return []
    out = []
    with open(path, encoding="utf-8") as f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if isinstance(rec, dict) and isinstance(rec.get("seq"), int) \
                    and rec["seq"] > after_seq:
                out.append(rec)
    return out


def _all_messages(cfg) -> list[dict]:
    d = mailbox_dir(cfg)
    if not d.is_dir():
        return []
    out = []
    for p in sorted(d.glob("*.jsonl")):
        with open(p, encoding="utf-8") as f:
            for raw in f:
                try:
                    rec = json.loads(raw)
                except ValueError:
                    continue
                if isinstance(rec, dict) and rec.get("id"):
                    out.append(rec)
    return out


# A reply seq is a short decimal. Longer than this, `int()` raises ValueError once the
# digit string passes the interpreter's limit, so the id is treated as missing.
_REPLY_SEQ_MAX_DIGITS = 18


def find_message(cfg, msg_id) -> dict | None:
    """The message with this id, or None. The id is `<addr>:<seq>` (the address may itself
    contain colons, as in `steward:P:5`), so only that inbox is streamed; a missing or
    malformed id is not an error."""
    if not isinstance(msg_id, str):
        return None
    addr, sep, seq_s = msg_id.rpartition(":")
    if not sep or not addr or not seq_s.isascii() or not seq_s.isdigit():
        return None
    if len(seq_s) > _REPLY_SEQ_MAX_DIGITS:
        return None
    path = _inbox_path(cfg, addr)
    if not path.is_file():
        return None
    try:
        want = int(seq_s)
    except ValueError:
        return None
    try:
        f = open(path, encoding="utf-8")
    except OSError:
        return None
    with f:
        for raw in f:
            raw = raw.strip()
            if not raw:
                continue
            try:
                rec = json.loads(raw)
            except ValueError:
                continue
            if not isinstance(rec, dict):
                continue
            if rec.get("id") == msg_id:
                return rec
            seq = rec.get("seq")
            if isinstance(seq, int) and seq > want:    # append-only; later lines are newer
                return None
    return None


def unanswered(cfg, addr) -> list[dict]:
    """Messages in `addr`'s inbox that need a reply and have none (no message `re` = id)."""
    addr = validate_address(cfg, addr)
    replied = {m.get("re") for m in _all_messages(cfg) if m.get("re")}
    return [m for m in read_inbox(cfg, addr) if m.get("needs_reply") and m["id"] not in replied]


def thread(cfg, msg_id) -> list[dict]:
    """The message and every reply to it (transitively): the root first, then replies in
    reply order (timestamps have one-second resolution, so they cannot order a fast thread)."""
    msgs = _all_messages(cfg)
    by_id = {m["id"]: m for m in msgs}
    if msg_id not in by_id:
        raise ValueError(f"no message {msg_id!r}")
    want, out = {msg_id}, [by_id[msg_id]]
    changed = True
    while changed:
        changed = False
        for m in msgs:
            if m.get("re") in want and m["id"] not in want:
                want.add(m["id"])
                out.append(m)
                changed = True
    return out


def summary_line(m: dict, names=None) -> str:
    camp = f" [{m['campaign']}]" if m.get("campaign") else ""
    if found := WN.resolve(names, m.get("campaign")):
        camp += f" ({WN.plain_name(found)})"
    re = f" re={m['re']}" if m.get("re") else ""
    line = f"{m['id']} {m['kind']} from={m['from']}{camp}{re}: {m['text']}".replace("\n", " ")
    return WN.one_line(line)                            # SPEC-0876: the other break characters


class Restart(int):
    """`follow`'s result when the caller must re-execute the follower on the new code
    (SPEC-0792): the number of messages printed, plus the `change` the watcher reported."""

    def __new__(cls, printed, change):
        self = super().__new__(cls, printed)
        self.change = change
        return self


def follow(cfg, addr, *, as_json=True, poll_s=2, out=None, max_events=None, stop=None,
           from_start=False, code_root=CW.AUTO, code_check_s=None, preflight=None) -> int:
    """Stream new messages for `addr` forever (one line each), holding the reader lock and
    advancing the cursor after each printed message. A new reader starts at the current end
    unless `from_start`. Returns the number printed. When nightwright's code changes (SPEC-0231) it
    prints one `code_changed` envelope and returns; `code_root=None` turns that watch off.
    With a `preflight` (SPEC-0792), a change that is safe to take over prints `code_reloaded`
    instead and returns a `Restart`."""
    addr = validate_address(cfg, addr)
    out = out or sys.stdout
    reader = f"mailbox:{addr}"
    printed = 0
    # set by a follower that re-executed itself; before any child process: none may inherit it
    resumed = E._resumed(os.environ.pop(E.RESUME_ENV, ""), reader)[0] is not None
    with E.reader_lock(cfg, reader):
        role = None
        if addr == "conductor":             # SPEC-0888
            from . import conductor_role as CR
            try:
                role = CR.watch(cfg, os.environ)
            except CR.Refused:
                if not resumed:
                    raise
                out.write(CR.lost_line(CR.read(cfg), as_json=as_json))  # restarted too late
                out.flush()
                return printed

        def role_lost() -> bool:
            rec = role.lost() if role is not None else None
            if rec is None:
                return False
            out.write(CR.lost_line(rec, as_json=as_json))
            out.flush()
            return True

        try:    # SPEC-0361: remember the herdr pane this inbox's owner lives in (env only)
            from . import conductor_cost
            conductor_cost.record_herdr_pane(cfg, addr)
        except Exception:
            pass
        if addr.startswith(_STEWARD):    # SPEC-0718: the wake needs the session's claude_pid
            try:
                from . import conductor_cost
                pid = os.environ.get("CLAUDE_PID") or ""
                conductor_cost.record_session(
                    cfg, addr, os.environ, refresh=True,
                    extra={"claude_pid": int(pid),       # SPEC-0792: a reused pid is not alive
                           "claude_start_ticks": conductor_cost._start_ticks(int(pid))}
                    if pid.isdigit() else None)
            except Exception:                    # never stops the follower
                pass
        watcher = CW.Watcher(CW.code_checkout() if code_root is CW.AUTO else code_root,
                             E.settings(cfg)["code_check_s"] if code_check_s is None
                             else code_check_s)
        cpath = E.cursors_dir(cfg) / f"{E._safe(reader)}.json"
        if not cpath.is_file():
            E.cursor_set(cfg, reader, 0 if from_start else _last_seq(_inbox_path(cfg, addr)))
        namer = None if as_json else WN.Cached(cfg)
        while True:
            if namer is not None:
                namer.clear()
            if role_lost():
                return printed
            after = E.cursor_get(cfg, reader)
            for m in read_inbox(cfg, addr, after):
                if role_lost():
                    return printed
                out.write((json.dumps(m, ensure_ascii=False) if as_json else summary_line(m, namer))
                          + "\n")
                out.flush()
                E.cursor_set(cfg, reader, m["seq"])
                printed += 1
                if max_events and printed >= max_events:
                    return printed
            change = watcher.poll(time.monotonic())
            if change:
                restart = CW.safe_to_restart(change, addr, preflight)
                out.write(E.code_changed_line(
                    reader, change, as_json=as_json,
                    etype="code_reloaded" if restart else "code_changed"))
                out.flush()
                return Restart(printed, change) if restart else printed
            if stop is not None and stop():
                return printed
            time.sleep(poll_s)
