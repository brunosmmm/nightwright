"""SPEC-0401: a seeded data dir for the dashboard tests (snapshot, cache, CLI, read-only; the
server and page specs reuse it). One active campaign with cost and cap, a PARKED
`human_decision` campaign with an open ESC-0001 (plus an answered ESC-0002 and a withdrawn
ESC-0003, which the inbox must leave out), a `main_dirty` park, a `main_not_on_base` park, a
delivered (merged) campaign, a lease file, and an `events.jsonl` larger than 256 KiB whose tail
holds the recent events. Everything is written directly (no notifier, no mail, no follower)."""
from __future__ import annotations

import datetime as dt
import json
from pathlib import Path

import yaml

from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import lease as L
from nightwright.agentic import collator, packet
from nightwright.agentic.followups import finding_key
from nightwright.agentic import store as S

ACTIVE = "SPEC-0901-20261103-aaaa"
DECISION = "SPEC-0902-20261103-bbbb"
DIRTY = "SPEC-0903-20261103-cccc"
MERGED = "SPEC-0904-20261103-dddd"
OFF_BASE = "SPEC-0905-20261103-ffff"
AGENTIC = {"lease_ttl_s": 120}
# event types in the tail, in file order (the old `merged` before the window must not show)
TAIL_TYPES = ["parked", "note", "escalation", "cost_warning", "merged", "admitted",
              "run_failed", "parked"]


def _iso(now, minutes_ago=0):
    return (now - dt.timedelta(minutes=minutes_ago)).isoformat(timespec="seconds")


def make_cfg(data_dir: Path, config_dir: Path) -> dict:
    return {"data_dir": str(data_dir), "config_dir": str(config_dir),
            "agentic": dict(AGENTIC), "outbox_targets": {}, "specs_dir": str(data_dir / "specs"),
            "develops_nw": True}                          # SPEC-0861: nw's own project is listed


def _campaign(cfg, cid, state, now, *, updated_min=1, created_min=30, **extra):
    st = {"id": cid, "kind": "implement", "spec_id": cid[:9], "project": "Meta-Tools",
          "profile": "balanced", "state": state, "created_at": _iso(now, created_min),
          "repo": {"base": "main", "branch": f"nw/{cid}"}, "park": None,
          "counters": {"loops": 1, "runs": 1, "parks": 0},
          "cost": {"total_usd": 1.25, "cap_usd": 10.0}, **extra}
    S.create_campaign(cfg, st)
    p = S.campaign_dir(cfg, cid) / "state.json"          # control updated_at (write_state stamps it)
    raw = json.loads(p.read_text())
    raw["updated_at"] = _iso(now, updated_min)
    p.write_text(json.dumps(raw))
    return cid


REVIEWER = "conformance_reviewer"
UNMET_AC = "AC 4 output is sorted"
LONG_DETAIL = "d" * 400


def review(unmet=(UNMET_AC,)) -> dict:
    """A stored `last_review` (SPEC-0403): one reviewer's `fix` verdict with two blocking
    (`major`) findings, the second with a 400-character detail, and `unmet` ACs."""
    return {"verdicts": {REVIEWER: {
        "verdict": "fix", "score": 40, "fix_brief": "x", "loop": 0, "run": "002-r",
        "findings": [{"severity": "major", "title": "Wrong order", "files": ["a.py"]},
                     {"severity": "major", "title": "Missing check", "files": ["b.py"],
                      "detail": LONG_DETAIL}],
        "ac_assessment": [*[{"ac": a, "met": False} for a in unmet],
                          {"ac": "AC 5 other", "met": True}]}}}


def _event(i, type_, now, campaign=None, **data):
    return {"schema": E.SCHEMA, "id": i, "ts": _iso(now), "type": type_, "campaign": campaign,
            "spec_id": campaign[:9] if campaign else None, "project": "Meta-Tools",
            "by": "queue", "data": data}


