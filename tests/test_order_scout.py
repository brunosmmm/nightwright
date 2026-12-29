"""SPEC-0757: the order scout's settings, what it asks and keeps, what it spends, and the argv of
its call."""
import fcntl
import json
import os
import threading

import pytest

from nightwright.agentic import metered as M
from nightwright.agentic import ordering as O
from nightwright.agentic import ordering_scout as SC
from nightwright.agentic import queue as Q
from nightwright.agentic import runner as R

pytestmark = pytest.mark.fast


@pytest.fixture(autouse=True)
def _no_runner_env(monkeypatch):
    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    monkeypatch.delenv("NW_AGENTIC_FAKE_SCRIPT", raising=False)


def campaign(n, *, after=(), state="QUEUED", project="P", body=None):
    cid = f"c{n:03d}"
    return {"id": cid, "project": project, "state": state, "order": [2, "", n],
            "spec_id": f"SPEC-{n:04d}", "idea": {}, "aliases": [],
            "after": [{"ref": f"SPEC-{m:04d}"} for m in after], "depends_on": [],
            "title": f"title {n}", "summary": f"summary {n}",
            "body": body if body is not None else f"body {n}"}


def facts(*entries, modes=None, files=("src/a.py", "docs/LEDGER.md")):
    return {"campaigns": {e["id"]: e for e in entries}, "modes": modes or {"P": "suggest"},
            "generated": {"P": ["gen/"]}, "repo_files": {"P": set(files)}}


def answer(files=(), pairs=()):
    return {"campaigns": [{"id": c, "files": f} for c, f in files],
            "pairs": [{"waits": a, "on": b, "needs": n} for a, b, n in pairs]}


def store_all(cache, f):
    """The cache with every wanted entry of `f` answered."""
    keys = {c: SC.text_key(e) for c, e in f["campaigns"].items()}
    wanted = O.wanted(f)
    cache["files"].update({keys[c]: [] for c in wanted["campaigns"]})
    cache["needs"].update({SC.pair_key(keys[a], keys[b]): "no" for a, b in wanted["pairs"]})
    return cache


# ---- settings ---------------------------------------------------------------------------------

def test_settings_defaults_and_invalid_values():
    assert SC.settings_for({}) == (
        {"model": "haiku", "daily_usd": 1.0, "call_usd": 0.25, "auto": True}, [])
    cfg = {"agentic": {"ordering": {"scout": {"daily_usd": 0, "auto": True}}}}
    assert SC.settings_for(cfg)[0]["daily_usd"] == 0 and SC.settings_for(cfg)[0]["auto"] is True
    for key, bad in (("model", ""), ("daily_usd", -1), ("daily_usd", True), ("call_usd", 0),
                     ("call_usd", float("nan")), ("auto", "yes")):
        settings, (problem,) = SC.settings_for({"agentic": {"ordering": {"scout": {key: bad}}}})
        assert settings is None and f"agentic.ordering.scout.{key}" in problem
    assert SC.settings_for({"agentic": {"ordering": {"scout": "off"}}})[0] is None


def test_another_runner_turns_it_off(monkeypatch):
    cfg = {"agentic": {"project_runners": {"P": "cursor"}}}
    kinds, (problem,) = SC._runners(cfg, ["P"])
    assert kinds == {} and "only with the runner claude" in problem


# ---- what is asked ----------------------------------------------------------------------------

def test_wanted_is_live_campaigns_and_waiting_pairs_of_suggest_projects():
    f = facts(campaign(1), campaign(2, after=[1]), campaign(3, after=[2]), campaign(4),
              campaign(5, state="MERGED"), campaign(6, after=[1], project="Off"),
              modes={"P": "suggest", "Off": "off"})
    assert O.wanted(f) == {"campaigns": ["c001", "c002", "c003", "c004"],
                           "pairs": [("c002", "c001"), ("c003", "c001"), ("c003", "c002")]}


