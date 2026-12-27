"""SPEC-0719: a person applies the park judge's `implement`, `defer` or `rework` suggestion, and
undoes it. In `mode: auto` (SPEC-0728) the queue (`auto_apply`) and the conductor apply the
choices listed in `apply` too; undo stays a person's. `rework` (SPEC-0722) sets `state.judge_rework` until the rewrite is accepted: it is
reviewed beside the old criteria and `rework_problems` runs on every accept path.

`apply_blockers` is read-only and says why the latest judgement may not be applied. `apply` goes
through the resume path (the one caller that skips the SPEC-0468 allowlist) and records the
applied entry in the same state write as the transition. `undo` returns the campaign to the park
it replaced, or parks it `judgement_undone` (resume to GATING only) when anything but the ledger
changed since. A choice applies at most once per campaign.

`queue` is imported inside the functions, as in `park_judge`.
"""
from __future__ import annotations

import copy
import difflib
import hashlib
import os
import re
from pathlib import Path

import yaml

from .. import postmerge as PM
from ..specmeta import split_frontmatter
from ..specs import set_spec_status
from . import auto_decisions as AD
from . import decisions as DEC
from . import gitops as git
from . import park_judge as PJ
from . import project as P
from . import spec_write as SW
from . import store

TRANSITIONS = {"defer": "CLOSING", "implement": "IMPLEMENTING", "rework": "SPEC_WRITING"}
REWORK_REVIEW_MAX = 2
REWORK_BEFORE = "rework_before.md"
REWORK_GUARD = "rework_guard.md"
_REWORK_HEAD = "Park judge (a model, not a person): rework — "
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
    if by != "human":                                               # SPEC-0728
        auto = PJ.settings(cfg, state.get("project"))
        if by not in ("queue", "conductor") or auto["mode"] != "auto":
            out.append("not_human")
        if auto["mode"] != "auto":
            out.append("mode")
        if record and rec.get("choice") not in auto["apply"]:
            out.append("not_listed")
        if any(e.get("status") == "undone" for e in entries(state)):
            out.append("auto_stopped")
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
    if choice == "rework":
        out += _rework_codes(cfg, state, rec)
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


# ---- rework (SPEC-0722) -----------------------------------------------------------------------

def rework_note(reason: str, acs: list, before: str) -> str:
    old = {c["key"]: c["text"] for c in PJ.criteria(before)}
    listed = "; ".join(f"{a} (old text: {old.get(a, '?')})" for a in acs)
    return (f"{_REWORK_HEAD}{PM.one_line(reason or '')}\n"
            f"Named criteria: {listed}\n"
            "Rewrite only those criteria and keep what they ask for. Set the front-matter "
            "`status` to `proposed`. Tick nothing, add no "
            "`(post-merge)` marker, keep every Definition of done box, and leave the Test plan "
            "alone unless a named criterion requires a change.")


def other_notes(state: dict) -> list:
    """The brief's human notes that are not the rework note."""
    notes = (state.get("pending_brief") or {}).get("human_notes") or []
    return [n for n in notes if not str(n).startswith(_REWORK_HEAD)]


def rework_entry(state: dict) -> dict | None:
    return next((e for e in reversed(entries(state))
                 if e.get("choice") == "rework" and e.get("status") == "applied"), None)


def _saved(cfg, state: dict, name: str, sha: str | None) -> bytes | None:
    """A snapshot of the apply from the campaign directory, None when missing or changed."""
    path = store.campaign_dir(cfg, state["id"]) / name
    try:
        if path.is_symlink():
            return None
        data = path.read_bytes()
    except OSError:
        return None
    return data if hashlib.sha256(data).hexdigest() == sha else None


def before_text(cfg, state: dict) -> str | None:
    data = _saved(cfg, state, REWORK_BEFORE, (rework_entry(state) or {}).get("before_sha256"))
    return None if data is None else data.decode("utf-8", "replace").replace("\r\n", "\n")


