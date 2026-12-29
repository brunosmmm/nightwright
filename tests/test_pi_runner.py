"""SPEC-0465: PiRunner argv, map, remote job, doctor, tail helpers."""
import json
import re
from pathlib import Path

import pytest

from nightwright import doctor as D
from nightwright.agentic import queue as Q
from nightwright.agentic import runproc as RP
from nightwright.agentic import runner as R
from nightwright.agentic import tail as TL
from nightwright.agentic import worker as W
from nightwright.agentic import pi_map as PM
from nightwright.agentic.personas import IMPLEMENTER_SCHEMA

pytestmark = [pytest.mark.fast, pytest.mark.tree_guard]


def _req(tmp_path, **over):
    base = dict(
        persona="implementer", prompt="do the thing", system_append="invariant tail",
        cwd=tmp_path / "nw", model="anthropic/claude-sonnet-4-6", effort="high",
        max_budget_usd=4.0, timeout_s=30, permission_mode="bypassPermissions", read_only=False,
        allowed_tools=(), add_dirs=(tmp_path / "nw",), json_schema=IMPLEMENTER_SCHEMA, env={},
        run_dir=tmp_path / "runs" / "001",
        pi_provider="anthropic", pi_id="claude-sonnet-4-6", pi_thinking="high",
    )
    base.update(over)
    return R.RunRequest(**base)


def test_build_pi_argv_no_credential(tmp_path, monkeypatch):
    secret = "super-secret-api-key-not-anthropic-substr"
    monkeypatch.setenv("PI_PROBE_SECRET", secret)
    argv = R.build_pi_argv(_req(tmp_path, env={"PI_PROBE_SECRET": secret}))
    assert argv == [argv[0], argv[1], str(tmp_path / "runs" / "001")]
    assert Path(argv[0]).name == "node"
    assert argv[1].endswith("pi_exec.mjs") or "pi_exec.mjs" in argv[1]
    blob = " ".join(argv)
    assert secret not in blob
    assert "ANTHROPIC" not in blob


def test_with_agent_leaves_node(tmp_path):
    script = "/x/pi_exec.mjs"
    run = "run"
    argv, env = RP.with_agent(["node", script, run], {"PATH": "/bin"})
    assert argv == ["node", script, run]


def test_select_runner_pi():
    assert isinstance(R.select_runner({}, runner="pi"), R.PiRunner)


def test_map_pi_builtin():
    row = PM.map_pi_model("sonnet", "high", {})
    assert row == {
        "provider": "anthropic",
        "id": "claude-sonnet-4-6",
        "thinking": "high",
        "model": "anthropic/claude-sonnet-4-6",
    }
    haiku = PM.map_pi_model("haiku", "low", {})
    assert haiku["id"] == "claude-haiku-4-5" and haiku["thinking"] == "low"
    opus = PM.map_pi_model("opus", None, {})
    assert opus["id"] == "claude-opus-4-7" and opus["thinking"] == "high"


def test_map_pi_rejects_slug():
    with pytest.raises(ValueError, match="no Pi mapping"):
        PM.map_pi_model("grok-4.7-high", "high", {})


def test_map_pi_rejects_string_alias_value():
    problems = PM.validate_pi_map_doc(
        {"schema": PM.SCHEMA_ID, "aliases": {"sonnet": "claude-sonnet-4-6"}},
        origin="test", in_file=True)
    assert problems


@pytest.mark.parametrize("bad_id", ["a\tb", "a\nb"])
def test_map_pi_rejects_id_whitespace(bad_id):
    doc = {
        "schema": PM.SCHEMA_ID,
        "aliases": {
            "sonnet": {
                "high": {
                    "provider": "anthropic",
                    "id": bad_id,
                    "thinking": "high",
                },
            },
        },
    }
    problems = PM.validate_pi_map_doc(doc, origin="test", in_file=True)
    assert any("whitespace" in p for p in problems)


def test_map_pi_rejects_bad_provider_and_incomplete_effort():
    bad_prov = {
        "schema": PM.SCHEMA_ID,
        "aliases": {"sonnet": {"high": {"provider": "Bad_Name", "id": "x", "thinking": "high"}}},
    }
    assert PM.validate_pi_map_doc(bad_prov, origin="t", in_file=True)
    missing = {
        "schema": PM.SCHEMA_ID,
        "aliases": {"sonnet": {"high": {"provider": "anthropic", "id": "x"}}},
    }
    assert PM.validate_pi_map_doc(missing, origin="t", in_file=True)


