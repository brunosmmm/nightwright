"""SPEC-0359: a close gate with `reuse_from` reuses the last green loop result when the rebase is
clean (rules R1-R7), and only a merged reused close moves the sentinel's counter."""
import datetime as dt
import json
import threading

import pytest

from test_agentic_close import _commit, _events, _git, _git_env, _pcfg, world  # noqa: F401
from nightwright.agentic import close as CL
from nightwright.agentic import gitops as git
from nightwright.agentic import schemas as SC
from nightwright.agentic import sentinel as SN

pytestmark = pytest.mark.integration

PROJECT = "demo"
_REAL_AFFECTED = CL._affected


def _ago(seconds):
    return (dt.datetime.now().astimezone() - dt.timedelta(seconds=seconds)).isoformat(
        timespec="seconds")


def _green_loop(head, *, tests=("tests/test_feature.py", "tests/test_agentic_project.py"),
                full=False, report_head=None, started_at=None):
    report = {"head_sha": report_head or head, "tests": list(tests), "full": full,
              "reason": "affected"}
    return {"gate_seq": 3, "ok": True, "started_at": started_at or _ago(60), "duration_s": 1.0,
            "head": head, "tree": "t",
            "results": [{"name": "pytest-affected", "ok": True, "required": True,
                         "report": report}]}


FAKE_TESTS = {"feature.txt": ["tests/test_feature.py"], "other.txt": ["tests/test_other.py"]}
FAKE_FULL = {"pyproject.toml"}


@pytest.fixture
def rw(world, monkeypatch):
    """`world` plus: the branch tip gated green by `pytest-affected`, an unrelated commit on main,
    a close config whose `pytest` gate reuses the loop gate, and a fake `affected_tests.py`."""
    g0 = git.rev_parse(world["nw"])
    _commit(world["root"], "other.txt", "main\n", "unrelated main change")
    marker = world["tmp"] / "pytest-ran"
    pcfg = _pcfg(world)
    pcfg["gates"] = [
        {"name": "pytest-affected", "cmd": "true", "when": "loop", "required": True,
         "timeout_s": 30},
        {"name": "lint", "cmd": "true", "when": "close", "required": True, "timeout_s": 30},
        {"name": "pytest", "cmd": f"touch {marker}", "when": "close", "required": True,
         "timeout_s": 30, "reuse_from": "pytest-affected"},
    ]
    state = dict(world["state"], last_green_loop=_green_loop(g0))
    closures = {"tests/test_feature.py": ["tests/test_feature.py", "src/feature.py"],
                "tests/test_other.py": ["tests/test_other.py", "src/other.py"]}
    calls = []

    def fake(worktree, changed, *, closure=False):
        calls.append((tuple(changed), closure))
        if any(p in FAKE_FULL for p in changed):
            return {"full": True, "tests": [], "reason": "full trigger", "closure": None}
        tests = sorted({t for p in changed for t in FAKE_TESTS.get(p, [])})
        rec = {"full": False, "tests": tests, "reason": "fake selection"}
        if closure:
            rec["closure"] = sorted({f for t in tests for f in closures.get(t, [t])})
        return rec

    monkeypatch.setattr(CL, "_affected", fake)
    monkeypatch.delenv("NW_CLOSE_FULL", raising=False)
    return {**world, "g0": g0, "marker": marker, "pcfg": pcfg, "state": state,
            "closure": closures, "calls": calls}


def _declined(out, gate="pytest"):
    evs = [e for e in _events(out, "gate.reuse_declined") if e["gate"] == gate]
    assert len(evs) == 1, out.events
    return evs[0]["rule"], evs[0]["detail"]


def _state_file(rw):
    return SN.state_path(rw["cfg"], PROJECT)


# ---- the clean rebase ----------------------------------------------------------------------