def carry_note(cfg, state: dict) -> None:
    """Every writer brief built while the rework is unaccepted carries the note, once."""
    before = before_text(cfg, state)
    if before is None:
        raise ValueError(f"{REWORK_BEFORE} is missing or changed; undo the rework "
                         f"({undo_command(state['id'])})")
    rework = state["judge_rework"]
    brief = state.get("pending_brief") or {"source": "human", "fix_brief": None,
                                           "must_fix": [], "human_notes": []}
    state["pending_brief"] = brief
    brief["human_notes"] = [*other_notes(state),
                            rework_note(rework.get("reason"), rework.get("acs") or [], before)]


def _body(text: str) -> str:
    try:
        return split_frontmatter(text)[1] or ""
    except (ValueError, yaml.YAMLError):
        return text


def _section(text: str, title: str) -> list[str]:
    """The lines of the `## title` section(s), fenced lines included."""
    out, inside, fence = [], False, False
    for line in _body(text).splitlines():
        if line.lstrip().startswith(("```", "~~~")):
            fence = not fence
        elif not fence and line.startswith("## "):
            inside = line[3:].strip() == title
        if inside:
            out.append(line.rstrip())
    while out and not out[-1]:
        out.pop()
    return out


def _dod_boxes(text: str) -> list[dict]:
    lines = _section(text, "Definition of done")[1:]
    return PM.criteria("\n".join(["## Acceptance criteria", *lines]))


def rework_problems(before: str, after: str, acs, *, reviewed: bool) -> list[str]:
    """Pure: what a rewrite changed that it may not. `reviewed`: the accept rests on a review of
    that exact file or on a human waiver, so the Test plan is the reviewer's question."""
    named, out = set(acs), []
    old, new = PJ.criteria(before), PJ.criteria(after)
    if len(new) < len(old):
        out.append(f"the spec has {len(new)} criteria, it had {len(old)}")
    for i, c in enumerate(new):
        was = old[i] if i < len(old) else None
        key = c["key"]
        if was and key not in named and any(c[k] != was[k] for k in ("text", "marked", "ticked")):
            out.append(f"{key} is not a named criterion and its text, marker or tick changed")
        if c["marked"] and not (was and was["marked"]):
            out.append(f"{key} gained a (post-merge) marker")
        if c["ticked"] and not (was and was["ticked"]):
            out.append(f"{key} is newly ticked")
        elif c["ticked"] and c["text"] != was["text"]:
            out.append(f"{key} was reworded and is still ticked")
    boxes, at = _dod_boxes(after), 0
    matched = set()
    for was in _dod_boxes(before):
        hit = next((i for i in range(at, len(boxes)) if boxes[i]["text"] == was["text"]), None)
        if hit is None:
            out.append(f"Definition of done box removed, reworded or moved: {was['text']}")
            continue
        at = hit + 1
        if was["ticked"] or not boxes[hit]["ticked"]:
            matched.add(hit)
    out += [f"Definition of done box newly ticked: {b['text']}"
            for i, b in enumerate(boxes) if b["ticked"] and i not in matched]
    if not reviewed and _section(before, "Test plan") != _section(after, "Test plan"):
        out.append("the Test plan changed and no review saw this file")
    return out


def check_rework(cfg, state: dict, *, reviewed: bool, after: str | None = None) -> list[str]:
    """`rework_problems` of the campaign's spec (or `after`); fails closed."""
    before = before_text(cfg, state)
    after = PJ._spec_text(state) if after is None else after
    if before is None or after is None:
        return [f"the spec or {REWORK_BEFORE} cannot be read"]
    return rework_problems(before, after.replace("\r\n", "\n"),
                           (state.get("judge_rework") or {}).get("acs") or [], reviewed=reviewed)


def problem_findings(problems: list[str]) -> list[dict]:
    return [{"severity": "must_fix", "title": f"rework check: {p}", "detail": p,
             "suggested_fix": "restore what a rework may not change"} for p in problems]


def rework_verdict(cfg, state: dict, verdict: dict) -> dict:
    """An `approve` with a `must_fix` finding or a failed code check counts as `revise`."""
    if verdict.get("verdict") != "approve":
        return verdict
    findings = list(verdict.get("findings") or [])
    problems = check_rework(cfg, state, reviewed=True)
    if not problems and not any(f.get("severity") == "must_fix" for f in findings):
        return verdict
    return {**verdict, "verdict": "revise", "findings": findings + problem_findings(problems)}