def test_mapped_model_pi():
    cfg = {"agentic": {"runner": "pi"}}
    model, alias = R.mapped_model(cfg, "sonnet", "high")
    assert model == "anthropic/claude-sonnet-4-6" and alias == "sonnet"


def test_request_round_trip_pi_fields(tmp_path):
    req = _req(tmp_path)
    doc = R.request_to_job(req, tmp_path / "nw")
    assert doc["pi_provider"] == "anthropic"
    assert doc["pi_id"] == "claude-sonnet-4-6"
    back = R.request_from_job(doc, tmp_path / "nw", req.run_dir)
    assert back.pi_provider == "anthropic" and back.pi_thinking == "high"
    assert back.pi_id == "claude-sonnet-4-6"


def test_request_doc_omits_pi_for_cursor(tmp_path, monkeypatch):
    from nightwright.agentic import personas as PS
    from nightwright.agentic.profiles import resolve_profile

    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    cfg = {"data_dir": str(tmp_path / "d"), "agentic": {"runner": "cursor"}}
    wt = tmp_path / "wt"
    wt.mkdir()
    st = {"id": "c1", "repo": {"worktree": str(wt)}}
    req = PS.build_request(cfg, resolve_profile(cfg), {"_root": str(wt)}, st, "implementer",
                           run_dir=tmp_path / "runs" / "001-implementer")
    doc = R._request_doc(req, "t")
    assert "pi_provider" not in doc
    assert "pi_id" not in doc
    assert "pi_thinking" not in doc
    assert "system_append" not in doc or doc.get("system_append") in (None, "")


def test_request_doc_omits_pi_for_claude(tmp_path, monkeypatch):
    from nightwright.agentic import personas as PS
    from nightwright.agentic.profiles import resolve_profile

    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    cfg = {"agentic": {"runner": "claude"}, "data_dir": str(tmp_path / "d")}
    wt = tmp_path / "wt"
    wt.mkdir()
    st = {"id": "c1", "repo": {"worktree": str(wt)}}
    req = PS.build_request(cfg, resolve_profile(cfg), {"_root": str(wt)}, st, "implementer",
                           run_dir=tmp_path / "runs" / "001-implementer")
    doc = R._request_doc(req, "t")
    assert "pi_provider" not in doc
    assert "pi_id" not in doc
    assert "pi_thinking" not in doc
    pi_req = _req(tmp_path)
    pi_doc = R._request_doc(pi_req, "t")
    assert pi_doc.get("system_append") == "invariant tail"
    assert pi_doc["pi_provider"] == "anthropic"


def test_resolve_runner_pi_campaign(monkeypatch):
    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    cfg = {"agentic": {"runner": "claude"}}
    assert R.resolve_runner(cfg, campaign={"runner": "pi"}) == "pi"


def test_worker_validate_accepts_pi_runner():
    def bad(msg):
        raise AssertionError(msg)
    W._validate_persona({"run_id": "r1", "persona": "implementer", "read_only": True,
                         "timeout_s": 30, "max_budget_usd": 1.0, "runner": "pi",
                         "request": {"persona": "implementer", "prompt": "p",
                                     "system_append": "", "cwd": ".", "model": "m",
                                     "max_budget_usd": 1, "timeout_s": 30,
                                     "permission_mode": "x", "read_only": True,
                                     "allowed_tools": [], "add_dirs": [], "json_schema": {},
                                     "env": {}}}, bad)


def test_doctor_pi_skip_and_probe(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path / "d"), "agentic": {"runner": "claude"}}
    assert D.check_pi_agent(cfg)["status"] == "skip"
    cfg["agentic"]["runner"] = "pi"
    calls = []
    monkeypatch.setattr(RP, "probe_pi",
                        lambda providers, environ=None, run=None: (
                            calls.append(list(providers)),
                            {"ok": False, "error": "no node", "missing": providers})[1])
    fail = D.check_pi_agent(cfg)
    assert fail["status"] == "fail"
    assert fail["summary"] == "no node"
    assert set(calls[0]) == {"anthropic"}
    monkeypatch.setattr(RP, "probe_pi",
                        lambda providers, environ=None, run=None: {"ok": True, "missing": []})
    assert D.check_pi_agent(cfg)["status"] == "ok"


