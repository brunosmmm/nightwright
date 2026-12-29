"""SPEC-0861: nightwright's own work and code notices show only with `develops_nw: true`. An
isolated home with one outside project (`boardwright`) beside nw's own specs and ideas."""
import datetime as dt
import json
import os
import subprocess
from zoneinfo import ZoneInfo

import pytest
from click.testing import CliRunner

from fixtures.dashboard_data import _campaign
from identity_fixtures import Store
from nightwright import doctor as DR
from nightwright import identity as ID
from nightwright import rules as RU
from nightwright.agentic import escalations as ESC
from nightwright.agentic import redmain as RM
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic.dashboard import ideas as I
from nightwright.agentic.dashboard import ideas_build as IB
from nightwright.agentic.dashboard import lifecycle as LC
from nightwright.agentic.dashboard import snapshot as SN
from nightwright.cli import cli

pytestmark = pytest.mark.integration

MT, BW = "Meta-Tools", "boardwright"
UNSET, TRUE = None, True
NOW = dt.datetime.now().astimezone()
TODAY = NOW.date().isoformat()
LIVE = {"SPEC-0004": "IMPLEMENTING", "SPEC-0005": "QUEUED", "SPEC-0006": "WAITING",
        "SPEC-0007": "PARKED"}


def world(tmp_path, value):
    store = Store(tmp_path)
    if value is UNSET:
        del store.cfg["develops_nw"]
    else:
        store.cfg["develops_nw"] = value
    store.cfg.update(timezone="America/New_York", _tz=ZoneInfo("America/New_York"),
                     org_question_keywords=["OPEN", "|", "RESOLVED"])
    (store.repo / "src" / "nightwright").mkdir(parents=True)      # `nw_checkout` must be one
    (store.repo / "pyproject.toml").write_text("")
    store.spec("SPEC-0001", status="done", title="Nw built")
    store.spec("SPEC-0002", title="Nw waiting to start")
    store.spec("SPEC-0003", title="Nw epic", kind="epic")
    where = store.board / "docs" / "specs"
    store.spec("BOARDWRIGHT-0001", where=where, status="done", title="Board built")
    store.spec("BOARDWRIGHT-0002", where=where, title="Board after nw", parent=f"{MT}/SPEC-0003")
    (store.org / "ideas.org").write_text(
        "#+TODO: IDEA INCUBATE SPECCED | PROMOTED DROPPED RESEARCHED\n")
    store.idea("IDEA-2001", project=BW, title="Board thought", created=TODAY, after="IDEA-2002")
    store.idea("IDEA-2002", project=MT, title="Nw thought about gliders", created=TODAY)
    store.idea("IDEA-2003", title="Unplaced thought", created=TODAY)
    for root, title in ((store.repo, "Nw's parts"), (store.board, "Board parts")):
        folder = root / "docs" / "specs" / "map"
        folder.mkdir(parents=True)
        (folder / "_map.yaml").write_text(json.dumps({"title": title, "covers": ["src/**"]}))
        (folder / "queue.yaml").write_text(json.dumps({"name": "Queue", "does": "holds work"}))
    return store


def live(store, *specs):
    for sid in specs:
        store.spec(sid, title=f"Live {sid}")
        _campaign(store.cfg, f"{sid}-run", LIVE[sid], NOW)


def rows(doc):
    out, todo = [], [r for s in doc["sections"] for r in s["rows"]]
    while todo:
        row = todo.pop()
        out.append(row)
        todo += row["children"]
    return {r["id"]: r for r in out}


def test_the_setting_is_only_the_yaml_boolean():
    for value in (None, False, "true", "yes", 1):
        assert not RU.develops_nw({"develops_nw": value})
        assert not RU.project_shown({"develops_nw": value}, MT)
        assert RU.project_shown({"develops_nw": value}, BW)
    assert not RU.develops_nw({}) and RU.project_shown({}, "")
    assert RU.develops_nw({"develops_nw": True}) and RU.project_shown({"develops_nw": True}, MT)


