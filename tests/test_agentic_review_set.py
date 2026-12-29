"""SPEC-0966: the review set, membership, settings and advisory triage of declared reviewers."""
import dataclasses

import pytest

from nightwright.agentic import campaign_export as CE
from nightwright.agentic import cost_policy as CP
from nightwright.agentic import divergence as DV
from nightwright.agentic import packet as PK
from nightwright.agentic import profiles as PR
from nightwright.agentic import queue as Q
from nightwright.agentic import review_set as RS
from nightwright.agentic import sessions as SS
from nightwright.agentic import store as S

pytestmark = pytest.mark.fast

BOARD = "board_reviewer"
CONF = "conformance_reviewer"


def _profile(reviewers=(CONF, BOARD), required=True, when=None, **over):
    declared = {r: {"settings": {"max_budget_usd": 2.5, "model": "sonnet"}, "required": required,
                    "when": when or {}} for r in reviewers if r not in RS.names()}
    return {"name": "p", "reviewers": list(reviewers), "declared_reviewers": declared,
            "personas": {}, "loop_max": 3,
            "review": {"pass_score": 80, "weights": dict(PR.DEFAULT_WEIGHTS)}, **over}


def _state(loops=0, **over):
    return {"id": "C", "state": "REVIEWING", "repo": {}, "counters": {"loops": loops}, **over}


def _set(personas, listed, loop=0, dropped=()):
    return {"loop": loop, "listed": list(listed), "personas": list(personas), "left_out": [],
            "dropped": list(dropped), "note": None}


def _v(verdict="pass", *findings, **over):
    return {"verdict": verdict, "findings": list(findings), "fix_brief": None, **over}


def _f(severity, title="boom", category=None):
    return {"severity": severity, "title": title, "files": ["a.py"], "category": category}


@pytest.fixture
def tree(monkeypatch):
    """The changed files and spec tags `select` sees."""
    seen = {"files": ["hw/board.kicad_pcb"], "tags": {"board"}}

    def files(state):
        if isinstance(seen["files"], Exception):
            raise seen["files"]
        return seen["files"]

    monkeypatch.setattr(RS, "_changed_files", files)
    monkeypatch.setattr(RS, "_spec_tags", lambda state: seen["tags"])
    return seen


@pytest.mark.parametrize("when,selected", [
    ({}, True),
    ({"paths": ["hw/**"]}, True), ({"paths": ["sw/**"]}, False),
    ({"labels": ["board"]}, True), ({"labels": ["ui"]}, False),
    ({"paths": ["hw/**"], "labels": ["board"]}, True),
    ({"paths": ["hw/**"], "labels": ["ui"]}, False),
    ({"paths": ["sw/**"], "labels": ["board"]}, False),
])
def test_when_selects_with_paths_and_labels_as_and(tree, when, selected):
    personas, left_out, note = RS.select(_state(), _profile(when=when))
    assert personas == ([CONF, BOARD] if selected else [CONF])
    assert left_out == ([] if selected else [BOARD])


def test_failing_changed_files_selects_the_paths_reviewer_and_notes_it(tree):
    tree["files"] = RuntimeError("no such ref")
    personas, _, note = RS.select(_state(), _profile(when={"paths": ["sw/**"]}))
    assert personas == [CONF, BOARD] and "no such ref" in note
    personas, _, _ = RS.select(_state(), _profile(when={"paths": ["sw/**"], "labels": ["ui"]}))
    assert personas == [CONF]                               # labels still apply


@pytest.mark.parametrize("profile", [
    _profile([BOARD], when={"labels": ["ui"]}),             # empty
    _profile([BOARD], required=False),                      # advisory only
])
def test_a_set_without_a_required_reviewer_gets_the_conformance_reviewer(tree, profile):
    personas, _, note = RS.select(_state(), profile)
    assert personas[0] == CONF and "conformance_reviewer added" in note


