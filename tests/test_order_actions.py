"""SPEC-0760: actions on late orders, the ping rows, `nw order file` and the lines to the human.
Temp data dir, injected clock and a patched notifier, on the `test_order_late` world."""
import datetime as dt
import json
import re
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright import explore as EX
from nightwright import org as ORG
from nightwright import org_write as OW
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import mailbox as M
from nightwright.agentic import order_actions as OA
from nightwright.agentic import order_late as OL
from nightwright.agentic import orders as O
from nightwright.agentic import queue as Q
from nightwright.agentic import quiet
from nightwright.agentic import store as S
from nightwright.cli import cli

from test_order_late import P, T0, _human_hold, env  # noqa: F401 - the fixture

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
REASONS = ("red_main", "merge_held", "runner_restart")
REAL_NOTIFY = ESC.notify


@pytest.fixture(autouse=True)
def lines(env, monkeypatch):
    """The desktop lines sent, instead of the notifier."""
    sent = []

    def notify(cfg, rec, **kw):
        sent.append((rec["question"], kw.get("urgency")))
        return {"via": "test"}

    monkeypatch.setattr(ESC, "notify", notify)
    return sent


def mail(env):
    path = M._inbox_path(env.cfg, f"steward:{P}")
    return [json.loads(x) for x in path.read_text().splitlines()] if path.is_file() else []


def events(env, type_):
    return E._events_of_types(E.events_path(env.cfg), (type_,))


def stall(env, at=15.5):
    """A part stalled at `at` minutes: `(campaign, order_late event)`."""
    env.at(0)
    cid = env.work()
    env.raised(0)
    env.raised(at)
    return cid, events(env, "order_late")[-1]


def late_on(env, reason):
    """A current lateness of `reason`."""
    env.at(0)
    if reason == "runner_restart":
        env.lease["draining"] = True
        cid = env.work()
    elif reason == "red_main":
        cid = env.work(state="CLOSING")
        env.red = {"open": True, "episode": 33}
    else:
        cid = env.work(state="CLOSING")
        env.log(cid, "wait", cause="merge_held", detail="close")
        env.lease["in_flight"] = [cid]
    env.raised(0)
    env.raised(16)
    event = events(env, "order_late")[-1]
    assert event["data"]["reason"] == reason
    return cid, event


def record(env, event_id):
    return OA._record(O.load(env.cfg), event_id)[2]


def register(env):
    return O.path(env.cfg).read_text()


def rows(env):
    return OA.unacted(env.cfg, env.now)


# ---- act -------------------------------------------------------------------------------------

def test_act_records_current_and_ended(env):
    cid, event = stall(env)
    assert event["data"]["action"] == OL.ACTIONS["stalled"] and "again" not in event["data"]
    OA.act(env.cfg, event["id"], "checked", by="conductor")
    OA.act(env.cfg, event["id"], "checked again")
    assert [a["action"] for a in record(env, event["id"])["actions"]] == ["checked",
                                                                         "checked again"]
    first = events(env, "order_action")[0]
    assert first["by"] == "conductor" and first["data"] == {
        "order": "SPEC-0001", "part": "SPEC-0001", "reason": "stalled", "subject": cid,
        "late_event": event["id"], "by": "conductor", "action": "checked", "queue_owns": False,
        "ended": False}
    assert quiet.RULES["order_action"] == "hold"
    env.log(cid, "transition", **{"from": "X", "to": "Y"})
    env.at(17)
    env.raised(17)
    OA.act(env.cfg, event["id"], "it moved")
    assert events(env, "order_action")[-1]["data"]["ended"] is True


def test_act_refusals_write_nothing(env, monkeypatch):
    _, event = stall(env)
    before, count = register(env), len(events(env, "order_action"))
    for args in ((99999, "x"), (event["id"], "  ")):
        with pytest.raises(ValueError):
            OA.act(env.cfg, *args)
    other = E.append(env.cfg, "order_live", data={"order": "SPEC-0001"})
    with pytest.raises(ValueError, match="not an order_late"):
        OA.act(env.cfg, other["id"], "x")
    with monkeypatch.context() as m:
        m.setattr(O, "enabled", lambda cfg: False)
        with pytest.raises(ValueError, match="tracking is off"):
            OA.act(env.cfg, event["id"], "x")
    with pytest.raises(ValueError, match="not stalled"):
        OA.act(env.cfg, event["id"], "x", queue_owns=True)
    assert register(env) == before and len(events(env, "order_action")) == count


