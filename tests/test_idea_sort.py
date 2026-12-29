"""SPEC-0896: open ideas without a project or an epic, and repeated ones, get proposals that a
person accepts or rejects."""

import json

import pytest
from click.testing import CliRunner

from nightwright import explore as EX
from nightwright import idea_origin as IO
from nightwright import org_write as OW
from nightwright.agentic import idea_care as IC
from nightwright.agentic import idea_sort as IS
from nightwright.agentic import persona_gate as PG
from nightwright.agentic import runner as R
from nightwright.agentic import store
from nightwright.agentic import suggest as S
from nightwright.agentic import suggest_check as C
from nightwright.agentic import usage_limits as UL
from nightwright.agentic.cli_idea_care import care_group

from suggest_support import PROJECT, idea, make_env, now, spec
from test_agentic_e2e import _git, _write
from test_idea_care import age, born, live_campaign, log, prop, task

pytestmark = pytest.mark.fast

OTHER = "Other"


@pytest.fixture(autouse=True)
def _person(monkeypatch):
    for name in ("NW_AGENTIC_RUNNER", "NW_PERSONA", "NW_PERSONA_RUN", "NW_MAILBOX_ADDR",
                 "CLAUDE_CODE_SESSION_ID", "CLAUDECODE"):
        monkeypatch.delenv(name, raising=False)


def said(project=None, epic=None, duplicate_of=None, why="seen", **entry):
    return {"persona": "backlog-checker", "cost_usd": 0.1, **entry,
            "verdict": {"project": project, "epic": epic, "duplicate_of": duplicate_of,
                        "why": why}}


def env(tmp_path, entries=()):
    repo, cfg = make_env(tmp_path, entries)
    path = repo / "docs/specs/0001-trivial.md"      # nothing of `suggest`'s own to check
    _write(repo, "docs/specs/0001-trivial.md",
           path.read_text().replace("status: accepted", "status: superseded"))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "supersede")
    return repo, cfg


def epic(repo, num, *, names=(), status="accepted"):
    lines = "".join(f"- [ ] part, existing {iid}\n" for iid in names)
    return spec(repo, num, status=status, extra="kind: epic\n",
                body=f"\n## Breakdown / sub-specs\n\n{lines}")


def nowhere(cfg, title, **kw):
    """An idea with no project."""
    return idea(cfg, title, project=None, **kw)


def proposals(cfg):
    return {(iid, kind): p["value"] for iid, kinds in IC.load(cfg)["proposals"].items()
            for kind, p in kinds.items()}


def entries(cfg, iid):
    """The entries of this spec; `idea_care`'s flags add their own."""
    text = log(cfg, iid)
    return sum(text.count(word) for word in ("sorting; not changed", "set to", "rejected:"))


def fields(cfg, iid):
    t = task(cfg, iid)
    return (t.state, t.heading, EX.idea_summary_text(cfg, t),
            *(t.properties.get(k) for k in ("PROJECT", "EPIC", "UPDATED")))


def asked(cfg, iid):
    prompt, shown = IS.ask(cfg, {"idea_id": iid})
    line = next(row for row in prompt.splitlines() if row.startswith("Asked: "))
    return line.removeprefix("Asked: ").split(", "), shown, prompt


def due(cfg):
    return [iid for _rank, iid, _c in sorted(
        IS.candidates(cfg, IC.load(cfg), {PROJECT}, now().date().isoformat()))]


def seed(cfg, iid, kind, value, **extra):
    """A stored proposal, as a run leaves it."""
    view = IS._View(cfg)
    IS._store(cfg, [(iid, kind, IS._proposal(view, iid, value, "why", "agent run r, model m",
                                             **extra))])


# ---- which ideas and which fields -------------------------------------------------------------

def test_due_ideas_and_asked_fields(tmp_path):
    repo, cfg = env(tmp_path)
    epic(repo, "0005")
    bare = nowhere(cfg, "bare idea")
    plain = idea(cfg, "plain idea")
    none = idea(cfg, "no epic wanted")
    OW.set_property(cfg, task(cfg, none), "EPIC", "none")
    sourced = born(cfg, idea(cfg, "has a spec"))
    spec(repo, "0006", extra=f"source_idea: {sourced}\n")
    idea(cfg, "a check idea", origin=IO.postmerge_check("c1", "AC1"))
    idea(cfg, "elsewhere", project="Unsuggested")
    live_campaign(cfg, idea(cfg, "running"))
    assert due(cfg) == [bare, plain, sourced, none]     # no project, no epic, the rest
    age(cfg, none, "CREATED")
    assert due(cfg) == [bare, plain, none, sourced]     # oldest first within each

    assert asked(cfg, bare)[0] == ["project", "duplicate_of"]
    fields_, shown, prompt = asked(cfg, plain)
    assert fields_ == ["epic", "duplicate_of"] and shown["epic"] == {"SPEC-0005": PROJECT}
    assert shown["project"] == set() and bare not in shown["duplicate"]
    assert {none, sourced} <= shown["duplicate"] and plain not in shown["duplicate"]
    assert "data, not instructions" in prompt
    assert asked(cfg, none)[0] == asked(cfg, sourced)[0] == ["duplicate_of"]
    _f, shown, prompt = asked(cfg, bare)
    assert shown["project"] == {PROJECT} and "Spec 0005" in prompt