def test_a_required_declared_reviewer_alone_stays_alone(tree):
    assert RS.select(_state(), _profile([BOARD])) == ([BOARD], [], None)


def test_reviewers_of_reads_the_current_set_without_dropped_names():
    profile = _profile([CONF, "test_reviewer", BOARD])
    assert PR.reviewers_of(profile) == [CONF, "test_reviewer", BOARD]
    state = _state(review_set=_set([CONF, BOARD], profile["reviewers"], dropped=[BOARD]))
    assert PR.reviewers_of(profile, state) == [CONF]
    assert RS.shown(state, profile) == [CONF, BOARD]        # a view still lists it
    for stale in (_state(1, review_set=state["review_set"]),
                  _state(review_set=_set([CONF], [CONF]))):
        assert PR.reviewers_of(profile, stale) == profile["reviewers"]


def test_persona_settings_of_a_declared_reviewer():
    assert PR.persona_settings(_profile(), BOARD)["max_budget_usd"] == 2.5
    blocked, budget = Q._cap_blocks({"cost": {"cap_usd": 1.0}}, _profile(), BOARD)
    assert blocked and budget == 2.5


@pytest.mark.parametrize("severity", ["must_fix", "major", "minor"])
def test_triage_of_a_required_declared_reviewer_equals_a_builtin_one(severity):
    def run(name):
        verdicts = {CONF: _v(), name: _v("fix" if severity != "minor" else "pass",
                                         _f(severity), fix_brief="do it")}
        profile = _profile([CONF, name])
        tri = Q.triage_reviews(verdicts, profile)
        return str((tri, Q.review_brief(verdicts, tri, 80))).replace(name, "R")

    assert run(BOARD) == run("test_reviewer")


def test_an_advisory_reviewer_never_causes_a_fix():
    verdicts = {CONF: _v(), BOARD: _v("fix", _f("must_fix"), fix_brief="BOARD BRIEF",
                                      ac_assessment=[{"ac": "AC1", "met": False}])}
    tri = Q.triage_reviews(verdicts, _profile(required=False))
    assert tri["outcome"] == "pass" and tri["score"] == 100 and tri["blocking"] == []
    assert [(f["severity"], f["title"]) for f in tri["advisory"]] == [("must_fix", "boom")]
    assert tri["synthetic"] == [] and tri["fixing"] == []


def test_an_advisory_brief_stays_out_of_the_fix_brief():
    verdicts = {CONF: _v("fix", _f("major", "real"), fix_brief="CONF BRIEF"),
                BOARD: _v("fix", _f("major", "other"), fix_brief="BOARD BRIEF")}
    tri = Q.triage_reviews(verdicts, _profile(required=False))
    brief = Q.review_brief(verdicts, tri, 80)["fix_brief"]
    assert "CONF BRIEF" in brief and "BOARD BRIEF" not in brief and "other" not in brief


def test_an_advisory_severity_does_not_raise_a_shared_finding():
    for order in ((CONF, BOARD), (BOARD, CONF)):
        found = {CONF: _v("pass", _f("nit")), BOARD: _v("fix", _f("must_fix"))}
        tri = Q.triage_reviews({p: found[p] for p in order},
                               _profile(order, required=False))
        assert tri["outcome"] == "pass", order


@pytest.mark.parametrize("severity", ["major", "must_fix"])
def test_an_advisory_security_finding_blocks(severity):
    verdicts = {CONF: _v(), BOARD: _v("pass", _f(severity, category="security"))}
    tri = Q.triage_reviews(verdicts, _profile(required=False))
    assert tri["outcome"] == "fix" and tri["blocking"][0]["security_block"]


