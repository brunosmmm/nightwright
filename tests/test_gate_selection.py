"""SPEC-0685: a loop round after a green one selects from that round's head; every listed case, and
every other tier, selects from the whole branch. Real gate runs in a tmp repo with a stub selector
that reports like `tools/affected_tests.py`."""
import copy
import json
import subprocess

import pytest

from nightwright.agentic import gate_selection as SEL
from nightwright.agentic import gates as G
from nightwright.agentic import store as S
from nightwright.agentic import worker as W

from test_agentic_gates import CID, _cfg, _gate, _state

pytestmark = pytest.mark.fast

STUB = '''import json, os, subprocess
sh = lambda *a: subprocess.run(["git", *a], capture_output=True, text=True).stdout.strip()
green = os.environ.get("NW_GREEN_BASE")
base = green or sh("merge-base", "main", "HEAD")
rep = {"full": False, "tests": sh("diff", "--name-only", base).splitlines(), "base_sha": base,
       "head_sha": sh("rev-parse", "HEAD"), "selection": "delta" if green else "branch"}
open(os.environ["NW_GATE_REPORT"], "w").write(json.dumps(rep))
'''
AFF = {**_gate("aff", "python3 tools/affected_tests.py"), "when": "loop"}
FULL = {**_gate("full", "echo green=[$NW_GREEN_BASE]"), "when": "close", "reuse_from": "aff"}


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), "-c", "user.name=t", "-c", "user.email=t@t",
                           *args], check=True, capture_output=True, text=True).stdout.strip()


class Loop:
    """A campaign driven as the queue drives it: `gate` runs one round and applies its result."""

    def __init__(self, tmp_path):
        self.cfg, self.wt = _cfg(tmp_path), tmp_path / "wt"
        self.wt.mkdir()
        _git(self.wt, "init", "-q", "-b", "main")
        self.commit("tools/affected_tests.py", STUB)
        _git(self.wt, "checkout", "-qb", "feat")
        self.st = _state(self.wt)
        S.create_campaign(self.cfg, self.st)
        self.project = {"project": "demo", "gates": [copy.deepcopy(AFF), copy.deepcopy(FULL)]}
        self.seq = 0

    def commit(self, rel, text):
        p = self.wt / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)
        _git(self.wt, "add", "-A")
        _git(self.wt, "commit", "-qm", rel)
        return _git(self.wt, "rev-parse", "HEAD")

    def gate(self, tier="loop", **kw):
        self.seq += 1
        run = G.run_all(self.project, self.st, self.cfg, seq=self.seq, tier=tier, **kw)
        p = G.as_payload(run)
        S.append_event(self.cfg, CID, "gate", p)
        self.st["last_gate"] = p
        if tier == "loop":
            self.st["last_green_loop"] = p if run.ok else None
        return p

    def chain(self):
        return SEL.chain(S.read_ledger(self.cfg, CID, types=["gate"]),
                         self.st["last_green_loop"], "aff")


@pytest.fixture
def loop(tmp_path):
    lp = Loop(tmp_path)
    lp.g1 = lp.commit("one.txt", "1\n")
    return lp


def test_the_round_after_a_green_one_selects_from_its_head(loop):
    first = loop.gate()
    assert first["selection"] == "branch" and first["selection_base"] == _git(
        loop.wt, "rev-parse", "main")
    assert "no loop round has passed" in first["selection_detail"]["why"]
    g2 = loop.commit("two.txt", "2\n")
    second = loop.gate()
    assert (second["selection"], second["selection_base"]) == ("delta", loop.g1)
    assert second["results"][0]["report"]["tests"] == ["two.txt"]
    loop.commit("three.txt", "3\n")
    assert loop.gate()["selection_base"] == g2             # the latest green round, not the first
    assert [e["gate_seq"] for e in loop.chain()] == [1, 2, 3]
    assert SEL.merged_report(loop.chain(), "aff") == {
        "full": False, "tests": ["one.txt", "three.txt", "two.txt"]}
    assert SEL.KEY not in loop.st, "the offer stays on the run's own copy"


def _red(lp):
    lp.project["gates"][0]["cmd"] += "; false"
    lp.gate()
    lp.project["gates"][0] = copy.deepcopy(AFF)


def _red_close(lp):
    lp.project["gates"][1]["cmd"] = "false"
    lp.gate("close")


def _spec_check(lp):                       # the queue's synthetic close failure
    lp.st["last_gate"] = {"gate_seq": None, "ok": False, "results": []}