def test_act_command(env):
    _, event = stall(env)
    got = CliRunner().invoke(cli, ["order", "act", str(event["id"]), "done"])
    assert got.exit_code == 0, got.output
    assert events(env, "order_action")[-1]["by"] == "human"
    assert CliRunner().invoke(cli, ["order", "act", "99999", "done"]).exit_code == 1


# ---- --queue-owns ----------------------------------------------------------------------------

@pytest.mark.parametrize("reason", REASONS)
def test_queue_owns_once_then_again(env, reason):
    cid, event = late_on(env, reason)
    OA.act(env.cfg, event["id"], "queue has it", queue_owns=True)
    with pytest.raises(ValueError, match="already used"):
        OA.act(env.cfg, event["id"], "again", queue_owns=True)
    assert env.raised(29.5) == []                           # 16 + 15 min not reached
    assert rows(env) == []
    assert env.reasons(31) == [reason]
    second = events(env, "order_late")[-1]
    assert second["id"] != event["id"] and second["data"]["again"] is True
    assert record(env, second["id"])["actions"] == []
    with pytest.raises(ValueError, match="already used"):
        OA.act(env.cfg, second["id"], "x", queue_owns=True)
    env.lease["draining"], env.red = None, None
    env.log(cid, "transition", **{"from": "X", "to": "Y"})
    env.set(cid, state="IMPLEMENTING")
    env.raised(33)                                          # progress: the use is given back
    assert all(not r.get("owns_used") for o in O.load(env.cfg)["orders"]
               for r in o["late_state"].values())


def test_queue_owns_of_an_ended_lateness(env):
    cid, event = late_on(env, "runner_restart")
    OA.act(env.cfg, event["id"], "draining", queue_owns=True)
    env.lease["draining"] = None
    env.at(31)
    env.log(cid, "transition", **{"from": "X", "to": "Y"})
    assert env.raised(32) == []
    with pytest.raises(ValueError, match="not current"):
        OA.act(env.cfg, event["id"], "x", queue_owns=True)


# ---- ping ------------------------------------------------------------------------------------

def test_ping_rows_edge_and_actions(env):
    cid, event = stall(env)                                 # fired at 15.5
    env.at(25.4)
    assert rows(env) == []
    env.at(25.5)
    assert rows(env) == [{"event": event["id"], "order": "SPEC-0001", "part": "SPEC-0001",
                          "reason": "stalled", "subject": cid, "age_s": 600, "campaign": cid,
                          "project": P}]
    ping = E.ping_digest(env.cfg, env.now)
    assert ping["counts"]["late_unacted"] == 1 and ping["late_orders"] == rows(env)
    OA.act(env.cfg, event["id"], "checked")
    assert rows(env) == []


def test_ping_expired_queue_owns_is_listed(env):
    _, event = late_on(env, "runner_restart")
    env.at(27)
    OA.act(env.cfg, event["id"], "draining", queue_owns=True)
    assert rows(env) == []
    env.at(43)                                              # expired, not yet evaluated
    assert [r["event"] for r in rows(env)] == [event["id"]]


def test_ping_cap_fingerprint_and_classify(env):
    many = [{"event": n, "age_s": 600} for n in range(E.PING_IDS_MAX + 3)]
    compact = E.compact_ping({"late_orders": many, "counts": {"late_unacted": len(many)}})
    assert len(compact["late_orders"]) == E.PING_IDS_MAX
    assert compact["counts"]["late_unacted"] == len(many)

    def fp(age):
        return quiet.ping_fingerprint({"late_orders": [{"event": 7, "age_s": age}]})

    assert fp(600) == [["late_order", "7:0"]] == fp(2399)
    assert fp(2400) == [["late_order", "7:1"]]
    digest = quiet.Digest.load(env.cfg, "conductor")
    ping = {"type": "conductor_ping", "data": {"late_orders": [{"event": 7, "age_s": 600}]}}
    ctx = quiet.Ctx(env.cfg, "conductor", digest=digest, now=env.now)
    assert quiet.classify(env.cfg, ping, ctx) == "wake"
    digest.last_ping_fp = fp(600)
    assert quiet.classify(env.cfg, ping, ctx) == "hold"


