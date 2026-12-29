"""Optional automatic decisions (SPEC-0675), all default off: the settings, the close step's
handling of `(post-merge)` criteria and the follow-up ideas captured at merge.

`accept_postmerge` lets a close go through with marked criteria unticked. Each one becomes a
deferral record in `state.deferrals` (`{key, text, text_sha256, how_to_check, at, idea_id}`)
and a `pending` line in the spec. Nothing here ever ticks a box."""
from __future__ import annotations

import math
import re
from pathlib import Path

import yaml

from .. import postmerge as PM
from ..rules import INTERNAL_PROJECT
from ..specmeta import sections, split_frontmatter
from ..verify import verify_spec_file
from . import decisions as DEC
from . import gitops as git
from . import store
from .persona_registry import TIERS

DEFAULTS = {"accept_postmerge": False, "mode": "off", "tier": "deep", "model": None,
            "budget_usd": 2.0,                                        # SPEC-0710: all but the first
            "apply": []}                                              # SPEC-0728
MODES = ("off", "suggest", "auto")
JUDGING = ("suggest", "auto")           # SPEC-0728: the modes in which the park judge runs
APPLY_CHOICES = ("defer", "implement", "rework")
PROMPT_NOTE = """## `accept_postmerge` is on (SPEC-0675)

A criterion marked `(post-merge)` can only be checked after merge. Leave its box unticked, and
leave the Definition of done "Acceptance criteria" box unticked; tick everything else that is
true and leave the spec status `in-progress`. None of these is a finding, and the close step
records the pending checks and sets `done`. A post-merge check is not a Test plan step: "Test
plan executed" covers only the steps that can run before merge.

A reviewer reports such a criterion in `ac_assessment` as not met (never as met), raises no
finding for it and does not answer `fix` on its account."""


def _checked(key: str, value) -> tuple:
    """`(value to use, problem or None)` of one setting; a bad value becomes the default."""
    if key == "accept_postmerge":
        return value is True, None if isinstance(value, bool) else \
            f"{value!r} is not a boolean; using false"
    if key == "apply":                          # SPEC-0728: one bad item empties the whole list
        if isinstance(value, list) and all(v in APPLY_CHOICES for v in value):
            return list(value), None
        return [], f"{value!r} is not a list of {', '.join(APPLY_CHOICES)}; using []"
    if key == "mode":
        if value is False:                       # an unquoted `off` loads as false
            return "off", None
        ok, what = isinstance(value, str) and value in MODES, " or ".join(MODES)
    elif key == "tier":
        ok, what = isinstance(value, str) and value in TIERS, "one of " + ", ".join(TIERS)
    elif key == "model":
        ok = value is None or (isinstance(value, str) and bool(value.strip()))
        what = "null or a model id"
    else:
        ok = isinstance(value, (int, float)) and not isinstance(value, bool) \
            and math.isfinite(value) and value > 0
        what = "a finite number above 0"
    if ok:
        return value, None
    return DEFAULTS[key], f"{value!r} is not {what}; using {DEFAULTS[key]!r}"


def effective(cfg, project) -> tuple[dict, list[str]]:
    """The settings for `project` and a list of problems. Only the user config is read (campaign
    agents can edit a repo's `.nw/project.yaml`); each key is checked on its own (`_checked`)."""
    agentic = (cfg or {}).get("agentic") or {}
    out, problems = {**DEFAULTS, "apply": []}, []
    layers = [("agentic.auto_decisions", agentic.get("auto_decisions"))]
    per = agentic.get("project_auto_decisions")
    if isinstance(per, dict):
        layers.append((f"agentic.project_auto_decisions.{project}", per.get(project)))
    elif per is not None:
        problems.append("agentic.project_auto_decisions is not a mapping")
    for where, layer in layers:
        if layer is None:
            continue
        if not isinstance(layer, dict):
            problems.append(f"{where} is not a mapping")
            continue
        for key, value in layer.items():
            if key not in DEFAULTS:
                problems.append(f"{where}.{key}: unknown setting")
                continue
            out[key], problem = _checked(key, value)
            if problem:
                problems.append(f"{where}.{key}: {problem}")
    return out, problems