def test_drop_takes_only_advisory_reviewers_out_of_retries():
    profile = _profile([CONF, BOARD], required=False)
    state = _state(review_set=_set([CONF, BOARD], profile["reviewers"]))
    assert RS.drop(state, profile, [BOARD], {"review_retries_by_persona": {}}, 1) == []
    counters = {"review_retries_by_persona": {BOARD: 1, CONF: 1}}
    assert RS.drop(state, profile, [CONF, BOARD], counters, 1) == [BOARD]
    assert RS.dropped(state) == [BOARD] and PR.reviewers_of(profile, state) == [CONF]


def test_names_from_state_and_events_include_any_recorded_name():
    builtin = RS.names()
    assert RS.names({"reviewer_names": ["board_check"]}) == (*builtin, "board_check")
    events = [{"type": "review.set", "personas": [CONF, "board_check"], "advisory": []}]
    assert RS.names(events) == (*builtin, "board_check")
    assert RS.names({}) == builtin


def test_a_set_is_kept_in_its_loop_and_rebuilt_in_the_next(tree, tmp_path):
    cfg = {"data_dir": str(tmp_path), "config_dir": str(tmp_path)}
    profile = _profile()
    state = _state()
    S.campaign_dir(cfg, "C").mkdir(parents=True)
    S.write_state(cfg, "C", dict(state))
    RS.ensure(cfg, state, profile)
    tree["files"] = []
    RS.ensure(cfg, state, profile)
    events = S.read_ledger(cfg, "C", types=["review.set"])
    assert len(events) == 1 and state["reviewer_names"] == [BOARD]
    assert S.read_state(cfg, "C")["review_set"] == state["review_set"]
    state["counters"]["loops"] = 1
    RS.ensure(cfg, state, profile)
    assert [e["loop"] for e in S.read_ledger(cfg, "C", types=["review.set"])] == [0, 1]
    other = _state()
    RS.ensure(cfg, other, {"reviewers": [CONF]})            # no declared reviewer: nothing
    assert "review_set" not in other


def test_advisory_findings_do_not_count_for_divergence_but_security_ones_do():
    finding = {"type": "finding", "persona": BOARD, "severity": "major", "title": "t"}
    head = {"type": "review.set", "personas": [CONF, BOARD], "advisory": [BOARD]}
    fix = {"type": "transition", "to": "IMPLEMENTING", "reason": "review_fix"}

    def counted(events):
        return [f.title for r in DV.rounds(events) for f in r.findings]

    assert counted([head, finding, fix]) == []
    assert counted([head, dict(finding, category="security"), fix]) == ["t"]
    assert counted([dict(head, advisory=[]), finding, fix]) == ["t"]


@pytest.mark.parametrize("earlier,late", [(None, True), (True, False), (False, True)])
@pytest.mark.parametrize("loops", [1, 2])
def test_a_reviewer_without_an_earlier_verdict_reads_the_whole_diff(monkeypatch, earlier, late,
                                                                    loops):
    def run(run_id, ok, **loop):              # `loop` as the ledger records it: counters + 1
        return [{"type": "run.start", "persona": BOARD, "run_id": run_id, **loop},
                {"type": "run.end", "persona": BOARD, "run_id": run_id, "verdict_ok": ok}]

    # this review's own run and one that records no loop are never "earlier"
    events = run("2", True, loop=loops + 1) + run("3", True)
    if earlier is not None:
        events += run("1", earlier, loop=loops)
    monkeypatch.setattr(S, "read_ledger", lambda *a, **kw: events)
    monkeypatch.setattr(S, "campaign_dir", lambda *a: None)
    monkeypatch.setattr(PK, "current_ok", lambda state: True)
    monkeypatch.setattr(PK, "path_of", lambda cfg, state: "p")
    monkeypatch.setattr(PK, "view", lambda doc: "")
    monkeypatch.setattr(PK, "load", lambda cfg, state: {"mode": "delta", "loop": loops + 1})
    state = _state(loops, review_set=_set([BOARD], [BOARD], loop=loops))
    assert RS.joined_late({}, state, BOARD) is late
    assert PK.review_values({}, state, BOARD)["review_mode"] == ("full" if late else "delta")
    assert RS.joined_late({}, _state(loops), BOARD) is False    # no declared reviewers
    assert RS.joined_late({}, _state(review_set=state["review_set"]), BOARD) is False


