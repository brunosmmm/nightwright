"""SPEC-0630: `nw queue escalate --defer` defers a parked campaign to the human: a human-only
escalation with default options, answered through the SPEC-0235 flow. Nothing real is notified."""
import datetime as dt
import pathlib

import pytest
from click.testing import CliRunner

from fixtures import dashboard_data as F
from nightwright.agentic import escalations as ESC
from nightwright.agentic import mailbox as M
from nightwright.agentic import queue as Q
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import answers as ANS
from nightwright.agentic.dashboard import auth as AUTH
from nightwright.agentic.dashboard import inbox as IB
from nightwright.cli import cli

pytestmark = pytest.mark.fast

CID = "SPEC-0900-20261110-aaaa"
OTHER = "SPEC-0901-20261110-bbbb"
IDS = ["conformance_reviewer#0", "conformance_reviewer#1", "conformance_reviewer#ac0"]
ROOT = pathlib.Path(__file__).resolve().parents[1]


class _Done:
    returncode, stdout, stderr = 0, "", ""


@pytest.fixture(autouse=True)
def calls(monkeypatch):
    seen = []
    monkeypatch.setattr(ESC, "_run_notify", lambda argv: seen.append(list(argv)) or _Done())
    monkeypatch.setattr("shutil.which", lambda name: "/usr/bin/notify-send")
    monkeypatch.delenv("NW_MAILBOX_ADDR", raising=False)
    return seen


def _cfg(tmp_path):
    return {"data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "config"),
            "agentic": {"lease_ttl_s": 120}, "outbox_targets": {}, "specs_dir": str(tmp_path)}


def _camp(cfg, state="PARKED", cid=CID, reason="loop_exhausted", resume_to="IMPLEMENTING",
          park=None, review=True, **over):
    st = {"id": cid, "spec_id": cid[:9], "project": "Meta-Tools", "profile": "balanced",
          "state": state, "repo": {"base": "main"}, "park": None,
          "counters": {"loops": 3, "runs": 9, "parks": 1},
          "cost": {"total_usd": 0.0, "cap_usd": 10.0}}
    if state == "PARKED":
        st["park"] = {"reason": reason, "detail": "3 of 3 loops used", "since": S.now_iso(),
                      "resume_to": resume_to, **(park or {})}
    if review:
        st["last_review"] = F.review()
    st.update(over)
    S.create_campaign(cfg, st)
    return cid


def _plan(cfg, cid=CID, **kw):
    kw.setdefault("question", "Ship it?")
    kw.setdefault("defer", True)
    return ESC.plan_escalate(cfg, cid, **kw)


def _defer(cfg, cid=CID, **kw):
    return ESC.apply_escalate(cfg, _plan(cfg, cid, **kw))


def _nw(cfg, monkeypatch, *args, code=0):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    r = CliRunner().invoke(cli, list(args))
    assert r.exit_code == code, r.output
    return r.output


def _web(cfg, esc_id, body):
    """The dashboard's two calls: plan, then answer with the plan token."""
    who, csrf = ANS.Identity("local", None, None), AUTH.Csrf()
    planned = ANS.plan(cfg, esc_id, body, who, csrf)
    done = ANS.answer(cfg, esc_id, {**body, "plan_token": planned["plan_token"]}, who, csrf)
    return planned, done