def test_doctor_pi_runs_when_campaign_pins_pi_on_claude_host(tmp_path, monkeypatch):
    from nightwright.agentic import store

    cfg = {"data_dir": str(tmp_path / "d"), "agentic": {"runner": "claude"}}
    store.create_campaign(cfg, {
        "id": "c-pi-pin", "spec_id": "SPEC-pi", "state": "IMPLEMENTING", "runner": "pi",
    })
    monkeypatch.setattr(RP, "probe_pi", lambda providers, **kw: {"ok": True, "missing": []})
    assert D.check_pi_agent(cfg)["status"] == "ok"


def test_doctor_pi_runs_when_project_runners_maps_pi(tmp_path, monkeypatch):
    cfg = {
        "data_dir": str(tmp_path / "d"),
        "agentic": {"runner": "claude", "project_runners": {"Meta-Tools": "pi"}},
    }
    calls = []
    monkeypatch.setattr(
        RP, "probe_pi",
        lambda providers, **kw: (calls.append(1), {"ok": False, "error": "no keys"})[1],
    )
    assert D.check_pi_agent(cfg)["status"] == "fail"
    assert calls


def test_load_pi_map_accepts_unquoted_thinking_off(tmp_path):
    p = tmp_path / "pi_map.yaml"
    p.write_text(
        "schema: nw.pi_map.v1\naliases:\n  sonnet:\n    low:\n"
        "      provider: anthropic\n      id: claude-sonnet-4-6\n      thinking: off\n",
        encoding="utf-8",
    )
    doc = PM._read_file(p, origin="test", required=True)
    assert doc["aliases"]["sonnet"]["low"]["thinking"] == "off"
    row = PM.map_pi_model("sonnet", "low", {"config_dir": str(tmp_path)})
    assert row["thinking"] == "off"


def test_map_pi_overlay_keeps_unmentioned_builtin_aliases(tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / "pi_map.yaml").write_text(
        "schema: nw.pi_map.v1\naliases:\n  sonnet:\n    high:\n"
        "      provider: openai\n      id: overlay-sonnet\n      thinking: high\n",
        encoding="utf-8",
    )
    cfg = {"config_dir": str(cfg_dir)}
    assert PM.map_pi_model("sonnet", "high", cfg)["id"] == "overlay-sonnet"
    assert PM.map_pi_model("haiku", "medium", cfg)["id"] == "claude-haiku-4-5"
    assert PM.map_pi_model("opus", "high", cfg)["id"] == "claude-opus-4-7"


def test_map_pi_overlay_order(tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / "pi_map.yaml").write_text(
        "schema: nw.pi_map.v1\naliases:\n  sonnet:\n    high:\n"
        "      provider: anthropic\n      id: user-file-sonnet\n      thinking: high\n",
        encoding="utf-8",
    )
    project = tmp_path / "proj"
    (project / ".nw").mkdir(parents=True)
    (project / ".nw" / "pi_map.yaml").write_text(
        "schema: nw.pi_map.v1\naliases:\n  sonnet:\n    high:\n"
        "      provider: openai\n      id: project-sonnet\n      thinking: high\n",
        encoding="utf-8",
    )
    cfg = {
        "config_dir": str(cfg_dir),
        "agentic": {
            "pi": {
                "aliases": {
                    "sonnet": {
                        "high": {
                            "provider": "anthropic",
                            "id": "config-yaml-sonnet",
                            "thinking": "high",
                        },
                        "medium": {
                            "provider": "anthropic",
                            "id": "config-sonnet",
                            "thinking": "medium",
                        },
                    }
                }
            }
        },
    }
    assert PM.map_pi_model("sonnet", "high", cfg)["id"] == "config-yaml-sonnet"
    assert PM.map_pi_model("sonnet", "medium", cfg)["id"] == "config-sonnet"
    assert PM.map_pi_model("sonnet", "high", cfg, project_root=project)["id"] == "project-sonnet"


