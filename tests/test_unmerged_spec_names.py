"""SPEC-0753: an idea whose only spec is unmerged is named by it, on display only."""
import copy
import json
import os
import subprocess

import pytest
from click.testing import CliRunner
from identity_fixtures import Store

from nightwright import ideas_board as B
from nightwright import identity as ID
from nightwright import spec_numbers as SN
from nightwright import worknames as WN
from nightwright.agentic import escalations as ESC
from nightwright.agentic import roadmap_view as RV
from nightwright.agentic.dashboard import ideas_build
from nightwright.agentic.dashboard import identity_doc
from nightwright.cli import cli

pytestmark = pytest.mark.fast

IDEA = "IDEA-1732"
BOTH = f"{IDEA} / SPEC-0713"
NONE_YET = f"{IDEA} / no spec yet"
CID = f"{IDEA}-20261220-aaaa"


def _git(store, *args, at=None):
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.invalid",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.invalid"}
    if at:
        env["GIT_COMMITTER_DATE"] = env["GIT_AUTHOR_DATE"] = f"{at}T10:00:00+0000"
    return subprocess.run(["git", "-C", str(store.repo), *args], check=True, env=env,
                          capture_output=True, text=True).stdout


def _commit(store, message="c", at=None):
    _git(store, "add", "-A")
    _git(store, "commit", "-q", "--allow-empty", "-m", message, at=at)


def _branch(store, name, *specs, at=None, base="main"):
    """Commit `specs` (`(sid, front matter)`) on a new branch `name` of `base`."""
    _git(store, "checkout", "-q", "-b", name, base)
    for sid, fm in specs:
        store.spec(sid, **fm)
    _commit(store, name, at=at)
    _git(store, "checkout", "-q", "main")


@pytest.fixture
def store(tmp_path, monkeypatch):
    ID._LINKS_MEMO.clear()          # pytest reuses a passed test's `tmp_path`, the memo's key
    ID._UNMERGED_MEMO.clear()
    s = Store(tmp_path)
    (s.org / "ideas.org").write_text("#+TODO: IDEA INCUBATE SPECCED | PROMOTED DROPPED\n")
    monkeypatch.setattr(WN, "_data_dir", lambda: s.cfg["data_dir"])
    monkeypatch.setenv("COLUMNS", "200")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.delenv("NW_PERSONA_RUN", raising=False)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: s.cfg)
    s.spec("SPEC-0001")
    _git(s, "init", "-q", "-b", "main")
    _commit(s, "base")
    s.idea(IDEA, project="Meta-Tools")
    return s


def _unmerged(store, **fm):
    _branch(store, "worktree-agent-x", ("SPEC-0713", {"source_idea": IDEA, **fm}))


def _name(store, **kw):
    return WN.plain_name(WN.message_names(store.cfg, **(kw or {"idea_id": IDEA})))


def _run(*args):
    res = CliRunner().invoke(cli, list(args))
    assert res.exit_code == 0, res.output + repr(res.exception)
    return res.output


def _esc(store, **kw):
    rec = {"schema": ESC.SCHEMA, "id": "ESC-0093", "status": "open", "campaign": None,
           "spec_id": None, "project": "Meta-Tools", "idea_id": IDEA, "question": "which way?",
           "options": [{"n": 1, "label": "left"}], "recommendation": 1, "facts": [],
           "by": "conductor", "created": "2026-12-20T10:00:00+00:00", **kw}
    path = ESC.escalations_dir(store.cfg)
    path.mkdir(parents=True, exist_ok=True)
    (path / f"{rec['id']}.json").write_text(json.dumps(rec))
    return rec


def _dashboard(store, rec):
    doc = identity_doc.annotate(store.cfg, {"inbox": {"escalations": [dict(rec)]}})
    return doc["inbox"]["escalations"][0]["identity"]


def _builds(monkeypatch) -> list:
    built, real = [], ID._build_links
    monkeypatch.setattr(ID, "_build_links", lambda cfg: built.append(1) or real(cfg))
    return built


