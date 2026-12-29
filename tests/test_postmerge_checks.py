"""SPEC-0675: post-merge acceptance criteria. Temp config dir, data dir and repos; the gates are
`true`."""
import hashlib
import importlib.util
import json
import re
import shutil
import subprocess
import sys
import threading
from pathlib import Path
from types import SimpleNamespace

import pytest
import waits
import yaml
from click.testing import CliRunner

from nightwright import explore as EXPL
from nightwright import idea_origin as IO
from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright import postmerge as PM
from nightwright import verify as V
from nightwright.agentic import auto_decisions as AD
from nightwright.agentic import close as CL
from nightwright.agentic import collator as CO
from nightwright.agentic import decisions as DEC
from nightwright.agentic import escalations as ES
from nightwright.agentic import gitops as G
from nightwright.agentic import packet as PK
from nightwright.agentic import project as P
from nightwright.agentic import queue as Q
from nightwright.agentic import store
from nightwright.cli import cli
from nightwright.agentic.profiles import resolve_profile
from nightwright.config import load_config

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
REL = "docs/specs/0001-t.md"
CID = "SPEC-0001-20261226-abcd"
SPEC = """---
id: SPEC-0001
title: "Feature"
status: in-progress
owner: t
created: 2026-12-26
source_idea: none
parent: none
---

## Context

c

## Decision

d

## Acceptance criteria

- [x] the file exists
- [ ] (post-merge) a real merge works.
      Check: watch the next cadence job

## Test plan

- run the gates

## Definition of done

- [ ] Acceptance criteria all met.
- [x] Test plan executed.
"""
_TWO_POST = SPEC.replace("## Test plan",
                         "- [ ] (post-merge) another. Check: look\n\n## Test plan")


def _git(repo, *args):
    return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True,
                          text=True).stdout.strip()


def _commit(repo, name, text):
    path = Path(repo) / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", name)


