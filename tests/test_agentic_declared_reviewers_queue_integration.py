"""SPEC-0966: campaigns whose profile lists a declared reviewer (`board_check`, a name that does
not end in `_reviewer`, and `board_reviewer`), run by the queue with scripted personas."""
import io
import json
import re
import shutil

import pytest
from rich.console import Console
from rich.text import Text

from nightwright.agentic import artifacts as AR
from nightwright.agentic import campaign_export as CE
from nightwright.agentic import collator as CO
from nightwright.agentic import cost_policy as CP
from nightwright.agentic import divergence as DV
from nightwright.agentic import escalations as ESC
from nightwright.agentic import flow as FL
from nightwright.agentic import history as H
from nightwright.agentic import packet as PK
from nightwright.agentic import personas as PS
from nightwright.agentic import profiles as PR
from nightwright.agentic import queue as Q
from nightwright.agentic import review_set as RS
from nightwright.agentic import runproc as RP
from nightwright.agentic import sessions as SS
from nightwright.agentic import store as S
from nightwright.agentic import timeline as TL
from nightwright.agentic import waits as W
from nightwright.tui import agentic_model as AM
from nightwright.tui import campaign_overview as CV
from test_agentic_adopt import (adopt_journal, die, run_ends, start_impl, tick_until, until,  # noqa: F401
                                world)
from test_agentic_e2e import (_git, _git_env, _write, added, impl_done, make_cfg, make_repo,  # noqa: F401
                              review, run_cli, script)
from test_agentic_reviewers import PersonaRunner, drive

pytestmark = pytest.mark.integration

CONF = "conformance_reviewer"
BOARD = "board_check"


class Recording(PersonaRunner):
    def __init__(self, scripts):
        super().__init__(scripts)
        self.requests = []

    def run(self, req):
        self.requests.append(req)
        return super().run(req)


def declare(repo, name=BOARD, extra="", reviewers=(CONF, BOARD), review_block="", commit=True):
    d = repo / ".nw" / "personas"
    d.mkdir(parents=True, exist_ok=True)
    (d / f"{name}.md").write_text("MARKER-MAIN Review {{spec_text}}\n", encoding="utf-8")
    (d / f"{name}.yaml").write_text(
        f"schema: nw.persona.v1\nname: {name}\nrole: reviewer\ntemplate: {name}.md\n{extra}",
        encoding="utf-8")
    p = repo / ".nw" / "profiles"
    p.mkdir(exist_ok=True)
    (p / "balanced.yaml").write_text(
        f"schema: nw.profile.v1\nreviewers: [{', '.join(reviewers)}]\n{review_block}",
        encoding="utf-8")
    if commit:
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", "declare a reviewer")


def campaign(tmp_path, monkeypatch, **kw):
    repo = make_repo(tmp_path)
    declare(repo, **kw)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    return cfg, added(cfg, monkeypatch), repo


def board(verdict="pass", **kw):
    findings = kw.pop("findings", None)
    out = dict(review(verdict, **kw), persona=BOARD)
    if findings is not None:
        out["verdict"]["findings"] = findings
    for f in out["verdict"]["findings"]:
        f["category"] = "other"
    return out


def ledger(cfg, cid, *types):
    return S.read_ledger(cfg, cid, types=list(types))


def personas_started(cfg, cid):
    return [e["persona"] for e in ledger(cfg, cid, "run.start")]