def _rebase(lp):
    _git(lp.wt, "checkout", "-q", "main")
    lp.commit("main.txt", "m\n")
    _git(lp.wt, "checkout", "-q", "feat")
    _git(lp.wt, "rebase", "-q", "main")


def _merge_main(lp):
    _git(lp.wt, "checkout", "-q", "main")
    lp.commit("main.txt", "m\n")
    _git(lp.wt, "checkout", "-q", "feat")
    _git(lp.wt, "merge", "-q", "--no-edit", "main")


def _old_record(lp):
    lp.st["last_green_loop"].pop("selection_detail")


BRANCH = {
    "red": (_red, "last one was red"),
    "red_close": (_red_close, "close gate or spec check"),
    "spec_check": (_spec_check, "close gate or spec check"),
    "rebased": (_rebase, "not an ancestor"),
    "main_merged": (_merge_main, "a merge commit"),
    "full_suite": (lambda lp: lp.st.update(full_suite=True), "full suite"),
    "gate_changed": (lambda lp: lp.project["gates"][0].update(timeout_s=31), "gate definition"),
    "selector_changed": (lambda lp: lp.commit(SEL.AFFECTED_TOOL, STUB + "#\n"),
                         "selection tooling"),
    "older_record": (_old_record, "no selection record"),
}


@pytest.mark.parametrize("case", sorted(BRANCH))
def test_each_listed_case_selects_from_the_whole_branch(loop, case):
    loop.gate()
    loop.commit("two.txt", "2\n")
    setup, why = BRANCH[case]
    setup(loop)
    p = loop.gate()
    assert p["ok"] and p["selection"] == "branch", p
    assert why in p["selection_detail"]["why"], p["selection_detail"]
    assert "one.txt" in p["results"][0]["report"]["tests"]


def test_a_fast_forward_to_new_main_commits_selects_from_the_whole_branch(tmp_path):
    lp = Loop(tmp_path)                                     # the branch has no commit of its own
    lp.gate()
    _git(lp.wt, "checkout", "-q", "main")
    lp.commit("main.txt", "m\n")
    _git(lp.wt, "checkout", "-q", "feat")
    _git(lp.wt, "merge", "-q", "--ff-only", "main")
    p = lp.gate()
    assert p["selection"] == "branch" and "took in main" in p["selection_detail"]["why"]


def test_a_green_round_on_uncommitted_changes_is_no_base(loop):
    (loop.wt / "one.txt").write_text("dirty\n")
    assert loop.gate()["selection_detail"]["clean"] is False
    _git(loop.wt, "checkout", "-q", "one.txt")              # its head was never what it tested
    p = loop.gate()
    assert p["selection"] == "branch" and "uncommitted" in p["selection_detail"]["why"]


def test_only_the_loop_tier_is_offered_a_base_even_with_one_inherited(loop, monkeypatch):
    loop.gate()
    monkeypatch.setenv("NW_GREEN_BASE", loop.g1)            # e.g. a runner started from a gate
    for tier in ("close", None):
        p = loop.gate(tier)
        assert "selection" not in p and "selection_detail" not in p
        full = next(r for r in p["results"] if r["name"] == "full")
        assert full["tail"] == "green=[]"


def test_a_selector_that_ignores_the_base_is_recorded_as_a_branch_round(loop):
    _git(loop.wt, "checkout", "-q", "main")
    old = STUB.replace('os.environ.get("NW_GREEN_BASE")', "None") \
        .replace(', "selection": "delta" if green else "branch"', "")
    loop.commit("tools/affected_tests.py", old)
    _git(loop.wt, "checkout", "-q", "feat")
    _git(loop.wt, "rebase", "-q", "main")
    head = loop.gate()["head"]
    loop.commit("two.txt", "2\n")
    p = loop.gate()
    assert p["selection_detail"]["base"] == head and p["selection"] == "branch"
    assert "does not know" in p["selection_detail"]["why"]
    assert [e["gate_seq"] for e in loop.chain()] == [2]     # a whole-branch round by itself


def test_an_offer_without_a_report_does_not_claim_a_selection(loop):
    loop.gate()
    loop.project["gates"][0]["cmd"] = "true"
    loop.st["last_green_loop"]["selection_detail"]["gates_sha"] = SEL.gates_sha(
        [loop.project["gates"][0]])
    p = loop.gate()
    assert "selection" not in p and "no gate wrote" in p["selection_detail"]["why"]


# ---- the chain ------------------------------------------------------------------------------