def _lint_module():
    spec = importlib.util.spec_from_file_location("_lint_675", ROOT / "tools/spec_lint.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


@pytest.fixture
def env(tmp_path, monkeypatch):
    for name in ("CONFIG", "DATA", "CACHE"):
        monkeypatch.setenv(f"NW_{name}_DIR", str(tmp_path / name.lower()))
    (tmp_path / "config").mkdir()

    def configure(on=False, **agentic):
        if on is not None:                               # None: no `auto_decisions` key at all
            agentic.setdefault("auto_decisions", {"accept_postmerge": on})
        (tmp_path / "config" / "config.yaml").write_text(yaml.safe_dump(
            {"agentic": agentic, "org_files": [str(tmp_path / "ideas.org")],
             "org_ideas_file": str(tmp_path / "ideas.org"),
             "specs_dir": str(tmp_path / "root" / "docs" / "specs")}))
        return load_config()

    return configure


def _world(tmp_path, cfg, text=SPEC, base=None):
    root = tmp_path / "root"
    root.mkdir()
    _git(root, "init", "-q", "-b", "main")
    _commit(root, ".nw/project.yaml",
            "schema: nw.project.v1\nproject: demo\nbase: main\n"
            "gates:\n  - {name: g, cmd: 'true', timeout_s: 30, required: true}\n"
            "merge: {policy: merge}\n")
    if base:
        _commit(root, REL, base)
    wt = tmp_path / "wt"
    G.worktree_add(root, wt, "nw/c1", "main")
    _commit(wt, REL, text)
    state = {"id": CID, "spec_id": "SPEC-0001", "project": "demo", "state": "CLOSING",
             "repo": {"root": str(root), "base": "main", "branch": "nw/c1", "worktree": str(wt)},
             "spec": {"rel_path": REL}, "counters": {}, "cost": {}}
    cdir = store.campaign_dir(cfg, CID)
    cdir.mkdir(parents=True)
    accepted = text.replace("status: in-progress", "status: accepted").replace("- [x]", "- [ ]")
    (cdir / "spec_at_open.md").write_text(accepted)
    state["spec"]["sha256_at_open"] = hashlib.sha256(accepted.encode()).hexdigest()
    store.write_state(cfg, CID, state)
    return root, wt, state


def _prepare(cfg, root, state):
    return CL.prepare_close(cfg, state, P.load_project_config(root / ".nw" / "project.yaml"))


# ---- settings -----------------------------------------------------------------------------------

def test_settings_merge_and_reload(env):
    assert AD.effective(env(), "demo") == (AD.DEFAULTS, [])
    cfg = env(True, project_auto_decisions={"demo": {"accept_postmerge": False}})
    assert AD.effective(cfg, "demo")[0]["accept_postmerge"] is False
    assert AD.effective(cfg, "other")[0]["accept_postmerge"] is True
    cfg = env(True, project_auto_decisions={"demo": {}})
    assert AD.effective(cfg, "demo")[0]["accept_postmerge"] is True
    got, problems = AD.effective(env("yes"), "demo")
    assert got["accept_postmerge"] is False and "not a boolean" in problems[0]


# ---- the close step -----------------------------------------------------------------------------

@pytest.mark.parametrize("on", [None, False])
def test_default_off_writes_nothing_and_the_project_file_cannot_turn_it_on(env, tmp_path, on):
    cfg = env(on)
    assert AD.effective(cfg, "demo") == (AD.DEFAULTS, [])
    root, wt, state = _world(tmp_path, cfg)
    path = root / ".nw" / "project.yaml"
    other = tmp_path / "asks.yaml"
    other.write_text(path.read_text() + "auto_decisions: {accept_postmerge: true}\n")
    with pytest.raises(ValueError, match="auto_decisions: unknown key"):
        P.load_project_config(other)
    head = G.rev_parse(wt)
    out = _prepare(cfg, root, state).outcome
    assert out.next_state == "TRIAGING" and out.synthetic_gate["name"] == "spec-dod"
    assert G.rev_parse(wt) == head and (wt / REL).read_text() == SPEC
    assert not store.read_state(cfg, CID).get("deferrals")


def test_close_records_the_check_once_and_switch_off_removes_it(env, tmp_path):
    cfg = env(True)
    root, wt, state = _world(tmp_path, cfg)
    assert _prepare(cfg, root, state).outcome is None
    text = (wt / REL).read_text()
    assert f"- AC2 — pending — {CID} — watch the next cadence job" in text
    assert text.index("## Post-merge checks") < text.index("## Definition of done")
    assert "status: done" in text and text.count("- [x]") == SPEC.count("- [x]")
    [record] = store.read_state(cfg, CID)["deferrals"]
    assert record["key"] == "AC2" and record["idea_id"] is None
    [decision] = DEC.read(cfg, campaign=CID)
    assert decision["by"] == "queue" and decision["rule"] == "close.postmerge"
    assert "accept_postmerge: false" in decision["rationale"]
    head = G.rev_parse(wt)
    assert _prepare(cfg, root, state).outcome is None
    assert G.rev_parse(wt) == head and len(DEC.read(cfg, campaign=CID)) == 1

    cfg = env(False)
    out = _prepare(cfg, root, state).outcome
    assert out.next_state == "TRIAGING"
    assert "Post-merge checks" not in (wt / REL).read_text()
    assert store.read_state(cfg, CID)["deferrals"] == []


@pytest.mark.parametrize("old,new", [
    ("- [x] the file exists", "- [x] the file exists\n- [ ] an unmarked one"),
    ("- [x] the file exists", "- [ ] (post-merge) x. Check: y"),          # nothing ticked
    ("- [x] Test plan executed.", "- [ ] Test plan executed."),
    ("status: in-progress", "status: accepted"),
    ("- run the gates\n", ""),                                             # empty Test plan
    ("\n      Check: watch the next cadence job", ""),                     # marked, no `Check:`
], ids=["unmarked", "nothing-ticked", "dod-open", "accepted", "no-test-plan", "no-check"])
def test_conditions_not_met_parks_as_today(env, tmp_path, old, new):
    cfg = env(True)
    root, wt, state = _world(tmp_path, cfg, SPEC.replace(old, new))
    store.campaign_dir(cfg, CID).joinpath("spec_at_open.md").unlink()
    del state["spec"]["sha256_at_open"]
    assert _prepare(cfg, root, state).outcome.next_state == "TRIAGING"
    assert "Post-merge checks" not in (wt / REL).read_text()
    assert not store.read_state(cfg, CID).get("deferrals")


@pytest.mark.parametrize("line", ["passed 2026-12-26 — X — y — evidence: made up",
                                  "pending — X — y"])
def test_hand_written_line_fails_the_close_gate(env, tmp_path, line):
    cfg = env(True)
    text = SPEC + f"\n## Post-merge checks\n\n- AC2 — {line}\n"
    root, _wt, state = _world(tmp_path, cfg, text)
    out = _prepare(cfg, root, state).outcome
    assert out.synthetic_gate["name"] == "spec-dod"
    assert line in out.synthetic_gate["tail"]


def test_removed_base_line_fails_the_close_gate(env, tmp_path):
    cfg = env(True)
    line = "- AC2 — failed 2026-12-25 — OLD — watch — evidence: red"
    root, _wt, state = _world(tmp_path, cfg,                  # the branch drops an inherited line
                              base=SPEC + f"\n## Post-merge checks\n\n{line}\n")
    out = _prepare(cfg, root, state).outcome
    assert "removed or changed" in out.synthetic_gate["tail"]


@pytest.mark.parametrize("two", [False, True])
def test_a_stop_before_the_spec_write_leaves_no_orphan_line(env, tmp_path, monkeypatch, two):
    """The records that a run drops are saved until the spec no longer carries their lines."""
    cfg = env(True)
    root, wt, state = _world(tmp_path, cfg, _TWO_POST if two else SPEC)
    assert _prepare(cfg, root, state).outcome is None
    cfg = env(False)
    real = PM.rewrite_section

    def stop(*_a):
        raise OSError("killed")

    monkeypatch.setattr(PM, "rewrite_section", stop)
    with pytest.raises(OSError):
        _prepare(cfg, root, state)
    monkeypatch.setattr(PM, "rewrite_section", real)
    out = _prepare(cfg, root, store.read_state(cfg, CID)).outcome
    assert "not written by the queue" not in out.synthetic_gate["tail"]
    assert "Post-merge checks" not in (wt / REL).read_text()
    assert store.read_state(cfg, CID)["deferrals"] == []


def test_the_record_commit_carries_the_regenerated_ledger(env, tmp_path):
    cfg = env(True)
    root, wt, state = _world(tmp_path, cfg)
    lint = _lint_module()
    _commit(wt, "docs/LEDGER.md", f"{lint.BEGIN}\n{lint.END}\n")
    _commit(wt, "tools/spec_lint.py",
            "from pathlib import Path\np = Path('docs/LEDGER.md')\n"
            f"p.write_text({lint.BEGIN!r} + '\\nregenerated\\n' + {lint.END!r} + '\\n')\n")
    assert _prepare(cfg, root, state).outcome is None
    files = _git(wt, "log", "--grep=post-merge", "--name-only", "--format=").split()
    assert sorted(files) == ["docs/LEDGER.md", REL]


def _with_line(text, state):
    """`text` with an AC2 line of an earlier campaign, pending or failed."""
    line = PM.render_line("AC2", "OLD", "watch") if state == "pending" else \
        PM.render_line("AC2", "OLD", "watch", state="failed", date="2026-12-25", evidence="red")
    return PM.rewrite_section(text, set(), [line])


@pytest.mark.parametrize("state", ["pending", "failed"])
@pytest.mark.parametrize("renamed", [False, True])
def test_an_inherited_base_line_is_accepted_without_a_record(env, tmp_path, state, renamed):
    cfg = env(True)
    base = _with_line(SPEC.replace("status: in-progress", "status: done"), state)
    root, wt, st = _world(tmp_path, cfg, _with_line(SPEC, state), base=base)
    rel = REL
    if renamed:
        rel = "docs/specs/0002-t.md"
        _git(wt, "mv", REL, rel)
        (wt / rel).write_text((wt / rel).read_text().replace("id: SPEC-0001", "id: SPEC-0002"))
        _git(wt, "commit", "-q", "-am", "renumber")
    assert _prepare(cfg, root, st).outcome is None
    text = (wt / rel).read_text()
    assert "status: done" in text and len(PM.ac_lines(text)) == 1
    assert not store.read_state(cfg, CID).get("deferrals")


def test_a_result_recorded_on_base_after_the_fork_does_not_park(env, tmp_path):
    cfg = env(True)
    base = _with_line(SPEC.replace("status: in-progress", "status: done"), "pending")
    root, wt, st = _world(tmp_path, cfg, _with_line(SPEC, "pending"), base=base)
    _commit(root, REL, PM.record_result(base, "AC2", passed=True, date="2026-12-26",
                                        evidence="seen"))
    out = _prepare(cfg, root, st)
    assert out.outcome is None, out.outcome
    assert "— passed 2026-12-26 — OLD" in (wt / REL).read_text()       # the rebase brought it


def test_every_newly_accepted_criterion_is_logged_even_if_the_commit_fails(env, tmp_path,
                                                                          monkeypatch):
    cfg = env(True)
    _root, wt, st = _world(tmp_path, cfg)

    def boom(*_a):
        raise OSError("commit failed")

    real = AD._commit
    monkeypatch.setattr(AD, "_commit", boom)
    with pytest.raises(OSError):
        AD.recompute(cfg, st, wt, REL, [], None, [])
    assert len(DEC.read(cfg, campaign=CID)) == 1
    monkeypatch.setattr(AD, "_commit", real)
    (wt / REL).write_text((wt / REL).read_text().replace(
        "## Test plan", "- [ ] (post-merge) another. Check: look\n\n## Test plan"))
    AD.recompute(cfg, st, wt, REL, [], None, [])
    second = DEC.read(cfg, campaign=CID)[1]
    assert second["action"] == "accept AC3 as post-merge checks"


def test_guard_drops_only_queue_lines():
    queued = PM.rewrite_section(SPEC, set(), [PM.render_line("AC2", CID, "watch")])
    assert CL.spec_drift(SPEC, queued) == []
    assert CL.spec_drift(SPEC, queued.replace("## Definition", "Exempt AC1.\n\n## Definition"))
    assert CL.spec_drift(SPEC, SPEC + "\n## Post-merge checks\n\nprose\n")


# ---- lint, verify, ledger, recording ------------------------------------------------------------

def _closed():
    return PM.rewrite_section(SPEC.replace("status: in-progress", "status: done"), set(),
                              [PM.render_line("AC2", CID, "watch")])


@pytest.mark.parametrize("text,problem", [
    (SPEC.replace("\n      Check: watch the next cadence job", ""), "no `Check:`"),
    (SPEC + "\n## Post-merge checks\n\n- AC2 — later\n", "neither form"),
    (SPEC + f"\n## Post-merge checks\n\n- AC1 — pending — {CID} — y\n", "names no"),
    (_closed().replace("- [ ] (post", "- [x] (post"), "box is ticked"),
    (_closed().replace("— pending —", "— failed 2026-12-26 —").replace(
        "— watch\n", "— watch — evidence: e\n").replace("- [ ] (post", "- [x] (post"),
     "box is ticked"),
    (_closed().replace("— pending —", "— passed 2026-12-26 —").replace(
        "— watch\n", "— watch — evidence: e\n"), "not ticked"),
])
def test_inconsistent_sections_are_rejected(tmp_path, monkeypatch, text, problem):
    assert any(problem in p for p in PM.audit(text)["problems"])
    problems, _ledger = _lint(tmp_path, monkeypatch, text)
    assert any(problem in p for p in problems), problems
    audit = V.verify_spec_file(tmp_path / "specs" / "0001-t.md")
    [check] = [c for c in audit["checks"] if c["name"] == "postmerge"]
    assert check["status"] == "fail" and problem in check["detail"] and not audit["ok"]


def test_done_with_a_marked_box_open_and_no_line_is_rejected(tmp_path, monkeypatch):
    text = SPEC.replace("status: in-progress", "status: done").replace(
        "- [ ] Acceptance", "- [x] Acceptance")
    problems, _ledger = _lint(tmp_path, monkeypatch, text)
    assert any("'## Acceptance criteria' has unchecked boxes" in p for p in problems), problems


def _lint(tmp_path, monkeypatch, text):
    lint = _lint_module()
    specs = tmp_path / "specs"
    specs.mkdir(exist_ok=True)
    (specs / "0001-t.md").write_text(text)
    ledger = tmp_path / "LEDGER.md"
    ledger.write_text(f"{lint.BEGIN}\n{lint.END}\n")
    monkeypatch.setattr(lint, "SPECS", specs)
    monkeypatch.setattr(lint, "LEDGER", ledger)
    lint.write_ledger(lint.load_specs())
    return lint.validate(lint.load_specs()), ledger.read_text()


def _check(tmp_path, monkeypatch, text, warn, suffix):
    problems, ledger = _lint(tmp_path, monkeypatch, text)
    assert problems == []
    audit = V.verify_spec_file(tmp_path / "specs" / "0001-t.md")
    checks = {c["name"]: c for c in audit["checks"]}
    assert audit["ok"]
    if warn:
        assert checks["postmerge"] == {"name": "postmerge", "status": "warn", "detail": warn}
        assert f"| done ({suffix}) |" in ledger
        assert "not checked" in checks["acceptance"]["detail"]
    else:
        assert "postmerge" not in checks and "| done |" in ledger


def test_result_table(tmp_path, monkeypatch):
    two = SPEC.replace("## Test plan", "- [ ] (post-merge) another. Check: look\n\n## Test plan")
    text = PM.rewrite_section(two.replace("status: in-progress", "status: done"), set(),
                              [PM.render_line(k, CID, "watch") for k in ("AC2", "AC3")])

    def record(text, key, passed):
        return PM.record_result(text, key, passed=passed, date="2026-12-26", evidence="seen")

    _check(tmp_path, monkeypatch, text, "pending: AC2, AC3", "pending post-merge: AC2, AC3")
    failed = record(text, "AC2", False)
    _check(tmp_path, monkeypatch, failed, "pending: AC3; failed: AC2",
           "pending post-merge: AC3; failed post-merge: AC2")
    assert failed.count("- [x]") == text.count("- [x]")          # `--failed` ticks nothing
    one = record(failed, "AC2", True)                            # failed may be passed later
    _check(tmp_path, monkeypatch, one, "pending: AC3", "pending post-merge: AC3")
    assert "- [ ] Acceptance criteria all met." in one
    last = record(one, "AC3", True)
    _check(tmp_path, monkeypatch, last, None, None)
    assert "- [x] Acceptance criteria all met." in last
    with pytest.raises(ValueError):
        record(last, "AC3", True)


def test_a_result_leaves_other_open_boxes_and_refuses_an_unmarked_criterion():
    text = PM.rewrite_section(
        SPEC.replace("## Test plan", "- [ ] an unmarked one\n\n## Test plan"), set(),
        [PM.render_line("AC2", CID, "watch")])
    done = PM.record_result(text, "AC2", passed=True, date="2026-12-26",
                            evidence="run 12\n  merged\n## Done")
    assert "- [ ] Acceptance criteria all met." in done
    assert "— evidence: run 12 merged ## Done\n" in done + "\n"
    renumbered = PM.rewrite_section(SPEC, set(), [PM.render_line("AC1", CID, "watch")])
    with pytest.raises(ValueError, match="AC1 is not"):
        PM.record_result(renumbered, "AC1", passed=True, date="2026-12-26", evidence="seen")


def test_a_wrapped_check_is_written_on_one_line(env, tmp_path):
    cfg = env(True)
    root, wt, state = _world(tmp_path, cfg, SPEC.replace("next cadence job",
                                                         "next\n      cadence job"))
    assert _prepare(cfg, root, state).outcome is None
    assert f"- AC2 — pending — {CID} — watch the next cadence job\n" in (wt / REL).read_text()


def test_cli_postmerge(env, tmp_path, monkeypatch):
    env()
    tree = tmp_path / "tree"
    for rel in ("tools/spec_lint.py", "src/nightwright/postmerge.py", "docs/specs/spec.schema.json"):
        (tree / rel).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / rel, tree / rel)
    lint = _lint_module()
    (tree / "docs/LEDGER.md").write_text(f"{lint.BEGIN}\n{lint.END}\n")
    (tree / REL).write_text(_closed())
    _git(tree, "init", "-q")
    monkeypatch.chdir(tree)
    args = ["spec", "postmerge", "SPEC-0001", "AC2", "--passed", "--evidence"]
    neither = CliRunner().invoke(cli, ["spec", "postmerge", "SPEC-0001", "AC2",
                                       "--evidence", "seen"])
    assert neither.exit_code != 0 and "--passed or --failed" in neither.output
    assert (tree / REL).read_text() == _closed()
    refused = CliRunner().invoke(cli, [*args, "  "])
    assert refused.exit_code != 0 and (tree / REL).read_text() == _closed()
    done = CliRunner().invoke(cli, [*args, "run 12 merged"])
    assert done.exit_code == 0, done.output
    assert "- [x] (post-merge)" in (tree / REL).read_text()
    r = subprocess.run([sys.executable, "tools/spec_lint.py"], cwd=tree, capture_output=True,
                       text=True)
    assert r.returncode == 0, r.stderr


