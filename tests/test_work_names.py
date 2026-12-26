"""SPEC-0682: the shared work name, the link map, project colors and the terminal surfaces."""
import io
import json
import os

import pytest
from click.testing import CliRunner
from identity_fixtures import Store
from rich.console import Console

from nightwright import identity as ID
from nightwright import render as R
from nightwright import worknames as WN
from nightwright.cli import cli

pytestmark = pytest.mark.fast

NR = "not recorded"
CID = "IDEA-1630-20261220-aaaa"
OTHER = "IDEA-1132-20261220-bbbb"
ORPHAN = "SPEC-0492-20261220-cccc"


@pytest.fixture
def store(tmp_path, monkeypatch):
    s = Store(tmp_path)
    (s.org / "ideas.org").write_text("#+TODO: IDEA INCUBATE SPECCED | PROMOTED DROPPED\n")
    monkeypatch.setattr(WN, "_data_dir", lambda: s.cfg["data_dir"])
    monkeypatch.setenv("COLUMNS", "80")
    monkeypatch.delenv("NO_COLOR", raising=False)
    monkeypatch.setattr("nightwright.cli.load_config", lambda: s.cfg)
    return s


def _names(idea, spec, kind="work"):
    return {"project": "Meta-Tools", "kind": kind, "idea_id": idea, "spec_id": spec}


@pytest.mark.parametrize("idea,spec,line", [
    ("IDEA-1630", "SPEC-0655", "IDEA-1630 / SPEC-0655"),
    ("IDEA-1132", "none", "IDEA-1132 / no spec yet"),
    ("IDEA-1132", NR, "IDEA-1132 / no spec yet"),
    ("none", "SPEC-0492", "no idea / SPEC-0492"),
    (NR, "SPEC-0492", "no idea / SPEC-0492"),
    (NR, None, "no idea / no spec yet"),
])
def test_work_name_rows(idea, spec, line):
    assert WN.work_name(_names(idea, spec)) == line
    assert WN.work_name(_names(idea, spec), stacked=True) == line.replace(" / ", "\n")


@pytest.mark.parametrize("kind", ["merge", "repair"])
def test_merge_and_repair_keep_their_names(kind):
    assert WN.work_name(_names("none", "none", kind), fallback="merge:x") == "merge:x"


def _links_fixture(store):
    store.spec("SPEC-0001", source_idea="IDEA-001")
    store.spec("SPEC-0002", source_idea="IDEA-002")
    store.spec("SPEC-0003", source_idea="IDEA-002")
    store.spec("SPEC-0004")                                     # no idea: `missing`
    store.spec("SPEC-0005", source_idea="IDEA-005", created="2026-11-01")     # reused id
    store.spec("SPEC-0006", source_idea="IDEA-999")             # unresolved
    for iid in ("IDEA-001", "IDEA-002", "IDEA-004", "IDEA-005"):
        store.idea(iid, project="Meta-Tools")
    store.idea("IDEA-007", spec="SPEC-0900", project="Meta-Tools")


def _state(spec_id=None, idea=None, **kw):
    return {"project": "Meta-Tools", "spec_id": spec_id,
            "idea": {"id": idea} if idea else None, **kw}


def test_names_match_the_resolver_except_the_two_display_rules(store):
    _links_fixture(store)
    links, index = ID.link_map(store.cfg), ID.Index(store.cfg)

    def both(state):
        rec = index.of_campaign(state)
        got = ID.names_of_campaign(links, state)
        want = {k: rec[k] for k in got}
        return got, want

    for state in (_state("SPEC-0001"), _state("SPEC-0002", "IDEA-002"),
                  _state("SPEC-0005", "IDEA-005"), _state("SPEC-0006", "IDEA-001"),
                  _state(None, "IDEA-004"), _state(None, "IDEA-404"), _state(),
                  _state(None, kind="merge")):
        got, want = both(state)
        assert got == want, state
    got, want = both(_state("SPEC-0800", "IDEA-001"))           # recorded spec with no file
    assert (want["spec_id"], got["spec_id"]) == (NR, "SPEC-0800")
    got, want = both(_state(None, "IDEA-007"))                  # the idea's :SPEC:, no file
    assert (want["spec_id"], got["spec_id"]) == (NR, "SPEC-0900")
    got, want = both(_state("SPEC-0004", "IDEA-004"))           # state idea on `missing`
    assert (want["idea_id"], got["idea_id"]) == (NR, "IDEA-004")
    got, _ = both(_state("SPEC-0004", "IDEA-404"))              # no such idea: date rule fails
    assert got["idea_id"] == NR


