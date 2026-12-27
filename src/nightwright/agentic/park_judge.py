"""The park judge in suggest mode (SPEC-0710): a read-only persona recommends the next step for
a `spec_status` park and nothing is applied.

This module holds the eligibility, the cause key, the verdict check and the record handling.
A record lives in `state.judgements`: `{cause, park_key, run_id, at, status, choice, reason,
acs, topic, human, problems, escalation_id, escalation_error}`, `status` one of `running`,
`suggested`, `refused`, `stale`, `failed` (plus `announced`, once `park_judged` is on the
ledger). Applying a result never changes `state`, `park` or the loop counters; the only other
write is a human-only escalation for a scope or product choice. `queue` is imported lazily (it
imports this module)."""
from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path

import yaml

from .. import postmerge as PM
from ..specmeta import split_frontmatter
from . import auto_decisions as AD
from . import persona_gate as PG
from . import store

NAME = "park_judge"
STEP = "judge"
# for `persona_settings`: no profile carries the judge; `run_settings` overrides model and budget
SETTINGS = {"model": "opus", "effort": "high", "max_budget_usd": 2.0}
CHOICES = ("defer", "implement", "rework", "escalate")
TOPICS = ("scope", "product")
ASSERTION = "judge's assertion: not observable before merge"
RULE = "park_judge.escalate"
_AC_RE = re.compile(r"AC[1-9]\d*")

SCHEMA = {
    "type": "object",
    "required": ["choice", "reason"],
    "properties": {
        "choice": {"type": "string", "enum": list(CHOICES)},
        "reason": {"type": "string"},
        "acs": {"type": "array", "items": {
            "type": "object", "required": ["ac"],
            "properties": {"ac": {"type": "string"}, "how_to_check": {"type": "string"},
                           "why_not_before_merge": {"type": "string"}}}},
        # typed for the model, so that "no question" is null and not the string "null"
        "human": {"anyOf": [{"type": "null"}, {
            "type": "object", "required": ["topic", "question", "options"],
            "properties": {"topic": {"type": "string", "enum": list(TOPICS)},
                           "question": {"type": "string"},
                           "options": {"type": "array", "items": {"type": "string"}},
                           "recommend": {"type": "integer"}}}]},
    },
}


def settings(cfg, project) -> dict:
    return AD.effective(cfg, project)[0]


def records(state: dict) -> list:
    got = (state or {}).get("judgements")
    return [r for r in got if isinstance(r, dict)] if isinstance(got, list) else []


def latest(state: dict) -> dict | None:
    got = records(state)
    return got[-1] if got else None


def _find(state: dict, cause: str) -> dict | None:
    return next((r for r in reversed(records(state)) if r.get("cause") == cause), None)


# ---- eligibility and the cause ---------------------------------------------------------------

def _spec_path(state: dict) -> Path | None:
    worktree = (state.get("repo") or {}).get("worktree")
    rel = (state.get("spec") or {}).get("rel_path")
    return Path(worktree) / rel if worktree and rel else None


def _spec_text(state: dict) -> str | None:
    path = _spec_path(state)
    try:
        return path.read_text(encoding="utf-8") if path else None
    except (OSError, ValueError):
        return None


def criteria(spec_text: str) -> list[dict]:
    try:
        body = split_frontmatter(spec_text)[1] or ""
    except (ValueError, yaml.YAMLError):
        body = spec_text
    return PM.criteria(body)


def candidate(cfg, state: dict) -> bool:
    """A `spec_status` park the judge may look at, its cause not yet considered."""
    from . import queue as Q
    park = state.get("park") or {}
    return (state.get("state") == "PARKED" and park.get("reason") == "spec_status"
            and settings(cfg, state.get("project"))["mode"] in AD.JUDGING
            and not Q.hold_of(state) and not state.get("park_requested")
            and not park.get("red_main") and state.get("kind") not in Q.RM.RED_KINDS)


def cause_key(state: dict) -> str | None:
    """sha256 of the spec file, the `spec-dod` output, the review runs and the last gate; None
    without a readable spec file."""
    text = _spec_text(state)
    if text is None:
        return None
    park, lr = state.get("park") or {}, state.get("last_review") or {}
    runs = sorted((p, v.get("run")) for p, v in (lr.get("verdicts") or {}).items()
                  if isinstance(v, dict))
    doc = [text, park.get("dod_tail") or park.get("detail"), lr.get("loop"), runs,
           (state.get("last_gate") or {}).get("gate_seq")]
    return hashlib.sha256(json.dumps(doc, default=str).encode("utf-8")).hexdigest()


