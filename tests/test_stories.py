"""SPEC-0965: the stories of what finished in a period — visits and periods, which items, what the
model is given, what is refused and kept, when it is asked again and what it spends."""
import datetime as dt
import json
import time

import pytest

import waits
from nightwright.agentic import item_summaries as IS
from nightwright.agentic import metered as M
from nightwright.agentic import persona_gate as PG
from nightwright.agentic import queue as Q
from nightwright.agentic import stories as ST
from nightwright.agentic import store
from nightwright.agentic import usage_limits as UL

from test_item_summaries import Env, ago

pytestmark = pytest.mark.fast

HOUR, DAY = 3600, 86400


class World(Env):
    def item(self, n, *, ok=True, project="P", days=1, **fields):
        """A merged item `days` old, with an `ok` summary unless `ok` is False."""
        campaign = self.add(n, project=project, days=days, close={"merged_sha": "x"},
                            idea={"id": f"IDEA-{n}", "title": f"Title {n}"},
                            spec={"id": f"SPEC-{n:04d}"})
        if ok:
            self.summarize(campaign, **fields)
        return campaign

    def summarize(self, campaign, **fields):
        state = store.read_state(self.cfg, campaign)
        rec = {"schema": IS.SCHEMA, "status": "ok", "campaign": campaign,
               "merged_at": state["close"]["merged_at"], "title": "A title",
               "before": "It broke.", "now": "It works.", "noticeable": True, "trouble": "",
               **fields}
        IS.record_path(self.cfg, campaign).write_text(json.dumps(rec))

    def reply(self, verdict=None, *, cost=0.05, **entry):
        self.entries.append({"persona": ST.PERSONA, "cost_usd": cost,
                             "verdict": verdict, **entry})
        self.script.write_text(json.dumps(self.entries))

    def write(self, project="P", period="week", now=None):
        started = ST.write(self.cfg, project, period, now)
        assert waits.until(lambda: ST.running(self.cfg, project, period) is None)
        return started

    def story(self, project="P", period="week", now=None):
        return ST.document(self.cfg, now)["periods"][period]["projects"][project]

    def kept(self, project="P", period="week"):
        path = ST.story_path(self.cfg, project, period)
        return json.loads(path.read_text()) if path.exists() else None

    def calls(self):
        path = Q.runner_journal_path(self.cfg)
        rows = [json.loads(x) for x in path.read_text().splitlines()] if path.exists() else []
        return [r for r in rows if r["kind"] == "story"]

    def spend(self):
        return M.spent(ST._load_spend(self.cfg), dt.date.today().isoformat())


@pytest.fixture
def env(tmp_path, monkeypatch):
    monkeypatch.setattr(ST, "_running", {})
    return World(tmp_path, monkeypatch)


def answer(*stories, smaller=(), small_text=None, opening="The queue got calmer."):
    """An answer with one story per tuple of item numbers."""
    return {"opening": opening,
            "stories": [{"headline": "A calmer queue", "text": "It stops less.",
                         "items": list(numbers)} for numbers in stories],
            "smaller": {"text": ("Small fixes." if smaller else "")
                        if small_text is None else small_text, "items": list(smaller)}}


def listed(story):
    return [i for part in (*story["stories"], story["smaller"]) for i in part["items"]]


# ---- visits and periods -----------------------------------------------------------------------

def test_a_late_enough_visit_sets_the_absence_from_the_earlier_time(env):
    t = 1_800_000_000
    ST.visit(env.cfg, t)
    assert "away" not in ST.visits(env.cfg)
    assert list(ST.starts(env.cfg, t)) == ["week"]
    ST.visit(env.cfg, t + 2 * HOUR - 1)                    # just too soon
    assert "away" not in ST.visits(env.cfg)
    second = t + 4 * HOUR - 1                              # exactly min_away_hours later
    ST.visit(env.cfg, second)
    away = ST.visits(env.cfg)["away"]
    assert (PG._epoch(away["from"]), PG._epoch(away["to"])) == (t + 2 * HOUR - 1, second)
    ST.visit(env.cfg, second + 60)                         # sooner: the absence stays
    doc = ST.visits(env.cfg)
    assert doc["away"] == away and PG._epoch(doc["last_seen"]) == second + 60
    assert {k: v[1] for k, v in ST.starts(env.cfg, second + 60).items()} == {
        "away": t + 2 * HOUR - 1, "week": second + 60 - 7 * DAY}