def test_clean_rebase_reuses_the_loop_green(rw):
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    assert out.outcome is None
    assert not rw["marker"].exists(), "the reused gate did not run"
    assert [r.name for r in out.gate_run.results] == ["lint"]
    assert out.gate_run.reused == ("pytest",)
    (ev,) = _events(out, "gate.reused")
    assert all(k in ev for k in SC.EVENT_KEYS["gate.reused"])
    assert ev["gate"] == "pytest" and ev["from_gate"] == "pytest-affected"
    assert ev["from_gate_seq"] == 3 and ev["gated_head"] == rw["g0"]
    assert ev["close_head"] == out.head and ev["target_sha"] == out.target_sha
    assert ev["delta_count"] == 1 and ev["selection_count"] == 1
    assert ev["rules"] == {r: True for r in CL.REUSE_RULES}
    assert ev["full_source"] is False and ev["selection_reason"] == "fake selection"
    assert _events(out, "gate.reuse_declined") == []
    (gate,) = _events(out, "gate")
    assert gate["reused"] == ["pytest"]
    # evidence only: nothing counted before a merge
    assert SN.read(rw["cfg"], PROJECT)["reuses_since_green"] == 0


def test_gate_without_reuse_from_is_untouched(rw):
    rw["pcfg"]["gates"][2].pop("reuse_from")
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    assert rw["marker"].exists()
    assert _events(out, "gate.reused") == _events(out, "gate.reuse_declined") == []


# ---- one decline per rule ------------------------------------------------------------------

def _overdue(rw):
    SN._write(_state_file(rw), {**SN.empty_state(), "reuses_since_green": 1,
                                "suspects": [{"campaign": "c0", "merge_sha": "a" * 40}],
                                "due_since": _ago(3 * 86400)})


def _red(rw):
    SN._write(_state_file(rw), {**SN.empty_state(), "force_full_close": True})


def _corrupt(rw):
    _state_file(rw).parent.mkdir(parents=True, exist_ok=True)
    _state_file(rw).write_text("{not json")


def _fix_commit(rw):
    _commit(rw["nw"], "feature.txt", "fixed\n", "fix after green")


def _rebase_changes_branch_file(rw):
    _commit(rw["root"], "lines.txt", "".join(f"{i}\n" for i in range(1, 10)), "lines")
    _git(rw["nw"], "rebase", "-q", "main")
    _commit(rw["nw"], "lines.txt", "one\n" + "".join(f"{i}\n" for i in range(2, 10)), "b line1")
    rw["state"]["last_green_loop"] = _green_loop(git.rev_parse(rw["nw"]))
    _commit(rw["root"], "lines.txt", "".join(f"{i}\n" for i in range(1, 9)) + "nine\n",
            "main line9")


CASES = {
    "force_full": ("R1", "force_full", lambda rw, mp: rw["pcfg"]["close"].update(force_full=True)),
    "env": ("R1", "NW_CLOSE_FULL", lambda rw, mp: mp.setenv("NW_CLOSE_FULL", "1")),
    "pr_policy": ("R1", "policy", lambda rw, mp: rw["pcfg"]["merge"].update(policy="pr")),
    "unreadable": ("R1", "unreadable", lambda rw, mp: _corrupt(rw)),
    "overdue": ("R1", "overdue", lambda rw, mp: _overdue(rw)),
    "red_sentinel": ("R1", "force_full_close", lambda rw, mp: _red(rw)),
    "no_green": ("R2", "no green", lambda rw, mp: rw["state"].pop("last_green_loop")),
    "stale_green": ("R2", "is not the gated head", lambda rw, mp: rw["state"].update(
        last_green_loop=_green_loop(rw["g0"], report_head="b" * 40))),
    "invalid_g": ("R2", "not a valid commit", lambda rw, mp: rw["state"].update(
        last_green_loop=_green_loop("c" * 40))),
    "fix_commit": ("R3", "feature.txt", lambda rw, mp: _fix_commit(rw)),
    "rebase_changed_branch_file": ("R3", "lines.txt",
                                   lambda rw, mp: _rebase_changes_branch_file(rw)),
    "pyproject": ("R4", "full suite", lambda rw, mp: _commit(rw["root"], "pyproject.toml",
                                                             "[x]\n", "py")),
    "nw_config": ("R4", ".nw/extra.yaml", lambda rw, mp: _commit(rw["root"], ".nw/extra.yaml",
                                                                 "x: 1\n", "nw")),
    "grown": ("R5", "tests/test_feature.py", lambda rw, mp: rw["state"].update(
        last_green_loop=_green_loop(rw["g0"], tests=["tests/test_agentic_project.py"]))),
    "branch_test_reads_main": ("R6", "other.txt", lambda rw, mp: rw["closure"].update(
        {"tests/test_feature.py": ["tests/test_feature.py", "other.txt"]})),
    "main_test_reads_branch": ("R6", "feature.txt", lambda rw, mp: rw["closure"].update(
        {"tests/test_other.py": ["tests/test_other.py", "feature.txt"]})),
    "old": ("R7", "old", lambda rw, mp: rw["state"].update(
        last_green_loop=_green_loop(rw["g0"], started_at=_ago(2 * 86400)))),
    "large": ("R7", "paths differ", lambda rw, mp: rw["pcfg"]["close"].update(
        reuse_max_delta=0)),
}


