"""SPEC-0885: keep the open ideas sorted and clean. A rule pass without an agent marks, flags and
closes ideas when a project's base moves; the agent check is that of SPEC-0829 (`suggest`), which
asks here what else to check or sort (`idea_sort`, SPEC-0896) and reports every stored check back.
Everything nw does on an idea is recorded on it by this module. State: `<data_dir>/idea_care.json`."""

from __future__ import annotations

import contextlib
import datetime as dt
import hashlib
import json
import math
import os
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

from .. import explore as EX
from .. import idea_origin as IO
from .. import org as ORG
from .. import org_write as OW
from .. import postmerge as PM
from .. import spec_scope as SS
from .. import specmeta as SM
from .. import specs as SP
from ..rules import INTERNAL_PROJECT
from . import followups as FU
from . import gitops as git
from . import metered as M
from . import store
from . import suggest_check as C

SCHEMA = "nw.idea_care.v1"
LIST_SCHEMA = "nw.idea_care.list.v1"
STORE = "idea_care.json"
LOCK = "idea_care.lock"
DEFAULTS = {"enabled": True, "auto_close": True, "daily_checks": 20,
            "daily_sorts": 10}
EVERY_S = 60

BY_NW = "nw, not a person:"
BY_WORD = "nw, at a person's word:"
CHECK_CLASSES = (IO.POSTMERGE_CHECK, IO.CHECK_FAILED)
_TICK_RE = re.compile(r"^\s*- \[([ Xx-])\] ")
_ENTRY_RE = re.compile(r"(?m)^(?=\*{3,} )")
_CLOSED_BY_RE = re.compile(r"^Closed by nw on \d{4}-\d{2}-\d{2}: ")
_ENTRY_DATE_RE = re.compile(r"\*{3,} \[(\d{4}-\d{2}-\d{2})")
_CORRECTION_RE = re.compile(
    re.escape(BY_NW) + r" the flag of (\d{4}-\d{2}-\d{2}) was wrong\.")

_specs_by_blob: dict = {}            # blob id -> (spec id, status, source_idea, created) | None
_last_pass: dict = {}
_tick_errors: dict = {}


class StoreError(ValueError):
    pass


# ---- settings and store -----------------------------------------------------------------------

def settings_for(cfg) -> tuple[dict, list[str]]:
    """`(settings, problems)` of `agentic.idea_care`. An invalid value turns both passes off."""
    agentic = (cfg or {}).get("agentic")
    raw = agentic.get("idea_care") if isinstance(agentic, dict) else None
    name = "agentic.idea_care"
    out, problems = dict(DEFAULTS), []
    if raw is None:
        return out, problems
    if not isinstance(raw, dict):
        problems.append(f"{name}: {raw!r} is not a mapping; idea care is off")
    else:
        def flag(v):
            return isinstance(v, bool)

        def count(v):
            return isinstance(v, int) and not isinstance(v, bool) and v >= 0

        for key, what, ok in (("enabled", "true or false", flag),
                              ("auto_close", "true or false", flag),
                              ("daily_checks", "a whole number of 0 or more", count),
                              ("daily_sorts", "a whole number of 0 or more", count)):
            if key not in raw:
                continue
            if ok(raw[key]):
                out[key] = raw[key]
            else:
                problems.append(f"{name}.{key}: {raw[key]!r} is not {what}; idea care is off")
    if problems:
        out["enabled"] = False
    return out, problems


def _empty() -> dict:
    return {"schema": SCHEMA, "bases": {}, "marks": {}, "flags": {}, "offers": {},
            "day": {"date": "", "checks": 0, "sorts": 0}, "ideas": "",
            "proposals": {}, "sorted": {}}


def store_path(cfg) -> Path:
    return Path(cfg["data_dir"]) / STORE


def load(cfg) -> dict:
    """The store, an empty one when there is no file; StoreError when it cannot be parsed."""
    path = store_path(cfg)
    try:
        doc = json.loads(path.read_text(encoding="utf-8"))
        if not (isinstance(doc, dict) and doc.get("schema") == SCHEMA and all(
                isinstance(doc.get(k), dict)
                for k in ("bases", "marks", "flags", "offers", "day"))):
            raise ValueError(f"not an {SCHEMA} store")
        for key in ("proposals", "sorted"):     # SPEC-0896: an older store has neither
            if not isinstance(doc.setdefault(key, {}), dict):
                raise ValueError(f"not an {SCHEMA} store")
    except FileNotFoundError:
        return _empty()
    except (OSError, ValueError, RecursionError) as e:
        raise StoreError(f"idea care store unreadable: {path}: {e}") from None
    return doc


@contextlib.contextmanager
def _edit(cfg):
    """The store, read and written back under its lock. Never held around an org write."""
    with M.flock(cfg, LOCK):
        doc = load(cfg)
        yield doc
        store._atomic_write(store_path(cfg),
                            json.dumps(doc, indent=2, ensure_ascii=False) + "\n")


def _journal(cfg, kind: str, **fields) -> None:
    from . import queue as Q
    Q.journal(cfg, kind, **fields)


def _failed(cfg, error: Exception) -> None:
    _journal(cfg, "idea_care_failed", error=f"{type(error).__name__}: {error}")


# ---- ideas ------------------------------------------------------------------------------------

def _today() -> str:
    return dt.date.today().isoformat()


def _iid(task) -> str:
    return (task.properties.get("ID") or "").strip() or task.id


def _active(cfg) -> set:
    return set(EX._idea_vocabulary(cfg)[0])


def _unclosed(cfg) -> set:
    """The states a change can close an idea from: the active ones, and `EXPORTED`, which still
    waits for its target repository."""
    return _active(cfg) | {"EXPORTED"}


def closes(cfg, state: str) -> bool:
    return state not in _unclosed(cfg)


