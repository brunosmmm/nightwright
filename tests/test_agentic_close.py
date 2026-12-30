"""SPEC-0175: close step — rebase, re-gate, ff-only merge or PR hand-off. Every repo lives in
tmp_path: a bare origin, a "main" clone (the main checkout), and a campaign worktree. `gh` is
a fake script on PATH; nothing calls the real gh or claude."""
import hashlib
import json
import os
import stat
import subprocess
from pathlib import Path

import pytest
from identity_fixtures import Store

from nightwright import verify as V
from nightwright.agentic import close as CL
from nightwright.agentic import gates as GT
from nightwright.agentic import gitops as G
from nightwright.agentic import project as P
from nightwright.agentic import schemas as SC
from nightwright.agentic import store as S

pytestmark = pytest.mark.fast

ENV = {
    "GIT_AUTHOR_NAME": "nightwright test", "GIT_AUTHOR_EMAIL": "nightwright@test",
    "GIT_COMMITTER_NAME": "nightwright test", "GIT_COMMITTER_EMAIL": "nightwright@test",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}

SPEC_DONE = """---
id: SPEC-0001
title: "Trivial feature"
status: done
owner: t
created: 2026-10-25
---

## Context

c

## Decision

Ship the feature file.

## Acceptance criteria

- [x] feature.txt exists

## Test plan

- run the gates

## Definition of done

- [x] done
"""


@pytest.fixture(autouse=True)
def _git_env(monkeypatch):
    for k, v in ENV.items():
        monkeypatch.setenv(k, v)


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True,
                          capture_output=True, text=True).stdout.strip()


def _commit(repo, name, text, msg):
    p = Path(repo) / name
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", msg)
    return _git(repo, "rev-parse", "HEAD")


def _project_yaml(gates=("true",), policy="merge", **extra):
    gate_lines = "\n".join(
        f"  - {{name: g{i}, cmd: '{cmd}', timeout_s: 30, required: {str(req).lower()}}}"
        for i, (cmd, req) in enumerate(
            (g if isinstance(g, tuple) else (g, True)) for g in gates))
    merge = "\n".join(f"  {k}: {v}" for k, v in extra.items())
    return (f"schema: nw.project.v1\nbase: main\ngates:\n{gate_lines}\n"
            f"merge:\n  policy: {policy}\n{merge}\n")


@pytest.fixture
def world(tmp_path):
    """bare origin ← root clone (main checkout); worktree on branch nw/c1 with a done spec +
    feature file committed on top of main."""
    origin = tmp_path / "origin.git"
    origin.mkdir()
    _git(origin, "init", "-q", "--bare", "-b", "main")
    seed = tmp_path / "seed"
    seed.mkdir()
    _git(seed, "init", "-q", "-b", "main")
    _commit(seed, "README.md", "hello\n", "init")
    (seed / ".nw").mkdir()
    (seed / ".nw" / "project.yaml").write_text(_project_yaml())
    _git(seed, "add", "-A")
    _git(seed, "commit", "-q", "-m", "project config")
    _git(seed, "remote", "add", "origin", str(origin))
    _git(seed, "push", "-q", "-u", "origin", "main")
    root = tmp_path / "root"
    subprocess.run(["git", "clone", "-q", "-b", "main", str(origin), str(root)], check=True)
    wt_path = tmp_path / "wts" / "c1"
    G.worktree_add(root, wt_path, "nw/c1", "main")
    _commit(wt_path, "docs/specs/0001-t.md", SPEC_DONE, "spec done")
    _commit(wt_path, "feature.txt", "yes\n", "feature")
    cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg")}
    state = {
        "id": "SPEC-0001-20261025-abcd", "spec_id": "SPEC-0001", "project": "demo",
        "repo": {"root": str(root), "base": "main", "branch": "nw/c1", "worktree": str(wt_path)},
        "spec": {"rel_path": "docs/specs/0001-t.md", "internal": True},
        "counters": {"loops": 1, "runs": 2},
        "cost": {"total_usd": 1.5, "cap_usd": 10.0, "by_persona": {"implementer": 1.5}},
    }
    cdir = tmp_path / "data" / "agentic" / "campaigns" / state["id"]
    cdir.mkdir(parents=True)
    # SPEC-0186: the accepted text the queue saves at open (before the implementer's edits)
    open_text = SPEC_DONE.replace("status: done", "status: accepted").replace("- [x]", "- [ ]")
    (cdir / "spec_at_open.md").write_text(open_text)
    state["spec"]["sha256_at_open"] = hashlib.sha256(open_text.encode("utf-8")).hexdigest()
    return {"origin": origin, "root": root, "nw": wt_path, "cfg": cfg, "state": state,
            "tmp": tmp_path}


def _pcfg(world, **kw):
    path = world["root"] / ".nw" / "project.yaml"
    if kw:
        path.write_text(_project_yaml(**kw))
        _git(world["root"], "commit", "-q", "-am", "cfg")     # keep main clean
    return P.load_project_config(path)