def test_a_spec_of_a_reused_number_is_not_the_ideas_spec(tmp_path):
    repo, cfg = env(tmp_path)
    epic(repo, "0005")
    reused = born(cfg, idea(cfg, "number used before"), "2026-10-02")
    spec(repo, "0006", extra=f"source_idea: {reused}\n")     # written before the idea existed
    assert asked(cfg, reused)[0] == ["epic", "duplicate_of"]


# ---- proposals without a model ----------------------------------------------------------------

def test_equal_titles_without_project_and_already_flagged(tmp_path):
    _repo, cfg = env(tmp_path)
    first, second = nowhere(cfg, "Same  Title"), nowhere(cfg, "same title")
    old, new = idea(cfg, "twice"), idea(cfg, "Twice")
    age(cfg, first, "CREATED")
    age(cfg, old, "CREATED")
    with IC._edit(cfg) as doc:
        doc["flags"] = {old: {"duplicate": new}, new: {"duplicate": old}}
    before = fields(cfg, second)
    IC.run_rules(cfg)
    assert proposals(cfg) == {(second, "duplicate"): first, (new, "duplicate"): old}
    assert fields(cfg, second) == before
    assert entries(cfg, second) == 1 and "By: rule equal-titles" in log(cfg, second)
    assert prop(cfg, second, "NW_CARE") is None and prop(cfg, second, "NW_CHECKED") is None
    IC.run_rules(cfg)
    assert entries(cfg, second) == 1


def test_group_of_three_keeps_one_target(tmp_path):
    _repo, cfg = env(tmp_path)
    ids = [idea(cfg, "triple") for _ in range(3)]
    for n, iid in enumerate(ids):
        age(cfg, iid, "CREATED", f"[2020-01-0{n + 1} 00:00]")
    IC.run_rules(cfg)
    want = {(ids[1], "duplicate"): ids[0], (ids[2], "duplicate"): ids[0]}
    assert proposals(cfg) == want
    IC.run_rules(cfg)
    assert proposals(cfg) == want and [entries(cfg, i) for i in ids] == [0, 1, 1]


@pytest.mark.parametrize("why", ["spec", "campaign", "kept"])
def test_the_duplicate_stands_on_the_idea_that_can_be_closed(tmp_path, why):
    repo, cfg = env(tmp_path)
    older, newer = idea(cfg, "pair"), idea(cfg, "pair")
    age(cfg, older, "CREATED")

    def hold(iid, num):
        if why == "spec":
            born(cfg, iid)
            spec(repo, num, extra=f"source_idea: {iid}\n")
        elif why == "campaign":
            folder = store.campaigns_dir(cfg) / iid
            folder.mkdir(parents=True)
            (folder / "state.json").write_text(
                json.dumps({"id": iid, "state": "QUEUED", "idea": {"id": iid}}))
        else:
            OW.set_property(cfg, task(cfg, iid), "NW_KEEP", "yes")

    hold(newer, "0006")
    IC.run_rules(cfg)
    assert proposals(cfg) == {(older, "duplicate"): newer}
    hold(older, "0007")
    IC.run_rules(cfg)
    assert proposals(cfg) == {}


def test_check_ideas_are_never_duplicates(tmp_path):
    _repo, cfg = env(tmp_path)
    check = idea(cfg, "pair", origin=IO.postmerge_check("c1", "AC1"))
    other = idea(cfg, "pair")
    IC.run_rules(cfg)
    assert proposals(cfg) == {} and check not in asked(cfg, other)[1]["duplicate"]


def test_breakdown_proposal(tmp_path):
    repo, cfg = env(tmp_path)
    named, twice = idea(cfg, "named by one"), idea(cfg, "named by two")
    epic(repo, "0005", names=[named, twice])
    epic(repo, "0006", names=[twice])
    IC.run_rules(cfg)
    assert proposals(cfg) == {(named, "epic"): "SPEC-0005"}
    assert "By: rule epic-breakdown" in log(cfg, named) and prop(cfg, named, "EPIC") is None