def _all_ideas(cfg) -> list:
    """Read past the queue's `read_once` memo: what is written here is read back here."""
    return ORG.filter_tasks(ORG.load_tasks(cfg), is_idea=True)


def _open_ideas(cfg) -> list:
    """The open ideas, less those whose `:ID:` another open idea also carries: marks, flags,
    offers and checks are kept by id, so such ideas are left alone."""
    active = _active(cfg)
    found = [t for t in _all_ideas(cfg) if t.state in active]
    held = Counter(map(_iid, found))
    return [t for t in found if held[_iid(t)] == 1]


def _find_open(cfg, iid: str):
    """The open idea `iid`, freshly read, also when a closed idea carries the same id."""
    ORG.invalidate_tasks_cache()
    return next((t for t in _open_ideas(cfg) if _iid(t) == iid), None)


def _find(cfg, iid: str, pin=None):
    """The idea `iid`, freshly read; `pin` = `(file, heading)` picks among duplicate ids. None
    when it is gone or cannot be told apart."""
    ORG.invalidate_tasks_cache()
    hits = [t for t in _all_ideas(cfg) if _iid(t) == iid]
    if len(hits) > 1 and pin is not None:
        hits = [t for t in hits if (t.file, t.heading) == pin] or [
            t for t in hits if t.heading == pin[1]]
    return hits[0] if len(hits) == 1 else None


def is_kept(cfg, task) -> bool:
    """§3: nw never closes a kept idea. An open idea that carries `:NW_CLOSED:` was reopened by
    another route."""
    return bool(task.properties.get("NW_KEEP")) or (
        bool(task.properties.get("NW_CLOSED")) and task.state in _unclosed(cfg))


def may_close(cfg, iid: str, pin=None, *, rule: str) -> bool:
    """False (and journaled) when a writer of §3 must leave `iid` open because it is kept."""
    task = _find(cfg, iid, pin)
    if task is None or closes(cfg, task.state) or not is_kept(cfg, task):
        return True
    _journal(cfg, "idea_care_kept", idea=iid, rule=rule)
    return False


def _text_hash(task, summary: str) -> str:
    return hashlib.sha256(f"{task.heading}\n{summary}".encode("utf-8", "replace")).hexdigest()


# ---- the record on the idea (§3) --------------------------------------------------------------

def _clean(text) -> str:
    return " ".join(str(text or "").split()).replace("|", "/")


def _head(cfg, project: str) -> str | None:
    try:
        return C.base_for(cfg, project).sha[:8]
    except Exception:                           # noqa: BLE001 — no repository: written `none`
        return None


def _entry(action: str, *, by: str, reason: str, evidence, project: str, sha, person=False,
           trailer=None) -> str:
    """`trailer`: the two lines of `who`, for what nw did at a person's word."""
    lines = [f"{BY_WORD if person or trailer else BY_NW} {action}.",
             f"By: {by}",
             f"Reason: {_clean(reason) or 'none'}",
             f"Evidence: {'; '.join(evidence) or 'none'}",
             f"Checked against: {f'{project} {sha}' if sha else 'none'}"]
    if person:
        lines += ["Decided by: a person", "Carried out by: nw"]
    if trailer:
        lines.append(trailer)
    return "\n".join(lines)


def record(cfg, iid: str, action: str, *, by: str, reason: str = "", evidence=(), sha=None,
           closed_from=None, checked=None, person=False, pin=None, care=True, log=True,
           trailer=None) -> None:
    """Write one automatic change or check on the idea: the Log entry and the fields of §3.
    `closed_from` (the previous state) marks a close; `checked` (the class) a check; `care=False`
    keeps `:NW_CARE:`; `log=False` when the close already wrote the entry."""
    with OW.org_write_lock(cfg):
        task = _find(cfg, iid, pin)
        if task is None:
            raise ValueError(f"{iid}: no single idea with this id; nothing recorded")
        pin = (task.file, task.heading)
        project = SS.idea_project(task)
        sha = (sha or _head(cfg, project) if project else sha) or None
        sha = sha[:8] if sha else None
        evidence = [_clean(e) for e in evidence if _clean(e)]
        if not closes(cfg, task.state) and task.properties.get("NW_CLOSED") \
                and not task.properties.get("NW_KEEP"):
            OW.set_property(cfg, task, "NW_KEEP", "yes", touch=False)
        if log:
            EX.append_log(cfg, iid, _entry(action, by=by, reason=reason, evidence=evidence,
                                           project=project, sha=sha, person=person, trailer=trailer),
                          incubate=False, touch=False, task=_find(cfg, iid, pin))
        date, joined = _today(), "; ".join(evidence) or "none"
        fields = {}
        if care:
            fields["NW_CARE"] = f"nw | {action} | {date} | {by} | {sha or 'none'} | {joined}"
        if closed_from:
            fields["NW_CLOSED"] = f"{date} | {by} | {sha or 'none'} | {closed_from} | {joined}"
        if checked:
            fields["NW_CHECKED"] = f"{date} {checked} {sha or 'none'}"
        for name, value in fields.items():
            OW.set_property(cfg, _find(cfg, iid, pin), name, value, touch=False)


def close(cfg, iid: str, outcome: str, *, by: str, action: str, why: str, reason: str = "",
          evidence=(), sha=None, person=False, checked=None, folded_into=None,
          trailer=None) -> None:
    """A close by nw: one Log entry, `CLOSE_REASON`, `:NW_CARE:` and `:NW_CLOSED:`."""
    with OW.org_write_lock(cfg):
        task = _find(cfg, iid)
        if task is None:
            raise ValueError(f"{iid}: no single idea with this id; not closed")
        project = SS.idea_project(task)
        sha = (sha or (_head(cfg, project) if project else None) or "")[:8] or None
        evidence = [_clean(e) for e in evidence if _clean(e)]
        note = _entry(action, by=by, reason=reason or why, evidence=evidence, project=project,
                      sha=sha, person=person, trailer=trailer)
        EX.close_idea(cfg, iid, outcome, reason=f"Closed by nw on {_today()}: {why}",
                      folded_into=folded_into, note=note)
        previous = "IDEA" if closes(cfg, task.state) else task.state      # a retried close
        record(cfg, iid, action, by=by, evidence=evidence, sha=sha, closed_from=previous,
               checked=checked, pin=(task.file, task.heading), log=False)


