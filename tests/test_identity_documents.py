"""SPEC-0729: the identity record in machine documents."""
import datetime as dt
import json
import logging
from pathlib import Path

import pytest
from click.testing import CliRunner

import waits
from identity_fixtures import Store
from nightwright import identity as I
from nightwright.agentic import queue as Q
from nightwright.agentic import roadmap_map as RM
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic import runner_jobs as RJ
from nightwright.agentic import spec_review as SR
from nightwright.agentic.dashboard import campaign as CA
from nightwright.agentic.dashboard import identity_doc as ID
from nightwright.agentic.dashboard import snapshot as SN
from nightwright.cli import cli

pytestmark = pytest.mark.fast

EIGHT = {"project", "kind", "epic", "epic_project", "idea_id", "spec_id", "waits", "conflicts"}
MORE = ("epic", "epic_project", "waits", "conflicts")
UNRESOLVED = {"epic": "not recorded", "epic_project": "not recorded", "waits": "not recorded",
              "conflicts": []}
NOW = dt.datetime(2026, 12, 27, 12, 0, tzinfo=dt.timezone.utc)
DASHBOARD = ("snapshot", "campaign")
#: what moves with the clock between two builds of the same document
CLOCK = ("generated_at", "rev", "age_s", "now", "lag_s", "idle_s", "elapsed_s", "duration_s",
         "wait_now", "wait_totals", "generated", "end", "queue_s", "off_node_wait_s", "wait_s",
         "wall_s", "work_s", "parked_s", "causes")          # the last three: SPEC-0794


def campaign(s, cid, spec_id=None, *, state="QUEUED", project="Meta-Tools", **more):
    repo = {"root": str(s.repo), "base": "main", "branch": f"nw/{cid}"}
    spec = {"rel_path": f"docs/specs/{spec_id.split('-')[1]}-s.md"} if spec_id else {}
    return s.campaign(cid, state=state, project=project, spec_id=spec_id, spec=spec, repo=repo,
                      kind=more.pop("kind", "implement"), **more)


def escalation(s, eid, **fields):
    directory = Path(s.cfg["data_dir"]) / "agentic" / "escalations"
    directory.mkdir(parents=True, exist_ok=True)
    rec = {"schema": "nw.escalation.v1", "id": eid, "status": "open", "question": "?",
           "options": [], "created": "2026-12-20T00:00:00+00:00", "by": "conductor",
           "campaign": None, "spec_id": None, "project": None, "idea_id": None, **fields}
    (directory / f"{eid}.json").write_text(json.dumps(rec))


def review(s, sid):
    SR.save_review(s.cfg, {
        "schema": "nw.spec.review.v1", "spec_id": sid, "verdict": "approve", "spec_sha256": "a" * 64,
        "reviewed_at": "2026-12-20T00:00:00+00:00", "model": "m", "findings": [],
        "spec_path": str((s.specs / f"{sid.split('-')[1]}-s.md").resolve())})


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = Store(tmp_path)
    board = s.board / "docs" / "specs"
    s.spec("BOARDWRIGHT-0002", where=board)
    s.epic("SPEC-2000")
    s.epic("SPEC-2003")
    s.idea("IDEA-001", spec="SPEC-2001")
    s.idea("IDEA-002", epic="SPEC-2003")                        # disagrees with `parent`
    s.idea("IDEA-005", project="Meta-Tools", epic="SPEC-2000")  # no spec
    s.idea("IDEA-008")                                          # no project, epic or spec
    s.spec("SPEC-2001", parent="SPEC-2000", source_idea="IDEA-001", depends_on=["BOARDWRIGHT-0002"])
    s.spec("SPEC-2002", parent="SPEC-2000", source_idea="IDEA-002")
    s.spec("SPEC-2004")                                         # no idea, no epic
    s.spec("SPEC-2005", depends_on=["SPEC-2004"])               # nests under it on the roadmap
    campaign(s, "c-spec", "SPEC-2001", idea={"id": "IDEA-001"})
    campaign(s, "c-conflict", "SPEC-2002")
    campaign(s, "c-bare", "SPEC-2004")
    campaign(s, "c-idea", kind="idea", idea={"id": "IDEA-005"})
    escalation(s, "ESC-0001", campaign="c-spec", spec_id="SPEC-2001", project="Meta-Tools")
    escalation(s, "ESC-0002", campaign="gone-1", spec_id="SPEC-2002", project="Meta-Tools")
    escalation(s, "ESC-0003", idea_id="IDEA-005", project="Meta-Tools")
    escalation(s, "ESC-0004", project="Meta-Tools")
    review(s, "SPEC-2001")
    review(s, "SPEC-2004")
    monkeypatch.setattr("nightwright.cli.load_config", lambda: s.cfg)
    monkeypatch.setattr(RJ, "delegate", lambda cfg: None)
    monkeypatch.setattr(SR, "reviewer_run_settings", lambda *a, **k: ({"name": "p"}, {}))
    monkeypatch.setattr(SR, "reviewing_line", lambda *a: "reviewing")
    monkeypatch.setattr(SR, "would_pick", lambda *a, **k: None)
    monkeypatch.setattr(SR, "run_spec_review", lambda cfg, path, sid, **k: {
        "schema": "nw.spec.review.v1", "spec_id": sid, "spec_path": str(Path(path).resolve()),
        "verdict": "approve", "findings": []})
    monkeypatch.chdir(s.repo)
    return s


