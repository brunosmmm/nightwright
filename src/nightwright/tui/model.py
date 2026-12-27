"""View models for the ideas desk (SPEC-0100).

No Textual import here on purpose: the desk's whole data layer is testable on a base install,
and the widget code stays a thin renderer over these dataclasses. Every value comes from the
same library calls the classic CLI uses — `collect_idea_tasks` / `search_idea_tasks` /
`idea_show_payload` — so the desk can never disagree with `nw ideas` or `nw idea show`.
"""
from __future__ import annotations

import datetime as dt
from dataclasses import dataclass

from .. import report as R
from ..idea_desk import (DeskDetail, DeskRow, _dedupe_idea_tasks, _idea_id,
                         _prefer_live_ideas_file, _row_for, load_detail, split_log)

# States on the done side of `org_idea_keywords`' `|` are "non-active". The desk never
# hardcodes that vocabulary: `all_done` on the collectors is the same switch `nw ideas --all`
# flips, so a custom `#+TODO` line stays honest.


def load_rows(cfg, *, query=None, all_done=False, state=None, kind=None, tag=None,
              project=None, workstream=None, priority=None, sort=None, desc=False,
              limit=0, now=None, epic=None) -> list[tuple[DeskRow, object]]:
    """`[(DeskRow, Task)]` for the list pane.

    With `query`, ranked `search_idea_tasks` hits (which always scan open+closed, so the
    non-active switch does not apply — the same rule as `nw ideas --query`). Without one,
    `collect_idea_tasks` in freshness order, narrowed to active states unless `all_done`.

    Duplicate `:ID:` values across org files (e.g. a copied rotation sibling under the same
    `org_files` dir) are collapsed so the desk DataTable never raises Textual's
    `DuplicateKey` when row keys are idea ids.
    """
    now = now or dt.datetime.now(tz=cfg.get("_tz"))
    filters = dict(state=state, kind=kind, tag=tag, project=project,
                   workstream=workstream, priority=priority, epic=epic)
    if query and query.strip():
        hits = R.search_idea_tasks(cfg, query, limit=limit, **filters)
        tasks_scored = [(t, s, snip) for t, s, snip in hits]
        tasks_scored = _dedupe_scored_idea_tasks(cfg, tasks_scored)
        return [(_row_for(cfg, t, now=now, score=s, snippet=snip), t)
                for t, s, snip in tasks_scored]
    tasks = R.collect_idea_tasks(cfg, all_done=all_done, sort=sort, desc=desc, **filters)
    tasks = _dedupe_idea_tasks(cfg, tasks)
    return [(_row_for(cfg, t, now=now), t) for t in tasks]


def _dedupe_scored_idea_tasks(cfg, scored) -> list:
    best: dict[str, tuple] = {}
    order: list[str] = []
    for t, s, snip in scored:
        iid = _idea_id(t)
        if not iid:
            key = str(id(t))
            order.append(key)
            best[key] = (t, s, snip)
            continue
        if iid not in best:
            order.append(iid)
            best[iid] = (t, s, snip)
        elif _prefer_live_ideas_file(cfg, best[iid][0], t):
            best[iid] = (t, s, snip)
    return [best[k] for k in order]



# --- mutations (SPEC-0102) ---------------------------------------------------------------
#
# Thin named wrappers over the *existing* library mutators. The desk calls these; it never
# shells out to `nw` and never invents a write rule of its own (SPEC-0098 invariant). Keeping
# them here rather than in the widget layer means every mutation is testable without Textual.


def capture_idea(cfg, text: str, *, project: str | None = None) -> str:
    """Capture a new idea; returns its `IDEA-NNN` id (`add_idea` → `(path, headline, id)`).

    `project` is passed to `add_idea` rather than patched on afterwards (SPEC-0109), so the
    idea is *written* with its project — one write, and never a moment where it exists
    unassociated.
    """
    from ..org_write import add_idea

    if not (text or "").strip():
        raise ValueError("idea text must not be empty")
    project = (project or "").strip() or None
    _path, _headline, idea_id = add_idea(cfg, text.strip(), project=project)
    return idea_id or ""


def known_project_choices(cfg) -> list[str]:
    """Project names for the desk's chooser (SPEC-0139).

    Same names as `nw projects --json` / `projects_payload` — mappings ∪ outbox_targets ∪
    Meta-Tools — not mappings-only `known_projects` (SPEC-0018), which left the desk empty
    when operators only had outbox targets.
    """
    from ..rules import projects_payload

    try:
        return [p["name"] for p in projects_payload(cfg)["projects"]]
    except (OSError, ValueError, KeyError, TypeError):
        # KeyError: `load_mappings` wants `config_dir`. A config without one is unusual, but
        # "no projects resolvable" must degrade to an empty chooser, never break capture.
        return []


