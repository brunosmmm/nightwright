"""SPEC-0610: the flow overlay on the dashboard snapshot (`flow.compact_definition` and
`dashboard/flowcards.py`)."""
import datetime as dt
import json

import pytest
from identity_fixtures import without_names_files

from fixtures.dashboard_data import ACTIVE, LOOPING, PAUSED, seed_flow
from test_dashboard_cli import run_nw
from test_dashboard_readonly import tree
from nightwright.agentic import flow as FL
from nightwright.agentic import store as S
from nightwright.agentic import waits as WT
from nightwright.agentic.dashboard import attempts as AT
from nightwright.agentic.dashboard import flowcards as FC
from nightwright.agentic.dashboard import snapshot as SN
from nightwright.agentic.profiles import resolve_profile

pytestmark = pytest.mark.fast


@pytest.fixture
def fx(tmp_path):
    return seed_flow(tmp_path)


def _rows(doc):
    return {(k, r["campaign"]): r for k in FC.SECTIONS for r in doc[k]}


def test_compact_definition_is_the_compact_view_of_the_definition():
    full, got = FL.definition(), FL.compact_definition()
    at = full["layout"]["compact"]
    assert got == {"schema": full["schema"], "id": full["id"],
                   "nodes": [n for n in full["nodes"] if n["id"] in at],
                   "edges": [e for e in full["edges"] if e["from"] in at and e["to"] in at],
                   "layout": {"compact": at}}
    got["nodes"][0]["label"] = "changed"
    assert FL.compact_definition()["nodes"][0]["label"] != "changed"


def test_each_card_row_carries_its_campaigns_overlay(fx):
    cfg = fx["cfg"]
    doc = SN.build(cfg)
    assert doc["flow_definition"] == FL.compact_definition()
    rows = _rows(doc)
    assert {k for k, _ in rows} == set(FC.SECTIONS)
    for (section, cid), row in rows.items():
        state = S.read_state(cfg, cid)
        loop_max = resolve_profile(cfg, state["profile"]).get("loop_max")
        assert row["flow"] == FL.compact_overlay(
            state, S.read_ledger(cfg, cid), loop_max=loop_max,
            waiting=row.get("waiting_for")), (section, cid)
        if section in ("needs_you", "active", "conductor_handling"):
            assert row["flow"]["caption"] == row["why"], (section, cid)
    assert rows["active", LOOPING]["flow"]["loops"] == 2
    assert not any("flow" in r for r in doc["backlog"]["top"])
    assert not any("flow" in r for r in doc["inbox"]["parks"])


