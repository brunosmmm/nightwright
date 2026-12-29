"""SPEC-0829: settings, idle clock, candidates, ranking, limits, proofs, cache, spend, hides and
the check's argv."""
import datetime as dt
import os

import pytest

from nightwright import idea_origin as IO
from nightwright import org_write as OW
from nightwright import specs as SP
from nightwright.agentic import followups as FU
from nightwright.agentic import idea_care as IC
from nightwright.agentic import metered as M
from nightwright.agentic import queue as Q
from nightwright.agentic import runner as R
from nightwright.agentic import suggest as S
from nightwright.agentic import suggest_check as C

from suggest_support import (PROJECT, answer, candidates, idea, make_env, now, spec)
from test_agentic_e2e import _git, _write

pytestmark = pytest.mark.fast


@pytest.fixture(autouse=True)
def _no_runner_env(monkeypatch):
    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)


# ---- settings and idle ------------------------------------------------------------------------

def test_settings_defaults_and_values():
    got, problems = S.settings_for({})
    assert (got["model"], got["daily_usd"], got["call_usd"], got["projects"], got["check"],
            problems) == ("sonnet", 2.0, 0.5, {}, True, [])
    got, problems = S.settings_for({"agentic": {"suggest": {
        "daily_usd": 0, "projects": {"a": True, "b": "off"}}}})
    assert (got["daily_usd"], got["projects"], problems) == (0, {"a": "on", "b": "off"}, [])


@pytest.mark.parametrize("raw", [
    "x", {"model": ""}, {"daily_usd": -1}, {"daily_usd": float("nan")}, {"daily_usd": True},
    {"call_usd": 0}, {"projects": ["a"]}, {"projects": {"a": "maybe"}}])
def test_settings_invalid_value_turns_checking_off(raw):
    got, problems = S.settings_for({"agentic": {"suggest": raw}})
    assert got["check"] is False and "checking is off" in problems[0]


def test_other_runner_is_not_checked(monkeypatch):
    monkeypatch.setattr(R, "resolve_runner", lambda cfg, project=None: "cursor")
    assert S._runner({}, "p") == (None, "p: checks run only with the runner claude, not cursor")


def test_idle_clock():
    t0 = dt.datetime(2026, 12, 1, 10, tzinfo=dt.timezone.utc)

    def after(**kw):
        return t0 + dt.timedelta(**kw)

    idle = S.tick_clock({}, True, t0)
    assert idle["since"] == t0.isoformat()
    idle = S.tick_clock(idle, True, after(minutes=4))
    assert idle["since"] == t0.isoformat()                      # kept
    assert S.tick_clock(idle, False, after(minutes=5))["since"] is None
    restarted = S.tick_clock(idle, True, after(minutes=9, seconds=1))       # unwatched gap
    assert restarted["since"] == after(minutes=9, seconds=1).isoformat()

    watched = {"since": t0.isoformat(), "seen_at": after(minutes=10).isoformat()}
    assert S.idle_state(watched, None, after(minutes=10))["idle"] is True
    short = {**watched, "seen_at": after(minutes=9).isoformat()}
    assert S.idle_state(short, None, after(minutes=9))["why"] == "free for less than 10 minutes"
    assert S.idle_state(watched, "busy", after(minutes=10))["why"] == "busy"
    gone = S.idle_state(watched, None, after(minutes=16))
    assert (gone["idle"], gone["why"]) == (False, "no runner is watching")
    assert S.idle_state({}, None, t0)["why"] == "no runner is watching"


@pytest.mark.parametrize("case,why", [
    ("free", None), ("full", "no campaign slot is free"),
    ("waiting", "a campaign is waiting for a slot"),
    ("usage", "the queue is paused: a usage limit holds it"),
    ("temp", "the queue is paused: temporary space is low (502 MB free in /tmp)"),
    ("inodes", "the queue is paused: temporary space is low (9% of inodes free in /tmp)"),
    ("both", "the queue is paused: temporary space is low (502 MB free in /tmp)"), ("ready", "c1 can be admitted"), ("unmet", None),
    ("held", None), ("capped", None)])