def _fake_gh(tmp_path, monkeypatch, *, fail=False):
    d = tmp_path / "bin"
    d.mkdir(exist_ok=True)
    gh = d / "gh"
    log = tmp_path / "gh-args.txt"
    gh.write_text("#!/bin/sh\n" + (f"echo \"$@\" > {log}\n") +
                  ("echo boom >&2; exit 1\n" if fail else "echo https://example.test/pr/7\n"))
    gh.chmod(gh.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{d}:{os.environ['PATH']}")
    return log


def _events(out, type_):
    return [p for t, p in out.events if t == type_]


# ---- merge policy ---------------------------------------------------------------------

def test_happy_merge_ff_post_cmds_cleanup(world):
    marker = world["tmp"] / "post-ran"
    pcfg = _pcfg(world, post_cmds=f"['touch {marker}']", delete_branch="true")
    pcfg["worktrees"]["cleanup"] = "on_merge"
    head = G.rev_parse(world["nw"])
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "MERGED", out
    assert out.close["mode"] == "merge" and out.close["merged_sha"] == G.rev_parse(world["root"])
    assert G.rev_parse(world["root"]) != head          # rebased onto the cfg commit on main
    assert (world["root"] / "feature.txt").read_text() == "yes\n"
    assert marker.exists()
    assert not world["nw"].exists()
    assert "nw/c1" not in _git(world["root"], "branch", "--list", "nw/c1")
    assert [t for t, _ in out.events] == ["gate", "close"]
    assert out.gate_run.ok and _events(out, "gate")[0]["gate_seq"] == 1


def test_dirty_main_parks_but_untracked_is_fine(world):
    pcfg = _pcfg(world)
    (world["root"] / "notes.txt").write_text("untracked")            # untracked only
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "MERGED"


def test_dirty_main_tracked_change_parks(world):
    pcfg = _pcfg(world)
    (world["root"] / "README.md").write_text("edited\n")             # tracked, uncommitted
    before = G.rev_parse(world["root"])
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "PARKED" and out.park["reason"] == "main_dirty"
    assert "README.md" in out.park["detail"] and out.park["resume_to"] == "CLOSING"
    assert G.rev_parse(world["root"]) == before
    assert (world["root"] / "README.md").read_text() == "edited\n"


def test_main_on_another_branch_parks(world):
    pcfg = _pcfg(world)
    _git(world["root"], "checkout", "-q", "-b", "other")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "PARKED" and out.park["reason"] == "main_not_on_base"


def test_base_advanced_without_conflict_rebases_then_merges(world):
    pcfg = _pcfg(world)
    _commit(world["root"], "other.txt", "o\n", "base moves")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "MERGED"
    assert (world["root"] / "other.txt").exists() and (world["root"] / "feature.txt").exists()
    assert G.rev_parse(world["root"]) == out.close["merged_sha"]


def test_base_conflict_parks_and_restores_worktree(world):
    pcfg = _pcfg(world)
    _commit(world["root"], "feature.txt", "theirs\n", "conflicting base")
    head = G.rev_parse(world["nw"])
    tree = _git(world["nw"], "rev-parse", "HEAD^{tree}")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "PARKED" and out.park["reason"] == "rebase_conflict"
    assert "feature.txt" in out.park["detail"]
    assert G.rev_parse(world["nw"]) == head
    assert _git(world["nw"], "rev-parse", "HEAD^{tree}") == tree
    assert not (world["nw"] / ".git" / "rebase-merge").exists()
    assert _events(out, "gate") == []                   # parked before the re-gate


def test_base_moving_retries_then_parks(world):
    pcfg = _pcfg(world)
    moves = {"n": 0}

    def move_base():
        moves["n"] += 1
        _commit(world["root"], f"m{moves['n']}.txt", "x\n", f"move {moves['n']}")

    out = CL.close_campaign(world["cfg"], world["state"], pcfg, max_attempts=2,
                            _hooks={"before_merge": move_base})
    assert out.next_state == "PARKED" and out.park["reason"] == "base_moving"
    assert out.attempts == 2 and moves["n"] == 2
    assert len(_events(out, "gate")) == 2               # re-gated on each attempt


def test_base_moving_once_succeeds_on_second_attempt(world):
    pcfg = _pcfg(world)
    moves = {"n": 0}

    def move_once():
        if moves["n"] == 0:
            moves["n"] += 1
            _commit(world["root"], "m1.txt", "x\n", "move once")

    out = CL.close_campaign(world["cfg"], world["state"], pcfg, max_attempts=3,
                            _hooks={"before_merge": move_once})
    assert out.next_state == "MERGED" and out.attempts == 2
    assert (world["root"] / "m1.txt").exists() and (world["root"] / "feature.txt").exists()


# ---- SPEC-0991: a base move in docs-only paths keeps the green gate run ----------------

KEPT = "base moved by docs-only paths; kept the green gate run"
LOST = "base moved; the green gate run cannot be kept"
LISTED = "docs/design/x.md"


def _docs_pcfg(world, **kw):
    return _pcfg(world, docs_only_paths="[docs/design/]", **kw)


def _move_once(world, *names, text="x\n"):
    """A `before_merge` hook committing `names` on the base, the first time only."""
    done = []

    def move():
        if done:
            return
        done.append(1)
        for name in names:
            _commit(world["root"], name, text, f"move {name}")

    return {"before_merge": move}


def _base_findings(out, title):
    return [f for f in _events(out, "finding") if f["gate"] == "base" and f["title"] == title]


@pytest.mark.parametrize("paths", [[LISTED], [LISTED, "docs/design/y.md"]],
                         ids=["one", "two-commits"])
def test_docs_only_base_move_keeps_the_gate_run(world, paths):
    pcfg = _docs_pcfg(world)
    gated_base = G.rev_parse(world["root"])
    seen = {}

    def move():
        seen["gated_head"] = G.rev_parse(world["nw"])
        for name in paths:
            _commit(world["root"], name, "x\n", f"move {name}")
        seen["base"] = G.rev_parse(world["root"])

    out = CL.close_campaign(world["cfg"], world["state"], pcfg, max_attempts=1,
                            _hooks={"before_merge": move})
    assert out.next_state == "MERGED" and out.attempts == 1, out
    assert len(_events(out, "gate")) == 1
    assert all((world["root"] / n).exists() for n in [*paths, "feature.txt"])
    close = out.close
    assert close["base_carry"] == {"gated_base": gated_base, "base": seen["base"],
                                   "gated_head": seen["gated_head"], "paths": paths}
    assert close["target_sha"] == seen["base"] and close["gate_head"] == seen["gated_head"]
    assert close["merged_sha"] == G.rev_parse(world["root"]) != seen["gated_head"]
    # the campaign's own change stays target_sha..merged_sha
    assert G.changed_files(world["root"], close["target_sha"], close["merged_sha"]) \
        == ["docs/specs/0001-t.md", "feature.txt"]
    rec = S.append_event(world["cfg"], world["state"]["id"], "close", _events(out, "close")[0])
    assert SC.ledger_problems(rec) == [] and rec["base_carry"] == close["base_carry"]
    [kept] = _base_findings(out, KEPT)
    assert kept["severity"] == "info" and kept["persona"] == "close" and kept["files"] == paths
    assert _base_findings(out, LOST) == []


def test_a_base_move_with_no_changed_path_keeps_the_gate_run(world):
    pcfg = _docs_pcfg(world)
    out = CL.close_campaign(
        world["cfg"], world["state"], pcfg, max_attempts=1,
        _hooks={"before_merge": lambda: _git(world["root"], "commit", "-q", "--allow-empty",
                                             "-m", "empty")})
    assert out.next_state == "MERGED" and len(_events(out, "gate")) == 1, out
    assert out.close["base_carry"]["paths"] == []


def test_an_unmoved_base_has_no_base_carry(world):
    out = CL.close_campaign(world["cfg"], world["state"], _docs_pcfg(world))
    assert out.next_state == "MERGED", out
    assert "base_carry" not in out.close and _base_findings(out, KEPT) == []


def test_an_empty_list_regates_without_a_finding(world):
    out = CL.close_campaign(world["cfg"], world["state"], _pcfg(world),
                            _hooks=_move_once(world, LISTED))
    assert out.next_state == "MERGED" and out.attempts == 2, out
    assert len(_events(out, "gate")) == 2 and "base_carry" not in out.close
    assert _base_findings(out, LOST) == []


def test_a_base_move_without_a_gate_run_reports_nothing(world):
    """A `--docs-only` merge request has no gate run to keep."""
    pcfg = _docs_pcfg(world)
    prep = CL.prepare_close(world["cfg"], world["state"], pcfg)
    _commit(world["root"], LISTED, "x\n", "move")
    out = CL.finish_close(world["cfg"], world["state"], pcfg, CL.replace(prep, gate_run=None))
    assert out.retry and out.events == []
    assert G.rev_parse(world["nw"]) == prep.head


@pytest.mark.parametrize("move, outside", [
    (("other.txt",), "other.txt"),
    ((LISTED, "other.txt"), "other.txt"),
    (None, "README.md"),           # moved into a listed directory: the deletion is not listed
], ids=["outside", "mixed", "renamed-in"])
def test_a_base_move_outside_the_list_regates(world, move, outside):
    pcfg = _docs_pcfg(world)
    if move:
        hooks = _move_once(world, *move)
    else:
        def rename():
            if (world["root"] / "README.md").exists():
                (world["root"] / "docs" / "design").mkdir(parents=True)
                _git(world["root"], "mv", "README.md", "docs/design/README.md")
                _git(world["root"], "commit", "-q", "-m", "rename")

        hooks = {"before_merge": rename}
    out = CL.close_campaign(world["cfg"], world["state"], pcfg, _hooks=hooks)
    assert out.next_state == "MERGED" and out.attempts == 2, out
    assert len(_events(out, "gate")) == 2 and "base_carry" not in out.close
    [lost] = _base_findings(out, LOST)
    assert lost["severity"] == "info" and outside in lost["detail"] and LISTED not in lost["detail"]


def test_a_base_move_in_a_regenerate_target_regates(world):
    """Only `merge.docs_only_paths` counts for a carry, not the `merge.regenerate` targets."""
    _commit(world["root"], "gen.txt", "old\n", "generated")
    pcfg = _docs_pcfg(world, regenerate="[{path: gen.txt, cmd: 'true'}]")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg,
                            _hooks=_move_once(world, "gen.txt", text="new\n"))
    assert out.next_state == "MERGED" and out.attempts == 2, out
    assert len(_events(out, "gate")) == 2 and "base_carry" not in out.close
    [lost] = _base_findings(out, LOST)
    assert "gen.txt" in lost["detail"]


PATTERN = "docs/specs/BOARDWRIGHT-*.md"                           # SPEC-0992
MATCHING = "docs/specs/BOARDWRIGHT-0082-x.md"
MAP_FILE = "docs/specs/map/_map.yaml"


def test_a_base_move_matching_a_pattern_keeps_the_gate_run(world):
    pcfg = _pcfg(world, docs_only_paths=json.dumps([PATTERN]))
    out = CL.close_campaign(world["cfg"], world["state"], pcfg, max_attempts=1,
                            _hooks=_move_once(world, MATCHING))
    assert out.next_state == "MERGED" and len(_events(out, "gate")) == 1, out
    assert out.close["base_carry"]["paths"] == [MATCHING]


def test_a_base_move_the_pattern_does_not_cover_regates(world):
    pcfg = _pcfg(world, docs_only_paths=json.dumps([PATTERN]))
    out = CL.close_campaign(world["cfg"], world["state"], pcfg,
                            _hooks=_move_once(world, MATCHING, MAP_FILE))
    assert out.next_state == "MERGED" and out.attempts == 2, out
    assert len(_events(out, "gate")) == 2 and "base_carry" not in out.close
    [lost] = _base_findings(out, LOST)
    assert MAP_FILE in lost["detail"] and MATCHING not in lost["detail"]