def run(*args):
    result = CliRunner().invoke(cli, list(args), catch_exceptions=False)
    assert result.exit_code == 0, result.output
    return json.loads(result.stdout)


def documents(s) -> dict:
    return {
        "snapshot": SN.build(s.cfg, now=NOW),
        "campaign": CA.build(s.cfg, "c-spec"),
        "backlog": run("queue", "backlog", "--json"),
        "esc": run("escalations", "show", "ESC-0001", "--json"),
        "escs": run("escalations", "list", "--json"),
        "review": run("spec", "review", "SPEC-2004", "--force", "--json"),
        "shown": run("spec", "review", "SPEC-2001", "--show", "--json"),
        "reviews": run("spec", "reviews", "--json"),
        "show": run("campaign", "show", "c-spec", "--json"),
        "roadmap": RV.build(s.cfg),
    }


def section_rows(doc) -> list:
    out, todo = [], [r for section in doc["sections"] for r in section["rows"]]
    while todo:
        row = todo.pop()
        out.append(row)
        todo += row["children"]
    return out


def by(rows, key, value) -> dict:
    return next(r for r in rows if r[key] == value)


def record(s, cid) -> dict:
    index = I.Index(s.cfg)
    with Q.read_once(reuse_parsed=True):
        return index.of_item(campaign=cid)


def spec_record(s, sid) -> dict:
    index = I.Index(s.cfg)
    with Q.read_once(reuse_parsed=True):
        return index.of_spec("Meta-Tools", sid)


def bare(identity) -> dict:
    return {k: v for k, v in identity.items() if k != "refs"}


# ---- of_item ----------------------------------------------------------------------------------

def test_of_item_rules(store):
    s = store
    campaign(s, "c-ended", "SPEC-2001", state="MERGED")
    theirs = s.spec("SPEC-2004", where=s.board / "docs" / "specs")   # two projects hold the id
    index = I.Index(s.cfg)
    assert index.of_item(campaign="c-ended", spec_id="SPEC-2002") == index.of_campaign(
        next(st for st in index.campaigns if st["id"] == "c-ended"))
    assert index.of_item(campaign="gone", spec_id="SPEC-2001") == index.of_spec("Meta-Tools",
                                                                               "SPEC-2001")
    mine = s.specs / "2004-s.md"
    assert index.of_item(spec_id="SPEC-2004", project="boardwright",
                         spec_path=str(mine))["project"] == "Meta-Tools"
    assert index.of_item(spec_id="SPEC-2004", spec_path=str(theirs))["project"] == "boardwright"
    assert index.of_item(spec_id="SPEC-2004", project="boardwright")["project"] == "boardwright"
    assert index.of_item(spec_id="SPEC-2004")["project"] == "not recorded"
    assert index.of_item(spec_id="BOARDWRIGHT-0002", project="Meta-Tools")["project"] == "boardwright"
    assert index.of_item(spec_id="SPEC-7777") == {
        **UNRESOLVED, "project": "not recorded", "kind": "work", "idea_id": "not recorded",
        "spec_id": "SPEC-7777"}
    assert index.of_item(spec_id="SPEC-7777", project="boardwright")["project"] == "boardwright"
    assert index.of_item(idea_id="IDEA-005")["epic"] == "SPEC-2000"
    assert index.of_item(idea_id="IDEA-999") == {
        **UNRESOLVED, "project": "not recorded", "kind": "work", "idea_id": "IDEA-999",
        "spec_id": "not recorded"}
    assert index.of_item(project="Meta-Tools") is None
    for unset in (None, "", "none", "not recorded", "conflict"):
        assert index.of_item(campaign=unset, spec_id=unset, idea_id=unset) is None
        assert index.of_item(spec_id=unset, idea_id="IDEA-005")["idea_id"] == "IDEA-005"
        assert index.of_item(spec_id="SPEC-2001", project=unset)["project"] == "Meta-Tools"


