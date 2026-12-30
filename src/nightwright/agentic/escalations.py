"""Escalation records (SPEC-0232): `ESC-NNNN` question-to-the-human files under
`<agentic_dir>/escalations/`, created by `nw queue escalate`, which also parks the campaign as
`human_decision` (the human-owned reason of SPEC-0222), appends an `escalation` event, mails
`human` and runs a configurable desktop notifier. Answering (SPEC-0235) only records the answer. Its
carrier applies it: the conductor for a record with a campaign, reminded while the campaign stays
parked on it (SPEC-0821: `park_remind`), else whoever the record names, who records the result
(SPEC-0766: `apply`).
A record with a recommendation and a non-human-only `topic` times out (SPEC-0425): the follower
emits `escalation_timeout` once it is due and the conductor auto-applies the recommendation
(`answer --auto`), which a later human / steward answer may reverse.

Lock order is always the campaign's `item_lock`, then the escalations lock."""
from __future__ import annotations

import contextlib
import datetime as dt
import json
import os
import re
import socket
import subprocess

from .. import notify as _notify_mod
from .. import worknames as WN
from ..export import _atomic_write
from . import events as E
from . import mailbox as M
from . import store

SCHEMA = "nw.escalation.v1"
STATUSES = ("open", "answered", "withdrawn")
DEFAULTS = {"notify": "auto", "remind_s": 3600, "auto_apply_after_s": 1800,
            "apply_remind_s": 1800, "park_apply_remind_s": 300}
# SPEC-0425: every escalation names what it is about; only `AUTO_TOPICS` may time out
TOPICS = ("recovery", "judgment", "scope", "product", "spend_ceiling", "spend_diverging",
          "manual_ac", "push_main", "pr_merge", "human_checkout", "human_settings", "security")
AUTO_TOPICS = ("recovery", "judgment")
HUMAN_ONLY_TOPICS = tuple(t for t in TOPICS if t not in AUTO_TOPICS)
RECOVERY_KINDS = frozenset({"red_main", "worker_lost"})   # topic-less: counts as `recovery`
HUMAN_ONLY_KINDS = frozenset({"cost"})                    # whatever the topic says (SPEC-0422)
NOTIFY_TIMEOUT_S = _notify_mod.NOTIFY_TIMEOUT_S      # alias; the sender owns it
_ID_RE = re.compile(r"^ESC-(\d{4,})$")
_SUBST_RE = re.compile(r"\{(id|campaign|question|recommendation|project|idea|spec|work)\}")


def settings(cfg) -> dict:
    ag = cfg.get("agentic")
    esc = ag.get("escalations") if isinstance(ag, dict) else None
    return {**DEFAULTS, **(esc if isinstance(esc, dict) else {})}      # malformed: defaults


def auto_apply_after_s(cfg) -> float:
    """`agentic.escalations.auto_apply_after_s`; a malformed or negative value is the default,
    0 disables timeouts (SPEC-0425)."""
    try:
        v = float(settings(cfg)["auto_apply_after_s"])
    except (TypeError, ValueError):
        return float(DEFAULTS["auto_apply_after_s"])
    return v if v >= 0 else float(DEFAULTS["auto_apply_after_s"])


# ---- topics and eligibility (SPEC-0425) ------------------------------------------------------

def topic_of(rec: dict) -> str | None:
    """The record's topic; `recovery` for a topic-less `RECOVERY_KINDS` record; else None (a
    legacy record, or an unknown topic string)."""
    t = rec.get("topic")
    if t is None:
        return "recovery" if rec.get("kind") in RECOVERY_KINDS else None
    return t if t in TOPICS else None


def eligibility(rec: dict) -> tuple[bool, str]:
    """`(eligible, why)`: may this record's recommendation be auto-applied once due?"""
    if rec.get("kind") in HUMAN_ONLY_KINDS:
        return False, f"kind {rec.get('kind')} is human-only"
    if rec.get("recommendation") is None:
        return False, "no recommendation"
    t = topic_of(rec)
    if t is None:
        return False, "no topic"
    if t in HUMAN_ONLY_TOPICS:
        return False, f"topic {t} is human-only"
    return True, f"topic {t} with a recommendation"


def eligible(rec: dict) -> bool:
    return eligibility(rec)[0]


def human_only(rec: dict) -> bool:
    """SPEC-0704: only the human answers this record. Every topic outside `AUTO_TOPICS` counts,
    a missing or unknown one included; a topic-less `RECOVERY_KINDS` record is `recovery`."""
    return rec.get("kind") in HUMAN_ONLY_KINDS or topic_of(rec) not in AUTO_TOPICS


def _auto_block(cfg, rec: dict, created: dt.datetime) -> dict:
    ok, why = eligibility(rec)
    after = auto_apply_after_s(cfg)
    due = None
    if ok and after > 0:
        due = store.now_iso(created + dt.timedelta(seconds=after))
    elif ok:
        why += "; timeouts disabled (auto_apply_after_s: 0)"
    return {"eligible": ok, "due_at": due, "why": why}


def _until_s(ts, now) -> float | None:
    """Seconds from `now` to `ts` (negative once past), None when unparseable."""
    try:
        t = dt.datetime.fromisoformat(ts)
    except (TypeError, ValueError):
        return None
    if t.tzinfo is None:
        t = t.astimezone()
    return (t - now).total_seconds()


def auto_marker(rec: dict, now) -> str:
    """The `nw escalations list` / brief marker: `auto-applied`, `reversed`, `due in 12m`,
    `due now`, `human-only`, or `-` (no recommendation, a legacy record, disabled)."""
    a = rec.get("answer") or {}
    if a.get("auto"):
        return "auto-applied"
    if any((h.get("answer") or {}).get("auto") for h in rec.get("answer_history") or []
           if isinstance(h, dict)):
        return "reversed"
    auto = rec.get("auto") if isinstance(rec.get("auto"), dict) else {}
    if rec.get("status") == "open" and auto.get("eligible") and auto.get("due_at"):
        left = _until_s(auto["due_at"], now)
        if left is None:
            return "-"
        return "due now" if left <= 0 else f"due in {max(1, int(left // 60))}m"
    if rec.get("kind") in HUMAN_ONLY_KINDS or rec.get("topic") in HUMAN_ONLY_TOPICS:
        return "human-only"
    return "-"


# ---- storage ---------------------------------------------------------------------------------

def escalations_dir(cfg):
    return store.agentic_dir(cfg) / "escalations"


def _lock_path(cfg):
    return escalations_dir(cfg) / ".lock"


def _path(cfg, esc_id):
    return escalations_dir(cfg) / f"{esc_id}.json"


def signature(cfg) -> tuple:
    """Sorted (name, size, mtime_ns) of the record files; `stat()` calls only. A cheap change
    signal for pollers (the TUI escalation inbox, the dashboard watermark, SPEC-0401)."""
    d = escalations_dir(cfg)
    out = []
    if d.is_dir():
        for p in d.glob("ESC-*.json"):
            try:
                st = p.stat()
            except OSError:
                continue
            out.append((p.name, st.st_size, st.st_mtime_ns))
    return tuple(sorted(out))


def _ids(cfg) -> list[int]:
    d = escalations_dir(cfg)
    if not d.is_dir():
        return []
    return sorted(int(m.group(1)) for p in d.glob("ESC-*.json")
                  if (m := _ID_RE.match(p.stem)))


def _write(cfg, rec: dict) -> None:
    _atomic_write(_path(cfg, rec["id"]), json.dumps(rec, indent=2, ensure_ascii=False) + "\n")


def read(cfg, esc_id) -> dict:
    """The record, or ValueError for an unknown or unreadable id."""
    if not _ID_RE.match(esc_id or ""):
        raise ValueError(f"not an escalation id: {esc_id!r} (ESC-NNNN)")
    p = _path(cfg, esc_id)
    if not p.is_file():
        raise ValueError(f"no escalation {esc_id}")
    try:
        rec = json.loads(p.read_text(encoding="utf-8"))
    except ValueError as e:
        raise ValueError(f"escalation {esc_id} is unreadable: {e}")
    if not isinstance(rec, dict):
        raise ValueError(f"escalation {esc_id} is unreadable: not an object")
    if rec.get("status") == "open":
        rec["carrier"] = carrier_of(rec)                  # SPEC-0766, SPEC-0821: older records
    return rec


def list_all(cfg, status=None) -> list[dict]:
    """Records, newest first; only those with `status` when given."""
    out = []
    for n in reversed(_ids(cfg)):
        try:
            rec = read(cfg, f"ESC-{n:04d}")
        except ValueError:
            continue
        if status is None or rec.get("status") == status:
            out.append(rec)
    return out


def _campaign_state(cfg, cid) -> dict | None:
    try:
        return store.read_state(cfg, cid)
    except (ValueError, OSError):
        return None


def _live(cfg, rec: dict) -> bool:
    """An open record is live while its campaign is PARKED `human_decision` or holds a
    `human_decision` park request (a campaign-less record is always live)."""
    cid = rec.get("campaign")
    if not cid:
        return True
    st = _campaign_state(cfg, cid)
    if st is None:
        return False
    if st.get("state") == "PARKED" and (st.get("park") or {}).get("reason") == "human_decision":
        return True
    return (st.get("park_requested") or {}).get("reason") == "human_decision"


def _open_records(cfg, campaign) -> list[dict]:
    return [r for r in list_all(cfg, "open") if r.get("campaign") == campaign]


def names_open_question(cfg, text) -> bool:
    """Does `text` name an open question for the human without a campaign (one about a checkout,
    which several parked campaigns wait for)?"""
    named = set(re.findall(r"\bESC-\d+\b", text or ""))
    return any(r["id"] in named and not r.get("campaign") and human_only(r)
               for r in list_all(cfg, "open"))


def open_for(cfg, campaign) -> dict | None:
    """The live open escalation of `campaign`, or None. A record whose campaign left the
    `human_decision` park by another route does not count."""
    for rec in _open_records(cfg, campaign):
        if _live(cfg, rec):
            return rec
    return None


def latest_for(cfg, campaign) -> dict | None:
    """The newest record of `campaign`, whatever its status."""
    for n in reversed(_ids(cfg)):
        with contextlib.suppress(ValueError):
            rec = read(cfg, f"ESC-{n:04d}")
            if rec.get("campaign") == campaign:
                return rec
    return None


def open_live(cfg) -> list[dict]:
    return [r for r in list_all(cfg, "open") if _live(cfg, r)]