def test_map_pi_config_dir_layer_without_higher_override(tmp_path):
    cfg_dir = tmp_path / "cfg"
    cfg_dir.mkdir()
    (cfg_dir / "pi_map.yaml").write_text(
        "schema: nw.pi_map.v1\naliases:\n  opus:\n    low:\n"
        "      provider: google\n      id: config-only-opus\n      thinking: low\n",
        encoding="utf-8",
    )
    cfg = {"config_dir": str(cfg_dir), "agentic": {}}
    row = PM.map_pi_model("opus", "low", cfg)
    assert row == {
        "provider": "google",
        "id": "config-only-opus",
        "thinking": "low",
        "model": "google/config-only-opus",
    }


def test_map_pi_haiku_default_medium():
    row = PM.map_pi_model("haiku", None, {})
    assert row["thinking"] == "medium"


def test_pi_prompt_text_is_req_prompt(tmp_path):
    req = _req(tmp_path, prompt="persona body only")
    assert R.PiRunner()._prompt_text(req) == "persona body only"


def test_redact_secrets_longest_first_substring():
    parent = "abcdefghijklmnopqrst"
    child = "abcdefgh"
    text = f"token={parent}"
    out = RP._redact_secrets(text, [child, parent])
    assert parent not in out
    assert child not in out
    assert "[redacted]" in out


def test_build_pi_argv_uses_resolved_node(tmp_path, monkeypatch):
    monkeypatch.setattr(RP, "_resolve_binary", lambda name, env=None: "/opt/node/bin/node")
    argv = R.build_pi_argv(_req(tmp_path))
    assert argv[0] == "/opt/node/bin/node"


def test_with_agent_preserves_pi_argv(tmp_path):
    script = "/pkg/pi_exec.mjs"
    run = str(tmp_path / "runs" / "001")
    argv, _ = RP.with_agent(["/abs/node", script, run], {"PATH": "/bin"})
    assert argv == ["/abs/node", script, run]


def test_no_python_imports_pi_package():
    root = Path(__file__).resolve().parent.parent / "src" / "nightwright"
    pkg = "@earendil-works/pi-coding-agent"
    hits = []
    for py in root.rglob("*.py"):
        if py.name == "doctor.py":
            continue
        text = py.read_text(encoding="utf-8", errors="replace")
        if pkg in text or (
            "pi-coding-agent" in text and "install @" not in text
        ):
            hits.append(str(py.relative_to(root.parent.parent)))
    assert hits == []


def test_personas_build_request_pi_fields(tmp_path, monkeypatch):
    from nightwright.agentic import personas as PS
    from nightwright.agentic.profiles import resolve_profile

    monkeypatch.delenv("NW_AGENTIC_RUNNER", raising=False)
    cfg = {"agentic": {"runner": "pi"}, "data_dir": str(tmp_path / "d")}
    wt = tmp_path / "wt"
    wt.mkdir()
    st = {"id": "c1", "repo": {"worktree": str(wt)}}
    req = PS.build_request(cfg, resolve_profile(cfg), {"_root": str(wt)}, st, "implementer",
                           run_dir=tmp_path / "runs" / "001-implementer")
    assert req.model == "anthropic/claude-sonnet-4-6"
    assert req.pi_provider == "anthropic"
    assert req.pi_id == "claude-sonnet-4-6"
    assert req.pi_thinking == "high"


def test_remote_header_runner_pi(tmp_path, monkeypatch):
    from nightwright.agentic import remote_personas as RPS
    from nightwright.agentic import remote_gates as RG

    req = _req(tmp_path)
    w = {"name": "box", "ssh": "nw@box", "kinds": ["persona"], "slots": 1}
    state = {
        "id": "c1", "spec_id": "c1",
        "repo": {"worktree": str(tmp_path), "base": "main"},
    }
    cfg = {"agentic": {"runner": "pi"}, "data_dir": str(tmp_path / "d")}
    bundle = tmp_path / "bundle.tgz"
    bundle.write_bytes(b"x")
    sha = "a" * 40
    monkeypatch.setattr(RG, "cut", lambda *a, **k: ("k", sha, sha, {}, 1))
    h = RPS._header(cfg, w, state, req, "job-1", bundle)
    assert h["payload"]["runner"] == "pi"