def close_reason_body(reason: str) -> str:
    """`reason` without the `Closed by nw on <date>:` head."""
    return _CLOSED_BY_RE.sub("", reason or "")


def snapshot(task) -> dict:
    props = task.properties
    return {"spec": (props.get("SPEC") or "").strip(), "state": task.state,
            "handed": (props.get("HANDED_OFF") or "").strip()}


def record_change(cfg, iid: str, before: dict, *, rule: str, reason: str, evidence=(),
                  pin=None) -> None:
    """Record what a writer of §3 changed on an idea since `before` (a `snapshot`). Never
    raises: the change is made already."""
    try:
        with OW.org_write_lock(cfg):
            task = _find(cfg, iid, pin)
            if task is None:
                return
            pin, now = (task.file, task.heading), snapshot(task)
            acts = []
            if now["spec"] != before["spec"]:
                acts.append((f"linked to {now['spec'] or 'none'}", None))
            if now["state"] != before["state"]:
                if closes(cfg, now["state"]) and not closes(cfg, before["state"]):
                    acts.append((f"closed as {now['state']}", before["state"]))
                else:
                    acts.append((f"state set to {now['state']}", None))
            if now["handed"] != before["handed"] and (now["handed"] or not acts):
                acts.append(("flagged handed off" if now["handed"]
                             else "flagged no longer handed off", None))
            for action, closed_from in acts:
                if closed_from:
                    OW.set_property(cfg, _find(cfg, iid, pin), "CLOSE_REASON",
                                    f"Closed by nw on {_today()}: {_clean(reason)}")
                record(cfg, iid, action, by=f"rule {rule}", reason=reason, evidence=evidence,
                       closed_from=closed_from, pin=pin)
    except Exception as e:                      # noqa: BLE001 — never cost the writer
        _failed(cfg, e)


# ---- what holds a close back ------------------------------------------------------------------

def _blocked(cfg, iid: str, task) -> str | None:
    """§6.4: why the idea cannot be closed now, or None."""
    from . import escalations as ESC
    if _find(cfg, iid) is None:                 # a close goes by id
        return "another idea carries this id"
    spec = (task.properties.get("SPEC") or "").strip()
    if store.list_campaigns(cfg, idea_id=iid) or (
            spec and store.list_campaigns(cfg, spec_id=spec)):
        return "live campaign"
    if EX.open_question_count(cfg, task) or any(
            r.get("idea_id") == iid or (spec and r.get("spec_id") == spec)
            for r in ESC.list_all(cfg, status="open")):
        return "open question"
    return None


def _files_naming(base: C.Base, term: str) -> list[str]:
    """The text of each spec file on the base that holds `term`."""
    found = git.git(base.root, "grep", "-l", "-F", "-e", term, base.sha, "--", "docs/specs",
                    check=False).stdout.splitlines()
    return [git.git(base.root, "show", ref).stdout for ref in found if ref.endswith(".md")]


def _named_remainder(cfg, iid: str, base: C.Base) -> bool:
    """§6.5: an open split remainder line names the idea."""
    from . import suggest as S
    bodies = [(s["status"], s["body"]) for s in S.spec_index(cfg).values()]
    for text in _files_naming(base, iid):
        try:
            fm, body = SM.split_frontmatter(text)
        except Exception:                       # noqa: BLE001 — a broken spec names nothing
            continue
        bodies.append((str((fm or {}).get("status") or ""), body))
    return any(entry["kind"] in ("idea", "deferred") and entry["ref"] == iid
               for status, body in bodies if status not in ("superseded", "rejected")
               for entry in SM.parse_remainders(body)[0])


def _proof_holds(base: C.Base, code: list) -> bool:
    """§6.3: there is at least one quoted line and every one is on the base."""
    for entry in code:
        path, line, text = entry["path"], entry["line"], entry["text"].strip()
        if path not in base.tree or path.startswith("docs/") or len(text) < 10 or line < 1:
            return False
        try:
            lines = git.git(base.root, "show", f"{base.sha}:{path}").stdout.split("\n")
        except (git.GitError, UnicodeError):
            return False
        if line > len(lines) or text not in lines[line - 1]:
            return False
    return bool(code)


# ---- the rule pass (§4) -----------------------------------------------------------------------

def _base_specs(base: C.Base) -> dict:
    """`{spec id: (status, source_idea, created)}` of the spec files on the base."""
    paths = {p: blob for p, blob in base.tree.items()
             if p.startswith("docs/specs/") and p.count("/") == 2 and p.endswith(".md")}
    need = sorted({b for b in paths.values() if b not in _specs_by_blob})
    if need:
        out = git.git(base.root, "cat-file", "--batch",
                      input="".join(f"{b}\n" for b in need).encode(), binary=True).stdout
        pos = 0
        for blob in need:
            end = out.index(b"\n", pos)
            size = int(out[pos:end].split()[2])
            text = out[end + 1:end + 1 + size].decode("utf-8", "replace")
            pos = end + size + 2
            try:
                fm, _body = SM.split_frontmatter(text)
                _specs_by_blob[blob] = (str(fm["id"]), str(fm.get("status") or ""),
                                        SM.link_value(fm, "source_idea"), fm.get("created"))
            except Exception:                   # noqa: BLE001 — not a spec file
                _specs_by_blob[blob] = None
    found = (_specs_by_blob[b] for b in paths.values())
    return {f[0]: (f[1], f[2], f[3]) for f in found if f}


