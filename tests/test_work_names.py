"""SPEC-0682: the shared work name, the link map, project colors and the terminal surfaces."""
import io
import json
import os
import zlib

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

    # an idea old enough for SPEC-0005, so only `mismatch` keeps it out; and one newer than
    # SPEC-0004, so only the date rule does
    store.idea("IDEA-009", created="2026-10-01", project="Meta-Tools")
    store.idea("IDEA-010", created="2026-12-25", project="Meta-Tools")
    links, index = ID.link_map(store.cfg), ID.Index(store.cfg)
    assert links["specs"]["Meta-Tools\tSPEC-0005"]["why"] == "mismatch"
    assert links["specs"]["Meta-Tools\tSPEC-0004"]["why"] == "missing"
    own = ID.names_of_campaign(links, _state("SPEC-0003", "IDEA-002"))      # not the first spec
    assert (own["idea_id"], own["spec_id"]) == ("IDEA-002", "SPEC-0003")

    for state in (_state("SPEC-0001"), _state("SPEC-0003", "IDEA-002"),
                  _state("SPEC-0005", "IDEA-009"),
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
    got, _ = both(_state("SPEC-0004", "IDEA-404"))              # no such idea
    assert got["idea_id"] == NR
    got, _ = both(_state("SPEC-0004", "IDEA-010"))              # a newer idea: a reused id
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


def test_link_map_follows_project_outbox_and_live_campaign_specs(store, monkeypatch, tmp_path):
    worktree = tmp_path / "wt"
    paths = [store.spec("BOAR-0001", where=store.board / "docs" / "specs"),
             store.spec("BOAR-0002", where=store.outbox / "boardwright"),
             store.spec("SPEC-0700", where=worktree / "docs" / "specs")]
    store.campaign("SPEC-0700-20261220-dddd", spec_id="SPEC-0700", project="Meta-Tools",
                   state="IMPLEMENTING", spec={"rel_path": "docs/specs/0700-s.md"},
                   repo={"worktree": str(worktree), "root": str(store.repo)})
    specs = ID.link_map(store.cfg)["specs"]
    assert {"boardwright\tBOAR-0001", "boardwright\tBOAR-0002", "Meta-Tools\tSPEC-0700"} <= \
        set(specs)
    built = []
    real = ID._build_links
    monkeypatch.setattr(ID, "_build_links", lambda cfg: built.append(1) or real(cfg))
    for count, path in enumerate(paths, 1):
        path.write_text(path.read_text() + "touched\n")
        ID.link_map(store.cfg)
        assert len(built) == count, path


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
            ("Meta-Tools", "second", "third", "fourth")] == [1, 2, 3, 4]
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


def test_damaged_or_unwritable_colors_file_is_left_alone(store, tmp_path, monkeypatch):
    path = tmp_path / "data" / "project-colors.json"
    damaged = b'{"slots": {"Meta-Tools": 8},}\n'            # a hand edit with a typo
    path.write_bytes(damaged)
    assert WN.project_slot(store.cfg, "boardwright") == 1 + zlib.crc32(b"boardwright") % 8
    assert WN.project_slot(store.cfg, "unlisted") == 1 + zlib.crc32(b"unlisted") % 8
    assert path.read_bytes() == damaged
    path.unlink()

    def refuse(*_args):
        raise PermissionError("read-only")

    monkeypatch.setattr(WN.os, "replace", refuse)               # the write itself fails
    assert WN.project_slot(store.cfg, "Meta-Tools") == 1
    assert WN.project_slot(store.cfg, "unlisted") == 1         # nothing was stored
    assert not path.exists()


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
                  CQ._dash_delivered([merged], 24, 80)):
        buf = io.StringIO()
        Console(file=buf, width=80).print(table)
        _has(buf.getvalue(), "comfort-assistant", "IDEA-1630", "SPEC-0655", CID)