def test_a_condition_gone_without_progress_is_not_current(env):
    cid, event = late_on(env, "runner_restart")             # fired at 16
    env.lease["draining"] = None                            # no new milestone
    assert env.reasons(18) == ["stalled"]
    held = [r for o in O.load(env.cfg)["orders"] for r in o["late_state"].values()]
    assert ["runner_restart", "draining"] in held[0]["fired"]
    env.at(30)
    assert [r["reason"] for r in rows(env)] == ["stalled"]
    with pytest.raises(ValueError, match="not current"):
        OA.act(env.cfg, event["id"], "queue has it", queue_owns=True)
    OA.act(env.cfg, event["id"], "the drain is over")
    assert [a["action"] for a in record(env, event["id"])["actions"]] == ["the drain is over"]
    assert events(env, "order_action")[-1]["data"]["ended"] is False


@pytest.mark.parametrize("close", ["dropped", "live_at"])
def test_a_closed_order_gives_no_ping_rows(env, close):
    stall(env)
    env.at(30)
    assert len(rows(env)) == 1
    if close == "dropped":
        O.drop(env.cfg, "SPEC-0001", "not wanted")
    else:
        doc = O.load(env.cfg)
        doc["orders"][0]["live_at"] = env.now.isoformat()
        O._save(env.cfg, doc)
    assert rows(env) == []


# ---- records ---------------------------------------------------------------------------------

def old_register(env):
    """The register as it was before this spec: fired keys with no record."""
    doc = O.load(env.cfg)
    for order in doc["orders"]:
        for rec in order["late_state"].values():
            rec.pop("records", None)
            rec.pop("rows", None)
    O._save(env.cfg, doc)


def test_keys_without_a_record_raise_once_more(env):
    stall(env)
    old_register(env)
    assert env.reasons(17) == ["stalled"]
    assert env.reasons(19) == []


def test_past_forecast_raises_once_more_and_is_current(env):
    env.at(0)
    cid = env.work()
    env.forecasts[cid] = {"low": T0.isoformat(),
                          "high": (T0 + dt.timedelta(minutes=5)).isoformat()}
    env.log(cid, "transition", **{"from": "X", "to": "Y"})
    assert env.reasons(6) == ["past_forecast"]
    old_register(env)
    assert env.reasons(8) == ["past_forecast"]
    assert env.reasons(10) == []
    env.at(20)
    assert [r["reason"] for r in rows(env)] == ["past_forecast"]


def test_records_follow_a_part_into_an_epic_order(env):
    cid, event = stall(env)
    env.spec("SPEC-0100", kind="epic", body="## Breakdown / sub-specs\n\n- [ ] SPEC-0001 — x\n")
    O.add(env.cfg, "SPEC-0100", "asked")
    env.raised(17)
    doc = O.load(env.cfg)
    assert [o["ref"] for o in doc["orders"]] == ["SPEC-0100"]
    assert OA._record(doc, event["id"])[0]["ref"] == "SPEC-0100"
    assert doc["orders"][0]["late_told"] == "stalled"       # the episode's line was sent


# ---- file ------------------------------------------------------------------------------------

BODY = ("## Breakdown / sub-specs\n\n- [ ] Draw the map — every road\n\n"
        "## Split remainders\n\n- Print it — on paper (needs: none) (project: Meta-Tools)\n")


def epic(env, body=BODY):
    env.at(0)
    env.spec("SPEC-0100", kind="epic", body=body)
    O.add(env.cfg, "SPEC-0100", "asked")


def spec_files(env):
    return {p.name: p.read_bytes() for p in (env.repo / "docs/specs").iterdir()}


def parts(env):
    return O.status(env.cfg, "SPEC-0100")["orders"][0]["parts"]


def ideas(env):
    ORG.invalidate_tasks_cache()
    return [t for t in Q._ideas(env.cfg) if t.properties.get("REMAINDER")]


