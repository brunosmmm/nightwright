"""SPEC-0770: a non-fix close merges past a red base that only scheduled, ungated jobs report and
whose area the branch does not touch. Real git repos in tmp_path with a stub selector that records
its calls; one test runs the real selector on this repo."""
import json
import types
from pathlib import Path

import pytest

from test_agentic_close import _git, _git_env  # noqa: F401
from nightwright.agentic import close as CL
from nightwright.agentic import gitops as git
from nightwright.agentic import queue as Q
from nightwright.agentic import red_area as RA
from nightwright.agentic import redmain as RM

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parents[1]
PROJECT = "demo"
FAILING = "tests/test_remote_x.py::test_a"
PCFG = {
    "base": "main", "merge": {"policy": "merge", "base": "main"},
    "gates": [{"name": "fast", "cmd": "pytest fast"}],
    "cadence": [{"name": "remote", "cmd": "pytest remote", "on_paths": ["remote/**"]},
                {"name": "perf", "cmd": "pytest perf"},
                {"name": "tui", "cmd": " pytest fast "}],
}
STUB = """import json, sys, time
mode = json.load(open({mode!r}))
with open({calls!r}, "a") as f:
    f.write(json.dumps(sys.argv[1:]) + "\\n")
time.sleep(mode.get("sleep", 0))
print(mode.get("raw") or json.dumps({{"full": mode.get("full", False), "reason": "r",
                                      "tests": mode.get("tests", [])}}))
sys.exit(mode.get("rc", 0))
"""


class World:
    def __init__(self, tmp_path):
        self.root, self.wt = tmp_path / "repo", tmp_path / "wt"
        self.mode_file, self.calls_file = tmp_path / "mode.json", tmp_path / "calls.jsonl"
        self.cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg"),
                    "agentic": {"escalations": {"notify": "none"}}}
        self.mode()
        self.root.mkdir()
        _git(self.root, "init", "-q", "-b", "main")
        self.write(self.root, "tools/affected_tests.py",
                   STUB.format(mode=str(self.mode_file), calls=str(self.calls_file)))
        self.write(self.root, "tests/test_remote_x.py", "def test_a():\n    pass\n")
        self.commit(self.root, "init")
        _git(self.root, "worktree", "add", "-q", "-b", "nw/x", str(self.wt), "main")
        self.state = {"id": "c1", "project": PROJECT, "kind": "implement", "state": "CLOSING",
                      "closing": {}, "repo": {"root": str(self.root), "worktree": str(self.wt),
                                              "branch": "nw/x", "base": "main"}}

    def write(self, repo, rel, text):
        p = Path(repo) / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text)

    def commit(self, repo, msg):
        _git(repo, "add", "-A")
        _git(repo, "commit", "-q", "--allow-empty", "-m", msg)

    def change(self, rel="src/a.py", text="x\n"):
        self.write(self.wt, rel, text)
        self.commit(self.wt, "change")

    def mode(self, **kw):
        self.mode_file.write_text(json.dumps(kw))

    def calls(self):
        return self.calls_file.read_text().splitlines() if self.calls_file.exists() else []

    def red(self, source="cadence:remote", failing=(FAILING,)):
        RM.on_red(self.cfg, PROJECT, git.rev_parse(self.root), list(failing),
                  root=str(self.root), base="main", source=source)
        return RM.read(self.cfg, PROJECT)

    def decide(self):
        return RA.decide(self.cfg, self.state, PCFG, RM.read(self.cfg, PROJECT),
                         root=str(self.root))

    def hold(self, **kw):
        return CL.close_hold(self.cfg, self.state, PCFG, **kw)


@pytest.fixture
def w(tmp_path, _git_env):  # noqa: F811
    return World(tmp_path)


def test_a_branch_that_touches_nothing_is_allowed(w):
    w.change()
    w.red()
    v = w.decide()
    assert v.allowed and v.jobs == ("remote",) and v.head == git.rev_parse(w.wt)
    assert v.why == ("red only from the scheduled remote run; the change matches none of its "
                     "paths and reaches none of its 1 failing tests")
    (call,) = w.calls()
    args = json.loads(call)
    assert args[args.index("--hot-threshold") + 1] == "1000000"
    assert args[-2:] == ["--changed", "src/a.py"]