def due(cfg, state: dict) -> str | None:
    """The cause to judge now, or None: eligible, no open escalation, no run of it open, and no
    judgement of this cause yet."""
    from . import escalations as ESC
    from . import queue as Q
    if not candidate(cfg, state):
        return None
    cause = cause_key(state)
    if cause is None or _find(state, cause) or ESC.open_for(cfg, state["id"]) \
            or Q._open_runs(cfg, state["id"]):
        return None
    return cause


def new_record(cfg, state: dict, cause: str) -> dict:
    from . import queue as Q
    return {"cause": cause, "park_key": Q._park_key(cfg, state), "run_id": None,
            "at": store.now_iso(), "status": "running", "choice": None, "reason": None,
            "acs": [], "topic": None, "human": None, "problems": [], "escalation_id": None,
            "escalation_error": None}


# ---- the run ----------------------------------------------------------------------------------

def run_settings(cfg, state: dict) -> dict:
    """The keys of the persona settings `agentic.auto_decisions` decides (they win over a
    profile's `personas.park_judge`)."""
    return {"max_budget_usd": float(settings(cfg, state.get("project"))["budget_usd"]),
            "read_only": True}


def capped_profile(cfg, state: dict, profile: dict) -> dict:
    """`profile` with the judge's budget, for the cost-cap check."""
    personas = dict(profile.get("personas") or {})
    personas[NAME] = {**SETTINGS, **(personas.get(NAME) or {}), **run_settings(cfg, state)}
    return {**profile, "personas": personas}


def _latest_verdicts(state: dict) -> dict:
    """`{persona: verdict}` of the current loop, findings scoped by the collation."""
    from . import collator as CO
    loop = int((state.get("counters") or {}).get("loops", 0))
    valid = {p: v for p, v in ((state.get("last_review") or {}).get("verdicts") or {}).items()
             if isinstance(v, dict) and v.get("loop") == loop}
    try:
        return CO.scoped(state, valid)
    except Exception:                    # noqa: BLE001 — a bad collation is today's reading
        return valid


def open_finding(state: dict) -> bool:
    """A `must_fix` or `major` finding of the latest reviews that nothing scoped out or waived."""
    from . import queue as Q
    lr = state.get("last_review") or {}
    waived = list(Q.human_overrides_of(state)[0]) + [w for w in lr.get("waived") or []
                                                    if isinstance(w, dict)]
    ids = {(w.get("id"), Q.norm_finding_title(w.get("title"))) for w in waived}
    keys = {(Q.norm_finding_title(w.get("title")), tuple(sorted(w.get("files") or [])))
            for w in waived if w.get("title")}
    for persona, v in _latest_verdicts(state).items():
        for i, f in enumerate(v.get("findings") or []):
            if not isinstance(f, dict) or f.get("severity") not in ("must_fix", "major") \
                    or f.get("scope") == "out":
                continue
            title = Q.norm_finding_title(f.get("title"))
            if (f"{persona}#{i}", title) not in ids \
                    and (title, tuple(sorted(f.get("files") or []))) not in keys:
                return True
    return False


def context_values(state: dict) -> dict:
    """The `park_judge_input` prompt value: the open criteria, the latest reviews and the gate
    output (the spec text is `spec_text`)."""
    lines = ["### Open Acceptance criteria", ""]
    opened = [c for c in criteria(_spec_text(state) or "") if not c["ticked"]]
    lines += [f"- {c['key']}{' ' + PM.MARKER if c['marked'] else ''}: {c['text']}"
              for c in opened] or ["(none: every criterion is ticked)"]
    reviews = {p: {k: v.get(k) for k in ("verdict", "score", "findings", "ac_assessment")
                   if k in v} for p, v in _latest_verdicts(state).items()}
    park = state.get("park") or {}
    lines += ["", "### Latest review verdicts", "",
              json.dumps(reviews, indent=2, ensure_ascii=False, default=str),
              "", "### Failing spec-dod lines", "",
              str(park.get("dod_tail") or park.get("detail") or ""),
              "", "### Last gate results", "",
              json.dumps(state.get("last_gate"), indent=2, ensure_ascii=False, default=str)]
    return {"park_judge_input": "\n".join(lines)}


# ---- the verdict check ------------------------------------------------------------------------