def test_names_of_spec_and_idea(store):
    _links_fixture(store)
    links = ID.link_map(store.cfg)
    assert ID.names_of_spec(links, "Meta-Tools", "SPEC-0001")["idea_id"] == "IDEA-001"
    assert ID.names_of_spec(links, "Meta-Tools", "SPEC-0005")["idea_id"] == NR
    assert ID.names_of_spec(links, "Meta-Tools", "SPEC-0800")["spec_id"] == "SPEC-0800"
    assert [n["spec_id"] for n in ID.names_of_idea(links, "IDEA-002")] == ["SPEC-0002", "SPEC-0003"]
    assert ID.names_of_idea(links, "IDEA-004")[0]["spec_id"] == "none"
    assert ID.names_of_idea(links, "IDEA-007")[0]["spec_id"] == "SPEC-0900"
    assert ID.names_of_idea(links, "IDEA-404") == []


def test_link_map_is_cached_until_a_source_changes(store, monkeypatch):
    _links_fixture(store)
    first = ID.link_map(store.cfg)
    cache = os.path.join(store.cfg["data_dir"], "cache", "identity-links.json")
    assert os.path.exists(cache)
    built = []
    real = ID._build_links
    monkeypatch.setattr(ID, "_build_links", lambda cfg: built.append(1) or real(cfg))
    ID._LINKS_MEMO.clear()                                      # a new process
    assert ID.link_map(store.cfg) == first and built == []
    store.spec("SPEC-0007", source_idea="IDEA-004")
    assert "Meta-Tools\tSPEC-0007" in ID.link_map(store.cfg)["specs"] and built == [1]
    store.idea("IDEA-008")
    assert "IDEA-008" in ID.link_map(store.cfg)["ideas"] and built == [1, 1]
    with open(cache, "w") as fh:
        fh.write("{broken")
    ID._LINKS_MEMO.clear()
    assert ID.link_map(store.cfg)["ideas"] and built == [1, 1, 1]
    assert json.load(open(cache))["signature"]


def test_unreadable_spec_and_failed_read_never_raise(store, monkeypatch):
    (store.specs / "0009-bad.md").write_bytes(b"\xff\xfe\x00")
    assert ID.link_map(store.cfg)["unreadable"]
    ID._LINKS_MEMO.clear()
    monkeypatch.setattr(ID, "_links_signature", lambda cfg: 1 / 0)
    links = ID.link_map(store.cfg)
    assert ID.names_of_campaign(links, _state("SPEC-0009", "IDEA-001"))["idea_id"] == NR


def test_project_slots(store, monkeypatch):
    cfg = store.cfg
    assert [WN.project_slot(cfg, p) for p in
            ("Meta-Tools", "boardwright", "comfort-assistant", "RatosBar")] == [1, 2, 3, 4]
    assert [WN.project_slot(cfg, f"p{i}") for i in range(4)] == [5, 6, 7, 8]
    assert WN.project_slot(cfg, "ninth") == 1                   # all taken: the least used
    assert WN.project_slot(cfg, "Meta-Tools") == 1
    path = os.path.join(cfg["data_dir"], "project-colors.json")
    doc = json.load(open(path))
    assert doc["schema"] == "nw.projectcolors.v1"
    doc["slots"]["Meta-Tools"] = 8
    with open(path, "w") as fh:
        json.dump(doc, fh)
    assert R.project_text("Meta-Tools").style == f"black on {WN.SLOT_COLORS[7]}"
    assert not hasattr(R, "project_style")
    assert R.project_text(None).plain == "no project"
    monkeypatch.setenv("NO_COLOR", "1")
    assert not WN.project_tag("Meta-Tools", cfg=cfg).style