def test_run_job_pi_ensure_pi_skips_claude_requirement(tmp_path, monkeypatch):
    from nightwright.agentic import remote_personas as RPS
    import threading

    monkeypatch.setattr(RP, "resolve_claude", lambda environ=None: None)
    ensured = []
    monkeypatch.setattr(
        RP,
        "ensure_pi_persona",
        lambda p, environ=None: ensured.append(p) or {"ok": True},
    )
    req = _req(tmp_path, pi_provider="anthropic", pi_id="job-model", pi_thinking="low")
    seen = []

    class CapturingPi(R.PiRunner):
        def run(self, r):
            seen.append(r)
            return R.RunResult(
                exit_code=0, timed_out=False, interrupted=False, duration_s=0.1,
                is_error=False, cost_usd=None,
            )

    monkeypatch.setattr(R, "PiRunner", CapturingPi)
    monkeypatch.setattr(RPS, "_tree_git", lambda *a, **k: "")
    monkeypatch.setattr(W, "_git", lambda *a, **k: type("P", (), {"returncode": 0})())

    kinds = []

    class Frames:
        def emit(self, kind, **kw):
            kinds.append(kind)

    job = tmp_path / "job"
    job.mkdir()
    (job / "tree").mkdir()
    (job / "run").mkdir()
    worker_cfg = {
        "data_dir": str(tmp_path),
        "agentic": {
            "runner": "claude",
            "pi": {
                "aliases": {
                    "sonnet": {
                        "high": {
                            "provider": "openai",
                            "id": "worker-wrong",
                            "thinking": "high",
                        }
                    }
                }
            },
        },
    }
    h = {
        "job_id": "j",
        "payload": {
            "runner": "pi", "read_only": True, "persona": "implementer",
            "request": R.request_to_job(req, tmp_path),
        },
    }
    RPS.run_job(worker_cfg, h, job, Frames(), threading.Event())
    assert ensured == ["anthropic"]
    assert kinds[0] == "started"
    assert len(seen) == 1
    assert seen[0].pi_provider == "anthropic"
    assert seen[0].pi_id == "job-model"
    assert seen[0].pi_thinking == "low"


def test_ensure_pi_persona_provider_only(tmp_path, monkeypatch):
    calls = []
    def fake_probe(providers, environ=None, run=None):
        calls.append(providers)
        return {"ok": providers == ["openai"], "missing": []}
    monkeypatch.setattr(RP, "probe_pi", fake_probe)
    with pytest.raises(FileNotFoundError):
        RP.ensure_pi_persona("anthropic")
    assert calls == [["anthropic"]]
    RP.ensure_pi_persona("openai")


def test_renderer_feed_pi_read_tool():
    ev = {"type": "assistant", "message": {"role": "assistant", "content": [
        {"type": "tool_use", "id": "t1", "name": "read", "input": {"path": "x"}},
    ]}}
    lines = TL.Renderer().feed_line(json.dumps(ev))
    assert lines and lines[0].plain.strip()
    assert lines[0].plain.count("read")


def test_parse_result_pi_zero_cost_is_real_zero(tmp_path):
    raw = {
        "type": "result",
        "is_error": False,
        "result": json.dumps({"status": "done", "summary": "ok"}),
        "total_cost_usd": 0,
        "session_id": "s0",
        "usage": {"input_tokens": 1, "output_tokens": 1},
    }
    p = R.parse_result(json.dumps(raw), IMPLEMENTER_SCHEMA, exit_code=0)
    assert p["cost_usd"] == 0.0
    assert p["verdict"]["status"] == "done"


def test_extract_result_pi_stream(tmp_path):
    d = tmp_path / "run"
    d.mkdir()
    usage = {
        "input_tokens": 10,
        "output_tokens": 5,
        "cache_read_tokens": 2,
        "cache_write_tokens": 1,
        "cache_read_input_tokens": 2,
        "cache_creation_input_tokens": 1,
    }
    result = {"type": "result", "result": json.dumps({"status": "done", "summary": "ok"}),
              "total_cost_usd": 0.01, "session_id": "s1", "usage": usage}
    (d / "stream.jsonl").write_text(json.dumps({"type": "assistant", "message": {}}) + "\n"
                                + json.dumps(result) + "\n", encoding="utf-8")
    assert RP.extract_result(d)
    raw = json.loads((d / "result.json").read_text())
    assert raw["type"] == "result"
    p = R.parse_result(json.dumps(raw), IMPLEMENTER_SCHEMA, exit_code=0)
    assert p["verdict"]["status"] == "done" and p["cost_usd"] == 0.01
    assert raw.get("session_id") == "s1"
    assert raw["usage"]["cache_read_input_tokens"] == raw["usage"]["cache_read_tokens"]
    assert raw["usage"]["cache_creation_input_tokens"] == raw["usage"]["cache_write_tokens"]