def _text(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def human_ok(human) -> bool:
    """A scope or product question with at least two options: what gets escalated."""
    return (isinstance(human, dict) and human.get("topic") in TOPICS
            and _text(human.get("question")) and isinstance(human.get("options"), list)
            and len(human["options"]) >= 2 and all(_text(o) for o in human["options"]))


def check_verdict(verdict, *, spec_criteria: list, has_open_finding: bool,
                  gate_ok: bool) -> list[str]:
    """Pure: the problem codes of one verdict; any one of them refuses it."""
    if not isinstance(verdict, dict):
        return ["schema"]
    problems = []
    choice, human = verdict.get("choice"), verdict.get("human")
    raw = verdict.get("acs") or []
    acs = [a for a in raw if isinstance(a, dict) and isinstance(a.get("ac"), str)
           and _AC_RE.fullmatch(a["ac"])] if isinstance(raw, list) else []
    if choice not in CHOICES or not _text(verdict.get("reason")) or not isinstance(raw, list) \
            or len(acs) != len(raw) or (human is not None and not (
                isinstance(human, dict) and human.get("topic") in TOPICS)):
        problems.append("schema")
    opened = {c["key"] for c in spec_criteria if not c["ticked"]}
    named = [a["ac"] for a in acs]
    if any(a not in opened for a in named):
        problems.append("unknown_ac")
    if choice == "defer":
        if not opened:
            problems.append("defer_nothing_open")
        if sorted(named) != sorted(opened) or not all(
                _text(a.get("how_to_check")) and _text(a.get("why_not_before_merge"))
                for a in acs):
            problems.append("defer_incomplete")
        if has_open_finding or not gate_ok:
            problems.append("defer_open_finding")
    if choice == "implement" and opened and not named:
        problems.append("implement_no_ac")
    if choice == "escalate" and not human_ok(human):
        problems.append("escalate_no_question")
    return problems


# ---- applying a run ---------------------------------------------------------------------------

def _running(state: dict, run_id) -> dict | None:
    got = [r for r in records(state) if r.get("status") == "running"]
    return next((r for r in got if run_id and r.get("run_id") == run_id),
                got[-1] if got else None)


def _fill(cfg, state: dict, rec: dict, verdict: dict) -> None:
    from . import queue as Q
    gate = state.get("last_gate") or {}
    if verdict.get("human") == "null":            # a backend that does not enforce the schema
        verdict = {**verdict, "human": None}
    rec["problems"] = check_verdict(
        verdict, spec_criteria=criteria(_spec_text(state) or ""),
        has_open_finding=open_finding(state), gate_ok=gate.get("ok") is not False)
    human = verdict.get("human")
    rec.update(choice=verdict.get("choice"), reason=verdict.get("reason"),
               acs=verdict.get("acs") or [], human=human,
               topic=human.get("topic") if isinstance(human, dict) else None)
    if Q._park_key(cfg, state) != rec.get("park_key"):
        rec["status"] = "stale"
    else:
        rec["status"] = "refused" if rec["problems"] else "suggested"


def apply(cfg, res) -> dict:
    """One finished judge run: its cost and `run.end`, then the record. An interrupted or
    rate-limited run drops the record (it runs again). Returns the tick's report row."""
    from . import queue as Q
    cid = res.campaign
    rr = res.run_result or Q._synthetic_failure(res.error or "run produced no result")
    row = {"campaign": cid, "from": res.from_state, "to": None, "action": STEP,
           "run_id": res.run_id, "cost_usd": None, "reason": None}
    cause = None
    with store.item_lock(cfg, cid):
        state = store.read_state(cfg, cid)
        rec = _running(state, res.run_id)
        run_id = res.run_id or (rec or {}).get("run_id")
        events = []
        if any(e.get("run_id") == run_id for e in Q._open_runs(cfg, cid)):
            events = Q._record_run(state, NAME, run_id, rr, res.budget,
                                   interrupted=bool(res.interrupted or rr.interrupted))
            row["cost_usd"] = rr.cost_usd if rr.cost_usd is not None else res.budget
        if rec is not None:
            if res.interrupted or rr.interrupted or PG.is_rate_limit(rr) \
                    or PG.is_usage_exhausted(rr):
                state["judgements"].remove(rec)
                row["reason"] = "judge_interrupted"
            else:
                if res.error or rr.is_error or rr.timed_out or not rr.verdict_ok \
                        or not isinstance(rr.verdict, dict):
                    rec["status"] = "failed"
                else:
                    _fill(cfg, state, rec, rr.verdict)
                cause = rec["cause"]
                row["reason"] = f"judge_{rec['status']}"
        for etype, payload in events:
            store.append_event(cfg, cid, etype, payload)
        store.write_state(cfg, cid, state)
    if cause:
        _settle_record(cfg, cid, cause)
    row["to"] = store.read_state(cfg, cid).get("state")
    return row


def fail(cfg, res, err: str) -> None:
    """Applying a judge step raised: close its run and mark the record `failed`. No park."""
    from . import queue as Q
    cid = res.campaign
    with store.item_lock(cfg, cid):
        state = store.read_state(cfg, cid)
        events = Q._close_result_runs(cfg, state, res, err)
        rec = _running(state, res.run_id)
        if rec is not None:
            rec["status"] = "failed"
        events.append(("note", {"text": f"applying the judge result failed ({err}); nothing "
                                        "was changed", "author": "queue"}))
        for etype, payload in events:
            store.append_event(cfg, cid, etype, payload)
        store.write_state(cfg, cid, state)


# ---- escalation, event, repair ----------------------------------------------------------------

def _update(cfg, cid: str, cause: str, **fields) -> None:
    with store.item_lock(cfg, cid):
        state = store.read_state(cfg, cid)
        rec = _find(state, cause)
        if rec is not None:
            rec.update(fields)
            store.write_state(cfg, cid, state)


def _wants_escalation(rec: dict) -> bool:
    return (rec.get("status") in ("suggested", "refused") and not rec.get("escalation_id")
            and human_ok(rec.get("human")))


def verdict_fact(rec: dict) -> str:
    """The escalation's line on the verdict. A refused one is not a suggestion and names its
    problems; a `defer` carries the assertion words."""
    if rec.get("status") == "suggested":
        head = f"park judge suggests: {rec.get('choice')}"
    else:
        head = (f"park judge answered {rec.get('choice')} "
                f"(refused: {', '.join(rec.get('problems') or [])})")
    tail = f" ({ASSERTION})" if rec.get("choice") == "defer" else ""
    return f"{head}: {rec.get('reason')}{tail}"


def _file(cfg, cid: str, cause: str) -> None:
    """File the record's scope or product question, from the record alone. Outside the item
    lock, only while the park is the judged one and no escalation is open. A filing error is
    kept in `escalation_error` and retried by a later tick."""
    from . import escalations as ESC
    from . import queue as Q
    state = store.read_state(cfg, cid)
    rec = _find(state, cause)
    if rec is None or not _wants_escalation(rec) or state.get("state") != "PARKED" \
            or Q._park_key(cfg, state) != rec.get("park_key") or ESC.open_for(cfg, cid):
        return
    human = rec["human"]
    n = human.get("recommend")
    facts = [verdict_fact(rec)]
    if isinstance(n, int) and not isinstance(n, bool) and 1 <= n <= len(human["options"]):
        facts.insert(0, f"park judge's recommended option: {n}. {human['options'][n - 1]}")
    try:
        plan = ESC.plan_escalate(cfg, cid, frm="conductor", topic=human["topic"],
                                 question=human["question"], options=human["options"],
                                 facts=facts)
        if plan.get("existing"):
            return
        escalation = ESC.apply_escalate(cfg, plan)
    except (ValueError, OSError) as e:
        _update(cfg, cid, cause, escalation_error=f"{type(e).__name__}: {e}"[:500])
        return
    _update(cfg, cid, cause, escalation_id=escalation["id"], escalation_error=None)
    Q._record_queue_decision(cfg, cid, "escalate", RULE,
                             f"park judge: a {human['topic']} choice is the human's",
                             action=f"escalation {escalation['id']}")


def event_payload(rec: dict) -> dict:
    return {k: rec.get(k) for k in ("cause", "run_id", "choice", "status", "reason", "problems",
                                    "topic", "escalation_id")}


def _settle_record(cfg, cid: str, cause: str) -> None:
    """After a record left `running`: file what it calls for, then emit `park_judged` once."""
    _file(cfg, cid, cause)
    with store.item_lock(cfg, cid):
        state = store.read_state(cfg, cid)
        rec = _find(state, cause)
        if rec is None or rec.get("announced") or rec.get("status") == "running":
            return
        store.append_event(cfg, cid, "park_judged", event_payload(rec))
        rec["announced"] = True
        store.write_state(cfg, cid, state)


def settle(cfg, flying=()) -> list:
    """The tick's repair step: a `running` record nothing will apply (its run never started, or
    ended without being applied) and filings to retry. `[(campaign, error)]`."""
    from . import queue as Q
    errors = []
    for st in store.list_campaigns(cfg):
        cid = st["id"]
        if cid in flying or not records(st):
            continue
        try:
            for rec in records(st):
                if rec.get("status") == "running":
                    if any(e.get("run_id") == rec.get("run_id") for e in Q._open_runs(cfg, cid)):
                        continue                         # adoption's
                    started = any(e.get("run_id") == rec.get("run_id") for e in
                                  store.read_ledger(cfg, cid, types=["run.start"]))
                    with store.item_lock(cfg, cid):
                        state = store.read_state(cfg, cid)
                        got = _find(state, rec["cause"])
                        if got is None or got.get("status") != "running":
                            continue
                        if started:
                            got["status"] = "failed"     # lost
                        else:
                            state["judgements"].remove(got)
                        store.write_state(cfg, cid, state)
                    if started:
                        _settle_record(cfg, cid, rec["cause"])
                elif not rec.get("announced") or (
                        _wants_escalation(rec)
                        and settings(cfg, st.get("project"))["mode"] in AD.JUDGING):
                    _settle_record(cfg, cid, rec["cause"])
        except (ValueError, OSError) as e:
            errors.append((cid, f"{type(e).__name__}: {e}"))
    return errors


# ---- views ------------------------------------------------------------------------------------

def settings_text(s: dict) -> str:
    out = (f"mode {s['mode']} · tier {s['tier']} · model {s['model'] or '(tier map)'} · "
           f"budget ${s['budget_usd']:.2f}")
    if s["mode"] == "auto":                                             # SPEC-0728
        out += f" · apply {', '.join(s['apply']) or '(none)'}"
    return out


def describe(rec: dict) -> list[str]:
    """The text lines of one judgement."""
    head = f"judgement ({rec.get('status')}, {rec.get('at')}, run {rec.get('run_id') or '-'})"
    if rec.get("choice"):
        label = "suggests" if rec.get("status") == "suggested" else "answered"
        head += f": {label} {rec['choice']}"
    lines = [head]
    if rec.get("choice") == "defer":
        lines.append(f"  {ASSERTION}")
    if rec.get("reason"):
        lines.append(f"  reason: {rec['reason']}")
    if rec.get("problems"):
        lines.append(f"  problems: {', '.join(rec['problems'])}")
    for a in rec.get("acs") or []:
        if isinstance(a, dict):
            text = "; ".join(f"{label}: {a[k]}" for k, label in
                             (("how_to_check", "check"),
                              ("why_not_before_merge", "why not before merge")) if a.get(k))
            lines.append(f"  {a.get('ac')}{': ' + text if text else ''}")
    if rec.get("escalation_id"):
        lines.append(f"  escalation: {rec['escalation_id']} ({rec.get('topic')})")
    elif rec.get("escalation_error"):
        lines.append(f"  escalation not filed: {rec['escalation_error']}")
    return lines


def auto_decisions_view(cfg, *, project=None, include_terminal=False) -> dict:
    """What `nw queue auto-decisions` prints: the effective settings of the host and of each
    project with overrides, and the judgements of the campaigns. Reads only."""
    per = ((cfg.get("agentic") or {}).get("project_auto_decisions"))
    names = [project] if project else sorted(per) if isinstance(per, dict) else []

    def block(name):
        s, problems = AD.effective(cfg, name)
        return {"project": name, "settings": s, "problems": problems}
    rows = []
    from . import park_apply as PA                  # it imports this module
    from .queue import TERMINAL_STATES
    for st in store.list_campaigns(cfg, include_terminal=True):
        # SPEC-0719: an applied entry is listed whatever the campaign's state
        shown = include_terminal or st.get("state") not in TERMINAL_STATES
        if (PA.entries(st) or (shown and records(st))) \
                and (not project or st.get("project") == project):
            rows.append({"campaign": st["id"], "spec_id": st.get("spec_id"),
                         "project": st.get("project"), "state": st.get("state"),
                         "judgements": records(st), "applied": PA.listing(cfg, st)})
    return {"schema": "nw.queue.auto_decisions.v1", "host": block(None),
            "projects": [block(n) for n in names], "campaigns": rows}


def view_lines(view: dict) -> list[str]:
    out = []
    for b in [view["host"], *view["projects"]]:
        s = b["settings"]
        out.append(f"{b['project'] or 'host'}: accept_postmerge "
                   f"{'on' if s['accept_postmerge'] else 'off'} · {settings_text(s)}")
        out += [f"  config problem: {p}" for p in b["problems"]]
    for row in view["campaigns"]:
        out.append(f"{row['campaign']} {row['spec_id'] or ''} ({row['project']}, {row['state']})")
        for rec in row["judgements"]:
            out += [f"  {line}" for line in describe(rec)]
        from . import park_apply as PA
        out += [f"  {line}" for line in PA.lines(row.get("applied") or [])]
    if not view["campaigns"]:
        out.append("no judgements")
    return out
