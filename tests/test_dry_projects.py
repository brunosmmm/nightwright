"""SPEC-0901: tell the steward, then the human, when one project's queue runs dry. `now` is the
fake clock; minutes count from `T0`."""
import datetime as dt
import json
import re
import shutil
import subprocess
import sys
from pathlib import Path

import pytest
from click.testing import CliRunner

from nightwright import idea_origin as IO
from nightwright import org_write as OW
from nightwright.agentic import dry_projects as DP
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as E
from nightwright.agentic import mailbox as MB
from nightwright.agentic import queue as Q
from nightwright.agentic import runner as R
from nightwright.agentic import store
from nightwright.agentic import suggest as SG
from nightwright.agentic.dashboard import snapshot as SN
from nightwright.cli import cli

pytestmark = pytest.mark.fast

ROOT = Path(__file__).resolve().parent.parent
STATIC = ROOT / "src" / "nightwright" / "agentic" / "dashboard" / "static"
NEEDS_NODE = pytest.mark.skipif(not shutil.which("node"), reason="needs node")
P = "boardwright"
STEWARD = f"steward:{P}"
T0 = dt.datetime.now().astimezone().replace(microsecond=0)


def at(minutes):
    return T0 + dt.timedelta(minutes=minutes)


def iso(when):
    return when.isoformat(timespec="seconds")


@pytest.fixture(autouse=True)
def fresh_log():
    DP._logged.clear()


@pytest.fixture
def cfg(tmp_path):
    specs = tmp_path / "repo" / "docs" / "specs"
    for d in (specs, tmp_path / "org", tmp_path / "data", tmp_path / "cfg"):
        d.mkdir(parents=True)
    (tmp_path / "repo" / "src" / "nightwright").mkdir(parents=True)   # it passes as a checkout
    (tmp_path / "repo" / "pyproject.toml").write_text("[project]\nname='nw'\n")
    return {
        "org_files": [str(tmp_path / "org")], "org_todo_keywords": ["TODO", "|", "DONE"],
        "org_idea_keywords": ["IDEA", "INCUBATE", "SPECCED", "|", "PROMOTED", "DROPPED", "DONE"],
        "org_capture_file": str(tmp_path / "org" / "inbox.org"),
        "org_ideas_file": str(tmp_path / "org" / "ideas.org"),
        "data_dir": str(tmp_path / "data"), "config_dir": str(tmp_path / "cfg"),
        "specs_dir": str(specs), "nw_checkout": str(tmp_path / "repo"),
        "outbox_dir": str(tmp_path / "outbox"), "outbox_targets": {P: {}, "gizmo": {}},
        "agentic": {"default_profile": "balanced", "profiles": {"balanced": {"slots": 1}}},
    }


def campaign(cfg, cid="c1", project=P, state="MERGED", updated=None, **extra):
    path = store.campaigns_dir(cfg) / cid / "state.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    stamp = iso(updated or at(-24 * 60))
    store._atomic_write(path, json.dumps({"id": cid, "project": project, "state": state,
                                          "spec_id": None, "created_at": stamp,
                                          "updated_at": stamp, **extra}))


def idea(cfg, title="Make it faster", project=P, **kw):
    return OW.add_idea(cfg, title, project=project, **kw)[2]


def spec(cfg, num="0001", status="accepted", extra=""):
    path = Path(cfg["specs_dir"]) / f"{num}-s.md"
    path.write_text(f"---\nid: SPEC-{num}\ntitle: \"Spec {num}\"\nstatus: {status}\n"
                    f"created: 2026-10-01\n{extra}---\n\n## Decision\n\nDo it.\n")
    return path


def outbound(cfg, sid="BOAR-0001", project=P, extra=""):
    path = Path(cfg["outbox_dir"]) / project / f"{sid}-s.md"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"---\nid: {sid}\ntitle: \"Out {sid}\"\nstatus: accepted\n"
                    f"created: {T0:%Y-%m-%d}\n{extra}---\n\n## Decision\n\nDo it.\n")    # not before its idea
    return path


@pytest.fixture
def dry(cfg):
    """The reported case: merged work, an open idea, nothing queued."""
    campaign(cfg)
    idea(cfg)
    return cfg