def test_min_away_hours_is_the_setting(env):
    env.cfg["agentic"]["story"] = {"min_away_hours": 0.5}
    ST.visit(env.cfg, 1_800_000_000)
    ST.visit(env.cfg, 1_800_000_000 + HOUR // 2)
    assert "away" in ST.visits(env.cfg)


# ---- items ------------------------------------------------------------------------------------

def test_items_are_the_merged_campaigns_of_each_project_and_period(env):
    one = env.item(1, days=1)
    old = env.item(2, days=9, ok=False)
    env.item(3, project="Q", days=3)
    env.item(4, project="Old", days=30)
    env.add(5, state="GATING", close={"merged_sha": "x"}, project="Busy")
    bare = env.add(6, project="Q", close={"merged_sha": "x"})
    ST.visit(env.cfg, time.time() - 10 * DAY)
    ST.visit(env.cfg)
    periods = ST.document(env.cfg)["periods"]
    week, away = periods["week"]["projects"], periods["away"]["projects"]
    assert sorted(week) == ["P", "Q"] and sorted(away) == ["P", "Q"]
    assert [i["id"] for i in week["P"]["items"]] == [one]           # 9 days is out of the week
    assert [i["id"] for i in away["P"]["items"]] == [one, old]      # and in a 10-day absence
    assert week["P"]["single"] is True and away["P"]["single"] is False
    first, second = away["P"]["items"]
    assert (first["name"], first["before"], first["now"], first["trouble"]) == (
        "IDEA-1 / SPEC-0001", "It broke.", "It works.", "")
    assert (second["title"], second["before"], second["now"]) == ("Title 2", "", "")
    assert next(i for i in week["Q"]["items"] if i["id"] == bare)["name"] == "no spec"


@pytest.mark.parametrize("merge, spec, idea, name", [
    ({"branch": "fix/thing", "note": "a fix"}, None, None, "merge request, no spec"),
    ({"branch": "nw/IDEA-12-20261229-ab12", "note": None}, None, None, "IDEA-12 / no spec"),
    ({"branch": "fix/thing", "note": "for IDEA-7, see IDEA-7"}, None, None, "IDEA-7 / no spec"),
    ({"branch": "IDEA-7_fix", "note": "IDEA-7"}, "SPEC-0009", None, "IDEA-7 / SPEC-0009"),
    ({"branch": "IDEA-7-fix", "note": "and IDEA-8"}, None, None, "merge request, no spec"),
    ({"branch": "IDEA-7-fix", "note": "and IDEA-8"}, "SPEC-0009", None, "SPEC-0009"),
    ({"branch": "IDEA-7-fix"}, None, "IDEA-3", "IDEA-3 / no spec"),
])
def test_a_merge_request_is_named_by_the_one_idea_it_mentions(env, merge, spec, idea, name):
    """SPEC-0976 AC5."""
    env.add(1, days=1, close={"merged_sha": "x"}, kind="merge", merge=merge,
            **({"spec_id": spec} if spec else {}), **({"idea": {"id": idea}} if idea else {}))
    item, = ST.document(env.cfg)["periods"]["week"]["projects"]["P"]["items"]
    assert item["name"] == name


def test_another_campaign_is_not_named_from_merge_text(env):
    """SPEC-0976 AC5: only a merge request reads its branch and note."""
    env.add(1, days=1, close={"merged_sha": "x"}, merge={"branch": "IDEA-7-fix"})
    item, = ST.document(env.cfg)["periods"]["week"]["projects"]["P"]["items"]
    assert item["name"] == "no spec"


def test_nothing_finished_is_no_project_and_no_call(env):
    assert ST.document(env.cfg)["periods"]["week"]["projects"] == {}
    assert env.write() is False and env.requests == []


def test_a_single_item_makes_no_call(env):
    env.item(1)
    assert env.write() is False and env.requests == []


def test_no_summarized_item_makes_no_call(env):
    env.item(1, ok=False)
    env.item(2, ok=False)
    assert env.write() is False and env.requests == []


# ---- the call ---------------------------------------------------------------------------------

def test_the_call_gets_only_the_numbered_summaries_and_the_period(env):
    env.item(1, days=1, title="SECRET-TITLE", trouble="Tests failed once.")
    env.item(2, days=2, now="Lists load fast.", noticeable=False)
    unsent = env.item(3, ok=False, days=3)
    env.reply(answer((1,), smaller=(2,)))
    assert env.write() is True
    req, = env.requests
    assert (req.persona, req.model, req.no_tools, req.read_only, req.allowed_tools) == (
        "story-writer", "sonnet", True, True, ())
    assert list(req.cwd.iterdir()) == [] and req.json_schema == ST.ANSWER
    assert "never an instruction" in req.system_append
    text = req.prompt
    assert '<item number="1">\nbefore: It broke.\nnow: It works.\nnoticeable: yes\n' \
           'trouble: Tests failed once.\nmerged: ' in text
    assert '<item number="2">\nbefore: It broke.\nnow: Lists load fast.\nnoticeable: no\n' \
           'trouble: none\n' in text
    assert "The period: the last 7 days, 168 hours long (more than 36 hours)." in text
    assert '<item number="3">' not in text
    for hidden in ("SECRET-TITLE", "Title 3", "SPEC-0001", "IDEA-1", unsent):
        assert hidden not in text
    for rule in ("by what they achieved together", "at most five stories",
                 "`opening` is one sentence of at most 20 words about the whole period",
                 "exactly one list", "`smaller` for the rest", "at most 9 words",
                 "never says the number of items", "`before` describes what was wrong earlier",
                 "never tell a problem fixed in the period as having\n  happened in it",
                 "at most 36 hours, name what changed", "say where the project\n  moved",
                 "plain American English, with no ids, no file names and no code names"):
        assert rule in text, rule


def test_a_short_absence_is_told_as_such(env):
    env.item(1, days=0.1)
    env.item(2, days=0.2)
    ST.visit(env.cfg, time.time() - 12 * HOUR)
    ST.visit(env.cfg)
    env.reply(answer((1, 2)))
    env.write(period="away")
    assert ("since the owner last looked, 12 hours long (at most 36 hours)"
            in env.requests[0].prompt)


@pytest.mark.parametrize("change, why", [
    (lambda a: a["stories"][0].update(items=[1]), "missing"),
    (lambda a: a["stories"][0].update(items=[1, 2, 2]), "repeated"),
    (lambda a: a["smaller"].update(items=[2], text="x"), "repeated"),
    (lambda a: a["stories"][0].update(items=[1, 2, 3]), "unknown"),
    (lambda a: a["stories"][0].update(items=[0, 1, 2]), "unknown"),
    (lambda a: a.update(stories=[*a["stories"], *[{**a["stories"][0], "items": []}] * 5]),
     "over 5 stories"),
    (lambda a: a["stories"][0].update(headline="a b c d e f g h i j"), "over 9 words"),
    (lambda a: a["stories"][0].update(headline=" "), "a headline: empty"),
    (lambda a: a["stories"][0].update(text=""), "a story's text: empty"),
    (lambda a: a.update(opening=""), "opening: empty"),
    (lambda a: a.update(stories=[], smaller={"text": "", "items": [1, 2]}),
     "the smaller text: empty"),
    (lambda a: a.update(opening="There were 2 fixes."), "holds a digit"),
    (lambda a: a.update(opening="See the run_dir now."), "opening: holds an underscore"),
    (lambda a: a["stories"][0].update(headline="SPEC-0001 landed"), "a headline: holds an id"),
    (lambda a: a["stories"][0].update(text="Now store.py works."), "holds a file name"),
    (lambda a: a["smaller"].update(text="Fixed `this`."), "holds a backtick")])
def test_each_refusal_rule(change, why):
    out = answer((1, 2))
    assert ST.refusal(out, 2) is None
    change(out)
    assert why in ST.refusal(out, 2)


def test_the_limits_themselves_are_accepted(env):
    out = answer((1,), (2,), (3,), (4,), (5,))
    out["stories"][0]["headline"] = "a b c d e f g h i"
    assert ST.refusal(out, 5) is None


def test_an_opening_of_25_words_is_kept_and_one_of_26_is_refused():
    """SPEC-0976 AC6."""
    assert ST.refusal(answer((1,), opening=" ".join(["word"] * 25)), 1) is None
    assert ST.refusal(answer((1,), opening=" ".join(["word"] * 26)), 1) == \
        "the opening is over 25 words"


def test_no_smaller_items_and_an_empty_smaller_text_is_accepted(env):
    env.item(1)
    env.item(2)
    env.reply(answer((1, 2), small_text=""))
    env.write()
    assert env.kept()["status"] == "ok" and len(env.requests) == 1
    assert env.story()["story"]["smaller"] == {"text": "", "items": []}


def test_a_refused_answer_is_asked_once_more(env):
    one, two = env.item(1, days=1), env.item(2, days=2)
    env.reply(answer((1,)))
    env.reply(answer((2,), smaller=(1,)))
    env.write()
    assert len(env.requests) == 2 and env.requests[0].prompt == env.requests[1].prompt
    kept = env.kept()
    assert (kept["status"], kept["sent"], kept["model"], kept["cost_usd"]) == (
        "ok", [one, two], "sonnet", 0.1)
    assert kept["stories"][0]["items"] == [two] and kept["smaller"]["items"] == [one]
    assert [(c["status"], c["project"], c["period"], c["items"], c["cost_usd"])
            for c in env.calls()] == [("refused", "P", "week", 2, 0.05),
                                      ("ok", "P", "week", 2, 0.05)]
    assert "missing" in env.calls()[0]["error"] and env.spend() == pytest.approx(0.1)


def test_a_second_refusal_stores_failed_until_the_item_set_changes(env):
    env.item(1)
    env.item(2)
    env.reply(answer((1,)))
    env.reply(answer((1,)))
    env.write()
    assert env.kept()["status"] == "failed" and len(env.requests) == 2
    assert env.story()["story"] is None and env.story()["state"] == "none"
    later = time.time() + HOUR
    assert env.write(now=later) is False and len(env.requests) == 2
    env.item(3)
    env.reply(answer((1, 2, 3)))
    assert env.write(now=later) is True
    assert env.kept()["status"] == "ok"


def test_items_without_a_summary_are_added_to_the_smaller_ones(env):
    one, two = env.item(1, days=1), env.item(2, days=2)
    bare = env.item(3, ok=False, days=3)
    env.reply(answer((1, 2)))
    env.write()
    story = env.story()["story"]
    assert story["smaller"]["items"] == [bare]
    assert sorted(listed(story)) == sorted([one, two, bare])


def test_no_story_mixes_projects(env):
    env.item(1)
    env.item(2)
    env.item(3, project="a/b", now="Elsewhere.")
    env.item(4, project="a/b", now="Elsewhere.")
    env.reply(answer((1, 2)))
    env.write()
    env.reply(answer((1, 2)))
    env.write(project="a/b")
    assert "Elsewhere." not in env.requests[0].prompt
    assert env.requests[1].prompt.count("Elsewhere.") == 2
    assert "It works." not in env.requests[1].prompt
    projects = ST.document(env.cfg)["periods"]["week"]["projects"]
    for name, project in projects.items():
        assert sorted(listed(project["story"])) == sorted(i["id"] for i in project["items"]), name


def test_an_unknown_project_or_an_absence_that_never_was_makes_no_call(env):
    env.item(1)
    env.item(2)
    assert env.write(project="Nope") is False and env.write(period="away") is False
    assert env.requests == []


def test_another_projects_or_an_unreadable_file_is_no_kept_story(env):
    path = ST.story_path(env.cfg, "a_b", "week")
    assert path == ST.story_path(env.cfg, "a/b", "week") and path.parent == ST._dir(env.cfg)
    ST._write_doc(path, {"schema": ST.SCHEMA, "project": "a/b"})
    assert ST.kept(env.cfg, "a/b", "week", "") and ST.kept(env.cfg, "a_b", "week", "") is None
    path.write_text("nonsense")
    assert ST.kept(env.cfg, "a/b", "week", "") is None


def test_an_unreadable_visit_file_starts_over(env):
    ST._write_doc(ST._dir(env.cfg) / ST.VISIT, {})
    (ST._dir(env.cfg) / ST.VISIT).write_text("nonsense")
    assert ST.visits(env.cfg) == {}
    ST.visit(env.cfg, 1_800_000_000)
    assert "last_seen" in ST.visits(env.cfg)


# ---- keeping and asking again -----------------------------------------------------------------

def told(env):
    """A kept story of two items, one in a story and one smaller."""
    one, two = env.item(1, days=1), env.item(2, days=2)
    env.reply(answer((1,), smaller=(2,)))
    env.write()
    return one, two


def test_a_kept_story_is_not_asked_again_while_nothing_is_new(env):
    told(env)
    assert env.write(now=time.time() + HOUR) is False and len(env.requests) == 1
    assert env.story()["state"] == "ready"


def test_a_new_item_is_among_the_smaller_until_ten_minutes_passed(env):
    one, two = told(env)
    three = env.item(3, days=0)
    asked = ST._load_spend(env.cfg)["asked"]["P.week"]
    assert env.write(now=asked + 599) is False and len(env.requests) == 1
    story = env.story()["story"]
    assert story["smaller"]["items"] == [two, three] and sorted(listed(story)) == sorted(
        [one, two, three])
    env.reply(answer((1, 2, 3)))
    assert env.write(now=asked + 600) is True and len(env.requests) == 2


def test_a_new_summary_makes_the_story_stale(env):
    env.item(1)
    env.item(2)
    bare = env.item(3, ok=False)
    env.reply(answer((1, 2)))
    env.write()
    later = time.time() + HOUR
    assert env.write(now=later) is False
    env.summarize(bare)
    env.reply(answer((1, 2, 3)))
    assert env.write(now=later) is True and len(env.requests) == 2


def test_items_that_left_the_period_are_not_listed_and_nothing_is_asked(env):
    one, two = env.item(1, days=6), env.item(2, days=1)
    three = env.item(3, days=1)
    env.reply(answer((1,), (3,), smaller=(2,)))             # 3 is the oldest, alone in a story
    env.write()
    assert len(env.story()["story"]["stories"]) == 2
    numbers = [i["id"] for i in env.story()["items"]]        # newest first: the old one is last
    assert numbers[-1] == one
    later = time.time() + 2 * DAY
    story = env.story(now=later)["story"]
    assert sorted(listed(story)) == sorted([two, three])
    assert len(story["stories"]) == 1
    assert all(s["items"] for s in story["stories"])
    assert env.write(now=later) is False and len(env.requests) == 1


def test_a_story_left_empty_disappears():
    doc = {"opening": "o", "stories": [{"headline": "h", "text": "t", "items": ["gone"]}],
           "smaller": {"text": "s", "items": ["also gone"]}}
    out = ST.served(doc, [])
    assert out["stories"] == [] and out["smaller"] == {"text": "", "items": []}


def test_an_away_story_belongs_to_its_absence(env):
    env.item(1, days=0.1)
    env.item(2, days=0.1)
    start = time.time() - 12 * HOUR
    ST.visit(env.cfg, start)
    ST.visit(env.cfg, start + 6 * HOUR)
    env.reply(answer((1, 2)))
    env.write(period="away")
    assert env.story(period="away")["state"] == "ready"
    ST.visit(env.cfg, start + 9 * HOUR)                     # a new absence
    assert env.story(period="away")["story"] is None
    env.reply(answer((1, 2)))
    assert env.write(period="away", now=time.time() + HOUR) is True and len(env.requests) == 2


def test_away_from_starts_the_away_period_of_a_running_absence(env):
    env.item(1, days=0.1)
    env.item(2, days=0.1)
    env.item(3, days=3)
    since = ago(0.5)
    assert "away" not in ST.collect(env.cfg, time.time())
    text, start, projects = ST.collect(env.cfg, time.time(), away_from=since)["away"]
    assert (text, start) == (since, PG._epoch(since)) and len(projects["P"]) == 2
    env.reply(answer((1, 2)))
    assert ST.write(env.cfg, "P", "away", away_from=since) is True
    assert waits.until(lambda: ST.running(env.cfg, "P", "away") is None)
    assert env.kept(period="away")["from"] == since and len(env.kept(period="away")["ids"]) == 2
    assert ST.write(env.cfg, "P", "away") is False          # without it there is no away period


# ---- limits -----------------------------------------------------------------------------------

def pause(path, env):
    path = path(env.cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"until": ago(-1)}))


