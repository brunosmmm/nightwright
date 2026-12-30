"""Follow-up ideas for non-blocking review findings (SPEC-0207, grouped by SPEC-0239).

At the close step the advisory and waived findings of a campaign that passed review are filed,
idempotently and without ever blocking the merge, as ONE grouped idea per campaign: a checklist
with one `nwfu:<key12>` line per finding, found again through its `:ORIGIN:`
(`review-leftover <campaign id>`, SPEC-0857; the heading carries `nwfug:<campaign id>` for people
to read). A finding's `key` (stable across loops: spec id + normalized title +
cited files) is what carry-over, the `followup` ledger event and the checklist line use. A
finding the review triager sorted `later` is always filed, whatever `review.followups`,
`followup_nits` and `followups_max` say (SPEC-0688). Pure
helpers here; `queue._merge_carry` and `queue._do_close` call them. `group_legacy` is the
one-off migration of the old one-idea-per-finding singles."""
from __future__ import annotations

import hashlib
import os
import re
import unicodedata
from pathlib import Path

import orgparse
from orgparse.node import OrgEnv

from ..spec_links import NONE, link_value, split_ref
from .. import explore as EX
from .. import idea_origin as IO
from .. import org as ORG
from .. import org_write as OW
from ..rules import INTERNAL_PROJECT
from ..specmeta import split_frontmatter
from . import attachments as ATT
from . import store
from .profiles import SEVERITIES, followup_cap, followup_params

MARKER = "nwfu:"
GROUP_MARKER = "nwfug:"                                     # does not contain MARKER
# SPEC-0330: ideas filed before the wt -> nightwright rename carry `wtfu:` / `wtfug:`; readers
# match both, writers use the `nw` spelling only.
LEGACY_MARKER, LEGACY_GROUP_MARKER = "wtfu:", "wtfug:"


def is_follow_up(origin) -> bool:
    """An idea the review filed itself: `origin`, its `:ORIGIN:` value, says so (SPEC-0857)."""
    return IO.class_of(origin) == IO.REVIEW_LEFTOVER


_KINDS = {IO.POSTMERGE_CHECK: "post-merge check", IO.CHECK_FAILED: "failed post-merge check",
          IO.REVIEW_LEFTOVER: "review follow-up"}


def follow_up_kind(origin, title: str) -> str | None:
    """SPEC-0818: what kind of automatic follow-up an idea is, from its `:ORIGIN:` value
    (SPEC-0857); a repeated-failure bug has none and is known by its `title`. None for any other
    idea."""
    from .repeats import PREFIX                             # repeats imports this module
    if kind := _KINDS.get(IO.class_of(origin)):
        return kind
    return "repeated-failure bug" if PREFIX in (title or "") else None


TITLE_MAX, DETAIL_MAX, SLOT_MAX, FILES_MAX = 120, 200, 80, 5
FILED_SEVERITIES = ("major", "minor")

_RANK = {s: i for i, s in enumerate(SEVERITIES)}          # lower = more severe
_LINE_RE = re.compile(r"^- \[[ Xx]\] (?:nw|wt)fu:([0-9a-f]{12})\b", re.M)   # a checklist line
_OVERFLOW_RE = re.compile(r"^- \+\d+ more findings not listed")
_KEY_RE = re.compile(r"[0-9a-f]{12}")                  # a single's `:ORIGIN:` token
_SINGLE_RE = re.compile(r"^(?:nw|wt)fu:([0-9a-f]{12}) \[(SPEC-\d{4})\] (.+)$")   # a legacy single


def finding_key(spec_id, title, files) -> str:
    """`sha1(spec_id | norm_finding_title(title) | ",".join(sorted(files)))` (hex). Non-string
    `files` items (a verdict that failed its schema) are stringified, `None` dropped, so a
    malformed verdict never raises here (SPEC-0408); a list of strings keys as before."""
    from .queue import norm_finding_title                   # queue imports this module
    names = sorted(str(f) for f in files or [] if f is not None)
    raw = f"{spec_id}|{norm_finding_title(title)}|{','.join(names)}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def make_entry(spec_id, finding: dict, origin: str) -> dict:
    """The working entry of one `last_review.advisory` / `waived` / `later` finding."""
    files = list(finding.get("files") or [])
    entry = {"key": finding_key(spec_id, finding.get("title"), files),
             "personas": list(finding.get("personas") or []),
             "severity": finding.get("severity") or "minor",
             "title": finding.get("title") or "", "detail": finding.get("detail"),
             "files": files, "ac": finding.get("ac"), "category": finding.get("category"),
             "origin": origin}
    if origin == "waived":
        entry["waive_reason"] = finding.get("reason")
    if origin == "later":                                   # SPEC-0688
        entry["later_reason"] = finding.get("reason") or None
        if finding.get("unsorted"):
            entry["unsorted"] = True
    return entry