# ---- surfaces at 80 columns ---------------------------------------------------------------------

def _queue(store):
    store.spec("SPEC-0655", source_idea="IDEA-1630", title="A long title " * 8)
    store.idea("IDEA-1630", project="comfort-assistant", spec="SPEC-0655", state="SPECCED")
    store.idea("IDEA-1132", project="comfort-assistant", state="INCUBATE")
    store.spec("SPEC-0492", title="orphan")
    store.campaign(CID, spec_id="SPEC-0655", project="Meta-Tools", title="t")
    store.campaign(OTHER, kind="idea", project="comfort-assistant",
                   idea={"id": "IDEA-1132"}, state="PARKED", park={"owner": "human",
                                                                  "reason": "cost_cap"})
    store.campaign(ORPHAN, spec_id="SPEC-0492", project="Meta-Tools")


def _run(*args):
    res = CliRunner().invoke(cli, list(args))
    assert res.exit_code == 0, res.output + repr(res.exception)
    return res.output


def _has(out, *parts):
    for part in parts:
        assert part in out, f"{part!r} missing from:\n{out}"


@pytest.mark.parametrize("args", [("queue", "list"), ("queue", "status"), ("campaign", "list")])
def test_lists_name_project_and_both_parts(store, args):
    _queue(store)
    out = _run(*args)
    _has(out, "Meta-Tools", "comfort-assistant", "IDEA-1630", "SPEC-0655", "IDEA-1132",
         "no spec yet", "no idea", "SPEC-0492", CID, OTHER, ORPHAN)


def test_backlog_groups_by_project_and_keeps_positions(store):
    _queue(store)
    out = _run("queue", "backlog")
    _has(out, "Meta-Tools", "IDEA-1630", "SPEC-0655", "no idea", "SPEC-0492")
    assert out.index("Meta-Tools") < out.index(CID) < out.index(ORPHAN)


def test_groups_follow_their_first_row():
    pairs = [({"project": p}, {"campaign": str(i)}) for i, p in enumerate(["b", "a", "b"])]
    rows = WN.grouped(pairs)
    assert [r["campaign"].plain if r.get("_heading") else r["campaign"] for r in rows] == \
        ["b", "0", "2", "a", "1"]


@pytest.mark.parametrize("args", [
    ("campaign", "show", CID), ("queue", "graph"), ("queue", "forecast"),
    ("queue", "watch", "--once"), ("queue", "watch", "--once", "--height", "14"),
])
def test_other_campaign_surfaces(store, args):
    _queue(store)
    out = _run(*args)
    _has(out, "Meta-Tools", "IDEA-1630", "SPEC-0655")


def test_unqueued(store):
    store.spec("SPEC-0655", source_idea="IDEA-1630")
    store.idea("IDEA-1630", project="Meta-Tools", spec="SPEC-0655", state="SPECCED")
    store.idea("IDEA-1132", project="comfort-assistant", state="INCUBATE")
    _has(_run("queue", "unqueued"), "Meta-Tools", "IDEA-1630", "SPEC-0655",
         "comfort-assistant", "IDEA-1132", "no spec yet")


@pytest.mark.parametrize("args", [("ideas",), ("next",), ("ideas", "--tree")])
def test_idea_surfaces(store, args):
    store.spec("SPEC-0655", source_idea="IDEA-1630")
    store.spec("SPEC-0656", source_idea="IDEA-1630")
    store.spec("SPEC-0492")
    store.idea("IDEA-1630", project="comfort-assistant", spec="SPEC-0655", state="SPECCED")
    store.idea("IDEA-1132", project="Meta-Tools")
    _has(_run(*args), "comfort-assistant", "Meta-Tools", "IDEA-1630", "SPEC-0655", "SPEC-0656",
         "IDEA-1132", "no spec yet")