def test_the_queue_runs_the_listed_reviewers_and_every_reader_knows_them(tmp_path, monkeypatch):
    cfg, cid, repo = campaign(tmp_path, monkeypatch)
    done = impl_done()
    done["edits"].append({"path": f".nw/personas/{BOARD}.md", "write": "HIJACKED\n"})
    runner = Recording({"implementer": [done], CONF: [review()], BOARD: [board()]})
    drive(cfg, runner)
    st = S.read_state(cfg, cid)
    assert st["state"] == "MERGED", st                                                   # AC1
    assert sorted(personas_started(cfg, cid)) == sorted(["implementer", CONF, BOARD])
    req = next(r for r in runner.requests if r.persona == BOARD)
    assert req.permission_mode == "dontAsk" and req.prompt.startswith("MARKER-MAIN")
    events = S.read_ledger(cfg, cid)
    (made,) = ledger(cfg, cid, "review.set")                                             # AC7
    assert made["personas"] == [CONF, BOARD] and st["reviewer_names"] == [BOARD]
    # AC3: its cost and runs are counted
    (end,) = [e for e in ledger(cfg, cid, "run.end") if e["persona"] == BOARD]
    assert end["cost_usd"] == 0.2
    assert CE._reviewer_stats(events)["reviewer_runs"] == 2
    now = H.dt.datetime.now(H.dt.timezone.utc)
    rows, _ = H.campaign_run_rows(cfg, cid, st, events, now=now)
    assert [r["cost_usd"] for r in rows if r["persona"] == BOARD] == [0.2]
    model = FL.overlay(st, events, runs=rows, now=now)
    node = model["nodes"]["reviewers"]
    assert (node["runs"], round(node["cost_usd"], 2)) == (2, 0.4), node
    # AC4
    assert BOARD in CO.review_group(st)
    monkeypatch.setattr("nightwright.agentic.tiers.pinned",
                        lambda state: {"sessions": True, "packet": True, "collator": True})
    assert SS._keeps(st, BOARD) is True and SS.managed(st, BOARD) is True
    # AC6, also once the declaration is gone
    shutil.rmtree(repo / ".nw")
    assert BOARD in RS.names(st) and BOARD in RS.names(events)
    assert BOARD in AR._personas(st, events)
    chips = Q._review_chips(st, events, RS.shown(st, {"reviewers": [CONF, BOARD]}))
    assert [c["persona"] for c in chips] == [CONF, BOARD]
    assert [c["persona"] for c in Q._review_chips(st, events, None)] == [CONF, BOARD]
    story = json.dumps(TL.story(events, campaign=cid, state=st), default=str)
    rounds = [line for loop in TL.story(events, campaign=cid, state=st)["loops"]
              for group in loop["groups"] for line in group["lines"]
              if line["kind"] == "review_round"]
    assert rounds and BOARD in json.dumps(rounds, default=str), story
    groups = CV._run_groups([{"phase": "review", "loop": 0, "persona": p}
                             for p in (CONF, BOARD)], RS.names(st))
    assert [len(g) for g in groups] == [2]
    profile = {"reviewers": [CONF, BOARD], "declared_reviewers": {BOARD: {}}}
    assert W.step_personas({**st, "state": "REVIEWING"}, profile) == (CONF, BOARD)


@pytest.mark.parametrize("severity", ["must_fix", "minor"])
def test_a_finding_of_a_required_reviewer_routes_and_counts(tmp_path, monkeypatch, severity):
    cfg, cid, _ = campaign(tmp_path, monkeypatch)
    finding = {"severity": severity, "title": "trace too thin", "detail": "widen it",
               "suggested_fix": "widen", "files": ["feature.txt"], "ac": "width"}
    first = board(verdict="fix" if severity == "must_fix" else "pass", findings=[finding],
                  ac_assessment=[], fix_brief="widen the trace")
    runner = Recording({"implementer": [impl_done(), impl_done(content="wider\n")],
                        CONF: [review(), review()], BOARD: [first, board()],
                        "review_triager": [{"persona": "review_triager",
                                            "verdict": {"sort": []}, "cost_usd": 0.1}]})
    drive(cfg, runner)
    events = S.read_ledger(cfg, cid)
    if severity == "must_fix":                                                    # AC2, AC4
        assert [r.persona for r in runner.requests].count("implementer") == 2
        rounds = DV.rounds(events)
        assert [f.persona for r in rounds for f in r.findings] == [BOARD]
    else:
        assert any("trace too thin" in r.prompt for r in runner.requests
                   if r.persona == "review_triager")
    assert S.read_state(cfg, cid)["state"] == "MERGED"


