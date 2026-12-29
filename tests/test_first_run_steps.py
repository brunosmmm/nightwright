"""SPEC-0869: a runner that never ran is not started yet, and the empty surfaces name a new
user's next command."""
import json
import pathlib

import pytest
from click.testing import CliRunner

from nightwright import org_write as W
from nightwright import specs as S
from nightwright import workflow as WF
from nightwright.agentic import lease as L
from nightwright.agentic import queue as Q
from nightwright.agentic import runner_unit as RU
from nightwright.agentic import store
from nightwright.agentic.dashboard import ideas_build as IB
from nightwright.agentic.dashboard import snapshot as SN
from nightwright.cli import cli
from nightwright.console import console
from nightwright.org import load_tasks
from nightwright.report import collect_next_tasks
from test_export import _cfg

pytestmark = pytest.mark.fast

PROJECT_STEP = {"stage": "project", "text": "Register a project",
                "commands": ["nw projects add NAME --repo PATH --yes",
                             "nw projects init NAME --yes"]}
AFTER_EXPORT = "review, commit and push, then nw queue add ACME-0001"


@pytest.fixture
def cfg(tmp_path, monkeypatch):
    repo = tmp_path / "repo"
    repo.mkdir()
    cfg = _cfg(tmp_path, {"acme": {"repo_path": str(repo)}})
    (tmp_path / "config").mkdir()
    cfg["config_dir"] = str(tmp_path / "config")
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    monkeypatch.setattr(RU, "installed", lambda: False)
    monkeypatch.setattr(console, "_width", 320)
    return cfg


def _init(cfg, project="acme"):
    path = pathlib.Path(cfg["outbox_targets"][project]["repo_path"]) / ".nw" / "project.yaml"
    path.parent.mkdir(parents=True)
    path.write_text(f"project: {project}\n")


def _idea(cfg, text="Build the thing", project="acme"):
    W.add_idea(cfg, text, project=project)
    return next(t for t in load_tasks(cfg) if text in t.heading)


def _spec(cfg, task, status="accepted", outbound="ACME-0001"):
    """An outbound spec of `task`, linked both ways."""
    iid = task.properties["ID"]
    W.set_property(cfg, task, "CREATED", "[2026-12-01 Tue]")        # not after its spec
    d = pathlib.Path(cfg["outbox_dir"]) / "acme"
    d.mkdir(parents=True, exist_ok=True)
    path = d / f"{outbound}-thing.md"
    path.write_text(f"---\nid: {outbound}\ntitle: Thing\nstatus: {status}\nowner: t\n"
                    f"created: 2026-12-01\ntarget_project: acme\nsource_idea: {iid}\n---\n\n"
                    "## Context\n\nWhy.\n\n## Goals / Non-goals\n\nUsers save an hour.\n\n## Decision\n\nDo it.\n\n"
                    "## Acceptance criteria\n\n- [ ] I can do it.\n\n## Test plan\n\nRun it.\n")
    W.set_property(cfg, task, "SPEC", outbound)
    return path


def _status(path, old, new):
    path.write_text(path.read_text().replace(f"status: {old}", f"status: {new}"))


def _campaign(cfg, cid, state, spec_id="ACME-0001", project="acme"):
    store.create_campaign(cfg, {"id": cid, "spec_id": spec_id, "project": project,
                                "state": state, "lean": {}})


def _runner(cfg):
    return SN.build(cfg)["health"]["runner"]


# ---- the runner section --------------------------------------------------------

def test_ran_needs_a_lease_file_or_a_start_record(cfg):
    assert (_runner(cfg)["ran"], _runner(cfg)["command"]) == (False, "nw queue run --detach")
    Q.journal(cfg, "exit", note='the "start" of a sentence')       # no start record
    with Q.runner_journal_path(cfg).open("a") as f:
        f.write('{"kind": "start", torn\n')
    assert _runner(cfg)["ran"] is False
    Q.journal(cfg, "start")
    assert _runner(cfg)["ran"] is True                            # the lease is gone: it stopped
    assert _runner(cfg)["command"] == "nw queue run --detach"


def test_a_lease_file_alone_says_it_ran(cfg):
    L.lease_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    L.lease_path(cfg).write_text(json.dumps({"pid": 1}))
    assert _runner(cfg)["ran"] is True


def test_an_unreadable_journal_is_not_never_ran(cfg):
    Q.runner_journal_path(cfg).mkdir(parents=True)
    assert SN._runner_ran(cfg) is None