def _people_log(log: str) -> str:
    """The Log entries nw did not write."""
    def by_nw(entry):
        lines = entry.strip().splitlines()
        return len(lines) > 1 and lines[1].strip().startswith((BY_NW, BY_WORD))
    return "\n".join(e for e in _ENTRY_RE.split(log or "") if not by_nw(e))


def _mark_terms(cfg, base: C.Base, old: str, specs: dict) -> list:
    """The `(pattern, token)` of everything that marks an idea after the base moved from `old`."""
    before = _base_specs(C.Base(base.project, base.root, old))
    new = {sid: idea for sid, (status, idea, _created) in specs.items()
           if status == "done" and (before.get(sid) or ("",))[0] != "done"}
    if not new:
        return []
    changed = git.git(base.root, "diff", "--name-only", "--no-renames", "-z", old, base.sha)
    names = Counter(p.rsplit("/", 1)[-1] for p in base.tree)
    ids, paths = [*new, *(i for i in new.values() if i)], []
    for path in filter(None, changed.stdout.split("\0")):
        if path.startswith("docs/"):
            continue
        name = path.rsplit("/", 1)[-1]
        paths.append(path)
        if name != path and names[name] == 1:
            paths.append(name)

    def whole(token, flags=0):
        return re.compile(rf"(?<![\w/.-])(?:\./)?{re.escape(token)}(?![\w/-]|\.\w)", flags), token

    return [whole(t, re.IGNORECASE) for t in ids] + [whole(p) for p in paths]


def _mark(cfg, iid: str, task, causes: list, sha: str) -> None:
    """One record when the mark is new; a later cause is kept in the store only."""
    standing = load(cfg)["marks"].get(iid)
    if standing is None:
        record(cfg, iid, "marked for a new check", by="rule mark", sha=sha, evidence=causes,
               pin=(task.file, task.heading),
               reason=f"newly done work touches what this idea names: {', '.join(causes)}")
    with _edit(cfg) as doc:
        stamp = dt.datetime.now().astimezone().isoformat(timespec="seconds")
        mark = doc["marks"].setdefault(iid, {"at": stamp, "causes": []})
        new = [c for c in causes if c not in mark["causes"]]
        if new:
            mark["causes"] += new
            mark["last"] = stamp


def _when(text: str) -> dt.datetime:
    return dt.datetime.fromisoformat(text).astimezone()


def _newer(mark: dict, at: str) -> bool:
    """Whether `mark` got its newest cause after `at`, when a check was made."""
    return _when(mark.get("last") or mark["at"]) > _when(at)


def _settled(cfg, base: C.Base, iid: str, task) -> tuple | None:
    """`(rule, outcome, reason, evidence)` when what a generated idea tracks is settled."""
    from . import auto_decisions as AD
    origin = IO.parse(task.properties.get(IO.PROPERTY))
    if origin is None:
        return None
    if origin.cls in CHECK_CLASSES:
        if origin.cls == IO.POSTMERGE_CHECK:        # `settle_postmerge` closes what it handles
            try:
                st = store.read_state(cfg, origin.ref)
            except (ValueError, OSError):
                st = None
            if st and st.get("state") == "MERGED" and any(
                    r.get("idea_id") == iid and AD._unsettled(r)
                    for r in st.get("deferrals") or []):
                return None
        lines = []
        for text in _files_naming(base, origin.ref):
            try:
                _fm, body = SM.split_frontmatter(text)
            except Exception:                   # noqa: BLE001 — a broken spec settles nothing
                continue
            lines += [e for e in PM.entries(body)
                      if (e["campaign"], e["key"]) == (origin.ref, origin.key)]
        if lines and all(e["state"] == "passed" for e in lines):
            return ("postmerge-settled", "researched",
                    f"the post-merge check {origin.key} of {origin.ref} passed",
                    [f"{origin.ref} {origin.key} passed {lines[0]['date']}"])
        return None
    if origin.cls == IO.REVIEW_LEFTOVER:
        lines = EX.idea_summary_text(cfg, task).splitlines()
        ticks = [m.group(1) for m in map(_TICK_RE.match, lines) if m]
        if ticks and all(t in "Xx" for t in ticks) and not any(
                FU._OVERFLOW_RE.match(line.strip()) for line in lines):
            return ("leftovers-settled", "drop", "every review finding it lists is ticked",
                    [f"{len(ticks)} findings ticked"])
    return None


def _close_generated(cfg, settings: dict, base: C.Base, iid: str, task) -> None:
    found = _settled(cfg, base, iid, task)
    if found is None or is_kept(cfg, task):
        return
    rule, outcome, reason, evidence = found
    if settings["auto_close"] and _blocked(cfg, iid, task) is None:
        close(cfg, iid, outcome, by=f"rule {rule}", action=f"closed as settled ({rule})",
              why=reason, evidence=evidence, sha=base.sha)
        return
    text = _text_hash(task, EX.idea_summary_text(cfg, task))
    with _edit(cfg) as doc:
        doc["offers"][iid] = {"verdict": rule, "evidence": reason, "text": text}


def _carriers(cfg) -> dict:
    """`{idea id: [every idea with that number, in any state]}`, freshly read."""
    ORG.invalidate_tasks_cache()
    out: dict = defaultdict(list)
    for task in _all_ideas(cfg):
        out[_iid(task)].append(task)
    return out


def _written_from(task, carriers: dict, sid: str, created, project: str) -> bool:
    """SPEC-0895: whether the spec was written from this very idea, not only from its number."""
    source = SP.source_of(carriers.get(_iid(task), []), sid, {"created": created}, project)
    return source is not None and (source.file, source.heading) == (task.file, task.heading)