# ---- follow-ups and visibility ------------------------------------------------------------------

def _ideas(cfg, marker):
    ORG.invalidate_tasks_cache()
    return [t for t in ORG.load_tasks(cfg) if t.is_idea and marker in t.heading]


def test_followups_are_captured_once_and_retried(env, tmp_path, monkeypatch):
    cfg = env(True)
    root, _wt, state = _world(tmp_path, cfg)
    assert _prepare(cfg, root, state).outcome is None
    merged = {**store.read_state(cfg, CID), "state": "MERGED"}
    store.write_state(cfg, CID, merged)

    from nightwright import org_write as OW
    real = OW.add_idea

    def boom(*a, **kw):
        raise OSError("disk full")

    monkeypatch.setattr(OW, "add_idea", boom)
    AD.settle_followups(cfg)
    AD.settle_followups(cfg)
    st = store.read_state(cfg, CID)
    assert st["state"] == "MERGED" and st["deferrals"][0]["idea_id"] is None
    findings = store.read_ledger(cfg, CID, types=["finding"])
    assert [f["severity"] for f in findings] == ["major"]

    monkeypatch.setattr(OW, "add_idea", real)
    AD.settle_followups(cfg)
    [idea] = _ideas(cfg, f"[postmerge {CID} AC2]")
    idea_id = store.read_state(cfg, CID)["deferrals"][0]["idea_id"]
    assert idea.properties["ID"] == idea_id and not idea.properties.get("SPEC")
    assert idea.properties["ORIGIN"] == f"postmerge-check {CID} AC2"            # SPEC-0857
    assert "watch the next cadence job" in Path(cfg["org_ideas_file"]).read_text()

    forgot = store.read_state(cfg, CID)                      # crashed before the id was saved
    forgot["deferrals"][0]["idea_id"] = None
    store.write_state(cfg, CID, forgot)
    AD.settle_followups(cfg)
    assert len(_ideas(cfg, f"[postmerge {CID} AC2]")) == 1
    assert store.read_state(cfg, CID)["deferrals"][0]["idea_id"] == idea_id

    shown = CliRunner().invoke(cli, ["campaign", "show", CID])
    assert shown.exit_code == 0, shown.output
    assert "accept_postmerge on" in shown.output and idea_id in shown.output
    js = json.loads(CliRunner().invoke(cli, ["campaign", "show", CID, "--json"]).output)
    assert js["auto_decisions"]["accept_postmerge"] is True and js["deferrals"][0]["key"] == "AC2"


def test_show_names_a_bad_setting_and_every_deferral(env, tmp_path):
    cfg = env(True)
    root, _wt, state = _world(tmp_path, cfg, _TWO_POST)
    assert _prepare(cfg, root, state).outcome is None
    env("yes")
    shown = CliRunner().invoke(cli, ["campaign", "show", CID])
    assert shown.exit_code == 0, shown.output
    for part in ("accept_postmerge off", "config problem:", "deferred AC2", "deferred AC3"):
        assert part in shown.output


def test_the_close_that_merges_captures_the_followup(env, tmp_path, monkeypatch):
    cfg = env(True)
    root, _wt, state = _world(tmp_path, cfg)
    path = tmp_path / "config" / "config.yaml"
    path.write_text(yaml.safe_dump({**yaml.safe_load(path.read_text()),
                                    "outbox_targets": {"demo": {"repo_path": str(root)}}}))
    cfg = load_config()
    monkeypatch.setattr(AD, "settle_followups", lambda _cfg: [])     # not the tick's retry
    Q.tick(cfg)
    st = store.read_state(cfg, CID)
    assert st["state"] == "MERGED" and st["deferrals"][0]["idea_id"]


def _merged_without_idea(cfg, tmp_path, state="MERGED", text=SPEC, **close):
    root, _wt, st = _world(tmp_path, cfg, text)
    assert _prepare(cfg, root, st).outcome is None
    st = {**store.read_state(cfg, CID), "state": state, "close": close}
    assert st["deferrals"][0]["idea_id"] is None
    store.write_state(cfg, CID, st)


def test_the_tick_retries_a_missing_followup(env, tmp_path):
    cfg = env(True)
    _merged_without_idea(cfg, tmp_path)
    Q.tick(cfg)
    assert store.read_state(cfg, CID)["deferrals"][0]["idea_id"]
    assert len(_ideas(cfg, f"[postmerge {CID} AC2]")) == 1


def test_one_campaigns_error_does_not_stop_the_other_followups(env, tmp_path, monkeypatch):
    cfg = env(True)
    _merged_without_idea(cfg, tmp_path)
    other = "SPEC-0001-20261226-zzzz"
    store.campaign_dir(cfg, other).mkdir(parents=True)
    store.write_state(cfg, other, {**store.read_state(cfg, CID), "id": other})
    seen = []

    def capture(_cfg, st, _events):
        seen.append(st["id"])
        raise KeyError("broken record")

    monkeypatch.setattr(AD, "capture_followups", capture)
    assert [cid for cid, _e in AD.settle_followups(cfg)] == seen and len(seen) == 2


def test_the_pr_sweep_captures_the_followup(env, tmp_path):
    cfg = env(True)
    _merged_without_idea(cfg, tmp_path, "HANDED_OFF", pr_url="https://example.test/pr/1")
    Q.sweep_handed_off(cfg, apply=True, view=lambda _url: {
        "state": "MERGED", "merge_sha": "abc", "merged_at": "2026-12-26T00:00:00Z"})
    st = store.read_state(cfg, CID)
    assert st["state"] == "MERGED" and st["deferrals"][0]["idea_id"]


# ---- the review loop ----------------------------------------------------------------------------

# one guard of `mark_postmerge` each: the named criterion fails only that one
_TICKED = SPEC.replace("- [ ] (post-merge)", "- [x] (post-merge)")
_UNMARKED = SPEC.replace("- [x] the file exists", "- [ ] the file exists. Check: list it")
_NO_CHECK = SPEC.replace("\n      Check: watch the next cadence job", "")
_TWO_NAMED = SPEC.replace("## Test plan", "- [ ] a real merge works in staging. Check: try it\n\n## Test plan")


@pytest.mark.parametrize("on,entry,finding", [
    (True, "AC2", False),
    (True, "AC2: a real merge works", False),
    (True, "a real merge works", False),
    (False, "AC2", True),
    (True, "AC1", True),                                 # unmarked
    (True, "the file exists", True),
])
def test_an_unmet_post_merge_criterion_makes_no_finding(env, tmp_path, on, entry, finding):
    _check_unmet(env(on), tmp_path, SPEC, entry, finding)


@pytest.mark.parametrize("text,entry", [
    (_TICKED, "AC2"),                                    # marked with `Check:`, box ticked
    (_UNMARKED, "AC1"),                                  # unticked, not marked
    (_NO_CHECK, "AC2"),                                  # marked and unticked, no `Check:`
    (_TWO_NAMED, "a real merge works"),                  # also names an unmarked criterion
    (_UNMARKED, "AC2, AC1"),                             # every key named must be eligible
    (_UNMARKED, "AC2 and 1"),
    (_UNMARKED, "AC1-AC2"),
    (SPEC, "AC2 and AC9"),                               # an unknown key
], ids=["ticked", "unmarked", "no-check", "also-unmarked", "listed", "bare-number", "range",
        "unknown-key"])
def test_each_guard_alone_keeps_the_finding(env, tmp_path, text, entry):
    _check_unmet(env(True), tmp_path, text, entry, True)


def test_several_eligible_keys_make_no_finding(env, tmp_path):
    _check_unmet(env(True), tmp_path, _TWO_POST, "AC2, AC3", False)


@pytest.mark.parametrize("packet,entry,finding", [
    (True, "AC3", False),                # the packet's list counts the `*` bullet
    (True, "AC2", True),
    (False, "AC2", True),                # the two numberings disagree
])
def test_a_key_is_read_in_the_reviewers_numbering(env, tmp_path, monkeypatch, packet, entry,
                                                  finding):
    monkeypatch.setattr(PK, "on", lambda _state: packet)
    text = SPEC.replace("- [x] the file exists", "* [x] a star one\n- [x] the file exists")
    _check_unmet(env(True), tmp_path, text, entry, finding)


def _check_unmet(cfg, tmp_path, text, entry, finding):
    """One reviewer's unmet `entry` against the spec `text`, stored as the queue stores it."""
    _root, _wt, st = _world(tmp_path, cfg, text)
    verdict = {"verdict": "pass", "score": 100, "findings": [],
               "ac_assessment": [{"ac": entry, "met": False, "evidence": "", "post_merge": True}]}
    profile = resolve_profile(cfg)
    result = SimpleNamespace(
        run_id="001", interrupted=False, step=SimpleNamespace(persona="conformance_reviewer"),
        run_result=SimpleNamespace(verdict=verdict, verdict_ok=True, interrupted=False))
    Q._store_verdicts(st, profile, {"loops": 0}, [result], cfg=cfg)        # as the queue does
    stored = st["last_review"]["verdicts"]
    assert stored["conformance_reviewer"]["ac_assessment"][0]["met"] is False
    assert CO.unmet_acs(stored) == ([entry] if finding else [])
    assert ES._review_findings(cfg, st)[1] == ([entry] if finding else [])
    tri = Q.triage_reviews(stored, profile)
    assert [f["severity"] for f in tri["blocking"]] == (["major"] if finding else [])
    assert tri["outcome"] == ("fix" if finding else "pass")