@pytest.mark.parametrize("title, start", [
    ("Print it", "- {} — Print it — on paper (needs: none) (project: Meta-Tools)"),
    ("Draw the map — every road", "- [ ] existing {} — Draw the map — every road"),
])
def test_file_creates_one_idea_and_the_line_keeps_the_part(env, title, start):
    epic(env)
    with pytest.raises(ValueError, match="several"):
        OA.file(env.cfg, "SPEC-0100")
    before = spec_files(env)
    got = OA.file(env.cfg, "SPEC-0100", title=title)
    assert got["line"] == start.format(got["idea"])
    assert OA.file(env.cfg, "SPEC-0100", title=title)["idea"] == got["idea"]
    assert [t.properties["ID"] for t in ideas(env)] == [got["idea"]]
    assert ideas(env)[0].properties["REMAINDER"] == f"SPEC-0100 {title.casefold()}"
    assert ideas(env)[0].properties["EPIC"] == "SPEC-0100"
    assert spec_files(env) == before and S.list_campaigns(env.cfg) == []
    assert [p["state"] for p in parts(env) if p["idea"] == got["idea"]] == ["not_queued"]
    old = ("- [ ] Draw the map — every road" if "[ ]" in start
           else "- Print it — on paper (needs: none) (project: Meta-Tools)")
    assert old in BODY
    env.spec("SPEC-0100", kind="epic", body=BODY.replace(old, got["line"]))
    assert got["idea"] in [p["idea"] for p in parts(env)] and len(parts(env)) == 2


def test_file_needs_and_hand_written_idea(env):
    epic(env, "## Split remainders\n\n- One — first (needs: IDEA-0001)\n"
              "- Two — second (needs: One)\n")
    with pytest.raises(ValueError, match="not filed"):
        OA.file(env.cfg, "SPEC-0100", title="Two")
    hand = OW.add_idea(env.cfg, "One: by hand", project=P, epic="SPEC-0100")[2]
    assert OA.file(env.cfg, "SPEC-0100", title="One")["idea"] == hand
    assert [t.properties["ID"] for t in ideas(env)] == [hand]       # stamped
    two = OA.file(env.cfg, "SPEC-0100", title="Two")["idea"]
    stamped = {t.properties["ID"]: t for t in ideas(env)}
    assert stamped[two].properties["AFTER"] == hand
    assert "Split from SPEC-0100." in EX.idea_summary_text(env.cfg, stamped[two])


def test_file_in_the_project_its_note_names(env, tmp_path):
    env.cfg["outbox_targets"]["other"] = {"repo_path": str(tmp_path / "other")}
    epic(env, "## Split remainders\n\n- Far — away (needs: none) (project: other)\n")
    assert [p["state"] for p in parts(env)] == ["unfiled"]
    got = OA.file(env.cfg, "SPEC-0100")
    idea, = ideas(env)
    assert (idea.properties["PROJECT"], idea.properties["EPIC"]) == ("other", "none")   # no epic
    assert [(p["idea"], p["state"]) for p in parts(env)] == [(got["idea"], "not_queued")]
    assert OA.file(env.cfg, "SPEC-0100")["idea"] == got["idea"] and len(ideas(env)) == 1


def test_file_refusals(env, monkeypatch):
    epic(env, "## Split remainders\n\n- no scope here\n")
    before = spec_files(env)
    for ref, title, match in (("SPEC-0999", None, "no open order"),
                              ("SPEC-0100", "Nope", "no unfiled part titled"),
                              ("SPEC-0100", None, "malformed")):
        with pytest.raises(ValueError, match=match):
            OA.file(env.cfg, ref, title=title)
    env.spec("SPEC-0001", "accepted")
    O.add(env.cfg, "SPEC-0001", "asked")
    with pytest.raises(ValueError, match="no unfiled part"):
        OA.file(env.cfg, "SPEC-0001")
    with monkeypatch.context() as m:
        m.setattr(O, "enabled", lambda cfg: False)
        with pytest.raises(ValueError, match="tracking is off"):
            OA.file(env.cfg, "SPEC-0100")
    assert ideas(env) == [] and spec_files(env).keys() >= before.keys()


