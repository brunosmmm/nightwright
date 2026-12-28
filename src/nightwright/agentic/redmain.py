"""Red-main episodes: fix forward, revert, hold, escalate once (SPEC-0420).

A red full-suite sentinel (`sentinel.settle`) opens a **red episode** for the project in
`<agentic>/projects/<project>/red.json`; the queue owns it until a green sentinel closes it. The
runner's tick step (`queue._red_main_step`) asks `step()` what to do next: open a `fixforward`
campaign (priority 1, full suite, a generated brief), localize the culprit merge by a binary search
over the episode's merges running only the failing test ids, open a `revert` campaign of that
merge's commit range, or file **one** escalation. While an episode is open, every non-fix close of
the project is held (`holding`), when it starts and again right before its merge; no commit on the
base lifts that, only a green (SPEC-0708). One exception (SPEC-0770, `red_area`): every open red is
from a scheduled job no gate runs and the branch does not touch its area. A green sentinel (`on_green`) closes the
episode, withdraws its escalation and the legacy "Sentinel red on <project>" records, and the
tick abandons the fix campaigns it made moot.

Fix and revert campaigns open only for a project whose `agentic.red_main.projects` entry turns
`repair` (and `revert`) on (SPEC-0856, `repair_for`). Without it the episode is recorded, the
merges are held and the one escalation says that nobody is working on it.

Every read-modify-write of `red.json` holds `red.json.lock` (`events._locked`); the file is
written atomically. `agentic.red_main.enabled: false` turns all of it off: the sentinel escalates
per red sha as before SPEC-0420, nothing is held and no fix campaign opens."""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import math
import shutil
import subprocess
from contextlib import contextmanager
from pathlib import Path

from .. import worknames as WN
from ..export import _atomic_write
from . import events as E
from . import gitops as git
from . import store

SCHEMA = "nw.red.v1"
STATUS_SCHEMA = "nw.queue.red.v1"
FILE = "red.json"
RED_KINDS = ("fixforward", "revert")
FAILING_MAX = 200
BRIEF_IDS_MAX = 50
MERGES_UNKNOWN_GREEN = 20       # merges considered when the last green sha is unknown
MOOT_STATES = ("QUEUED", "WAITING", "OPENING", "IMPLEMENTING", "GATING", "TRIAGING", "REVIEWING",
               "DIVERGENCE_TRIAGE", "PARKED")
DEFAULTS = {"enabled": True, "fixforward_attempts": 2, "revert": True, "hold_merges": True,
            "allow_untouched": True,            # SPEC-0770
            "escalate_after_s": 14400, "brief_log_lines": 120,
            "probe_cmd": "uv run pytest -q -p no:cacheprovider", "probe_timeout_s": 900,
            "projects": {}}                     # SPEC-0856: {name: {repair, revert}}
LEGACY_PREFIX = "Sentinel red on "


# ---- settings / storage ---------------------------------------------------------------------

def settings(cfg) -> dict:
    """`agentic.red_main` over DEFAULTS; a value of the wrong type or out of range falls back to
    its default (pure)."""
    raw = ((cfg or {}).get("agentic") or {}).get("red_main")
    raw = raw if isinstance(raw, dict) else {}
    out = dict(DEFAULTS)
    for key in ("enabled", "revert", "hold_merges", "allow_untouched"):
        if isinstance(raw.get(key), bool):
            out[key] = raw[key]
    for key in ("fixforward_attempts", "brief_log_lines"):
        v = raw.get(key)
        if isinstance(v, int) and not isinstance(v, bool) and v >= 0:
            out[key] = v
    for key in ("escalate_after_s", "probe_timeout_s"):
        v = raw.get(key)
        if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v > 0:
            out[key] = float(v)
    if isinstance(raw.get("probe_cmd"), str) and raw["probe_cmd"].strip():
        out["probe_cmd"] = raw["probe_cmd"].strip()
    projects = raw.get("projects")
    out["projects"] = {
        name: {k: entry.get(k) is True for k in ("repair", "revert")}
        for name, entry in (projects.items() if isinstance(projects, dict) else ())
        if isinstance(entry, dict)}
    return out


def repair_for(cfg, project) -> tuple[bool, bool]:
    """SPEC-0856: `(repair, undo)` for the registered project name, both off unless its entry
    turns them on; a global `revert: false` vetoes every undo (pure)."""
    sett = settings(cfg)
    entry = sett["projects"].get(project) or {}
    repair = entry.get("repair", False)
    return repair, repair and entry.get("revert", False) and sett["revert"]


def enabled(cfg) -> bool:
    return settings(cfg)["enabled"]


def _dir(cfg, project) -> Path:
    return store.agentic_dir(cfg) / "projects" / E._safe(str(project))


def path(cfg, project) -> Path:
    return _dir(cfg, project) / FILE


@contextmanager
def locked(cfg, project):
    with E._locked(_dir(cfg, project) / f"{FILE}.lock"):
        yield


def _blank() -> dict:
    return {"schema": SCHEMA, "episode": 0, "open": False, "opened_at": None, "closed_at": None,
            "first_red_sha": None, "last_red_sha": None, "last_green_sha": None, "failing": [],
            "fingerprint": None, "runs": 0, "merges": [], "culprit": None, "localize": None,
            "fixes": [], "resume_credit": 0, "repair_once": False, "escalation": None,
            "escalation_repair_off": False, "logs": [], "history": []}


def _load(cfg, project) -> dict | None:
    try:
        rec = json.loads(path(cfg, project).read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, ValueError):
        return None             # an unreadable file is treated as "no episode"; a write repairs it
    return rec if isinstance(rec, dict) else None


def _save(cfg, project, rec: dict) -> None:
    p = path(cfg, project)
    p.parent.mkdir(parents=True, exist_ok=True)
    _atomic_write(p, json.dumps(rec, indent=2, ensure_ascii=False) + "\n")


def read(cfg, project) -> dict | None:
    """The project's episode state, None when no episode was ever opened."""
    rec = _load(cfg, project)
    if rec is None or not int(rec.get("episode") or 0):
        return None
    return {**_blank(), **rec}


def is_red(cfg, project) -> bool:
    rec = read(cfg, project)
    return bool(rec and rec.get("open"))


def _now(now) -> float:
    return dt.datetime.now().timestamp() if now is None else float(now)


def _iso(now) -> str:
    return store.now_iso(dt.datetime.fromtimestamp(_now(now)).astimezone())


def _ts(value) -> float | None:
    if not value:
        return None
    try:
        return dt.datetime.fromisoformat(str(value).replace("Z", "+00:00")).timestamp()
    except ValueError:
        return None


def fingerprint(failing) -> str:
    text = "\n".join(sorted({str(f) for f in failing or ()}))
    return "sha256:" + hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]


def _hist(rec: dict, what: str, now, by="queue") -> None:
    rec.setdefault("history", []).append({"at": _iso(now), "what": what, "by": by})
    del rec["history"][:-100]


def _event(cfg, type_, project, data) -> None:
    try:
        E.append(cfg, type_, project=project, by="queue", data=data)
    except (ValueError, OSError):
        pass


# ---- the due flag (sentinel.mark_due) -------------------------------------------------------

def due_reason(cfg, project) -> str | None:
    """Why the sentinel is due regardless of its reuse count (a fix merged, a legacy red to
    re-check), else None. Only while red_main is enabled."""
    if not enabled(cfg):
        return None
    rec = _load(cfg, project) or {}
    return rec.get("due_reason") or None


def set_due(cfg, project, reason: str, *, now=None) -> None:
    with locked(cfg, project):
        rec = _load(cfg, project) or _blank()
        rec["due_reason"] = str(reason)
        rec["due_at"] = _iso(now)
        _save(cfg, project, rec)


def _clear_due(rec: dict) -> None:
    rec.pop("due_reason", None)
    rec.pop("due_at", None)


def adopt_legacy(cfg, project, sentinel_state: dict | None, *, now=None) -> bool:
    """First tick after SPEC-0420 landed: a project whose sentinel is red (`force_full_close`)
    but that has no `red.json` yet gets its sentinel marked due, so the next run at the current
    base either opens episode 1 (withdrawing the legacy escalations as superseded) or is green
    (withdrawing them as resolved). Never opens a fix campaign for a failure that may already be
    fixed. True when it marked the sentinel due."""
    if not enabled(cfg) or path(cfg, project).exists():
        return False
    if not (sentinel_state or {}).get("force_full_close"):
        return False
    with locked(cfg, project):
        if path(cfg, project).exists():
            return False
        rec = _blank()
        rec["due_reason"] = "legacy red adopted (SPEC-0420): re-check the base"
        rec["due_at"] = _iso(now)
        _hist(rec, "legacy red adopted; sentinel marked due", now)
        _save(cfg, project, rec)
    return True


# ---- merges of an episode -------------------------------------------------------------------

def _is_ancestor(root, rev, tip) -> bool | None:
    if not root or not rev or not tip:
        return None
    if rev == tip:
        return True
    try:
        code = git.git(root, "merge-base", "--is-ancestor", str(rev), str(tip),
                       check=False).returncode
    except (git.GitError, ValueError, OSError):
        return None
    return {0: True, 1: False}.get(code)


