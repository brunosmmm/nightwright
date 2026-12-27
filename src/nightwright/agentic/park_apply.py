"""SPEC-0719: a person applies the park judge's `implement` or `defer` suggestion, and undoes it.

`apply_blockers` is read-only and says why the latest judgement may not be applied. `apply` goes
through the resume path (the one caller that skips the SPEC-0468 allowlist) and records the
applied entry in the same state write as the transition. `undo` returns the campaign to the park
it replaced, or parks it `judgement_undone` (resume to GATING only) when anything but the ledger
changed since. A choice applies at most once per campaign.

`queue` is imported inside the functions, as in `park_judge`.
"""
from __future__ import annotations

import copy
import hashlib
import os
from pathlib import Path

from .. import postmerge as PM
from ..specmeta import split_frontmatter
from ..specs import set_spec_status
from . import auto_decisions as AD
from . import decisions as DEC
from . import gitops as git
from . import park_judge as PJ
from . import project as P
from . import store

TRANSITIONS = {"defer": "CLOSING", "implement": "IMPLEMENTING"}
UNDO_PARK = "judgement_undone"
_FULL_UNDO = ("PARKED", "QUEUED", "WAITING")


class Blocked(ValueError):
    def __init__(self, campaign: str, codes: list[str]):
        super().__init__(f"{campaign}: blocked: {', '.join(codes)}")
        self.codes = codes


def entries(state: dict) -> list:
    got = (state or {}).get("applied_judgements")
    return [e for e in got if isinstance(e, dict)] if isinstance(got, list) else []


def _standing(state: dict) -> dict | None:
    """The latest applied entry that is not undone."""
    return next((e for e in reversed(entries(state)) if e.get("status") == "applied"), None)


def _named(rec: dict) -> list[str]:
    return [a["ac"] for a in rec.get("acs") or [] if isinstance(a, dict) and a.get("ac")]


def _worktree(state: dict) -> str:
    return (state.get("repo") or {}).get("worktree") or ""


def _rel(state: dict) -> str:
    return (state.get("spec") or {}).get("rel_path") or ""


def _digest(path: Path) -> str | None:
    try:
        data = os.fsencode(os.readlink(path)) if path.is_symlink() else path.read_bytes()
    except OSError:
        return None
    return hashlib.sha256(data).hexdigest()


def _untracked(worktree) -> dict[str, str | None]:
    """The untracked, non-ignored files and the sha256 of each."""
    out = git.git(worktree, "ls-files", "--others", "--exclude-standard", "-z").stdout
    return {p: _digest(Path(worktree) / p) for p in sorted(out.split("\0")) if p}


def _dirty(state: dict) -> bool:
    try:
        return bool(git.status_porcelain(_worktree(state), untracked=False))
    except (git.GitError, OSError):
        return True


def _held(cid: str, state: dict, by: str) -> bool:
    from . import queue as Q
    try:
        Q._refuse_held(cid, state, by)
    except ValueError:
        return True
    return False


# ---- apply ------------------------------------------------------------------------------------

def _defer_codes(state: dict, text: str) -> list[str]:
    unticked = [c for c in PJ.criteria(text) if not c["ticked"]]
    out = [] if all(c["marked"] for c in unticked) else ["defer_unmarked"]
    path = Path(_worktree(state)) / _rel(state)
    try:
        base = AD.base_lines(_worktree(state), (state.get("repo") or {}).get("base"), _rel(state))
        got = {c["key"] for c in AD.recordable(path, text, base)}
    except (git.GitError, OSError, ValueError):
        got = set()
    if any(c["key"] not in got for c in unticked):
        out.append("defer_not_recordable")
    return out


