"""SPEC-0605: `nw digest --pending` — the deterministic nw.digest.v1 core, the opt-in cached
model paragraph and the CLI-owned cache files. The model command is always a fake."""
import datetime as dt
import json
import os
import sys
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest
from click.testing import CliRunner

from nightwright import digest as D
from nightwright import explore as X
from nightwright import org_write as W
from nightwright import report as R
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as EV
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.cli import cli

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
NOW = dt.datetime(2026, 11, 28, 12, 0, 0, tzinfo=ZoneInfo("America/New_York"))


def _cfg(tmp_path, **extra):
    org = tmp_path / "org"
    org.mkdir()
    specs = tmp_path / "specs"
    specs.mkdir()
    for name in ("TEMPLATE.md", "TEMPLATE-epic.md"):
        (specs / name).write_text((ROOT / "docs" / "specs" / name).read_text())
    cfg = {
        "org_files": [str(org)],
        "org_todo_keywords": ["TODO", "|", "DONE"],
        "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "EXPORTED",
                              "DROPPED"],
        "timezone": "America/New_York", "_tz": ZoneInfo("America/New_York"),
        "data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config"),
        "cache_dir": str(tmp_path / "cache"),
        "org_capture_file": str(org / "inbox.org"), "org_ideas_file": str(org / "ideas.org"),
        "specs_dir": str(specs), "outbox_dir": str(tmp_path / "outbox"),
        "outbox_targets": {}, "project_axis": "bucket", "hub_noise_states": ["CATEGORIZE"],
        "hub_tasks_cap": 40, "agentic": {"lease_ttl_s": 120},
    }
    cfg.update(extra)
    return cfg


def _spec(cfg, num, status="in-progress", updated="2026-11-27"):
    (Path(cfg["specs_dir"]) / f"{num:04d}-x.md").write_text(
        f'---\nid: SPEC-{num:04d}\ntitle: "Spec {num}"\nstatus: {status}\nkind: feature\n'
        f"created: 2026-01-01\nupdated: {updated}\n---\n\n## Summary\n\nx\n", encoding="utf-8")


def _camp(cfg, cid, state="PARKED", reason=None, project="Meta-Tools", spec_id=None, **over):
    st = {"id": cid, "spec_id": spec_id or cid[:9], "project": project, "profile": "balanced",
          "state": state, "repo": {"base": "main"},
          "park": ({"reason": reason, "detail": "d", "since": "2026-11-28T10:00:00-05:00",
                    "resume_to": "IMPLEMENTING"} if state == "PARKED" else None),
          "counters": {"loops": 0, "runs": 0, "parks": 0},
          "cost": {"total_usd": 0.0, "cap_usd": 10.0}}
    st.update(over)
    S.create_campaign(cfg, st)
    return cid


def _esc(cfg, cid, question="ship it?"):
    plan = ESC.plan_escalate(cfg, cid, question=question, options=["yes", "no"], recommend=1,
                             topic="scope")
    return ESC.apply_escalate(cfg, plan)


def _sub(tmp_path, name):
    d = tmp_path / name
    d.mkdir()
    return d


def _fake_model(tmp_path, *, fail=False, out="Two things need you."):
    """An argv-list model command that logs each run to a file."""
    log = tmp_path / "model.log"
    script = tmp_path / "fakemodel.py"
    script.write_text(
        "import sys\n"
        f"open({str(log)!r}, 'a').write('run\\n')\n"
        f"sys.stdin.read()\n"
        + ("sys.exit(3)\n" if fail else f"print({out!r})\n"))
    return [sys.executable, str(script)], log


def _runs(log):
    return log.read_text().count("run") if log.exists() else 0