@pytest.mark.parametrize("value", [UNSET, TRUE])
def test_the_roadmap_lists_nw_to_its_developers_only(tmp_path, value):
    cfg = world(tmp_path, value).cfg
    doc = RV.build(cfg)
    shown = value is TRUE
    listed = set(rows(doc))
    assert listed == ({"SPEC-0002", "SPEC-0003"} if shown else set())
    keys = {i["key"] for i in doc["map"]["items"]}
    assert (f"{MT}/SPEC-0002" in keys) is shown
    assert ([e["key"] for e in doc["map"]["epics"]] == [f"{MT}/SPEC-0003"]) is shown
    assert {p["name"] for p in doc["projects"]} == ({MT, BW, "not recorded"} if shown
                                                    else {BW, "not recorded"})
    assert {i["id"] for i in doc["ideas"]} == {"IDEA-2003"}            # the others are items
    items = {i["id"]: i for i in doc["map"]["items"]}
    assert items["BOARDWRIGHT-0002"]["epic"] == f"{MT}/SPEC-0003"     # it may name a hidden epic
    waiter = items["IDEA-2001"]                                     # waits on an idea of nw's
    if shown:
        assert [w["project"] for w in waiter["remote_waits"]] == [MT]
        assert waiter["other_waits"] == []
    else:
        assert waiter["remote_waits"] == [] and waiter["needs"] == []
        assert waiter["other_waits"] == [{"ref": "IDEA-2002", "why": "not on the map"}]
        assert not [k for k in keys if k.startswith(f"{MT}/")]
    text = "\n".join(RV.text_lines(RV.build(cfg, with_map=False)))
    assert ("Nw waiting to start" in text) is shown and ("Nw epic" in text) is shown


@pytest.mark.parametrize("value", [UNSET, TRUE])
def test_the_totals_count_every_shown_project(tmp_path, value):
    store = world(tmp_path, value)
    # `done` only on a live branch is not finished
    worktree = tmp_path / "worktree"
    store.spec("SPEC-0050", where=worktree / "docs" / "specs", status="done")
    store.campaign("SPEC-0050-run", state="IMPLEMENTING", spec_id="SPEC-0050", project=MT,
                   spec={"rel_path": "docs/specs/0050-s.md"},
                   repo={"root": str(store.repo), "worktree": str(worktree)})
    want = (2, 3) if value is TRUE else (1, 2)
    for with_map in (True, False):
        summary = RV.build(store.cfg, with_map=with_map)["summary"]
        assert (summary["finished"], summary["ideas"]) == want, with_map


def test_a_project_with_unreadable_specs_adds_nothing(tmp_path):
    store = world(tmp_path, UNSET)
    broken = tmp_path / "broken"
    (broken / "docs").mkdir(parents=True)
    (broken / "docs" / "specs").write_text("not a directory")
    store.cfg["outbox_targets"]["broken"] = {"repo_path": str(broken)}
    assert RV.build(store.cfg)["summary"]["finished"] == 1
    (store.org / "ideas.org").unlink()
    store.cfg["org_ideas_file"] = str(store.org / "gone.org")
    assert RV.build(store.cfg)["summary"]["ideas"] is None


def test_the_roadmap_serves_without_its_spec_index(tmp_path, monkeypatch):
    cfg = world(tmp_path, TRUE).cfg

    def boom(*a, **k):
        raise RuntimeError("no index")

    monkeypatch.setattr(ID, "Index", boom)
    for with_map in (True, False):
        doc = RV.build(cfg, with_map=with_map)
        assert doc["summary"]["finished"] is None and "SPEC-0002" in rows(doc) and "map" not in doc
        assert RV.text_lines(doc)[-1].startswith("unknown finished · open ideas: ")   # not a 0


def test_live_nw_work_is_never_hidden(tmp_path):
    store = world(tmp_path, UNSET)
    live(store, *LIVE)
    doc = RV.build(store.cfg)
    assert {sid: r["state"] for sid, r in rows(doc).items() if sid in LIVE} == LIVE
    assert not {"SPEC-0001", "SPEC-0002", "SPEC-0003"} & set(rows(doc))
    mine = {i["id"] for i in doc["map"]["items"] if i["project"] == MT}
    assert mine == set(LIVE)
    assert {p["name"]: p["items"] for p in doc["projects"]}[MT] == len(LIVE)
    # the home page draws these rows
    snap = SN.build(store.cfg)
    drawn = [*snap["active"], *snap["needs_you"], *snap["conductor_handling"], *snap["waiting"],
             *snap["backlog"]["rows"]]
    assert {f"{sid}-run" for sid in LIVE} <= {r["campaign"] for r in drawn}


@pytest.mark.parametrize("value", [UNSET, TRUE])
def test_a_waiting_nw_campaign_is_not_nested_under_a_hidden_spec(tmp_path, value):
    store = world(tmp_path, value)
    live(store, "SPEC-0006")
    store.spec("SPEC-0006", title="Live SPEC-0006", depends_on=["SPEC-0002"])
    doc = RV.build(store.cfg)
    top = {r["id"] for s in doc["sections"] for r in s["rows"]}
    assert rows(doc)["SPEC-0006"]["state"] == "WAITING"
    if value is TRUE:                                       # the control: it nests under a shown one
        assert "SPEC-0006" in [c["id"] for c in rows(doc)["SPEC-0002"]["children"]]
    else:
        assert "SPEC-0006" in top and "SPEC-0002" not in rows(doc)
        assert rows(doc)["SPEC-0006"]["also_needs"] == ["SPEC-0002"]


