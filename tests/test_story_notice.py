"""SPEC-0977: the phone notification with the opening sentences of the away story — when the
watcher has the story of the running absence written, what it sends and how often."""
import datetime as dt
import fcntl
import json
import re
import time
from pathlib import Path

import pytest
import yaml

import waits
from nightwright.agentic import metered as M
from nightwright.agentic import persona_gate as PG
from nightwright.agentic import runner as R
from nightwright.agentic import stories as ST
from nightwright.agentic.dashboard import lifecycle as LC
from nightwright.agentic.dashboard import ntfy as NF
from nightwright.agentic.dashboard import push_store as PS
from nightwright.agentic.dashboard import story_notice as SN
from nightwright.agentic.dashboard import watch as W

from push_support import escalate
from test_stories import HOUR, World, answer, pause

pytestmark = pytest.mark.fast

SOON = 9 * HOUR                     # after the last visit: past the 8 hours
LATER = 10 * 60


class Phone(World):
    """A watcher on a set clock, an enrolled ntfy channel with a recorded `publish`, and a last
    visit nine hours ago. A story's opening names the project its items say they are of."""

    def __init__(self, tmp_path, monkeypatch):
        super().__init__(tmp_path, monkeypatch)
        self.cfg["agentic"]["escalations"] = {"notify": "none"}
        self.sent, self.ok, self.lines, self.number = [], True, [], 0
        monkeypatch.setattr(NF, "publish", self.publish)
        recorded = R.FakeRunner.run

        def run(runner, req, **kw):
            result = recorded(runner, req, **kw)
            if result.verdict and (named := re.search(r"now: (\w+) works", req.prompt)):
                result.verdict["opening"] = f"{named[1]} got calmer."
            return result

        monkeypatch.setattr(R.FakeRunner, "run", run)
        self.enroll()
        self.t0 = int(time.time())
        self.left = self.t0 - SOON
        ST.visit(self.cfg, self.left)
        self.now = None
        self.w = self.watcher()

    def enroll(self):
        root = NF.root(self.cfg)
        root.mkdir(parents=True, exist_ok=True)
        (root / "channel.json").write_text(json.dumps({"url": "http://100.64.0.1:2586",
                                                       "topic": "nw-alerts"}))

    def watcher(self):
        return W.Watcher(self.cfg, log=self.lines.append, clock=lambda: self.now)

    def publish(self, cfg, msg):
        self.sent.append(msg)
        return {"ok": self.ok, "status": 200 if self.ok else 500,
                "error": None if self.ok else "HTTP 500"}

    def finished(self, project="P", count=2, *, days=0.1, **kw):
        """`count` merged items of `project`, each newer than the one before."""
        word = project.split()[0]
        made = []
        for _ in range(count):
            self.number += 1
            made.append(self.item(self.number, project=project, days=days - self.number / 1000,
                                  **{"now": f"{word} works.", **kw}))
        return made

    def answers(self, count=1, items=2, **entry):
        for _ in range(count):
            self.reply(answer(tuple(range(1, items + 1))), **entry)

    def settle(self):
        assert waits.until(lambda: not ST._running)

    def look(self, after=SOON):
        """One pass `after` seconds after the last visit."""
        self.now = dt.datetime.fromtimestamp(self.left + after, dt.timezone.utc)
        self.w.run_pass()
        return self

    def tell(self, after=SOON):
        """A pass, the stories written, and the pass that follows."""
        self.look(after).settle()
        self.look(after).settle()
        return self

    def told(self):
        return [m for m in self.sent if m["title"] == SN.TITLE]

    def note(self):
        path = ST._dir(self.cfg) / SN.NOTICE
        return json.loads(path.read_text()) if path.exists() else {}


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ST, "_running", {})
    return Phone(tmp_path, monkeypatch)


# ---- the message ------------------------------------------------------------------------------

