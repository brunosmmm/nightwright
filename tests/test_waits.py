"""SPEC-0664: working against waiting time, waiting split by cause."""
import datetime as dt
import json
import shutil
from pathlib import Path

import pytest
from test_agentic_e2e import make_cfg, run_cli

from nightwright.agentic import flow as FL
from nightwright.agentic import history as H
from nightwright.agentic import journey as JY
from nightwright.agentic import queue as Q
from nightwright.agentic import schemas as SC
from nightwright.agentic import store as S
from nightwright.agentic import waits as WT
from nightwright.agentic.dashboard import flowcards as FC
from nightwright.agentic.dashboard import snapshot as SN

pytestmark = pytest.mark.fast

FIXTURE = Path(__file__).parent / "fixtures" / "waits_20261225"
BASE = dt.datetime(2026, 12, 25, 12, 0).astimezone()
RESTART, HELD = "IDEA-1627-20261225-1875", "IDEA-1605-20261225-74b2"


def at(m):
    return BASE + dt.timedelta(minutes=m)


def ts(m):
    return at(m).isoformat(timespec="seconds")


def ev(m, type_, **kw):
    return {"ts": ts(m), "type": type_, **kw}


def move(m, frm, to, reason="x"):
    return ev(m, "transition", **{"from": frm, "to": to, "reason": reason})


def state(st, **kw):
    return {"id": "c1", "state": st, "created_at": ts(0), "project": "P", **kw}


def segs(st, ledger, now=60, runs=(), **evidence):
    out = WT.segments(st, ledger, list(runs), WT.Evidence(**evidence), at(now))
    assert out[0]["start"] == at(0)
    assert all(a["end"] == b["start"] for a, b in zip(out, out[1:]))
    return out


def brief(out):
    return [(round((s["start"] - BASE).total_seconds() / 60), s["kind"], s["cause"], s["detail"])
            for s in out]


def test_causes_and_journey_kinds():
    assert list(WT.CAUSES) == ["dependency", "campaign_slot", "gate_slot", "runner_restart",
                               "merge_held", "parked", "usage_limit", "between_steps",
                               "not_recorded", "temp_space", "other"]
    assert set(WT.KIND_CAUSE) == {"dependency", "campaign_slot", "gate_slot", "close_train",
                                   "red_base"}
    assert set(WT.KIND_CAUSE.values()) <= set(WT.CAUSES)
    assert all(f'"kind": "{k}"' in Path(JY.__file__).read_text() for k in WT.KIND_CAUSE)
    good = {"schema": SC.LEDGER_SCHEMA, "ts": ts(0), "seq": 1, "campaign": "c1", "type": "wait",
            "by": "tick", "cause": "other", "detail": None}
    assert SC.ledger_problems(good) == []
    assert SC.ledger_problems({**good, "cause": "nope"}) == ["wait: unknown cause 'nope'"]


def test_derived_parked_waiting_and_between_steps():
    ledger = [move(10, "QUEUED", "WAITING"), move(20, "WAITING", "PARKED", "cost_cap"),
              move(30, "PARKED", "IMPLEMENTING")]
    assert brief(segs(state("IMPLEMENTING"), ledger, stops=[(at(40), at(50))])) == [
        (0, "wait", "not_recorded", None), (10, "wait", "campaign_slot", None),
        (20, "wait", "parked", "cost_cap"), (30, "wait", "between_steps", None),
        (40, "wait", "other", "runner_not_running"), (50, "wait", "between_steps", None)]


def test_derived_queued():
    st = state("QUEUED", backlog={"blocked_by": ["SPEC-2", "SPEC-1"]})
    assert brief(segs(st, [])) == [(0, "wait", "dependency", "SPEC-1,SPEC-2")]
    got = segs(state("QUEUED"), [], admissions=[(at(5), frozenset({"c1"})),
                                                (at(9), frozenset({"c1"}))])
    assert brief(got) == [(0, "wait", "not_recorded", None),
                          (5, "wait", "campaign_slot", None)]