def _mutate(cfg, esc_id, fn) -> dict:
    """Re-read `esc_id` under the escalations lock, apply `fn(rec)` and write it back."""
    with E._locked(_lock_path(cfg)):
        rec = read(cfg, esc_id)
        fn(rec)
        _write(cfg, rec)
    return rec


def _create(cfg, fields: dict, plan: dict | None = None) -> dict:
    """Allocate the next id and write the `open` record, both under the escalations lock. With
    the `plan` of a question without a campaign, an open record of the same question is joined
    instead (SPEC-0704), so two concurrent calls create one record."""
    with E._locked(_lock_path(cfg)):
        if plan is not None:
            same = _match(cfg, plan)
            if same:
                return _join(cfg, same["id"], plan["by"], _plan_pictures(plan))
            if plan.get("existing"):
                raise ValueError(f"{plan['existing']} changed since the plan; re-run")
        ids = _ids(cfg)
        esc_id = f"ESC-{(ids[-1] if ids else 0) + 1:04d}"
        now = dt.datetime.now().astimezone()
        rec = {"schema": SCHEMA, "id": esc_id, "created": store.now_iso(now), **fields,
               "status": "open", "mail_id": None, "notified": None, "reminded_at": None,
               "answer": None, "answered_by": None, "answered_at": None, "withdrawn": None}
        rec["auto"] = _auto_block(cfg, rec, now)
        _write(cfg, rec)
    return rec


# ---- who asked, about what (SPEC-0704) -------------------------------------------------------

def is_steward(addr) -> bool:
    return str(addr or "").startswith(M._STEWARD)


def askers(rec: dict) -> list[str]:
    """Everyone who asked this question; an older record has only `by`."""
    got = rec.get("askers")
    if isinstance(got, list) and got:
        return [str(a) for a in got]
    return [rec["by"]] if rec.get("by") else []


def carrier_of(rec: dict) -> str:
    """Who carries out the answer: the conductor for a record with a campaign, whoever asked
    (SPEC-0821); without one (SPEC-0766) the stored `carrier`, else the first asker when it is a
    steward, else the conductor."""
    if rec.get("campaign"):
        return "conductor"
    if rec.get("carrier"):
        return str(rec["carrier"])
    first = next(iter(askers(rec)), "")
    return first if is_steward(first) and not rec.get("campaigns") else "conductor"


def actor(rec: dict) -> str:
    """Who applies the answer, for a sentence: the conductor, or the steward that carries a
    question without a campaign."""
    who = carrier_of(rec)
    if is_steward(who):
        return f"the {who[len(M._STEWARD):]} steward"
    return "the conductor"


def _check_carrier(cfg, carrier, project) -> str:
    """The checked `--carrier`: `conductor`, or the steward of the record's own project."""
    c = str(carrier or "").strip()
    if c == "conductor":
        return c
    if is_steward(c) and project:
        try:
            c = M.validate_address(cfg, c)
        except ValueError as e:
            raise ValueError(f"--carrier: {e}")
        if c[len(M._STEWARD):].casefold() == project.casefold():
            return c
    raise ValueError(f"--carrier {carrier!r} is not the conductor or the steward of the "
                     f"record's project ({project or 'it has none'})")


def subject(cfg, rec: dict) -> str:
    """The campaign id with its work name, or the project with its idea and spec, named as in
    every message (SPEC-0693); only the project without either, "" for a record about nothing."""
    if rec.get("campaign"):
        return _campaign_ref(cfg, rec)
    if rec.get("campaigns"):                                    # SPEC-0718
        return f"{rec.get('project')}: {', '.join(rec['campaigns'])}"
    return WN.plain_name(_names(cfg, rec)) if _has_work(rec) else rec.get("project") or ""


def _same_text(a, b) -> bool:
    return " ".join(str(a or "").split()).casefold() == " ".join(str(b or "").split()).casefold()


def _joinable(rec: dict, new: dict) -> bool:
    """The same question, and both or neither for the human only: a human-only question must not
    time out with the other, nor a recovery wait for the human."""
    return _same_text(rec.get("question"), new["question"]) and human_only(rec) == human_only(new)


def _match(cfg, plan: dict) -> dict | None:
    """The open record of the same question without a campaign, or None. Another question on the
    same idea or spec raises: it is usually a rewording (`another` allows it)."""
    keys = [k for k in ("idea_id", "spec_id") if plan.get(k)]
    other = None
    for rec in reversed(list_all(cfg, "open")):
        if rec.get("campaign") or rec.get("project") != plan["project"]:
            continue
        if rec["id"] == plan.get("replaces"):       # SPEC-0769: its successor is another record
            continue
        if keys:
            if not any(rec.get(k) == plan[k] for k in keys):
                continue
        elif rec.get("idea_id") or rec.get("spec_id"):
            continue
        if _joinable(rec, plan):
            if plan.get("carrier") and plan["carrier"] != carrier_of(rec):
                raise ValueError(f"{rec['id']} is carried out by {carrier_of(rec)}, not "
                                 f"{plan['carrier']}; drop --carrier to join it")
            return rec
        other = other or rec
    if other and keys and not plan.get("another"):
        raise ValueError(f"{other['id']} already asks about {subject(cfg, other)}: "
                         f"{_cut(other.get('question') or '', 120)!r}; use that record, or pass "
                         f"--another when this is a separate question")
    return None


# the chat sessions a command runs in: Claude Code, Cursor, Pi (SPEC-0828, SPEC-0838)
_SESSION_VARS = ("CLAUDE_CODE_SESSION_ID", "CURSOR_CONVERSATION_ID", "PI_SESSION_ID")


def _chat_sessions() -> list[str]:
    return list(dict.fromkeys(v for k in _SESSION_VARS if (v := os.environ.get(k))))


def _plan_pictures(plan: dict) -> list[tuple[dict, str]]:
    """SPEC-1002: `(record attachment, fact)` of each picture of `plan`; the facts are its last."""
    atts = plan.get("attachments") or []
    return [({k: a[k] for k in ("sha256", "role", "caption")}, f)
            for a, f in zip(atts, plan["facts"][-len(atts):])] if atts else []


def _join(cfg, esc_id, frm, pictures=()) -> dict:
    """Add `frm` to the askers of an open record, the chat session to its `sessions`
    (SPEC-0828) and the `pictures` it does not hold to its `attachments` and facts (SPEC-1002)
    (the escalations lock is held)."""
    rec = read(cfg, esc_id)
    if rec.get("status") != "open":
        raise ValueError(f"{esc_id} changed since the plan; re-run")
    changed = frm not in askers(rec)
    if changed:
        rec["askers"] = [*askers(rec), frm]
    new = [s for s in _chat_sessions() if s not in (rec.get("sessions") or [])]
    if new:
        rec["sessions"] = [*(rec.get("sessions") or []), *new]
        changed = True
    held = {a.get("sha256") for a in rec.get("attachments") or []}
    for att, fact in pictures:
        if att["sha256"] not in held:
            rec["attachments"] = [*(rec.get("attachments") or []), att]
            rec["facts"] = [*(rec.get("facts") or []), fact]
            changed = True
    if changed:
        _write(cfg, rec)
    return {**rec, "existing": True}


def _subject(cfg, frm, project, idea, spec) -> dict:
    """The checked `project`, `idea_id` and `spec_id` of a question without a campaign. The spec
    is checked for its form only: a draft may live in another checkout."""
    from . import queue as Q
    own = frm[len(M._STEWARD):] if is_steward(frm) else None
    if project:
        try:
            project = M.validate_address(cfg, f"{M._STEWARD}{project}")[len(M._STEWARD):]
        except ValueError as e:
            raise ValueError(str(e).replace("unknown steward project", "unknown project"))
    if own and project and project != own:
        raise ValueError(f"{frm} cannot ask about {project}, only about {own}")
    project = project or own
    if idea:
        task = Q._idea_task(cfg, idea.strip())
        if task is None:
            raise ValueError(f"unknown idea {idea}")
        idea = Q._canon_id((task.properties.get("ID") or "").strip() or idea)
        theirs = (task.properties.get("PROJECT") or "").strip() or None
        if theirs and project and theirs.casefold() != project.casefold():
            raise ValueError(f"{idea} belongs to {theirs}, not {project}")
        project = project or theirs
        spec = spec or (task.properties.get("SPEC") or "").strip() or None
    if spec:
        spec = Q._canon_id(spec)
        if not Q._is_dep_id(spec):
            raise ValueError(f"--spec {spec!r} is not a spec id (SPEC-NNNN or PROJ-NNNN)")
    if (idea or spec) and not project:
        raise ValueError(f"{idea or spec} has no project; pass --project")
    if idea or spec:
        for st in store.list_campaigns(cfg):
            if st.get("state") != "PARKED":
                continue
            if (idea and Q._canon_id(Q._idea_id_of(st) or "") == idea) or (
                    spec and st.get("spec_id") == spec and st.get("project") == project):
                raise ValueError(f"{st['id']} is parked on {idea or spec}; hand it to the human "
                                 f"with: {defer_command(st['id'])}")
    return {"project": project, "idea_id": idea or None, "spec_id": spec or None}


def defer_command(cid) -> str:
    return f"nw queue escalate {cid} --defer --question \"<question>\" --yes"


# ---- escalate --------------------------------------------------------------------------------

_DEFER_FINDINGS, _DEFER_DETAIL_CHARS = 10, 300
_PICTURE_FINDINGS, _PICTURE_TITLE_CHARS = 10, 80


def _check_recommend(recommend, opts) -> None:
    if not opts:
        raise ValueError("--recommend needs at least one --option")
    if not 1 <= recommend <= len(opts):
        raise ValueError(f"--recommend {recommend} is not an option (1-{len(opts)})")