def tick(cfg, minutes):
    DP.on_tick(cfg, now=at(minutes))


def mails(cfg, to=STEWARD):
    return MB.read_inbox(cfg, to)


def sent(cfg):
    return len(mails(cfg)), len(mails(cfg, "human"))


def period(cfg, project=P):
    return DP.load(cfg)["periods"].get(project)


def escalation(cfg, created, *, num=1, project=P, status="open", campaign_id=None):
    d = ESC.escalations_dir(cfg)
    d.mkdir(parents=True, exist_ok=True)
    rec = {"schema": ESC.SCHEMA, "id": f"ESC-{num:04d}", "project": project,
           "campaign": campaign_id, "status": status, "created": iso(at(created)),
           "question": "What next?", "options": [], "by": f"steward:{P}"}
    (d / f"ESC-{num:04d}.json").write_text(json.dumps(rec))


def journal(cfg):
    path = Q.runner_journal_path(cfg)
    rows = [json.loads(line) for line in path.read_text().splitlines()] if path.exists() else []
    return [r["error"] for r in rows if r["kind"] == "dry_failed"]


# ---- the steward mail -------------------------------------------------------------------------

def test_one_steward_mail_after_after_min_while_other_projects_fill_the_slots(dry):
    campaign(dry, "g1", project="gizmo", state="IMPLEMENTING", slot=True)
    campaign(dry, "g2", project="gizmo", state="QUEUED")
    assert Q.slot_counts(dry, store.list_campaigns(dry))["free"] == 0
    tick(dry, 0)
    assert period(dry)["since"] == iso(at(0))
    tick(dry, 29)
    assert sent(dry) == (0, 0)
    tick(dry, 30)
    for minute in (31, 45, 200, 2000):
        tick(dry, minute)
    assert len(mails(dry)) == 1
    mail = mails(dry)[0]
    assert (mail["from"], mail["kind"], mail["needs_reply"]) == ("conductor", "info", False)
    assert f"{P} is idle since {at(0):%Y-%m-%d %H:%M}" in mail["text"]
    assert "Nothing is queued by itself; see nw-steward, When the queue is empty." in mail["text"]
    assert f"nw queue suggest --project {P}" in mail["text"]
    assert DP.load(dry)["periods"].keys() == {P}            # gizmo is busy


def test_after_min_is_the_users_setting(dry):
    dry["agentic"]["dry"] = {"after_min": 5}
    tick(dry, 0)
    tick(dry, 4)
    assert sent(dry) == (0, 0)
    tick(dry, 5)
    assert len(mails(dry)) == 1


def test_after_min_zero_sends_nothing_and_drops_the_periods(dry):
    tick(dry, 0)
    DP.set_quiet(dry, "gizmo", by="human")
    dry["agentic"]["dry"] = {"after_min": 0}
    for minute in (1, 100):
        tick(dry, minute)
    assert sent(dry) == (0, 0)
    assert DP.load(dry)["periods"] == {} and set(DP.load(dry)["quiet"]) == {"gizmo"}


def test_after_min_zero_from_the_start_writes_no_store(dry):
    dry["agentic"]["dry"] = {"after_min": 0}
    tick(dry, 0)
    assert not DP.store_path(dry).exists() and sent(dry) == (0, 0)


@pytest.mark.parametrize("raw", [{"after_min": -1, "human_after_min": "soon"},
                                 {"after_min": True, "human_after_min": float("nan")}, "nonsense"])
def test_an_invalid_setting_is_the_default_and_logged_once(dry, raw):
    dry["agentic"]["dry"] = raw
    values, problems = DP.settings_for(dry)
    assert values == {"after_min": 30, "human_after_min": 30} and problems
    for minute in (0, 29):
        tick(dry, minute)
    assert sent(dry) == (0, 0)
    tick(dry, 30)
    assert len(mails(dry)) == 1
    assert sorted(journal(dry)) == sorted(problems)


# ---- the conditions of a dry project ----------------------------------------------------------

def _queued(cfg):
    campaign(cfg, "c2", state="QUEUED")