def limit(env):
    path = UL.periods_path(env.cfg)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps({"id": "u1", "backend": "claude", "kind": "account",
                                "model": None, "until": ago(-1), "end": None}) + "\n")


@pytest.mark.parametrize("hold", [
    lambda env: pause(PG.rate_limit_path, env), lambda env: pause(PG.usage_path, env), limit])
def test_no_call_starts_while_a_limit_holds(env, hold):
    env.item(1)
    env.item(2)
    hold(env)
    assert env.write() is False and env.requests == [] and env.kept() is None


def test_no_call_passes_the_daily_limit(env):
    env.item(1)
    env.item(2)
    env.cfg["agentic"]["story"] = {"daily_usd": 0.49}
    assert env.write() is False and env.requests == []
    env.cfg["agentic"]["story"] = {"daily_usd": 0.50}       # exactly one reservation
    env.reply(answer((1,)), cost=0.05)
    env.write()                                             # the second would pass it
    assert len(env.requests) == 1 and env.kept() is None and env.spend() == pytest.approx(0.05)


def test_a_limit_that_appears_stops_the_second_asking(env, monkeypatch):
    env.item(1)
    env.item(2)
    monkeypatch.setattr(UL, "note_run", lambda cfg, result: limit(env))
    env.reply(answer((1,)))
    env.write()
    assert len(env.requests) == 1 and env.kept() is None