# ---- review -----------------------------------------------------------------------------------

def _plain(text) -> str:
    return PM.one_line(text).replace(PM.MARKER, "").replace("`", "").strip(" .").lower()


# "AC2", "ACs 2 and 3", "AC2, AC1", "AC2-AC4": a key and whatever is listed or ranged after it
_KEY_RUN_RE = re.compile(r"\bACs?[\s-]?\d+(?:\s*(?:,|and\b|&|\+|/|-|–|—|\.\.|to\b|through\b)\s*"
                         r"(?:ACs?[\s-]?)?\d+\b)*", re.I)
_RANGE_RE = re.compile(r"-|–|—|\.\.|to|through")


def _keys(text: str) -> set[int]:
    """Every AC number named in `text`, ranges expanded; 0 stands for an implausible range."""
    out: set[int] = set()
    for run in _KEY_RUN_RE.finditer(text):
        parts = re.split(r"(\d+)", run.group(0))
        nums = [int(n) for n in parts[1::2]]
        out.update(nums)
        for lo, sep, hi in zip(nums, parts[2::2], nums[1:]):
            if _RANGE_RE.search(re.sub(r"acs?[\s-]?", "", sep.lower())):
                lo, hi = sorted((lo, hi))
                out.update(range(lo, hi + 1) if hi - lo <= 200 else (0,))
    return out


def _names(entry_ac, criteria: list[dict], numbered: dict[int, dict]) -> list[dict]:
    """The criteria an `ac_assessment` entry's `ac` names: when it starts with an `AC<n>` key,
    those of every key in it (none at all if one is unknown), else by text (equal, or one
    contains the other with length >= 8). `numbered` is the numbering the reviewer saw."""
    text = str(entry_ac or "")
    if re.match(r"\s*ACs?[\s-]?\d+\b", text, re.I):
        named = [numbered.get(n) for n in sorted(_keys(text))]
        return named if all(named) else []
    a, out = _plain(text), []
    for c in criteria:
        for b in (_plain(c["text"]), _plain(c["text"].split("Check:")[0])):
            if a and b and (a == b or (a in b and len(a) >= 8) or (b in a and len(b) >= 8)):
                out.append(c)
                break
    return out


def _numbered(state: dict, spec_text: str, criteria: list[dict]) -> dict[int, dict]:
    """`AC<n>` -> criterion as the reviewer may count them. `packet.parse_acs` (the list a packet
    campaign's reviewers are given) also counts `*` bullets and fenced boxes; without a packet
    a number counts only where both numberings agree."""
    from . import packet as PK

    by_text = {_plain(c["text"]): c for c in criteria}
    listed = {n: by_text.get(_plain(a["text"]))
              for n, a in enumerate(PK.parse_acs(spec_text), 1)}
    if PK.on(state):
        return {n: c for n, c in listed.items() if c}
    return {c["n"]: c for c in criteria if listed.get(c["n"]) is c}


def _granted(state: dict, body: str) -> bool:
    """SPEC-0719: an applied `defer` covers every unticked criterion."""
    have = set((state.get("judge_defer") or {}).get("sha256") or [])
    return all(c["sha256"] in have for c in PM.criteria(body) if not c["ticked"])


def accept_on(cfg, state: dict, body: str | None = None) -> bool:
    """Whether `accept_postmerge` counts as on for this campaign: the setting, or a
    `judge_defer` grant (SPEC-0719). `body` is the spec's, read from the worktree when None."""
    if effective(cfg, state.get("project"))[0]["accept_postmerge"]:
        return True
    if not state.get("judge_defer"):
        return False
    if body is None:
        worktree = (state.get("repo") or {}).get("worktree")
        rel = (state.get("spec") or {}).get("rel_path")
        if not worktree or not rel:
            return False
        try:
            body = _body((Path(worktree) / rel).read_text(encoding="utf-8"))
        except (OSError, ValueError, yaml.YAMLError):
            return False
    return _granted(state, body)