# ---- the documents ----------------------------------------------------------------------------

def test_every_document_carries_the_record(store):
    docs = documents(store)
    rows = section_rows(docs["roadmap"])
    snap = docs["snapshot"]
    listed = [
        *snap["backlog"]["rows"], *snap["backlog"]["top"],
        *(e for e in snap["inbox"]["escalations"] if e["id"] != "ESC-0004"),
        *snap["spec_reviews"], docs["campaign"]["state"], *docs["backlog"]["items"], docs["esc"],
        *(e for e in docs["escs"]["escalations"] if e["id"] != "ESC-0004"), docs["review"],
        docs["shown"], *docs["reviews"]["reviews"], docs["show"], *rows,
        *docs["roadmap"]["map"]["items"], *docs["roadmap"]["ideas"]]
    for item in listed:
        assert set(bare(item["identity"])) == EIGHT, item
    assert "identity" not in by(docs["escs"]["escalations"], "id", "ESC-0004")
    assert by(docs["roadmap"]["ideas"], "id", "IDEA-008")["identity"]["project"] == "not recorded"
    assert by(docs["escs"]["escalations"], "id", "ESC-0003")["identity"]["epic"] == "SPEC-2000"
    assert any(r["children"] for r in rows)

    want = record(store, "c-spec")
    for got in (by(snap["backlog"]["rows"], "campaign", "c-spec"), docs["campaign"]["state"],
                by(docs["backlog"]["items"], "campaign", "c-spec"), docs["esc"], docs["show"],
                by(rows, "campaign", "c-spec"),
                by(docs["roadmap"]["map"]["items"], "spec_id", "SPEC-2001")):
        assert bare(got["identity"]) == want
    assert want["epic"] == "SPEC-2000" and want["idea_id"] == "IDEA-001"
    assert [(w["project"], w["ref"], w["met"]) for w in want["waits"]] == [
        ("boardwright", "BOARDWRIGHT-0002", False)]
    reviews = docs["reviews"]["reviews"]
    linked = spec_record(store, "SPEC-2001")
    assert (linked["project"], linked["epic"], linked["idea_id"]) == (
        "Meta-Tools", "SPEC-2000", "IDEA-001")
    assert [(w["project"], w["ref"]) for w in linked["waits"]] == [
        ("boardwright", "BOARDWRIGHT-0002")]
    assert docs["shown"]["identity"] == by(reviews, "spec_id", "SPEC-2001")["identity"] == linked
    unlinked = spec_record(store, "SPEC-2004")
    assert (unlinked["project"], unlinked["epic"], unlinked["idea_id"]) == (
        "Meta-Tools", "not recorded", "not recorded")
    assert docs["review"]["identity"] == by(reviews, "spec_id", "SPEC-2004")["identity"] == unlinked
    # a wait's or a conflict's project gets no color slot of its own
    assert ID.projects({"identity": {"project": "a", "waits": [{"project": "b"}],
                                     "conflicts": [{"values": [{"project": "c"}]}]},
                        "waits": [{"project": "d"}]}) == {"a", "d"}

    for cid, sid, epic in (("c-conflict", "SPEC-2002", "conflict"),
                           ("c-bare", "SPEC-2004", "not recorded")):
        want = record(store, cid)
        assert want["epic"] == epic and want["spec_id"] == sid
        for got in (by(snap["backlog"]["rows"], "campaign", cid),
                    by(docs["backlog"]["items"], "campaign", cid), by(rows, "campaign", cid),
                    by(docs["roadmap"]["map"]["items"], "spec_id", sid)):
            assert bare(got["identity"]) == want
    gone = by(docs["escs"]["escalations"], "id", "ESC-0002")["identity"]
    assert gone["spec_id"] == "SPEC-2002" and gone["conflicts"][0]["field"] == "epic"


