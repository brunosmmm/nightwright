"""SPEC-0420 real verification: a real git repo whose loop and close `pytest` gate runs real
pytest over a 3-test tree (the full suite only when `NW_AFFECTED_FULL` / `NW_SENTINEL` is set,
like the SPEC-0378 affected-only close gate), a real `NW_DATA_DIR`, real `sentinel.run()` and
real queue ticks. Only the implementer persona is a scripted FakeRunner that edits files."""
import dataclasses
import json
import sys
import threading

import pytest

from test_agentic_e2e import ENV, _git, _write, make_cfg, run_cli, script
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import red_area as RA
from nightwright.agentic import redmain as RM
from nightwright.agentic import sentinel as SN
from nightwright.agentic import store as S

pytestmark = pytest.mark.integration

PROJ = "Meta-Tools"
GOOD = "def f():\n    return 1\n"
BAD = "def f():\n    return 2\n"
TESTS = ("from mod import f\n\n\ndef test_a():\n    assert f() == 1\n\n\n"
         "def test_b():\n    assert True\n\n\ndef test_c():\n    assert True\n")
WEAK = "def test_b():\n    assert True\n\n\ndef test_c():\n    assert True\n"
YAML = """schema: nw.project.v1
base: main
gates:
  - {name: pytest, cmd: 'sh gates/pytest.sh', timeout_s: 120, required: true,
     results: {format: pytest}}
merge:
  policy: merge
  base: main
agents:
  commit_trailer: "Co-Authored-By: nightwright test <nightwright@test>"
"""


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setenv("PYTHONDONTWRITEBYTECODE", "1")
    for k in ("NW_AGENTIC_RUNNER", "NW_AGENTIC_FAKE_SCRIPT", "NW_AFFECTED_FULL", "NW_SENTINEL"):
        monkeypatch.delenv(k, raising=False)


def _repo(tmp_path):
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    (repo / "src" / "nightwright").mkdir(parents=True)
    _write(repo, "pyproject.toml", "[project]\nname='nw'\n")
    _write(repo, "mod.py", GOOD)
    _write(repo, "tests/test_t.py", TESTS)
    _write(repo, "pytest.ini", "[pytest]\npythonpath = .\n")
    _write(repo, ".gitignore", "__pycache__/\n.pytest_cache/\n")
    # full suite only under the flag (SPEC-0378's affected-only close gate selects nothing here)
    _write(repo, "gates/pytest.sh",
           'if [ -n "$NW_AFFECTED_FULL$NW_SENTINEL" ]; then\n'
           f'  exec {sys.executable} -m pytest -q -p no:cacheprovider tests\nfi\n'
           'echo "affected-only: no test selected"\n')
    _write(repo, ".nw/project.yaml", YAML)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "init")
    return repo


def _cfg(tmp_path, repo, entries, **red):
    cfg = make_cfg(tmp_path, repo, script(tmp_path, entries))
    cfg["agentic"]["escalations"] = {"notify": "none"}
    cfg["agentic"]["red_main"] = {      # SPEC-0856: these runs are about the automatic repair
        "projects": {PROJ: {"repair": True, "revert": True}},
        "probe_cmd": f"{sys.executable} -m pytest -q -p no:cacheprovider", **red}
    return cfg