def test_an_advisory_reviewer_neither_loops_nor_parks(tmp_path, monkeypatch):
    cfg, cid, _ = campaign(tmp_path, monkeypatch, extra="required: false\n")
    bad = {"persona": BOARD, "exit_code": 1, "cost_usd": 0.1}
    runner = Recording({"implementer": [impl_done()], CONF: [review()], BOARD: [bad, bad]})
    drive(cfg, runner)
    st = S.read_state(cfg, cid)
    assert st["state"] == "MERGED", st                                                   # AC8
    assert st["review_set"]["dropped"] == [BOARD]
    assert personas_started(cfg, cid).count(BOARD) == 2
    assert any("advisory" in e["text"] for e in ledger(cfg, cid, "note"))


def test_a_pending_triage_runs_after_the_drop(tmp_path, monkeypatch):
    cfg, cid, _ = campaign(tmp_path, monkeypatch, extra="required: false\n")
    bad = {"persona": BOARD, "exit_code": 1, "cost_usd": 0.1}
    minor = {"severity": "minor", "title": "a name", "detail": "d", "suggested_fix": "f",
             "files": ["feature.txt"], "ac": "feature.txt exists"}
    runner = Recording({"implementer": [impl_done()], BOARD: [bad, bad],
                        CONF: [review(findings=[minor])],
                        "review_triager": [{"persona": "review_triager",
                                            "verdict": {"sort": []}, "cost_usd": 0.1}]})
    drive(cfg, runner)
    assert S.read_state(cfg, cid)["state"] == "MERGED"                                   # AC8
    started = personas_started(cfg, cid)
    assert started.count(BOARD) == 2 and started[-1] == "review_triager"


@pytest.mark.parametrize("tags,runs", [("board", True), ("ui", False)])
def test_when_reads_the_branch_and_the_spec_tags(tmp_path, monkeypatch, tags, runs):
    fm = f"tags: [{tags}]\n"
    repo = make_repo(tmp_path, extra_fm=fm)
    declare(repo, extra="when:\n  paths: [feature.txt]\n  labels: [board]\n")
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    cid = added(cfg, monkeypatch)
    drive(cfg, Recording({"implementer": [impl_done(extra=fm)], CONF: [review()],
                          BOARD: [board()]}))
    st = S.read_state(cfg, cid)
    assert st["state"] == "MERGED", st                                                  # AC7
    assert st["review_set"]["personas"] == ([CONF, BOARD] if runs else [CONF])
    assert (BOARD in personas_started(cfg, cid)) is runs


def test_a_profile_gone_at_harvest_keeps_the_verdicts(tmp_path, monkeypatch):
    cfg, cid, repo = campaign(tmp_path, monkeypatch)

    class Removing(Recording):
        def run(self, req):
            if req.persona == BOARD:
                (repo / ".nw" / "personas" / f"{BOARD}.yaml").unlink()
            return super().run(req)

    drive(cfg, Removing({"implementer": [impl_done()], CONF: [review()], BOARD: [board()]}))
    st = S.read_state(cfg, cid)
    assert st["park"]["reason"] == "config_invalid", st                                  # AC9
    assert st["park"]["detail"].startswith("profile: ")
    assert set(st["last_review"]["verdicts"]) == {CONF, BOARD}
    assert [e["persona"] for e in ledger(cfg, cid, "run.end")].count(BOARD) == 1


def test_a_held_fan_out_drops_an_advisory_reviewer(tmp_path, monkeypatch):
    cfg, cid, _ = campaign(tmp_path, monkeypatch, extra="required: false\n",
                           reviewers=(BOARD, CONF))
    cfg["agentic"]["max_personas"] = 1
    bad = {"persona": BOARD, "exit_code": 1, "cost_usd": 0.1}
    runner = Recording({"implementer": [impl_done()], CONF: [review()], BOARD: [bad, bad]})
    drive(cfg, runner, ticks=20)
    st = S.read_state(cfg, cid)
    assert st["state"] == "MERGED", st
    assert st["review_set"]["dropped"] == [BOARD]
    assert personas_started(cfg, cid).count(BOARD) == 2