def apply_blockers(cfg, state: dict, record: dict | None, by: str) -> list[str]:
    """Read-only: the codes that keep the latest judgement from being applied; empty: it may."""
    from . import escalations as ESC
    from . import queue as Q
    rec = record or {}
    park = state.get("park") or {}
    out = []
    if by != "human":
        out.append("not_human")
    if rec.get("status") != "suggested":
        out.append("not_suggested")
    choice = rec.get("choice")
    if record and choice not in TRANSITIONS:
        out.append("choice_unsupported")
    if rec.get("human") is not None:
        out.append("human_choice")
    if record and (state.get("state") != "PARKED" or park.get("reason") != "spec_status"
                   or Q._park_key(cfg, state) != rec.get("park_key")
                   or PJ.cause_key(state) != rec.get("cause")):
        out.append("stale")
    if Q.hold_of(state) or state.get("park_requested"):
        out.append("held")
    if ESC.open_for(cfg, state["id"]):
        out.append("escalation_open")
    if park.get("red_main") or state.get("kind") in Q.RM.RED_KINDS:
        out.append("red_base")
    if state.get("kind") in ("merge", "split", "revert"):
        out.append("campaign_kind")
    if _dirty(state):
        out.append("worktree_dirty")
    if any(e.get("choice") == choice for e in entries(state)):
        out.append("already_applied")
    text = PJ._spec_text(state)
    if choice == "defer" and text is not None:
        out += _defer_codes(state, text)
    if choice == "implement" and text is not None:
        marked = {c["key"] for c in PJ.criteria(text) if c["marked"]}
        named = _named(rec)
        if named and all(a in marked for a in named):
            out.append("implement_post_merge_only")
    return out


def _implement_note(state: dict, rec: dict) -> str:
    named = _named(rec)
    crit = {c["key"]: c["text"] for c in PJ.criteria(PJ._spec_text(state) or "")}
    listed = "; ".join(f"{a} ({crit.get(a, '?')})" for a in named) or "none named"
    return (f"Park judge (a model, not a person): {PM.one_line(rec.get('reason') or '')}\n"
            f"Named criteria: {listed}\n"
            "Meet them by more work or by running the check. Do not tick or attest a check that "
            "was not run. Do not edit, remove or mark a criterion.")


def undo_command(cid: str) -> str:
    return f"nw queue undo-judgement {cid} --yes"


def apply(cfg, cid: str, *, by: str = "human", write: bool = False) -> dict:
    """Preview (`write=False`, writes nothing) or apply the latest suggestion."""
    from . import queue as Q
    state = store.read_state(cfg, cid)
    rec = PJ.latest(state)
    codes = apply_blockers(cfg, state, rec, by)
    if codes:
        raise Blocked(cid, codes)
    choice, to = rec["choice"], TRANSITIONS[rec["choice"]]
    out = {"campaign": cid, "choice": choice, "to": to, "acs": _named(rec),
           "reason": rec.get("reason"), "by": by, "undo": undo_command(cid), "written": False}
    if not write:
        return out
    note = _implement_note(state, rec) if choice == "implement" else None
    request = DEC.validate_request(
        "resume", f"park_judge.apply.{choice}",
        f"applied the park judge's {choice} suggestion (run {rec.get('run_id') or '-'}). "
        f"Judge's reason: {PM.one_line(rec.get('reason') or '')} Undo: {undo_command(cid)}", by)

    def under_lock(st: dict) -> None:
        current = PJ.latest(st)
        codes = apply_blockers(cfg, st, current, by)
        if not codes and current.get("cause") != rec["cause"]:
            codes = ["stale"]
        if codes:
            raise Blocked(cid, codes)
        wt = _worktree(st)
        fm = split_frontmatter(PJ._spec_text(st))[0] or {}
        st["applied_judgements"] = [*entries(st), {
            "choice": choice, "cause": rec["cause"], "run_id": rec.get("run_id"),
            "at": store.now_iso(), "by": by, "status": "applied", "reason": rec.get("reason"),
            "acs": rec.get("acs") or [], "to": to, "park": copy.deepcopy(st.get("park")),
            "head": git.rev_parse(wt), "untracked": _untracked(wt),
            "spec_status": fm.get("status"), "undone_at": None, "undone_by": None}]
        if choice == "defer":
            st["judge_defer"] = {"cause": rec["cause"], "sha256": [
                c["sha256"] for c in PJ.criteria(PJ._spec_text(st)) if not c["ticked"]]}

    plan = Q.plan_resume(cfg, cid, to=to, note=note, by=by, skip_allowlist=True)
    plan["under_lock"] = under_lock
    plan["extra_events"] = [("judgement_applied", {
        "choice": choice, "cause": rec["cause"], "run_id": rec.get("run_id"), "by": by,
        "to": to, "undo": undo_command(cid)})]
    Q.apply_resume(cfg, plan)
    # only now: an attempt blocked under the lock leaves no record of an apply
    DEC.record(cfg, campaign=cid, **request)
    return {**out, "written": True, "state": store.read_state(cfg, cid).get("state")}