@pytest.mark.parametrize("case", sorted(CASES))
def test_each_failing_rule_declines_and_the_gate_runs(rw, monkeypatch, case):
    rule, needle, setup = CASES[case]
    setup(rw, monkeypatch)
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    assert out.outcome is None, out.events
    got_rule, detail = _declined(out)
    assert got_rule == rule and needle in detail, (got_rule, detail)
    assert rw["marker"].exists(), "a declined gate runs"
    assert _events(out, "gate.reused") == [] and out.gate_run.reused == ()


def test_merge_request_declines_with_r1(rw):
    st = dict(rw["state"], kind="merge", merge={"own_worktree": True})
    out = CL.prepare_close(rw["cfg"], st, rw["pcfg"])
    assert _declined(out)[0] == "R1" and rw["marker"].exists()


# ---- tool errors fail closed ---------------------------------------------------------------

STUB = """import sys, time, json
if "--closure" in sys.argv:
    {closure}
print(json.dumps({{"full": False, "tests": [], "reason": "stub"}}))
"""


def _base_tool(rw, source):
    """Put a real selection tool into the base the branch was gated on (so it is in neither
    `B` nor `D`): commit it on main, rebase the branch, gate that head, then move main on."""
    _commit(rw["root"], CL.AFFECTED_TOOL, source, "stub selection tool")
    _git(rw["nw"], "rebase", "-q", "main")
    rw["state"]["last_green_loop"] = _green_loop(git.rev_parse(rw["nw"]))
    _commit(rw["root"], "other.txt", "main again\n", "another unrelated main change")


@pytest.mark.parametrize("closure,needle", [("sys.exit(3)", "exited 3"),
                                            ("time.sleep(5)", "timed out")])
def test_affected_tool_error_or_timeout_declines_with_r6(rw, monkeypatch, closure, needle):
    monkeypatch.setattr(CL, "_affected", _REAL_AFFECTED)
    monkeypatch.setattr(CL, "AFFECTED_TIMEOUT_S", 1)
    _base_tool(rw, STUB.format(closure=closure))
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    rule, detail = _declined(out)
    assert rule == "R6" and needle in detail, detail
    assert rw["marker"].exists()


def test_missing_tool_declines_with_r4(rw, monkeypatch):
    monkeypatch.setattr(CL, "_affected", _REAL_AFFECTED)
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    rule, detail = _declined(out)
    assert rule == "R4" and "not found" in detail


# the R4 call selects for main's delta (other.txt), the R5 call for the branch (feature.txt)
PER_CALL = """import sys, time, json
argv = sys.argv[1:]
if "--closure" not in argv and "--changed=other.txt" in argv:
    {r4}
if "--closure" not in argv and "--changed=feature.txt" in argv:
    {r5}
print(json.dumps({{"full": False, "tests": [], "reason": "stub", "closure": []}}))
"""