def mark_postmerge(cfg, state: dict, assessment):
    """A reviewer's `ac_assessment` with `post_merge: true` on each unmet entry that names only
    criteria the close may accept unticked, so that it makes no finding. `met` stays false.
    The key is the queue's alone: a reviewer's own is dropped."""
    if not isinstance(assessment, list):
        return assessment
    out = [{k: v for k, v in e.items() if k != "post_merge"} if isinstance(e, dict) else e
           for e in assessment]
    if not accept_on(cfg, state):
        return out
    worktree = (state.get("repo") or {}).get("worktree")
    rel = (state.get("spec") or {}).get("rel_path")
    if not worktree or not rel:
        return out
    try:
        text = (Path(worktree) / rel).read_text(encoding="utf-8")
        criteria = PM.criteria(_body(text))
    except (OSError, ValueError, yaml.YAMLError):
        return out
    numbered = _numbered(state, text, criteria)
    for e in out:
        if isinstance(e, dict) and e.get("met") is False:
            named = _names(e.get("ac"), criteria, numbered)
            if named and all(c["marked"] and c["how"] and not c["ticked"] for c in named):
                e["post_merge"] = True
    return out


# ---- close step -------------------------------------------------------------------------------

def _body(text: str) -> str:
    return split_frontmatter(text)[1] or ""


def _render(record: dict, campaign: str) -> str:
    return PM.render_line(record["key"], campaign, record["how_to_check"])


def base_lines(worktree, ref: str, rel: str) -> list[str]:
    """The post-merge lines the branch inherited: those of the spec at `merge-base(HEAD, ref)`
    (at `ref` when there is none), under its old name when the branch renamed it. A newer base
    line is the rebase's to deliver. None when the spec is not there."""
    mb = git.git(worktree, "merge-base", "HEAD", ref, check=False)
    if mb.returncode == 0 and mb.stdout.strip():
        ref = mb.stdout.strip()
    renames = git.git(worktree, "diff", "-M", "--name-status", "--diff-filter=R", ref, "HEAD",
                      "--", "docs/specs/", check=False)
    for line in renames.stdout.splitlines() if renames.returncode == 0 else ():
        parts = line.split("\t")
        if len(parts) == 3 and parts[2] == rel:
            rel = parts[1]
    r = git.git(worktree, "show", f"{ref}:{rel}", check=False)
    return PM.ac_lines(r.stdout) if r.returncode == 0 else []


def section_problems(state: dict, text: str, base: list[str]) -> list[str]:
    """Lines that neither the base branch nor this campaign's records account for."""
    lines = PM.ac_lines(text)
    ours = {_render(r, state["id"]) for r in state.get("deferrals") or []}
    return [f"post-merge line was not written by the queue: {line}"
            for line in lines if line not in base and line not in ours] \
        + [f"post-merge line of the base branch was removed or changed: {line}"
           for line in base if line not in lines]


def _accepted(path: Path, text: str) -> list[dict]:
    """The unticked criteria the close may accept: all of them, when every condition of
    SPEC-0675 (other than the setting) holds, else none."""
    fm, body = split_frontmatter(text)
    status = str((fm or {}).get("status") or "").lower()
    crit = PM.criteria(body)
    unticked = [c for c in crit if not c["ticked"]]
    if status not in ("in-progress", "done") or not unticked or len(unticked) == len(crit) \
            or not all(c["marked"] and c["how"] for c in unticked):
        return []
    dod = sections(body).get("Definition of done", "")
    if any(not label.startswith("Acceptance criteria") for label in PM.open_dod_boxes(dod)):
        return []
    audit = verify_spec_file(path, specs_dir=path.parent)
    if any(c["status"] == "fail" and c["name"] not in ("status", "acceptance", "postmerge")
           for c in audit["checks"]):
        return []
    return unticked


