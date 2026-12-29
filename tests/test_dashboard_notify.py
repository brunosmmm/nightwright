"""SPEC-0836: the dashboard's watcher: what is notified, when, and to which channel."""
import datetime as dt
import fcntl
import json
import platform
import shutil
import subprocess
from pathlib import Path

import pytest

import waits
from fixtures import dashboard_data as F
from nightwright.agentic import conductor_cost as CC
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as EV
from nightwright.agentic import mailbox as M
from nightwright.agentic import store as S
from nightwright.agentic import usage_limits as UL
from nightwright.agentic.dashboard import ntfy as NF
from nightwright.agentic.dashboard import notify_settings, push_settings
from nightwright.agentic.dashboard import push_store as PS
from nightwright.agentic.dashboard import watch as W
from push_support import ENDPOINT, Subscriber, cfg_for, escalate

pytestmark = pytest.mark.fast

NODE = shutil.which("node")          # before any test stubs `shutil.which`
ASK, HUMAN, COND, RUN = (f"SPEC-010{i}-20261228-aaaa" for i in range(1, 5))


class Rig:
    """A watcher on a fixed clock with a recorded push service and desktop notifier."""

    def __init__(self, cfg, *, subscribe=True):
        self.cfg, self.t0 = cfg, dt.datetime.now().astimezone()
        self.now, self.status, self.pushes, self.notices = self.t0, 201, [], []
        self.headers = []
        self.sub = Subscriber()
        if subscribe:
            PS.add(cfg, self.sub.flat(), "me@x", "phone")
        self.lines = []
        self.w = W.Watcher(cfg, log=self.lines.append, clock=lambda: self.now,
                           poster=self._post, runner=self._run)

    def _post(self, url, headers, body):
        self.pushes.append(json.loads(self.sub.decrypt(body)))
        self.headers.append(headers)
        return self.status

    def _run(self, argv):
        self.notices.append((argv[-2], argv[-1]))
        return subprocess.CompletedProcess(argv, 0, "", "")

    def at(self, seconds):
        self.now = self.t0 + dt.timedelta(seconds=seconds)
        self.pushes.clear()
        self.notices.clear()
        self.headers.clear()
        self.w.run_pass()
        return self


@pytest.fixture(autouse=True)
def linux_notifier(monkeypatch):
    monkeypatch.setattr(platform, "system", lambda: "Linux")
    monkeypatch.setattr(shutil, "which", lambda name: f"/usr/bin/{name}")


def make(tmp_path, monkeypatch, *, seed=("ask", "human", "cond", "run"), auto="auto", **kw):
    cfg = cfg_for(tmp_path, **kw)
    now = dt.datetime.now().astimezone()
    if "ask" in seed:
        escalate(cfg, monkeypatch, ASK, now)
    if "human" in seed:
        F._campaign(cfg, HUMAN, "PARKED", now, park={"reason": "main_not_on_base"})
    if "cond" in seed:
        F._campaign(cfg, COND, "PARKED", now,
                    park={"reason": "gate_failed", "since": F._iso(now, 20000)})
    if "run" in seed:
        F._campaign(cfg, RUN, "IMPLEMENTING", now)      # active, no lease: runner_dead
    cfg["agentic"]["escalations"]["notify"] = auto
    return cfg


def test_every_row_holds_coalesces_and_repeats(tmp_path, monkeypatch):
    rig = Rig(make(tmp_path, monkeypatch))
    rig.at(0)                                           # only the escalation has no hold
    assert rig.pushes == [{"v": 1, "waiting": 1, "stuck": False}]
    assert rig.notices == []                            # it has its own desktop notice
    rig.at(119)
    assert rig.pushes == [] and rig.notices == []
    rig.at(121)                                         # one of each, old items counted too
    assert rig.pushes == [{"v": 1, "waiting": 2, "stuck": True}]
    (title, body), = rig.notices
    assert title == "nightwright: decision waiting"
    assert body.splitlines()[0] == f"{HUMAN}: parked (main_not_on_base)"
    assert sorted(body.splitlines()[1:]) == sorted(["runner_dead", f"{COND}: park undecided"])
    assert ASK not in body
    rig.at(122)
    assert rig.pushes == [] and rig.notices == []
    rig.at(3720)                                        # sent again at 121 with the new ones
    assert rig.pushes == [] and rig.notices == []
    rig.at(3721)
    assert rig.pushes == [{"v": 1, "waiting": 2, "stuck": True}] and len(rig.notices) == 1