# ---- undo -------------------------------------------------------------------------------------

def undo_blockers(cfg, state: dict, by: str) -> list[str]:
    from . import queue as Q
    cid, st = state["id"], state.get("state")
    out = []
    if by != "human":
        out.append("not_human")
    if not _standing(state):
        out.append("nothing_applied")
    if _held(cid, state, by):
        out.append("held")
    if st == "MERGED":
        out.append("merged")
    elif st == "ABANDONED":
        out.append("abandoned")
    elif st != "HANDED_OFF" and st not in _FULL_UNDO:
        out.append("active")
    if Q._open_runs(cfg, cid):
        out.append("run_open")
    return out


_HINTS = {
    "active": "park it first (nw queue park)",
    "merged": "record the check with `nw spec postmerge`, or revert the merge",
    "abandoned": "nothing will merge",
}


def blocked_hints(codes: list[str]) -> list[str]:
    return [f"{c}: {_HINTS[c]}" for c in codes if c in _HINTS]


def _manual_step(cfg, cid: str) -> str:
    led = store.read_ledger(cfg, cid, types=["close"])
    url = led[-1].get("pr_url") if led else None
    return f"close the PR{f' {url}' if url else ''} or edit its branch"


def undo_hint(cfg, state: dict, entry: dict) -> str:
    """The undo command or the manual step for the campaign's current state."""
    cid, st = state["id"], state.get("state")
    if entry.get("status") != "applied":
        return f"none, undone {entry.get('undone_at')} by {entry.get('undone_by')}"
    if st in _FULL_UNDO:
        return undo_command(cid)
    if st == "HANDED_OFF":
        return f"{undo_command(cid)} (record only); {_manual_step(cfg, cid)}"
    if st in ("MERGED", "ABANDONED"):
        return _HINTS[st.lower()]
    return f"nw queue park {cid} --reason <why> --yes, then {undo_command(cid)}"


def _drop_note(cfg, state: dict, entry: dict) -> None:
    """The implement note, when no run has used it yet."""
    brief = state.get("pending_brief")
    notes = (brief or {}).get("human_notes") or []
    head = f"Park judge (a model, not a person): {PM.one_line(entry.get('reason') or '')}\n"
    kept = [n for n in notes if not str(n).startswith(head)]
    if len(kept) == len(notes):
        return
    brief["human_notes"] = kept
    if not kept and not brief.get("fix_brief") and not brief.get("must_fix") \
            and brief.get("source") == "human":
        state["pending_brief"] = None


def _kept_hashes(cfg, state: dict, path: Path, text: str) -> set[str]:
    """The criteria `accept_postmerge` itself supports now."""
    if not AD.effective(cfg, state.get("project"))[0]["accept_postmerge"]:
        return set()
    return {c["sha256"] for c in AD._accepted(path, text)}


def _ledger_cmd(cfg, state: dict, worktree) -> str | None:
    from . import close as CL
    try:
        mcfg = P.project_config(cfg, state.get("project")).get("merge") or {}
    except ValueError:
        mcfg = {}
    return CL.effective_regenerate(mcfg, worktree).get(CL.IMPLICIT_LEDGER_PATH)