def merges_between(cfg, project, root, sha, last_green_sha) -> list[dict]:
    """The merged campaigns of `project` (fix campaigns excluded) whose `close` event's
    `merged_sha` is `sha` or an ancestor of it and not an ancestor of `last_green_sha`, in base
    order (by the merged sha's commit depth; merges in one second tie on time). An unknown `last_green_sha` gives the
    `MERGES_UNKNOWN_GREEN` newest."""
    out = []
    for st in store.list_campaigns(cfg, include_terminal=True, project=project, state="MERGED"):
        if st.get("kind") in RED_KINDS:
            continue
        try:
            closes = [e for e in store.read_ledger(cfg, st["id"], types=["close"])
                      if e.get("merged_sha")]
        except (OSError, ValueError):
            continue
        if not closes:
            continue
        ev = closes[-1]
        merged = ev["merged_sha"]
        if _is_ancestor(root, merged, sha) is not True:
            continue
        if last_green_sha and _is_ancestor(root, merged, last_green_sha) is not False:
            continue
        out.append({"campaign": st["id"], "spec_id": st.get("spec_id"),
                    "kind": st.get("kind"), "target_sha": ev.get("target_sha"),
                    "merged_sha": merged, "ts": ev.get("ts")})
    depth = {}
    for m in out:                       # base order: the merged sha's depth on the base
        try:
            depth[m["merged_sha"]] = int(git.git(root, "rev-list", "--count", m["merged_sha"],
                                                 check=False).stdout.strip() or 0)
        except (git.GitError, ValueError, OSError):
            depth[m["merged_sha"]] = 0
    out.sort(key=lambda m: (depth.get(m["merged_sha"], 0), _ts(m["ts"]) or 0.0, m["campaign"]))
    if not last_green_sha:
        out = out[-MERGES_UNKNOWN_GREEN:]
    return [{k: v for k, v in m.items() if k != "ts"} for m in out]


# ---- sentinel hooks -------------------------------------------------------------------------

def legacy_escalations(cfg, project) -> list[dict]:
    """Open campaign-less escalations the pre-SPEC-0420 sentinel filed for `project`."""
    from . import escalations as ESC
    try:
        recs = ESC.list_all(cfg, "open")
    except (OSError, ValueError):
        return []
    return [r for r in recs if not r.get("campaign")
            and str(r.get("question") or "").startswith(f"{LEGACY_PREFIX}{project} ")]


def _withdraw_open(cfg, esc_id, reason) -> bool:
    """True once `esc_id` is not open any more (withdrawn now, answered or unknown); False when
    the write failed, so the caller tries again."""
    from . import escalations as ESC
    try:
        ESC.withdraw(cfg, esc_id, reason, "queue")
    except ValueError:
        return True
    except OSError:
        return False
    return True


def _withdraw(cfg, esc_id, reason) -> bool:
    from . import escalations as ESC
    try:
        ESC.withdraw(cfg, esc_id, reason, "queue")
        return True
    except (ValueError, OSError):
        return False


SENTINEL = "sentinel"
CADENCE_PREFIX = "cadence:"


def source_of(rec: dict | None) -> str:
    """SPEC-0493: what opened the episode (`sentinel` or `cadence:<job>`); an episode written
    before SPEC-0493 has no `source` and reads as `sentinel`."""
    return str((rec or {}).get("source") or SENTINEL)


def waits_on(cfg, project, source) -> bool:
    """SPEC-0633: a run of `source` is red-waited: red-main is enabled, the project's episode is
    open and this source opened it. An unreadable record gives False."""
    try:
        if not enabled(cfg):
            return False
        rec = read(cfg, project)
    except (OSError, ValueError):
        return False
    return bool(rec and rec.get("open")) and source_of(rec) == source


def cadence_job(source) -> str | None:
    """The job name of a `cadence:<job>` source, else None."""
    s = str(source or "")
    return (s[len(CADENCE_PREFIX):] or None) if s.startswith(CADENCE_PREFIX) else None


def source_label(source) -> str:
    job = cadence_job(source)
    return f"cadence job {job}" if job else "sentinel"


def _green_of(cfg, project, source, root=None):
    """The last green sha the source saw: the sentinel's `last_green_sha`, or the cadence job's
    `last_green_sha` (a cadence project may have no sentinel state; reading it would create one)."""
    job = cadence_job(source)
    try:
        if job:
            from . import cadence as CAD
            doc = CAD._read_doc(CAD.state_path(cfg, project)) or {}
            return ((doc.get("jobs") or {}).get(job) or {}).get("last_green_sha")
        from . import sentinel as SN
        return SN.read(cfg, project, root=root).get("last_green_sha")
    except (ValueError, OSError):
        return None


def _clear_pending(rec: dict) -> None:
    for k in ("pending_source", "pending_failing", "pending_sha", "pending_gates"):
        rec.pop(k, None)


def _journal_deferred(cfg, project, source, rec, sha) -> None:
    try:
        from .queue import journal
        journal(cfg, "cadence_deferred", project=project, source=source,
                episode=rec.get("episode"), episode_source=source_of(rec), sha=sha,
                pending_source=rec.get("pending_source"))
    except Exception:
        pass


def on_red(cfg, project, sha, failing, *, root=None, base=None, logs=(), now=None,
           source=SENTINEL, gates=()) -> dict:
    """A red run of `source` (`sentinel`, or `cadence:<job>`, SPEC-0493) at `sha`: open the
    project's episode, or update the open one of the same source. Appends a `red_main` event
    when the episode opens or its failing set changes. Never escalates; opening an episode
    withdraws the legacy "Sentinel red on <project>" escalations as superseded.

    A red of another source while an episode is open changes neither its source nor its failing
    ids: it journals `cadence_deferred` and is kept as the pending triple (`pending_source`,
    `pending_failing`, `pending_sha`; the first pending source wins, a repeat of it refreshes
    it), promoted by the episode's own green (`on_green`). SPEC-0770: `deferred_reds` holds
    every other red source, the third and later ones too.

    SPEC-0686: a red at a strict ancestor of the commit a close gate proved green for `source`
    (`gate_cleared`) is a late result of older code: history and a `red_stale` journal line.

    SPEC-0847: `gates` names the required gates (or the cadence job) that failed; `localize`
    re-runs them. `base` is the ref the run tested (`sentinel.check_ref`)."""
    source = str(source or SENTINEL)
    failing = [str(f) for f in failing or ()][:FAILING_MAX]
    gates = [str(g) for g in gates or ()]
    opened = changed = deferred = stale = False
    with locked(cfg, project):
        rec = {**_blank(), **(_load(cfg, project) or {})}
        cleared = (rec.get("gate_cleared") or {}).get(source)
        if cleared and sha != cleared and _is_ancestor(root, sha, cleared) is True:
            _hist(rec, f"{source} red at {str(sha)[:10]} ignored: older than {str(cleared)[:10]}, "
                       "which a close gate passed", now)
            _save(cfg, project, rec)
            stale = True
        elif rec.get("open") and source_of(rec) != source:
            ps = rec.get("pending_source")
            if not ps or ps == source:
                rec.update(pending_source=source, pending_failing=failing, pending_sha=sha,
                           pending_gates=gates)
            if "deferred_reds" in rec:      # an older record stays without it (it holds all)
                rec["deferred_reds"] = {**rec["deferred_reds"],
                                        source: {"sha": sha, "failing": failing,
                                                 "gates": gates}}
            _hist(rec, f"{source} red at {str(sha)[:10]} deferred behind {source_of(rec)}", now)
            _save(cfg, project, rec)
            deferred = True
        elif not rec.get("open"):
            keep = {} if source == SENTINEL else \
                {k: rec[k] for k in ("due_reason", "due_at") if rec.get(k)}
            if rec.get("gate_cleared"):
                keep["gate_cleared"] = rec["gate_cleared"]
            green = _green_of(cfg, project, source, root)
            prev = int(rec.get("episode") or 0)
            check = _unconfirmed(root, sha, _tip(root, base), rec)
            rec = {**_blank(), **keep, "episode": prev + 1, "open": True, "opened_at": _iso(now),
                   "source": source, "first_red_sha": sha, "last_red_sha": sha,
                   "last_green_sha": green, "failing": failing,
                   "failing_last": failing, "fingerprint": fingerprint(failing), "runs": 1,
                   "deferred_reds": {}, "gates": gates,
                   "merges": merges_between(cfg, project, root, sha, green),
                   "logs": [str(p) for p in logs], **check}
            _hist(rec, f"opened at {str(sha)[:10]} ({source})" + (
                f"; the base is at {check['check_sha'][:10]}, re-running there" if check else ""),
                now)
            opened = True
            _save(cfg, project, rec)
        else:
            # SPEC-0708: a run that began before the episode opened confirms nothing
            if not rec.get("check_sha") or _is_ancestor(root, rec["check_sha"], sha) is not False:
                _confirmed(rec)
            old = rec.get("fingerprint")
            union = list(dict.fromkeys(list(rec.get("failing") or []) + failing))[:FAILING_MAX]
            rec.update(last_red_sha=sha, runs=int(rec.get("runs") or 0) + 1, failing=union,
                       failing_last=failing, fingerprint=fingerprint(failing),
                       logs=[str(p) for p in logs],
                       gates=list(dict.fromkeys(list(rec.get("gates") or []) + gates)))
            known = {m["campaign"] for m in rec.get("merges") or []}
            for m in merges_between(cfg, project, root, sha, rec.get("last_green_sha")):
                if m["campaign"] not in known:
                    rec["merges"].append(m)
            # a fix that merged before this run and did not turn the base green failed
            for fx in rec.get("fixes") or []:
                if fx.get("outcome") == "merged" and fx.get("merged_sha") \
                        and _is_ancestor(root, fx["merged_sha"], sha) is True:
                    fx["outcome"] = "failed"
                    fx["why"] = f"merged, base still red at {str(sha)[:10]}"
                    _hist(rec, f"{fx['campaign']} merged but the base stayed red", now)
            # SPEC-0633: a merged fix that this run's sha lacks keeps the follow-up due
            if source == SENTINEL and not any(
                    fx.get("outcome") == "merged"
                    and _is_ancestor(root, fx.get("merged_sha"), sha) is False
                    for fx in rec.get("fixes") or []):
                _clear_due(rec)
            changed = rec["fingerprint"] != old
            _hist(rec, f"red again at {str(sha)[:10]}", now)
            _save(cfg, project, rec)
    if stale:
        try:
            from .queue import journal
            journal(cfg, "red_stale", project=project, source=source, sha=sha,
                    gate_cleared=cleared)
        except Exception:
            pass
        return rec
    if deferred:
        _journal_deferred(cfg, project, source, rec, sha)
        return rec
    if opened or changed:
        _event(cfg, "red_main", project, {
            "episode": rec["episode"], "sha": sha, "failing": failing[:20],
            "opened": opened, "source": source,
            "merges": [{"campaign": m["campaign"], "spec_id": m.get("spec_id")}
                       for m in rec.get("merges") or []]})
    if opened:
        for esc in legacy_escalations(cfg, project):
            _withdraw(cfg, esc["id"], f"superseded by red episode {rec['episode']} of {project} "
                                      "(SPEC-0420: the queue owns the fix)")
    return rec