def _save(cfg, state: dict, records: list) -> None:
    with store.item_lock(cfg, state["id"]):
        current = store.read_state(cfg, state["id"])
        current["deferrals"] = records
        store.write_state(cfg, state["id"], current)
    state["deferrals"] = records


def recompute(cfg, state: dict, worktree, rel: str, base: list[str], ledger_cmd: str | None,
              events: list) -> None:
    """Bring the records, the spec's section and its status in line with the live setting and
    the spec; state first, then the spec, committed with the regenerated ledger."""
    from ..specs import set_spec_status

    path = Path(worktree) / rel
    if not path.is_file():
        return                                      # spec_dod reports it
    text = path.read_text(encoding="utf-8")
    cid = state["id"]
    old = state.get("deferrals") or []
    setting = effective(cfg, state.get("project"))[0]["accept_postmerge"]
    on = accept_on(cfg, state, _body(text))
    accepted = _accepted(path, text) if on else []
    if not accepted and not old:
        return
    covered = {e["key"] for e in PM.entries(_body(text))
               if e["state"] != "passed" and e["line"] in base}
    known = {(r["key"], r["text_sha256"]): r for r in old}
    records = [known.get((c["key"], c["sha256"])) or
               {"key": c["key"], "text": c["text"], "text_sha256": c["sha256"],
                "how_to_check": c["how"], "at": store.now_iso(), "idea_id": None}
               for c in accepted if c["key"] not in covered]
    # dropped records stay until the spec is written: a stop in between must not leave a line
    # that no record accounts for
    fresh = [r for r in records if (r["key"], r["text_sha256"]) not in known]
    if fresh:
        _save(cfg, state, old + fresh)
    # logged before the spec write and the commit, so that neither failing can lose it
    _log_accepted(cfg, cid, fresh, events, granted=not setting)
    want = [_render(r, cid) for r in records]
    drop = {_render(r, cid) for r in old} - set(base) - set(want)
    have = set(PM.ac_lines(text))
    add = [line for line in want if line not in have]
    new = PM.rewrite_section(text, drop, add) if drop & have or add else text
    if new != text:
        path.write_text(new, encoding="utf-8")
    fm, _ = split_frontmatter(new)
    if accepted and str((fm or {}).get("status") or "").lower() != "done":
        set_spec_status(path, "done")
    if records != (state.get("deferrals") or []):
        _save(cfg, state, records)
    if path.read_text(encoding="utf-8") != text:
        _commit(worktree, rel, cid, ledger_cmd, events)


def _log_accepted(cfg, cid: str, new: list[dict], events: list, *, granted=False) -> None:
    """One `by: queue` decision for the newly accepted records. No item lock may be held:
    `record` takes its own."""
    if not new:
        return
    keys = ", ".join(r["key"] for r in new)
    why = (f"an applied park judge defer: {keys} left pending. Undo: before merge, "
           f"`nw queue undo-judgement {cid} --yes`") if granted else (
        f"accept_postmerge: {keys} left pending. Undo: before merge, set "
        "accept_postmerge: false and re-run close")
    try:
        DEC.record(cfg, campaign=cid, by="queue", kind="other", rule="close.postmerge",
                   action=f"accept {keys} as post-merge checks",
                   rationale=f"{why}; after merge, run the check and record it with "
                             "`nw spec postmerge`, or revert the merge.")
    except (ValueError, OSError) as e:
        events.append(("finding", {
            "persona": "close", "severity": "major", "gate": "bookkeeping",
            "title": "post-merge decision not recorded", "detail": str(e), "files": []}))


