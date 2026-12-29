"""SPEC-0886: the past conflicts ordering weighs a shared file by, and the cheap rule."""
import json
import time
from datetime import datetime, timezone

import pytest

from nightwright.agentic import gitops as git
from nightwright.agentic import ordering as O
from nightwright.agentic import ordering_facts as F
from nightwright.agentic import ordering_history as H
from nightwright.agentic import store as S

from test_agentic_e2e import _git, _write, make_cfg, make_repo, script
from test_order_auto import world  # noqa: F401
from test_order_drop_wait import camp, facts

pytestmark = pytest.mark.fast

NOW = time.time()
HOUR = 3600


def iso(ago_h):
    return datetime.fromtimestamp(NOW - ago_h * HOUR, timezone.utc).isoformat()


def ev(ago_h, type_, **kw):
    return {"ts": iso(ago_h), "type": type_, **kw}


def move(ago_h, to, reason="x", from_="QUEUED"):
    return ev(ago_h, "transition", to=to, reason=reason, **{"from": from_})


def ledger(cfg, cid, events):
    S.campaign_dir(cfg, cid).mkdir(parents=True, exist_ok=True)
    (S.campaign_dir(cfg, cid) / "ledger.jsonl").write_text(
        "".join(json.dumps(e) + "\n" for e in events))


def commit(repo, cid, *paths):
    for path in paths:
        _write(repo, path, f"{cid}\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", f"nw({cid}): work")


def test_conflicts_and_repairs_are_read_from_a_ledger():
    got = H.read_events([
        move(50, "IMPLEMENTING"),
        ev(40, "rebase_resolved", conflicts=["a"]),
        ev(39, "finding", gate="rebase", title="rebase conflict; resolver dispatched",
           files=["b"]),
        ev(38, "finding", gate="rebase", title="generated files regenerated during rebase",
           files=["gen"]),
        ev(37, "run.end", persona="conflict_resolver", duration_s=120),
        ev(36, "run.end", persona="implementer", duration_s=999),
        move(30, "PARKED", "rebase_conflict"),
        ev(30, "park", reason="rebase_conflict", conflicts=["c"], detail="d"),
        move(28, "CLOSING", from_="PARKED"),
        ev(27, "park", reason="rebase_conflict",
           detail="rebase onto main (abc) conflicts: d, e (resolver: 2 attempts, last: no)"),
        move(20, "IMPLEMENTING"), move(10, "MERGED")])
    assert [files for _ts, files in got["conflicts"]] == [["a"], ["b"], ["c"], ["d", "e"]]
    assert [round(s) for _ts, s in got["repairs"]] == [120, 2 * HOUR]
    assert round((got["merged"] - got["start"]) / HOUR) == 40


def row(start_h, merged_h, *files, conflicts=(), repairs=(), project="P"):
    at = lambda h: NOW - h * HOUR
    return {"project": project, "start": at(start_h), "merged": at(merged_h),
            "files": list(files), "conflicts": [[at(h), list(f)] for h, f in conflicts],
            "repairs": [[at(h), s] for h, s in repairs]}


def test_samples_conflicts_and_repair_time():
    rows = {
        "A": row(30, 20, "f", "docs/LEDGER.md", "gen/x"),
        "B": row(25, 10, "f", "docs/LEDGER.md", "gen/x", conflicts=[(15, ["f"])],
                 repairs=[(22, 5), (14, 100), (12, 200)]),
        "C": row(21, 5, "f", "two", "docs/specs/s.md"),       # with A and B
        "D": row(4, 3, "f"),                                  # in flight with nobody
    }
    got = H.summarize(rows, "P", ["gen/"], now=NOW)
    # (A, B), (A, C), (B, C)
    assert got["files"] == {"f": {"samples": 3, "conflicts": 1, "repair_s": 300}}
    assert got["typical_s"] == 12.5 * HOUR


@pytest.mark.parametrize("conflict", [(22, ["f"]), (15, ["g"])])
def test_a_conflict_before_the_merge_or_on_another_file_does_not_count(conflict):
    rows = {"A": row(30, 20, "f"), "B": row(25, 10, "f", conflicts=[conflict])}
    assert H.summarize(rows, "P", now=NOW)["files"] == {
        "f": {"samples": 1, "conflicts": 0, "repair_s": 0}}