def _running(cfg):
    campaign(cfg, "c2", state="IMPLEMENTING")


def _parked(cfg):
    campaign(cfg, "c2", state="PARKED")


def _old(cfg):
    campaign(cfg, updated=at(-31 * 24 * 60))


def _quiet(cfg):
    DP.set_quiet(cfg, P, by="human", reason="paused")


def _no_work(cfg):
    path = Path(cfg["org_ideas_file"])
    path.write_text(path.read_text().split("\n", 1)[0] + "\n")        # the #+TODO line only


def _only_follow_ups(cfg):
    _no_work(cfg)
    for n, origin in enumerate((IO.postmerge_check("c1", "AC1"), IO.review_leftover("nwfu:abc"))):
        idea(cfg, f"generated {n}", origin=origin)


def _only_abandoned(cfg):
    ref = Q._ideas(cfg)[0].properties["ID"]
    campaign(cfg, "c2", state="ABANDONED", idea={"id": ref})


FALSE = [_queued, _running, _parked, _old, _quiet, _no_work, _only_follow_ups, _only_abandoned]


@pytest.mark.parametrize("make_false", FALSE, ids=lambda f: f.__name__.strip("_"))
def test_no_period_starts_when_a_condition_is_false(dry, make_false):
    make_false(dry)
    tick(dry, 0)
    tick(dry, 100)
    assert period(dry) is None and sent(dry) == (0, 0)


@pytest.mark.parametrize("make_false", FALSE, ids=lambda f: f.__name__.strip("_"))
def test_a_running_period_ends_when_a_condition_turns_false(dry, make_false):
    tick(dry, 0)
    assert period(dry)
    make_false(dry)
    tick(dry, 30)
    assert period(dry) is None and sent(dry) == (0, 0)


def test_a_project_without_any_campaign_is_not_judged(cfg):
    idea(cfg)
    tick(cfg, 0)
    assert DP.load(cfg)["periods"] == {}


def test_a_campaign_without_a_project_is_the_internal_one(cfg):
    campaign(cfg, project=None)
    spec(cfg)
    tick(cfg, 0)
    assert set(DP.load(cfg)["periods"]) == {Q.INTERNAL_PROJECT}


@pytest.mark.parametrize("extra", ["", "depends_on: [SPEC-0999]\n"], ids=["ready", "blocked"])
def test_an_accepted_spec_is_work_left_also_when_blocked(cfg, extra):
    campaign(cfg)
    outbound(cfg, extra=extra)
    tick(cfg, 0)
    assert period(cfg)


def test_an_idea_with_an_open_question_is_work_left(dry):
    from nightwright import explore as EX
    ref = Q._ideas(dry)[0].properties["ID"]
    EX.add_question(dry, ref, "which one?")
    tick(dry, 0)
    assert period(dry)


def test_a_draft_spec_is_not_work_left(cfg):
    campaign(cfg, project=Q.INTERNAL_PROJECT)
    spec(cfg, status="draft")
    tick(cfg, 0)
    assert DP.load(cfg)["periods"] == {}


def test_a_spec_of_a_follow_up_idea_is_not_work_left(cfg):
    campaign(cfg)
    number = idea(cfg, "leftover", origin=IO.review_leftover("nwfu:abc"), state="SPECCED",
                  extra_props=(("SPEC", "BOAR-0001"),))
    outbound(cfg, extra=f"source_idea: {number}\n")
    tick(cfg, 0)
    assert period(cfg) is None


# ---- escalations ------------------------------------------------------------------------------

@pytest.mark.parametrize("by_campaign", [False, True], ids=["project", "campaign"])
def test_no_period_starts_while_an_escalation_is_open(dry, by_campaign):
    if by_campaign:
        campaign(dry, "c2", state="ABANDONED",
                 park_requested={"reason": "human_decision"})
        escalation(dry, -5, project=None, campaign_id="c2")
    else:
        escalation(dry, -5)
    tick(dry, 0)
    tick(dry, 100)
    assert period(dry) is None and sent(dry) == (0, 0)


def test_another_projects_escalation_does_not_count(dry):
    escalation(dry, -5, project="gizmo")
    tick(dry, 0)
    assert period(dry)