def _commit(worktree, rel: str, cid: str, ledger_cmd: str | None, events: list,
            message: str | None = None) -> None:
    paths = [rel]
    if ledger_cmd:
        git.run_regenerate(worktree, ledger_cmd)
        paths.append("docs/LEDGER.md")
    git.git(worktree, "add", "--", *paths)
    if git.git(worktree, "diff", "--cached", "--quiet", "--", *paths, check=False).returncode == 0:
        return
    message = message or f"nw({cid}): record post-merge checks"
    git.git(worktree, "commit", "-q", "-m", message, "--", *paths)
    events.append(("commit", {"sha": git.rev_parse(worktree), "message": message}))


def recordable(path, text: str, base: list[str]) -> list[dict]:
    """The criteria a close would write a record for (SPEC-0719)."""
    covered = {e["key"] for e in PM.entries(_body(text))
               if e["state"] != "passed" and e["line"] in base}
    return [c for c in _accepted(Path(path), text) if c["key"] not in covered]


def unbacked(state: dict, path, base: list[str]) -> list[str]:
    """Problems for criteria that a pending or failed line excuses with neither a record of this
    campaign for the same text nor an unchanged base-branch line behind it."""
    path = Path(path)
    if not path.is_file():
        return []
    body = _body(path.read_text(encoding="utf-8"))
    have = {r["text_sha256"] for r in state.get("deferrals") or []}
    from_base = {e["key"] for e in PM.entries(body)
                 if e["state"] != "passed" and e["line"] in base}
    return [f"acceptance: {c['key']} is unticked with no record of this campaign"
            for c in PM.audit(body)["excused"]
            if c["sha256"] not in have and c["key"] not in from_base]


# ---- follow-up ideas at merge -----------------------------------------------------------------

def capture_followups(cfg, state: dict, events: list) -> None:
    """One follow-up idea per record without one, for a campaign that merged. Its `:ORIGIN:`
    (SPEC-0857) is searched first, so a retry makes no duplicate. A failure is a `major`
    `bookkeeping` finding (once per record) and the tick tries again."""
    from .. import explore as EXPL
    from .. import idea_origin as IO
    from .. import org as ORG
    from .. import org_write as OW
    from ..spec_links import NONE
    from .followups import parent_epic

    records = state.get("deferrals") or []
    if all(r.get("idea_id") for r in records):
        return
    cid = state["id"]
    spec_id = state.get("spec_id") or (state.get("spec") or {}).get("id")
    for r in records:
        if r.get("idea_id"):
            continue
        marker = f"[postmerge {cid} {r['key']}]"
        origin = IO.postmerge_check(cid, r["key"])
        try:
            IO.backfill(cfg)
            ORG.invalidate_tasks_cache()
            found = next((t for t in ORG.load_tasks(cfg)
                          if t.is_idea and t.properties.get(IO.PROPERTY) == origin), None)
            idea_id = found and (found.properties.get("ID") or found.id)
            # an earlier attempt may have failed between the capture and its log
            log = not idea_id or bool(r.get("capture_error"))
            if not idea_id:
                _path, _headline, idea_id = OW.add_idea(
                    cfg, f"Run post-merge check {r['key']} of {spec_id} {marker}",
                    project=state.get("project") or INTERNAL_PROJECT,          # SPEC-0849
                    epic=parent_epic(state) or NONE,                           # SPEC-0730
                    origin=origin)
            if log:
                ORG.invalidate_tasks_cache()
                EXPL.append_log(cfg, idea_id, f"Criterion: {r['text']}\n"
                                              f"How to check: {r['how_to_check']}")
            r["idea_id"] = idea_id
            r.pop("capture_error", None)
        except Exception as e:                  # noqa: BLE001 — never block a finished merge
            if not r.get("capture_error"):
                events.append(("finding", {
                    "persona": "close", "severity": "major", "gate": "bookkeeping",
                    "title": f"post-merge follow-up not captured for {r['key']}",
                    "detail": str(e) or type(e).__name__, "files": []}))
            r["capture_error"] = str(e) or type(e).__name__
    _save(cfg, state, records)