# ---- prompts and documents ----------------------------------------------------------------------

_PERSONAS = "src/nightwright/agentic/personas/"
_WRITES = ("only when it cannot be observed before merge",
           "A post-merge check is not a Test plan step")
_IMPLEMENTS = ("`accept_postmerge` is on, leave a `(post-merge)` box",
               "leave the status `in-progress`", "A post-merge check is not a Test plan step")
_REVIEWS = ("`accept_postmerge` is on, an unticked `(post-merge)` box", "are not findings")


@pytest.mark.parametrize("path,phrases", [
    (_PERSONAS + "implementer.md", _IMPLEMENTS),
    *((_PERSONAS + f"{n}.md", _REVIEWS)
      for n in ("conformance_reviewer", "test_reviewer", "adversarial_reviewer")),
    *((_PERSONAS + f"{n}.md", _WRITES) for n in ("spec_writer", "spec_reviewer")),
    ("docs/specs/SCHEMA.md", ("## Post-merge checks", "lint rejects a marked bullet without it",
                              "nw spec postmerge SPEC-NNNN AC<n> --passed|--failed")),
    ("docs/specs/TEMPLATE.md", ("(post-merge) <criterion>. Check: <how>",)),
    ("AGENTS.md", ("Exception (SPEC-0675): an unticked `(post-merge)` criterion",
                   "A post-merge check is not a Test plan step")),
])
def test_prompts_and_documents_carry_the_rules(path, phrases):
    text = " ".join((ROOT / path).read_text().split())
    for phrase in phrases:
        assert phrase in text


# ---- through the queue runner -------------------------------------------------------------------

@pytest.mark.integration
def test_queue_closes_with_a_pending_check_after_a_live_enable(tmp_path, monkeypatch):
    """`accept_postmerge` is turned on while `nw queue run` is up (real `load_config`, fake
    runner): the campaign merges with the check pending, the ledger says so, one follow-up idea
    exists, and recording the result leaves the repo lint-clean."""
    from test_agentic_e2e import added, make_cfg, make_repo, review, script, write_review


    for name in ("CONFIG", "DATA", "CACHE"):
        monkeypatch.setenv(f"NW_{name}_DIR", str(tmp_path / {"CONFIG": "cfg"}.get(name, name.lower())))
    rel = "docs/specs/0001-trivial.md"
    accepted = SPEC.replace("status: in-progress", "status: accepted").replace("- [x]", "- [ ]")
    built = SPEC
    repo = make_repo(tmp_path, review=False)
    for name in ("tools/spec_lint.py", "src/nightwright/postmerge.py", "docs/specs/spec.schema.json"):
        (repo / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy(ROOT / name, repo / name)
    lint = _lint_module()
    (repo / "docs/LEDGER.md").write_text(f"{lint.BEGIN}\n{lint.END}\n")
    (repo / rel).write_text(accepted)
    subprocess.run([sys.executable, "tools/spec_lint.py", "--write-ledger"], cwd=repo, check=True,
                   capture_output=True)
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "spec")
    write_review({"data_dir": str(tmp_path / "data")}, repo / rel, "SPEC-0001")
    impl = {"persona": "implementer", "cost_usd": 0.1,
            "edits": [{"path": "feature.txt", "write": "x\n"}, {"path": rel, "write": built}],
            "verdict": {"status": "done", "summary": "s", "changed_files": ["feature.txt"],
                        "tests_run": [], "ac_status": [], "blockers": [], "followup_ideas": []}}
    unmet = review(ac_assessment=[{"ac": "AC2", "met": False, "evidence": "only after merge"}])
    base = make_cfg(tmp_path, repo, script(tmp_path, [impl, unmet]))
    doc = {k: v for k, v in base.items()
           if not k.startswith("_") and k not in ("config_dir", "data_dir")}
    doc["org_files"].append(doc["org_ideas_file"])
    path = tmp_path / "cfg" / "config.yaml"
    path.write_text(yaml.safe_dump(doc))
    cfg = load_config()
    cid = added(cfg, monkeypatch)

    def enable(*_a, **_kw):
        if "auto_decisions" not in doc["agentic"]:
            doc["agentic"]["auto_decisions"] = {"accept_postmerge": True}
            path.write_text(yaml.safe_dump(doc))

    Q.run(cfg, max_ticks=40, poll_interval_s=0.01, on_tick=enable, config_loader=load_config)

    st = store.read_state(cfg, cid)
    assert st["state"] == "MERGED", st
    assert f"- AC2 — pending — {cid} —" in (repo / rel).read_text()
    assert "done (pending post-merge: AC2)" in (repo / "docs/LEDGER.md").read_text()
    [record] = st["deferrals"]
    assert record["idea_id"] and len(_ideas(cfg, f"[postmerge {cid} AC2]")) == 1
    monkeypatch.chdir(repo)
    done = CliRunner().invoke(cli, ["spec", "postmerge", "SPEC-0001", "AC2", "--passed",
                                    "--evidence", "seen"])
    assert done.exit_code == 0, done.output
    r = subprocess.run([sys.executable, "tools/spec_lint.py"], cwd=repo, capture_output=True,
                       text=True)
    assert r.returncode == 0, r.stderr


# ---- passed results close the check idea (SPEC-0810) --------------------------------------------

def _check_world(env, tmp_path, text=SPEC):
    """A MERGED campaign whose check ideas are filed (one, AC2, for `SPEC`); the archive is part
    of the org corpus."""
    env(True)
    conf = tmp_path / "config" / "config.yaml"
    conf.write_text(yaml.safe_dump({**yaml.safe_load(conf.read_text()),
                                    "org_files": [str(tmp_path)]}))
    cfg = load_config()
    _merged_without_idea(cfg, tmp_path, text=text)
    assert AD.settle_followups(cfg) == []
    return cfg, tmp_path / "root", _record(cfg)["idea_id"]


def _record(cfg, cid=CID):
    return store.read_state(cfg, cid)["deferrals"][0]


def _result(state="passed", campaign=CID):
    dated = state != "pending"
    return PM.rewrite_section(SPEC, set(), [PM.render_line(
        "AC2", campaign, "watch the next cadence job", state=state,
        date="2026-12-27" if dated else None, evidence="run 12")])


def _idea(cfg, idea_id):
    ORG.invalidate_tasks_cache()
    [task] = [t for t in ORG.load_tasks(cfg) if t.id == idea_id]
    return task


def _corpus(tmp_path):
    return {p.name: p.read_text() for p in sorted(tmp_path.glob("*.org"))}


def _log(tmp_path):
    """How often the reason stands outside the `:CLOSE_REASON:` property: its Log lines."""
    lines = "".join(_corpus(tmp_path).values()).splitlines()
    return sum(_reason() in line and ":CLOSE_REASON:" not in line for line in lines)


def _reason(ref="main"):
    return (f"post-merge check AC2 of SPEC-0001 passed 2026-12-27: {REL}, "
            f'section "Post-merge checks", on {ref}')


def _events(cfg, kind, cid=CID):
    return store.read_ledger(cfg, cid, types=[kind])


def _check_notes(cfg):
    return [e["text"] for e in _events(cfg, "note") if e["text"].startswith("post-merge check")]


def _waits(cfg, idea_id):
    return Q.after_met(cfg, {"id": "W", "project": "demo"}, idea_id)[0]


def _assert_closed(cfg, idea_id, ref="main"):
    idea = _idea(cfg, idea_id)
    assert idea.state == "RESEARCHED" and idea.properties["CLOSE_REASON"].startswith("Closed by nw on ") \
        and idea.properties["CLOSE_REASON"].endswith(": " + _reason(ref))
    record = _record(cfg)
    assert record["closed"] is True and record["passed"] == {"date": "2026-12-27", "ref": ref}
    assert "close_error" not in record


def test_a_passed_line_on_base_closes_the_check_idea_once(env, tmp_path):
    cfg, root, idea_id = _check_world(env, tmp_path)
    _commit(root, REL, _result())                    # before the first pass (first tick's case)
    assert not _waits(cfg, idea_id)
    assert AD.settle_postmerge(cfg) == []
    _assert_closed(cfg, idea_id)
    assert _log(tmp_path) == 1
    [note] = _check_notes(cfg)
    assert idea_id in note and _waits(cfg, idea_id)
    before = (_corpus(tmp_path), store.read_state(cfg, CID), len(_events(cfg, "note")))
    assert AD.settle_postmerge(cfg) == []
    assert (_corpus(tmp_path), store.read_state(cfg, CID), len(_events(cfg, "note"))) == before


@pytest.mark.parametrize("state", ["pending", "failed"])
def test_an_unpassed_line_leaves_the_idea_open_until_passed(env, tmp_path, state):
    cfg, root, idea_id = _check_world(env, tmp_path)
    _commit(root, REL, _result(state))
    before = _corpus(tmp_path)
    was = _idea(cfg, idea_id).state
    assert AD.settle_postmerge(cfg) == []
    assert "passed" not in _record(cfg)
    assert _idea(cfg, idea_id).state == was and was not in ("RESEARCHED", "DROPPED")
    if state == "pending":
        assert _corpus(tmp_path) == before
    else:                                           # SPEC-0818: a failed check files its bug
        assert len(_bugs(cfg)) == 1
    assert not _waits(cfg, idea_id)
    _commit(root, REL, _result())
    assert AD.settle_postmerge(cfg) == []
    _assert_closed(cfg, idea_id)
    assert _waits(cfg, idea_id)


def _uncommitted(root):
    (root / REL).parent.mkdir(parents=True, exist_ok=True)
    (root / REL).write_text(_result())


def _other_branch(root):
    _git(root, "checkout", "-q", "-b", "side")
    _commit(root, REL, _result())
    _git(root, "checkout", "-q", "main")


def _other_campaign(root):
    _commit(root, REL, _result(campaign="SPEC-0001-20261226-zzzz"))


@pytest.mark.parametrize("place", [_uncommitted, _other_branch, _other_campaign])
def test_a_passed_line_elsewhere_changes_nothing(env, tmp_path, place):
    cfg, root, idea_id = _check_world(env, tmp_path)
    place(root)
    before = (_corpus(tmp_path), store.read_state(cfg, CID))
    assert AD.settle_postmerge(cfg) == []
    assert (_corpus(tmp_path), store.read_state(cfg, CID)) == before
    assert not _waits(cfg, idea_id)