def test_wanted_asks_the_split_parts_an_idea_wait_includes():
    waiting = {**campaign(2), "after": [{"ref": "IDEA-1", "kind": "idea"}],
               "waits": {"IDEA-1": ["SPEC-0003"]}}                    # SPEC-0759: a part
    f = facts(campaign(1), waiting, campaign(3))
    assert O.wanted(f)["pairs"] == [("c002", "c003")]
    assert SC.settings_for({"agentic": {"ordering": {"scout": {"auto": False}}}})[0]["auto"] is False


def test_a_changed_text_asks_only_what_depends_on_it_and_the_file_list_nothing():
    f = facts(campaign(1), campaign(2, after=[1]), campaign(3))
    cache = store_all(SC._empty(), f)
    assert SC.missing(f, cache) == {}
    f["repo_files"]["P"] = {"src/other.py"}
    assert SC.missing(f, cache) == {}
    for key in ("title", "summary", "body"):
        g = facts(campaign(1), {**campaign(2, after=[1]), key: "changed"}, campaign(3))
        assert SC.missing(g, cache) == {"P": (["c002"], [("c002", "c001")])}
    reverse = facts(campaign(1, after=[2]), campaign(2), campaign(3))
    assert SC.missing(reverse, cache) == {"P": ([], [("c001", "c002")])}


def test_batch_counts_pair_members_against_the_text_cap():
    f = facts(*[campaign(n, after=[n - 1] if n else []) for n in range(30)])
    todo = SC.missing(f, SC._empty())["P"]
    texts, estimate, pairs = SC.batch(*todo)
    assert len(texts) == SC.MAX_TEXTS == len(estimate)
    assert pairs and len(pairs) <= SC.MAX_PAIRS
    assert all(set(p) <= set(texts) for p in pairs)
    # files answered: the pairs alone still stay inside the text cap
    texts, estimate, pairs = SC.batch([], todo[1])
    assert estimate == [] and len(texts) <= SC.MAX_TEXTS and len(pairs) == SC.MAX_PAIRS


def test_prompt_is_bounded_and_leaves_out_specs_ledger_and_generated():
    long = "x" * 100_000
    entries = [{**campaign(n, after=range(n), body=f"{n}{long}"), "title": long, "summary": long}
               for n in range(20)]
    files = [f"src/{'d' * 60}/{n:05d}.py" for n in range(5000)]
    f = facts(*entries, files=files + ["docs/specs/a.md", "docs/LEDGER.md", "gen/x.py"])
    work = SC.prepare(f, "P", *SC.missing(f, SC._empty())["P"])
    prompt = work["prompt"]
    assert len(work["keys"]) == SC.MAX_TEXTS and len(prompt) <= SC.PROMPT_CHARS
    listed = [line for line in prompt.splitlines() if line.startswith("src/")]
    assert len("\n".join(listed)) <= SC.PATH_CHARS
    assert "docs/specs/a.md" not in prompt and "gen/x.py" not in prompt
    assert "x" * (SC.BODY_CHARS + 1) not in prompt
    short = facts(campaign(1), files=[f"f/{n}" for n in range(SC.MAX_PATHS + 5)])
    short_prompt = SC.prepare(short, "P", ["c001"], [])["prompt"]
    assert sum(line.startswith("f/") for line in short_prompt.splitlines()) == SC.MAX_PATHS


def test_answer_keeps_only_requested_ids_and_files_with_a_directory_on_the_base():
    f = facts(campaign(1), campaign(2, after=[1]), files=["src/a.py"])
    work = SC.prepare(f, "P", ["c001"], [("c002", "c001")])
    k1, k2 = work["keys"]["c001"], work["keys"]["c002"]
    files, needs = SC.filtered(answer(
        files=[("c001", ["./src/a.py", "src/new.py", "top.py", "gone/x.py", "/etc/x", "../x",
                         "src", "src/a.py"]), ("c002", ["src/a.py"]), ("c009", [])],
        pairs=[("c002", "c001", "no"), ("c001", "c002", "yes")]), work)
    assert files == {k1: ["src/a.py", "src/new.py", "top.py"]}
    assert needs == {SC.pair_key(k2, k1): "no"}
    many = SC.filtered(answer(files=[("c001", [f"src/{n}.py" for n in range(80)])]), work)[0]
    assert len(many[k1]) == SC.MAX_FILES