def seed(tmp_path: Path, now=None) -> dict:
    """Seed `tmp_path/data` (+ `tmp_path/config/config.yaml` for a subprocess `nw`). Returns
    `cfg` with `NW_DATA_DIR` / `NW_CONFIG_DIR` env for a subprocess under `env`."""
    now = now or dt.datetime.now().astimezone()
    data, conf = tmp_path / "data", tmp_path / "config"
    data.mkdir(parents=True, exist_ok=True)
    conf.mkdir(parents=True, exist_ok=True)
    (conf / "config.yaml").write_text(yaml.safe_dump({"agentic": AGENTIC}))
    cfg = make_cfg(data, conf)
    _campaign(cfg, ACTIVE, "IMPLEMENTING", now)
    _campaign(cfg, DECISION, "PARKED", now, park={
        "reason": "human_decision", "detail": "ESC-0001: ship it?", "since": _iso(now, 5),
        "resume_to": "IMPLEMENTING", "escalated_from": "loop_exhausted"},
        last_review=review())                          # SPEC-0403: the inbox reads it
    _campaign(cfg, DIRTY, "PARKED", now, park={
        "reason": "main_dirty", "detail": "main checkout has uncommitted tracked changes",
        "since": _iso(now, 3), "resume_to": "CLOSING"})
    _campaign(cfg, OFF_BASE, "PARKED", now, park={
        "reason": "main_not_on_base", "detail": "main checkout is on branch feat-x",
        "since": _iso(now, 2), "resume_to": "CLOSING"})
    _campaign(cfg, MERGED, "MERGED", now, updated_min=10, created_min=60,
              close={"mode": "merge", "merged_sha": "abcdef1234567", "pr_url": None})
    ESC._create(cfg, {"by": "conductor", "campaign": DECISION, "spec_id": DECISION[:9],
                      "project": "Meta-Tools", "question": "ship it?\nmore context",
                      "options": [{"n": 1, "label": "yes"}, {"n": 2, "label": "no"}],
                      "recommendation": 1, "facts": [], "park": None, "kind": None})
    for status, extra in (("answered", {"answer": 1, "answered_by": "human",
                                        "answered_at": _iso(now, 1)}),
                          ("withdrawn", {"withdrawn": {"by": "conductor", "reason": "moot"}})):
        rec = ESC._create(cfg, {"by": "conductor", "campaign": None, "spec_id": None,
                                "project": "Meta-Tools", "question": f"{status} one?",
                                "options": [], "recommendation": None, "facts": [],
                                "park": None, "kind": None})
        ESC._mutate(cfg, rec["id"], lambda r, s=status, x=extra: r.update(status=s, **x))
    L.lease_path(cfg).write_text(json.dumps({"pid": 999999, "host": "nowhere",
                                             "heartbeat_at": _iso(now, 10)}))
    lines, i = [], 0
    i += 1
    lines.append(_event(i, "merged", now, MERGED, merged_sha="old0000"))   # outside the window
    filler = "x" * 400
    size = 0
    while size < 300 * 1024:
        i += 1
        ev = _event(i, "note", now, text=filler)
        size += len(json.dumps(ev)) + 1
        lines.append(ev)
    reasons = {"parked": {"reason": "main_dirty", "detail": "d", "resume_to": "CLOSING"}}
    for t in TAIL_TYPES:
        i += 1
        cid = {"merged": MERGED, "escalation": DECISION}.get(t, DIRTY if t == "parked" else ACTIVE)
        lines.append(_event(i, t, now, cid, **reasons.get(t, {})))
    with open(E.events_path(cfg), "w", encoding="utf-8") as f:
        for ev in lines:
            f.write(json.dumps(ev) + "\n")
    env = {"NW_DATA_DIR": str(data), "NW_CONFIG_DIR": str(conf)}
    return {"cfg": cfg, "env": env, "now": now, "data": data}


# ---- SPEC-0610: the flow cards fixture ----------------------------------------------------

LOOPING = "SPEC-0921-20261103-aaaa"      # IMPLEMENTING after two gate fix loops
HANDLED = "SPEC-0922-20261103-bbbb"      # PARKED, the conductor's
PAUSED = "SPEC-0923-20261103-cccc"       # WAITING to resume gating
UNSPECCED = "IDEA-0924-20261103-dddd"    # an idea campaign with no spec yet
UNSPECCED_HEADING = "Show what each campaign is about"


def _ledger(cfg, cid, now, *states):
    """Append one transition per step of `states` to the campaign's ledger."""
    with open(S.campaign_dir(cfg, cid) / "ledger.jsonl", "a", encoding="utf-8") as f:
        for i, (frm, to) in enumerate(zip(states, states[1:])):
            f.write(json.dumps({"type": "transition", "ts": _iso(now, len(states) - i),
                                "from": frm, "to": to}) + "\n")