def test_a_base_that_moves_again_after_the_carry_is_not_merged(world, monkeypatch):
    pcfg = _docs_pcfg(world)
    prep = CL.prepare_close(world["cfg"], world["state"], pcfg)
    _commit(world["root"], LISTED, "x\n", "move")
    real = CL._carry_over

    def carry_then_move(*a):
        result = real(*a)
        _commit(world["root"], "other.txt", "o\n", "move again")
        return result

    monkeypatch.setattr(CL, "_carry_over", carry_then_move)
    out = CL.finish_close(world["cfg"], world["state"], pcfg, prep)
    assert out.retry and out.close is None, out
    assert not (world["root"] / "feature.txt").exists()
    assert _events(out, "close") == [] and _base_findings(out, KEPT) == []


def test_a_base_that_does_not_descend_from_the_gated_one_regates(world):
    pcfg = _docs_pcfg(world)
    done = []

    def rewrite():
        if done:
            return
        done.append(1)
        (world["root"] / "docs" / "design").mkdir(parents=True)
        (world["root"] / LISTED).write_text("x\n")
        _git(world["root"], "add", "-A")
        _git(world["root"], "commit", "-q", "--amend", "--no-edit")

    out = CL.close_campaign(world["cfg"], world["state"], pcfg,
                            _hooks={"before_merge": rewrite})
    assert out.next_state == "MERGED" and out.attempts == 2, out
    assert len(_events(out, "gate")) == 2 and "base_carry" not in out.close
    [lost] = _base_findings(out, LOST)
    assert "does not descend" in lost["detail"]


@pytest.mark.parametrize("max_attempts, reason", [(2, "rebase_conflict"), (1, "base_moving")])
def test_a_conflict_on_a_listed_path_never_merges(world, max_attempts, reason):
    pcfg = _docs_pcfg(world)
    _commit(world["nw"], LISTED, "ours\n", "ours")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg, max_attempts=max_attempts,
                            _hooks=_move_once(world, LISTED, text="theirs\n"))
    assert out.next_state == "PARKED" and out.park["reason"] == reason, out
    assert not (world["root"] / "feature.txt").exists()
    assert not G.rebase_in_progress(world["nw"]) and G.current_branch(world["nw"]) == "nw/c1"
    [lost] = _base_findings(out, LOST)
    assert "rebase failed" in lost["detail"] and LISTED in lost["detail"]


def test_a_rebase_git_refuses_is_not_carried(world):
    """An untracked file where the base adds one: git will not start the rebase."""
    pcfg = _docs_pcfg(world)
    prep = CL.prepare_close(world["cfg"], world["state"], pcfg)
    (world["nw"] / "docs" / "design").mkdir(parents=True)
    (world["nw"] / LISTED).write_text("mine\n")
    _commit(world["root"], LISTED, "theirs\n", "move")
    out = CL.finish_close(world["cfg"], world["state"], pcfg, prep)
    assert out.retry, out
    assert G.rev_parse(world["nw"]) == prep.head
    assert (world["nw"] / LISTED).read_text() == "mine\n"
    [lost] = _base_findings(out, LOST)
    assert lost["detail"].startswith("rebase failed")


def test_a_clean_rebase_that_changes_the_campaign_diff_regates(world):
    lines = [f"line {i}\n" for i in range(12)]
    _commit(world["root"], LISTED, "".join(lines), "doc")
    pcfg = _docs_pcfg(world)
    _git(world["nw"], "rebase", "-q", "main")
    _commit(world["nw"], LISTED, "".join(["ours\n", *lines[1:]]), "edit the top")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg,
                            _hooks=_move_once(world, LISTED,
                                              text="".join([*lines[:-1], "theirs\n"])))
    assert out.next_state == "MERGED" and out.attempts == 2, out
    assert len(_events(out, "gate")) == 2 and "base_carry" not in out.close
    [lost] = _base_findings(out, LOST)
    assert "campaign diff changed" in lost["detail"]
    merged = (world["root"] / LISTED).read_text()
    assert merged.startswith("ours\n") and merged.endswith("theirs\n")


def test_a_regeneration_that_writes_something_new_regates(world):
    _commit(world["root"], LISTED, "old\n", "doc")
    pcfg = _docs_pcfg(
        world, regenerate=f"[{{path: gen.txt, cmd: 'cat {LISTED} > gen.txt'}}]")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg,
                            _hooks=_move_once(world, LISTED, text="new\n"))
    assert out.next_state == "MERGED" and out.attempts == 2, out
    assert len(_events(out, "gate")) == 2 and "base_carry" not in out.close
    [lost] = _base_findings(out, LOST)
    assert "campaign diff changed" in lost["detail"]
    assert (world["root"] / "gen.txt").read_text() == "new\n"


@pytest.mark.parametrize("own", [True, False], ids=["own", "requesters"])
def test_a_regeneration_problem_is_not_carried(world, own):
    """In a requester's worktree nothing is reset or deleted."""
    pcfg = _docs_pcfg(world)
    pcfg["merge"]["regenerate"] = [{
        "path": "gen.txt",
        "cmd": f"echo g > gen.txt; test ! -e {LISTED} || {{ echo junk > stray.txt; false; }}"}]
    prep = CL.prepare_close(world["cfg"], world["state"], pcfg)
    assert prep.outcome is None, prep.outcome
    _commit(world["root"], LISTED, "x\n", "move")
    base = G.rev_parse(world["root"])
    state = world["state"] if own else {**world["state"], "kind": "merge",
                                        "merge": {"own_worktree": False}}
    out = CL.finish_close(world["cfg"], state, pcfg, prep)
    assert out.retry and G.rev_parse(world["root"]) == base, out
    [lost] = _base_findings(out, LOST)
    assert lost["detail"].startswith("regeneration failed")
    assert (world["nw"] / "stray.txt").exists() is (not own)


@pytest.mark.parametrize("disturb", ["switched", "dirty", "mid-rebase"])
def test_a_disturbed_worktree_is_never_rebased(world, disturb):
    pcfg = _docs_pcfg(world)
    prep = CL.prepare_close(world["cfg"], world["state"], pcfg)
    head = prep.head
    if disturb == "switched":
        _git(world["nw"], "checkout", "-q", "-b", "other")
    elif disturb == "dirty":
        _git(world["root"], "config", "rebase.autoStash", "true")
        (world["nw"] / "feature.txt").write_text("editing\n")
    else:
        subprocess.run(["git", "-C", str(world["nw"]), "rebase", "--exec", "false", "HEAD~1"],
                       check=False, capture_output=True)
        assert G.rebase_in_progress(world["nw"]) and G.rev_parse(world["nw"]) == head
    _commit(world["root"], LISTED, "x\n", "move")
    out = CL.finish_close(world["cfg"], world["state"], pcfg, prep)
    assert out.retry, out
    assert G.rev_parse(world["nw"]) == head == G.rev_parse(world["root"], "nw/c1")
    [lost] = _base_findings(out, LOST)
    why = {"switched": "is on other, not nw/c1", "dirty": "uncommitted tracked changes",
           "mid-rebase": "rebase is in progress"}[disturb]
    assert why in lost["detail"]
    if disturb == "switched":
        assert G.rev_parse(world["nw"], "other") == head
    if disturb == "dirty":
        assert (world["nw"] / "feature.txt").read_text() == "editing\n"


@pytest.mark.parametrize("case", ["unbound", "branch-moved", "held"])
def test_an_eligible_move_still_passes_the_other_checks(world, monkeypatch, case):
    pcfg = _docs_pcfg(world)
    prep = CL.prepare_close(world["cfg"], world["state"], pcfg)
    if case == "unbound":
        prep = CL.replace(prep, gate_run=CL.replace(prep.gate_run, worker="box", bound=False))
    elif case == "branch-moved":
        _commit(world["nw"], "late.txt", "l\n", "late")
    else:
        monkeypatch.setattr(CL, "close_hold", lambda *a, **kw: "the base is red")
    head = G.rev_parse(world["nw"])
    _commit(world["root"], LISTED, "x\n", "move")
    base = G.rev_parse(world["root"])
    out = CL.finish_close(world["cfg"], world["state"], pcfg, prep)
    assert G.rev_parse(world["root"]) == base and G.rev_parse(world["nw"]) == head
    assert out.close is None and _base_findings(out, KEPT) == []
    assert (out.held == "the base is red") if case == "held" else out.retry
    [lost] = _base_findings(out, LOST)
    assert {"unbound": "not bound", "branch-moved": "not the gated head",
            "held": "the base is red"}[case] in lost["detail"]