def test_busy_causes(monkeypatch, case, why):
    st = {"id": "c1", "state": "WAITING" if case == "waiting" else "QUEUED"}
    if case == "held":
        st["park_requested"] = {"by": "human"}
    monkeypatch.setattr(S.store, "list_campaigns", lambda cfg, **kw: [st])
    monkeypatch.setattr(Q, "slot_counts", lambda cfg, rows: {"free": 0 if case == "full" else 1})
    monkeypatch.setattr(S.PG, "usage_until",
                        lambda cfg: 1.0 if case in ("usage", "both") else None)
    low = {"path": "/tmp", "free_mb": 900 if case == "inodes" else 502,
           "free_inodes_pct": 9.0 if case == "inodes" else 90.0,
           "thresholds": {"tmp_min_free_mb": 512, "tmp_min_free_inodes_pct": 10}}
    monkeypatch.setattr(S, "temp_pressure",
                        lambda cfg: low if case in ("temp", "inodes", "both") else None)
    monkeypatch.setattr(Q, "backlog_view", lambda cfg, campaigns: [
        {"campaign": "c1", "ready": case in ("ready", "held", "capped")}])
    monkeypatch.setattr(Q, "held_by_project_cap", lambda cfg, st, rows: case == "capped")
    assert S.busy_why({}) == why


# ---- candidates and ranking facts --------------------------------------------------------------

def test_candidate_filters(tmp_path, monkeypatch):
    repo, cfg = make_env(tmp_path)
    keep = idea(cfg, "keep me")
    incubating = idea(cfg, "incubating", state="INCUBATE")
    specced = idea(cfg, "specced elsewhere", state="SPECCED")
    postmerge = idea(cfg, "check it", origin=IO.postmerge_check("SPEC-0001", "AC1"))
    followup = idea(cfg, "tidy", origin=IO.review_leftover("0123456789ab"))
    checkfail = idea(cfg, "broken", origin=IO.check_failed("SPEC-0001", "AC1"))
    # SPEC-0857: a title marker without `:ORIGIN:` is an ordinary idea
    marked = [idea(cfg, "old [postmerge SPEC-0001 AC1]"), idea(cfg, f"{FU.MARKER} old")]
    past = idea(cfg, "had a campaign")
    live = idea(cfg, "has a campaign")
    asked = idea(cfg, "has a question")
    S.EX.add_question(cfg, asked, "which one?")
    spec(repo, "0008", status="draft")
    needs = idea(cfg, "needs unfinished", summary="Do x. (needs: SPEC-0008)")
    met = idea(cfg, "needs nothing", summary="Do x. (needs: none)")
    holder = idea(cfg, "needs its holder", summary="y (needs: this)\n\nSplit from SPEC-0008.")
    named = idea(cfg, "named by a line")
    spec(repo, "0009", status="done",
         body=f"\n## Split remainders\n\n- {named} — t — s (needs: SPEC-0008)\n")
    spec(repo, "0010", extra="depends_on: [SPEC-0008]\n")
    closed = idea(cfg, "source closed", state="DROPPED")
    spec(repo, "0011", extra=f"source_idea: {closed}\n")
    source = idea(cfg, "source of a spec")
    spec(repo, "0012", extra=f"source_idea: {source}\n")
    for iid in (closed, source):                # created before the specs that name them
        OW.set_property(cfg, OW.resolve_selector(cfg, iid), "CREATED", "[2026-09-30 Wed]")
    # no idea entry: the stored title decides
    titled = spec(repo, "0013", commit=False)
    titled.write_text(titled.read_text().replace("Spec 0013", "x [postmerge C AC1]"))
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "spec 0013")
    monkeypatch.setattr(S.store, "list_campaigns", lambda cfg, **kw: [
        {"id": "a", "state": "ABANDONED", "idea": {"id": past}},
        {"id": "b", "state": "QUEUED", "idea": {"id": live}}])
    got = candidates(cfg)
    assert set(got) == {keep, incubating, checkfail, met, "SPEC-0001", "SPEC-0012", *marked}
    assert got["SPEC-0012"]["idea_id"] == source
    assert got[checkfail]["bug"] == 0 and "SPEC-0013" not in got
    for gone in (specced, postmerge, followup, past, live, asked, needs, holder, named, source):
        assert gone not in got
    listed = {r["id"] for r in Q.unqueued_view(cfg)["items"]}       # the default is unchanged
    assert incubating in listed and keep not in listed