def test_replay_idea_1160(tmp_path, monkeypatch, calls):
    cfg = _cfg(tmp_path)
    _camp(cfg)
    _camp(cfg, cid=OTHER)
    out = _nw(cfg, monkeypatch, "queue", "escalate", CID, "--defer", "--question", "Ship it?",
              "--from", "steward:Meta-Tools", "--yes")
    assert "ESC-0001 opened" in out
    [rec] = ESC.list_all(cfg)
    assert (rec["kind"], rec["topic"], rec["status"]) == ("deferral", "scope", "open")
    st = S.read_state(cfg, CID)
    assert (st["state"], st["park"]["reason"]) == ("PARKED", "human_decision")
    assert st["park"]["escalated_from"] == "loop_exhausted" and "auto" not in st["park"]
    assert rec["mail_id"].startswith("human:") and M.read_inbox(cfg, "human")
    assert calls, "the notification command ran"
    [entry] = IB.build_inbox(cfg, [])["escalations"]
    assert entry["id"] == "ESC-0001" and entry["answerable"]
    assert [o["n"] for o in entry["options"]] == [1, 2, 3]

    _nw(cfg, monkeypatch, "escalations", "answer", "ESC-0001", "--choose", "1", "--yes")
    done = ESC.read(cfg, "ESC-0001")
    assert done["status"] == "answered" and done["answer"]["kind"] == "choose"
    assert S.read_state(cfg, CID)["state"] == "PARKED"          # the conductor's to apply
    Q.apply_resume(cfg, Q.plan_resume(cfg, CID, to="IMPLEMENTING", reset_loops=True))
    assert S.read_state(cfg, CID)["state"] != "PARKED"

    second = _defer(cfg, OTHER)
    _, done = _web(cfg, second["id"], {"form": "choose", "choose": 3})
    assert done["record"]["answer"]["kind"] == "choose"
    assert done["record"]["answer"]["label"] == "Abandon the campaign"
    Q.apply_abandon(cfg, Q.plan_abandon(cfg, OTHER))
    assert S.read_state(cfg, OTHER)["state"] == "ABANDONED"


@pytest.mark.parametrize("reason,resume_to,target,suffix", [
    ("loop_exhausted", "IMPLEMENTING", "IMPLEMENTING", ", reset the loop counter"),
    ("cost_cap", "REVIEWING", "REVIEWING", ", raise the cost cap to $15.00"),
    ("diverging_rework", "IMPLEMENTING", "SPEC_WRITING", ""),
    ("round_budget", "IMPLEMENTING", "SPEC_WRITING", ""),
    ("spec_status", "IMPLEMENTING", "CLOSING", ""),
    ("gates_failed", None, "IMPLEMENTING", ""),
])
def test_defer_default_options(tmp_path, reason, resume_to, target, suffix):
    cfg = _cfg(tmp_path)
    _camp(cfg, reason=reason, resume_to=resume_to)
    plan = _plan(cfg, facts=["the steward's fact"])
    again, ship, abandon = plan["options"]
    assert again == {"n": 1, "label": f"One more try: resume --to {target} with the open "
                                      f"findings as the brief{suffix}"}
    assert ship["waive"] == IDS and ship["label"] == (
        f"Ship with follow-ups: waive the 3 open findings ({', '.join(IDS)}), file them as "
        f"follow-ups and review again, including 1 unmet acceptance criteria")
    assert abandon == {"n": 3, "label": "Abandon the campaign"}
    assert plan["facts"][0] == f"parked {reason}: 3 of 3 loops used"
    assert plan["facts"][1] == "conformance_reviewer#0: major: Wrong order"
    assert plan["facts"][-1] == "the steward's fact"
    assert ESC.list_all(cfg) == []                              # a plan writes nothing