def test_remind_zero_never_repeats(tmp_path, monkeypatch):
    rig = Rig(make(tmp_path, monkeypatch, escalations={"remind_s": 0}))
    rig.at(0).at(121)
    rig.at(10**6)
    assert rig.pushes == [] and rig.notices == []


def test_stuck_only_title_and_an_item_that_comes_back_is_new(tmp_path, monkeypatch):
    rig = Rig(make(tmp_path, monkeypatch, seed=("run",)))
    rig.at(0).at(121)
    assert rig.pushes == [{"v": 1, "waiting": 0, "stuck": True}]
    assert rig.notices == [("nightwright: the queue is stuck", "runner_dead")]
    st = S.read_state(rig.cfg, RUN)
    S.write_state(rig.cfg, RUN, {**st, "state": "DONE"})
    rig.at(130)
    S.write_state(rig.cfg, RUN, st)
    rig.at(140)
    assert rig.pushes == []                             # held again
    rig.at(261)
    assert len(rig.pushes) == 1


@pytest.mark.parametrize("type_", ["lease_stale", "runner_journal_silent", "private_tmp_off"])
def test_watchdog_types(tmp_path, monkeypatch, type_):
    def checks(cfg, now=None, *, save_facts=True):
        assert save_facts is False
        return [(f"{type_}:1", type_, None, {})]
    monkeypatch.setattr(EV, "watchdog_checks", checks)
    rig = Rig(make(tmp_path, monkeypatch, seed=()))
    rig.at(0).at(121)
    assert bool(rig.pushes) is (type_ != "private_tmp_off")
    assert [b for _, b in rig.notices] == ([type_] if rig.pushes else [])


def test_conductor_park_is_quiet_while_a_conductor_reads(tmp_path, monkeypatch):
    monkeypatch.setattr(EV, "reader_holder", lambda cfg, reader: 4242)
    rig = Rig(make(tmp_path, monkeypatch, seed=("cond",)))
    rig.at(0).at(121)
    assert rig.pushes == [] and rig.notices == []


def test_stale_open_escalation_is_neither_sent_nor_withdrawn(tmp_path, monkeypatch):
    rig = Rig(make(tmp_path, monkeypatch, seed=("ask",)))
    st = S.read_state(rig.cfg, ASK)
    S.write_state(rig.cfg, ASK, {**st, "state": "IMPLEMENTING", "park": None,
                                 "park_requested": None})
    rig.at(0)
    assert rig.pushes == [] and len(ESC.list_all(rig.cfg, "open")) == 1


def test_failed_send_is_retried_after_60s(tmp_path, monkeypatch):
    rig = Rig(make(tmp_path, monkeypatch, seed=("ask",)))
    rig.status = 500
    rig.at(0)
    assert len(rig.pushes) == 1
    rig.status = 201
    assert rig.at(59).pushes == []
    assert len(rig.at(60).pushes) == 1
    assert rig.at(120).pushes == []
    assert any("HTTP 500" in line for line in rig.lines)


def test_failed_desktop_notice_is_retried(tmp_path, monkeypatch):
    rig = Rig(make(tmp_path, monkeypatch, seed=("run",), push=False,
                   notify={"confirm_s": 0}))
    ok = rig.w.runner
    rig.w.runner = lambda argv: subprocess.CompletedProcess(argv, 1, "", "no bus")
    rig.at(0)
    rig.w.runner = ok
    assert rig.at(59).notices == []
    assert len(rig.at(60).notices) == 1


def test_no_subscription_marks_nothing_for_the_phone(tmp_path, monkeypatch):
    rig = Rig(make(tmp_path, monkeypatch, seed=("ask",)), subscribe=False)
    rig.at(0)
    assert rig.pushes == []
    PS.add(rig.cfg, rig.sub.flat(), "me@x", "phone")
    assert len(rig.at(1).pushes) == 1