def merge_entry(entries: list, new: dict) -> None:
    """Add `new` to `entries` (a list de-duplicated by key). On a collision the highest
    severity wins, `personas` are unioned and a decision (`waived`, `later`) wins over
    `advisory`; of two decisions the newer one wins (SPEC-0688)."""
    for e in entries:
        if e["key"] != new["key"]:
            continue
        for p in new.get("personas") or []:
            if p not in e["personas"]:
                e["personas"].append(p)
        if _RANK.get(new["severity"], 9) < _RANK.get(e["severity"], 9):
            e.update(severity=new["severity"], detail=new.get("detail"), ac=new.get("ac"),
                     category=new.get("category"))
        if new["origin"] != "advisory":
            for k in ("waive_reason", "later_reason", "unsorted"):
                e.pop(k, None)
            e.update({k: new[k] for k in ("origin", "waive_reason", "later_reason", "unsorted")
                      if k in new})
        return
    entries.append(dict(new, personas=list(new.get("personas") or [])))


def considered(spec_id, carry, review: dict) -> list:
    """The carry ∪ the final review's advisory ∪ waived ∪ later findings, de-duplicated by
    key."""
    out: list = []
    for e in carry or []:
        merge_entry(out, e)
    for origin in ("advisory", "waived", "later"):
        items = review.get(origin)
        for f in items or []:
            merge_entry(out, make_entry(spec_id, f, origin))
    return out


def clean(text) -> str:
    """Org-safe single-line text: control characters become spaces, `[`/`]` are dropped,
    `—` is written `-`, `*` and `:` become spaces (no tag suffix or heading marker forms)."""
    s = "".join(" " if unicodedata.category(c).startswith("C") else c for c in str(text or ""))
    s = s.replace("[", "").replace("]", "").replace("—", "-").replace("*", " ").replace(":", " ")
    return " ".join(s.split())


def idea_text(spec_id, entry: dict) -> str:
    """`nwfu:<key12> [<spec>] <persona>/<slot>: <title> — <detail> (files: …)`; the marker
    leads (alphanumeric, so neither cap nor sanitizing can alter it)."""
    persona = (entry.get("personas") or ["review"])[0]
    slot = clean(entry.get("ac") or entry.get("category"))[:SLOT_MAX].strip()
    head = f"{MARKER}{entry['key'][:12]} [{spec_id}] {clean(persona)}"
    head += f"/{slot}" if slot else ""
    text = f"{head}: {clean(entry.get('title'))[:TITLE_MAX].strip()}"
    detail = clean(entry.get("detail"))[:DETAIL_MAX].strip()
    if detail:
        text += f" — {detail}"
    files = [clean(f) for f in entry.get("files") or [] if clean(f)]
    if files:
        shown = ", ".join(files[:FILES_MAX])
        text += f" (files: {shown}{f', +{len(files) - FILES_MAX} more' if len(files) > FILES_MAX else ''})"
    return text


def legacy_marker(marker: str) -> str:
    """The pre-rename spelling of a follow-up marker (`nwfug:x` -> `wtfug:x`, `nwfu:` -> `wtfu:`)."""
    for new, old in ((GROUP_MARKER, LEGACY_GROUP_MARKER), (MARKER, LEGACY_MARKER)):
        if marker.startswith(new):
            return old + marker[len(new):]
    return marker


def find_marker(cfg, marker: str, *, open_only=False) -> str | None:
    """The `:ID:` of the idea whose headline contains `marker`, looked up in the ideas file
    and its archive through the org reader; None when absent. With `open_only` (SPEC-0266) a
    closed idea counts as absent and only the ideas file is read."""
    spellings = (marker, legacy_marker(marker))
    return _find_node(cfg, lambda node: any(m in (node.heading or "") for m in spellings),
                      marker, open_only=open_only)


def find_origin(cfg, value: str) -> str | None:
    """SPEC-0857: the `:ID:` of the open idea whose `:ORIGIN:` is `value`, in the ideas file."""
    return _find_node(cfg, lambda node: node.properties.get(IO.PROPERTY) == value, value,
                      open_only=True)