# ---- the call ---------------------------------------------------------------------------------

def test_request_turns_every_tool_off_in_an_empty_directory(tmp_path):
    req = SC.request({"data_dir": str(tmp_path)}, dict(SC.DEFAULTS), tmp_path / "run", "p")
    argv = R.build_argv(req)
    at = argv.index("--tools")
    assert argv[at:at + 3] == ["--tools", "", "--strict-mcp-config"]
    assert "--allowedTools" not in argv and "--add-dir" not in argv
    assert argv[argv.index("--max-budget-usd") + 1] == "0.25"
    assert argv[argv.index("--permission-mode") + 1] == "dontAsk"
    assert req.cwd == tmp_path / "run" / "cwd" and list(req.cwd.iterdir()) == []
    assert (req.add_dirs, req.timeout_s, req.read_only) == ((), 300, True)


def test_an_argv_without_no_tools_is_unchanged(tmp_path):
    req = R.RunRequest(persona="x", prompt="p", system_append="", cwd=tmp_path, model="m",
                       effort=None, max_budget_usd=1.0, timeout_s=1, permission_mode="dontAsk",
                       read_only=True, allowed_tools=(), add_dirs=(), json_schema={}, env={},
                       run_dir=tmp_path)
    argv = R.build_argv(req)
    assert "--tools" not in argv and "--strict-mcp-config" not in argv
    assert argv[-1] == "--restricted"


def scripted(tmp_path, *entries):
    path = tmp_path / "script.json"
    path.write_text(json.dumps([{"persona": SC.PERSONA, **e} for e in entries]))
    return {"data_dir": str(tmp_path / "data"),
            "agentic": {"runner": "fake", "fake_script": str(path)}}


def test_the_shared_fixtures_start_no_background_scout(tmp_path, monkeypatch):
    called = []
    monkeypatch.setattr(SC, "call", lambda *a, **kw: called.append(a))
    f, cfg = facts(campaign(1)), scripted(tmp_path)
    assert SC.settings_for(cfg)[0]["auto"] is True and SC.missing(f, SC._empty())
    before = set(threading.enumerate())
    assert SC.start(cfg, f) is None                     # SPEC-0824: conftest.py replaced it
    assert not [t for t in set(threading.enumerate()) - before if t.name == "nw-order-scout"]
    assert called == []


def test_spend_stops_at_the_daily_limit_and_starts_again_the_next_day(tmp_path):
    f = facts(campaign(1))
    ok = {"verdict": answer(files=[("c001", ["src/a.py"])]), "cost_usd": 0.05}
    cfg = scripted(tmp_path, {**ok, "cost_usd": None}, ok, ok)
    settings = {**SC.DEFAULTS, "daily_usd": 0.5}
    work = SC.prepare(f, "P", ["c001"], [])

    def call(day):
        return SC.call(cfg, settings, "fake", work, today=day)["status"]

    assert call("2026-12-27") == "ok"                    # cost unknown: counts as call_usd
    assert SC.load(cfg)["spend"] == {"date": "2026-12-27", "usd": 0.25}
    assert call("2026-12-27") == "ok"                    # 0.25 + 0.25 reaches the limit exactly
    assert SC.load(cfg)["spend"]["usd"] == pytest.approx(0.30)
    assert call("2026-12-27") == "limit"                 # 0.30 + 0.25 would pass it
    assert call("2026-12-28") == "ok"
    assert SC.load(cfg)["spend"] == {"date": "2026-12-28", "usd": 0.05}
    assert SC.call(cfg, {**settings, "daily_usd": 0}, "fake", work)["status"] == "limit"
    journal = Q.runner_journal_path(cfg).read_text().splitlines()
    assert [json.loads(line)["kind"] for line in journal] == ["ordering_scout"] * 3