def _flags(ideas: dict, specs: dict, carriers: dict, project: str) -> dict:
    """`{idea id: {kind: reference}}` of the open ideas of one project."""
    out: dict = defaultdict(dict)
    titles: dict = defaultdict(list)
    for iid, task in ideas.items():
        titles[" ".join(task.heading.lower().split())].append(iid)
    for ids in titles.values():
        for iid in ids if len(ids) > 1 else ():
            out[iid]["duplicate"] = ", ".join(sorted(i for i in ids if i != iid))
    for iid, task in ideas.items():
        linked = (task.properties.get("SPEC") or "").strip()
        mine = sorted(sid for sid, (_status, idea, created) in specs.items()
                      if idea == iid and _written_from(task, carriers, sid, created, project))
        if (specs.get(linked) or ("",))[0] == "done":
            out[iid]["spec-done"] = linked
        elif mine and all(specs[sid][0] == "done" for sid in mine):
            out[iid]["spec-done"] = ", ".join(mine)
    return out


def _attempt(cfg, step, *args) -> bool:
    """One idea's part of a pass. A failure is journaled and costs no other idea."""
    try:
        step(*args)
        return True
    except Exception as e:                      # noqa: BLE001
        _failed(cfg, e)
        return False


def _flag_one(cfg, iid: str, task, kinds: dict, known: dict, sha: str, first: bool) -> None:
    for kind, ref in kinds.items():
        if known.get(kind) == ref:
            continue
        reason = (f"same title as {ref}" if kind == "duplicate"
                  else f"the spec work it asks for is done: {ref}")
        record(cfg, iid, f"flagged {kind}", by="rule flags", sha=sha, evidence=[ref],
               reason=reason, pin=(task.file, task.heading))
        if kind == "spec-done" and not first \
                and IO.class_of(task.properties.get(IO.PROPERTY)) not in CHECK_CLASSES:
            _mark(cfg, iid, task, [ref], sha)


def _flag(cfg, ideas: dict, specs: dict, carriers: dict, project: str, sha: str,
          first: bool) -> bool:
    found = _flags(ideas, specs, carriers, project)
    known = load(cfg)["flags"]
    failed = {iid for iid, kinds in found.items()
              if not _attempt(cfg, _flag_one, cfg, iid, ideas[iid], kinds, known.get(iid) or {},
                              sha, first)}
    with _edit(cfg) as doc:
        for iid in ideas:
            doc["flags"].pop(iid, None)
        doc["flags"].update({i: kinds for i, kinds in found.items() if i not in failed})
    return not failed


def _wrong_flags(task, log: str, specs: dict) -> dict:
    """`{date of the flag: (spec ids, [(spec id, its day)])}` of the `spec-done` entries in `log`
    that the dates prove wrong and no later entry corrects (SPEC-0895)."""
    linked = (task.properties.get("SPEC") or "").strip()
    born = SP._idea_created(task)
    wrong: dict = {}
    for entry in _ENTRY_RE.split(log or ""):
        lines = [line.strip() for line in entry.strip().splitlines()]
        if len(lines) < 2:
            continue
        if fixed := _CORRECTION_RE.fullmatch(lines[1]):
            wrong.pop(fixed.group(1), None)
            continue
        stamp = _ENTRY_DATE_RE.match(lines[0])
        if lines[1] != f"{BY_NW} flagged spec-done." or not stamp or born is None:
            continue
        evidence = next((line[len("Evidence:"):] for line in lines
                         if line.startswith("Evidence:")), "")
        ids = [i for i in (part.strip() for part in re.split("[;,]", evidence)) if i]
        named = [(sid, SP._as_date(specs[sid][2])) for sid in ids
                 if sid in specs and specs[sid][1] == _iid(task)]
        if linked not in ids and named \
                and all(day is not None and born.date() > day for _sid, day in named):
            wrong[stamp.group(1)] = (ids, named)
    return wrong


def _retract_one(cfg, base: C.Base, task, specs: dict) -> None:
    log = EX.read_idea_enrichment(cfg, task)["log"]
    for date, (ids, named) in _wrong_flags(task, log, specs).items():
        written = "; ".join(f"{sid} was written {day}" for sid, day in named)
        record(cfg, _iid(task), f"the flag of {date} was wrong", by="rule flags", sha=base.sha,
               evidence=ids, pin=(task.file, task.heading),
               reason=f"{written}, before this idea existed: the number belonged to another idea")


def _retract(cfg, base: C.Base, specs: dict, carriers: dict) -> bool:
    """SPEC-0895: correct the project's wrong `spec-done` entries, on ideas in any state. Run
    until it succeeded once; False when a write failed."""
    if base.project in (load(cfg).get("retracted") or {}):
        return True
    done = [_attempt(cfg, _retract_one, cfg, base, task, specs)
            for tasks in carriers.values() for task in tasks
            if SS.idea_project(task) == base.project]
    if not all(done):
        return False
    with _edit(cfg) as doc:
        doc.setdefault("retracted", {})[base.project] = _today()
    return True


def _mark_named(cfg, iid: str, task, terms: list, sha: str) -> None:
    if IO.class_of(task.properties.get(IO.PROPERTY)) in CHECK_CLASSES:
        return
    text = "\n".join((task.heading, EX.idea_summary_text(cfg, task),
                      _people_log(EX.read_idea_enrichment(cfg, task)["log"])))
    causes = sorted({token for pattern, token in terms if pattern.search(text)})
    if causes:
        _mark(cfg, iid, task, causes, sha)


def _look(cfg, base: C.Base, iid: str, task, settled: list) -> None:
    if _settled(cfg, base, iid, task) is not None:
        settled.append(iid)


def _close_if_settled(cfg, settings: dict, base: C.Base, iid: str) -> None:
    task = _find_open(cfg, iid)
    if task is not None:
        _close_generated(cfg, settings, base, iid, task)