def seed_flow(tmp_path: Path, now=None) -> dict:
    """`seed` plus a looping, a conductor-parked and a waiting campaign."""
    fx = seed(tmp_path, now)
    cfg, now = fx["cfg"], fx["now"]
    _ledger(cfg, DECISION, now, "IMPLEMENTING", "PARKED")     # a human park with a node
    _campaign(cfg, LOOPING, "IMPLEMENTING", now,
              counters={"loops": 2, "runs": 4, "parks": 0})
    _ledger(cfg, LOOPING, now, "IMPLEMENTING", "GATING", "TRIAGING", "IMPLEMENTING", "GATING",
            "TRIAGING", "IMPLEMENTING")
    _campaign(cfg, HANDLED, "PARKED", now, park={
        "reason": "loop_exhausted", "detail": "3 loops", "since": _iso(now, 4),
        "resume_to": "IMPLEMENTING"})
    _ledger(cfg, HANDLED, now, "IMPLEMENTING", "GATING", "PARKED")
    _campaign(cfg, PAUSED, "WAITING", now, waiting={
        "reason": "close_train", "since": _iso(now, 3), "resume_to": "GATING"})
    _ledger(cfg, PAUSED, now, "IMPLEMENTING", "GATING", "WAITING")
    _campaign(cfg, UNSPECCED, "IMPLEMENTING", now, kind="idea", spec_id=None,  # SPEC-0627
              idea={"id": "IDEA-0924", "heading": UNSPECCED_HEADING})
    return fx


# ---- SPEC-0611: the drilldown's flow graph ----------------------------------------------

DRILL = "SPEC-0931-20261103-dddd"         # looped, parked and resumed; 26 runs, review open


def seed_drill(tmp_path: Path, now=None) -> dict:
    """`seed_flow` plus `DRILL`: more than 20 runs (the oldest the first implementer's), an
    `other` transition (GATING -> IMPLEMENTING), an unplaced persona, a divergence visit with
    transitions only, an unparsable ledger line and an open reviewer run."""
    fx = seed_flow(tmp_path, now)
    cfg, now = fx["cfg"], fx["now"]
    _campaign(cfg, DRILL, "REVIEWING", now, created_min=600,
              counters={"loops": 2, "runs": 26, "parks": 1})
    events, runs, at, cur = [], [], [500], ["QUEUED"]

    def add(kind, **fields):
        at[0] -= 1
        # `create_campaign` wrote the `open` event, seq 1
        events.append({"seq": len(events) + 2, "ts": _iso(now, at[0]), "type": kind,
                       "by": "runner", **fields})

    def move(to, reason=None):
        add("transition", **{"from": cur[0], "to": to, "reason": reason})
        cur[0] = to

    def run(persona, cost=1.0, duration=60.0, ended=True):
        rid = f"{len(runs) + 1:03}-{persona}"
        add("run.start", run_id=rid, persona=persona, model="opus")
        record = {"persona": persona, "model": "opus", "started_at": events[-1]["ts"]}
        if ended:
            record.update(cost_usd=cost, duration_s=duration, exit_code=0)
            add("run.end", run_id=rid, persona=persona, exit_code=0, cost_usd=cost,
                duration_s=duration)
        runs.append((rid, record, ended))

    move("OPENING", "admitted")
    move("IMPLEMENTING", "opened")
    run("implementer", 2.0)
    move("GATING", "implemented")
    add("note", text="gating", author="t")
    add("gate_waiting", slots=2, held=[], waited_s=5)         # a quiet story line
    move("IMPLEMENTING", "triage_fix")                       # other: gate_run has no such edge
    move("GATING", "implemented")
    move("REVIEWING", "gates_green")
    for persona in (packet.MARSHAL, "conformance_reviewer", collator.NAME, "review_triager"):
        run(persona, 0.5, 30.0)
    move("DIVERGENCE_TRIAGE", "diverged")                    # transitions only
    move("IMPLEMENTING", "review_fix")
    for _ in range(19):
        run("implementer", 0.1, 10.0)
    run("mystery", 0.25)
    move("PARKED", "human_decision")
    add("note", text="while parked", author="t")
    move("IMPLEMENTING", "resumed")
    move("GATING", "implemented")
    move("REVIEWING", "gates_green")
    add("note", text="review open", author="t")
    run("conformance_reviewer", ended=False)

    root = S.campaign_dir(cfg, DRILL)
    with open(root / "ledger.jsonl", "a", encoding="utf-8") as f:
        f.write("".join(json.dumps(e) + "\n" for e in events) + "{not json\n")
    for rid, record, ended in runs:
        d = S.runs_dir(cfg, DRILL) / rid
        d.mkdir(parents=True)
        (d / "run.json" if ended else d / "request.json").write_text(json.dumps(record))
    return fx