def _unconfirmed(root, sha, tip, earlier: dict) -> dict:
    """SPEC-0708: the fields of an episode opened by a red at `sha` while the base is at `tip`.
    The failure may be gone there, so no fix opens until a run that contains `tip` confirms it
    (`check_sha`). Merges are held meanwhile, unless a red-base fix (of `earlier`, the episode
    before) merged after `sha`: then the red says nothing about the base (`fixed_since`)."""
    if not tip or tip == sha:
        return {}
    fixed = any(_is_ancestor(root, f["merged_sha"], sha) is False for f in _merged_fixes(earlier))
    return {"awaiting_refresh": True, "check_sha": tip, **({"fixed_since": True} if fixed else {})}


def _confirmed(rec: dict) -> None:
    for k in ("awaiting_refresh", "check_sha", "fixed_since"):
        rec.pop(k, None)


def _tip(root, base) -> str | None:
    if not root or not base:
        return None
    try:
        return git.rev_parse(root, base)
    except (git.GitError, ValueError, OSError):
        return None


def _promote(cfg, project, rec: dict, now, *, tip=None, root=None) -> dict:
    """The closed episode's pending triple becomes the next episode (SPEC-0493), opened the way
    `on_red` opens one but `awaiting_refresh`: no fix is opened from a sha the base may have
    left until a same-source run refreshes it. `tip` is the commit just seen green."""
    source = str(rec.get("pending_source"))
    failing = [str(f) for f in rec.get("pending_failing") or ()][:FAILING_MAX]
    sha = rec.get("pending_sha")
    keep = {k: rec[k] for k in ("due_reason", "due_at", "gate_cleared") if rec.get(k)}
    new = {**_blank(), **keep, "episode": int(rec.get("episode") or 0) + 1, "open": True,
           "opened_at": _iso(now), "source": source, "first_red_sha": sha, "last_red_sha": sha,
           "last_green_sha": _green_of(cfg, project, source), "failing": failing,
           "failing_last": failing, "fingerprint": fingerprint(failing), "runs": 1,
           "merges": [], "logs": [], "gates": list(rec.get("pending_gates") or []),
           "awaiting_refresh": True, "history": list(rec.get("history") or []),
           **_unconfirmed(root, sha, tip, rec)}
    if "deferred_reds" in rec:
        new["deferred_reds"] = {s: v for s, v in rec["deferred_reds"].items() if s != source}
    if source == SENTINEL:
        new["due_reason"] = "deferred sentinel red"
        new["due_at"] = _iso(now)
    _hist(new, f"opened at {str(sha)[:10]} ({source}, deferred red); awaiting a refreshing run",
          now)
    return new


def on_green(cfg, project, sha, *, now=None, source=SENTINEL, episode=None,
             evidence=None, root=None) -> dict | None:
    """A green run of `source` at `sha`. The episode's own source closes it (`red_main_cleared`),
    withdraws its escalation and (sentinel) every open legacy "Sentinel red on <project>"
    escalation; a pending red of another source becomes the next episode in the same write
    (SPEC-0493). A green of another source never closes the episode: the pending source's green
    clears the pending triple, any other writes nothing. The fix campaigns a close made moot are
    abandoned by the next tick (`sweep_moot`), which runs on the main thread.

    SPEC-0686: with `episode`, nothing happens unless that episode is still the open one.
    `evidence` (a close-gate run that stands for the source's green) is stored as `cleared_by`
    on the closed episode and sent on the event, and `gate_cleared` remembers the sha."""
    source = str(source or SENTINEL)
    closed = promoted = None
    with locked(cfg, project):
        rec = _load(cfg, project)
        if rec is not None:
            rec = {**_blank(), **rec}
            if episode is not None and not (rec.get("open") and rec.get("episode") == episode):
                return None
            if rec.get("open") and source_of(rec) != source:
                pending = rec.get("pending_source") == source
                if pending:
                    _clear_pending(rec)
                deferred = (rec.get("deferred_reds") or {}).pop(source, None) is not None
                if pending or deferred:
                    _hist(rec, f"{source} green at {str(sha)[:10]}: "
                               f"{'pending' if pending else 'deferred'} red dropped", now)
                    _save(cfg, project, rec)
                return None
            if not rec.get("open") and source != SENTINEL:
                return None
            if source == SENTINEL:
                _clear_due(rec)
            if rec.get("open"):
                rec.update(open=False, closed_at=_iso(now))
                _confirmed(rec)
                by = ""
                if evidence:
                    rec["cleared_by"] = evidence
                    rec["gate_cleared"] = {**(rec.get("gate_cleared") or {}), source: sha}
                    cleared = evidence.get("campaign")
                    by = (f" (close gate {evidence.get('gate')} #{evidence.get('gate_seq')} of "
                          f"{WN.campaign_ref(cfg, cleared, project=project) if cleared else cleared})")
                _hist(rec, f"closed: green at {str(sha)[:10]}{by}", now)
                closed = dict(rec)
                if rec.get("pending_source"):
                    promoted = _promote(cfg, project, rec, now, tip=sha, root=root)
                    rec = promoted
            _save(cfg, project, rec)
    reason = f"{source_label(source)} green at {str(sha)[:10]}"
    if closed is not None:
        if closed.get("escalation"):
            _withdraw(cfg, closed["escalation"], reason)
        opened = _ts(closed.get("opened_at")) or _now(now)
        _event(cfg, "red_main_cleared", project, {
            "episode": closed["episode"], "sha": sha, "source": source,
            "duration_s": max(0, int(_now(now) - opened)),
            "fixes": [{"campaign": f.get("campaign"), "kind": f.get("kind"),
                       "outcome": f.get("outcome")} for f in closed.get("fixes") or []],
            **({"evidence": evidence} if evidence else {})})
        for fx in closed.get("fixes") or []:
            if fx.get("kind") == "revert" and fx.get("outcome") == "merged":
                _mail_reverted(cfg, project, closed, fx)
    if promoted is not None:
        _event(cfg, "red_main", project, {
            "episode": promoted["episode"], "sha": promoted["first_red_sha"],
            "failing": list(promoted["failing"])[:20], "opened": True,
            "source": promoted["source"], "merges": []})
        job = cadence_job(promoted["source"])
        if job:
            _force(cfg, project, job)
    if source == SENTINEL:
        for esc in legacy_escalations(cfg, project):
            _withdraw(cfg, esc["id"], reason)
    return closed


def _force(cfg, project, job) -> None:
    """Set the cadence job's `forced` flag (best effort; a failure is journalled)."""
    try:
        from . import cadence as CAD
        CAD.force(cfg, project, job)
    except (OSError, ValueError) as e:
        try:
            from .queue import journal
            journal(cfg, "red_main_failed", project=project,
                    error=f"cadence.force({job}) failed: {e}"[:500])
        except Exception:
            pass


def _mail_reverted(cfg, project, rec, fx) -> None:
    from . import mailbox as M
    c = rec.get("culprit") or {}
    cid, fid = c.get("campaign"), fx.get("campaign")
    what = (WN.campaign_ref(cfg, cid, project=project, spec_id=c.get("spec_id")) if cid
            else c.get("spec_id") or "?")
    by = WN.campaign_ref(cfg, fid, project=project) if fid else fid
    try:
        M.send(cfg, to="conductor", frm="conductor", kind="info", campaign=fx.get("campaign"),
               text=f"{what} reverted by {by} (red episode {rec.get('episode')} "
                    f"of {project}, campaign {cid}); re-queue it")
    except (ValueError, OSError):
        pass