@pytest.mark.parametrize("args", [("queue", "list"), ("campaign", "list")])
def test_merge_revert_and_fixforward_rows_keep_their_labels(store, args):
    store.campaign("MERGE-Meta-Tools-20261220-aaaa", kind="merge", project="Meta-Tools",
                   merge={"branch": "topic/x"})
    store.campaign("FIX-Meta-Tools-20261220-bbbb", kind="fixforward", project="Meta-Tools",
                   red_episode=32)
    store.campaign("REVERT-Meta-Tools-20261220-cccc", kind="revert", project="Meta-Tools",
                   red_episode=33)
    out = _run(*args)
    _has(out, "merge:topic/x", "fixforward:Meta-Tools#32", "revert:Meta-Tools#33")
    assert "no idea" not in out and "no spec yet" not in out


def test_watch_spec_review_rows_name_their_work(store):
    from nightwright.agentic import spec_review as SR
    from nightwright.agentic import store as S
    store.spec("SPEC-0655", source_idea="IDEA-1630")
    store.spec("BOAR-0001", where=store.board / "docs" / "specs", source_idea="IDEA-2000")
    store.idea("IDEA-1630", project="Meta-Tools", spec="SPEC-0655", state="SPECCED")
    store.idea("IDEA-2000", project="boardwright", spec="BOAR-0001", state="SPECCED")
    for n, sid in enumerate(("SPEC-0655", "BOAR-0001")):
        SR._journal_append(store.cfg, {"run_id": f"r{n}", "kind": "start", "spec_id": sid,
                                       "ts": S.now_iso(), "timeout_s": 3600})
    section = _run("queue", "watch", "--once").split("Spec reviews (2)")[1].split("Backlog")[0]
    _has(section, "Meta-Tools", "IDEA-1630", "SPEC-0655", "boardwright", "IDEA-2000", "BOAR-0001")


def test_graph_tags_a_dependency_from_another_project(store, monkeypatch):
    from nightwright.agentic import queue as Q
    store.spec("BOAR-0001", where=store.board / "docs" / "specs", source_idea="IDEA-2000")
    store.idea("IDEA-2000", project="boardwright", spec="BOAR-0001", state="SPECCED")
    _queue(store)

    def node(nid, project, campaign=None, waiting_on=()):
        return {"id": nid, "campaign": campaign, "project": project, "kind": "spec",
                "state": "QUEUED" if campaign else None, "spec_status": None, "title": "t",
                "stub": not campaign, "external": False, "cost_usd": None, "cap_usd": None,
                "priority": None, "park_reason": None, "waiting_on": list(waiting_on)}

    graph = {"nodes": [node("BOAR-0001", "boardwright"), node("SPEC-0492", "Meta-Tools", ORPHAN),
                       node("SPEC-0655", "Meta-Tools", CID, ["BOAR-0001", "SPEC-0492"])],
             "edges": [{"from": "BOAR-0001", "to": "SPEC-0655"}],
             "roots": ["BOAR-0001", "SPEC-0492"], "cycles": []}
    monkeypatch.setattr(Q, "graph_view", lambda cfg, **kw: graph)
    monkeypatch.setattr("nightwright.console.console._width", 200)      # one line per node
    _has(_run("queue", "graph"),
         "waiting on boardwright IDEA-2000 / BOAR-0001, no idea / SPEC-0492")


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


def _record(monkeypatch, module, name) -> list:
    """Wrap a payload builder; a copy of each return is taken before the command can touch it."""
    made, real = [], getattr(module, name)

    def wrapper(*args, **kwargs):
        result = real(*args, **kwargs)
        made.append(json.loads(json.dumps(result, default=str)))
        return result

    monkeypatch.setattr(module, name, wrapper)
    return made


@pytest.mark.parametrize("args,builder,wrap", [
    (("queue", "list"), "queue.queue_payload", lambda made: made[-1]),
    (("queue", "backlog"), "queue.backlog_view",
     lambda made: {"schema": "nw.queue.backlog.v1", "items": made[-1]}),
    (("queue", "graph"), "queue.graph_view", lambda made: made[-1]),
    (("queue", "unqueued"), "queue.unqueued_view", lambda made: made[-1]),
    (("queue", "forecast"), "forecast.report", lambda made: made[-1]),
    (("queue", "watch"), "queue.dashboard_payload", lambda made: made[-1]),
    (("campaign", "list"), "cli_campaign._summary",
     lambda made: {"schema": "nw.campaigns.v1", "campaigns": made}),
    (("ideas",), "report.idea_row", lambda made: {"schema": "nw.ideas.v1", "ideas": made}),
    (("next",), "report.idea_row", lambda made: {"schema": "nw.next.v1", "ideas": made}),
])
def test_json_is_what_the_builder_returned(store, monkeypatch, args, builder, wrap):
    import importlib
    _queue(store)
    module, name = builder.split(".")
    prefix = "nightwright." if module == "report" else "nightwright.agentic."
    made = _record(monkeypatch, importlib.import_module(prefix + module), name)
    doc = json.loads(_run(*args, "--json"))
    if args == ("queue", "backlog"):                    # SPEC-0729: added when emitted
        assert all(item.pop("identity")["kind"] for item in doc["items"])
    assert made and doc == wrap(made)