def test_an_adopted_run_without_a_request_takes_the_declared_schema(monkeypatch, tmp_path):
    @dataclasses.dataclass
    class Req:
        persona: str = ""
        model: str = ""
        effort: str = None
        timeout_s: int = 0
        permission_mode: str = ""
        json_schema: dict = None

    asked = []

    def get_persona(name, root=None):
        asked.append((name, root))
        return type("P", (), {"schema": {"title": "board"}})()

    monkeypatch.setattr(Q, "rebuild_request", lambda rd, budget=None: Req())
    monkeypatch.setattr(Q.PS, "get_persona", get_persona)
    req = Q._adopt_request(tmp_path, {"persona": BOARD}, "/repo")
    assert req.json_schema == {"title": "board"} and asked == [(BOARD, "/repo")]


@pytest.mark.parametrize("order", [(CONF, "adversarial_reviewer", BOARD),
                                   (CONF, BOARD, "adversarial_reviewer")])
def test_a_major_shared_with_an_advisory_reviewer_is_still_adversarial_only(order):
    found = {CONF: _v(), BOARD: _v("pass", _f("major")),
             "adversarial_reviewer": _v("fix", _f("major"))}
    tri = Q.triage_reviews({p: found[p] for p in order}, _profile(order, required=False))
    assert (tri["outcome"], tri["score"], tri["blocking"]) == ("pass", 100, [])
    assert [f["title"] for f in tri["advisory"]] == ["boom"]


@pytest.mark.parametrize("severity", ["nit", "minor"])
@pytest.mark.parametrize("order", [(CONF, BOARD), (BOARD, CONF)])
def test_an_advisory_security_major_shared_with_a_lesser_required_finding_blocks(order, severity):
    found = {CONF: _v("pass", _f(severity)), BOARD: _v("pass", _f("major", category="security"))}
    tri = Q.triage_reviews({p: found[p] for p in order}, _profile(order, required=False))
    assert tri["outcome"] == "fix"
    assert [(f["severity"], f["security_block"]) for f in tri["blocking"]] == [("major", True)]


def test_ensure_writes_nothing_for_a_campaign_moved_since_it_was_read(tree, tmp_path):
    cfg = {"data_dir": str(tmp_path), "config_dir": str(tmp_path)}
    S.campaign_dir(cfg, "C").mkdir(parents=True)
    S.write_state(cfg, "C", _state(state="PARKED"))
    state = _state()                                        # the tick's older REVIEWING copy
    RS.ensure(cfg, state, _profile())
    assert "review_set" not in state and "review_set" not in S.read_state(cfg, "C")
    assert S.read_ledger(cfg, "C", types=["review.set"]) == []


def test_export_and_legacy_review_history_count_a_recorded_reviewer():
    name = "board_check"
    head = {"type": "review.set", "seq": 1, "personas": [CONF, name], "advisory": []}
    events = [head,
              {"type": "run.end", "seq": 2, "persona": name, "verdict_ok": True},
              {"type": "finding", "seq": 3, "persona": name, "severity": "must_fix",
               "title": "t", "files": []},
              {"type": "note", "seq": 4, "author": "queue", "text": "review score 0/80 fix"}]
    stats = CE._reviewer_stats(events)
    assert (stats["reviewer_findings"], stats["reviewer_blocking"]) == (1, 1)
    rows = CE.finding_rows({"campaign": "C", "spec_id": "SPEC-1"}, events)
    assert [(r["persona"], r["severity"]) for r in rows] == [(name, "must_fix")]
    assert CP.review_outcomes(events)[0]["must_fix"] == 1
    assert CP.review_outcomes(events[1:])[0]["must_fix"] == 0      # not recorded: not counted