def test_file_command(env):
    epic(env)
    got = CliRunner().invoke(cli, ["order", "file", "SPEC-0100", "--title", "Print it", "--json"])
    assert got.exit_code == 0, got.output
    idea = json.loads(got.output)["idea"]
    text = CliRunner().invoke(cli, ["order", "file", "SPEC-0100", "--title", "Print it"],
                              env={"COLUMNS": "40"})
    assert text.output.splitlines() == [                  # verbatim, unwrapped
        idea, f"- {idea} — Print it — on paper (needs: none) (project: Meta-Tools)"]
    assert CliRunner().invoke(cli, ["order", "file", "SPEC-0999"]).exit_code == 1


# ---- lines to the human ----------------------------------------------------------------------

def test_one_late_line_per_episode_and_live(env, lines):
    cid, _ = stall(env)
    assert len(lines) == 1
    text, urgency = lines[0]
    assert text == (f"SPEC-0001 is late: SPEC-0001 stalled for 0 min. "
                    f"Next: {OL.ACTIONS['stalled']}") and urgency == "normal"
    assert [(m["from"], m["kind"], m["text"]) for m in mail(env)] == [("conductor", "info", text)]
    env.lease["draining"] = True                            # another reason: no new line
    assert env.reasons(17) == ["runner_restart"] and len(lines) == 1
    _human_hold(env, cid)
    env.lease["draining"] = None
    assert env.reasons(19) == ["waiting_human"]
    assert len(lines) == 2 and "waiting_human" in lines[1][0]
    env.set(cid, state="IMPLEMENTING", park=None)
    env.at(21)
    env.log(cid, "transition", **{"from": "X", "to": "Y"})
    env.raised(21)
    assert env.reasons(40) == ["stalled"] and len(lines) == 3      # a new episode
    assert "for 4 min" in lines[2][0]                              # since 21 + 15 min
    doc = O.load(env.cfg)
    doc["orders"][0]["live_at"] = env.now.isoformat()
    O._save(env.cfg, doc)
    env.raised(42)
    env.raised(44)
    assert [t for t, _ in lines[3:]] == ["SPEC-0001 is live"]


@pytest.mark.parametrize("look", [E.sync, O.tick])
def test_the_tick_and_sync_send_with_no_reader(env, lines, look):
    env.at(0)
    env.work()
    env.raised(0)
    env.at(16)
    look(env.cfg)
    assert len(lines) == 1 and len(mail(env)) == 1


@pytest.mark.parametrize("reasons, named", [
    (("stalled", "no_slot"), "stalled"),                    # the oldest
    (("stalled", "waiting_human"), "waiting_human"),        # first, though newer
])
def test_one_line_names_one_of_several_latenesses(reasons, named):
    at = T0 + dt.timedelta(minutes=30)
    parts_, state = [], {}
    for n, reason in enumerate(reasons):
        sid = f"SPEC-000{n}"
        parts_.append({"id": sid, "idea": None, "spec": sid, "node": sid, "state": "active"})
        state[sid] = {"rows": [[reason, "x"]],
                      "late": {"since": (T0 + dt.timedelta(minutes=n)).isoformat()},
                      "records": [{"key": [reason, "x"], "fired_at": at.isoformat()}]}
    order = {"ref": "SPEC-0100", "project": P, "live_at": None, "dropped": None,
             "parts": parts_, "late_state": state}
    got, = OA.due_lines({"orders": [order]}, [], at)
    assert f" {named} for " in got[2] and order["late_told"] == named


def test_a_failing_channel_breaks_nothing(env, lines, monkeypatch):
    def boom(*a, **kw):
        raise RuntimeError("x")

    with monkeypatch.context() as m:
        m.setattr(ESC, "notify", boom)
        stall(env)
    assert len(mail(env)) == 1
    monkeypatch.setattr(M, "send", boom)
    env.spec("SPEC-0002")
    cid = env.camp(sid="SPEC-0002")
    O.add(env.cfg, "SPEC-0002", "asked")
    env.raised(20)
    assert ("SPEC-0002", "stalled", cid) in env.raised(36)
    assert [t for t, _ in lines if t.startswith("SPEC-0002 is late")]