def test_a_question_about_an_idea_with_a_branch_spec_names_it(store):
    _unmerged(store)
    rec = _esc(store)
    assert BOTH in _run("escalations", "show", "ESC-0093")
    assert BOTH in ESC.subject(store.cfg, rec)                  # the message text
    assert BOTH in _run("escalations", "list")
    identity = _dashboard(store, rec)
    assert (identity["idea_id"], identity["spec_id"]) == (IDEA, "SPEC-0713")
    # the resolver's part stays the idea's: it does not know the spec
    assert (identity["epic"], identity["waits"]) == tuple(
        ID.Index(store.cfg).of_idea(IDEA)[0][k] for k in ("epic", "waits"))


def test_a_questions_own_spec_id_wins(store):
    _unmerged(store)
    SN.allocate(store.cfg, by="t", note=IDEA)
    rec = _esc(store, spec_id="SPEC-0001")
    out = _run("escalations", "show", "ESC-0093")
    assert f"{IDEA} / SPEC-0001" in out and "SPEC-0713" not in out
    assert _dashboard(store, rec)["spec_id"] == "SPEC-0001"


@pytest.mark.parametrize("args", [("--for", f"the fix for {IDEA}"),
                                  ("--from-idea", IDEA, "--no-epic")])
def test_a_live_reservation_names_the_idea(store, args):
    number = _run("spec", "reserve", *args).split()[-1]
    assert number.startswith("SPEC-")
    assert _name(store) == f"Meta-Tools {IDEA} / {number}"
    if "--from-idea" in args:
        records = SN.peek_reservations(store.cfg, store.specs)
        assert records[0]["idea"] == IDEA and records[0]["note"] is None


def test_campaign_rows_and_wait_entries_show_the_number(store):
    store.campaign(CID, kind="idea", project="Meta-Tools", idea={"id": IDEA}, state="PARKED",
                   park={"owner": "human", "reason": "cost_cap"})
    assert "no spec yet" in _run("queue", "list")
    _unmerged(store)
    assert "SPEC-0713" in _run("queue", "list")
    assert _name(store, campaign=CID) == f"Meta-Tools {BOTH}"
    assert WN.Namer(store.cfg).ref(IDEA)["spec_id"] == "SPEC-0713"


@pytest.mark.parametrize("props", [{"spec": "SPEC-0001"}, {}])
def test_an_idea_with_a_merged_spec_or_a_spec_property_is_named_as_before(store, props):
    other = "IDEA-1800"
    store.idea(other, project="Meta-Tools", **props)
    if not props:
        store.spec("SPEC-0002", source_idea=other)
        _commit(store)
    before = _name(store, idea_id=other)
    _branch(store, "b", ("SPEC-0713", {"source_idea": other}))
    SN.allocate(store.cfg, by="t", note=other)
    assert _name(store, idea_id=other) == before
    assert before.endswith("SPEC-0001" if props else "SPEC-0002")


def test_an_id_the_checkout_holds_names_nothing(store):
    _unmerged(store)
    store.spec("SPEC-0713")                                     # the checkout wins
    SN.allocate(store.cfg, by="t", note=IDEA)                   # a number the checkout holds
    store.spec("SPEC-0714")
    assert _name(store) == f"Meta-Tools {NONE_YET}"


def test_the_branch_of_an_abandoned_campaign_names_nothing(store):
    store.campaign(CID, state="ABANDONED", idea={"id": IDEA})
    _branch(store, f"nw/{CID}", ("SPEC-0713", {"source_idea": IDEA}))
    assert _name(store) == f"Meta-Tools {NONE_YET}"


@pytest.mark.parametrize("note", [f"{IDEA} and IDEA-1800", CID, None])
def test_a_reservation_that_names_no_single_idea_names_nothing(store, note):
    SN.allocate(store.cfg, by="t", note=note)
    assert _name(store) == f"Meta-Tools {NONE_YET}"


def test_a_campaigns_reservation_names_nothing(store):
    SN.allocate(store.cfg, by="queue", note=IDEA, campaign=CID)
    assert _name(store) == f"Meta-Tools {NONE_YET}"