def test_idea_search_and_campaign_show_json_keys(store, monkeypatch):
    from nightwright import report
    from nightwright.agentic import store as S
    _queue(store)
    made = _record(monkeypatch, report, "idea_row")
    doc = json.loads(_run("idea", "search", "IDEA-1630", "--json"))
    assert set(doc) == {"schema", "query", "ideas"} and doc["ideas"]
    for row, built in zip(doc["ideas"], made, strict=True):
        assert set(row) == {*built, "score", "snippet"}
        assert {k: row[k] for k in built} == built
    state = json.loads(json.dumps(S.read_state(store.cfg, CID)))
    doc = json.loads(_run("campaign", "show", CID, "--json"))
    assert set(doc) == {*state, "schema", "last_events", "worktree_present", "remote_gate",
                        "cost_by_worker", "auto_decisions", "judgements", "story",       # SPEC-0710
                        "identity"}                                                      # SPEC-0729
    assert {k: doc[k] for k in state if k != "schema"} == \
        {k: v for k, v in state.items() if k != "schema"}


def test_persona_run_writes_no_cache_or_colors(store, monkeypatch):
    _links_fixture(store)
    monkeypatch.setenv("NW_PERSONA_RUN", "1")
    assert ID.link_map(store.cfg)["specs"]
    assert WN.project_slot(store.cfg, "Meta-Tools") == 1
    assert WN.project_slot(store.cfg, "unlisted") == 1          # SPEC-0875: no preset names
    assert not os.path.exists(os.path.join(store.cfg["data_dir"], "cache"))
    assert not os.path.exists(os.path.join(store.cfg["data_dir"], "project-colors.json"))


def _several_specs(store):
    for sid in ("SPEC-0655", "SPEC-0656", "SPEC-0657"):
        store.spec(sid, source_idea="IDEA-1630")
    store.idea("IDEA-1630", project="comfort-assistant", spec="SPEC-0656", state="SPECCED")


def test_tree_lists_several_specs_one_per_line(store):
    _several_specs(store)
    store.idea("IDEA-1132", project="Meta-Tools", spec="[/x]")          # never read as markup
    out = _run("ideas", "--tree")
    lines = out.splitlines()
    for sid in ("SPEC-0655", "SPEC-0656", "SPEC-0657"):
        line, = [ln for ln in lines if sid in ln]
        assert f"IDEA-1630 / {sid}" in line and line.count("SPEC-") == 1, out
    _has(out, "IDEA-1132", "[/x]")


def test_waiting_on_an_idea_names_the_resolvers_spec(store):
    _several_specs(store)
    record = ID.Index(store.cfg)._wait("IDEA-1630", None, "Meta-Tools")
    got = WN.Namer(store.cfg).ref("IDEA-1630")
    assert (got["spec_id"], got["project"]) == (record["spec_id"], "comfort-assistant")
    assert got["spec_id"] == "SPEC-0656"                                # not the first


def test_unqueued_idea_shows_every_spec(store, monkeypatch):
    from nightwright.agentic import queue as Q
    _several_specs(store)
    item = {"id": "IDEA-1630", "kind": "idea", "project": "comfort-assistant",
            "status": "SPECCED", "title": "t", "reasons": [{"code": "ready", "text": "ready"}], "next": ""}
    monkeypatch.setattr(Q, "unqueued_view", lambda cfg, **kw: {"items": [item]})
    _has(_run("queue", "unqueued"), "IDEA-1630", "SPEC-0655", "SPEC-0656", "SPEC-0657")