def apply_mutation(cfg, action: str, selector: str, **kw):
    """Dispatch one desk action to its library mutator.

    A single table rather than a method per binding: the desk's job is to name an action and
    hand over: every write rule stays in `explore` / `org_write`, and an unknown action is a
    programming error caught here rather than a silent no-op in a key handler.
    """
    from .. import explore as EX

    if action == "log":
        return EX.append_log(cfg, selector, kw["note"])
    if action == "summary":
        return EX.set_summary(cfg, selector, kw["text"])
    if action == "retitle":
        return EX.retitle_idea(cfg, selector, kw["title"])
    if action == "explored":
        return EX.mark_explored(cfg, selector)
    if action == "question_add":
        return EX.add_question(cfg, selector, kw["text"])
    if action == "question_resolve":
        return EX.resolve_question(cfg, selector, kw["index"])
    if action == "question_unresolve":
        return EX.unresolve_question(cfg, selector, kw["index"])
    if action == "question_edit":
        return EX.edit_question(cfg, selector, kw["index"], kw["text"])
    if action == "question_body":                                    # SPEC-0112
        return EX.set_question_body(cfg, selector, kw["index"], kw["text"])
    if action == "question_delete":
        return EX.delete_question(cfg, selector, kw["index"])

    from .. import org_write as W                                    # SPEC-0103

    if action == "kind":
        return W.set_idea_kind(cfg, selector, kw["value"])
    if action == "priority":
        return W.set_idea_priority(cfg, selector, kw["value"])
    if action == "workstream":
        return W.set_idea_workstream(cfg, selector, kw["value"])
    if action == "project":                                          # SPEC-0109
        return W.set_idea_project(cfg, selector, kw["value"])
    if action == "ext_set":                                          # SPEC-0122
        from ..idea_ext import set_idea_extension
        return set_idea_extension(cfg, selector, kw["key"], kw["value"])
    if action == "ext_clear":                                        # SPEC-0122
        from ..idea_ext import clear_idea_extension
        return clear_idea_extension(cfg, selector, kw["key"])
    if action == "tags":
        return W.set_idea_tags(cfg, selector, kw["tags"])
    if action == "close":
        return EX.close_idea(cfg, selector, outcome=kw["outcome"], reason=kw.get("reason"))
    if action == "state":                                            # SPEC-0135
        return EX.set_idea_state(cfg, selector, kw["value"])
    if action == "clock_in":
        return W.clock_in(cfg, selector)
    if action == "clock_out":
        return W.clock_out(cfg, selector)
    raise ValueError(f"unknown desk action {action!r}")


# --- hub (SPEC-0104) ----------------------------------------------------------------------


@dataclass
class HubLine:
    """One row in the hub tab. `idea_id` is set only when the row can be drilled into."""
    section: str
    left: str
    text: str
    meta: str = ""
    idea_id: str | None = None
    hint: str = ""
    style: str = ""


def load_hub(cfg, *, tasks_slice="today", **filters) -> tuple[list[HubLine], str]:
    """Flatten `hub_payload` (`nw.hub.v1`) into display lines + a summary.

    Read-only by construction: this reads the same payload `nw hub --json` emits and never
    calls a writer. Only *idea* rows carry an `idea_id`, so drilling into detail can only reach
    things the ideas desk already shows; spec rows offer a copyable CLI hint instead of a
    wizard (SPEC-0052's "hub is not a write surface" stands).
    """
    payload = R.hub_payload(cfg, tasks_slice=tasks_slice, **filters)
    lines: list[HubLine] = []

    for row in payload.get("ideas") or []:
        oq = row.get("open_questions") or 0                      # SPEC-0103
        meta = " · ".join(x for x in (
            row.get("project") or "",
            f"{oq} open q" if oq else "",
            "◕ clocked in" if row.get("clock_open") else "",
        ) if x)
        lines.append(HubLine("ideas", row.get("id") or "", row.get("heading") or "",
                             meta=meta, idea_id=row.get("id"),
                             hint=row.get("next") or ""))

    for row in payload.get("internal") or []:
        meta = " · ".join(x for x in (row.get("status") or "", row.get("milestone") or "",
                                      row.get("parent") or "") if x)
        lines.append(HubLine("internal specs", row.get("id") or "", row.get("title") or "",
                             meta=meta, hint=f"nw spec generate {row.get('id') or ''}".strip()))

    for row in payload.get("outbound") or []:
        meta = " · ".join(x for x in (row.get("status") or "", row.get("project") or "",
                                      row.get("target_repo") or "") if x)
        lines.append(HubLine("outbound", row.get("id") or "", row.get("title") or "",
                             meta=meta, hint=f"nw spec export {row.get('id') or ''}".strip()))

    today = payload.get("today") or {}
    for row in today.get("tasks") or []:
        meta = " · ".join(x for x in (row.get("state") or "", row.get("project") or "",
                                      row.get("deadline") or row.get("scheduled") or "") if x)
        lines.append(HubLine(f"tasks ({today.get('slice') or 'today'})",
                             row.get("id") or "", row.get("heading") or "", meta=meta))

    summary = (f"{len(payload.get('ideas') or [])} ideas · "
               f"{len(payload.get('internal') or [])} internal · "
               f"{len(payload.get('outbound') or [])} outbound · "
               f"{payload.get('stale_ideas', 0)} stale · "
               f"{payload.get('ideas_with_open_questions', 0)} with open Qs")
    return lines, summary


def search_tokens(query: str | None) -> list[str]:
    """Tokens to highlight for `query` (SPEC-0106) — the **searcher's own** tokeniser.

    Routed through `tokenize_idea_query` on purpose: highlighting that used a different split
    would mark text the search never matched on, which is a lie about the result set. The desk
    defines no tokenising or matching of its own.
    """
    return R.tokenize_idea_query(query or "")