def test_derived_merge_held_and_close_train():
    ledger = [move(0, "QUEUED", "CLOSING"), ev(20, "close_held", episode=7)]
    red = {"P": [(at(5), at(30), 7), (at(40), None, 8)]}
    assert brief(segs(state("CLOSING"), ledger, red=red)) == [
        (0, "wait", "between_steps", None), (5, "wait", "merge_held", "red_base"),
        (30, "wait", "between_steps", None)]
    st = state("CLOSING", closing={"queued_behind": "c2"})
    assert brief(segs(st, [move(0, "QUEUED", "CLOSING")])) == [
        (0, "wait", "merge_held", "close_train")]


def test_derived_gate_wait_then_live_hold_and_merge_of_pieces():
    ledger = [move(0, "QUEUED", "GATING"), ev(11, "gate_waiting", slots=1, waited_s=600),
              ev(20, "wait", cause="nonsense", detail=None)]
    got = segs(state("GATING"), ledger, holding={"c1": {"since": ts(30)}})
    assert brief(got) == [(0, "wait", "between_steps", None), (1, "wait", "gate_slot", None),
                          (30, "work", None, None)]


def gate(m, end, waited_s):
    """A gate run from minute `m` to `end` that had waited `waited_s` for its slot (SPEC-0745)."""
    return ev(end, "gate", started_at=ts(m), duration_s=(end - m) * 60, slot_wait_s=waited_s)


def test_a_gate_records_its_own_slot_wait():
    """A Slurm job that waited leaves no `gate_waiting` entry; its gate record says how long."""
    ledger = [move(0, "QUEUED", "CLOSING"), ev(2, "close_held", episode=7),
              ev(5, "wait", cause="merge_held", detail="red_base"), gate(20, 25, 600)]
    want = [(0, "wait", "merge_held", "red_base"), (10, "wait", "gate_slot", None),
            (20, "work", None, None), (25, "wait", "between_steps", None)]
    # neither a drain nor a red base explains the time a gate was already waiting to start
    got = segs(state("CLOSING"), ledger, drains=[(at(8), at(19), "draining")],
               red={"P": [(at(0), at(22), 7)]})
    assert brief(got) == want
    assert WT.totals(got)["causes"]["gate_slot"] == 600


@pytest.mark.parametrize("before,start", [
    (move(15, "GATING", "GATING"), 15),                 # no earlier than the campaign's last step
    (gate(4, 14, 0), 14),                               # work stays work
    (ev(12, "gate_waiting", slots=1, waited_s=120), 10),    # the same wait is counted once
])
def test_a_slot_wait_does_not_overlap_what_came_before(before, start):
    got = segs(state("GATING"), [move(0, "QUEUED", "GATING"), before, gate(20, 25, 600)])
    assert (start, "wait", "gate_slot", None) in brief(got)
    assert WT.totals(got)["causes"]["gate_slot"] == (20 - start) * 60


def test_derived_drain_in_two_parts():
    got = segs(state("IMPLEMENTING"), [move(0, "QUEUED", "IMPLEMENTING")],
               drains=[(at(10), at(20), "draining"), (at(20), at(25), "restarting")])
    assert [b[2:] for b in brief(got)[1:3]] == [("runner_restart", "draining"),
                                                ("runner_restart", "restarting")]


def row(m, kind, pid=1, **kw):
    return {"ts": ts(m), "kind": kind, "pid": pid, **kw}


RESTARTING = ("runner_restart", "restarting")
NOT_RUNNING = ("other", "runner_not_running")


@pytest.mark.parametrize("rows,gap", [
    ([row(10, "stop", reason="code_changed"), row(20, "start", 2)], RESTARTING),
    # `nw queue restart`: its `done` record lands before or after the new runner's `start`
    ([row(10, "stop", reason="signal"), row(20, "start", 2),
      row(20, "restart", 3, phase="done", old_pid=1)], RESTARTING),
    ([row(10, "stop", reason="signal"), row(19, "restart", 3, phase="done", old_pid=1),
      row(20, "start", 2)], RESTARTING),
    ([row(10, "tick"), row(20, "start", 2)], RESTARTING),                 # silent restart
    ([row(10, "stop", reason="signal"), row(20, "start", 2)], NOT_RUNNING),
    ([row(10, "crash"), row(20, "start", 2)], NOT_RUNNING),
    ([row(10, "stop", reason="signal"), row(20, "start", 2),             # another runner's
      row(21, "restart", 3, phase="done", old_pid=9)], NOT_RUNNING),
])
def test_journal_downtime_shapes(tmp_path, rows, gap):
    cfg = {"data_dir": str(tmp_path)}
    S.agentic_dir(cfg).mkdir(parents=True)
    (S.agentic_dir(cfg) / "runner.jsonl").write_text(
        "".join(json.dumps(r) + "\n" for r in [row(0, "start"), *rows]))
    evidence = WT.load_evidence(cfg, [])
    got = WT.segments(state("IMPLEMENTING"), [move(0, "QUEUED", "IMPLEMENTING")], [], evidence,
                      at(30))
    assert brief(got) == [(0, "wait", "between_steps", None), (10, "wait", *gap),
                          (20, "wait", "between_steps", None)]