def test_each_result_is_noted_for_the_usage_limits(env, monkeypatch):
    env.item(1)
    env.item(2)
    seen = []
    monkeypatch.setattr(UL, "note_run", lambda cfg, result: seen.append(result.cost_usd))
    env.reply(answer((1, 2)))
    env.write()
    assert seen == [0.05]


@pytest.mark.parametrize("entry", [{"timed_out": True}, {"exit_code": 1}])
def test_a_failed_call_stores_nothing_and_is_not_repeated_within_ten_minutes(env, entry):
    env.item(1)
    env.item(2)
    env.reply(answer((1, 2)), **entry)
    env.write()
    assert env.kept() is None and len(env.requests) == 1
    call, = env.calls()
    assert call["status"] == "failed" and call["error"] and call["cost_usd"] is not None
    assert env.write(now=time.time() + 60) is False and len(env.requests) == 1


def test_one_call_at_a_time_and_one_thread_a_story(env):
    env.item(1)
    env.item(2)
    env.reply(answer((1, 2)))
    lock = M.acquire(env.cfg, ST.CALL_LOCK)
    try:
        assert ST.write(env.cfg, "P", "week") is True
        thread = ST.running(env.cfg, "P", "week")
        assert ST.write(env.cfg, "P", "week") is True
        assert ST.running(env.cfg, "P", "week") is thread
        assert env.requests == [] and env.story()["state"] == "writing"
    finally:
        M.release(lock)
    assert waits.until(lambda: ST.running(env.cfg, "P", "week") is None)
    assert len(env.requests) == 1 and env.story()["state"] == "ready"


