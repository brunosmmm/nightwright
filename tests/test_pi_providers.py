"""SPEC-0891: the per-project Pi permission, the item's model set and the model check."""
import json
import os
import subprocess
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest

from nightwright import org_write as OW
from nightwright.agentic import backend_preflight as BP
from nightwright.agentic import gitops as git
from nightwright.agentic import pi_ask, pi_consent
from nightwright.agentic import personas as PS
from nightwright.agentic import queue as Q
from nightwright.agentic import remote_personas as RPS
from nightwright.agentic import runner as R
from nightwright.agentic import runner_jobs as RJOB
from nightwright.agentic import spec_review as SR
from nightwright.agentic import spec_write as SW
from nightwright.agentic import store as S
from nightwright.agentic.persona_gate import Gate
from nightwright.agentic.profiles import resolve_profile
from test_agentic_e2e import added, make_cfg, make_repo, run_cli, script
from test_agentic_personas import _cfg, _project_cfg, _state
from waits import WAIT_S

pytestmark = pytest.mark.fast

OK = {"Meta-Tools": ["openai"]}


@pytest.fixture(autouse=True)
def _fresh(monkeypatch):
    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    pi_ask.reset()
    BP.reset_noted()
    yield
    pi_ask.reset()


def _build(cfg, st, tmp_path, persona="implementer"):
    return PS.build_request(cfg, resolve_profile(cfg), _project_cfg(), st, persona,
                            run_dir=tmp_path / "runs" / f"001-{persona}")


def _item(cfg, tmp_path, **over):
    """A state with a real `state.json`, so its ledger takes events."""
    st = _state(tmp_path, **over)
    S.write_state(cfg, st["id"], {**st, "created_at": "2026-01-01T00:00:00Z"})
    return st


def test_without_consent_the_set_builds_claude_and_one_ledger_step(tmp_path):
    cfg = _cfg(tmp_path)
    cfg["agentic"]["model_set"] = "gpt"
    st = _item(cfg, tmp_path)
    for persona in ("implementer", "conformance_reviewer", "implementer"):
        req = _build(cfg, st, tmp_path, persona)
        assert (req.runner, req.backend, req.pi_provider, req.pi_id) == (
            "claude", "claude", None, None)
        assert "/" not in req.model
    steps = S.read_ledger(cfg, st["id"], types=["pi_not_permitted"])
    assert [(e["provider"], e["setting"]) for e in steps] == [
        ("openai", "agentic.pi_consent.Meta-Tools")]
    cfg["agentic"]["pi_consent"] = OK
    req = _build(cfg, st, tmp_path)
    assert (req.runner, req.pi_provider, req.model, req.project) == (
        "pi", "openai", "openai/gpt-6.1-terra", "Meta-Tools")


@pytest.mark.parametrize("consent, project", [({"Other": ["openai"]}, "Meta-Tools"),
                                              ({"Meta-Tools": ["google"]}, "Meta-Tools"),
                                              (OK, None)])
def test_consent_is_per_project_and_provider(tmp_path, consent, project):
    cfg = _cfg(tmp_path)
    cfg["agentic"].update({"model_set": "gpt", "pi_consent": consent})
    req = _build(cfg, _state(tmp_path, project=project), tmp_path)
    assert req.runner == "claude" and req.pi_provider is None


def test_plain_pi_runner_with_tier_rows_stays_on_claude(tmp_path):
    cfg = _cfg(tmp_path)
    cfg["agentic"]["runner"] = "pi"
    st = _state(tmp_path, lean={"tiers": True})
    req = _build(cfg, st, tmp_path, "test_reviewer")
    assert (req.backend, req.pi_provider, req.tier) == ("claude", None, "judge")
    assert req.model.startswith("claude-")


def test_env_pi_does_not_put_a_refused_run_back_on_pi(monkeypatch):
    monkeypatch.setenv("NW_AGENTIC_RUNNER", "pi")
    assert not isinstance(R.select_runner({}, runner="claude"), R.PiRunner)
    assert isinstance(R.select_runner({}, runner="pi"), R.PiRunner)