def test_recorded_wins_over_derived_and_parked_over_both():
    ledger = [move(0, "QUEUED", "IMPLEMENTING"),
              ev(5, "wait", cause="other", detail="rate_limited"),
              move(20, "IMPLEMENTING", "PARKED", "human"),
              ev(25, "wait", cause="other", detail="persona_cap")]
    got = brief(segs(state("PARKED"), ledger, drains=[(at(10), None, "draining")]))
    assert got == [(0, "wait", "between_steps", None), (5, "wait", "other", "rate_limited"),
                   (20, "wait", "parked", "human")]


@pytest.mark.parametrize("extra,evidence,then", [
    ([ev(20, "run.start", run_id="r")], {}, "between_steps"),
    ([ev(30, "gate", started_at=ts(20), duration_s=60)], {}, None),
    ([ev(25, "gate_waiting", slots=1, waited_s=300)], {}, "gate_slot"),
    ([], {"holding": {"c1": {"since": ts(20)}}}, None),
    ([], {"drains": [(at(20), at(25), "restarting")]}, "restarting"),
    ([], {"stops": [(at(20), at(25))]}, "runner_not_running"),
    ([ev(20, "wait", cause="other", detail="persona_cap")], {}, "persona_cap"),
    ([move(20, "IMPLEMENTING", "GATING")], {}, "between_steps"),
])
def test_recorded_wait_ends(extra, evidence, then):
    ledger = [move(0, "QUEUED", "IMPLEMENTING"),
              ev(10, "wait", cause="runner_restart", detail="draining"), *extra]
    got = segs(state("IMPLEMENTING"), ledger, **evidence)
    held, = [s for s in got if s["detail"] == "draining"]        # it never resumes
    assert (held["start"], held["end"]) == (at(10), at(20))
    after = next(s for s in got if s["start"] == at(20))
    assert then is None and after["kind"] == "work" or then in (after["detail"], after["cause"])


def test_ages():
    now = at(0)
    assert WT.parse_when("24h", now) == now - dt.timedelta(hours=24)
    assert WT.parse_when("7d", now) == now - dt.timedelta(days=7)
    assert WT.parse_when(None, now) is None


def test_record_dedupes_until_something_happens(tmp_path, monkeypatch):
    cfg = {"data_dir": str(tmp_path)}
    S.campaign_dir(cfg, "c1").mkdir(parents=True)

    def waits():
        return len(S.read_ledger(cfg, "c1", types=["wait"]))

    WT.record(cfg, "c1", "campaign_slot")
    WT.record(cfg, "c1", "campaign_slot")
    assert waits() == 1
    S.append_event(cfg, "c1", "gate", {k: None for k in SC.EVENT_KEYS["gate"]})
    WT.record(cfg, "c1", "campaign_slot")
    assert waits() == 2
    WT.record(cfg, "c1", "campaign_slot", runner_since="2000-01-01T00:00:00+00:00")
    assert waits() == 2
    WT.record(cfg, "c1", "campaign_slot", runner_since="2999-01-01T00:00:00+00:00")
    assert waits() == 3


def test_totals_clip_and_sum():
    got = segs(state("WAITING"), [move(10, "QUEUED", "WAITING")],
               runs=[{"started_at": ts(2), "duration_s": 180, "status": "ok"}])
    all_ = WT.totals(got)
    assert (all_["work_s"], all_["wait_s"]) == (180, 3420)
    assert all_["wait_s"] == sum(all_["causes"].values()) and set(all_["causes"]) == set(WT.CAUSES)
    part = WT.totals(got, at(3), at(20))
    assert (part["work_s"], part["causes"]["campaign_slot"], part["causes"]["not_recorded"]) == (
        120, 600, 300)