@pytest.mark.parametrize("source", ["sentinel", "cadence:tui", "cadence:integration",
                                    "cadence:fast-full", "cadence:nope"])
@pytest.mark.parametrize("position", ["episode", "pending", "third"])
def test_an_ineligible_source_holds(w, source, position):
    w.change()
    before = {"episode": [], "pending": ["cadence:remote"],
              "third": ["cadence:remote", "cadence:perf"]}[position]
    for s in [*before, source]:
        w.red(s)
    v = w.decide()
    assert not v.allowed and f"the red of {source}" in v.why and not w.calls()


def test_two_eligible_sources_are_allowed(w):
    w.change()
    w.red()
    w.red("cadence:perf")
    v = w.decide()
    assert v.allowed and v.jobs == ("remote", "perf") and "scheduled remote and perf runs" in v.why


def _no_change(w):
    pass


def _bad_base(w):
    w.change()
    w.state["repo"]["base"] = "nosuch"


def _on_path(w):
    w.change("remote/deep/x.py")


def _edits_selector(w):
    w.change("tools/affected_tests.py", "# edited\n")


def _no_selector(w):
    w.change()
    _git(w.wt, "rm", "-q", "tools/affected_tests.py")
    _git(w.wt, "commit", "-q", "-m", "drop")


@pytest.mark.parametrize("setup,why", [
    (_no_change, "changed paths are empty"), (_bad_base, "could not be decided"),
    (_on_path, "matches on_paths of the remote job"), (_edits_selector, "edits tools/"),
    (_no_selector, "edits tools/")])
def test_rules_2_to_4_hold(w, setup, why):
    setup(w)
    w.red()
    pcfg = {**PCFG, "merge": {"policy": "merge", "base": w.state["repo"]["base"]}}
    v = RA.decide(w.cfg, w.state, pcfg, RM.read(w.cfg, PROJECT), root=str(w.root))
    assert not v.allowed and why in v.why and not w.calls()


def test_a_worktree_without_the_selector_holds(w):
    _git(w.root, "rm", "-q", "tools/affected_tests.py")
    w.commit(w.root, "no selector")
    _git(w.wt, "reset", "-q", "--hard", "main")
    w.change()
    w.red()
    assert "has no tools/affected_tests.py" in w.decide().why


@pytest.mark.parametrize("failing", [
    (), tuple(f"tests/test_remote_x.py::t{i}" for i in range(RM.FAILING_MAX)),
    ("tests/test_gone.py::test_a",), ("remote::test_a",)])
def test_rule_5_holds(w, failing):
    w.change()
    w.red(failing=failing)
    v = w.decide()
    assert not v.allowed and "failing test" in v.why and not w.calls()


@pytest.mark.parametrize("mode,why", [
    ({"rc": 1}, "selection failed"), ({"raw": "[1]"}, "selection failed"),
    ({"raw": "nonsense"}, "could not be decided"), ({"full": True}, "is the full suite"),
    ({"sleep": 5}, "TimeoutExpired"),
    ({"tests": ["tests/test_remote_x.py"]}, "reaches the failing tests/test_remote_x.py")])
def test_rules_6_and_7_hold(w, monkeypatch, mode, why):
    if "sleep" in mode:     # only this case: a loaded box must not time the others out
        monkeypatch.setattr(RA, "SELECTOR_TIMEOUT_S", 2)
    w.change()
    w.red()
    w.mode(**mode)
    v = w.decide()
    assert not v.allowed and why in v.why


def test_a_worktree_off_the_branch_tip_holds_and_is_not_reused(w):
    w.change()
    w.red()
    _git(w.wt, "checkout", "-q", "--detach", "main")      # the branch tip is one commit ahead
    seen = []
    assert "not at the branch tip" in w.hold(compute=True, seen=seen)
    assert seen[-1]["allowed"] is False and seen[-1]["head"] is None and not w.calls()
    w.state["closing"]["red_area"] = seen[-1]
    _git(w.wt, "checkout", "-q", "nw/x")
    assert w.hold(compute=True) is None and len(w.calls()) == 1, "decided again"