def test_the_starter_config_says_the_list_keeps_a_green_close_run():
    assert "base move only in them keeps a green close gate run" in P.STARTER


def test_regate_failure_goes_to_triaging(world):
    pcfg = _pcfg(world, gates=("true", "false"))
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "TRIAGING" and out.gate_run is not None and not out.gate_run.ok
    assert [r.name for r in GT.blocking_failures(out.gate_run)] == ["g1"]
    assert G.rev_parse(world["root"]) == _git(world["root"], "rev-parse", "HEAD")
    assert not (world["root"] / "feature.txt").exists()
    assert (world["tmp"] / "data" / "agentic" / "campaigns" / world["state"]["id"] / "gates"
            / "001-g1.log").is_file()


def test_optional_gate_failure_does_not_block(world):
    pcfg = _pcfg(world, gates=("true", ("false", False)))
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "MERGED" and out.gate_run.ok


@pytest.mark.parametrize("edit", ["status: in-progress", "- [ ] feature.txt exists"])
def test_spec_not_done_goes_to_triaging_with_spec_dod(world, edit):
    pcfg = _pcfg(world)
    spec = world["nw"] / "docs" / "specs" / "0001-t.md"
    text = SPEC_DONE.replace("status: done", edit) if edit.startswith("status") \
        else SPEC_DONE.replace("- [x] feature.txt exists", edit)
    spec.write_text(text)
    _git(world["nw"], "commit", "-q", "-am", "not done")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "TRIAGING"
    assert out.synthetic_gate["name"] == "spec-dod" and out.synthetic_gate["required"]
    assert "done" in out.synthetic_gate["tail"] or "unchecked" in out.synthetic_gate["tail"]
    assert _events(out, "finding")[0]["gate"] == "spec-dod"
    assert _events(out, "gate") == []                   # no gates were run
    assert not (world["root"] / "feature.txt").exists()


def test_uncommitted_worktree_changes_are_snapshotted(world):
    pcfg = _pcfg(world)
    (world["nw"] / "extra.txt").write_text("late\n")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "MERGED"
    assert _events(out, "commit")[0]["sha"]
    assert (world["root"] / "extra.txt").exists()


def test_push_after_merge(world):
    pcfg = _pcfg(world, push_after_merge="true")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "MERGED"
    assert _git(world["origin"], "rev-parse", "main") == out.close["merged_sha"]


# ---- pr policy -------------------------------------------------------------------------

def _spy_run_all(monkeypatch, change=None):
    seen = []
    real = CL.G.run_all

    def spy(*a, **kw):
        seen.append((kw.get("local"), kw.get("bind_commit")))
        run = real(*a, **kw)
        return change(run) if change else run

    monkeypatch.setattr(CL.G, "run_all", spy)
    return seen


def test_a_merge_close_gates_a_job_bound_to_the_merged_commit(world, monkeypatch):
    """SPEC-0660: the close may gate on a worker, bound to the commit that merges."""
    seen = _spy_run_all(monkeypatch)
    out = CL.close_campaign(world["cfg"], world["state"], _pcfg(world))
    assert out.next_state == "MERGED" and seen == [(False, out.close["merged_sha"])]


@pytest.mark.parametrize("run, binds", [
    (None, True),
    ({"worker": None}, True),
    ({"worker": "box", "bound": True, "head": "a" * 40}, True),
    ({"worker": "box", "bound": False, "head": "a" * 40}, False),
    ({"worker": "box", "bound": True, "head": "0" * 40}, False),
], ids=["no-gates", "coordinator", "bound", "unbound", "other-head"])
def test_gate_binds_merge(run, binds):
    """SPEC-0670: which gate runs may stand for the merged commit."""
    gate_run = None if run is None else GT.GateRun(
        seq=1, ok=True, results=(), started_at="", duration_s=0.0, **run)
    assert CL._gate_binds_merge(gate_run, "a" * 40) is binds


def test_a_coordinator_gated_merge_records_the_head_and_no_worker(world):
    out = CL.close_campaign(world["cfg"], world["state"], _pcfg(world))
    assert out.next_state == "MERGED", out
    for close in (out.close, _events(out, "close")[0]):
        assert close["gate_head"] == close["merged_sha"] and close["gate_worker"] is None


def test_a_worker_gated_merge_records_the_worker(world, monkeypatch):
    _spy_run_all(monkeypatch, lambda r: CL.replace(r, worker="box", bound=True))
    out = CL.close_campaign(world["cfg"], world["state"], _pcfg(world))
    assert out.next_state == "MERGED", out
    for close in (out.close, _events(out, "close")[0]):
        assert close["gate_head"] == close["merged_sha"] and close["gate_worker"] == "box"


def test_a_merge_whose_worker_run_fell_back_records_no_worker(world, monkeypatch):
    """SPEC-0670: the box that was tried stays in the gate's `placement`, not on the record."""
    fell_back = GT.local_placement("transport", "dropped", worker="box")
    _spy_run_all(monkeypatch, lambda r: CL.replace(r, placement=fell_back))
    out = CL.close_campaign(world["cfg"], world["state"], _pcfg(world))
    assert out.next_state == "MERGED", out
    assert out.close["gate_worker"] is None and out.close["gate_head"] == out.close["merged_sha"]


def test_close_on_worker_false_keeps_the_merge_gates_local(world, monkeypatch):
    world["cfg"].setdefault("agentic", {})["workers"] = {"close_on_worker": False}
    seen = _spy_run_all(monkeypatch)
    out = CL.close_campaign(world["cfg"], world["state"], _pcfg(world))
    assert out.next_state == "MERGED" and seen[0][0] is True


@pytest.mark.parametrize("fields", [{"bound": False}, {"bound": True, "head": "0" * 40}],
                         ids=["unbound", "other-head"])
def test_a_worker_run_not_bound_to_the_merged_commit_never_merges(world, monkeypatch, fields):
    before = G.rev_parse(world["root"])
    _spy_run_all(monkeypatch, lambda r: CL.replace(r, worker="box", **fields))
    out = CL.close_campaign(world["cfg"], world["state"], _pcfg(world))
    assert out.next_state == "PARKED" and G.rev_parse(world["root"]) == before


def test_pr_close_regate_is_not_forced_local(world, monkeypatch):
    seen = []
    real = CL.G.run_all

    def spy(*a, **kw):
        seen.append(kw.get("local"))
        return real(*a, **kw)

    monkeypatch.setattr(CL.G, "run_all", spy)
    _fake_gh(world["tmp"], monkeypatch)
    out = CL.close_campaign(world["cfg"], world["state"], _pcfg(world, policy="pr"))
    assert out.next_state == "HANDED_OFF", out
    assert seen == [False]


def test_pr_policy_hands_off_with_body(world, monkeypatch):
    log = _fake_gh(world["tmp"], monkeypatch)
    pcfg = _pcfg(world, policy="pr")
    pcfg["merge"]["pr"]["labels"] = ["nw-agentic"]
    pcfg["worktrees"]["cleanup"] = "on_close"
    main_before = G.rev_parse(world["root"])
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "HANDED_OFF", out
    assert out.close == {"mode": "pr", "merged_sha": None, "pr_url": "https://example.test/pr/7",
                         "gates_seq": 1, "target_sha": out.close["target_sha"]}
    assert not {"gate_head", "gate_worker"} & set(out.close)          # SPEC-0670: merge only
    args = log.read_text()
    assert "--base main --head nw/c1" in args and "--label nw-agentic" in args
    assert "--draft" not in args
    assert "--title SPEC-0001: Trivial feature" in args
    assert _git(world["origin"], "rev-parse", "nw/c1")            # branch pushed
    body = (world["tmp"] / "data" / "agentic" / "campaigns" / world["state"]["id"] / "runs"
            / "pr-body.md").read_text()
    assert "Ship the feature file." in body
    assert "- [x] feature.txt exists" in body
    assert "| g0 | ok |" in body and "SPEC-0001-20261025-abcd" in body
    assert body.rstrip().endswith("🤖 Generated with [Claude Code](https://claude.com/claude-code)")
    assert not world["nw"].exists()                                  # on_close cleanup
    assert "nw/c1" in _git(world["root"], "branch", "--list", "nw/c1")   # branch kept
    assert G.rev_parse(world["root"]) == main_before                 # main untouched