def _drop_first(evs):
    evs.pop(0)


def _red_between(evs):
    evs.insert(1, {**evs[0], "gate_seq": 9, "ok": False})


def _close_between(evs):
    evs.insert(1, {"type": "gate", "gate_seq": 9, "ok": True, "head": "c" * 40, "results": []})


CHAIN = {
    "start_missing": (_drop_first, "does not follow"),
    "red_between": (_red_between, "not a green"),
    "close_between": (_close_between, "does not follow"),
    "last_missing": (lambda evs: evs.pop(), "not in the ledger"),
    "report_lost": (lambda evs: evs[0]["results"][0].pop("report"), "no selection report"),
    "report_of_another_head": (lambda evs: evs[0]["results"][0]["report"].update(head_sha="b" * 40),
                               "no selection report"),
    "other_gates": (lambda evs: evs[0]["selection_detail"].update(gates_sha="x"),
                    "other gate definitions"),
    "no_detail": (lambda evs: evs[0].pop("selection_detail"), "other gate definitions"),
    "dirty": (lambda evs: evs[0]["selection_detail"].update(clean=False), "uncommitted"),
    "source_red": (lambda evs: evs[0]["results"][0].update(ok=False), "not a green"),
}


@pytest.mark.parametrize("case", sorted(CHAIN))
def test_a_chain_with_a_gap_is_broken(loop, case):
    loop.gate()
    loop.commit("two.txt", "2\n")
    loop.gate()
    evs = S.read_ledger(loop.cfg, CID, types=["gate"])
    assert len(SEL.chain(evs, loop.st["last_green_loop"], "aff")) == 2
    edit, why = CHAIN[case]
    edit(evs)
    with pytest.raises(SEL.Broken, match=why):
        SEL.chain(evs, loop.st["last_green_loop"], "aff")


# ---- the worker's side ----------------------------------------------------------------------

def test_only_a_worker_that_knows_the_key_gets_it(tmp_path):
    st = {SEL.KEY: {"base": "a" * 40}}
    assert SEL.worker_env(st, {"info": {"features": ["async", SEL.FEATURE]}}) == {
        "NW_GREEN_BASE": "a" * 40}
    for old in ({"info": {"features": ["async"]}}, {"info": None}, {}, None):
        assert SEL.worker_env(st, old) == {}
    assert SEL.worker_env({}, {"info": {"features": [SEL.FEATURE]}}) == {}
    assert SEL.FEATURE in W.info(_cfg(tmp_path))["features"] and SEL.ENV in W.ENV_ALLOWLIST


def test_the_worker_refuses_a_green_base_that_is_no_sha():
    h = {"schema": W.JOB_SCHEMA, "kind": "gate", "job_id": "j", "repo_key": "k", "campaign": "c",
         "spec_id": "-", "commit": "a" * 40, "base": {"name": "main", "sha": "b" * 40},
         "bundle_bytes": 0, "env": {"NW_GREEN_BASE": "c" * 40}, "payload": {"seq": 1, "gates": []}}
    W.validate_header(json.loads(json.dumps(h)))
    h["env"]["NW_GREEN_BASE"] = "--output=x"
    with pytest.raises(W.WorkerError, match="NW_GREEN_BASE"):
        W.validate_header(h)


def test_an_adopted_job_keeps_the_offer_it_was_submitted_with(loop, monkeypatch):
    """After a restart the round is re-entered: what its record says was offered counts, not what
    would be offered now (a gate definition may have changed meanwhile)."""
    was = {"base": "a" * 40, "why": None, "gates_sha": "then", "clean": True}
    rep = {"base_sha": "a" * 40, "head_sha": "h", "selection": "delta", "tests": []}
    res = G.GateResult("aff", True, True, 0, False, 0.1, "l", "", report=rep)
    monkeypatch.setattr(G, "_run_all", lambda *a, **k: G.GateRun(1, True, (res,), "t", 0.1,
                                                                 job_id="j1"))
    run = G.run_all(loop.project, loop.st, loop.cfg, seq=1, tier="loop",
                    adopt={"job_id": "j1", "selection": was})
    assert run.selection == {"selection": "delta", "selection_base": "a" * 40,
                             "selection_detail": was}
    run = G.run_all(loop.project, loop.st, loop.cfg, seq=1, tier="loop",
                    adopt={"job_id": "j1"})                 # a record from before SPEC-0685
    assert "gates_sha" not in run.selection["selection_detail"]     # so it ends no chain