def settle_followups(cfg) -> list[tuple[str, str]]:
    """The tick's retry: MERGED campaigns that still have a record without an idea. One
    campaign's error never stops the others; returns `(campaign, error)` pairs."""
    errors: list = []
    for st in store.list_campaigns(cfg, include_terminal=True, state="MERGED"):
        if all(r.get("idea_id") for r in st.get("deferrals") or []):
            continue
        cid = st["id"]
        try:
            with store.item_lock(cfg, cid):
                st = store.read_state(cfg, cid)
                events: list = []
                capture_followups(cfg, st, events)
                for etype, payload in events:
                    store.append_event(cfg, cid, etype, payload)
        except Exception as e:                  # noqa: BLE001 — the others still get theirs
            errors.append((cid, f"{type(e).__name__}: {e}"))
    return errors


# ---- passed results (SPEC-0810) ---------------------------------------------------------------

def _unsettled(record: dict) -> bool:
    return bool(record.get("idea_id")) and not record.get("closed")


def _bugless(record: dict) -> bool:
    """SPEC-0818: a failed result would still file a bug for it, also when `closed`."""
    return bool(record.get("idea_id")) and not record.get("passed") and not record.get("bug")


def _remote(cfg, state: dict) -> str:
    """The project's `merge.remote`, `origin` when unset or unreadable."""
    from . import project as P
    try:
        mcfg = P.project_config(cfg, state.get("project")).get("merge") or {}
    except (ValueError, OSError):
        return "origin"
    return mcfg.get("remote") or "origin"


def _find_passed(state: dict, records: list, cache: dict) -> bool:
    """Put `passed: {date, ref}` on each unsettled record whose `passed` line is committed on the
    base branch, local, `origin`'s or the configured remote's (SPEC-0852), and
    `failed: {date, ref, evidence}` (SPEC-0818) on each without a bug whose `failed` line is; True
    when one was added. The checkout's file is not read and nothing is fetched. `cache` holds one
    read per repository, ref and path for the pass, and each campaign's `("remote", id)`."""
    repo = state.get("repo") or {}
    root, base = repo.get("root"), repo.get("base")
    rel = (state.get("spec") or {}).get("rel_path")
    if not (root and base and rel):
        return False
    found = False
    remotes = ("origin", cache.get(("remote", state["id"]), "origin"))
    refs = {f"refs/heads/{base}": base,
            **{f"refs/remotes/{r}/{base}": f"{r}/{base}" for r in remotes}}
    for ref, name in refs.items():
        waiting = {r["key"]: r for r in records if _unsettled(r) and not r.get("passed")}
        unfailed = {r["key"]: r for r in records if _bugless(r) and not r.get("failed")}
        if not (waiting or unfailed):
            break
        key = (root, ref, rel)
        if key not in cache:
            try:
                got = git.git(root, "show", f"{ref}:{rel}", check=False)
                cache[key] = got.stdout if got.returncode == 0 else ""
            except (git.GitError, OSError, ValueError):
                cache[key] = ""                     # the next tick reads again
        for e in PM.entries(cache[key]):
            if e["campaign"] != state["id"]:
                continue
            if e["state"] == "passed" and e["key"] in waiting:
                waiting[e["key"]]["passed"] = {"date": e["date"], "ref": name}
                found = True
            elif e["state"] == "failed" and e["key"] in unfailed \
                    and not unfailed[e["key"]].get("failed"):
                unfailed[e["key"]]["failed"] = {"date": e["date"], "ref": name,
                                                "evidence": e["evidence"]}
                found = True
    return found