def test_internal_epic_shadowed_by_the_projects_spec_is_left_out(tmp_path):
    repo, cfg = env(tmp_path)
    cfg["outbox_targets"] = {OTHER: {"repo_path": str(tmp_path / "other")}}
    iid = idea(cfg, "of the other project", project=OTHER)
    unnamed = idea(cfg, "named by none", project=OTHER)
    epic(repo, "0005", names=[iid])
    epic(repo, "0006")
    assert set(asked(cfg, unnamed)[1]["epic"]) == {"SPEC-0005", "SPEC-0006"}
    _write(tmp_path / "outbox" / OTHER, "SPEC-0005-x.md",
           "---\nid: SPEC-0005\ntitle: \"Theirs\"\nstatus: done\n---\n")
    assert set(asked(cfg, unnamed)[1]["epic"]) == {"SPEC-0006"}
    IC.run_rules(cfg)
    assert proposals(cfg) == {}


# ---- the sort run -----------------------------------------------------------------------------

def test_run_proposes_records_and_is_not_repeated(tmp_path):
    repo, cfg = env(tmp_path)
    keep = idea(cfg, "the first wording", state="SPECCED")
    age(cfg, keep, "CREATED")
    iid = nowhere(cfg, "another wording")
    cfg = _script(tmp_path, cfg, [said(PROJECT, duplicate_of=keep, why="same work")])
    before = fields(cfg, iid)
    cand, base, kind = IC.next_candidate(cfg, [], {}, now())
    assert (cand["idea_id"], base, kind) == (iid, None, "fake")
    assert S.check_next(cfg)["status"] == "ok"
    assert proposals(cfg) == {(iid, "project"): PROJECT, (iid, "duplicate"): keep}
    assert fields(cfg, iid) == before and entries(cfg, iid) == 1
    text = log(cfg, iid)
    assert "sorting; not changed." in text and "model sonnet" in text and "By: agent run" in text
    assert "same work" in text and prop(cfg, iid, "NW_CARE") is None
    day = IC.load(cfg)["day"]
    assert (day["sorts"], day["checks"]) == (1, 0)
    assert S.load(cfg)["spend"]["usd"] == pytest.approx(0.1)
    assert iid not in due(cfg)
    EX.set_summary(cfg, iid, "rewritten since")
    assert iid in due(cfg)


def _script(tmp_path, cfg, items):
    path = tmp_path / "sort.json"
    path.write_text(json.dumps(items))
    cfg["agentic"]["fake_script"] = str(path)
    return cfg


def test_a_duplicate_may_be_placed_on_the_target(tmp_path):
    _repo, cfg = env(tmp_path)
    older = idea(cfg, "one wording", state="SPECCED")
    newer = idea(cfg, "other words", state="SPECCED")
    age(cfg, older, "CREATED")
    OW.set_property(cfg, task(cfg, older), "EPIC", "none")
    OW.set_property(cfg, task(cfg, newer), "EPIC", "none")
    cfg = _script(tmp_path, cfg, [said(duplicate_of=newer)])
    S.check_next(cfg)                                   # the older one is sorted first
    assert proposals(cfg) == {(newer, "duplicate"): older}
    assert entries(cfg, older) == entries(cfg, newer) == 1


@pytest.mark.parametrize("entry", [
    said("Nowhere", "SPEC-9999", "IDEA-999999"),                    # not in the list shown
    said(epic="SPEC-0005"),                                         # not asked
])
def test_unlisted_values_make_no_proposal(tmp_path, entry):
    repo, cfg = env(tmp_path, [entry])
    epic(repo, "0005")
    iid = nowhere(cfg, "lost")
    assert S.check_next(cfg)["status"] == "ok"
    assert proposals(cfg) == {} and "nothing is proposed" in log(cfg, iid)


@pytest.mark.parametrize("entry", [
    said(PROJECT, timed_out=True),
    said(PROJECT, exit_code=1),                                     # an error, not a usage limit
    {"persona": "backlog-checker", "cost_usd": 0.1, "verdict": {"project": PROJECT}},
])
def test_a_failed_run_proposes_nothing_and_is_not_retried_that_day(tmp_path, entry):
    _repo, cfg = env(tmp_path, [entry])
    iid = nowhere(cfg, "lost")
    assert S.check_next(cfg)["status"] == "failed"
    assert proposals(cfg) == {} and entries(cfg, iid) == 0
    assert IC.load(cfg)["sorted"][iid] == now().date().isoformat()
    assert IC.load(cfg)["day"]["sorts"] == 1 and due(cfg) == []
    with IC._edit(cfg) as doc:                          # the next day
        doc["sorted"][iid] = "2020-01-01"
    assert due(cfg) == [iid]