def test_work_matches_the_flow_overlay_and_leaves_it_alone():
    ledger = [move(0, "QUEUED", "IMPLEMENTING"), move(20, "IMPLEMENTING", "GATING"),
              ev(30, "gate", started_at=ts(21), duration_s=300),
              move(31, "GATING", "MERGED")]
    runs = [{"persona": "implementer", "started_at": ts(1), "duration_s": 600, "status": "ok"}]
    st = state("MERGED")
    over = FL.overlay(st, ledger, runs=runs, now=at(60))["time"]
    got = segs(st, ledger, runs=runs)
    assert WT.totals(got)["work_s"] == over["work_s"] == 900
    assert got[-1]["end"] == at(31)


def fixture_cfg(tmp_path):
    cfg = make_cfg(tmp_path, tmp_path, tmp_path / "none.json")
    shutil.copytree(FIXTURE, S.agentic_dir(cfg), dirs_exist_ok=True)
    return cfg


def test_replay_of_2026_12_25(tmp_path):
    cfg = fixture_cfg(tmp_path)
    now = dt.datetime.fromisoformat("2026-12-25T13:10:00").astimezone()
    restart = WT.campaign_report(cfg, RESTART, now=now)
    assert 836 <= restart["totals"]["causes"]["runner_restart"] <= 843
    held = WT.campaign_report(cfg, HELD, now=now)
    red = sum((H._parse_ts(s["end"]) - H._parse_ts(s["start"])).total_seconds()
              for s in held["segments"] if s["detail"] == "red_base")
    assert 1247 <= red <= 1249
    for doc in (restart, held):
        total = doc["totals"]
        life = (H._parse_ts(doc["segments"][-1]["end"])
                - H._parse_ts(doc["segments"][0]["start"])).total_seconds()
        assert abs(total["work_s"] + total["wait_s"] - life) <= 1
        assert total["wait_s"] == pytest.approx(sum(total["causes"].values()))


def test_missing_sources_are_gaps(tmp_path):
    cfg = fixture_cfg(tmp_path)
    (S.agentic_dir(cfg) / "runner.jsonl").unlink()
    (S.agentic_dir(cfg) / "events.jsonl").write_text("not json\n")
    doc = WT.campaign_report(cfg, HELD)
    assert any("runner.jsonl" in g for g in doc["gaps"])
    assert any("events.jsonl" in g for g in doc["gaps"])
    (S.agentic_dir(cfg) / "events.jsonl").unlink()
    assert any("events.jsonl" in g for g in WT.campaign_report(cfg, HELD)["gaps"])


