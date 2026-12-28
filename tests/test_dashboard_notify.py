"""SPEC-0836: the dashboard's watcher: what is notified, when, and to which channel."""
import datetime as dt
import fcntl
import json
import platform
import shutil
import subprocess

import pytest

import waits
from fixtures import dashboard_data as F
from nightwright.agentic import escalations as ESC
from nightwright.agentic import events as EV
from nightwright.agentic import store as S
from nightwright.agentic.dashboard import notify_settings, push_settings
from nightwright.agentic.dashboard import push_store as PS
from nightwright.agentic.dashboard import watch as W
from push_support import ENDPOINT, Subscriber, cfg_for, escalate

pytestmark = pytest.mark.fast

ASK, HUMAN, COND, RUN = (f"SPEC-010{i}-20261228-aaaa" for i in range(1, 5))


class Rig:
    """A watcher on a fixed clock with a recorded push service and desktop notifier."""

    def __init__(self, cfg, *, subscribe=True):
        self.cfg, self.t0 = cfg, dt.datetime.now().astimezone()
        self.now, self.status, self.pushes, self.notices = self.t0, 201, [], []
        self.sub = Subscriber()
        if subscribe:
            PS.add(cfg, self.sub.flat(), "me@x", "phone")
        self.lines = []
        self.w = W.Watcher(cfg, log=self.lines.append, clock=lambda: self.now,
                           poster=self._post, runner=self._run)

    def _post(self, url, headers, body):
        self.pushes.append(json.loads(self.sub.decrypt(body)))
        return self.status

    def _run(self, argv):
        self.notices.append((argv[-2], argv[-1]))
        return subprocess.CompletedProcess(argv, 0, "", "")

    def at(self, seconds):
        self.now = self.t0 + dt.timedelta(seconds=seconds)
        self.pushes.clear()
        self.notices.clear()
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