@pytest.mark.parametrize("error", [ValueError, OSError])
@pytest.mark.parametrize("compute", [False, True])
def test_a_held_text_that_cannot_be_built_still_holds(w, monkeypatch, error, compute):
    w.change()
    w.red()
    w.mode(tests=["tests/test_remote_x.py"])            # the verdict, when computed, holds

    def boom(*a, **kw):
        raise error("boom")
    monkeypatch.setattr(RM, "hold_info", boom)
    held = w.hold(compute=compute)
    assert held is not None and "is red (episode 1)" in held and "boom" in held
    assert len(w.calls()) == int(compute)


def test_a_selector_that_cannot_start_holds_the_close(w, monkeypatch):
    w.change()
    w.red()
    monkeypatch.setattr(RA, "sys", types.SimpleNamespace(executable="/no/such/python"))
    held = w.hold(compute=True)
    assert "is red" in held and "FileNotFoundError" in held


@pytest.mark.parametrize("error", [ValueError, OSError, RuntimeError])
def test_a_decision_that_raises_holds_the_close(w, monkeypatch, error):
    w.change()
    w.red()

    def boom(*a, **kw):
        raise error("boom")
    monkeypatch.setattr(RA, "decide", boom)
    assert "boom" in w.hold(compute=True)


def test_a_verdict_is_reused_until_the_head_or_the_causes_change(w):
    w.change()
    w.red()
    assert w.hold() and not w.calls(), "no verdict and no compute holds"
    seen = []
    assert w.hold(compute=True, seen=seen) is None
    w.state["closing"]["red_area"] = seen[-1]
    assert w.hold(compute=True) is None and w.hold() is None and len(w.calls()) == 1
    w.state["closing"]["red_area"] = {**seen[-1], "episode": seen[-1]["episode"] + 1}
    assert w.hold() and len(w.calls()) == 1, "another episode"
    w.state["closing"]["red_area"] = seen[-1]
    w.change("src/b.py")
    assert w.hold() and len(w.calls()) == 1, "a new head"
    w.mode(tests=["tests/test_remote_x.py"])
    seen = []
    held = w.hold(compute=True, seen=seen)
    assert held.endswith(seen[-1]["why"]) and len(w.calls()) == 2
    w.state["closing"]["red_area"] = seen[-1]
    w.red("cadence:perf")
    assert w.hold() and len(w.calls()) == 2, "new causes"


def test_the_setting_off_holds_and_fix_campaigns_still_pass(w):
    w.change()
    w.red()
    w.cfg["agentic"]["red_main"] = {"allow_untouched": False}
    assert w.hold(compute=True) and not w.calls()
    w.state["kind"] = "fixforward"
    assert w.hold(compute=True) is None


def test_deferred_reds_are_kept_dropped_and_survive_a_promotion(w):
    w.change()
    for s in ("cadence:remote", "cadence:perf", "sentinel"):
        w.red(s)
    red = RM.read(w.cfg, PROJECT)
    assert red["pending_source"] == "cadence:perf"
    assert set(red["deferred_reds"]) == {"cadence:perf", "sentinel"}
    assert not w.decide().allowed
    sha = git.rev_parse(w.root)
    RM.on_green(w.cfg, PROJECT, sha, source="sentinel")
    assert set(RM.read(w.cfg, PROJECT)["deferred_reds"]) == {"cadence:perf"}
    assert w.decide().allowed, "the eligible remainder"
    w.red("sentinel")
    RM.on_green(w.cfg, PROJECT, sha, source="cadence:remote")
    red = RM.read(w.cfg, PROJECT)
    assert red["source"] == "cadence:perf" and set(red["deferred_reds"]) == {"sentinel"}
    assert "pending_source" not in red and set(RA.open_sources(red)) == {"cadence:perf",
                                                                        "sentinel"}