def test_an_escalation_opened_later_keeps_the_period_and_holds_the_mail(dry):
    tick(dry, 0)
    escalation(dry, 10)
    for minute in (30, 100):
        tick(dry, minute)
    assert period(dry)["since"] == iso(at(0)) and sent(dry) == (0, 0)


def test_one_closed_before_the_steward_mail_only_delays_it(dry):
    tick(dry, 0)
    escalation(dry, 10)
    tick(dry, 40)
    escalation(dry, 10, status="answered")
    tick(dry, 41)
    assert len(mails(dry)) == 1 and len(mails(dry, "human")) == 1
    assert period(dry)["asked"] is False


@pytest.mark.parametrize("seen_open", [True, False], ids=["seen-open", "between-evaluations"])
def test_an_answered_steward_escalation_sends_nothing_again(dry, seen_open):
    with E.reader_lock(dry, f"mailbox:{STEWARD}"):
        tick(dry, 0)
        tick(dry, 30)
        if seen_open:
            escalation(dry, 35)
            tick(dry, 36)
        escalation(dry, 35, status="answered")          # nothing was queued
        for minute in (37, 61, 90, 3000, 20000):
            tick(dry, minute)
    assert sent(dry) == (1, 0)
    assert period(dry)["asked"] is True and period(dry)["since"] == iso(at(0))


def test_an_open_one_after_the_mail_holds_everything(dry):
    with E.reader_lock(dry, f"mailbox:{STEWARD}"):
        tick(dry, 0)
        tick(dry, 30)
        escalation(dry, 31)
        for minute in (60, 500):
            tick(dry, minute)
    assert sent(dry) == (1, 0)


# ---- the human notice -------------------------------------------------------------------------

def test_with_a_listening_steward_the_human_hears_after_the_wait(dry):
    with E.reader_lock(dry, f"mailbox:{STEWARD}"):
        tick(dry, 0)
        tick(dry, 30)
        assert period(dry)["listening"] is True
        tick(dry, 59)
        assert sent(dry) == (1, 0)
    for minute in (60, 61, 500):                    # the stored flag, not the lock now
        tick(dry, minute)
    assert sent(dry) == (1, 1)
    mail = mails(dry, "human")[0]
    assert (mail["from"], mail["kind"], mail["needs_reply"]) == ("conductor", "info", False)
    assert "noticed" not in mail
    assert f"{P} is idle since {at(0):%Y-%m-%d %H:%M}: nothing is queued and there is open work" \
        in mail["text"]
    assert "A steward was listening" in mail["text"]
    assert f"nw queue suggest --project {P}" in mail["text"]
    assert ESC.list_all(dry) == []


def test_no_human_mail_when_the_period_ended_first(dry):
    with E.reader_lock(dry, f"mailbox:{STEWARD}"):
        tick(dry, 0)
        tick(dry, 30)
        _queued(dry)
        tick(dry, 45)
        assert period(dry) is None
        tick(dry, 60)
    assert sent(dry) == (1, 0)


def test_no_listening_steward_both_mails_go_at_once(dry):
    tick(dry, 0)
    tick(dry, 30)
    assert sent(dry) == (1, 1)
    assert period(dry)["listening"] is False
    assert "No steward was listening" in mails(dry, "human")[0]["text"]
    assert "noticed" not in mails(dry, "human")[0]


def test_human_after_min_zero_sends_both_in_one_evaluation(dry):
    dry["agentic"]["dry"] = {"human_after_min": 0}
    with E.reader_lock(dry, f"mailbox:{STEWARD}"):
        tick(dry, 0)
        tick(dry, 30)
    assert sent(dry) == (1, 1)


def test_a_project_without_a_steward_address_tells_the_human_at_once(cfg):
    campaign(cfg, project="unlisted")
    idea(cfg, project="unlisted")
    tick(cfg, 0)
    tick(cfg, 30)
    assert len(mails(cfg, "human")) == 1
    got = period(cfg, "unlisted")
    assert got["steward_at"] == iso(at(30)) and got["listening"] is False
    assert not list(MB.mailbox_dir(cfg).glob("*unlisted*"))