@pytest.mark.parametrize("args", [("ideas", "--all"), ("ideas", "--all", "--tree")])
def test_reused_id_keeps_each_headings_own_spec(store, args):
    store.spec("SPEC-0100", source_idea="IDEA-001", created="2026-06-02")
    store.spec("SPEC-0200", source_idea="IDEA-001", created="2026-12-21")
    store.idea("IDEA-001", created="2026-06-01", state="PROMOTED", project="boardwright")
    store.idea("IDEA-001", created="2026-12-20", project="Meta-Tools")
    links = ID.link_map(store.cfg)
    old, = ID.names_of_idea(links, "IDEA-001", "[2026-06-01 Tue 10:00]")
    new, = ID.names_of_idea(links, "IDEA-001", "[2026-12-20 Tue 10:00]")
    assert (old["spec_id"], new["spec_id"]) == ("SPEC-0100", "SPEC-0200")
    out = _run(*args)
    if "--tree" in args:                        # the tree keeps one node per id, the older here
        _has(out, "boardwright", "IDEA-001 / SPEC-0100")
        assert "SPEC-0200" not in out, out
    else:
        assert out.count("SPEC-0100") == 1 and out.count("SPEC-0200") == 1, out


def test_failed_campaign_listing_keeps_spec_links(store, monkeypatch):
    from nightwright.agentic import store as S
    _links_fixture(store)

    def boom(*a, **kw):
        raise OSError("no campaigns")

    monkeypatch.setattr(S, "list_campaigns", boom)
    links = ID.link_map(store.cfg)
    assert links["unreadable"]
    assert links["specs"]["Meta-Tools\tSPEC-0001"]["idea_id"] == "IDEA-001"


@pytest.mark.parametrize("persona", [False, True])
def test_hand_edited_float_slot_is_read_as_its_number(store, monkeypatch, persona):
    if persona:
        monkeypatch.setenv("NW_PERSONA_RUN", "1")
    path = os.path.join(store.cfg["data_dir"], "project-colors.json")
    os.makedirs(store.cfg["data_dir"], exist_ok=True)
    with open(path, "w") as fh:
        json.dump({"slots": {"Meta-Tools": 2.0}}, fh)
    assert WN.project_slot(store.cfg, "Meta-Tools") == 2
    assert type(WN.project_slot(store.cfg, "Meta-Tools")) is int
    assert WN.project_tag("Meta-Tools", cfg=store.cfg).style.endswith(WN.SLOT_COLORS[1])


@pytest.mark.parametrize("args", [("ideas", "--plain"), ("ideas", "--tree", "--plain"),
                                  ("next", "--plain")])
def test_plain_output_has_an_uncolored_tag(store, monkeypatch, args):
    store.idea("IDEA-1132", project="Meta-Tools")

    def colored(*a, **kw):
        raise AssertionError("a color was looked up for plain output")

    monkeypatch.setattr(WN, "project_slot", colored)
    _has(_run(*args), "Meta-Tools", "IDEA-1132")


def test_idea_row_without_an_id_keeps_its_clock_mark(store):
    from types import SimpleNamespace

    from nightwright import report as RP
    prow = {"id": "", "clock_open": True}
    RP._idea_name_cells(store.cfg, [SimpleNamespace(properties={})], [prow])
    _has(prow["_id"], "◕ no idea", "no spec yet")


def test_graph_names_a_dependency_that_has_no_node(store, monkeypatch):
    from nightwright.agentic import queue as Q
    _several_specs(store)
    node = {"id": "SPEC-0700", "campaign": None, "project": "Meta-Tools", "kind": "spec",
            "state": None, "spec_status": "accepted", "title": "t", "stub": True,
            "external": False, "cost_usd": None, "cap_usd": None, "priority": None,
            "park_reason": None, "waiting_on": ["IDEA-1630"]}
    graph = {"nodes": [node], "edges": [], "roots": ["SPEC-0700"], "cycles": []}
    monkeypatch.setattr(Q, "graph_view", lambda cfg, **kw: graph)
    monkeypatch.setattr("nightwright.console.console._width", 200)
    _has(_run("queue", "graph"), "waiting on comfort-assistant IDEA-1630 / SPEC-0656")