def test_cli(tmp_path, monkeypatch):
    cfg = fixture_cfg(tmp_path)
    period = ["--since", "2026-12-25", "--until", "2026-12-26"]
    text = run_cli(cfg, monkeypatch, ["campaign", "waits", HELD])
    assert text.exit_code == 0, text.output
    assert "working" in text.output and "merge held (red_base)" in text.output
    doc = json.loads(run_cli(cfg, monkeypatch,
                             ["campaign", "waits", HELD, "--json"]).output)
    assert doc["schema"] == "nw.waits.v1" and doc["since"] is None and doc["current"] is None
    live = json.loads(run_cli(cfg, monkeypatch,
                              ["campaign", "waits", RESTART, "--json"]).output)
    assert set(live["current"]) == {"kind", "cause", "detail", "since"}
    clipped = json.loads(run_cli(cfg, monkeypatch, [
        "campaign", "waits", HELD, "--since", "2026-12-25T12:30:00",
        "--until", "2026-12-25T12:31:00", "--json"]).output)
    assert clipped["totals"]["work_s"] + clipped["totals"]["wait_s"] == 60

    project = S.read_state(cfg, HELD)["project"]
    r = run_cli(cfg, monkeypatch, ["projects", "waits", project, *period, "--json"])
    assert r.exit_code == 0, r.output
    proj = json.loads(r.output)
    assert proj["schema"] == "nw.waits.project.v1"
    assert {c["campaign"] for c in proj["campaigns"]} == {HELD, RESTART}
    for key in ("work_s", "wait_s", "parked_s"):
        assert proj["totals"][key] == pytest.approx(sum(c["totals"][key]
                                                        for c in proj["campaigns"]))
    for cid, hour in ((HELD, "12:30"), (RESTART, "12:50")):      # one of them per minute
        minute = json.loads(run_cli(cfg, monkeypatch, [
            "projects", "waits", project, "--since", f"2026-12-25T{hour}:00",
            "--until", f"2026-12-25T{hour[:4]}1:00", "--json"]).output)
        assert [c["campaign"] for c in minute["campaigns"]] == [cid]
        assert minute["totals"]["work_s"] + minute["totals"]["wait_s"] == 60
    for command, ref in (("campaign", HELD), ("projects", project)):
        for age, delta in (("24h", dt.timedelta(hours=24)), ("7d", dt.timedelta(days=7))):
            r = run_cli(cfg, monkeypatch, [command, "waits", ref, "--since", age, "--json"])
            assert r.exit_code == 0, r.output
            back = dt.datetime.now().astimezone() - H._parse_ts(json.loads(r.output)["since"])
            assert abs(back - delta) < dt.timedelta(minutes=1)
    text = run_cli(cfg, monkeypatch, ["projects", "waits", project, *period])
    assert text.exit_code == 0 and "mostly" in text.output

    for args in (["campaign", "waits", "nope"], ["projects", "waits", "nope"],
                 ["campaign", "waits", HELD, "--since", "soon"]):
        assert run_cli(cfg, monkeypatch, args).exit_code != 0


def test_project_includes_closed_campaigns(tmp_path):
    cfg = fixture_cfg(tmp_path)
    st = S.read_state(cfg, HELD)
    S.write_state(cfg, HELD, {**st, "state": "MERGED"})
    doc = WT.project_report(cfg, st["project"],
                            now=dt.datetime.fromisoformat("2026-12-26T00:00:00"))
    row = next(c for c in doc["campaigns"] if c["campaign"] == HELD)
    assert row["current"] is None


def test_project_defaults_to_the_last_7_days(tmp_path):
    cfg = fixture_cfg(tmp_path)
    project = S.read_state(cfg, HELD)["project"]
    assert S.read_state(cfg, HELD)["state"] in S.TERMINAL_STATES
    now = dt.datetime.fromisoformat("2027-01-05T12:00:00").astimezone()
    doc = WT.project_report(cfg, project, now=now)
    assert [c["campaign"] for c in doc["campaigns"]] == [RESTART]        # HELD closed before
    assert doc["totals"]["work_s"] + doc["totals"]["wait_s"] == 7 * 86400


def test_snapshot_rows(tmp_path, monkeypatch):
    cfg = fixture_cfg(tmp_path)
    S.campaign_dir(cfg, "parked").mkdir(parents=True)
    S.write_state(cfg, "parked", {"id": "parked", "state": "PARKED", "created_at": ts(0),
                                  "park": {"reason": "human"}})
    sections = ("active", "needs_you", "conductor_handling", "waiting", "delivered")
    ids = dict(zip(sections, (RESTART, "parked", "parked", RESTART, HELD)))
    payload = {**{n: [{"campaign": c, "keep": n}] for n, c in ids.items()},
               "backlog": [{"campaign": HELD, "keep": "backlog"}]}
    monkeypatch.setattr(Q, "dashboard_payload", lambda *a, **k: payload)
    monkeypatch.setattr(FC, "decorate", lambda cfg_, p: p)
    monkeypatch.setitem(WT.CAUSES, "parked", "on hold")

    def places(doc):
        return {**{n: doc[n] for n in sections}, "backlog": doc["backlog"]["top"]}

    one = places(SN.build(cfg, now=at(120)))
    two = places(SN.build(cfg, now=at(125)))
    for name, rows in one.items():
        assert rows[0]["keep"] == name and {"wait_now", "wait_totals"} <= set(rows[0])
    for name in ("needs_you", "conductor_handling"):
        row = one[name][0]
        assert row["wait_now"]["label"] == "on hold" and row["wait_now"]["cause"] == "parked"
        assert row["wait_now"]["waited_s"] == 7200
        assert row["wait_totals"]["wait_s"] == 0
    whole = WT.campaign_report(cfg, HELD, now=at(120))["totals"]     # its whole lifetime
    delivered = dict(one["delivered"][0])
    assert delivered.pop("identity") == {"project": "Meta-Tools", "kind": "work",   # SPEC-0692
                                         "idea_id": "not recorded", "spec_id": "SPEC-0648",
                                         "epic": "not recorded", "epic_project": "not recorded",
                                         "waits": "not recorded", "conflicts": []}    # SPEC-0729
    assert delivered == {"campaign": HELD, "keep": "delivered", "wait_now": None, "forecast": None,
                         "wait_totals": whole, "work_since": None}
    assert whole["work_s"] + whole["wait_s"] > 0
    assert SN._strip(one) == SN._strip(two) and one != two
    assert "wait_now" not in payload["active"][0]

    (S.agentic_dir(cfg) / "runner.jsonl").unlink()
    assert places(SN.build(cfg, now=at(120)))["active"][0]["wait_totals"]