# ---- SPEC-0613: two review loops of lean artifacts -------------------------------------------

LEAN = "SPEC-0941-20261103-eeee"          # loops 1 and 3 (a number skipped), both reviewed


def _lean_finding(persona, i, title, path, severity="major"):
    return {"id": f"{persona}#{i}", "persona": persona, "severity": severity, "title": title,
            "detail": None, "files": [path], "ac": None, "category": None}


def _lean_record(f, scope, merged=()):
    return {"id": f["id"], "merged": list(merged), "persona": [f["persona"]], "tie": "none",
            "severity": f["severity"], "scope": scope, "reason": f"{scope} of scope",
            "title": f["title"], "detail": None, "files": f["files"]}


def seed_artifacts(tmp_path: Path, now=None) -> dict:
    """`seed_drill` (campaigns without artifacts) plus `LEAN`: loop 1 has a mapped packet and a
    collation with a merged finding and two out of scope (one filed); loop 3 has a delta packet
    with no `ac_map` and a skipped collation."""
    fx = seed_drill(tmp_path, now)
    cfg, now = fx["cfg"], fx["now"]
    _campaign(cfg, LEAN, "REVIEWING", now)
    cdir, spec_id = S.campaign_dir(cfg, LEAN), LEAN[:9]

    def ev(kind, **payload):
        S.append_event(cfg, LEAN, kind, payload, by="runner")

    def reviewer(run_id, persona, loop, verdict, score):
        ev("run.start", run_id=run_id, persona=persona, model="opus", loop=loop, packet=True,
           effort="high", max_budget_usd=5, timeout_s=600, permission_mode="default",
           prompt_sha256="0" * 64)
        ev("run.end", run_id=run_id, persona=persona, exit_code=0, cost_usd=0.5, duration_s=30,
           verdict_ok=True, verdict={"verdict": verdict, "score": score, "findings": []},
           is_error=False, timed_out=False, interrupted=False, charged_usd=0.5, usage={},
           session_id="s", result_tail="")

    def pack(loop, mode, ac_map, findings):
        doc = {"schema": packet.SCHEMA_ID, "campaign": LEAN, "spec_id": spec_id, "loop": loop,
               "mode": mode, "acs": [{"id": f"AC{i}", "text": f"criterion {i}"}
                                     for i in range(1, 5)],
               "ac_map": ac_map, "findings": findings}
        (cdir / packet.name(loop)).write_text(json.dumps(doc))
        ev("review_packet", loop=loop, ok=True, mode=mode, marshal="pending")

    def collation(loop, status, records, items):
        doc = collator.document({"id": LEAN, "spec_id": spec_id}, loop, status, records, items)
        (cdir / collator.name(loop)).write_text(json.dumps(doc))
        ev("findings_collated", loop=loop, status=status, findings=len(items),
           out=sum(r["scope"] == "out" for r in records), scopes=[])

    conf, tests = "conformance_reviewer", "test_reviewer"
    pack(1, "full", [{"ac": f"AC{i}", "coverage": c} for i, c in
                     enumerate(("covered", "partial", "none", "covered"), 1)], [])
    ev("review_packet", loop=1, ok=True, mode="full", ac_map=True, none=1)       # the marshal's
    reviewer("001-conf", conf, 1, "fix", 40)
    reviewer("002-test", tests, 1, "pass", 90)
    a = _lean_finding(conf, 0, "Wrong order", "a.py", "must_fix")
    b = _lean_finding(conf, 1, "Unrelated <b>rename</b>", "z.py", "minor")
    c = _lean_finding(tests, 0, "Order is wrong", "a.py")
    d = _lean_finding(tests, 1, "Log noise", "y.py", "minor")
    collation(1, "done", [_lean_record(a, "in", [c["id"]]), _lean_record(b, "out"),
                          _lean_record(d, "out")], [a, b, c, d])
    ev("followup", persona=conf, severity="minor", title=b["title"], origin="out_of_scope",
       key=finding_key(spec_id, b["title"], b["files"]), idea_id="IDEA-77")

    pack(3, "delta", None, [{"status": s} for s in ("open", "fixed", "fixed", "waived")])
    reviewer("003-conf", conf, 3, "pass", 100)
    collation(3, "skipped", [], [])
    fx["lean"] = LEAN
    return fx