def test_notify_none_runs_nothing(env, monkeypatch):
    monkeypatch.setattr(ESC, "notify", REAL_NOTIFY)
    env.cfg.setdefault("agentic", {}).setdefault("escalations", {})["notify"] = "none"
    ran = []
    monkeypatch.setattr(ESC, "_run_notify", lambda argv: ran.append(argv))
    assert ESC._notify_argv(env.cfg, {"id": "x", "question": "y"}, "t", "normal")[1] is None
    OA.send_lines(env.cfg, [("SPEC-0001", P, "late")])
    assert ran == [] and len(mail(env)) == 1


def test_a_held_events_lock_sends_nothing(env, lines, monkeypatch):
    env.at(0)
    env.work()
    env.raised(0)

    def locked(*a, **kw):
        raise E.EventsLocked("held")

    monkeypatch.setattr(E, "append_all", locked)
    env.at(16)
    with pytest.raises(E.EventsLocked):
        O.raise_due(env.cfg)
    assert lines == [] and mail(env) == []


# ---- status and skills -----------------------------------------------------------------------

def test_status_shows_the_action(env):
    _, event = late_on(env, "runner_restart")
    late = O.status(env.cfg)["orders"][0]["parts"][0]["late"]
    assert (late["event"], late["action"], late["owns_until"]) == (event["id"], None, None)
    OA.act(env.cfg, event["id"], "draining", queue_owns=True, by="conductor")
    late = O.status(env.cfg)["orders"][0]["parts"][0]["late"]
    assert late["action"]["action"] == "draining" and late["action"]["by"] == "conductor"
    assert late["owns_until"]
    got = CliRunner().invoke(cli, ["order", "status"], env={"COLUMNS": "400"})
    assert f"event {event['id']}" in got.output and "draining (by" in got.output


def test_the_skills_say_who_does_what():
    conduct = (ROOT / "skills/nw-conduct/SKILL.md").read_text(encoding="utf-8")
    section = conduct.split("## Late orders (SPEC-0760)")[1].split("\n## ")[0]
    named = re.findall(r"^\| `(\w+)` \|", section, re.M)
    assert sorted(set(named) - {"reason"}) == sorted(OL.ACTIONS) and len(named) == len(
        set(named))
    for rule in ("red_main", "red_main_fix_opened", "close_held"):
        row = next(x for x in conduct.splitlines() if x.startswith(f"| `{rule}`"))
        assert "order_late" in row
    steward = (ROOT / "skills/nw-steward/SKILL.md").read_text(encoding="utf-8")
    assert "nw order status" in steward and "nw order act" in steward


def test_acting_changes_no_campaign_or_config(env):
    cid, event = stall(env)
    epic(env)
    state = [p for p in (S.campaign_dir(env.cfg, cid)).iterdir() if p.name == "state.json"]
    config = json.dumps(env.cfg, default=str, sort_keys=True)
    before = [p.read_bytes() for p in state]
    OA.act(env.cfg, event["id"], "x")
    OA.file(env.cfg, "SPEC-0100", title="Print it")
    env.raised(20)
    assert [p.read_bytes() for p in state] == before and before
    assert json.dumps(env.cfg, default=str, sort_keys=True) == config


def test_one_outage_event_is_the_lateness_of_every_unserved_part(env, lines, monkeypatch):
    """SPEC-0761 reports an outage once; acting on that event covers each of its parts."""
    monkeypatch.setattr(O, "_served", lambda *a, **k: False)
    monkeypatch.setattr(O, "_merged_product", lambda world, st: st.get("state") == "MERGED")
    for n in (1, 2):
        env.work(f"SPEC-000{n}", "MERGED", status="done",
                 close={"merged_sha": f"{n}" * 40, "merged_at": T0.isoformat()})
    monkeypatch.setattr(O, "_is_open", lambda order: True)
    env.raised(0)
    env.raised(16)
    [event] = events(env, "order_late")
    assert event["data"]["parts"] == 2
    assert [text for text, _ in lines if "is late" in text] == [lines[-1][0]]
    env.at(27)
    assert [r["event"] for r in OA.unacted(env.cfg, env.now)] == [event["id"]]
    OA.act(env.cfg, event["id"], "restarted the server")
    assert OA.unacted(env.cfg, env.now) == []
    acted = [r["actions"] for o in O.load(env.cfg)["orders"]
             for _, _, r in OL.latenesses(o)]
    assert len(acted) == 2 and all(acted)