def test_push_disabled_sends_nothing_and_keeps_subscriptions(tmp_path, monkeypatch):
    rig = Rig(make(tmp_path, monkeypatch, push=False))
    rig.at(0).at(121)
    assert rig.pushes == [] and len(rig.notices) == 1
    assert len(PS.subscriptions(rig.cfg)) == 1


@pytest.mark.parametrize("auto,notify", [("auto", {"desktop": False}), ("none", None),
                                         (["my-notifier"], None)])
def test_desktop_off_modes(tmp_path, monkeypatch, auto, notify):
    rig = Rig(make(tmp_path, monkeypatch, auto=auto, notify=notify))
    rig.at(0).at(121)
    assert rig.notices == [] and len(rig.pushes) == 1


def test_nothing_on_writes_nothing(tmp_path, monkeypatch):
    rig = Rig(make(tmp_path, monkeypatch, push=False, auto="none"), subscribe=False)
    rig.at(0).at(121)
    assert not PS.path_of(rig.cfg, "watch.json").exists()


def test_the_lock_keeps_a_second_process_quiet(tmp_path, monkeypatch):
    rig = Rig(make(tmp_path, monkeypatch, seed=("ask",)))
    with open(PS.push_dir(rig.cfg) / "watch.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        assert rig.at(0).pushes == []
    assert len(rig.at(1).pushes) == 1


def test_a_failing_reader_keeps_its_state_and_the_others_run(tmp_path, monkeypatch):
    rig = Rig(make(tmp_path, monkeypatch, seed=("ask", "run")))
    rig.at(0).at(121)

    def boom(*a, **k):
        raise RuntimeError("bad ledger")
    real = EV.watchdog_checks
    monkeypatch.setattr(EV, "watchdog_checks", boom)
    rig.at(130)
    monkeypatch.setattr(EV, "watchdog_checks", real)
    assert rig.at(140).pushes == []                     # not new, so not sent twice
    assert any("bad ledger" in line for line in rig.lines)


def test_writes_only_under_the_dashboard_dir(tmp_path, monkeypatch):
    rig = Rig(make(tmp_path, monkeypatch), subscribe=False)
    PS.add(rig.cfg, rig.sub.flat(), "me@x", "phone")
    root = tmp_path / "data"

    def tree():
        own = root / "agentic" / "dashboard"
        return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*")
                if p.is_file() and own not in p.parents}
    before = tree()
    monkeypatch.setattr(EV, "_save_facts", lambda *a: pytest.fail("facts cache written"))
    rig.at(0).at(121)
    assert rig.pushes and tree() == before


@pytest.mark.parametrize("raw", [None, "x", {"push": {"enabled": "yes", "https_port": 70000,
                                                      "contact": "me"},
                                             "notify": {"desktop": 1, "interval_s": 0,
                                                        "confirm_s": -1}}])
def test_settings_fall_back_per_key(raw):
    cfg = {"agentic": {"dashboard": raw}}
    assert push_settings(cfg) == {"enabled": False, "https_port": 8792,
                                  "contact": "mailto:nightwright@example.com"}
    assert notify_settings(cfg) == {"desktop": True, "interval_s": 15, "confirm_s": 120}
    assert notify_settings({"agentic": {"dashboard": {"notify": {"confirm_s": 0}}}}
                           )["confirm_s"] == 0


def test_the_thread_survives_a_failing_pass_and_says_it_once(tmp_path, monkeypatch):
    lines, calls = [], []
    w = W.Watcher(cfg_for(tmp_path, notify={"interval_s": 0.01}), log=lines.append)

    def boom():
        calls.append(1)
        raise RuntimeError("disk full")
    monkeypatch.setattr(w, "run_pass", boom)
    w.start()
    assert waits.until(lambda: len(calls) >= 3)
    w.stop()
    assert lines == ["notify: pass failed: RuntimeError: disk full"]


def test_without_a_log_a_problem_goes_to_stderr(tmp_path, capsys):
    W.Watcher(cfg_for(tmp_path))._warn("desktop notice failed: [no bus]")
    out = capsys.readouterr()
    assert out.out == "" and "notify: desktop notice failed: [no bus]" in out.err