# ---- hold (close.prepare_close, close.finish_close) -----------------------------------------

def holding(cfg, project, state: dict, red: dict | None = None,
            project_cfg: dict | None = None) -> str | None:
    """Why the close of `state` is held, or None: no open episode, the hold is off, the campaign
    fixes the red base (`fixforward`, `revert`, a `--fixes-red` merge), a `--docs-only` merge, or
    a project that does not merge locally, or a red older than a merged fix that no run has
    confirmed yet (`fixed_since`). SPEC-0708: a commit on the base, a merged fix
    included, lifts nothing by itself; the episode ends on a green of its source (a run, or the
    fix's own close gate, SPEC-0686)."""
    sett = settings(cfg)
    if not sett["enabled"] or not sett["hold_merges"] or not project:
        return None
    if state.get("kind") in RED_KINDS or state.get("fixes_red"):
        return None
    if state.get("kind") == "merge" and (state.get("merge") or {}).get("docs_only"):
        return None
    if project_cfg is not None and ((project_cfg.get("merge") or {}).get("policy")
                                    or "merge") != "merge":
        return None
    red = red if red is not None else read(cfg, project)
    if not red or not red.get("open") or red.get("fixed_since"):
        return None
    try:
        return hold_text(project, hold_info(cfg, project, red))
    except Exception as e:      # SPEC-0770: an open episode holds, whatever its text does
        return (f"base of {project} is red (episode {red.get('episode')}); non-fix merges are "
                f"held ({e!r})")


def hold_info(cfg, project, red: dict | None = None) -> dict | None:
    """What holds the merges of `project` (SPEC-0708), None without an open episode: `{episode,
    label, since, checking, test, more, fix, fix_merged, nobody}`. `nobody`: `nobody_working`. `checking`: seen at an older commit, a
    run at the tip has to confirm it. `test` is the first failing id of the last red
    run and `more` the count of the others; `fix` is the fix awaited (a live one before a merged
    one that awaits its re-check), None when there is none."""
    red = red if red is not None else read(cfg, project)
    if not red or not red.get("open"):
        return None
    failing = red.get("failing_last") or red.get("failing") or []
    try:
        active = store.list_campaigns(cfg, project=project)
        live = fix_in_flight(red, active, project)
    except (KeyError, TypeError, ValueError, OSError):      # a cfg with no data dir
        active, live = (), None
    merged = _merged_fixes(red)
    fix = live or (merged[-1].get("campaign") if merged else None)
    if fix:
        try:
            fix = WN.campaign_ref(cfg, fix, project=project)
        except (KeyError, TypeError, ValueError, OSError):
            pass
    return {"episode": red.get("episode"), "label": source_label(source_of(red)),
            "since": red.get("opened_at"), "test": failing[0] if failing else None,
            "checking": bool(red.get("awaiting_refresh")),
            "more": max(0, len(failing) - 1), "fix": fix, "fix_merged": bool(merged) and not live,
            "nobody": nobody_working(cfg, project, red, active)}


def nobody_working(cfg, project, red: dict | None = None, active=None) -> bool:
    """SPEC-0856: the episode is open, repair is off and nothing is on it: no one-time repair
    asked for, no fix in flight (`fix_in_flight`, a `--fixes-red` merge included) and no merged
    fix (a handed-off pull request one included) awaiting its check."""
    if not enabled(cfg) or repair_for(cfg, project)[0]:
        return False
    red = red if red is not None else read(cfg, project)
    if not red or not red.get("open") or red.get("repair_once") \
            or any(f.get("outcome") == "merged" for f in red.get("fixes") or []):
        return False
    if active is None:
        active = store.list_campaigns(cfg, project=project)
    return fix_in_flight(red, active, project) is None


def hold_cause(info: dict) -> str:
    """`main is failing <test> (+N more); <the fix awaited>` (pure)."""
    more = f" (+{info['more']} more)" if info.get("more") else ""
    if info.get("fix_merged"):
        fix = f"fix {info['fix']} merged, awaiting a green {info['label']}"
    elif info.get("fix"):
        fix = f"awaiting fix {info['fix']}"
    elif info.get("checking"):
        fix = (f"seen before the base moved, {info['label']} re-runs at the tip"
               + ("; nobody is working on it" if info.get("nobody") else " before a fix opens"))
    else:
        fix = "nobody is working on it" if info.get("nobody") else "no fix in flight"
    return f"main is failing {info.get('test') or '(no test id recorded)'}{more}; {fix}"


def hold_text(project, info: dict) -> str:
    return (f"base of {project} is red (episode {info['episode']}, {info['label']}, since "
            f"{info['since']}): {hold_cause(info)}. Non-fix merges are held until a green "
            f"{info['label']}")


def base_moved(cfg, project, base_sha) -> bool:
    """SPEC-0708: the project's open episode was last seen red at another commit than `base_sha`,
    so its source has to look at the new tip (a fix may have landed outside the queue)."""
    rec = read(cfg, project)
    return bool(rec and rec.get("open") and base_sha and rec.get("last_red_sha")
                and rec["last_red_sha"] != base_sha)


# ---- the decision ---------------------------------------------------------------------------

def _state_of(cfg, cid) -> dict | None:
    try:
        return store.read_state(cfg, cid)
    except (ValueError, OSError):
        return None


def _parked_auto(st: dict) -> bool:
    return st.get("state") == "PARKED" and isinstance((st.get("park") or {}).get("auto"), dict)


def refresh(cfg, project, *, now=None) -> tuple[dict | None, list[str]]:
    """Main thread, open episode only: bring each unfinished fix's `outcome` up to date from its
    campaign (MERGED → merged, ABANDONED → failed, PARKED for a reason the queue does not resume
    itself → failed, returned so the tick abandons it). Returns (state, campaigns to abandon)."""
    to_abandon = []
    with locked(cfg, project):
        rec = _load(cfg, project)
        if rec is None or not rec.get("open"):
            return (({**_blank(), **rec}) if rec else None), []
        rec = {**_blank(), **rec}
        dirty = False
        for fx in rec.get("fixes") or []:
            if fx.get("outcome") is not None:
                continue
            st = _state_of(cfg, fx.get("campaign"))
            if st is None:
                fx["outcome"], fx["why"], dirty = "failed", "campaign missing", True
                continue
            s = st.get("state")
            if s == "MERGED":
                fx["outcome"] = "merged"
                fx["merged_sha"] = (st.get("close") or {}).get("merged_sha")
                dirty = True
            elif s == "ABANDONED":
                fx["outcome"], fx["why"], dirty = "failed", "abandoned", True
            elif s == "HANDED_OFF":
                fx["outcome"], fx["why"], dirty = "merged", "handed off (PR)", True
            elif s == "PARKED" and not _parked_auto(st):
                reason = (st.get("park") or {}).get("reason")
                fx["outcome"], fx["why"], dirty = "failed", f"parked {reason}", True
                if (st.get("park") or {}).get("reason") != "human_decision":
                    to_abandon.append(st["id"])
            if dirty and fx.get("outcome"):
                _hist(rec, f"{fx['campaign']} ({fx.get('kind')}): {fx['outcome']}"
                           + (f" ({fx.get('why')})" if fx.get("why") else ""), now)
        if dirty:
            _save(cfg, project, rec)
    return rec, to_abandon


def failed_fixforwards(rec: dict) -> int:
    n = sum(1 for f in rec.get("fixes") or []
            if f.get("kind") == "fixforward" and f.get("outcome") == "failed")
    return max(0, n - int(rec.get("resume_credit") or 0))


def fix_in_flight(rec: dict, active, project) -> str | None:
    """The id of a live fix campaign of the episode (not PARKED, not terminal), or a live
    `--fixes-red` merge of the project, else None."""
    ep = rec.get("episode")
    for st in active or ():
        if st.get("project") != project or st.get("state") in store.TERMINAL_STATES \
                or st.get("state") == "PARKED":
            continue
        if (st.get("kind") in RED_KINDS and st.get("red_episode") == ep) \
                or (st.get("kind") == "merge" and st.get("fixes_red")):
            return st["id"]
    return None


def _pending(rec: dict, active, project) -> str | None:
    """A fix that is neither live nor finished: merged and awaiting the sentinel, or parked by
    the queue with an automatic resume."""
    for fx in rec.get("fixes") or []:
        if fx.get("outcome") == "merged":
            return fx.get("campaign")
    return _parked_fix(rec, active, project)


def _parked_fix(rec: dict, active, project) -> str | None:
    ep = rec.get("episode")
    for st in active or ():
        if st.get("project") == project and st.get("kind") in RED_KINDS \
                and st.get("red_episode") == ep and _parked_auto(st):
            return st["id"]
    return None


def _handed_off(rec: dict) -> bool:
    """A fix is a pull request that awaits a merge (no `merged_sha`: no run can mark it failed)."""
    return any(f.get("outcome") == "merged" and not f.get("merged_sha")
               for f in rec.get("fixes") or [])


def _usage_holds(cfg) -> bool:
    from . import persona_gate as PG
    try:                                            # a cfg with no data dir has no pause file
        return PG.usage_until(cfg) is not None
    except (KeyError, TypeError, OSError):
        return False