def test_repair_time_is_the_median_of_the_conflicted_samples():
    rows = {"A": row(30, 20, "f")}
    for name, merged, seconds in (("B", 10, 100), ("C", 9, 200), ("D", 8, 900)):
        rows[name] = row(25, merged, "f", conflicts=[(15, ["f"])], repairs=[(14, seconds)])
    assert H.summarize(rows, "P", now=NOW)["files"]["f"] == {
        "samples": 6, "conflicts": 3, "repair_s": 200}


def test_two_shared_files_and_other_projects_are_no_sample():
    rows = {"A": row(30, 20, "f", "g"), "B": row(25, 10, "f", "g"),
            "C": row(25, 9, "f", project="Q")}
    assert H.summarize(rows, "P", now=NOW)["files"] == {}


def test_the_window_is_sixty_days():
    rows = {"A": row(61 * 24 + 20, 61 * 24, "f"), "B": row(61 * 24 + 10, 1, "f")}
    got = H.summarize(rows, "P", now=NOW)
    assert got["files"] == {} and got["typical_s"] == (61 * 24 + 9) * HOUR


@pytest.fixture
def past(tmp_path):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    commit(repo, "A", "src/f.py")
    commit(repo, "B", "src/f.py", "src/g.py")
    states = {}
    for cid, merged in (("A", 20), ("B", 10)):
        ledger(cfg, cid, [move(30 if cid == "A" else 25, "IMPLEMENTING"), move(merged, "MERGED")])
        states[cid] = {"state": "MERGED", "project": "P", "repo": {"root": str(repo)}}
    return cfg, repo, states


def test_the_history_reads_commits_once_and_rebuilds_a_damaged_cache(past, monkeypatch):
    cfg, _repo, states = past
    rows = H.update(cfg, states, {"P": "main"}, now=NOW)
    assert rows["B"]["files"] == ["src/f.py", "src/g.py"]
    assert H.summarize(rows, "P", now=NOW)["files"]["src/f.py"]["samples"] == 1
    monkeypatch.setattr(git, "git", lambda *a, **k: pytest.fail("read again"))
    assert H.update(cfg, states, {"P": "main"}, now=NOW) == rows
    monkeypatch.undo()
    H.cache_path(cfg).write_text("{broken")
    assert H.load(cfg) == {}
    assert H.update(cfg, states, {"P": "main"}, now=NOW) == rows
    assert H.load(cfg) == rows


def test_a_fresh_merge_without_commits_is_read_again(past):
    cfg, repo, states = past
    ledger(cfg, "C", [move(3, "IMPLEMENTING"), move(1, "MERGED")])
    states["C"] = dict(states["A"])
    assert "C" not in H.update(cfg, states, {"P": "main"}, now=NOW)
    commit(repo, "C", "src/h.py")
    assert H.update(cfg, states, {"P": "main"}, now=NOW)["C"]["files"] == ["src/h.py"]


def test_an_unreadable_campaign_leaves_the_others_read(past):
    cfg, repo, states = past
    broken = repo.parent / "broken"
    broken.mkdir()
    (broken / ".git").write_text("gitdir: /nonexistent\n")
    for cid in ("BADREPO", "BADBASE", "BADLEDGER"):
        ledger(cfg, cid, [move(30, "IMPLEMENTING"), move(2 * 24, "MERGED")])
        states[cid] = dict(states["A"])
    states["BADREPO"]["repo"] = {"root": str(broken)}
    empty = repo.parent / "empty"
    _git(repo.parent, "init", "-q", "-b", "other", str(empty))
    states["BADBASE"]["repo"] = {"root": str(empty)}
    ledger(cfg, "BADLEDGER", [{"type": "transition", "to": "MERGED"}])      # no `ts`
    problems = []
    rows = H.update(cfg, states, {"P": "main"}, now=NOW, problems=problems)
    assert sorted(rows) == sorted(H.load(cfg)) == ["A", "B"]
    assert H.summarize(rows, "P", now=NOW)["files"]["src/f.py"]["samples"] == 1
    assert len(problems) == 3 and all("past conflicts unread for BAD" in p for p in problems)


def test_a_project_base_the_repo_lacks_falls_back_to_the_campaigns(past):
    cfg, _repo, states = past
    states["A"]["repo"]["base"] = states["B"]["repo"]["base"] = "main"
    problems = []
    rows = H.update(cfg, states, {"P": "develop"}, now=NOW, problems=problems)
    assert rows["A"]["files"] == ["src/f.py"] and problems == []


