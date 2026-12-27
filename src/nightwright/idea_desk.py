"""Ideas desk view models the terminal and the dashboard share (SPEC-0715, moved from
`tui/model.py`): the list row, one idea's facts and the detail view model.

No Textual import and nothing from `tui/`: the dashboard's ideas build imports this."""
from __future__ import annotations

from dataclasses import dataclass, field

from . import report as R
from .spec_links import link_value


@dataclass
class DeskRow:
    """One list-pane row. `task` is the live org Task the detail pane re-reads."""
    id: str
    state: str
    priority: str
    kind: str
    project: str
    epic: str
    age: str
    heading: str
    is_done: bool
    state_style: str
    open_questions: int = 0        # SPEC-0103
    clock_open: bool = False       # SPEC-0103
    score: int | None = None
    snippet: str = ""

    @property
    def kind_glyph(self) -> str:
        return R._kind_cell(self.kind, plain=False)


@dataclass
class DeskDetail:
    """Detail-pane view model, straight off the `nw.idea.v1` payload."""
    id: str
    state: str
    heading: str
    meta: list[str] = field(default_factory=list)
    summary: str = ""
    open_questions: list[str] = field(default_factory=list)
    resolved_questions: list[str] = field(default_factory=list)
    log: list[str] = field(default_factory=list)
    next_hint: str = ""
    state_style: str = ""
    clock_open: bool = False       # SPEC-0103
    clocked_hours: float = 0.0     # SPEC-0103

    @property
    def open_count(self) -> int:
        return len(self.open_questions)

    @property
    def resolved_count(self) -> int:
        return len(self.resolved_questions)


def split_log(body: str) -> list[str]:
    """Split a `** Log` body into newest-first entries.

    `read_idea_enrichment` returns Log as one **string**, not a list: entries are
    `*** [2026-07-30 Thu 16:25]` headlines with prose underneath (SPEC-0031/0032). Anything
    before the first headline (a legacy plain body) becomes one leading entry, so nothing is
    silently dropped.
    """
    entries: list[str] = []
    current: list[str] = []
    for line in (body or "").splitlines():
        if line.startswith("*** "):
            if current:
                entries.append("\n".join(current).strip())
            current = [line[4:].strip()]
        else:
            current.append(line.rstrip())
    if current:
        entries.append("\n".join(current).strip())
    return [e for e in entries if e]


def _row_for(cfg, task, *, now, score=None, snippet="", open_questions=None) -> DeskRow:
    from . import explore as EX
    from .org_write import idea_kind

    return DeskRow(
        id=task.properties.get("ID") or task.id or "",
        state=task.state or "",
        priority=task.priority or "",
        kind=idea_kind(task),
        project=task.properties.get("PROJECT") or "",
        epic=link_value(task.properties, "EPIC") or "",        # SPEC-0116
        age=R._age(task.properties.get("UPDATED"), now=now),
        heading=task.heading or "",
        is_done=task.is_done,
        state_style=R._idea_state_style(task),
        open_questions=(EX.open_question_count(cfg, task) if open_questions is None
                        else open_questions),
        clock_open=EX.clock_fields(task)["clock_open"],
        score=score,
        snippet=snippet,
    )


def _idea_id(task) -> str:
    return (task.properties or {}).get("ID") or task.id or ""


def _prefer_live_ideas_file(cfg, current, challenger) -> bool:
    """True if `challenger` should replace `current` when both share an idea id."""
    import os
    ideas = os.path.expanduser(cfg.get("org_ideas_file") or "")
    if not ideas:
        return False
    try:
        live = os.path.normpath(os.path.realpath(ideas))
        return os.path.normpath(os.path.realpath(challenger.file)) == live and (
            os.path.normpath(os.path.realpath(current.file)) != live)
    except OSError:
        return False


def _dedupe_idea_tasks(cfg, tasks) -> list:
    """Keep one Task per idea id; prefer `org_ideas_file` over historical siblings."""
    best: dict[str, object] = {}
    order: list[str] = []
    for t in tasks:
        iid = _idea_id(t)
        if not iid:
            # no id — keep as-is under a synthetic slot so we don't drop it
            order.append(id(t))
            best[id(t)] = t
            continue
        if iid not in best:
            order.append(iid)
            best[iid] = t
        elif _prefer_live_ideas_file(cfg, best[iid], t):
            best[iid] = t
    return [best[k] for k in order if k in best]


def idea_facts(cfg, task) -> dict:
    """One idea's structured facts (SPEC-0715): the `nw.idea.v1` payload, the Log as entries
    (`log_entries`) and the next step (`next`). The terminal and the dashboard both read these."""
    from .explore import idea_show_payload
    from .workflow import next_step_for_idea

    p = idea_show_payload(cfg, task)
    return {**p, "log_entries": split_log(p.get("log") or ""),
            "next": next_step_for_idea(cfg, task) or ""}


def load_detail(cfg, task) -> DeskDetail:
    """Detail view model for one idea: `idea_facts`, formatted."""
    p = idea_facts(cfg, task)
    meta = [f"kind {p.get('kind') or 'idea'}"]
    for label, key in (("", "project"), ("", "spec"), ("workstream ", "workstream"),
                       ("priority ", "priority")):
        if p.get(key):
            meta.append(f"{label}{p[key]}")
    if p.get("explored"):
        n = p["explored"]
        at = p.get("explored_at")
        meta.append(f"explored {n}×" + (f" (latest {at})" if at else ""))
    for label, key in (("→ folded into ", "folded_into"),
                       ("→ superseded by ", "superseded_by"),
                       ("close reason: ", "close_reason")):
        if p.get(key):
            meta.append(f"{label}{p[key]}")

    # `_classify_question_lines` emits lowercase "open"/"resolved" — not the org keywords.
    open_q, done_q = [], []
    for item in p.get("question_items") or []:
        text = item.get("text") or ""
        if item.get("priority"):
            text = f"[#{item['priority']}] {text}"
        # SPEC-0112 renders rationale in the questions *modal*, not here — the detail pane's
        # question list is a summary, and the modal is where questions are actually worked.
        (done_q if (item.get("state") or "").lower() == "resolved" else open_q).append(text)

    research = p.get("research") or {}
    research_line = ""
    if research.get("root"):
        research_line = f"research {research['root']} ({research.get('source') or 'none'})"
    elif research.get("note"):
        research_line = f"research (none) — {research['note']}"
    if research_line:
        meta.append(research_line)

    return DeskDetail(
        id=p["id"], state=p.get("state") or "", heading=p.get("heading") or "",
        meta=meta, summary=p.get("summary") or "",
        open_questions=open_q, resolved_questions=done_q,
        log=p["log_entries"],
        next_hint=p["next"],
        state_style=R._idea_state_style(task),
        clock_open=bool(p.get("clock_open")),
        clocked_hours=float(p.get("clocked_hours") or 0.0),
    )