def step(cfg, project, *, now=None, active=(), red=None, project_cfg=None) -> tuple[str, str]:
    """The tick's decision for the project's open episode: (`none` | `open_fixforward` |
    `localize` | `open_revert` | `escalate`, reason). Pure over `red` and `active`."""
    sett = settings(cfg)
    rec = red if red is not None else read(cfg, project)
    if not sett["enabled"] or not rec or not rec.get("open"):
        return "none", "no open episode"
    live = fix_in_flight(rec, active, project)
    if live:
        return "none", f"fix in flight: {live}"
    repair, undo = repair_for(cfg, project)
    escalated = bool(rec.get("escalation"))
    age = _now(now) - (_ts(rec.get("opened_at")) or _now(now))
    pending = _pending(rec, active, project)
    # a request overtaken by a pull request never starts, so it silences nothing
    asked = not repair and bool(rec.get("repair_once")) and not _handed_off(rec)
    overdue = not escalated and not asked and age > sett["escalate_after_s"]
    if pending and not repair:          # SPEC-0856: a fix that can still fail files nothing yet
        waiting = next((f.get("campaign") for f in _merged_fixes(rec)), None) \
            or _parked_fix(rec, active, project)
        if waiting:
            return "none", f"{waiting} awaits the next {source_label(source_of(rec))} run"
    if pending:
        if overdue:
            return "escalate", (f"red for {int(age)} s with no fix in flight ({pending} "
                                "awaits the sentinel)")
        return "none", f"{pending} awaits the next {source_label(source_of(rec))} run"
    if rec.get("awaiting_refresh"):     # SPEC-0493: a promoted (deferred) red; SPEC-0708: or late
        if overdue:
            return "escalate", f"red for {int(age)} s and no run at the tip has confirmed it"
        return "none", f"awaiting a refreshing {source_label(source_of(rec))} run"
    if not repair and not rec.get("repair_once"):   # SPEC-0856: report only
        if escalated:
            return "none", f"escalated ({rec['escalation']}); waiting for the answer"
        return "escalate", "automatic repair is off"
    if _usage_holds(cfg):                           # SPEC-0468: don't burn a fix on a quota wall
        return "none", "usage exhausted; fix-forward waits"
    if not repair:
        return "open_fixforward", "one-time repair"
    failed = failed_fixforwards(rec)
    if failed < sett["fixforward_attempts"]:
        return "open_fixforward", f"attempt {failed + 1} of {sett['fixforward_attempts']}"
    if cadence_job(source_of(rec)):                 # SPEC-0493: no localize / revert
        if escalated:
            return "none", f"escalated ({rec['escalation']}); waiting for the answer"
        return "escalate", (f"automatic fixing exhausted: {failed} fix-forward attempts failed "
                            f"({source_label(source_of(rec))}; no revert for a cadence red)")
    policy = ((project_cfg or {}).get("merge") or {}).get("policy") or "merge"
    reverts = [f for f in rec.get("fixes") or [] if f.get("kind") == "revert"]
    loc = rec.get("localize") or {}
    if undo and policy == "merge" and not reverts:
        if rec.get("culprit"):
            return "open_revert", f"revert {rec['culprit'].get('campaign')}"
        if not loc.get("done"):
            return "localize", f"{failed} fix-forward attempts failed"
    if escalated:
        return "none", f"escalated ({rec['escalation']}); waiting for the answer"
    if reverts:
        why = f"the revert {reverts[-1].get('campaign')} {reverts[-1].get('outcome')}"
    elif undo and policy == "merge":
        why = f"no culprit merge localized ({loc.get('why') or '?'})"
    else:
        why = "fix-forward exhausted; revert is off for this project"
    return "escalate", f"automatic fixing exhausted: {why}"


# ---- fix campaigns --------------------------------------------------------------------------

def brief(cfg, rec: dict, *, root=None, project=None) -> str:
    """The fix-forward brief: failing ids, sentinel gate-log tails, the merges since the last
    green (spec id, diffstat), the culprit, and the rules."""
    sett = settings(cfg)
    ids = list(rec.get("failing") or [])
    job = cadence_job(source_of(rec))
    span = (f"red episode {rec.get('episode')}, first red at "
            f"{str(rec.get('first_red_sha') or '?')[:10]}, last red at "
            f"{str(rec.get('last_red_sha') or '?')[:10]}")
    if job:                                         # SPEC-0493: one heavy job, not the suite
        lines = [f"The base branch of {project or '?'} is RED (cadence job {job}).",
                 f"The cadence job {job} fails on the base ({span}).",
                 "", f"Failing tests of {job} ({len(ids)}):"]
    else:
        lines = [f"The base branch of {project or '?'} is RED ({span}). The full test suite "
                 "fails on the base.", "", f"Failing tests ({len(ids)}):"]
    lines += [f"- {i}" for i in ids[:BRIEF_IDS_MAX]]
    if len(ids) > BRIEF_IDS_MAX:
        lines.append(f"- … and {len(ids) - BRIEF_IDS_MAX} more")
    merges = rec.get("merges") or []
    lines += ["", f"Merges since the last green {source_label(source_of(rec))} ({len(merges)}):"]
    for m in merges:
        stat = ""
        if root and m.get("target_sha") and m.get("merged_sha"):
            try:
                stat = git.git(root, "diff", "--stat", f"{m['target_sha']}..{m['merged_sha']}",
                               check=False).stdout.strip()
            except (git.GitError, OSError):
                stat = ""
        ref = (WN.campaign_ref(cfg, m["campaign"], project=project, spec_id=m.get("spec_id"))
               if m.get("campaign") else m.get("spec_id") or m.get("kind") or "-")
        lines.append(f"- {ref}: "
                     f"{str(m.get('target_sha') or '?')[:10]}..{str(m.get('merged_sha'))[:10]}")
        lines += [f"    {s}" for s in stat.splitlines()[-15:]]
    if not merges:
        lines.append("- none recorded (the failure may come from a direct commit on the base)")
    if rec.get("culprit"):
        c = rec["culprit"]
        ref = (WN.campaign_ref(cfg, c["campaign"], project=project, spec_id=c.get("spec_id"))
               if c.get("campaign") else c.get("spec_id") or "-")
        lines += ["", f"Localized culprit: {ref}"]
    n = sett["brief_log_lines"]
    for p in rec.get("logs") or []:
        try:
            tail = Path(p).read_text(encoding="utf-8", errors="replace").splitlines()[-n:]
        except OSError:
            continue
        if n and tail:
            lines += ["", f"{'Cadence' if job else 'Sentinel'} gate log {Path(p).name} "
                          f"(last {len(tail)} lines):", "```"]
            lines += tail + ["```"]
    lines += ["", "Rules:",
              "- Make every failing test above pass on the base. Run them by id while you work.",
              "- Never delete, skip, xfail or importorskip a test; never add collect_ignore; never "
              "weaken a guard test or what it scans. The close refuses such a diff.",
              "- Prefer fixing the newly merged code, or the newly merged test that violates a "
              "guard, over changing older code.",
              "- Change nothing unrelated. There is no spec: do not edit docs/specs/ or the ledger."]
    return "\n".join(lines)


def _new_state(cfg, project, kind, rec, *, now=None) -> dict:
    from . import project as P
    from .profiles import profile_sha256, resolve_profile
    pcfg = P.project_config(cfg, project)
    root = Path(pcfg["_root"])
    base = (pcfg.get("merge") or {}).get("base") or pcfg.get("base") or "main"
    prof = resolve_profile(cfg, None, project_root=root)
    prefix = "FIX" if kind == "fixforward" else "REVERT"
    cid = store.new_campaign_id(cfg, f"{prefix}-{E._safe(str(project))}")
    n = sum(1 for f in rec.get("fixes") or [] if f.get("kind") == kind) + 1
    return {
        "schema": "nw.campaign.v1", "id": cid, "kind": kind, "spec_id": None,
        "project": project, "profile": prof["name"], "state": "QUEUED", "prev_state": None,
        "created_at": store.now_iso(), "priority": 1, "priority_set": None, "force": False, "backlog": None,
        "full_suite": True, "red_episode": rec["episode"], "red_attempt": n,
        "profile_sha256": profile_sha256(prof),
        "repo": {"root": str(root), "base": base, "base_sha_at_open": None,
                 "branch": f"nw/{cid}", "worktree": str(P.worktree_root(pcfg, root, project) / cid),
                 "head": None},
        "spec": None,
        "counters": {"loops": 0, "runs": 0, "gate_runs": 0, "gate_retries": 0,
                     "timeout_regates": 0, "triage_retries": 0, "blocked_streak": 0,
                     "close_attempts": 0, "parks": 0},
        "cost": {"total_usd": 0.0, "cap_usd": prof.get("campaign_cap_usd"), "by_persona": {}},
        "last_gate": None, "last_verdict": None, "pending_brief": None, "park": None,
        "close": None,
    }