def test_need_that_names_another_line_is_unmet_until_done():
    siblings = {"the store": {"ref": None}, "the page": {"ref": "IDEA-5"}}
    assert S._note_needs("The store", "SPEC-0001", siblings) == [None]
    assert S._note_needs("the page; this", "SPEC-0001", siblings) == ["IDEA-5", "SPEC-0001"]
    assert S._note_needs(False, "SPEC-0001", {}) == [None]
    specs = {"SPEC-0002": {"status": "done", "idea": "IDEA-5"}}
    assert S._done("IDEA-5", specs, {}) and not S._done("IDEA-6", specs, {})


def test_ranking_facts_from_the_repository(tmp_path):
    repo, cfg = make_env(tmp_path)
    bug = idea(cfg, "a bug", kind="bug", priority="B")
    spec(repo, "0020", extra="kind: epic\n")
    spec(repo, "0021", extra="parent: SPEC-0020\nsize: xs\n")
    spec(repo, "0022", status="draft", extra="depends_on: [SPEC-0021]\n")
    got = candidates(cfg)
    assert (got[bug]["bug"], got[bug]["priority"]) == (1, "B")
    assert S.reasons({**got[bug], "check": None}) == ["bug", "priority B"]
    child = got["SPEC-0021"]
    assert (child["unblocks"], child["epic"], child["size"]) == (1, "SPEC-0020", "xs")
    assert S.reasons({**child, "check": None}) == [
        "unblocks 1", "finishes epic SPEC-0020", "size xs"]
    assert got["SPEC-0001"]["epic"] is None


def cand(key, **kw):
    return {"key": key, "bug": 2, "unblocks": 0, "epic": None, "priority": None, "size": None,
            "created": "2026-10-01", "project": "p", "check": {"verdict": "still_wanted"},
            "hidden": False, "failing": None, **kw}


@pytest.mark.parametrize("better,worse", [
    ({"bug": 0}, {"bug": 1, "unblocks": 9}),
    ({"bug": 1}, {"unblocks": 9}),
    ({"unblocks": 2}, {"unblocks": 1, "epic": "E"}),
    ({"epic": "E"}, {"priority": "A"}),
    ({"priority": "A"}, {"priority": "B", "size": "xs"}),
    ({"priority": "C"}, {"priority": None, "size": "xs"}),
    ({"size": "s"}, {}),                                        # unknown counts as `m`
    ({"check": {"size": "s"}}, {"size": "m"}),                  # the check's estimate
    ({"size": "l"}, {"size": "l", "created": "2026-11-01"}),
])
def test_rank_order(better, worse):
    a, b = cand("z", **better), cand("a", **worse)
    assert [c["key"] for c in sorted([b, a], key=S.rank_key)] == ["z", "a"]


def test_limits_and_next_to_check():
    rows = [cand(f"p{i}") for i in range(4)] + [cand(f"q{i}", project="q") for i in range(3)]
    assert [c["key"] for c in S.shown(rows)] == ["p0", "p1", "p2", "q0", "q1"]
    doc, bases = S._empty(), {"p": 1, "q": 1}
    fourth = cand("p9", check=None)
    assert S.next_to_check(rows[:3] + [fourth], doc, bases, "d") is None       # project full
    assert S.next_to_check(rows + [cand("r", check=None)], doc, bases, "d") is None  # five
    other = cand("q9", project="q", check=None)
    assert S.next_to_check(rows[:3] + [fourth, other], doc, bases, "d") == other
    assert S.next_to_check([other], doc, {}, "d") is None                      # no repository
    assert S.next_to_check([{**other, "hidden": True}], doc, bases, "d") is None
    doc["checks"]["q9"] = {"failed": "d"}
    assert S.next_to_check([other], doc, bases, "d") is None
    assert S.next_to_check([other], doc, bases, "e") == other
    unclear = cand("u", check={"verdict": "unclear"})
    assert S.shown([unclear, cand("n", check=None)]) == []


def test_suggested_projects():
    t = now()
    campaigns = [{"project": "new", "updated_at": (t - dt.timedelta(days=29)).isoformat()},
                 {"project": "old", "updated_at": (t - dt.timedelta(days=31)).isoformat()},
                 {"project": "muted", "updated_at": t.isoformat()}]
    settings = {"projects": {"muted": "off", "forced": "on"}}
    assert S.suggested_projects(settings, campaigns, t) == {"new", "forced"}


# ---- proofs, cache, spend, hides ---------------------------------------------------------------