def test_draft_pr_passes_draft_flag(world, monkeypatch):
    log = _fake_gh(world["tmp"], monkeypatch)
    pcfg = _pcfg(world, policy="draft-pr")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "HANDED_OFF" and out.close["mode"] == "draft-pr"
    assert not {"gate_head", "gate_worker"} & set(out.close)
    assert "--draft" in log.read_text()
    assert world["nw"].exists()                                      # on_merge: PR keeps worktree


def test_gh_failure_parks(world, monkeypatch):
    _fake_gh(world["tmp"], monkeypatch, fail=True)
    pcfg = _pcfg(world, policy="pr")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "PARKED" and out.park["reason"] == "gh_failed"
    assert "boom" in out.park["detail"] and out.park["resume_to"] == "CLOSING"


# ---- pr_body is pure ------------------------------------------------------------------

def test_pr_body_pure_and_complete(world):
    from nightwright.specmeta import sections, split_frontmatter
    fm, body = split_frontmatter(SPEC_DONE)
    a = CL.pr_body(world["state"], fm, sections(body), None)
    b = CL.pr_body(world["state"], fm, sections(body), None)
    assert a == b
    assert "(no gate run recorded)" in a and "loops: 1 · runs: 2" in a and "$1.50" in a


# ---- verify_spec_file parity -----------------------------------------------------------

def test_verify_spec_file_matches_verify_spec(tmp_path):
    specs = tmp_path / "specs"
    specs.mkdir()
    path = specs / "0001-t.md"
    path.write_text(SPEC_DONE)
    via_id = V.verify_spec({"specs_dir": str(specs)}, "SPEC-0001")
    via_path = V.verify_spec_file(path, specs_dir=specs)
    assert via_id == via_path
    assert via_path["ok"] and via_path["status"] == "done" and via_path["id"] == "SPEC-0001"
    no_dir = V.verify_spec_file(path)
    assert no_dir["ok"] and [c["status"] for c in no_dir["checks"]
                              if c["name"].startswith("epic_")] == ["skip", "skip", "skip"]
    with pytest.raises(ValueError, match="not found"):
        V.verify_spec_file(specs / "missing.md")


# ---- SPEC-0191: generated-file conflicts are regenerated, gates still re-run -------------

def test_ledger_style_conflict_is_regenerated_then_gated_and_merged(world):
    _commit(world["root"], "gen.txt", "orig\n", "gen")
    _git(world["nw"], "rebase", "-q", "main")
    _commit(world["nw"], "gen.txt", "branch\n", "branch gen")
    _commit(world["root"], "gen.txt", "main\n", "main gen")
    pcfg = _pcfg(world)
    pcfg["merge"]["regenerate"] = [{"path": "gen.txt", "cmd": "echo regenerated > gen.txt"}]
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "MERGED", out
    assert (world["root"] / "gen.txt").read_text() == "regenerated\n"
    gate_idx = [t for t, _ in out.events].index("gate")
    info = [p for t, p in out.events if t == "finding"
            and p["title"] == "generated files regenerated during rebase"]
    assert info and info[0]["severity"] == "info" and "gen.txt" in info[0]["detail"]
    assert gate_idx >= 0 and out.gate_run.ok


def test_undeclared_conflict_still_parks(world):
    pcfg = _pcfg(world)
    pcfg["merge"]["regenerate"] = [{"path": "gen.txt", "cmd": "true"}]
    _commit(world["root"], "feature.txt", "theirs\n", "conflicting base")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "PARKED" and out.park["reason"] == "rebase_conflict"


# ---- SPEC-0233: a merge request closes without a spec ------------------------------------------

def _merge_world(world):
    """The campaign becomes a merge request for `nw/c1` (adopted worktree, no spec file)."""
    head = G.rev_parse(world["nw"])
    G.git(world["nw"], "reset", "-q", "--hard", "main")             # drop the spec commit
    (world["nw"] / "feature.txt").write_text("yes\n")
    G.commit_all(world["nw"], "feature")
    st = world["state"]
    st.update(kind="merge", spec_id=None, spec=None, merge={
        "branch": "nw/c1", "head_at_request": G.rev_parse(world["nw"]), "own_worktree": False})
    (world["tmp"] / "data" / "agentic" / "campaigns" / st["id"] / "spec_at_open.md").unlink()
    return st


def test_merge_request_closes_without_a_spec_and_keeps_the_adopted_worktree(world):
    st = _merge_world(world)
    pcfg = _pcfg(world, delete_branch="true")
    out = CL.close_campaign(world["cfg"], st, pcfg)
    assert out.next_state == "MERGED", out
    assert (world["root"] / "feature.txt").exists()
    assert world["nw"].is_dir()                                      # not ours to remove
    assert "nw/c1" in _git(world["root"], "branch", "--list", "nw/c1")   # never deleted
    close = _events(out, "close")[0]
    assert close["commits_since_request"] == 0 and close["head_at_request"]


def test_merge_request_dirty_worktree_parks_without_a_commit(world):
    st = _merge_world(world)
    before = _git(world["nw"], "log", "--format=%H")
    (world["nw"] / "feature.txt").write_text("edited\n")
    out = CL.close_campaign(world["cfg"], st, _pcfg(world))
    assert out.next_state == "PARKED" and out.park["reason"] == "worktree_dirty"
    assert out.park["resume_to"] == "CLOSING" and "feature.txt" in out.park["detail"]
    assert _git(world["nw"], "log", "--format=%H") == before


@pytest.mark.parametrize("names,line", [
    (["t.py::a"], "failed: t.py::a"),
    ([f"t.py::{c}" for c in "abcdefg"],
     "failed: t.py::a, t.py::b, t.py::c, t.py::d, t.py::e and 2 more"),
])
def test_the_red_regate_detail_names_the_failed_tests_before_the_tail(names, line):
    """SPEC-0968: the tail may start with the warnings of a test that passed."""
    def result(name, **kw):
        return GT.GateResult(name, True, False, 1, False, 1.0, "x.log",
                             "t.py::fine\n  DeprecationWarning: fork\nFAILED t.py::a - x", **kw)
    run = GT.GateRun(1, False, (result("pytest", summary={"failing": names}),), "", 1.0)
    assert CL._gate_failure_detail(run, "main", "a" * 40).splitlines()[:4] == [
        "gates failed: pytest", line, "--- pytest", "t.py::fine"]
    run = GT.GateRun(1, False, (result("web", failure_lines=("a.test.ts",)), result("lint")), "", 1.0)
    assert CL._gate_failure_detail(run, "main", "a" * 40).splitlines()[:3] == [
        "gates failed: web, lint", "failed: a.test.ts", "--- web"]
    run = GT.GateRun(1, False, (result("lint"),), "", 1.0)
    assert CL._gate_failure_detail(run, "main", "a" * 40).splitlines()[1] == "--- lint"


def test_merge_request_red_regate_is_triaging_with_the_branch_left_rebased(world):
    st = _merge_world(world)
    pcfg = _pcfg(world, gates=("echo boom >&2; false",))
    out = CL.close_campaign(world["cfg"], st, pcfg)
    assert out.next_state == "TRIAGING" and not out.gate_run.ok
    assert out.gate_detail.startswith("gates failed: g0") and "boom" in out.gate_detail
    assert "branch rebased onto main" in out.gate_detail
    assert G.git(world["nw"], "merge-base", "--is-ancestor", "main", "HEAD", check=False).returncode == 0


def test_merge_request_in_progress_rebase_of_the_requester_is_parked_not_aborted(world):
    st = _merge_world(world)
    _commit(world["root"], "feature.txt", "theirs\n", "conflicting base")
    G.git(world["nw"], "rebase", "main", check=False)                # the requester's rebase
    assert (world["nw"] / ".git").exists()
    (world["nw"] / "feature.txt").write_text("resolved by hand\n")   # partly resolved
    out = CL.close_campaign(world["cfg"], st, _pcfg(world))
    assert out.next_state == "PARKED" and out.park["reason"] == "worktree_dirty"
    assert out.park["resume_to"] == "CLOSING" and "rebase in progress" in out.park["detail"]
    assert (world["nw"] / "feature.txt").read_text() == "resolved by hand\n"
    assert G.rebase_in_progress(world["nw"])