def test_one_accepting_device_is_enough_to_count_as_sent(tmp_path, monkeypatch):
    rig = Rig(make(tmp_path, monkeypatch, seed=("ask",)))
    PS.add(rig.cfg, Subscriber(ENDPOINT + "-2").flat(), "me@x", "tablet")
    calls = []

    def post(url, headers, body):
        calls.append(url)
        return 201 if url == rig.sub.endpoint else 500
    rig.w.poster = post
    rig.at(0)
    assert sorted(calls) == [ENDPOINT, ENDPOINT + "-2"]
    rig.at(60)                                          # sent: no retry for either device
    assert len(calls) == 2
    assert "notify: push to tablet failed: HTTP 500" in rig.lines


# ---- mail to the human (SPEC-0842) ----------------------------------------------------------

NEW_MAIL = "nightwright: new mail"


def mail(cfg, text="hello", frm="conductor", **kw):
    return M.send(cfg, to="human", frm=frm, text=text, **kw)


def mail_rig(tmp_path, monkeypatch, *, seed=(), subscribe=True, **kw):
    """A rig whose first pass (at 0) has set the mail marks."""
    rig = Rig(make(tmp_path, monkeypatch, seed=seed, **kw), subscribe=subscribe)
    return rig.at(0)


def marks(rig):
    return PS.read_json(PS.path_of(rig.cfg, "watch.json"), {}).get("mail")


@pytest.mark.parametrize("remind", [3600, 1, 0])
def test_mail_is_notified_once_and_history_never(tmp_path, monkeypatch, remind):
    cfg = make(tmp_path, monkeypatch, seed=(), escalations={"remind_s": remind})
    mail(cfg, "old one")
    mail(cfg, "old two")
    rig = Rig(cfg).at(0)
    assert rig.pushes == [] and rig.notices == []
    assert marks(rig) == {"phone": 2, "desktop": 2}
    mail(cfg, "  the   build\n\tbroke  ")
    rig.at(1)
    assert rig.pushes == [{"v": 1, "mail": 1}]
    assert "Topic" not in rig.headers[0]
    assert rig.notices == [(NEW_MAIL, "conductor: the build broke")]
    assert marks(rig) == {"phone": 3, "desktop": 3}
    for later in (2, 3601, 10**6):
        rig.at(later)
        assert rig.pushes == [] and rig.notices == []


def test_the_first_message_into_an_empty_inbox_is_notified(tmp_path, monkeypatch):
    rig = mail_rig(tmp_path, monkeypatch)
    assert marks(rig) == {"phone": 0, "desktop": 0}
    mail(rig.cfg)
    rig.at(1)
    assert rig.pushes == [{"v": 1, "mail": 1}] and len(rig.notices) == 1


def test_each_device_gets_the_mail_push_and_the_desktop_is_urgent(tmp_path, monkeypatch):
    rig = mail_rig(tmp_path, monkeypatch)
    tablet = Subscriber(ENDPOINT + "-2")
    PS.add(rig.cfg, tablet.flat(), "me@x", "tablet")
    got, argvs = {}, []

    def post(url, headers, body):
        who = tablet if url == tablet.endpoint else rig.sub
        got.setdefault(url, []).append(json.loads(who.decrypt(body)))
        return 201

    def run(argv):
        argvs.append(argv)
        return subprocess.CompletedProcess(argv, 0, "", "")
    rig.w.poster, rig.w.runner = post, run
    mail(rig.cfg)
    rig.at(1).at(2)
    assert got == {ENDPOINT: [{"v": 1, "mail": 1}], tablet.endpoint: [{"v": 1, "mail": 1}]}
    argv, = argvs
    assert "critical" in " ".join(argv)


def test_read_mail_and_own_mail_are_not_notified(tmp_path, monkeypatch):
    rig = mail_rig(tmp_path, monkeypatch)
    mail(rig.cfg)
    mail(rig.cfg)
    EV.cursor_set(rig.cfg, "mailbox:human", 2)          # at the cursor, and below it
    mail(rig.cfg, frm="human")
    rig.at(1)
    assert rig.pushes == [] and rig.notices == []
    assert marks(rig) == {"phone": 3, "desktop": 3}
    mail(rig.cfg, "past the cursor")
    rig.at(2)
    assert rig.pushes == [{"v": 1, "mail": 1}]
    assert rig.notices == [(NEW_MAIL, "conductor: past the cursor")]
    assert EV.cursor_get(rig.cfg, "mailbox:human") == 2      # the watcher moves no cursor