def test_a_reused_id_takes_no_older_headings_spec(store):
    store.idea("IDEA-1800", project="Meta-Tools", created="2026-11-01", title="old")
    store.idea("IDEA-1800", project="Meta-Tools", created="2026-12-10", title="new")
    _branch(store, "b", ("SPEC-0700", {"source_idea": "IDEA-1800", "created": "2026-11-05"}))
    assert _name(store, idea_id="IDEA-1800").endswith("IDEA-1800 / no spec yet")
    links = ID.link_map(store.cfg)
    old = ID.names_of_idea(links, "IDEA-1800", "[2026-11-01 Tue 10:00]")
    assert [n["spec_id"] for n in old] == ["SPEC-0700"]
    _branch(store, "c", ("SPEC-0713", {"source_idea": "IDEA-1800"}))     # the new heading's
    assert _name(store, idea_id="IDEA-1800").endswith("IDEA-1800 / SPEC-0713")
    old = ID.names_of_idea(ID.link_map(store.cfg), "IDEA-1800", "[2026-11-01 Tue 10:00]")
    assert [n["spec_id"] for n in old] == ["SPEC-0700"]         # each goes to one heading


@pytest.mark.parametrize("source", ["branch", "reservation"])
def test_a_cached_map_without_a_number_sees_a_new_one(store, monkeypatch, source):
    assert _name(store) == f"Meta-Tools {NONE_YET}"
    built = _builds(monkeypatch)
    if source == "branch":
        _unmerged(store)
        expected = BOTH
    else:
        expected = f"{IDEA} / {SN.allocate(store.cfg, by='t', note=IDEA)['id']}"
    assert _name(store) == f"Meta-Tools {expected}"
    ID._LINKS_MEMO.clear()                                      # another process
    ID._UNMERGED_MEMO.clear()
    assert _name(store) == f"Meta-Tools {expected}"
    assert not built


def test_no_full_rebuild_for_a_spec_less_idea(store, monkeypatch):
    ID.link_map(store.cfg)
    built = _builds(monkeypatch)
    store.idea("IDEA-1900")                                     # an org file changed
    store.spec("SPEC-0002")                                     # and a spec file
    assert _name(store) == f"Meta-Tools {NONE_YET}"
    ID._LINKS_MEMO.clear()
    assert _name(store) == f"Meta-Tools {NONE_YET}"
    assert not built


def test_a_commit_that_touches_no_spec_file_rebuilds_nothing(store, monkeypatch):
    ID.link_map(store.cfg)
    built = _builds(monkeypatch)
    _git(store, "checkout", "-q", "-b", "code")
    (store.repo / "code.py").write_text("x = 1\n")
    _commit(store)
    _git(store, "checkout", "-q", "main")
    assert ID.link_map(store.cfg)["unmerged"] == {}
    assert _name(store) == f"Meta-Tools {NONE_YET}"
    assert not built


def test_a_known_spec_or_numbered_idea_runs_no_git(store, monkeypatch):
    store.spec("SPEC-0002", source_idea="IDEA-1800")
    store.idea("IDEA-1800", project="Meta-Tools")
    ID.link_map(store.cfg)
    monkeypatch.setattr(ID, "_unmerged", lambda cfg: pytest.fail("overlay read"))
    ID.link_map(store.cfg, known="IDEA-1800")
    ID.link_map(store.cfg, known=("Meta-Tools", "SPEC-0001"))


def test_duplicate_branches_and_source_precedence(store):
    other = "IDEA-1800"
    store.idea(other, project="Meta-Tools")
    # the newer commit has the later ref name, so the name tie-break alone would pick wrongly
    _branch(store, "a-older", ("SPEC-0713", {"source_idea": other}), at="2026-12-21")
    _branch(store, "z-newer", ("SPEC-0713", {"source_idea": IDEA}), at="2026-12-22")
    SN.allocate(store.cfg, by="t", note=IDEA)                   # SPEC-0714, higher
    found = ID.names_of_idea(ID.link_map(store.cfg), IDEA)
    assert [n["spec_id"] for n in found] == ["SPEC-0713"]
    assert _name(store, idea_id=other).endswith("no spec yet")