# ---- SPEC-0794: today's totals and the open work stretch -------------------------------------

def midnight():
    return dt.datetime.combine(BASE.date(), dt.time()).astimezone()


def stamp(hours):
    """A timestamp `hours` after today's local midnight (negative: yesterday)."""
    return (midnight() + dt.timedelta(hours=hours)).isoformat(timespec="seconds")


def noon(minute=0, second=0):
    return midnight() + dt.timedelta(hours=12, minutes=minute, seconds=second)


def put(cfg, cid, st, project, created, events=(), updated=None, **more):
    """A campaign written as files, so that `updated_at` is the one given."""
    d = S.campaign_dir(cfg, cid)
    d.mkdir(parents=True)
    (d / "state.json").write_text(json.dumps(
        {"id": cid, "state": st, "project": project, "created_at": stamp(created),
         "updated_at": stamp(created if updated is None else updated), **more}))
    (d / "ledger.jsonl").write_text("".join(json.dumps(e) + "\n" for e in events))


def gate_at(hours, took_s):
    return {"ts": stamp(hours + took_s / 3600), "type": "gate", "started_at": stamp(hours),
            "duration_s": took_s}


def moved(hours, frm, to):
    return {"ts": stamp(hours), "type": "transition", "from": frm, "to": to, "reason": "x"}


def today_cfg(tmp_path):
    cfg = make_cfg(tmp_path, tmp_path, tmp_path / "none.json")
    # began yesterday: 2h of work from 23:00, then waiting for a slot
    put(cfg, "over", "WAITING", "P", -1,
        [gate_at(-1, 7200), moved(1, "IMPLEMENTING", "WAITING")])
    put(cfg, "parked", "PARKED", "Q", 0, [moved(0, "IMPLEMENTING", "PARKED")])
    put(cfg, "blocked", "QUEUED", "R", 11, backlog={"blocked_by": ["x"]})
    put(cfg, "done", "MERGED", "S", 8, [gate_at(8, 1800), moved(9, "CLOSING", "MERGED")], updated=9)
    put(cfg, "old", "MERGED", "S", -16, [gate_at(-16, 1800), moved(-15, "CLOSING", "MERGED")],
        updated=-15)
    return cfg


def test_today_counts_the_current_day_by_project_and_cause(tmp_path, monkeypatch):
    cfg = today_cfg(tmp_path)
    seen, real = [], WT._campaign_segments
    monkeypatch.setattr(WT, "_campaign_segments",
                        lambda c, cid, *a: seen.append(cid) or real(c, cid, *a))
    doc = WT.today(cfg, WT.load_evidence(cfg), noon())
    assert sorted(seen) == ["blocked", "done", "over", "parked"]     # `old` closed before today
    assert doc["day_start"] == stamp(0) and doc["until"] == stamp(12)
    rows = {r["project"]: r for r in doc["projects"]}
    assert [r["project"] for r in doc["projects"]] == ["P", "R", "S"]   # Q is parked time only
    none = dict.fromkeys(("campaign_slot", "gate_slot", "runner_restart", "merge_held",
                          "usage_limit", "between_steps", "not_recorded", "temp_space",
                          "other"), 0)
    # from midnight, not from 23:00 yesterday
    assert rows["P"] == {"project": "P", "work_s": 3600, "held_s": 11 * 3600, "turn_s": 0,
                         "causes": {**none, "campaign_slot": 11 * 3600}, "limits": {}}
    assert rows["R"] == {"project": "R", "work_s": 0, "held_s": 0, "turn_s": 3600, "causes": none, "limits": {}}
    assert rows["S"] == {"project": "S", "work_s": 1800, "held_s": 1800, "turn_s": 0,
                         "causes": {**none, "between_steps": 1800}, "limits": {}}