def _open(cfg, project, kind, *, now=None, extra=None) -> dict:
    """Create a fix campaign of `kind` in QUEUED and record it in the episode's `fixes`."""
    with locked(cfg, project):
        rec = {**_blank(), **(_load(cfg, project) or {})}
        if not rec.get("open"):
            raise ValueError(f"{project} has no open red episode")
        st = _new_state(cfg, project, kind, rec, now=now)
        st.update(extra(rec, st) if extra else {})
        store.create_campaign(cfg, st, by="queue")
        entry = {"campaign": st["id"], "kind": kind, "opened_at": _iso(now), "outcome": None}
        stale = None
        if kind == "fixforward" and rec.get("repair_once"):     # SPEC-0856
            rec["repair_once"] = False
            if not repair_for(cfg, project)[0]:
                entry["once"] = True
                # one filed while `resume_fix` ran would hide this attempt's failure
                stale = rec.get("escalation")
                rec.update(escalation=None, escalation_repair_off=False)
        rec.setdefault("fixes", []).append(entry)
        _hist(rec, f"opened {kind} {st['id']}", now)
        _save(cfg, project, rec)
    if stale:
        _withdraw(cfg, stale, f"one-time repair of {project} started")
    _event(cfg, "red_main_fix_opened", project, {"campaign": st["id"], "kind": kind,
                                                 "attempt": st["red_attempt"],
                                                 "episode": rec["episode"]})
    return st


def open_fixforward(cfg, project, *, now=None) -> dict:
    def extra(rec, st):
        text = brief(cfg, rec, root=st["repo"]["root"], project=project)
        job = cadence_job(source_of(rec))
        return {**({"cadence_job": job} if job else {}), "red_brief": text,
                "pending_brief": {"source": "red_main", "fix_brief": text,
                                  "must_fix": list(rec.get("failing") or [])[:BRIEF_IDS_MAX],
                                  "human_notes": []}}
    return _open(cfg, project, "fixforward", now=now, extra=extra)


def open_revert(cfg, project, *, now=None) -> dict:
    def extra(rec, st):
        c = rec.get("culprit") or {}
        if not c.get("target_sha") or not c.get("merged_sha"):
            raise ValueError("no culprit merge with a commit range to revert")
        return {"revert": {"campaign": c.get("campaign"), "spec_id": c.get("spec_id"),
                           "target_sha": c["target_sha"], "merged_sha": c["merged_sha"]}}
    return _open(cfg, project, "revert", now=now, extra=extra)


def _close_evidence(cfg, project, rec, cid, merged_sha, gate_run,
                    project_cfg) -> tuple[dict | None, str | None]:
    """SPEC-0686: `(evidence, None)` when the close gate run that merged fix campaign `cid` ran
    the episode's cadence job command, green, on the commit that is now the base, else
    `(None, decline reason)`."""
    job = cadence_job(source_of(rec))
    if not job:
        return None, "not_cadence"
    try:
        from . import project as P
        from . import sentinel as SN
        pcfg = project_cfg or P.project_config(cfg, project)
        spec = next((j for j in pcfg.get("cadence") or []
                     if isinstance(j, dict) and j.get("name") == job), None)
        if spec is None:
            return None, "no_job"
        if gate_run is None or gate_run.interrupted:
            return None, "no_gate_run"
        if not merged_sha or gate_run.head != merged_sha:
            return None, "other_commit"
        root = pcfg.get("_root") or str(P.project_root(cfg, project))
        if git.rev_parse(root, SN._base(pcfg)) != merged_sha:
            return None, "base_moved"
        nested = {g.get("name") for g in pcfg.get("gates") or [] if (g.get("cwd") or ".") != "."}
        found = [r for r in gate_run.results if r.cmd == spec.get("cmd")
                 and r.name not in nested and r.name not in gate_run.reused]
        if not found:
            return None, "no_matching_gate"
        hit = next((r for r in found if r.ok and not r.timed_out and not r.interrupted), None)
        if hit is None:
            return None, "gate_not_green"
        return {"kind": "close_gate", "campaign": cid, "gate_seq": gate_run.seq, "gate": hit.name,
                "cmd": hit.cmd, "sha": merged_sha, "worker": gate_run.worker, "log": hit.log,
                "duration_s": hit.duration_s}, None
    except Exception:           # never into the tick: the job is simply re-run
        return None, "error"


def record_merge(cfg, state: dict, merged_sha, *, gate_run=None, project_cfg=None,
                 now=None) -> dict | bool:
    """A campaign merged: a fix of the open episode (`fixforward`, `revert`, `--fixes-red` merge)
    gets `outcome: merged` (a `--fixes-red` merge is appended to `fixes` as `kind: merge`).
    SPEC-0686: when `gate_run` (the close's) proves the episode's cadence job green at
    `merged_sha`, the episode closes here; otherwise the job is forced, or the sentinel marked
    due, so the green confirmation runs on the next idle tick. False when it was no fix, else
    `{closed, recheck_reason}`."""
    project = state.get("project")
    if not project or not enabled(cfg):
        return False
    if state.get("kind") not in RED_KINDS and not state.get("fixes_red"):
        return False
    with locked(cfg, project):
        rec = _load(cfg, project)
        if rec is None or not rec.get("open"):
            return False
        rec = {**_blank(), **rec}
        hit = next((f for f in rec["fixes"] if f.get("campaign") == state["id"]), None)
        if hit is None:
            hit = {"campaign": state["id"], "kind": "merge" if state.get("kind") == "merge"
                   else state.get("kind"), "opened_at": _iso(now), "outcome": None}
            rec["fixes"].append(hit)
        hit.update(outcome="merged", merged_sha=merged_sha)
        job = cadence_job(source_of(rec))
        evidence, reason = _close_evidence(cfg, project, rec, state["id"], merged_sha, gate_run,
                                           project_cfg)
        if evidence:
            _hist(rec, f"{state['id']} merged {str(merged_sha)[:10]}; its close gate passed "
                       f"cadence job {job}", now)
        elif job:                                   # SPEC-0493: the job is the confirmation
            _hist(rec, f"{state['id']} merged {str(merged_sha)[:10]}; cadence job {job} forced",
                  now)
        else:
            rec["due_reason"] = f"fix merged ({state['id']})"
            rec["due_at"] = _iso(now)
            _hist(rec, f"{state['id']} merged {str(merged_sha)[:10]}; sentinel due", now)
        _save(cfg, project, rec)
    closed = False
    if evidence:
        try:
            from . import cadence as CAD
            CAD.record_green(cfg, project, job, merged_sha, now=now)
            closed = on_green(cfg, project, merged_sha, now=now, source=source_of(rec),
                              episode=rec["episode"], evidence=evidence,
                              root=(project_cfg or {}).get("_root")
                              or state.get("repo", {}).get("root")) is not None
        except Exception as e:
            try:
                from .queue import journal
                journal(cfg, "red_main_failed", project=project, campaign=state["id"],
                        error=f"close from the close gate failed: {e}"[:500])
            except Exception:
                pass
        if not closed:
            reason = "error"
    if job and not closed:
        _force(cfg, project, job)
    return {"closed": closed, "recheck_reason": reason}


# ---- "fix merged, re-checking" (SPEC-0686) --------------------------------------------------

def _merged_fixes(rec: dict) -> list[dict]:
    """The fixes that are in the base (a handed-off PR fix has no `merged_sha`)."""
    return [f for f in rec.get("fixes") or []
            if f.get("outcome") == "merged" and f.get("merged_sha")]


def recheck(rec: dict | None) -> dict | None:
    """`{job, sha, started_at}` while a merged fix of the open episode waits for its re-check and
    no other fix is unfinished, else None. `sha` and `started_at` are None until a run that
    contains the fix has started (pure)."""
    if not rec or not rec.get("open") or not _merged_fixes(rec) \
            or any(f.get("outcome") is None for f in rec.get("fixes") or []):
        return None
    run = rec.get("recheck") or {}
    return {"job": cadence_job(source_of(rec)) or SENTINEL, "sha": run.get("sha"),
            "started_at": run.get("started_at")}


def recheck_started(cfg, project, source, sha, started_at, *, root) -> None:
    """A run of `source` started at `sha`: record it on the open episode of that source when
    `sha` contains a merged fix. Best effort."""
    try:
        if not enabled(cfg) or not path(cfg, project).exists():
            return
        with locked(cfg, project):
            rec = _load(cfg, project)
            if rec is None or not rec.get("open") or source_of(rec) != source:
                return
            if any(_is_ancestor(root, f["merged_sha"], sha) is True for f in _merged_fixes(rec)):
                rec["recheck"] = {"sha": sha, "started_at": started_at}
                _save(cfg, project, rec)
    except Exception:
        pass


def recheck_ended(cfg, project, source, *, checked=True) -> None:
    """The run of `source` is over, by whatever route: drop its start time. SPEC-0708: a check
    that ended without a verdict stops excusing its red (`fixed_since`), so merges are held until
    the retry; `checked` False is a run that began before that red was on record. Best effort."""
    try:
        if not path(cfg, project).exists():
            return
        with locked(cfg, project):
            rec = _load(cfg, project)
            if rec is not None and source_of(rec) == source \
                    and ("recheck" in rec or (checked and "fixed_since" in rec)):
                rec.pop("recheck", None)
                if checked:
                    rec.pop("fixed_since", None)
                _save(cfg, project, rec)
    except Exception:
        pass


@contextmanager
def ending_recheck(cfg, project, source):
    """`recheck_ended` however the run inside ends, except detached: that run is still going."""
    from . import remote_gates as RG
    rec = _load(cfg, project) or {}
    checked = "fixed_since" in rec and source_of(rec) == source
    try:
        yield
    except RG.Detached:
        raise
    except BaseException:
        recheck_ended(cfg, project, source, checked=checked)
        raise
    else:
        recheck_ended(cfg, project, source, checked=checked)