def test_a_passed_line_only_on_origin_counts(env, tmp_path):
    cfg, root, idea_id = _check_world(env, tmp_path)
    _other_branch(root)
    _git(root, "update-ref", "refs/remotes/origin/main", "side")
    assert AD.settle_postmerge(cfg) == []
    _assert_closed(cfg, idea_id, "origin/main")
    assert _waits(cfg, idea_id)


def test_a_git_error_leaves_the_record_for_the_next_tick(env, tmp_path, monkeypatch):
    cfg, root, idea_id = _check_world(env, tmp_path)
    _commit(root, REL, _result())
    real = G.git

    def timeout(repo, *args, **kw):
        if args[0] == "show":
            raise G.GitError(["git", "show"], 124, "timed out")
        return real(repo, *args, **kw)

    monkeypatch.setattr(G, "git", timeout)
    assert AD.settle_postmerge(cfg) == []
    assert "passed" not in _record(cfg) and _events(cfg, "finding") == []
    monkeypatch.setattr(G, "git", real)
    AD.settle_postmerge(cfg)
    _assert_closed(cfg, idea_id)


@pytest.mark.parametrize("patch", [
    {"repo": {"base": "gone"}},                         # no such ref
    {"repo": {"base": None}},
    {"spec": {"rel_path": "docs/specs/0009-gone.md"}},  # no such file on base
    {"spec": {}},
    {"deferrals": {"idea_id": None}},                   # no check idea filed yet
    {"state": "HANDED_OFF"},                            # not MERGED
    {"state": "CLOSING"},
])
def test_a_record_that_cannot_be_read_is_left_as_it_is(env, tmp_path, patch):
    cfg, root, _idea_id = _check_world(env, tmp_path)
    _commit(root, REL, _result())
    st = store.read_state(cfg, CID)
    for key, value in patch.items():
        if key == "deferrals":
            st[key] = [{**st[key][0], **value}]
        else:
            st[key] = {**st[key], **value} if isinstance(value, dict) and value else value
    store.write_state(cfg, CID, st)
    before = (_corpus(tmp_path), store.read_state(cfg, CID))
    assert AD.settle_postmerge(cfg) == []
    assert (_corpus(tmp_path), store.read_state(cfg, CID)) == before


def test_a_duplicated_id_is_a_failed_close(env, tmp_path):
    cfg, root, idea_id = _check_world(env, tmp_path)
    (tmp_path / "twin.org").write_text(
        "#+TODO: IDEA INCUBATE | DROPPED RESEARCHED\n\n* IDEA another entry\n"
        f":PROPERTIES:\n:ID:       {idea_id}\n:END:\n")
    _commit(root, REL, _result())
    before = _corpus(tmp_path)
    assert AD.settle_postmerge(cfg) == []
    assert _corpus(tmp_path) == before and not _record(cfg).get("closed")
    assert "ambiguous" in _record(cfg)["close_error"]
    assert [f["severity"] for f in _events(cfg, "finding")] == ["major"]


def test_the_marker_is_checked_and_the_idea_closed_under_one_org_lock(env, tmp_path,
                                                                     monkeypatch):
    cfg, root, _idea_id = _check_world(env, tmp_path)
    _commit(root, REL, _result())
    real, free = OW.resolve_selector, []

    def resolve(*args):
        def probe():
            free.append(OW._ORG_THREAD_LOCK.acquire(blocking=False))
            if free[-1]:
                OW._ORG_THREAD_LOCK.release()

        other = threading.Thread(target=probe)
        other.start()
        waits.join(other)
        return real(*args)

    monkeypatch.setattr(OW, "resolve_selector", resolve)
    AD.settle_postmerge(cfg)
    assert free and not any(free) and _record(cfg)["closed"]


# ---- two checks of one campaign -----------------------------------------------------------------

def _two_results(ac3):
    """The spec with AC2 `passed` and AC3 in state `ac3`, both lines of this campaign."""
    lines = [PM.render_line(key, CID, "watch", state=state, evidence="run 12",
                            date=None if state == "pending" else "2026-12-27")
             for key, state in (("AC2", "passed"), ("AC3", ac3))]
    return PM.rewrite_section(_TWO_POST, set(), lines)


def _two_checks(env, tmp_path):
    cfg, root, _first = _check_world(env, tmp_path, _TWO_POST)
    ideas = {key: r["idea_id"] for key, r in _records(cfg).items()}
    assert sorted(ideas) == ["AC2", "AC3"] and ideas["AC2"] != ideas["AC3"]
    return cfg, root, ideas


def _records(cfg):
    return {r["key"]: r for r in store.read_state(cfg, CID)["deferrals"]}


def _entry(tmp_path, key):
    """The text of the check idea's whole entry, wherever in the corpus it stands."""
    marker = f"[postmerge {CID} {key}]"
    [entry] = [e.strip() for text in _corpus(tmp_path).values()
               for e in re.split(r"(?m)^(?=\* )", text) if marker in e.split("\n", 1)[0]]
    return entry


@pytest.mark.parametrize("state", ["pending", "failed"])
def test_each_check_of_a_campaign_is_settled_by_its_own_line(env, tmp_path, state):
    cfg, root, ideas = _two_checks(env, tmp_path)
    _commit(root, REL, _two_results(state))
    unrun = _entry(tmp_path, "AC3")
    assert AD.settle_postmerge(cfg) == []
    records = _records(cfg)
    assert records["AC2"]["closed"] is True and records["AC2"]["passed"]["ref"] == "main"
    assert not {"passed", "closed"} & set(records["AC3"])
    assert _idea(cfg, ideas["AC2"]).state == "RESEARCHED"
    assert _entry(tmp_path, "AC3") == unrun
    assert _waits(cfg, ideas["AC2"]) and not _waits(cfg, ideas["AC3"])

    _commit(root, REL, _two_results("passed"))
    assert AD.settle_postmerge(cfg) == []
    assert _records(cfg)["AC3"]["closed"] is True
    idea = _idea(cfg, ideas["AC3"])
    assert idea.state == "RESEARCHED"
    assert ": post-merge check AC3 of SPEC-0001 " in idea.properties["CLOSE_REASON"]
    assert _waits(cfg, ideas["AC3"])


@pytest.mark.parametrize("failing", ["AC2", "AC3"])
def test_one_checks_failed_close_does_not_stop_the_other(env, tmp_path, monkeypatch, failing):
    cfg, root, ideas = _two_checks(env, tmp_path)
    _commit(root, REL, _two_results("passed"))
    other = "AC3" if failing == "AC2" else "AC2"
    _failing_write(monkeypatch, only=ideas[failing])
    assert AD.settle_postmerge(cfg) == []
    records = _records(cfg)
    assert records[other]["closed"] is True and "close_error" not in records[other]
    assert records[failing]["close_error"] == "disk full" and not records[failing].get("closed")
    assert _idea(cfg, ideas[other]).state == "RESEARCHED"
    [finding] = _events(cfg, "finding")
    assert ideas[failing] in finding["title"]


def test_the_passed_mark_is_stored_before_the_idea_is_closed(env, tmp_path, monkeypatch):
    cfg, root, _idea_id = _check_world(env, tmp_path)
    _commit(root, REL, _result())
    real, stored = EXPL.close_idea, []

    def close(*args, **kw):
        stored.append(_record(cfg).get("passed"))
        return real(*args, **kw)

    monkeypatch.setattr(EXPL, "close_idea", close)
    assert AD.settle_postmerge(cfg) == []
    assert stored == [{"date": "2026-12-27", "ref": "main"}]


def _live_campaign(cfg, idea_id, state):
    other = "IDEA-check-20261227-live"
    store.campaign_dir(cfg, other).mkdir(parents=True, exist_ok=True)
    store.write_state(cfg, other, {"id": other, "kind": "idea", "project": "demo",
                                   "state": state, "idea": {"id": idea_id}})


@pytest.mark.parametrize("live", ["IMPLEMENTING", "PARKED"])
def test_a_live_campaign_delays_the_close_but_not_the_wait(env, tmp_path, live):
    cfg, root, idea_id = _check_world(env, tmp_path)
    _live_campaign(cfg, idea_id, live)
    _commit(root, REL, _result())
    before = _corpus(tmp_path)
    assert AD.settle_postmerge(cfg) == []
    assert _corpus(tmp_path) == before and not _record(cfg).get("closed")
    assert _record(cfg)["passed"]["ref"] == "main" and _waits(cfg, idea_id)
    _commit(root, REL, SPEC)            # the stored mark is enough: git is not read again
    _live_campaign(cfg, idea_id, "ABANDONED")
    assert AD.settle_postmerge(cfg) == []
    _assert_closed(cfg, idea_id)
    assert _waits(cfg, idea_id)


def test_a_reused_id_without_the_origin_is_not_written(env, tmp_path):
    cfg, root, idea_id = _check_world(env, tmp_path)
    ideas = tmp_path / "ideas.org"
    was = ideas.read_text()
    ideas.write_text(was.replace(f":ORIGIN: postmerge-check {CID} AC2", ":OTHER: x"))
    assert ideas.read_text() != was
    _commit(root, REL, _result())
    before = _corpus(tmp_path)
    assert AD.settle_postmerge(cfg) == []
    assert _corpus(tmp_path) == before and _record(cfg)["closed"] is True
    assert not _waits(cfg, idea_id)
    assert "not closed" in _check_notes(cfg)[0]


def test_a_removed_check_idea_is_settled_without_a_write(env, tmp_path):
    cfg, root, idea_id = _check_world(env, tmp_path)
    ideas = tmp_path / "ideas.org"
    ideas.write_text("#+TODO: IDEA INCUBATE | RESEARCHED DROPPED\n")
    _commit(root, REL, _result())
    before = _corpus(tmp_path)
    assert AD.settle_postmerge(cfg) == []
    assert _corpus(tmp_path) == before and _record(cfg)["closed"] is True
    assert _events(cfg, "finding") == [] and _waits(cfg, idea_id)