def reviews_since_apply(cfg, state: dict) -> list[dict]:
    cid = state["id"]
    start = max((e.get("seq") or 0 for e in
                 store.read_ledger(cfg, cid, types=["judgement_applied"])
                 if e.get("choice") == "rework"), default=0)
    return [e for e in store.read_ledger(cfg, cid, types=["spec_review"])
            if e.get("spec_sha256") and (e.get("seq") or 0) > start]


def review_section(cfg, state: dict) -> str:
    """What the `spec_reviewer` of an unaccepted rework is told beside the spec."""
    rework = state["judge_rework"]
    before = before_text(cfg, state)
    if before is None:
        raise ValueError(f"{REWORK_BEFORE} is missing or changed")
    after = PJ._spec_text(state) or ""
    old = {c["key"]: c["text"] for c in PJ.criteria(before)}
    named = "\n".join(f"- {a}: {old.get(a, '?')}" for a in rework.get("acs") or [])
    diff = []
    for title in ("Acceptance criteria", "Definition of done", "Test plan"):
        diff += difflib.unified_diff(_section(before, title), _section(after, title),
                                     f"before: {title}", f"now: {title}", lineterm="")
    return ("## Rework of named criteria\n\n"
            "This spec was rewritten after code already existed. Judge's reason (a model's "
            f"claim, not a fact): {PM.one_line(rework.get('reason') or '')}\n\n"
            f"Named criteria, old text:\n{named}\n\n"
            "Diff against the text before the rework:\n\n```diff\n"
            + ("\n".join(diff) or "(no difference)") + "\n```\n\n"
            "Report as `must_fix` any criterion that is weaker, replaced or no longer asks for "
            "the same result, and any Test plan change that no named criterion requires.")


def finishable_accept(cfg, state: dict) -> dict | None:
    """The review precheck's result when the last review since apply approved the current text
    (an accept failed, before or after its commit); None: the reviewer runs."""
    from . import queue as Q
    got = reviews_since_apply(cfg, state)
    if not got or got[-1].get("verdict") != "approve":
        return None
    last, wt, rel = got[-1], _worktree(state), _rel(state)
    if Q._spec_sha(Path(wt) / rel) == last["spec_sha256"]:
        return {"approved": last}
    head = git.git(wt, "show", f"HEAD:{rel}", binary=True).stdout
    sha = git.git(wt, "log", "-n", "1", "--format=%H", "HEAD", "--", rel).stdout.strip()
    before = git.git(wt, "show", f"{sha}~1:{rel}", check=False, binary=True)
    if before.returncode or not Q._spec_snapshot_bytes_match_hash(before.stdout,
                                                                  last["spec_sha256"]):
        return None
    now, was = (Q._spec_bytes_as_text(b) for b in (head, before.stdout))
    if (split_frontmatter(now)[0] or {}).get("status") != "accepted" \
            or Q._without_status_lines(now) != Q._without_status_lines(was):
        return None
    return {"accepted": True}


def record_commits(state: dict, shas) -> None:
    """The queue's own commits under a standing rework; undo judges them by their net result."""
    entry = rework_entry(state)
    if entry is not None:
        entry["commits"] = list(dict.fromkeys([*(entry.get("commits") or []),
                                               *(s for s in shas if s)]))


def record_run_commits(state: dict, head_before: str) -> None:
    out = git.git(_worktree(state), "rev-list", f"{head_before}..HEAD").stdout
    record_commits(state, out.split())


def implementer_brief(state: dict) -> dict:
    acs = ", ".join((state.get("judge_rework") or {}).get("acs") or [])
    return {"source": "spec_review", "rework": True,
            "fix_brief": (f"The acceptance criteria {acs} were rewritten after a park (park judge "
                          "rework) and the new text was accepted. Work to the spec as it is now."),
            "must_fix": [], "human_notes": other_notes(state)}


def _base_has_spec(state: dict) -> bool:
    """The base branch (local or of a remote) has the spec file or its number; unknown: True."""
    wt, rel = _worktree(state), _rel(state)
    base = (state.get("repo") or {}).get("base")
    number = re.match(r"(\d+)-", Path(rel).name)
    try:
        refs = git.git(wt, "for-each-ref", "--format=%(refname)", f"refs/heads/{base}",
                       f"refs/remotes/*/{base}").stdout.split()
        if not base or not refs:
            return True
        for ref in refs:
            names = git.git(wt, "ls-tree", "-r", "--name-only", "-z", ref, "--",
                            "docs/specs/").stdout.split("\0")
            if rel in names or (number and any(
                    Path(n).name.startswith(f"{number[1]}-") for n in names if n)):
                return True
    except (git.GitError, OSError):
        return True
    return False