@pytest.mark.parametrize("count,tail", [(2, None), (5, None), (7, "and 2 more")])
def test_several_messages_are_one_notice(tmp_path, monkeypatch, count, tail):
    rig = mail_rig(tmp_path, monkeypatch)
    for i in range(count):
        mail(rig.cfg, f"m{i} " + "x" * 200)
    rig.at(1)
    assert rig.pushes == [{"v": 1, "mail": count}]
    (title, body), = rig.notices
    lines = body.split("\n")
    shown = lines[:-1] if tail else lines
    assert title == NEW_MAIL and len(shown) == min(count, 5)
    assert shown == [f"conductor: m{i} {'x' * 200}"[:120] for i in range(len(shown))]
    assert (lines[-1] == tail) if tail else "more" not in body


@pytest.mark.parametrize("noticed,push,desktop", [(["phone", "desktop"], False, False),
                                                  (["desktop"], True, False),
                                                  (["phone"], False, True),
                                                  (None, True, True)])
def test_a_noticed_channel_is_skipped(tmp_path, monkeypatch, noticed, push, desktop):
    rig = mail_rig(tmp_path, monkeypatch)
    mail(rig.cfg, noticed=noticed)
    rig.at(1)
    assert rig.pushes == ([{"v": 1, "mail": 1}] if push else [])
    assert bool(rig.notices) is desktop
    assert marks(rig) == {"phone": 1, "desktop": 1}     # skipped mail is dealt with too


def test_escalation_mail_is_left_out_and_its_withdrawal_is_not(tmp_path, monkeypatch):
    monkeypatch.setattr(ESC, "_run_notify",
                        lambda argv: subprocess.CompletedProcess(argv, 0, "", ""))
    rig = mail_rig(tmp_path, monkeypatch)
    escalate(rig.cfg, monkeypatch, ASK, rig.t0)
    assert len(M.read_inbox(rig.cfg, "human")) == 1
    rig.at(1)
    assert rig.pushes == [{"v": 1, "waiting": 1, "stuck": False}] and rig.notices == []
    record, = ESC.list_all(rig.cfg, "open")
    ESC.withdraw(rig.cfg, record["id"], "moot", "conductor")
    rig.at(2)
    assert rig.pushes == [{"v": 1, "mail": 1}]
    (title, body), = rig.notices
    assert title == NEW_MAIL and "withdrawn by conductor: moot" in body


@pytest.mark.parametrize("failure", ["status", "raise"])
def test_a_failed_mail_push_is_retried_after_60s(tmp_path, monkeypatch, failure):
    rig = mail_rig(tmp_path, monkeypatch, auto="none")
    mail(rig.cfg)
    real = PS.send_all
    if failure == "status":
        rig.status = 500
    else:
        def boom(*a, **k):
            raise OSError("no key")
        monkeypatch.setattr(PS, "send_all", boom)
    rig.at(1)
    assert marks(rig) == {"phone": 0}
    monkeypatch.setattr(PS, "send_all", real)
    rig.status = 201
    mail(rig.cfg)                                       # arrives while waiting
    assert rig.at(60).pushes == []
    assert rig.at(61).pushes == [{"v": 1, "mail": 2}]
    assert rig.at(121).pushes == []
    assert any(("HTTP 500" if failure == "status" else "no key") in x for x in rig.lines)


def test_a_failed_mail_desktop_notice_is_retried_after_60s(tmp_path, monkeypatch):
    rig = mail_rig(tmp_path, monkeypatch, push=False)
    ok = rig.w.runner
    rig.w.runner = lambda argv: subprocess.CompletedProcess(argv, 1, "", "no bus")
    mail(rig.cfg)
    rig.at(1)
    assert marks(rig) == {"desktop": 0}
    rig.w.runner = ok
    assert rig.at(60).notices == []
    assert len(rig.at(61).notices) == 1


