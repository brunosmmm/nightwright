"""SPEC-0885: the open ideas are marked, flagged, closed on clear proof and recorded."""

import datetime as dt
import json
from types import SimpleNamespace

import click
import pytest
from click.testing import CliRunner

from nightwright import explore as EX
from nightwright import export as XP
from nightwright import idea_origin as IO
from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright import specs as SP
from nightwright import workflow as W
from nightwright.agentic import auto_decisions as AD
from nightwright.agentic import followups as FU
from nightwright.agentic import idea_care as IC
from nightwright.agentic import queue as Q
from nightwright.agentic import store
from nightwright.agentic import suggest as S
from nightwright.agentic import suggest_check as C
from nightwright.agentic.cli_idea_care import care_group

from suggest_support import PROJECT, answer, idea, make_env, now, spec
from test_agentic_e2e import _git, _write

pytestmark = pytest.mark.fast

QUOTE = "def the_built_behavior():"
OLD = "[2020-01-01 Wed 00:00]"
OLD_MARK = "2020-01-01T00:00:00+00:00"


@pytest.fixture(autouse=True)
def _person(monkeypatch):
    for name in ("NW_AGENTIC_RUNNER", "NW_PERSONA", "NW_PERSONA_RUN", "NW_MAILBOX_ADDR",
                 "CLAUDE_CODE_SESSION_ID", "CLAUDECODE"):
        monkeypatch.delenv(name, raising=False)