def _deferral(cfg, st: dict, given: list) -> tuple[list[dict], list[str]]:
    """SPEC-0630: the options and the facts of a deferral of the parked `st`: the caller's
    `given` options, else the default ones. A "ship with follow-ups" default stores the finding
    ids it waives, and then every finding is a fact."""
    from . import queue as Q
    park = st.get("park") or {}
    origin = park.get("escalated_from") or park.get("reason")
    try:
        findings = answerable_findings(cfg, st)
    except (ValueError, OSError, KeyError, TypeError):    # an unreadable review: still defer
        findings = []
    allowed = Q.RESUME_ALLOWLIST.get(origin)
    target = allowed[0] if allowed else park.get("resume_to") or "IMPLEMENTING"
    again = f"One more try: resume --to {target} with the open findings as the brief"
    if origin == "loop_exhausted":
        again += ", reset the loop counter"
    cap = (st.get("cost") or {}).get("cap_usd")
    if origin == "cost_cap" and cap is not None:
        again += f", raise the cost cap to ${1.5 * float(cap):.2f}"
    options, ship = [{"label": again}], False
    if not given and findings and st.get("kind") != "merge":
        ids = [f["id"] for f in findings]
        try:                              # offered only when answering it can be planned
            ov = _plan_override(cfg, {"id": "ESC-0000", "campaign": st["id"]}, ids, (),
                                "ship with follow-ups")
        except ValueError:
            pass
        else:
            label = (f"Ship with follow-ups: waive the {len(ids)} open findings "
                     f"({', '.join(ids)}), file them as follow-ups and review again")
            if ov["implicitly_attested"]:
                label += (f", including {len(ov['implicitly_attested'])} unmet acceptance "
                          f"criteria")
            options.append({"label": label, "waive": ids})
            ship = True
    options.append({"label": "Abandon the campaign"})
    shown = findings if ship else findings[:_DEFER_FINDINGS]
    facts = [f"parked {origin}: {_cut(park.get('detail') or '', _DEFER_DETAIL_CHARS)}",
             *(f"{f['id']}: {f['severity']}: {f['title']}" for f in shown)]
    if len(findings) > len(shown):
        facts.append(f"and {len(findings) - len(shown)} more findings")
    return given or [{"n": i, **o} for i, o in enumerate(options, 1)], facts


def _picture_facts(cfg, st: dict) -> list[str]:
    """SPEC-1001: one fact per finding of `st` that has stored pictures, then the command that
    lists them. The findings are those of the stored code review, else of the parked spec
    review. Any error gives no fact: it never stops an escalation."""
    from . import attachments as ATT
    from . import queue as Q
    from .followups import finding_key
    try:
        pictures = ATT.finding_pictures(cfg, st)
        if not pictures:
            return []
        if (st.get("last_review") or {}).get("verdicts"):
            findings = answerable_findings(cfg, st)
        else:
            findings = (Q._load_spec_review_for_park(cfg, st) or {}).get("findings") or []
        named = {}
        for f in findings:
            key = finding_key(st.get("spec_id"), f.get("title"), f.get("files"))
            if key in pictures and key not in named:
                named[key] = (f"pictures of {f.get('id') or f.get('severity')} "
                              f"\"{_cut(f.get('title') or '', _PICTURE_TITLE_CHARS)}\": "
                              f"{ATT.short_refs(pictures[key])}")
        facts = list(named.values())[:_PICTURE_FINDINGS]
        if len(named) > len(facts):
            facts.append(f"and pictures of {len(named) - len(facts)} more findings")
        if facts:
            facts.append(f"list the pictures: nw attachments list --campaign {st['id']}")
        return facts
    except Exception:                       # noqa: BLE001 — the question matters more
        return []


def plan_escalate(cfg, campaign, *, question, options=(), recommend=None, facts=(),
                  frm=None, kind=None, topic=None, defer=False, project=None, idea=None,
                  spec=None, another=False, carrier=None, attach=()) -> dict:
    """Validate and describe an escalation (pure: writes nothing). `kind` (SPEC-0342) says
    what a record is about (`worker_lost`); None for an ordinary question. `topic` (SPEC-0425)
    is one of `TOPICS`; a recommended escalation needs one (a `RECOVERY_KINDS` kind counts as
    `recovery`), so whether it may time out is always a deliberate choice. `defer` (SPEC-0630)
    defers a PARKED campaign to the human: a human-only record of kind `deferral`, with default
    options when none are given. A question without a campaign names its subject with `project`,
    `idea` and `spec`; the plan's `existing` is the id of an open record that already asks the
    same question, and `another` allows a second one on the same idea or spec (SPEC-0704).
    `carrier` names who carries out the answer of a question without a campaign (SPEC-0766).
    `attach` names pictures to keep with the question (SPEC-1002): checked here, and stored by
    `apply_escalate`."""
    from . import attachments as ATT
    from . import queue as Q
    frm = M.validate_address(cfg, frm or os.environ.get("NW_MAILBOX_ADDR") or "conductor")
    question = (question or "").strip()
    if not question:
        raise ValueError("an escalation needs a --question")
    opts = [{"n": i, "label": str(o).strip()} for i, o in enumerate(options, 1)]
    if any(not o["label"] for o in opts):
        raise ValueError("empty --option")
    if defer:
        if not campaign:
            raise ValueError("--defer needs a campaign")
        if topic in AUTO_TOPICS:
            raise ValueError(f"--defer is the human's decision: --topic {topic} can time out; "
                             f"use one of {', '.join(HUMAN_ONLY_TOPICS)}")
        topic, kind = topic or "scope", "deferral"
    if recommend is not None and (opts or not defer):
        _check_recommend(recommend, opts)
    if campaign and (project or idea or spec):
        raise ValueError("--project, --idea and --spec are for a question without a campaign")
    if campaign and carrier is not None:
        raise ValueError("--carrier is for a question without a campaign")
    if not campaign and is_steward(frm):
        if topic in AUTO_TOPICS:
            raise ValueError(f"a steward's question without a campaign is the human's: --topic "
                             f"{topic} can time out; use one of {', '.join(HUMAN_ONLY_TOPICS)}")
        topic = topic or "scope"
    if topic is not None and topic not in TOPICS:
        raise ValueError(f"--topic {topic!r} is not a topic ({', '.join(TOPICS)})")
    if recommend is not None and topic is None and kind not in RECOVERY_KINDS:
        raise ValueError("a recommended escalation needs --topic "
                         f"({', '.join(TOPICS)}; human-only: {', '.join(HUMAN_ONLY_TOPICS)})")
    pictures = ATT.read_all(attach)

    def done(plan: dict) -> dict:
        if pictures:
            plan["attachments"] = [{"source_path": p["source_path"], "sha256": p["sha256"],
                                    "role": "evidence", "caption": p["name"]} for p in pictures]
            plan["facts"] = plan["facts"] + [
                f"picture \"{p['name']}\": {ATT.stored_path(cfg, plan['project'], p)}"
                for p in pictures]
        return plan

    facts = [str(f) for f in facts]
    plan = {"campaign": campaign, "spec_id": None, "project": None, "state": None,
            "park_reason_now": None, "by": frm, "question": question, "options": opts,
            "recommendation": recommend, "facts": facts, "park": None, "kind": kind,
            "topic": topic, "idea_id": None, "existing": None, "another": bool(another),
            "carrier": None}
    if not campaign:
        plan.update(_subject(cfg, frm, project, idea, spec))
        if carrier is not None:
            plan["carrier"] = _check_carrier(cfg, carrier, plan["project"])
        same = _match(cfg, plan)
        plan["existing"] = same["id"] if same else None
        return done(plan)
    st = store.read_state(cfg, campaign)           # ValueError when unknown
    s = st.get("state")
    if s in Q.TERMINAL_STATES:
        raise ValueError(f"{campaign} is {s}; nothing to escalate")
    if defer and s != "PARKED":
        raise ValueError(f"{campaign} is {s}, not PARKED; --defer defers a parked campaign")
    plan.update(spec_id=st.get("spec_id"), project=st.get("project"), state=s,
                idea_id=Q._idea_id_of(st))
    other = open_for(cfg, campaign)
    if other and _joinable(other, plan):
        plan["existing"] = other["id"]
        return done(plan)
    if other:
        how = (f"use that record (nw escalations show {other['id']})" if defer else
               f"withdraw it first (nw escalations withdraw {other['id']})")
        raise ValueError(f"{campaign} already has an open escalation, {other['id']}; {how}")
    if s == "PARKED":
        park = st.get("park") or {}
        reason = park.get("reason")
        plan["park_reason_now"] = reason
        # a re-park keeps what an earlier escalation recorded: the situation did not change
        origin = park.get("escalated_from") if reason == "human_decision" else reason
        plan["park"] = {"escalated_from": origin, "resume_to": park.get("resume_to"),
                        "mode": "immediate"}
        if defer:
            plan["options"], found = _deferral(cfg, st, opts)
            plan["facts"] = found + facts
            if recommend is not None:
                _check_recommend(recommend, plan["options"])
        plan["facts"] = plan["facts"] + _picture_facts(cfg, st)
        return done(plan)
    pp = Q.plan_park(cfg, campaign, question)
    plan["park"] = {"escalated_from": None, "resume_to": pp["resume_to"], "mode": pp["mode"]}
    earlier = st.get("park_requested") or {}
    plan["request_now"] = earlier.get("reason")
    if pp["mode"] == "deferred" and earlier.get("reason") == "human":
        plan["facts"] = facts + [f"park requested earlier: {earlier.get('detail')}"]
    plan["facts"] = plan["facts"] + _picture_facts(cfg, st)
    return done(plan)


def _reread_pictures(plan: dict) -> list:
    """SPEC-1002: the files of `plan`, read again; ValueError when one changed."""
    from . import attachments as ATT
    atts = plan.get("attachments") or []
    files = ATT.read_all([a["source_path"] for a in atts])
    if [f["sha256"] for f in files] != [a["sha256"] for a in atts]:
        raise ValueError("an --attach file changed since the plan; re-run")
    return files


def _index_pictures(cfg, rec: dict, files: list) -> dict:
    """The index record of a question's pictures (SPEC-1002). The question is already written, so
    an error is only reported."""
    from ..render import warn
    from . import attachments as ATT
    if files:
        try:
            ATT.store_attached(cfg, project=rec.get("project"), files=files, source=rec["id"],
                               title=rec.get("question"), campaign=rec.get("campaign"),
                               idea=rec.get("idea_id"), spec=rec.get("spec_id"))
        except (OSError, ValueError) as e:
            warn(f"{rec['id']}: the pictures were not added to the index: {e}")
    return rec


def _revalidate(cfg, plan: dict, st: dict) -> None:
    from . import queue as Q
    cid = plan["campaign"]
    moved = st.get("state") != plan["state"] or st.get("state") in Q.TERMINAL_STATES
    if not moved and plan["state"] == "PARKED":
        moved = (st.get("park") or {}).get("reason") != plan["park_reason_now"]
    if not moved and plan["state"] != "PARKED":
        moved = (st.get("park_requested") or {}).get("reason") != plan.get("request_now")
    if moved or open_for(cfg, cid):
        raise ValueError(f"{cid} changed since the plan; re-run")