def test_mail_read_during_a_retry_wait_does_not_delay_the_next(tmp_path, monkeypatch):
    rig = mail_rig(tmp_path, monkeypatch, auto="none")
    rig.status = 500
    mail(rig.cfg)
    rig.at(1)
    EV.cursor_set(rig.cfg, "mailbox:human", 1)
    rig.status = 201
    assert rig.at(2).pushes == []
    mail(rig.cfg)
    assert rig.at(3).pushes == [{"v": 1, "mail": 1}]


def test_a_mail_and_a_decision_notice_go_out_in_the_same_pass(tmp_path, monkeypatch):
    rig = mail_rig(tmp_path, monkeypatch, seed=("human",))
    mail(rig.cfg)
    rig.at(121)
    assert rig.pushes == [{"v": 1, "waiting": 1, "stuck": False}, {"v": 1, "mail": 1}]
    assert [h.get("Topic") for h in rig.headers] == ["nightwright", None]
    assert rig.notices == [
        ("nightwright: decision waiting", f"{HUMAN}: parked (main_not_on_base)"),
        (NEW_MAIL, "conductor: hello")]


def test_a_failing_decision_send_or_reader_does_not_stop_mail(tmp_path, monkeypatch):
    rig = mail_rig(tmp_path, monkeypatch, seed=("human",), auto="none")

    def post(url, headers, body):
        payload = json.loads(rig.sub.decrypt(body))
        rig.pushes.append(payload)
        return 500 if "waiting" in payload else 201
    rig.w.poster = post

    def boom(*a, **k):
        raise RuntimeError("bad ledger")
    monkeypatch.setattr(EV, "watchdog_checks", boom)
    mail(rig.cfg)
    rig.at(121)
    assert rig.pushes == [{"v": 1, "waiting": 1, "stuck": False}, {"v": 1, "mail": 1}]
    assert marks(rig) == {"phone": 1}


def test_an_unreadable_inbox_keeps_the_marks_and_the_other_notices(tmp_path, monkeypatch):
    rig = mail_rig(tmp_path, monkeypatch, seed=("human",))
    mail(rig.cfg)
    real = M.read_inbox

    def boom(*a, **k):
        raise OSError("inbox gone")
    monkeypatch.setattr(M, "read_inbox", boom)
    rig.at(121)
    assert rig.pushes == [{"v": 1, "waiting": 1, "stuck": False}] and len(rig.notices) == 1
    assert marks(rig) == {"phone": 0, "desktop": 0}
    rig.at(122)
    assert sum("inbox gone" in x for x in rig.lines) == 1
    monkeypatch.setattr(M, "read_inbox", real)
    rig.at(123)
    assert rig.pushes == [{"v": 1, "mail": 1}] and len(rig.notices) == 1


def test_a_shorter_inbox_lowers_the_mark(tmp_path, monkeypatch):
    rig = mail_rig(tmp_path, monkeypatch)
    for _ in range(3):
        mail(rig.cfg)
    rig.at(1)
    (M.mailbox_dir(rig.cfg) / "human.jsonl").unlink()
    rig.at(2)
    assert marks(rig) == {"phone": 0, "desktop": 0}
    mail(rig.cfg)
    assert rig.at(3).pushes == [{"v": 1, "mail": 1}]


def test_an_unusable_mark_is_a_first_pass(tmp_path, monkeypatch):
    rig = mail_rig(tmp_path, monkeypatch)
    mail(rig.cfg)
    PS.write_json(PS.path_of(rig.cfg, "watch.json"), {"mail": {"phone": "x", "desktop": None}})
    rig.at(1)
    assert rig.pushes == [] and rig.notices == [] and marks(rig) == {"phone": 1, "desktop": 1}


def test_a_channel_that_was_off_reports_what_is_still_unread_once(tmp_path, monkeypatch):
    rig = mail_rig(tmp_path, monkeypatch, auto="none")
    PS.remove(rig.cfg, rig.sub.endpoint)
    mail(rig.cfg)
    mail(rig.cfg)
    mail(rig.cfg)
    EV.cursor_set(rig.cfg, "mailbox:human", 1)
    rig.at(1)
    assert rig.pushes == []
    PS.add(rig.cfg, rig.sub.flat(), "me@x", "phone")
    assert rig.at(2).pushes == [{"v": 1, "mail": 2}]
    assert rig.at(3).pushes == []