def _file_check_bug(cfg, state: dict, record: dict) -> str:
    """SPEC-0818: the `bug` idea of a failed check, filed once (found again by its `:ORIGIN:`),
    with the check idea's epic. It is not queued and changes no campaign."""
    from .. import explore as EXPL
    from .. import idea_origin as IO
    from .. import org as ORG
    from .. import org_write as OW
    from ..spec_links import NONE, raw_value
    from .followups import parent_epic

    failed, check = record["failed"], record["idea_id"]
    marker = f"[checkfail {state['id']} {record['key']}]"
    origin = IO.check_failed(state["id"], record["key"])
    spec_id = state.get("spec_id") or (state.get("spec") or {}).get("id")
    IO.backfill(cfg)
    ORG.invalidate_tasks_cache()
    tasks = ORG.load_tasks(cfg)
    found = next((t for t in tasks if t.is_idea and t.properties.get(IO.PROPERTY) == origin), None)
    idea_id = found and (found.properties.get("ID") or found.id)
    # an earlier attempt may have failed between the capture and its log
    log = not idea_id or bool(record.get("bug_error"))
    if not idea_id:
        checked = IO.postmerge_check(state["id"], record["key"])
        # the origin says the id was not reused for another idea
        task = next((t for t in tasks
                     if t.id == check and t.properties.get(IO.PROPERTY) == checked), None)
        epic = raw_value(task.properties, "EPIC") if task else None
        _path, _headline, idea_id = OW.add_idea(
            cfg, f"Post-merge check {record['key']} of {spec_id} failed {marker}",
            project=state.get("project") or INTERNAL_PROJECT,                  # SPEC-0849
            epic=epic or parent_epic(state) or NONE, kind="bug", origin=origin)
    if log:
        ORG.invalidate_tasks_cache()
        EXPL.append_log(cfg, idea_id, f"Criterion: {record.get('text')}\n"
                                      f"Failed {failed['date']}: {failed['evidence']}")
    return idea_id


def _close_check_idea(cfg, state: dict, record: dict) -> str | None:
    """Close the check idea of a passed record. None while the idea's own campaign is live (a
    later tick closes it), else what was done. Only an idea whose `:ORIGIN:` names the record is
    written: ids can be reused."""
    from .. import explore as EXPL
    from .. import idea_origin as IO
    from .. import org as ORG
    from .. import org_write as OW
    from . import idea_care as IC

    idea_id, passed = record["idea_id"], record["passed"]
    origin = IO.postmerge_check(state["id"], record["key"])
    spec_id = state.get("spec_id") or (state.get("spec") or {}).get("id")
    reason = " ".join(
        f"post-merge check {record['key']} of {spec_id} passed {passed['date']}: "
        f"{state['spec']['rel_path']}, section \"{PM.HEADING}\", on {passed['ref']}".split())
    other = f"{idea_id} not closed: no idea with this id carries :ORIGIN: {origin}"
    IO.backfill(cfg)        # SPEC-0857: unmarked ideas are not judged; a failure is a failed close
    with OW.org_write_lock(cfg):                    # the entry checked is the entry written
        ORG.invalidate_tasks_cache()
        try:
            task = OW.resolve_selector(cfg, idea_id)        # the entry `close_idea` would write
        except ValueError:
            if any(t.id == idea_id for t in ORG.load_tasks(cfg)):
                raise                                       # a duplicated id: a failed close
            return other                                    # no such idea
        if task.id != idea_id or task.properties.get(IO.PROPERTY) != origin:
            return other
        if store.list_campaigns(cfg, idea_id=idea_id):
            return None
        is_open = task.is_idea and task.state in EXPL._idea_vocabulary(cfg)[0]
        # what a failed attempt leaves; any other closed idea was closed by someone else
        half = bool(record.get("close_error")) and task.state == "RESEARCHED" \
            and IC.close_reason_body(task.properties.get("CLOSE_REASON")) in ("", reason)
        if not (is_open or half):
            return f"{idea_id} left as it is ({task.state})"
        if not IC.may_close(cfg, idea_id, rule="postmerge-passed"):     # SPEC-0885
            return f"{idea_id} left open (kept)"
        IC.close(cfg, idea_id, "researched", by="rule postmerge-passed", action="closed as settled",
                 why=reason, evidence=[spec_id, f"{record['key']} passed on {passed['ref']}"])
    return f"{idea_id} closed as RESEARCHED"