def commit(repo, files, message="change"):
    for rel, text in files.items():
        _write(repo, rel, text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", message)


def env(tmp_path, entries=()):
    repo, cfg = make_env(tmp_path, entries)
    cfg["org_idea_keywords"] += ["EXPORTED", "SHIPPED"]
    cfg["agentic"]["idea_care"] = {"daily_sorts": 0}   # care checks only; sorting: test_idea_sort
    commit(repo, {"src/pkg/thing.py": f"import os\n{QUOTE}\n    return os\n"})
    return repo, cfg


def no_accepted_spec(repo):
    """Leave `suggest` nothing of its own from the repository's one accepted spec."""
    path = repo / "docs/specs/0001-trivial.md"
    commit(repo, {"docs/specs/0001-trivial.md":
                  path.read_text().replace("status: accepted", "status: superseded")})


def task(cfg, iid):
    ORG.invalidate_tasks_cache()
    return IC._find(cfg, iid)


def prop(cfg, iid, name):
    return task(cfg, iid).properties.get(name)


def log(cfg, iid):
    return EX.read_idea_enrichment(cfg, task(cfg, iid))["log"]


def age(cfg, iid, name="UPDATED", stamp=OLD):
    """A stamp no write of today can repeat."""
    OW.set_property(cfg, task(cfg, iid), name, stamp, touch=False)


def born(cfg, iid, day="2026-10-01"):
    """`:CREATED:` on `day`, or none. The specs of these tests are created on 2026-10-01."""
    if day is None:
        OW.clear_property(cfg, task(cfg, iid), "CREATED")
    else:
        OW.set_property(cfg, task(cfg, iid), "CREATED", f"[{day} Thu 09:00]", touch=False)
    return iid


def is_open(cfg, iid):
    return task(cfg, iid).state in ("IDEA", "INCUBATE", "SPECCED")


def view_ids(cfg, key):
    return [row["idea"] for row in IC.view(cfg)[key]]


def checked(cfg, repo, iid, verdict="already_built", at=None, **change):
    """A stored check of `iid`, reported as `suggest.check` does."""
    base = C.base_for(cfg, PROJECT)
    cand = IC._candidate(cfg, iid, task(cfg, iid), PROJECT, S.spec_index(cfg))
    raw = answer(verdict, built_by=["SPEC-0003"])["verdict"]
    raw.update(all_parts=True, code=[{"path": "src/pkg/thing.py", "line": 2, "text": QUOTE}])
    raw.update(change)
    stored = C.judge({k: v for k, v in raw.items() if v is not None}, base, cand["spec_id"])
    if at:
        stored["at"] = at
    IC.note_check(cfg, cand, stored, base, run="run-1", model="sonnet")
    return cand


# ---- the rule pass ----------------------------------------------------------------------------

def test_marks_from_a_newly_done_spec(tmp_path):
    repo, cfg = env(tmp_path)
    source = idea(cfg, "the source idea")
    spec(repo, "0003", extra=f"source_idea: {source}\n")
    commit(repo, {"other/dup.py": "a\n", "src/pkg/dup.py": "a\n", "docs/notes.md": "a\n"})
    by_id = idea(cfg, "waits for SPEC-0003.")
    by_source = idea(cfg, "after it", summary=f"Follows {source}, then more.")
    by_path = idea(cfg, "path", summary="Change ./src/pkg/thing.py.")
    by_name = idea(cfg, "name")
    EX.append_log(cfg, by_name, "thing.py is slow")
    unmarked = [idea(cfg, "docs", summary="see docs/notes.md"),
                idea(cfg, "ambiguous name", summary="see dup.py"),
                idea(cfg, "longer token SPEC-00031 and xthing.py"),
                idea(cfg, "check SPEC-0003", origin=IO.postmerge_check("c1", "AC1"))]
    nw_wrote = idea(cfg, "only nw wrote it")
    EX.append_log(cfg, nw_wrote, "nw, not a person: flagged x.\nEvidence: SPEC-0003")
    IC.run_rules(cfg)
    assert IC.load(cfg)["marks"] == {}                              # first run
    age(cfg, by_id)
    title, updated, state = (task(cfg, by_id).heading, prop(cfg, by_id, "UPDATED"),
                             task(cfg, by_id).state)
    spec(repo, "0003", status="done", extra=f"source_idea: {source}\n", commit=False)
    commit(repo, {"src/pkg/thing.py": "changed\n", "docs/notes.md": "b\n",
                  "src/pkg/dup.py": "b\n"})
    IC.run_rules(cfg)
    marks = IC.load(cfg)["marks"]
    assert set(marks) >= {by_id, by_source, by_path, by_name}
    assert not set(marks) & {*unmarked, nw_wrote}
    entry = log(cfg, by_id)
    assert entry.count("marked for a new check") == 1
    for line in ("nw, not a person:", "By: rule mark", "Reason:", "Evidence: SPEC-0003",
                 f"Checked against: {PROJECT} "):
        assert line in entry
    assert prop(cfg, by_id, "NW_CARE").startswith("nw | marked for a new check | ")
    assert (task(cfg, by_id).heading, prop(cfg, by_id, "UPDATED"), task(cfg, by_id).state) \
        == (title, updated, state)
    assert updated == OLD
    # a later cause while the mark stands goes to the store only
    spec(repo, "0004", commit=False)
    commit(repo, {})
    IC.run_rules(cfg)
    spec(repo, "0004", status="done", commit=False)
    EX.set_summary(cfg, by_id, "and SPEC-0004")
    commit(repo, {})
    IC.run_rules(cfg)
    assert "SPEC-0004" in IC.load(cfg)["marks"][by_id]["causes"]
    assert log(cfg, by_id).count("marked for a new check") == 1


def test_generated_ideas_closed_by_rule(tmp_path):
    repo, cfg = env(tmp_path)
    lines = "".join(
        f"- AC{n} — {state} — c1 — look — evidence: seen\n" for n, state in
        ((1, "passed 2026-12-01"), (2, "failed 2026-12-01"), (4, "passed 2026-12-01")))
    spec(repo, "0005", body=f"\n## Post-merge checks\n\n{lines}- AC3 — pending — c1 — look\n")
    passed = idea(cfg, "check 1", origin=IO.postmerge_check("c1", "AC1"))
    failed = idea(cfg, "check 2", origin=IO.postmerge_check("c1", "AC2"))
    pending = idea(cfg, "check 3", origin=IO.postmerge_check("c1", "AC3"))
    check_failed = idea(cfg, "bug 4", origin=IO.check_failed("c1", "AC4"))
    handled = idea(cfg, "settled by the tick", origin=IO.postmerge_check("c1", "AC4"))
    store.campaigns_dir(cfg).joinpath("c1").mkdir(parents=True)
    store.campaigns_dir(cfg).joinpath("c1", "state.json").write_text(json.dumps(
        {"id": "c1", "state": "MERGED", "deferrals": [{"idea_id": handled, "key": "AC4"}]}))

    def leftover(name, summary):
        return idea(cfg, name, origin=IO.review_leftover(name), summary=summary)

    ticked = leftover("aaa", "- [x] one\n- [X] two")
    unticked = leftover("bbb", "- [x] one\n- [ ] two")
    overflow = leftover("ccc", "- [x] one\n- +3 more findings not listed (see it)")
    empty = leftover("ddd", "nothing listed")
    partly = leftover("eee", "- [X] a\n- [-] b")
    IC.run_rules(cfg)
    assert [is_open(cfg, i) for i in (passed, check_failed, ticked)] == [False] * 3
    assert all(is_open(cfg, i) for i in (failed, pending, handled, unticked, overflow, empty, partly))
    assert task(cfg, ticked).state == "DROPPED"
    assert prop(cfg, ticked, "CLOSE_REASON").startswith("Closed by nw on ")
    assert prop(cfg, ticked, "NW_CLOSED").split(" | ")[1] == "rule leftovers-settled"
    assert log(cfg, passed).count("nw, not a person: closed as settled") == 1
    assert "By: rule postmerge-settled" in log(cfg, passed)
    assert {passed, check_failed, ticked} <= set(view_ids(cfg, "closed"))
    # ticking the last item changes the ideas file, not the base
    EX.set_summary(cfg, unticked, "- [x] one\n- [x] two")
    IC.run_rules(cfg)
    assert not is_open(cfg, unticked)


@pytest.mark.parametrize("case", ["auto_close", "live", "live-spec", "question", "question-spec",
                                  "kept"])
def test_rule_close_held_back(tmp_path, monkeypatch, case):
    from nightwright.agentic import escalations as ESC
    _repo, cfg = env(tmp_path)
    iid = idea(cfg, "done", origin=IO.review_leftover("aaa"), summary="- [x] one")
    if case == "auto_close":
        cfg["agentic"]["idea_care"] = {"auto_close": False}
    elif case == "live":
        live_campaign(cfg, iid)
    elif case in ("live-spec", "question-spec"):
        OW.set_property(cfg, task(cfg, iid), "SPEC", "SPEC-0009")
        if case == "live-spec":
            live_campaign(cfg, spec_id="SPEC-0009")
        else:
            monkeypatch.setattr(ESC, "list_all", lambda *a, **k: [{"spec_id": "SPEC-0009"}])
    elif case == "question":
        EX.add_question(cfg, iid, "which?")
    else:
        OW.set_property(cfg, task(cfg, iid), "NW_KEEP", "yes")
    IC.run_rules(cfg)
    assert is_open(cfg, iid)
    offers = IC.load(cfg)["offers"]
    assert (iid not in offers) if case == "kept" else (offers[iid]["verdict"]
                                                       == "leftovers-settled")


def live_campaign(cfg, iid=None, **state):
    folder = store.campaigns_dir(cfg) / "live"
    folder.mkdir(parents=True)
    folder.joinpath("state.json").write_text(json.dumps(
        {"id": "live", "state": "QUEUED", "idea": {"id": iid}, **state}))


def test_duplicate_and_spec_done_flags(tmp_path):
    repo, cfg = env(tmp_path)
    one, two = idea(cfg, "Same  Title"), idea(cfg, "same title")
    linked = idea(cfg, "linked")
    OW.set_property(cfg, task(cfg, linked), "SPEC", "SPEC-0003")
    sourced, half = (born(cfg, idea(cfg, name)) for name in ("sourced", "half"))
    spec(repo, "0003", status="done")
    spec(repo, "0004", status="done", extra=f"source_idea: {sourced}\n")
    spec(repo, "0005", status="done", extra=f"source_idea: {half}\n")
    spec(repo, "0006", extra=f"source_idea: {half}\n")
    idea(cfg, "same title", project="Elsewhere")                    # another project's
    age(cfg, one)
    age(cfg, linked)
    IC.run_rules(cfg)
    for iid in (one, linked):
        assert (prop(cfg, iid, "UPDATED"), task(cfg, iid).state) == (OLD, "IDEA")
    flags = IC.load(cfg)["flags"]
    assert flags == {one: {"duplicate": two}, two: {"duplicate": one},
                     linked: {"spec-done": "SPEC-0003"}, sourced: {"spec-done": "SPEC-0004"}}
    assert IC.load(cfg)["marks"] == {} and is_open(cfg, linked)     # first run marks nothing
    assert f"flagged duplicate." in log(cfg, one) and f"Evidence: {two}" in log(cfg, one)
    later = idea(cfg, "later")
    OW.set_property(cfg, task(cfg, later), "SPEC", "SPEC-0003")
    EX.retitle_idea(cfg, two, "another")
    IC.run_rules(cfg)
    doc = IC.load(cfg)
    assert list(doc["marks"]) == [later]                            # newly flagged spec-done
    assert one not in doc["flags"] and two not in doc["flags"]
    assert log(cfg, linked).count("flagged spec-done") == 1         # once


def test_settings_store_and_tick(tmp_path):
    _repo, cfg = env(tmp_path)
    iid = idea(cfg, "done", origin=IO.review_leftover("aaa"), summary="- [x] one")
    assert IC.settings_for({"agentic": {}}) == (IC.DEFAULTS, [])
    for bad in ("x", {"enabled": "yes"}, {"daily_checks": -1}, {"auto_close": 1}):
        cfg["agentic"]["idea_care"] = bad
        settings, problems = IC.settings_for(cfg)
        assert not settings["enabled"] and problems
    cfg["agentic"]["idea_care"] = {"enabled": False}
    IC.run_rules(cfg)
    assert is_open(cfg, iid) and not IC.store_path(cfg).exists()
    assert IC.next_candidate(cfg, [], {}, now()) is None
    del cfg["agentic"]["idea_care"]
    IC.store_path(cfg).write_text("{nope")
    with pytest.raises(IC.StoreError):
        IC.run_rules(cfg)
    checked(cfg, _repo, iid, "still_wanted")
    pool = type("P", (), {"runner_since": "x"})()
    IC._last_pass.clear()
    IC.on_tick(cfg, pool)
    assert IC.store_path(cfg).read_text() == "{nope"
    assert is_open(cfg, iid) and "checked on" not in log(cfg, iid)
    assert any("unreadable" in p for p in IC.view(cfg)["problems"])
    IC.store_path(cfg).unlink()
    IC._last_pass.clear()
    IC.on_tick(cfg, type("P", (), {"runner_since": None})())
    assert is_open(cfg, iid)                                        # not the one-shot tick
    IC.on_tick(cfg, pool)
    assert not is_open(cfg, iid)


# ---- the verdict (§6) -------------------------------------------------------------------------

def test_clear_proof_closes(tmp_path):
    repo, cfg = env(tmp_path)
    spec(repo, "0003", status="done")
    iid = idea(cfg, "build it", summary="The thing.")
    OW.set_idea_tags(cfg, iid, ["keepme"])
    EX.append_log(cfg, iid, "an earlier note of a person", incubate=False)
    tags, before = task(cfg, iid).tags, log(cfg, iid)
    checked(cfg, repo, iid)
    assert "keepme" in tags and task(cfg, iid).tags == tags
    assert log(cfg, iid).startswith(before.rstrip())
    assert task(cfg, iid).state == "DROPPED"
    assert prop(cfg, iid, "CLOSE_REASON").endswith("already built by SPEC-0003")
    entry = log(cfg, iid)
    assert entry.count("nw, not a person:") == 1 and "closed as already built." in entry
    assert "By: agent run run-1, model sonnet" in entry and "src/pkg/thing.py:2" in entry
    date, by, sha, previous, evidence = prop(cfg, iid, "NW_CLOSED").split(" | ")
    assert (by, previous) == ("agent run run-1, model sonnet", "IDEA")
    assert sha and "SPEC-0003" in evidence and "already built" in prop(cfg, iid, "NW_CHECKED")
    assert task(cfg, iid).heading == "build it"
    assert EX.idea_summary_text(cfg, task(cfg, iid)).strip() == "The thing."


@pytest.mark.parametrize("case", [
    "still_wanted", "partly_built", "outdated", "unclear", "no_all_parts", "commit_only",
    "wrong_line", "docs_path", "short_text", "no_code", "bad_code", "live", "question",
    "remainder", "kept", "auto_close"])
def test_each_condition_holds_the_close(tmp_path, case):
    repo, cfg = env(tmp_path)
    iid = idea(cfg, "build it")
    spec(repo, "0003", status="done")
    quote = {"path": "src/pkg/thing.py", "line": 2, "text": QUOTE}
    change, verdict = {}, "already_built"
    if case in ("still_wanted", "partly_built", "outdated", "unclear"):
        verdict = case
    elif case == "no_all_parts":
        change = {"all_parts": None}
    elif case == "commit_only":
        change = {"built_by": [_git(repo, "rev-parse", "--short=8", "HEAD")]}
    elif case == "wrong_line":
        change = {"code": [quote, {**quote, "line": 3}]}
    elif case == "docs_path":
        change = {"code": [{"path": "docs/specs/0003-s0003.md", "line": 2,
                            "text": "id: SPEC-0003"}]}
    elif case == "short_text":
        change = {"code": [{**quote, "text": "  def the  "}]}
    elif case == "no_code":
        change = {"code": None}
    elif case == "bad_code":
        change = {"code": [{**quote, "line": "2"}]}
    elif case == "live":
        live_campaign(cfg, iid)
    elif case == "question":
        EX.add_question(cfg, iid, "which?")
    elif case == "remainder":
        spec(repo, "0007", body=f"\n## Split remainders\n\n- {iid} — the rest — what is left\n")
        assert IC._named_remainder(cfg, iid, C.base_for(cfg, PROJECT))
    elif case == "kept":
        OW.set_property(cfg, task(cfg, iid), "NW_KEEP", "yes")
    elif case == "auto_close":
        cfg["agentic"]["idea_care"] = {"auto_close": False}
    checked(cfg, repo, iid, verdict, **change)
    assert is_open(cfg, iid)
    assert (iid in IC.load(cfg)["offers"]) == (case not in ("still_wanted", "kept"))
    label = "unclear" if case == "unclear" else verdict.replace("_", " ")
    assert f", {label}; not changed" in log(cfg, iid)


def test_unchanged_check_and_text_changed_during_a_check(tmp_path):
    repo, cfg = env(tmp_path)
    iid = idea(cfg, "want it")
    with IC._edit(cfg) as doc:
        doc["marks"][iid] = {"at": "2026-01-01", "causes": []}
    updated = prop(cfg, iid, "UPDATED")
    cand = IC._candidate(cfg, iid, task(cfg, iid), PROJECT, {})
    EX.set_summary(cfg, iid, "new words")
    stored = C.judge(answer()["verdict"], C.base_for(cfg, PROJECT), None)
    IC.note_check(cfg, cand, stored, C.base_for(cfg, PROJECT), run="r", model="m")
    assert iid in IC.load(cfg)["marks"] and "checked on" not in log(cfg, iid)
    age(cfg, iid)
    updated, state = OLD, task(cfg, iid).state
    checked(cfg, repo, iid, "still_wanted")
    assert iid not in IC.load(cfg)["marks"]
    assert "checked on " in log(cfg, iid) and ", still wanted; not changed" in log(cfg, iid)
    assert " still wanted " in prop(cfg, iid, "NW_CHECKED")
    assert prop(cfg, iid, "NW_CARE") is None
    assert (prop(cfg, iid, "UPDATED"), task(cfg, iid).state) == (updated, state)


def test_accepted_spec_candidate_and_group_check_never_close(tmp_path):
    repo, cfg = env(tmp_path)
    owner = idea(cfg, "owns an accepted spec")
    spec(repo, "0003", status="done")
    spec(repo, "0008", extra=f"source_idea: {owner}\n")
    accepted = {**IC._candidate(cfg, owner, task(cfg, owner), PROJECT, {}),
                "spec_id": "SPEC-0008"}
    base = C.base_for(cfg, PROJECT)
    proof = {"built_by": ["SPEC-0003"], "evidence": "seen", "all_parts": True,
             "code": [{"path": "src/pkg/thing.py", "line": 2, "text": QUOTE}]}
    IC.note_check(cfg, accepted, {"verdict": "already_built", **proof}, base, run="r", model="m")
    assert is_open(cfg, owner) and owner in IC.load(cfg)["offers"]
    ids = [idea(cfg, f"m{n}", origin=IO.review_leftover(f"t{n}"), summary="- [ ] x")
           for n in range(3)]
    with IC._edit(cfg) as doc:
        doc["marks"].update({i: {"at": OLD_MARK, "causes": []} for i in ids})
    group = {"members": [{"id": i, "heading": task(cfg, i).heading,
                          "summary": EX.idea_summary_text(cfg, task(cfg, i))} for i in ids]}
    rows = [{"id": i, **proof, "verdict": v}
            for i, v in zip(ids, ("already_built", "partly_built", "still_wanted"))]
    IC.note_check(cfg, group, {"members": rows}, base, run="r", model="m")
    doc = IC.load(cfg)
    assert doc["marks"] == {} and all(is_open(cfg, i) for i in ids)
    assert {i for i in ids if i in doc["offers"]} == set(ids[:2])
    assert all("; not changed" in log(cfg, i) for i in ids)


def test_outdated_is_not_listed_as_work():
    assert not S._listable({"check": {"verdict": "outdated"}})
    assert S._listable({"check": {"verdict": "still_wanted"}})


# ---- the agent pass ---------------------------------------------------------------------------

def test_candidate_order_limit_and_freshness(tmp_path):
    repo, cfg = env(tmp_path)
    marked_new = idea(cfg, "marked later")
    marked_old = idea(cfg, "marked first")
    unchecked = idea(cfg, "unchecked", state="SPECCED")
    unchecked_older = idea(cfg, "unchecked, older", state="SPECCED")
    age(cfg, unchecked, "CREATED", "[2021-01-01 Fri 00:00]")
    age(cfg, unchecked_older, "CREATED", OLD)
    stale = idea(cfg, "stale")
    stale_older = idea(cfg, "stale, checked longer ago")
    fresh = idea(cfg, "fresh")
    covered = idea(cfg, "checked since its mark")
    lapsed = idea(cfg, "checked since its mark, then changed")
    idea(cfg, "a check idea", origin=IO.postmerge_check("c1", "AC1"))
    live_campaign(cfg, idea(cfg, "live"))
    base = C.base_for(cfg, PROJECT)

    def entry(iid, **change):
        cand = IC._candidate(cfg, iid, task(cfg, iid), PROJECT, {})
        return {"verdict": "still_wanted", "text": S.text_key(cand), "at": "2026-01-02",
                "blobs": S.blobs_of(cand, base), **change}

    checks = {stale: entry(stale, text="old", at="2026-01-05"), fresh: entry(fresh),
              stale_older: entry(stale_older, text="old", at="2026-01-03"),
              marked_new: entry(marked_new), marked_old: entry(marked_old),
              covered: entry(covered), lapsed: entry(lapsed, text="old", at="2026-01-06")}
    with IC._edit(cfg) as doc:
        doc["marks"] = {i: {"at": f"2026-{day}T00:00:00+00:00"} for i, day in (
            (marked_new, "02-02"), (marked_old, "02-01"), (covered, "01-01"), (lapsed, "01-01"))}
    order = []
    while picked := IC.next_candidate(cfg, [], checks, now()):
        iid = picked[0]["idea_id"]
        order.append(iid)
        checks[iid] = {"failed": now().date().isoformat()}          # not retried the same day
    assert order == [lapsed, marked_old, marked_new, unchecked_older, unchecked, stale_older,
                     stale]
    cfg["agentic"]["idea_care"] = {"daily_checks": 1, "daily_sorts": 0}
    assert IC.next_candidate(cfg, [], {}, now())
    IC.count_check(cfg, now().date().isoformat())
    assert IC.next_candidate(cfg, [], {}, now()) is None
    cfg["agentic"]["idea_care"] = {"daily_checks": 0, "daily_sorts": 0}
    assert IC.next_candidate(cfg, [], {}, now()) is None


def test_group_entry_counts_for_its_members(tmp_path):
    _repo, cfg = env(tmp_path)
    one = idea(cfg, "m", origin=IO.review_leftover("t1"), summary="- [ ] x")
    other = idea(cfg, "never checked", state="SPECCED")
    checks = {"cleanup-x": {"verdict": "still_wanted", "at": "2026-01-02",
                            "members": [{"id": one}]}}
    assert IC.next_candidate(cfg, [], checks, now())[0]["idea_id"] == other
    checks[other] = {"failed": now().date().isoformat()}
    picked = IC.next_candidate(cfg, [], checks, now())[0]           # group gone: not fresh
    assert (picked["key"], picked["body"]) == (one, "")             # checked alone


@pytest.mark.parametrize("fails", [False, True])
def test_suggest_runs_care_when_it_has_nothing(tmp_path, fails):
    entry = answer(timed_out=True) if fails else answer()
    _repo, cfg = env(tmp_path, [entry, entry])
    no_accepted_spec(_repo)
    iid = idea(cfg, "only care checks this", state="SPECCED")
    result = S.check_next(cfg)
    assert result["candidate"] == iid
    assert IC.load(cfg)["day"]["checks"] == 1                       # a failed one counts too
    assert S.load(cfg)["spend"]["usd"] > 0                          # the shared daily spend
    assert S.check_next(cfg) is None                                # cached, or failed today
    assert ("checked on" in log(cfg, iid)) != fails


def test_suggest_goes_first_and_the_spend_limit_holds(tmp_path):
    _repo, cfg = env(tmp_path, [answer()])
    no_accepted_spec(_repo)
    first = idea(cfg, "suggest's own")
    idea(cfg, "care's", state="SPECCED")
    assert S.check_next(cfg)["candidate"] == first
    assert IC.load(cfg)["day"].get("checks", 0) == 0
    assert "checked on" in log(cfg, first)                          # recorded all the same
    cfg["agentic"]["suggest"]["daily_usd"] = 0
    assert S.check_next(cfg)["status"] == "limit"
    assert IC.load(cfg)["day"].get("checks", 0) == 0


# ---- the command, undo and keep ---------------------------------------------------------------

def test_list_undo_keep(tmp_path):
    repo, cfg = env(tmp_path)
    spec(repo, "0003", status="done")
    closed, asked = idea(cfg, "built", state="INCUBATE"), idea(cfg, "half built")
    checked(cfg, repo, closed)
    checked(cfg, repo, asked, "partly_built")
    with IC._edit(cfg) as doc:
        doc["flags"][asked] = {"duplicate": "IDEA-777"}
    run = lambda *args: CliRunner().invoke(care_group, list(args), obj=cfg)
    out = run().output
    for text in (f"nw idea care undo {closed}", "SPEC-0003", f"nw idea close {asked} --as drop",
                 f"nw idea care keep {asked}", "partly built",
                 f"{asked}, IDEA-777  duplicate: half built"):
        assert text in out
    doc = json.loads(run("--json").output)
    assert doc["schema"] == "nw.idea_care.list.v1" and doc["closed"][0]["idea"] == closed
    assert IC.view(cfg, "Elsewhere")["closed"] == []
    before = log(cfg, closed)
    assert run("undo", closed, "--decided-by", "Sam").exit_code == 0
    assert task(cfg, closed).state == "INCUBATE"
    assert prop(cfg, closed, "NW_CLOSED") is None and prop(cfg, closed, "CLOSE_REASON") is None
    assert prop(cfg, closed, "NW_KEEP") == "yes"
    after = log(cfg, closed)
    assert after.startswith(before.rstrip()) and "Undone: reopened" in after
    assert "Decided by: Sam" in after and "Carried out by: a person" in after
    checked(cfg, repo, closed)
    assert is_open(cfg, closed)                                     # not closed again
    refused = run("undo", closed)
    assert refused.exit_code == 1 and "not on the list" in refused.output
    assert run("keep", asked).exit_code == 0
    assert asked not in IC.load(cfg)["offers"] and prop(cfg, asked, "NW_KEEP") == "yes"
    assert "kept" in log(cfg, asked)
    assert run("keep", "IDEA-9999").exit_code == 1


def test_reopened_by_another_route_is_never_closed_again(tmp_path):
    repo, cfg = env(tmp_path)
    spec(repo, "0003", status="done")
    iid = idea(cfg, "built")
    checked(cfg, repo, iid)
    EX.reopen_idea(cfg, iid)
    assert prop(cfg, iid, "NW_KEEP") == "yes"
    OW.clear_property(cfg, task(cfg, iid), "NW_KEEP")               # as a hand edit leaves it
    IC.record(cfg, iid, "marked for a new check", by="rule mark")
    assert prop(cfg, iid, "NW_KEEP") == "yes" and prop(cfg, iid, "NW_CLOSED")
    checked(cfg, repo, iid)
    assert is_open(cfg, iid)
    assert not IC.may_close(cfg, iid, rule="spec-status")
    EX.set_summary(cfg, iid, "- [x] one")
    OW.set_property(cfg, task(cfg, iid), "ORIGIN", IO.review_leftover("aaa"))
    IC.run_rules(cfg)
    assert is_open(cfg, iid) and iid not in view_ids(cfg, "closed")


def test_close_records_who_decided(tmp_path, monkeypatch):
    from nightwright.cli import idea_close_cmd
    _repo, cfg = env(tmp_path)

    def close(*extra):
        iid = idea(cfg, f"close {len(extra)}")
        res = CliRunner().invoke(idea_close_cmd, [iid, "--as", "drop", *extra], obj=cfg)
        assert res.exit_code == 0, res.output
        return log(cfg, iid)

    assert "Decided by" not in close()
    entry = close("--decided-by", "Sam")
    assert "Closed as drop." in entry and "Decided by: Sam" in entry
    assert "Carried out by: a person" in entry
    monkeypatch.setenv("CLAUDECODE", "1")
    entry = close("--reason", "old")
    assert "Decided by: not recorded" in entry and "Carried out by: session" in entry


# ---- the existing writers ---------------------------------------------------------------------

def test_postmerge_close_records_and_leaves_kept(tmp_path, monkeypatch):
    _repo, cfg = env(tmp_path)
    origin = IO.postmerge_check("c1", "AC1")
    state = {"id": "c1", "spec_id": "SPEC-0001", "spec": {"rel_path": "docs/specs/x.md"}}
    record = {"key": "AC1", "passed": {"date": "2026-12-01", "ref": "main"}}
    closed = idea(cfg, "check", origin=origin)
    AD._close_check_idea(cfg, state, {**record, "idea_id": closed})
    assert task(cfg, closed).state == "RESEARCHED"
    assert "By: rule postmerge-passed" in log(cfg, closed)
    assert prop(cfg, closed, "CLOSE_REASON").startswith("Closed by nw on ")
    kept = idea(cfg, "kept check", origin=origin)
    OW.set_property(cfg, task(cfg, kept), "NW_KEEP", "yes")
    said = []
    monkeypatch.setattr(Q, "journal", lambda _cfg, kind, **kw: said.append((kind, kw)))
    assert "kept" in AD._close_check_idea(cfg, state, {**record, "idea_id": kept})
    assert ("idea_care_kept", {"idea": kept, "rule": "postmerge-passed"}) in said
    assert is_open(cfg, kept)


def test_followup_grouping_records_at_a_persons_word(tmp_path):
    _repo, cfg = env(tmp_path)
    one, two = idea(cfg, "one"), idea(cfg, "two")
    OW.set_property(cfg, task(cfg, two), "NW_KEEP", "yes")
    FU._apply_group(cfg, {"spec_id": "SPEC-0001", "group_id": None, "lines": [],
                          "singles": [one, two], "_fold": {one: two, two: one}})
    entry = log(cfg, one)
    for text in ("nw, at a person's word:", "By: rule followups-grouped",
                 "Decided by: a person", "Carried out by: nw"):
        assert text in entry
    assert not is_open(cfg, one) and prop(cfg, one, "NW_CLOSED") and is_open(cfg, two)


@pytest.mark.parametrize("kept", [False, True])
def test_spec_sync_records_and_leaves_kept(tmp_path, monkeypatch, kept):
    _repo, cfg = env(tmp_path)
    iid = idea(cfg, "synced", state="SPECCED")
    OW.set_property(cfg, task(cfg, iid), "SPEC", "SPEC-0001")
    if kept:
        OW.set_property(cfg, task(cfg, iid), "NW_KEEP", "yes")
    monkeypatch.setattr(W, "_load_spec_fm",
                        lambda _cfg, _sid: {"status": "done", "source_idea": iid})
    monkeypatch.setattr(SP, "_implied_state", lambda *a, **k: "SHIPPED")
    SP.reconcile_ideas(cfg, apply=True, backlinks=False)
    if kept:
        assert task(cfg, iid).state == "SPECCED"
    else:
        assert task(cfg, iid).state == "SHIPPED"
        assert "closed as SHIPPED." in log(cfg, iid) and "By: rule spec-status" in log(cfg, iid)
        assert prop(cfg, iid, "NW_CLOSED").split(" | ")[3] == "SPECCED"


def test_queue_link_merge_reconcile_and_handoff_record(tmp_path, monkeypatch):
    _repo, cfg = env(tmp_path)
    linked = idea(cfg, "linked by the queue")
    state = {"idea": {"id": linked}, "project": PROJECT}
    assert Q._link_idea(cfg, state, "SPEC-0042") is None
    assert "linked to SPEC-0042." in log(cfg, linked) and "state set to SPECCED." in log(cfg, linked)
    Q._mark_handed_off(cfg, {**state, "close": {"pr_url": "u"}}, [], "SPEC-0042",
                       lambda *a: None)
    assert "flagged handed off." in log(cfg, linked)
    Q._clear_handed_off_on_requeue(cfg, "SPEC-0042", "c9", "human", PROJECT)
    assert "flagged no longer handed off." in log(cfg, linked)
    merged = idea(cfg, "merged")
    monkeypatch.setattr(Q, "_project_spec_fm",
                        lambda _state: (
                            {"status": "done", "source_idea": merged, "created": "2099-01-01"},
                            "abc"))
    Q._reconcile_project_spec(cfg, state, [], "SPEC-0043", "MERGED", lambda *a: None)
    assert task(cfg, merged).state == "SHIPPED"
    assert "linked to SPEC-0043." in log(cfg, merged) and "closed as SHIPPED." in log(cfg, merged)
    held = idea(cfg, "held")
    OW.set_property(cfg, task(cfg, held), "NW_KEEP", "yes")
    monkeypatch.setattr(Q, "_project_spec_fm", lambda _state: (
        {"status": "done", "source_idea": held, "created": "2099-01-01"}, "abc"))
    Q._reconcile_project_spec(cfg, state, [], "SPEC-0044", "MERGED", lambda *a: None)
    assert task(cfg, held).state == "IDEA" and "linked to SPEC-0044." in log(cfg, held)


@pytest.mark.parametrize("kept", [False, True])
def test_outbound_pull_records(tmp_path, monkeypatch, kept):
    _repo, cfg = env(tmp_path)
    iid = idea(cfg, "exported", state="SPECCED")
    EX.set_idea_state(cfg, iid, "PROMOTED")
    EX.reopen_idea(cfg, iid, "SPECCED")
    OW.ensure_idea_keyword(cfg, task(cfg, iid).file, "EXPORTED")
    OW.set_state(cfg, task(cfg, iid), "EXPORTED")
    outbox, dest = tmp_path / "outbox.md", tmp_path / "dest.md"
    outbox.write_text("---\nstatus: accepted\n---\n")
    dest.write_text("---\nstatus: done\n---\n")
    monkeypatch.setattr(XP, "_find_outbound_spec", lambda *a: outbox)
    monkeypatch.setattr(XP, "_resolve_portable_spec", lambda *a, **k: dest)
    monkeypatch.setattr(XP, "_resolve_source_idea", lambda *a: iid)
    monkeypatch.setattr(XP, "write_outbox_index", lambda *a: None)
    if kept:
        OW.set_property(cfg, task(cfg, iid), "NW_KEEP", "yes")
    XP.pull_status(cfg, "PROJ-0001")
    assert task(cfg, iid).state == ("EXPORTED" if kept else "SHIPPED")
    if not kept:
        assert "By: rule spec-status" in log(cfg, iid) and "closed as SHIPPED." in log(cfg, iid)
        IC.undo(cfg, iid)
        assert task(cfg, iid).state == "EXPORTED" and prop(cfg, iid, "NW_KEEP") == "yes"


@pytest.mark.parametrize("by", ["queue", "human"])
def test_only_the_queues_own_abandon_records(tmp_path, by):
    repo, cfg = env(tmp_path)
    iid = idea(cfg, "abandoned", state="SPECCED")
    OW.set_property(cfg, task(cfg, iid), "SPEC", "SPEC-0001")
    Q._unlink_idea(cfg, {"id": "c1", "idea": {"id": iid, "state_before": "IDEA"},
                         "spec": {"id": "SPEC-0001"}, "repo": {"root": str(repo)}}, by=by)
    assert task(cfg, iid).state == "IDEA"
    assert ("By: rule campaign-abandoned" in log(cfg, iid)) == (by == "queue")
    assert ("linked to none." in log(cfg, iid)) == (by == "queue")


# ---- edges ------------------------------------------------------------------------------------

def test_proof_bounds_open_escalation_and_busy(tmp_path, monkeypatch):
    from nightwright.agentic import escalations as ESC
    repo, cfg = env(tmp_path)
    base = C.base_for(cfg, PROJECT)
    good = {"path": "src/pkg/thing.py", "line": 2, "text": QUOTE}
    assert IC._proof_holds(base, [good]) and not IC._proof_holds(base, [])
    for bad in ({"line": 0}, {"line": 99}, {"path": "src/gone.py"}):
        assert not IC._proof_holds(base, [{**good, **bad}])
    spec(repo, "0003", status="done")
    iid = idea(cfg, "asked about")
    monkeypatch.setattr(ESC, "list_all", lambda *a, **k: [{"idea_id": iid}])
    checked(cfg, repo, iid)
    assert is_open(cfg, iid)
    no_accepted_spec(repo)
    idea(cfg, "care's", state="SPECCED")
    monkeypatch.setattr(S, "busy_why", lambda _cfg: "a run is live")
    assert S.check_next(cfg) is None                                # only while idle


def test_rewritten_history_failed_pass_and_tick_wiring(tmp_path, monkeypatch):
    _repo, cfg = env(tmp_path)
    idea(cfg, "names SPEC-0001")
    with IC._edit(cfg) as doc:
        doc["bases"][PROJECT] = "0" * 40                            # no longer in the repository
    IC.run_rules(cfg)
    assert IC.load(cfg)["marks"] == {}
    assert IC.load(cfg)["bases"][PROJECT] == C.base_for(cfg, PROJECT).sha
    IC.store_path(cfg).unlink()
    said = []
    monkeypatch.setattr(Q, "journal", lambda _cfg, kind, **kw: said.append(kind))

    def boom(*a):
        raise OSError("no")

    monkeypatch.setattr(IC, "_project_pass", boom)
    IC.run_rules(cfg)
    assert said == ["idea_care_failed"] and IC.load(cfg)["bases"] == {}
    ran = []
    monkeypatch.setattr(IC, "on_tick", lambda *a: ran.append("care"))
    monkeypatch.setattr(S, "on_tick", lambda *a: ran.append("suggest"))
    Q._suggest_tick(cfg, None)
    assert ran == ["care", "suggest"]


def test_the_command_is_registered():
    from nightwright.cli import idea_group
    assert idea_group.commands["care"] is care_group


def test_one_of_two_ideas_with_the_same_id_is_recorded(tmp_path):
    _repo, cfg = env(tmp_path)
    one, two = idea(cfg, "first twin"), idea(cfg, "second twin")
    OW.set_property(cfg, task(cfg, two), "ID", one)
    ORG.invalidate_tasks_cache()
    twins = {t.heading: t for t in IC._all_ideas(cfg) if IC._iid(t) == one}
    second = twins["second twin"]
    before = IC.snapshot(second)
    OW.set_state(cfg, second, "INCUBATE", stamp_closed=False)
    IC.record_change(cfg, one, before, rule="spec-status", reason="moved",
                     pin=(second.file, second.heading))
    ORG.invalidate_tasks_cache()
    logs = {t.heading: EX.read_idea_enrichment(cfg, t)["log"]
            for t in IC._all_ideas(cfg) if IC._iid(t) == one}
    assert "state set to INCUBATE." in logs["second twin"]
    assert "state set to" not in logs["first twin"]


def test_other_reopen_routes_keep_the_idea(tmp_path):
    repo, cfg = env(tmp_path)
    spec(repo, "0003", status="done")
    by_state, by_hand = idea(cfg, "picker"), idea(cfg, "hand edit")
    checked(cfg, repo, by_state)
    checked(cfg, repo, by_hand)
    EX.set_idea_state(cfg, by_state, "IDEA")                        # the TUI picker
    assert prop(cfg, by_state, "NW_KEEP") == "yes"
    OW.set_state(cfg, task(cfg, by_hand), "IDEA")                   # as a hand edit leaves it
    EX.close_idea(cfg, by_hand, "drop", reason="a person's own")
    assert by_hand not in view_ids(cfg, "closed")                   # not shown as nw's


def test_failures_cost_nothing_else(tmp_path, monkeypatch):
    repo, cfg = env(tmp_path, [answer()])
    said = []
    monkeypatch.setattr(Q, "journal", lambda _cfg, kind, **kw: said.append(kind))
    # an unreadable care store stops care, not the suggestions
    no_accepted_spec(repo)
    idea(cfg, "care's", state="SPECCED")
    IC.store_path(cfg).write_text("{nope")
    assert S.check_next(cfg) is None and "idea_care_failed" in said
    IC.store_path(cfg).unlink()
    # a writer's record never raises
    gone = idea(cfg, "written")
    before = IC.snapshot(task(cfg, gone))
    EX.set_idea_state(cfg, gone, "DROPPED")
    said.clear()

    def boom(*a, **k):
        raise OSError("full")

    with monkeypatch.context() as m:
        m.setattr(IC, "record", boom)
        IC.record_change(cfg, gone, before, rule="spec-status", reason="x")
    assert said == ["idea_care_failed"]
    # a check of an idea closed meanwhile writes nothing on it
    checked(cfg, repo, gone, "still_wanted")
    assert "checked on" not in log(cfg, gone)
    # one member's failure does not cost the next
    one, two = idea(cfg, "m1"), idea(cfg, "m2")
    seen = []

    def apply(_cfg, _settings, iid, *a):
        seen.append(iid)
        raise OSError("no")

    monkeypatch.setattr(IC, "_apply", apply)
    group = {"members": [{"id": i, "heading": "h", "summary": ""} for i in (one, two)]}
    IC.note_check(cfg, group, {"members": [{"id": one}, {"id": two}]},
                  C.base_for(cfg, PROJECT), run="r", model="m")
    assert seen == [one, two]


def test_no_line_leaves_a_check_idea_and_the_tick_is_throttled(tmp_path, monkeypatch):
    _repo, cfg = env(tmp_path)
    iid = idea(cfg, "check", origin=IO.postmerge_check("c9", "AC1"))
    IC.run_rules(cfg)
    assert is_open(cfg, iid)
    ran = []
    monkeypatch.setattr(IC, "run_rules", lambda _cfg: ran.append(1))
    IC._last_pass.clear()
    pool = type("P", (), {"runner_since": "x"})()
    IC.on_tick(cfg, pool)
    IC.on_tick(cfg, pool)
    assert ran == [1]


def test_an_outdated_idea_counts_as_unclear(tmp_path):
    repo, cfg = env(tmp_path, [answer("outdated")])
    no_accepted_spec(repo)
    iid = idea(cfg, "replaced long ago")
    assert S.check_next(cfg)["verdict"] == "outdated"
    doc = S.view(cfg)
    assert doc["counts"]["unclear"] == 1 and IC.load(cfg)["offers"][iid]["verdict"] == "outdated"
    assert ", outdated; not changed" in log(cfg, iid)


def test_undo_completes_closed_ideas_and_keep_open_ones(tmp_path):
    repo, cfg = env(tmp_path)
    spec(repo, "0003", status="done")
    closed, still_open = idea(cfg, "built"), idea(cfg, "not yet")
    checked(cfg, repo, closed)

    def offered(name, typed=""):
        command = care_group.commands[name]
        ctx = click.Context(command, obj=cfg)
        return [item.value for item in command.params[0].shell_complete(ctx, typed)]

    assert offered("undo") == [closed]
    assert offered("undo", "IDEA-999") == []
    assert offered("keep") == [still_open]


def test_the_command_prints_brackets_and_long_lines_as_written(tmp_path):
    repo, cfg = env(tmp_path)
    run = lambda *args: CliRunner().invoke(care_group, list(args), obj=cfg).output
    empty = run()
    assert "nw asks about: nothing" in empty and "Flags: none" in empty
    spec(repo, "0003", status="done")
    title = "[bold]not markup[/bold] " + "long " * 40 + "end"
    iid = idea(cfg, title)
    checked(cfg, repo, iid)
    assert f"  {iid}  " in run() and title in run()                 # neither styled nor wrapped
    assert f"{iid} reopened as IDEA" in run("undo", iid)
    assert f"{iid} is kept" in run("keep", iid)
    IC.store_path(cfg).write_text("{nope")
    assert "Problem: idea care store unreadable" in run()


def test_spec_sync_link_is_recorded(tmp_path):
    repo, cfg = env(tmp_path)
    iid = idea(cfg, "named by a spec")
    _write(repo, "docs/specs/0003-s0003.md", "---\nid: SPEC-0003\ntitle: s\nstatus: draft\n"
                                             f"created: 2099-01-01\nsource_idea: {iid}\n---\n")
    SP.reconcile_ideas(cfg, apply=True, backlinks=False)
    assert prop(cfg, iid, "SPEC") == "SPEC-0003"
    entry = log(cfg, iid)
    for text in ("linked to SPEC-0003.", "By: rule spec-status", "Evidence: SPEC-0003"):
        assert text in entry
    assert prop(cfg, iid, "NW_CARE").startswith("nw | linked to SPEC-0003 | ")


def test_disabled_care_writes_nothing_from_a_check(tmp_path):
    repo, cfg = env(tmp_path)
    spec(repo, "0003", status="done")
    iid = idea(cfg, "built")
    before = (log(cfg, iid), dict(task(cfg, iid).properties), task(cfg, iid).state)
    cfg["agentic"]["idea_care"] = {"enabled": False}
    checked(cfg, repo, iid)
    assert (log(cfg, iid), dict(task(cfg, iid).properties), task(cfg, iid).state) == before
    assert IC.load(cfg)["offers"] == {}


def test_offers_are_dropped(tmp_path):
    repo, cfg = env(tmp_path)
    ids = [idea(cfg, name) for name in ("closed later", "rewritten", "wanted again", "stays")]
    closed, rewritten, wanted, stays = ids
    for iid in ids:
        checked(cfg, repo, iid, "partly_built")
    assert view_ids(cfg, "asks") == ids
    EX.close_idea(cfg, closed, "drop", reason="a person's")
    EX.set_summary(cfg, rewritten, "something else now")
    assert view_ids(cfg, "asks") == [wanted, stays]                 # before any pass
    checked(cfg, repo, wanted, "still_wanted")
    assert wanted not in IC.load(cfg)["offers"]
    IC.run_rules(cfg)
    assert list(IC.load(cfg)["offers"]) == [stays]


def open_log(cfg, iid):
    return EX.read_idea_enrichment(cfg, IC._find_open(cfg, iid))["log"]


def test_two_open_ideas_with_one_id_do_not_stop_the_pass(tmp_path):
    repo, cfg = env(tmp_path)
    one, two = idea(cfg, "twin, waits for SPEC-0003"), idea(cfg, "other twin")
    third = idea(cfg, "waits for SPEC-0003 too")
    done = idea(cfg, "ticked", origin=IO.review_leftover("aaa"), summary="- [x] one")
    OW.set_property(cfg, task(cfg, done), "NW_KEEP", "yes")         # not on the first run
    spec(repo, "0003")
    IC.run_rules(cfg)
    OW.set_property(cfg, task(cfg, two), "ID", one)
    OW.clear_property(cfg, task(cfg, done), "NW_KEEP")
    spec(repo, "0003", status="done")
    IC.run_rules(cfg)
    assert list(IC.load(cfg)["marks"]) == [third]
    assert not is_open(cfg, done)
    assert IC.load(cfg)["bases"][PROJECT] == C.base_for(cfg, PROJECT).sha
    assert IC.next_candidate(cfg, [], {}, now())[0]["idea_id"] == third
    checks = {third: {"failed": now().date().isoformat()}}         # only the twins are left
    assert IC.next_candidate(cfg, [], checks, now()) is None


def test_an_id_a_closed_idea_carries_too_is_marked_and_offered_not_closed(tmp_path):
    repo, cfg = env(tmp_path)
    old = idea(cfg, "the old one")
    EX.close_idea(cfg, old, "drop")
    reused = idea(cfg, "waits for SPEC-0003", origin=IO.review_leftover("aaa"),
                  summary="- [ ] one")
    OW.set_property(cfg, task(cfg, reused), "ID", old)
    spec(repo, "0003")
    IC.run_rules(cfg)
    spec(repo, "0003", status="done")
    IC.run_rules(cfg)
    assert old in IC.load(cfg)["marks"] and "marked for a new check." in open_log(cfg, old)
    ORG.invalidate_tasks_cache()
    cand = IC._candidate(cfg, old, IC._find_open(cfg, old), PROJECT, {})
    base = C.base_for(cfg, PROJECT)
    proof = {"verdict": "already_built", "built_by": ["SPEC-0003"], "all_parts": True,
             "evidence": "seen", "code": [{"path": "src/pkg/thing.py", "line": 2,
                                           "text": QUOTE}]}
    IC.note_check(cfg, cand, proof, base, run="r", model="m")
    doc = IC.load(cfg)
    assert old not in doc["marks"] and doc["offers"][old]["verdict"] == "already_built"
    assert IC._find_open(cfg, old) is not None
    assert "already built; not changed." in open_log(cfg, old)
    EX.set_summary(cfg, IC._find_open(cfg, old).heading, "- [x] one")
    IC.run_rules(cfg)
    assert IC._find_open(cfg, old) is not None                      # settled, but offered
    assert IC.load(cfg)["offers"][old]["verdict"] == "leftovers-settled"


def test_one_ideas_failure_costs_no_other_and_is_tried_again(tmp_path, monkeypatch):
    repo, cfg = env(tmp_path)
    bad, good = idea(cfg, "Same"), idea(cfg, "same")
    spec(repo, "0003")
    real, said = IC.record, []

    def record(cfg_, iid, action, **kw):
        if iid == bad:
            raise OSError("no")
        real(cfg_, iid, action, **kw)

    monkeypatch.setattr(Q, "journal", lambda _cfg, kind, **kw: said.append(kind))
    with monkeypatch.context() as m:
        m.setattr(IC, "record", record)
        IC.run_rules(cfg)
    assert "flagged duplicate." in log(cfg, good) and said == ["idea_care_failed"]
    assert list(IC.load(cfg)["flags"]) == [good]
    assert IC.load(cfg)["bases"] == {}                              # not stored: tried again
    IC.run_rules(cfg)
    assert log(cfg, bad).count("flagged duplicate.") == 1
    assert log(cfg, good).count("flagged duplicate.") == 1
    assert IC.load(cfg)["bases"][PROJECT] == C.base_for(cfg, PROJECT).sha


def care_checks(cfg):
    """Every check care asks for, one after another, against suggest's candidates and cache."""
    done, settings = [], S.settings_for(cfg)[0]
    while picked := IC.next_candidate(cfg, S.candidates(cfg, settings, now()),
                                      S.load(cfg)["checks"], now()):
        cand, base, kind = picked
        done.append(cand["idea_id"])
        assert len(done) < 5, done
        S.check(cfg, settings, kind, cand, base, now())
    return done


@pytest.mark.parametrize("source", ["none", "another"])
def test_each_idea_linked_to_a_spec_it_did_not_source_is_checked_once(tmp_path, source):
    built = answer("already_built", built_by=["SPEC-0003"])
    built["verdict"].update(all_parts=True,
                            code=[{"path": "src/pkg/thing.py", "line": 2, "text": QUOTE}])
    repo, cfg = env(tmp_path, [built] * 3)
    no_accepted_spec(repo)
    spec(repo, "0003", status="done")
    owner = born(cfg, idea(cfg, "the owner")) if source == "another" else None
    spec(repo, "0009", extra=f"source_idea: {owner}\n" if owner else "")
    linked = [idea(cfg, name, state="SPECCED") for name in ("b", "c")]
    for iid in linked:
        OW.set_property(cfg, task(cfg, iid), "SPEC", "SPEC-0009")
    with IC._edit(cfg) as doc:
        doc["marks"] = {i: {"at": OLD_MARK, "causes": []} for i in linked}
    done = care_checks(cfg)
    assert done[:2] == linked and done[2:] == ([owner] if owner else [])
    assert IC.load(cfg)["marks"] == {}
    for iid in done:
        assert log(cfg, iid).count("checked on") == 1
        assert is_open(cfg, iid) and iid in IC.load(cfg)["offers"]  # a proof, and still open
    # suggest has left only a spec that no idea is the source of: no idea is asked about again
    again = S.check_next(cfg)
    assert (again and again["candidate"]) == (None if owner else "SPEC-0009")
    assert S.check_next(cfg) is None
    assert all(log(cfg, i).count("checked on") == 1 for i in done)


def test_a_mark_added_during_a_check_stays(tmp_path):
    repo, cfg = env(tmp_path)
    iid = idea(cfg, "x")
    started = (now() - dt.timedelta(minutes=5)).isoformat(timespec="seconds")
    later = (now() + dt.timedelta(minutes=5)).isoformat(timespec="seconds")

    def mark(*causes):
        IC._mark(cfg, iid, task(cfg, iid), list(causes), "abc")

    def check(at):
        checked(cfg, repo, iid, "still_wanted", at=at)
        return iid in IC.load(cfg)["marks"]

    mark("SPEC-0003")
    assert check(started) and not check(later)
    with IC._edit(cfg) as doc:
        doc["marks"][iid] = {"at": OLD_MARK, "causes": ["SPEC-0003"]}
    mark("SPEC-0004")                                               # a later cause, during a check
    assert check(started)
    with IC._edit(cfg) as doc:
        doc["marks"][iid] = {"at": OLD_MARK, "causes": ["SPEC-0004"]}
    mark("SPEC-0004")                                               # nothing new
    assert not check(started)


def test_a_check_idea_is_flagged_spec_done_but_never_marked(tmp_path):
    repo, cfg = env(tmp_path)
    idea(cfg, "there before")
    IC.run_rules(cfg)                                               # the first pass marks nothing
    spec(repo, "0003", status="done")
    checks_it = idea(cfg, "check", origin=IO.postmerge_check("c1", "AC1"))
    plain = idea(cfg, "plain")
    for iid in (checks_it, plain):
        OW.set_property(cfg, task(cfg, iid), "SPEC", "SPEC-0003")
    IC.run_rules(cfg)
    doc = IC.load(cfg)
    assert [doc["flags"][i]["spec-done"] for i in (checks_it, plain)] == ["SPEC-0003"] * 2
    assert list(doc["marks"]) == [plain]


def test_only_a_settled_idea_is_read_again(tmp_path, monkeypatch):
    _repo, cfg = env(tmp_path)
    idea(cfg, "open one", origin=IO.review_leftover("a"), summary="- [ ] x")
    settled = idea(cfg, "settled", origin=IO.review_leftover("b"), summary="- [x] x")
    real, read = IC._find_open, []
    monkeypatch.setattr(IC, "_find_open", lambda c, i: read.append(i) or real(c, i))
    IC.run_rules(cfg)
    assert read == [settled] and not is_open(cfg, settled)


# ---- reused idea numbers (SPEC-0895) ----------------------------------------------------------

FIXED = "nw, not a person: the flag of {} was wrong."


def test_a_spec_flags_only_the_idea_it_was_written_from(tmp_path):
    repo, cfg = env(tmp_path)
    before, same, after, undated = (
        born(cfg, idea(cfg, name), day) for name, day in
        (("before", "2026-09-30"), ("same day", "2026-10-01"), ("after", "2026-10-02"),
         ("undated", None)))
    for num, iid in (("0003", before), ("0004", same), ("0005", after), ("0006", undated)):
        spec(repo, num, status="done", extra=f"source_idea: {iid}\n")
    linked = idea(cfg, "linked")                    # created after the spec; `:SPEC:` names it
    OW.set_property(cfg, task(cfg, linked), "SPEC", "SPEC-0009")
    spec(repo, "0009", status="done", extra=f"source_idea: {linked}\n")
    IC.run_rules(cfg)
    assert IC.load(cfg)["flags"] == {before: {"spec-done": "SPEC-0003"},
                                     same: {"spec-done": "SPEC-0004"},
                                     linked: {"spec-done": "SPEC-0009"}}


def test_a_number_two_ideas_hold_flags_only_the_specs_own(tmp_path):
    repo, cfg = env(tmp_path)

    def pair(closed_day, open_day):
        """An open and a closed idea under one number, both created before the specs."""
        opened = born(cfg, idea(cfg, f"open since {open_day}"), open_day)
        closed = born(cfg, idea(cfg, f"closed, since {closed_day}"), closed_day)
        EX.close_idea(cfg, closed, "drop", reason="not wanted")
        OW.set_property(cfg, task(cfg, closed), "ID", opened)
        return opened

    older_open = pair("2026-09-15", "2026-09-01")
    newer_open = pair("2026-09-01", "2026-09-15")
    spec(repo, "0003", status="done", extra=f"source_idea: {older_open}\n")
    spec(repo, "0004", status="done", extra=f"source_idea: {newer_open}\n")
    IC.run_rules(cfg)
    assert IC.load(cfg)["flags"] == {newer_open: {"spec-done": "SPEC-0004"}}


def test_a_spec_flags_no_idea_of_another_project(tmp_path):
    _repo, cfg = env(tmp_path)
    other = born(cfg, idea(cfg, "elsewhere", project="Elsewhere"))
    specs = {"SPEC-0003": ("done", other, dt.date(2026, 10, 1))}
    held = {other: task(cfg, other)}
    carriers = {other: [held[other]]}
    assert IC._flags(held, specs, carriers, PROJECT) == {}
    assert IC._flags(held, specs, carriers, "Elsewhere") == {other: {"spec-done": "SPEC-0003"}}
    OW.set_property(cfg, task(cfg, other), "SPEC", "SPEC-0003")
    held = {other: task(cfg, other)}
    assert IC._flags(held, specs, {other: [held[other]]}, PROJECT) \
        == {other: {"spec-done": "SPEC-0003"}}


def test_source_of_a_spec():
    def carrier(created="[2026-09-01 Tue]", **props):
        return SimpleNamespace(properties={**props, **({"CREATED": created} if created else {})})

    fm = {"created": "2026-10-01"}
    mine = carrier(PROJECT="RatosBar")
    # a bare id names another spec in each project: no claim outside nightwright's own
    theirs = carrier("[2026-09-15 Tue]", PROJECT=PROJECT, SPEC="SPEC-0001")
    assert SP.source_of([mine, theirs], "SPEC-0001", fm, "RatosBar") is mine
    assert SP.source_of([theirs], "SPEC-0001", fm, "RatosBar") is None
    claims = carrier(PROJECT="RatosBar", SPEC="SPEC-0001")
    assert SP.source_of([claims], "SPEC-0001", fm, PROJECT) is claims
    outbound = carrier(PROJECT=PROJECT, SPEC="ACME-0001")
    assert SP.source_of([outbound], "ACME-0001", fm, "acme") is outbound
    assert SP.source_of([], "SPEC-0001", fm, PROJECT) is None
    assert SP.source_of([carrier()], "SPEC-0001", {}, PROJECT) is None          # undated spec
    assert SP.source_of([carrier(None)], "SPEC-0001", fm, PROJECT) is None      # undated idea
    assert SP.source_of([carrier(), carrier()], "SPEC-0001", fm, PROJECT) is None


def old_flag(cfg, iid, evidence="SPEC-0003", day="2026-12-29"):
    """The `spec-done` entry and flag as the number-only match wrote them."""
    entry = IC._entry("flagged spec-done", by="rule flags", reason="done", evidence=[evidence],
                      project=PROJECT, sha=None)
    EX.append_log(cfg, iid, entry, when=f"[{day} Tue 10:00]", incubate=False, touch=False,
                  task=task(cfg, iid))
    with IC._edit(cfg) as doc:
        doc["flags"][iid] = {"spec-done": evidence}


def pass_again(cfg):
    """A further pass that reads the Logs again, as if the project had never been stamped."""
    with IC._edit(cfg) as doc:
        doc["ideas"] = ""
        doc.pop("retracted", None)
    IC.run_rules(cfg)


def test_a_wrong_flag_is_corrected_once_on_open_and_closed_ideas(tmp_path):
    repo, cfg = env(tmp_path)
    later, closed = idea(cfg, "a later idea"), idea(cfg, "a later closed idea")
    spec(repo, "0003", status="done", extra=f"source_idea: {later}\n")
    spec(repo, "0004", status="done", extra=f"source_idea: {closed}\n")
    old_flag(cfg, later)
    old_flag(cfg, closed, "SPEC-0004")
    # an unrelated nw entry of the same date after the flag does not stand for a correction
    unrelated = IC._entry("checked on 2026-12-29, still wanted; not changed", by="agent",
                          reason="seen", evidence=[], project=PROJECT, sha=None)
    EX.append_log(cfg, later, unrelated, when="[2026-12-29 Tue 11:00]", incubate=False,
                  touch=False, task=task(cfg, later))
    EX.close_idea(cfg, closed, "drop", reason="not wanted")
    assert "retracted" not in IC.load(cfg)
    IC.run_rules(cfg)
    for iid, sid in ((later, "SPEC-0003"), (closed, "SPEC-0004")):
        text = log(cfg, iid)
        assert text.count(FIXED.format("2026-12-29")) == 1
        assert text.count("nw, not a person: flagged spec-done.") == 1       # kept
        entry = text.split(FIXED.format("2026-12-29"))[1]
        for line in ("By: rule flags", f"Evidence: {sid}",
                     f"Reason: {sid} was written 2026-10-01, before this idea existed: the "
                     "number belonged to another idea"):
            assert line in entry
        assert iid not in IC.load(cfg)["flags"]
    assert not is_open(cfg, closed)
    assert list(IC.load(cfg)["retracted"]) == [PROJECT]
    pass_again(cfg)
    assert [log(cfg, i).count("was wrong.") for i in (later, closed)] == [1, 1]


def test_one_correction_for_each_flag_date(tmp_path):
    repo, cfg = env(tmp_path)
    iid = idea(cfg, "flagged thrice")
    spec(repo, "0003", status="done", extra=f"source_idea: {iid}\n")
    for day in ("2026-12-01", "2026-12-29", "2026-12-29"):
        old_flag(cfg, iid, day=day)
    IC.run_rules(cfg)
    pass_again(cfg)
    assert [log(cfg, iid).count(FIXED.format(d)) for d in ("2026-12-01", "2026-12-29")] == [1, 1]


@pytest.mark.parametrize("case", ["same-day", "undated-idea", "undated-spec", "linked",
                                  "not-named", "one-spec-newer", "other-project"])
def test_a_flag_not_proven_wrong_gets_no_correction(tmp_path, case):
    repo, cfg = env(tmp_path)
    iid = idea(cfg, "flagged", project="Elsewhere" if case == "other-project" else PROJECT)
    evidence = "SPEC-0003"
    if case == "same-day":                                  # IDEA-1502: the spec is its own
        born(cfg, iid)
    elif case == "undated-idea":
        born(cfg, iid, None)
    elif case == "linked":
        OW.set_property(cfg, task(cfg, iid), "SPEC", evidence)
    elif case == "one-spec-newer":
        born(cfg, iid, "2026-10-15")
        spec(repo, "0004", status="done", extra=f"source_idea: {iid}\ncreated: 2026-11-01\n")
        evidence = "SPEC-0003, SPEC-0004"
    spec(repo, "0003", status="done",
         extra="" if case == "not-named" else f"source_idea: {iid}\n"
         + ("created:\n" if case == "undated-spec" else ""))
    old_flag(cfg, iid, evidence)
    IC.run_rules(cfg)
    assert "was wrong." not in log(cfg, iid)
    if case == "same-day":
        assert IC.load(cfg)["flags"][iid] == {"spec-done": evidence}


def test_a_failed_correction_is_tried_again(tmp_path, monkeypatch):
    repo, cfg = env(tmp_path)
    iid = idea(cfg, "a later idea")
    spec(repo, "0003", status="done", extra=f"source_idea: {iid}\n")
    old_flag(cfg, iid)
    real = IC.record

    def refuse(cfg_, iid_, action, **kw):
        if action.startswith("the flag of"):
            raise OSError("disk full")
        real(cfg_, iid_, action, **kw)

    monkeypatch.setattr(IC, "record", refuse)
    IC.run_rules(cfg)
    doc = IC.load(cfg)
    assert "retracted" not in doc and PROJECT not in doc["bases"]
    assert "was wrong." not in log(cfg, iid)
    monkeypatch.setattr(IC, "record", real)
    IC.run_rules(cfg)
    assert log(cfg, iid).count("was wrong.") == 1
    assert list(IC.load(cfg)["retracted"]) == [PROJECT]


def test_flags_are_listed_with_titles_and_one_row_per_group(tmp_path):
    repo, cfg = env(tmp_path)
    same = sorted(idea(cfg, "[red]Same[/red] title") for _ in range(3))
    done = born(cfg, idea(cfg, "[bold]built[/bold] already"))
    spec(repo, "0003", status="done", extra=f"source_idea: {done}\n")
    IC.run_rules(cfg)
    rest = ", ".join(same[1:])
    assert IC.view(cfg)["flags"] == [
        {"idea": same[0], "kind": "duplicate", "reference": rest,
         "title": "[red]Same[/red] title"},
        {"idea": done, "kind": "spec-done", "reference": "SPEC-0003",
         "title": "[bold]built[/bold] already"}]
    text = CliRunner().invoke(care_group, [], obj=cfg).output
    assert f"  {same[0]}, {rest}  duplicate: [red]Same[/red] title\n" in text
    assert f"  {done}  spec-done (SPEC-0003): [bold]built[/bold] already\n" in text
    assert text.split("\nFlags:\n")[1].count("duplicate:") == 1     # proposals are listed apart
    shown = json.loads(CliRunner().invoke(care_group, ["--json"], obj=cfg).output)
    assert shown["schema"] == IC.LIST_SCHEMA and shown["flags"] == IC.view(cfg)["flags"]