def test_a_review_of_an_id_two_projects_hold_reads_its_files_project(store):
    theirs = store.spec("SPEC-2004", where=store.board / "docs" / "specs")
    for path, project in ((theirs, "boardwright"), (store.specs / "2004-s.md", "Meta-Tools")):
        out = run("spec", "review", "--path", str(path), "--force", "--json")
        assert out["identity"]["project"] == project
    # a stored review row has no path, so no project can be told
    rows = run("spec", "reviews", "--json")["reviews"]
    assert by(rows, "spec_id", "SPEC-2004")["identity"]["project"] == "not recorded"


def test_display_rules_keep_the_dashboard_names(store):
    s = store
    s.idea("IDEA-006", project="Meta-Tools")
    s.spec("SPEC-2006")                                     # names no idea of its own
    campaign(s, "c-state", "SPEC-2006", idea={"id": "IDEA-006"})
    campaign(s, "c-nofile", "SPEC-9999", idea={"id": "IDEA-005"})
    rows = SN.build(s.cfg, now=NOW)["backlog"]["rows"]
    links = I.link_map(s.cfg)
    states = {st["id"]: st for st in I.Index(s.cfg).campaigns}
    for cid in ("c-state", "c-nofile"):
        names = I.names_of_campaign(links, states[cid])
        got = by(rows, "campaign", cid)["identity"]
        assert {k: got[k] for k in names} == names
        assert set(got) - {"refs"} == EIGHT
        own = record(s, cid)
        assert (own["idea_id"], own["spec_id"]) != (names["idea_id"], names["spec_id"])


def test_dashboard_rows_without_a_loaded_campaign(store):
    store.idea("IDEA-009", project="Meta-Tools", epic="SPEC-2000", after="SPEC-2004")
    out = ID.annotate(store.cfg, {"needs_you": [
        {"idea_id": "IDEA-009"},
        {"campaign": "gone-1", "spec_id": "SPEC-2001", "project": "Meta-Tools"},
        {"campaign": "gone-2", "spec_id": "SPEC-7777"},
        {"campaign": "far-1", "host": "box", "project": "Meta-Tools", "spec_id": "SPEC-2001"}]})
    idea, spec, unknown, far = (r["identity"] for r in out["needs_you"])
    assert idea["epic"] == "SPEC-2000" and idea["spec_id"] == "none"
    assert [(w["ref"], w["met"]) for w in idea["waits"]] == [("SPEC-2004", False)]
    assert spec["epic"] == "SPEC-2000" and spec["waits"][0]["ref"] == "BOARDWRIGHT-0002"
    assert unknown["spec_id"] == "SPEC-7777" and unknown["epic"] == "not recorded"
    assert {k: far[k] for k in MORE} == UNRESOLVED and far["spec_id"] == "SPEC-2001"
    lost = ID.annotate(store.cfg, {"needs_you": [{"campaign": "gone-3"}]})["needs_you"][0]
    assert {k: lost["identity"][k] for k in MORE} == UNRESOLVED


def strip(value, name):
    """A document without what this spec adds, and without what moves with the clock."""
    if isinstance(value, list):
        return [strip(v, name) for v in value]
    if not isinstance(value, dict):
        return value
    out = {}
    for k, v in value.items():
        if k in CLOCK or k == "members":
            continue
        if k == "identity":
            if name not in DASHBOARD:
                continue
            v = {key: x for key, x in v.items() if key not in MORE}
        out[k] = strip(v, name)
    return out