def test_a_project_file_grants_nothing(tmp_path):
    cfg = _cfg(tmp_path)
    cfg["agentic"]["model_set"] = "gpt"
    root = tmp_path / "proj"
    (root / ".nw").mkdir(parents=True)
    (root / ".nw" / "project.yaml").write_text(
        "agentic:\n  pi_consent:\n    Meta-Tools: [openai]\n")
    pcfg = {**_project_cfg(), "_root": str(root), "agentic": {"pi_consent": OK}}
    req = PS.build_request(cfg, resolve_profile(cfg), pcfg, _state(tmp_path), "implementer",
                           run_dir=tmp_path / "runs" / "001-implementer")
    assert req.runner == "claude"


@pytest.mark.parametrize("raw", [["openai"], {"p": "openai"}, {"p": [1]}, {"p": ["A B"]}])
def test_a_bad_consent_shape_is_a_config_error(raw):
    with pytest.raises(ValueError, match="agentic.pi_consent"):
        pi_consent.check_shape(raw)
    with pytest.raises(ValueError, match="agentic.pi_consent"):
        Q.validate_runner_cfg({"agentic": {"pi_consent": raw}})


def test_the_backstop_refuses_at_every_launch(tmp_path, monkeypatch):
    looked = []                         # dispatch past the backstop looks for a worker
    monkeypatch.setattr(RPS, "persona_workers", lambda *a: looked.append(a) or [])
    cfg = _cfg(tmp_path)
    rd = tmp_path / "runs" / "001"
    rd.mkdir(parents=True)

    def req(provider, project):
        return SimpleNamespace(pi_provider=provider, pi_id="m", project=project, run_dir=rd,
                               persona="implementer")

    assert pi_consent.refusal(cfg, req("anthropic", None)) is None
    assert "no known project" in pi_consent.refusal(cfg, req("openai", None))
    assert "agentic.pi_consent.Meta-Tools" in pi_consent.refusal(cfg, req("openai", "Meta-Tools"))
    monkeypatch.setattr(BP, "check", lambda *a, **k: None)
    held = Q._preflight_hold(SimpleNamespace(cfg=cfg), {"id": "c"}, req("openai", "Meta-Tools"),
                             R.PiRunner())
    assert isinstance(held, R.PreflightHeldRunner) and "not permitted" in held.error
    assert RPS.dispatch(cfg, {"id": "c"}, "implement", req("openai", "Meta-Tools")) is None
    assert looked == []
    cfg["agentic"]["pi_consent"] = OK
    assert pi_consent.refusal(cfg, req("openai", "Meta-Tools")) is None
    assert RPS.dispatch(cfg, {"id": "c"}, "implement", req("openai", "Meta-Tools")) is None
    assert len(looked) == 1