def test_equal_commit_times_go_to_the_first_ref_name(store):
    other = "IDEA-1800"
    store.idea(other, project="Meta-Tools")
    _branch(store, "b-second", ("SPEC-0713", {"source_idea": other}), at="2026-12-21")
    _branch(store, "a-first", ("SPEC-0713", {"source_idea": IDEA}), at="2026-12-21")
    assert _name(store) == f"Meta-Tools {BOTH}"
    assert _name(store, idea_id=other).endswith("no spec yet")


@pytest.mark.parametrize("created,number", [("", "no spec yet"), ("2026-12-01", "SPEC-0713")])
def test_a_spec_needs_a_created_date_on_or_after_the_ideas(store, created, number):
    _unmerged(store, created=created)                           # the idea's day is 2026-12-01
    assert _name(store) == f"Meta-Tools {IDEA} / {number}"


def test_a_released_reservation_names_nothing(store):
    number = SN.allocate(store.cfg, by="t", note=IDEA)["id"]
    assert _name(store) == f"Meta-Tools {IDEA} / {number}"
    SN.release(store.cfg, number)
    assert _name(store) == f"Meta-Tools {NONE_YET}"


def test_a_corrupt_store_keeps_the_branch_spec(store, tmp_path):
    _unmerged(store)
    (tmp_path / "data" / "spec-reservations.json").write_text("{broken")
    assert _name(store) == f"Meta-Tools {BOTH}"


def test_a_branch_of_a_branch_lists_the_spec_once_highest_first(store):
    _unmerged(store)
    _branch(store, "from-it", ("SPEC-0720", {"source_idea": IDEA}), base="worktree-agent-x")
    found = ID.names_of_idea(ID.link_map(store.cfg), IDEA)
    assert [n["spec_id"] for n in found] == ["SPEC-0720", "SPEC-0713"]


def test_a_project_directory_is_read_and_ids_are_per_project(store):
    board = Store.__new__(Store)
    board.repo = store.board
    _git(board, "init", "-q", "-b", "main")
    _commit(board)
    _git(board, "checkout", "-q", "-b", "b")
    specs = store.board / "docs" / "specs"
    store.spec("BOAR-0007", where=specs, source_idea=IDEA)
    store.spec("SPEC-0001", where=specs, source_idea=IDEA)      # internal SPEC-0001 is another
    (specs / "BOAR-0008-s.contract.md").write_text(f"---\nsource_idea: {IDEA}\n---\n")
    (specs / "BOAR-0009-s.md").write_text("no front matter\n")
    _commit(board)
    _git(board, "checkout", "-q", "main")
    found = ID.names_of_idea(ID.link_map(store.cfg), IDEA)
    assert [(n["project"], n["spec_id"]) for n in found] == \
        [("boardwright", "BOAR-0007"), ("boardwright", "SPEC-0001")]


def test_the_resolver_and_links_check_ignore_the_branch(store):
    store.idea("IDEA-1800", project="Meta-Tools", after=IDEA)

    def resolved():
        index = ID.Index(store.cfg)
        return index.of_idea(IDEA), index.of_idea("IDEA-1800"), index.check()

    before = resolved()
    _unmerged(store)
    assert _name(store) == f"Meta-Tools {BOTH}"
    assert resolved() == before


def test_outside_git_and_a_corrupt_store_change_nothing(store, tmp_path):
    (tmp_path / "data" / "spec-reservations.json").write_text("{broken")
    links = ID.link_map(store.cfg)
    assert links["unmerged"] == {} and not links["unreadable"]
    assert _name(store) == f"Meta-Tools {NONE_YET}"
    subprocess.run(["rm", "-rf", str(store.repo / ".git")], check=True)
    ID._UNMERGED_MEMO.clear()
    assert _name(store) == f"Meta-Tools {NONE_YET}"
    assert ID.link_map(store.cfg)["unmerged"] == {}