def test_idea_search_names_both(store):
    store.spec("SPEC-0655", source_idea="IDEA-1630")
    store.idea("IDEA-1630", project="comfort-assistant", spec="SPEC-0655", state="SPECCED")
    _has(_run("idea", "search", "IDEA-1630"), "comfort-assistant", "IDEA-1630", "SPEC-0655")


def test_section_tables_keep_identity_whole():
    from nightwright.agentic import cli_queue as CQ
    row = {"campaign": CID, "project": "comfort-assistant", "state": "PARKED", "loops": "0/3",
           "spec_id": "SPEC-0655", "idea_id": "IDEA-1630", "spec_title": "long title " * 10,
           "park": {"reason": "cost_cap", "detail": "over " * 30, "resume_to": "IMPLEMENTING"},
           "park_age_s": 60, "cost_usd": 1.0, "priority": 2, "position": 1, "ready": True,
           "waiting_s": 60, "resume_to": "IMPLEMENTING", "size": "M", "tone": "high-end",
           "age_s": 60, "finished_age_s": 60, "duration_s": 60}
    merged = {**row, "state": "MERGED"}
    for table in (CQ._needs_you_table([row], width=80), CQ._conductor_table([row], width=80),
                  CQ._dash_waiting([row], width=80), CQ._dash_backlog([row], width=80),
                  CQ._dash_delivered([merged], 24, 80),
                  CQ._dash_spec_reviews([{"spec_id": "SPEC-0655", "status": "running"}],
                                        width=80)):
        buf = io.StringIO()
        Console(file=buf, width=80).print(table)
        out = buf.getvalue()
        _has(out, "SPEC-0655")
        if "status" not in out:                         # the spec reviews rows have no project
            _has(out, "comfort-assistant", "IDEA-1630", CID)


def test_waiting_on_names_another_project_with_its_tag():
    from nightwright.agentic import cli_queue as CQ
    ref = {"project": "comfort-assistant", "kind": "work", "idea_id": "IDEA-1132",
           "spec_id": "SPEC-0492"}
    row = {"campaign": CID, "project": "Meta-Tools", "spec_id": "SPEC-0655", "idea_id": "IDEA-1630",
           "title": "long title " * 10, "spec_title": "long title " * 10, "position": 1,
           "priority": 2, "ready": False, "blocked_by": ["SPEC-0492"], "age_s": 60,
           "_refs": {"SPEC-0492": ref}}
    listed = {**row, "backlog": row}
    for table in (CQ._backlog_table([listed], 80), CQ._dash_backlog([row], width=80)):
        buf = io.StringIO()
        Console(file=buf, width=80).print(table)
        _has(buf.getvalue(), "comfort-assistant", "IDEA-1132", "SPEC-0492", "IDEA-1630",
             "SPEC-0655", CID)


@pytest.mark.parametrize("args", [
    ("queue", "list", "--json"), ("queue", "backlog", "--json"), ("queue", "graph", "--json"),
    ("campaign", "list", "--json"), ("queue", "unqueued", "--json"), ("queue", "forecast", "--json"),
    ("queue", "watch", "--json"), ("ideas", "--json"), ("next", "--json"),
])
def test_json_carries_no_names(store, args):
    _queue(store)
    out = _run(*args)
    assert "_names" not in out and "_refs" not in out
    json.loads(out)


def test_persona_run_writes_no_cache_or_colors(store, monkeypatch):
    _links_fixture(store)
    monkeypatch.setenv("NW_PERSONA_RUN", "1")
    assert ID.link_map(store.cfg)["specs"]
    assert WN.project_slot(store.cfg, "Meta-Tools") == 1
    assert WN.project_slot(store.cfg, "unlisted") == 5
    assert not os.path.exists(os.path.join(store.cfg["data_dir"], "cache"))
    assert not os.path.exists(os.path.join(store.cfg["data_dir"], "project-colors.json"))