def test_a_live_idea_or_epic_campaign_stays_on_the_map(tmp_path):
    store = world(tmp_path, UNSET)
    store.campaign("IDEA-2002-run", state="IMPLEMENTING", kind="idea", project=MT,
                   idea={"id": "IDEA-2002"})
    _campaign(store.cfg, "SPEC-0003-run", "PARKED", NOW)
    doc = RV.build(store.cfg)
    named = {i["idea_id"] for i in doc["map"]["items"]} | {i["id"] for i in doc["ideas"]}
    assert "IDEA-2002" in named
    found = rows(doc)
    assert found["IDEA-2002"]["campaign"] == "IDEA-2002-run" and "SPEC-0003" in found
    assert [e["key"] for e in doc["map"]["epics"]] == [f"{MT}/SPEC-0003"]


@pytest.mark.parametrize("value", [UNSET, TRUE])
def test_the_ideas_document_leaves_nw_out_and_keeps_its_pages(tmp_path, value):
    cfg = world(tmp_path, value).cfg
    built = IB.build(cfg)
    listing, shown = built["list"], value is TRUE
    ids = {"IDEA-2001", "IDEA-2003"} | ({"IDEA-2002"} if shown else set())
    assert {r["id"] for r in listing["ideas"]} == ids
    assert {a["id"] for a in listing["activity"]} == ids
    entries = {p["key"]: p for p in listing["projects"]}
    assert set(entries) == {"all", BW, "none"} | ({MT} if shown else set())
    assert (entries["all"]["open"], entries["all"]["new_recent"]) == (len(ids), len(ids))
    assert set(listing["project_slots"]) == {BW} | ({MT} if shown else set())
    assert set(listing["maps"]) == set(built["maps"]) == {BW} | ({MT} if shown else set())
    view = I.View(built, error=None, restored=False)
    assert (view.map_doc(MT) is not None) is shown
    assert json.loads(view.search_ids("gliders")[1])["ids"] == (["IDEA-2002"] if shown else [])
    # its own page still opens from a direct link
    assert json.loads(view.detail("IDEA-2002")[1])["title"] == "Nw thought about gliders"


@pytest.mark.parametrize("value", [UNSET, TRUE])
def test_the_ideas_document_never_loses_track_of_an_unlisted_idea(tmp_path, value):
    store = world(tmp_path, value)
    store.idea("IDEA-2004", project=MT, title="Nw waits on the board", after="IDEA-2001")
    with open(store.org / "ideas.org", "a") as fh:
        fh.write(f"* IDEA Nw note without an id\n:PROPERTIES:\n:PROJECT: {MT}\n:END:\n")
    built = IB.build(store.cfg)
    assert built["list"]["unaddressable"] == (1 if value is TRUE else 0)
    board = built["details"]["IDEA-2001"]
    assert [w["id"] for w in board["waited_on_by"]] == (["IDEA-2004"] if value is TRUE else [])
    wait, = board["prerequisites"]
    assert wait["ref"] == "IDEA-2002" and wait.get("hidden", False) is (value is UNSET)


def test_a_build_made_with_the_other_value_is_rebuilt(tmp_path):
    cfg = world(tmp_path, UNSET).cfg
    before = I.watermark(cfg)
    assert I.watermark(cfg) == before
    assert I.watermark({**cfg, "develops_nw": True}) != before


def red(cfg, project):
    RM._save(cfg, project, {**RM._blank(), "episode": 1, "open": True,
                            "opened_at": NOW.isoformat()})


def mains(cfg):
    doc = SN.build(cfg)
    return ([r["project"] for r in doc["main"]["red"]],
            sorted(r["project"] for r in doc["main"]["projects"]), doc["health"]["develops_nw"])


@pytest.mark.parametrize("value", [UNSET, TRUE])
def test_the_snapshot_main_leaves_nw_out(tmp_path, value):
    cfg = world(tmp_path, value).cfg
    red(cfg, MT), red(cfg, BW)
    both = sorted([MT, BW])
    if value is TRUE:
        assert mains(cfg) == (both, both, True)
    else:
        assert mains(cfg) == ([BW], [BW], False)
    # no project at all is an empty list, not an error
    if value is UNSET:
        del cfg["outbox_targets"][BW]
        (tmp_path / "data" / "agentic" / "projects" / BW / RM.FILE).unlink()
        assert mains(cfg) == ([], [], False)


def test_a_failing_nw_main_stays_out_of_the_main_card_even_with_work_waiting(tmp_path):
    store = world(tmp_path, UNSET)
    live(store, "SPEC-0004")
    ESC._create(store.cfg, {"campaign": None, "project": MT, "question": "Revert?",
                            "options": [], "recommend": None, "from": "conductor"})
    red(store.cfg, MT)
    assert mains(store.cfg)[:2] == ([], [BW])
    snap = SN.build(store.cfg)                              # the work itself is still in sight
    assert "SPEC-0004-run" in {r["campaign"] for r in snap["active"]}
    assert "Revert?" in json.dumps(snap["inbox"])