def test_today_is_cut_to_the_minute_and_leaves_out_what_it_cannot_compute(tmp_path, monkeypatch):
    cfg = today_cfg(tmp_path)
    evidence = WT.load_evidence(cfg)
    first = WT.today(cfg, evidence, noon(0, 5))
    assert WT.today(cfg, evidence, noon(0, 55)) == first and first["until"] == stamp(12)
    assert WT.today(cfg, evidence, noon(1, 5))["projects"][0]["held_s"] == 11 * 3600 + 60
    real = WT._campaign_segments

    def broken(c, cid, *a):
        if cid == "over":
            raise ValueError("torn")
        return real(c, cid, *a)
    monkeypatch.setattr(WT, "_campaign_segments", broken)
    assert [r["project"] for r in WT.today(cfg, evidence, noon())["projects"]] == ["R", "S"]


def test_today_with_no_campaign_and_at_midnight(tmp_path):
    empty = make_cfg(tmp_path, tmp_path, tmp_path / "none.json")
    assert WT.today(empty, WT.load_evidence(empty), noon())["projects"] == []
    (tmp_path / "full").mkdir()
    cfg = today_cfg(tmp_path / "full")
    assert WT.today(cfg, WT.load_evidence(cfg), midnight() + dt.timedelta(seconds=30))[
        "projects"] == []


def test_a_closed_campaign_is_computed_once(tmp_path, monkeypatch):
    cfg = today_cfg(tmp_path)
    rows = [{"campaign": "done"}]
    payload = {"active": [{"campaign": "over"}], "needs_you": [], "conductor_handling": [],
               "waiting": [], "backlog": [], "delivered": rows}
    monkeypatch.setattr(Q, "dashboard_payload", lambda *a, **k: payload)
    monkeypatch.setattr(FC, "decorate", lambda cfg_, p: p)
    computed, real = [], WT.segments
    monkeypatch.setattr(WT, "segments",
                        lambda st, *a: computed.append(st["id"]) or real(st, *a))
    for minute in (0, 5):                                   # two builds: rows and today
        doc = SN.build(cfg, now=noon(minute))
        assert doc["delivered"][0]["wait_totals"] and doc["waits_today"]["projects"]
    assert computed.count("done") == 1
    assert computed.count("over") > 1                       # an open one is not kept


def test_work_since_is_the_open_work_stretch(tmp_path):
    cfg = today_cfg(tmp_path)
    put(cfg, "busy", "GATING", "P", 9)
    evidence = WT.load_evidence(cfg)
    evidence.holding["busy"] = {"since": stamp(10)}             # a gate is running
    busy = WT.row_fields(cfg, "busy", evidence, noon())
    assert busy["work_since"] == stamp(10) and busy["wait_now"] is None
    waiting = WT.row_fields(cfg, "over", evidence, noon())
    assert waiting["work_since"] is None and waiting["wait_now"]["cause"] == "campaign_slot"
    assert WT.row_fields(cfg, "done", evidence, noon())["work_since"] is None
    assert WT.row_fields(cfg, "nope", evidence, noon()) == {
        "wait_now": None, "wait_totals": None, "work_since": None}


def test_low_temporary_space_is_a_cause_of_its_own():
    """SPEC-0887: also for what was stored as `other`/`temp_pressure`."""
    assert WT.CAUSES["temp_space"] == "low temporary space"
    assert WT.normalize("other", "temp_pressure") == ("temp_space", None)
    assert WT.normalize("temp_space", None) == ("temp_space", None)
    assert WT.normalize("other", "merge_pile") == ("other", "merge_pile")
    assert not WT.replaced("temp_space", None)          # a usage limit does not replace it