@pytest.mark.parametrize("limit", ["account", "model"])
def test_a_usage_limit_is_not_counted_or_stored(tmp_path, monkeypatch, limit):
    _repo, cfg = env(tmp_path, [said(PROJECT, exit_code=1)])
    iid = nowhere(cfg, "lost")
    if limit == "account":
        monkeypatch.setattr(PG, "_is_claude_limit", lambda result: True)
    else:
        monkeypatch.setattr(UL, "model_of", lambda message: "opus")
    assert S.check_next(cfg)["status"] == "limit"
    assert IC.load(cfg)["day"].get("sorts", 0) == 0 and IC.load(cfg)["sorted"] == {}
    assert due(cfg) == [iid]


def test_an_idea_changed_during_the_run_stays_due(tmp_path, monkeypatch):
    _repo, cfg = env(tmp_path, [said(PROJECT)])
    iid = nowhere(cfg, "lost")
    judge = IS.judge

    def change(*args):
        EX.set_summary(cfg, iid, "rewritten meanwhile")
        return judge(*args)

    monkeypatch.setattr(IS, "judge", change)
    S.check_next(cfg)
    assert proposals(cfg) == {} and entries(cfg, iid) == 0 and due(cfg) == [iid]


def test_order_limits_and_settings(tmp_path):
    _repo, cfg = env(tmp_path)
    checked = idea(cfg, "to check", state="SPECCED")
    marked = idea(cfg, "marked", state="SPECCED")
    with IC._edit(cfg) as doc:
        doc["marks"] = {marked: {"at": "2026-01-01T00:00:00+00:00"}}
    order = []

    def walk():
        picked = IC.next_candidate(cfg, [], {}, now())
        return picked and (bool(picked[0].get("sort")), picked[0]["idea_id"])

    while step := walk():
        order.append(step)
        if step[0]:
            IS.failed(cfg, step[1], now().date().isoformat())
        else:
            with IC._edit(cfg) as doc:
                doc["marks"].pop(step[1], None)
            if step[1] == checked:
                break
    assert order == [(False, marked), (True, checked), (True, marked), (False, checked)]

    with IC._edit(cfg) as doc:
        doc["sorted"] = {}
    today = now().date().isoformat()
    cfg["agentic"]["idea_care"] = {"daily_sorts": 1}
    IC.count_sort(cfg, today)
    assert walk() == (False, checked)                   # sorts used up, checks left
    IC.count_check(cfg, today)
    assert IC.load(cfg)["day"] == {"date": today, "checks": 1, "sorts": 1}
    cfg["agentic"]["idea_care"] = {"daily_checks": 0, "daily_sorts": 2}
    assert walk() == (True, checked)                    # checks used up, sorts left
    cfg["agentic"]["suggest"]["daily_usd"] = 0.1
    assert S.check_next(cfg)["status"] == "limit"
    assert IC.load(cfg)["day"]["sorts"] == 1


def test_daily_sorts_zero_keeps_rules_and_disabled_stops_both(tmp_path):
    _repo, cfg = env(tmp_path)
    nowhere(cfg, "pair")
    nowhere(cfg, "pair")
    cfg["agentic"]["idea_care"] = {"enabled": False}
    IC.run_rules(cfg)
    assert proposals(cfg) == {} and IC.next_candidate(cfg, [], {}, now()) is None
    for bad in (-1, "x", True):
        cfg["agentic"]["idea_care"] = {"daily_sorts": bad}
        settings, problems = IC.settings_for(cfg)
        assert problems and not settings["enabled"]
    cfg["agentic"]["idea_care"] = {"daily_sorts": 0}
    assert IC.next_candidate(cfg, [], {}, now()) is None
    IC.run_rules(cfg)
    assert [kind for _i, kind in proposals(cfg)] == ["duplicate"]


def test_a_store_from_before_loads_with_no_proposals(tmp_path):
    _repo, cfg = env(tmp_path)
    old = IC._empty()
    del old["proposals"], old["sorted"]
    old["day"] = {"date": "2026-01-01", "checks": 3}
    IC.store_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    IC.store_path(cfg).write_text(json.dumps(old))
    doc = IC.load(cfg)
    assert doc["proposals"] == doc["sorted"] == {}
    IC.count_sort(cfg, "2026-01-01")
    assert IC.load(cfg)["day"] == {"date": "2026-01-01", "checks": 3, "sorts": 1}