def test_a_broken_declaration_parks_and_resumes(tmp_path, monkeypatch):
    cfg, cid, repo = campaign(tmp_path, monkeypatch)
    runner = Recording({"implementer": [impl_done()], CONF: [review()], BOARD: [board()]})
    Q.tick(cfg, runner=runner)                                   # admit + open
    decl = repo / ".nw" / "personas" / f"{BOARD}.yaml"
    good = decl.read_text()
    decl.write_text(good + "bogus: 1\n")
    for _ in range(2):
        Q.tick(cfg, runner=runner)
    st = S.read_state(cfg, cid)
    assert st["park"]["reason"] == "config_invalid"                                      # AC9
    assert st["park"]["detail"].startswith("profile: ") and runner.calls == []
    decl.write_text(good)
    drive(cfg, runner)
    assert S.read_state(cfg, cid)["state"] == "MERGED"


@pytest.mark.parametrize("profile_breaks", [False, True])
@pytest.mark.parametrize("stale", [False, True])
def test_a_load_failure_keeps_the_sibling_verdicts(tmp_path, monkeypatch, profile_breaks, stale):
    cfg, cid, repo = campaign(tmp_path, monkeypatch)
    if stale:                       # a runner behind the code holds other config errors
        monkeypatch.setattr(Q._Ctx, "hold_config", lambda *a: True)
    real = PS.get_persona

    def get_persona(name, *a, **kw):
        if name == BOARD:
            if profile_breaks:                  # gone before the sibling is harvested
                (repo / ".nw" / "personas" / f"{BOARD}.yaml").unlink(missing_ok=True)
            raise ValueError("template cannot be read")
        return real(name, *a, **kw)

    monkeypatch.setattr(PS, "get_persona", get_persona)
    runner = Recording({"implementer": [impl_done()], CONF: [review()]})
    drive(cfg, runner)
    st = S.read_state(cfg, cid)
    assert st["state"] == "PARKED" and st["park"]["reason"] == "config_invalid", st       # AC9
    detail = st["park"]["detail"]
    assert detail.startswith(f"profile: reviewer '{BOARD}'")
    assert BOARD not in personas_started(cfg, cid) and BOARD not in runner.calls
    assert st["last_review"]["verdicts"][CONF]["verdict"] == "pass"
    assert not st["counters"].get("review_retries")


def test_a_load_failure_of_the_only_reviewer_parks_config_invalid(tmp_path, monkeypatch):
    cfg, cid, _ = campaign(tmp_path, monkeypatch, reviewers=(BOARD,))
    real = PS.get_persona

    def get_persona(name, *a, **kw):
        if name == BOARD:
            raise OSError("template cannot be read")
        return real(name, *a, **kw)

    monkeypatch.setattr(PS, "get_persona", get_persona)
    drive(cfg, Recording({"implementer": [impl_done()]}))
    st = S.read_state(cfg, cid)
    assert st["park"]["reason"] == "config_invalid", st                                  # AC9
    assert st["park"]["detail"].startswith(f"profile: reviewer '{BOARD}'")
    assert personas_started(cfg, cid) == ["implementer"]