@pytest.mark.parametrize("entry", [{"exit_code": 1}, {"timed_out": True}, {"malformed": True}])
def test_a_failed_call_stores_nothing(tmp_path, entry):
    f = facts(campaign(1))
    cfg = scripted(tmp_path, {"verdict": answer(files=[("c001", ["src/a.py"])]),
                              "cost_usd": 0.01, **entry})
    done = SC.call(cfg, dict(SC.DEFAULTS), "fake", SC.prepare(f, "P", ["c001"], []))
    assert done["status"] == "failed" and done["error"]
    assert SC.answers(cfg) == [{}, {}]
    assert SC.load(cfg)["spend"]["usd"] == 0.01


def test_storing_drops_entries_of_texts_no_live_campaign_has(tmp_path):
    f = facts(campaign(1), campaign(2, state="MERGED"))
    cfg = scripted(tmp_path, {"verdict": answer(files=[("c001", [])])})
    gone = SC.text_key(f["campaigns"]["c002"])
    SC._save(cfg, {**SC._empty(), "files": {gone: []}, "needs": {f"{gone}:{gone}": "no"}})
    SC.call(cfg, dict(SC.DEFAULTS), "fake", SC.prepare(f, "P", ["c001"], []))
    assert SC.answers(cfg) == [{SC.text_key(f["campaigns"]["c001"]): []}, {}]


@pytest.mark.parametrize("first", [{"exit_code": 1}, {"verdict": answer()}])
def test_run_makes_no_call_for_another_project_after_a_failed_or_empty_one(tmp_path, first):
    f = facts(campaign(1), campaign(2, project="Q"), modes={"P": "suggest", "Q": "suggest"})
    f["repo_files"]["Q"] = {"src/a.py"}
    ok = {"verdict": answer(files=[("c002", ["src/a.py"])])}
    out = SC.run(scripted(tmp_path, {**ok, **first}, ok), lambda: f)
    assert [c["project"] for c in out["calls"]] == ["P"] and out["stopped"]
    assert out["missing"] == {"files": 2, "needs": 0}


def test_an_unreadable_cache_is_named_and_not_overwritten(tmp_path):
    cfg = {"data_dir": str(tmp_path)}
    SC.cache_path(cfg).write_text("{")
    counts, (problem,) = SC.view(cfg, facts(campaign(1)))
    assert counts is None and problem.startswith(SC.UNREADABLE)
    with pytest.raises(SC.CacheError):
        SC.call(cfg, dict(SC.DEFAULTS), "fake", SC.prepare(facts(campaign(1)), "P", ["c001"], []))
    assert SC.cache_path(cfg).read_text() == "{"


# ---- the call lock ----------------------------------------------------------------------------

@pytest.mark.parametrize("how", ["release", "flock"])
def test_a_released_lock_is_free_while_a_duplicate_of_its_descriptor_is_open(
        tmp_path, monkeypatch, how):
    cfg, dups, acquire = {"data_dir": str(tmp_path)}, [], M.acquire

    def duplicating(*a, **kw):                          # as a child has one from fork to exec
        fd = acquire(*a, **kw)
        dups.append(os.dup(fd))
        return fd

    monkeypatch.setattr(M, "acquire", duplicating)
    try:
        if how == "release":
            M.release(M.acquire(cfg, "x.lock"))
        else:
            with M.flock(cfg, "x.lock"):
                pass
        again = acquire(cfg, "x.lock", wait=False)
        assert again is not None
        M.release(again)
    finally:
        for fd in dups:
            os.close(fd)


def test_release_closes_the_descriptor_when_the_unlock_fails(tmp_path, monkeypatch):
    fd = M.acquire({"data_dir": str(tmp_path)}, "x.lock")

    def broken(*a):
        raise OSError("no unlock")

    monkeypatch.setattr(fcntl, "flock", broken)
    with pytest.raises(OSError, match="no unlock"):
        M.release(fd)
    with pytest.raises(OSError):
        os.fstat(fd)