def apply_escalate(cfg, plan: dict) -> dict:
    """Write the record, park the campaign, then announce (event, mail, notification). A record
    that already asks the same question is returned with `existing: True` instead, without a second
    announcement (SPEC-0704). The
    record is removed again when the park fails, so no orphan `open` record blocks a retry. The
    pictures (SPEC-1002) are stored first, so a store error leaves no record."""
    from . import attachments as ATT
    from . import queue as Q
    cid = plan["campaign"]
    files = _reread_pictures(plan)
    if files:
        ATT.put_files(cfg, plan["project"], files)
    fields = {"by": plan["by"], "campaign": cid, "spec_id": plan["spec_id"],
              "project": plan["project"], "question": plan["question"],
              "options": plan["options"], "recommendation": plan["recommendation"],
              "facts": plan["facts"], "park": plan["park"], "kind": plan.get("kind"),
              "topic": plan.get("topic"), "idea_id": plan.get("idea_id"),
              "askers": [plan["by"]]}
    if sessions := _chat_sessions():                # SPEC-0828: which chat filed it
        fields["sessions"] = sessions
    for key in ("campaigns", "cause_key", "steward", "asked_at", "questions", "parks", "intro",
                "asked", "after_seq",                               # SPEC-0718, SPEC-0769
                "followed", "answers", "answers_more"):             # SPEC-0786
        if plan.get(key) is not None:
            fields[key] = plan[key]
    if pictures := _plan_pictures(plan):
        fields["attachments"] = [att for att, _fact in pictures]
    fields["carrier"] = plan.get("carrier") or carrier_of(
        {"campaign": cid, "askers": fields["askers"], "campaigns": plan.get("campaigns")})
    if not cid:
        rec = _create(cfg, fields, plan)
        if rec.get("existing"):
            return _index_pictures(cfg, rec, files)
    else:
        with store.item_lock(cfg, cid):
            st = store.read_state(cfg, cid)
            now_open = open_for(cfg, cid)
            if now_open and _joinable(now_open, plan):
                with E._locked(_lock_path(cfg)):
                    joined = _join(cfg, now_open["id"], plan["by"], _plan_pictures(plan))
                return _index_pictures(cfg, joined, files)
            if plan.get("existing"):
                raise ValueError(f"{cid} changed since the plan; re-run")
            _revalidate(cfg, plan, st)
            for stale in _open_records(cfg, cid):      # not live: open_for found none
                _withdraw_stale(cfg, stale["id"])
            rec = _create(cfg, fields)
            detail = f"{rec['id']}: {plan['question']}"
            park = plan["park"]
            try:
                if park["mode"] == "deferred":
                    earlier = st.get("park_requested")
                    st["park_requested"] = {"reason": "human_decision", "detail": detail,
                                            "at": store.now_iso(), "by": plan["by"]}
                    if (earlier or {}).get("reason") == "human":
                        # kept so a withdrawal gives the human's own request back
                        st["park_requested"]["replaces"] = earlier
                    store.append_event(cfg, cid, "note", {
                        "text": f"escalation {rec['id']} requested; parks after the running "
                                f"step", "author": plan["by"]}, by=plan["by"])
                    store.write_state(cfg, cid, st)
                else:
                    Q._park(cfg, st, "human_decision", detail, park["resume_to"],
                            by=plan["by"], extra={"escalated_from": park["escalated_from"]},
                            count=plan["state"] != "PARKED")
            except BaseException:
                with contextlib.suppress(OSError):
                    _path(cfg, rec["id"]).unlink()
                raise
    _index_pictures(cfg, rec, files)
    return _announce(cfg, rec)


def _names(cfg, rec: dict) -> dict:
    """SPEC-0693: the names of an escalation's work, by its campaign or its own project, idea
    and spec."""
    if not rec.get("campaign") and _has_work(rec):
        return WN.record_names(cfg, rec)
    return WN.message_names(cfg, campaign=rec.get("campaign"), project=rec.get("project"),
                            spec_id=rec.get("spec_id"))


def _campaign_ref(cfg, rec: dict) -> str:
    return f"{rec['campaign']} ({WN.plain_name(_names(cfg, rec))})"


def _mail_text(rec: dict) -> str:
    lines = [rec["question"]]
    for o in rec["options"]:
        mark = " (recommended)" if o["n"] == rec.get("recommendation") else ""
        lines.append(f"  {o['n']}. {o['label']}{mark}")
    if rec.get("attachments"):                                      # SPEC-1002
        lines.append(f"pictures: {len(rec['attachments'])} (nw escalations show {rec['id']})")
    lines.append(f"answer: nw escalations show {rec['id']}")
    return "\n".join(lines)


def _announce(cfg, rec: dict) -> dict:
    """Event, human mail, notification (after the locks are released)."""
    by = rec["by"]
    errors = []
    try:
        E.append(cfg, "escalation", campaign=rec["campaign"], spec_id=rec["spec_id"],
                 project=rec["project"], by=by,
                 data={"escalation_id": rec["id"], "question": rec["question"],
                       "options": rec["options"], "recommendation": rec["recommendation"]})
    except (ValueError, OSError) as e:
        errors.append(f"event: {e}")
    mail_id = None
    try:
        mail_id = M.send(cfg, to="human", frm=by, kind="question", campaign=rec["campaign"],
                         needs_reply=False, text=_mail_text(rec),
                         noticed=["phone", "desktop"])["id"]     # SPEC-0842
    except (ValueError, OSError) as e:
        errors.append(f"mail: {e}")
    outcome = notify(cfg, rec)
    if errors:                    # the record is already parked: report, do not fail the apply
        outcome = {**outcome, "error": "; ".join([*errors, outcome.get("error") or ""]).strip("; ")[:300]}
    return _mutate(cfg, rec["id"], lambda r: r.update(mail_id=mail_id, notified=outcome))


# ---- answer (SPEC-0235) ----------------------------------------------------------------------

_NOTE_AC_CHARS, _NOTE_TEXT_CHARS, _NOTE_NOTE_CHARS = 60, 200, 200


class AnswerFormError(ValueError):
    """A wrong combination of answer options (mixed, absent or reason-less forms): the CLI shows
    it as a usage error."""


def _cut(text, n) -> str:
    text = " ".join(str(text).split())
    return text if len(text) <= n else text[:n] + "…"


def _check_parked(esc_id, st) -> None:
    """A campaign-bound record is answerable only once its campaign is PARKED `human_decision`; a
    deferred park request (SPEC-0232) has not parked yet and would park later, unanswered."""
    if st is None:
        raise ValueError(f"{esc_id}: its campaign's state is missing or unreadable; "
                         f"nothing to answer")
    if st.get("state") == "PARKED" and (st.get("park") or {}).get("reason") == "human_decision":
        return
    if (st.get("park_requested") or {}).get("reason") == "human_decision":
        raise ValueError(f"{esc_id} is pending: the campaign has not parked yet; answer once "
                         f"it parks")
    raise ValueError(f"{esc_id}: its campaign is not parked human_decision "
                     f"(state {st.get('state')}); nothing to answer")


def _review_findings(cfg, st: dict, overridden: bool = True) -> tuple[list, list, set]:
    """`(findings, unmet, synthetic ids)` of the review that led to the park: every `blocking` / `advisory`
    finding of `triage_reviews` over all stored verdicts (any loop), minus what the campaign's
    `human_overrides` already settled (unless `overridden=False`), and the distinct `ac` texts of
    the `met: false` `ac_assessment` entries."""
    from . import profiles as PR
    from . import queue as Q
    stored = (st.get("last_review") or {}).get("verdicts") or {}
    try:
        profile = PR.resolve_profile(cfg, st.get("profile"),
                                     project_root=(st.get("repo") or {}).get("root"))
    except ValueError:
        if not st.get("review_set"):
            raise
        from . import review_set as RS                # SPEC-0966: the declaration broke
        profile = RS.recorded_profile(st)
    from . import review_set as RS
    valid = {p: stored[p] for p in RS.judged(st, profile)
             if isinstance(stored.get(p), dict)}
    human_waived, attested = Q.human_overrides_of(st) if overridden else ((), ())
    tri = Q.triage_reviews(valid, profile, human_waived=human_waived, attested=attested)
    unmet = []
    skip = RS.advisory(profile)                                   # SPEC-0966
    for v in (v for p, v in valid.items() if p not in skip):
        for e in v.get("ac_assessment") or []:
            if isinstance(e, dict) and e.get("met") is False and e.get("ac") \
                    and not e.get("post_merge") \
                    and e["ac"] not in unmet:
                unmet.append(e["ac"])
    return tri["blocking"] + tri["advisory"], unmet, set(tri["synthetic"])


def answerable_findings(cfg, state: dict, esc_id=None) -> list[dict]:
    """The findings `plan_answer` validates `--waive` ids against (SPEC-0250 lists them too):
    `blocking` + `advisory` of the stored review, synthetic ones included, already-waived ones
    left out. With `esc_id`, that escalation's own (half-written) overrides do not count as
    waived, the same view its retry is planned against (SPEC-0286)."""
    if esc_id is not None:
        state = _without_overrides_of(state, esc_id)
    return _review_findings(cfg, state)[0]


def unmet_acs(cfg, state: dict, esc_id=None) -> list[str]:
    """The unmet AC texts `plan_answer` validates `--attest` against (SPEC-0403): the distinct
    `ac` of every `met: false` `ac_assessment` entry of the stored review, in first-occurrence
    order. With `esc_id`, that escalation's own (half-written) overrides do not count, as in
    `answerable_findings`."""
    if esc_id is not None:
        state = _without_overrides_of(state, esc_id)
    return _review_findings(cfg, state)[1]


def _ids_hint(ids) -> str:
    ids = list(ids)
    return ", ".join(ids[:10]) + (f", … ({len(ids)} in all)" if len(ids) > 10 else "") \
        if ids else "(none)"


def _unmet_reach(text, unmet, what) -> list:
    """The distinct unmet ACs `text` covers (`queue._covers`): only the exact one when `text` is
    one of them (SPEC-0286); ValueError when it covers more than one and is not exactly one of
    them, because the substring rule would quietly widen it."""
    from . import queue as Q
    hits = [u for u in unmet if Q._covers(text, u)]
    exact = [u for u in hits if Q.norm_finding_title(u) == Q.norm_finding_title(text)]
    if len(hits) > 1 and not exact:
        raise ValueError(f"{what} covers {len(hits)} ACs ({_ids_hint(hits)}); "
                         f"use a longer text or a <persona>#ac<j> id")
    return exact or hits


def _strip_overrides_of(h: dict, esc_id) -> int:
    """Drop the `human_overrides` waive/attest entries tagged `esc_id` from `h` in place; the
    number removed."""
    n = 0
    for k in ("waive", "attest"):
        if isinstance(h.get(k), list):
            kept = [o for o in h[k]
                    if not (isinstance(o, dict) and o.get("escalation") == esc_id)]
            n += len(h[k]) - len(kept)
            h[k] = kept
    return n