@pytest.mark.parametrize("outcome", ["drop", "researched"])
def test_an_idea_closed_by_hand_is_not_rewritten(env, tmp_path, outcome):
    cfg, root, idea_id = _check_world(env, tmp_path)
    EXPL.close_idea(cfg, idea_id, outcome, reason="my own reason")
    _commit(root, REL, _result())
    before = _corpus(tmp_path)
    assert AD.settle_postmerge(cfg) == []
    assert _corpus(tmp_path) == before and _record(cfg)["closed"] is True
    assert _waits(cfg, idea_id)


def _failing_write(monkeypatch, name="append_log", only=None):
    """`close_idea` fails after the state change: the idea is left closed without its Log line
    (`append_log`), or without `:CLOSE_REASON:` too (`set_property`)."""
    real = getattr(EXPL, name)

    def boom(cfg, target, *args, **kw):
        if only in (None, target):
            raise OSError("disk full")
        return real(cfg, target, *args, **kw)

    monkeypatch.setattr(EXPL, name, boom)
    return lambda: monkeypatch.setattr(EXPL, name, real)


@pytest.mark.parametrize("fails", ["append_log", "set_property"])
def test_a_failed_close_is_reported_once_and_retried(env, tmp_path, monkeypatch, fails):
    cfg, root, idea_id = _check_world(env, tmp_path)
    _commit(root, REL, _result())
    heal = _failing_write(monkeypatch, fails)
    AD.settle_postmerge(cfg)
    AD.settle_postmerge(cfg)
    [finding] = _events(cfg, "finding")
    assert (finding["severity"], finding["gate"]) == ("major", "bookkeeping")
    assert _record(cfg)["close_error"] == "disk full" and not _record(cfg).get("closed")
    assert _idea(cfg, idea_id).state == "RESEARCHED" and _waits(cfg, idea_id)
    assert _log(tmp_path) == 0
    heal()
    assert AD.settle_postmerge(cfg) == []
    _assert_closed(cfg, idea_id)
    assert _log(tmp_path) == 1


@pytest.mark.parametrize("outcome", ["drop", "researched"])
def test_a_retry_keeps_a_close_made_by_hand_in_between(env, tmp_path, monkeypatch, outcome):
    cfg, root, idea_id = _check_world(env, tmp_path)
    _commit(root, REL, _result())

    def boom(*a, **kw):
        raise OSError("disk full")

    real = EXPL.close_idea
    monkeypatch.setattr(EXPL, "close_idea", boom)
    AD.settle_postmerge(cfg)
    assert _idea(cfg, idea_id).state == "INCUBATE"
    real(cfg, idea_id, outcome, reason="my own reason")
    monkeypatch.setattr(EXPL, "close_idea", real)
    before = _corpus(tmp_path)
    assert AD.settle_postmerge(cfg) == []
    assert _corpus(tmp_path) == before and _record(cfg)["closed"] is True


def _second_check(cfg, root, tmp_path):
    """Another MERGED campaign of the same spec with its own check idea and passed line."""
    other = "SPEC-0001-20261226-zzzz"
    st = store.read_state(cfg, CID)
    store.campaign_dir(cfg, other).mkdir(parents=True)
    store.write_state(cfg, other, {**st, "id": other,
                                   "deferrals": [{**st["deferrals"][0], "idea_id": None}]})
    assert AD.settle_followups(cfg) == []
    lines = [PM.render_line("AC2", c, "watch", state="passed", date="2026-12-27",
                            evidence="run 12") for c in (CID, other)]
    _commit(root, REL, PM.rewrite_section(SPEC, set(), lines))
    return other


@pytest.mark.parametrize("failing", ["close", "read"])
def test_one_campaigns_failure_does_not_stop_the_other_checks(env, tmp_path, monkeypatch,
                                                              failing):
    cfg, root, idea_id = _check_world(env, tmp_path)
    other = _second_check(cfg, root, tmp_path)
    other_idea = _record(cfg, other)["idea_id"]
    if failing == "close":
        _failing_write(monkeypatch, only=other_idea)
    else:
        real = AD._find_passed

        def find(state, records, cache):
            if state["id"] == other:
                raise KeyError("broken record")
            return real(state, records, cache)

        monkeypatch.setattr(AD, "_find_passed", find)
    errors = AD.settle_postmerge(cfg)
    assert [c for c, _e in errors] == ([] if failing == "close" else [other])
    _assert_closed(cfg, idea_id)
    assert not _record(cfg, other).get("closed")


@pytest.mark.parametrize("recorded", ["between ticks", "before the first tick"])
def test_the_tick_releases_a_waiting_item_when_the_result_is_there(env, tmp_path, recorded):
    cfg, root, idea_id = _check_world(env, tmp_path)
    waiter = "MERGE-20261227-wait"
    store.campaign_dir(cfg, waiter).mkdir(parents=True)
    store.write_state(cfg, waiter, {
        "id": waiter, "kind": "merge", "project": "demo", "state": "QUEUED",
        "repo": {"root": str(root), "base": "main", "branch": "nw/c1"},
        # SPEC-0818: only a wait the human ordered holds work on a check idea
        "after": [{"ref": idea_id, "kind": "idea", "for_human": True}]})
    if recorded == "between ticks":
        Q.tick(cfg, admit=False)
        assert store.read_state(cfg, waiter)["backlog"]["ready"] is False
    _commit(root, REL, _result())
    Q.tick(cfg, admit=False)
    backlog = store.read_state(cfg, waiter)["backlog"]
    assert backlog["ready"] is True and backlog["blocked_by"] == []
    _assert_closed(cfg, idea_id)


@pytest.mark.parametrize("raised", [True, False])
def test_the_tick_journals_a_settle_failure_and_goes_on(env, tmp_path, monkeypatch, raised):
    cfg, _root, _idea_id = _check_world(env, tmp_path)

    def settle(_cfg):
        if raised:
            raise RuntimeError("boom")
        return [(CID, "boom")]

    seen = []
    monkeypatch.setattr(AD, "settle_postmerge", settle)
    monkeypatch.setattr(Q, "resolve_dependency_conflicts", lambda *a: seen.append(True))
    monkeypatch.setattr(Q, "journal", lambda _c, kind, **f: seen.append((kind, f)))
    Q.tick(cfg, admit=False)
    [(_kind, fields)] = [s for s in seen if s is not True and s[0] == "postmerge_settle_failed"]
    assert "boom" in fields["error"] and True in seen


# ---- failed checks and gating sentences (SPEC-0818) ---------------------------------------------

def _bugs(cfg):
    return _ideas(cfg, f"[checkfail {CID} AC2]")


def test_a_failed_line_on_base_files_one_bug_and_holds_nothing(env, tmp_path, monkeypatch):
    from nightwright.agentic import followups as FU
    cfg, root, check = _check_world(env, tmp_path)
    idea = _idea(cfg, check)
    assert FU.follow_up_kind(idea.properties["ORIGIN"], idea.heading) == "post-merge check"
    record = _record(cfg)
    st = store.read_state(cfg, CID)
    st["deferrals"][0] = {**record, "closed": True}     # someone else closed the check idea
    store.write_state(cfg, CID, st)
    _commit(root, REL, _result("failed"))
    before = [(s["id"], s["state"], s.get("after"), s.get("priority"))
              for s in store.list_campaigns(cfg, include_terminal=True)]
    real, calls = OW.add_idea, []

    def flaky(*args, **kw):
        calls.append(1)
        if len(calls) == 1:
            raise OSError("disk full")
        return real(*args, **kw)

    monkeypatch.setattr(OW, "add_idea", flaky)
    assert AD.settle_postmerge(cfg) == []
    assert _bugs(cfg) == [] and _record(cfg)["bug_error"] == "disk full"
    for _ in range(3):
        assert AD.settle_postmerge(cfg) == []
    assert len(calls) == 2
    record = _record(cfg)
    assert "bug_error" not in record and record["failed"]["evidence"] == "run 12"
    bug = _idea(cfg, record["bug"])
    assert [bug.heading] == [t.heading for t in _ORG_tasks(cfg) if f"[checkfail {CID}" in t.heading]
    assert bug.heading == f"Post-merge check AC2 of SPEC-0001 failed [checkfail {CID} AC2]"
    assert bug.properties["TYPE" if "TYPE" in bug.properties else "KIND"] == "bug"
    assert bug.properties["ORIGIN"] == f"check-failed {CID} AC2"                # SPEC-0857
    assert bug.properties.get("EPIC") == _idea(cfg, check).properties.get("EPIC")
    assert FU.follow_up_kind(bug.properties["ORIGIN"], bug.heading) == "failed post-merge check"
    log = "".join(_corpus(tmp_path).values())
    assert "Failed 2026-12-27: run 12" in log
    assert [(s["id"], s["state"], s.get("after"), s.get("priority"))
            for s in store.list_campaigns(cfg, include_terminal=True)] == before


def _ORG_tasks(cfg):
    ORG.invalidate_tasks_cache()
    return ORG.load_tasks(cfg)


OPEN = {"SPEC-0791": {"AC8"}}


@pytest.mark.parametrize("sentence", [
    "Start only after SPEC-0791 AC8 passed.",
    "Do not start, and not before the post-merge check of SPEC-0791.",
    "Once SPEC-0791's AC8 passes, build the page.",
    "Build it only when SPEC-0791 AC8 holds.",
    "The page waits: not until SPEC-0791 AC8.",
    "Wait until SPEC-0791 AC8 has passed.",
    "- [ ] the page is wired\n  only if SPEC-0791 AC8 holds",
])
def test_a_gating_sentence_is_found(sentence):
    for heading in ("Goals / Non-goals", "Decision", "Design", "Acceptance criteria",
                    "Test plan", "Rollout / migration", "Open questions"):
        hits = PM.gating_mentions(f"## {heading}\n\n{sentence}\n", OPEN)
        assert [(s, k) for s, k, _ in hits] == [("SPEC-0791", "AC8")], heading


@pytest.mark.parametrize("body", [
    "## Design\n\nSPEC-0791 AC8 is still open.\n",                  # a plain mention
    "## Design\n\nStart only after SPEC-0791 is done.\n",           # no check named
    "## Design\n\nStart only after SPEC-0500 AC8 passed.\n",        # no open check there
    "## Design\n\nStart only after SPEC-0791 AC2 passed.\n",        # that check is not open
    "## Design\n\n```\nStart only after SPEC-0791 AC8 passed.\n```\n",
    "## Context\n\nIt said to start only after SPEC-0791 AC8 passed.\n",
    "## Design\n\nSPEC-0791 AC8 is open. Start only once it is merged.\n",
    "",
])
def test_no_gating_sentence(body):
    assert PM.gating_mentions(body, OPEN) == []