def _guard_copy(cfg, state: dict) -> bytes | None:
    """The spec-change guard's copy (`spec_at_open.md`) when it is trusted."""
    from . import close as CL
    from . import queue as Q
    cdir = store.campaign_dir(cfg, state["id"])
    path = cdir / CL.SPEC_AT_OPEN
    if not CL._spec_at_open_trusted(cfg, state, path):
        return None
    data, err = Q._read_spec_at_open_snapshot_bytes(cdir, path)
    return None if err else data


def _spec_drifted(cfg, state: dict) -> bool:
    from .close import spec_drift
    data, text = _guard_copy(cfg, state), PJ._spec_text(state)
    if data is None or text is None:
        return True
    try:
        return bool(spec_drift(data.decode("utf-8").replace("\r\n", "\n"),
                               text.replace("\r\n", "\n")))
    except (ValueError, yaml.YAMLError):
        return True


def _rework_codes(cfg, state: dict, rec: dict) -> list[str]:
    out = []
    if _base_has_spec(state):
        out.append("spec_on_base")
    keys = {c["key"] for c in PJ.criteria(PJ._spec_text(state) or "")}
    if not _named(rec) or not set(_named(rec)) <= keys:
        out.append("rework_no_criteria")
    if _spec_drifted(cfg, state):
        out.append("spec_drifted")
    return out


def _save_rework(cfg, state: dict, rec: dict, entry: dict) -> None:
    """Under the item lock: the two snapshots, what undo restores and `judge_rework`."""
    cdir = store.campaign_dir(cfg, state["id"])
    before = (Path(_worktree(state)) / _rel(state)).read_bytes()
    for name, data, key in ((REWORK_BEFORE, before, "before_sha256"),
                            (REWORK_GUARD, _guard_copy(cfg, state), "guard_sha256")):
        path = cdir / name
        path.unlink(missing_ok=True)
        path.write_bytes(data)
        entry[key] = hashlib.sha256(data).hexdigest()
    entry.update(commits=[], sha256_at_open=(state.get("spec") or {}).get("sha256_at_open"),
                 spec_review=copy.deepcopy(state.get("spec_review")),
                 admission=state.get("admission"))
    state["judge_rework"] = {"cause": entry["cause"], "run_id": entry["run_id"],
                             "acs": _named(rec), "reason": rec.get("reason"), "reviews": 0}