def _project_pass(cfg, settings: dict, base: C.Base, old: str | None, ideas: dict) -> bool:
    """False when an idea's part failed: the base sha is then not stored."""
    specs = _base_specs(base)
    moved = old is not None and old != base.sha and git.git(
        base.root, "cat-file", "-e", f"{old}^{{commit}}", check=False).returncode == 0
    terms = _mark_terms(cfg, base, old, specs) if moved else []
    done = [_attempt(cfg, _mark_named, cfg, iid, task, terms, base.sha)
            for iid, task in ideas.items() if terms]
    carriers = _carriers(cfg)
    done.append(_retract(cfg, base, specs, carriers))
    done.append(_flag(cfg, ideas, specs, carriers, base.project, base.sha, old is None))
    # read once after the writes above; only a settled idea has them all read again
    ORG.invalidate_tasks_cache()
    settled: list = []
    done += [_attempt(cfg, _look, cfg, base, _iid(t), t, settled)
             for t in _open_ideas(cfg) if _iid(t) in ideas and t.properties.get(IO.PROPERTY)]
    done += [_attempt(cfg, _close_if_settled, cfg, settings, base, iid) for iid in settled]
    return all(done)


def _prune(cfg) -> None:
    """Drop the marks and flags of ideas no longer open, and the offers of those closed or whose
    text changed."""
    ORG.invalidate_tasks_cache()
    ideas = {_iid(t): t for t in _open_ideas(cfg)}
    with _edit(cfg) as doc:
        for key in ("marks", "flags"):
            doc[key] = {i: v for i, v in doc[key].items() if i in ideas}
        doc["offers"] = {i: o for i, o in doc["offers"].items() if i in ideas
                         and o["text"] == _text_hash(ideas[i],
                                                     EX.idea_summary_text(cfg, ideas[i]))}
    from . import idea_sort as IS
    IS.prune(cfg)


def run_rules(cfg) -> None:
    """The rule pass of every project whose base tip moved, or all when the ideas file changed."""
    settings, _problems = settings_for(cfg)
    if not settings["enabled"]:
        return
    doc = load(cfg)
    ORG.invalidate_tasks_cache()
    signature = str(ORG.org_files_mtime_signature(cfg))
    edited = signature != doc.get("ideas")
    by_project: dict = defaultdict(dict)
    for task in _open_ideas(cfg):
        if project := SS.idea_project(task):
            by_project[project][_iid(task)] = task
    ran, failed = False, False
    for project in sorted(set(by_project) | set(doc["bases"])):
        try:
            base = C.base_for(cfg, project)
            base.tree
        except Exception:                       # noqa: BLE001 — no repository: nothing to read
            continue
        old = doc["bases"].get(project)
        if old == base.sha and not edited:
            continue
        ran = True
        try:
            done = _project_pass(cfg, settings, base, old, by_project.get(project) or {})
        except Exception as e:                  # noqa: BLE001 — the sha stays: tried again
            done = False
            _failed(cfg, e)
        if not done:
            failed = True
            continue
        with _edit(cfg) as now:
            now["bases"][project] = base.sha
    if ran or edited:
        from . import idea_sort as IS
        _prune(cfg)
        failed = not _attempt(cfg, IS.rule_step, cfg) or failed
    if not failed:
        with _edit(cfg) as now:
            now["ideas"] = signature


def on_tick(cfg, pool) -> None:
    """The long-running runner's tick: the rule pass, at most once a minute. Never raises."""
    try:
        if not pool.runner_since:
            return
        data = str(cfg["data_dir"])
        if time.monotonic() - _last_pass.get(data, -math.inf) < EVERY_S:
            return
        _last_pass[data] = time.monotonic()
        run_rules(cfg)
    except Exception as e:                      # noqa: BLE001 — never let it cost the tick
        error = f"{type(e).__name__}: {e}"
        if _tick_errors.get(str(cfg.get("data_dir"))) != error:     # once, not every pass
            _tick_errors[str(cfg.get("data_dir"))] = error
            _failed(cfg, e)


# ---- the agent pass (§5, §6) ------------------------------------------------------------------

def _accepted_specs(iid: str, task, specs: dict) -> tuple[list, list]:
    """`(sourced, linked)`: the accepted specs written from the idea, its `:SPEC:` one first, and
    the accepted spec its `:SPEC:` names."""
    linked = (task.properties.get("SPEC") or "").strip()
    accepted = {s for s, v in specs.items() if v["status"] == "accepted"}
    sourced = sorted((s for s in accepted if specs[s]["idea"] == iid), key=lambda s: s != linked)
    return sourced, [linked] if linked in accepted else []


def _candidate(cfg, iid: str, task, project: str, specs: dict) -> dict:
    """The candidate SPEC-0829 would check for this idea: same key and text. That of an accepted
    spec only for the idea it was written from; any other idea has its own, so that the result and
    the cache entry are its."""
    sid = next(iter(_accepted_specs(iid, task, specs)[0]), None)
    return {"key": sid or iid, "spec_id": sid, "idea_id": iid, "project": project,
            "heading": task.heading,
            "title": str(specs[sid]["fm"].get("title") or "") if sid else task.heading,
            "summary": EX.idea_summary_text(cfg, task),
            "body": specs[sid]["body"] if sid else ""}