def test_one_message_gives_each_projects_opening(env):
    env.finished("R", 1)
    env.finished("Q")
    env.finished("P")
    env.answers(2)
    env.tell()
    assert env.told() == [{"title": "nightwright: while you were away", "priority": 3,
                           "message": "P: P got calmer.\nQ: Q got calmer.\nR: R works."}]
    assert len(env.requests) == 2                           # none for the single item
    last = ST.visits(env.cfg)["last_seen"]
    for project in ("P", "Q"):
        doc = env.kept(project, "away")
        assert doc["from"] == last and len(doc["ids"]) == 2
    assert env.kept("R", "away") is None
    assert env.note()["sent_from"] == last


def test_the_message_for_one_project(env):
    env.finished("P", 3)
    env.answers(items=3)
    env.tell()
    assert [m["message"] for m in env.told()] == ["P: P got calmer."]


def test_only_what_finished_since_the_last_visit_is_told(env):
    env.finished("Old", 2, days=1)
    env.finished("P", 3)
    env.answers(items=3)
    env.tell()
    assert [m["message"] for m in env.told()] == ["P: P got calmer."]
    assert env.kept("Old", "away") is None


@pytest.mark.parametrize("summarized, line", [(True, "Q: Q works."), (False, "Q: Title 4")])
def test_a_project_without_a_story_shows_its_latest_item(env, summarized, line):
    env.finished("P")
    env.finished("Q", 1, now="Older thing.")
    env.finished("Q", 1, ok=summarized)
    env.cfg["agentic"]["story"] = {"daily_usd": 0.5}        # enough for one call
    env.answers(2, cost=0.05)
    env.tell()
    story, = [p for p in ("P", "Q") if env.kept(p, "away")]
    # whichever got the one call has its opening; the other shows its latest item
    other = {"P": line, "Q": "P: P works."}[story]
    assert sorted(env.told()[0]["message"].split("\n")) == sorted([
        f"{story}: {story} got calmer.", other])


def test_more_than_ten_lines_are_counted_and_the_bytes_are_cut():
    msg = SN.message([(f"P{i:02}", "Fine.") for i in range(12)], None)
    assert msg["message"].split("\n") == [f"P{i:02}: Fine." for i in range(10)] + ["and 2 more"]
    ten = SN.message([(f"P{i}", "Fine.") for i in range(10)], None)
    assert "more" not in ten["message"]
    long = SN.message([("P", "é" * NF.MESSAGE_MAX_BYTES)], None)["message"]
    assert len(long.encode()) <= NF.MESSAGE_MAX_BYTES < len(long.encode()) + 2
    assert set(long[3:]) == {"é"}                           # no half character
    assert SN.message([("P", "Two\nlines.")], None)["message"] == "P: Two lines."


@pytest.mark.parametrize("names, link", [(["P x"], "https://nw.ts.net/#/story/P%20x"),
                                         (["P x", "Q"], "https://nw.ts.net/")])
def test_tapping_opens_the_story_page_or_the_main_page(env, names, link):
    path = LC.read_path(env.cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"schema": LC.SCHEMA, "pid": 1, "listeners": [
        {"name": "tailnet", "state": "listening", "url": "https://nw.ts.net/"}]}))
    for name in names:
        env.finished(name, 3)
    env.answers(len(names), items=3)
    env.tell()
    assert [m["click"] for m in env.told()] == [link]


# ---- when nothing is sent ---------------------------------------------------------------------

def nothing(env):
    assert env.told() == [] and env.requests == [] and env.note().get("sent_from") is None


def test_the_wait_must_have_passed(env):
    env.finished("P", 3)
    env.answers(items=3)
    env.tell(8 * HOUR - 1)
    nothing(env)
    env.tell(8 * HOUR)
    assert len(env.told()) == 1


def test_the_wait_is_at_least_min_away_hours(env):
    env.cfg["agentic"]["story"] = {"phone_after_hours": 0.5, "min_away_hours": 3}
    env.finished("P", 3)
    env.answers(items=3)
    env.tell(3 * HOUR - 1)
    nothing(env)
    env.tell(3 * HOUR)
    assert len(env.told()) == 1