@pytest.fixture
def world(tmp_path):
    cfg = _cfg(tmp_path)
    _spec(cfg, 1, updated="2026-11-01")                  # stale in-progress, no campaign
    _spec(cfg, 2, updated="2026-11-27")                  # young
    _spec(cfg, 3, updated="2026-10-01")                  # old but has a live campaign
    _camp(cfg, "SPEC-0003-20261101-aaaa", "IMPLEMENTING")
    _camp(cfg, "SPEC-0010-20261101-bbbb", reason="main_not_on_base")        # human
    _camp(cfg, "SPEC-0011-20261101-cccc", reason="loop_exhausted")          # conductor
    _camp(cfg, "SPEC-0012-20261101-dddd", reason="human_decision")
    _esc(cfg, "SPEC-0012-20261101-dddd")
    return cfg


def _build(cfg, **kw):
    return D.build(cfg, now=NOW, **kw)


def _keys(p, cls):
    return [i["key"] for i in p[cls]]


# ---- schema ------------------------------------------------------------------------------

def test_payload_schema_and_keys(world, monkeypatch):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: world)
    r = CliRunner().invoke(cli, ["digest", "--pending", "--json"])
    assert r.exit_code == 0, r.output
    p = json.loads(r.output)
    assert p["schema"] == "nw.digest.v1"
    for k in ("generated_at", "scope", "needs_you", "fyi", "counts", "next_action", "clocked",
              "fingerprint", "prose"):
        assert k in p
    assert p["prose"] is None and p["scope"] == {"project": None}
    assert p["counts"] == {"needs_you": len(p["needs_you"]), "fyi": len(p["fyi"])}
    for i in p["needs_you"] + p["fyi"]:
        assert set(i) == {"kind", "key", "title", "detail", "class", "ref", "age_s", "command"}