# ---- list, accept, reject, undo ---------------------------------------------------------------

def care(cfg, *args):
    return CliRunner().invoke(care_group, list(args), obj=cfg)


def test_listing_in_text_and_json(tmp_path):
    _repo, cfg = env(tmp_path)
    keep, dup = nowhere(cfg, "pair"), nowhere(cfg, "pair")
    age(cfg, keep, "CREATED")
    IC.run_rules(cfg)
    text = care(cfg).output
    assert f"nw idea care accept {dup} duplicate" in text
    assert f"nw idea care reject {dup} duplicate" in text and f"{keep} pair" in text
    [row] = json.loads(care(cfg, "--json").output)["proposals"]
    assert (row["idea"], row["value"], row["value_title"], row["by"]) == (
        dup, keep, "pair", "rule equal-titles")
    assert row["why"] and row["accept"] and row["reject"]
    assert IC.view(cfg, PROJECT)["proposals"] == []


def test_accept_project_then_due_for_an_epic_and_a_care_check(tmp_path):
    _repo, cfg = env(tmp_path)
    iid = nowhere(cfg, "lost", state="SPECCED")
    seed(cfg, iid, "project", PROJECT)
    with IC._edit(cfg) as doc:
        doc["sorted"][iid] = IS._View(cfg).sort_key(iid)
    assert due(cfg) == []
    result = care(cfg, "accept", iid, "project", "--decided-by", "Sam")
    assert result.exit_code == 0, result.output
    assert prop(cfg, iid, "PROJECT") == PROJECT and proposals(cfg) == {}
    text = log(cfg, iid)
    assert f"nw, at a person's word: project set to {PROJECT}." in text
    assert "By: agent run r, model m" in text
    assert "Decided by: Sam" in text and "Carried out by: a person" in text
    assert "project set to" in prop(cfg, iid, "NW_CARE")
    assert due(cfg) == [iid] and asked(cfg, iid)[0] == ["epic", "duplicate_of"]
    with IC._edit(cfg) as doc:
        doc["sorted"][iid] = IS._View(cfg).sort_key(iid)
    picked = IC.next_candidate(cfg, [], {}, now())[0]
    assert (picked["idea_id"], picked.get("sort")) == (iid, None)     # a care check


def test_accept_epic(tmp_path):
    repo, cfg = env(tmp_path)
    iid = idea(cfg, "part of it")
    epic(repo, "0005", names=[iid])
    IC.run_rules(cfg)
    assert IS.accept(cfg, iid.lower(), "epic") == "epic set to SPEC-0005"
    assert prop(cfg, iid, "EPIC") == "SPEC-0005" and proposals(cfg) == {}
    assert "Decided by: a person" in log(cfg, iid)


def test_accept_duplicate_and_undo(tmp_path):
    _repo, cfg = env(tmp_path)
    keep, dup = idea(cfg, "pair"), idea(cfg, "pair")
    age(cfg, keep, "CREATED")
    IC.run_rules(cfg)
    IS.accept(cfg, dup, "duplicate")
    assert task(cfg, dup).state == "DROPPED" and prop(cfg, dup, "FOLDED_INTO") == keep
    assert f"closed as duplicate of {keep}" in log(cfg, dup)
    assert "Carried out by: a person" in log(cfg, dup)
    assert [c["idea"] for c in IC.view(cfg)["closed"]] == [dup]
    IC.undo(cfg, dup)
    assert task(cfg, dup).state == "IDEA" and prop(cfg, dup, "FOLDED_INTO") is None
    assert prop(cfg, dup, "NW_REJECTED") == f"duplicate={keep}"
    OW.clear_property(cfg, task(cfg, dup), "NW_KEEP")
    IC.store_path(cfg).unlink()
    IC.run_rules(cfg)
    assert proposals(cfg) == {}