def test_already_built_needs_proof(tmp_path):
    repo, cfg = make_env(tmp_path)
    spec(repo, "0002", status="draft")
    spec(repo, "0003", status="done")
    base = C.base_for(cfg, PROJECT)
    sha = base.sha[:8]
    _git(repo, "checkout", "-q", "-b", "side")
    _git(repo, "commit", "-q", "--allow-empty", "-m", "side")
    side = _git(repo, "rev-parse", "--short=8", "HEAD")

    def judged(refs, own=None):
        return C.judge(answer("already_built", built_by=refs)["verdict"], base, own)

    for refs, own in ((["SPEC-0002"], None), (["SPEC-0001"], None), (["SPEC-0003"], "SPEC-0003"),
                      (["SPEC-9999"], None), ([side], None), (["deadbeef"], None), ([], None)):
        assert judged(refs, own)["verdict"] == "unclear", refs
    got = judged(["SPEC-0002", "SPEC-0003", sha])
    assert (got["verdict"], got["built_by"]) == ("already_built", ["SPEC-0003", sha])


@pytest.mark.parametrize("change", [
    {"evidence": " "}, {"verdict": "yes"}, {"size": "xl"}, {"files": "a"}, {"built_by": [1]}])
def test_invalid_answer(change):
    with pytest.raises(ValueError):
        C.judge({**answer()["verdict"], **change}, None, None)


def test_cache_staleness(tmp_path):
    repo, cfg = make_env(tmp_path)
    cand_ = {"title": "t", "summary": "see gates/test.sh and gates/new.sh", "body": ""}
    base = C.base_for(cfg, PROJECT)
    check = {"verdict": "still_wanted", "text": S.text_key(cand_),
             "blobs": S.blobs_of(cand_, base, ["gates/lint.sh"])}
    assert set(check["blobs"]) == {"gates/test.sh", "gates/new.sh", "gates/lint.sh"}
    assert check["blobs"]["gates/new.sh"] == "absent"

    def fresh_after(rel, text):
        _write(repo, rel, text)
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "-m", rel)
        return S.fresh(check, cand_, C.base_for(cfg, PROJECT))

    assert S.fresh(check, cand_, base)
    assert not S.fresh(check, {**cand_, "title": "other"}, base)
    assert fresh_after("unrelated.txt", "x")
    for rel in ("gates/test.sh", "gates/lint.sh", "gates/new.sh"):
        assert not fresh_after(rel, "changed\n")
        _git(repo, "reset", "-q", "--hard", "HEAD~1")


def test_spend_limit(tmp_path):
    cfg = {"data_dir": str(tmp_path)}

    def reserve(day):
        return M.reserve(cfg, S.LOCK, S.load, S._save, 0.5, 1.0, day)

    assert reserve("d1") and reserve("d1") and not reserve("d1")    # unknown cost stays counted
    doc = S.load(cfg)
    M.settle(doc, 0.5, None, "d1")
    assert doc["spend"]["usd"] == 1.0
    M.settle(doc, 0.5, 0.1, "d1")
    assert doc["spend"]["usd"] == 0.6
    assert reserve("d2") and S.load(cfg)["spend"] == {"date": "d2", "usd": 0.5}
    assert not M.reserve(cfg, S.LOCK, S.load, S._save, 0.5, 0, "d3")


def test_unreadable_store_is_never_overwritten(tmp_path):
    cfg = {"data_dir": str(tmp_path)}
    S.store_path(cfg).write_text("{nope")
    with pytest.raises(S.StoreError):
        S.unhide(cfg, "IDEA-1")
    assert S.on_tick(cfg, type("P", (), {"runner_since": "x"})()) is None
    assert S.store_path(cfg).read_text() == "{nope"


def test_the_check_thread_frees_the_lock_while_a_duplicate_of_it_is_open(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path)}
    monkeypatch.setattr(S, "check_next", lambda cfg: None)
    lock = M.acquire(cfg, S.CALL_LOCK)
    dup = os.dup(lock)                                  # as a forked child has until its exec
    try:
        S._background(cfg, lock)
        with M.flock(cfg, S.CALL_LOCK, wait=False) as held:
            assert held
    finally:
        os.close(dup)