def test_a_fresh_process_sends_nothing_more(dry):
    tick(dry, 0)
    tick(dry, 30)
    code = ("import datetime, json, sys\n"
            "from nightwright.agentic import dry_projects as DP\n"
            "cfg = json.loads(sys.argv[1])\n"
            "for when in sys.argv[2:]:\n"
            "    DP.on_tick(cfg, now=datetime.datetime.fromisoformat(when))\n")
    subprocess.run([sys.executable, "-c", code, json.dumps(dry), iso(at(31)), iso(at(400))],
                   check=True)
    assert sent(dry) == (1, 1)
    assert DP.load(dry)["evaluated_at"] == iso(at(400))


def test_a_second_dry_period_sends_again(dry):
    tick(dry, 0)
    tick(dry, 30)
    _queued(dry)
    tick(dry, 40)
    assert period(dry) is None
    campaign(dry, "c2", state="MERGED")
    tick(dry, 50)
    tick(dry, 79)
    assert sent(dry) == (1, 1)
    tick(dry, 80)
    tick(dry, 200)
    assert sent(dry) == (2, 2)


def test_a_failed_send_is_retried(dry, monkeypatch):
    send, failing = MB.send, {STEWARD}

    def flaky(cfg, **kw):
        if kw["to"] in failing:
            raise OSError("disk full")
        return send(cfg, **kw)

    monkeypatch.setattr(MB, "send", flaky)
    tick(dry, 0)
    tick(dry, 30)
    assert sent(dry) == (0, 0) and period(dry)["steward_at"] is None
    failing.clear()
    failing.add("human")
    tick(dry, 31)
    assert sent(dry) == (1, 0) and period(dry)["human_at"] is None
    failing.clear()
    tick(dry, 32)
    assert sent(dry) == (1, 1)
    assert any("disk full" in e for e in journal(dry))


# ---- suggestions in the steward mail ----------------------------------------------------------

def test_the_mail_lists_up_to_five_suggestions(dry, monkeypatch):
    entries = [{"key": f"IDEA-{n}", "title": f"title {n}", "action": "close" if n == 2 else "work"}
               for n in range(1, 8)]
    asked = []
    monkeypatch.setattr(SG, "view", lambda cfg, project=None, now=None:
                        asked.append(project) or {"suggestions": entries})
    tick(dry, 0)
    tick(dry, 30)
    lines = mails(dry)[0]["text"].splitlines()
    assert asked == [P]
    assert [line for line in lines if line.startswith("- ")] == [
        "- IDEA-1  title 1", "- IDEA-2  title 2 (close)", "- IDEA-3  title 3",
        "- IDEA-4  title 4", "- IDEA-5  title 5"]


def _none(cfg, project=None, now=None):
    return {"suggestions": []}


def _raises(cfg, project=None, now=None):
    raise RuntimeError("boom")


@pytest.mark.parametrize("view", [_none, _raises], ids=["none", "raises"])
def test_the_mail_goes_without_a_list(dry, monkeypatch, view):
    monkeypatch.setattr(SG, "view", view)
    tick(dry, 0)
    tick(dry, 30)
    text = mails(dry)[0]["text"]
    assert "Work suggestions" not in text and f"nw queue suggest --project {P}" in text


def test_no_model_call_and_nothing_queued(dry, monkeypatch):
    def refuse(*a, **kw):
        raise AssertionError("must not be called")

    for runner in (R.ClaudeRunner, R.CursorRunner, R.PiRunner, R.RemoteRunner):
        monkeypatch.setattr(runner, "run", refuse)
    for name in ("apply_add", "apply_add_idea", "apply_add_batch"):
        monkeypatch.setattr(Q, name, refuse)
    before = sorted(p.name for p in store.campaigns_dir(dry).iterdir())
    tick(dry, 0)
    tick(dry, 30)
    assert sent(dry) == (1, 1) and journal(dry) == []
    assert sorted(p.name for p in store.campaigns_dir(dry).iterdir()) == before
    assert ESC.list_all(dry) == []


# ---- reading and the store --------------------------------------------------------------------