def test_a_persona_run_writes_no_overlay_cache(store, tmp_path, monkeypatch):
    monkeypatch.setenv("NW_PERSONA_RUN", "1")
    _unmerged(store)
    assert _name(store) == f"Meta-Tools {BOTH}"
    assert not (tmp_path / "data" / "cache" / "identity-unmerged.json").exists()


# ---- the ideas board, the Ideas page documents and the roadmap (SPEC-0754) ----------------------

EPIC = "SPEC-0002"


def _epic_store(store):
    """`IDEA` in an unfinished epic (a roadmap block); IDEA-1800 in none (an `ideas` entry)."""
    store.idea("IDEA-1800", project="Meta-Tools", state="SPECCED")
    store.epic(EPIC, "a part", status="accepted")
    store.idea("IDEA-1801", project="Meta-Tools", epic=EPIC)
    _commit(store, "epic")


def _item(store, iid):
    return B.load_board(store.cfg).by_id[iid]


def _checkout(store):
    """Make the repo pass as a nightwright checkout: an idea's facts and `action` need one."""
    (store.repo / "src" / "nightwright").mkdir(parents=True, exist_ok=True)
    (store.repo / "pyproject.toml").touch()
    (store.repo / ".nw").mkdir(exist_ok=True)
    (store.repo / ".nw" / "project.yaml").write_text(
        "schema: nw.project.v1\nproject: Meta-Tools\n")


def _page_doc(store):
    _checkout(store)
    return ideas_build.build(store.cfg)


def _page(store, iid):
    """The `spec` of the Ideas page's list and detail documents."""
    doc = _page_doc(store)
    row = next(r for r in doc["list"]["ideas"] if r["id"] == iid)
    assert doc["details"][iid]["spec"] == row["spec"]
    return row["spec"]


def _block(doc, iid):
    return next(i for i in doc["map"]["items"] if i["id"] == iid)


def _listed(doc, iid):
    return next(i for i in doc["ideas"] if i["id"] == iid)


def _branch_specs(store, *specs):
    _branch(store, "worktree-agent-x", *((sid, {"source_idea": iid}) for sid, iid in specs))


def test_the_board_and_the_ideas_page_name_a_branch_spec(store):
    from nightwright.tui.app import _spec_lines

    assert _item(store, IDEA).spec_text == _page(store, IDEA) == "no spec yet"
    _unmerged(store)
    item = _item(store, IDEA)
    assert item.spec_text == "SPEC-0713 unmerged" and item.link is None
    assert "SPEC-0713 unmerged" in _spec_lines(item)[0]
    assert _page(store, IDEA) == "SPEC-0713 unmerged"


def test_a_reservation_names_the_idea_until_it_is_released(store):
    number = SN.allocate(store.cfg, by="t", note=IDEA)["id"]
    assert _item(store, IDEA).spec_text == _page(store, IDEA) == f"{number} unmerged"
    SN.release(store.cfg, number)
    assert _item(store, IDEA).spec_text == _page(store, IDEA) == "no spec yet"


def test_a_claiming_state_shows_the_number_instead_of_no_spec_link(store):
    store.idea("IDEA-1800", project="Meta-Tools", state="SPECCED")
    assert _item(store, "IDEA-1800").spec_text == _page(store, "IDEA-1800") == "no spec link"
    _branch_specs(store, ("SPEC-0713", "IDEA-1800"))
    assert _item(store, "IDEA-1800").spec_text == "SPEC-0713 unmerged"
    assert _page(store, "IDEA-1800") == "SPEC-0713 unmerged"


def test_two_unmerged_specs_name_the_higher(store):
    _branch_specs(store, ("SPEC-0713", IDEA), ("SPEC-0720", IDEA))
    assert _item(store, IDEA).spec_text == "SPEC-0720 +1 unmerged"
    doc = RV.build(store.cfg)
    assert _listed(doc, IDEA)["identity"]["spec_id"] == "SPEC-0720"