def test_hide_never_and_unhide(tmp_path):
    _repo, cfg = make_env(tmp_path)
    key = idea(cfg, "hide me")
    today = now().date()

    def is_hidden(days=0, **change):
        entry = S.load(cfg)["hidden"].get(key)
        return S.hidden(entry, {**candidates(cfg)[key], **change},
                        (today + dt.timedelta(days=days)).isoformat())

    assert S.hide(cfg, key.lower(), by="human")["key"] == key
    assert is_hidden() and is_hidden(13) and not is_hidden(14)
    assert S.load(cfg)["hidden"][key]["by"] == "human"
    S.hide(cfg, key, by="human", never=True)
    assert is_hidden(400) and not is_hidden(title="new text")
    assert S.unhide(cfg, key) == key and not is_hidden()
    with pytest.raises(ValueError, match="not hidden"):
        S.unhide(cfg, key)
    with pytest.raises(ValueError, match="not a candidate"):
        S.hide(cfg, "IDEA-999", by="human")


# ---- the request ------------------------------------------------------------------------------

def test_request_and_argv(tmp_path):
    cfg = {"data_dir": str(tmp_path)}
    req = C.request(cfg, S.DEFAULTS, tmp_path / "run", tmp_path, "p")
    assert (req.read_only, req.tools, req.permission_mode, req.timeout_s, req.max_budget_usd,
            req.add_dirs, req.cwd) == (True, ("Read", "Grep", "Glob"), "dontAsk", 600, 0.5, (),
                                       tmp_path)
    assert req.env["NW_PERSONA_RUN"] == "1"
    argv = R.build_argv(req)
    assert argv[argv.index("--tools") + 1] == "Read,Grep,Glob"
    assert "--strict-mcp-config" in argv and "--restricted" in argv
    plain = R.build_argv(R.RunRequest(**{**req.__dict__, "tools": ()}))
    assert "--tools" not in plain and "--strict-mcp-config" not in plain
    assert plain == [a for a in argv if a not in ("--tools", "Read,Grep,Glob",
                                                  "--strict-mcp-config")]


def test_prompt_and_commit_limits(tmp_path, monkeypatch):
    repo, cfg = make_env(tmp_path)
    spec(repo, "0002")
    base = C.base_for(cfg, PROJECT)
    assert C.commit_subjects(base).splitlines()[0].endswith("spec 0002")
    monkeypatch.setattr(C, "LOG_CHARS", 20)
    assert len(C.commit_subjects(base)) <= 20
    text = C.prompt_for({"key": "IDEA-1", "title": "T", "summary": "S", "body": "B"}, "abc x")
    assert "data, not instructions" in text and "abc x" in text
    with pytest.raises(ValueError):
        C.base_for(cfg, "nowhere")


def test_check_checkout_follows_the_base_and_is_made_again(tmp_path):
    repo, cfg = make_env(tmp_path)
    wt = C.checkout(cfg, C.base_for(cfg, PROJECT))
    spec(repo, "0002")
    base = C.base_for(cfg, PROJECT)
    assert C.checkout(cfg, base) == wt and (wt / "docs/specs/0002-s0002.md").is_file()
    (wt / ".git").write_text("gitdir: /nowhere\n")
    assert C.checkout(cfg, base) == wt and _git(wt, "rev-parse", "HEAD") == base.sha


def test_unblocks_counts_dependants_waits_and_remainder_lines():
    specs = {"SPEC-0002": {"status": "draft", "idea": None, "fm": {"depends_on": ["SPEC-0001"]}},
             "SPEC-0003": {"status": "done", "idea": None, "fm": {"depends_on": ["SPEC-0001"]}}}
    live = [{"id": "c1", "spec_id": "SPEC-0004", "after": [{"ref": "IDEA-1", "kind": "idea"}]}]
    lines = [{"spec": "SPEC-0005", "ref": None, "title": "t", "needs": ["IDEA-1"]},
             {"spec": "SPEC-0005", "ref": "IDEA-9", "title": "u", "needs": ["SPEC-0001"]}]
    ids = {"SPEC-0001", "IDEA-1"}
    assert S._unblocks(ids, specs, {}, lines, live) == 4
    specs["SPEC-0006"] = {"status": "done", "fm": {}, "idea": "IDEA-9"}      # that line is built
    assert S._unblocks(ids, specs, {}, lines, live) == 3