@pytest.mark.parametrize("held,unit,command", [
    (False, False, "nw queue run --detach"), (False, True, "nw queue run --detach"),
    (True, True, "systemctl --user restart nw-runner"), (True, False, "nw queue restart --yes")])
def test_the_command_for_each_runner_state(cfg, monkeypatch, held, unit, command):
    monkeypatch.setattr(RU, "installed", lambda: unit)
    assert SN._runner_command({"held": held, "stale": held}) == command


# ---- the first step ------------------------------------------------------------

def test_no_shown_project_names_add_and_init(cfg):
    cfg["outbox_targets"] = {}
    assert WF.first_step(cfg) == PROJECT_STEP
    assert SN.build(cfg)["first_step"] == PROJECT_STEP


def test_a_project_without_a_config_names_init(cfg):
    assert WF.first_step(cfg) == {"stage": "project", "text": "Set up the project",
                                  "commands": ["nw projects init acme --yes"]}


def test_a_project_without_a_repo_names_add_and_init(cfg):
    cfg["outbox_targets"] = {"acme": {}}
    assert WF.first_step(cfg)["commands"] == ["nw projects add acme --repo PATH --yes",
                                              "nw projects init acme --yes"]


def test_no_idea_of_a_shown_project_names_capture(cfg):
    _init(cfg)
    _idea(cfg, "elsewhere", project=None)
    assert WF.first_step(cfg) == {"stage": "idea", "text": "Capture an idea",
                                  "commands": ['nw idea capture "TITLE" --project acme']}


def test_an_open_idea_names_queue_add(cfg):
    _init(cfg)
    iid = _idea(cfg).properties["ID"]
    assert WF.first_step(cfg) == {"stage": "queue", "text": "Queue it (add --yes to write)",
                                  "commands": [f"nw queue add {iid}"]}


def test_an_idea_with_a_spec_shows_its_own_next_step(cfg):
    _init(cfg)
    _spec(cfg, _idea(cfg))
    assert WF.first_step(cfg) == {"stage": "queue", "text": "Queue it",
                                  "commands": ["nw spec export ACME-0001"]}


def test_an_exported_only_idea_is_still_open(cfg):
    _init(cfg)
    task = _idea(cfg)
    _spec(cfg, task)
    W.set_state(cfg, next(t for t in load_tasks(cfg) if "thing" in t.heading), "EXPORTED")
    assert WF.first_step(cfg) == {"stage": "queue", "text": "Queue it (add --yes to write)",
                                  "commands": [AFTER_EXPORT]}


def test_any_campaign_of_a_shown_project_ends_the_first_steps(cfg):
    _init(cfg)
    _campaign(cfg, "hidden", "MERGED", spec_id="SPEC-0001", project="Meta-Tools")
    assert WF.first_step(cfg)["stage"] == "idea"                   # not a shown project
    _campaign(cfg, "old", "ABANDONED")
    assert WF.first_step(cfg) is None
    assert SN.build(cfg)["first_step"] is None


def test_a_first_step_that_fails_is_a_section_error(cfg, monkeypatch):
    def boom(cfg):
        raise OSError("no")
    monkeypatch.setattr(SN, "first_step", boom)
    assert SN.build(cfg)["first_step"] == {"error": "OSError: no"}


# ---- nw next -------------------------------------------------------------------

def _next(*args):
    r = CliRunner().invoke(cli, ["next", *args])
    assert r.exit_code == 0, r.output
    return r.output


def test_next_prints_the_step_without_rows_and_with_them(cfg):
    cfg["outbox_targets"] = {}
    line = ("Next step: Register a project: nw projects add NAME --repo PATH --yes, then "
            "nw projects init NAME --yes")
    out = _next()
    assert "no ideas need a next step" in out and line in out
    _idea(cfg, project=None)
    assert line in _next()
    assert line in _next("--all")


@pytest.mark.parametrize("args", [["--state", "IDEA"], ["--kind", "bug"], ["--tag", "x"],
                                  ["--project", "acme"], ["--workstream", "w"],
                                  ["--priority", "A"], ["--json"]])
def test_next_prints_no_step_with_a_filter_or_json(cfg, args):
    _idea(cfg)
    assert "Next step:" not in _next(*args)


def test_next_prints_no_step_when_there_is_none_or_it_fails(cfg, monkeypatch):
    _idea(cfg)
    _campaign(cfg, "c1", "MERGED")
    assert "Next step:" not in _next()

    def boom(cfg):
        raise OSError("no")
    monkeypatch.setattr("nightwright.report.first_step", boom)
    assert "Next step:" not in _next()