def test_pi_launch_json_stream_no_provider_key(tmp_path, monkeypatch):
    run_dir = tmp_path / "runs" / "001"
    run_dir.mkdir(parents=True)
    wt = tmp_path / "nw"
    wt.mkdir()
    class StopLaunch(Exception):
        pass

    secret = "sk-ant-launch-credential-test-unique"
    monkeypatch.setenv("ANTHROPIC_API_KEY", secret)
    req = _req(tmp_path, run_dir=run_dir, cwd=wt, env={})

    def popen(*args, **kwargs):
        launch = json.loads((run_dir / "launch.json").read_text(encoding="utf-8"))
        assert launch.get("stream") is True
        assert launch.get("cwd") == str(wt)
        blob = json.dumps(launch)
        assert "pi_provider" not in blob
        assert secret not in blob
        assert "ANTHROPIC" not in blob
        env_blob = json.dumps(launch.get("env") or {})
        assert secret not in env_blob
        raise StopLaunch()

    monkeypatch.setattr("subprocess.Popen", popen)
    with pytest.raises(StopLaunch):
        R.PiRunner(stream=True).run(req)


def test_queue_pin_pi(tmp_path):
    assert Q._campaign_runner_pin("pi") == {"runner": "pi"}


def test_plan_backend_pi(tmp_path):
    from nightwright.agentic import store
    cfg = {"data_dir": str(tmp_path / "data")}
    cid = "SPEC-pi"
    store.create_campaign(cfg, {"id": cid, "spec_id": "SPEC-pi", "state": "IMPLEMENTING"})
    plan = Q.plan_backend(cfg, cid, "pi")
    Q.apply_backend(cfg, plan)
    assert store.read_state(cfg, cid)["runner"] == "pi"