def next_candidate(cfg, cands: list, checks: dict, now: dt.datetime) -> tuple | None:
    """`(candidate, base, runner kind)` of the next idea to check or sort for care, or None:
    marked ideas, then ideas to sort (a `sort` candidate, which needs no base), then the other care
    checks. `cands` and `checks` are those of `suggest`."""
    from . import suggest as S
    settings, _problems = settings_for(cfg)
    if not settings["enabled"]:
        return None
    doc = load(cfg)
    today = now.date().isoformat()
    checking = _used(doc, today, "checks") < settings["daily_checks"]
    sorting = _used(doc, today, "sorts") < settings["daily_sorts"]
    if not (checking or sorting):
        return None
    campaigns = store.list_campaigns(cfg, include_terminal=True)
    allowed = S.suggested_projects(S.settings_for(cfg)[0], campaigns, now)
    specs = S.spec_index(cfg)
    by_key = {c["key"]: c for c in cands}
    groups = [(key, c) for key, c in checks.items() if c.get("members") and c.get("verdict")]
    bases: dict = {}

    def base_of(project):
        if project not in bases:
            try:
                base = C.base_for(cfg, project)
                base.tree
                kind = S._runner(cfg, project)[0]
                bases[project] = (base, kind) if kind else None
            except Exception:                   # noqa: BLE001 — no repository: not checked
                bases[project] = None
        return bases[project]

    live = [st for st in campaigns if st.get("state") not in store.TERMINAL_STATES]
    live_ideas = {(st.get("idea") or {}).get("id") for st in live}
    live_specs = {st.get("spec_id") for st in live if st.get("spec_id")}
    rows = []
    if sorting:
        from . import idea_sort as IS
        rows += IS.candidates(cfg, doc, allowed, today)
    for task in _open_ideas(cfg) if checking else ():
        iid, project = _iid(task), SS.idea_project(task)
        if project not in allowed or IO.class_of(
                task.properties.get(IO.PROPERTY)) in CHECK_CLASSES:
            continue
        if iid in live_ideas or (task.properties.get("SPEC") or "").strip() in live_specs:
            continue
        cand = _candidate(cfg, iid, task, project, specs)
        cand = by_key.get(cand["key"], cand)
        own = checks.get(cand["key"]) or {}
        if own.get("failed") == today:
            continue
        found = [(own.get("at") or "", own, cand)] if own.get("verdict") else []
        found += [(c.get("at") or "", c, by_key.get(key)) for key, c in groups
                  if any(row["id"] == iid for row in c["members"])]
        mark = doc["marks"].get(iid)
        at, check, checked_as = max(found, key=lambda f: f[0]) if found else ("", None, None)
        if mark and not (at and not _newer(mark, at)):
            rank = (0, 0, mark["at"])
        elif not found:
            created = S._CREATED_RE.search(str(task.properties.get("CREATED") or ""))
            rank = (2, 1, created.group(0) if created else "9999")
        else:
            here = base_of(project)
            if here is None or (checked_as and S.fresh(check, checked_as, here[0])):
                continue
            # a check newer than the mark covers it; no longer fresh, the mark still counts
            rank = (0, 0, mark["at"]) if mark else (2, 2, at)
        rows.append((rank, iid, cand))
    for _rank, _id, cand in sorted(rows, key=lambda r: r[:2]):
        if cand.get("sort"):
            if kind := S._runner(cfg, cand["project"] or INTERNAL_PROJECT)[0]:
                return cand, None, kind
        elif here := base_of(cand["project"]):
            return cand, *here
    return None


def _used(doc: dict, today: str, key: str) -> int:
    day = doc["day"]
    return day.get(key, 0) if day.get("date") == today else 0


def _count(cfg, today: str, key: str) -> None:
    with _edit(cfg) as doc:
        doc["day"] = {"date": today, "checks": _used(doc, today, "checks"),
                      "sorts": _used(doc, today, "sorts")}
        doc["day"][key] += 1


def count_check(cfg, today: str) -> None:
    _count(cfg, today, "checks")


def count_sort(cfg, today: str) -> None:
    _count(cfg, today, "sorts")


def note_check(cfg, cand: dict, stored: dict, base: C.Base, *, run: str, model: str) -> None:
    """Every stored check of an idea, whichever use asked for it. Never raises."""
    try:
        settings, _problems = settings_for(cfg)
        if not settings["enabled"]:
            return
        load(cfg)                               # unreadable: nothing is written on an idea
    except Exception as e:                      # noqa: BLE001
        _failed(cfg, e)
        return
    by = f"agent run {run}, model {model}"
    if "members" in cand:
        rows = {row["id"]: row for row in stored["members"]}
        asked = [(m["id"], rows[m["id"]], m["heading"], m["summary"], False)
                 for m in cand["members"]]
    elif cand.get("idea_id"):
        asked = [(cand["idea_id"], stored, cand.get("heading"), cand["summary"],
                  cand["spec_id"] is None)]
    else:
        return
    for iid, row, heading, summary, closable in asked:
        try:
            _apply(cfg, settings, iid, row, heading, summary, base, by, closable,
                   stored.get("at"))
        except Exception as e:                  # noqa: BLE001 — one idea never costs the rest
            _failed(cfg, e)


def _apply(cfg, settings: dict, iid: str, row: dict, heading, summary: str, base: C.Base,
           by: str, closable: bool, at: str | None) -> None:
    from . import suggest as S
    with OW.org_write_lock(cfg):
        task = _find_open(cfg, iid)
        if task is None:
            return
        if (heading is not None and task.heading != heading) \
                or EX.idea_summary_text(cfg, task) != summary:
            return                              # changed during the check: the mark stays
        verdict, code = row["verdict"], row.get("code") or []
        label = verdict.replace("_", " ")
        specs = [r for r in row.get("built_by") or [] if C._SPEC_ID_RE.fullmatch(r)]
        evidence = [*(row.get("built_by") or []), *(f"{c['path']}:{c['line']}" for c in code)]
        reason = row.get("evidence") or ""
        kept = is_kept(cfg, task)
        # an idea with an accepted spec is never closed by itself, whatever it was checked as
        closable = closable and not any(_accepted_specs(iid, task, S.spec_index(cfg)))
        if (closable and settings["auto_close"] and not kept
                and verdict == "already_built" and row.get("all_parts") is True
                and specs and _proof_holds(base, code)
                and _blocked(cfg, iid, task) is None
                and not _named_remainder(cfg, iid, base)):
            close(cfg, iid, "drop", by=by, action="closed as already built",
                  why=f"already built by {', '.join(specs)}", reason=reason, evidence=evidence,
                  sha=base.sha, checked=label)
            offer = None
        else:
            record(cfg, iid, f"checked on {_today()}, {label}; not changed", by=by, reason=reason,
                   evidence=evidence, sha=base.sha, checked=label, care=False,
                   pin=(task.file, task.heading))
            offer = None if kept or verdict == "still_wanted" else {
                "verdict": verdict, "evidence": reason, "text": _text_hash(task, summary)}
        with _edit(cfg) as doc:
            mark = doc["marks"].get(iid)
            if mark and not (at and _newer(mark, at)):  # one added during the check stays
                doc["marks"].pop(iid, None)
            if offer:
                doc["offers"][iid] = offer
            else:
                doc["offers"].pop(iid, None)