# ---- SPEC-0403: the decisions inbox fixture ----------------------------------------------

I_DEC = "SPEC-9911-20261103-aaaa"        # PARKED human_decision, ESC-0001 with a review
I_PEND = "SPEC-9912-20261103-bbbb"       # park requested only, ESC-0002
I_RUN = "SPEC-9913-20261103-cccc"        # IMPLEMENTING, ESC-0003
I_BAD = "SPEC-9915-20261103-eeee"        # corrupt state.json, ESC-0005
I_DIRTY = "SPEC-9916-20261103-ffff"      # main_dirty, repo.root set
I_OFF = "SPEC-9917-20261103-a1a1"        # main_not_on_base, no repo.root
I_ANS = "SPEC-9918-20261103-b2b2"        # human_decision, latest escalation answered
I_WD = "SPEC-9919-20261103-c3c3"         # human_decision, latest escalation withdrawn
DIRTY_ROOT = "/srv/repos/meta-tools"
DEC_QUESTION = "Waive the review?\nThe loop is exhausted.\nTwo findings remain."


def _hd_park(now, esc_id, minutes=5):
    return {"reason": "human_decision", "detail": f"{esc_id}: q", "since": _iso(now, minutes),
            "resume_to": "IMPLEMENTING", "escalated_from": "loop_exhausted"}


def _esc(cfg, now, minutes, cid, question, status="open", **fields):
    rec = ESC._create(cfg, {"by": "conductor", "campaign": cid,
                            "spec_id": cid[:9] if cid else None, "project": "Meta-Tools",
                            "question": question, "options": fields.pop("options", []),
                            "recommendation": fields.pop("recommendation", None),
                            "facts": fields.pop("facts", []), "park": None,
                            "kind": fields.pop("kind", None)})
    extra = {"created": _iso(now, minutes), "status": status, **fields}
    ESC._mutate(cfg, rec["id"], lambda r: r.update(extra))
    return rec["id"]


def seed_inbox(tmp_path: Path, now=None) -> dict:
    """A data dir with one of each inbox case (Test plan of SPEC-0403). `created` times give
    the inbox order ESC-0004, ESC-0001, ESC-0002, ESC-0003 (tie with ESC-0002, broken by id),
    ESC-0005, ESC-0006."""
    now = now or dt.datetime.now().astimezone()
    data, conf = tmp_path / "data", tmp_path / "config"
    data.mkdir(parents=True, exist_ok=True)
    conf.mkdir(parents=True, exist_ok=True)
    (conf / "config.yaml").write_text(yaml.safe_dump({"agentic": AGENTIC}))
    cfg = make_cfg(data, conf)
    _campaign(cfg, I_DEC, "PARKED", now, park=_hd_park(now, "ESC-0001"), last_review=review())
    _campaign(cfg, I_PEND, "IMPLEMENTING", now, park_requested={
        "reason": "human_decision", "detail": "ESC-0002: q", "at": _iso(now, 4),
        "by": "conductor"})
    _campaign(cfg, I_RUN, "IMPLEMENTING", now)
    _campaign(cfg, I_BAD, "PARKED", now, park=_hd_park(now, "ESC-0005"))
    _campaign(cfg, I_DIRTY, "PARKED", now, repo={"base": "main", "root": DIRTY_ROOT}, park={
        "reason": "main_dirty", "detail": "main checkout has uncommitted tracked changes",
        "since": _iso(now, 3), "resume_to": "CLOSING"})
    _campaign(cfg, I_OFF, "PARKED", now, park={
        "reason": "main_not_on_base", "detail": "main checkout is on branch feat-x",
        "since": _iso(now, 2), "resume_to": "CLOSING"})
    _campaign(cfg, I_ANS, "PARKED", now, park=_hd_park(now, "ESC-0007", 14))
    _campaign(cfg, I_WD, "PARKED", now, park=_hd_park(now, "ESC-0009"))
    _esc(cfg, now, 50, I_DEC, DEC_QUESTION,
         options=[{"n": 1, "label": "Waive and resume"}, {"n": 2, "label": "Abandon"}],
         recommendation=1, facts=["loops: 3", "cost: $4.10"])
    _esc(cfg, now, 40, I_PEND, "Pending one?", options=[{"n": 1, "label": "go"}])
    _esc(cfg, now, 40, I_RUN, "Running one?")
    _esc(cfg, now, 60, None, "Campaign-less one?", facts="one fact")
    _esc(cfg, now, 30, I_BAD, "Corrupt one?")
    _esc(cfg, now, 20, None, "Worker box lost 3 jobs; pause it?", kind="worker_lost",
         options=[{"n": 1, "label": "pause"}, {"n": 2, "label": "keep"}])
    _esc(cfg, now, 15, I_ANS, "Answered one?", status="answered",
         answer={"kind": "text", "text": "go"}, answered_by="human",
         answered_at=_iso(now, 10))
    _esc(cfg, now, 25, I_WD, "Old answered one?", status="answered",
         answer={"kind": "text", "text": "go"}, answered_by="human",
         answered_at=_iso(now, 24))
    _esc(cfg, now, 12, I_WD, "Withdrawn one?", status="withdrawn",
         withdrawn={"by": "conductor", "reason": "moot", "at": _iso(now, 11)})
    (S.campaign_dir(cfg, I_BAD) / "state.json").write_text("{not json")
    env = {"NW_DATA_DIR": str(data), "NW_CONFIG_DIR": str(conf)}
    return {"cfg": cfg, "env": env, "now": now, "data": data}