@pytest.mark.parametrize("story", [{"phone_after_hours": 0}, {"colour": 1},
                                   {"phone_after_hours": -1}])
def test_off_or_a_settings_problem_sends_nothing(env, story):
    env.cfg["agentic"]["story"] = story
    env.finished("P", 3)
    env.tell(30 * HOUR)
    nothing(env)


def test_without_a_visit_nothing_is_sent(env):
    (ST._dir(env.cfg) / ST.VISIT).unlink()
    env.finished("P", 3)
    env.tell()
    nothing(env)


def test_without_the_ntfy_channel_nothing_is_asked(env, monkeypatch):
    (NF.root(env.cfg) / "channel.json").unlink()
    env.cfg["agentic"]["escalations"]["notify"] = "auto"   # desktop notices on: the pass runs
    ran = []
    monkeypatch.setattr(SN, "run", lambda *args: ran.append(args))
    env.finished("P", 3)
    env.tell()
    nothing(env)
    assert ran == [] and (PS.push_dir(env.cfg) / "watch.lock").exists()


def test_another_dashboard_holding_the_watcher_lock_keeps_this_one_quiet(env):
    env.finished("P", 3)
    env.answers(items=3)
    with open(PS.push_dir(env.cfg) / "watch.lock", "w") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        env.tell()
        nothing(env)
    env.tell()
    assert len(env.told()) == 1


def test_a_refused_story_is_no_story(env):
    env.finished("P", 3)
    env.answers(2, items=2)                                 # an item number is missing
    env.tell()
    assert env.kept("P", "away")["status"] == "failed"
    assert env.told() == [] and env.note().get("sent_from") is None


def test_too_few_items_are_looked_at_again_after_ten_minutes(env, monkeypatch):
    env.finished("P", 2)
    env.tell()
    nothing(env)
    env.finished("P", 1)
    env.answers(items=3)
    looked = []
    real = ST.collect
    monkeypatch.setattr(ST, "collect", lambda *a, **kw: looked.append(1) or real(*a, **kw))
    env.tell(SOON + LATER - 1)
    assert looked == []                                     # items are not collected on each pass
    nothing(env)
    env.tell(SOON + LATER)
    assert len(env.told()) == 1


def test_only_single_item_projects_send_nothing(env):
    for name in ("P", "Q", "R"):
        env.finished(name, 1)
    env.tell()
    nothing(env)
    assert env.note()["next_look"] == env.left + SOON + LATER


def test_nothing_is_sent_while_a_story_is_being_written(env):
    env.finished("P", 3)
    env.answers(items=3)
    lock = M.acquire(env.cfg, ST.CALL_LOCK)
    try:
        env.look().look(SOON + 60)
        assert env.told() == [] and ST.running(env.cfg, "P", "away") is not None
    finally:
        M.release(lock)
    env.settle()
    env.look(SOON + 120)                                    # no wait after a story being written
    assert len(env.told()) == 1 and len(env.requests) == 1


def test_a_visit_before_the_send_sends_nothing(env, monkeypatch):
    env.finished("P", 3)
    env.answers(items=3)
    lock = M.acquire(env.cfg, ST.CALL_LOCK)
    try:
        env.look()
    finally:
        M.release(lock)
    env.settle()
    real = ST.kept

    def back_meanwhile(cfg, *args):                         # during the pass, before the send
        ST.visit(cfg, env.left + SOON)
        return real(cfg, *args)

    monkeypatch.setattr(ST, "kept", back_meanwhile)
    env.look()
    assert env.told() == [] and env.note().get("sent_from") is None


# ---- once per absence -------------------------------------------------------------------------

def test_one_message_an_absence_also_after_a_restart(env):
    env.finished("P", 3)
    env.answers(items=3)
    env.tell()
    env.finished("P", 1)
    env.w = env.watcher()
    env.tell(SOON + HOUR)
    assert len(env.told()) == 1 and len(env.requests) == 1
    env.left += SOON + HOUR                                 # a visit, then away again
    ST.visit(env.cfg, env.left)
    env.finished("Q", 3, days=-0.5)                         # merged after that visit
    env.answers(items=3)
    env.tell()
    assert [m["message"] for m in env.told()][1:] == ["Q: Q got calmer."]