def test_merge_request_parks_when_the_adopted_worktree_left_the_branch(world):
    st = _merge_world(world)
    G.git(world["nw"], "switch", "-q", "-c", "wip")                  # the requester moved on
    wip = G.rev_parse(world["nw"])
    _commit(world["root"], "other.txt", "x\n", "base moves")
    out = CL.close_campaign(world["cfg"], st, _pcfg(world))
    assert out.next_state == "PARKED" and out.park["reason"] == "worktree_dirty"
    assert out.park["resume_to"] == "CLOSING" and "not nw/c1" in out.park["detail"]
    assert G.rev_parse(world["nw"]) == wip                           # nothing was rebased
    G.git(world["nw"], "switch", "-q", "--detach")
    out = CL.close_campaign(world["cfg"], st, _pcfg(world))
    assert out.park["reason"] == "worktree_dirty" and "detached HEAD" in out.park["detail"]


# ---- SPEC-0234: a docs-only merge request skips the gates --------------------------------------

def _docs_only_world(world, files, **cfg_kw):
    st = _merge_world(world)
    G.git(world["nw"], "reset", "-q", "--hard", "main")
    for rel, text in files.items():
        (world["nw"] / rel).parent.mkdir(parents=True, exist_ok=True)
        (world["nw"] / rel).write_text(text)
    G.commit_all(world["nw"], "docs")
    st["merge"].update(head_at_request=G.rev_parse(world["nw"]), docs_only=True)
    pcfg = _pcfg(world, gates=("echo boom >&2; false",),
                 docs_only_paths=json.dumps(["docs/design/"]), **cfg_kw)
    return st, pcfg


def test_docs_only_merge_request_merges_with_no_gate(world):
    st, pcfg = _docs_only_world(world, {"docs/design/a.md": "x\n"})
    out = CL.close_campaign(world["cfg"], st, pcfg)
    assert out.next_state == "MERGED", out
    assert (world["root"] / "docs/design/a.md").exists()
    assert _events(out, "gate") == [] and out.gate_run is None
    close = _events(out, "close")[0]
    assert close["gates_seq"] is None and close["docs_only"] is True
    assert close["gate_head"] is None and close["gate_worker"] is None


def test_docs_only_violation_parks_before_ff_merge(world, monkeypatch):
    st, pcfg = _docs_only_world(world, {"docs/design/a.md": "x\n", "src/x.py": "y\n"})
    merged = []
    monkeypatch.setattr(G, "ff_merge", lambda *a, **k: merged.append(1))
    out = CL.close_campaign(world["cfg"], st, pcfg)
    assert out.next_state == "PARKED" and merged == []
    assert out.park["reason"] == "not_docs_only" and out.park["resume_to"] == "QUEUED"
    assert "1 paths outside merge.docs_only_paths: src/x.py" in out.park["detail"]
    assert "nw queue abandon SPEC-0001-20261025-abcd --yes" in out.park["detail"]
    assert "nw queue merge nw/c1 --yes without --docs-only" in out.park["detail"]
    assert _events(out, "gate") == []


def test_docs_only_violation_lists_at_most_ten_paths(world):
    files = {f"src/m{i:02d}.py": "y\n" for i in range(12)}
    st, pcfg = _docs_only_world(world, files)
    out = CL.close_campaign(world["cfg"], st, pcfg)
    assert out.park["reason"] == "not_docs_only"
    detail = out.park["detail"]
    assert "changes 12 paths outside" in detail and "(+2 more)" in detail
    assert "src/m09.py" in detail and "src/m10.py" not in detail


def test_docs_only_close_counts_a_rename_out_of_src_as_a_violation(world):
    _commit(world["root"], "src/x.py", "print('x')\n" * 20, "add x")
    st, pcfg = _docs_only_world(world, {})
    (world["nw"] / "docs/design").mkdir(parents=True)
    G.git(world["nw"], "mv", "src/x.py", "docs/design/x.py")
    G.commit_all(world["nw"], "move")
    st["merge"]["head_at_request"] = G.rev_parse(world["nw"])
    out = CL.close_campaign(world["cfg"], st, pcfg)
    assert out.next_state == "PARKED" and out.park["reason"] == "not_docs_only"
    assert "src/x.py" in out.park["detail"] and "docs/design/x.py" not in out.park["detail"]


def test_docs_only_close_rereads_the_current_allowlist(world):
    st, _ = _docs_only_world(world, {"docs/design/a.md": "x\n"})
    pcfg = _pcfg(world, gates=("false",), docs_only_paths=json.dumps(["docs/other/"]))
    out = CL.close_campaign(world["cfg"], st, pcfg)
    assert out.next_state == "PARKED" and out.park["reason"] == "not_docs_only"
    assert "docs/design/a.md" in out.park["detail"]


@pytest.mark.parametrize("files, outside", [
    ({MATCHING: "x\n"}, None),
    ({MATCHING: "x\n", MAP_FILE: "y\n"}, MAP_FILE),
], ids=["covered", "map-file"])
def test_docs_only_close_with_a_pattern_entry(world, files, outside):    # SPEC-0992
    st, _ = _docs_only_world(world, files)
    pcfg = _pcfg(world, gates=("false",), docs_only_paths=json.dumps([PATTERN]))
    out = CL.close_campaign(world["cfg"], st, pcfg)
    assert _events(out, "gate") == []
    if outside is None:
        assert out.next_state == "MERGED", out
        assert (world["root"] / MATCHING).exists()
    else:
        assert out.next_state == "PARKED" and out.park["reason"] == "not_docs_only", out
        assert f"1 paths outside merge.docs_only_paths: {outside}." in out.park["detail"]


def test_docs_only_close_does_not_read_a_regenerate_path_as_a_pattern(world):
    st, _ = _docs_only_world(world, {"gen/a.txt": "x\n"})
    pcfg = _pcfg(world, gates=("false",), docs_only_paths=json.dumps(["docs/design/"]),
                 regenerate="[{path: 'gen/*.txt', cmd: 'true'}]")
    out = CL.close_campaign(world["cfg"], st, pcfg)
    assert out.next_state == "PARKED" and out.park["reason"] == "not_docs_only", out
    assert "1 paths outside merge.docs_only_paths: gen/a.txt." in out.park["detail"]


# ---- SPEC-0283: gh pr view ---------------------------------------------------------------

def _fake_run(monkeypatch, stdout, seen=None):
    def run(cmd, **kw):
        if seen is not None:
            seen.update(cmd=cmd, **kw)
        return subprocess.CompletedProcess(cmd, 0, stdout, "")
    monkeypatch.setattr(G, "_run", run)
    monkeypatch.setattr(G.shutil, "which", lambda n: "/bin/gh")


def test_gh_pr_view_parses_json(monkeypatch):
    out = json.dumps({"state": "MERGED", "mergedAt": "2026-10-27T10:00:00Z",
                      "mergeCommit": {"oid": "abc123"}})
    _fake_run(monkeypatch, out)
    assert G.gh_pr_view("https://github.com/x/y/pull/7") == {
        "state": "MERGED", "merged_at": "2026-10-27T10:00:00Z", "merge_sha": "abc123"}
    _fake_run(monkeypatch, json.dumps({"state": "OPEN", "mergedAt": None, "mergeCommit": None}))
    assert G.gh_pr_view("u") == {"state": "OPEN", "merged_at": None, "merge_sha": None}
    _fake_run(monkeypatch, "not json")
    with pytest.raises(G.GitError):
        G.gh_pr_view("u")


def test_gh_pr_view_missing_gh(monkeypatch):
    monkeypatch.setattr(G.shutil, "which", lambda n: None)
    with pytest.raises(G.GitError, match="gh not found"):
        G.gh_pr_view("u")


def test_gh_pr_view_uses_short_timeout(monkeypatch):
    seen = {}
    _fake_run(monkeypatch, json.dumps({"state": "OPEN"}), seen)
    G.gh_pr_view("https://github.com/x/y/pull/7")
    assert seen["timeout"] == 30 and seen["timeout"] != G._NETWORK_TIMEOUT
    assert seen["cmd"][1:4] == ["pr", "view", "https://github.com/x/y/pull/7"]


# ---- SPEC-0290: a split campaign closes without the spec guard or the spec DoD ---------------