def _undo_rework(cfg, state: dict, entry: dict, events: list) -> None:
    """Restore the spec (and the generated files), the guard's copy and the state values."""
    from . import close as CL
    from . import queue as Q
    cid, wt, rel = state["id"], _worktree(state), _rel(state)
    try:
        regen = (P.project_config(cfg, state.get("project")).get("merge") or {}).get("regenerate")
    except ValueError:
        regen = []
    regen = regen or []
    snap = {"head_before": git.rev_parse(wt), "path": rel, "untracked_before": SW.untracked(wt)}
    paths = [rel, *(e["path"] for e in regen)]
    message = f"nw({cid}): undo park judge rework"
    try:
        git.git(wt, "restore", f"--source={entry['head']}", "--staged", "--worktree", "--", rel)
        problems, generated = SW.regenerate(wt, regen, snap)
        failed = [p for p in problems if p.startswith("regenerate ")]
        if failed:
            raise ValueError("; ".join(failed))
        sha = SW.commit_staged(wt, [rel, *generated], message)
    except (git.GitError, ValueError, OSError):
        for path in paths:
            git.git(wt, "restore", "--source=HEAD", "--staged", "--worktree", "--", path,
                    check=False)
        raise
    if sha:
        entry["commits"] = [*(entry.get("commits") or []), sha]
        events.append(("commit", {"sha": sha, "message": message}))
        state["repo"]["head"] = git.rev_parse(wt)
    spec, cdir = state["spec"], store.campaign_dir(cfg, cid)
    data = _saved(cfg, state, REWORK_GUARD, entry.get("guard_sha256"))
    err = Q._replace_spec_at_open_snapshot(cdir, cdir / CL.SPEC_AT_OPEN, data, spec)
    if err:
        raise ValueError(err)
    spec["sha256_at_open"] = entry.get("sha256_at_open")
    for key in ("spec_review", "admission"):
        if entry.get(key) is None:
            state.pop(key, None)
        else:
            state[key] = entry[key]
    state.pop("judge_rework", None)
    brief = state.get("pending_brief")
    if brief:
        brief["human_notes"] = other_notes(state)
        if brief.get("rework"):
            brief.update(fix_brief=None, must_fix=[])
            for key in ("write_problems", "suggested_splits"):
                brief.pop(key, None)
        if not any(brief.get(k) for k in ("human_notes", "fix_brief", "must_fix")):
            state["pending_brief"] = None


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
    if choice == "rework":
        note = rework_note(rec.get("reason"), _named(rec), PJ._spec_text(state) or "")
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
        if choice == "rework":
            _save_rework(cfg, st, current, st["applied_judgements"][-1])

    plan = Q.plan_resume(cfg, cid, to=to, note=note, by=by, skip_allowlist=True)
    plan["human_note"] = None       # SPEC-0795: the judge wrote this note, not a person
    plan["under_lock"] = under_lock
    plan["extra_events"] = [("judgement_applied", {
        "choice": choice, "cause": rec["cause"], "run_id": rec.get("run_id"), "by": by,
        "to": to, "undo": undo_command(cid)})]
    Q.apply_resume(cfg, plan)
    # only now: an attempt blocked under the lock leaves no record of an apply
    DEC.record(cfg, campaign=cid, **request)
    return {**out, "written": True, "state": store.read_state(cfg, cid).get("state")}


def auto_apply(cfg, flying=()) -> None:
    """The tick's step (SPEC-0728): apply, as `queue`, each current, announced, listed suggestion
    of a `spec_status` park. It keeps no state of its own. One campaign's error is journaled and
    never stops the others."""
    from . import queue as Q
    for st in store.list_campaigns(cfg, state="PARKED"):
        cid = st["id"]
        if cid in flying:
            continue
        try:
            rec = PJ.latest(st)
            if (st.get("park") or {}).get("reason") != "spec_status" or not rec \
                    or not rec.get("announced") \
                    or PJ.settings(cfg, st.get("project"))["mode"] != "auto" \
                    or apply_blockers(cfg, st, rec, "queue"):
                continue
            apply(cfg, cid, by="queue", write=True)
        except Blocked:
            continue
        except Exception as e:                  # noqa: BLE001 — the next tick tries again
            Q.journal(cfg, "park_judge_apply_failed", campaign=cid,
                      error=f"{type(e).__name__}: {e}")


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
    entry = _standing(state)
    if entry and entry.get("choice") == "rework" and st != "HANDED_OFF":
        # the undo restores and commits: it must never touch a person's uncommitted edits
        if _dirty(state):
            out.append("worktree_dirty")
        if any(_saved(cfg, state, name, entry.get(key)) is None
               for name, key in ((REWORK_BEFORE, "before_sha256"),
                                 (REWORK_GUARD, "guard_sha256"))):
            out.append("snapshot_missing")
    return out


_HINTS = {
    "active": "park it first (nw queue park)",
    "merged": "record the check with `nw spec postmerge`, or revert the merge",
    "worktree_dirty": "commit or discard the worktree's tracked changes",
    "abandoned": "nothing will merge",
    "mode": "agentic.auto_decisions.mode is not auto, so only a person applies (--by human)",
    "not_listed": "the choice is not in agentic.auto_decisions.apply",
    "auto_stopped": "a judgement was undone on this campaign, so only a person applies "
                    "(--by human)",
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
        counted_net = set(entry.get("commits") or [])        # SPEC-0722
        log = git.git(wt, "log", "--format=%H%x09%s", f"{head}..HEAD").stdout
        for line in log.splitlines():
            sha, _, subject = line.partition("\t")
            if subject not in ours and sha not in counted_net:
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
            elif choice == "rework":
                _undo_rework(cfg, st, entry, events)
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