def _undo_defer(cfg, state: dict, entry: dict, events: list) -> list[str]:
    """Remove the grant, its records and section lines, restore the spec and commit. Returns the
    keys of the records that stay."""
    cid, wt, rel = state["id"], _worktree(state), _rel(state)
    grant = state.pop("judge_defer", None) or {}
    hashes = set(grant.get("sha256") or [])
    records = state.get("deferrals") or []
    path = Path(wt) / rel
    text = path.read_text(encoding="utf-8")
    supported = _kept_hashes(cfg, state, path, text)
    mine = [r for r in records if r.get("text_sha256") in hashes]
    removed = [r for r in mine if r.get("text_sha256") not in supported]
    kept = [r["key"] for r in mine if r not in removed]
    if not removed:
        return kept
    state["deferrals"] = [r for r in records if r not in removed]
    orig = git.git(wt, "show", f"{entry['head']}:{rel}", binary=True).stdout.decode("utf-8")
    base = AD.base_lines(wt, (state.get("repo") or {}).get("base"), rel)
    lines = [AD._render(r, cid) for r in removed]
    drop = set(lines) - set(base)
    # what the close wrote into the apply-time spec; anything else differing from it stays
    add = [line for line in lines if line not in PM.ac_lines(orig)]
    forward = PM.rewrite_section(orig, set(), add) if add else orig
    if not kept and _sans_status(forward) == _sans_status(text):
        path.write_bytes(orig.encode("utf-8"))
    else:
        path.write_text(PM.rewrite_section(text, drop, []), encoding="utf-8")
        if not kept and entry.get("spec_status"):
            set_spec_status(path, entry["spec_status"])
    AD._commit(wt, rel, cid, _ledger_cmd(cfg, state, wt), events,
               message=f"nw({cid}): {_UNDO_SUBJECT}")
    return kept


_UNDO_SUBJECT = "undo park judge defer"
_QUEUE_SUBJECTS = ("record post-merge checks", _UNDO_SUBJECT)


def _sans_status(text: str) -> list[str]:
    return [ln for ln in text.splitlines() if not ln.startswith(("status:", "updated:"))]


def _changed_since(state: dict, entry: dict) -> list[str]:
    """Files but the ledger in which the worktree, or a commit since the apply, differs from the
    state at apply time. A defer's own record and undo commits are judged by their net result."""
    from .close import IMPLICIT_LEDGER_PATH
    wt, head, cid = _worktree(state), entry.get("head"), state["id"]

    def names(*args) -> set[str]:
        out = git.git(wt, *args, "--no-renames", "--name-only", "-z").stdout
        return {p for p in out.split("\0") if p}
    ours = {f"nw({cid}): {s}" for s in _QUEUE_SUBJECTS} if entry["choice"] == "defer" else set()
    try:
        paths = names("diff", head) | names("diff", head, "HEAD")
        log = git.git(wt, "log", "--format=%H%x09%s", f"{head}..HEAD").stdout
        for line in log.splitlines():
            sha, _, subject = line.partition("\t")
            if subject not in ours:
                paths |= names("diff-tree", "-r", "--no-commit-id", sha)
        then, now = entry.get("untracked") or {}, _untracked(wt)
        paths |= {p for p in {*then, *now} if p not in then or p not in now or then[p] != now[p]}
    except (git.GitError, OSError):
        return ["(the worktree cannot be compared)"]
    return sorted(paths - {IMPLICIT_LEDGER_PATH})