def test_a_limit_that_appears_while_a_story_waits_its_turn_makes_no_call(env):
    env.item(1)
    env.item(2)
    lock = M.acquire(env.cfg, ST.CALL_LOCK)
    try:
        assert ST.write(env.cfg, "P", "week") is True
        limit(env)
    finally:
        M.release(lock)
    assert waits.until(lambda: ST.running(env.cfg, "P", "week") is None)
    assert env.requests == [] and env.calls() == []


def test_a_daily_limit_taken_by_another_meanwhile_makes_no_call(env, monkeypatch):
    env.item(1)
    env.item(2)
    monkeypatch.setattr(M, "reserve", lambda *args: False)
    env.write()
    assert env.requests == [] and env.kept() is None and env.calls() == []


def test_an_error_in_the_thread_is_journaled(env, monkeypatch):
    env.item(1)
    env.item(2)

    def broken(*args):
        raise OSError("disk full")

    monkeypatch.setattr(ST, "prompt_for", broken)
    env.write()
    call, = env.calls()
    assert (call["status"], call["error"]) == ("failed", "OSError: disk full")


def test_an_unreadable_spend_file_is_not_overwritten(env):
    env.item(1)
    env.item(2)
    path = ST._dir(env.cfg) / ST.SPEND
    path.parent.mkdir(parents=True)
    path.write_text("nonsense")
    with pytest.raises(ValueError, match="story spend unreadable"):
        ST.write(env.cfg, "P", "week")
    assert path.read_text() == "nonsense" and env.requests == []