def set_localized(cfg, project, result: dict, *, now=None) -> dict | None:
    with locked(cfg, project):
        rec = _load(cfg, project)
        if rec is None or not rec.get("open"):
            return None
        rec = {**_blank(), **rec}
        rec["localize"] = {"done": True, "at": _iso(now), "why": result.get("why"),
                           "probes": result.get("probes")}
        rec["culprit"] = result.get("culprit")
        c = rec["culprit"]
        _hist(rec, f"localized: {c.get('campaign') if c else 'no culprit'} "
                   f"({result.get('why')})", now)
        _save(cfg, project, rec)
        return rec


def set_escalation(cfg, project, esc_id, *, repair_off=False, now=None) -> None:
    with locked(cfg, project):
        rec = {**_blank(), **(_load(cfg, project) or {})}
        rec["escalation"] = esc_id
        rec["escalation_repair_off"] = bool(repair_off)
        _hist(rec, f"escalated {esc_id}", now)
        _save(cfg, project, rec)


def sync_escalation(cfg, project, *, now=None) -> dict | None:
    """SPEC-0856: an escalation filed under the other `repair` setting does not stay: withdraw it
    if it is still open and clear it, so `step` can file the right one. With repair on, a one-time
    request not used yet is dropped. Returns the episode state."""
    repair = repair_for(cfg, project)[0]
    rec = read(cfg, project)
    if not rec or not rec.get("open"):
        return rec
    esc = rec.get("escalation")
    stale = bool(esc) and bool(rec.get("escalation_repair_off")) == repair
    if stale and not _withdraw_open(
            cfg, esc, f"automatic repair of {project} is {'on' if repair else 'off'}"):
        return rec
    if not stale and not (repair and rec.get("repair_once")):
        return rec
    with locked(cfg, project):
        rec = {**_blank(), **(_load(cfg, project) or {})}
        if stale and rec.get("escalation") == esc:
            rec.update(escalation=None, escalation_repair_off=False)
            _hist(rec, f"{esc} dropped: repair is {'on' if repair else 'off'}", now)
        if repair:
            rec["repair_once"] = False
        _save(cfg, project, rec)
    return rec


def escalation_plan(cfg, project, rec: dict, why: str) -> dict:
    """`escalations.plan_escalate` for the episode: kind `red_main`, topic `recovery` when
    supported (SPEC-0425), recommendation 1. With repair off (SPEC-0856) the text says so and
    `why` is not used; the topic is `scope` with no recommendation, so only the human answers."""
    import inspect
    from . import escalations as ESC
    repair = repair_for(cfg, project)[0]
    c = rec.get("culprit") or {}
    merges = rec.get("merges") or []

    def ref(cid, **kw):
        return WN.campaign_ref(cfg, cid, project=project, **kw) if cid else cid

    head = (f"Red base on {project} (episode {rec.get('episode')}, since "
            f"{rec.get('opened_at')}): ")
    held = "Non-fix merges are held until it is green."
    failing = f"failing: {', '.join((rec.get('failing') or [])[:20]) or '?'}"
    fixes = [f"fix {ref(f.get('campaign'))} ({f.get('kind')}): {f.get('outcome') or 'open'}"
             + (f" - {f['why']}" if f.get("why") else "") for f in rec.get("fixes") or []]
    resume = f"nw queue sentinel resume-fix --project {project} --yes"
    accept = f"accept red for now: nw queue sentinel clear --project {project}"
    if repair:
        target = c.get("campaign") or (merges[-1]["campaign"] if merges else "the newest suspect")
        question = f"{head}{why}. {held}"
        facts = [failing,
                 f"culprit: {ref(c.get('campaign'), spec_id=c.get('spec_id')) or 'not localized'}",
                 *fixes]
        options = (f"open another fix-forward attempt (resume the episode: {resume})",
                   f"revert {target} by hand-resolved revert", accept)
        topic, recommend = "recovery", 1
    else:
        handed = _handed_off(rec)
        once = next((f for f in reversed(rec.get("fixes") or [])
                     if f.get("once") and f.get("outcome") == "failed"), None)
        question = (head + "automatic repair is off for this project"
                    + (", and the fix's pull request awaits a merge." if handed
                       else ", so nobody is working on it.")
                    + (f" The one-time repair {ref(once['campaign'])} failed." if once else "")
                    + f" {held}")
        facts = [failing, *fixes, "setting that turns repair on: "
                 f"agentic.red_main.projects.{project}.repair"]
        suspect = ref(merges[-1]["campaign"]) if merges else "none recorded"
        options = (*(() if handed else (f"repair it once: {resume}",)),
                   "I will fix or revert it by hand (nw queue merge <name> --fixes-red); newest "
                   f"suspect merge: {suspect}", accept)
        topic, recommend = "scope", None
    kw = {}
    if "topic" in inspect.signature(ESC.plan_escalate).parameters:
        kw["topic"] = topic
    plan = ESC.plan_escalate(cfg, None, question=question, facts=facts, recommend=recommend,
                             frm="conductor", kind="red_main", options=options, **kw)
    plan["project"] = project
    return plan


def escalate(cfg, project, why, *, now=None) -> dict | None:
    """File the episode's single escalation (best effort); None when it already has one."""
    from . import escalations as ESC
    rec = read(cfg, project)
    if not rec or not rec.get("open") or rec.get("escalation"):
        return None
    out = ESC.apply_escalate(cfg, escalation_plan(cfg, project, rec, why))
    set_escalation(cfg, project, out["id"], repair_off=not repair_for(cfg, project)[0], now=now)
    return out


def resume_refusal(cfg, project) -> str | None:
    """Why no one-time repair can be asked for (SPEC-0856), else None: repair is off and a fix's
    pull request awaits a merge, so no repair would ever start."""
    rec = read(cfg, project)
    if repair_for(cfg, project)[0] or not rec or not rec.get("open") or not _handed_off(rec):
        return None
    return f"{project}: a fix's pull request awaits a merge; no repair can start before that"


def resume_fix(cfg, project, *, by="conductor", now=None) -> dict:
    """Escalation choice 1. With repair on, one more fix-forward attempt (the failed count drops
    by one). With repair off (SPEC-0856), one repair: withdraws the escalation, sets
    `repair_once` and clears `escalation` so that a failed attempt is reported again. ValueError,
    with nothing changed, when a fix's pull request awaits a merge (no repair could start) or
    the escalation cannot be withdrawn."""
    repair = repair_for(cfg, project)[0]
    esc = None
    refusal = resume_refusal(cfg, project)
    if refusal:
        raise ValueError(refusal)
    if not repair:
        rec = read(cfg, project)
        if rec and rec.get("open"):
            esc = rec.get("escalation")
            if esc and not _withdraw_open(cfg, esc,
                                          f"one-time repair of {project} requested by {by}"):
                raise ValueError(f"{project}: {esc} could not be withdrawn; run it again")
    with locked(cfg, project):
        rec = _load(cfg, project)
        if rec is None or not rec.get("open"):
            raise ValueError(f"{project} has no open red episode")
        rec = {**_blank(), **rec}
        if repair:
            rec["resume_credit"] = int(rec.get("resume_credit") or 0) + 1
            _hist(rec, "resume-fix: one more fix-forward attempt", now, by=by)
        else:
            rec["repair_once"] = True
            if rec.get("escalation") == esc:
                rec.update(escalation=None, escalation_repair_off=False)
            _hist(rec, "resume-fix: one repair, automatic repair is off", now, by=by)
        _save(cfg, project, rec)
    return rec


def clear(cfg, project, *, by="human", now=None) -> dict | None:
    """`nw queue sentinel clear`: close an open episode (held merges are released)."""
    with locked(cfg, project):
        rec = _load(cfg, project)
        if rec is None or not rec.get("open"):
            return None
        rec = {**_blank(), **rec}
        _clear_due(rec)
        rec.update(open=False, closed_at=_iso(now))
        _hist(rec, "cleared", now, by=by)
        _save(cfg, project, rec)
    if rec.get("escalation"):
        _withdraw(cfg, rec["escalation"], f"red episode cleared by {by}")
    _event(cfg, "red_main_cleared", project, {"episode": rec["episode"], "cleared_by": by,
                                              "fixes": [{"campaign": f.get("campaign"),
                                                         "kind": f.get("kind"),
                                                         "outcome": f.get("outcome")}
                                                        for f in rec.get("fixes") or []]})
    return rec


def moot_campaigns(cfg, project) -> list[dict]:
    """Fix campaigns of `project` whose episode is no longer open and that have not reached
    CLOSING (a CLOSING fix finishes: its merge is gated and harmless)."""
    rec = _load(cfg, project) or {}
    live_ep = rec.get("episode") if rec.get("open") else None
    return [st for st in store.list_campaigns(cfg, project=project)
            if st.get("kind") in RED_KINDS and st.get("red_episode") != live_ep
            and st.get("state") in MOOT_STATES]


def mark_moot(cfg, project, cid, *, now=None) -> None:
    with locked(cfg, project):
        rec = _load(cfg, project)
        if rec is None:
            return
        for fx in rec.get("fixes") or []:
            if fx.get("campaign") == cid and fx.get("outcome") is None:
                fx["outcome"] = "moot"
                _hist(rec, f"{cid} moot", now)
        _save(cfg, project, rec)