def test_defer_options_need_findings_and_a_campaign_that_is_not_a_merge(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _camp(cfg, review=False)
    _camp(cfg, cid=OTHER, kind="merge", resume_to="CLOSING")
    for cid in (CID, OTHER):
        labels = [o["label"] for o in _plan(cfg, cid)["options"]]
        assert len(labels) == 2 and labels[1] == "Abandon the campaign"

    def refuse(*a, **kw):
        raise ValueError("cannot be planned")

    third = _camp(cfg, cid="SPEC-0902-20261110-cccc")
    monkeypatch.setattr(ESC, "_plan_override", refuse)
    assert len(_plan(cfg, third)["options"]) == 2


@pytest.mark.parametrize("unreadable", ["unknown profile", "raises"])
def test_defer_with_an_unreadable_review(tmp_path, monkeypatch, unreadable):
    cfg = _cfg(tmp_path)
    if unreadable == "raises":
        def refuse(*a, **kw):
            raise ValueError("cannot be read")

        _camp(cfg)
        monkeypatch.setattr(ESC, "answerable_findings", refuse)
    else:
        _camp(cfg, profile="no-such-profile")
    rec = _defer(cfg, facts=["the steward's fact"])
    assert [o["label"].split(":")[0] for o in rec["options"]] == \
        ["One more try", "Abandon the campaign"]
    assert rec["facts"] == ["parked loop_exhausted: 3 of 3 loops used", "the steward's fact"]


def test_defer_cuts_a_long_park_detail(tmp_path):
    cfg = _cfg(tmp_path)
    _camp(cfg, park={"detail": "x" * 1000})
    assert _plan(cfg)["facts"][0] == f"parked loop_exhausted: {'x' * 300}…"


def test_defer_explicit_options_and_capped_facts(tmp_path):
    cfg = _cfg(tmp_path)
    review = F.review()
    verdict = review["verdicts"][F.REVIEWER]
    verdict["findings"] = [{"severity": "major", "title": f"T{i}", "files": []}
                           for i in range(12)]
    _camp(cfg, last_review=review)
    plan = _plan(cfg, options=["yes", "no"], recommend=2)
    assert plan["options"] == [{"n": 1, "label": "yes"}, {"n": 2, "label": "no"}]
    assert plan["recommendation"] == 2
    assert len(plan["facts"]) == 12 and plan["facts"][-1] == "and 3 more findings"
    # every waived finding is a fact when the follow-up option is offered
    assert len(_plan(cfg)["facts"]) == 14
    with pytest.raises(ValueError, match="not an option"):
        _plan(cfg, recommend=4)


def test_defer_refusals_and_single_open_record(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _camp(cfg)
    _camp(cfg, state="IMPLEMENTING", cid=OTHER)
    with pytest.raises(ValueError, match="needs a campaign"):
        _plan(cfg, None)
    with pytest.raises(ValueError, match="not PARKED"):
        _plan(cfg, OTHER)
    for topic in ("recovery", "judgment"):
        with pytest.raises(ValueError, match="can time out"):
            _plan(cfg, topic=topic)
    assert ESC.list_all(cfg) == []

    first = _defer(cfg)
    before = S.read_state(cfg, CID)
    out = _nw(cfg, monkeypatch, "queue", "escalate", CID, "--defer", "--question", "Again?",
              "--yes", code=1)
    assert first["id"] in out and "use that record" in out
    assert len(ESC.list_all(cfg)) == 1 and S.read_state(cfg, CID) == before

    # parked human_decision with a withdrawn, then an answered record: allowed, origin kept
    ESC.withdraw(cfg, first["id"], "moot", "human")
    if S.read_state(cfg, CID)["state"] != "PARKED":
        pytest.fail("the withdrawal moved the campaign")
    second = _defer(cfg)
    ESC.apply_answer(cfg, ESC.plan_answer(cfg, second["id"], text="later"))
    third = _defer(cfg)
    assert third["park"]["escalated_from"] == "loop_exhausted"
    assert third["options"][0]["label"].endswith(", reset the loop counter")


def test_defer_never_auto_applied(tmp_path):
    cfg = _cfg(tmp_path)
    _camp(cfg)
    rec = _defer(cfg, recommend=1)
    assert rec["recommendation"] == 1 and rec["auto"]["eligible"] is False
    later = dt.datetime.now().astimezone() + dt.timedelta(days=60)
    assert ESC.timeouts_due(cfg, later) == []
    with pytest.raises(ValueError, match="not eligible"):
        ESC.plan_answer(cfg, rec["id"], auto=True, by="conductor", now=later)


@pytest.mark.parametrize("surface", ["cli", "dashboard"])
def test_ship_with_follow_ups_answer_stores_waivers(tmp_path, monkeypatch, surface):
    cfg = _cfg(tmp_path)
    _camp(cfg)
    rec = _defer(cfg)
    reason = f"human chose ship with follow-ups on {rec['id']}"
    if surface == "cli":
        _nw(cfg, monkeypatch, "escalations", "answer", rec["id"], "--choose", "2", "--yes")
    else:
        planned, _ = _web(cfg, rec["id"], {"form": "choose", "choose": 2})
        assert [w["id"] for w in planned["plan"]["override"]["waive"]] == IDS
        assert planned["effect"] == IB.EFFECTS["override"]
    done = ESC.read(cfg, rec["id"])
    ans = done["answer"]
    assert done["status"] == "answered"
    assert (ans["kind"], ans["choice"], ans["waive"], ans["reason"]) == \
        ("override", 2, IDS, reason)
    assert ans["label"] == rec["options"][1]["label"]
    stored = S.read_state(cfg, CID)["human_overrides"]
    assert [w["id"] for w in stored["waive"]] == IDS and stored["attest"] == []
    assert {w["escalation"] for w in stored["waive"]} == {rec["id"]}


def test_ship_with_follow_ups_reason_is_the_note(tmp_path):
    cfg = _cfg(tmp_path)
    _camp(cfg)
    rec = _defer(cfg)
    plan = ESC.plan_answer(cfg, rec["id"], choose="2", note="good enough for now")
    assert plan["answer"]["reason"] == "good enough for now"


def _rereview(cfg, findings) -> None:
    """Replace the stored review's findings after the deferral listed them."""
    st = S.read_state(cfg, CID)
    st["last_review"]["verdicts"][F.REVIEWER]["findings"] = findings
    S.write_state(cfg, CID, st)


def test_ship_with_follow_ups_waives_only_the_listed_findings(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _camp(cfg)
    rec = _defer(cfg)
    listed = F.review()["verdicts"][F.REVIEWER]["findings"]
    _rereview(cfg, [*listed, {"severity": "major", "title": "Found later", "files": []}])
    now = ESC.answerable_findings(cfg, S.read_state(cfg, CID))
    assert "conformance_reviewer#2" in [f["id"] for f in now]     # the review did grow
    _nw(cfg, monkeypatch, "escalations", "answer", rec["id"], "--choose", "2", "--yes")
    assert ESC.read(cfg, rec["id"])["answer"]["waive"] == IDS
    assert [w["id"] for w in S.read_state(cfg, CID)["human_overrides"]["waive"]] == IDS


def test_ship_with_follow_ups_refused_when_a_listed_finding_is_gone(tmp_path, monkeypatch):
    cfg = _cfg(tmp_path)
    _camp(cfg)
    rec = _defer(cfg)
    _rereview(cfg, F.review()["verdicts"][F.REVIEWER]["findings"][:1])
    before = S.read_state(cfg, CID)
    out = _nw(cfg, monkeypatch, "escalations", "answer", rec["id"], "--choose", "2", "--yes",
              code=1)
    assert "conformance_reviewer#1" in out and "is not a finding" in out
    assert ESC.read(cfg, rec["id"])["status"] == "open"
    assert S.read_state(cfg, CID) == before and "human_overrides" not in before


def test_skills_name_the_defer_command():
    steward = (ROOT / "skills/nw-steward/SKILL.md").read_text(encoding="utf-8")
    conduct = (ROOT / "skills/nw-conduct/SKILL.md").read_text(encoding="utf-8")
    assert "nw queue escalate <cid> --defer" in steward
    assert "--from steward:<P> --yes" in steward
    text = " ".join(steward.split())
    assert "**first** (this queue write is yours" in text
    assert ('nw escalations answer <id> --choose <n> --human-said "…" --by steward:<P> --yes'
            in text)                                          # SPEC-0704
    assert '"Human away" leaves that record open' in text
    assert "answered only with the human's own words" in text
    assert "nw queue escalate <campaign> --defer" in conduct
    assert "do not record a `wait`" in " ".join(conduct.split())