def test_lint_errors_on_a_new_unfinished_spec_and_warns_on_the_rest(monkeypatch):
    spec = importlib.util.spec_from_file_location("_lint_818", ROOT / "tools/spec_lint.py")
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    checked = ("## Post-merge checks\n\n- AC8 — pending — SPEC-0791-20261227-aaaa — watch\n\n"
               "## Design\n\nOnly after SPEC-0791 AC8 passed.\n")

    def one(n, status, body):
        text = f"---\nid: SPEC-{n}\nstatus: {status}\n---\n\n{body}"
        return {"id": f"SPEC-{n}", "file": f"{n}-x.md", "status": status, "body": body,
                "text": text}

    gate = "## Design\n\nBuild only after SPEC-0791 AC8 passed.\n"
    specs = [one("0791", "done", checked),          # its own check is no finding
             one("0001", "accepted", gate), one("0002", "done", gate),
             one("0003", "draft", gate), one("0004", "proposed", gate)]
    old = {"0003-x.md": specs[3]["text"], "0004-x.md": specs[4]["text"] + "\nchanged\n"}
    monkeypatch.setattr(lint, "base_specs", lambda _base: old)
    errors, warnings = lint.gating_findings(specs, "abc")
    assert [e.split(":")[0] for e in errors] == ["0001-x.md", "0004-x.md"]
    assert [w.split(":")[0] for w in warnings] == ["0002-x.md", "0003-x.md"]
    assert "SPEC-0001 depends on SPEC-0791 AC8" in errors[0]
    errors, warnings = lint.gating_findings(specs)              # no base: warnings only
    assert errors == [] and len(warnings) == 4
    failed = checked.replace("pending —", "failed 2026-12-27 —").replace(
        "watch", "watch — evidence: it broke")
    errors, _warnings = lint.gating_findings([one("0791", "done", failed), specs[1]], "abc")
    assert [e.split(":")[0] for e in errors] == ["0001-x.md"]
    passed = checked.replace("pending —", "passed 2026-12-27 —").replace(
        "watch", "watch — evidence: ok")
    assert lint.gating_findings([one("0791", "done", passed), specs[1]], "abc") == ([], [])


def test_the_lint_run_reports_a_gating_spec(monkeypatch, tmp_path):
    spec = importlib.util.spec_from_file_location("_lint_818_run", ROOT / "tools/spec_lint.py")
    lint = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(lint)
    (tmp_path / "0791-a.md").write_text(
        "---\nid: SPEC-0791\nstatus: done\n---\n\n## Post-merge checks\n\n"
        "- AC8 — pending — SPEC-0791-20261227-aaaa — watch\n")
    (tmp_path / "0001-b.md").write_text(
        "---\nid: SPEC-0001\nstatus: accepted\n---\n\n## Design\n\n"
        "Build only after SPEC-0791 AC8 passed.\n")
    monkeypatch.setattr(lint, "SPECS", tmp_path)
    monkeypatch.setattr(lint, "base_specs", lambda _base: {})
    said = "0001-b.md: SPEC-0001 depends on SPEC-0791 AC8"
    problems = lint.validate(lint.load_specs(), "abc")
    assert any(p.startswith(said) for p in problems), problems


def test_a_bug_whose_log_failed_is_logged_later_and_not_filed_twice(env, tmp_path, monkeypatch):
    cfg, root, _check = _check_world(env, tmp_path)
    _commit(root, REL, _result("failed"))
    real = EXPL.append_log

    def broken(*args, **kw):
        raise OSError("read only")

    monkeypatch.setattr(EXPL, "append_log", broken)
    assert AD.settle_postmerge(cfg) == []
    assert "bug" not in _record(cfg) and len(_bugs(cfg)) == 1
    monkeypatch.setattr(EXPL, "append_log", real)
    assert AD.settle_postmerge(cfg) == []
    assert len(_bugs(cfg)) == 1 and _record(cfg)["bug"]
    assert "".join(_corpus(tmp_path).values()).count("Failed 2026-12-27: run 12") == 1


# ---- command checks (SPEC-0858) ---------------------------------------------------------------

def _how(command, expects="exit 0"):
    return f"command `{command}` expects {expects}"


@pytest.mark.parametrize("how,want", [
    (_how("git log -1", "exit 0"), ("git log -1", "exit", 0, None)),
    (_how("git log -1", "exit 125") + ".", ("git log -1", "exit", 125, None)),
    (_how("nw doctor", "output contains `all ok. `"), ("nw doctor", "contains", "all ok. ", None)),
    (_how("nw doctor --json", "value `checks.0.state` equals `ok`"),
     ("nw doctor --json", "value", "checks.0.state", "ok")),
])
def test_parse_command_reads_the_three_forms(how, want):
    got = PM.parse_command(how)
    assert (got["command"], got["kind"], got["arg"], got["value"]) == want


@pytest.mark.parametrize("how", [
    "", None, "run `git log`", "Command `git log` expects exit 0", "watch the next command `x`",
])
def test_parse_command_leaves_the_agent_form(how):
    assert PM.parse_command(how) is None and PM.command_check_problem(how) is None


@pytest.mark.parametrize("how", [
    "command `git log`",
    "command `git log expects exit 0",
    "command `` expects exit 0",
    "command `  ` expects exit 0",
    _how("git log", "exit 126"),
    _how("git log", "exit -1"),
    _how("git log", "exit 9999999"),
    _how("git log", "exit zero"),
    _how("git log", "exit 0") + "..",
    _how("git log", "exit 0") + " and more",
    _how("git log", "output contains ``"),
    _how("git log", "output contains `a` `b`"),
    _how("git log", "output contains `x — evidence: y`"),
    _how("nw doctor --json", "value `a..b` equals `1`"),
    _how("nw doctor --json", "value `a` equals ``"),
])
def test_parse_command_reports_a_malformed_text(how):
    assert "malformed" in PM.parse_command(how)["problem"]
    assert "malformed" in PM.command_check_problem(how)


@pytest.mark.parametrize("command", [
    "git log -1 --oneline", "git log HEAD -- path", "git show HEAD:a.py", "git diff --stat",
    "git status --short", "git merge-base --is-ancestor a b", "git log --grep 'a|b'",
    "nw campaign show X --json", "nw campaign list", "nw campaign export --stdout --format=csv",
    "nw queue list", "nw queue events --text --type merged", "nw idea show IDEA-1",
    "nw spec lint", "nw workers list", "nw doctor",
    "journalctl --user -u nw --since today -o json --facility=user", "journalctl --user -ufoo",
    "systemctl --user status nw", "uv run pytest tests/test_a.py -k x",
    "uv run pytest -q tests/test_a.py",
])
def test_a_listed_command_is_allowed(command):
    assert PM.command_problem(command) is None


@pytest.mark.parametrize("command", [
    "rm -rf x", "git push", "git", "nw queue run", "nw idea close X", "nw campaign export",
    "journalctl -u x", "systemctl --user restart nw", "uv run pytest", "uv run pytest -q",
    "uv run pytest src", "uv run python tests/a.py", "uv run pytest -x tests/a.py",
    "uv run pytest tests/../x.py", "uv run pytest tests/a.py --rootdir=..",
    "git log 'unbalanced",
    # refused options and their abbreviations
    "git log --output=x", "git log --out x", "git diff --ext-diff", "git diff --ext",
    "journalctl --user --flush", "journalctl --user --sync", "journalctl --user --relinquish-var",
    "journalctl --user --smart-relinquish-var", "journalctl --user --setup-keys",
    "journalctl --user --update-catalog", "journalctl --user --cursor-file=c",
    "journalctl --user --cursor x", "journalctl --user --follow", "journalctl --user -f",
    "journalctl --user -fn 5", "journalctl --user -qf", "journalctl --user -If",
    "journalctl --user -Nf", "journalctl --user --vacuum-size=1M",
    "journalctl --user --vac=1M", "journalctl --user --rot", "journalctl --user --fl",
    "nw queue events --for x", "nw queue events --for=x", "nw queue events --ack 3",
    "nw queue events --follow", "nw queue events --fo", "nw campaign export --stdout --out d",
    "nw campaign export --stdout -o d", "nw campaign export --stdout -od", "nw idea list", "nw idea list --force",
    "uv run pytest tests/a.py --junitxml=x", "uv run pytest tests/a.py --basetemp x",
    "uv run pytest tests/a.py --log-file=x", "uv run pytest tests/a.py --debug",
    "uv run pytest tests/a.py --pastebin=all", "uv run pytest tests/a.py -o log_file=x",
    "uv run pytest tests/a.py -o cache_dir=x", "uv run pytest tests/a.py --deb",
    # lone shell operators
    *(f"git log {op} x" for op in ("|", "||", "&&", ";", "&", "<", ">", ">>", "2>&1")),
])
def test_an_unlisted_or_writing_command_is_refused(command):
    assert PM.command_problem(command)
    assert "refused" in PM.command_check_problem(_how(command))


def test_allowed_tools_do_not_widen_a_command_check():
    """`command_problem` takes no settings: a rule added by `allowed_tools` allows nothing."""
    from nightwright.agentic import postcheck as PC
    cfg = {"agentic": {"post_merge_checks": {"allowed_tools": ["Bash(make:*)"]}}}
    assert PC.effective(cfg, "demo")[0]["allowed_tools"] == ["Bash(make:*)"]
    assert PM.command_problem("make check")


def _body(how, box=" ", mark="(post-merge) "):
    return f"## Acceptance criteria\n\n- [{box}] {mark}It works. Check: {how}\n"


@pytest.mark.parametrize("how,word", [("command `git log`", "malformed"),
                                      (_how("git push"), "refused")])
def test_audit_reports_a_bad_command_check(how, word):
    [problem] = PM.audit(_body(how))["problems"]
    assert problem.startswith("AC1: ") and word in problem
    assert PM.audit(_body(how, box="x"))["problems"] == []
    assert PM.audit(_body(how, mark=""))["problems"] == []
    assert PM.audit(_body(_how("git log")))["problems"] == []