# ---- SPEC-0612: the roadmap fixture --------------------------------------------------------

# number -> (spec status, depends_on, campaign state or None, project)
ROADMAP = {930: ("accepted", (), None, "Meta-Tools"),             # stub, `no campaign`
           931: ("accepted", (), "IMPLEMENTING", "Meta-Tools"),
           932: ("accepted", (931,), "QUEUED", "Meta-Tools"),
           933: ("accepted", (932, 935), "QUEUED", "Meta-Tools"),
           934: ("accepted", (930,), "QUEUED", "Meta-Tools"),
           935: ("accepted", (), "IMPLEMENTING", "other"),       # external under a filter
           936: ("accepted", (937,), "QUEUED", "Meta-Tools"),    # a cycle
           937: ("accepted", (936, 939), "QUEUED", "Meta-Tools"),
           938: ("accepted", (936,), "QUEUED", "other"),         # depends on the cycle
           939: ("done", (), None, "Meta-Tools"),                # stub, `delivered`
           940: ("accepted", (939,), "QUEUED", "Meta-Tools")}    # ready

# SPEC-0635: internal specs with no campaign: number -> (status, depends_on, more front matter)
ROADMAP_SPECS = {941: ("accepted", (), {"kind": "epic"}),
                 942: ("draft", (), {"parent": "SPEC-0941"}),
                 943: ("done", (), {"parent": "SPEC-0941"}),
                 944: ("accepted", (930,), {}),                  # 930 <- 944 <- 945
                 945: ("accepted", (944,), {})}


def roadmap_cid(n: int) -> str:
    return f"SPEC-{n:04d}-20261103-aaaa"


def seed_roadmap(tmp_path: Path, now=None) -> dict:
    """A dependency chain across two projects, a cycle and both kinds of dependency stub, with
    the spec files in a repo that is also the internal specs dir."""
    now = now or dt.datetime.now().astimezone()
    data, conf, repo = tmp_path / "data", tmp_path / "config", tmp_path / "repo"
    specs = repo / "docs" / "specs"
    for d in (data, conf, specs):
        d.mkdir(parents=True, exist_ok=True)
    cfg = {**make_cfg(data, conf), "specs_dir": str(specs)}
    for n, (status, deps, state, project) in ROADMAP.items():
        sid, rel = f"SPEC-{n:04d}", f"docs/specs/{n:04d}-s{n}.md"
        fm = {"id": sid, "title": f"Roadmap item {n} with a title too long for one box",
              "status": status, "depends_on": [f"SPEC-{d:04d}" for d in deps]}
        (repo / rel).write_text(f"---\n{yaml.safe_dump(fm)}---\n", encoding="utf-8")
        if state:
            _campaign(cfg, roadmap_cid(n), state, now, created_min=1000 - n, project=project,
                      repo={"root": str(repo), "base": "main", "branch": f"nw/{sid}"},
                      spec={"rel_path": rel, "internal": True})
    for n, (status, deps, more) in ROADMAP_SPECS.items():
        fm = {"id": f"SPEC-{n:04d}", "title": f"Roadmap item {n}", "status": status,
              "depends_on": [f"SPEC-{d:04d}" for d in deps], **more}
        (specs / f"{n:04d}-s{n}.md").write_text(f"---\n{yaml.safe_dump(fm)}---\n", encoding="utf-8")
    return {"cfg": cfg, "data": data, "repo": repo}