def disable(monkeypatch):
    monkeypatch.setattr(I, "records_for", lambda cfg, asks: None)
    monkeypatch.setattr(RM, "_identify", lambda *a: None)


def stored(s) -> dict:
    root = Path(s.cfg["data_dir"]) / "agentic"
    return {str(p): p.read_bytes() for sub in ("campaigns", "escalations", "reviews")
            for p in (root / sub).rglob("*.json")}


def test_additive_only_and_stored_files_unchanged(store, monkeypatch):
    before = stored(store)                                  # before anything is emitted
    documents(store)                                        # warm every cache
    with_ids = documents(store)
    assert stored(store) == before
    disable(monkeypatch)
    plain = documents(store)
    for name, doc in with_ids.items():
        assert strip(doc, name) == strip(plain[name], name), name
        assert name in DASHBOARD or '"identity"' not in json.dumps(plain[name])


def test_members_on_epic_rows(store):
    store.spec("SPEC-2009", parent="SPEC-2000", status="done")
    store.spec("SPEC-2010", parent="SPEC-2000", status="rejected")
    doc = RV.build(store.cfg)
    index = I.Index(store.cfg)
    with Q.read_once(reuse_parsed=True):
        want = json.loads(json.dumps(index.epic_members("Meta-Tools", "SPEC-2000")))
    assert {m["state"] for m in want} == {"open", "finished", "dropped"}
    assert by(section_rows(doc), "id", "SPEC-2000")["members"] == want
    epic = by(doc["map"]["epics"], "id", "SPEC-2000")
    assert epic["members"] == want
    states = [m["state"] for m in epic["members"]]
    assert (epic["finished"], epic["dropped"], epic["total"]) == (
        states.count("finished"), states.count("dropped"), len(states) - states.count("dropped"))
    assert "members" not in by(section_rows(doc), "id", "SPEC-2001")
    text = json.dumps(RV.build(store.cfg, with_map=False))
    assert '"identity"' not in text and '"members"' not in text


def test_idea_campaigns_on_the_roadmap(store):
    s = store
    s.idea("IDEA-007", project="Meta-Tools")
    s.spec("SPEC-2007", source_idea="IDEA-007", parent="SPEC-2000")
    campaign(s, "c-one", kind="idea", idea={"id": "IDEA-007"})
    campaign(s, "c-noproj", kind="idea", idea={"id": "IDEA-008"})
    doc = RV.build(s.cfg)
    rows, items = section_rows(doc), doc["map"]["items"]

    row = by(rows, "campaign", "c-one")["identity"]
    piece = by(items, "id", "SPEC-2007")["identity"]
    assert row == record(s, "c-one") and row["spec_id"] == "none"
    assert piece["spec_id"] == "SPEC-2007" and piece["epic"] == "SPEC-2000"

    row = by(rows, "campaign", "c-noproj")["identity"]
    piece = by(items, "id", "IDEA-008")["identity"]
    assert row == record(s, "c-noproj") and row["project"] == "Meta-Tools"
    assert piece["project"] == "not recorded"


# ---- cost and failure -------------------------------------------------------------------------

def count_indexes(monkeypatch) -> list:
    built, init = [], I.Index.__init__

    def counted(self, cfg):
        built.append(1)
        init(self, cfg)
    monkeypatch.setattr(I.Index, "__init__", counted)
    return built


def test_one_index_per_document(store, monkeypatch):
    documents(store)                                        # warm the link map
    built = count_indexes(monkeypatch)
    builds = [
        lambda: SN.build(store.cfg, now=NOW), lambda: CA.build(store.cfg, "c-spec"),
        lambda: run("queue", "backlog", "--json"), lambda: run("escalations", "list", "--json"),
        lambda: run("escalations", "show", "ESC-0001", "--json"),
        lambda: run("spec", "reviews", "--json"),
        lambda: run("spec", "review", "SPEC-2001", "--show", "--json"),
        lambda: run("spec", "review", "SPEC-2001", "--force", "--json"),
        lambda: run("campaign", "show", "c-spec", "--json"), lambda: RV.build(store.cfg)]
    for build in builds:
        built.clear()
        build()
        assert len(built) == 1
    built.clear()
    run("escalations", "show", "ESC-0004", "--json")
    ID.annotate(store.cfg, {"active": [], "needs_you": [{"host": "box", "spec_id": "SPEC-1"}]})
    run("spec", "reviews", "--verdict", "split", "--json")
    assert not built