def _without_overrides_of(st: dict, esc_id) -> dict:
    """A shallow copy of `st` whose `human_overrides` leave out the entries tagged `esc_id`."""
    h = st.get("human_overrides")
    if not isinstance(h, dict):
        return st
    h = dict(h)
    _strip_overrides_of(h, esc_id)
    return {**st, "human_overrides": h}


def _plan_override(cfg, rec, waive, attest, reason) -> dict:
    from . import queue as Q
    cid = rec.get("campaign")
    if not cid:
        raise ValueError(f"{rec['id']} has no campaign; there is no review to override")
    if not (reason or "").strip():
        raise AnswerFormError("an override needs a non-empty --reason")
    if not waive and not attest:
        raise AnswerFormError("an override needs --waive and/or --attest")
    # validate against the review without this escalation's own (half-written) overrides: a
    # retry of the same answer replaces them in `apply_answer` (SPEC-0286)
    st = _without_overrides_of(store.read_state(cfg, cid) or {}, rec["id"])
    findings, unmet, synthetic = _review_findings(cfg, st)
    by_id = {f["id"]: f for f in findings}
    waived, implicit = [], []
    for fid in waive:
        f = by_id.get(fid)
        if f is None:
            raise ValueError(f"--waive {fid!r} is not a finding of the stored review; "
                             f"valid ids: {_ids_hint(by_id)}")
        if fid in [w["id"] for w in waived]:
            continue
        # `resolved_ac`: the full unmet AC texts this waiver clears (the reviewer's own `ac` is
        # often a partial quote; triage matches these exactly, SPEC-0264)
        resolved = (_unmet_reach(f["ac"], unmet, f"--waive {fid!r} (its ac {f['ac']!r})")
                    if f.get("ac") else [])
        waived.append({"id": fid, "title": f["title"], "files": f["files"],
                       "severity": f["severity"], "ac": f.get("ac"),
                       "resolved_ac": list(resolved), "synthetic": fid in synthetic})
        for u in resolved:
            if u not in implicit:
                implicit.append(u)
    attested, reach, ac_by_id = [], {}, None
    for a in attest:
        a = (a or "").strip()
        if not a:
            raise ValueError("empty --attest")
        m = re.match(r"^(\w+)#ac\d+$", a)
        if m:
            if ac_by_id is None:      # an AC already attested still has its `#ac<j>` id, and
                # one a waived finding covered gets its own once the waiver applies (SPEC-0286)
                ac_by_id = {f["id"]: f for f in _review_findings(cfg, st, overridden=False)[0]
                            + findings}
            f = ac_by_id.get(a)
            if f is None or not f.get("ac"):
                ids = [i for i in ac_by_id if re.search(r"#ac\d+$", i)]
                raise ValueError(f"--attest {a!r} is not an AC finding of the stored review; "
                                 f"valid ids: {_ids_hint(ids)}")
            text, hits = f["ac"], [f["ac"]]
        else:
            hits = _unmet_reach(a, unmet, f"--attest {a!r}")
            if not hits:
                raise ValueError(f"--attest {a!r} matches no unmet AC of the stored review; "
                                 f"unmet ACs: {_ids_hint(unmet)}")
            # store the resolved full AC, not the typed text: triage matches it exactly
            text = hits[0] if len(hits) == 1 else next(
                u for u in hits if Q.norm_finding_title(u) == Q.norm_finding_title(a))
        if text not in attested:
            attested.append(text)
            reach[text] = hits
    return {"waive": waived, "attest": attested, "reason": reason.strip(),
            "implicitly_attested": implicit, "reach": reach}


def _check_auto(cfg, rec: dict, by: str, now) -> int:
    """SPEC-0425: refuse an `--auto` answer unless the record is open, eligible (stored at
    create and still now), due and answered by the conductor; the minutes since it opened."""
    esc_id = rec["id"]
    if by != "conductor":
        raise ValueError(f"--auto is the conductor's (--by conductor), not {by}'s")
    if rec.get("status") != "open":
        raise ValueError(f"{esc_id} is {rec.get('status')}; only an open escalation is "
                         f"auto-applied")
    auto = rec.get("auto") if isinstance(rec.get("auto"), dict) else None
    ok, why = eligibility(rec)
    if auto is None:
        raise ValueError(f"{esc_id} predates escalation timeouts (no auto block); it waits "
                         f"for the human")
    if not (ok and auto.get("eligible")):
        raise ValueError(f"{esc_id} is not eligible for an auto answer: "
                         f"{why if not ok else auto.get('why')}")
    if auto_apply_after_s(cfg) <= 0 or not auto.get("due_at"):
        raise ValueError(f"{esc_id} has no timeout (auto_apply_after_s: 0)")
    left = _until_s(auto["due_at"], now)
    if left is None or left > 0:
        raise ValueError(f"{esc_id} is not due yet: due at {auto['due_at']}"
                         + (f" (in {int(left // 60)}m {int(left % 60)}s)" if left else ""))
    return round((E._age_s(rec.get("created"), now) or 0) / 60)


def plan_answer(cfg, esc_id, *, choose=None, text=None, waive=(), attest=(), reason=None,
                note=None, by=None, auto=False, now=None, human_said=None,
                relayed_by=None, origin=None) -> dict:
    """Validate and describe an answer (pure: writes nothing). Exactly one form: `choose`, `text`
    or an override (`waive` / `attest` with `reason`). `human_said` holds the human's own words
    when an agent relays the answer; a human-only record needs them from the conductor, a steward
    and any other agent session (`relayed_by`, SPEC-0704). `auto` (SPEC-0425) takes no form: it
    chooses the recommendation of a due, eligible record, by the conductor only. A human or
    steward answer to an `answered` record whose answer was auto-applied reverses it.
    `origin` (SPEC-0766) says where the answer came from; `auto` sets its own."""
    waive, attest = list(waive or ()), list(attest or ())
    if auto:
        if choose is not None or text is not None or waive or attest or reason is not None:
            raise AnswerFormError("--auto takes no other answer form (it chooses the "
                                  "recommendation)")
        by = M.validate_address(cfg, by or "human")
        now = now or dt.datetime.now().astimezone()
        rec = read(cfg, esc_id)
        mins = _check_auto(cfg, rec, by, now)
        if rec.get("campaign"):
            _check_parked(esc_id, _campaign_state(cfg, rec["campaign"]))
        auto_note = f"auto-applied after {mins} min without an answer (SPEC-0425)"
        plan = plan_answer(cfg, esc_id, choose=str(rec["recommendation"]), by=by,
                           note=note or auto_note)
        plan["answer"]["auto"] = True
        plan["answer"]["origin"] = {"via": "auto"}
        plan["auto"] = True
        plan["summary"] = summarize(plan["answer"])
        return plan
    forms = [k for k, on in (("choose", choose is not None), ("text", text is not None),
                             ("override", bool(waive or attest))) if on]
    if len(forms) != 1:
        raise AnswerFormError("give exactly one answer form: --choose, --text, or "
                         "--waive/--attest with --reason" +
                         (f" (got {', '.join(forms)})" if forms else ""))
    if reason is not None and forms != ["override"]:
        raise AnswerFormError("--reason belongs to --waive/--attest")
    by = M.validate_address(cfg, by or "human")
    rec = read(cfg, esc_id)
    reverses = _reversible(rec, by)
    if rec.get("status") != "open" and not reverses:
        when = (rec.get("answered_at") if rec.get("status") == "answered"
                else (rec.get("withdrawn") or {}).get("at"))
        raise ValueError(f"{esc_id} is {rec.get('status')} since {when}; only an open "
                         f"escalation can be answered" +
                         ("" if not (rec.get("answer") or {}).get("auto") else
                          " (an auto-applied answer is reversed by the human or a steward)"))
    if rec.get("campaign") and not reverses:   # a reversal: the campaign has moved on
        _check_parked(esc_id, _campaign_state(cfg, rec["campaign"]))
    said = _check_relay(rec, by, human_said, relayed_by)
    kind = forms[0]
    answer = {"kind": kind, "choice": None, "label": None, "text": None, "waive": [],
              "attest": [], "reason": None, "note": (note or "").strip() or None,
              **said, **({"origin": dict(origin)} if origin else {})}
    plan = {"id": esc_id, "campaign": rec.get("campaign"), "by": by,
            "question": rec["question"], "options": rec.get("options") or [],
            "answer": answer, "override": None, "actor": actor(rec),
            "reverses": dict(rec["answer"]) if reverses else None}
    if kind == "choose":
        opts = rec.get("options") or []
        if not opts:
            raise ValueError(f"{esc_id} has no options to choose from; use --text")
        v = str(choose).strip()
        hit = None
        if v.isdigit():
            hit = next((o for o in opts if o["n"] == int(v)), None)
        if hit is None and not v.isdigit():
            hit = next((o for o in opts if o["label"].strip().casefold() == v.casefold()), None)
        if hit is None:
            raise ValueError(f"--choose {v!r} is not an option of {esc_id} "
                             f"(1-{len(opts)} or a label: {', '.join(o['label'] for o in opts)})")
        answer.update(choice=hit["n"], label=hit["label"])
        if hit.get("waive"):          # SPEC-0630: "ship with follow-ups" is an override
            ov = _plan_override(cfg, rec, hit["waive"], (), answer["note"]
                                or f"human chose ship with follow-ups on {esc_id}")
            answer.update(kind="override", waive=[w["id"] for w in ov["waive"]],
                          attest=ov["attest"], reason=ov["reason"])
            plan["override"] = ov
    elif kind == "text":
        if not str(text).strip():
            raise ValueError("empty --text")
        answer["text"] = str(text).strip()
    else:
        ov = _plan_override(cfg, rec, waive, attest, reason)
        answer.update(waive=[w["id"] for w in ov["waive"]], attest=ov["attest"],
                      reason=ov["reason"])
        plan["override"] = ov
    plan["summary"] = summarize(answer)
    return plan


def _check_relay(rec: dict, by: str, human_said, relayed_by) -> dict:
    """The relay fields of an answer; ValueError when an agent answers a human-only record
    without the human's words, or a steward answers one of another project (SPEC-0704)."""
    said = " ".join(str(human_said or "").split())
    if human_only(rec):
        if is_steward(by) and by not in askers(rec) and \
                by[len(M._STEWARD):] != rec.get("project"):
            raise ValueError(f"{by} cannot answer {rec['id']}: it belongs to "
                             f"{rec.get('project') or 'no project'}")
        if (by != "human" or relayed_by) and not said:
            raise ValueError(f"only the human answers {rec['id']}; to relay the human's answer, "
                             f"quote it: --human-said \"<the human's words>\"")
    return {**({"human_said": said} if said else {}),
            **({"relayed_by": relayed_by} if said and relayed_by else {})}