def undo(cfg, cid: str, *, by: str = "human", write: bool = False) -> dict:
    """Preview (`write=False`, writes nothing) or undo the latest applied judgement."""
    from . import escalations as ESC
    from . import queue as Q
    state = store.read_state(cfg, cid)
    codes = undo_blockers(cfg, state, by)
    if codes:
        raise Blocked(cid, codes)
    entry = _standing(state)
    choice, handed = entry["choice"], state.get("state") == "HANDED_OFF"
    manual = _manual_step(cfg, cid) if handed else None
    out = {"campaign": cid, "choice": choice, "by": by, "record_only": handed,
           "manual_step": manual, "park": (entry.get("park") or {}).get("reason"),
           "written": False}
    if not write:
        return out
    request = DEC.validate_request(
        "other", "park_judge.undo",
        f"undid the applied {choice} judgement (run {entry.get('run_id') or '-'})"
        + (f"; record only, {manual}" if handed else ""), by)
    events: list = []
    with store.item_lock(cfg, cid):
        st = store.read_state(cfg, cid)
        codes = undo_blockers(cfg, st, by)
        if not codes and (st.get("state") == "HANDED_OFF") != handed:
            codes = ["active"]
        if codes:
            raise Blocked(cid, codes)
        entry = _standing(st)
        kept, changed = [], []
        if not handed:
            if choice == "implement":
                _drop_note(cfg, st, entry)
            else:
                kept = _undo_defer(cfg, st, entry, events)
            changed = _changed_since(st, entry)
        entry.update(status="undone", undone_at=store.now_iso(), undone_by=by)
        events.append(("judgement_undone", {
            "choice": choice, "cause": entry.get("cause"), "run_id": entry.get("run_id"),
            "by": by, "manual_step": manual}))
        if handed:
            for etype, payload in events:
                store.append_event(cfg, cid, etype, payload, by=by)
            store.write_state(cfg, cid, st)
        else:
            _repark(cfg, st, entry, changed, events, by)
            ESC.withdraw_for_campaign(cfg, cid, f"judgement undone by {by}", by)
    # after the state write, and outside the item lock (`record` takes the decisions lock first)
    DEC.record(cfg, campaign=cid, **request)
    park = None if handed else store.read_state(cfg, cid)["park"]["reason"]
    return {**out, "park": park, "changed": changed, "kept_records": kept, "written": True}


def _repark(cfg, st: dict, entry: dict, changed: list, events: list, by: str) -> None:
    """End PARKED: `judgement_undone` when something changed, else the replaced park."""
    from . import queue as Q
    Q._drop_decision_request(cfg, st)
    st.pop("waiting", None)
    if changed:
        listed = ", ".join(changed[:5]) + (f" (+{len(changed) - 5})" if len(changed) > 5 else "")
        Q._park(cfg, st, UNDO_PARK,
                f"the {entry['choice']} judgement was undone; changed since it was applied: "
                f"{listed}", "GATING", by=by, extra_events=events,
                count=st.get("state") != "PARKED")
        return
    held = Q._stronger_hold((st.get("park") or {}).get("park_request"),
                            Q._request_of(st.get("park_requested")))
    park = copy.deepcopy(entry.get("park") or {})
    if held:
        park["park_request"] = held
    st["park"] = park
    st.pop("park_requested", None)
    Q._transition(cfg, st, "PARKED", UNDO_PARK, by=by, extra_events=[*events, ("park", park)])


# ---- views ------------------------------------------------------------------------------------

def listing(cfg, state: dict) -> list[dict]:
    """Every applied entry, for `auto-decisions` and `campaign show`."""
    return [{"choice": e.get("choice"), "by": e.get("by"), "at": e.get("at"),
             "status": e.get("status"), "run_id": e.get("run_id"), "acs": _named(e),
             "reason": PM.one_line(e.get("reason") or ""),
             "assertion": PJ.ASSERTION if e.get("choice") == "defer" else None,
             "undo": undo_hint(cfg, state, e)} for e in entries(state)]


def lines(rows: list[dict]) -> list[str]:
    out = []
    for r in rows:
        out.append(f"applied {r['choice']} by {r['by']} at {r['at']}: {r['status']}"
                   f"{' — ' + ', '.join(r['acs']) if r['acs'] else ''}")
        out.append(f"  judge's reason: {r['reason']}")
        if r["assertion"]:
            out.append(f"  {r['assertion']}")
        out.append(f"  undo: {r['undo']}")
    return out