def test_a_raising_index_leaves_the_documents_as_they_were(store, monkeypatch, caplog):
    documents(store)

    def boom(self, cfg):
        raise RuntimeError("no index")
    with monkeypatch.context() as m:
        disable(m)
        plain = documents(store)
    monkeypatch.setattr(I.Index, "__init__", boom)
    with caplog.at_level(logging.WARNING):
        caplog.clear()
        run("queue", "backlog", "--json")
        assert [r.name for r in caplog.records] == [I.__name__]
    broken = documents(store)
    assert "map" not in broken["roadmap"]                   # as before: the map needs the index
    for key in ("projects", "map", "ideas"):
        plain["roadmap"].pop(key)
    for name, doc in broken.items():
        assert strip(doc, name) == strip(plain[name], name), name
        assert "epic_project" not in json.dumps(doc), name


def test_a_failing_record_leaves_the_map(store, monkeypatch, caplog):
    def boom(self, **kw):
        raise RuntimeError("no record")
    monkeypatch.setattr(I.Index, "of_item", boom)
    doc = RV.build(store.cfg)
    text = json.dumps(doc)
    assert doc["map"]["items"] and '"identity"' not in text and '"members"' not in text
    assert any(r.name == RM.__name__ for r in caplog.records)
    four = SN.build(store.cfg, now=NOW)["backlog"]["rows"][0]["identity"]
    assert set(four) - {"refs"} == EIGHT - set(MORE)


# ---- SPEC-0755: the campaign page waits for no rebuild of the index -----------------------------

def _settled(records):
    assert waits.until(lambda: not records._busy)


def test_the_first_request_has_names_and_a_later_one_the_record(store):
    cfg, records = store.cfg, ID.Records()
    whole = CA.build(cfg, "c-spec")["state"]["identity"]
    first = CA.build(cfg, "c-spec", records=records)["state"]["identity"]
    assert first == {k: whole[k] for k in first} and set(first).isdisjoint(MORE)
    _settled(records)
    assert CA.build(cfg, "c-spec", records=records)["state"]["identity"] == whole


def test_a_record_is_looked_up_again_only_when_it_is_old(store, monkeypatch):
    now, looks, real = [0.0], [], I.records_for
    monkeypatch.setattr(ID.I, "records_for", lambda *a: looks.append(1) or real(*a))
    records = ID.Records(clock=lambda: now[0])
    for at, expected in ((0, 1), (1, 1), (ID.Records.FRESH_S, 2), (ID.Records.FRESH_S + 1, 2)):
        now[0] = at
        CA.build(store.cfg, "c-spec", records=records)
        _settled(records)
        assert len(looks) == expected, at


def test_a_campaign_that_got_a_spec_is_a_new_question(store):
    records = ID.Records()
    CA.build(store.cfg, "c-idea", records=records)
    _settled(records)
    path = Path(store.cfg["data_dir"]) / "agentic" / "campaigns" / "c-idea" / "state.json"
    state = json.loads(path.read_text())
    path.write_text(json.dumps({**state, "spec_id": "SPEC-2001", "idea": {"id": "IDEA-001"}}))
    got = CA.build(store.cfg, "c-idea", records=records)["state"]["identity"]
    assert got["spec_id"] == "SPEC-2001" and "epic" not in got


def test_a_failed_look_leaves_the_names(store, monkeypatch, caplog):
    def broken(*_a):
        raise OSError("no")
    monkeypatch.setattr(ID.I, "records_for", broken)
    records = ID.Records()
    for _ in range(2):
        got = CA.build(store.cfg, "c-spec", records=records)["state"]["identity"]
        _settled(records)
        assert got["idea_id"] == "IDEA-001" and set(got).isdisjoint(MORE)