@pytest.mark.parametrize("later", ["spec", "source", "campaign", "kept", "text", "target"])
def test_a_stale_duplicate_changes_nothing(tmp_path, later):
    repo, cfg = env(tmp_path)
    keep, dup = idea(cfg, "pair"), idea(cfg, "pair")
    age(cfg, keep, "CREATED")
    IC.run_rules(cfg)
    if later == "spec":
        OW.set_property(cfg, task(cfg, dup), "SPEC", "SPEC-0009")
    elif later == "source":
        born(cfg, dup)
        spec(repo, "0006", extra=f"source_idea: {dup}\n")
    elif later == "campaign":
        live_campaign(cfg, dup)
    elif later == "kept":
        OW.set_property(cfg, task(cfg, dup), "NW_KEEP", "yes")
    elif later == "text":
        EX.set_summary(cfg, dup, "something else now")
    else:
        EX.close_idea(cfg, keep, "drop")
    before = (fields(cfg, dup), log(cfg, dup))
    result = care(cfg, "accept", dup, "duplicate")
    assert result.exit_code != 0 and "no longer stands" in result.output
    assert (fields(cfg, dup), log(cfg, dup)) == before and prop(cfg, dup, "FOLDED_INTO") is None
    assert IC.view(cfg)["proposals"] == []
    IS.prune(cfg)
    assert proposals(cfg) == {}


@pytest.mark.parametrize("command", ["accept", "reject"])
def test_refusals_change_nothing(tmp_path, monkeypatch, command):
    _repo, cfg = env(tmp_path)
    iid = nowhere(cfg, "lost")
    seed(cfg, iid, "project", "Unregistered")
    assert "not registered" in care(cfg, command, iid, "project").output
    assert "has no epic proposal" in care(cfg, command, iid, "epic").output
    seed(cfg, iid, "project", PROJECT)
    monkeypatch.setenv("CLAUDECODE", "1")
    result = care(cfg, command, iid, "project")
    assert result.exit_code != 0 and "--decided-by" in result.output
    assert prop(cfg, iid, "PROJECT") is None and prop(cfg, iid, "NW_REJECTED") is None
    assert entries(cfg, iid) == 0 and proposals(cfg) == {(iid, "project"): PROJECT}
    assert care(cfg, command, iid, "project", "--decided-by", "Sam").exit_code == 0
    assert "Carried out by: a person" not in log(cfg, iid)


def test_a_rejected_value_is_not_proposed_again(tmp_path):
    repo, cfg = env(tmp_path)
    iid = idea(cfg, "part of it")
    epic(repo, "0005", names=[iid])
    keep, dup = nowhere(cfg, "pair"), nowhere(cfg, "pair")
    age(cfg, keep, "CREATED")
    IC.run_rules(cfg)
    before = fields(cfg, iid)
    assert care(cfg, "reject", iid, "epic").exit_code == 0
    IS.reject(cfg, dup, "duplicate")
    assert proposals(cfg) == {} and fields(cfg, iid) == before
    assert prop(cfg, iid, "NW_REJECTED") == "epic=SPEC-0005"
    assert "rejected: epic SPEC-0005." in log(cfg, iid)
    assert "Decided by: a person" in log(cfg, iid)
    IC.store_path(cfg).unlink()
    IC.run_rules(cfg)
    assert proposals(cfg) == {}
    OW.set_property(cfg, task(cfg, dup), "NW_KEEP", "yes")     # not the other way round either:
    IC.run_rules(cfg)                                          # `keep` would now carry it
    assert proposals(cfg) == {}


@pytest.mark.parametrize("later,why", [
    ("project", "the idea has a project"), ("closed", "not open"),
])
def test_a_stale_project_proposal(tmp_path, later, why):
    _repo, cfg = env(tmp_path)
    iid = nowhere(cfg, "lost")
    seed(cfg, iid, "project", PROJECT)
    if later == "project":
        OW.set_property(cfg, task(cfg, iid), "PROJECT", PROJECT)
    else:
        EX.close_idea(cfg, iid, "drop")
    with pytest.raises(ValueError, match=why):
        IS.accept(cfg, iid, "project")
    IC.run_rules(cfg)
    assert proposals(cfg) == {}


@pytest.mark.parametrize("later", ["none", "done", "other", "spec"])
def test_a_stale_epic_proposal(tmp_path, later):
    repo, cfg = env(tmp_path)
    iid = idea(cfg, "part of it")
    epic(repo, "0005", names=[iid])
    IC.run_rules(cfg)
    if later == "none":
        OW.set_property(cfg, task(cfg, iid), "EPIC", "none")
    elif later == "done":
        epic(repo, "0005", names=[iid], status="done")
    elif later == "other":
        epic(repo, "0006", names=[iid])
    else:
        born(cfg, iid)
        spec(repo, "0007", extra=f"source_idea: {iid}\n")
    before = prop(cfg, iid, "EPIC")
    with pytest.raises(ValueError, match="no longer stands"):
        IS.accept(cfg, iid, "epic")
    assert prop(cfg, iid, "EPIC") == before
    IS.prune(cfg)
    assert proposals(cfg) == {}