def local_origin(cfg, env=None) -> dict:
    """SPEC-0766: `answer.origin` of an answer given on this host (CLI, TUI). `agent` marks an
    agent or agent session (`note_actor`); it only marks, nothing is refused for it."""
    from .cli_campaign import note_actor
    by = note_actor(cfg, os.environ if env is None else env)[0]
    return {"via": "cli", "host": socket.gethostname(), "agent": None if by == "human" else by}


def human_decision(rec: dict) -> tuple[bool, str]:
    """SPEC-0766: `(counts, why)`: does this record's answer count as the human's decision?
    The first rule that matches decides."""
    a = rec.get("answer") if isinstance(rec.get("answer"), dict) else {}
    origin = a.get("origin") if isinstance(a.get("origin"), dict) else {}
    by = rec.get("answered_by")
    if rec.get("status") != "answered":
        return False, f"not answered (status {rec.get('status')})"
    if a.get("auto"):
        return False, "auto-applied"
    if a.get("human_said"):
        return True, relay_note(a, by)
    if by != "human":
        return False, f"answered by {by}, without the human's words"
    agent = a.get("relayed_by") or origin.get("agent")
    if agent:
        return False, f"answered from an agent session ({agent}), without the human's words"
    if origin.get("via") in ("dashboard", "cli", "ntfy"):
        return True, "given by the human"
    if not origin:
        if human_only(rec):
            return True, "answered before SPEC-0766; a human-only record needed the human's words"
        return False, "answered before SPEC-0766; nothing says the human gave it"
    return False, f"origin {origin.get('via')} is not the human's"


def answered_from(rec: dict) -> str:
    """Where the answer came from, for `nw escalations show`."""
    a = rec.get("answer") if isinstance(rec.get("answer"), dict) else {}
    origin = a.get("origin") if isinstance(a.get("origin"), dict) else {}
    via = origin.get("via")
    if via in ("dashboard", "ntfy"):
        return (f"{via} ({origin.get('login') or 'unknown'}, "
                f"{origin.get('node') or 'unknown'})")
    if via == "cli":
        return f"cli on {origin.get('host') or 'unknown'}"
    return "auto" if via == "auto" or a.get("auto") else "unknown"


def relay_note(answer: dict, by=None) -> str:
    """`the human said: "…" (relayed by …)`, or "" for an answer the human gave directly."""
    if not answer.get("human_said"):
        return ""
    return (f"the human said: \"{_cut(answer['human_said'], _NOTE_TEXT_CHARS)}\" "
            f"(relayed by {answer.get('relayed_by') or by})")


def _reversible(rec: dict, by: str) -> bool:
    """SPEC-0425: an `answered` record whose answer was auto-applied takes one more answer, from
    the human or a steward."""
    answer = rec.get("answer") if isinstance(rec, dict) else None
    return (isinstance(answer, dict) and rec.get("status") == "answered"
            and bool(answer.get("auto")) and (by == "human" or by.startswith(M._STEWARD)))


def summarize(answer: dict) -> str:
    """The pinned one-line summary of an answer (ledger note, `escalation_answered`)."""
    kind = answer["kind"]
    if kind == "choose":
        out = f"chose {answer['choice']} ({answer['label']})"
    elif kind == "text":
        out = f"text: {_cut(answer['text'], _NOTE_TEXT_CHARS)}"
    else:
        sections = []
        if answer["waive"]:
            sections.append("waived " + ", ".join(answer["waive"]))
        if answer["attest"]:
            sections.append("attested " + ", ".join(
                f'"{_cut(a, _NOTE_AC_CHARS)}"' for a in answer["attest"]))
        sections.append(f"reason: {answer['reason']}")
        out = "; ".join(sections)
    if answer.get("note"):
        out += f" — note: {_cut(answer['note'], _NOTE_NOTE_CHARS)}"
    return out


def answer_summary(rec: dict) -> str:
    """`summarize` of a stored record's answer, '' when it has none (SPEC-0250's tab uses it)."""
    return summarize(rec["answer"]) if rec.get("answer") else ""


def apply_answer(cfg, plan: dict) -> dict:
    """Ledger the answer, store the overrides, close the record, then append
    `escalation_answered`. Lock order: the campaign's `item_lock`, then the escalations lock,
    held across the whole read-check-write; `open` is re-checked inside it. A failure before the
    record closes leaves it open to retry (ledger events may repeat). A failed wake-up append is
    returned as `event_error` (not persisted), a failed mail to an asker as `mail_error`
    (SPEC-0704). Never moves the campaign."""
    esc_id, cid, by, answer = plan["id"], plan["campaign"], plan["by"], plan["answer"]
    reverses = plan.get("reverses")
    # a reversal (SPEC-0425) does not need the park: the campaign moved on after the auto answer
    known = bool(cid) and (not reverses or _campaign_state(cfg, cid) is not None)
    if known and not reverses:
        _check_parked(esc_id, _campaign_state(cfg, cid))   # unreadable ⇒ refused before any lock
    now = store.now_iso()
    with store.item_lock(cfg, cid) if known else contextlib.nullcontext():
        if known and not reverses:
            _check_parked(esc_id, _campaign_state(cfg, cid))
        with E._locked(_lock_path(cfg)):
            rec = read(cfg, esc_id)
            if reverses:
                if not _reversible(rec, by):
                    raise ValueError(f"{esc_id} changed since the plan ({rec.get('status')}, "
                                     f"answered by {rec.get('answered_by')}); re-run")
            elif rec.get("status") != "open":
                when = rec.get("answered_at") or (rec.get("withdrawn") or {}).get("at")
                raise ValueError(f"{esc_id} is {rec.get('status')} since {when}")
            elif plan.get("auto") and not eligible(rec):
                raise ValueError(f"{esc_id} is no longer eligible for an auto answer")
            # the record closes last: a failure before it leaves the escalation open to retry
            if known:
                relay = relay_note(answer, by)
                summary = plan["summary"] + (f"; {relay}" if relay else "")
                store.append_event(cfg, cid, "human_decision",
                                   {"escalation": esc_id, **answer}, by=by)
                store.append_event(cfg, cid, "note", {"text": f"{by}: {esc_id} {summary}",
                                                      "author": by}, by=by)
                ov = plan.get("override")
                st = store.read_state(cfg, cid)
                h = st.get("human_overrides") if isinstance(st.get("human_overrides"),
                                                            dict) else None
                # any answer replaces this escalation's earlier (half-written) overrides: a
                # retry stores one copy, a --choose/--text answer leaves none (SPEC-0286)
                removed = _strip_overrides_of(h, esc_id) if h is not None else 0
                if ov:
                    h = st.setdefault("human_overrides", {"waive": [], "attest": []})
                    for k in ("waive", "attest"):
                        if not isinstance(h.get(k), list):
                            h[k] = []
                    for w in ov["waive"]:
                        h["waive"].append({**w, "reason": ov["reason"], "escalation": esc_id,
                                           "at": now})
                    for a in ov["attest"]:
                        h["attest"].append({"ac": a, "reason": ov["reason"],
                                            "escalation": esc_id, "at": now})
                if ov or removed:
                    # a failed withdraw's count goes from disk before this answer changes the
                    # overrides, so a later withdraw never reports removals it did not do
                    if rec.pop("overrides_removed", None) is not None:
                        _write(cfg, rec)
                    store.write_state(cfg, cid, st)
            rec.pop("overrides_removed", None)   # a failed withdraw's count no longer holds
            if reverses:
                rec.setdefault("answer_history", []).append(
                    {"answer": rec.get("answer"), "answered_by": rec.get("answered_by"),
                     "answered_at": rec.get("answered_at")})
            rec.update(status="answered", answer=answer, answered_by=by, answered_at=now)
            rec["carrier"] = carrier_of(rec)
            rec.pop("park_remind", None)             # SPEC-0821: a reversal starts over
            if rec.get("campaign"):
                rec.pop("apply", None)
            else:                                    # SPEC-0766: open until the carrier records
                rec["apply"] = {"raised": 0, "raised_at": None, "applied_at": None,
                                "applied_by": None, "result": None}
            _write(cfg, rec)
    data = {"escalation_id": esc_id, "kind": answer["kind"], "summary": plan["summary"],
            "answer": answer, "askers": askers(rec)}
    if rec.get("campaigns"):              # SPEC-0718: the conductor applies it to each
        data["campaigns"] = rec["campaigns"]
    carrier = data["carrier"] = carrier_of(rec)
    if answer.get("auto"):
        data["auto"] = True
    if reverses:
        data.update(reverses_auto=True, previous=reverses)
    ev_err = None
    try:
        E.append(cfg, "escalation_answered", campaign=cid, spec_id=rec.get("spec_id"),
                 project=rec.get("project"), by=by, data=data)
    except (ValueError, OSError) as e:
        ev_err = str(e)
    if answer.get("auto"):
        rec = _announce_auto(cfg, rec)
    verb = "auto-applied" if answer.get("auto") else "answer reversed" if reverses else "answered"
    then = f"carried out by: {carrier}\n" + (
        "The conductor applies it; you do not need to." if rec.get("campaign") else
        f"No campaign: {carrier} carries it out and records the result: "
        f"{applied_command(esc_id, carrier)}")
    then += f"\ncheck: nw escalations show {esc_id}"
    also = [a for a in (rec.get("steward"), carrier) if a]
    told = {**rec, "askers": list(dict.fromkeys([*askers(rec), *also]))}
    mail_err = _mail_askers(cfg, told, by, f"{verb} by {by}: {plan['summary']}", then)
    # the errors are never persisted
    return {**rec, **({"event_error": ev_err} if ev_err else {}),
            **({"mail_error": mail_err} if mail_err else {})}


def applied_command(esc_id: str, carrier: str) -> str:
    return f"nw escalations applied {esc_id} --by {carrier} --result \"…\" --yes"


# ---- carried out (SPEC-0766) -----------------------------------------------------------------