def test_queue_backend_host_accepts_pi(tmp_path, monkeypatch):
    from click.testing import CliRunner
    from nightwright.cli import cli

    cfg = {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config")}
    (tmp_path / "config").mkdir(parents=True)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    run = CliRunner().invoke(cli, ["queue", "backend", "pi", "--host", "--yes"])
    assert run.exit_code == 0, run.output
    assert "runner: pi" in (tmp_path / "config" / "config.yaml").read_text(encoding="utf-8")


def test_probe_pi_subprocess_argv_and_no_key_text(tmp_path, monkeypatch):
    import subprocess

    PROBE_KEY = "probe-sentinel-key-xyzzy"
    monkeypatch.setenv("ANTHROPIC_API_KEY", PROBE_KEY)
    calls = []
    script = RP._pi_exec_script()

    def fake_run(argv, **kw):
        calls.append(argv)
        return subprocess.CompletedProcess(
            argv, 0,
            stdout=json.dumps({"ok": True, "missing": [], "error": PROBE_KEY}),
            stderr="")

    monkeypatch.setattr(RP, "_resolve_binary", lambda name, env=None: "/bin/node" if name == "node" else None)
    monkeypatch.setenv("CI", "true")
    rec = RP.probe_pi(["anthropic", "openai"], run=fake_run)
    assert rec["ok"] is True
    assert calls[0][:3] == ["/bin/node", str(script), "--probe"]
    assert calls[0][3:] == ["anthropic", "openai"]
    blob = json.dumps(rec)
    assert PROBE_KEY not in blob

    monkeypatch.setattr(RP, "_resolve_binary", lambda name, env=None: None)
    assert RP.probe_pi(["anthropic"], run=fake_run)["error"] == "node not found on PATH"

    def fake_missing(argv, **kw):
        return subprocess.CompletedProcess(
            argv, 1,
            stdout=json.dumps({"ok": False, "missing": ["anthropic"], "error": None}),
            stderr="")
    assert RP.probe_pi(["anthropic"], run=fake_missing)["ok"] is False


def test_doctor_pi_unions_project_map_providers(tmp_path, monkeypatch):
    from nightwright.agentic import store

    cfg = {"data_dir": str(tmp_path / "d"), "agentic": {"runner": "pi"}}
    wt = tmp_path / "wt"
    wt.mkdir()
    (wt / ".nw").mkdir()
    (wt / ".nw" / "pi_map.yaml").write_text(
        "schema: nw.pi_map.v1\naliases:\n  sonnet:\n    high:\n"
        "      provider: openai\n      id: x\n      thinking: high\n",
        encoding="utf-8",
    )
    store.create_campaign(cfg, {
        "id": "c-pi", "spec_id": "SPEC-pi", "state": "IMPLEMENTING",
        "repo": {"worktree": str(wt)},
    })
    calls = []
    monkeypatch.setattr(RP, "probe_pi", lambda providers, **kw: (calls.append(list(providers)), {"ok": True, "missing": []})[1])
    D.check_pi_agent(cfg)
    assert set(calls[0]) == {"anthropic", "openai"}


def test_spec_review_run_request_pi_fields(tmp_path, monkeypatch):
    from nightwright.agentic import spec_review as SR

    spec = tmp_path / "docs" / "specs"
    spec.mkdir(parents=True)
    p = spec / "0999-test.md"
    p.write_text(
        "---\nid: SPEC-0999\nstatus: accepted\n---\n# Test\n",
        encoding="utf-8",
    )
    cfg = {"data_dir": str(tmp_path / "d"), "agentic": {"runner": "pi"}}
    captured = []

    class CapRunner(R.PiRunner):
        def run(self, req):
            captured.append(req)
            assert Path(req.env["TMPDIR"]).is_dir()
            raise ValueError("stop after capture")

    monkeypatch.setattr("nightwright.agentic.spec_review.select_runner", lambda c: CapRunner())
    monkeypatch.setattr(SR, "journal_start", lambda *a, **k: None)
    monkeypatch.setattr(SR, "journal_end", lambda *a, **k: None)
    monkeypatch.setattr(SR, "review_payload", lambda *a, **k: {})
    monkeypatch.setattr(SR, "save_review", lambda *a, **k: tmp_path / "review.json")
    with pytest.raises(ValueError, match="stop after capture"):
        SR.run_spec_review(cfg, p, "SPEC-0999")
    req = captured[0]
    assert req.model == "anthropic/claude-sonnet-4-6"
    assert req.pi_provider == "anthropic"
    assert req.pi_id == "claude-sonnet-4-6"
    assert req.pi_thinking == "high"
    env = req.env
    assert env.get("TMPDIR") == env.get("TEMP") == env.get("TMP")
    assert not Path(env["TMPDIR"]).exists()        # removed when the review ends (SPEC-0713)
    assert Path(env["TMPDIR"]).parent == req.run_dir


def test_validate_runner_cfg_accepts_pi():
    Q.validate_runner_cfg({"agentic": {"poll_interval_s": 1, "lease_ttl_s": 5, "runner": "pi"}})


def test_validate_runner_cfg_rejects_invalid_agentic_pi():
    with pytest.raises(ValueError, match="invalid pi map"):
        Q.validate_runner_cfg({
            "agentic": {
                "poll_interval_s": 1,
                "lease_ttl_s": 5,
                "runner": "pi",
                "pi": {"aliases": {"sonnet": "claude-sonnet-4-6"}},
            },
        })


def test_project_agents_runner_accepts_pi(tmp_path):
    from nightwright.agentic import project as P

    p = tmp_path / "project.yaml"
    p.write_text("schema: nw.project.v1\nagents:\n  runner: pi\n", encoding="utf-8")
    assert P.load_project_config(p)["agents"]["runner"] == "pi"


def test_queue_cli_runner_choices_include_pi_exclude_conductor():
    from nightwright.cli import cli

    add = cli.commands["queue"].commands["add"]
    backend = cli.commands["queue"].commands["backend"]
    add_runner = next(p for p in add.params if p.name == "runner")
    backend_runner = next(p for p in backend.params if p.name == "runner")
    assert "pi" in add_runner.type.choices
    assert "pi" in backend_runner.type.choices
    cond = cli.commands["queue"].commands["conductor-launch"]
    stew = cli.commands["queue"].commands["steward-launch"]
    assert "pi" not in next(p for p in cond.params if p.name == "runner").type.choices
    assert "pi" not in next(p for p in stew.params if p.name == "runner").type.choices


def test_pi_tail_spec_0451_identity_and_0452_depends_on():
    """SPEC-0471: lock 0451-tail-marks-spoken-lines.md; SPEC-0452 depends_on."""
    repo = Path(__file__).resolve().parents[1]
    tail_id = "SPEC-" + "0451"
    tail = (repo / "docs/specs/0451-tail-marks-spoken-lines.md").read_text(encoding="utf-8")
    fm, body = tail.split("---", 2)[1], tail.split("---", 2)[2]
    assert re.search(r"^id:\s*(\S+)", fm, re.M).group(1) == tail_id
    assert (
        re.search(r"^title:\s*(.+)$", fm, re.M).group(1).strip()
        == "The run tail marks the agent's spoken lines"
    )
    assert "Each spoken line starts with a marker" in body
    assert "Spoken lines render as" in body

    verdict = (repo / "docs/specs/0452-tail-renders-spoken-verdicts.md").read_text(encoding="utf-8")
    vfm = verdict.split("---", 2)[1]
    deps = re.search(r"^depends_on:\s*\[(.*?)\]", vfm, re.M).group(1)
    assert tail_id in [x.strip() for x in deps.split(",")]


def test_pi_sources_cite_spec_0465():
    """SPEC-0471: Pi runner sources must cite SPEC-0465, not the tail spec id."""
    repo = Path(__file__).resolve().parents[1]
    forbidden = "SPEC-" + "0451"
    required = "SPEC-0465"
    paths = [
        repo / "src/nightwright/agentic/pi_exec.mjs",
        repo / "src/nightwright/agentic/pi_map.py",
        repo / "src/nightwright/agentic/pi_map.yaml",
        repo / "src/nightwright/agentic/runner.py",
        repo / "src/nightwright/agentic/runproc.py",
        repo / "src/nightwright/agentic/cli_worker.py",
        repo / "src/nightwright/agentic/worker.py",
        repo / "src/nightwright/agentic/remote_personas.py",
        repo / "src/nightwright/doctor.py",
        repo / "tests/test_pi_exec_js.py",
        repo / "tests/test_rich_output_guard.py",
        Path(__file__).resolve(),
    ]
    forbidden_hits = []
    missing_required = []
    for p in paths:
        text = p.read_text(encoding="utf-8")
        if forbidden in text:
            forbidden_hits.append(str(p.relative_to(repo)))
        if required not in text:
            missing_required.append(str(p.relative_to(repo)))
    assert forbidden_hits == [], f"Pi sources must not cite {forbidden}: {forbidden_hits}"
    assert missing_required == [], f"Pi sources must cite {required}: {missing_required}"


@pytest.mark.parametrize("sent", [
    {"provider": "openai", "billing": "account", "plan": "plus",
     "plan_usage": {"primary_pct": 12.5, "primary_reset": 1900000000,
                    "secondary_pct": 40, "secondary_reset": 1900003600}},
    {"provider": "openai", "billing": "api_key", "plan": None, "plan_usage": None}])
def test_provider_billing_and_usage_reach_the_run_record(tmp_path, sent):      # SPEC-0891
    req = _req(tmp_path, pi_provider="openai", pi_id="gpt-6.2-sol")
    req.run_dir.mkdir(parents=True)
    line = {"type": "result", "subtype": "success", "is_error": False, "result": "{}",
            "usage": {}, "total_cost_usd": None, **sent}
    parsed = R.parse_result(json.dumps(line), {}, exit_code=0)
    R.write_run_record(req, R.RunResult(exit_code=0, timed_out=False, interrupted=False,
                                        duration_s=1.0, **parsed), "2026-01-01T00:00:00Z")
    rec = json.loads((req.run_dir / "run.json").read_text())
    assert {k: rec[k] for k in R.PI_KEYS} == sent
    killed = R.RunResult(exit_code=-9, timed_out=True, interrupted=False, duration_s=1.0,
                         is_error=True, cost_usd=None)          # no result line at all
    R.write_run_record(req, killed, "2026-01-01T00:00:00Z")
    rec = json.loads((req.run_dir / "run.json").read_text())
    assert {k: rec[k] for k in R.PI_KEYS} == {"provider": "openai", "billing": None,
                                              "plan": None, "plan_usage": None}
    R.write_run_record(_req(tmp_path, pi_provider=None, pi_id=None), killed,
                       "2026-01-01T00:00:00Z")                          # another backend
    assert not set(R.PI_KEYS) & set(json.loads((req.run_dir / "run.json").read_text()))