@pytest.mark.parametrize("how,word", [
    (_how("git push"), "refused"),
    ("command `git log`", "malformed"),
    (_how("git log"), None),
])
def test_spec_lint_reports_a_bad_command_check(tmp_path, monkeypatch, how, word):
    """Through `tools/spec_lint.py`'s own `validate`, not the parser it calls."""
    text = SPEC.replace("watch the next cadence job", how)
    problems, _ledger = _lint(tmp_path, monkeypatch, text)
    if word is None:
        assert problems == []
    else:
        [problem] = problems
        assert "AC2: " in problem and word in problem


def _decide(how, code, out, **got):
    from nightwright.agentic import postcheck as PC
    return PC.decide(PM.parse_command(how), {
        "exit_code": code, "stdout": out, "timed_out": False, "interrupted": False, "error": "",
        "truncated": False, **got})[0]


_EXIT = _how("git log")
_HAS = _how("git log", "output contains `ok`")
_VAL = _how("nw doctor --json", "value `a.0.b` equals `1`")
_J = _how("journalctl --user -u x")
_PY = _how("uv run pytest tests/a.py")


@pytest.mark.parametrize("how,code,out,want", [
    # could not run
    (_EXIT, None, "", "error"), (_EXIT, -9, "", "error"), (_EXIT, 126, "", "error"),
    (_EXIT, 127, "", "error"), (_EXIT, 137, "", "error"), (_EXIT, 2, "", "error"),
    (_HAS, 2, "ok", "error"), (_how("git log", "exit 2"), 2, "", "passed"),
    (_PY, 4, "", "error"), (_PY, 5, "", "error"), (_PY, 1, "F", "failed"), (_PY, 0, ".", "passed"),
    (_how("uv run pytest tests/a.py", "exit 5"), 5, "", "passed"),
    # no entries
    (_EXIT, 0, "-- No entries --\n", "not_yet"), (_HAS, 0, "-- No entries --\n", "not_yet"),
    (_VAL, 1, "-- No entries --\n", "not_yet"), (_J, 0, "", "not_yet"), (_EXIT, 0, "", "passed"),
    # exit
    (_EXIT, 0, "x", "passed"), (_EXIT, 1, "", "failed"), (_how("git log", "exit 1"), 0, "", "failed"),
    # output contains
    (_HAS, 0, "a\nall ok\n", "passed"), (_HAS, 0, "nope\n", "failed"),
    (_HAS, 1, "ok", "not_yet"), (_HAS, 0, "  \n", "not_yet"),
    # value
    (_VAL, 0, '{"a": [{"b": 1}]}', "passed"), (_VAL, 0, '{"a": [{"b": 1.0}]}', "passed"),
    (_VAL, 0, '{"a": [{"b": 2}]}', "failed"), (_VAL, 0, '{"a": [{"b": true}]}', "failed"),
    (_VAL, 0, '{"a": [{"b": "1"}]}', "failed"), (_VAL, 0, '{"a": [{"b": 0}]}', "failed"),
    (_VAL, 1, '{"a": [{"b": 1}]}', "not_yet"), (_VAL, 0, "", "not_yet"),
    (_VAL, 0, "text", "not_yet"), (_VAL, 0, "{}", "not_yet"), (_VAL, 0, '{"a": []}', "not_yet"),
    (_VAL, 0, '{"a": {"0": 1}}', "not_yet"),
    *((_VAL, 0, '{"a": [{"b": %s}]}' % empty, "not_yet") for empty in ("null", '""', "[]", "{}")),
    (_how("nw doctor", "value `a` equals `null`"), 0, '{"a": null}', "passed"),
    (_how("nw doctor", "value `a` equals `done`"), 0, '{"a": "done"}', "passed"),
    (_how("nw doctor", "value `a` equals `[1]`"), 0, '{"a": [true]}', "failed"),
    (_how("nw doctor", 'value `a` equals `{"b": [1]}`'), 0, '{"a": {"b": [1]}}', "passed"),
])
def test_deciding(how, code, out, want):
    assert _decide(how, code, out) == want


def test_deciding_a_run_that_did_not_finish_or_was_cut_short():
    assert _decide(_EXIT, None, "", error="the program did not start") == "error"
    assert _decide(_EXIT, 0, "", timed_out=True) == "error"
    assert _decide(_HAS, 0, "nope", truncated=True) == "not_yet"
    assert _decide(_HAS, 0, "ok", truncated=True) == "passed"
    assert _decide(_VAL, 0, '{"a": [{"b": 1}]}', truncated=True) == "not_yet"


def test_evidence_names_the_command_and_what_was_seen():
    from nightwright.agentic import postcheck as PC
    got = {"exit_code": 0, "timed_out": False, "error": "", "truncated": False,
           "stdout": "first\nit is ok\n" + "z" * 2000}
    _o, evidence, _r = PC.decide(PM.parse_command(_HAS), got)
    assert evidence == "`git log` exit 0, expected output contains `ok`; output: it is ok"
    _o, evidence, _r = PC.decide(PM.parse_command(_EXIT), got)
    assert "\n" not in evidence and "expected exit 0; output: first it is ok z" in evidence
    assert evidence.count("z") == PC.EVIDENCE_STDOUT - len("first\nit is ok\n")
    long = _how("git log " + "a" * 2000)
    assert len(PC.decide(PM.parse_command(long), got)[1]) == PC.MAX_EVIDENCE


@pytest.mark.parametrize("path", [
    "docs/specs/SCHEMA.md", "docs/specs/TEMPLATE.md",
    _PERSONAS + "spec_writer.md", _PERSONAS + "spec_reviewer.md",
])
def test_documents_ask_for_the_command_form(path):
    text = " ".join((ROOT / path).read_text().split())
    for phrase in ("Use the command form whenever a command can decide the check",
                   "expects exit <N>", "expects output contains `<text>`",
                   "expects value `<path>` equals `<value>`"):
        assert phrase in text
    if path.endswith("TEMPLATE.md"):
        return
    for command in PM.COMMAND_FORM:
        assert f"`{command}`" in text
    assert "`nw idea list`" not in text
    assert "no data and not as a mismatch" in text and "must not print secrets" in text
    if path.endswith("spec_reviewer.md"):
        assert "an agent-form check could be a command" in text


# ---- SPEC-0857: `:ORIGIN:` decides, not the title ----------------------------------------------

def _forget(cfg, field):
    """A crash before the filed id was saved: the next tick looks the idea up."""
    st = store.read_state(cfg, CID)
    st["deferrals"][0][field] = None
    store.write_state(cfg, CID, st)


def _generated(cfg, value):
    return [t for t in _ORG_tasks(cfg) if t.is_idea and t.properties.get("ORIGIN") == value]


def test_a_check_idea_with_a_replaced_title_is_closed_and_waited_on(env, tmp_path):
    cfg, root, idea_id = _check_world(env, tmp_path)
    EXPL.retitle_idea(cfg, idea_id, "watch that job, by hand")
    _forget(cfg, "idea_id")
    assert AD.settle_followups(cfg) == []
    assert _record(cfg)["idea_id"] == idea_id                       # no second check idea
    assert [t.id for t in _generated(cfg, f"postmerge-check {CID} AC2")] == [idea_id]

    _commit(root, REL, _result())
    assert AD.settle_postmerge(cfg) == []
    _assert_closed(cfg, idea_id)
    assert _waits(cfg, idea_id)


def test_a_failed_check_bug_with_replaced_titles_is_not_filed_twice(env, tmp_path):
    cfg, root, check = _check_world(env, tmp_path)
    EXPL.retitle_idea(cfg, check, "watch that job, by hand")
    _commit(root, REL, _result("failed"))
    assert AD.settle_postmerge(cfg) == []
    bug = _record(cfg)["bug"]
    assert _idea(cfg, bug).properties.get("EPIC") == _idea(cfg, check).properties.get("EPIC")
    EXPL.retitle_idea(cfg, bug, "it broke, by hand")
    _forget(cfg, "bug")
    assert AD.settle_postmerge(cfg) == []
    assert _record(cfg)["bug"] == bug
    assert [t.id for t in _generated(cfg, f"check-failed {CID} AC2")] == [bug]


def _break_backfill(cfg, monkeypatch):
    """The backfill has not run yet and fails; returns what heals it."""
    IO.done_path(cfg).unlink(missing_ok=True)
    real = IO._idea_files

    def boom(_cfg):
        raise OSError("disk full")

    monkeypatch.setattr(IO, "_idea_files", boom)
    return lambda: monkeypatch.setattr(IO, "_idea_files", real)


def test_no_check_idea_is_filed_while_the_backfill_fails(env, tmp_path, monkeypatch):
    cfg = env(True)
    _merged_without_idea(cfg, tmp_path)
    heal = _break_backfill(cfg, monkeypatch)
    AD.settle_followups(cfg)
    AD.settle_followups(cfg)
    record = _record(cfg)
    assert record["idea_id"] is None and record["capture_error"] == "disk full"
    assert _generated(cfg, f"postmerge-check {CID} AC2") == []
    assert [f["severity"] for f in _events(cfg, "finding")] == ["major"]
    heal()
    assert AD.settle_followups(cfg) == []
    assert len(_generated(cfg, f"postmerge-check {CID} AC2")) == 1


@pytest.mark.parametrize("state", ["passed", "failed"])
def test_nothing_is_closed_or_filed_on_a_result_while_the_backfill_fails(env, tmp_path,
                                                                        monkeypatch, state):
    cfg, root, idea_id = _check_world(env, tmp_path)
    heal = _break_backfill(cfg, monkeypatch)
    _commit(root, REL, _result(state))
    before = _corpus(tmp_path)
    AD.settle_postmerge(cfg)
    AD.settle_postmerge(cfg)
    record = _record(cfg)
    assert not record.get("closed") and not record.get("bug") and _corpus(tmp_path) == before
    assert record["close_error" if state == "passed" else "bug_error"] == "disk full"
    heal()
    assert AD.settle_postmerge(cfg) == []
    if state == "passed":
        _assert_closed(cfg, idea_id)
    else:
        assert len(_generated(cfg, f"check-failed {CID} AC2")) == 1