def test_a_campaign_without_declared_reviewers_records_no_set(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    cid = added(cfg, monkeypatch)
    drive(cfg, Recording({"implementer": [impl_done()], CONF: [review()]}))
    st = S.read_state(cfg, cid)
    assert st["state"] == "MERGED", st                                                  # AC10
    assert "review_set" not in st and "reviewer_names" not in st
    assert ledger(cfg, cid, "review.set") == []
    assert personas_started(cfg, cid) == ["implementer", CONF]


@pytest.mark.parametrize("extra", ["", "required: false\n"])
def test_a_restart_adopts_the_open_declared_reviewer_run(world, monkeypatch, extra):
    cfg = world.cfg
    repo = world.tmp / "repo"
    declare(repo, name="board_reviewer", reviewers=(CONF, "board_reviewer"), extra=extra)
    pool, _ = start_impl(world)
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP_S", "0")
    world.release()
    assert tick_until(world, pool, lambda: S.read_state(cfg, world.cid)["state"] == "GATING")
    monkeypatch.setenv("FAKE_CLAUDE_VERDICT", json.dumps(review()["verdict"]))
    monkeypatch.setenv("FAKE_CLAUDE_EDITS", "[]")
    assert tick_until(world, pool, lambda: S.read_state(cfg, world.cid)["state"] == "REVIEWING")
    (world.tmp / "release").unlink()
    monkeypatch.setenv("FAKE_CLAUDE_SLEEP_S", "60")
    assert tick_until(world, pool, lambda: pool.flights.get(world.cid) is not None
                      and len(pool.flights[world.cid].tasks) == 2)
    starts = [e for e in ledger(cfg, world.cid, "run.start") if e["persona"] != "implementer"]
    rdirs = [S.runs_dir(cfg, world.cid) / e["run_id"] for e in starts]
    assert until(lambda: all(RP.read_json(d / "child.json") for d in rdirs))
    die(pool)
    world.release()
    assert until(lambda: all((d / "exit.json").exists() for d in rdirs))
    Q.tick(cfg, runner=world.runner)
    adopted = adopt_journal(world)[-1]["runs"]                                           # AC5
    assert sorted(r["persona"] for r in adopted) == ["board_reviewer", CONF]
    assert {r["status"].startswith("stale") for r in adopted} == {False}
    assert [e["persona"] for e in ledger(cfg, world.cid, "run.start")].count(
        "board_reviewer") == 1


def test_an_advisory_unmet_ac_does_not_reach_the_collator(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    declare(repo, extra="required: false\n")
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    cfg["agentic"]["lean"] = {"packet": True, "collator": True}
    cid = added(cfg, monkeypatch)
    minor = {"severity": "minor", "title": "a name", "detail": "d", "suggested_fix": "f",
             "files": ["feature.txt"], "ac": "feature.txt exists"}
    rec = {"id": f"{CONF}#0", "merged": [], "tie": "diff:feature.txt", "scope": "in",
           "reason": "changed lines", "severity": "minor"}
    seen, collate = [], CO.collate

    def spy(*a, **kw):
        seen.append(list(kw["unmet"]))
        return collate(*a, **kw)

    monkeypatch.setattr(CO, "collate", spy)
    unmet = [{"ac": "only the board says so", "met": False, "evidence": "e"}]
    runner = Recording({
        "implementer": [impl_done()], BOARD: [board(ac_assessment=unmet)],
        CONF: [review(findings=[minor])],
        "review_marshal": [{"persona": "review_marshal", "verdict": {"ac_map": []},
                            "cost_usd": 0.01}],
        CO.NAME: [{"persona": CO.NAME, "verdict": {"collated": [rec]}, "cost_usd": 0.02}],
        "review_triager": [{"persona": "review_triager", "verdict": {"sort": []},
                            "cost_usd": 0.1}]})
    drive(cfg, runner, ticks=30)
    assert S.read_state(cfg, cid)["state"] == "MERGED"
    assert seen == [[]]                                                                  # AC8
    prompt = next(r.prompt for r in runner.requests if r.persona == CO.NAME)
    assert "only the board says so" not in prompt


def test_a_pending_collation_runs_after_the_drop(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    declare(repo, extra="required: false\n")
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    cfg["agentic"]["lean"] = {"packet": True, "collator": True}     # pinned by `queue add`
    cid = added(cfg, monkeypatch)
    bad = {"persona": BOARD, "exit_code": 1, "cost_usd": 0.1}
    minor = {"severity": "minor", "title": "a name", "detail": "d", "suggested_fix": "f",
             "files": ["feature.txt"], "ac": "feature.txt exists"}
    rec = {"id": f"{CONF}#0", "merged": [], "tie": "diff:feature.txt", "scope": "in",
           "reason": "changed lines", "severity": "minor"}
    runner = Recording({
        "implementer": [impl_done()], BOARD: [bad, bad], CONF: [review(findings=[minor])],
        "review_marshal": [{"persona": "review_marshal", "verdict": {"ac_map": []},
                            "cost_usd": 0.01}],
        CO.NAME: [{"persona": CO.NAME, "verdict": {"collated": [rec]}, "cost_usd": 0.02}],
        "review_triager": [{"persona": "review_triager", "verdict": {"sort": []},
                            "cost_usd": 0.1}]})
    drive(cfg, runner, ticks=30)
    st = S.read_state(cfg, cid)
    assert st["state"] == "MERGED", st                                                   # AC8
    started = personas_started(cfg, cid)
    assert started.count(BOARD) == 2 and started.count(CO.NAME) == 1
    assert started.index(CO.NAME) > max(i for i, p in enumerate(started) if p == BOARD)
    assert [e["status"] for e in ledger(cfg, cid, "findings_collated")] == ["done"]
    # AC4: the export gives the sibling's finding its collation scope
    rows = CE.finding_rows({"campaign": cid, "spec_id": st["spec_id"]}, S.read_ledger(cfg, cid))
    assert [r["scope"] for r in rows if r["persona"] == CONF] == ["in"]


def _review_state(repo, *titles):
    finding = {"severity": "must_fix", "title": titles[0], "files": ["feature.txt"]}
    return {"id": "C", "state": "PARKED", "repo": {"root": str(repo)}, "counters": {"loops": 0},
            "reviewer_names": [BOARD],
            "review_set": {"loop": 0, "listed": [CONF, BOARD], "personas": [CONF, BOARD],
                           "left_out": [], "dropped": [], "note": None},
            "last_review": {"verdicts": {
                CONF: {"verdict": "pass", "findings": [], "loop": 0},
                BOARD: {"verdict": "fix", "findings": [finding], "loop": 0}}}}


def test_escalation_findings_include_a_declared_reviewer_even_once_broken(tmp_path):
    repo = make_repo(tmp_path)
    declare(repo)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    st = _review_state(repo, "trace too thin")

    def titles():
        return [f["title"] for f in ESC._review_findings(cfg, st)[0]]

    assert titles() == ["trace too thin"]                                                # AC9
    (repo / ".nw" / "personas" / f"{BOARD}.yaml").unlink()
    assert titles() == ["trace too thin"]
    del st["review_set"]                     # nothing recorded to stand in: the error stays
    with pytest.raises(ValueError, match="unknown reviewer persona"):
        titles()


def test_escalations_leave_out_advisory_unmet_acs_even_once_broken(tmp_path):
    repo = make_repo(tmp_path)
    declare(repo, extra="required: false\n")
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    st = _review_state(repo, "trace too thin")
    st["review_set"]["advisory"] = [BOARD]
    st["last_review"]["verdicts"][BOARD]["ac_assessment"] = [{"ac": "width", "met": False}]
    assert ESC._review_findings(cfg, st)[1] == []                                        # AC8
    (repo / ".nw" / "personas" / f"{BOARD}.yaml").unlink()
    findings, unmet, _ = ESC._review_findings(cfg, st)
    assert unmet == [] and [f["title"] for f in findings] == ["trace too thin"]
    assert not Q.triage_reviews({BOARD: st["last_review"]["verdicts"][BOARD]},
                                RS.recorded_profile(st))["blocking"]


def test_loop_max_and_the_merge_preview_read_the_project_profile(tmp_path):
    repo = make_repo(tmp_path)
    declare(repo, review_block="loop_max: 7\ncampaign_cap_usd: 42\n")
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    assert H.loop_max(cfg, {"repo": {"root": str(repo)}}) == 7
    _git(repo, "checkout", "-q", "-b", "fix/typo")
    _write(repo, "feature.txt", "hello\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "typo")
    _git(repo, "checkout", "-q", "main")
    plan = Q.plan_merge(cfg, "fix/typo", project="Meta-Tools")
    assert plan["cap_usd"] == 42


def _chips(payload, cid):
    """The review chips of campaign `cid`, wherever its row sits in the payload."""
    found, todo = [], [payload]
    while todo:
        item = todo.pop()
        if isinstance(item, dict):
            if item.get("id", item.get("campaign")) == cid and item.get("reviews"):
                found.append([c["persona"] for c in item["reviews"]])
            todo += item.values()
        elif isinstance(item, list):
            todo += item
    return found


def test_the_views_list_the_review_set_and_group_a_declared_reviewer(tmp_path, monkeypatch):
    """An advisory-only profile: the set holds a reviewer the profile does not list."""
    cfg, cid, repo = campaign(tmp_path, monkeypatch, extra="required: false\n",
                              reviewers=(BOARD,))
    seen = []

    class Watching(Recording):
        def run(self, req):
            if req.persona == BOARD:
                seen.extend(_chips(Q.dashboard_payload(cfg), cid))
            return super().run(req)

    drive(cfg, Watching({"implementer": [impl_done()], CONF: [review()], BOARD: [board()]}))
    st = S.read_state(cfg, cid)
    assert st["state"] == "MERGED", st
    assert seen and all(chips == [CONF, BOARD] for chips in seen), seen                  # AC6

    st["last_review"]["verdicts"][CONF].update(verdict="fix", findings=[
        {"severity": "must_fix", "title": "added reviewer finding", "files": ["feature.txt"]}])
    st["last_review"]["verdict"] = "fix"
    out = Text()
    AM._code_review(out, cfg, st)
    assert "added reviewer finding" in out.plain

    groups = []
    real = CV._run_groups
    monkeypatch.setattr(CV, "_run_groups",
                        lambda *a: groups.append(real(*a)) or groups[-1])
    history = H.campaign_history(cfg, cid, now=H.dt.datetime.now(H.dt.timezone.utc))
    for row in history["runs"]:                 # zero-length fake runs fall in no state visit
        row["phase"] = "implement" if row["persona"] == "implementer" else "review"
    console = Console(width=200, file=io.StringIO())
    for item in CV.Overview(history, state=st).renderables(200):
        console.print(item)
    assert [sorted(r["persona"] for r in g) for g in groups[-1] if len(g) > 1] == \
        [sorted([CONF, BOARD])]


@pytest.mark.parametrize("category", ["other", "security"])
def test_advisory_findings_are_not_major_or_must_fix_in_the_score_history(
        tmp_path, monkeypatch, category):
    cfg, cid, _ = campaign(tmp_path, monkeypatch, extra="required: false\n")
    found = [{"severity": sev, "title": f"a {sev}", "detail": "d", "suggested_fix": "f",
              "files": ["feature.txt"], "ac": "feature.txt exists"}
             for sev in ("major", "must_fix")]
    first = board(verdict="fix", findings=found, fix_brief="b")
    for f in first["verdict"]["findings"]:
        f["category"] = category
    runner = Recording({"implementer": [impl_done(), impl_done(content="again\n")],
                        CONF: [review(), review()], BOARD: [first, board()]})
    drive(cfg, runner)
    st = S.read_state(cfg, cid)
    assert st["state"] == "MERGED", st
    outcome = ledger(cfg, cid, "review_outcome")[0]
    counts = (1, 1) if category == "security" else (0, 0)          # security blocks count
    assert (outcome["major"], outcome["must_fix"]) == counts                             # AC8
    if category == "other":
        assert outcome["outcome"] == "pass" and st["last_review"]["must_fix"] == 0
        assert st["last_review"]["findings"] == 2                      # still listed


def test_a_partial_profile_override_reserves_the_merged_budget(tmp_path):
    repo = make_repo(tmp_path)
    declare(repo, extra="max_budget_usd: 2.5\n",
            review_block=f"personas:\n  {BOARD}: {{model: opus}}\n")
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    profile = PR.resolve_profile(cfg, "balanced", project_root=str(repo))
    merged = PR.persona_settings(profile, BOARD)
    row = CP.reserve_rows({}, profile, CP.settings(cfg))[BOARD]
    assert merged["model"] == "opus" and merged["max_budget_usd"] > 0
    assert row["budget_usd"] == row["reserve_usd"] == merged["max_budget_usd"] == 2.5    # AC3
    state = {"cost": {"cap_usd": 2.0, "total_usd": 0.0}}
    reserves = CP.reserves(cfg, profile, stats={})
    assert Q._cap_blocks(state, profile, BOARD, reserves=reserves)[1] == 2.5


@pytest.mark.parametrize("declared", [True, False])
def test_the_cost_reserves_line_names_the_builtins_and_declared_reviewers(
        tmp_path, monkeypatch, declared):
    repo = make_repo(tmp_path)
    if declared:
        declare(repo)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    cid = added(cfg, monkeypatch)
    res = run_cli(cfg, monkeypatch, ["queue", "cost-policy", "explain", cid])
    assert res.exit_code == 0, res.output
    line = res.output.split("reserves:")[1].split("reviews:")[0]
    assert re.findall(r"([a-z_]+)\s+\$", line) == [                                        # AC10
        "implementer", CONF, "adversarial_reviewer", *([BOARD] if declared else [])]


def test_later_reviews_stay_delta_except_for_a_reviewer_without_an_earlier_verdict(
        tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    declare(repo, extra="when:\n  paths: [late.txt]\n")       # selected from the second review
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    cfg["agentic"]["lean"] = {"packet": True}
    cid = added(cfg, monkeypatch)
    seen, values = {}, PK.review_values

    def spy(cfg_, state, persona):
        out = values(cfg_, state, persona)
        seen[(persona, state["counters"]["loops"])] = out["review_mode"]
        return out

    monkeypatch.setattr(PK, "review_values", spy)

    def fix(title):
        finding = {"severity": "must_fix", "title": title, "detail": "d", "suggested_fix": "f",
                   "files": ["feature.txt"], "ac": "feature.txt exists"}
        return review("fix", findings=[finding], fix_brief="b")

    second = impl_done(content="wider\n")
    second["edits"].append({"path": "late.txt", "write": "x\n"})
    marshal = {"persona": "review_marshal", "verdict": {"ac_map": []}, "cost_usd": 0.01}
    runner = Recording({"implementer": [impl_done(), second, impl_done(content="widest\n")],
                        CONF: [fix("thin"), fix("short"), review()],
                        BOARD: [board(), board()], "review_marshal": [marshal] * 3})
    scripted = runner._next_entry

    def next_entry(req):          # a delta review must say its earlier findings are fixed
        entry = scripted(req)
        loop = PK.loop_of(S.read_state(cfg, cid))
        if req.persona == CONF and loop > 1:
            doc = json.loads((S.campaign_dir(cfg, cid) / PK.name(loop)).read_text())
            entry = json.loads(json.dumps(entry))
            entry["verdict"]["prior_status"] = [
                {"id": f["id"], "status": "fixed", "evidence": "e"}
                for f in PK.own_open(doc, CONF)]
        return entry

    runner._next_entry = next_entry
    drive(cfg, runner, ticks=40)
    st = S.read_state(cfg, cid)
    assert st["state"] == "MERGED", st
    starts = [e for e in ledger(cfg, cid, "run.start") if e["persona"] == CONF]
    assert [e["loop"] for e in starts] == [1, 2, 3]
    assert seen == {(CONF, 0): "full", (CONF, 1): "delta", (CONF, 2): "delta",
                    (BOARD, 1): "full", (BOARD, 2): "delta"}