def unapplied(cfg, rec: dict) -> bool:
    """An answered record nobody has carried out. Without a campaign: its result is not recorded
    (records answered before SPEC-0766 have no `apply` block and do not count). With one
    (SPEC-0821): the campaign is still parked `human_decision` on this answer, the human does not
    hold it and no result is recorded."""
    if rec.get("status") != "answered":
        return False
    block = rec.get("apply")
    if not rec.get("campaign"):
        return isinstance(block, dict) and not block.get("applied_at")
    if isinstance(block, dict) and block.get("applied_at"):
        return False
    from . import queue as Q
    st = _campaign_state(cfg, rec["campaign"])
    if st is None:
        return False
    held = Q.hold_of(st)
    if held and Q._holder(held) == "human":
        return False
    return Q.answered_park(cfg, st) == rec["id"]


def plan_applied(cfg, esc_id, *, result, by=None, env=None) -> dict:
    """Validate the result of a carried-out answer (pure: writes nothing). `by` defaults to the
    session's own address when it is the conductor or a steward, else `human`; it is the
    carrier or `human`, and never another identity than the session's."""
    from .cli_campaign import note_actor
    me = note_actor(cfg, os.environ if env is None else env)[0]
    by = (by or "").strip() or (me if me == "conductor" or is_steward(me) else "human")
    by = M.validate_address(cfg, by)
    result = " ".join(str(result or "").split())
    rec = read(cfg, esc_id)
    _check_applied(cfg, rec, result, by)
    if me.startswith("agent:"):
        if by == "human":
            raise ValueError(f"this is an agent session, not the human; pass --by "
                             f"{carrier_of(rec)}")
    elif me != "human" and by != me:
        raise ValueError(f"this session is {me}, not {by}")
    return {"id": esc_id, "by": by, "result": result, "carrier": carrier_of(rec)}


def _check_applied(cfg, rec: dict, result: str, by: str) -> None:
    esc_id = rec.get("id")
    if rec.get("status") != "answered":
        raise ValueError(f"{esc_id} is {rec.get('status')}, not answered")
    block = rec.get("apply")
    if isinstance(block, dict) and block.get("applied_at"):
        raise ValueError(f"{esc_id} is already applied by {block.get('applied_by')} at "
                         f"{block.get('applied_at')}")
    if rec.get("campaign"):
        if not unapplied(cfg, rec):
            raise ValueError(f"{esc_id} has a campaign that is not waiting for this answer")
    elif not isinstance(block, dict):
        raise ValueError(f"{esc_id} has no apply block (answered before SPEC-0766)")
    if not result:
        raise ValueError("empty --result")
    if by not in (carrier_of(rec), "human"):
        raise ValueError(f"{esc_id} is carried out by {carrier_of(rec)}; {by} cannot record it")


def apply_applied(cfg, plan: dict) -> dict:
    """Record the result per `plan_applied`, re-checked under the escalations lock."""
    def fn(rec):
        _check_applied(cfg, rec, plan["result"], plan["by"])
        rec.setdefault("apply", {}).update(applied_at=store.now_iso(), applied_by=plan["by"],
                                           result=plan["result"])
    return _mutate(cfg, plan["id"], fn)


def _remind_every(cfg, key) -> float:
    try:
        return float(settings(cfg)[key] or 0)
    except (TypeError, ValueError):
        return float(DEFAULTS[key])


def apply_due(cfg, now=None) -> list[dict]:
    """Mail the carrier again about each unapplied record last raised (or answered) over an
    interval ago: `apply_remind_s` without a campaign, `park_apply_remind_s` with one
    (SPEC-0821); 0 disables. The record is claimed under the escalations lock before the mail,
    so concurrent followers raise it once and a failed send waits for the next interval. Never
    mails or notifies the human; never raises."""
    out = []
    try:
        loose = _remind_every(cfg, "apply_remind_s")
        parked = _remind_every(cfg, "park_apply_remind_s")
        now = now or dt.datetime.now().astimezone()
        for rec in list_all(cfg, "answered"):
            try:
                every = parked if rec.get("campaign") else loose
                if every <= 0 or not unapplied(cfg, rec):
                    continue
                claimed = _claim_apply(cfg, rec["id"], now, every)
                carrier = carrier_of(claimed) if claimed else None
                if not carrier or carrier == "human":
                    continue
                cid = claimed.get("campaign")
                about = subject(cfg, claimed)
                head = f"{claimed['id']}{f' ({about})' if about else ''} is answered"
                record = applied_command(claimed["id"], carrier)
                if cid:
                    text = (f"{head} and the campaign is still parked human_decision: "
                            f"{answer_summary(claimed)}\n"
                            f"apply it: nw escalations show {claimed['id']}\n"
                            f"only when the answer leaves it parked, record: {record}")
                else:
                    text = (f"{head}, not yet applied: {answer_summary(claimed)}\n"
                            f"check: nw escalations show {claimed['id']}\n"
                            f"record: {record}")
                M.send(cfg, to=carrier, frm="conductor", kind="info", campaign=cid,
                       needs_reply=False, text=text)
                out.append({"id": claimed["id"], "carrier": carrier})
            except Exception:                  # one bad record must not stop the pass
                continue
    except Exception:                          # a reminder never breaks the follower
        pass
    return out


def _claim_apply(cfg, esc_id, now, every) -> dict | None:
    with E._locked(_lock_path(cfg)):
        rec = read(cfg, esc_id)
        if not unapplied(cfg, rec):
            return None
        key = "park_remind" if rec.get("campaign") else "apply"
        block = rec.get(key) or {}
        age = E._age_s(block.get("raised_at") or rec.get("answered_at"), now)
        if age is None or age < every:
            return None
        block.update(raised_at=store.now_iso(now), raised=int(block.get("raised") or 0) + 1)
        rec[key] = block
        _write(cfg, rec)
    return rec


def _mail_askers(cfg, rec: dict, by, outcome: str, then: str) -> str | None:
    """Tell every steward that asked, except `by`, how its question closed (SPEC-0704). Never
    raises: the record is closed already. Returns the error text, or None."""
    about = subject(cfg, rec)
    head = f"{rec['id']}{f' ({about})' if about else ''}"
    errors = []
    for to in askers(rec):
        if not is_steward(to) or to == by:
            continue
        try:
            M.send(cfg, to=to, frm=_mail_from(cfg, by), kind="info", campaign=rec.get("campaign"),
                   needs_reply=False, text=f"{head} {outcome}\n{rec.get('question')}\n{then}")
        except (ValueError, OSError) as e:
            errors.append(f"{to}: {e}")
    return "; ".join(errors)[:300] or None


def _mail_from(cfg, by) -> str:
    try:
        return M.validate_address(cfg, by)
    except ValueError:                    # `tick`, `nw`: not a mailbox address
        return "conductor"


def _announce_auto(cfg, rec: dict) -> dict:
    """SPEC-0425: tell the human an answer was auto-applied and how to reverse it (an info mail
    and a notification); recorded under `auto`. Never raises."""
    a = rec.get("answer") or {}
    others = [o["n"] for o in rec.get("options") or [] if o["n"] != a.get("choice")]
    alt = others[0] if others else "N"
    mins = round(auto_apply_after_s(cfg) / 60)
    text = (f"{rec['id']}: no answer in {mins} min; applied option {a.get('choice')} "
            f"({a.get('label')}). To reverse: nw escalations answer {rec['id']} --choose {alt}"
            f" --yes\n{rec.get('question')}")
    if _has_work(rec):
        text += f"\n{subject(cfg, rec)}"
    mail_id, err = None, None
    try:
        mail_id = M.send(cfg, to="human", frm="conductor", kind="info",
                         campaign=rec.get("campaign"), text=text,
                         noticed=["desktop"])["id"]              # SPEC-0842: the phone has none
    except (ValueError, OSError) as e:
        err = f"mail: {e}"[:300]
    outcome = notify(cfg, rec, title=f"nw: {rec['id']} auto-applied")
    try:
        return _mutate(cfg, rec["id"], lambda r: r.setdefault("auto", {}).update(
            applied_at=r.get("answered_at"), mail_id=mail_id, notified=outcome,
            **({"error": err} if err else {})))
    except (ValueError, OSError):
        return rec


# ---- notification ----------------------------------------------------------------------------

def _run_notify(argv):
    return subprocess.run(argv, capture_output=True, text=True, timeout=NOTIFY_TIMEOUT_S)


def _has_work(rec: dict) -> bool:
    return bool(rec.get("campaign") or rec.get("spec_id") or rec.get("idea_id"))


def _work_values(cfg, rec: dict) -> dict:
    """SPEC-0693: `{project}`, `{idea}`, `{spec}` and `{work}`; a missing number says so."""
    names = _names(cfg, rec) if _has_work(rec) else {"project": rec.get("project")}
    if not rec.get("campaign"):                 # the record's own project, never a default
        names = {**names, "project": rec.get("project")}

    def value(key, missing):
        v = names.get(key)
        return missing if v in WN._NO_VALUE else str(v)

    work = (WN.work_name(names, fallback=str(names.get("label") or names.get("kind") or ""))
            if _has_work(rec) else "")
    return {"project": value("project", "no project"), "idea": value("idea_id", "no idea"),
            "spec": value("spec_id", "no spec yet"), "work": work}


def _notify_argv(cfg, rec: dict, title: str,
                 urgency: str = "critical") -> tuple[str, list | None, str | None]:
    """`(via, argv, error)`; `argv` None when nothing is to run."""
    mode = settings(cfg)["notify"]
    if mode == "none":
        return "none", None, None
    if mode == "auto":
        body = rec["question"]
        if _has_work(rec):
            body = f"{WN.plain_name(_names(cfg, rec))}: {body}"
        return _notify_mod.auto_argv(title, body, urgency=urgency)
    if isinstance(mode, list) and mode and all(isinstance(a, str) for a in mode):
        vals = {"id": rec["id"], "campaign": rec.get("campaign") or "",
                "question": rec["question"],
                "recommendation": "" if rec.get("recommendation") is None
                else str(rec["recommendation"]),
                **_work_values(cfg, rec)}
        return "command", [_SUBST_RE.sub(lambda m: vals[m.group(1)], a) for a in mode], None
    return "none", None, f"bad agentic.escalations.notify: {mode!r}"


def notify(cfg, rec: dict, *, title: str | None = None, urgency: str = "critical") -> dict:
    """Run the configured notifier; never raises. The outcome is `notified`."""
    title = title or f"nw: {rec['id']} needs you"
    try:
        via, argv, error = _notify_argv(cfg, rec, title, urgency)
    except Exception as e:                             # a malformed setting
        via, argv, error = "none", None, f"{type(e).__name__}: {e}"[:300]
    return _notify_mod.run_argv(argv, via, error, runner=lambda a: _run_notify(a))