def test_unchanged_files_are_not_read_again_and_gone_campaigns_leave(fx, monkeypatch):
    cfg, real, reads = fx["cfg"], FC._read, []
    monkeypatch.setattr(FC, "_CACHE", {})
    monkeypatch.setattr(FC, "_read", lambda c, cid: reads.append(cid) or real(c, cid))
    cids = {cid for _, cid in _rows(SN.build(cfg))}
    assert sorted(reads) == sorted(cids)                       # once each, on the cold build
    reads.clear()
    SN.build(cfg)
    assert reads == []
    with open(S.campaign_dir(cfg, LOOPING) / "ledger.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "note"}) + "\n")
    SN.build(cfg)
    assert reads == [LOOPING]
    dp = {"active": [{"campaign": LOOPING}]}
    FC.decorate(cfg, dp)
    assert set(FC._CACHE) == {str(S.campaign_dir(cfg, LOOPING))}
    assert dp == {"active": [{"campaign": LOOPING}]}           # not mutated


@pytest.fixture
def reads(monkeypatch):
    """The campaigns the overlay cache reads, from an empty cache."""
    real, seen = FC._read, []
    monkeypatch.setattr(FC, "_CACHE", {})
    monkeypatch.setattr(FC, "_read", lambda c, cid: seen.append(cid) or real(c, cid))
    return seen


def test_a_state_only_write_is_read_again(fx, reads):
    cfg = fx["cfg"]
    SN.build(cfg)
    reads.clear()
    state = S.read_state(cfg, LOOPING)
    state["counters"]["loops"] = 12                        # a longer file, whatever the mtime
    S.write_state(cfg, LOOPING, state)
    doc = SN.build(cfg)
    assert reads == [LOOPING]
    assert _rows(doc)["active", LOOPING]["flow"]["loops"] == 12


def test_a_write_during_a_read_is_picked_up_by_the_next_build(fx, reads, monkeypatch):
    cfg, counted, raced = fx["cfg"], FC._read, []

    def racing(c, cid):
        got = counted(c, cid)
        if cid == LOOPING and not raced:
            raced.append(cid)
            with open(S.campaign_dir(c, cid) / "ledger.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps({"type": "note"}) + "\n")
        return got

    monkeypatch.setattr(FC, "_read", racing)
    SN.build(cfg)
    assert raced
    reads.clear()
    SN.build(cfg)
    assert reads == [LOOPING]                  # the stat predates the write, so it is stale
    reads.clear()
    SN.build(cfg)
    assert reads == []


def test_loop_max_comes_from_each_repos_project_profile(fx, tmp_path):
    cfg = fx["cfg"]
    default = resolve_profile(cfg, "balanced")["loop_max"]
    limits = {LOOPING: default + 2, ACTIVE: default + 4}     # same profile, two repo roots
    for cid, limit in limits.items():
        root = tmp_path / cid
        (root / ".nw" / "profiles").mkdir(parents=True)
        (root / ".nw" / "profiles" / "balanced.yaml").write_text(
            f"schema: nw.profile.v1\nloop_max: {limit}\n")
        state = S.read_state(cfg, cid)
        state["repo"]["root"] = str(root)
        S.write_state(cfg, cid, state)
    rows = _rows(SN.build(cfg))
    for cid, limit in limits.items():
        row = rows["active", cid]
        assert row["flow"]["loop_max"] == limit, cid
        assert row["loops"].endswith(f"/{limit}"), cid
    assert rows["waiting", PAUSED]["flow"]["loop_max"] == default          # no root


def test_one_failing_overlay_marks_that_row_only(fx, monkeypatch):
    real = FL.compact_overlay

    def boom(state, ledger, **kw):
        if state["id"] == PAUSED:
            raise KeyError("x")
        return real(state, ledger, **kw)

    monkeypatch.setattr(FL, "compact_overlay", boom)
    rows = _rows(SN.build(fx["cfg"]))
    assert rows.pop(("waiting", PAUSED))["flow"] == {"error": "KeyError: 'x'"}
    assert rows and all("error" not in r["flow"] for r in rows.values())


def test_a_state_without_a_repo_or_a_known_profile_still_overlays(fx):
    assert FC._loop_max(fx["cfg"], {"profile": "no-such-profile"}, {}) is None
    assert FC._loop_max(fx["cfg"], {"profile": "balanced"}, {}) is not None
    assert FC.decorate(fx["cfg"], {"active": {"error": "x"}}) == {"active": {"error": "x"}}


IN_FLIGHT = ("needs_you", "active", "conductor_handling", "waiting")


def test_in_flight_rows_carry_progress_and_delivered_ones_do_not(fx):
    cfg = fx["cfg"]
    rows = _rows(SN.build(cfg))
    for (section, cid), row in rows.items():
        if section == "delivered":
            assert "progress" not in row and "wait_text" not in row, cid
            continue
        state = S.read_state(cfg, cid)
        loop_max, pass_score = FC._limits(cfg, state, {})
        assert row["progress"] == AT.progress(state, S.read_ledger(cfg, cid), loop_max=loop_max,
                                              pass_score=pass_score), (section, cid)
    assert rows["active", LOOPING]["progress"]["fix_rounds_left"] == \
        max(0, resolve_profile(cfg, "balanced")["loop_max"] - 2)


@pytest.mark.parametrize("waiting,text", [
    ({"kind": "close_train", "behind": ACTIVE}, "waiting to close behind "),
    ({"kind": "gate_slot", "slots": 1, "held": [ACTIVE]}, "waiting for a gate slot (1/1 held: "),
])
def test_wait_text_follows_waiting_for_without_a_ledger_change(fx, reads, waiting, text):
    dp = {"active": [{"campaign": LOOPING, "waiting_for": waiting}]}
    assert FC.decorate(fx["cfg"], dp)["active"][0]["wait_text"].startswith(text)
    reads.clear()
    dp["active"][0]["waiting_for"] = None
    assert "wait_text" not in FC.decorate(fx["cfg"], dp)["active"][0]
    assert reads == []


def test_unchanged_campaigns_are_neither_read_nor_derived_again(fx, monkeypatch):
    cfg, derived, ledgers = fx["cfg"], [], []
    monkeypatch.setattr(FC, "_CACHE", {})
    real, read = AT.progress, S.read_ledger
    monkeypatch.setattr(AT, "progress",
                        lambda state, ledger, **kw: derived.append(state["id"]) or real(state, ledger, **kw))
    rows = {k: [{"campaign": r["campaign"]} for r in v]
            for k, v in SN.build(cfg).items() if k in IN_FLIGHT}
    cold = len(derived)
    assert cold == sum(map(len, rows.values()))
    monkeypatch.setattr(S, "read_ledger", lambda c, cid: ledgers.append(cid) or read(c, cid))
    FC.decorate(cfg, rows)
    assert ledgers == [] and len(derived) == cold
    with open(S.campaign_dir(cfg, LOOPING) / "ledger.jsonl", "a", encoding="utf-8") as f:
        f.write(json.dumps({"type": "note"}) + "\n")
    FC.decorate(cfg, rows)
    assert ledgers == [LOOPING] and derived[cold:] == [LOOPING]


def test_progress_follows_a_changed_profile_limit(fx, tmp_path):
    cfg = fx["cfg"]
    profile = tmp_path / "repo" / ".nw" / "profiles" / "balanced.yaml"
    profile.parent.mkdir(parents=True)
    state = S.read_state(cfg, LOOPING)
    state["repo"]["root"] = str(tmp_path / "repo")
    S.write_state(cfg, LOOPING, state)
    dp = {"active": [{"campaign": LOOPING}]}
    for loop_max, left in ((5, 3), (9, 7)):            # the campaign's files do not change
        profile.write_text(f"schema: nw.profile.v1\nloop_max: {loop_max}\n")
        assert FC.decorate(cfg, dp)["active"][0]["progress"]["fix_rounds_left"] == left


def test_a_waiting_for_of_the_wrong_shape_does_not_fail_the_section(fx):
    dp = {"active": [{"campaign": LOOPING, "waiting_for": {"kind": "gate_slot", "held": 3}},
                     {"campaign": ACTIVE}]}
    bad, good = FC.decorate(fx["cfg"], dp)["active"]
    assert bad["wait_text"] == "waiting" and "error" not in bad["progress"]
    assert "error" not in good["progress"]


def test_one_failing_progress_marks_that_row_only(fx, monkeypatch):
    real = AT.progress

    def boom(state, ledger, **kw):
        if state["id"] == PAUSED:
            raise KeyError("x")
        return real(state, ledger, **kw)

    monkeypatch.setattr(FC, "_CACHE", {})
    monkeypatch.setattr(AT, "progress", boom)
    rows = _rows(SN.build(fx["cfg"]))
    bad = rows.pop(("waiting", PAUSED))
    assert bad["progress"] == {"error": "KeyError: 'x'"} and "error" not in bad["flow"]
    assert all("error" not in r.get("progress", {}) for r in rows.values())


def test_rev_is_stable_and_a_build_writes_nothing(fx, monkeypatch):
    # `waits.today` grows when the minute turns (SPEC-0794); the two builds may straddle one
    monkeypatch.setattr(WT, "today", lambda cfg, evidence, now: {
        "day_start": "d", "until": now.isoformat(), "projects": []})
    before = tree(fx["data"])
    a = SN.build(fx["cfg"], now=fx["now"])
    # seconds apart: minutes would also move the payload's park `overdue`, a real change
    b = SN.build(fx["cfg"], now=fx["now"] + dt.timedelta(seconds=20))
    assert a["generated_at"] != b["generated_at"] and a["rev"] == b["rev"]
    later = SN.build(fx["cfg"], now=fx["now"] + dt.timedelta(minutes=15))
    assert [r["flow"] for r in _rows(later).values()] == [r["flow"] for r in _rows(a).values()]
    assert [r.get("progress") for r in _rows(later).values()] == \
        [r.get("progress") for r in _rows(a).values()]
    assert without_names_files(tree(fx["data"])) == without_names_files(before)


def test_cli_json_has_the_definition_and_the_overlays(fx):
    r = run_nw(fx, "--json")
    assert r.returncode == 0, r.stderr
    doc = json.loads(r.stdout)
    assert doc["flow_definition"] == FL.compact_definition()
    assert all(row["flow"]["schema"] == FL.OVERLAY_SCHEMA for row in _rows(doc).values())