@pytest.mark.parametrize("raises", [False, True])
def test_a_failed_send_is_tried_again_after_ten_minutes(env, monkeypatch, raises):
    env.finished("P", 3)
    env.answers(items=3)
    env.ok = False
    if raises:
        def boom(cfg, msg):
            env.sent.append(msg)
            raise OSError("secret-key")

        monkeypatch.setattr(NF, "publish", boom)
    env.tell()
    assert len(env.told()) == 1 and env.note().get("sent_from") is None
    said = "OSError" if raises else "HTTP 500"
    assert env.lines == [f"notify: ntfy send failed: {said}"]
    env.ok = True
    monkeypatch.setattr(NF, "publish", env.publish)
    env.look(SOON + LATER - 1)
    assert len(env.told()) == 1
    env.look(SOON + LATER)
    env.look(SOON + 2 * LATER)
    assert len(env.told()) == 2 and len(env.requests) == 1
    assert env.note()["sent_from"] == ST.visits(env.cfg)["last_seen"]


@pytest.mark.parametrize("entry", [{"timed_out": True}, {"exit_code": 1}])
def test_a_failing_story_call_is_made_once_an_absence(env, entry):
    env.finished("P", 3)
    env.answers(5, items=3, **entry)
    env.tell()
    env.tell(SOON + LATER)
    env.finished("P", 1)
    env.w = env.watcher()
    env.tell(SOON + 3 * LATER)
    assert len(env.requests) == 1 and env.told() == []
    assert env.note()["asked"]["projects"] == ["P"]
    env.left += SOON + HOUR
    ST.visit(env.cfg, env.left)
    env.finished("P", 3, days=-0.5)
    env.tell()
    assert len(env.requests) == 2


def test_a_held_call_is_made_once_the_hold_ends(env):
    env.finished("P", 3)
    env.answers(items=3)
    pause(PG.rate_limit_path, env)
    env.tell()
    nothing(env)
    assert env.note()["asked"]["projects"] == []
    PG.rate_limit_path(env.cfg).unlink()
    env.tell(SOON + LATER)
    assert len(env.requests) == 1 and len(env.told()) == 1


# ---- coming back ------------------------------------------------------------------------------

def test_coming_back_serves_the_story_that_was_written(env):
    env.finished("P", 2)
    late, = env.finished("P", 1, ok=False)
    env.answers(items=2)
    env.tell()
    written = env.kept("P", "away")
    ST.visit(env.cfg, env.t0)
    story = env.story("P", "away")["story"]
    assert (story["opening"], story["written_at"]) == ("P got calmer.", written["written_at"])
    assert env.write("P", "away", now=env.t0 + HOUR) is False and len(env.requests) == 1
    env.summarize(late)                                     # its summary arrived since
    env.answers(items=3)
    assert env.write("P", "away", now=env.t0 + HOUR) is True and len(env.requests) == 2


# ---- the other notices ------------------------------------------------------------------------

def test_a_failing_notice_leaves_the_other_notices(env, monkeypatch):
    escalate(env.cfg, monkeypatch, "SPEC-0101-20261228-aaaa", dt.datetime.now().astimezone())

    def boom(*args):
        raise OSError("disk full")

    monkeypatch.setattr(SN, "run", boom)
    env.look().look(SOON + 30)
    question, = [m for m in env.sent if m["title"] == "nightwright: decision waiting"]
    assert "Ship it?" in question["message"]
    assert env.lines == ["notify: story notice failed: OSError: disk full"]


def test_the_record_list_names_the_new_field():
    records = Path(__file__).resolve().parents[1] / "docs/specs/map/_records.yaml"
    story, = [r for r in yaml.safe_load(records.read_text())["records"] if r["name"] == "Story"]
    assert "time away already sent to your phone" in story["fields"]