def _split_world(world, *, original_status="superseded"):
    """The campaign becomes a split of SPEC-0001 into SPEC-0002 and SPEC-0003, both written and
    committed on the branch, the original superseded by part 1."""
    wt = world["nw"]
    G.git(wt, "reset", "-q", "--hard", "main")
    sup = "status: superseded\nsuperseded_by: SPEC-0002" if original_status == "superseded" \
        else f"status: {original_status}"
    _commit(wt, "docs/specs/0001-t.md", SPEC_DONE.replace("status: done", sup), "supersede")
    parts = []
    for n, (num, dep) in enumerate([(2, None), (3, "SPEC-0002")], 1):
        extra = "supersedes: [SPEC-0001]" + (f"\ndepends_on: [{dep}]" if dep else "")
        text = SPEC_DONE.replace("SPEC-0001", f"SPEC-{num:04d}").replace(
            "status: done", f"status: accepted\n{extra}").replace("- [x]", "- [ ]")
        rel = f"docs/specs/{num:04d}-p{n}.md"
        _commit(wt, rel, text, f"part {n}")
        parts.append({"title": f"P{n}", "scope": "s", "number": num, "rel_path": rel,
                      "spec_id": f"SPEC-{num:04d}"})
    st = world["state"]
    st.update(kind="split", split={"original": "SPEC-0001",
                                   "original_rel": "docs/specs/0001-t.md", "review_sha": "x",
                                   "parts": parts})
    st["spec"] = {"rel_path": "docs/specs/0002-p1.md", "internal": True}   # rewritten: not trusted
    return st


def test_split_check_passes_for_a_finalized_split(world):
    st = _split_world(world)
    assert CL.split_check(world["nw"], st) == []


def test_split_check_missing_part_fails(world):
    st = _split_world(world)
    (world["nw"] / "docs/specs/0003-p2.md").unlink()
    assert CL.split_check(world["nw"], st) == ["part 2 (P2): spec file missing"]
    _commit(world["nw"], "x.txt", "x\n", "commit the deletion")
    out = CL.prepare_close(world["cfg"], st, _pcfg(world)).outcome
    assert out.next_state == "PARKED"
    assert out.park["reason"] == "spec_write_failed" and out.park["resume_to"] == "SPEC_WRITING"
    assert "part 2 (P2): spec file missing" in out.park["detail"]
    assert [e for t, e in out.events if t == "finding"][0]["gate"] == "split-check"


def test_split_check_original_not_superseded_fails(world):
    st = _split_world(world, original_status="accepted")
    (problem,) = CL.split_check(world["nw"], st)
    assert "original SPEC-0001 is 'accepted'" in problem and "superseded by SPEC-0002" in problem


def test_split_check_broken_chain_fails(world):
    st = _split_world(world)
    path = world["nw"] / "docs/specs/0003-p2.md"
    path.write_text(path.read_text().replace("depends_on: [SPEC-0002]", "depends_on: [SPEC-0009]"))
    (problem,) = CL.split_check(world["nw"], st)
    assert problem.startswith("part 2 SPEC-0003: depends_on is")


def test_split_skips_spec_guard(world):
    st = _split_world(world)
    # the original is superseded (not `done`) and differs from spec_at_open.md: for an ordinary
    # campaign the spec DoD and the drift guard would send it back to TRIAGING
    pcfg = _pcfg(world)
    out = CL.close_campaign(world["cfg"], st, pcfg)
    assert out.next_state == "MERGED", out
    assert (world["root"] / "docs/specs/0003-p2.md").exists()
    assert not [t for t, _ in out.events if t == "spec_drift"]
    st2 = dict(st, kind="implement")
    assert CL._is_spec_less(st) and not CL._is_spec_less(st2)


def test_renamed_spec_is_what_close_checks(world):
    wt = world["nw"]
    src = "docs/specs/0001-t.md"
    dest = "docs/specs/0002-t.md"
    st = world["state"]
    assert CL.follow_renamed_spec(wt, src) is None          # the file is still there
    _git(wt, "mv", src, dest)
    _git(wt, "commit", "-q", "-m", "renumber the spec")
    assert CL.spec_guard(world["cfg"], st)[0] is False      # the old path is gone
    assert CL.adopt_renamed_spec(st, wt) == dest
    assert st["spec"]["rel_path"] == dest and st["spec_id"] == "SPEC-0001"
    text = (wt / dest).read_text()
    (wt / dest).write_text(text.replace("id: SPEC-0001", "id: SPEC-0002", 1))
    ok, gate, _ev = CL.spec_guard(world["cfg"], st)
    assert ok and gate is None


def _rename(wt, src, dest, msg="renumber the spec"):
    _git(wt, "mv", src, dest)
    _git(wt, "commit", "-q", "-m", msg)


def test_rename_destination_guard_ignores_only_the_id(world):
    wt = world["nw"]
    st = world["state"]
    dest = "docs/specs/0002-t.md"
    _rename(wt, "docs/specs/0001-t.md", dest)
    assert CL.adopt_renamed_spec(st, wt) == dest
    text = (wt / dest).read_text()
    renumbered = text.replace("id: SPEC-0001", "id: SPEC-0002", 1)
    (wt / dest).write_text(renumbered)
    ok, gate, _ev = CL.spec_guard(world["cfg"], st)
    assert ok and gate is None                               # the id alone may change
    (wt / dest).write_text(renumbered.replace("feature.txt exists", "feature.txt is big", 1))
    ok, gate, _ev = CL.spec_guard(world["cfg"], st)
    assert not ok and gate["name"] == "spec-changed"         # any other edit still fails
    assert "feature.txt is big" in gate["tail"]


def test_newest_rename_with_a_live_destination_wins(world):
    wt = world["nw"]
    src = "docs/specs/0001-t.md"
    _rename(wt, src, "docs/specs/0002-t.md", "first renumber")
    # a second file that is renamed from the same path: put the source back, rename again
    _git(wt, "checkout", "-q", "HEAD~1", "--", src)
    _git(wt, "commit", "-q", "-m", "restore the source")
    _rename(wt, src, "docs/specs/0003-t.md", "second renumber")
    assert CL.follow_renamed_spec(wt, src) == "docs/specs/0003-t.md"
    (wt / "docs/specs/0003-t.md").unlink()                   # newest destination is gone
    assert CL.follow_renamed_spec(wt, src) == "docs/specs/0002-t.md"
    (wt / "docs/specs/0002-t.md").unlink()                   # none left
    assert CL.follow_renamed_spec(wt, src) is None


def test_rename_chain_fails_closed(world):
    wt = world["nw"]
    src = "docs/specs/0001-t.md"
    _rename(wt, src, "docs/specs/0002-t.md", "A to B")
    _rename(wt, "docs/specs/0002-t.md", "docs/specs/0003-t.md", "B to C")
    assert CL.follow_renamed_spec(wt, src) is None
    assert CL.adopt_renamed_spec(world["state"], wt) is None
    assert world["state"]["spec"]["rel_path"] == src
    ok, gate, _ev = CL.spec_guard(world["cfg"], world["state"])
    assert not ok and gate["name"] == "spec-changed"


# ---- SPEC-0316: the branch's gate timeouts reach the close-time re-gate -------------------

def _slow_yaml(timeout_s):
    return ("schema: nw.project.v1\nbase: main\ngates:\n"
            f"  - {{name: slow, cmd: 'sleep 2', timeout_s: {timeout_s}, required: true}}\n"
            "merge:\n  policy: merge\n")


def _gate_limit_findings(out):
    return [p for p in _events(out, "finding") if p["gate"] == "gate-limits"]


@pytest.mark.integration
def test_branch_raised_gate_timeout_passes_the_regate_after_a_rebase(world):
    (world["root"] / ".nw" / "project.yaml").write_text(_slow_yaml(1))
    _git(world["root"], "commit", "-q", "-am", "slow gate, tight limit")
    pcfg = P.load_project_config(world["root"] / ".nw" / "project.yaml")
    _git(world["nw"], "rebase", "-q", "main")                 # branch now carries main's yaml
    (world["nw"] / ".nw" / "project.yaml").write_text(_slow_yaml(30))
    _git(world["nw"], "commit", "-q", "-am", "raise the gate timeout")
    _commit(world["root"], "other.txt", "o\n", "base moves")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "MERGED", out
    (finding,) = _gate_limit_findings(out)
    assert finding["severity"] == "info" and "slow: 1s -> 30s" in finding["detail"]


def test_unraised_gate_timeout_still_times_out_with_no_finding(world):
    (world["root"] / ".nw" / "project.yaml").write_text(_slow_yaml(1))
    _git(world["root"], "commit", "-q", "-am", "slow gate, tight limit")
    pcfg = P.load_project_config(world["root"] / ".nw" / "project.yaml")
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "TRIAGING" and out.gate_run.results[0].timed_out
    assert _gate_limit_findings(out) == []