def test_an_episode_without_the_record_of_deferred_reds_holds(w):
    w.change()
    w.red()
    rec = json.loads(RM.path(w.cfg, PROJECT).read_text())
    del rec["deferred_reds"]
    RM.path(w.cfg, PROJECT).write_text(json.dumps(rec))
    w.red("cadence:perf")
    assert "deferred_reds" not in RM.read(w.cfg, PROJECT)
    assert "predates" in w.decide().why


def test_the_hold_key_follows_what_a_held_answer_rests_on(w, tmp_path):
    """SPEC-0832."""
    def key():
        return CL.hold_key(w.cfg, w.state, PCFG)

    assert key() is None, "no open episode"
    w.change()
    w.red()
    first = key()
    assert first == {"episode": 1, "causes": RA.causes(RM.read(w.cfg, PROJECT)),
                     "tip": git.rev_parse(w.root, "nw/x"), "worktree": git.rev_parse(w.wt),
                     "area": True}
    assert key() == json.loads(json.dumps(first)), "unchanged, also once stored"
    w.change("src/b.py")
    assert key()["tip"] != first["tip"] and key()["worktree"] != first["worktree"]
    second = key()
    _git(w.wt, "checkout", "-q", "--detach", "HEAD~1")
    assert key() == {**second, "worktree": first["worktree"]}
    _git(w.wt, "checkout", "-q", "nw/x")
    w.cfg["agentic"]["red_main"] = {"allow_untouched": False}
    assert key() == {**second, "area": False}
    del w.cfg["agentic"]["red_main"]

    repo = dict(w.state["repo"])
    for broken in ({"branch": "gone"}, {"branch": None}):
        w.state["repo"] = {**repo, **broken}
        assert key() == {**second, "tip": None}, broken
    for broken in ({"worktree": str(tmp_path / "gone")}, {"worktree": None}):
        w.state["repo"] = {**repo, **broken}
        assert key() == {**second, "worktree": None}, broken
    del w.state["repo"]
    assert key() == {**second, "tip": None, "worktree": None}

    RM.path(w.cfg, PROJECT).write_text("{")
    assert key() is None, "an unreadable record"
    w.red()
    RM.on_green(w.cfg, PROJECT, git.rev_parse(w.root), source="cadence:remote")
    assert key() is None, "the episode ended"


def test_a_close_is_skipped_only_while_held_for_the_recorded_key(w, monkeypatch):
    """SPEC-0832."""
    def skipped():
        return Q._still_held(w.cfg, w.state, PCFG)

    w.change()
    w.red()
    assert not skipped(), "no key recorded"
    w.state["closing"]["held_for"] = CL.hold_key(w.cfg, w.state, PCFG)
    assert skipped() and not w.calls(), "the selector does not run"
    w.state["fixes_red"] = True
    assert not skipped(), "no longer held"
    del w.state["fixes_red"]
    monkeypatch.setattr(CL, "hold_key", lambda *a: None)
    assert not skipped()
    for closing in ({}, {"held_for": None}):
        w.state["closing"] = closing
        assert w.hold() and not skipped(), "an absent key equals no None key"


def test_close_train_puts_a_held_head_last(w):
    w.change()
    w.red()
    w.mode(tests=["tests/test_remote_x.py"])
    old = {**w.state, "id": "old", "entered_at": "2026-12-27T10:00:00+00:00",
           "closing": {"red_area": w.decide().to_dict()}}
    new = {**w.state, "id": "new", "entered_at": "2026-12-27T11:00:00+00:00", "closing": {}}
    held = Q._area_held(w.cfg, [old, new])
    assert held == {"old"}
    assert list(Q.close_train([old, new], set(), held).values()) == [["new", "old"]]
    w.red("cadence:perf")                                   # outdated: keeps its place
    assert Q._area_held(w.cfg, [old, new]) == set()


@pytest.mark.integration                        # about 20 s: it indexes the whole repo
def test_the_real_selector_ties_the_runner_to_the_remote_tests():
    report = RA._select(ROOT, ["src/nightwright/agentic/runner.py"])
    assert report and not report["full"]
    assert "tests/test_remote_workers_integration.py" in report["tests"]