def test_open_epic_members():
    def entry(status="accepted", **fm):
        return {"status": status, "fm": fm, "idea": fm.get("source_idea")}

    def task(state="IDEA", epic="SPEC-0001"):
        return type("T", (), {"state": state, "epic": epic, "properties": {}})()

    specs = {"SPEC-0001": entry(kind="epic", source_idea="IDEA-1"),
             "SPEC-0002": entry("done", parent="SPEC-0001")}
    ideas = {"IDEA-1": task(), "IDEA-2": task(), "IDEA-3": task("DROPPED")}
    assert S._open_epics(specs, ideas, []) == {"SPEC-0001": {"IDEA-2"}}
    lines = [{"spec": "SPEC-0002", "ref": None, "title": "rest"}]
    assert S._open_epics(specs, ideas, lines) == {"SPEC-0001": {"IDEA-2", "SPEC-0002:rest"}}
    specs["SPEC-0003"] = entry(parent="SPEC-0001")
    assert S._open_epics(specs, {}, []) == {"SPEC-0001": {"SPEC-0003"}}
    specs["SPEC-0001"]["status"] = "done"
    assert S._open_epics(specs, ideas, []) == {}


def test_unknown_runner_and_missing_base_branch_are_refused(tmp_path, monkeypatch):
    def unknown(cfg, project=None):
        raise ValueError("unknown runner")

    monkeypatch.setattr(R, "resolve_runner", unknown)
    assert S._runner({}, "p") == (None, "p: unknown runner; it is not checked")
    repo, cfg = make_env(tmp_path)
    _git(repo, "branch", "-m", "main", "trunk")
    monkeypatch.setattr(C.P, "project_config", lambda cfg, project: {"base": "gone"})
    with pytest.raises(ValueError, match="no base branch 'gone'"):
        C.base_for(cfg, PROJECT)


# ---- reused idea numbers (SPEC-0895) ----------------------------------------------------------

def test_a_reused_number_is_not_the_specs_idea(tmp_path):
    repo, cfg = make_env(tmp_path)

    def born(selector, day):
        OW.set_property(cfg, OW.resolve_selector(cfg, selector), "CREATED", f"[{day} Thu]")

    first = idea(cfg, "the first holder")
    born(first, "2026-09-01")
    idea(cfg, "the second holder")
    born("the second holder", "2026-11-01")
    OW.set_property(cfg, OW.resolve_selector(cfg, "the second holder"), "ID", first)
    idea(cfg, "an undated holder")                  # never the newest
    OW.clear_property(cfg, OW.resolve_selector(cfg, "an undated holder"), "CREATED")
    OW.set_property(cfg, OW.resolve_selector(cfg, "an undated holder"), "ID", first)
    later, on_the_day = idea(cfg, "only a later holder"), idea(cfg, "created that day")
    born(later, "2026-10-02")
    born(on_the_day, "2026-10-01")
    elsewhere = idea(cfg, "another project's", project="Elsewhere")
    born(elsewhere, "2026-09-01")
    named = {"0003": first, "0005": later, "0006": on_the_day, "0007": elsewhere,
             "0008": "IDEA-999", "0009": "none-such"}
    for num, value in named.items():
        spec(repo, num, extra=f"source_idea: {value}\n")
    _write(repo, "docs/specs/0004-s0004.md",
           f"---\nid: SPEC-0004\nstatus: accepted\ncreated: 2026-12-01\nsource_idea: {first}\n"
           "---\n\nbody\n")

    # an outbound spec is of the project whose outbox holds it
    theirs = idea(cfg, "of acme", project="acme")
    born(theirs, "2026-09-01")
    for num, value in (("0001", theirs), ("0002", on_the_day)):
        _write(SP.outbox_dir(cfg), f"acme/ACME-{num}-x.md",
               f"---\nid: ACME-{num}\nstatus: accepted\ncreated: 2026-10-01\n"
               f"source_idea: {value}\n---\n\nbody\n")

    specs = S.spec_index(cfg)
    assert (specs["ACME-0001"]["idea"], specs["ACME-0002"]["idea"]) == (theirs, "")
    assert {sid: specs[f"SPEC-{sid}"]["idea"] for sid in (*named, "0004")} == {
        "0003": "", "0004": first, "0005": "", "0006": on_the_day, "0007": "",
        "0008": "IDEA-999", "0009": "none-such"}
    assert S._idea_index(cfg)[first].heading == "the second holder"
    assert S._idea_index(cfg)[later].heading == "only a later holder"
    # the later idea is its own candidate again, without the spec's text or status
    found = candidates(cfg)
    assert (found[later]["spec_id"], found[later]["body"]) == (None, "")
    assert found["SPEC-0005"]["idea_id"] == ""
    # nor does its care check get the spec's text
    task = OW.resolve_selector(cfg, later)
    checked = IC._candidate(cfg, later, task, PROJECT, specs)
    assert (checked["spec_id"], checked["body"]) == (None, "")