def settle_postmerge(cfg) -> list[tuple[str, str]]:
    """The tick's reading of results (SPEC-0810): mark the records of MERGED campaigns whose check
    passed on the base branch, then close their ideas. The mark is saved first: the wait rule
    reads it. One campaign's error never stops the others; returns `(campaign, error)` pairs."""
    errors: list = []
    cache: dict = {}
    for st in store.list_campaigns(cfg, include_terminal=True, state="MERGED"):
        if not any(_unsettled(r) or _bugless(r) for r in st.get("deferrals") or []):
            continue
        cid = st["id"]
        try:
            with store.item_lock(cfg, cid):
                st = store.read_state(cfg, cid)
                records = st.get("deferrals") or []
                cache["remote", cid] = _remote(cfg, st)
                if _find_passed(st, records, cache):
                    _save(cfg, st, records)
                events: list = []
                for r in records:                       # SPEC-0818
                    if not (_bugless(r) and r.get("failed")):
                        continue
                    try:
                        r["bug"] = _file_check_bug(cfg, st, r)
                    except Exception as e:      # noqa: BLE001 — retried by the next tick
                        detail = str(e) or type(e).__name__
                        if not r.get("bug_error"):
                            events.append(("finding", {
                                "persona": "close", "severity": "major", "gate": "bookkeeping",
                                "title": f"bug for failed post-merge check {r['key']} not filed",
                                "detail": detail, "files": []}))
                        r["bug_error"] = detail
                        continue
                    r.pop("bug_error", None)
                    events.append(("note", {
                        "text": f"post-merge check {r['key']} failed: filed {r['bug']}"}))
                for r in records:
                    if not (_unsettled(r) and r.get("passed")):
                        continue
                    try:
                        done = _close_check_idea(cfg, st, r)
                    except Exception as e:      # noqa: BLE001 — retried by the next tick
                        detail = str(e) or type(e).__name__
                        if not r.get("close_error"):
                            events.append(("finding", {
                                "persona": "close", "severity": "major", "gate": "bookkeeping",
                                "title": f"post-merge check idea {r['idea_id']} not closed",
                                "detail": detail, "files": []}))
                        r["close_error"] = detail
                        continue
                    if done:
                        r["closed"] = True
                        r.pop("close_error", None)
                        events.append(("note", {
                            "text": f"post-merge check {r['key']} passed: {done}"}))
                if events:
                    _save(cfg, st, records)
                for etype, payload in events:
                    store.append_event(cfg, cid, etype, payload)
        except Exception as e:                  # noqa: BLE001 — the others are still read
            errors.append((cid, f"{type(e).__name__}: {e}"))
    return errors


def show_lines(cfg, state: dict) -> list[str]:
    """What `nw campaign show` prints: the setting, config problems and each record."""
    settings, problems = effective(cfg, state.get("project"))
    out = [f"post-merge checks: accept_postmerge {'on' if settings['accept_postmerge'] else 'off'}"]
    out += [f"config problem: {p}" for p in problems]
    out += [f"deferred {r['key']}: follow-up {r.get('idea_id') or '(not captured yet)'}; "
            f"check: {r['how_to_check']}" for r in state.get("deferrals") or []]
    from . import postcheck as PC                                       # SPEC-0827
    out += PC.show_lines(cfg, state)
    from . import park_judge as PJ                                      # SPEC-0710
    out.append(f"park judge: {PJ.settings_text(settings)}")
    if PJ.latest(state):
        out += PJ.describe(PJ.latest(state))
    from . import park_apply as PA                                      # SPEC-0719
    out += PA.lines(PA.listing(cfg, state))
    return out