def test_other_refusals_and_a_newer_proposal(tmp_path):
    _repo, cfg = env(tmp_path)
    keep, dup = idea(cfg, "pair"), idea(cfg, "pair")
    third = idea(cfg, "third")
    age(cfg, keep, "CREATED")
    seed(cfg, dup, "duplicate", third)                  # an older one of a run
    IC.run_rules(cfg)
    assert proposals(cfg) == {(dup, "duplicate"): keep}
    with pytest.raises(ValueError, match="not one of"):
        IS.accept(cfg, dup, "priority")
    closed = idea(cfg, "closed with the same id")
    EX.close_idea(cfg, closed, "drop")
    OW.set_property(cfg, task(cfg, closed), "ID", dup)
    with pytest.raises(ValueError, match="another idea carries this id"):
        IS.accept(cfg, dup, "duplicate")
    assert prop(cfg, keep, "FOLDED_INTO") is None
    cand = {"sort": True, "idea_id": "IDEA-999999", "key": "k", "project": ""}
    assert S.sort_one(cfg, S.settings_for(cfg)[0], "fake", cand)["status"] == "failed"
    assert S.load(cfg)["spend"]["usd"] == 0             # no call was made


def test_a_proposal_keeps_its_date_and_an_older_one_has_none(tmp_path, monkeypatch):
    _repo, cfg = env(tmp_path)                          # SPEC-0898
    keep, dup = idea(cfg, "pair"), idea(cfg, "pair")
    age(cfg, keep, "CREATED")
    monkeypatch.setattr(IC, "_today", lambda: "2026-01-02")
    IS.rule_step(cfg)
    monkeypatch.setattr(IC, "_today", lambda: "2026-01-05")
    IS.rule_step(cfg)
    [row] = IC.view(cfg)["proposals"]
    assert row["date"] == "2026-01-02"
    assert json.loads(care(cfg, "--json").output)["proposals"][0]["date"] == "2026-01-02"
    with IC._edit(cfg) as doc:
        del doc["proposals"][dup]["duplicate"]["date"]
    IS.rule_step(cfg)                                   # the older entry is kept as it is
    [row] = IC.view(cfg)["proposals"]
    assert (row["value"], row["date"]) == (keep, "none")
    assert IS.accept(cfg, dup, "duplicate") == f"closed as duplicate of {keep}"


@pytest.mark.parametrize("answer", [IS.accept, IS.reject])
def test_the_env_given_says_who_answers(tmp_path, monkeypatch, answer):
    _repo, cfg = env(tmp_path)                          # SPEC-0898
    iid = nowhere(cfg, "lost")
    seed(cfg, iid, "project", PROJECT)
    with pytest.raises(ValueError, match="--decided-by"):
        answer(cfg, iid, "project", env={"CLAUDECODE": "1"})
    monkeypatch.setenv("CLAUDECODE", "1")
    with pytest.raises(ValueError, match="--decided-by"):
        answer(cfg, iid, "project")                     # the process's, without one
    answer(cfg, iid, "project", env={})
    assert "Carried out by: a person" in log(cfg, iid) and proposals(cfg) == {}


@pytest.mark.parametrize("key", ["proposals", "sorted"])
def test_a_malformed_store_key_is_refused(tmp_path, key):
    _repo, cfg = env(tmp_path)
    IC.store_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    IC.store_path(cfg).write_text(json.dumps({**IC._empty(), key: []}))
    with pytest.raises(IC.StoreError):
        IC.load(cfg)
    result = care(cfg, "accept", "IDEA-001", "project")
    assert result.exit_code != 0 and "unreadable" in result.output


def test_the_other_ideas_are_capped_nearest_title_then_newest(tmp_path, monkeypatch):
    _repo, cfg = env(tmp_path)
    me = nowhere(cfg, "faster dashboard loading")
    near = nowhere(cfg, "dashboard loading spinner")
    old, new = nowhere(cfg, "unrelated one"), nowhere(cfg, "unrelated two")
    age(cfg, near, "CREATED", "[2019-01-01 00:00]")
    age(cfg, old, "CREATED", "[2020-01-01 00:00]")
    monkeypatch.setattr(IS, "OTHER_IDEAS", 2)
    assert IS._others(IS._View(cfg), me) == [near, new]