# ---- SPEC-0614: the flow across campaigns -----------------------------------------------

AGG_MERGED = "SPEC-0951-20261103-aaa1"      # merged ten days ago, one fix loop, costed
AGG_ABANDONED = "SPEC-0952-20261103-aaa2"   # project "Other", abandoned two days ago, no cost
AGG_NOSTATE = "SPEC-0953-20261103-aaa3"     # state.json removed
AGG_UNREADABLE = "SPEC-0954-20261103-aaa4"  # its ledger cannot be opened


def agg_events(cfg, cid, now, *events):
    """Append `(minutes_ago, type, fields)` events to the campaign's ledger."""
    path = S.campaign_dir(cfg, cid) / "ledger.jsonl"
    seq = len(path.read_text().splitlines()) if path.exists() else 0
    with open(path, "a", encoding="utf-8") as f:
        for minutes, kind, fields in events:
            seq += 1
            f.write(json.dumps({"seq": seq, "type": kind, "ts": _iso(now, minutes), **fields}) + "\n")


def _agg_campaign(cfg, cid, now, state, ago, *, cost=None, project="Meta-Tools"):
    """A campaign that ran one implementer, looped once and ended in `state` `ago` minutes ago."""
    _campaign(cfg, cid, state, now, created_min=ago + 60, project=project)
    spent = {} if cost is None else {"cost_usd": cost, "charged_usd": cost}
    step = lambda m, frm, to, **kw: (ago + m, "transition", {"from": frm, "to": to, **kw})
    agg_events(
        cfg, cid, now, step(50, "QUEUED", "IMPLEMENTING"),
        (ago + 49, "run.start", {"run_id": "001-implementer", "persona": "implementer"}),
        (ago + 40, "run.end", {"run_id": "001-implementer", "persona": "implementer",
                               "duration_s": 540.0, **spent}),
        step(40, "IMPLEMENTING", "GATING"), step(35, "GATING", "TRIAGING"),
        step(30, "TRIAGING", "IMPLEMENTING", reason="triage_fix"),
        step(20, "IMPLEMENTING", "GATING"), step(10, "GATING", "CLOSING"),
        step(0, "CLOSING", state))


def seed_aggregate(tmp_path: Path, now=None) -> dict:
    """`seed_drill` (looping, parked, waiting and reviewing campaigns, an `other` transition) plus
    a merged, an abandoned, a stateless and an unreadable campaign."""
    fx = seed_drill(tmp_path, now)
    cfg, now = fx["cfg"], fx["now"]
    _agg_campaign(cfg, AGG_MERGED, now, "MERGED", 14400, cost=2.5)
    _agg_campaign(cfg, AGG_ABANDONED, now, "ABANDONED", 2880, project="Other")
    _agg_campaign(cfg, AGG_NOSTATE, now, "MERGED", 100, cost=1.0)
    (S.campaign_dir(cfg, AGG_NOSTATE) / "state.json").unlink()
    _campaign(cfg, AGG_UNREADABLE, "MERGED", now)
    ledger = S.campaign_dir(cfg, AGG_UNREADABLE) / "ledger.jsonl"
    ledger.unlink(missing_ok=True)
    ledger.mkdir()                              # opening it raises OSError, even for root
    return fx


# ---- SPEC-0661: the one-screen home page, by the mockup's query parameters -----------------

HOME_TITLES = [
    "Run page redesign 2b: the time chart and the findings pane",
    "Specs cite the public request they come from",
    "Federation enrolment and the signed host channel",
    "Resumable implementer and reviewer sessions per backend, with a fresh-session fallback",
    "Campaign flow graph in the drilldown",
    "Queue roadmap by dependency depth",
]
HOME_STATES = ("IMPLEMENTING", "REVIEWING", "GATING", "SPEC_REVIEW")