def status(cfg, project, *, now=None) -> dict:
    """`nw queue sentinel status` (`nw.queue.red.v1`)."""
    rec = read(cfg, project)
    repair, undo = repair_for(cfg, project)
    out = {"schema": STATUS_SCHEMA, "project": project, "enabled": enabled(cfg),
           "repair": repair, "revert": undo,
           "due_reason": due_reason(cfg, project), "episode": rec, "recheck": recheck(rec)}
    if rec:
        start = _ts(rec.get("opened_at"))
        end = _ts(rec.get("closed_at")) if not rec.get("open") else _now(now)
        out["age_s"] = int(end - start) if start and end else None
        out["failed_fixforwards"] = failed_fixforwards(rec)
    return out


# ---- localize -------------------------------------------------------------------------------

def _test_ids(failing) -> list[str]:
    return [f for f in failing or () if "::" in str(f) or str(f).endswith(".py")]


def _probe(wt: Path, ids, cmd: str, timeout_s: float) -> bool:
    """True when every id passes at the checked-out tree (an id whose file does not exist there
    cannot fail). RuntimeError when pytest errors out (exit code not 0 or 1)."""
    present = [i for i in ids if (wt / str(i).split("::", 1)[0]).is_file()]
    if not present:
        return True
    r = subprocess.run(f"{cmd} " + " ".join(_quote(i) for i in present), shell=True,
                       cwd=str(wt), capture_output=True, text=True, timeout=timeout_s)
    if r.returncode in (0, 1):
        return r.returncode == 0
    tail = "\n".join(((r.stdout or "") + (r.stderr or "")).splitlines()[-10:])
    raise RuntimeError(f"probe exited {r.returncode}: {tail}")


def _quote(s) -> str:
    import shlex
    return shlex.quote(str(s))


def bisect(merges: list, fails) -> tuple[dict | None, str, int]:
    """Pure over `fails(sha) -> bool` (cached): the first merge whose `merged_sha` fails while
    its `target_sha` passes. Returns (culprit, why, probes)."""
    cache: dict = {}

    def f(sha):
        if sha not in cache:
            cache[sha] = fails(sha)
        return cache[sha]

    n = len(merges)
    if n == 0:
        return None, "no merges in the episode's range", 0
    if n == 1:
        return merges[0], "the only merge since the last green", 0
    lo, hi = 0, n - 1
    while lo < hi:
        mid = (lo + hi) // 2
        if f(merges[mid]["merged_sha"]):
            hi = mid
        else:
            lo = mid + 1
    cand = merges[lo]
    if not f(cand["merged_sha"]):
        return None, "no merge of the episode fails the ids (a direct commit?)", len(cache)
    if cand.get("target_sha") and f(cand["target_sha"]):
        return None, (f"{cand['campaign']}'s base already fails the ids "
                      "(the failure predates the episode's merges)"), len(cache)
    return cand, f"first failing merge of {n} ({len(cache)} probes)", len(cache)


def _gate_probes(cfg, project, rec, pcfg) -> list | None:
    """SPEC-0847: the configs of the gates the gate probe runs, None for the pytest probe (failing
    test ids and every recorded gate reports pytest results; an episode without `gates` too).
    RuntimeError when there is nothing to run, or a gate is no longer configured."""
    from . import project as P
    names, ids = list(rec.get("gates") or []), _test_ids(rec.get("failing"))
    job = cadence_job(source_of(rec))
    if job:
        known = {j.get("name"): P.cadence_gate(j) for j in pcfg.get("cadence") or []
                 if isinstance(j, dict) and j.get("name") == job}
    else:
        known = {g.get("name"): g for g in P.gates_for(pcfg, "close")}
    if ids and all(((known.get(n) or {}).get("results") or {}).get("format") == "pytest"
                   for n in names):
        return None
    if not names:
        raise RuntimeError("no failing gate to probe")
    missing = [n for n in names if n not in known]
    if missing:
        raise RuntimeError(f"probe failed: gate {', '.join(missing)} is not configured")
    return [known[n] for n in names]


def _run_probe(cfg, project, root, wt, pcfg, gates, state, hold, seq, stop) -> bool:
    """True when every gate of `gates` passes in the prepared worktree `wt`, run like a sentinel
    run (`hold.pool`'s worker, else here). RuntimeError when the probe cannot run."""
    from . import gates as G
    from . import local_memory as LM
    from . import sentinel as SN
    base = SN._base(pcfg)
    logs = wt.parent / f"{wt.name}.logs" / "probe"
    if hold.pool is not None:
        from . import remote_gates as RG
        try:
            run = RG.run_detached(hold.pool, {**pcfg, "gates": gates}, state, cfg, seq, logs,
                                  stop=stop, durable=None)
        except RG.RemoteFailure as f:
            raise RuntimeError(f"remote probe on {hold.pool} failed ({f.stage}): {f.error}")
        if run is None or run.interrupted:
            raise InterruptedError
        results = list(run.results)
    else:
        tmp = wt.parent / f"{wt.name}.tmp"
        shutil.rmtree(tmp, ignore_errors=True)
        tmp.mkdir(parents=True, exist_ok=True)
        env = SN.gate_env(cfg, project, wt, base, tmp,
                          {"id": state["id"], "project": project, "repo": state["repo"]})
        G.cap_local_sizing(cfg, env, gates)
        ph = {"spec_id": None, "campaign": state["id"], "worktree": str(wt), "base": base}
        results = []
        for gate in gates:
            rel = f"{seq:03d}-{gate['name']}.log"
            results.append(G.run_gate_with_retries(
                LM.limited(gate, cfg), wt, env, logs / rel, ph, log_rel=rel, stop=stop, cut=stop))
        shutil.rmtree(tmp, ignore_errors=True)
    if any(r.interrupted for r in results):
        raise InterruptedError
    if not results:
        raise RuntimeError("the probe produced no gate result")
    return all(r.ok for r in results)


def localize(cfg, project, *, root=None, project_cfg=None, stop=None) -> dict:
    """Bisect the episode's merges in the sentinel worktree under the sentinel run lock and a
    gate slot, running only the failing ids (`agentic.red_main.probe_cmd`, the pytest probe, a
    local slot) or, SPEC-0847, the failed gates themselves (`_gate_probes`), placed like a
    sentinel run. Returns `{culprit, why, probes}`; `{retry: True}` when a sentinel run holds the
    lock or a stop came."""
    from . import gate_slots
    from . import project as P
    from . import sentinel as SN
    rec = read(cfg, project)
    if not rec or not rec.get("open"):
        return {"culprit": None, "why": "no open episode", "probes": 0, "retry": True}
    merges = [m for m in rec.get("merges") or [] if m.get("merged_sha")]
    ids = _test_ids(rec.get("failing"))
    if len(merges) <= 1:
        c, why, n = bisect(merges, lambda sha: True)
        return {"culprit": c, "why": why, "probes": n}
    sett = settings(cfg)
    pcfg = project_cfg or P.project_config(cfg, project)
    root = root or pcfg.get("_root") or str(P.project_root(cfg, project))
    wt = SN.worktree_path(cfg, project)
    try:
        probes = _gate_probes(cfg, project, rec, pcfg)
    except RuntimeError as e:
        return {"culprit": None, "why": str(e), "probes": 0}
    owner = f"redmain-{E._safe(str(project))}"
    try:
        with SN.run_lock(cfg, project):
            placed, kw = (None, None, None), {}
            if probes is not None:
                from . import gates as G
                probe_logs = wt.parent / f"{wt.name}.logs" / "probe"
                seq = G.next_gate_seq_in(probe_logs)
                placed = SN._placement(cfg, project, {**pcfg, "gates": probes}, wt, seq)
                skip, update_wait = SN._wait_args(cfg, placed[0])
                kw = {"pools": placed[0], "repool": placed[1], "skip": skip,
                      "update_wait": update_wait,
                      "priority": 1 if waits_on(cfg, project, source_of(rec)) else None}
                state = {**placed[2], "id": owner}
                if waits_on(cfg, project, source_of(rec)):
                    state["job_class"] = "campaign"
            with gate_slots.acquire(cfg, owner, stop=stop, **kw) as hold:
                if hold.interrupted:
                    return {"culprit": None, "why": "interrupted", "probes": 0, "retry": True}

                def fails(sha):
                    SN._prepare_worktree(root, wt, sha, pcfg)
                    if probes is None:
                        return not _probe(wt, ids, sett["probe_cmd"], sett["probe_timeout_s"])
                    return not _run_probe(cfg, project, root, wt, pcfg, probes, state, hold,
                                          G.next_gate_seq_in(probe_logs), stop)

                try:
                    c, why, n = bisect(merges, fails)
                except InterruptedError:
                    return {"culprit": None, "why": "interrupted", "probes": 0, "retry": True}
                except (RuntimeError, subprocess.TimeoutExpired, git.GitError, OSError) as e:
                    return {"culprit": None, "why": f"probe failed: {e}"[:500], "probes": 0}
    except SN.Busy as e:
        return {"culprit": None, "why": str(e), "probes": 0, "retry": True}
    return {"culprit": c, "why": why, "probes": n}