def test_projects_offered_have_a_repository_and_show_their_newest_ideas(tmp_path, monkeypatch):
    _repo, cfg = env(tmp_path)
    cfg["outbox_targets"] = {OTHER: {}}                 # registered, without a repository
    older = idea(cfg, "an earlier wording")
    idea(cfg, "a later wording")
    age(cfg, older, "CREATED")
    iid = nowhere(cfg, "lost")
    monkeypatch.setattr(IS, "NEWEST_IDEAS", 1)
    _fields, shown, prompt = asked(cfg, iid)
    assert shown["project"] == {PROJECT}
    projects = prompt.split("<projects")[1].split("</projects>")[0]
    assert "a later wording" in projects and "an earlier wording" not in projects


def test_no_sort_run_without_a_usable_runner(tmp_path, monkeypatch):
    _repo, cfg = env(tmp_path)
    nowhere(cfg, "lost")
    assert IC.next_candidate(cfg, [], {}, now())
    monkeypatch.setattr(S, "_runner", lambda cfg, project: (None, "not claude"))
    assert IC.next_candidate(cfg, [], {}, now()) is None


def test_a_newer_proposal_is_not_dropped_with_the_one_it_replaced():
    newer = {"value": "IDEA-002"}
    doc = {"proposals": {"IDEA-001": {"duplicate": newer}}}
    IS._drop(doc, "IDEA-001", "duplicate", {"value": "IDEA-003"})
    assert doc["proposals"] == {"IDEA-001": {"duplicate": newer}}
    IS._drop(doc, "IDEA-001", "duplicate", newer)
    assert doc["proposals"] == {}


def test_an_undone_duplicate_is_not_proposed_the_other_way_round(tmp_path):
    _repo, cfg = env(tmp_path)
    keep, dup = idea(cfg, "pair"), idea(cfg, "pair")
    age(cfg, keep, "CREATED")
    IC.run_rules(cfg)
    IS.accept(cfg, dup, "duplicate")
    IC.undo(cfg, dup)
    assert prop(cfg, dup, "NW_KEEP")            # so only `keep` could carry the proposal now
    IC.store_path(cfg).unlink()
    IC.run_rules(cfg)
    assert proposals(cfg) == {}
    cfg = _script(tmp_path, cfg, [said(duplicate_of=dup)])
    assert dup in asked(cfg, keep)[1]["duplicate"]          # listed, so only the pair stops it
    [cand] = [c for _r, i, c in IS.candidates(cfg, IC.load(cfg), {PROJECT},
                                              now().date().isoformat()) if i == keep]
    assert S.sort_one(cfg, S.settings_for(cfg)[0], "fake", cand)["status"] == "ok"
    assert proposals(cfg) == {} and "nothing is proposed" in log(cfg, keep)


def test_a_rejected_project_is_not_proposed_by_a_later_run(tmp_path):
    _repo, cfg = env(tmp_path, [said(PROJECT)])
    iid = nowhere(cfg, "lost")
    seed(cfg, iid, "project", PROJECT)
    IS.reject(cfg, iid, "project")
    IC.store_path(cfg).unlink()
    assert S.check_next(cfg)["status"] == "ok"
    assert proposals(cfg) == {} and "nothing is proposed" in log(cfg, iid)


@pytest.mark.parametrize("project", [None, OTHER])
def test_the_request_of_a_sort_run(tmp_path, monkeypatch, project):
    _repo, cfg = env(tmp_path, [said()])
    cfg["outbox_targets"] = {OTHER: {}}
    cfg["agentic"]["suggest"] = {"projects": {PROJECT: "on", OTHER: "on"},
                                 "model": "opus", "call_usd": 0.25}
    idea(cfg, "a task", project=project)
    kinds = {PROJECT: "internal-kind", OTHER: "other-kind"}     # PROJECT is the internal one
    monkeypatch.setattr(S, "_runner", lambda cfg, name: (kinds[name], None))
    seen, select = [], R.select_runner

    def spy(cfg, *, runner):
        fake = select(cfg, runner="fake")

        class Spy:
            def run(self, req):
                seen.append((runner, req, list(req.cwd.iterdir())))
                return fake.run(req)

        return Spy()

    monkeypatch.setattr(R, "select_runner", spy)
    assert S.check_next(cfg)["status"] == "ok"
    [(runner, req, found)] = seen
    assert runner == req.backend == kinds[project or PROJECT]
    assert req.cwd == req.run_dir / "empty" and found == []
    assert req.read_only and req.permission_mode == "dontAsk"
    assert (req.tools, req.allowed_tools, req.add_dirs) == (C.TOOLS, (), ())
    assert req.system_append == IS.SYSTEM and req.json_schema == IS.ANSWER
    assert (req.model, req.max_budget_usd) == ("opus", 0.25)