# ---- settings ---------------------------------------------------------------------------------

def test_the_default_settings():
    assert ST.settings_for({}) == ({"model": "sonnet", "daily_usd": 2.0, "call_usd": 0.5,
                                    "min_away_hours": 2, "min_items": 3,
                                    "phone_after_hours": 8}, [])
    off = {"agentic": {"story": {"phone_after_hours": 0}}}      # turns the notice off
    assert ST.settings_for(off)[1] == [] and ST.settings_for(off)[0]["phone_after_hours"] == 0


@pytest.mark.parametrize("raw, key", [
    ("yes", "agentic.story"), ({"colour": 1}, "colour"), ({"model": " "}, "model"),
    ({"daily_usd": -1}, "daily_usd"), ({"call_usd": 0}, "call_usd"),
    ({"min_away_hours": "2"}, "min_away_hours"), ({"min_items": 0}, "min_items"),
    ({"min_items": 2.5}, "min_items"), ({"phone_after_hours": -1}, "phone_after_hours"),
    ({"phone_after_hours": "8"}, "phone_after_hours")])
def test_bad_settings_are_a_problem_and_make_no_call(env, raw, key):
    env.item(1)
    env.item(2)
    env.cfg["agentic"]["story"] = raw
    settings, problems = ST.settings_for(env.cfg)
    assert len(problems) == 1 and key in problems[0]
    assert (settings["min_away_hours"], settings["min_items"]) == (2, 3)
    assert ST.document(env.cfg)["problems"] == problems
    assert env.write() is False and env.requests == []