@pytest.mark.parametrize("r4,r5,rule,needle", [
    ("sys.exit(4)", "pass", "R4", "exited 4"),
    ("time.sleep(5)", "pass", "R4", "timed out"),
    ("print('not json'); sys.exit(0)", "pass", "R4", "no JSON report"),
    ("pass", "sys.exit(5)", "R5", "exited 5"),
    ("pass", "time.sleep(5)", "R5", "timed out"),
    ("pass", "print('{oops'); sys.exit(0)", "R5", "no JSON report"),
])
def test_tool_error_on_the_r4_or_r5_call_declines_with_that_rule(rw, monkeypatch, r4, r5,
                                                                 rule, needle):
    monkeypatch.setattr(CL, "_affected", _REAL_AFFECTED)
    monkeypatch.setattr(CL, "AFFECTED_TIMEOUT_S", 1)
    _base_tool(rw, PER_CALL.format(r4=r4, r5=r5))
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    got, detail = _declined(out)
    assert got == rule and needle in detail, (got, detail)
    assert rw["marker"].exists()


def test_the_real_stub_tool_reuses_when_every_call_succeeds(rw, monkeypatch):
    """Control for the per-call cases: the same stub with no failure reuses."""
    monkeypatch.setattr(CL, "_affected", _REAL_AFFECTED)
    _base_tool(rw, PER_CALL.format(r4="pass", r5="pass"))
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    assert _events(out, "gate.reuse_declined") == [], out.events
    assert out.gate_run.reused == ("pytest",) and not rw["marker"].exists()


def test_git_diff_error_declines_with_r3(rw, monkeypatch):
    def boom(*a, **k):
        raise git.GitError(["git", "diff"], 128, "fatal: bad object")
    monkeypatch.setattr(git, "changed_files", boom)
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    rule, detail = _declined(out)
    assert rule == "R3" and "bad object" in detail
    assert rw["marker"].exists()