def test_a_channel_that_first_runs_later_reports_no_history(tmp_path, monkeypatch):
    rig = mail_rig(tmp_path, monkeypatch, subscribe=False)
    mail(rig.cfg)
    rig.at(1)
    PS.add(rig.cfg, rig.sub.flat(), "me@x", "phone")
    rig.at(2)
    assert rig.pushes == [] and marks(rig) == {"phone": 1, "desktop": 1}


@pytest.mark.parametrize("auto,notify", [("auto", {"desktop": False}), ("none", None),
                                         (["my-notifier"], None)])
def test_no_desktop_mail_notice_when_desktop_is_off(tmp_path, monkeypatch, auto, notify):
    rig = mail_rig(tmp_path, monkeypatch, auto=auto, notify=notify)
    mail(rig.cfg)
    rig.at(1)
    assert rig.notices == [] and rig.pushes == [{"v": 1, "mail": 1}]


@pytest.mark.parametrize("push,subscribe", [(False, True), (True, False)])
def test_no_mail_push_without_push_and_a_subscription(tmp_path, monkeypatch, push, subscribe):
    rig = mail_rig(tmp_path, monkeypatch, push=push, subscribe=subscribe)
    mail(rig.cfg)
    rig.at(1)
    assert rig.pushes == [] and len(rig.notices) == 1
    assert marks(rig) == {"desktop": 1}


def test_mail_notices_write_only_under_the_dashboard_dir(tmp_path, monkeypatch):
    rig = mail_rig(tmp_path, monkeypatch)
    mail(rig.cfg)
    root = tmp_path / "data"

    def tree():
        own = root / "agentic" / "dashboard"
        return {str(p): (p.stat().st_mtime_ns, p.stat().st_size) for p in root.rglob("*")
                if p.is_file() and own not in p.parents}
    before = tree()
    rig.at(1)
    assert rig.pushes and rig.notices and tree() == before


# ---- SPEC-0874: an absent conductor --------------------------------------------------------

def open_episode(cfg, since):
    CC.record_session(cfg, "conductor", {}, source="manual", session_id="s1")
    EV._projector_path(cfg).parent.mkdir(parents=True, exist_ok=True)
    EV._projector_path(cfg).write_text(json.dumps(
        {"conductor_episode": {"since": since.isoformat(timespec="seconds"), "after": 0}}) + "\n")


def ntfy_on(monkeypatch):
    sent = []
    monkeypatch.setattr(NF, "channel", lambda cfg: {"url": "x"})
    monkeypatch.setattr(NF, "click_base", lambda cfg: "https://x")
    monkeypatch.setattr(NF, "publish", lambda cfg, msg: sent.append(msg) or {"ok": True,
                                                                             "status": 200})
    return sent


def test_an_absent_conductor_alerts_once_per_channel(tmp_path, monkeypatch):
    cfg = make(tmp_path, monkeypatch, seed=("cond",))
    ntfy = ntfy_on(monkeypatch)
    rig = Rig(cfg)
    open_episode(cfg, rig.t0)
    rig.at(0)
    (payload,) = rig.pushes
    absent = payload.pop("conductor")
    assert payload == {"v": 1, "waiting": 0, "stuck": False}
    assert absent == {"state": "not_following", "until": None, "waiting": 1,
                      "since": rig.t0.isoformat(timespec="seconds")}
    ((title, body),), words = rig.notices, "conductor not watching since "
    assert title == "nightwright: conductor absent"
    assert body.startswith(words) and body.endswith("; 1 waiting") and COND not in body
    (msg,) = ntfy
    assert msg["title"] == "nightwright: conductor absent" and msg["message"] == body
    for later in (121, 3721, 10**5):                    # past the hold and every reminder
        rig.at(later)
        assert rig.pushes == [] and rig.notices == []   # nor a `stuck:park:` item
    assert len(ntfy) == 1

    F._campaign(cfg, HUMAN, "PARKED", rig.t0, park={"reason": "main_not_on_base"})
    rig.at(10**5 + 1).at(10**5 + 200)                   # a later message leaves it out
    (payload,) = rig.pushes
    assert "conductor" not in payload and payload["waiting"] == 1
    ((title, body),) = rig.notices
    assert title == "nightwright: decision waiting" and "conductor" not in body
    assert "conductor" not in ntfy[-1]["message"]

    EV._projector_path(cfg).unlink()                     # closed: the park is its own item again
    rig.at(10**5 + 300).at(10**5 + 500)
    assert f"{COND}: park undecided" in rig.notices[0][1]
    open_episode(cfg, rig.t0 + dt.timedelta(seconds=10**5 + 600))       # a new absence
    rig.at(10**5 + 600)
    assert rig.pushes[0]["conductor"]["state"] == "not_following"