def _commit_main(repo, rel, text, msg):
    _write(repo, rel, text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _branch(tmp_path, repo, branch, files):
    wt = tmp_path / "wts" / branch.replace("/", "-")
    _git(repo, "worktree", "add", "-q", "-b", branch, str(wt), "main")
    for rel, text in files.items():
        _write(wt, rel, text)
    _git(wt, "add", "-A")
    _git(wt, "commit", "-q", "-m", f"work on {branch}")
    _git(repo, "worktree", "remove", "--force", str(wt))


def _merge(cfg, branch, **kw):
    return Q.apply_merge(cfg, Q.plan_merge(cfg, branch, project=PROJ, **kw))["id"]


def _impl(edits, status="done"):
    return {"persona": "implementer", "edits": edits, "cost_usd": 0.1,
            "verdict": {"status": status, "summary": "red-base fix", "changed_files": [],
                        "tests_run": [], "ac_status": [], "blockers": [],
                        "followup_ideas": []}}


def _sentinel(cfg):
    return SN.run(cfg, PROJ, project_cfg=P.project_config(cfg, PROJ))


def _tick_until(cfg, done, monkeypatch=None, n=25):
    for _ in range(n):
        if monkeypatch is not None:                     # the real CLI: `nw queue tick`
            r = run_cli(cfg, monkeypatch, ["queue", "tick", "--json"])
            assert r.exit_code == 0, r.output
        else:
            Q.tick(cfg)
        if done():
            return
    raise AssertionError("condition not reached")


def _kind(cfg, kind):
    return [s for s in S.list_campaigns(cfg, include_terminal=True) if s.get("kind") == kind]


def _state(cfg, cid):
    return S.read_state(cfg, cid)


def _types(cfg, cid, t):
    return S.read_ledger(cfg, cid, types=[t])


def test_red_main_fix_forward_holds_merges_and_green_releases(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    cfg = _cfg(tmp_path, repo, [_impl([{"path": "mod.py", "write": GOOD}])])
    _commit_main(repo, "mod.py", BAD, "break main directly")
    # 1. red sentinel -> episode, no escalation
    out = _sentinel(cfg)
    assert not out["ok"], out
    red = RM.read(cfg, PROJ)
    assert red["open"] and red["episode"] == 1
    assert "tests/test_t.py::test_a" in red["failing"], red["failing"]
    assert ESC.list_all(cfg, "open") == []
    assert len(E.read_since(cfg, 0, types=["red_main"])) == 1
    # a non-fix merge request reaches CLOSING while red
    _branch(tmp_path, repo, "feat/x", {"feature.txt": "x\n"})
    held = _merge(cfg, "feat/x")
    # 2. one tick: exactly one fix-forward campaign, priority 1, full suite, briefed
    run_cli(cfg, monkeypatch, ["queue", "tick", "--json"])
    (fix,) = _kind(cfg, "fixforward")
    assert fix["priority"] == 1 and fix["full_suite"] is True and fix["red_episode"] == 1
    assert "tests/test_t.py::test_a" in fix["red_brief"]
    assert "tests/test_t.py::test_a" in fix["pending_brief"]["must_fix"]
    # 3. fix: real full-suite loop gate -> CLOSING (no REVIEWING) -> merged ff-only
    _tick_until(cfg, lambda: _state(cfg, fix["id"])["state"] == "MERGED", monkeypatch)
    assert len(_kind(cfg, "fixforward")) == 1, "one fix campaign per episode"
    trans = [(e["from"], e["to"]) for e in _types(cfg, fix["id"], "transition")]
    assert ("GATING", "CLOSING") in trans and not any(t == "REVIEWING" for _f, t in trans)
    gates = _types(cfg, fix["id"], "gate")
    assert gates and all(g["ok"] for g in gates[-2:])
    logs = list((S.campaign_dir(cfg, fix["id"])).rglob("*pytest*.log"))
    assert logs and any("3 passed" in p.read_text() for p in logs), "the full suite ran"
    assert (repo / "mod.py").read_text() == GOOD
    assert _git(repo, "rev-parse", "HEAD") == _state(cfg, fix["id"])["close"]["merged_sha"]
    # the non-fix merge was held: CLOSING, one close_held, no attempt, not merged
    h = _state(cfg, held)
    assert h["state"] == "CLOSING" and h["counters"]["close_attempts"] == 0
    assert len(_types(cfg, held, "close_held")) == 1
    assert not (repo / "feature.txt").exists()
    # 4. the fix made the sentinel due at once; green closes the episode; the hold releases
    assert RM.due_reason(cfg, PROJ) and SN.check_due(cfg, PROJ,
                                                     project_cfg=P.project_config(cfg, PROJ))
    assert _sentinel(cfg)["ok"]
    assert not RM.is_red(cfg, PROJ)
    _tick_until(cfg, lambda: _state(cfg, held)["state"] == "MERGED", monkeypatch)
    assert (repo / "feature.txt").exists()
    assert ESC.list_all(cfg, "open") == [] and not ESC.list_all(cfg)


def _culprit_world(tmp_path, entries, **red):
    repo = _repo(tmp_path)
    cfg = _cfg(tmp_path, repo, entries, **red)
    assert _sentinel(cfg)["ok"], "green before the merges"
    _branch(tmp_path, repo, "feat/a", {"a.txt": "a\n"})
    _branch(tmp_path, repo, "feat/b", {"mod.py": BAD})       # breaks test_a; gates select none
    m1 = _merge(cfg, "feat/a")
    _tick_until(cfg, lambda: _state(cfg, m1)["state"] == "MERGED")
    m2 = _merge(cfg, "feat/b")
    _tick_until(cfg, lambda: _state(cfg, m2)["state"] == "MERGED")
    return repo, cfg, m1, m2


def test_failed_fix_twice_reverts_the_culprit_and_weakening_is_refused(tmp_path):
    weaken = _impl([{"path": "tests/test_t.py", "write": WEAK}])   # deletes the failing test
    repo, cfg, m1, m2 = _culprit_world(tmp_path, [weaken])
    assert not _sentinel(cfg)["ok"]
    assert [m["campaign"] for m in RM.read(cfg, PROJ)["merges"]] == [m1, m2]
    _tick_until(cfg, lambda: any(s["state"] == "MERGED" for s in _kind(cfg, "revert")), n=40)
    fixes = _kind(cfg, "fixforward")
    assert len(fixes) == 2, "fixforward_attempts (2) attempts, then the revert"
    for fx in fixes:
        parks = _types(cfg, fx["id"], "park")
        assert parks and parks[0]["reason"] == "fixforward_weakens"
        assert "removes 1 test function" in parks[0]["detail"]
        assert fx["state"] == "ABANDONED"
    red = RM.read(cfg, PROJ)
    assert red["culprit"]["campaign"] == m2 and red["localize"]["probes"] <= 2
    (rv,) = _kind(cfg, "revert")
    assert rv["revert"]["campaign"] == m2
    assert (repo / "mod.py").read_text() == GOOD and (repo / "a.txt").exists()
    assert "def test_a" in (repo / "tests/test_t.py").read_text(), "the weakening never landed"
    assert _sentinel(cfg)["ok"] and not RM.is_red(cfg, PROJ)
    assert ESC.list_all(cfg) == [], "no escalation: automatic fixing worked"


def test_revert_conflict_escalates_exactly_once_and_green_withdraws(tmp_path):
    repo, cfg, m1, m2 = _culprit_world(tmp_path, [], fixforward_attempts=0)
    _commit_main(repo, "mod.py", "def f():\n    return 3\n", "touch the culprit's lines")
    assert not _sentinel(cfg)["ok"]
    _tick_until(cfg, lambda: bool(ESC.list_all(cfg, "open")), n=20)
    (rv,) = _kind(cfg, "revert")
    assert _types(cfg, rv["id"], "park")[0]["reason"] == "revert_conflict"
    for _ in range(5):
        Q.tick(cfg)
    assert not _sentinel(cfg)["ok"]                     # red again at the same sha: retried
    for _ in range(3):
        Q.tick(cfg)
    (esc,) = ESC.list_all(cfg)
    assert esc["status"] == "open" and esc["kind"] == "red_main" and esc["recommendation"] == 1
    assert RM.read(cfg, PROJ)["escalation"] == esc["id"]
    assert len(_kind(cfg, "revert")) == 1
    _commit_main(repo, "mod.py", GOOD, "human fixes main")
    assert _sentinel(cfg)["ok"]
    assert ESC.read(cfg, esc["id"])["status"] == "withdrawn"


def test_fixes_red_merge_is_full_suite_unheld_and_refused_when_green(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    cfg = _cfg(tmp_path, repo, [], fixforward_attempts=0, revert=False)
    _branch(tmp_path, repo, "early", {"note.txt": "n\n"})
    r = run_cli(cfg, monkeypatch, ["queue", "merge", "early", "--project", PROJ, "--by",
                                   "conductor", "--fixes-red", "--yes"])
    assert r.exit_code != 0 and "no open red episode" in r.output
    _commit_main(repo, "mod.py", BAD, "break")
    assert not _sentinel(cfg)["ok"]
    _branch(tmp_path, repo, "fix/red", {"mod.py": GOOD})        # a hand-made fix
    r = run_cli(cfg, monkeypatch, ["queue", "merge", "fix/red", "--project", PROJ, "--by",
                                   "conductor", "--fixes-red", "--yes", "--json"])
    assert r.exit_code == 0, r.output
    cid = json.loads(r.output)["campaign"]
    st = _state(cfg, cid)
    assert st["priority"] == 1 and st["fixes_red"] and st["full_suite"]
    _tick_until(cfg, lambda: _state(cfg, cid)["state"] in ("MERGED", "PARKED"))
    assert _state(cfg, cid)["state"] == "MERGED"
    assert not _types(cfg, cid, "close_held")
    assert [f["kind"] for f in RM.read(cfg, PROJ)["fixes"]] == ["merge"]
    assert _sentinel(cfg)["ok"] and not RM.is_red(cfg, PROJ)


@pytest.mark.parametrize("moved", [False, True])
def test_a_cadence_fix_closes_the_episode_from_its_close_gate(tmp_path, monkeypatch, moved):
    """SPEC-0686: the fix's close gate ran the job green on the merged commit, so no second job
    run is needed; a base that moved past that commit forces the job."""
    from nightwright.agentic import cadence as CAD
    repo = _repo(tmp_path)
    cfg = _cfg(tmp_path, repo, [_impl([{"path": "mod.py", "write": GOOD}])])
    job = "cadence:\n  - {name: heavy, cmd: \"grep -q 'return 1' mod.py\", every_n_merges: 100}\n"
    yaml = YAML + job
    if moved:                           # a post-merge commit leaves the gated sha behind
        yaml = yaml.replace("  base: main\nagents:",
                            "  base: main\n  post_cmds: ['git commit -q --allow-empty -m on']\n"
                            "agents:")
    _commit_main(repo, ".nw/project.yaml", yaml, "add the heavy job")
    _commit_main(repo, "mod.py", BAD, "break main directly")
    pcfg = P.project_config(cfg, PROJ)
    assert CAD.run(cfg, PROJ, "heavy", project_cfg=pcfg)["ok"] is False
    assert RM.source_of(RM.read(cfg, PROJ)) == "cadence:heavy"
    run_cli(cfg, monkeypatch, ["queue", "tick", "--json"])
    (fix,) = _kind(cfg, "fixforward")
    _tick_until(cfg, lambda: _state(cfg, fix["id"])["state"] == "MERGED", monkeypatch)
    merged = _state(cfg, fix["id"])["close"]["merged_sha"]
    (row,) = [r for r in Q.read_journal(cfg) if r.get("kind") == "red_main_fix_merged"]
    job_row = json.loads(CAD.state_path(cfg, PROJ).read_text())["jobs"]["heavy"]
    if moved:
        assert row["closed"] is False and row["recheck_reason"] == "base_moved"
        assert RM.is_red(cfg, PROJ)
        assert job_row["forced"] is True
        assert RM.read(cfg, PROJ).get("cleared_by") is None
        return
    assert row["closed"] is True and "recheck_reason" not in row
    assert not RM.is_red(cfg, PROJ)
    assert RM.read(cfg, PROJ)["cleared_by"]["gate"] == "heavy"
    assert job_row["last_green_sha"] == merged and not job_row["forced"]
    assert CAD.due(pcfg["cadence"][0], job_row, merged, 0) is None
    Q.tick(cfg)
    assert len(E.read_since(cfg, 0, types=["cadence"])) == 1, "no second job run"
    (ev,) = E.read_since(cfg, 0, types=["red_main_cleared"])
    assert ev["data"]["evidence"]["sha"] == merged


def test_replay_of_episode_34_merges_the_fix_and_none_of_the_others(tmp_path, monkeypatch):
    """SPEC-0708: the red result arrived after main had moved on, which used to lift the hold."""
    from nightwright.agentic import cadence as CAD
    repo = _repo(tmp_path)
    cfg = _cfg(tmp_path, repo, [], fixforward_attempts=0)
    _commit_main(repo, ".nw/project.yaml", YAML + "cadence:\n  - {name: heavy, cmd: "
                 "\"grep -q 'return 1' mod.py\", every_n_merges: 100}\n", "add the heavy job")
    tested = _commit_main(repo, "mod.py", BAD, "break main")
    names = [f"work/{i}" for i in range(4)]
    for n in names:
        _branch(tmp_path, repo, n, {n.replace("/", "-"): "x\n"})
    _branch(tmp_path, repo, "fix/red", {"mod.py": GOOD})
    tip = _commit_main(repo, "moved.txt", "x\n", "main moves while the job runs")
    RM.on_red(cfg, PROJ, tested, ["tests/test_t.py::test_a"], root=str(repo), base="main",
              source="cadence:heavy")
    monkeypatch.setattr(Q, "_sentinel_step", lambda *a: None)       # the job runs by hand below
    held = [_merge(cfg, n) for n in names]
    for _ in range(6):
        Q.tick(cfg)
    def closing():                      # held closes take no campaign slot (SPEC-0772)
        states = {c: _state(cfg, c)["state"] for c in held}
        assert set(states.values()) <= {"QUEUED", "OPENING", "CLOSING"}, states
        return [c for c, s in states.items() if s == "CLOSING"]
    assert closing()
    assert _git(repo, "rev-parse", "HEAD") == tip
    pcfg = P.project_config(cfg, PROJ)
    assert CAD.run(cfg, PROJ, "heavy", project_cfg=pcfg)["ok"] is False     # the new tip
    fix = _merge(cfg, "fix/red", fixes_red=True)
    _tick_until(cfg, lambda: _state(cfg, fix)["state"] == "MERGED")
    for _ in range(3):
        Q.tick(cfg)
    rows = {r["campaign"]: r for r in Q.dashboard_payload(cfg)["active"]}
    assert closing(), "until the re-check"
    for c in closing():
        assert rows[c]["waiting_for"]["kind"] == "red_base"
        assert "main is failing" in rows[c]["why"]
        assert "merged, awaiting a green cadence job heavy" in rows[c]["why"]
        assert _state(cfg, c)["counters"]["close_attempts"] == 0
    assert CAD.run(cfg, PROJ, "heavy", project_cfg=pcfg)["ok"] is True
    _tick_until(cfg, lambda: all(_state(cfg, c)["state"] == "MERGED" for c in held))


def test_a_base_that_turns_red_during_the_re_gate_holds_without_an_attempt(tmp_path, monkeypatch):
    repo = _repo(tmp_path)
    cfg = _cfg(tmp_path, repo, [], fixforward_attempts=0, revert=False)
    monkeypatch.setattr(Q, "_sentinel_step", lambda *a: None)
    _branch(tmp_path, repo, "feat/x", {"feature.txt": "x\n"})
    cid, tip = _merge(cfg, "feat/x"), _git(repo, "rev-parse", "HEAD")
    st = _state(cfg, cid)                       # SPEC-0832: the key of an earlier held answer
    S.write_state(cfg, cid, {**st, "closing": {**(st.get("closing") or {}),
                                               "held_for": {"episode": 0}}})
    real, finished = Q.CL.finish_close, []

    def red_first(*a, **kw):
        if not finished:
            RM.on_red(cfg, PROJ, tip, ["t::x"], root=str(repo))
        finished.append(real(*a, **kw))
        return finished[-1]
    monkeypatch.setattr(Q.CL, "finish_close", red_first)
    closes = _count_closes(monkeypatch)
    _tick_until(cfg, lambda: bool(finished))
    # SPEC-0832: the finish phase decided no area for the episode, so no key: one more run
    assert "held_for" not in _state(cfg, cid)["closing"] and len(closes) == 1
    Q.tick(cfg)
    assert len(closes) == 2 and _state(cfg, cid)["closing"]["held_for"]["episode"] == 1
    for _ in range(3):
        Q.tick(cfg)
    assert len(closes) == 2
    st = _state(cfg, cid)
    assert finished[0].held and len(finished) == 1 and st["state"] == "CLOSING"
    assert st["counters"]["close_attempts"] == 0 and st["closing"]["attempts"] == 0
    assert len(_types(cfg, cid, "close_held")) == 1 and not (repo / "feature.txt").exists()
    RM.on_green(cfg, PROJ, tip)
    _tick_until(cfg, lambda: _state(cfg, cid)["state"] == "MERGED")


def _count_closes(monkeypatch) -> list:
    """The campaign and state of every `_do_prepare_close` call."""
    calls, real = [], Q._do_prepare_close

    def counted(ctx, state):
        calls.append((state["id"], "held_for" in (state.get("closing") or {})))
        return real(ctx, state)
    monkeypatch.setattr(Q, "_do_prepare_close", counted)
    return calls


def _ticks(cfg, n=4) -> list:
    return [row for _ in range(n) for row in Q.tick(cfg).steps]


def test_a_held_close_runs_again_only_when_its_answer_can_change(tmp_path, monkeypatch):
    """SPEC-0832."""
    repo = _repo(tmp_path)
    cfg = _cfg(tmp_path, repo, [], fixforward_attempts=0, revert=False)
    monkeypatch.setattr(Q, "_sentinel_step", lambda *a: None)
    closes = _count_closes(monkeypatch)
    _branch(tmp_path, repo, "feat/x", {"feature.txt": "x\n"})
    tip = _git(repo, "rev-parse", "HEAD")

    def red(test):
        RM.on_red(cfg, PROJ, tip, [f"tests/test_t.py::{test}"], root=str(repo))

    red("test_a")
    cid = _merge(cfg, "feat/x")
    _tick_until(cfg, lambda: bool(closes))
    path = S.campaign_dir(cfg, cid) / "state.json"
    state, ledger = path.read_text(), S.read_ledger(cfg, cid)
    rows = _ticks(cfg, 6)
    assert len(closes) == 1 and not [r for r in rows if r.get("reason") == "close_held"]
    assert path.read_text() == state and S.read_ledger(cfg, cid) == ledger
    st = _state(cfg, cid)
    assert st["state"] == "CLOSING" and st["counters"]["close_attempts"] == 0
    wait = S.read_ledger(cfg, cid, types=["wait"])[-1]
    assert (wait["cause"], wait["detail"]) == ("merge_held", "red_base")

    def one_more_close():
        before = len(closes)
        _ticks(cfg)
        assert len(closes) == before + 1 and _state(cfg, cid)["state"] == "CLOSING"

    # other failing tests; more of them appear while the worker decides, so it runs once more
    real_hold, late = Q.CL.close_hold, ["test_c"]

    def red_while_deciding(*a, **kw):
        got = real_hold(*a, **kw)
        if kw.get("compute") and late:
            red(late.pop())
        return got
    monkeypatch.setattr(Q.CL, "close_hold", red_while_deciding)
    red("test_b")
    before = len(closes)
    _ticks(cfg)
    assert len(closes) == before + 2 and not late
    wt = _state(cfg, cid)["repo"]["worktree"]               # a new commit on the branch
    _write(wt, "more.txt", "y\n")
    _git(wt, "add", "-A")
    _git(wt, "commit", "-q", "-m", "more")
    one_more_close()
    st = _state(cfg, cid)                                   # held before this shipped
    del st["closing"]["held_for"]
    S.write_state(cfg, cid, st)
    one_more_close()
    assert len(_types(cfg, cid, "close_held")) == 1

    real, finished = Q.CL.finish_close, []

    def base_moves_once(*a, **kw):
        finished.append(1)
        return Q.CL.CloseOutcome("CLOSING", retry=True) if len(finished) == 1 else real(*a, **kw)
    monkeypatch.setattr(Q.CL, "finish_close", base_moves_once)
    RM.on_green(cfg, PROJ, tip)
    before = len(closes)
    Q.tick(cfg)                                             # the next tick after the episode
    assert _state(cfg, cid)["state"] == "MERGED" and (repo / "feature.txt").exists()
    # the close that the moved base redoes no longer carries the key of the held answer
    assert [held for _, held in closes[before:]] == [True, False]


def test_a_skipped_held_head_keeps_its_train_and_lets_a_red_fix_close(tmp_path, monkeypatch):
    """SPEC-0832."""
    repo = _repo(tmp_path)
    cfg = _cfg(tmp_path, repo, [], fixforward_attempts=0, revert=False)
    monkeypatch.setattr(Q, "_sentinel_step", lambda *a: None)
    closes = _count_closes(monkeypatch)
    tip = _commit_main(repo, "mod.py", BAD, "break main")
    _branch(tmp_path, repo, "feat/a", {"a.txt": "a\n"})
    _branch(tmp_path, repo, "feat/b", {"b.txt": "b\n"})
    _branch(tmp_path, repo, "fix/red", {"mod.py": GOOD})
    RM.on_red(cfg, PROJ, tip, ["tests/test_t.py::test_a"], root=str(repo))
    held = [_merge(cfg, "feat/a"), _merge(cfg, "feat/b")]
    _tick_until(cfg, lambda: all(_state(cfg, c)["state"] == "CLOSING" for c in held)
                and bool(closes))
    _ticks(cfg)                             # the head is whichever sorts first of the two
    (head,) = [c for c in held if "queued_behind" not in _state(cfg, c)["closing"]]
    (behind,) = [c for c in held if c != head]
    assert _state(cfg, behind)["closing"]["queued_behind"] == head
    seen = len(closes)
    _ticks(cfg)
    assert len(closes) == seen, "neither the skipped head nor the campaign behind it"

    st = _state(cfg, head)                                  # a former waiter, now the head
    st["closing"]["queued_behind"] = "gone"
    S.write_state(cfg, head, st)
    Q.tick(cfg)
    assert "queued_behind" not in _state(cfg, head)["closing"] and len(closes) == seen

    fix = _merge(cfg, "fix/red", fixes_red=True)
    _tick_until(cfg, lambda: _state(cfg, fix)["state"] == "MERGED")
    assert fix in [c for c, _ in closes]


def test_a_scheduled_only_red_lets_an_untouched_item_merge(tmp_path, monkeypatch):
    """SPEC-0770: the older item reaches the failing test and waits; the younger one merges. The
    selector is a stub that records its thread; the job itself runs nowhere here."""
    repo = _repo(tmp_path)
    cfg = _cfg(tmp_path, repo, [], fixforward_attempts=0, revert=False)
    _commit_main(repo, "tools/affected_tests.py", "# stubbed below\n", "add the selector")
    tip = _commit_main(repo, ".nw/project.yaml", YAML + "cadence:\n  - {name: remote, cmd: "
                       "'true', every_n_merges: 100}\n", "add the remote job")
    calls = []

    def select(worktree, changed):
        calls.append((threading.current_thread(), tuple(changed)))
        return {"full": False, "tests": ["tests/test_t.py"] if "area.txt" in changed else []}
    monkeypatch.setattr(RA, "_select", select)
    monkeypatch.setattr(Q, "_sentinel_step", lambda *a: None)
    for name, rel in (("old", "area.txt"), ("new", "other.txt"), ("third", "third.txt"),
                      ("late", "late.txt")):
        _branch(tmp_path, repo, f"work/{name}", {rel: "x\n"})

    def red(source):
        RM.on_red(cfg, PROJ, tip, ["tests/test_t.py::test_a"], root=str(repo), source=source)

    red("cadence:remote")
    old = _merge(cfg, "work/old")
    new = _merge(cfg, "work/new")
    _tick_until(cfg, lambda: _state(cfg, new)["state"] == "MERGED")
    Q.tick(cfg)
    Q.tick(cfg)
    assert _state(cfg, old)["state"] == "CLOSING" and not (repo / "area.txt").exists()
    assert _state(cfg, old)["closing"]["red_area"]["allowed"] is False
    assert [c for _, c in calls].count(("area.txt",)) == 1
    assert all(t is not threading.main_thread() for t, _ in calls)
    (close,) = _types(cfg, new, "close")
    assert close["red_allowed"]["episode"] == 1 and close["red_allowed"]["jobs"] == ["remote"]
    E.sync(cfg)
    (ev,) = E.read_since(cfg, 0, types=["merged"])
    assert ev["data"]["red_allowed"] == close["red_allowed"]
    (row,) = [r for r in Q.read_journal(cfg) if r.get("kind") == "red_merge_allowed"]
    assert row["campaign"] == new and row["why"] == close["red_allowed"]["why"]

    # a new cause between prepare and finish holds; finish never selects
    real, finished = Q.CL.finish_close, []

    def red_first(cfg_, st, pcfg, prepared, **kw):
        if not finished:
            n = len(calls)
            missing = real(cfg_, {**st, "closing": {}}, pcfg,
                           dataclasses.replace(prepared, red_area=None), **kw)
            assert missing.held and len(calls) == n
            red("sentinel")
            finished.append(real(cfg_, st, pcfg, prepared, **kw))
            assert len(calls) == n
            return finished[-1]
        return real(cfg_, st, pcfg, prepared, **kw)
    monkeypatch.setattr(Q.CL, "finish_close", red_first)
    third = _merge(cfg, "work/third")
    _tick_until(cfg, lambda: bool(finished))
    for _ in range(4):
        Q.tick(cfg)
    assert finished[0].held and _state(cfg, third)["state"] == "CLOSING"
    late = _merge(cfg, "work/late")
    for _ in range(6):
        Q.tick(cfg)
    assert {_state(cfg, c)["state"] for c in (old, third, late)} <= {"QUEUED", "OPENING",
                                                                     "CLOSING"}
    RM.on_green(cfg, PROJ, tip, source="sentinel")
    _tick_until(cfg, lambda: all(_state(cfg, c)["state"] == "MERGED" for c in (third, late)))
    assert _state(cfg, old)["state"] == "CLOSING"


@pytest.mark.parametrize("reaches", [False, True])
def test_a_rebased_head_is_decided_again_before_the_merge(tmp_path, monkeypatch, reaches):
    """SPEC-0770: the base moved after the branch was cut, so the close rebases it. The verdict
    that `finish_close` acts on is the rebased head's, on the first pass."""
    repo = _repo(tmp_path)
    cfg = _cfg(tmp_path, repo, [], fixforward_attempts=0, revert=False)
    _commit_main(repo, "tools/affected_tests.py", "# stubbed below\n", "add the selector")
    _commit_main(repo, ".nw/project.yaml", YAML + "cadence:\n  - {name: remote, cmd: "
                 "'true', every_n_merges: 100}\n", "add the remote job")
    _branch(tmp_path, repo, "work/x", {"x.txt": "x\n"})
    cut = _git(repo, "rev-parse", "work/x")
    tip = _commit_main(repo, "moved.txt", "x\n", "main moves on")
    calls = []

    def select(worktree, changed):
        calls.append(tuple(changed))
        hit = reaches and len(calls) > 1        # the rebased head reaches the failing test
        return {"full": False, "tests": ["tests/test_t.py"] if hit else []}
    monkeypatch.setattr(RA, "_select", select)
    monkeypatch.setattr(Q, "_sentinel_step", lambda *a: None)
    RM.on_red(cfg, PROJ, tip, ["tests/test_t.py::test_a"], root=str(repo),
              source="cadence:remote")
    real, finished = Q.CL.finish_close, []

    def spy(cfg_, st, pcfg, prepared, **kw):
        finished.append((prepared, real(cfg_, st, pcfg, prepared, **kw)))
        return finished[-1][1]
    monkeypatch.setattr(Q.CL, "finish_close", spy)
    cid = _merge(cfg, "work/x")
    _tick_until(cfg, lambda: bool(finished))
    prepared, outcome = finished[0]
    assert prepared.head != cut and prepared.red_area["head"] == prepared.head
    assert prepared.red_area["allowed"] is not reaches and len(calls) == 2
    if not reaches:
        assert outcome.next_state == "MERGED" and _state(cfg, cid)["state"] == "MERGED"
        assert (repo / "x.txt").exists()
        return
    assert outcome.held
    Q.tick(cfg)
    Q.tick(cfg)
    assert _state(cfg, cid)["state"] == "CLOSING" and not (repo / "x.txt").exists()
    assert len(calls) == 2, "the held verdict of the rebased head is reused"