def test_bare_digest_output_unchanged(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    calls = []
    monkeypatch.setattr(R, "digest", lambda cfg, **kw: calls.append(kw))
    for args in ([], ["--week"], ["-w", "2026-07-06"], ["--last", "7"], ["--by", "project"]):
        assert CliRunner().invoke(cli, ["digest", *args]).exit_code == 0
    assert calls == [{"day": "now", "by": None}, {"week": "now", "by": None},
                     {"week": "2026-07-06", "by": None}, {"last": 7, "by": None},
                     {"day": "now", "by": "project"}]


def test_pending_flag_conflicts(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    run = lambda *a: CliRunner().invoke(cli, ["digest", *a])        # noqa: E731
    for args in (["--pending", "--week"], ["--pending", "--last", "3"],
                 ["--pending", "--by", "project"], ["--pending", "2026-07-06"],
                 ["--prose"], ["--refresh"], ["--project", "X"], ["--json"],
                 ["--pending", "--refresh"]):
        r = run(*args)
        assert r.exit_code == 2, (args, r.output)
    assert not (Path(cfg["cache_dir"]) / "digest").exists()


# ---- classification ----------------------------------------------------------------------

def test_open_escalation_folds_park(world):
    p = _build(world)
    assert _keys(p, "needs_you").count("escalation:ESC-0001") == 1
    assert "campaign:SPEC-0012-20261101-dddd" not in _keys(p, "needs_you") + _keys(p, "fyi")
    esc = next(i for i in p["needs_you"] if i["kind"] == "open_escalation")
    assert esc["ref"]["campaign"] == "SPEC-0012-20261101-dddd"
    assert esc["command"] == "nw escalations show ESC-0001"


def test_park_owner_classification(world, monkeypatch):
    seen = []
    real = Q.park_view
    monkeypatch.setattr(Q, "park_view", lambda cfg, st, now, sett: (
        seen.append((st["id"], now, sett)) or real(cfg, st, now, sett)))
    p = _build(world)
    assert "campaign:SPEC-0010-20261101-bbbb" in _keys(p, "needs_you")
    assert "campaign:SPEC-0011-20261101-cccc" in _keys(p, "fyi")
    assert {c for c, _, _ in seen} == {"SPEC-0010-20261101-bbbb", "SPEC-0011-20261101-cccc"}
    assert all(now == NOW and sett == EV.settings(world) for _, now, sett in seen)


def test_project_scope_filters_campaigns_and_specs(world):
    _camp(world, "SPEC-0020-20261101-eeee", reason="main_not_on_base", project="acme")
    p = _build(world, project="acme")
    assert _keys(p, "needs_you") == ["campaign:SPEC-0020-20261101-eeee"]
    assert p["fyi"] == [] and p["scope"] == {"project": "acme"}


def test_stale_spec_rule(world):
    keys = _keys(_build(world), "fyi")
    assert "spec:SPEC-0001" in keys                     # old, no campaign
    assert "spec:SPEC-0002" not in keys                 # young
    assert "spec:SPEC-0003" not in keys                 # live campaign
    world["digest"] = {"stale_days": 100}
    assert "spec:SPEC-0001" not in _keys(_build(world), "fyi")


def test_idea_no_summary_rule(tmp_path):
    cfg = _cfg(tmp_path)
    W.add_idea(cfg, "bare idea")
    W.add_idea(cfg, "described idea")
    X.set_summary(cfg, "IDEA-002", "It does a thing.")
    keys = _keys(_build(cfg), "fyi")
    assert "idea:IDEA-001" in keys and "idea:IDEA-002" not in keys


# ---- next_action, clocked ----------------------------------------------------------------

def test_next_action_order(world, tmp_path):
    p = _build(world)
    assert p["next_action"]["key"] == p["needs_you"][0]["key"]
    assert p["next_action"]["command"] == p["needs_you"][0]["command"]
    ages = [i["age_s"] for i in p["needs_you"]]
    assert ages == sorted(ages, reverse=True)
    only_fyi = _cfg(_sub(tmp_path, "b"))
    _spec(only_fyi, 1, updated="2026-01-01")
    p2 = _build(only_fyi)
    assert p2["needs_you"] == [] and p2["next_action"]["key"] == "spec:SPEC-0001"
    empty = _cfg(_sub(tmp_path, "c"))
    p3 = _build(empty)
    assert p3["next_action"] is None and p3["counts"] == {"needs_you": 0, "fyi": 0}


def test_clocked_per_spec(tmp_path):
    cfg = _cfg(tmp_path)
    for n in (1, 2, 3):
        W.add_idea(cfg, f"idea {n}")
    for iid, spec in (("IDEA-001", "SPEC-0123"), ("IDEA-002", "SPEC-0123"), ("IDEA-003", "SPEC-0124")):
        W.set_property(cfg, X.resolve_selector(cfg, iid), "SPEC", spec)
    tz = cfg["_tz"]
    for iid, h in (("IDEA-001", 1), ("IDEA-002", 1.5)):
        start = dt.datetime(2026, 7, 25, 10, 0, tzinfo=tz)
        W.clock_in(cfg, iid, when=start)
        W.clock_out(cfg, iid, when=start + dt.timedelta(hours=h))
    W.clock_in(cfg, "IDEA-003", when=dt.datetime(2026, 7, 25, 10, 0, tzinfo=tz))   # open: 0h
    p = _build(cfg)
    assert p["clocked"] == [{"spec_id": "SPEC-0123", "hours": 2.5}]


# ---- determinism and failure ------------------------------------------------------------

def test_build_deterministic(world):
    a, b = _build(world), _build(world)
    assert json.dumps(a, sort_keys=True) == json.dumps(b, sort_keys=True)


def test_fingerprint_ignores_age(world):
    a = _build(world)
    later = D.build(world, now=NOW + dt.timedelta(days=3))
    assert [i["age_s"] for i in later["fyi"]] != [i["age_s"] for i in a["fyi"]]
    assert a["fingerprint"] == later["fingerprint"]
    _camp(world, "SPEC-0030-20261101-ffff", reason="restart")
    assert _build(world)["fingerprint"] != a["fingerprint"]


def test_source_failure_adds_errors_entry(world, monkeypatch, tmp_path):
    assert "errors" not in _build(world)                 # healthy sources add no key
    def boom(cfg):
        raise RuntimeError("escalation store unreadable")
    monkeypatch.setattr(ESC, "open_live", boom)
    p = _build(world)
    assert p["errors"] == [{"source": "escalations", "error": "escalation store unreadable"}]
    assert "campaign:SPEC-0012-20261101-dddd" in _keys(p, "needs_you")      # no longer folded
    assert "campaign:SPEC-0010-20261101-bbbb" in _keys(p, "needs_you")
    monkeypatch.setattr("nightwright.cli.load_config", lambda: world)
    r = CliRunner().invoke(cli, ["digest", "--pending", "--json"])
    assert r.exit_code == 0 and json.loads(r.output)["errors"][0]["source"] == "escalations"


# ---- prose -------------------------------------------------------------------------------

def _invoke(cfg, monkeypatch, *args):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    r = CliRunner().invoke(cli, ["digest", "--pending", "--json", *args])
    assert r.exit_code == 0, r.output
    return json.loads(r.output)


def test_no_model_call_without_prose(world, tmp_path, monkeypatch):
    argv, log = _fake_model(tmp_path)
    world["digest"] = {"prose": {"command": argv}}
    D._write_json(D.cache_path(world, "prose", None),
                  {"text": "old", "generated_at": NOW.isoformat(), "fingerprint": "x", "model": "m"})
    for _ in range(2):
        p = _invoke(world, monkeypatch)
        assert p["prose"]["text"] == "old"
    p = _invoke(world, monkeypatch)
    assert _runs(log) == 0
    D.attach_prose(world, _build(world))
    assert _runs(log) == 0
    p = _build(world)
    assert p["prose"] is None                        # build() never attaches prose


def test_prose_cache_reuse_refresh_and_expiry(world, tmp_path, monkeypatch):
    argv, log = _fake_model(tmp_path)
    world["digest"] = {"prose": {"command": argv, "max_age_s": 1000}}
    p = D.attach_prose(world, _build(world), generate=True, now=NOW)
    assert _runs(log) == 1 and p["prose"]["text"] == "Two things need you."
    assert p["prose"]["stale"] is False
    path = D.cache_path(world, "prose", None)
    rec = json.loads(path.read_text())
    assert set(rec) == {"text", "generated_at", "fingerprint", "model"}
    D.attach_prose(world, _build(world), generate=True, now=NOW + dt.timedelta(seconds=10))
    assert _runs(log) == 1                                              # young + same fingerprint
    D.attach_prose(world, _build(world), generate=True, refresh=True, now=NOW)
    assert _runs(log) == 2                                              # --refresh
    D.attach_prose(world, _build(world), generate=True, now=NOW + dt.timedelta(seconds=5000))
    assert _runs(log) == 3                                              # expired
    _camp(world, "SPEC-0030-20261101-ffff", reason="restart")
    D.attach_prose(world, _build(world), generate=True, now=NOW + dt.timedelta(seconds=5000))
    assert _runs(log) == 4                                              # fingerprint changed


def test_prose_stale_flag(world, tmp_path):
    argv, log = _fake_model(tmp_path)
    world["digest"] = {"prose": {"command": argv}}
    D.attach_prose(world, _build(world), generate=True, now=NOW)
    _camp(world, "SPEC-0030-20261101-ffff", reason="restart")
    p = D.attach_prose(world, _build(world))                            # no --prose
    assert p["prose"]["stale"] is True and _runs(log) == 1


def test_prose_command_missing_or_failing(world, tmp_path):
    cases = [["/nonexistent/model-cmd"], _fake_model(tmp_path, fail=True)[0],
             [sys.executable, "-c", "import time; time.sleep(5)"], []]
    for argv in cases:
        world["digest"] = {"prose": {"command": argv, "timeout_s": 0.5}}
        p = D.attach_prose(world, _build(world), generate=True, now=NOW)
        assert p["prose"] is None
        assert [e["source"] for e in p["errors"]] == ["prose"]
    # a stale cache survives a failing refresh
    ok, _ = _fake_model(_sub(tmp_path, "ok"))
    world["digest"] = {"prose": {"command": ok}}
    D.attach_prose(world, _build(world), generate=True, now=NOW)
    world["digest"] = {"prose": {"command": ["/nonexistent/model-cmd"]}}
    p = D.attach_prose(world, _build(world), generate=True, refresh=True, now=NOW)
    assert p["prose"]["text"] == "Two things need you." and p["errors"][0]["source"] == "prose"


def test_prose_cli_exit_zero_on_failure(world, monkeypatch):
    world["digest"] = {"prose": {"command": ["/nonexistent/model-cmd"]}}
    p = _invoke(world, monkeypatch, "--prose")
    assert p["prose"] is None and p["errors"][0]["source"] == "prose"


# ---- cache files and read-only ----------------------------------------------------------

def _cache(cfg):
    d = Path(cfg["cache_dir"]) / "digest"
    return {f.name: f.read_bytes() for f in d.iterdir()} if d.is_dir() else {}


def test_last_json_written_atomically(world, monkeypatch):
    p = _invoke(world, monkeypatch)
    files = _cache(world)
    assert list(files) == ["last.all.json"]                  # no temp leftovers
    on_disk = json.loads(files["last.all.json"])
    assert on_disk["fingerprint"] == p["fingerprint"] and on_disk["schema"] == "nw.digest.v1"
    seen = []
    real = os.replace
    monkeypatch.setattr(os, "replace", lambda a, b: (seen.append((a, b)), real(a, b))[1])
    _invoke(world, monkeypatch)
    assert seen and str(seen[0][1]).endswith("last.all.json") and seen[0][0] != seen[0][1]


def test_project_run_does_not_overwrite_unscoped_cache(world, monkeypatch):
    _invoke(world, monkeypatch)
    before = _cache(world)["last.all.json"]
    _invoke(world, monkeypatch, "--project", "Meta-Tools")
    _invoke(world, monkeypatch, "--project", "we/ird name")
    after = _cache(world)
    assert after["last.all.json"] == before
    assert "last.Meta-Tools.json" in after and "last.we_ird_name.json" in after
    assert json.loads(after["last.Meta-Tools.json"])["scope"] == {"project": "Meta-Tools"}


def test_no_cache_and_build_write_nothing(world, monkeypatch):
    _build(world)
    assert _cache(world) == {}
    _invoke(world, monkeypatch, "--no-cache")
    assert _cache(world) == {}


def _snapshot(root):
    return {str(p): p.read_bytes() for p in sorted(Path(root).rglob("*")) if p.is_file()}


def test_digest_writes_only_cache_dir(world, tmp_path, monkeypatch):
    argv, _ = _fake_model(_sub(tmp_path, "m"))
    world["digest"] = {"prose": {"command": argv}}
    watched = [tmp_path / "org", tmp_path / "specs", tmp_path / "data", tmp_path / "config"]
    before = [_snapshot(w) for w in watched]
    _invoke(world, monkeypatch, "--prose")
    _invoke(world, monkeypatch, "--project", "Meta-Tools")
    assert [_snapshot(w) for w in watched] == before
    assert set(_cache(world)) == {"last.all.json", "last.Meta-Tools.json", "prose.all.json"}


def test_text_output(world, tmp_path, monkeypatch):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: world)
    r = CliRunner().invoke(cli, ["digest", "--pending"])
    assert r.exit_code == 0 and "Needs you" in r.output and "FYI" in r.output
    assert "$ nw escalations show ESC-0001" in r.output
    empty = _cfg(_sub(tmp_path, "e"))
    monkeypatch.setattr("nightwright.cli.load_config", lambda: empty)
    assert "nothing pending" in CliRunner().invoke(cli, ["digest", "--pending"]).output