def remind_due(cfg, now=None) -> list[dict]:
    """Re-notify each open record last notified (`reminded_at` or `created`) over `remind_s`
    ago; 0 disables. A due record is claimed under the escalations lock (`reminded_at` is
    written there) before the notifier runs outside it, so concurrent followers remind once.
    Open records whose campaign left the park by another route are withdrawn instead."""
    try:
        remind_s = float(settings(cfg)["remind_s"] or 0)
    except (TypeError, ValueError):
        remind_s = float(DEFAULTS["remind_s"])
    if remind_s <= 0:
        return []
    now = now or dt.datetime.now().astimezone()
    out = []
    for rec in list_all(cfg, "open"):
        try:
            if not _live(cfg, rec):
                _withdraw_stale(cfg, rec["id"])
                continue
            if rec.get("kind") == "steward_unwatched":     # SPEC-0874: it alerts once
                continue
            if not _claim(cfg, rec["id"], now, remind_s):
                continue
            claimed = read(cfg, rec["id"])
        except (ValueError, OSError):                  # one bad record must not stop the pass
            continue
        outcome = notify(cfg, claimed, title=f"nw: {claimed['id']} still needs you")
        with contextlib.suppress(ValueError, OSError):
            _mutate(cfg, claimed["id"], lambda r: r.update(notified=outcome))
        out.append({"id": claimed["id"], "notified": outcome})
    return out


def _claim(cfg, esc_id, now, remind_s) -> bool:
    with E._locked(_lock_path(cfg)):
        try:
            rec = read(cfg, esc_id)
        except ValueError:
            return False
        if rec.get("status") != "open":
            return False
        age = E._age_s(rec.get("reminded_at") or rec.get("created"), now)
        if age is None or age < remind_s:
            return False
        rec["reminded_at"] = store.now_iso(now)
        _write(cfg, rec)
    return True


def timeouts_due(cfg, now=None) -> list[dict]:
    """SPEC-0425: append one `escalation_timeout` per open, live, eligible record past its
    `auto.due_at` (a campaign-bound one only once it is PARKED `human_decision`, so it is
    answerable). The record is claimed first under the escalations lock (`auto.announced_at`),
    so concurrent followers announce once; a failed append gives the claim back. Records
    without an `auto` block (from before SPEC-0425) never time out. Never raises."""
    out = []
    try:
        if auto_apply_after_s(cfg) <= 0:
            return out
        now = now or dt.datetime.now().astimezone()
        for rec in list_all(cfg, "open"):
            try:
                auto = rec.get("auto")
                if not (isinstance(auto, dict) and auto.get("eligible") and auto.get("due_at")
                        and not auto.get("announced_at") and eligible(rec)):
                    continue
                left = _until_s(auto["due_at"], now)
                if left is None or left > 0:
                    continue
                cid = rec.get("campaign")
                if cid:
                    st = _campaign_state(cfg, cid) or {}
                    if not (st.get("state") == "PARKED"
                            and (st.get("park") or {}).get("reason") == "human_decision"):
                        continue
                if not _claim_timeout(cfg, rec["id"], now):
                    continue
            except (ValueError, OSError):              # one bad record must not stop the pass
                continue
            opt = next((o for o in rec.get("options") or []
                        if o["n"] == rec.get("recommendation")), {})
            try:
                out.append(E.append(cfg, "escalation_timeout", campaign=cid,
                                    spec_id=rec.get("spec_id"), project=rec.get("project"),
                                    by="watchdog",
                                    data={"escalation_id": rec["id"], "campaign": cid,
                                          "recommendation": rec.get("recommendation"),
                                          "label": opt.get("label"), "topic": topic_of(rec)}))
            except (ValueError, OSError):
                with contextlib.suppress(ValueError, OSError):
                    _mutate(cfg, rec["id"], lambda r: (r.get("auto") or {}).pop("announced_at",
                                                                               None))
    except Exception:                                  # a timeout never breaks the follower
        pass
    return out


def _claim_timeout(cfg, esc_id, now) -> bool:
    with E._locked(_lock_path(cfg)):
        try:
            rec = read(cfg, esc_id)
        except ValueError:
            return False
        auto = rec.get("auto")
        if rec.get("status") != "open" or not isinstance(auto, dict) \
                or auto.get("announced_at"):
            return False
        auto["announced_at"] = store.now_iso(now)
        _write(cfg, rec)
    return True


# ---- withdrawal ------------------------------------------------------------------------------

def withdraw(cfg, esc_id, reason, by, *, clear_request=True, notify=True) -> dict:
    """Close an `open` record as `withdrawn`: ledger note, `escalation_withdrawn` event and a
    `human` info mail. A deferred `human_decision` park request that has not parked yet is
    dropped (`clear_request`; callers that own the campaign state pass False). `notify=False`
    skips the `human` info mail (SPEC-0783: a merged record). Never resumes the campaign. ValueError when the record is not open."""
    rec = read(cfg, esc_id)
    cid = rec.get("campaign")
    known = bool(cid) and _campaign_state(cfg, cid) is not None   # item_lock would mkdir
    with store.item_lock(cfg, cid) if known else contextlib.nullcontext():
        def close(r):
            if r.get("status") != "open":
                raise ValueError(f"{esc_id} is {r.get('status')}, not open")
            r["status"] = "withdrawn"
            r["withdrawn"] = {"reason": reason, "by": by, "at": store.now_iso()}
            if not clear_request:          # this withdraw keeps the overrides
                r.pop("overrides_removed", None)
        removed = 0
        if known:
            close(dict(read(cfg, esc_id)))     # refuse before touching the state
            # the state is written before the record closes: a failed write leaves it open,
            # so the withdraw can be retried (answers hold this lock too)
            st = _campaign_state(cfg, cid)
            dirty = False
            if clear_request and st and st.get("state") != "PARKED" \
                    and (st.get("park_requested") or {}).get("reason") == "human_decision":
                back = st["park_requested"].get("replaces")
                if back:
                    st["park_requested"] = back
                else:
                    st.pop("park_requested")
                dirty = True
            # overrides a half-written answer stored no longer stand (SPEC-0286)
            h = (st or {}).get("human_overrides")
            if clear_request and isinstance(h, dict):
                removed = _strip_overrides_of(h, esc_id)
                dirty = dirty or bool(removed)
            if removed:
                # the count goes on the open record first: a retry after the state write finds
                # nothing left to strip, but its note still says how many went (SPEC-0286)
                def count(r):
                    close(dict(r))
                    r["overrides_removed"] = removed
                _mutate(cfg, esc_id, count)
            if dirty:
                store.write_state(cfg, cid, st)
        rec = _mutate(cfg, esc_id, close)
        if known:
            removed = (rec.get("overrides_removed") or 0) if clear_request else 0
            more = f"; {removed} override(s) removed" if removed else ""
            with contextlib.suppress(ValueError, OSError):
                store.append_event(cfg, cid, "note", {
                    "text": f"escalation {esc_id} withdrawn: {reason}{more}", "author": by},
                    by=by)
    frm = _mail_from(cfg, by)
    with contextlib.suppress(ValueError, OSError):
        E.append(cfg, "escalation_withdrawn", campaign=cid, spec_id=rec.get("spec_id"),
                 project=rec.get("project"), by=by,
                 data={"escalation_id": esc_id, "reason": reason})
    if notify:
        with contextlib.suppress(ValueError, OSError):
            M.send(cfg, to="human", frm=frm, kind="info", campaign=cid,
                   text=f"{esc_id} withdrawn by {by}: {reason}"
                        + (f"\n{subject(cfg, rec)}" if _has_work(rec) else ""))
    mail_err = _mail_askers(cfg, rec, by, f"withdrawn by {by}: {reason}", "Nothing to apply.")
    return {**rec, "mail_error": mail_err} if mail_err else rec


def plan_withdraw(cfg, esc_id, *, reason, by) -> dict:
    """Validate a withdrawal (pure: writes nothing): the record must be `open` and `by` a
    mailbox address. The logic behind `nw escalations withdraw ID --reason … --from ADDR`."""
    by = M.validate_address(cfg, by)
    rec = read(cfg, esc_id)
    if rec.get("status") != "open":
        raise ValueError(f"{esc_id} is {rec.get('status')}, not open")
    return {"id": esc_id, "campaign": rec.get("campaign"), "reason": reason, "by": by}


def apply_withdraw(cfg, plan: dict) -> dict:
    """Withdraw per `plan_withdraw`; `open` is re-checked under the escalations lock (ValueError
    otherwise). Returns the record plus `campaign_state` (the campaign's state afterwards, or
    None)."""
    rec = withdraw(cfg, plan["id"], plan["reason"], plan["by"])
    cid = rec.get("campaign")
    st = _campaign_state(cfg, cid) if cid else None
    return {**rec, "campaign_state": (st or {}).get("state") if st else None}


def withdraw_for_campaign(cfg, cid, reason, by) -> dict | None:
    """Withdraw the campaign's `open` record, if any (the campaign left the park by a resume,
    an abandon or a terminal transition). The caller owns the campaign state; `answered`
    records are never touched. Never raises."""
    out = None
    try:
        for rec in _open_records(cfg, cid):
            out = withdraw(cfg, rec["id"], reason, by, clear_request=False)
    except (ValueError, OSError):
        pass
    return out


def _withdraw_stale(cfg, esc_id) -> None:
    """Backstop: close a record whose campaign is no longer in the `human_decision` park."""
    cid = read(cfg, esc_id).get("campaign")
    known = _campaign_state(cfg, cid) is not None
    with store.item_lock(cfg, cid) if known else contextlib.nullcontext():
        rec = read(cfg, esc_id)
        if rec.get("status") == "open" and not _live(cfg, rec):
            with contextlib.suppress(ValueError, OSError):
                withdraw(cfg, esc_id, "campaign left the park", "nw", clear_request=False)


def note_park(cfg, cid, *, escalated_from, resume_to) -> None:
    """Keep the open record's `park` in step with a park the tick resolved differently from
    the plan (the running step parked by itself)."""
    for rec in _open_records(cfg, cid):
        def upd(r):
            r["park"] = {**(r.get("park") or {}), "escalated_from": escalated_from,
                         "resume_to": resume_to}
        with contextlib.suppress(ValueError, OSError):
            _mutate(cfg, rec["id"], upd)


def digest_rows(cfg, now) -> list[dict]:
    """`ping_digest.escalations_open`: live open records."""
    return [{"id": r["id"], "campaign": r.get("campaign"),
             "age_s": round(E._age_s(r.get("created"), now) or 0)} for r in open_live(cfg)]