def test_no_gate_holds_an_item_for_an_unpermitted_provider(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    cfg["agentic"]["model_set"] = "gpt"
    seen = []
    monkeypatch.setattr(BP, "check", lambda kind, *a, **k: seen.append((kind, k)) or (
        "no credential for provider openai" if kind == "pi" else None))
    st = _state(tmp_path)
    monkeypatch.setattr("nightwright.agentic.project.project_config",
                        lambda c, p: {"_root": str(tmp_path)})
    assert Gate(cfg, [st["id"]]).backend_fault(st, ("implementer",), remote_ok=False) is None
    assert not [s for s in seen if s[0] == "pi"]
    cfg["agentic"].pop("model_set")
    cfg["agentic"]["runner"] = "pi"
    monkeypatch.setattr("nightwright.agentic.pi_map.probe_providers", lambda *a, **k: ["openai"])
    assert Gate(cfg, [st["id"]]).backend_fault(st, remote_ok=False) is None


# ---- spec review --------------------------------------------------------------------------

class _Launched(Exception):
    pass


def _review_env(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    cfg["agentic"]["model_set"] = "gpt"
    spec = tmp_path / "repo" / "docs" / "specs" / "0001-x.md"
    spec.parent.mkdir(parents=True)
    spec.write_text("---\nid: SPEC-0001\nstatus: draft\n---\n\n## Decision\n\nx\n")
    monkeypatch.setattr("nightwright.agentic.gate_agent_tests.project_of",
                        lambda c, root: "Meta-Tools")
    seen = []

    def select(cfg, runner=None):
        def run(req):
            seen.append((runner, req))
            raise _Launched("stop here")
        return SimpleNamespace(run=run)

    monkeypatch.setattr(SR, "select_runner", select)
    return cfg, spec, seen


def _review(cfg, spec):
    with pytest.raises(_Launched):
        SR.run_spec_review(cfg, spec, "SPEC-0001", idea_text="x")


def test_spec_review_without_consent_runs_on_claude(tmp_path, monkeypatch):
    cfg, spec, seen = _review_env(tmp_path, monkeypatch)
    _review(cfg, spec)
    job = tmp_path / "job"
    job.mkdir()
    (job / "claimed.json").write_text(json.dumps({
        "schema": RJOB.SCHEMA, "kind": next(iter(RJOB.KINDS)), "spec_path": str(spec),
        "spec_id": "SPEC-0001"}))
    RJOB.run_job(cfg, job)
    assert len(seen) == 2
    for runner, req in seen:
        assert (runner, req.backend, req.pi_provider) == ("claude", "claude", None)
        assert "pi_exec.mjs" not in " ".join(R.build_argv(req))
    cfg["agentic"]["pi_consent"] = OK
    _review(cfg, spec)
    assert (seen[-1][0], seen[-1][1].pi_provider) == ("pi", "openai")


def test_spec_review_backstop(tmp_path, monkeypatch):
    cfg, spec, seen = _review_env(tmp_path, monkeypatch)
    monkeypatch.setattr(pi_consent, "route", lambda c, p, kind, prov: (kind, None))
    with pytest.raises(ValueError, match="not permitted"):
        SR.run_spec_review(cfg, spec, "SPEC-0001", idea_text="x")
    assert seen == []


def test_spec_review_uses_the_live_items_pinned_set(tmp_path, monkeypatch):
    cfg, spec, seen = _review_env(tmp_path, monkeypatch)
    cfg["agentic"].pop("model_set")
    cfg["agentic"]["pi_consent"] = OK
    _review(cfg, spec)                                  # no item: the host's set (none)
    assert seen[-1][1].pi_provider is None
    S.write_state(cfg, "c1", {"id": "c1", "project": "Meta-Tools", "spec_id": "SPEC-0001",
                              "state": "QUEUED", "model_set": "gpt",
                              "created_at": "2026-01-01T00:00:00Z"})
    _review(cfg, spec)
    assert seen[-1][1].model == "openai/gpt-6.2-sol"
    job = tmp_path / "job"                              # the queue's review job
    job.mkdir()
    (job / "claimed.json").write_text(json.dumps({
        "schema": RJOB.SCHEMA, "kind": next(iter(RJOB.KINDS)), "spec_path": str(spec),
        "spec_id": "SPEC-0001"}))
    before = len(seen)
    RJOB.run_job(cfg, job)
    assert len(seen) == before + 1 and seen[-1][1].model == "openai/gpt-6.2-sol"
    S.write_state(cfg, "c1", {**S.read_state(cfg, "c1"), "state": "ABANDONED"})
    _review(cfg, spec)                                  # a finished item pins nothing
    assert seen[-1][1].pi_provider is None


# ---- the item's model set -----------------------------------------------------------------

def test_add_and_backend_pin_the_set_on_one_item(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    config = Path(cfg["config_dir"]) / "config.yaml"
    config.write_text("agentic: {}\n")
    r = run_cli(cfg, monkeypatch, ["queue", "add", "SPEC-0001", "--model-set", "gpt",
                                   "--runner", "claude"])
    assert r.exit_code != 0 and "not both" in r.output
    r = run_cli(cfg, monkeypatch, ["queue", "add", "SPEC-0001", "--model-set", "nope", "--yes"])
    assert r.exit_code != 0 and "unknown model set" in r.output
    assert S.list_campaigns(cfg) == []
    cid = added(cfg, monkeypatch, "SPEC-0001", "--model-set", "gpt")
    assert S.read_state(cfg, cid)["model_set"] == "gpt"

    def backend(*args):
        return run_cli(cfg, monkeypatch, ["queue", "backend", cid, *args, "--yes"])

    r = backend("claude")
    assert r.exit_code == 0, r.output
    st = S.read_state(cfg, cid)
    assert st["runner"] == "claude" and "model_set" not in st
    r = backend("--model-set", "gpt")
    assert r.exit_code == 0, r.output
    assert "not permitted" in r.output
    st = S.read_state(cfg, cid)
    assert st["model_set"] == "gpt" and "runner" not in st
    for args, text in ((("claude", "--model-set", "gpt"), "no backend"),
                       (("--model-set", "nope"), "unknown model set")):
        r = backend(*args)
        assert r.exit_code != 0 and text in r.output
    assert S.read_state(cfg, cid)["model_set"] == "gpt"
    r = backend("--model-set", "default")
    assert r.exit_code == 0 and "model_set" not in S.read_state(cfg, cid)
    assert config.read_text() == "agentic: {}\n" and "model_set" not in cfg["agentic"]


@pytest.mark.parametrize("terminal", sorted(S.TERMINAL_STATES))
def test_a_finished_item_refuses_a_model_set(tmp_path, monkeypatch, terminal):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    cid = added(cfg, monkeypatch, "SPEC-0001")
    plan = Q.plan_model_set(cfg, cid, "gpt")            # planned while the item was live
    S.write_state(cfg, cid, {**S.read_state(cfg, cid), "state": terminal})
    with pytest.raises(ValueError, match="only a non-terminal campaign"):
        Q.apply_model_set(cfg, plan)                    # the re-check under the lock
    r = run_cli(cfg, monkeypatch, ["queue", "backend", cid, "--model-set", "gpt"])   # dry run
    assert r.exit_code != 0 and "only a non-terminal campaign" in r.output
    assert "model_set" not in S.read_state(cfg, cid)


def test_an_empty_set_name_is_refused(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    r = run_cli(cfg, monkeypatch, ["queue", "add", "SPEC-0001", "--model-set", "", "--yes"])
    assert r.exit_code != 0 and "needs a set name" in r.output
    assert S.list_campaigns(cfg) == []
    cid = added(cfg, monkeypatch, "SPEC-0001", "--runner", "claude")
    r = run_cli(cfg, monkeypatch, ["queue", "backend", cid, "--model-set", "", "--yes"])
    assert r.exit_code != 0 and "needs a set name" in r.output
    st = S.read_state(cfg, cid)
    assert st["runner"] == "claude" and "model_set" not in st


@pytest.mark.parametrize("extra", [[], ["SPEC-0001", "--skip-invalid"]], ids=["single", "batch"])
def test_an_idea_add_pins_the_set(tmp_path, monkeypatch, extra):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    iid = OW.add_idea(cfg, "Build the widget", project="Meta-Tools")[2]
    r = run_cli(cfg, monkeypatch, ["queue", "add", iid, *extra, "--model-set", "gpt",
                                   "--yes"])
    assert r.exit_code == 0, r.output
    pinned = {st["id"].rsplit("-", 2)[0]: st.get("model_set") for st in S.list_campaigns(cfg)}
    assert pinned[iid] == "gpt" and set(pinned.values()) == {"gpt"}
    assert len(pinned) == (2 if extra else 1)


def test_an_invalid_set_is_refused(tmp_path):
    cfg = _cfg(tmp_path)
    cfg["config_dir"] = str(tmp_path / "cfg")
    sets = tmp_path / "cfg" / "model_sets"
    sets.mkdir(parents=True)
    (sets / "bad.yaml").write_text("schema: nw.model_set.v1\nrunner: pi\nmodel: nope\n")
    with pytest.raises(ValueError, match="invalid model set"):
        Q.check_model_set_pin(cfg, "bad", "Meta-Tools")


# ---- the model check ----------------------------------------------------------------------

def _asker(answers, calls):
    def run(argv, **kw):
        assert argv[2] == "--ask" and kw["timeout"] == 30.0
        calls.append(argv[3:])
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({s: answers[s] for s in argv[3:]}), "")
    return run


@pytest.fixture
def auth(tmp_path, monkeypatch):
    monkeypatch.setattr("nightwright.agentic.runproc._resolve_binary", lambda *a, **k: "node")
    (tmp_path / "auth.json").write_text("{}")
    return {"PI_CODING_AGENT_DIR": str(tmp_path)}


@pytest.mark.parametrize("answer, fault", [
    ("answered", None), ("unknown", None),
    ("refused", "model openai/a refused by the account"),
    ("signin", "sign in to openai again")])
def test_model_check_results_and_cache(auth, monkeypatch, answer, fault):
    now = [1000.0]
    monkeypatch.setattr(pi_ask.time, "monotonic", lambda: now[0])
    calls = []
    run = _asker({"openai/a": answer}, calls)
    assert pi_ask.model_fault(["openai/a"], auth, run=run) == fault
    assert pi_ask.model_fault(["openai/a"], auth, run=run) == fault
    assert len(calls) == (2 if answer == "unknown" else 1)
    ttl = 24 * 3600 if answer == "answered" else 3600
    now[0] += ttl - 1
    before = len(calls)
    pi_ask.model_fault(["openai/a"], auth, run=run)
    assert len(calls) == before + (answer == "unknown")
    now[0] += 2
    pi_ask.model_fault(["openai/a"], auth, run=run)
    assert len(calls) == before + (answer == "unknown") + 1


def test_model_check_forgets_on_a_new_sign_in_and_survives_a_broken_child(auth, tmp_path):
    calls = []
    run = _asker({"openai/a": "refused"}, calls)
    assert pi_ask.model_fault(["openai/a"], auth, run=run)
    os.utime(tmp_path / "auth.json", ns=(1, 1))
    assert pi_ask.cached_fault(["openai/a"], auth) is None
    pi_ask.model_fault(["openai/a"], auth, run=run)
    assert len(calls) == 2

    def boom(argv, **kw):
        raise subprocess.TimeoutExpired(argv, 30)

    assert pi_ask.model_fault(["openai/b"], auth, run=boom) is None
    assert pi_ask.model_fault([], auth, run=boom) is None


def test_model_check_answers_survive_a_token_refresh_during_the_ask(auth, tmp_path):
    calls = []
    plain = _asker({"openai/a": "answered", "openai/b": "refused"}, calls)

    def refreshing(argv, **kw):
        os.utime(tmp_path / "auth.json", ns=(len(calls) + 1, len(calls) + 1))
        return plain(argv, **kw)

    assert pi_ask.model_fault(["openai/a"], auth, run=refreshing) is None
    assert pi_ask.model_fault(["openai/a", "openai/b"], auth, run=refreshing)
    assert pi_ask.cached_fault(["openai/b"], auth) == "model openai/b refused by the account"
    assert pi_ask.model_fault(["openai/a"], auth, run=refreshing) is None
    assert calls == [["openai/a"], ["openai/b"]]


def test_the_cache_is_readable_while_the_account_is_asked(auth):
    seen = []

    def run(argv, **kw):
        other = threading.Thread(
            target=lambda: seen.append(pi_ask.cached_fault(["openai/a"], auth)), daemon=True)
        other.start()
        other.join(WAIT_S)
        return subprocess.CompletedProcess(argv, 0, '{"openai/a": "answered"}', "")

    assert pi_ask.model_fault(["openai/a"], auth, run=run) is None
    assert seen == [None]


def test_the_spawn_asks_set_models_and_its_own(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    cfg["agentic"].update({"model_set": "gpt", "pi_consent": OK})
    asked = []
    monkeypatch.setattr(BP, "check", lambda *a, **k: None)
    monkeypatch.setattr(pi_ask, "model_fault", lambda specs: asked.append(specs) or (
        "model openai/own refused by the account"))
    monkeypatch.setattr("nightwright.agentic.project.project_config",
                        lambda c, p: {"_root": str(tmp_path)})
    rd = tmp_path / "runs" / "001"
    rd.mkdir(parents=True)
    req = SimpleNamespace(pi_provider="openai", pi_id="own", project="Meta-Tools", run_dir=rd)
    held = Q._preflight_hold(SimpleNamespace(cfg=cfg), {"id": "c"}, req, R.PiRunner())
    assert isinstance(held, R.PreflightHeldRunner) and "openai/own" in held.error
    assert set(asked[0]) == {"openai/gpt-5.6-luna", "openai/gpt-6.1-terra",
                             "openai/gpt-6.2-sol", "openai/own"}
    BP.note_fault(cfg, "pi", "model openai/own refused by the account", where="run")
    assert BP.env_fault_text("model openai/own refused by the account")


def test_a_run_fault_holds_the_next_gate(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    cfg["agentic"].update({"model_set": "gpt", "pi_consent": OK})
    monkeypatch.setattr(BP, "check", lambda *a, **k: None)
    monkeypatch.setattr("nightwright.agentic.project.project_config",
                        lambda c, p: {"_root": str(tmp_path)})
    st = _state(tmp_path)
    assert Gate(cfg, [st["id"]]).backend_fault(st, ("implementer",), remote_ok=False) is None
    BP.note_fault(cfg, "pi", "sign in to openai again", where="run")
    assert Gate(cfg, [st["id"]]).backend_fault(
        st, ("implementer",), remote_ok=False) == "sign in to openai again"


@pytest.mark.parametrize("worker, held", [(None, "sign in to openai again"), ("box", None)])
def test_only_a_local_runs_sign_in_fault_is_remembered(tmp_path, monkeypatch, worker, held):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    added(cfg, monkeypatch, "SPEC-0001")
    ran = []

    def run(self, req, **kw):
        ran.append(req.persona)
        return R.RunResult(exit_code=1, timed_out=False, interrupted=False, duration_s=1.0,
                           is_error=True, cost_usd=None, worker=worker,
                           result_text="sign in to openai again")

    monkeypatch.setattr(R.FakeRunner, "run", run)
    run_cli(cfg, monkeypatch, ["queue", "run", "--max-ticks", "3"])   # it would retry for ever
    assert ran
    assert pi_ask.cached_fault(["openai/a"]) == held


@pytest.mark.parametrize("worker, held", [(None, "sign in to openai again"), ("box", None)])
@pytest.mark.parametrize("site", ["spec_review", "write_spec", "resolve"])
def test_the_other_run_steps_remember_only_a_local_sign_in_fault(
        tmp_path, monkeypatch, site, worker, held):
    wt = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, wt, script(tmp_path, []))
    monkeypatch.setattr(SW, "rollback", lambda *a, **k: None)
    monkeypatch.setattr(git, "restore_branch", lambda *a, **k: None)
    (wt / "docs" / "specs").mkdir(parents=True, exist_ok=True)
    (wt / "docs" / "specs" / "x.md").write_text("---\nid: SPEC-0002\n---\n")

    class Runner:
        detachable = False

        def run(self, req, hooks=None):
            return R.RunResult(1, False, False, 0.1, True, None, worker=worker,
                               result_text="sign in to openai again")

    ctx = SimpleNamespace(cfg=cfg, runner=Runner(), stop=threading.Event(),
                          runner_for=lambda st, kind=None: Runner(), project=lambda st: {})
    persona, state, do = {
        "spec_review": ("spec_reviewer", "SPEC_REVIEW", Q._do_spec_review),
        "write_spec": ("spec_writer", "SPEC_WRITING", Q._do_write_spec),
        "resolve": ("conflict_resolver", "CLOSING", Q._do_resolve)}[site]
    head = git.rev_parse(wt)
    st = {"id": "c1", "state": state,
          "repo": {"worktree": str(wt), "branch": git.current_branch(wt)},
          "spec": {"rel_path": "docs/specs/x.md", "id": "SPEC-0002"},
          "spec_write": {"mode": "write", "number": 2, "path": "docs/specs/x.md",
                         "head_before": head, "untracked_before": []},
          "closing": {"resolve": {"pre_head": head, "target_sha": head, "fork": False}}}
    req = SimpleNamespace(run_dir=tmp_path / "r", persona=persona, runner=None, pi_provider=None)
    res = do(ctx, st, Q.Step(site, persona=persona), "001-x", req, 1.0)
    assert res.interrupted and res.run_result.worker == worker
    assert pi_ask.cached_fault(["openai/a"]) == held


def test_another_backends_text_is_not_a_pi_fault():
    def result(backend, text):
        return R.RunResult(exit_code=1, timed_out=False, interrupted=False, duration_s=1.0,
                           is_error=True, cost_usd=None, backend=backend, result_text=text)

    for text in ("sign in to openai again", "model openai/a refused by the account",
                 "anthropic in Pi needs an API key"):
        assert BP.env_fault(result("claude", text)) is None
        assert BP.env_fault(result("pi", text)) == text
        assert BP.env_fault(result(None, text)) == text
    assert BP.env_fault(result("claude", "node not found on PATH")) == "node not found on PATH"


def test_a_worker_may_take_a_step_whose_model_this_host_cannot_use(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    cfg["agentic"].update({"model_set": "gpt", "pi_consent": OK})
    monkeypatch.setattr(BP, "check", lambda *a, **k: None)
    monkeypatch.setattr("nightwright.agentic.project.project_config",
                        lambda c, p: {"_root": str(tmp_path)})
    st = _state(tmp_path)
    BP.note_fault(cfg, "pi", "sign in to openai again", where="run")

    def fault(**kw):
        return Gate(cfg, [st["id"]]).backend_fault(st, ("conformance_reviewer",), **kw)

    monkeypatch.setattr(RPS, "persona_workers", lambda *a: [])
    assert fault() == "sign in to openai again"
    monkeypatch.setattr(RPS, "persona_workers", lambda *a: [{"name": "box"}])
    assert fault() is None
    assert fault(remote_ok=False) == "sign in to openai again"
    review = SimpleNamespace(kind="review", personas=("conformance_reviewer",))
    asked, free = [], [True]
    monkeypatch.setattr(RPS, "_probe_request", lambda *a: "req")
    monkeypatch.setattr(RPS, "can_dispatch", lambda *a, **k: asked.append(a) or free[0])
    assert fault(step=review) is None and len(asked) == 1
    free[0] = False
    assert fault(step=review) == "sign in to openai again"


def test_a_batch_add_pins_the_set_on_every_item(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    r = run_cli(cfg, monkeypatch, ["queue", "add", "SPEC-0001", "SPEC-0001", "--model-set",
                                   "gpt", "--yes", "--skip-invalid"])
    assert [st["model_set"] for st in S.list_campaigns(cfg)] == ["gpt"], r.output


def test_probe_providers_reads_an_items_set(tmp_path):
    from nightwright.agentic.pi_map import probe_providers
    st = {"id": "c1", "model_set": "gpt", "project": "Meta-Tools"}
    assert "openai" in probe_providers({"agentic": {}}, campaigns=[st])
    assert "openai" not in probe_providers({"agentic": {}}, campaigns=[{"id": "c2"}])


def test_one_gpt_item_does_not_make_the_host_need_anthropic():
    """SPEC-0905: seen 2026-12-29: the host on Claude, one item on `gpt`, and the start check
    asked the human for an Anthropic API key."""
    from nightwright.agentic.pi_map import probe_providers
    st = {"id": "c1", "model_set": "gpt", "project": "Meta-Tools"}
    for host in ({}, {"model_set": "claude"}, {"runner": "claude"}):
        assert probe_providers({"agentic": host}, campaigns=[st]) == ["openai"]


def test_a_run_in_pi_without_a_set_still_needs_the_hosts_map():
    from nightwright.agentic.pi_map import probe_providers
    pinned = {"id": "c1", "runner": "pi"}
    assert probe_providers({"agentic": {}}, campaigns=[pinned]) == ["anthropic"]
    assert probe_providers({"agentic": {"runner": "pi"}}, campaigns=[]) == ["anthropic"]
    by_project = {"agentic": {"project_runners": {"Meta-Tools": "pi"}}}
    assert probe_providers(by_project, campaigns=[]) == ["anthropic"]


def test_the_start_check_is_quiet_for_a_gpt_item(tmp_path, monkeypatch):
    from nightwright.agentic import backend_preflight as BP
    from nightwright.agentic import escalations as ESC
    BP.reset_noted()
    cfg = {"data_dir": str(tmp_path), "agentic": {"model_set": "claude"}}
    monkeypatch.setattr(S, "list_campaigns", lambda cfg, **k: [
        {"id": "c1", "state": "QUEUED", "model_set": "gpt", "project": "Meta-Tools"}])
    asked = []
    monkeypatch.setattr(BP, "check", lambda kind, environ=None, providers=None: (
        asked.append(providers), BP.NEEDS_KEY if "anthropic" in (providers or ()) else None)[1])
    assert BP.startup_check(cfg) is None
    assert asked == [["openai"]] and ESC.list_all(cfg, "open") == []


def test_review_project_of_an_outbox_spec_is_its_target(tmp_path, monkeypatch):
    spec = tmp_path / "outbox" / "Dir" / "X-0001.md"
    spec.parent.mkdir(parents=True)
    spec.write_text("---\nid: X-0001\ntarget_project: Target\n---\n")
    monkeypatch.setattr(SR, "_in_outbox", lambda c, p: True)
    assert SR._review_project({}, spec, tmp_path) == "Target"
    monkeypatch.setattr(SR, "_in_outbox", lambda c, p: False)
    monkeypatch.setattr("nightwright.agentic.gate_agent_tests.project_of", lambda c, r: None)
    assert SR._review_project({}, spec, tmp_path) is None


def test_the_pi_result_crosses_a_remote_run(tmp_path):
    sent = {"provider": "openai", "billing": "account", "plan": None, "plan_usage": None}
    base = dict(exit_code=0, timed_out=False, interrupted=False, duration_s=1.0,
                is_error=False, cost_usd=None)
    assert RPS._result_doc(R.RunResult(**base, pi=sent))["pi"] == sent
    assert "pi" not in RPS._result_doc(R.RunResult(**base))


def test_a_remote_run_falling_back_locally_is_held(tmp_path, monkeypatch):
    ran = []
    monkeypatch.setattr(R.PreflightHeldRunner, "run",
                        lambda self, req, **kw: ran.append(self.error))
    req = SimpleNamespace(pi_provider="openai", project="Meta-Tools", run_dir=tmp_path,
                          persona="implementer")
    RPS._local(SimpleNamespace(cfg=_cfg(tmp_path), local=R.PiRunner(), record=None), req, None)
    assert "not permitted" in ran[0]


def test_env_pi_records_a_refused_run_as_claude(tmp_path, monkeypatch):
    monkeypatch.setenv("NW_AGENTIC_RUNNER", "pi")
    cfg = _cfg(tmp_path)
    cfg["agentic"]["model_set"] = "gpt"
    req = _build(cfg, _state(tmp_path), tmp_path)
    assert (req.backend, req.runner) == ("claude", "claude")


def test_the_preflight_plan_follows_the_permission_and_the_tier_row(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    cfg["agentic"]["runner"] = "pi"
    st = _state(tmp_path, lean={"tiers": True})
    monkeypatch.setattr("nightwright.agentic.project.project_config",
                        lambda c, p: {"_root": str(tmp_path)})
    assert BP.spawn_plan(cfg, st, "test_reviewer") == ("claude", [], [])
    cfg["agentic"]["pi_consent"] = OK
    assert BP.spawn_plan(cfg, st, "test_reviewer") == (
        "pi", ["openai"], ["openai/gpt-6.2-sol"])
    assert BP.spawn_backend(cfg, st, "test_reviewer") == ("pi", ["openai"])


@pytest.mark.parametrize("persona, state, tier", [
    ("conformance_reviewer", {}, "judge"),
    ("adversarial_reviewer", {"deep_close": {"status": "pending"}}, "deep")])
def test_a_refused_set_run_with_tiers_on_takes_the_claude_row(tmp_path, persona, state, tier):
    from nightwright.agentic import tiers as T
    cfg = _cfg(tmp_path)
    cfg["agentic"]["model_set"] = "gpt"
    req = _build(cfg, _state(tmp_path, lean={"tiers": True}, **state), tmp_path, persona)
    row = T.tier_model(cfg, "claude", tier)
    assert (req.runner, req.tier, req.model) == ("claude", tier, row["model"])


def test_the_pin_warnings_stay_out_of_json(tmp_path, monkeypatch):
    repo = make_repo(tmp_path)
    cfg = make_cfg(tmp_path, repo, script(tmp_path, []))
    r = run_cli(cfg, monkeypatch, ["queue", "add", "SPEC-0001", "--model-set", "gpt"])
    assert "warning: provider openai is not permitted" in r.output and S.list_campaigns(cfg) == []
    cid = added(cfg, monkeypatch, "SPEC-0001", "--model-set", "gpt")        # parses the JSON
    r = run_cli(cfg, monkeypatch, ["queue", "backend", cid, "--model-set", "gpt", "--yes",
                                   "--json"])
    [part] = json.loads(r.output)["parts"]
    assert part["to"] == "gpt" and "openai" in part["warnings"][0]