# ---- SPEC-0491: cadence merge hook -----------------------------------------------------

def _cadence_state(world):
    from nightwright.agentic import cadence as CAD
    path = CAD.state_path(world["cfg"], "demo")
    return json.loads(path.read_text()) if path.exists() else None


def _cad_pcfg(world, **kw):
    pcfg = _pcfg(world, **kw)
    pcfg["cadence"] = [{"name": "full", "cmd": "exit 0", "every_n_merges": 5,
                        "on_paths": ["docs/specs/**"]},
                       {"name": "src", "cmd": "exit 0", "on_paths": ["nothing/**"]}]
    return pcfg


def test_merge_counts_once_and_records_matching_first_commit_path(world):
    out = CL.close_campaign(world["cfg"], world["state"], _cad_pcfg(world))
    assert out.next_state == "MERGED", out
    jobs = _cadence_state(world)["jobs"]
    assert jobs["full"]["merges_since"] == 1
    assert jobs["full"]["paths_hit"] == ["docs/specs/0001-t.md"]      # feature.txt: no match
    assert jobs["src"]["merges_since"] == 1 and jobs["src"]["paths_hit"] == []
    assert not [f for t, f in out.events if t == "finding"]


def test_a_green_close_gate_counts_as_the_cadence_run_of_its_command(world, monkeypatch):
    """SPEC-0714: only a job with the command of a green close gate, and never one that an open
    red episode waits on."""
    from nightwright.agentic import redmain as RM
    monkeypatch.setattr(RM, "waits_on", lambda cfg, project, source: source == "cadence:awaited")
    pcfg = _cad_pcfg(world)
    cmd = pcfg["gates"][0]["cmd"]
    pcfg["cadence"] = [{"name": n, "cmd": c, "every_n_merges": 5}
                       for n, c in (("same", cmd), ("other", "exit 0 "), ("awaited", cmd))]
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "MERGED", out
    jobs = _cadence_state(world)["jobs"]
    assert jobs["same"]["merges_since"] == 0 and jobs["same"]["last_ok"] is True
    assert jobs["same"]["last_green_sha"] == out.close["merged_sha"]
    for name in ("other", "awaited"):
        assert jobs[name]["merges_since"] == 1 and not jobs[name].get("last_green_sha")


def test_a_flaky_test_does_not_stop_a_close_and_is_recorded(world):
    """SPEC-0714: the failing id passes its one rerun: the campaign merges, the id is on record."""
    from nightwright.agentic import flaky as FL
    pcfg = _pcfg(world)
    pcfg["gates"] = [{"name": "t", "required": True, "rerun_failing": True, "parallel": "s",
                      "results": {"format": "pytest"}, "retry_cmd": "true {failing}",
                      "cmd": "echo FAILED t.py::a; echo '1 failed, 2 passed in 1.00s'; exit 1"}]
    out = CL.close_campaign(world["cfg"], world["state"], pcfg)
    assert out.next_state == "MERGED", out
    (gate,) = [p for t, p in out.events if t == "gate"]
    assert gate["results"][0]["flaky"] == ["t.py::a"] and len(gate["results"][0]["attempts"]) == 2
    assert ("flaky_recorded", {"ids": ["t.py::a"], "source": "rerun"}) in out.events
    assert "t.py::a" in FL.lookup(world["cfg"], "demo", ["t.py::a"])


def test_no_cadence_means_no_state_file(world):
    out = CL.close_campaign(world["cfg"], world["state"], _pcfg(world))
    assert out.next_state == "MERGED" and _cadence_state(world) is None


def test_pr_close_does_not_count(world, monkeypatch):
    _fake_gh(world["tmp"], monkeypatch)
    out = CL.close_campaign(world["cfg"], world["state"], _cad_pcfg(world, policy="pr"))
    assert out.next_state == "HANDED_OFF" and _cadence_state(world) is None


def test_diff_giterror_appends_unknown_marker_and_still_counts(world, monkeypatch):
    seen = []

    def boom(root, *a, **kw):
        seen.append(root)
        raise G.GitError(["git", "diff"], 1, "bad range")

    monkeypatch.setattr(CL.git, "changed_files", boom)
    out = CL.close_campaign(world["cfg"], world["state"], _cad_pcfg(world))
    assert out.next_state == "MERGED"
    assert seen == [world["root"]] or [str(s) for s in seen] == [str(world["root"])]
    jobs = _cadence_state(world)["jobs"]
    assert jobs["full"]["paths_hit"] == ["*"] and jobs["full"]["merges_since"] == 1
    assert jobs["src"]["paths_hit"] == ["*"]


def test_raising_record_merge_leaves_the_close_merged_with_a_finding(world, monkeypatch):
    from nightwright.agentic import cadence as CAD
    out = CL.close_campaign(world["cfg"], world["state"], _cad_pcfg(world))
    assert _cadence_state(world)["jobs"]["full"]["merges_since"] == 1
    # a second close that fails to record
    wt2 = world["tmp"] / "wts" / "c2"
    G.worktree_add(world["root"], wt2, "nw/c2", "main")
    _commit(wt2, "more.txt", "m\n", "more")
    st2 = json.loads(json.dumps(world["state"]))
    st2["id"] = "SPEC-0001-20261025-ffff"
    st2["repo"].update(branch="nw/c2", worktree=str(wt2))
    cdir = world["tmp"] / "data" / "agentic" / "campaigns" / st2["id"]
    cdir.mkdir(parents=True)
    (cdir / "spec_at_open.md").write_text(
        (world["tmp"] / "data" / "agentic" / "campaigns" / world["state"]["id"]
         / "spec_at_open.md").read_text())

    def boom(*a, **kw):
        raise OSError("disk gone")

    monkeypatch.setattr(CAD, "record_merge", boom)
    out2 = CL.close_campaign(world["cfg"], st2, _cad_pcfg(world))
    assert out2.next_state == "MERGED", out2
    finds = [f for t, f in out2.events if t == "finding"]
    assert [f["title"] for f in finds] == ["cadence merge not recorded"]
    assert finds[0]["gate"] == "cadence" and finds[0]["severity"] == "minor"
    assert _cadence_state(world)["jobs"]["full"]["merges_since"] == 1


# ---- children in other repos (SPEC-0819) -------------------------------------------------------

def _far_epic(tmp_path, *, child="done", remainder=False):
    store = Store(tmp_path / "far")
    plan = "## Test plan\n\nt\n"
    store.spec("SPEC-0001", kind="epic", status="done", body=plan)
    store.spec("SPEC-0002", where=store.board / "docs" / "specs", status=child,
               parent="Meta-Tools/SPEC-0001",
               body="## Split remainders\n\n- Later — the rest\n" if remainder else "")
    return store


def _dod(store, cfg):
    return CL.spec_dod(store.repo, "docs/specs/0001-s.md", None, (), cfg)


@pytest.mark.parametrize("kw, check", [
    ({"child": "accepted"}, "epic_children: unfinished children: boardwright/SPEC-0002=accepted"),
    ({"remainder": True}, "epic_remainders: open remainders: boardwright/SPEC-0002"),
])
def test_spec_dod_counts_other_repos(tmp_path, kw, check):
    store = _far_epic(tmp_path, **kw)
    ok, gate = _dod(store, store.cfg)
    assert not ok and gate["name"] == "spec-dod" and check in gate["tail"]
    assert "epic_repos" not in gate["tail"]
    assert _dod(store, None) == (True, None)          # without a config, same-repo only


def test_spec_dod_names_unreadable_projects_only_when_it_fails(tmp_path):
    store = _far_epic(tmp_path)
    for name in ("gone", "lost"):
        store.cfg["outbox_targets"][name] = {"repo_path": str(tmp_path / name)}
    assert _dod(store, store.cfg) == (True, None)
    store.spec("SPEC-0003", status="accepted", parent="SPEC-0001")
    ok, gate = _dod(store, store.cfg)
    assert not ok and "epic_repos: could not read: gone, lost" in gate["tail"]


def test_close_passes_its_config_to_spec_dod(world, monkeypatch):
    seen = []

    def stub(*args):
        seen.append(args)
        return False, CL._dod_gate(["stop here"])

    monkeypatch.setattr(CL, "spec_dod", stub)
    out = CL.close_campaign(world["cfg"], world["state"], _pcfg(world))
    assert out.next_state == "TRIAGING"
    assert len(seen) == 1 and seen[0][4] is world["cfg"]