def test_the_roadmap_names_a_block_an_entry_and_a_row(store):
    _epic_store(store)
    store.campaign(CID, state="PARKED", project="Meta-Tools", idea={"id": IDEA},
                   park={"owner": "human", "reason": "cost_cap"})
    _branch_specs(store, ("SPEC-0713", IDEA), ("SPEC-0714", "IDEA-1800"),
                  ("SPEC-0715", "IDEA-1801"))
    doc = RV.build(store.cfg)
    for iid, number in ((IDEA, "SPEC-0713"), ("IDEA-1801", "SPEC-0715")):
        block = _block(doc, iid)
        assert block["spec_id"] == block["identity"]["spec_id"] == number
    assert _listed(doc, "IDEA-1800")["identity"]["spec_id"] == "SPEC-0714"
    rows = [r for group in doc["sections"] for r in group["rows"]]
    row = next(r for r in rows if r["campaign"] == CID)
    assert row["identity"]["spec_id"] == "SPEC-0713"


def test_the_unmerged_spec_changes_names_only(store):
    _checkout(store)
    _epic_store(store)
    store.campaign(CID, state="PARKED", project="Meta-Tools", idea={"id": IDEA},
                   park={"owner": "human", "reason": "cost_cap"})

    def board():
        b = B.load_board(store.cfg)
        return ([(i.id, i.bucket, i.rollup, i.link) for i in b.items],
                [(e.key, e.open, e.in_flight, e.built, e.dropped) for e in b.rail])

    def roadmap():
        doc = copy.deepcopy(RV.build(store.cfg))
        keep = {k: doc[k] for k in ("sections", "map", "ideas", "projects", "summary")}
        rows = [r for group in keep["sections"] for r in group["rows"]]
        for entry in [*keep["map"]["items"], *keep["ideas"], *rows]:
            entry.pop("spec_id", None)
            entry.get("identity", {}).pop("spec_id", None)
        return keep

    before = board(), roadmap()
    assert _block(RV.build(store.cfg), "IDEA-1801")["action"]          # offered either way
    _branch_specs(store, ("SPEC-0713", IDEA), ("SPEC-0714", "IDEA-1800"),
                  ("SPEC-0715", "IDEA-1801"))
    assert _item(store, IDEA).unmerged
    assert (board(), roadmap()) == before


@pytest.mark.parametrize("props,label", [({"spec": "SPEC-0001"}, "SPEC-0001 accepted"),
                                         ({}, "no spec yet")])
def test_a_spec_property_or_an_indexed_spec_shows_as_before(store, props, label):
    other = "IDEA-1800"
    store.idea(other, project="Meta-Tools", **props)
    if not props:
        store.spec("SPEC-0002", source_idea=other)
        _commit(store)
    _branch_specs(store, ("SPEC-0713", other))
    item = _item(store, other)
    assert (item.spec_text, item.unmerged) == (label, ())
    assert "SPEC-0713" not in json.dumps(RV.build(store.cfg))
    assert "SPEC-0713" not in json.dumps(_page_doc(store))


def test_a_reused_id_shows_no_older_headings_spec(store):
    store.idea("IDEA-1800", project="Meta-Tools", created="2026-11-01", title="old")
    store.idea("IDEA-1800", project="Meta-Tools", created="2026-12-10", title="new")
    _branch(store, "b", ("SPEC-0700", {"source_idea": "IDEA-1800", "created": "2026-11-05"}))
    doc = RV.build(store.cfg)
    assert _listed(doc, "IDEA-1800")["identity"]["spec_id"] == "none"
    item = _item(store, "IDEA-1800")
    assert item.row.heading == "new" and item.spec_text == "no spec yet"


def test_outside_git_the_board_and_roadmap_build_as_before(store):
    subprocess.run(["rm", "-rf", str(store.repo / ".git")], check=True)
    assert _item(store, IDEA).spec_text == _page(store, IDEA) == "no spec yet"
    assert _listed(RV.build(store.cfg), IDEA)["identity"]["spec_id"] == "none"