# ---- the command (§7) -------------------------------------------------------------------------

def view(cfg, project: str | None = None, *, proposals: bool = True) -> dict:
    """What `nw idea care` lists. Reads only. `proposals=False` skips checking them, for a caller
    that reads only the rest."""
    settings, problems = settings_for(cfg)
    try:
        doc = load(cfg)
    except StoreError as e:
        doc, problems = _empty(), [*problems, str(e)]
    ORG.invalidate_tasks_cache()
    active = _active(cfg)
    ideas = {_iid(t): t for t in _all_ideas(cfg)
             if not project or SS.idea_project(t) == project}
    open_ = {i: t for i, t in ideas.items() if t.state in active}
    closed = []
    for iid, task in ideas.items():
        parts = (task.properties.get("NW_CLOSED") or "").split(" | ", 4)
        if not closes(cfg, task.state) or len(parts) != 5 or task.properties.get("NW_KEEP"):
            continue
        closed.append({"idea": iid, "title": task.heading, "date": parts[0], "by": parts[1],
                       "evidence": parts[4], "previous_state": parts[3],
                       "undo": f"nw idea care undo {iid}"})
    asks = []
    for iid, offer in sorted(doc["offers"].items()):
        task = open_.get(iid)
        if task is None or is_kept(cfg, task) \
                or offer["text"] != _text_hash(task, EX.idea_summary_text(cfg, task)):
            continue
        asks.append({"idea": iid, "title": task.heading, "class": offer["verdict"],
                     "evidence": offer["evidence"],
                     "close": f"nw idea close {iid} --as drop",
                     "keep": f"nw idea care keep {iid}"})
    flags, grouped = [], set()
    for iid, kinds in sorted(doc["flags"].items()):
        if iid not in open_:
            continue
        for kind, ref in sorted(kinds.items()):
            if kind == "duplicate":                 # one row per group, under its first member
                if iid in grouped:
                    continue
                grouped.update(ref.split(", "))
            flags.append({"idea": iid, "kind": kind, "reference": ref,
                          "title": open_[iid].heading})
    from . import idea_sort as IS
    day = doc["day"]
    return {"schema": LIST_SCHEMA, "proposals": IS.listing(cfg, doc["proposals"], set(open_)) if proposals else [],
            "closed": sorted(closed, key=lambda c: (c["date"], c["idea"])),
            "asks": asks,
            "flags": flags,
            "marked": sum(iid in open_ for iid in doc["marks"]),
            "checks_today": day.get("checks", 0) if day.get("date") == _today() else 0,
            "daily_checks": settings["daily_checks"], "problems": problems}


def who(cfg, decided_by: str | None, env=None) -> tuple[str | None, str]:
    """`(agent or None, the two lines saying who decided and who carried it out)`."""
    from .cli_campaign import note_actor
    by, author = note_actor(cfg, os.environ if env is None else env)
    agent = None if by == "human" else author
    decided = decided_by or ("not recorded" if agent else "a person")
    return agent, f"Decided by: {decided}\nCarried out by: {agent or 'a person'}"


def ask_class(verdict: str) -> str:
    """The class of an offer in words; a rule close's offer is `settled` (SPEC-0894)."""
    if verdict in ("already_built", "partly_built", "outdated", "unclear"):
        return verdict.replace("_", " ")
    return "settled"


def undo(cfg, iid: str, *, decided_by: str | None = None, env=None) -> str:
    """Reopen an idea of the closed list to its previous state; returns that state."""
    iid = iid.strip().upper()
    if all(row["idea"] != iid for row in view(cfg, proposals=False)["closed"]):
        raise ValueError(f"{iid} is not on the list of ideas nw closed; see `nw idea care`")
    _agent, lines = who(cfg, decided_by, env)
    with OW.org_write_lock(cfg):
        task = _find(cfg, iid)
        if task is None:
            raise ValueError(f"{iid}: no single idea with this id")
        previous = task.properties["NW_CLOSED"].split(" | ", 4)[3]
        care = task.properties.get("NW_CARE") or ""
        if previous in _active(cfg):
            EX.reopen_idea(cfg, iid, previous)
        else:
            EX.set_idea_state(cfg, iid, "EXPORTED" if previous == "EXPORTED" else "IDEA")
        for name in ("NW_CLOSED", "CLOSE_REASON"):
            OW.clear_property(cfg, _find(cfg, iid), name)
        from . import idea_sort as IS
        IS.undone(cfg, iid, care)
        OW.set_property(cfg, _find(cfg, iid), "NW_KEEP", "yes")
        EX.append_log(cfg, iid, f"{BY_WORD} Undone: reopened.\n{lines}", incubate=False)
    return previous


def keep(cfg, iid: str, *, decided_by: str | None = None, env=None) -> None:
    """Mark an idea as one nw never closes, and drop its offer."""
    iid = iid.strip().upper()
    _agent, lines = who(cfg, decided_by, env)
    with OW.org_write_lock(cfg):
        task = _find(cfg, iid)
        if task is None:
            raise ValueError(f"{iid}: no single idea with this id")
        OW.set_property(cfg, task, "NW_KEEP", "yes")
        EX.append_log(cfg, iid, f"{BY_WORD} kept: nw does not close this idea.\n{lines}",
                      incubate=False)
    with _edit(cfg) as doc:
        doc["offers"].pop(iid, None)