def test_a_covering_limit_words_the_conductor_alert(tmp_path, monkeypatch):
    cfg = make(tmp_path, monkeypatch, seed=())
    rig = Rig(cfg)
    until = (rig.t0 + dt.timedelta(hours=1)).isoformat(timespec="seconds")
    UL._append(cfg, {"id": "a", "backend": "claude", "kind": "weekly", "model": None,
                     "until": until, "end": None, "cut_runs": []})
    CC.record_session(cfg, "conductor", {}, source="manual", session_id="s1")
    rig.at(0)
    assert rig.pushes == [] and rig.notices == []       # no open episode: nothing to alert
    open_episode(cfg, rig.t0)
    rig.at(1)
    assert rig.pushes[0]["conductor"]["until"] == until
    (_, body), = rig.notices
    assert body.startswith("conductor out of usage until ") and "unresponsive" not in body


def test_a_steward_unwatched_question_alerts_once(tmp_path, monkeypatch):
    cfg = make(tmp_path, monkeypatch, seed=())
    ntfy = ntfy_on(monkeypatch)
    plan = ESC.plan_escalate(cfg, None, question="steward of P is away", options=["a", "b"],
                             frm="conductor", kind="steward_unwatched", topic="scope")
    ESC.apply_escalate(cfg, plan)
    rig = Rig(cfg)
    rig.at(0)
    assert rig.pushes == [{"v": 1, "waiting": 1, "stuck": False}] and len(ntfy) == 1
    for later in (3600, 7200, 10**5):
        rig.at(later)
        assert rig.pushes == []
    assert len(ntfy) == 1


SW_HARNESS = """
const shown = [], listeners = {};
global.self = { addEventListener: (n, f) => { listeners[n] = f; },
  registration: { showNotification: (title, opts) => { shown.push([title, opts.body || null]); } } };
require(process.argv[1]);
for (const d of JSON.parse(process.argv[2]))
  listeners.push({ data: { json: () => d }, waitUntil: () => {} });
console.log(JSON.stringify(shown));
"""


@pytest.mark.skipif(not NODE, reason="node is not installed")
def test_sw_js_words_the_conductor_field():
    sw = Path(W.__file__).parent / "static" / "sw.js"
    now = dt.datetime.now().astimezone().replace(hour=14, minute=17, second=0, microsecond=0)
    at = now.isoformat(timespec="seconds")

    def cond(state, **kw):
        return {"state": state, "since": at, "until": None, "waiting": 3, **kw}

    payloads = [
        {"v": 1, "waiting": 0, "stuck": False, "conductor": cond("not_following")},
        {"v": 1, "waiting": 0, "stuck": False, "conductor": cond("unresponsive", waiting=0)},
        {"v": 1, "waiting": 2, "stuck": False,
         "conductor": cond("out_of_usage", since=None, until=at)}]
    got = subprocess.run([NODE, "-e", SW_HARNESS, str(sw), json.dumps(payloads)],
                         capture_output=True, text=True, check=True, timeout=60).stdout
    assert json.loads(got) == [
        ["nightwright: conductor absent", "conductor not watching since 14:17; 3 waiting"],
        ["nightwright: conductor absent", "conductor unresponsive since 14:17; 0 waiting"],
        ["nightwright: 2 decision(s) waiting; conductor out of usage until 14:17; 3 waiting",
         None]]