def nw(cfg, monkeypatch, *args):
    monkeypatch.setattr("nightwright.cli.load_config", lambda *a, **k: cfg)
    r = CliRunner().invoke(cli, list(args), env={"COLUMNS": "200"})
    assert r.exit_code == 0, r.output
    return r.output


@pytest.mark.parametrize("value", [UNSET, TRUE])
def test_nw_projects_lists_nw_to_its_developers_only(tmp_path, monkeypatch, value):
    cfg = world(tmp_path, value).cfg
    listed = json.loads(nw(cfg, monkeypatch, "projects", "list", "--json"))["projects"]
    assert [p["name"] for p in listed] == ([MT, BW] if value is TRUE else [BW])
    table = nw(cfg, monkeypatch, "projects")
    assert BW in table and (MT in table) is (value is TRUE)
    # routing still knows the project
    assert RU.registered_projects(cfg) == [MT, BW]
    assert [p["name"] for p in RU.projects_payload(cfg)["projects"]] == [MT, BW]


def old_dashboard(tmp_path, cfg, monkeypatch, *, active="active"):
    """An installed dashboard service whose server runs other code than its checkout's; only
    systemd is faked."""
    code = tmp_path / "code"
    code.mkdir()
    env = {**os.environ, "GIT_AUTHOR_NAME": "a", "GIT_AUTHOR_EMAIL": "a@b",
           "GIT_COMMITTER_NAME": "a", "GIT_COMMITTER_EMAIL": "a@b"}
    for args in (["init", "-q"], ["commit", "-q", "--allow-empty", "-m", "c"]):
        subprocess.run(["git", "-C", str(code), *args], check=True, env=env)
    monkeypatch.setattr(LC, "unit_dir", lambda: tmp_path / "units")
    LC.unit_path(LC.unit_name(None)).parent.mkdir()
    LC.unit_path(LC.unit_name(None)).write_text("[Service]\n")
    monkeypatch.setattr(LC, "systemctl_show", lambda *a, **k: {
        "LoadState": "loaded", "UnitFileState": "enabled", "ActiveState": active})
    monkeypatch.setattr(LC, "linger_enabled", lambda *a, **k: True)
    LC.write_server_record(cfg, {
        "pid": os.getpid(), "ticks": LC.start_ticks(os.getpid()), "url": "http://127.0.0.1:1",
        "bind": "auto", "code_watch": True, "code_sha": "0" * 40, "code_root": str(code),
        "listeners": [{"state": "listening", "url": "http://127.0.0.1:1"}]})


def doctor(cfg, tmp_path, **kw):
    checks = DR.run(cfg, which=lambda name: None, shell_env="", skills_dest=tmp_path / "skills",
                    run_cmd=lambda *a, **k: subprocess.CompletedProcess(a, 1, "", ""), **kw)
    return {c["id"]: c for c in checks}


@pytest.mark.parametrize("value", [UNSET, TRUE])
def test_doctor_names_nw_and_its_stale_code_to_its_developers_only(tmp_path, monkeypatch, value):
    cfg = world(tmp_path, value).cfg
    old_dashboard(tmp_path, cfg, monkeypatch)
    checks = doctor(cfg, tmp_path)
    shown = value is TRUE
    assert (f"project.{MT}.config" in checks) is shown
    assert (MT in json.dumps(checks)) is shown
    dashboard = checks["agentic.dashboard"]
    assert dashboard["status"] == ("warn" if shown else "ok")
    assert ("running code" in json.dumps(dashboard)) is shown
    # asked for by name, it is checked
    assert f"project.{MT}.config" in doctor(cfg, tmp_path, project=MT)


def test_doctor_keeps_the_dashboards_other_problems(tmp_path, monkeypatch):
    cfg = world(tmp_path, UNSET).cfg
    old_dashboard(tmp_path, cfg, monkeypatch, active="failed")
    dashboard = doctor(cfg, tmp_path)["agentic.dashboard"]
    assert dashboard["status"] == "warn" and "installed but not active" in dashboard["summary"]
    assert "running code" not in json.dumps(dashboard)


@pytest.mark.parametrize("value", [UNSET, TRUE])
def test_doctors_missing_checkout_names_nw_to_its_developers_only(monkeypatch, value):
    monkeypatch.setattr(RU, "discover_nw_checkout", lambda: None)
    check = DR.check_checkout({} if value is UNSET else {"develops_nw": True})
    assert check["status"] == "warn" and (MT in check["detail"]) is (value is TRUE)