def _bad_campaign(cfg, monkeypatch):
    path = store.campaigns_dir(cfg) / "c9" / "state.json"
    path.parent.mkdir(parents=True)
    path.write_text("{torn")
    return lambda: path.unlink()


def _bad_spec(cfg, monkeypatch):
    path = Path(cfg["specs_dir"]) / "0009-s.md"
    path.mkdir()                                        # reading it is an OSError
    return path.rmdir


def _bad_ideas(cfg, monkeypatch):
    def unreadable(cfg):
        raise OSError("ideas file")

    real = Q._ideas
    monkeypatch.setattr(Q, "_ideas", unreadable)
    return lambda: monkeypatch.setattr(Q, "_ideas", real)


def _bad_escalation(cfg, monkeypatch):
    path = ESC.escalations_dir(cfg) / "ESC-0009.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("{torn")
    return path.unlink


@pytest.mark.parametrize("break_", [_bad_campaign, _bad_spec, _bad_ideas, _bad_escalation],
                         ids=lambda f: f.__name__.strip("_"))
def test_a_source_that_cannot_be_read_changes_and_sends_nothing(dry, monkeypatch, break_):
    tick(dry, 0)
    stored = DP.load(dry)["periods"]
    mend = break_(dry, monkeypatch)
    tick(dry, 30)
    assert DP.load(dry)["periods"] == stored and sent(dry) == (0, 0)
    assert len(journal(dry)) == 1
    mend()
    tick(dry, 31)
    assert len(mails(dry)) == 1 and DP.load(dry)["periods"][P]["since"] == iso(at(0))


@pytest.mark.parametrize("content", ["{torn", "[]", '{"schema": "nw.dry.v1"}',
                                     '{"schema": "nw.dry.v1", "quiet": {}, "periods": {"a": {}}}'])
def test_an_unreadable_store_is_logged_and_left_alone(dry, content):
    DP.store_path(dry).write_text(content)
    tick(dry, 100)
    assert DP.store_path(dry).read_text() == content and sent(dry) == (0, 0)
    assert "unreadable" in journal(dry)[0]


def test_it_evaluates_at_most_once_a_minute(dry):
    tick(dry, 0)
    _queued(dry)
    tick(dry, 0.9)
    assert period(dry)
    tick(dry, 1)
    assert period(dry) is None


def test_a_pass_held_elsewhere_is_skipped(dry):
    from nightwright.agentic import metered as M
    with M.flock(dry, DP.LOCK):
        tick(dry, 0)
    assert not DP.store_path(dry).exists()


def test_on_tick_never_raises(dry, monkeypatch):
    monkeypatch.setattr(DP, "_pass", lambda *a: 1 / 0)
    tick(dry, 0)
    tick(dry, 1)
    assert len(journal(dry)) == 1 and "ZeroDivisionError" in journal(dry)[0]


def test_the_runner_tick_runs_the_watch(dry, monkeypatch):
    from nightwright.agentic import idea_care
    called = []
    monkeypatch.setattr(idea_care, "on_tick", lambda cfg, pool: None)
    monkeypatch.setattr(SG, "on_tick", lambda cfg, pool: None)
    monkeypatch.setattr(DP, "on_tick", called.append)
    Q._suggest_tick(dry, None)
    assert called == [dry]


# ---- nw queue quiet ---------------------------------------------------------------------------

def quiet(cfg, monkeypatch, *args):
    monkeypatch.setattr("nightwright.cli.load_config", lambda: cfg)
    return CliRunner().invoke(cli, ["queue", "quiet", *args])


def test_quiet_sets_lists_and_removes_the_mark(dry, monkeypatch):
    tick(dry, 0)
    listing = quiet(dry, monkeypatch)
    assert listing.exit_code == 0 and f"dry    {P}" in listing.output
    assert "nobody told yet" in listing.output
    out = quiet(dry, monkeypatch, "BoardWright", "--reason", "done for now")
    assert out.exit_code == 0, out.output
    mark = DP.load(dry)["quiet"][P]
    assert mark["reason"] == "done for now" and mark["by"] and mark["at"]
    assert period(dry) is None
    stored = DP.store_path(dry).read_text()
    stamp = DP.store_path(dry).stat().st_mtime_ns
    listing = quiet(dry, monkeypatch)
    assert f"quiet  {P}" in listing.output and "done for now" in listing.output
    assert (DP.store_path(dry).read_text(), DP.store_path(dry).stat().st_mtime_ns) == \
        (stored, stamp)
    out = quiet(dry, monkeypatch, P, "--off")
    assert out.exit_code == 0 and DP.load(dry)["quiet"] == {}
    assert "was not quiet" in quiet(dry, monkeypatch, P, "--off").output


def test_quiet_knows_a_project_only_the_queue_names(cfg, monkeypatch):
    campaign(cfg, project="unlisted")
    out = quiet(cfg, monkeypatch, "unlisted")
    assert out.exit_code == 0 and set(DP.load(cfg)["quiet"]) == {"unlisted"}


def test_quiet_lists_nothing_without_writing(cfg, monkeypatch):
    out = quiet(cfg, monkeypatch)
    assert out.exit_code == 0 and "no quiet projects and no dry periods" in out.output
    assert not DP.store_path(cfg).exists()


@pytest.mark.parametrize("args,words", [
    (("nosuch",), "unknown project"), (("nosuch", "--off"), "unknown project"),
    (("--off",), "name the project"), (("--reason", "x"), "name the project"),
    ((P, "--off", "--reason", "x"), "does not go with")])
def test_quiet_refusals(cfg, monkeypatch, args, words):
    out = quiet(cfg, monkeypatch, *args)
    assert out.exit_code != 0 and words in out.output
    assert not DP.store_path(cfg).exists()


def test_quiet_refuses_over_an_unreadable_store(cfg, monkeypatch):
    DP.store_path(cfg).write_text("{torn")
    for args in ((), (P,), (P, "--off")):
        out = quiet(cfg, monkeypatch, *args)
        assert out.exit_code == 1 and "unreadable" in out.output
    assert DP.store_path(cfg).read_text() == "{torn"


def test_quiet_does_not_change_admission(cfg, monkeypatch):
    campaign(cfg, "c2", state="QUEUED")
    before = (Q.slot_counts(cfg), Q.backlog_view(cfg, campaigns=store.list_campaigns(cfg)))
    assert quiet(cfg, monkeypatch, P).exit_code == 0
    assert (Q.slot_counts(cfg), Q.backlog_view(cfg, campaigns=store.list_campaigns(cfg))) == before
    assert store.read_state(cfg, "c2")["state"] == "QUEUED"


# ---- the dashboard ----------------------------------------------------------------------------

def test_the_section_holds_only_told_open_periods(dry):
    with E.reader_lock(dry, f"mailbox:{STEWARD}"):
        tick(dry, 0)
        tick(dry, 30)
        assert DP.section(dry) == []                        # only the steward so far
        tick(dry, 60)
    assert DP.section(dry) == [{"project": P, "since": iso(at(0))}]
    assert SN.build(dry, now=at(61))["dry"] == [{"project": P, "since": iso(at(0))}]
    assert "dry" in SN.TOP_KEYS
    _queued(dry)
    tick(dry, 62)
    assert DP.section(dry) == []


def test_the_section_leaves_out_a_project_marked_since_the_last_pass(dry):
    tick(dry, 0)
    tick(dry, 30)
    doc = DP.load(dry)
    doc["quiet"][P] = {"at": iso(at(31)), "by": "human", "reason": None}
    DP._save(dry, doc)
    assert DP.section(dry) == []


def test_the_snapshot_leaves_out_a_project_listings_hide(cfg):
    campaign(cfg, project=Q.INTERNAL_PROJECT)
    spec(cfg)
    tick(cfg, 0)
    tick(cfg, 30)
    assert [r["project"] for r in DP.section(cfg)] == [Q.INTERNAL_PROJECT]
    assert SN._dry(cfg) == []
    assert SN._dry({**cfg, "develops_nw": True}) == DP.section(cfg)


def test_a_change_of_the_store_moves_the_watermark(dry):
    before = SN.watermark(dry)
    tick(dry, 0)
    assert SN.watermark(dry) != before


def node(script):
    return json.loads(subprocess.run(["node", "-e", script], check=True, capture_output=True,
                                     text=True).stdout)


@NEEDS_NODE
def test_the_words_of_the_queued_head():
    rows = [{"project": P, "since": iso(T0.replace(hour=8, minute=0, second=0))},
            {"project": "gizmo", "since": iso(T0.replace(hour=9, minute=5, second=0))}]
    out = node(f"""
var home = require({json.dumps(str(STATIC / "home.js"))});
console.log(JSON.stringify([{json.dumps(rows[:1])}, {json.dumps(rows)}, [], undefined,
  {{error: "x"}}].map(home.idleWords)));""")
    assert out == [
        {"text": f"Idle: {P} since 08:00", "title": f"{P} since 08:00"},
        {"text": f"Idle: {P} since 08:00 +1", "title": f"{P} since 08:00\ngizmo since 09:05"},
        None, None, None]


@NEEDS_NODE
@pytest.mark.parametrize("queued", [0, 3])
def test_the_queued_panel_head_names_the_idle_projects(queued):
    js = (STATIC / "home.js").read_text()

    def part(start, end):
        return js[js.index(start):js.index(end)]

    out = node(f"""
var home = require({json.dumps(str(STATIC / "home.js"))});
var idleWords = home.idleWords;
var view = {{snap: {{dry: [{{project: "{P}", since: "{iso(T0)}"}}]}}}};
function el(tag, cls, kids) {{
  var e = {{kids: [].concat(kids || []).filter(Boolean), attrs: {{}},
           setAttribute: function (k, v) {{ this.attrs[k] = v; }},
           appendChild: function (k) {{ this.kids.push(k); }}}};
  return e;
}}
function trig() {{ return "more"; }}
function mineHead() {{ return []; }}
function orderHead() {{ return null; }}
function workHead() {{ return null; }}
{part("  function idleHead()", "  function workDo(")}
{part("    function panel(title", "    function muted(")}
function text(e) {{ return typeof e === "object" ? e.kids.map(text).join(" ") : String(e); }}
console.log(JSON.stringify(["list:q", "list:d"].map(function (key) {{
  return text(panel("Panel", {queued}, 0, key, "x", "body").kids[0]);
}})));""")
    assert f"Idle: {P} since {T0:%H:%M}" in out[0]
    assert "Idle" not in out[1]


# ---- the skill and the map --------------------------------------------------------------------

def test_the_steward_skill_says_what_to_do():
    text = (ROOT / "skills" / "nw-steward" / "SKILL.md").read_text()
    section = text.split("## When the queue is empty\n", 1)[1].split("\n## ", 1)[0]
    rules = [" ".join(r.split()) for r in re.split(r"^\d\. ", section, flags=re.M)[1:]]
    assert len(rules) == 5
    for rule, words in zip(rules, (
            "one line that the project's queue is empty", "standing orders already allow",
            "nw queue escalate --project <Project> --from steward:<Project>",
            "never stops unrelated work", "Do not queue suggested work: only a person does")):
        assert words in rule
    assert "`nw queue quiet <Project>` only when the human said" in rules[4]


def test_the_system_map_holds_the_watch():
    import yaml
    parts = {p.stem: yaml.safe_load(p.read_text())
             for p in (ROOT / "docs" / "specs" / "map").glob("*.yaml")}
    watch = parts["dry-project-watch"]
    assert watch["name"] == "Dry project watch" and watch["in"] == "Queue"
    assert set(watch["uses"]) == {"Work suggestions", "Questions", "Ideas and specs", "Queue",
                                  "History"}
    assert watch["owns"] == ["src/nightwright/agentic/dry_projects.py"]
    assert "Dry project watch" in parts["queue"]["uses"]
    assert "Dry project watch" in parts["dashboard"]["uses"]
    record = next(r for r in parts["_records"]["records"] if r["name"] == "Dry project note")
    assert record == {"name": "Dry project note", "where": "data folder",
                      "fields": ["dry since and what was sent", "quiet mark, by whom and why"]}