# ---- after export --------------------------------------------------------------

def _hints(cfg, iid):
    """What `nw next --json` and the idea page's data say for the idea."""
    rows = json.loads(_next("--json"))["ideas"]
    return ([r["next"] for r in rows if r["id"] == iid],
            IB.build(cfg)["details"][iid]["next"])


def test_export_next_and_the_idea_page_give_the_same_step_until_queued(cfg):
    _init(cfg)
    task = _idea(cfg)
    iid = task.properties["ID"]
    path = _spec(cfg, task)
    r = CliRunner().invoke(cli, ["spec", "export", "ACME-0001"])
    assert r.exit_code == 0, r.output
    lines = r.output.splitlines()
    assert f"next: {AFTER_EXPORT}" in lines, r.output
    assert lines.index(f"next: {AFTER_EXPORT}") > next(
        i for i, ln in enumerate(lines) if "exported" in ln)
    assert _hints(cfg, iid) == ([AFTER_EXPORT], AFTER_EXPORT)
    assert AFTER_EXPORT in _next()

    _campaign(cfg, "gone", "ABANDONED")                            # does not count
    assert _hints(cfg, iid) == ([AFTER_EXPORT], AFTER_EXPORT)
    _campaign(cfg, "live", "QUEUED")
    assert _hints(cfg, iid) == (["nw queue watch"], "nw queue watch")
    _status(path, "accepted", "in-progress")
    assert _hints(cfg, iid) == (["nw queue watch"], "nw queue watch")


@pytest.mark.parametrize("status,state,hint", [
    ("accepted", "MERGED", "nw spec pull-status ACME-0001"),
    ("in-progress", "HANDED_OFF", "nw spec pull-status ACME-0001"),
    ("in-progress", None, "nw spec pull-status/pull-clock ACME-0001"),
    ("done", "MERGED", "")])
def test_the_hint_by_spec_status_and_campaign(cfg, status, state, hint):
    task = _idea(cfg)
    _spec(cfg, task, status)
    W.set_state(cfg, next(t for t in load_tasks(cfg) if "thing" in t.heading), "EXPORTED")
    if state:
        _campaign(cfg, "c1", state)
    idea = next(t for t in load_tasks(cfg) if "thing" in t.heading)
    assert WF.next_step_for_idea(cfg, idea) == hint
    listed = [t.properties["ID"] for t in collect_next_tasks(cfg)]
    assert listed == ([] if status == "done" else [idea.properties["ID"]])


def test_a_campaign_of_the_idea_counts_without_a_spec_id(cfg):
    task = _idea(cfg)
    iid = task.properties["ID"]
    store.create_campaign(cfg, {"id": "c1", "idea_id": iid, "project": "acme",
                                "state": "SPEC_WRITING", "lean": {}})
    assert WF.exported_hint(cfg, "ACME-0001", "accepted", iid) == "nw queue watch"
    assert WF.exported_hint(cfg, "ACME-0001", "accepted") == AFTER_EXPORT


def test_next_filters_apply_to_exported_ideas_and_state_leaves_them_out(cfg):
    task = _idea(cfg)
    _spec(cfg, task)
    W.set_state(cfg, next(t for t in load_tasks(cfg) if "thing" in t.heading), "EXPORTED")
    assert len(collect_next_tasks(cfg, project="acme")) == 1
    assert collect_next_tasks(cfg, project="other") == []
    assert collect_next_tasks(cfg, state="IDEA") == []
    assert collect_next_tasks(cfg, tag="x") == []


def test_export_without_a_source_idea_prints_the_step_by_spec_id(cfg):
    path, outbound = S.scaffold_outbound(cfg, "acme", title="No idea behind it")
    _status(path, "draft", "accepted")
    assert WF.next_step_after_export(cfg, outbound) == \
        f"review, commit and push, then nw queue add {outbound}"
    _status(path, "accepted", "done")
    assert WF.next_step_after_export(cfg, outbound) == ""


def test_an_export_stands_when_its_next_step_cannot_be_read(cfg, monkeypatch):
    _spec(cfg, _idea(cfg))

    def boom(cfg, spec_id):
        raise OSError("no")
    monkeypatch.setattr("nightwright.cli.next_step_after_export", boom)
    r = CliRunner().invoke(cli, ["spec", "export", "ACME-0001"])
    assert r.exit_code == 0, r.output
    assert "exported" in r.output and "next:" not in r.output