def _find_node(cfg, matches, what: str, *, open_only: bool) -> str | None:
    todos, dones = ORG._split_keywords(cfg.get("org_idea_keywords") or [
        "IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "EXPORTED", "SHIPPED", "DROPPED"])
    paths = [os.path.expanduser(cfg["org_ideas_file"])]
    if not open_only:
        paths.append(OW.ideas_archive_path(cfg))
    for path in paths:
        if not os.path.exists(path):
            continue
        root = orgparse.load(path, env=OrgEnv(todos=todos, dones=dones, filename=path))
        for node in root[1:]:
            if open_only and node.todo in dones:
                continue
            if matches(node):
                idea_id = node.properties.get("ID")
                if not idea_id:                             # cannot adopt it; never double-file
                    raise ValueError(f"idea {what} at {path}:{node.linenumber} has no :ID:")
                return idea_id
    return None


def parent_epic(state: dict) -> str | None:
    """The `parent` frontmatter of the governing spec, read in the main checkout."""
    rel = (state.get("spec") or {}).get("rel_path")
    root = (state.get("repo") or {}).get("root")
    if not rel or not root:
        return None
    try:
        fm, _ = split_frontmatter(Path(root, rel).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return link_value(fm, "parent")


def bare_epic(cfg, parent, project) -> str | None:
    """SPEC-0807: the `:EPIC:` an idea of `project` copies from a spec's `parent`. A qualified
    value gives its bare id only when the id means that epic there, else no epic."""
    named, epic_id = split_ref(parent)
    if not named:
        return parent
    from .. import identity as ID
    found = ID.resolve_epic(ID.Index(cfg, breakdowns=False), epic_id, project or INTERNAL_PROJECT)
    return epic_id if found == [named] else None


def group_title(token: str, spec_id, n: int) -> str:
    """`nwfug:<token> [<spec>] review follow-ups (<n> findings)`; `n` counts checklist lines."""
    return (f"{GROUP_MARKER}{token} [{spec_id}] review follow-ups "
            f"({n} finding{'' if n == 1 else 's'})")


def checklist_line(spec_id, entry: dict, pictures=None, campaign=None) -> str:
    """`- [ ] nwfu:<key12> <severity> persona/slot: title — detail (files: …)`: `idea_text`'s
    bounds with the `[<spec>] ` part dropped and the severity after the per-finding marker."""
    marker, rest = idea_text(spec_id, entry).split(" ", 1)
    rest = rest.split(" ", 1)[1]                            # drop "[<spec>]"
    line = f"- [ ] {marker} {clean(entry.get('severity'))} {rest}"
    if pictures:                                            # SPEC-1001
        line = _with_pictures(line, entry, pictures, campaign)
    return line


def _with_pictures(line: str, entry: dict, pictures: list, campaign) -> str:
    """`line` naming the finding's stored pictures, before its `(files: …)` part so that part
    still ends the line (`suggest_cleanup.finding_paths` reads it there). A caption's brackets
    become `[`/`]`, so it cannot be read as a files part."""
    brackets = str.maketrans("()", "[]")
    refs = ATT.short_refs([dict(f, caption=clean(f["caption"]).translate(brackets))
                           for f in pictures])
    part = f" (pictures: {refs} — nw attachments list --campaign {campaign})"
    at = line.rfind(" (files: ") if any(clean(f) for f in entry.get("files") or []) else -1
    return line + part if at < 0 else line[:at] + part + line[at:]


def summary_keys(summary: str) -> list:
    """The key12 of each checklist line (ticked ones too), in order, de-duplicated."""
    return list(dict.fromkeys(_LINE_RE.findall(summary or "")))


def overflow_line(count: int, campaign_id: str) -> str:
    return f"- +{count} more findings not listed (nw campaign show {campaign_id})"


def _group_task(cfg, idea_id: str):
    """The `Task` of a grouped idea (the enrichment reader needs `task.file`)."""
    return OW.resolve_selector(cfg, idea_id)


def open_group_keys(cfg, *, exclude=None) -> dict:
    """`{key12: idea_id}` of the checklist lines of every open review leftover idea (its
    `:ORIGIN:`), except the idea `exclude`. A finding key already includes the spec id
    (SPEC-0857). Only the ideas file is read: an archived idea is closed by construction."""
    out: dict = {}
    for t in ORG.load_tasks(cfg):
        if not t.is_idea or t.is_done or not is_follow_up(t.properties.get(IO.PROPERTY)):
            continue
        idea_id = t.properties.get("ID")
        if not idea_id or idea_id == exclude:
            continue
        for key in summary_keys(EX.read_idea_enrichment(cfg, t)["summary"]):
            out.setdefault(key, idea_id)
    return out


def _open_group(cfg, value: str) -> tuple:
    """`(idea_id, Task)` of the open (active) idea whose `:ORIGIN:` is `value`, else
    `(None, None)`; a closed group is never a migration target."""
    for t in ORG.load_tasks(cfg):
        if (t.is_idea and not t.is_done and t.properties.get(IO.PROPERTY) == value
                and t.properties.get("ID")):
            return t.properties["ID"], t
    return None, None


def _dropped(items: list, enabled: bool, nits: bool) -> list:
    """The findings that the profile keeps out of the idea (SPEC-0688), each with the reason:
    `followups_off` or `nits_off`. Never a `later` finding."""
    return [{"severity": e["severity"], "title": e["title"], "origin": e["origin"],
             "why": "nits_off" if enabled else "followups_off"}
            for e in items if e["origin"] != "later"
            and (not enabled or (e["severity"] == "nit" and not nits))]


def _later_unfiled(items: list, events: list) -> None:
    """One `note` naming the `later` findings that a failed write left out of the idea."""
    names = [e["title"] for e in items if e["origin"] == "later"]
    if names:
        events.append(_note(f"sorted later but not filed ({len(names)}): " + "; ".join(names)))


def _note(text: str):
    return ("note", {"text": text, "author": "queue"})


def file_followups(cfg, state: dict, profile: dict) -> tuple[list, dict]:
    """File the follow-up idea of the campaign about to close. Returns `(events, summary)`:
    the `followup` / `note` events for `StepResult.events_before` and the
    `{filed, unfiled, waived, capped, dropped, idea_id}` summary for `StepResult.followups`.
    Never raises: any failure becomes a `note` event and the affected findings are `unfiled`."""
    events: list = []
    summary: dict = {"filed": [], "unfiled": [], "waived": [], "capped": [], "dropped": [],
                     "idea_id": None}
    pending: list = []                                      # findings still to be handled
    try:
        _file(cfg, state, profile or {}, events, summary, pending)
    except Exception as e:                                  # the filer never blocks a merge
        events.append(_note(f"follow-ups: filer failed: {e!r}"))
        _later_unfiled(pending, events)
        for item in pending:                                # not reported anywhere yet
            summary["unfiled"].append({"severity": item["severity"], "title": item["title"],
                                       "error": repr(e)})
    return events, summary


def _event(e: dict, idea_id) -> tuple:
    return ("followup", {
        "persona": (e["personas"] or [None])[0], "severity": e["severity"],
        "title": e["title"], "key": e["key"], "idea_id": idea_id, "origin": e["origin"]})


def file_out_of_scope(cfg, state: dict, profile: dict, entries: list) -> tuple[list, dict]:
    """SPEC-0555: file the collator's out-of-scope findings (`collator.followup_entries`) into
    the campaign's grouped idea now, during the loop, through the same path as the close
    (`followup` events keyed by finding key, the `nwfug:<campaign>` group, the cap). Returns
    `(events, summary)` like `file_followups`; never raises. A key already filed (an earlier
    loop, another open group) is not filed again, and the close skips it (its `followup`
    event is on the ledger)."""
    events: list = []
    summary: dict = {"filed": [], "unfiled": [], "waived": [], "capped": [], "dropped": [],
                     "idea_id": None}
    pending: list = []
    try:
        _file(cfg, state, profile or {}, events, summary, pending, items=entries)
    except Exception as e:                                  # never blocks the review
        events.append(_note(f"out-of-scope follow-ups: filer failed: {e!r}"))
        for item in pending:
            summary["unfiled"].append({"severity": item["severity"], "title": item["title"],
                                       "error": repr(e)})
    return events, summary


def _file(cfg, state, profile, events, summary, pending, items=None) -> None:
    spec_id, cid = state.get("spec_id"), state["id"]
    enabled, nits = followup_params(profile)
    if items is None:
        items = considered(spec_id, state.get("review_carry"), state.get("last_review") or {})
        summary["waived"] = [{"severity": e["severity"], "title": e["title"],
                              "waive_reason": e.get("waive_reason")}
                             for e in items if e["origin"] == "waived"]
    summary["dropped"] = _dropped(items, enabled, nits)
    wanted = FILED_SEVERITIES + (("nit",) if nits else ())
    items = sorted((e for e in items if e["origin"] == "later"          # SPEC-0688: always
                    or (enabled and e["severity"] in wanted)),
                   key=lambda e: (e["origin"] != "later", _RANK.get(e["severity"], 9),
                                  e["origin"] != "advisory", e["title"]))
    if not items:
        return
    pending.extend(items)                                   # the outer guard reports leftovers

    def report(e, idea_id, ev=True):
        pending.remove(e)
        if ev:
            events.append(_event(e, idea_id))
        summary["filed"].append({"severity": e["severity"], "title": e["title"],
                                 "idea_id": idea_id, "origin": e["origin"]})

    known = {e["key"]: e for e in store.read_ledger(cfg, cid, types=["followup"])}
    left = []
    for e in items:                                         # 1: filed by an earlier run
        prior = known.get(e["key"])
        if prior is None:
            left.append(e)
            continue
        pending.remove(e)
        summary["filed"].append({"severity": e["severity"], "title": e["title"],
                                 "idea_id": prior.get("idea_id"),
                                 "origin": prior.get("origin") or e["origin"]})

    # SPEC-0266: the group read-modify-write runs under the (re-entrant) org lock, so another
    # writer's Summary edit waits for it instead of being overwritten with a stale copy
    IO.backfill(cfg)            # SPEC-0857: before the lock; a failure leaves them all unfiled
    mine = IO.review_leftover(cid)
    with OW.org_write_lock(cfg):
        # adopt an open own group (crash after add_idea); a closed one counts as absent
        own = find_origin(cfg, mine)
        own_task = _group_task(cfg, own) if own else None
        own_text = EX.read_idea_enrichment(cfg, own_task)["summary"] if own else ""
        own_keys = summary_keys(own_text)
        summary["idea_id"] = own

        recovered = [e for e in left if e["key"][:12] in own_keys]  # 2: line written, no event
        for e in recovered:
            report(e, own)
        left = [e for e in left if e not in recovered]
        recovered_keys = {e["key"][:12] for e in recovered}

        if left:                                            # 3: listed in another open group
            elsewhere = open_group_keys(cfg, exclude=own)
            for e in [e for e in left if e["key"][:12] in elsewhere]:
                report(e, elsewhere[e["key"][:12]])
            left = [e for e in left if e["key"][:12] not in elsewhere]

        cap = followup_cap(profile)                         # 4: sort and cap
        kept, capped = left, []
        if cap > 0:
            # SPEC-0688: a `later` finding is never capped and takes no room
            free = {e["key"][:12] for e in items if e["origin"] == "later"} | {
                k[:12] for k, e in known.items() if e.get("origin") == "later"}
            lines_before = sum(1 for k in own_keys if k not in recovered_keys and k not in free)
            room = max(0, cap - lines_before
                       - sum(1 for e in recovered if e["origin"] != "later"))
            late = [e for e in left if e["origin"] == "later"]
            rest = [e for e in left if e["origin"] != "later"]
            kept, capped = late + rest[:room], rest[room:]
        for e in capped:
            pending.remove(e)
            summary["capped"].append({"severity": e["severity"], "title": e["title"]})

        if not kept and not own:
            return
        try:                                                # 5: write the group
            group = own
            if group is None:
                _, _, group = OW.add_idea(
                    cfg, group_title(cid, spec_id, 0),
                    project=state.get("project") or INTERNAL_PROJECT,      # SPEC-0849
                    epic=bare_epic(cfg, parent_epic(state), state.get("project")) or NONE,
                    kind="improvement", origin=mine)
                summary["idea_id"] = group
                if find_origin(cfg, mine) != group:
                    events.append(_note(f"follow-up group {group}: not found by its "
                                        f":ORIGIN: {mine}"))
            lines = [ln for ln in own_text.splitlines() if not _OVERFLOW_RE.match(ln)]
            pictures = ATT.finding_pictures(cfg, state)
            lines += [checklist_line(spec_id, e, pictures.get(e["key"]), cid)
                      for e in kept if e["key"][:12] not in own_keys]
            if capped:
                lines.append(overflow_line(len(capped), cid))
            text = "\n".join(lines).strip()
            if text != own_text.strip():
                EX.set_summary(cfg, group, text)
            title = group_title(cid, spec_id, len(summary_keys(text)))
            if own_task is None or own_task.heading != title:
                EX.retitle_idea(cfg, group, title)
        except Exception as err:                            # 6: merge goes on
            events.append(_note(f"follow-ups not filed: {err!r}"))
            _later_unfiled(kept, events)
            for e in kept:
                pending.remove(e)
                summary["unfiled"].append({"severity": e["severity"], "title": e["title"],
                                           "error": repr(err)})
            return
    for e in kept:
        report(e, group)


# ---- migration of the SPEC-0207 singles (SPEC-0239) -------------------------------------------

_IDEA_NUM = re.compile(r"IDEA-(\d+)")


def _idea_order(t):
    m = _IDEA_NUM.match(t.properties.get("ID") or "")
    return int(m.group(1)) if m else 0


def group_legacy(cfg, *, apply: bool) -> dict:
    """Fold the open single `nwfu:` ideas into one grouped idea per spec (`legacy-<SPEC>`) and
    close the singles as DROPPED with FOLDED_INTO the group. Returns the
    `nw.ideas.group_followups.v1` report; without `apply` nothing is written. Migrated lines
    (`nwfu:<key12> <rest of heading> (was IDEA-NNN)`) differ in shape from filer lines on
    purpose: dedup reads only the key12 token."""
    IO.backfill(cfg)                                        # SPEC-0857
    ORG.invalidate_tasks_cache()
    by_spec: dict = {}
    for t in sorted((t for t in ORG.load_tasks(cfg) if t.is_idea and not t.is_done),
                    key=_idea_order):
        origin = IO.parse(t.properties.get(IO.PROPERTY))
        single = bool(origin and origin.cls == IO.REVIEW_LEFTOVER
                      and _KEY_RE.fullmatch(origin.ref))           # not a group's token
        m = _SINGLE_RE.match(t.heading)
        if single and m and t.properties.get("ID"):
            by_spec.setdefault(m.group(2), []).append((t, m.group(1), m.group(3)))
    groups = []
    for spec_id in sorted(by_spec):
        singles = by_spec[spec_id]
        token = f"legacy-{spec_id}"
        target, target_task = _open_group(cfg, IO.review_leftover(token))
        listed = open_group_keys(cfg)                       # includes the target
        text = EX.read_idea_enrichment(cfg, target_task)["summary"] if target else ""
        lines, new_keys, fold = [], set(summary_keys(text)), {}
        for t, key, rest in singles:
            sid = t.properties["ID"]
            if key in listed:
                fold[sid] = listed[key]
            else:                                           # folds into the group itself
                if key not in new_keys:
                    new_keys.add(key)
                    lines.append(f"- [ ] {MARKER}{key} {rest} (was {sid})")
                fold[sid] = None
        groups.append({"spec_id": spec_id, "singles": [t.properties["ID"] for t, _, _ in singles],
                       "target": target or "new", "lines": lines, "_fold": fold, "_text": text, "_first": singles[0][0],
                       "group_id": target})
    if apply:
        for g in groups:
            _apply_group(cfg, g)
    for g in groups:
        for k in ("_fold", "_text", "_first"):
            g.pop(k)
        if not apply:
            g.pop("group_id")
    return {"schema": "nw.ideas.group_followups.v1", "written": apply, "groups": groups,
            "singles": sum(len(g["singles"]) for g in groups)}


def _apply_group(cfg, g: dict) -> None:
    spec_id, token = g["spec_id"], f"legacy-{g['spec_id']}"
    group = g["group_id"]
    if group is None and g["lines"]:
        first = g["_first"]
        # SPEC-0849: `first.project` would fall back to the org file's name
        own = (first.properties.get("PROJECT") or "").strip()
        _, _, group = OW.add_idea(cfg, group_title(token, spec_id, 0),
                                  project=own or INTERNAL_PROJECT, epic=first.epic or NONE,
                                  kind="improvement", origin=IO.review_leftover(token))
    if group is not None:                                   # also repairs a crashed retitle
        text = "\n".join([*g["_text"].splitlines(), *g["lines"]]).strip()
        if text != g["_text"].strip():
            EX.set_summary(cfg, group, text)
        EX.retitle_idea(cfg, group, group_title(token, spec_id, len(summary_keys(text))))
    g["group_id"] = group
    from . import idea_care as IC
    for sid in g["singles"]:
        if not IC.may_close(cfg, sid, rule="followups-grouped"):        # SPEC-0885
            continue
        into = g["_fold"][sid] or group
        IC.close(cfg, sid, "drop", by="rule followups-grouped", person=True, folded_into=into,
                 action="closed as merged", why="merged into grouped review follow-ups",
                 evidence=[into])