def test_git_config_cannot_break_the_commit_search(past):
    cfg, repo, states = past
    _git(repo, "config", "grep.patternType", "perl")
    assert H.update(cfg, states, {"P": "main"}, now=NOW)["A"]["files"] == ["src/f.py"]


def test_a_cache_that_cannot_be_written_is_a_problem(past, monkeypatch):
    cfg, _repo, states = past

    def refuse(*a):
        raise PermissionError("no")

    monkeypatch.setattr(S, "_atomic_write", refuse)
    problems = []
    assert sorted(H.update(cfg, states, {"P": "main"}, now=NOW, problems=problems)) == ["A", "B"]
    assert problems == ["past conflicts not cached: no"]


@pytest.mark.parametrize("detail,files", [
    ("conflicts:  (resolver: 1 attempts)", []), ("conflicts: ", []), ("no list", []),
    ("x (step parked: rebase onto m (a) conflicts: a, b)", ["a", "b"]),
])
def test_the_files_of_an_older_park_event(detail, files):
    got = H.read_events([ev(1, "park", reason="rebase_conflict", detail=detail)])
    assert [paths for _ts, paths in got["conflicts"]] == [files]


def test_a_failing_git_log_is_a_problem_and_ordering_still_computes(world, monkeypatch):
    st = next(s for s in S.list_campaigns(world.cfg) if s["state"] == "QUEUED")
    S.write_state(world.cfg, st["id"], {**st, "state": "MERGED"})
    ledger(world.cfg, st["id"], [move(3, "IMPLEMENTING"), move(1, "MERGED")])
    real = H._commit_files
    monkeypatch.setattr(H, "_commit_files", lambda root, base: real(root, "no-such-branch"))
    got = F.collect(world.cfg)
    assert list(got["history"].values()) == [{"files": {}, "typical_s": None}]
    assert any(f"past conflicts unread for {st['id']}" in p for p in got["problems"])
    assert O.compute(got)["notices"] is not None


def weigh(samples=14, conflicts=1, repair_s=600, typical_s=3600, free=4, **kw):
    y, x = camp(1, files=["r"]), camp(2, files=["r"])
    history = {"P": {"files": {"r": {"samples": samples, "conflicts": conflicts,
                                     "repair_s": repair_s}}, "typical_s": typical_s}}
    return O.compute(facts(y, x, history=history, free_slots=free, **kw))


@pytest.mark.parametrize("kw,cheap", [
    ({}, True), ({"samples": 10, "conflicts": 2}, True), ({"samples": 9}, False),
    ({"samples": 10, "conflicts": 3}, False), ({"repair_s": 50000}, True),
    ({"samples": 10, "conflicts": 2, "repair_s": 18000}, False), ({"free": 0}, False),
    ({"typical_s": None}, False),
])
def test_the_cheap_rule_at_each_limit(kw, cheap):
    if kw == {"repair_s": 50000}:
        kw, cheap = {"repair_s": 50400}, False              # 1/14 of it is the typical time
    out = weigh(**kw)
    assert (not out["suggestions"]) is cheap
    assert [n["reason"] for n in out["notices"]] == (
        [f"C2 and C1 run together: r conflicted {kw.get('conflicts', 1)} of "
         f"{kw.get('samples', 14)} times"] if cheap else [])


def test_one_file_without_history_makes_the_pair_not_cheap():
    history = {"P": {"files": {"r": {"samples": 20, "conflicts": 0, "repair_s": 0}},
                     "typical_s": 3600}}
    f = facts(camp(1, files=["r", "s"]), camp(2, files=["r", "s"]), history=history,
              free_slots=4)
    assert len(O.compute(f)["suggestions"]) == 1


def test_open_slot_counts_the_slot_items_and_the_waiter():
    history = {"P": {"files": {"r": {"samples": 20, "conflicts": 0, "repair_s": 0}},
                     "typical_s": 3600}}
    f = facts(camp(1, files=["r"], slot_item=True), camp(2, files=["r"]), history=history,
              free_slots=1)
    assert len(O.compute(f)["suggestions"]) == 1            # two takers, one slot
    assert O.compute({**f, "free_slots": 2})["suggestions"] == []


def test_a_history_that_fails_as_a_whole_is_empty_and_a_problem(world, monkeypatch):
    def broken(*a, **k):
        raise RuntimeError("boom")

    monkeypatch.setattr(H, "update", broken)
    got = F.collect(world.cfg)
    assert got["history"] == {} and "past conflicts unread: RuntimeError: boom" in got["problems"]
    assert O.compute(got)["notices"] is not None