def test_unexpected_error_in_the_rules_declines_with_r1(rw, monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("kaboom")
    monkeypatch.setattr(SN, "reuse_blocker", boom)
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    rule, detail = _declined(out)
    assert rule == "R1" and "reuse check failed" in detail and "kaboom" in detail
    assert rw["marker"].exists() and out.gate_run.reused == ()


# ---- the branch does not judge its own reuse -----------------------------------------------

def _branch_edits(rw, path, text="# edited by the branch\n"):
    _commit(rw["nw"], path, text, f"branch edits {path}")
    rw["state"]["last_green_loop"] = _green_loop(git.rev_parse(rw["nw"]))


@pytest.mark.parametrize("where", ["branch", "main"])
def test_a_change_to_the_selector_declines_with_r4_and_runs_the_full_gate(rw, where):
    if where == "branch":
        _branch_edits(rw, CL.AFFECTED_TOOL)
    else:
        _commit(rw["root"], CL.AFFECTED_TOOL, "# edited on main\n", "main edits the selector")
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    assert out.outcome is None, out.events
    rule, detail = _declined(out)
    assert rule == "R4" and "reuse tooling" in detail and CL.AFFECTED_TOOL in detail
    assert rw["marker"].exists(), "the full gate runs"
    assert [r.name for r in out.gate_run.results] == ["lint", "pytest"]
    assert rw["calls"] == [], "the edited selector was never asked"


def test_a_tool_the_loop_gate_runs_counts_as_reuse_tooling(rw):
    rw["pcfg"]["gates"][0]["cmd"] = "python3 tools/run_selected.py --run pytest"
    _branch_edits(rw, "tools/run_selected.py")
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    rule, detail = _declined(out)
    assert rule == "R4" and "tools/run_selected.py" in detail
    assert rw["marker"].exists()


def test_a_tool_no_gate_runs_does_not_block_reuse(rw):
    _branch_edits(rw, "tools/unrelated_helper.py")
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    assert _events(out, "gate.reuse_declined") == [], out.events
    assert out.gate_run.reused == ("pytest",)


# ---- a red full close run pins the gate to full runs for the campaign -----------------------

def test_red_full_close_blocks_reuse_after_a_retry_gate_loop_green(rw, monkeypatch):
    """A close that declined reuse runs the full `pytest` gate red (TRIAGING). The triager
    answers retry_gate, `pytest-affected` goes green again at the rebased head H, and the next
    close must still run `pytest` (R2), until a full run of it is green."""
    gates = rw["pcfg"]["gates"]
    gates[2]["cmd"] = f"touch {rw['marker']}; false"
    monkeypatch.setenv("NW_CLOSE_FULL", "1")           # the first close declines (any reason)
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    assert out.outcome is not None and out.outcome.next_state == "TRIAGING"
    assert rw["marker"].exists()
    state = dict(rw["state"])
    CL.note_close_gates(state, out.outcome.gate_run)
    head = git.rev_parse(rw["nw"])
    assert state["close_red"] == {"pytest": {"head": head, "gate_seq": out.outcome.gate_run.seq}}
    # retry_gate: the loop gate reruns green on the already-rebased tree
    state["last_green_loop"] = _green_loop(head)
    monkeypatch.delenv("NW_CLOSE_FULL")
    gates[2]["cmd"] = f"touch {rw['marker']}"
    rw["marker"].unlink()
    out = CL.prepare_close(rw["cfg"], state, rw["pcfg"])
    rule, detail = _declined(out)
    assert rule == "R2" and "was red" in detail
    assert rw["marker"].exists(), "the full pytest gate ran"
    assert _events(out, "gate.reused") == []
    # that green full run lifts the pin: a later clean close may reuse again
    CL.note_close_gates(state, out.gate_run)
    assert state["close_red"] is None
    rw["marker"].unlink()
    out = CL.prepare_close(rw["cfg"], state, rw["pcfg"])
    assert out.gate_run.reused == ("pytest",) and not rw["marker"].exists()


def test_note_close_gates_ignores_interrupted_results():
    from dataclasses import replace
    from nightwright.agentic import gates as G
    red = G.GateResult("pytest", True, False, 1, False, 0.1, "gates/004-pytest.log", "")
    run = G.GateRun(4, False, (red,), "2026-11-01T00:00:00", 0.1, head="h")
    state = {}
    CL.note_close_gates(state, run)
    assert state["close_red"] == {"pytest": {"head": "h", "gate_seq": 4}}
    cut = replace(run, seq=5, ok=True, results=(replace(red, ok=True, interrupted=True),))
    CL.note_close_gates(state, cut)
    assert "pytest" in state["close_red"], "an interrupted run proves nothing"
    CL.note_close_gates(state, None)
    assert "pytest" in state["close_red"]


# ---- the counter moves only on a merged reused close ---------------------------------------

def test_reused_close_that_merges_counts_once(rw):
    out = CL.close_campaign(rw["cfg"], rw["state"], rw["pcfg"])
    assert out.next_state == "MERGED", out
    assert out.close["reused"] == ["pytest"]
    st = SN.read(rw["cfg"], PROJECT)
    assert st["reuses_since_green"] == 1
    assert st["suspects"] == [{"campaign": rw["state"]["id"],
                               "merge_sha": out.close["merged_sha"]}]


def test_retried_prepare_then_merge_counts_once(rw):
    moved = []

    def move_base():
        if not moved:
            moved.append(_commit(rw["root"], "late.txt", "late\n", "base moves"))

    out = CL.close_campaign(rw["cfg"], rw["state"], rw["pcfg"],
                            _hooks={"before_merge": move_base})
    assert out.next_state == "MERGED" and out.attempts == 2, out
    assert len(_events(out, "gate.reused")) == 2           # evidence from both prepares
    st = SN.read(rw["cfg"], PROJECT)
    assert st["reuses_since_green"] == 1 and len(st["suspects"]) == 1


def test_parked_closes_leave_the_counter_alone(rw):
    (rw["root"] / "README.md").write_text("dirty\n")
    out = CL.close_campaign(rw["cfg"], rw["state"], rw["pcfg"])
    assert out.next_state == "PARKED" and out.park["reason"] == "main_dirty"
    assert _events(out, "gate.reused")
    _git(rw["root"], "checkout", "README.md")

    def move_base():
        _commit(rw["root"], f"late-{len(list(rw['root'].glob('late-*')))}.txt", "x\n", "move")

    out = CL.close_campaign(rw["cfg"], rw["state"], rw["pcfg"], max_attempts=1,
                            _hooks={"before_merge": move_base})
    assert out.next_state == "PARKED" and out.park["reason"] == "base_moving"
    st = SN.read(rw["cfg"], PROJECT)
    assert st["reuses_since_green"] == 0 and st["suspects"] == []


def test_pr_policy_close_leaves_the_counter_alone(rw):
    rw["pcfg"]["merge"]["policy"] = "pr"
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    assert _declined(out)[0] == "R1" and out.gate_run.reused == ()
    assert SN.read(rw["cfg"], PROJECT)["reuses_since_green"] == 0


def test_concurrent_increments_under_the_lock_all_land(rw):
    cfg = rw["cfg"]
    SN.read(cfg, PROJECT)
    shas = [f"{i:040x}" for i in range(8)]
    threads = [threading.Thread(target=SN.record_merge, args=(cfg, PROJECT, f"c{i}", sha))
               for i, sha in enumerate(shas)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    st = json.loads(_state_file(rw).read_text())
    assert st["reuses_since_green"] == 8
    assert sorted(s["merge_sha"] for s in st["suspects"]) == shas


# ---- SPEC-0685: a delta round stands only at the end of a proven chain ------------------------

def _delta_rounds(rw, *, branch_tests=("tests/test_feature.py",), started_at=None):
    """Two green rounds in the ledger: a whole-branch one at g0 and a delta one at a later docs
    commit, whose own selection is only the smoke file. Returns (events, last_green_loop)."""
    from nightwright.agentic import store
    detail = {"base": None, "why": None, "gates_sha": "g", "clean": True}
    one = _green_loop(rw["g0"], tests=branch_tests, started_at=started_at)
    one.update(gate_seq=2, selection="branch", selection_detail=detail)
    one["results"][0]["report"].update(selection="branch", base_sha="m" * 40)
    _commit(rw["nw"], "notes.txt", "n\n", "a fix")
    two = _green_loop(git.rev_parse(rw["nw"]), tests=["tests/test_agentic_project.py"])
    two.update(selection="delta", selection_detail={**detail, "base": rw["g0"]})
    two["results"][0]["report"].update(selection="delta", base_sha=rw["g0"])
    rw["state"]["last_green_loop"] = two
    return [one, two], lambda evs: [store.append_event(rw["cfg"], rw["state"]["id"], "gate", e)
                                    for e in evs]


def test_a_delta_round_with_a_proven_chain_reuses(rw):
    evs, write = _delta_rounds(rw)
    write(evs)
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    assert _events(out, "gate.reuse_declined") == [], out.events
    assert out.gate_run.reused == ("pytest",) and not rw["marker"].exists()
    (ev,) = _events(out, "gate.reused")
    assert ev["chain"] == [2, 3] and ev["from_gate_seq"] == 3


@pytest.mark.parametrize("case,rule,needle", [
    ("no_ledger", "R2", "not in the ledger"),
    ("start_missing", "R2", "does not follow"),
    ("red_between", "R2", "not a green"),
    ("rebased_chain", "R2", "not an ancestor"),
    ("test_no_round_ran", "R5", "grew"),
    ("old_start", "R7", "old"),
])
def test_a_delta_round_without_a_proven_chain_runs_the_close_gate(rw, case, rule, needle):
    kw = {"test_no_round_ran": {"branch_tests": ["tests/test_x.py"]},
          "old_start": {"started_at": _ago(2 * 86400)}}.get(case, {})
    evs, write = _delta_rounds(rw, **kw)
    if case == "no_ledger":
        evs = []
    elif case == "start_missing":
        evs = evs[1:]
    elif case == "red_between":
        evs.insert(1, {**evs[0], "gate_seq": 9, "ok": False})
    elif case == "rebased_chain":           # the ledger names a base the head does not hold
        other = _commit(rw["root"], "side.txt", "s\n", "side") or git.rev_parse(rw["root"])
        evs[0]["head"] = evs[0]["results"][0]["report"]["head_sha"] = other
        evs[1]["results"][0]["report"]["base_sha"] = other
    write(evs)
    out = CL.prepare_close(rw["cfg"], rw["state"], rw["pcfg"])
    got, detail = _declined(out)
    assert got == rule and needle in detail, (got, detail)
    assert rw["marker"].exists() and out.gate_run.reused == ()