def seed_home(cfg, n=4, p=2, q=15, main="ok", run="ok", now=None) -> dict:
    """The mockup's `?n=&p=&q=&main=&run=` on a real data dir: `n` running items, `p` parked for
    the human, `q` queued ideas, a red main unless `main="ok"`, and a stopped runner unless
    `run="ok"`. A live runner's lease is returned as `lease`: keep it while serving."""
    from nightwright.agentic import redmain as RM

    now = now or dt.datetime.now().astimezone()
    data = Path(cfg["data_dir"])
    data.mkdir(parents=True, exist_ok=True)
    cfg["org_files"] = [str(data / "ideas.org")]
    cfg["org_todo_keywords"] = ["IDEA", "INCUBATE", "SPECCED", "|", "DROPPED"]
    cfg["org_idea_keywords"] = ["IDEA", "INCUBATE", "SPECCED", "|", "DROPPED"]
    cfg["agentic"] = dict(cfg["agentic"], profiles={"balanced": {"slots": 4}})
    heading = lambda i: HOME_TITLES[i % len(HOME_TITLES)]
    idea = lambda num, title: {"kind": "idea", "spec_id": None,
                               "idea": {"id": f"IDEA-{num}", "heading": title}}
    running = []
    for i in range(n):
        state = HOME_STATES[i % len(HOME_STATES)]
        cid = f"IDEA-{1600 + i}-20261225-{i:04x}"
        _campaign(cfg, cid, state, now, created_min=200 - i, **idea(1600 + i, heading(i)),
                  counters={"loops": i % 3, "runs": i + 1, "parks": 0},
                  cost={"total_usd": round(1.4 + i * 0.7, 2), "cap_usd": 15.0})
        _ledger(cfg, cid, now, *(["SPEC_WRITING", "SPEC_REVIEW"] + (
            [] if state == "SPEC_REVIEW" else ["IMPLEMENTING", "GATING", "TRIAGING"] * (i % 3) +
            ["IMPLEMENTING"] + ({"GATING": ["GATING"], "REVIEWING": ["GATING", "REVIEWING"]}.get(state, [])))))
        running.append(cid)
    for i in range(p):
        cid = f"IDEA-{1500 + i}-20261225-{i:04x}"
        esc = f"ESC-{i + 1:04d}"
        _campaign(cfg, cid, "PARKED", now, **idea(1500 + i, heading(i + 1)),
                  park=_hd_park(now, esc, 14 + i), last_review=review(),
                  cost={"total_usd": 13.2, "cap_usd": 15.0})
        _ledger(cfg, cid, now, "SPEC_REVIEW", "IMPLEMENTING", "GATING", "TRIAGING", "IMPLEMENTING",
                "GATING", "PARKED")
        _esc(cfg, now, 14 + i, cid, "Ship past the open review major, run one more scoped loop, "
             "or leave it parked?", recommendation=1,
             options=[{"n": 1, "label": "Waive the major and ship"},
                      {"n": 2, "label": "Leave parked"}], facts=["One major finding open."])
    ideas = []
    for i in range(q):
        num = 1700 + i
        after = [running[0]] if running and i < 2 else []
        cid = f"IDEA-{num}-20261225-{i:04x}"
        _campaign(cfg, cid, "QUEUED", now, created_min=100 - i, **idea(num, heading(i + 2)),
                  **({"after": [{"ref": "IDEA-1600", "kind": "idea"}]} if after else {}))
        ideas.append(f"* IDEA {heading(i + 2)}\n:PROPERTIES:\n:ID: IDEA-{num}\n:END:\n")
    (data / "ideas.org").write_text("".join(ideas))
    for i in range(3):
        _campaign(cfg, f"IDEA-{1400 + i}-20261225-{i:04x}", "MERGED", now, updated_min=10 + i * 30,
                  created_min=300, **idea(1400 + i, heading(i + 3)),
                  close={"mode": "merge", "merged_sha": "abcdef1234567", "pr_url": None})
    if main != "ok":
        path = RM.path(cfg, "Meta-Tools")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps({"episode": 1, "open": True, "opened_at": _iso(now, 42),
                                    "failing": ["tests/test_x.py::t"], "fixes": []}))
    lease = None
    if run == "ok":
        lease = L.acquire(cfg, ["nw", "queue", "run"])
    else:
        L.lease_path(cfg).parent.mkdir(parents=True, exist_ok=True)
        L.lease_path(cfg).write_text(json.dumps({"pid": 999999, "host": "nowhere",
                                                 "heartbeat_at": _iso(now, 14)}))
    return {"cfg": cfg, "lease": lease, "running": running}