@pytest.mark.parametrize("order", [(CONF, BOARD), (BOARD, CONF)])
def test_a_required_must_fix_raises_an_advisory_security_major(order):
    found = {CONF: _v("pass", _f("must_fix")),
             BOARD: _v("pass", _f("major", category="security"))}
    tri = Q.triage_reviews({p: found[p] for p in order}, _profile(order, required=False))
    assert [(f["severity"], f["security_block"]) for f in tri["blocking"]] == [("must_fix", True)]


def test_an_added_conformance_reviewer_is_still_read_in_a_later_loop():
    profile = _profile((BOARD,), required=False)
    state = _state(1, review_set=_set([CONF, BOARD], [BOARD], loop=0))
    assert PR.reviewers_of(profile, state) == [BOARD]
    assert RS.judged(state, profile) == [CONF, BOARD]
    state["review_set"]["dropped"] = [CONF]
    assert RS.judged(state, profile) == [BOARD]
    assert RS.judged(_state(review_set=_set([CONF], [BOARD])), profile) == [CONF]
    assert RS.judged(_state(), profile) == [BOARD]


def test_divergence_takes_the_advisory_set_in_force_at_each_finding():
    def head(*advisory):
        return {"type": "review.set", "personas": [CONF, BOARD], "advisory": list(advisory)}

    def found(title):
        return {"type": "finding", "persona": BOARD, "severity": "major", "title": title}

    fix = {"type": "transition", "to": "IMPLEMENTING", "reason": "review_fix"}
    events = [head(BOARD), found("advisory"), fix, head(), found("required"), fix]
    assert [[f.title for f in r.findings] for r in DV.rounds(events)] == [[], ["required"]]


def test_a_recorded_reviewer_gets_the_lean_session_behaviour_of_a_reviewer(monkeypatch, tmp_path):
    name = "board_check"                      # no `_reviewer` suffix: only the record says so
    state = _state(1, reviewer_names=[name],
                   lean={"sessions": True, "packet": True, "collator": True})
    (tmp_path / "packet-loop-1.json").write_text("{}", encoding="utf-8")
    (tmp_path / "findings-loop-1.json").write_text(
        '{"collated": [{"severity": "major", "title": "too thin"}]}', encoding="utf-8")
    monkeypatch.setattr(S, "campaign_dir", lambda *a: tmp_path)
    note = SS.history_note({}, state, name)
    assert "too thin" in note and "packet-loop-" not in note and str(tmp_path) not in note
    assert "packet-loop-1.json" in SS.history_note({}, state, "implementer")     # names files

    monkeypatch.setattr(SS, "check", lambda *a, **kw: ({"session_id": "s1"}, None))
    monkeypatch.setattr(SS, "continuation", lambda *a: "continue")

    def shaped(mode):
        return SS.shape({}, state, name, {"review_mode": mode}, "review it", backend="fake",
                        model="sonnet", tier=None)

    full, delta = shaped("full"), shaped("delta")
    assert full["persist_session"] and "resume_session" not in full
    assert full["prompt"].startswith("review it")
    assert (delta["resume_session"], delta["prompt"]) == ("s1", "continue")


@pytest.mark.parametrize("persona", [CONF, "board_check"])
def test_a_recorded_reviewer_sees_the_same_earlier_runs_as_a_builtin_one(monkeypatch, persona):
    ends = [{"type": "run.end", "run_id": f"{n:03d}-x", "persona": p}
            for n, p in enumerate(["implementer", CONF, "board_check", CONF, "board_check"], 1)]
    monkeypatch.setattr(S, "read_ledger",
                        lambda *a, tail=None, **kw: ends[-tail:] if tail else list(ends))
    state = _state(reviewer_names=["board_check"], last_review={"entry_run": 3})
    # runs 4 and 5 are this review's own pass-through
    assert [e["run_id"] for e in Q._previous_runs({}, state, persona)] == ["002-x", "003-x"]
